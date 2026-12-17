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
      --mix corpus=38,agent=21,legal=13,generic=11,broad=3,tools=4,chat=4,reasoning=4,general=2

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

DEFAULT_MIX = "corpus=38,agent=21,legal=13,generic=11,broad=3,tools=4,chat=4,reasoning=4,general=2"
MIX_GROUPS = ("corpus", "agent", "legal", "generic", "broad", "tools", "chat", "reasoning",
              "general")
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
    order = sorted(weights, key=lambda g: (-(raw[g] - counts[g]), g))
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


def _stratum_key(d: dict, group: str, stratify: bool) -> str:
    """The coverage stratum of a document: file for corpus/legal, task for agent."""
    if not stratify:
        return "__all__"
    if group in ("corpus", "legal"):
        f = d.get("file")
        return Path(str(f)).stem if f else "other"
    if group == "agent":
        t = d.get("task") or d.get("id")
        return str(t) if t else "other"
    return "__all__"


def _split_counts(total: int, names: list[str], weights: dict[str, float]) -> dict[str, int]:
    """Give every stratum one window when possible, then allocate the rest by weight."""
    names = sorted(names)
    if total <= 0 or not names:
        return {}
    pos = {k: max(0.0, float(weights.get(k, 1.0))) for k in names}
    if not any(pos.values()):
        pos = {k: 1.0 for k in names}
    if len(names) > total:
        return {k: 1 for k in sorted(names, key=lambda x: (-pos[x], x))[:total]}
    out = {k: 1 for k in names}
    left = total - len(names)
    if left:
        for k, v in _counts(left, pos).items():
            out[k] += v
    return out


def _sample_windows(docs: list[dict], counts: dict[str, int], seq: int, rng: random.Random,
                    tokenizer, *, long_window: bool,
                    strata_weights: dict[str, float] | None = None,
                    stratify: bool = True) -> tuple[list[dict], dict, dict]:
    """Sample windows by group, stratified by file (corpus/legal) or task (agent)."""
    by_group: dict[str, list[dict]] = {}
    for d in docs:
        by_group.setdefault(d["group"], []).append(d)
    windows: list[dict] = []
    source_counts: dict[str, int] = {}
    stratum_counts: dict[str, int] = {}
    for group, n in counts.items():
        group_docs = by_group.get(group, [])
        if not group_docs:
            continue
        strata: dict[str, list[dict]] = {}
        for d in group_docs:
            strata.setdefault(_stratum_key(d, group, stratify), []).append(d)
        pieces_by: dict[str, list[tuple[str, list[int]]]] = {}
        for sk, sdocs in sorted(strata.items()):
            pieces: list[tuple[str, list[int]]] = []
            for d in sdocs:
                ids = _tokenize(tokenizer, d["text"])
                if not ids:
                    continue
                if long_window and len(ids) < seq:
                    continue
                pieces.append((str(d.get("key")), ids))
            if pieces:
                pieces_by[sk] = pieces
        if not pieces_by:
            raise SystemExit(f"long: no document in group {group!r} reaches {seq} tokens"
                             if long_window else f"group {group!r} has no tokens")
        weights = {sk: (strata_weights.get(sk, 1.0) if strata_weights else 1.0)
                   for sk in pieces_by}
        alloc = _split_counts(n, list(pieces_by), weights)
        for sk in sorted(alloc):
            k = alloc[sk]
            pieces = pieces_by[sk]
            if not long_window:
                flat: list[int] = []
                for _, ids in pieces:
                    flat.extend(ids)
                if len(flat) < seq:
                    raise SystemExit(f"group {group!r} stratum {sk!r} has {len(flat)} tokens; need {seq}")
                hi = len(flat) - seq
                for _ in range(k):
                    start = rng.randrange(hi + 1) if hi > 0 else 0
                    win = flat[start:start + seq]
                    windows.append({"group": group, "stratum": sk,
                                    "key": pieces[0][0] if len(pieces) == 1 else sk,
                                    "start": start, "tokens": win})
                    source_counts[group] = source_counts.get(group, 0) + 1
                    stratum_counts[sk] = stratum_counts.get(sk, 0) + 1
            else:
                for _ in range(k):
                    pi = rng.randrange(len(pieces))
                    key, ids = pieces[pi]
                    hi = len(ids) - seq
                    start = rng.randrange(hi + 1) if hi > 0 else 0
                    win = ids[start:start + seq]
                    windows.append({"group": group, "stratum": sk, "key": key,
                                    "start": start, "tokens": win})
                    source_counts[group] = source_counts.get(group, 0) + 1
                    stratum_counts[sk] = stratum_counts.get(sk, 0) + 1
    return windows, source_counts, stratum_counts


def _make_artifact(kind: str, model: str, profile: str, source: str, tokenizer,
                   docs: list[dict], mix: dict[str, float], counts: dict[str, int],
                   seq: int, seed: int, rng: random.Random, long_window: bool,
                   docs_path: Path, strata_weights: dict[str, float] | None = None,
                   stratify: bool = True) -> dict:
    windows, source_counts, stratum_counts = _sample_windows(
        docs, counts, seq, rng, tokenizer, long_window=long_window,
        strata_weights=strata_weights, stratify=stratify)
    rng.shuffle(windows)
    flat = [{"group": w["group"], "stratum": w["stratum"], "key": w["key"],
             "start": w["start"], "tokens": w["tokens"]} for w in windows]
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
        "strata": stratum_counts,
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
    ap.add_argument("--manifest", default=str(Path(__file__).resolve().parent.parent / "manifest.json"),
                    help="manifest.json for file shares (default: repo manifest)")
    ap.add_argument("--no-stratify", action="store_true",
                    help="disable per-file corpus / per-task agent stratification")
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
    file_weights: dict[str, float] = {}
    manifest_path = Path(args.manifest).expanduser()
    if manifest_path.exists():
        try:
            for f in json.loads(manifest_path.read_text(encoding="utf-8")).get("files", []):
                file_weights[str(f["id"])] = float(f.get("share", 0) or 0)
        except (OSError, ValueError, KeyError):
            file_weights = {}
    stratify = not args.no_stratify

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
          f"strata {'file/task' if stratify else 'off'}, seed {args.seed}", flush=True)
    if args.dry_run:
        return 0

    rng = random.Random(args.seed)
    out = Path(args.out).expanduser() if args.out else adir / f"oqh-calib-{args.profile}.json"
    artifact = _make_artifact("oqh-calib", args.model, args.profile, source, tokenizer,
                              docs, mix, counts, args.seq_length, args.seed, rng,
                              False, docs_path, strata_weights=file_weights, stratify=stratify)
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
                                   args.seed, srng, False, docs_path, strata_weights=file_weights,
                                   stratify=stratify)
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
                                   args.seed, lrng, True, long_path, strata_weights=file_weights,
                                   stratify=stratify)
        lartifact["long_min_document_tokens"] = args.long_seq_length
        _write_json(lout, lartifact)
        print(f"oqh_calibration: wrote {lout} ({lartifact['samples']} x {lartifact['seq_length']} "
              f"= {lartifact['token_count']:,} tokens)", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
