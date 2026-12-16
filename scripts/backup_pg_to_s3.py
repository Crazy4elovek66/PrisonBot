"""Off-site бэкап PostgreSQL 18 в S3-совместимое хранилище с шифрованием и ротацией."""

from __future__ import annotations

import argparse
from datetime import datetime, timedelta, timezone
import gzip
import logging
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from typing import Any, Dict, List, Optional, Tuple
import urllib.parse
import uuid

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from core.config import settings  # noqa: E402
from core.crypto import _get_primary_fernet, get_secrets_keyring  # noqa: E402

logger = logging.getLogger(__name__)
MIN_RETENTION_BACKUPS = 3


def parse_pg_connection(db_url: str) -> Dict[str, str]:
    """Разбирает DB_URL в параметры pg_dump/psql без утечки пароля в аргументах CLI."""
    raw = str(db_url or "").strip()
    if raw.startswith("postgresql+asyncpg://"):
        raw = "postgresql://" + raw[len("postgresql+asyncpg://") :]
    elif raw.startswith("postgres://"):
        raw = "postgresql://" + raw[len("postgres://") :]
    parsed = urllib.parse.urlparse(raw)
    return {
        "host": parsed.hostname or "127.0.0.1",
        "port": str(parsed.port or 5432),
        "user": urllib.parse.unquote(parsed.username or "postgres"),
        "password": urllib.parse.unquote(parsed.password or ""),
        "dbname": (parsed.path or "/prisonbot").lstrip("/") or "prisonbot",
    }


def build_pg_dump_command(conn_info: Dict[str, str], output_path: Path) -> Tuple[List[str], Dict[str, str]]:
    """Формирует argv и env для pg_dump: пароль передается строго через PGPASSWORD в env."""
    cmd = [
        "pg_dump",
        "--format=custom",
        "--no-owner",
        "--no-privileges",
        "-h",
        conn_info["host"],
        "-p",
        conn_info["port"],
        "-U",
        conn_info["user"],
        "-f",
        str(output_path),
        conn_info["dbname"],
    ]
    env = dict(os.environ)
    if conn_info.get("password"):
        env["PGPASSWORD"] = conn_info["password"]
    else:
        env.pop("PGPASSWORD", None)
    return cmd, env


def encrypt_backup_bytes(data: bytes) -> bytes:
    """Шифрует байты дампа основным ключом Fernet (на базе SECRETS_ENCRYPTION_KEY)."""
    return _get_primary_fernet().encrypt(data)


def decrypt_backup_bytes(data: bytes) -> bytes:
    """Расшифровывает байты дампа через MultiFernet keyring."""
    return get_secrets_keyring().decrypt(data)


def encrypt_backup_file(src_path: Path, dst_path: Optional[Path] = None) -> Path:
    target = dst_path or src_path.with_name(f"{src_path.name}.enc")
    raw = src_path.read_bytes()
    target.write_bytes(encrypt_backup_bytes(raw))
    return target


def decrypt_backup_file(src_path: Path, dst_path: Optional[Path] = None) -> Path:
    if dst_path is None:
        name = src_path.name[:-4] if src_path.name.endswith(".enc") else f"{src_path.name}.dec"
        dst_path = src_path.with_name(name)
    raw = src_path.read_bytes()
    dst_path.write_bytes(decrypt_backup_bytes(raw))
    return dst_path


def _build_s3_client(s3_client: Optional[Any] = None):
    if s3_client is not None:
        return s3_client
    import boto3

    kwargs: Dict[str, Any] = {
        "region_name": getattr(settings, "S3_BACKUP_REGION", "ru-central1") or "ru-central1",
        "aws_access_key_id": getattr(settings, "S3_BACKUP_ACCESS_KEY_ID", "") or None,
        "aws_secret_access_key": getattr(settings, "S3_BACKUP_SECRET_ACCESS_KEY", "") or None,
    }
    endpoint = (getattr(settings, "S3_BACKUP_ENDPOINT_URL", "") or "").strip()
    if endpoint:
        kwargs["endpoint_url"] = endpoint
    return boto3.client("s3", **kwargs)


