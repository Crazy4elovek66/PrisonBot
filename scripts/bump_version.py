#!/usr/bin/env python3
import argparse
import json
import re
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from core.version import (
    RUNTIME_VERSION_FILE,
    VERSION_FILE,
    classify_bump_level,
    classify_bump_with_reason,
    compute_next_version,
    format_version_date_msk,
    get_version_info,
    humanize_release_summary,
    invalidate_version_cache,
    parse_release_notes_meta,
)

SEMVER_TAG_RE = re.compile(r"^v(\d+)\.(\d+)\.(\d+)$")
TAG_ANNOT_RE = re.compile(r"^Release\s+v\d+\.\d+\.\d+\s*\((major|minor|patch|none)\)\s*:\s*(.*)$", re.IGNORECASE | re.DOTALL)


def _run_git(args: List[str], repo_dir: Optional[Path] = None) -> str:
    try:
        res = subprocess.run(
            ["git"] + args,
            cwd=str(repo_dir or PROJECT_ROOT),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=15,
            check=False,
        )
        if res.returncode == 0:
            return res.stdout.strip()
    except Exception:
        pass
    return ""


def _get_git_head_sha(repo_dir: Optional[Path] = None) -> str:
    return _run_git(["rev-parse", "--short=7", "HEAD"], repo_dir=repo_dir)


def _get_git_head_full_sha(repo_dir: Optional[Path] = None) -> str:
    return _run_git(["rev-parse", "HEAD"], repo_dir=repo_dir)


def _get_git_branch(repo_dir: Optional[Path] = None) -> str:
    return _run_git(["rev-parse", "--abbrev-ref", "HEAD"], repo_dir=repo_dir) or "main"


def _parse_semver_tags(repo_dir: Optional[Path] = None) -> List[Tuple[Tuple[int, int, int], str]]:
    raw = _run_git(["tag", "--list", "v*"], repo_dir=repo_dir)
    tags: List[Tuple[Tuple[int, int, int], str]] = []
    for line in raw.splitlines():
        name = line.strip()
        m = SEMVER_TAG_RE.match(name)
        if m:
            tags.append(((int(m.group(1)), int(m.group(2)), int(m.group(3))), name))
    tags.sort(key=lambda x: x[0], reverse=True)
    return tags


def _collect_tag_history(repo_dir: Optional[Path] = None, limit: int = 20) -> List[Dict[str, Any]]:
    sep = "\x1f"
    rec_sep = "\x1e"
    fmt = f"%(refname:short){sep}%(objectname:short){sep}%(creatordate:iso-strict){sep}%(contents){rec_sep}"
    raw = _run_git(
        ["for-each-ref", "--sort=-version:refname", f"--format={fmt}", "refs/tags/v*"],
        repo_dir=repo_dir,
    )
    history: List[Dict[str, Any]] = []
    for rec in raw.split(rec_sep):
        rec = rec.strip()
        if not rec:
            continue
        parts = rec.split(sep, 3)
        if len(parts) < 4:
            continue
        tag_name, sha, dt_iso, contents = [p.strip() for p in parts]
        m = SEMVER_TAG_RE.match(tag_name)
        if not m:
            continue
        ver_str = f"{m.group(1)}.{m.group(2)}.{m.group(3)}"
        bump_type = "patch"
        summary = contents.splitlines()[0].strip() if contents else f"Релиз {tag_name}"
        ma = TAG_ANNOT_RE.match(contents.strip())
        if ma:
            bump_type = ma.group(1).lower()
            summary = ma.group(2).strip().splitlines()[0].strip()
        history.append({
            "version": ver_str,
            "type": bump_type,
            "git_sha": sha,
            "date": dt_iso,
            "summary": summary,
        })
        if len(history) >= limit:
            break
    return history


