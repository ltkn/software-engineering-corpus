#!/usr/bin/env python3
"""results.py — every oQh v2 run's heldout and agent scores in one place.

  collect      write <run>/result.json at the end of a pipeline run
  table        all runs side by side (scripts/oqh_pipeline.sh results)
  compare      two runs, metric by metric, with a one-line verdict
               (scripts/oqh_pipeline.sh compare v1 v2)
  vs-previous  this run against the previous run of the same model, variant
               and level; flags a regression
  agent-eval   the quant's agent sessions against the generator's, task by task

Heldout perplexity is the main metric. Perplexity is measured on the same
written SE text plus each run's own held-out conversations; compare the
written-SE number freely across runs, and the own-conversations number only
between quants scored on the same run. Lower is better.

Standard library only.
"""
from __future__ import annotations

import argparse
import json
import math
import sys
import time
from pathlib import Path

WRITTEN = "heldout-written-se"
PPL_WORSE = 0.05          # relative perplexity regression threshold
AGENT_WORSE = 0.10         # absolute solve rate; about the noise of 56 sessions


def read_json(p: Path) -> dict | None:
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def read_jsonl(p: Path) -> list[dict]:
    try:
        return [json.loads(l) for l in p.read_text(encoding="utf-8").splitlines() if l.strip()]
    except OSError:
        return []


def dir_gb(d: Path) -> float | None:
    try:
        return round(sum(f.stat().st_size for f in d.iterdir() if f.is_file()) / 1e9, 1)
    except OSError:
        return None


def pct(a: int, b: int) -> str:
    return f"{a}/{b} ({a / b:.0%})" if b else "-"


def solved_by_task(answers_dir: Path) -> tuple[dict, int]:
    by: dict[str, list[int]] = {}
    for s in read_jsonl(answers_dir / "agent-sessions.jsonl"):
        t = by.setdefault(s["task"], [0, 0])
        t[0] += 1 if s.get("check_passed") else 0
        t[1] += 1
    summary = read_json(answers_dir / "agent.json") or {}
    return by, int(summary.get("failed_to_run") or 0)


def rate(pairs) -> tuple[int, int]:
    pairs = list(pairs)
    return sum(p[0] for p in pairs), sum(p[1] for p in pairs)


def cmd_agent_eval(a) -> int:
    gen, gen_failed = solved_by_task(Path(a.generator))
    q, q_failed = solved_by_task(Path(a.quant))
    if not q:
        print(f"no quant sessions in {a.quant}", file=sys.stderr)
        return 1
    render = read_json(Path(a.render)) if a.render else None
    held = set(((render or {}).get("heldout") or {}).get("agent", {}).get("units") or [])
    tasks = sorted(set(gen) | set(q))
    gs, gn = rate(gen.get(t, (0, 0)) for t in tasks)
    qs, qn = rate(q.get(t, (0, 0)) for t in tasks)
    out = {"quant": {"solved": qs, "sessions": qn, "failed_to_run": q_failed, "by_task": q},
           "generator": {"solved": gs, "sessions": gn, "failed_to_run": gen_failed, "by_task": gen},
           "heldout_tasks": sorted(held)}
    print(f"quant solved {pct(qs, qn)}, generator {pct(gs, gn)} "
          f"({len(tasks)} tasks; sessions that failed to run: quant {q_failed}, generator {gen_failed})")
    if held:
        hq, hqn = rate(q.get(t, (0, 0)) for t in held)
        hg, hgn = rate(gen.get(t, (0, 0)) for t in held)
        out["heldout"] = {"quant": [hq, hqn], "generator": [hg, hgn]}
        print(f"held-out tasks ({', '.join(sorted(held))}): quant {pct(hq, hqn)}, generator {pct(hg, hgn)}")
    lost = [t for t in tasks if t in gen and t in q and q[t][1] and gen[t][1]
            and q[t][0] / q[t][1] < gen[t][0] / gen[t][1]]
    won = [t for t in tasks if t in gen and t in q and q[t][1] and gen[t][1]
           and q[t][0] / q[t][1] > gen[t][0] / gen[t][1]]
    fmt = lambda t: f"{t} {gen[t][0]}/{gen[t][1]}->{q[t][0]}/{q[t][1]}"
    if lost:
        print("worse on: " + ", ".join(map(fmt, lost)))
    if won:
        print("better on: " + ", ".join(map(fmt, won)))
    print(f"with {qn} sessions a difference under about {AGENT_WORSE:.0%} is noise")
    if a.json:
        Path(a.json).write_text(json.dumps(out, indent=1), encoding="utf-8")
    return 0