def select_expired_s3_keys(
    objects: List[Dict[str, Any]],
    retention_days: int,
    *,
    now: Optional[datetime] = None,
    min_keep: int = MIN_RETENTION_BACKUPS,
) -> List[str]:
    """
    Возвращает ключи S3 к удалению: старше retention_days,
    но ВСЕГДА оставляет минимум min_keep (по умолчанию 3) самых свежих бэкапов.
    """
    if len(objects) <= max(0, int(min_keep)):
        return []
    cur_now = now or datetime.now(timezone.utc)
    cutoff = cur_now - timedelta(days=max(1, int(retention_days)))

    sorted_objs = sorted(
        objects,
        key=lambda obj: obj.get("LastModified") or datetime.min.replace(tzinfo=timezone.utc),
        reverse=True,
    )
    protected = {str(obj["Key"]) for obj in sorted_objs[: max(0, int(min_keep))]}
    to_delete: List[str] = []
    for obj in sorted_objs[max(0, int(min_keep)) :]:
        key = str(obj.get("Key") or "")
        lm = obj.get("LastModified")
        if not key or key in protected or lm is None:
            continue
        if lm.tzinfo is None:
            lm = lm.replace(tzinfo=timezone.utc)
        if lm < cutoff:
            to_delete.append(key)
    return to_delete


def apply_s3_retention(
    s3_client: Any,
    bucket: str,
    prefix: str,
    retention_days: int,
    *,
    dry_run: bool = False,
    now: Optional[datetime] = None,
) -> List[str]:
    paginator = s3_client.get_paginator("list_objects_v2")
    all_objs: List[Dict[str, Any]] = []
    norm_prefix = prefix.strip("/")
    for page in paginator.paginate(Bucket=bucket, Prefix=norm_prefix):
        all_objs.extend(page.get("Contents") or [])

    to_delete = select_expired_s3_keys(all_objs, retention_days, now=now)
    if to_delete and not dry_run:
        s3_client.delete_objects(
            Bucket=bucket,
            Delete={"Objects": [{"Key": k} for k in to_delete]},
        )
    return to_delete


def list_s3_backups(
    s3_client: Optional[Any] = None,
    *,
    bucket: Optional[str] = None,
    prefix: Optional[str] = None,
) -> List[Dict[str, Any]]:
    bkt = (bucket or getattr(settings, "S3_BACKUP_BUCKET", "") or "").strip()
    if not bkt:
        raise RuntimeError("S3_BACKUP_BUCKET is not configured")
    pfx = (prefix if prefix is not None else getattr(settings, "S3_BACKUP_PREFIX", "prisonbot/pg-backups")).strip("/")
    cli = _build_s3_client(s3_client)
    paginator = cli.get_paginator("list_objects_v2")
    items: List[Dict[str, Any]] = []
    for page in paginator.paginate(Bucket=bkt, Prefix=pfx):
        for obj in page.get("Contents") or []:
            items.append(
                {
                    "Key": obj.get("Key"),
                    "Size": obj.get("Size", 0),
                    "LastModified": obj.get("LastModified"),
                }
            )
    items.sort(key=lambda x: str(x.get("LastModified") or ""), reverse=True)
    return items


def verify_dump_restore(dump_path: Path, conn_info: Dict[str, str]) -> bool:
    """Проверяет целостность дампа восстановлением во временную БД и последующим ее удалением."""
    temp_db = f"prisonbot_verify_{uuid.uuid4().hex[:8]}"
    env = dict(os.environ)
    if conn_info.get("password"):
        env["PGPASSWORD"] = conn_info["password"]
    base_args = ["-h", conn_info["host"], "-p", conn_info["port"], "-U", conn_info["user"]]
    try:
        subprocess.run(["createdb", *base_args, temp_db], env=env, check=True, capture_output=True)
        subprocess.run(
            ["pg_restore", *base_args, "-d", temp_db, "--no-owner", "--no-privileges", str(dump_path)],
            env=env,
            check=True,
            capture_output=True,
        )
        return True
    finally:
        subprocess.run(["dropdb", "--if-exists", *base_args, temp_db], env=env, check=False, capture_output=True)


