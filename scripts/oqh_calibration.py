#!/usr/bin/env python3
"""oqh_calibration.py — materialize oQh v2 calibration windows from a run.

Reads the rendered documents sidecar written by prep_calibration.py's render
stage and writes token windows for oQh v2's refine pass:

  oqh-calib-<profile>.json       240 x 512 tokens by default
  oqh-calib-long-<profile>.json  optional long windows (agent sessions)

The windows are 100% the model's own rendered answers and agent sessions. The
loader is deliberately token based: patching omlx's _load_oqe_refine_calibration
returns these token IDs directly, so re-tokenizing can never shift a window.

Run with the oMLX venv Python (needs transformers for the source tokenizer):

  python scripts/oqh_calibration.py --prep ~/oqup/runs/v2/prep \
      --profile profile --source <bf16 model dir> \
      --mix corpus=47,agent=21,legal=15,generic=13,broad=4

The mix is normalized over the groups present in the documents. A heldout unit
in the sidecar is a hard error. Windows are sampled deterministically from the
sorted document set, so rerunning the same inputs reproduces the same file.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import random
import sys
from pathlib import Path

DEFAULT_MIX = "corpus=47,agent=21,legal=15,generic=13,broad=4"
MIX_GROUPS = ("corpus", "agent", "legal", "generic", "broad")
ALIASES = {"passage": "corpus"}


def _find_answers_dir(prep: Path, profile: str) -> Path:
    if (prep / "answers").is_dir():
        hits = sorted(p.parent for p in (prep / "answers").glob(f"*/render-{profile}.json"))
        if len(hits) == 1:
            return hits[0]
        if len(hits) > 1:
            raise SystemExit(
                f"several answers dirs have render-{profile}.json; pass --answers-dir: "
                + ", ".join(str(p) for p in hits)
            )
    raise SystemExit(
        f"no render-{profile}.json under {prep}/answers; rerun the render stage"
    )


def _read_jsonl(path: Path) -> list[dict]:
    if not path.exists():
        return []
    return [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines() if x.strip()]


def _write_json(path: Path, obj: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(obj, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    tmp.replace(path)


def _parse_mix(text: str) -> dict[str, float]:
    out: dict[str, float] = {}
    for part in text.split(","):
        k, sep, v = part.strip().partition("=")
        if not sep or k not in MIX_GROUPS:
            raise SystemExit(f"bad --mix group {part!r}; use {','.join(MIX_GROUPS)}")
        try:
            w = float(v)
        except ValueError:
            raise SystemExit(f"bad --mix weight {v!r} for {k}")
        if w < 0:
            raise SystemExit(f"negative --mix weight for {k}")
        out[k] = w
    if not any(out.values()):
        raise SystemExit("--mix has no positive weight")
    return out


def _counts(total: int, present: dict[str, float]) -> dict[str, int]:
    """Largest-remainder allocation of total windows to present groups."""
    weights = {g: w for g, w in present.items() if w > 0}
    if not weights:
        raise SystemExit("no documents for a positive --mix group")
    s = sum(weights.values())
    raw = {g: total * w / s for g, w in weights.items()}
    counts = {g: int(v) for g, v in raw.items()}
    left = total - sum(counts.values())
    order = sorted(weights, key=lambda g: (-(raw[g] - counts[g]), MIX_GROUPS.index(g)))
    for g in order[:left]:
        counts[g] += 1
    return {g: n for g, n in counts.items() if n}


def _hash_ids(ids: list[int]) -> str:
    import struct
    h = hashlib.sha256()
    for i in ids:
        h.update(struct.pack("<i", int(i)))
    return h.hexdigest()


def _tokenize(tokenizer, text: str) -> list[int]:
    ids = tokenizer.encode(text, add_special_tokens=False)
    if hasattr(ids, "tolist"):
        ids = ids.tolist()
    return [int(i) for i in ids]


def _load_docs(path: Path, heldout: dict[str, list], group_aliases: dict[str, str]) -> list[dict]:
    docs = _read_jsonl(path)
    if not docs:
        raise SystemExit(f"no documents at {path}; rerun render")
    held = {(g, unit) for g, units in heldout.items() for unit in units}
    out = []
    for d in docs:
        g = group_aliases.get(d.get("group"), d.get("group"))
        if g not in MIX_GROUPS:
            continue
        unit = d.get("task") if g == "agent" else d.get("id")
        if unit is not None and (g, unit) in held:
            raise SystemExit(f"heldout unit {unit!r} found in {path} (group {g}); refusing")
        if not d.get("text"):
            continue
        out.append({**d, "group": g})
    docs_sorted = sorted(out, key=lambda d: str(d.get("key", "")))
    return docs_sorted


def _sample_windows(docs: list[dict], counts: dict[str, int], seq: int, rng: random.Random,
                    tokenizer, *, long_window: bool) -> tuple[list[dict], dict]:
    """Sample windows from a group's documents, deterministic in sorted key order."""
    by_group: dict[str, list[dict]] = {}
    for d in docs:
        by_group.setdefault(d["group"], []).append(d)
    windows: list[dict] = []
    source_counts: dict[str, int] = {}
    for group, n in counts.items():
        group_docs = by_group.get(group, [])
        if not group_docs:
            continue
        pieces: list[tuple[str, list[int]]] = []
        if long_window:
            # Long windows stay inside a whole agent session / long document.
            for d in group_docs:
                ids = _tokenize(tokenizer, d["text"])
                if len(ids) >= seq:
                    pieces.append((str(d.get("key")), ids))
            if not pieces:
                raise SystemExit(f"long: no document in group {group!r} reaches {seq} tokens")
        else:
            # Short windows may cross short answer boundaries; long sessions
            # still contribute their full token pool.
            for d in group_docs:
                ids = _tokenize(tokenizer, d["text"])
                if ids:
                    pieces.append((str(d.get("key")), ids))
        total = sum(len(ids) for _, ids in pieces)
        if total < seq:
            raise SystemExit(f"group {group!r} has only {total} tokens; need {seq} per window")
        if long_window:
            starts: list[tuple[int, int, str]] = []
            for pi, (key, ids) in enumerate(pieces):
                if len(ids) >= seq:
                    starts.append((0, len(ids) - seq + 1, key))
            for _ in range(n):
                pi = rng.randrange(len(pieces))
                key, ids = pieces[pi]
                if len(ids) < seq:
                    # pick the next long enough piece deterministically
                    for k in range(len(pieces)):
                        key, ids = pieces[(pi + k) % len(pieces)]
                        if len(ids) >= seq:
                            break
                lo = 0
                hi = len(ids) - seq
                start = rng.randrange(lo, hi + 1) if hi > 0 else 0
                win = ids[start:start + seq]
                windows.append({"group": group, "key": key, "start": start,
                                "tokens": win})
                source_counts[group] = source_counts.get(group, 0) + 1
        else:
            flat: list[int] = []
            for _, ids in pieces:
                flat.extend(ids)
            hi = len(flat) - seq
            for _ in range(n):
                start = rng.randrange(hi + 1) if hi > 0 else 0
                win = flat[start:start + seq]
                windows.append({"group": group, "key": pieces[0][0] if len(pieces) == 1 else "group",
                                "start": start, "tokens": win})
                source_counts[group] = source_counts.get(group, 0) + 1
    return windows, source_counts


