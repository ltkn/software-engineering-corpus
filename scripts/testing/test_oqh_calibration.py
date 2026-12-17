#!/usr/bin/env python3
"""test_oqh_calibration.py — the oQh v2 calibration exporter's pure parts.

    python3 scripts/testing/test_oqh_calibration.py
"""
from __future__ import annotations

import json
import random
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parent.parent
sys.path.insert(0, str(REPO / "scripts"))
import oqh_calibration as oc


class FakeTokenizer:
    name_or_path = "fake-tokenizer"

    def encode(self, text: str, add_special_tokens: bool = False):
        return [(i * 7 + (ord(c) % 11)) % 1000 for i, c in enumerate(text)]


def docs(tmp: Path):
    p = tmp / "documents-profile.jsonl"
    rows = [
        {"key": "a", "group": "corpus", "file": "01-instruction-following.txt", "id": "a", "text": "alpha " * 100, "tokens": 100},
        {"key": "b", "group": "agent", "task": "task-1", "text": "beta " * 200, "tokens": 200},
        {"key": "c", "group": "legal", "id": "c", "text": "gamma " * 100, "tokens": 100},
        {"key": "d", "group": "generic", "id": "d", "text": "delta " * 100, "tokens": 100},
        {"key": "e", "group": "broad", "id": "e", "text": "eps " * 100, "tokens": 100},
    ]
    p.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
    return p


def main() -> int:
    counts = oc._counts(10, {"corpus": 47, "agent": 21, "legal": 15, "generic": 13, "broad": 4})
    assert sum(counts.values()) == 10 and set(counts) <= {"corpus", "agent", "legal", "generic", "broad"}, counts
    assert counts["corpus"] >= counts.get("agent", 0) >= counts.get("broad", 0), counts
    assert sum(oc._counts(240, {"corpus": 47, "agent": 21, "legal": 15, "generic": 13, "broad": 4}).values()) == 240
    mix = oc._parse_mix(oc.DEFAULT_MIX)
    assert set(mix) == set(oc.MIX_GROUPS), mix
    assert abs(sum(mix.values()) - 100.0) < 1e-9, mix
    assert oc._counts(240, mix) and sum(oc._counts(240, mix).values()) == 240
    assert oc._split_counts(3, ["a", "b"], {"a": 10, "b": 1}) == {"a": 2, "b": 1}
    print("ok   group and file/task counts sum to the requested windows")

    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        dp = docs(tmp)
        # the heldout agent task is refused, never silently sampled
        try:
            oc._load_docs(dp, {"agent": ["task-1"]}, oc.ALIASES)
            raise AssertionError("heldout not refused")
        except SystemExit:
            pass
        print("ok   heldout unit in the sidecar is refused")

        loaded = oc._load_docs(dp, {}, oc.ALIASES)
        assert {d["group"] for d in loaded} == {"corpus", "agent", "legal", "generic", "broad"}
        tok = FakeTokenizer()
        counts = {"corpus": 2, "agent": 1, "legal": 1, "generic": 1, "broad": 1}
        wins, sampled, strata = oc._sample_windows(loaded, counts, 32, random.Random(0), tok, long_window=False)
        assert len(wins) == 6 and all(len(w["tokens"]) == 32 for w in wins), wins
        assert sampled == counts, sampled
        assert strata and strata["task-1"] == 1 and strata["01-instruction-following"] == 2, strata
        long_wins, _, _ = oc._sample_windows(loaded, {"corpus": 1, "agent": 1}, 64,
                                             random.Random(0), tok, long_window=True)
        assert len(long_wins) == 2 and all(len(w["tokens"]) == 64 for w in long_wins)
        print("ok   short and long windows are rectangular and deterministic")

        art = oc._make_artifact("oqh-calib", "Qwen-test", "profile", "src", tok, loaded,
                                {"corpus": 47, "agent": 21, "legal": 15, "generic": 13, "broad": 4},
                                counts, 32, 0, random.Random(0), False, dp)
        assert art["samples"] == 6 and art["token_count"] == 6 * 32
        assert len(art["windows"]) == 6 and art["documents_sha256"] and art["tokens_sha256"]
        try:
            oc._load_docs(dp, {"agent": ["task-1"]}, oc.ALIASES)
            raise AssertionError("heldout refused")
        except SystemExit:
            pass
        print("ok   artifact metadata and token hash")

    # Dry run of the oMLX runner needs no oMLX checkout.
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        cal = tmp / "oqh-calib-profile.json"
        cal.write_text(json.dumps({"schema": 1, "seq_length": 512,
                                   "windows": [{"group": "corpus", "tokens": [1] * 512}]}))
        r = subprocess.run([str(REPO / "scripts/omlx_oqh.sh"), "5", "vtest", "--dry-run"],
                           env={**__import__("os").environ, "OQH_CALIB_JSON": str(cal),
                                "OQUP": str(tmp / "oqup"), "MODELS_OUT": str(tmp / "models-out")},
                           capture_output=True, text=True, timeout=60)
        assert r.returncode == 0, r.stdout + r.stderr
        assert "oQ5h (oQh v2 trellis)" in r.stdout and "dry run" in r.stdout, r.stdout
        assert "OQH_SENS_CALIB_JSON" not in r.stderr
        print("ok   omlx_oqh.sh dry-run prints the oQh v2 plan")
    print("all oQh calibration checks passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
