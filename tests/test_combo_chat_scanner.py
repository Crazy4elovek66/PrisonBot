from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from sqlalchemy import select

from client.api.combo import calculate_combo_cost_rubles
from core.database import get_session, init_db
from core.db.combo_repo import (
    MSK_TZ,
    current_msk_date,
    get_daily_combos,
    purge_old_daily_combos,
    recompute_combo_consensus,
    record_combo_report,
    upsert_daily_combo,
)
from core.models import DailyComboReport
from telegram.combo_chat_scanner import (
    _LAST_SEEN_STATE,
    parse_combo_message_text,
    scan_combo_chat_today,
)
from tests._db_helpers import create_test_pg_engine, dispose_test_pg_engine


def test_parse_real_kapterka_chirurg_avtoritetny_and_synonyms():
    """Парсинг реального формата 'Хирург Авторитетный' (19 шагов) и всех синонимов ударов."""
    text = (
        "Хирург Авторитетный\n"
        "1.глаза\n"
        "2.пах\n"
        "3.ухо\n"
        "4.пыром в солнышко\n"
        "5.отрава\n"
        "6.нож\n"
        "7.ствол\n"
        "8.в грудь\n"
        "9.коленом в ухо\n"
        "10.в глаза\n"
        "11.яд\n"
        "12.самопал\n"
        "13.финка\n"
        "14.пах\n"
        "15.грудь\n"
        "16.ухо\n"
        "17.глаз\n"
        "18.ядом\n"
        "19.ножом"
    )
    parsed = parse_combo_message_text(text)
    assert parsed is not None
    assert parsed["boss_id"] == 8
    assert parsed["boss_name"] == "Хирург"
    assert parsed["combo_mode"] == "avtoritetny"
    assert len(parsed["sequence"]) == 19
    assert parsed["sequence"][:7] == [
        "pokeEyes",
        "kickBalls",
        "kneeEar",
        "punchChest",
        "poison",
        "knife",
        "gunshot",
    ]
    cost = calculate_combo_cost_rubles(parsed["sequence"])
    assert cost["total_rubles"] > 0


def test_parse_combo_reply_context_and_garbage_filtering():
    """Поддержка reply-контекста и строгая фильтрация вопросов/ошибок нумерации."""
    # Reply на вопрос без заголовка в самом ответе
    reply_msg = "1. яд\n2. финка\n3. пах\n4. глаза\n5. ухо\n6. самопал\n7. грудь\n8. яд\n9. нож\n10. пах\n11. глаза\n12. ухо\n13. грудь\n14. яд\n15. финка\n16. самопал\n17. пах\n18. ухо\n19. глаза\n20. яд\n21. нож\n22. грудь\n23. пах\n24. ухо\n25. яд"
    parsed = parse_combo_message_text(reply_msg, reply_text="Бандяк авто есть?")
    assert parsed is not None
    assert parsed["boss_id"] == 21
    assert parsed["combo_mode"] == "avtoritetny"

    # Вопрос отбрасывается
    assert parse_combo_message_text("хирург авто есть?") is None
    assert parse_combo_message_text("скиньте шайбу блат?") is None
    # Пустое/без текста
    assert parse_combo_message_text("") is None
    assert parse_combo_message_text(None) is None
    # Дырка в нумерации (1, 2, 4) -> отбрасывается
    bad_num = "Шайба блат\n1. яд\n2. пах\n4. ухо\n5. глаз\n6. грудь"
    assert parse_combo_message_text(bad_num) is None
    # Неизвестный шаг в списке -> отбрасывается
    bad_word = "Шайба блат\n1. яд\n2. пах\n3. абракадабра\n4. глаз\n5. грудь"
    assert parse_combo_message_text(bad_word) is None


