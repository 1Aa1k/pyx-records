#!/usr/bin/env python3
"""Verify a submission PR. Runs in the `pull_request` workflow: fork code, read-only token, no secrets.

  verify.py --omsim ./omsim --puzzles <dir of *.puzzle> --head-sha <sha> --out result.json

Looks at the PR's merge commit (HEAD) against its base parent (HEAD^1). Writes result.json (ok, errors,
items) and exits 1 on any problem. Nothing here trusts the claimed score: metrics come from omsim.
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import pyxcheck as pc  # noqa: E402
from fingerprint import layout_sha256  # noqa: E402

OMSIM_TIMEOUT_S = 120


def git(*args: str) -> bytes:
    return subprocess.run(["git", *args], check=True, capture_output=True).stdout


def changed() -> list[tuple[str, str, str]]:
    """(status, new mode, path) for every file the PR changes versus its base."""
    raw = git("diff", "--raw", "--no-renames", "-z", "HEAD^1", "HEAD").split(b"\0")
    out, i = [], 0
    while i + 1 < len(raw) and raw[i]:
        meta = raw[i].decode().lstrip(":").split()
        out.append((meta[4], meta[1], raw[i + 1].decode("utf-8", "replace")))
        i += 2
    return out


def base_index() -> dict:
    try:
        return pc.load_index(git("show", "HEAD^1:index.json"))
    except subprocess.CalledProcessError:
        return pc.load_index(None)


def run_omsim(omsim: str, puzzle_file: Path, solution: Path) -> dict[str, int]:
    cmd = [omsim, "-p", str(puzzle_file)]
    for name, _ in pc.METRICS:
        cmd += ["-m", name]
    cmd.append(str(solution))
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=OMSIM_TIMEOUT_S)
    except subprocess.TimeoutExpired:
        raise pc.Rejected("simulation timed out") from None
    vals: dict[str, int] = {}
    for line in r.stdout.splitlines():
        name, _, rest = line.partition(": ")
        for om, key in pc.METRICS:
            if name == om:
                try:
                    vals[key] = int(float(rest))
                except ValueError:
                    raise pc.Rejected("simulator rejected the solution") from None
    if r.returncode != 0 or set(vals) != set(pc.METRIC_KEYS):
        raise pc.Rejected("simulator did not accept the solution (it does not solve the puzzle, or breaks a rule)")
    return pc.check_metrics(vals)


def verify_one(stem_path: str, omsim: str, puzzles: Path, aliases: dict, seen: set[str]) -> dict:
    sol, meta_path = Path(f"{stem_path}.solution"), Path(f"{stem_path}.json")
    for p in (sol, meta_path):
        if p.is_symlink() or not p.is_file():
            raise pc.Rejected(f"missing or not a regular file: {p.name}")
    if sol.stat().st_size > pc.MAX_SOLUTION_BYTES:
        raise pc.Rejected("solution is larger than 256 KB")
    data = sol.read_bytes()
    meta = pc.parse_meta(meta_path.read_bytes())
    puzzle = pc.canonical_puzzle(pc.solution_puzzle(data), aliases)
    if not pc.PUZZLE_RE.match(puzzle):
        raise pc.Rejected("puzzle id in the file is not a plain id")
    if stem_path.split("/")[1] != puzzle:
        raise pc.Rejected(f"folder must be submissions/{puzzle}/ (the puzzle this solution is for)")
    pfile = puzzles / f"{puzzle}.puzzle"
    if not pfile.is_file():
        raise pc.Rejected(f"puzzle {puzzle} is not supported yet (no public puzzle file for it)")
    layout = layout_sha256(data)
    if layout in seen:
        raise pc.Rejected("duplicate: this exact machine layout is already recorded (names and scores do not matter)")
    seen.add(layout)
    return {"path": f"{stem_path}.solution", "puzzle": puzzle, "sha256": pc.sha256_hex(data), "layout_sha256": layout,
            "metrics": run_omsim(omsim, pfile, sol), **meta}


def check_pr(a, aliases: dict) -> tuple[list[str], list[dict]]:
    errors: list[str] = []
    items: list[dict] = []
    files = changed()
    if not files:
        return ["the PR changes no files"], []
    if len(files) > pc.MAX_FILES_PER_PR:
        return [f"too many files ({len(files)} > {pc.MAX_FILES_PER_PR})"], []
    stems: dict[str, set[str]] = {}
    for status, mode, path in files:
        try:
            if status != "A" or mode != "100644":
                raise pc.Rejected(f"only new regular files are allowed (status {status}): {path[:80]}")
            pdir, stem, ext = pc.split_path(path)
            stems.setdefault(f"submissions/{pdir}/{stem}", set()).add(ext)
        except pc.Rejected as e:
            errors.append(str(e))
    for stem_path, exts in sorted(stems.items()):
        if exts != {"solution", "json"}:
            errors.append(f"{stem_path}: needs both a .solution and a .json")
    if errors:
        return errors, []
    seen = pc.index_layouts(base_index())
    for stem_path in sorted(stems):
        try:
            items.append(verify_one(stem_path, a.omsim, a.puzzles, aliases, seen))
        except pc.Rejected as e:
            errors.append(f"{stem_path}: {e}")
    return errors, items


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--omsim", required=True)
    ap.add_argument("--puzzles", type=Path, required=True)
    ap.add_argument("--head-sha", required=True)
    ap.add_argument("--out", type=Path, required=True)
    a = ap.parse_args()
    aliases = json.loads((Path(__file__).resolve().parent / "puzzle_aliases.json").read_text())
    try:
        errors, items = check_pr(a, aliases)
    except (pc.Rejected, subprocess.CalledProcessError, OSError) as e:
        errors, items = [f"verification could not run: {type(e).__name__}"], []
    ok = not errors
    a.out.write_text(json.dumps({"ok": ok, "head_sha": a.head_sha, "errors": errors, "items": items if ok else []}, indent=2))
    for e in errors:
        print(f"REJECTED: {e}")
    for it in items if ok else []:
        print(f"OK {it['path']} {it['metrics']} layout {it['layout_sha256'][:12]}")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
# x