def ppl_row(ppl: dict) -> dict:
    p = ppl.get("pooled") or {}
    out = {}
    if p.get("tokens"):
        out["ppl"] = math.exp(p["nll"] / p["tokens"])
    for f in ppl.get("files") or []:
        name = Path(str(f.get("file") or f.get("path") or f.get("name") or "")).stem
        if name and f.get("tokens") and f.get("nll") is not None:
            out.setdefault("files", {})[name] = math.exp(f["nll"] / f["tokens"])
    return out


def read_settings(run: Path) -> dict:
    s = {}
    try:
        for line in (run / "settings.env").read_text().splitlines():
            k, _, v = line.partition("=")
            if k:
                s[k] = v
    except OSError:
        pass
    return s


def cmd_collect(a) -> int:
    run, quant, oqup = Path(a.run), Path(a.quant), Path(a.oqup)
    stages = {}
    try:
        for line in (run / "state.tsv").read_text().splitlines():
            parts = line.split("\t")
            if len(parts) == 4:
                stages[parts[0]] = int(parts[3])
    except OSError:
        pass
    build = read_json(quant / "build.json") or {}
    settings = read_settings(run)
    res = {"run": run.name, "model": a.model, "variant": a.variant or "", "level": int(a.level),
           "quant": str(quant), "gb": dir_gb(quant), "created": build.get("created") or
           time.strftime("%Y-%m-%dT%H:%M:%S%z"), "settings": settings, "stage_seconds": stages}
    gen = Path(settings.get("GENERATOR", "")).name
    g = read_json(run / "prep" / "answers" / gen / f"generate-{settings.get('OQH_PROFILE') or 'profile'}.json") if gen else None
    if g and g.get("speed"):
        res["generate_speed"] = g["speed"]
    name = quant.name
    ppl = read_json(oqup / f"ppl-{name}.json")
    if ppl:
        res["ppl"] = ppl_row(ppl)
    ae = read_json(run / "agent-eval.json")
    if ae:
        res["agent_eval"] = {k: ae[k] for k in ("quant", "generator", "heldout") if k in ae}
        for side in ("quant", "generator"):
            res["agent_eval"][side] = {k: v for k, v in ae[side].items() if k != "by_task"}
    (run / "result.json").write_text(json.dumps(res, indent=1), encoding="utf-8")
    print(run / "result.json")
    return 0


def all_results(oqup: Path) -> list[dict]:
    rows = []
    for p in sorted((oqup / "runs").glob("*/result.json")):
        r = read_json(p)
        if r:
            rows.append(r)
    return rows


def fmt(v, spec: str) -> str:
    width = int("".join(c for c in spec if c.isdigit()) or 0)
    return "-".rjust(width) if v is None else format(v, spec)


def ppl_cell(r: dict) -> str:
    p = (r.get("ppl") or {}).get("ppl")
    return "-" if p is None else f"{p:.4f}"


def written_cell(r: dict) -> str:
    p = ((r.get("ppl") or {}).get("files") or {}).get(WRITTEN)
    return "-" if p is None else f"{p:.4f}"


def stack_ppl(r: dict) -> float | None:
    files = (r.get("ppl") or {}).get("files") or {}
    vals = [v for k, v in files.items() if k.startswith("heldout-written-") and k != WRITTEN]
    return sum(vals) / len(vals) if vals else None


def stack_cell(r: dict) -> str:
    p = stack_ppl(r)
    return "-" if p is None else f"{p:.4f}"