@pytest.mark.asyncio
async def test_combo_consensus_quorum_conflict_and_solved_live_lock():
    """Кворум: 1 автор -> unverified, дубль от того же автора -> 1, 2-й автор -> verified, конфликт 1v1 -> 2v1, solved_live защищен."""
    engine = await create_test_pg_engine()
    await init_db(engine)
    try:
        day = current_msk_date()
        seq_a = ["poison", "knife", "gunshot", "punchChest", "kickBalls"] * 2
        seq_b = ["knife", "poison", "gunshot", "pokeEyes", "kneeEar"] * 2

        # 1) Первый автор -> unverified, confirmations=1
        await record_combo_report(engine, day_msk=day, boss_id=5, combo_mode="pacansky", sender_id=101, sender_name="u1", message_id=1, sequence=seq_a)
        res1 = await recompute_combo_consensus(engine, day_msk=day, boss_id=5, combo_mode="pacansky", boss_name="Шайба")
        assert res1["verification_status"] == "unverified"
        assert res1["confirmations_count"] == 1
        assert res1["sequence"] == seq_a

        # 2) Повтор от того же автора 101 не увеличивает confirmations_count
        await record_combo_report(engine, day_msk=day, boss_id=5, combo_mode="pacansky", sender_id=101, sender_name="u1", message_id=2, sequence=seq_a)
        res_dup = await recompute_combo_consensus(engine, day_msk=day, boss_id=5, combo_mode="pacansky", boss_name="Шайба")
        assert res_dup["confirmations_count"] == 1
        assert res_dup["verification_status"] == "unverified"

        # 3) Второй независимый автор с другим вариантом (1 vs 1) -> conflict
        t_later = datetime.now(timezone.utc) + timedelta(seconds=10)
        await record_combo_report(engine, day_msk=day, boss_id=5, combo_mode="pacansky", sender_id=202, sender_name="u2", message_id=3, sequence=seq_b, reported_at=t_later)
        res_tie = await recompute_combo_consensus(engine, day_msk=day, boss_id=5, combo_mode="pacansky", boss_name="Шайба")
        assert res_tie["verification_status"] == "conflict"
        assert res_tie["conflict_variants_count"] == 2

        # 4) Третий автор подтверждает seq_b (2 vs 1) -> verified + seq_b побеждает
        t_later2 = t_later + timedelta(seconds=10)
        await record_combo_report(engine, day_msk=day, boss_id=5, combo_mode="pacansky", sender_id=303, sender_name="u3", message_id=4, sequence=seq_b, reported_at=t_later2)
        res_win = await recompute_combo_consensus(engine, day_msk=day, boss_id=5, combo_mode="pacansky", boss_name="Шайба")
        assert res_win["verification_status"] == "verified"
        assert res_win["confirmations_count"] == 2
        assert res_win["sequence"] == seq_b

        # 5) solved_live нельзя перезаписать отчетами из чата
        await upsert_daily_combo(
            engine,
            day_msk=day,
            boss_id=6,
            boss_name="Бурят",
            combo_mode="blotnoy",
            sequence=seq_a,
            rewards={},
            cost_rubles=100,
            cost_breakdown={},
            source="solved_live",
        )
        await record_combo_report(engine, day_msk=day, boss_id=6, combo_mode="blotnoy", sender_id=101, sender_name="u1", message_id=5, sequence=seq_b)
        await record_combo_report(engine, day_msk=day, boss_id=6, combo_mode="blotnoy", sender_id=202, sender_name="u2", message_id=6, sequence=seq_b)
        res_live = await recompute_combo_consensus(engine, day_msk=day, boss_id=6, combo_mode="blotnoy", boss_name="Бурят")
        assert res_live["verification_status"] == "solved_live"
        assert res_live["sequence"] == seq_a

        # 6) Суточная очистка удаляет вчерашние строки из обеих таблиц
        yesterday = (datetime.now(MSK_TZ) - timedelta(days=1)).strftime("%Y-%m-%d")
        await upsert_daily_combo(
            engine,
            day_msk=yesterday,
            boss_id=8,
            boss_name="Хирург",
            combo_mode="pacansky",
            sequence=seq_a,
            rewards={},
            cost_rubles=50,
            cost_breakdown={},
            source="community",
        )
        await record_combo_report(engine, day_msk=yesterday, boss_id=8, combo_mode="pacansky", sender_id=101, sender_name="u1", message_id=7, sequence=seq_a)
        purged = await purge_old_daily_combos(engine, today_msk=day)
        assert purged >= 2
        async with get_session(engine) as session:
            left = (await session.execute(select(DailyComboReport).where(DailyComboReport.day_msk == yesterday))).scalars().all()
            assert left == []
    finally:
        await dispose_test_pg_engine(engine)


