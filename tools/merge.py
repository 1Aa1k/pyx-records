#!/usr/bin/env python3
"""Merge a verified submission PR and record it. Second job of the pull_request_target workflow (base branch code).

Trusted code from main. It never checks out, imports or executes anything from the PR, and never runs omsim.
The verify artifact is untrusted (omsim parsed hostile bytes): it is schema-checked, and its hashes must equal
those recomputed from a fresh by-SHA download of the PR files. Then the PR is squash-merged pinned to the
verified head commit and the result appended to index.json on main.

  merge.py merge   <result.json>   verify passed: re-check, merge, record
  merge.py comment <result.json>   verify failed: post the reasons on the PR (sanitised)

Env: GH_TOKEN, REPO (owner/name), HEAD_SHA, PR_NUMBER, DATA_DIR (merge mode: the re-fetched PR files).
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import pyxcheck as pc  # noqa: E402
from fingerprint import layout_sha256  # noqa: E402

BASE_BRANCH = "main"
SAFE_TEXT = re.compile(r"[^A-Za-z0-9 .,:;_/()=*'<>+-]")
INDEX = Path("index.json")


def gh(*args: str, check: bool = True) -> str:
    r = subprocess.run(["gh", *args], capture_output=True, text=True)
    if check and r.returncode != 0:
        raise SystemExit(f"gh {args[0]} {args[1]} failed: {r.stderr.strip()[:300]}")
    return r.stdout


def api(path: str):
    return json.loads(gh("api", path))


def load_result(path: Path) -> dict:
    if path.stat().st_size > 1_000_000:
        raise pc.Rejected("result file is too large")
    try:
        obj = json.loads(path.read_text())
    except ValueError:
        raise pc.Rejected("result file is not JSON") from None
    if not isinstance(obj, dict) or not isinstance(obj.get("ok"), bool) or not isinstance(obj.get("items"), list):
        raise pc.Rejected("result file has the wrong shape")
    return obj


def load_manifest(data: Path) -> dict:
    m = json.loads((data / "manifest.json").read_text())
    if not isinstance(m, dict) or type(m.get("number")) is not int or not isinstance(m.get("files"), list) \
            or not isinstance(m.get("user"), str) or not re.fullmatch(r"[A-Za-z0-9-]{1,39}", m["user"]):
        raise pc.Rejected("fetched manifest has the wrong shape")
    return m


def do_merge(repo: str, result_path: Path, data: Path, head_sha: str) -> None:
    """data = the PR files fetched AGAIN by this job (fetchpr.py). The verify artifact is untrusted: it only
    supplies metrics, and every hash in it must equal what we recompute from our own download."""
    result = load_result(result_path)
    if not result["ok"] or result.get("head_sha") != head_sha:
        raise pc.Rejected("verify result is not a pass for this head commit")
    m = load_manifest(data)
    if m["head_sha"] != head_sha:
        raise pc.Rejected("fetched data is for a different commit")
    number = m["number"]
    if len(result["items"]) > pc.MAX_FILES_PER_PR:
        raise pc.Rejected("verify result has too many items")
    items = [pc.check_item(i) for i in result["items"]]
    sols = {f for f in m["files"] if f.endswith(".solution")}
    if {i["path"] for i in items} != sols or len(items) != len(sols) or len(m["files"]) != 2 * len(sols):
        raise pc.Rejected("verify result does not cover exactly the files in the PR")
    for it in items:
        raw = (data / it["path"]).read_bytes()
        if pc.sha256_hex(raw) != it["sha256"] or layout_sha256(raw) != it["layout_sha256"]:
            raise pc.Rejected(f"verified file differs from the PR file: {it['path'][:80]}")
        pc.parse_meta((data / it["path"].replace(".solution", ".json")).read_bytes())
    idx = pc.load_index(INDEX.read_bytes() if INDEX.exists() else None)
    layouts = [i["layout_sha256"] for i in items]
    if len(set(layouts)) != len(layouts) or pc.index_layouts(idx) & set(layouts):
        raise pc.Rejected("duplicate: this exact machine layout is already recorded")
    gh("pr", "merge", str(number), "--repo", repo, "--squash", "--match-head-commit", head_sha,
       "--subject", f"Add {len(items)} submission(s) (PR #{number})", "--body", "")
    merged = api(f"repos/{repo}/pulls/{number}")
    if not merged.get("merged") or not re.fullmatch(r"[0-9a-f]{40}", merged.get("merge_commit_sha") or ""):
        raise SystemExit("PR did not merge")
    subprocess.run(["git", "fetch", "origin", BASE_BRANCH], check=True)
    subprocess.run(["git", "reset", "--hard", f"origin/{BASE_BRANCH}"], check=True)
    idx = pc.load_index(INDEX.read_bytes() if INDEX.exists() else None)
    for it in items:
        landed = Path(it["path"]).read_bytes()  # the squash commit's bytes must equal what we verified
        if pc.sha256_hex(landed) != it["sha256"]:
            raise SystemExit(f"merged file differs from the verified one: {it['path']}")
        # Metadata fields come from our own re-download, not from the artifact.
        meta = pc.parse_meta((data / it["path"].replace(".solution", ".json")).read_bytes())
        idx["records"].append({**it, **meta, "pr": number, "submitted_by": m["user"],
                               "merge_commit": merged["merge_commit_sha"], "merged_at": merged["merged_at"]})
    INDEX.write_text(json.dumps(idx, indent=2, sort_keys=True) + "\n")
    push_index(number)
    gh("pr", "comment", str(number), "--repo", repo, "--body",
       f"Verified and merged. Recorded in index.json; the public timestamp is the merge commit time ({merged['merged_at']}).")


def push_index(number: int) -> None:
    git = ["git", "-c", "user.name=github-actions[bot]", "-c", "user.email=41898282+github-actions[bot]@users.noreply.github.com"]
    subprocess.run([*git, "add", "index.json"], check=True)
    subprocess.run([*git, "commit", "-m", f"index: record PR #{number}"], check=True)
    for _ in range(4):
        if subprocess.run(["git", "push", "origin", f"HEAD:{BASE_BRANCH}"]).returncode == 0:
            return
        subprocess.run(["git", "fetch", "origin", BASE_BRANCH], check=True)
        subprocess.run([*git, "rebase", f"origin/{BASE_BRANCH}"], check=True)
    raise SystemExit("could not push index.json")


def do_comment(repo: str, result_path: Path, number: int) -> None:
    try:
        errors = load_result(result_path).get("errors", [])
    except (pc.Rejected, OSError):
        errors = ["the verification run did not produce a result"]
    lines = [SAFE_TEXT.sub("?", str(e))[:240] for e in errors[:10]] if isinstance(errors, list) else []
    body = "Not merged. Verification failed:\n\n" + "\n".join(f"- {line}" for line in lines or ["unknown reason"]) + \
           "\n\nFix the files and push to this branch; the check re-runs on every push."
    gh("pr", "comment", str(number), "--repo", repo, "--body", body)


def main() -> int:
    mode, result = sys.argv[1], Path(sys.argv[2])
    repo, head, number = os.environ["REPO"], os.environ["HEAD_SHA"], int(os.environ["PR_NUMBER"])
    if not re.fullmatch(r"[0-9a-f]{40}", head):
        raise SystemExit("HEAD_SHA is not a commit sha")
    try:
        if mode == "merge":
            do_merge(repo, result, Path(os.environ["DATA_DIR"]), head)
        else:
            do_comment(repo, result, number)
    except (pc.Rejected, ValueError, KeyError, OSError) as e:
        print(f"rejected: {e}")
        try:
            gh("pr", "comment", str(number), "--repo", repo, "--body",
               "Not merged: " + SAFE_TEXT.sub("?", str(e))[:240] + "\n\nPush a fix to re-run the check.", check=False)
        except OSError:
            pass
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