def agent_cell(r: dict) -> str:
    ae = r.get("agent_eval") or {}
    q, g = ae.get("quant"), ae.get("generator")
    if not q:
        return "-"
    return f"{q['solved']}/{q['sessions']} vs {g['solved']}/{g['sessions']}" if g else f"{q['solved']}/{q['sessions']}"


def cmd_table(a) -> int:
    rows = all_results(Path(a.oqup).expanduser())
    if not rows:
        print("no scored runs yet")
        return 0
    rows.sort(key=lambda r: (Path(r["quant"]).name.rsplit("-oQ", 1)[0], r.get("level", 0), r.get("created", "")))
    head = f"{'quant':46s} {'GB':>5s} {'PPL all':>8s} {'PPL wse':>8s} {'PPL stack':>9s} {'agent (quant vs gen)':>22s}"
    print(head)
    print("-" * len(head))
    for r in rows:
        name = Path(r["quant"]).name
        print(f"{name[:46]:46s} {fmt(r.get('gb'), '5.1f')} {ppl_cell(r):>8s} "
              f"{written_cell(r):>8s} {stack_cell(r):>9s} {agent_cell(r):>22s}")
    print("\nPPL: heldout perplexity, lower is better. PPL wse is the same written SE text in every run;\n"
          "PPL stack averages the written Spring, Vue, Rust/embedded and ESP32/mesh heldouts;\n"
          "the own-conversation files are each run's held-out prompts (compare only within one run).\n"
          "agent: quant solved / sessions vs generator solved / sessions on the same tasks.")
    return 0


def cmd_vs_previous(a) -> int:
    run = Path(a.run)
    me = read_json(run / "result.json")
    if not me or not (me.get("ppl") or {}).get("ppl"):
        return 0
    same = [r for r in all_results(Path(a.oqup)) if r.get("run") and r["run"] != me["run"]
            and r.get("model") == me["model"] and r.get("variant", "") == me.get("variant", "")
            and r.get("level") == me["level"] and r.get("created", "") < me.get("created", "")
            and (r.get("ppl") or {}).get("ppl") is not None]
    if not same:
        print("vs previous: first scored run of this model and level")
        return 0
    prev = max(same, key=lambda r: r["created"])
    m, p = me["ppl"], prev["ppl"]
    worse = []
    if m.get("ppl") and p.get("ppl") and m["ppl"] > p["ppl"] * (1 + PPL_WORSE):
        worse.append(f"PPL {p['ppl']:.4f} -> {m['ppl']:.4f}")
    mw, pw = (m.get("files") or {}).get(WRITTEN), (p.get("files") or {}).get(WRITTEN)
    if mw and pw and mw > pw * (1 + PPL_WORSE):
        worse.append(f"PPL wse {pw:.4f} -> {mw:.4f}")
    qa, pa = (me.get("agent_eval") or {}).get("quant"), (prev.get("agent_eval") or {}).get("quant")
    if qa and pa and qa["sessions"] and pa["sessions"] \
            and qa["solved"] / qa["sessions"] < pa["solved"] / pa["sessions"] - AGENT_WORSE:
        worse.append(f"agent {pct(pa['solved'], pa['sessions'])} -> {pct(qa['solved'], qa['sessions'])}")
    print(f"vs {prev['run']}: PPL {p.get('ppl', float('nan')):.4f} -> {m.get('ppl', float('nan')):.4f}")
    print(("WARNING: worse than run " + prev["run"] + ": " + "; ".join(worse)) if worse
          else "no regression against run " + prev["run"])
    return 0


def change(a, b, lower_better=True, rel=True) -> tuple[str, int]:
    if a is None or b is None:
        return "-", 0
    if rel:
        r = (b - a) / a if a else 0.0
        verdict = 0 if abs(r) < 0.03 else (1 if (r < 0) == lower_better else -1)
        return f"{a:.4f} -> {b:.4f} ({r:+.0%})", verdict
    diff = b - a
    verdict = 0 if abs(diff) < 0.003 else (1 if (diff < 0) == lower_better else -1)
    return f"{a:.1%} -> {b:.1%} ({diff * 100:+.1f} pts)", verdict


