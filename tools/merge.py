#!/usr/bin/env python3
"""Merge a verified submission PR and record it. Runs in the `workflow_run` workflow, on the default branch.

This script is trusted code from main. It never checks out, imports or executes anything from the PR. It
reads the verify result (an artifact: data only), re-checks everything against the GitHub API, merges the
PR pinned to the verified head commit, then appends the result to index.json on main.

  merge.py merge   <result.json>   verify succeeded: validate, merge, record
  merge.py comment <result.json>   verify failed: post the reasons on the PR (sanitised)

Env: GH_TOKEN, REPO (owner/name), HEAD_SHA (the PR head commit the verify run tested).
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


def find_pr(repo: str, head_sha: str) -> dict:
    if not re.fullmatch(r"[0-9a-f]{40}", head_sha):
        raise SystemExit("HEAD_SHA is not a commit sha")
    # List open PRs instead of /commits/<sha>/pulls: the latter is unreliable for fork PRs.
    pages = json.loads(gh("api", "--paginate", "--slurp", f"repos/{repo}/pulls?state=open&base={BASE_BRANCH}&per_page=100"))
    prs = [p for page in pages for p in page if p["head"]["sha"] == head_sha]
    if len(prs) != 1:
        raise SystemExit(f"expected exactly one open PR at {head_sha[:8]}, found {len(prs)}")
    return prs[0]


def pr_files(repo: str, number: int) -> list[dict]:
    files = json.loads(gh("api", "--paginate", "--slurp", f"repos/{repo}/pulls/{number}/files?per_page=100"))
    return [f for page in files for f in page]


def check_files(files: list[dict]) -> set[str]:
    """The PR may only ADD submissions/<puzzle>/<name>.solution|.json. Returns the .solution paths."""
    if not files or len(files) > pc.MAX_FILES_PER_PR:
        raise pc.Rejected("wrong number of files")
    sols, jsons = set(), set()
    for f in files:
        if f["status"] != "added":
            raise pc.Rejected(f"only added files are allowed: {f['filename'][:80]}")
        _, _, ext = pc.split_path(f["filename"])
        (sols if ext == "solution" else jsons).add(f["filename"].rsplit(".", 1)[0])
    if sols != jsons:
        raise pc.Rejected("every .solution needs a sibling .json and the other way round")
    return {s + ".solution" for s in sols}


def do_merge(repo: str, result_path: Path, head_sha: str) -> None:
    result = load_result(result_path)
    if not result["ok"] or result.get("head_sha") != head_sha:
        raise SystemExit("verify result is not a pass for this head commit")
    items = [pc.check_item(i) for i in result["items"]]
    pr = find_pr(repo, head_sha)
    number = pr["number"]
    sols = check_files(pr_files(repo, number))
    if {i["path"] for i in items} != sols or len(items) != len(sols):
        raise SystemExit("verify result does not cover exactly the files in the PR")
    idx = pc.load_index(INDEX.read_bytes() if INDEX.exists() else None)
    known = pc.index_layouts(idx)
    layouts = [i["layout_sha256"] for i in items]
    if len(set(layouts)) != len(layouts) or known & set(layouts):
        gh("pr", "comment", str(number), "--repo", repo, "--body",
           "Not merged: this exact machine layout was recorded by another submission that merged first.")
        raise SystemExit("duplicate layout at merge time")
    gh("pr", "merge", str(number), "--repo", repo, "--squash", "--match-head-commit", head_sha,
       "--subject", f"Add {len(items)} submission(s) (PR #{number})", "--body", "")
    merged = api(f"repos/{repo}/pulls/{number}")
    if not merged.get("merged") or not re.fullmatch(r"[0-9a-f]{40}", merged.get("merge_commit_sha") or ""):
        raise SystemExit("PR did not merge")
    subprocess.run(["git", "fetch", "origin", BASE_BRANCH], check=True)
    subprocess.run(["git", "reset", "--hard", f"origin/{BASE_BRANCH}"], check=True)
    # Recompute the hashes from the merged bytes; only the metrics come from the sandboxed verify run.
    idx = pc.load_index(INDEX.read_bytes() if INDEX.exists() else None)
    for it in items:
        data = Path(it["path"]).read_bytes()
        if pc.sha256_hex(data) != it["sha256"] or layout_sha256(data) != it["layout_sha256"]:
            raise SystemExit(f"merged file differs from the verified one: {it['path']}")
        idx["records"].append({**it, "pr": number, "submitted_by": pr["user"]["login"],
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


def do_comment(repo: str, result_path: Path, head_sha: str) -> None:
    pr = find_pr(repo, head_sha)
    try:
        errors = load_result(result_path).get("errors", [])
    except (pc.Rejected, OSError):
        errors = ["the verification run did not produce a result"]
    lines = [SAFE_TEXT.sub("?", str(e))[:240] for e in errors[:10]] if isinstance(errors, list) else []
    body = "Not merged. Verification failed:\n\n" + "\n".join(f"- {line}" for line in lines or ["unknown reason"]) + \
           "\n\nFix the files and push to this branch; the check re-runs on every push."
    gh("pr", "comment", str(pr["number"]), "--repo", repo, "--body", body)


def main() -> int:
    mode, result = sys.argv[1], Path(sys.argv[2])
    repo, head = os.environ["REPO"], os.environ["HEAD_SHA"]
    try:
        {"merge": do_merge, "comment": do_comment}[mode](repo, result, head)
    except pc.Rejected as e:
        print(f"rejected: {e}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