def _make_artifact(kind: str, model: str, profile: str, source: str, tokenizer,
                   docs: list[dict], mix: dict[str, float], counts: dict[str, int],
                   seq: int, seed: int, rng: random.Random, long_window: bool,
                   docs_path: Path) -> dict:
    windows, source_counts = _sample_windows(
        docs, counts, seq, rng, tokenizer, long_window=long_window)
    rng.shuffle(windows)
    flat = [{"group": w["group"], "key": w["key"], "start": w["start"],
             "tokens": w["tokens"]} for w in windows]
    token_ids = [i for w in flat for i in w["tokens"]]
    meta = {
        "schema": 1,
        "kind": kind,
        "model": model,
        "profile": profile,
        "source": source,
        "tokenizer": getattr(tokenizer, "name_or_path", source),
        "seed": seed,
        "seq_length": seq,
        "samples": len(flat),
        "mix": mix,
        "planned": counts,
        "sampled": source_counts,
        "documents": str(docs_path),
        "documents_sha256": hashlib.sha256(docs_path.read_bytes()).hexdigest(),
        "tokens_sha256": _hash_ids(token_ids),
        "window_count": len(flat),
        "token_count": len(token_ids),
    }
    return {**meta, "windows": flat}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--prep", default="~/oqup/prep/default", help="prep output folder")
    ap.add_argument("--answers-dir", help="answers/<model> folder (default: found under --prep)")
    ap.add_argument("--profile", choices=["profile", "generic"], default="profile")
    ap.add_argument("--model", default="Qwen3.8-Flash-Next", help="model name recorded in metadata")
    ap.add_argument("--source", help="source model folder (tokenizer); default: render summary source")
    ap.add_argument("--mix", default=DEFAULT_MIX, help="group token shares")
    ap.add_argument("--samples", type=int, default=240, help="short windows (default 240)")
    ap.add_argument("--seq-length", type=int, default=512, help="short window tokens (default 512)")
    ap.add_argument("--sensitivity", action="store_true",
                    help="also write the 64 x 256 oQ sensitivity artifact")
    ap.add_argument("--sens-samples", type=int, default=64)
    ap.add_argument("--sens-seq-length", type=int, default=256)
    ap.add_argument("--long", action="store_true", help="also write the long-window artifact")
    ap.add_argument("--long-samples", type=int, default=30, help="long windows (default 30)")
    ap.add_argument("--long-seq-length", type=int, default=4096, help="long window tokens (default 4096)")
    ap.add_argument("--long-mix", default=DEFAULT_MIX, help="long-window group shares")
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--out", help="short artifact path (default answers-dir/oqh-calib-<profile>.json)")
    ap.add_argument("--long-out", help="long artifact path")
    ap.add_argument("--dry-run", action="store_true", help="print the plan, write nothing")
    args = ap.parse_args(argv)

    try:
        from transformers import AutoTokenizer
    except ImportError:
        print("oqh_calibration needs `transformers`: run it with the oMLX venv python", file=sys.stderr)
        return 1

    prep = Path(args.prep).expanduser()
    adir = Path(args.answers_dir).expanduser() if args.answers_dir else _find_answers_dir(prep, args.profile)
    render_path = adir / f"render-{args.profile}.json"
    if not render_path.exists():
        print(f"missing {render_path}; rerun the render stage", file=sys.stderr)
        return 1
    render = json.loads(render_path.read_text(encoding="utf-8"))
    source = args.source or render.get("source")
    if not source:
        print("pass --source <model dir> (the render summary has no source)", file=sys.stderr)
        return 1
    tokenizer = AutoTokenizer.from_pretrained(source, trust_remote_code=False)
    docs_path = adir / f"documents-{args.profile}.jsonl"
    docs = _load_docs(docs_path, render.get("heldout") or {}, ALIASES)
    if not docs:
        print(f"no usable documents in {docs_path}", file=sys.stderr)
        return 1

    mix = _parse_mix(args.mix)
    present = {g: sum(1 for d in docs if d["group"] == g) for g in mix}
    present = {g: n for g, n in present.items() if n and mix[g] > 0}
    if not present:
        print("no document group matches --mix", file=sys.stderr)
        return 1
    counts = _counts(args.samples, {g: mix[g] for g in present})

    print(f"oqh_calibration: {len(docs)} documents, {sum(d['tokens'] for d in docs):,} tokens "
          f"from {docs_path}", flush=True)
    print(f"oqh_calibration: {args.samples} x {args.seq_length} tokens, groups {counts}, "
          f"seed {args.seed}", flush=True)
    if args.dry_run:
        return 0

    rng = random.Random(args.seed)
    out = Path(args.out).expanduser() if args.out else adir / f"oqh-calib-{args.profile}.json"
    artifact = _make_artifact("oqh-calib", args.model, args.profile, source, tokenizer,
                              docs, mix, counts, args.seq_length, args.seed, rng,
                              False, docs_path)
    _write_json(out, artifact)
    print(f"oqh_calibration: wrote {out} ({artifact['samples']} x {artifact['seq_length']} "
          f"= {artifact['token_count']:,} tokens)", flush=True)

    if args.sensitivity:
        sens_mix = _parse_mix(args.mix)
        sens_present = {g: sum(1 for d in docs if d["group"] == g) for g in sens_mix}
        sens_present = {g: n for g, n in sens_present.items() if n and sens_mix[g] > 0}
        sens_counts = _counts(args.sens_samples, {g: sens_mix[g] for g in sens_present})
        sout = adir / f"oqh-calib-sens-{args.profile}.json"
        srng = random.Random(args.seed)
        sartifact = _make_artifact("oqh-calib-sens", args.model, args.profile, source, tokenizer,
                                   docs, sens_mix, sens_counts, args.sens_seq_length,
                                   args.seed, srng, False, docs_path)
        _write_json(sout, sartifact)
        print(f"oqh_calibration: wrote {sout} ({sartifact['samples']} x {sartifact['seq_length']} "
              f"= {sartifact['token_count']:,} tokens)", flush=True)

    if args.long:
        long_path = Path(render.get("long_documents_meta") or adir / f"long-documents-{args.profile}.jsonl").expanduser()
        long_docs = _load_docs(long_path, render.get("heldout") or {}, ALIASES)
        if not long_docs:
            print(f"no long documents in {long_path}; rerun render", file=sys.stderr)
            return 1
        long_mix = _parse_mix(args.long_mix)
        long_present = {g: sum(1 for d in long_docs if d["group"] == g) for g in long_mix}
        long_present = {g: n for g, n in long_present.items() if n and long_mix[g] > 0}
        long_counts = _counts(args.long_samples, {g: long_mix[g] for g in long_present})
        lout = Path(args.long_out).expanduser() if args.long_out else adir / f"oqh-calib-long-{args.profile}.json"
        lrng = random.Random(args.seed)
        lartifact = _make_artifact("oqh-calib-long", args.model, args.profile, source, tokenizer,
                                   long_docs, long_mix, long_counts, args.long_seq_length,
                                   args.seed, lrng, True, long_path)
        lartifact["long_min_document_tokens"] = args.long_seq_length
        _write_json(lout, lartifact)
        print(f"oqh_calibration: wrote {lout} ({lartifact['samples']} x {lartifact['seq_length']} "
              f"= {lartifact['token_count']:,} tokens)", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