@pytest.mark.asyncio
async def test_scan_combo_chat_today_filters_yesterday_msk_and_parses_today(tmp_path, monkeypatch):
    """Сканер читает только сообщения за сегодня (>= 00:00 МСК) и останавливается на вчерашнем."""
    engine = await create_test_pg_engine()
    await init_db(engine)
    sess_file = tmp_path / "user_session.session"
    sess_file.write_bytes(b"sqlite_placeholder")

    _LAST_SEEN_STATE["day_msk"] = ""
    _LAST_SEEN_STATE["last_msg_id"] = 0

    now_msk = datetime.now(MSK_TZ)
    today_msg_dt = now_msk.replace(hour=1, minute=0, second=0, microsecond=0).astimezone(timezone.utc)
    yesterday_msg_dt = (now_msk - timedelta(days=1)).replace(hour=23, minute=59, second=59, microsecond=0).astimezone(timezone.utc)

    msg_today = SimpleNamespace(
        id=500,
        date=today_msg_dt,
        sender_id=777,
        reply_to_msg_id=29540,
        message="Шайба Пацанский\n1.яд\n2.яд\n3.самопал\n4.финка\n5.пах\n6.глаз\n7.ухо\n8.грудь\n9.яд\n10.финка",
        get_sender=AsyncMock(return_value=SimpleNamespace(username="kapterka_user")),
    )
    msg_yesterday = SimpleNamespace(
        id=499,
        date=yesterday_msg_dt,
        sender_id=888,
        reply_to_msg_id=29540,
        message="Бурят Пацанский\n1.яд\n2.яд\n3.самопал\n4.финка\n5.пах\n6.глаз\n7.ухо\n8.грудь\n9.яд\n10.финка",
        get_sender=AsyncMock(return_value=SimpleNamespace(username="old_user")),
    )

    async def fake_iter_messages(entity, reply_to=None, limit=120):
        yield msg_today
        yield msg_yesterday

    fake_client = MagicMock()
    fake_client.connect = AsyncMock()
    fake_client.is_user_authorized = AsyncMock(return_value=True)
    fake_client.get_entity = AsyncMock(return_value="kapterka_entity")
    fake_client.iter_messages = fake_iter_messages
    fake_client.disconnect = AsyncMock()

    monkeypatch.setattr("telegram.combo_chat_scanner._get_candidate_session_records", AsyncMock(return_value=[(30, str(sess_file), None)]))
    monkeypatch.setattr("telegram.combo_chat_scanner.get_telegram_client", lambda *a, **kw: fake_client)
    monkeypatch.setattr("telegram.combo_chat_scanner.safe_disconnect_client", AsyncMock())

    try:
        res = await scan_combo_chat_today(engine, force=True)
        assert res["success"] is True
        assert res["parsed_reports"] == 1

        rows = await get_daily_combos(engine, day_msk=current_msk_date())
        shayba = next((r for r in rows if r["boss_id"] == 5 and r["combo_mode"] == "pacansky"), None)
        buryat = next((r for r in rows if r["boss_id"] == 6 and r["combo_mode"] == "pacansky"), None)
        assert shayba is not None and shayba["is_solved"] is True
        assert shayba["verification_status"] == "unverified"
        assert buryat is None
    finally:
        await dispose_test_pg_engine(engine)


@pytest.mark.asyncio
async def test_scan_combo_chat_today_resolves_entity_via_get_dialogs_fallback(tmp_path, monkeypatch):
    """Если get_entity(-1002781727919) падает с ValueError, сканер прогревает get_dialogs() и находит чат."""
    engine = await create_test_pg_engine()
    await init_db(engine)
    sess_file = tmp_path / "user_session.session"
    sess_file.write_bytes(b"sqlite_placeholder")

    _LAST_SEEN_STATE["day_msk"] = ""
    _LAST_SEEN_STATE["last_msg_id"] = 0

    now_msk = datetime.now(MSK_TZ)
    today_msg_dt = now_msk.replace(hour=2, minute=0, second=0, microsecond=0).astimezone(timezone.utc)
    msg_today = SimpleNamespace(
        id=600,
        date=today_msg_dt,
        sender_id=999,
        reply_to_msg_id=29540,
        message="Шайба Пацанский\n1.яд\n2.яд\n3.самопал\n4.финка\n5.пах\n6.глаз\n7.ухо\n8.грудь\n9.яд\n10.финка",
        get_sender=AsyncMock(return_value=SimpleNamespace(username="kapterka_helper")),
    )

    async def fake_iter_messages(entity, reply_to=None, limit=120):
        assert entity == "kapterka_dlg_entity"
        yield msg_today

    fake_client = MagicMock()
    fake_client.connect = AsyncMock()
    fake_client.is_user_authorized = AsyncMock(return_value=True)
    fake_client.get_entity = AsyncMock(side_effect=ValueError("Could not find the input entity"))
    fake_client.get_dialogs = AsyncMock(
        return_value=[SimpleNamespace(id=-1002781727919, entity="kapterka_dlg_entity")]
    )
    fake_client.iter_messages = fake_iter_messages
    fake_client.disconnect = AsyncMock()

    monkeypatch.setattr("telegram.combo_chat_scanner._get_candidate_session_records", AsyncMock(return_value=[(30, str(sess_file), None)]))
    monkeypatch.setattr("telegram.combo_chat_scanner.get_telegram_client", lambda *a, **kw: fake_client)
    monkeypatch.setattr("telegram.combo_chat_scanner.safe_disconnect_client", AsyncMock())

    try:
        res = await scan_combo_chat_today(engine, force=True)
        assert res["success"] is True
        assert res["chat_status"] == "ok"
        assert res["scanned_messages"] == 1
        assert res["parsed_reports"] == 1
        fake_client.get_dialogs.assert_awaited_once()
    finally:
        await dispose_test_pg_engine(engine)


