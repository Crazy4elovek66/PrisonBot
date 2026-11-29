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
    engine = get_engine(f"sqlite+aiosqlite:///{db_file}")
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

    await engine.dispose()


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

    assert format_version_date_msk("2026-11-29T11:55:32Z") == "29,11,2026 14.55.32 МСК"
    assert "В одного" in KNOWN_RELEASE_SUMMARIES["3.1.0"]
    assert humanize_release_summary("auto: update task.md", version="3.1.2") == KNOWN_RELEASE_SUMMARIES["3.1.2"]
    rus = humanize_release_summary("fix: update boss_worker and app.js", changed_files=["workers/boss_worker.py", "web/static/app.js"])
    assert "боссами" in rus and "интерфейс" in rus

    js = Path("web/static/app.js").read_text(encoding="utf-8")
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
if (!html.includes('Обновлено: 29,11,2026 14.55.32 МСК')) {{
  throw new Error('MSK date missing: ' + html);
}}
console.log('VERSION_MSK_MODAL_OK');
"""
    res = subprocess.run(["node"], input=script, capture_output=True, text=True, encoding="utf-8")
    assert res.returncode == 0, res.stderr
    assert "VERSION_MSK_MODAL_OK" in res.stdout