def cmd_compare(a) -> int:
    rows = {r["run"]: r for r in all_results(Path(a.oqup)) if r.get("run")}
    for name in (a.a, a.b):
        if name not in rows:
            print(f"no finished run named {name} (runs with results: {', '.join(sorted(rows)) or 'none'})")
            return 1
    A, B = rows[a.a], rows[a.b]
    la, lb = A.get("ppl") or {}, B.get("ppl") or {}
    print(f"{B['run']} compared with {A['run']}\n")
    lines = []
    if A.get("gb") and B.get("gb"):
        d = B["gb"] - A["gb"]
        lines.append(("size", f"{A['gb']:.1f} -> {B['gb']:.1f} GB ({d:+.1f} GB, {d / A['gb']:+.1%})", 0))
    txt, v = change(la.get("ppl"), lb.get("ppl"), True, True)
    if txt != "-":
        lines.append(("PPL all", txt, v))
    txt, v = change((la.get("files") or {}).get(WRITTEN), (lb.get("files") or {}).get(WRITTEN), True, True)
    if txt != "-":
        lines.append(("PPL written SE", txt, v))
    txt, v = change(stack_ppl(A), stack_ppl(B), True, True)
    if txt != "-":
        lines.append(("PPL written stack", txt, v))
    qa, qb = (A.get("agent_eval") or {}).get("quant"), (B.get("agent_eval") or {}).get("quant")
    if qa and qb:
        ra, rb = qa["solved"] / qa["sessions"], qb["solved"] / qb["sessions"]
        v = 0 if abs(rb - ra) < AGENT_WORSE else (1 if rb > ra else -1)
        lines.append(("agent tasks solved", f"{pct(qa['solved'], qa['sessions'])} -> {pct(qb['solved'], qb['sessions'])}", v))
    if not lines:
        print("no comparable metrics")
        return 0
    w = max(len(n) for n, _, _ in lines)
    for n, txt, v in lines:
        print(f"  {n:{w}s}  {txt}  {({1: 'better', -1: 'worse', 0: ''})[v]}")
    better = [n for n, _, v in lines if v == 1]
    worse = [n for n, _, v in lines if v == -1]
    print()
    if better and not worse:
        print(f"Verdict: {B['run']} is closer to the original model.")
    elif worse and not better:
        print(f"Verdict: {B['run']} is further from the original model; keep {A['run']}.")
    elif not better and not worse:
        print("Verdict: no measurable difference (all within tolerance); keep the smaller one.")
    else:
        print(f"Verdict: mixed: better on {', '.join(better)}; worse on {', '.join(worse)}.")
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    e = sub.add_parser("agent-eval")
    e.add_argument("--generator", required=True, help="answers dir with the generator's agent-sessions.jsonl")
    e.add_argument("--quant", required=True, help="answers dir with the quant's agent-sessions.jsonl")
    e.add_argument("--render", help="render summary JSON (for the held-out task ids)")
    e.add_argument("--json")
    c = sub.add_parser("collect")
    c.add_argument("--run", required=True)
    c.add_argument("--quant", required=True)
    c.add_argument("--level", required=True)
    c.add_argument("--model", required=True)
    c.add_argument("--variant", default="")
    c.add_argument("--oqup", required=True)
    t = sub.add_parser("table")
    t.add_argument("--oqup", default=str(Path.home() / "oqup"))
    cp = sub.add_parser("compare")
    cp.add_argument("a", help="run name (the reference)")
    cp.add_argument("b", help="run name (the candidate)")
    cp.add_argument("--oqup", default=str(Path.home() / "oqup"))
    v = sub.add_parser("vs-previous")
    v.add_argument("--oqup", required=True)
    v.add_argument("--run", required=True)
    a = ap.parse_args(argv)
    return {"agent-eval": cmd_agent_eval, "collect": cmd_collect, "table": cmd_table,
            "compare": cmd_compare, "vs-previous": cmd_vs_previous}[a.cmd](a)


if __name__ == "__main__":
    sys.exit(main())