def _sync_static_assets(new_asset_tag: Optional[str] = None) -> None:
    """Опционально синхронизирует ASSET_VERSION в index.html/app.js и кэш в sw.js."""
    tag = new_asset_tag or datetime.now(timezone.utc).strftime("%Y%m%d_%H%M")
    index_path = PROJECT_ROOT / "web" / "static" / "index.html"
    app_path = PROJECT_ROOT / "web" / "static" / "app.js"
    sw_path = PROJECT_ROOT / "web" / "static" / "sw.js"

    if index_path.exists():
        txt = index_path.read_text(encoding="utf-8")
        txt = re.sub(r"(\?v=)20\d{6}_\d{2,4}", rf"\g<1>{tag}", txt)
        index_path.write_text(txt, encoding="utf-8")
    if app_path.exists():
        txt = app_path.read_text(encoding="utf-8")
        txt = re.sub(r'(const ASSET_VERSION\s*=\s*")[^"]+(")', rf"\g<1>{tag}\g<2>", txt)
        app_path.write_text(txt, encoding="utf-8")
    if sw_path.exists():
        txt = sw_path.read_text(encoding="utf-8")
        m = re.search(r"prisonbot-assets-v(\d+)", txt)
        if m:
            next_num = int(m.group(1)) + 1
            txt = re.sub(r"prisonbot-assets-v\d+", f"prisonbot-assets-v{next_num}", txt)
            sw_path.write_text(txt, encoding="utf-8")


