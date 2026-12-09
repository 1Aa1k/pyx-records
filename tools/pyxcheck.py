"""Shared rules for the intake: what a submission PR may contain and what a result looks like.

Used by verify.py (runs on pull_request, no secrets) and merge.py (runs after verify, minimal permissions).
Pure standard library. Everything parsed here is hostile input: bounds are checked, errors are raised.
"""
from __future__ import annotations

import hashlib
import json
import re

from fingerprint import FingerprintError, layout_sha256, _string, _u32

MAX_SOLUTION_BYTES = 256 * 1024
MAX_META_BYTES = 8 * 1024
MAX_FILES_PER_PR = 20  # 10 submissions (a .solution plus a .json each)
PATH_RE = re.compile(r"^submissions/([A-Za-z0-9_-]{1,40})/([A-Za-z0-9][A-Za-z0-9._-]{0,79})\.(solution|json)$")
AUTHOR_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,38}$")
PUZZLE_RE = re.compile(r"^[A-Za-z0-9_-]{1,40}$")
HEX64 = re.compile(r"^[0-9a-f]{64}$")
META_KEYS = {"author", "ai_assisted", "tool", "notes"}
# omsim metric name -> key in the result
METRICS = (("cost", "cost"), ("cycles", "cycles"), ("area", "area"), ("instructions", "instructions"),
           ("height", "height"), ("width*2", "width_x2"), ("minimum hexagon", "bounding_hex"), ("overlap", "overlap"))
METRIC_KEYS = tuple(k for _, k in METRICS)
MAX_METRIC = 10**9
CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")


class Rejected(ValueError):
    """The submission (or result) is not acceptable. The message is safe to show the submitter."""


def canonical_puzzle(puzzle: str, aliases: dict[str, str]) -> str:
    return aliases.get(puzzle, puzzle)


def solution_puzzle(data: bytes) -> str:
    """The puzzle id string stored in a .solution file. Raises Rejected if the file is not a v7 solution."""
    try:
        layout_sha256(data)  # full structural check first
        _, i = _u32(data, 0)
        raw, _ = _string(data, i)
        return raw.decode("utf-8")
    except (FingerprintError, UnicodeDecodeError) as e:
        raise Rejected(f"not a valid .solution file: {e}") from None


def parse_meta(raw: bytes) -> dict:
    """Validate the sibling .json. Returns {author, ai_assisted, tool, notes}."""
    if len(raw) > MAX_META_BYTES:
        raise Rejected("metadata .json is larger than 8 KB")
    try:
        obj = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError, RecursionError):
        raise Rejected("metadata .json is not valid UTF-8 JSON") from None
    if not isinstance(obj, dict):
        raise Rejected("metadata .json must be a JSON object")
    if set(obj) - META_KEYS:
        raise Rejected("metadata .json has unknown keys (allowed: author, ai_assisted, tool, notes)")
    author = obj.get("author")
    if not isinstance(author, str) or not AUTHOR_RE.match(author):
        raise Rejected("author must be a handle: 1-39 characters from A-Z a-z 0-9 _ . -, starting with a letter or digit")
    if not isinstance(obj.get("ai_assisted"), bool):
        raise Rejected("ai_assisted must be true or false")
    out = {"author": author, "ai_assisted": obj["ai_assisted"]}
    for key, limit in (("tool", 100), ("notes", 1000)):
        v = obj.get(key, "")
        if not isinstance(v, str) or len(v) > limit or CONTROL.search(v):
            raise Rejected(f"{key} must be text of at most {limit} characters")
        out[key] = v
    return out


def split_path(path: str) -> tuple[str, str, str]:
    """('puzzle dir', 'stem', 'ext') for an allowed submission path, else Rejected."""
    m = PATH_RE.match(path)
    if not m:
        raise Rejected(f"path not allowed (use submissions/<puzzle>/<name>.solution or .json): {path[:80]}")
    return m.group(1), m.group(2), m.group(3)


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def load_index(raw: bytes | None) -> dict:
    if raw is None:
        return {"version": 1, "records": []}
    try:
        idx = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        raise Rejected("index.json is not valid JSON") from None
    if not isinstance(idx, dict) or idx.get("version") != 1 or not isinstance(idx.get("records"), list):
        raise Rejected("index.json has the wrong shape")
    return idx


def index_layouts(idx: dict) -> set[str]:
    return {r["layout_sha256"] for r in idx["records"] if isinstance(r, dict) and HEX64.match(str(r.get("layout_sha256")))}


def check_metrics(m) -> dict[str, int]:
    if not isinstance(m, dict) or set(m) != set(METRIC_KEYS):
        raise Rejected("result metrics have the wrong keys")
    for k, v in m.items():
        if type(v) is not int or not 0 <= v <= MAX_METRIC:
            raise Rejected(f"metric {k} is not a small non-negative integer")
    if m["overlap"] != 0:
        raise Rejected("overlap is not zero")
    return {k: m[k] for k in METRIC_KEYS}


def check_item(it) -> dict:
    """Validate one item from a verify result.json (which is data from a sandbox, not trusted)."""
    if not isinstance(it, dict):
        raise Rejected("result item is not an object")
    path = it.get("path")
    if not isinstance(path, str):
        raise Rejected("result item has no path")
    puzzle_dir, _stem, ext = split_path(path)
    if ext != "solution":
        raise Rejected("result item path is not a .solution")
    for k in ("sha256", "layout_sha256"):
        if not isinstance(it.get(k), str) or not HEX64.match(it[k]):
            raise Rejected(f"result item {k} is not a sha256")
    puzzle = it.get("puzzle")
    if not isinstance(puzzle, str) or not PUZZLE_RE.match(puzzle) or puzzle != puzzle_dir:
        raise Rejected("result item puzzle does not match its folder")
    meta = parse_meta(json.dumps({k: it[k] for k in META_KEYS if k in it}).encode())
    return {"path": path, "puzzle": puzzle, "sha256": it["sha256"], "layout_sha256": it["layout_sha256"],
            "metrics": check_metrics(it.get("metrics")), **meta}