@pytest.mark.asyncio
async def test_resolve_session_file_path_without_extension_and_storage_sessions(tmp_path, monkeypatch):
    """Резолвер находит storage/user_session.session по пути storage/user_session, storage/sessions/ и возвращает no_session при отсутствии."""
    from pathlib import Path
    import telegram.combo_chat_scanner as scanner_mod

    storage_dir = tmp_path / "storage"
    sessions_dir = storage_dir / "sessions"
    sessions_dir.mkdir(parents=True)
    user_sess = storage_dir / "user_session.session"
    user_sess.write_bytes(b"sqlite_placeholder")

    monkeypatch.setattr(scanner_mod, "_PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(scanner_mod.settings, "TG_SESSION_PATH", "storage/user_session")

    engine = await create_test_pg_engine()
    await init_db(engine)
    try:
        resolved = await scanner_mod._resolve_account1_session_path(engine)
        assert Path(resolved).resolve() == user_sess.resolve()

        # Удаляем storage/user_session.session, создаем storage/sessions/acc_1.session
        user_sess.unlink()
        acc1_sess = sessions_dir / "acc_1.session"
        acc1_sess.write_bytes(b"sqlite_placeholder")
        resolved_acc1 = await scanner_mod._resolve_account1_session_path(engine)
        assert Path(resolved_acc1).resolve() == acc1_sess.resolve()

        # Удаляем оба файла -> scan_combo_chat_today возвращает chat_status == "no_session"
        acc1_sess.unlink()
        res_missing = await scan_combo_chat_today(engine, force=True)
        assert res_missing["success"] is False
        assert res_missing["chat_status"] == "no_session"
    finally:
        await dispose_test_pg_engine(engine)


@pytest.mark.asyncio
async def test_scan_combo_chat_today_supports_string_session(monkeypatch):
    """При наличии StringSession у аккаунта #1 сканер подключается через session_string без файла на диске."""
    engine = await create_test_pg_engine()
    await init_db(engine)
    _LAST_SEEN_STATE["day_msk"] = ""
    _LAST_SEEN_STATE["last_msg_id"] = 0

    async def fake_iter_messages(entity, reply_to=None, limit=120):
        if False:
            yield None

    fake_client = MagicMock()
    fake_client.connect = AsyncMock()
    fake_client.is_user_authorized = AsyncMock(return_value=True)
    fake_client.get_entity = AsyncMock(return_value="kapterka_entity")
    fake_client.iter_messages = fake_iter_messages

    captured = {}

    def fake_get_client(session_path=None, session_string=None, **kwargs):
        captured["session_path"] = session_path
        captured["session_string"] = session_string
        return fake_client

    monkeypatch.setattr(
        "telegram.combo_chat_scanner._get_candidate_session_records",
        AsyncMock(return_value=[(30, None, "1BVtsOHoBuTestStringSession")]),
    )
    monkeypatch.setattr("telegram.combo_chat_scanner.get_telegram_client", fake_get_client)
    monkeypatch.setattr("telegram.combo_chat_scanner.safe_disconnect_client", AsyncMock())

    try:
        res = await scan_combo_chat_today(engine, force=True)
        assert res["success"] is True
        assert res["chat_status"] == "ok"
        assert captured["session_string"] == "1BVtsOHoBuTestStringSession"
    finally:
        await dispose_test_pg_engine(engine)


def test_parse_real_kapterka_shayba_with_indents_and_footer():
    """Реальное сообщение 'Шайба - Пацанский' с отступами и подвалом 'Разгадано участником' успешно парсится (18 руб.)."""
    from client.api.combo import calculate_combo_cost_rubles

    msg_text = (
        "Шайба - Пацанский\n\n"
        "  1.  Пах\n"
        "  2.  Грудь\n"
        "  3.  Глаз\n"
        "  4.  Колено\n"
        "  5.  Грудь\n"
        "  6.  Глаз\n"
        "  7.  Колено\n"
        "  8.  Пах\n"
        "  9.  Глаз\n"
        "  10.  Колено\n\n"
        "Разгадано участником:\n"
        "9000000000087115\n"
        "БП|SUETA"
    )
    parsed = parse_combo_message_text(msg_text)
    assert parsed is not None
    assert parsed["boss_id"] == 5
    assert parsed["combo_mode"] == "pacansky"
    assert parsed["sequence"] == [
        "kickBalls",
        "punchChest",
        "pokeEyes",
        "kneeEar",
        "punchChest",
        "pokeEyes",
        "kneeEar",
        "kickBalls",
        "pokeEyes",
        "kneeEar",
    ]
    cost = calculate_combo_cost_rubles(parsed["sequence"])
    assert cost["total_rubles"] == 18


def test_parse_combo_footer_variations_headers_and_strict_rejects():
    """Поддерживаются вариации подписей/разделителей заголовка, но битые шаги и дырки в нумерации отклоняются."""
    for header in ("Шайба — Пацанский", "Шайба: Пацанский", "Шайба / Пац"):
        for footer in ("Проверено, работает", "Спасибо @helper_user\nБригада TOP", "🔥 рабочее"):
            txt = (
                f"{header}\n\n"
                "1. Яд\n2. Пах\n3. Грудь\n4. Глаз\n5. Колено\n"
                "6. Пах\n7. Грудь\n8. Глаз\n9. Колено\n10. Финка\n\n"
                f"{footer}"
            )
            res = parse_combo_message_text(txt)
            assert res is not None and res["boss_id"] == 5 and len(res["sequence"]) == 10

    # Неизвестное слово внутри нумерованной строки -> None
    bad_step = (
        "Шайба - Пацанский\n"
        "1. Пах\n2. Грудь\n3. Глаз\n4. непонятноеслово\n5. Грудь\n"
        "6. Глаз\n7. Колено\n8. Пах\n9. Глаз\n10. Колено"
    )
    assert parse_combo_message_text(bad_step) is None

    # Дырка в нумерации (1, 2, 3, 5, 6) -> None
    broken_nums = (
        "Шайба - Пацанский\n"
        "1. Пах\n2. Грудь\n3. Глаз\n5. Колено\n6. Грудь"
    )
    assert parse_combo_message_text(broken_nums) is None

    # Вопрос -> None
    assert parse_combo_message_text("Шайба пацанский есть?") is None


from pathlib import Path
from telegram import combo_chat_scanner as scanner
from client.api.boss import BossAPI
from client.api.player import PlayerAPI
from client.auth_provider import AuthProvider
from client.http_client import GameHttpClient
from core.db.combo_repo import save_auto_combo_settings
from core.feature_flags import invalidate_feature_flags_cache, save_feature_flags_config
from core.models import Account, BotConfig, SessionData
from tests._db_helpers import ensure_test_account
from tests.sandbox import FakePrisonGameServer, make_mock_jwt
from workers.boss_worker import BossWorker

class _ScannerTestMsg:
    def __init__(
        self,
        msg_id: int,
        text: str,
        *,
        sender_id: int = 777001,
        sender_name: str = "combo_helper",
        date: datetime | None = None,
        edit_date: datetime | None = None,
        raw_text_only: bool = False,
    ) -> None:
        self.id = msg_id
        self.message = None if raw_text_only else text
        self.raw_text = text
        self.sender_id = sender_id
        self._sender_name = sender_name
        self.date = date or datetime.now(timezone.utc)
        self.edit_date = edit_date
        self.reply_to_msg_id = None

    async def get_sender(self):
        return SimpleNamespace(username=self._sender_name, first_name=self._sender_name, last_name=None)


class _ScannerTestCli:
    def __init__(self, messages, *, authorized: bool = True, fail_connect: bool = False) -> None:
        self._messages = messages
        self._authorized = authorized
        self._fail_connect = fail_connect
        self._connected = False

    def is_connected(self) -> bool:
        return self._connected

    async def connect(self) -> None:
        if self._fail_connect:
            raise RuntimeError("Network disconnect")
        self._connected = True

    async def is_user_authorized(self) -> bool:
        return self._authorized

    async def get_entity(self, chat_id: int):
        return SimpleNamespace(id=chat_id, title="КАПТЕРКА")

    async def get_dialogs(self, limit: int = 300):
        return []

    async def iter_messages(self, entity, reply_to=None, limit: int = 120):
        for m in self._messages:
            yield m

    async def disconnect(self) -> None:
        self._connected = False


def _reset_scanner_v2_state() -> None:
    scanner._LAST_SEEN_STATE["day_msk"] = ""
    scanner._LAST_SEEN_STATE["last_msg_id"] = 0
    scanner._LAST_SEEN_STATE["msg_fingerprints"] = {}
    scanner._LAST_SEEN_STATE["flood_wait_until"] = 0.0


@pytest.mark.asyncio
async def test_scanner_handles_edited_messages_media_caption_and_multi_combo(monkeypatch, tmp_path: Path):
    """Отредактированные посты (msg_id <= last_msg_id), подписи к медиа и мульти-комбо посты корректно обновляют БД."""
    _reset_scanner_v2_state()
    sess1 = tmp_path / "acc_1.session"
    sess1.write_text("dummy", encoding="utf-8")

    engine = await create_test_pg_engine()
    await init_db(engine)
    await ensure_test_account(engine, 30)
    async with get_session(engine) as session:
        acc = await session.get(Account, 30)
        acc.session_name = str(sess1)
        await session.commit()

    now_utc = datetime.now(timezone.utc)
    msg_template = _ScannerTestMsg(101, "Сегодня ищем комбо...", date=now_utc)
    fake_cli = _ScannerTestCli([msg_template])
    monkeypatch.setattr(scanner, "get_telegram_client", lambda *a, **kw: fake_cli)
    monkeypatch.setattr(scanner, "safe_disconnect_client", AsyncMock())

    try:
        res1 = await scanner.scan_combo_chat_today(engine)
        assert res1["success"] is True
        assert res1["updated_combos"] == 0
        assert scanner._LAST_SEEN_STATE["last_msg_id"] == 101

        # Тот же пост (msg_id=101) отредактирован и содержит 2 комбо (Пацанский = 10 шагов) + эмодзи + raw_text
        edited_text = (
            "Хирург Пацанский\n"
            "1. 👊 Пыр\n"
            "2. ☠️ Яд\n"
            "3. 🔪 Финка\n"
            "4. Самопал\n"
            "5. Яд\n"
            "6. Финка\n"
            "7. Самопал\n"
            "8. Яд\n"
            "9. Финка\n"
            "10. Пыр\n\n"
            "Шайба Пацанский\n"
            "1. Колено\n"
            "2. Яд\n"
            "3. Финка\n"
            "4. Самопал\n"
            "5. Яд\n"
            "6. Финка\n"
            "7. Самопал\n"
            "8. Яд\n"
            "9. Финка\n"
            "10. Колено"
        )
        msg_edited = _ScannerTestMsg(
            101,
            edited_text,
            date=now_utc,
            edit_date=now_utc + timedelta(seconds=30),
            raw_text_only=True,
        )
        fake_cli._messages = [msg_edited]

        res2 = await scanner.scan_combo_chat_today(engine)
        assert res2["success"] is True
        assert res2["parsed_reports"] == 2
        assert res2["updated_combos"] == 2

        combos = await get_daily_combos(engine, day_msk=current_msk_date())
        keys = {(int(c["boss_id"]), str(c["combo_mode"])) for c in combos}
        assert (8, "pacansky") in keys
        assert (5, "pacansky") in keys

        # Повторный скан без изменений -> идемпотентность
        res3 = await scanner.scan_combo_chat_today(engine)
        assert res3["success"] is True
        assert res3["scanned_messages"] == 0
        assert res3["updated_combos"] == 0
    finally:
        _reset_scanner_v2_state()
        await dispose_test_pg_engine(engine)


@pytest.mark.asyncio
async def test_scanner_recovers_from_flood_wait_and_session_fallback(monkeypatch, tmp_path: Path):
    """При FloodWaitError на сервисном аккаунте #30 сканер выставляет cooldown, не пробивается force=True и восстанавливается после cooldown."""
    _reset_scanner_v2_state()
    sess30 = tmp_path / "service_30.session"
    sess30.write_text("dummy30", encoding="utf-8")

    engine = await create_test_pg_engine()
    await init_db(engine)
    await ensure_test_account(engine, 30)
    async with get_session(engine) as session:
        a30 = await session.get(Account, 30)
        a30.session_name = str(sess30)
        await session.commit()

    class _FloodWaitError(Exception):
        def __init__(self, seconds: int) -> None:
            self.seconds = seconds
            super().__init__(f"FloodWait {seconds}s")

    _FloodWaitError.__name__ = "FloodWaitError"

    good_msg = _ScannerTestMsg(
        205,
        "Шайба Пацанский\n1. Пыр\n2. Яд\n3. Финка\n4. Самопал\n5. Яд\n6. Финка\n7. Самопал\n8. Яд\n9. Финка\n10. Пыр",
    )
    raise_flood = True

    class _FloodThenGoodClient(_ScannerTestCli):
        async def get_entity(self, chat_id: int):
            nonlocal raise_flood
            if raise_flood:
                raise_flood = False
                raise _FloodWaitError(10)
            return await super().get_entity(chat_id)

    flood_cli = _FloodThenGoodClient([good_msg], authorized=True)

    monkeypatch.setattr(scanner, "get_telegram_client", lambda *a, **kw: flood_cli)
    monkeypatch.setattr(scanner, "safe_disconnect_client", AsyncMock())

    try:
        r1 = await scanner.scan_combo_chat_today(engine)
        assert r1["chat_status"] == "flood_wait"
        assert r1["session_account_id"] == 30

        # force=True не пробивает активный FloodWait
        r_cd = await scanner.scan_combo_chat_today(engine, force=True)
        assert r_cd["chat_status"] == "flood_wait"
        assert r_cd["reason"] == "flood_wait_cooldown"

        # После истечения cooldown сканер успешно восстанавливается
        scanner._LAST_SEEN_STATE["flood_wait_until"] = 0.0
        r2 = await scanner.scan_combo_chat_today(engine, force=True)
        assert r2["success"] is True
        assert r2["chat_status"] == "ok"
        assert r2["updated_combos"] == 1
    finally:
        _reset_scanner_v2_state()
        await dispose_test_pg_engine(engine)


@pytest.mark.asyncio
async def test_scheduler_combo_sync_isolates_game_sync_failure(monkeypatch):
    """Падение sync_daily_combos_from_game не блокирует запуск scan_combo_chat_today в планировщике."""
    from apscheduler.schedulers.asyncio import AsyncIOScheduler
    import client.api.combo as combo_api_mod
    from core.scheduler import register_global_combo_sync_job

    scan_called = 0

    async def _boom(*a, **kw):
        raise RuntimeError("game sync failed")

    async def _fake_scan(eng):
        nonlocal scan_called
        scan_called += 1
        return {"success": True}

    monkeypatch.setattr(combo_api_mod, "sync_daily_combos_from_game", _boom)
    monkeypatch.setattr(scanner, "scan_combo_chat_today", _fake_scan)

    sched = AsyncIOScheduler()
    poll_id = "global_daily_combo_poll"
    register_global_combo_sync_job(sched, object())
    job = sched.get_job(poll_id)
    assert job is not None
    await job.func()
    assert scan_called == 1


@pytest.mark.asyncio
async def test_e2e_scanner_to_postgres_to_auto_combo_worker_in_sandbox(game_sandbox: FakePrisonGameServer, monkeypatch, tmp_path: Path):
    """E2E: Автосканер сохраняет комбо в PostgreSQL -> BossWorker в game_sandbox сразу видит его и пробивает."""
    _reset_scanner_v2_state()
    sess1 = tmp_path / "e2e_1.session"
    sess1.write_text("dummy", encoding="utf-8")

    engine = await create_test_pg_engine()
    await init_db(engine)
    invalidate_feature_flags_cache()
    await save_feature_flags_config(beta_testers=["crazy4elovek"], feature_overrides={}, engine=engine)

    st = game_sandbox.add_account(1, rubles=500, weapons={"poison": 5, "gunshot": 5, "knife": 5})
    secret_seq = ["punchChest", "poison", "knife", "gunshot", "poison", "knife", "gunshot", "poison", "knife", "punchChest"]
    game_sandbox.secret_combos[(8, "pacansky")] = list(secret_seq)

    await ensure_test_account(engine, 1)
    await ensure_test_account(engine, 30)
    async with get_session(engine) as session:
        acc = await session.get(Account, 1)
        acc.owner_username = "crazy4elovek"
        acc30 = await session.get(Account, 30)
        acc30.session_name = str(sess1)
        session.add(SessionData(account_id=1, access_token=make_mock_jwt(1), refresh_token="ref_sc_1"))
        session.add(BotConfig(account_id=1, auto_boss_enabled=True, boss_auto_melee=True, boss_targets=[]))
        await session.commit()

    await save_auto_combo_settings(
        engine,
        1,
        {"enabled": True, "targets": [{"boss_id": 8, "quotas": {"pacansky": 1, "blotnoy": 0, "avtoritetny": 0}}]},
    )

    client = game_sandbox.create_http_client(1)
    auth = AuthProvider(account_id=1, http_client=client, db_engine=engine)
    http_cli = GameHttpClient(auth_provider=auth, custom_client=client, base_url="https://oldprison-prod.luckygem.online")
    worker = BossWorker(
        account_id=1,
        boss_api=BossAPI(http_client=http_cli),
        player_api=PlayerAPI(http_client=http_cli),
        db_engine=engine,
        enable_jitter=False,
    )

    try:
        # 1. До появления комбо в чате BossWorker не призывает Хирурга
        await worker.run_cycle()
        assert st.start_log == []

        # 2. Автосканер получает сообщение с комбо Хирурга (Пацанский, 10 шагов) и пишет в PostgreSQL
        msg = _ScannerTestMsg(
            301,
            "Хирург Пацанский\n1. Пыр\n2. Яд\n3. Финка\n4. Самопал\n5. Яд\n6. Финка\n7. Самопал\n8. Яд\n9. Финка\n10. Пыр",
        )
        monkeypatch.setattr(scanner, "get_telegram_client", lambda *a, **kw: _ScannerTestCli([msg]))
        monkeypatch.setattr(scanner, "safe_disconnect_client", AsyncMock())
        scan_res = await scanner.scan_combo_chat_today(engine)
        assert scan_res["updated_combos"] == 1

        # 3. На следующем тике BossWorker видит комбо из БД и пробивает его в game_sandbox
        worker.invalidate_bootstrap_cache()
        worker.api._bootstrap_cache = None
        worker.api._bootstrap_cache_ts = 0.0
        await worker.run_cycle()

        assert len(st.start_log) == 1
        assert st.start_log[0]["bossId"] == 8
        assert st.start_log[0]["comboMode"] == "pacansky"
        assert [h["weapon"] for h in st.hit_log[:10]] == secret_seq
        assert st.session["comboCompleted"] is True
    finally:
        _reset_scanner_v2_state()
        await client.aclose()
        invalidate_feature_flags_cache()
        await dispose_test_pg_engine(engine)


def test_parse_combo_tolerant_numbering_emoji_and_headers():
    """Парсер комбо устойчив к эмодзи-цифрам, заголовкам с числами и мелким опечаткам нумерации."""
    # 1. Эмодзи-цифры + заголовок с датой/числом
    msg_emoji = (
        "14.12 Хирург авторитетный:\n"
        "1️⃣ Пыр\n2️⃣ Яд\n3️⃣ Финка\n4️⃣ Самопал\n5️⃣ Пах\n"
        "6️⃣ Глаза\n7️⃣ Колено\n8️⃣ Яд\n9️⃣ Финка\n10. Самопал\n"
        "11. Пыр\n12. Пах\n13. Глаза\n14. Колено\n15. Яд\n"
        "16. Финка\n17. Самопал\n18. Пыр\n19. Пах"
    )
    parsed_emoji, reason_emoji = scanner.parse_combo_message_with_reason(msg_emoji)
    assert reason_emoji is None
    assert parsed_emoji is not None
    assert parsed_emoji["boss_id"] == 8
    assert parsed_emoji["combo_mode"] == "avtoritetny"
    assert len(parsed_emoji["sequence"]) == 19

    # 2. Заголовок с номером '2. ...' + опечатка в списке (повтор 3 и пропуск 5)
    msg_typo = (
        "2. Шайба Пацанский\n"
        "1) Пыр\n2) Яд\n3) Финка\n3) Самопал\n5) Пах\n"
        "6) Глаза\n7) Колено\n8) Яд\n9) Финка\n10) Самопал"
    )
    parsed_typo, reason_typo = scanner.parse_combo_message_with_reason(msg_typo)
    assert reason_typo is None
    assert parsed_typo is not None
    assert parsed_typo["boss_id"] == 5
    assert parsed_typo["combo_mode"] == "pacansky"
    assert len(parsed_typo["sequence"]) == 10
