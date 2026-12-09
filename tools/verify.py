#!/usr/bin/env python3
"""Verify a submission PR. Runs in the `pull_request` workflow: fork code, read-only token, no secrets.

  verify.py --omsim ./omsim --puzzles <dir of *.puzzle> --data data --head-sha <sha> --out result.json

Reads the PR files that fetchpr.py wrote under --data (data only, never executed) and the base checkout's
index.json. Writes result.json (ok, errors, items) and exits 1 on any problem. Nothing here trusts the claimed score: metrics come from omsim.
"""
from __future__ import annotations

import argparse
import json
import resource
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import pyxcheck as pc  # noqa: E402
from fingerprint import layout_sha256  # noqa: E402

OMSIM_TIMEOUT_S = 120


def base_index() -> dict:
    """index.json of the trusted base checkout (the working directory), not anything from the PR."""
    idx = Path("index.json")
    return pc.load_index(idx.read_bytes() if idx.is_file() else None)


def _limits() -> None:  # applied to the omsim child: it parses hostile bytes
    resource.setrlimit(resource.RLIMIT_AS, (2 << 30, 2 << 30))
    resource.setrlimit(resource.RLIMIT_CPU, (100, 100))
    resource.setrlimit(resource.RLIMIT_FSIZE, (1 << 20, 1 << 20))


def run_omsim(omsim: str, puzzle_file: Path, solution: Path) -> dict[str, int]:
    cmd = [omsim, "-p", str(puzzle_file)]
    for name, _ in pc.METRICS:
        cmd += ["-m", name]
    cmd.append(str(solution))
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=OMSIM_TIMEOUT_S, preexec_fn=_limits)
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


def verify_one(data_dir: Path, stem_path: str, omsim: str, puzzles: Path, aliases: dict, seen: set[str]) -> dict:
    sol, meta_path = data_dir / f"{stem_path}.solution", data_dir / f"{stem_path}.json"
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
    manifest = json.loads((a.data / "manifest.json").read_text())
    if manifest.get("head_sha") != a.head_sha:
        return ["fetched data is for a different commit"], []
    stems = sorted({f.rsplit(".", 1)[0] for f in manifest["files"] if f.endswith(".solution")})
    seen = pc.index_layouts(base_index())
    errors: list[str] = []
    items: list[dict] = []
    for stem_path in stems:
        try:
            items.append(verify_one(a.data, stem_path, a.omsim, a.puzzles, aliases, seen))
        except pc.Rejected as e:
            errors.append(f"{stem_path}: {e}")
    return errors, items


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--omsim", required=True)
    ap.add_argument("--puzzles", type=Path, required=True)
    ap.add_argument("--head-sha", required=True)
    ap.add_argument("--data", type=Path, required=True)
    ap.add_argument("--out", type=Path, required=True)
    a = ap.parse_args()
    aliases = json.loads((Path(__file__).resolve().parent / "puzzle_aliases.json").read_text())
    try:
        errors, items = check_pr(a, aliases)
    except (pc.Rejected, ValueError, KeyError, OSError) as e:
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
