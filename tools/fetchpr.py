#!/usr/bin/env python3
"""Fetch a PR's submission files as DATA through the GitHub API. Nothing from the PR is ever checked out or run.

Used by both pipeline jobs (the second job re-fetches independently). Every file is size-capped before its
content is used: the contents API reports the size first and omits the body of anything over 1 MB.

  fetchpr.py --repo owner/name --pr 12 --head-sha <40 hex> --out data/ --result result.json
Env: GH_TOKEN. On rejection writes {"ok": false, "errors": [...]} to --result and exits 1.
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import json
import re
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import pyxcheck as pc  # noqa: E402

BASE_BRANCH = "main"
HEX40 = re.compile(r"^[0-9a-f]{40}$")
REPO_RE = re.compile(r"^[A-Za-z0-9_.-]{1,100}/[A-Za-z0-9_.-]{1,100}$")


def gh_json(path: str, *extra: str):
    r = subprocess.run(["gh", "api", *extra, path], capture_output=True, text=True, timeout=120)
    if r.returncode != 0:
        raise pc.Rejected(f"GitHub API call failed ({path.split('?')[0].rsplit('/', 1)[-1][:40]})")
    return json.loads(r.stdout)


def git_blob_sha(data: bytes) -> str:
    return hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()  # noqa: S324 (git object id, not security)


def fetch_pr(repo: str, number: int, head_sha: str, out: Path) -> dict:
    """Validate the PR and write its files under `out`. Returns {number, head_sha, user, files: [path]}."""
    if not REPO_RE.match(repo) or not HEX40.match(head_sha) or type(number) is not int or number < 1:
        raise pc.Rejected("bad repo, PR number or head sha")
    pr = gh_json(f"repos/{repo}/pulls/{number}")
    if pr.get("state") != "open" or pr["base"]["ref"] != BASE_BRANCH or pr["base"]["repo"]["full_name"] != repo:
        raise pc.Rejected("the PR is not open against main")
    if pr["head"]["sha"] != head_sha:
        raise pc.Rejected("the PR head moved since this run started")
    head_repo = (pr["head"].get("repo") or {}).get("full_name", "")
    if not REPO_RE.match(head_repo):
        raise pc.Rejected("the PR's source repository is not available")
    n_changed = pr.get("changed_files")
    if type(n_changed) is not int or not 1 <= n_changed <= pc.MAX_FILES_PER_PR:
        raise pc.Rejected(f"a PR may change 1 to {pc.MAX_FILES_PER_PR} files")
    files = gh_json(f"repos/{repo}/pulls/{number}/files?per_page=100")
    if len(files) != n_changed:
        raise pc.Rejected("file list does not match the PR")
    errors, stems = [], {}
    for f in files:
        try:
            if f.get("status") != "added":
                raise pc.Rejected(f"only new files are allowed: {str(f.get('filename'))[:80]}")
            pdir, stem, ext = pc.split_path(f["filename"])
            stems.setdefault(f"submissions/{pdir}/{stem}", set()).add(ext)
        except pc.Rejected as e:
            errors.append(str(e))
    errors += [f"{s}: needs both a .solution and a .json" for s, x in sorted(stems.items()) if x != {"solution", "json"}]
    if errors:
        raise pc.Rejected("; ".join(errors))
    for f in files:
        path = f["filename"]
        meta = gh_json(f"repos/{head_repo}/contents/{path}?ref={head_sha}")
        cap = pc.MAX_SOLUTION_BYTES if path.endswith(".solution") else pc.MAX_META_BYTES
        if not isinstance(meta, dict) or meta.get("type") != "file" or type(meta.get("size")) is not int:
            raise pc.Rejected(f"not a regular file: {path[:80]}")
        if meta["size"] > cap:
            raise pc.Rejected(f"{path[:80]} is larger than {cap // 1024} KB")
        if meta.get("encoding") != "base64" or not isinstance(meta.get("content"), str):
            raise pc.Rejected(f"could not read {path[:80]}")
        data = base64.b64decode(meta["content"])
        if len(data) != meta["size"] or git_blob_sha(data) != f.get("sha"):
            raise pc.Rejected(f"{path[:80]} does not match the PR's file listing")
        dest = out / path
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(data)
    return {"number": number, "head_sha": head_sha, "user": pr["user"]["login"], "files": sorted(f["filename"] for f in files)}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--repo", required=True)
    ap.add_argument("--pr", type=int, required=True)
    ap.add_argument("--head-sha", required=True)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--result", type=Path, required=True)
    a = ap.parse_args()
    try:
        manifest = fetch_pr(a.repo, a.pr, a.head_sha, a.out)
    except pc.Rejected as e:
        a.result.write_text(json.dumps({"ok": False, "head_sha": a.head_sha, "errors": [str(e)], "items": []}))
        print(f"REJECTED: {e}")
        return 1
    (a.out / "manifest.json").write_text(json.dumps(manifest))
    print(f"fetched {len(manifest['files'])} files at {a.head_sha[:8]}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
