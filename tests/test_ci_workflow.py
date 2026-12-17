from pathlib import Path
import yaml


ROOT = Path(__file__).resolve().parent.parent
WORKFLOW_PATH = ROOT / ".github" / "workflows" / "deploy.yml"
GITIGNORE_PATH = ROOT / ".gitignore"


def test_deploy_workflow_exists_and_valid_yaml():
    assert WORKFLOW_PATH.is_file(), ".github/workflows/deploy.yml must exist"
    raw = WORKFLOW_PATH.read_text(encoding="utf-8")
    data = yaml.safe_load(raw)
    assert isinstance(data, dict)

    # PyYAML parses unquoted 'on' key as boolean True in YAML 1.1
    on_block = data.get("on") or data.get(True)
    assert isinstance(on_block, dict), "Workflow must define 'on' triggers"
    assert "push" in on_block
    assert "main" in on_block["push"]["branches"]
    assert "task.md" in on_block["push"].get("paths-ignore", [])
    assert "workflow_dispatch" in on_block

    jobs = data.get("jobs", {})
    assert "test" in jobs
    assert "deploy" in jobs

    deploy_needs = jobs["deploy"].get("needs")
    if isinstance(deploy_needs, list):
        assert "test" in deploy_needs
    else:
        assert deploy_needs == "test"


def test_deploy_workflow_uses_secrets_and_no_hardcoded_credentials():
    raw = WORKFLOW_PATH.read_text(encoding="utf-8")
    assert "${{ secrets.VPS_HOST }}" in raw
    assert "${{ secrets.VPS_USER }}" in raw
    assert "${{ secrets.VPS_SSH_KEY }}" in raw
    assert "backup(" in raw
    assert "PREV_SHA" in raw

    forbidden = [
        "178.17.60.16",
        "BEGIN OPENSSH PRIVATE KEY",
        "BEGIN RSA PRIVATE KEY",
        "KKeyaruga",
    ]
    for token in forbidden:
        assert token not in raw, f"Forbidden secret/IP token found in deploy.yml: {token}"


def test_gitignore_protects_secrets_and_db():
    assert GITIGNORE_PATH.is_file(), ".gitignore must exist"
    lines = {
        line.strip()
        for line in GITIGNORE_PATH.read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.strip().startswith("#")
    }
    required_rules = {
        ".env",
        ".env_server",
        "github_setup_keys.txt",
        "new_admin_token.txt",
        "repomix-output*.xml",
        "*.db",
        "*.session",
    }
    missing = required_rules - lines
    assert not missing, f"Missing required .gitignore rules: {sorted(missing)}"


def test_deploy_workflow_autonomous_semver_tags():
    raw = WORKFLOW_PATH.read_text(encoding="utf-8")
    assert "contents: write" in raw
    assert "fetch-depth: 0" in raw
    assert "scripts/bump_version.py --ci-release --output storage/runtime_version.json" in raw
    assert "storage/runtime_version.json" in raw
    assert "git checkout -- version.json" in raw
    assert "git tag -a" in raw
    assert "git push origin" in raw
    # Защита от бесконечного цикла: workflow не должен триггериться на теги
    on_section = raw.split("jobs:", 1)[0]
    assert "tags:" not in on_section


def test_gitignore_excludes_runtime_version():
    lines = {
        line.strip()
        for line in GITIGNORE_PATH.read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.strip().startswith("#")
    }
    assert "storage/runtime_version.json" in lines


def test_deploy_workflow_binds_test_and_db_url_to_prisonbot_test():
    data = yaml.safe_load(WORKFLOW_PATH.read_text(encoding="utf-8"))
    test_job = data["jobs"]["test"]
    pytest_step = next(s for s in test_job["steps"] if s.get("name") == "Run pytest suite")
    step_env = pytest_step.get("env") or {}
    assert str(step_env.get("TEST_DB_URL", "")).endswith("/prisonbot_test")
    assert str(step_env.get("DB_URL", "")).endswith("/prisonbot_test")



def test_deploy_workflow_fast_frontend_and_xdist_pg_tuning():
    raw = WORKFLOW_PATH.read_text(encoding="utf-8")
    data = yaml.safe_load(raw)
    test_job = data["jobs"]["test"]
    pg_opts = str(test_job["services"]["postgres"].get("options") or "")
    assert "pg_isready" in pg_opts
    assert "--tmpfs" not in pg_opts
    assert "dorny/paths-filter@v3" in raw
    assert "synchronous_commit = off" in raw
    assert "pytest -n auto -q tests/" in raw
    step_names = [s.get("name") for s in test_job.get("steps", [])]
    assert "Run pytest suite" in step_names
    assert "Run fast frontend pytest suite" in step_names