def _write_github_output(github_output: Path, payload: Dict[str, Any]) -> None:
    github_output.parent.mkdir(parents=True, exist_ok=True)
    clean_summary = " ".join(str(payload.get("summary") or "").replace("\r", " ").splitlines()).strip()
    lines = [
        f"version={payload['version']}",
        f"tag=v{payload['version']}",
        f"bump_type={payload['bump_type']}",
        f"bump_reason={payload.get('bump_reason', '')}",
        f"tag_needed={'true' if payload['tag_needed'] else 'false'}",
        f"summary={clean_summary}",
    ]
    with github_output.open("a", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")


def ci_release(
    output_path: Optional[Path] = None,
    github_output: Optional[Path] = None,
    repo_dir: Optional[Path] = None,
) -> Dict[str, Any]:
    """
    Автономное вычисление SemVer-релиза в CI по аннотированным Git-тегам (refs/tags/v*)
    и seed-файлу version.json без создания обратных коммитов в main.
    """
    repo = repo_dir or PROJECT_ROOT
    seed_file = repo / "version.json"
    seed = get_version_info(version_file=seed_file)
    seed_tuple = (int(seed.get("major", 3)), int(seed.get("minor", 0)), int(seed.get("patch", 0)))

    now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    head_short = _get_git_head_sha(repo)
    head_full = _get_git_head_full_sha(repo)
    branch = _get_git_branch(repo)
    head_subject = _run_git(["log", "-n", "1", "--pretty=format:%s"], repo_dir=repo) or "Обновление релиза"

    parsed_tags = _parse_semver_tags(repo)
    tag_history = _collect_tag_history(repo, limit=20)
    total_commits_raw = _run_git(["rev-list", "--count", "HEAD"], repo_dir=repo)
    build_number = int(total_commits_raw) if total_commits_raw.isdigit() else max(1, len(parsed_tags) + 1)

    out_target = output_path or (repo / "storage" / "runtime_version.json")
    existing_out: Optional[Dict[str, Any]] = None
    if out_target.exists():
        try:
            existing_out = get_version_info(version_file=out_target)
        except Exception:
            existing_out = None

    beta_build = 0
    beta_updated_at = ""
    beta_note = ""
    deployed_at = now_iso

    bump_reason = "seed"
    if not parsed_tags:
        # Сценарий A: тегов v*.*.* ещё нет — берём seed из version.json
        major, minor, patch = seed_tuple
        bump_type = str(seed.get("last_bump_type") or "minor").lower()
        bump_reason = "seed_initial"
        tag_needed = True
        summary = str(seed.get("summary") or head_subject).strip()
        history = list(seed.get("history") or [])
        deployed_at = str(seed.get("deployed_at") or now_iso)
        beta_build = int(seed.get("beta_build") or 0)
        beta_updated_at = str(seed.get("beta_updated_at") or "")
        beta_note = str(seed.get("beta_note") or "")
    else:
        latest_tuple, latest_tag = parsed_tags[0]
        tag_commit = _run_git(["rev-parse", f"{latest_tag}^{{commit}}"], repo_dir=repo)
        if head_full and tag_commit and head_full == tag_commit:
            # Сценарий B: повторный запуск на том же коммите — идемпотентность
            major, minor, patch = latest_tuple
            bump_type = "none"
            bump_reason = "same_commit_tag"
            tag_needed = False
            matching_hist = next((h for h in tag_history if h["version"] == f"{major}.{minor}.{patch}"), None)
            summary = (matching_hist or {}).get("summary") or head_subject
            deployed_at = (matching_hist or {}).get("date") or str(seed.get("deployed_at") or now_iso)
            history = tag_history
        else:
            # Сценарий C: новые коммиты после latest_tag
            raw_msgs = _run_git(["log", f"{latest_tag}..HEAD", "--format=%B%x1e"], repo_dir=repo)
            msgs = [m.strip() for m in raw_msgs.split("\x1e") if m.strip()]
            raw_status = _run_git(["diff", "--name-status", f"{latest_tag}..HEAD"], repo_dir=repo)
            changed_files: List[str] = []
            added_files: List[str] = []
            for line in raw_status.splitlines():
                parts = line.split("\t")
                if len(parts) >= 2:
                    st_code = parts[0].strip().upper()
                    fpath = parts[-1].strip()
                    changed_files.append(fpath)
                    if st_code.startswith("A"):
                        added_files.append(fpath)

            raw_numstat = _run_git(["diff", "--numstat", f"{latest_tag}..HEAD"], repo_dir=repo)
            diff_stats: Dict[str, Tuple[int, int]] = {}
            for line in raw_numstat.splitlines():
                parts = line.split("\t")
                if len(parts) >= 3:
                    ins_raw, del_raw, fpath = parts[0].strip(), parts[1].strip(), parts[-1].strip()
                    ins_n = int(ins_raw) if ins_raw.isdigit() else 0
                    del_n = int(del_raw) if del_raw.isdigit() else 0
                    diff_stats[fpath] = (ins_n, del_n)

            raw_release_notes: Optional[str] = None
            release_notes_path = repo / "RELEASE_NOTES.md"
            if release_notes_path.exists() and any(f.replace("\\", "/") == "RELEASE_NOTES.md" for f in changed_files):
                raw_release_notes = release_notes_path.read_text(encoding="utf-8")

            bump_type, bump_reason = classify_bump_with_reason(
                msgs,
                changed_files,
                added_files=added_files,
                release_notes=raw_release_notes,
                diff_stats=diff_stats,
            )
            if bump_type == "none":
                bump_type = "patch"
                bump_reason = "patch_default"

            if bump_type == "beta":
                major, minor, patch = seed_tuple if seed_tuple > latest_tuple else latest_tuple
                matching_hist = next((h for h in tag_history if h["version"] == f"{major}.{minor}.{patch}"), None)
                summary = (matching_hist or {}).get("summary") or str(seed.get("summary") or head_subject)
                deployed_at = (matching_hist or {}).get("date") or str(seed.get("deployed_at") or now_iso)
                prev_public_bump = (matching_hist or {}).get("type") or str(seed.get("last_bump_type") or "patch")
                prev_beta = int(
                    (existing_out or {}).get("beta_build")
                    if existing_out and existing_out.get("version") == f"{major}.{minor}.{patch}"
                    else seed.get("beta_build") or 0
                )
                commits_since_tag_raw = _run_git(["rev-list", "--count", f"{latest_tag}..HEAD"], repo_dir=repo)
                commits_since_tag = int(commits_since_tag_raw) if commits_since_tag_raw.isdigit() else 0
                beta_build = max(prev_beta + 1, commits_since_tag, 1)
                beta_updated_at = now_iso
                _, clean_rn = parse_release_notes_meta(raw_release_notes) if raw_release_notes else (None, "")
                beta_note = humanize_release_summary(clean_rn, changed_files=changed_files) if clean_rn else humanize_release_summary(head_subject, changed_files=changed_files)
                tag_needed = False
                history = tag_history
                last_bump_type_out = prev_public_bump
            else:
                if seed_tuple > latest_tuple:
                    major, minor, patch = seed_tuple
                else:
                    base_dict = {"major": latest_tuple[0], "minor": latest_tuple[1], "patch": latest_tuple[2]}
                    major, minor, patch = compute_next_version(base_dict, bump_type)

                subjects = [m.splitlines()[0].strip() for m in msgs if m.strip()]
                raw_joined = " | ".join(subjects[:5]) if subjects else head_subject
                summary = ""
                if raw_release_notes:
                    _, clean_rn = parse_release_notes_meta(raw_release_notes)
                    if clean_rn:
                        summary = clean_rn
                if not summary:
                    summary = humanize_release_summary(raw_joined, changed_files=changed_files)
                tag_needed = True
                history = tag_history
                last_bump_type_out = bump_type

    if bump_reason in ("seed_initial", "same_commit_tag"):
        matching_hist = next((h for h in history if h.get("version") == f"{major}.{minor}.{patch}"), None)
        last_bump_type_out = (matching_hist or {}).get("type") or str(seed.get("last_bump_type") or "patch")

    new_ver = f"{major}.{minor}.{patch}"
    summary = humanize_release_summary(summary, version=new_ver)
    history = [
        {
            **h,
            "date_msk": format_version_date_msk(h.get("date") or h.get("date_msk")),
            "summary": humanize_release_summary(str(h.get("summary") or ""), version=str(h.get("version") or "")),
        }
        for h in history
    ]
    if tag_needed:
        history = [h for h in history if h.get("version") != new_ver]
        history.insert(0, {
            "version": new_ver,
            "type": bump_type,
            "git_sha": head_short,
            "date": now_iso,
            "date_msk": format_version_date_msk(now_iso),
            "summary": summary,
        })
    history = history[:20]

    artifact: Dict[str, Any] = {
        "version": new_ver,
        "major": major,
        "minor": minor,
        "patch": patch,
        "build_number": build_number,
        "git_sha": head_short,
        "git_branch": branch,
        "deployed_at": deployed_at,
        "deployed_at_msk": format_version_date_msk(deployed_at),
        "last_bump_type": last_bump_type_out,
        "summary": summary,
        "history": history,
        "beta_build": beta_build,
        "beta_updated_at": beta_updated_at,
        "beta_updated_at_msk": format_version_date_msk(beta_updated_at) if beta_updated_at else "—",
        "beta_note": beta_note,
    }

    out_target.parent.mkdir(parents=True, exist_ok=True)
    tmp_target = out_target.with_suffix(".tmp")
    tmp_target.write_text(json.dumps(artifact, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp_target.replace(out_target)
    invalidate_version_cache()

    meta = {
        "version": new_ver,
        "tag": f"v{new_ver}",
        "bump_type": bump_type,
        "bump_reason": bump_reason,
        "tag_needed": tag_needed,
        "summary": summary,
        "git_sha": head_short,
    }
    if github_output is not None:
        _write_github_output(github_output, meta)

    print(f"bump_level={bump_type} reason={bump_reason}")
    return {**artifact, **meta}


def bump_version(
    mode: str = "auto",
    explicit_bump: Optional[str] = None,
    summary: Optional[str] = None,
    sync_assets: bool = False,
    version_file: Optional[Path] = None,
    head_sha_override: Optional[str] = None,
    commit_messages_override: Optional[List[str]] = None,
    changed_files_override: Optional[List[str]] = None,
) -> Dict[str, Any]:
    target = version_file or VERSION_FILE
    current = get_version_info(target)
    now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    head_sha = head_sha_override if head_sha_override is not None else _get_git_head_sha()
    branch = _get_git_branch()

    if mode == "stamp-deploy":
        current["git_sha"] = head_sha or current.get("git_sha", "")
        current["git_branch"] = branch
        current["deployed_at"] = now_iso
        target.write_text(json.dumps(current, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        invalidate_version_cache()
        return current

    last_sha = str(current.get("git_sha") or "").strip()

    if mode == "bump" and explicit_bump in ("major", "minor", "patch", "beta"):
        bump_level = explicit_bump
        commit_subject = summary or f"Релиз ({bump_level})"
    else:
        if head_sha and last_sha and head_sha == last_sha and commit_messages_override is None:
            current["deployed_at"] = now_iso
            current["git_branch"] = branch
            target.write_text(json.dumps(current, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            invalidate_version_cache()
            return current

        if commit_messages_override is not None:
            msgs = commit_messages_override
        elif last_sha:
            raw_log = _run_git(["log", f"{last_sha}..HEAD", "--pretty=format:%s"])
            msgs = [x for x in raw_log.splitlines() if x.strip()]
        else:
            raw_log = _run_git(["log", "-n", "1", "--pretty=format:%s"])
            msgs = [x for x in raw_log.splitlines() if x.strip()]

        if changed_files_override is not None:
            files = changed_files_override
        elif last_sha:
            raw_files = _run_git(["diff", "--name-only", f"{last_sha}..HEAD"])
            files = [x for x in raw_files.splitlines() if x.strip()]
        else:
            files = []

        bump_level = classify_bump_level(msgs, files)
        if bump_level == "none":
            current["deployed_at"] = now_iso
            current["git_branch"] = branch
            target.write_text(json.dumps(current, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            invalidate_version_cache()
            return current

        commit_subject = summary or (msgs[0] if msgs else f"Обновление ({bump_level})")

    if bump_level == "beta":
        updated: Dict[str, Any] = {
            **current,
            "git_sha": head_sha,
            "git_branch": branch,
            "beta_build": int(current.get("beta_build") or 0) + 1,
            "beta_updated_at": now_iso,
            "beta_updated_at_msk": format_version_date_msk(now_iso),
            "beta_note": commit_subject,
        }
    else:
        major, minor, patch = compute_next_version(current, bump_level)
        new_ver = f"{major}.{minor}.{patch}"
        build_num = int(current.get("build_number", 0) or 0) + 1

        history = list(current.get("history") or [])
        history.insert(0, {
            "version": new_ver,
            "type": bump_level,
            "git_sha": head_sha,
            "date": now_iso,
            "date_msk": format_version_date_msk(now_iso),
            "summary": commit_subject,
        })
        history = history[:20]

        updated = {
            "version": new_ver,
            "major": major,
            "minor": minor,
            "patch": patch,
            "build_number": build_num,
            "git_sha": head_sha,
            "git_branch": branch,
            "deployed_at": now_iso,
            "deployed_at_msk": format_version_date_msk(now_iso),
            "last_bump_type": bump_level,
            "summary": commit_subject,
            "history": history,
            "beta_build": 0,
            "beta_updated_at": "",
            "beta_updated_at_msk": "—",
            "beta_note": "",
        }
    target.write_text(json.dumps(updated, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    invalidate_version_cache()

    if sync_assets:
        _sync_static_assets()

    return updated


def main() -> None:
    parser = argparse.ArgumentParser(description="Smart SemVer bumper for PrisonBot")
    parser.add_argument("--auto", action="store_true", help="Auto-detect bump level from git log")
    parser.add_argument("--ci-release", action="store_true", help="Compute CI release from Git tags & version.json")
    parser.add_argument("--output", default=str(RUNTIME_VERSION_FILE), help="Output JSON path for --ci-release")
    parser.add_argument("--github-output", default=None, help="Path to $GITHUB_OUTPUT")
    parser.add_argument("--repo-dir", default=None, help="Git repository directory")
    parser.add_argument("--bump", choices=["major", "minor", "patch", "beta"], help="Explicit bump level")
    parser.add_argument("--stamp-deploy", action="store_true", help="Update git_sha and deployed_at only")
    parser.add_argument("--summary", "--note", dest="summary", default=None, help="Release summary text")
    parser.add_argument("--sync-assets", action="store_true", help="Sync ASSET_VERSION and sw.js cache name")
    parser.add_argument("--no-commit-bump", action="store_true", help="Do not create a git commit")
    args = parser.parse_args()

    if args.ci_release:
        res = ci_release(
            output_path=Path(args.output),
            github_output=Path(args.github_output) if args.github_output else None,
            repo_dir=Path(args.repo_dir) if args.repo_dir else None,
        )
    elif args.stamp_deploy:
        res = bump_version(mode="stamp-deploy")
    elif args.bump:
        res = bump_version(mode="bump", explicit_bump=args.bump, summary=args.summary, sync_assets=args.sync_assets)
    else:
        res = bump_version(mode="auto", summary=args.summary, sync_assets=args.sync_assets)

    print(json.dumps({"version": res["version"], "git_sha": res.get("git_sha", ""), "last_bump_type": res.get("last_bump_type", "")}, ensure_ascii=False))


if __name__ == "__main__":
    main()
