import json
from pathlib import Path
import pytest
from httpx import AsyncClient, ASGITransport

from fastapi import FastAPI
from core.version import classify_bump_level, compute_next_version, get_version_info, invalidate_version_cache
from scripts.bump_version import bump_version
from core.database import get_engine, init_db, get_session
from core.models import Account, BotConfig
from core.config import settings
from web.routes import api_router, bot_context
from tests._db_helpers import create_test_pg_engine, dispose_test_pg_engine, ensure_test_account


def test_classify_bump_level():
    assert classify_bump_level(["feat!: drop legacy api"]) == "major"
    assert classify_bump_level(["refactor: x\n\nBREAKING CHANGE: yes"]) == "major"
    assert classify_bump_level(["feat: add odin mode"]) == "minor"
    assert classify_bump_level(["add module"], changed_files=["workers/new_worker.py"]) == "minor"
    assert classify_bump_level(["fix: sprats icon fallback"]) == "patch"
    assert classify_bump_level(["style: css tweak"]) == "patch"
    assert classify_bump_level([], []) == "none"


def test_compute_next_version():
    assert compute_next_version({"major": 3, "minor": 0, "patch": 0}, "patch") == (3, 0, 1)
    assert compute_next_version({"major": 3, "minor": 0, "patch": 4}, "minor") == (3, 1, 0)
    assert compute_next_version({"major": 3, "minor": 1, "patch": 4}, "major") == (4, 0, 0)
    assert compute_next_version({"major": 3, "minor": 1, "patch": 4}, "none") == (3, 1, 4)


def test_bump_version_idempotent_on_same_sha(tmp_path: Path):
    vf = tmp_path / "version.json"
    vf.write_text(json.dumps({
        "version": "3.1.0",
        "major": 3,
        "minor": 1,
        "patch": 0,
        "build_number": 1,
        "git_sha": "abc1234",
        "deployed_at": "2026-11-29T00:00:00Z",
        "history": [],
    }), encoding="utf-8")
    invalidate_version_cache()

    res = bump_version(mode="auto", version_file=vf, head_sha_override="abc1234")
    assert res["version"] == "3.1.0"
    assert res["build_number"] == 1

    res2 = bump_version(
        mode="auto",
        version_file=vf,
        head_sha_override="def5678",
        commit_messages_override=["fix: tiny bug"],
        changed_files_override=["web/routes.py"],
    )
    assert res2["version"] == "3.1.1"
    assert res2["git_sha"] == "def5678"
    assert res2["build_number"] == 2
    assert len(res2["history"]) == 1


