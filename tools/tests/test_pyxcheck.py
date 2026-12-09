import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import pyxcheck as pc  # noqa: E402

GOOD = {"author": "bot-1", "ai_assisted": True, "tool": "x", "notes": "n"}


def test_meta_ok():
    assert pc.parse_meta(json.dumps(GOOD).encode())["author"] == "bot-1"


@pytest.mark.parametrize("bad", [
    b"[]", b"null", b"{", b"\xff\xfe", b"[" * 100000,
    json.dumps({**GOOD, "extra": 1}).encode(),
    json.dumps({**GOOD, "author": "../x"}).encode(),
    json.dumps({**GOOD, "author": ""}).encode(),
    json.dumps({**GOOD, "ai_assisted": "yes"}).encode(),
    json.dumps({**GOOD, "notes": "x" * 1001}).encode(),
    json.dumps({**GOOD, "tool": "a\x00b"}).encode(),
    json.dumps({**GOOD, "tool": 5}).encode(),
    b" " * 9000,
])
def test_meta_hostile_raises(bad):
    with pytest.raises(pc.Rejected):
        pc.parse_meta(bad)


@pytest.mark.parametrize("p", ["README.md", "submissions/../x.solution", "submissions/P1/.hidden.solution",
                               "submissions/P1/a.result.exe", "submissions/P1/sub/a.solution", ".github/workflows/x.yml",
                               "tools/verify.py", "index.json", "submissions/P 1/a.solution"])
def test_bad_paths(p):
    with pytest.raises(pc.Rejected):
        pc.split_path(p)


def test_good_path():
    assert pc.split_path("submissions/P019/a-b_1.v2.solution") == ("P019", "a-b_1.v2", "solution")


def test_solution_garbage_raises():
    for data in (b"", b"\x07\x00\x00\x00", b"\x07\x00\x00\x00\xff\xff\xff\xff\x0f", b"x" * 100):
        with pytest.raises(pc.Rejected):
            pc.solution_puzzle(data)


def test_metrics_reject_overlap_and_types():
    m = {k: 1 for k in pc.METRIC_KEYS}
    m["overlap"] = 0
    assert pc.check_metrics(m)["cost"] == 1
    for bad in ({**m, "overlap": 1}, {**m, "cost": -1}, {**m, "cost": 1.5}, {**m, "cost": True}, {**m, "cost": 10**12}, {"cost": 1}):
        with pytest.raises(pc.Rejected):
            pc.check_metrics(bad)


def test_index_shape():
    with pytest.raises(pc.Rejected):
        pc.load_index(b'{"version": 2, "records": []}')
    with pytest.raises(pc.Rejected):
        pc.load_index(b"nope")
    assert pc.load_index(None)["records"] == []