def run_backup(
    *,
    db_url: Optional[str] = None,
    output_dir: Optional[Path] = None,
    encrypt: Optional[bool] = None,
    local_only: bool = False,
    dry_run: bool = False,
    verify_restore: bool = False,
    s3_client: Optional[Any] = None,
) -> Dict[str, Any]:
    conn_info = parse_pg_connection(db_url or settings.DB_URL)
    do_encrypt = bool(settings.S3_BACKUP_ENCRYPT if encrypt is None else encrypt)
    ts = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    base_name = f"prisonbot_{conn_info['dbname']}_{ts}.dump"

    work_dir = Path(output_dir) if output_dir else Path(tempfile.mkdtemp(prefix="prisonbot_bkp_"))
    work_dir.mkdir(parents=True, exist_ok=True)
    raw_dump = work_dir / base_name
    cmd, env = build_pg_dump_command(conn_info, raw_dump)

    if dry_run:
        return {
            "dry_run": True,
            "command": cmd,
            "encrypt": do_encrypt,
            "local_only": local_only,
            "target_file": str(raw_dump) + (".enc" if do_encrypt else ""),
        }

    subprocess.run(cmd, env=env, check=True, capture_output=True)
    if verify_restore:
        verify_dump_restore(raw_dump, conn_info)

    artifact = encrypt_backup_file(raw_dump) if do_encrypt else raw_dump
    if do_encrypt and raw_dump.exists():
        raw_dump.unlink()

    deleted_keys: List[str] = []
    s3_key: Optional[str] = None
    if not local_only:
        bucket = (getattr(settings, "S3_BACKUP_BUCKET", "") or "").strip()
        if not bucket:
            raise RuntimeError("S3_BACKUP_BUCKET is not configured (use --local-only for local backup)")
        prefix = (getattr(settings, "S3_BACKUP_PREFIX", "prisonbot/pg-backups") or "prisonbot/pg-backups").strip("/")
        s3_key = f"{prefix}/{artifact.name}" if prefix else artifact.name
        cli = _build_s3_client(s3_client)
        cli.upload_file(str(artifact), bucket, s3_key)
        retention_days = int(getattr(settings, "S3_BACKUP_RETENTION_DAYS", 14) or 14)
        deleted_keys = apply_s3_retention(cli, bucket, prefix, retention_days, dry_run=False)

    if not output_dir and not local_only:
        shutil.rmtree(work_dir, ignore_errors=True)

    return {
        "dry_run": False,
        "artifact": str(artifact),
        "encrypted": do_encrypt,
        "s3_key": s3_key,
        "deleted_old_keys": deleted_keys,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="PrisonBot PostgreSQL off-site S3 backup tool.")
    parser.add_argument("--dry-run", action="store_true", help="Print planned actions without running pg_dump/upload")
    parser.add_argument("--local-only", action="store_true", help="Create local backup without uploading to S3")
    parser.add_argument("--output-dir", default=None, help="Directory for local backup artifact")
    parser.add_argument("--verify-restore", action="store_true", help="Verify dump by restoring into temporary DB")
    parser.add_argument("--list", action="store_true", help="List existing backups in S3")
    parser.add_argument("--decrypt", default=None, help="Decrypt an .enc backup file locally")
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")

    if args.decrypt:
        out = decrypt_backup_file(Path(args.decrypt))
        print(f"Decrypted to: {out}")
        return 0

    if args.list:
        for item in list_s3_backups():
            print(f"{item['LastModified']} | {item['Size']} bytes | {item['Key']}")
        return 0

    res = run_backup(
        output_dir=Path(args.output_dir) if args.output_dir else None,
        local_only=args.local_only,
        dry_run=args.dry_run,
        verify_restore=args.verify_restore,
    )
    print(f"Backup finished: {res}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