@pytest.mark.asyncio
async def test_api_version_and_state_app_version(tmp_path: Path, monkeypatch):
    db_file = tmp_path / "test_ver.db"
    engine = await create_test_pg_engine()
    await init_db(engine)
    async with get_session(engine) as session:
        acc = Account(id=1, phone="+79990000001", nickname="VerHero")
        session.add(acc)
        await session.flush()
        session.add(BotConfig(account_id=acc.id, is_paused=False))
        await session.commit()
    bot_context.db_engine = engine
    monkeypatch.setattr(settings, "WEB_ADMIN_TOKEN", "test_ver_token")

    test_app = FastAPI()
    test_app.include_router(api_router)
    transport = ASGITransport(app=test_app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        r_ver = await client.get("/api/v1/version", headers={"X-Admin-Token": "test_ver_token"})
        assert r_ver.status_code == 200
        assert "no-store" in r_ver.headers.get("cache-control", "")
        j_ver = r_ver.json()
        assert j_ver["success"] is True
        assert "version" in j_ver

        r_st = await client.get("/api/v1/state", headers={"X-Admin-Token": "test_ver_token"})
        assert r_st.status_code == 200
        j_st = r_st.json()
        assert "app_version" in j_st
        assert j_st["app_version"]["version"] == j_ver["version"]

    await dispose_test_pg_engine(engine)


def test_classify_added_vs_modified_files():
    # Правка существующего файла в workers/ без feat: -> patch
    assert classify_bump_level(["update worker"], changed_files=["workers/boss_worker.py"], added_files=[]) == "patch"
    # Добавление нового файла в workers/ -> minor
    assert classify_bump_level(["add module"], changed_files=["workers/new_w.py"], added_files=["workers/new_w.py"]) == "minor"


def test_get_version_info_runtime_priority(tmp_path: Path, monkeypatch):
    import core.version as ver_mod

    seed = tmp_path / "version.json"
    seed.write_text(json.dumps({"version": "3.1.0", "major": 3, "minor": 1, "patch": 0}), encoding="utf-8")
    rt = tmp_path / "storage" / "runtime_version.json"

    monkeypatch.setattr(ver_mod, "VERSION_FILE", seed)
    monkeypatch.setattr(ver_mod, "RUNTIME_VERSION_FILE", rt)
    invalidate_version_cache()

    assert get_version_info()["version"] == "3.1.0"

    rt.parent.mkdir(parents=True, exist_ok=True)
    rt.write_text(json.dumps({"version": "3.2.5", "major": 3, "minor": 2, "patch": 5}), encoding="utf-8")
    assert get_version_info()["version"] == "3.2.5"
    # seed не тронут
    assert json.loads(seed.read_text(encoding="utf-8"))["version"] == "3.1.0"


def test_ci_release_full_git_tag_lifecycle(tmp_path: Path):
    import subprocess
    from scripts.bump_version import ci_release

    repo = tmp_path / "repo"
    repo.mkdir()

    def git(*args):
        return subprocess.run(["git", *args], cwd=str(repo), capture_output=True, text=True, check=True)

    git("init")
    git("config", "user.name", "Test User")
    git("config", "user.email", "test@example.com")

    (repo / "version.json").write_text(json.dumps({
        "version": "3.1.0", "major": 3, "minor": 1, "patch": 0,
        "last_bump_type": "minor", "summary": "Initial 3.1.0", "history": []
    }), encoding="utf-8")
    (repo / "app.py").write_text("print(1)\n", encoding="utf-8")
    git("add", ".")
    git("commit", "-m", "chore: initial commit")

    gh_out = tmp_path / "gh_out.txt"

    # 1. Первый запуск без тегов -> 3.1.0, tag_needed=True
    r1 = ci_release(output_path=repo / "storage" / "runtime_version.json", github_output=gh_out, repo_dir=repo)
    assert r1["version"] == "3.1.0"
    assert r1["tag_needed"] is True
    assert r1["tag"] == "v3.1.0"
    assert (repo / "storage" / "runtime_version.json").exists()
    assert "tag_needed=true" in gh_out.read_text(encoding="utf-8")

    # Ставим тег v3.1.0 на этот коммит
    git("tag", "-a", "v3.1.0", "-m", "Release v3.1.0 (minor): Initial 3.1.0")

    # 2. Повторный запуск на том же коммите -> идемпотентность
    r2 = ci_release(output_path=repo / "storage" / "runtime_version.json", repo_dir=repo)
    assert r2["version"] == "3.1.0"
    assert r2["bump_type"] == "none"
    assert r2["tag_needed"] is False

    # 3. Новый коммит fix: -> 3.1.1 (patch)
    (repo / "app.py").write_text("print(2)\n", encoding="utf-8")
    git("add", "app.py")
    git("commit", "-m", "fix: поправил парсер дропа")
    r3 = ci_release(output_path=repo / "storage" / "runtime_version.json", repo_dir=repo)
    assert r3["version"] == "3.1.1"
    assert r3["bump_type"] == "patch"
    assert r3["tag_needed"] is True
    assert [h["version"] for h in r3["history"][:2]] == ["3.1.1", "3.1.0"]
    git("tag", "-a", "v3.1.1", "-m", f"Release v3.1.1 (patch): {r3['summary']}")

    # 4. Новый файл в workers/ без префикса feat: -> 3.2.0 (minor)
    (repo / "workers").mkdir()
    (repo / "workers" / "new_feature_worker.py").write_text("# worker\n", encoding="utf-8")
    git("add", "workers/new_feature_worker.py")
    git("commit", "-m", "add new feature worker")
    r4 = ci_release(output_path=repo / "storage" / "runtime_version.json", repo_dir=repo)
    assert r4["version"] == "3.2.0"
    assert r4["bump_type"] == "minor"
    assert r4["tag_needed"] is True
    git("tag", "-a", "v3.2.0", "-m", f"Release v3.2.0 (minor): {r4['summary']}")

    # 5. Коммит feat!: -> 4.0.0 (major)
    (repo / "app.py").write_text("print(3)\n", encoding="utf-8")
    git("add", "app.py")
    git("commit", "-m", "feat!: смена архитектуры")
    r5 = ci_release(output_path=repo / "storage" / "runtime_version.json", repo_dir=repo)
    assert r5["version"] == "4.0.0"
    assert r5["bump_type"] == "major"
    assert r5["tag_needed"] is True


def test_msk_version_date_and_humanize_summaries():
    from pathlib import Path
    import re
    import subprocess
    from core.version import format_version_date_msk, humanize_release_summary, KNOWN_RELEASE_SUMMARIES

    assert format_version_date_msk("2026-11-29T11:55:32Z") == "29.11.2026 14:55 МСК"
    assert "В одного" in KNOWN_RELEASE_SUMMARIES["3.1.0"]
    assert humanize_release_summary("auto: update task.md", version="3.1.2") == KNOWN_RELEASE_SUMMARIES["3.1.2"]
    rus = humanize_release_summary("fix: update boss_worker and app.js", changed_files=["workers/boss_worker.py", "web/static/app.js"])
    assert "боссами" in rus and "интерфейс" in rus

    from tests._frontend_helpers import read_all_frontend_js
    js = read_all_frontend_js()
    m_fmt = re.search(r"function formatVersionDateMsk\(isoString\)\s*\{[\s\S]*?\n\}", js)
    m_ver = re.search(r"function renderVersionChangelogModalHtml\(info\)\s*\{[\s\S]*?\n\}", js)
    assert m_fmt and m_ver
    script = f"""
const escapeHtml = (s) => String(s ?? '').replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;').replace(/"/g,'&quot;');
{m_fmt.group(0)}
{m_ver.group(0)}
const html = renderVersionChangelogModalHtml({{
  version: '3.2.2',
  last_bump_type: 'patch',
  git_sha: '9cb7b54',
  deployed_at: '2026-11-29T11:55:32Z',
  history: [{{ version: '3.2.2', type: 'patch', git_sha: '9cb7b54', date: '2026-11-29T11:55:32Z', summary: 'Обновление' }}],
}});
if (html.includes('Коммит:') || html.includes('Деплой:') || html.includes('#9cb7b54')) {{
  throw new Error('Legacy commit/deploy labels leaked: ' + html);
}}
if (!html.includes('Обновлено: 29.11.2026 14:55 МСК')) {{
  throw new Error('MSK date missing: ' + html);
}}
console.log('VERSION_MSK_MODAL_OK');
"""
    res = subprocess.run(["node"], input=script, capture_output=True, text=True, encoding="utf-8")
    assert res.returncode == 0, res.stderr
    assert "VERSION_MSK_MODAL_OK" in res.stdout


def test_parse_release_notes_meta_and_russian_classifier():
    from core.version import classify_bump_with_reason, parse_release_notes_meta

    lvl, clean = parse_release_notes_meta("<!-- bump: minor -->\n# Заголовок\nДобавлен новый режим.")
    assert lvl == "minor"
    assert "<!--" not in clean
    assert clean == "Добавлен новый режим."

    lvl_maj, clean_maj = parse_release_notes_meta("<!--  BUMP : MAJOR  -->\nГлобальное обновление")
    assert lvl_maj == "major"
    assert clean_maj == "Глобальное обновление"

    lvl_none, clean_none = parse_release_notes_meta("Просто текст\n<!-- обычный комментарий -->")
    assert lvl_none is None
    assert "<!--" not in clean_none

    # 1. Русский патч
    assert classify_bump_with_reason(
        ["Исправлено отображение таймера на главной"],
        changed_files=["web/static/app.js"],
        diff_stats={"web/static/app.js": (12, 8)},
    )[0] == "patch"

    # 2. Русский minor без feat:
    lvl2, rsn2 = classify_bump_with_reason(
        ["Добавлена поддержка нового режима боссов и примерка наград"],
        changed_files=["web/static/app.js", "web/routes.py"],
    )
    assert lvl2 == "minor"
    assert rsn2 == "ru_keywords_minor"

    lvl3, _ = classify_bump_with_reason(
        ["Обновлены игровые иконки, таймер зеленых спичек и дельты ресурсов"],
        changed_files=["web/static/app.js", "web/static/index.html", "web/static/styles.css", "workers/routine_worker.py", "web/routes.py"],
    )
    assert lvl3 == "minor"

    # 3. Русский major
    lvl4, rsn4 = classify_bump_with_reason(
        ["Глобальное обновление: полный редизайн интерфейса и новая архитектура"],
        changed_files=["web/static/app.js"],
    )
    assert lvl4 == "major"
    assert rsn4 == "ru_keywords_major"

    # 4. Комбинация fix + minor -> minor побеждает
    assert classify_bump_with_reason(
        ["Исправлены баги и добавлен новый фильтр друзей"],
        changed_files=["web/routes.py"],
    )[0] == "minor"

    # 5. Только тесты и доки -> всегда patch
    lvl5, rsn5 = classify_bump_with_reason(
        ["Добавлены тесты и документация"],
        changed_files=["tests/test_x.py", "docs/roadmap.md"],
        diff_stats={"tests/test_x.py": (400, 0), "docs/roadmap.md": (100, 0)},
    )
    assert lvl5 == "patch"
    assert rsn5 == "docs_and_tests_only"

    # 6. Перегенерация каталога +5000 строк не провоцирует major
    assert classify_bump_with_reason(
        ["Обновление справочника боссов"],
        changed_files=["storage/bosses_catalog.json"],
        diff_stats={"storage/bosses_catalog.json": (5000, 0)},
    )[0] == "patch"

    # 7. >= 3 новых ассетов -> minor (new_assets_added)
    lvl7, rsn7 = classify_bump_with_reason(
        ["Обновление пака"],
        changed_files=["web/static/assets/icons/a.webp", "web/static/assets/icons/b.webp", "web/static/assets/icons/c.webp"],
        added_files=["web/static/assets/icons/a.webp", "web/static/assets/icons/b.webp", "web/static/assets/icons/c.webp"],
    )
    assert lvl7 == "minor"
    assert rsn7 == "new_assets_added"

    # 8. Кросс-слойное изменение >= 200 строк с нейтральным коммитом -> minor (cross_layer_feature_scale)
    lvl8, rsn8 = classify_bump_with_reason(
        ["Обновление панели"],
        changed_files=["web/routes.py", "web/static/app.js", "web/static/styles.css", "core/database.py"],
        added_files=[],
        diff_stats={
            "web/routes.py": (80, 20),
            "web/static/app.js": (90, 30),
            "web/static/styles.css": (40, 10),
            "core/database.py": (30, 0),
        },
    )
    assert lvl8 == "minor"
    assert rsn8 == "cross_layer_feature_scale"

    # 9. Сверхмасштабная перестройка >= 15 файлов, >= 2000 строк, >= 4 домена -> major (diff_scale_major)
    many_files = [
        *[f"workers/w{i}.py" for i in range(4)],
        *[f"client/api/c{i}.py" for i in range(4)],
        *[f"core/m{i}.py" for i in range(4)],
        "web/routes.py",
        "web/static/app.js",
        "web/static/styles.css",
    ]
    lvl9, rsn9 = classify_bump_with_reason(
        ["Большое обновление"],
        changed_files=many_files,
        added_files=[],
        diff_stats={f: (150, 0) for f in many_files},
    )
    assert lvl9 == "major"
    assert rsn9 == "diff_scale_major"

    # 10. Явная метка в RELEASE_NOTES.md переопределяет эвристику
    assert classify_bump_with_reason(
        ["Добавлена новая функция"],
        changed_files=["web/routes.py"],
        release_notes="<!-- bump: patch -->\nМелкое уточнение",
    ) == ("patch", "explicit_release_notes_patch")
    assert classify_bump_with_reason(
        ["Мелкая правка"],
        changed_files=["web/routes.py"],
        release_notes="<!-- bump: major -->\nКрупный релиз",
    ) == ("major", "explicit_release_notes_major")


def test_ci_release_russian_commits_and_release_notes_tag(tmp_path: Path):
    import subprocess
    from scripts.bump_version import ci_release

    repo = tmp_path / "repo_ru"
    repo.mkdir()

    def git(*args):
        return subprocess.run(["git", *args], cwd=str(repo), capture_output=True, text=True, encoding="utf-8", check=True)

    git("init")
    git("config", "user.name", "Test User")
    git("config", "user.email", "test@example.com")

    (repo / "version.json").write_text(json.dumps({
        "version": "3.2.3", "major": 3, "minor": 2, "patch": 3,
        "last_bump_type": "patch", "summary": "База", "history": []
    }), encoding="utf-8")
    (repo / "web" / "static").mkdir(parents=True)
    (repo / "web" / "static" / "styles.css").write_text("body{}\n", encoding="utf-8")
    (repo / "web" / "static" / "app.js").write_text("console.log(1);\n", encoding="utf-8")
    (repo / "RELEASE_NOTES.md").write_text("<!-- bump: patch -->\nБазовый релиз\n", encoding="utf-8")
    git("add", ".")
    git("commit", "-m", "Инициализация")
    git("tag", "-a", "v3.2.3", "-m", "Release v3.2.3 (patch): Базовый релиз")

    gh_out = tmp_path / "gh_ru.txt"

    # 1. Русский коммит без feat: -> v3.3.0 (minor)
    (repo / "web" / "static" / "app.js").write_text("console.log(2);\n", encoding="utf-8")
    git("add", "web/static/app.js")
    git("commit", "-m", "Добавлена примерка наград из уведомлений")
    r1 = ci_release(output_path=repo / "storage" / "runtime_version.json", github_output=gh_out, repo_dir=repo)
    assert r1["version"] == "3.3.0"
    assert r1["bump_type"] == "minor"
    git("tag", "-a", "v3.3.0", "-m", f"Release v3.3.0 (minor): {r1['summary']}")

    # 2. Обновленный RELEASE_NOTES.md с <!-- bump: major --> -> v4.0.0, HTML-комментарий вырезан из summary
    (repo / "RELEASE_NOTES.md").write_text("<!-- bump: major -->\nГлобальное обновление интерфейса бота\n", encoding="utf-8")
    (repo / "web" / "static" / "app.js").write_text("console.log(3);\n", encoding="utf-8")
    git("add", ".")
    git("commit", "-m", "Обновление")
    r2 = ci_release(output_path=repo / "storage" / "runtime_version.json", github_output=gh_out, repo_dir=repo)
    assert r2["version"] == "4.0.0"
    assert r2["bump_type"] == "major"
    assert "<!--" not in r2["summary"]
    assert "Глобальное обновление интерфейса бота" in r2["summary"]
    rt_json = json.loads((repo / "storage" / "runtime_version.json").read_text(encoding="utf-8"))
    assert "<!--" not in rt_json["summary"]
    git("tag", "-a", "v4.0.0", "-m", f"Release v4.0.0 (major): {r2['summary']}")

    # 3. Коммит без изменения RELEASE_NOTES.md -> старая метка major игнорируется -> v4.0.1 (patch)
    (repo / "web" / "static" / "styles.css").write_text("body{margin:0;}\n", encoding="utf-8")
    git("add", "web/static/styles.css")
    git("commit", "-m", "Поправлен отступ кнопки в уведомлениях")
    r3 = ci_release(output_path=repo / "storage" / "runtime_version.json", github_output=gh_out, repo_dir=repo)
    assert r3["version"] == "4.0.1"
    assert r3["bump_type"] == "patch"


def test_compute_frontend_hash_scope(tmp_path: Path):
    """frontend_hash реагирует только на клиентские файлы WebApp и игнорирует бэкенд/админку/тесты."""
    from core.version import compute_frontend_hash

    static_dir = tmp_path / "web" / "static"
    (static_dir / "js").mkdir(parents=True)
    (static_dir / "admin").mkdir(parents=True)
    (tmp_path / "core").mkdir(parents=True)
    (tmp_path / "tests").mkdir(parents=True)

    (static_dir / "index.html").write_text("<html></html>\n", encoding="utf-8")
    (static_dir / "app.js").write_text("console.log('app');\n", encoding="utf-8")
    (static_dir / "styles.css").write_text("body{}\n", encoding="utf-8")
    (static_dir / "theme_dark.css").write_text(":root{}\n", encoding="utf-8")
    (static_dir / "sw.js").write_text("// sw\n", encoding="utf-8")
    (static_dir / "spine_room_player.js").write_text("// spine\n", encoding="utf-8")
    (static_dir / "js" / "combo.js").write_text("// combo\n", encoding="utf-8")
    (static_dir / "admin" / "admin.js").write_text("// admin\n", encoding="utf-8")
    (tmp_path / "core" / "backend.py").write_text("X = 1\n", encoding="utf-8")
    (tmp_path / "tests" / "test_dummy.py").write_text("def test_x(): pass\n", encoding="utf-8")
    (tmp_path / "RELEASE_NOTES.md").write_text("<!-- bump: patch -->\nTest\n", encoding="utf-8")

    h0 = compute_frontend_hash(tmp_path)
    assert isinstance(h0, str) and len(h0) >= 8

    # Изменения бэкенда, админки, тестов и RELEASE_NOTES не меняют frontend_hash
    (tmp_path / "core" / "backend.py").write_text("X = 2\n", encoding="utf-8")
    (static_dir / "admin" / "admin.js").write_text("// admin v2\n", encoding="utf-8")
    (tmp_path / "tests" / "test_dummy.py").write_text("def test_x(): assert True\n", encoding="utf-8")
    (tmp_path / "RELEASE_NOTES.md").write_text("<!-- bump: minor -->\nTest 2\n", encoding="utf-8")
    assert compute_frontend_hash(tmp_path) == h0

    # Изменение js/*.js меняет frontend_hash
    (static_dir / "js" / "combo.js").write_text("// combo v2\n", encoding="utf-8")
    h1 = compute_frontend_hash(tmp_path)
    assert h1 != h0

    # Изменение app.js, index.html, styles.css меняет frontend_hash
    (static_dir / "app.js").write_text("console.log('app v2');\n", encoding="utf-8")
    h2 = compute_frontend_hash(tmp_path)
    assert h2 != h1

    (static_dir / "index.html").write_text("<html><body>hi</body></html>\n", encoding="utf-8")
    h3 = compute_frontend_hash(tmp_path)
    assert h3 != h2

    (static_dir / "styles.css").write_text("body{color:#fff}\n", encoding="utf-8")
    h4 = compute_frontend_hash(tmp_path)
    assert h4 != h3


@pytest.mark.asyncio
async def test_api_v1_version_returns_frontend_hash(monkeypatch):
    """GET /api/v1/version возвращает непустой frontend_hash."""
    import httpx
    from core.config import settings
    from core.version import get_frontend_hash
    from web.app import app

    monkeypatch.setattr(settings, "WEB_ADMIN_TOKEN", "test_ver_admin")
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.get("/api/v1/version", headers={"X-Admin-Token": "test_ver_admin"})
    assert resp.status_code == 200
    data = resp.json()
    assert data.get("frontend_hash") == get_frontend_hash()
    assert isinstance(data.get("frontend_hash"), str) and len(data["frontend_hash"]) >= 8


def test_beta_bump_and_subsequent_minor_release_lifecycle(tmp_path):
    """Проверяет <!-- bump: beta -->: публичная версия/история не меняются, beta_build растет, а minor сбрасывает beta_build."""
    import json
    import subprocess
    from scripts.bump_version import ci_release

    repo = tmp_path / "repo"
    repo.mkdir()

    def git(*args):
        subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True, text=True)

    git("init")
    git("config", "user.email", "test@example.com")
    git("config", "user.name", "Test")

    (repo / "version.json").write_text(
        json.dumps(
            {
                "version": "3.2.0",
                "major": 3,
                "minor": 2,
                "patch": 0,
                "last_bump_type": "minor",
                "summary": "Базовый релиз",
                "history": [{"version": "3.2.0", "type": "minor", "date": "2026-12-01T10:00:00Z", "summary": "Базовый релиз"}],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    (repo / "RELEASE_NOTES.md").write_text("<!-- bump: minor -->\nБазовый релиз\n", encoding="utf-8")
    git("add", ".")
    git("commit", "-m", "init")
    git("tag", "-a", "v3.2.0", "-m", "Release v3.2.0 (minor): Базовый релиз")

    out_file = repo / "storage" / "runtime_version.json"

    # 1. Первый beta-деплой
    (repo / "RELEASE_NOTES.md").write_text("<!-- bump: beta -->\nПервая бета-проверка новой механики.\n", encoding="utf-8")
    (repo / "feature.py").write_text("x = 1\n", encoding="utf-8")
    git("add", ".")
    git("commit", "-m", "beta 1")

    res1 = ci_release(output_path=out_file, repo_dir=repo)
    assert res1["version"] == "3.2.0"
    assert res1["bump_type"] == "beta"
    assert res1["tag_needed"] is False
    assert res1["beta_build"] == 1
    assert "Первая бета-проверка" in res1["beta_note"]
    assert len(res1["history"]) == 1
    assert res1["history"][0]["version"] == "3.2.0"

    # 2. Второй beta-деплой
    (repo / "RELEASE_NOTES.md").write_text("<!-- bump: beta -->\nВторая бета-проверка.\n", encoding="utf-8")
    (repo / "feature.py").write_text("x = 2\n", encoding="utf-8")
    git("add", ".")
    git("commit", "-m", "beta 2")

    res2 = ci_release(output_path=out_file, repo_dir=repo)
    assert res2["version"] == "3.2.0"
    assert res2["bump_type"] == "beta"
    assert res2["tag_needed"] is False
    assert res2["beta_build"] == 2
    assert "Вторая бета-проверка" in res2["beta_note"]

    # 3. Публичный minor-релиз -> версия 3.3.0, tag_needed=True, beta_build=0
    (repo / "RELEASE_NOTES.md").write_text("<!-- bump: minor -->\nПубличный запуск новой механики.\n", encoding="utf-8")
    git("add", ".")
    git("commit", "-m", "public minor")

    res3 = ci_release(output_path=out_file, repo_dir=repo)
    assert res3["version"] == "3.3.0"
    assert res3["bump_type"] == "minor"
    assert res3["tag_needed"] is True
    assert res3["beta_build"] == 0
    assert res3["beta_note"] == ""
    assert res3["history"][0]["version"] == "3.3.0"


@pytest.mark.asyncio
async def test_index_and_version_no_store_cache_headers_and_stable_hash(monkeypatch):
    """GET /, GET /prison/ и GET /api/v1/version отдают строгие no-store заголовки и единый frontend_hash."""
    import json
    import re
    from pathlib import Path
    import httpx
    from core.config import settings
    from core.version import get_frontend_hash
    from web.app import app

    monkeypatch.setattr(settings, "WEB_ADMIN_TOKEN", "test_cache_admin")
    transport = httpx.ASGITransport(app=app)
    expected_hash = get_frontend_hash()

    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        for html_path in ("/", "/prison/"):
            r_html = await client.get(html_path)
            assert r_html.status_code == 200
            cc = (r_html.headers.get("cache-control") or "").lower()
            assert "no-store" in cc
            assert "no-cache" in cc
            assert "must-revalidate" in cc
            assert (r_html.headers.get("pragma") or "").lower() == "no-cache"
            assert r_html.headers.get("expires") == "0"
            m = re.search(r"window\.__INITIAL_FRONTEND_HASH__=([^;]+);", r_html.text)
            assert m is not None
            assert json.loads(m.group(1)) == expected_hash

        r_v1 = await client.get("/api/v1/version", headers={"X-Admin-Token": "test_cache_admin"})
        r_v2 = await client.get("/api/v1/version", headers={"X-Admin-Token": "test_cache_admin"})
        for r_v in (r_v1, r_v2):
            assert r_v.status_code == 200
            cc_v = (r_v.headers.get("cache-control") or "").lower()
            assert "no-store" in cc_v
            assert "no-cache" in cc_v
            assert r_v.json().get("frontend_hash") == expected_hash

    root_dir = Path(__file__).resolve().parent.parent
    pr_js = (root_dir / "web" / "static" / "js" / "profile_routine.js").read_text(encoding="utf-8")
    assert 'searchParams.set("_v"' in pr_js
    assert "_UI_UPDATE_RELOAD_GUARD_KEY" in pr_js
    app_js_lines = (root_dir / "web" / "static" / "app.js").read_text(encoding="utf-8").splitlines()
    assert len(app_js_lines) < 1200


def test_update_detector_ignores_beta_suffix_and_preserves_beta_badge():
    """Детектор обновлений сравнивает строго frontend_hash, а SSE-срез без беты не затирает бета-версию в шапке."""
    import subprocess
    from pathlib import Path

    root_dir = Path(__file__).resolve().parent.parent
    pr_js = (root_dir / "web" / "static" / "js" / "profile_routine.js").read_text(encoding="utf-8")

    fn_badge_start = pr_js.index("function renderAppVersionBadge(")
    fn_badge_end = pr_js.index("function formatVersionDateMsk(")
    fn_badge_code = pr_js[fn_badge_start:fn_badge_end]

    fn_upd_start = pr_js.index("const _UI_UPDATE_RELOAD_GUARD_KEY")
    fn_upd_end = pr_js.index("function openSleepSettings(")
    fn_upd_code = pr_js[fn_upd_start:fn_upd_end]

    script = f"""
const bannerEl = {{ style: {{ display: 'none' }}, dataset: {{}} }};
const badgeEl = {{ textContent: '', title: '' }};
global.window = {{
  __INITIAL_FRONTEND_HASH__: 'hash_abc12345',
  sessionStorage: {{
    _d: {{}},
    getItem(k) {{ return this._d[k] || null; }},
    setItem(k, v) {{ this._d[k] = String(v); }},
  }},
}};
global.document = {{
  getElementById(id) {{
    if (id === 'ui-update-banner') return bannerEl;
    if (id === 'app-version-badge') return badgeEl;
    return null;
  }},
}};
const ASSET_VERSION = 'v_static';
{fn_badge_code}
{fn_upd_code}

// 1. Бета-версия из /version, затем фоновый срез /state без effective_ui_version -> бета не слетает!
renderAppVersionBadge({{ version: '3.31.10', effective_ui_version: '3.31.10-beta.10', is_beta_tester: true }});
if (badgeEl.textContent !== 'Автономный клиент · v3.31.10-beta.10') {{
  throw new Error('Expected beta badge, got: ' + badgeEl.textContent);
}}
renderAppVersionBadge({{ version: '3.31.10' }});
if (badgeEl.textContent !== 'Автономный клиент · v3.31.10-beta.10') {{
  throw new Error('Beta badge was overwritten by plain version: ' + badgeEl.textContent);
}}

// 2. Тот же frontend_hash при разнице 3.31.10 vs 3.31.10-beta.10 -> плашка не всплывает!
checkUiAssetVersion('v_static', 'hash_abc12345', '3.31.10-beta.10');
checkUiAssetVersion('v_static', 'hash_abc12345', '3.31.10');
if (bannerEl.style.display !== 'none') {{
  throw new Error('Banner should stay hidden when frontend_hash matches');
}}

// 3. Реальная смена frontend_hash -> плашка всплывает!
checkUiAssetVersion('v_static', 'hash_new99999');
if (bannerEl.style.display !== 'flex') {{
  throw new Error('Banner should show when frontend_hash changes');
}}
console.log('UPDATE_DETECTOR_OK');
"""
    res = subprocess.run(["node"], input=script, capture_output=True, text=True, encoding="utf-8")
    assert res.returncode == 0, res.stderr or res.stdout
    assert "UPDATE_DETECTOR_OK" in res.stdout




