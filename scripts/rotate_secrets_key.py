"""
Безопасная перешифровка секретов БД на новый основной SECRETS_ENCRYPTION_KEY.

Примеры:
  python scripts/rotate_secrets_key.py --dry-run --from-legacy-admin-token
  python scripts/rotate_secrets_key.py --from-legacy-admin-token
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from pathlib import Path
from typing import Any, Dict, Optional

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from sqlalchemy import select  # noqa: E402

from core.config import settings  # noqa: E402
from core.crypto import (  # noqa: E402
    decrypt_secret,
    is_encrypted_with_primary,
    reencrypt_secret,
    validate_secrets_config,
)
from core.database import get_engine, get_session  # noqa: E402
from core.models import Account, SessionData  # noqa: E402


async def rotate_secrets_in_db(
    *,
    db_engine: Optional[Any] = None,
    dry_run: bool = False,
    from_legacy_admin_token: bool = False,
) -> Dict[str, int]:
    """Перешифровывает SessionData и Account.proxy_url текущим SECRETS_ENCRYPTION_KEY с проверкой roundtrip до commit."""
    validate_secrets_config(require_cookie_secret=False)
    prev_legacy_flag = bool(getattr(settings, "SECRETS_ALLOW_LEGACY_ADMIN_KEY_FALLBACK", False))
    if from_legacy_admin_token:
        settings.SECRETS_ALLOW_LEGACY_ADMIN_KEY_FALLBACK = True

    stats = {"checked": 0, "rotated": 0, "already_current": 0, "failed": 0}
    eng = db_engine or get_engine()
    try:
        async with get_session(eng) as session:
            sess_rows = (await session.execute(select(SessionData))).scalars().all()
            acc_rows = (await session.execute(select(Account).where(Account.proxy_url.is_not(None)))).scalars().all()

            targets = []
            for s in sess_rows:
                for field in ("access_token", "refresh_token", "init_data", "telegram_session"):
                    if hasattr(s, field):
                        targets.append((s, field))
            for a in acc_rows:
                targets.append((a, "proxy_url"))

            for obj, field in targets:
                raw_val = getattr(obj, field, None)
                if raw_val is None or raw_val == "":
                    continue
                stats["checked"] += 1
                if is_encrypted_with_primary(raw_val):
                    stats["already_current"] += 1
                    continue

                plain = decrypt_secret(raw_val)
                if plain is None:
                    stats["failed"] += 1
                    continue
                new_val = reencrypt_secret(raw_val)
                if not new_val or decrypt_secret(new_val) != plain:
                    stats["failed"] += 1
                    continue

                if not dry_run:
                    setattr(obj, field, new_val)
                stats["rotated"] += 1

            if not dry_run:
                if stats["failed"] > 0:
                    await session.rollback()
                    raise RuntimeError(f"Aborting rotation commit due to {stats['failed']} failed records")
                await session.commit()
            else:
                await session.rollback()
    finally:
        settings.SECRETS_ALLOW_LEGACY_ADMIN_KEY_FALLBACK = prev_legacy_flag
    return stats


def main() -> int:
    parser = argparse.ArgumentParser(description="Rotate encrypted DB secrets to active SECRETS_ENCRYPTION_KEY")
    parser.add_argument("--dry-run", action="store_true", help="Check and simulate without committing")
    parser.add_argument(
        "--from-legacy-admin-token",
        action="store_true",
        help="Temporarily enable SECRETS_ALLOW_LEGACY_ADMIN_KEY_FALLBACK for reading old secrets",
    )
    args = parser.parse_args()
    res = asyncio.run(
        rotate_secrets_in_db(
            dry_run=args.dry_run,
            from_legacy_admin_token=args.from_legacy_admin_token,
        )
    )
    print(
        f"Rotation summary (dry_run={args.dry_run}): "
        f"checked={res['checked']} rotated={res['rotated']} "
        f"already_current={res['already_current']} failed={res['failed']}"
    )
    return 0 if res["failed"] == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
