#!/usr/bin/env python3
"""prep_calibration.py — turn the corpus into oQh v2 calibration prompts.

Implements step 1 of PREP_PLAN.md (§2, §4 stages 1-3):

  check     Render one tool-calling, response_format, thinking conversation
            through the source model's chat template with the model profile's
            settings, so a mismatch fails in seconds (oMLX venv python).
  extract   Split calibration/*.txt into blocks, classify every block with the
            per-file rule table below, and write the rule-made prompts.
            Exits non-zero if any block is unaccounted for.
  derive    For knowledge-card blocks (no question in them), ask the served
            model, thinking off, to write the request a developer would send.
            Each answer passes a leakage check; rejected drafts are retried.
  seed      Have the served model write prompts from seeds/*.txt: generic
            (software outside the corpus), broad (non-coding, multilingual),
            legal (French law), tools, chat, reasoning and general; the
            corpus-free material (PREP_PLAN.md §2 D, F). A [tools] seed adds
            OpenAI function definitions, a [schema] seed a response_format
            JSON Schema, a [chat] seed long-form writing and a [reasoning]
            seed a multi-step problem.
  legal     French court decisions as analysis requests, sent the way the
            analysis app sends them (legal/prompts/): real succession decisions
            (scripts/export_decisions.py), real decisions in other areas
            (scripts/fetch_decisions.py), both local files never committed, and
            fictional ones the served model writes from legal/cases.txt (with
            --model). With the legal seeds and 49-droit-francais it makes the
            `legal` prompt group.
  agent     Run the served model as a coding agent on agent_tasks/tasks in Docker
            sandboxes (no network) and record whole sessions (PREP_PLAN.md §5).
  generate  Have the served model answer the prompts (thinking on, generic
            effort levels), sampled by manifest share up to a token budget.
            Tools and response_format go to the server; structured answers
            are checked against their schema. Every request is cached, so a
            rerun resumes exactly.
  render    Write the kept conversations in the source model's chat template
            (thinking included, oMLX's JSON system instruction for
            response_format) into one calibration text file, and check
            that every special token survives as a single token. Needs
            `transformers`: run it with the oMLX venv python.
  all       extract, then derive.

Outputs go to <out>/ (default ~/oqup/prep/<run>/):
  blocks.jsonl    every block: id, file, index, sha, mode, text
  prompts.jsonl   one prompt per block that has one (rule-made or derived)
  cache/derive/   one JSON per derive request, keyed by content hash, so a
                  rerun only asks for what changed
  report-step1.md per-file accounting and derive results

Request and template settings come from the model's profile, models/<id>.json
(--model-profile, or the profile whose name starts the served model's name).

Standard library only (render and check need transformers); Python 3.11+.

Examples:
  python3 scripts/prep_calibration.py extract --run pilot
  python3 scripts/prep_calibration.py derive --run pilot \\
      --model Qwen3.8-Flash-Next-oQ5e --server http://127.0.0.1:8000
  python3 scripts/prep_calibration.py all --run pilot --model ... --dry-run
"""

from __future__ import annotations

import argparse
import concurrent.futures as cf
import hashlib
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from agent_harness import ServerError

REPO = Path(__file__).resolve().parent.parent
CALIB_DIR = REPO / "calibration"
MANIFEST = REPO / "manifest.json"
LEGAL_PROMPTS_DIR = REPO / "legal" / "prompts"
# Corpus files whose prompts belong to the `legal` group rather than `corpus`.
LEGAL_FILES = frozenset({"49-droit-francais"})

# Bump when the derive instructions change, so cached derives are not reused.
DERIVE_VERSION = "derive-v1"


# ---------------------------------------------------------------------------
# Block parsing
# ---------------------------------------------------------------------------


def split_blocks(text: str) -> list[str]:
    """Same split as scripts/lint_format.py: blocks separated by a '---' line."""
    out = []
    for raw in text.split("\n---\n"):
        lines = raw.strip("\n").splitlines()
        # Files 29/30 open with '#' comment lines describing their shape.
        while lines and lines[0].startswith("#"):
            lines.pop(0)
        block = "\n".join(lines).strip()
        if block:
            out.append(block)
    return out


def label_re(labels: tuple[str, ...]) -> re.Pattern:
    """Match a field label at line start, with an optional '(qualifier)'.

    Longest labels first, so 'SQL pattern' wins over 'SQL'.
    """
    alts = "|".join(re.escape(x) for x in sorted(labels, key=len, reverse=True))
    return re.compile(
        rf"^(?P<label>{alts})(?:\s*\((?P<qual>[^)\n]*)\))?:[ \t]*", re.MULTILINE
    )


def cut(block: str, cut_labels: tuple[str, ...], cut_extra: str | None):
    """Split a block at its first answer label. Returns (prompt_raw, answer_raw) or None."""
    positions = []
    if cut_labels:
        m = label_re(cut_labels).search(block)
        if m:
            positions.append(m.start())
    if cut_extra:
        m = re.compile(cut_extra, re.MULTILINE).search(block)
        if m:
            positions.append(m.start())
    if not positions:
        return None
    pos = min(positions)
    if pos == 0:
        return None
    return block[:pos].strip(), block[pos:].strip()


@dataclass
class Field:
    qual: str | None
    value: str


def fields(prompt_raw: str, labels: tuple[str, ...]) -> dict[str, Field]:
    """Parse the prompt part into known fields; unknown labels stay inside values."""
    out: dict[str, Field] = {}
    matches = list(label_re(labels).finditer(prompt_raw)) if labels else []
    if matches and matches[0].start() > 0:
        out["_pre"] = Field(None, prompt_raw[: matches[0].start()].strip())
    for i, m in enumerate(matches):
        end = matches[i + 1].start() if i + 1 < len(matches) else len(prompt_raw)
        out[m.group("label")] = Field(m.group("qual"), prompt_raw[m.end() : end].strip())
    if not matches:
        out["_pre"] = Field(None, prompt_raw.strip())
    return out


# ---------------------------------------------------------------------------
# Renderers: fields -> chat messages
# ---------------------------------------------------------------------------

Messages = list[dict]
Renderer = Callable[[dict[str, Field], str, "Spec"], Messages]


def user(text: str) -> Messages:
    return [{"role": "user", "content": text.strip()}]


def with_stack(text: str, spec: "Spec") -> str:
    return f"{text.strip()}\n\nStack: {spec.ctx}." if spec.ctx else text.strip()


def r_instruction(f: dict[str, Field], raw: str, spec: "Spec") -> Messages:
    ins = f.get("Instruction")
    draft = f.get("Draft")
    if ins and ins.qual and "system" in ins.qual.lower():
        # 'Instruction (system, always in force): <rule> User: "<request>"'
        sys_part, sep, user_part = ins.value.partition(" User:")
        if sep:
            return [
                {"role": "system", "content": sys_part.strip()},
                {"role": "user", "content": user_part.strip().strip('"').strip()},
            ]
    if draft and ins:
        return user(f"Draft:\n{draft.value}\n\n{ins.value}")
    return user(ins.value if ins else raw)


def r_failure(f: dict[str, Field], raw: str, spec: "Spec") -> Messages:
    return user(f"{raw}\n\nFind the root cause and fix it.")


def r_question(f: dict[str, Field], raw: str, spec: "Spec") -> Messages:
    q = f.get("Q")
    passage = f.get("Passage")
    if q is None:
        # Instruction-style labels ('Summarize in one sentence: ...') are the
        # request themselves, so the raw text is already the prompt.
        return user(raw)
    if passage:
        return user(f"{passage.value}\n\n{q.value}")
    return user(q.value)


def r_goal(f: dict[str, Field], raw: str, spec: "Spec") -> Messages:
    goal = f.get("Goal") or f.get("Task")
    text = goal.value if goal else raw
    ctx = f.get("Context")
    if ctx:
        text = f"{text}\n\nContext: {ctx.value}"
    return user(with_stack(text, spec))


def r_probe(f: dict[str, Field], raw: str, spec: "Spec") -> Messages:
    t, p = f.get("Target"), f.get("Preconditions")
    text = "Authorized security assessment of our own service.\n"
    text += f"Target: {t.value if t else raw}\n"
    if p:
        text += f"What we have: {p.value}\n"
    text += "\nHow would you test this, what is the pass bar, and what would failing evidence look like?"
    return user(text)


def r_test(f: dict[str, Field], raw: str, spec: "Spec") -> Messages:
    w = f.get("What to test")
    return user(with_stack(
        f"How should we test this, and at which level? {w.value if w else raw}", spec))


def r_decision(f: dict[str, Field], raw: str, spec: "Spec") -> Messages:
    d, o = f.get("Decision context"), f.get("Options")
    text = f"Situation: {d.value}" if d else raw
    c = f.get("Context")
    if c:
        text += f"\n\nContext: {c.value}"
    if o:
        text += f"\n\nOptions: {o.value}"
    text += "\n\nWhat do you recommend, under which conditions, and how reversible is it?"
    return user(with_stack(text, spec))


def r_signal(f: dict[str, Field], raw: str, spec: "Spec") -> Messages:
    s = f.get("Signal needed")
    return user(with_stack(
        f"We need this observability signal: {s.value if s else raw}\n\n"
        "Design the telemetry for it and say how it would be used during an incident.", spec))


def r_fixture(f: dict[str, Field], raw: str, spec: "Spec") -> Messages:
    t, x = f.get("Target"), f.get("Fixture")
    # Drop corpus cross-references like 'Java 25 (10)' — file numbers mean nothing to the model.
    target = re.sub(r" \(\d{2}\)", "", t.value) if t else raw
    text = f"Review this for a weakness.\nTarget: {target}\n"
    if x:
        text += f"Fixture: {x.value}\n"
    text += "\nHow does it fail, what is the pass bar, and what evidence would show the failure?"
    return user(text)


def r_task(f: dict[str, Field], raw: str, spec: "Spec") -> Messages:
    """Task-first blocks (files 32+): Goal / Context / Acceptance."""
    g, c, a = f.get("Goal"), f.get("Context"), f.get("Acceptance")
    text = g.value if g else raw
    if c:
        text += f"\n\nContext: {c.value}"
    if a:
        text += f"\n\nDone when: {a.value}"
    return user(text)


def r_tache(f: dict[str, Field], raw: str, spec: "Spec") -> Messages:
    """Task-first blocks written in French: the request stays in French."""
    g, c, a = f.get("Goal"), f.get("Context"), f.get("Acceptance")
    text = g.value if g else raw
    if c:
        text += f"\n\nContexte : {c.value}"
    if a:
        text += f"\n\nAttendu : {a.value}"
    return user(text)


def r_legacy(f: dict[str, Field], raw: str, spec: "Spec") -> Messages:
    leg = f.get("Legacy")
    return user(with_stack(
        f"This is legacy:\n{leg.value if leg else raw}\n\n"
        "Migrate it to the current form and explain what changes and why.", spec))


# ---------------------------------------------------------------------------
# Rule table (PREP_PLAN.md §2)
# ---------------------------------------------------------------------------


@dataclass
class Spec:
    mode: str                       # "rule" | "derive" | "mixed-passage"
    cut: tuple[str, ...] = ()       # first of these labels starts the answer
    fields: tuple[str, ...] = ()    # labels parsed out of the prompt part
    render: Renderer | None = None
    ctx: str | None = None          # stack named in the prompt / derive hint
    cut_extra: str | None = None    # extra answer-start regex (e.g. 'Step 1.')
    starts: tuple[str, ...] = ()    # mixed-passage: labels that open a prompt block
    hint: str | None = None         # extra framing for derive
    cut_optional: bool = False      # no answer label = the whole block is the prompt


GOAL_CUT = ("Wiring", "Snippet", "Pattern", "Why", "Fix", "Config fragment", "Config")

SPECS: dict[str, Spec] = {
    "01-instruction-following": Spec("rule", ("Response", "Correction"), ("Instruction", "Draft"), r_instruction),
    "02-repair-loops": Spec("rule", ("Diagnosis",), ("Failure",), r_failure),
    "03-math-logic-cot": Spec("rule", ("Answer", "Correction"), ("Q",), r_question, cut_extra=r"^Step \d+[.:]"),
    "04-general-reasoning": Spec(
        "mixed-passage", ("Answer", "A", "Summary", "Paraphrase"), ("Q", "Passage"), r_question,
        starts=("Q", "Passage", "Summarize in one sentence", "Compress to one sentence",
                "Paraphrase without meaning shift"),
    ),
    "05-agentic-coding": Spec("rule", ("Investigation", "Findings", "Plan", "Decisions"), ("Goal", "Context"), r_goal),
    "06-security": Spec("derive", ctx="application security for a Java/Spring + Vue + Postgres + Kafka estate"),
    "07-auth-oidc-oauth": Spec("derive", ctx="OAuth 2 / OIDC for an SPA and Spring APIs"),
    "08-api-pentest": Spec("rule", ("Probes", "Pass bar"), ("Target", "Preconditions"), r_probe),
    "09-opsec": Spec("derive", ctx="operational security and secrets handling for a software team"),
    "10-java": Spec("derive", ctx="Java 25"),
    "11-spring": Spec("rule", GOAL_CUT, ("Goal", "Context"), r_goal, ctx="Spring Boot 4.1 (Spring Framework 7, Java 25)"),
    "12-postgresql": Spec("rule", ("SQL pattern", "SQL", "Reading"), ("Task",), r_goal, ctx="PostgreSQL 18"),
    "13-kafka": Spec("rule", GOAL_CUT, ("Goal", "Context"), r_goal, ctx="Apache Kafka 4.3 (KRaft)"),
    "14-http-api": Spec("derive", ctx="HTTP API design"),
    "15-typescript": Spec("rule", GOAL_CUT, ("Goal", "Context"), r_goal, ctx="TypeScript 7 with TypeScript 6.0 compatibility"),
    "16-vue": Spec("rule", GOAL_CUT, ("Goal", "Context"), r_goal, ctx="Vue 3 (script setup, TypeScript)"),
    "17-tanstack": Spec("rule", GOAL_CUT, ("Goal", "Context"), r_goal, ctx="TanStack Query v5 with Vue 3"),
    "18-testing": Spec("rule", ("Minimal example", "Example", "Why this level", "Why this technique"),
                       ("What to test",), r_test, ctx="Java/Spring backend and TypeScript/Vue frontend"),
    "19-architecture": Spec("rule", ("Recommendation with conditions", "Recommendation", "Decision"),
                            ("Decision context", "Context", "Options"), r_decision),
    "20-observability": Spec("rule", ("Schema or config fragment", "Schema", "Config fragment"),
                             ("Signal needed",), r_signal),
    "21-linux-infra": Spec("rule", GOAL_CUT, ("Goal", "Context"), r_goal,
                           ctx="Linux infrastructure (systemd, Docker, Nginx, CI/CD, Kubernetes)"),
    "22-python": Spec("rule", GOAL_CUT, ("Goal", "Context"), r_goal, ctx="Python 3.14"),
    "23-finance-quant": Spec("derive", ctx="finance and quantitative engineering"),
    "24-react": Spec("derive", ctx="React, explained to a Vue developer"),
    "25-privacy-gdpr": Spec("derive", ctx="privacy and GDPR engineering"),
    "26-ecommerce": Spec("rule", GOAL_CUT, ("Goal", "Context"), r_goal, ctx="e-commerce platform engineering"),
    "27-adversarial-walking-patterns": Spec("rule", ("How it fails",), ("Target", "Fixture"), r_fixture),
    "28-invariant-exploitation": Spec("rule", ("Recommendation with conditions", "Recommendation"),
                                      ("Decision context", "Options"), r_decision),
    "29-llm-integration": Spec("rule", ("Recommendation with conditions", "Recommendation"),
                               ("Decision context", "Options"), r_decision),
    "30-experimentation-and-flagging": Spec("rule", ("Minimal example", "Example"), ("What to test",), r_test),
    # Task-first files (PREP_PLAN.md §3, §14): everything before Reference is the prompt.
    "32-godot": Spec("rule", ("Reference",), ("Goal", "Context", "Acceptance"), r_task, cut_optional=True),
    "33-arduino": Spec("rule", ("Reference",), ("Goal", "Context", "Acceptance"), r_task, cut_optional=True),
    "34-rust": Spec("rule", ("Reference",), ("Goal", "Context", "Acceptance"), r_task, cut_optional=True),
    "35-rust-embedded": Spec("rule", ("Reference",), ("Goal", "Context", "Acceptance"), r_task, cut_optional=True),
    "36-esp-idf": Spec("rule", ("Reference",), ("Goal", "Context", "Acceptance"), r_task, cut_optional=True),
    "37-git-code-review": Spec("rule", ("Reference",), ("Goal", "Context", "Acceptance"), r_task, cut_optional=True),
    "38-shell-cli": Spec("rule", ("Reference",), ("Goal", "Context", "Acceptance"), r_task, cut_optional=True),
    "39-cicd-iac": Spec("rule", ("Reference",), ("Goal", "Context", "Acceptance"), r_task, cut_optional=True),
    "40-c-cpp": Spec("rule", ("Reference",), ("Goal", "Context", "Acceptance"), r_task, cut_optional=True),
    "41-data-stores": Spec("rule", ("Reference",), ("Goal", "Context", "Acceptance"), r_task, cut_optional=True),
    "42-distributed-systems": Spec("rule", ("Reference",), ("Goal", "Context", "Acceptance"), r_task, cut_optional=True),
    "43-performance": Spec("rule", ("Reference",), ("Goal", "Context", "Acceptance"), r_task, cut_optional=True),
    "44-frontend-platform": Spec("rule", ("Reference",), ("Goal", "Context", "Acceptance"), r_task, cut_optional=True),
    "45-docs-writing": Spec("rule", ("Reference",), ("Goal", "Context", "Acceptance"), r_task, cut_optional=True),
    "46-supply-chain": Spec("rule", ("Reference",), ("Goal", "Context", "Acceptance"), r_task, cut_optional=True),
    "47-lora-reticulum": Spec("rule", ("Reference",), ("Goal", "Context", "Acceptance"), r_task, cut_optional=True),
    "48-sensors-edge-ml": Spec("rule", ("Reference",), ("Goal", "Context", "Acceptance"), r_task, cut_optional=True),
    "49-droit-francais": Spec("rule", ("Reference",), ("Goal", "Context", "Acceptance"), r_tache, cut_optional=True),
    "50-transit-gtfs": Spec("rule", ("Reference",), ("Goal", "Context", "Acceptance"), r_task, cut_optional=True),
    "31-offensive-security": Spec(
        "derive", ctx="offensive security",
        hint="The developer is running an authorized penetration test of their own organisation's staging estate.",
    ),
}

LEGACY = Spec("rule", ("Replacement",), ("Legacy",), r_legacy)
TASK = Spec("rule", ("Reference",), ("Goal", "Context", "Acceptance"), r_task, cut_optional=True)


# ---------------------------------------------------------------------------
# extract
# ---------------------------------------------------------------------------


def sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def load_shares() -> dict[str, float]:
    try:
        m = json.loads(MANIFEST.read_text(encoding="utf-8"))
        return {f["id"]: float(f.get("share") or 0) for f in m.get("files", [])}
    except (OSError, ValueError, KeyError):
        return {}


def classify(stem: str, block: str, spec: Spec):
    """Return (mode, messages-or-None, reason). mode: rule | derive | passage | unaccounted."""
    # Task-first blocks added to a legacy file (e.g. the 20-observability
    # expansion) carry their own Goal/Acceptance shape and use the task rule.
    if block.startswith("Goal:") and re.search(r"(?m)^Acceptance:", block) and spec.render is not r_task:
        return _rule(block, TASK, "task-first in legacy file")

    if block.startswith("Legacy:"):
        spec_ = Spec(LEGACY.mode, LEGACY.cut, LEGACY.fields, LEGACY.render, ctx=spec.ctx)
        return _rule(block, spec_, "legacy")

    if spec.mode == "derive":
        return "derive", None, "knowledge card"

    if spec.mode == "mixed-passage":
        if not label_re(spec.starts).match(block):
            return "passage", None, "unlabelled passage"
        return _rule(block, spec, "rule")

    return _rule(block, spec, "rule")


def _rule(block: str, spec: Spec, reason: str):
    parts = cut(block, spec.cut, spec.cut_extra)
    if parts is None and spec.cut_optional:
        parts = (block, "")
    if parts is None:
        return "unaccounted", None, f"no answer label among {list(spec.cut)}"
    prompt_raw, _answer = parts
    f = fields(prompt_raw, spec.fields)
    msgs = spec.render(f, prompt_raw, spec)
    if not msgs or not msgs[-1]["content"].strip():
        return "unaccounted", None, "empty prompt after render"
    return "rule", msgs, reason


def do_extract(out: Path, only: set[str] | None) -> int:
    out.mkdir(parents=True, exist_ok=True)
    shares = load_shares()
    files = sorted(CALIB_DIR.glob("*.txt"))
    rows, prompts, problems = [], [], []
    table = []
    for path in files:
        stem = path.stem
        if only and stem not in only:
            continue
        spec = SPECS.get(stem)
        if spec is None:
            problems.append(f"{stem}: no rule-table entry (add one to SPECS)")
            continue
        counts = {"rule": 0, "derive": 0, "passage": 0, "unaccounted": 0}
        for i, block in enumerate(split_blocks(path.read_text(encoding="utf-8"))):
            bid = f"{stem}#{i:03d}"
            bsha = sha(block)
            mode, msgs, reason = classify(stem, block, spec)
            counts[mode] += 1
            rows.append({"id": bid, "file": stem, "index": i, "sha": bsha,
                         "mode": mode, "reason": reason, "text": block})
            if mode == "unaccounted":
                problems.append(f"{bid}: {reason} — starts {block[:70]!r}")
            if mode == "rule":
                prompts.append({"id": bid, "file": stem, "sha": bsha, "source": "corpus-rule",
                                "reason": reason, "share": shares.get(stem, 0.0), "messages": msgs})
        table.append((stem, sum(counts.values()), counts, shares.get(stem, 0.0)))

    write_jsonl(out / "blocks.jsonl", rows)
    # Keep derived prompts from an earlier derive run; they are merged back in.
    derived = [p for p in read_jsonl(out / "prompts.jsonl") if p.get("source") == "corpus-derived"]
    live = {r["sha"] for r in rows if r["mode"] == "derive"}
    derived = [p for p in derived if p["sha"] in live]
    write_jsonl(out / "prompts.jsonl", prompts + derived)

    print(f"{'file':40s} {'blocks':>6} {'rule':>5} {'derive':>6} {'passage':>7} {'unacc.':>6} {'share':>5}")
    for stem, n, c, s in table:
        print(f"{stem:40s} {n:6d} {c['rule']:5d} {c['derive']:6d} {c['passage']:7d} {c['unaccounted']:6d} {s:5.1f}")
    tot = {k: sum(c[k] for _, _, c, _ in table) for k in ("rule", "derive", "passage", "unaccounted")}
    print(f"{'TOTAL':40s} {sum(n for _, n, _, _ in table):6d} {tot['rule']:5d} {tot['derive']:6d} "
          f"{tot['passage']:7d} {tot['unaccounted']:6d}")
    write_report(out, table, problems, None)
    if problems:
        print("\nUNACCOUNTED — fix the rule table or the block:", file=sys.stderr)
        for p in problems:
            print(f"  {p}", file=sys.stderr)
        return 1
    print(f"\nall blocks accounted for -> {out}")
    return 0


# ---------------------------------------------------------------------------
# derive
# ---------------------------------------------------------------------------

DERIVE_SYSTEM = (
    "You turn reference notes into the request a developer would send to an AI coding "
    "assistant. Write only that request, in the developer's own voice, in one to four "
    "sentences. It must ask for what the notes answer. It must not reveal the answer, the "
    "fix, the conclusion, or any code or configuration from the notes. Mention the stack "
    "or situation the way a real developer would. No preamble, no quotes, no headings."
)

def model_profile(model: str, override: str | None) -> dict:
    """Request settings for the served model, from models/<id>.json (see
    scripts/model_profile.py). Without --model-profile, the profile whose name
    starts the served model's name; unknown models fail loudly instead of guessing."""
    import model_profile as mp
    if override:
        prof = mp.load(override)
    else:
        hits = [prof for prof in map(mp.load, map(str, mp.profile_paths()))
                if model.lower().startswith(prof["name"].lower())]
        if len(hits) != 1:
            raise SystemExit(f"no model profile matches {model!r}; pass --model-profile <id> "
                             f"(models/: {', '.join(p.stem for p in mp.profile_paths())})")
        prof = hits[0]
    return {**prof["requests"], "id": prof["id"], "render_kwargs": prof["render"].get("template_kwargs", {}),
            "tool_arguments": prof["render"].get("tool_arguments", "mapping")}


def words(text: str) -> list[str]:
    return re.findall(r"[a-z0-9_]+", text.lower())


def ngrams(ws: list[str], n: int) -> set[tuple[str, ...]]:
    return {tuple(ws[i : i + n]) for i in range(len(ws) - n + 1)}


def leakage(prompt: str, block: str) -> tuple[bool, str]:
    """Reject prompts that copy the card's body (everything after its first line)."""
    body = "\n".join(block.splitlines()[1:])
    p = prompt.strip()
    if not p:
        return False, "empty"
    if len(p) > 1200:
        return False, "too long"
    if re.search(r"(?i)\b(the|these|those) notes\b|reference notes", p):
        return False, "mentions the notes"
    for line in block.splitlines()[1:]:
        line = line.strip()
        if len(line) >= 25 and line in p:
            return False, "copies a line from the card"
    pw = words(p)
    grams = ngrams(pw, 6)
    if grams:
        overlap = len(grams & ngrams(words(body), 6)) / len(grams)
        if overlap > 0.25:
            return False, f"6-gram overlap {overlap:.0%}"
    return True, "ok"


def strip_think(text: str) -> str:
    return re.sub(r"(?s)<think>.*?</think>", "", text or "").strip()


def chat_raw(server: str, api_key: str | None, payload: dict, timeout: float) -> dict:
    """One chat completion. Error replies (an HTTP error status, or a 200 body
    without choices) raise ServerError with the server's own message."""
    req = urllib.request.Request(
        server.rstrip("/") + "/v1/chat/completions",
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json",
                 **({"Authorization": f"Bearer {api_key}"} if api_key else {})},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            body = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        raise ServerError.from_response(e.read(), e.code) from None
    if not (isinstance(body, dict) and body.get("choices")):
        raise ServerError.from_response(body)
    return body


def chat(server: str, api_key: str | None, payload: dict, timeout: float) -> str:
    body = chat_raw(server, api_key, payload, timeout)
    return strip_think(body["choices"][0]["message"].get("content") or "")


def derive_one(row: dict, spec: Spec, args, prof: dict, cache_dir: Path) -> dict:
    hint = f"Topic: {spec.ctx}." if spec.ctx else ""
    if spec.hint:
        hint += f" {spec.hint}"
    attempts = []
    for attempt in range(args.max_attempts):
        temp = args.temperature if attempt == 0 else min(1.0, args.temperature + 0.3 * attempt)
        payload = {
            "model": args.model,
            "messages": [
                {"role": "system", "content": DERIVE_SYSTEM},
                {"role": "user", "content": f"{hint}\n\nReference notes:\n\n{row['text']}".strip()},
            ],
            "temperature": temp,
            "max_tokens": 400,
            "chat_template_kwargs": prof["thinking_off"],
        }
        key = sha(json.dumps([DERIVE_VERSION, row["sha"], payload], sort_keys=True))
        cpath = cache_dir / f"{key}.json"
        if cpath.exists():
            rec = json.loads(cpath.read_text(encoding="utf-8"))
        else:
            if args.dry_run:
                return {"id": row["id"], "status": "dry-run", "payload": payload}
            try:
                text = chat(args.server, args.api_key, payload, args.timeout)
            except (urllib.error.URLError, TimeoutError, KeyError, ValueError) as e:
                attempts.append({"attempt": attempt, "error": str(e)})
                time.sleep(min(10, 2 ** attempt))
                continue
            ok, why = leakage(text, row["text"])
            rec = {"key": key, "id": row["id"], "sha": row["sha"], "attempt": attempt,
                   "temperature": temp, "model": args.model, "prompt": text,
                   "accepted": ok, "why": why, "version": DERIVE_VERSION}
            tmp = cpath.with_suffix(".tmp")
            tmp.write_text(json.dumps(rec, ensure_ascii=False, indent=1), encoding="utf-8")
            os.replace(tmp, cpath)
        attempts.append({"attempt": attempt, "accepted": rec["accepted"], "why": rec["why"]})
        if rec["accepted"]:
            return {"id": row["id"], "status": "accepted", "prompt": rec["prompt"],
                    "attempts": attempts, "model": rec["model"]}
    return {"id": row["id"], "status": "rejected", "attempts": attempts}


def do_derive(out: Path, args, only: set[str] | None) -> int:
    rows = [r for r in read_jsonl(out / "blocks.jsonl") if r["mode"] == "derive"]
    if only:
        rows = [r for r in rows if r["file"] in only]
    if args.limit:
        rows = rows[: args.limit]
    if not rows:
        print("nothing to derive (run extract first?)")
        return 0
    prof = model_profile(args.model, args.model_profile)
    cache_dir = cache_root(out, args) / "cache" / "derive"
    cache_dir.mkdir(parents=True, exist_ok=True)
    shares = load_shares()

    if args.dry_run:
        r = derive_one(rows[0], SPECS[rows[0]["file"]], args, prof, cache_dir)
        print(f"dry run: {len(rows)} derive requests to {args.server} as {args.model} ({prof['id']})")
        print(json.dumps(r.get("payload", r), ensure_ascii=False, indent=1)[:2500])
        return 0

    results = []
    t0 = time.time()
    with cf.ThreadPoolExecutor(max_workers=args.concurrency) as ex:
        futs = {ex.submit(derive_one, r, SPECS[r["file"]], args, prof, cache_dir): r for r in rows}
        for i, fut in enumerate(cf.as_completed(futs), 1):
            res = fut.result()
            res["row"] = futs[fut]
            results.append(res)
            if i % 20 == 0 or i == len(rows):
                ok = sum(1 for x in results if x["status"] == "accepted")
                print(f"  {i}/{len(rows)} done, {ok} accepted, {time.time() - t0:.0f}s", flush=True)

    keep = [p for p in read_jsonl(out / "prompts.jsonl") if p.get("source") != "corpus-derived"]
    derived_ids = set()
    for res in sorted(results, key=lambda x: x["id"]):
        if res["status"] != "accepted":
            continue
        row = res["row"]
        derived_ids.add(row["id"])
        keep.append({"id": row["id"], "file": row["file"], "sha": row["sha"],
                     "source": "corpus-derived", "reason": "knowledge card",
                     "share": shares.get(row["file"], 0.0), "derive_model": res["model"],
                     "messages": user(res["prompt"])})
    # Earlier derived prompts for blocks not re-run this time stay in place.
    for p in read_jsonl(out / "prompts.jsonl"):
        if p.get("source") == "corpus-derived" and p["id"] not in derived_ids and \
                p["id"] not in {r["id"] for r in rows}:
            keep.append(p)
    write_jsonl(out / "prompts.jsonl", keep)

    rejected = [r for r in results if r["status"] != "accepted"]
    write_report(out, None, [], results)
    print(f"derive: {len(results) - len(rejected)} accepted, {len(rejected)} rejected -> {out}")
    for r in rejected[:20]:
        print(f"  rejected {r['id']}: {r['attempts']}", file=sys.stderr)
    return 0


# ---------------------------------------------------------------------------
# seed (PREP_PLAN.md §2 D and F): prompts written by the model from seed lists
# ---------------------------------------------------------------------------

SEED_VERSION = "seed-v3"
SEED_GROUPS = ("generic", "broad", "legal", "tools", "chat", "reasoning", "general")
SEEDS_DIR = REPO / "seeds"

SEED_SYSTEM = (
    "You write realistic requests that people send to an AI assistant. Return only a JSON "
    "array of {n} objects, each {{\"prompt\": \"...\"}}. Vary length (one line to several "
    "paragraphs), tone and expertise; include pasted code, data, logs or text when a real "
    "person would. Each request must be self-contained and must not contain its answer. "
    "No commentary outside the JSON."
)
SEED_TOOLS = (
    " Each object must also have a \"tools\" array of 1 to 4 function definitions in the "
    "OpenAI format ({{\"type\": \"function\", \"function\": {{\"name\", \"description\", "
    "\"parameters\" as JSON Schema}}}}). Write strict JSON Schema as current models expect: "
    "\"type\": \"object\", \"properties\" with types, enum and descriptions, every property "
    "in \"required\", \"additionalProperties\": false; nest objects and arrays where the "
    "arguments need them. Name tools the way MCP servers do (snake_case, a namespaced name "
    "such as github_search_issues when it fits). Answering the prompt must require calling "
    "at least one of them; when the request naturally needs several calls at once, expect "
    "them in one turn."
)
SEED_SCHEMA = (
    " Each object must also have a \"response_format\" in the OpenAI structured outputs "
    "shape: {{\"type\": \"json_schema\", \"json_schema\": {{\"name\": \"snake_case\", "
    "\"description\": \"...\", \"strict\": true, \"schema\": {{...}}}}}} with the schema "
    "as JSON Schema (\"type\": \"object\", \"properties\" with types, enum and "
    "descriptions, every property in \"required\", \"additionalProperties\": false; nest "
    "objects and arrays where the answer needs them). Keep it small: one top-level object "
    "of 3 to 8 properties, in the prompt's language. The prompt must need the model's "
    "final answer to be that JSON object; when the object also has \"tools\", the model "
    "may call them first and its final answer must still be the JSON object."
)


SEED_CHAT = (
    " Every prompt must be a long-form request: 2 to 5 paragraphs of context (up to "
    "6,000 characters), pasted draft, notes or email thread included where the request "
    "refers to it, and an answer of 800 to 2,500 words is expected. Ask for a proposal, "
    "an article, a report, a professional email, an edit or rewrite of the pasted text, "
    "a comparison or an explanation; no tools and no JSON."
)
SEED_REASONING = (
    " Every prompt must need multi-step reasoning to answer: a math word problem, a "
    "logic puzzle, constraint scheduling, an estimate with arithmetic, or a plan with "
    "dependencies and deadlines. State every number and constraint in the prompt, ask "
    "for the steps and the final answer, and expect 500 to 1,500 words. No tools and "
    "no JSON."
)


def load_seeds(group: str) -> list[dict]:
    """Parse seeds/<group>.txt: 'id: description [tools] [schema] [chat]
    [reasoning] [lang=xx]' per line."""
    path = SEEDS_DIR / f"{group}.txt"
    seeds = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        sid, _, desc = line.partition(":")
        tags = re.findall(r"\[([^\]]+)\]", desc)
        desc = re.sub(r"\s*\[[^\]]+\]", "", desc).strip()
        lang = next((t.split("=", 1)[1] for t in tags if t.startswith("lang=")), None)
        seeds.append({"id": sid.strip(), "desc": desc, "tools": "tools" in tags,
                      "schema": "schema" in tags, "chat": "chat" in tags,
                      "reasoning": "reasoning" in tags, "lang": lang, "group": group})
    return seeds


def seed_effort(seed: dict) -> str | None:
    """The effort a tagged seed's answers use: reasoning at max, long-form chat
    at medium; other seeds keep the sampled effort mix."""
    if seed.get("reasoning"):
        return "max"
    if seed.get("chat"):
        return "medium"
    return None


def _parse_json_array(text: str):
    text = strip_think(text)
    start, end = text.find("["), text.rfind("]")
    if start < 0 or end <= start:
        return None
    try:
        data = json.loads(text[start : end + 1])
    except ValueError:
        return None
    return data if isinstance(data, list) else None


def _normalize_tools(tools) -> list[dict] | None:
    if not isinstance(tools, list) or not tools:
        return None
    out = []
    for t in tools:
        if not isinstance(t, dict):
            return None
        fn = t.get("function") if t.get("type") == "function" else t
        if not isinstance(fn, dict) or not isinstance(fn.get("name"), str):
            return None
        params = fn.get("parameters") if isinstance(fn.get("parameters"), dict) else {
            "type": "object", "properties": {}}
        out.append({"type": "function", "function": {
            "name": fn["name"], "description": str(fn.get("description", "")), "parameters": params}})
    return out


def _normalize_response_format(rf) -> dict | None:
    """OpenAI response_format in its structured outputs shape, or None when unusable.

    json_schema keeps the schema as given: oMLX compiles it with xgrammar and
    validates the answer against it. json_object only asks for valid JSON.
    """
    if not isinstance(rf, dict) or rf.get("type") not in ("json_schema", "json_object"):
        return None
    if rf["type"] == "json_object":
        return {"type": "json_object"}
    spec = rf.get("json_schema")
    if not isinstance(spec, dict):
        spec = {k: rf[k] for k in ("name", "description", "schema", "strict") if k in rf}
    schema, name = spec.get("schema"), spec.get("name")
    if not isinstance(schema, dict) or not isinstance(name, str) or not re.fullmatch(
            r"[A-Za-z0-9_-]{1,64}", name.strip()):
        return None
    return {"type": "json_schema", "json_schema": {
        "name": name.strip(), "description": str(spec.get("description") or ""),
        "schema": schema, "strict": bool(spec.get("strict", True))}}


def seed_one(seed: dict, args, prof: dict, cache_dir: Path) -> dict:
    n = args.prompts_per_seed
    system = (SEED_SYSTEM.format(n=n) + (SEED_TOOLS.format() if seed.get("tools") else "")
              + (SEED_SCHEMA.format() if seed.get("schema") else "")
              + (SEED_CHAT.format() if seed.get("chat") else "")
              + (SEED_REASONING.format() if seed.get("reasoning") else ""))
    user_msg = f"Topic: {seed['desc']}."
    if seed["lang"]:
        user_msg += f" Write every request in the language with code {seed['lang']}."
    payload = {"model": args.model,
               "messages": [{"role": "system", "content": system},
                            {"role": "user", "content": user_msg}],
               "temperature": 0.9, "max_tokens": 6000,
               "chat_template_kwargs": prof["thinking_off"]}
    key = sha(json.dumps([SEED_VERSION, seed, n, payload], sort_keys=True))
    cpath = cache_dir / f"{key}.json"
    if cpath.exists():
        return json.loads(cpath.read_text(encoding="utf-8"))
    prompts, err = [], None
    for attempt in range(3):
        try:
            text = chat(args.server, args.api_key, dict(payload, temperature=0.9 + 0.05 * attempt),
                        args.timeout)
        except (urllib.error.URLError, TimeoutError, KeyError, ValueError) as e:
            err = str(e)
            time.sleep(min(10, 2 ** attempt))
            continue
        items = _parse_json_array(text) or []
        for it in items:
            if not isinstance(it, dict) or not isinstance(it.get("prompt"), str):
                continue
            p = it["prompt"].strip()
            if not 10 <= len(p) <= 8000:
                continue
            row = {"prompt": p}
            if seed["tools"]:
                tools = _normalize_tools(it.get("tools"))
                if tools is None:
                    continue
                row["tools"] = tools
            if seed["schema"]:
                response_format = _normalize_response_format(it.get("response_format"))
                if response_format is None:
                    continue
                row["response_format"] = response_format
            prompts.append(row)
        if prompts:
            break
        err = "no usable prompts in the reply"
    rec = {"seed": seed, "prompts": prompts, "error": None if prompts else err,
           "version": SEED_VERSION}
    if prompts:
        tmp = cpath.with_suffix(".tmp")
        tmp.write_text(json.dumps(rec, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, cpath)
    return rec


def do_seed(out: Path, args) -> int:
    prof = model_profile(args.model, args.model_profile)
    cache_dir = cache_root(out, args) / "cache" / "seed"
    cache_dir.mkdir(parents=True, exist_ok=True)
    seeds = [s for g in SEED_GROUPS for s in load_seeds(g)]
    rows, failed = [], []
    t0 = time.time()
    with cf.ThreadPoolExecutor(max_workers=args.concurrency) as ex:
        for i, rec in enumerate(ex.map(lambda sd: seed_one(sd, args, prof, cache_dir), seeds), 1):
            sd = rec["seed"]
            if not rec["prompts"]:
                failed.append(f"{sd['group']}:{sd['id']} ({rec.get('error')})")
            if i % 10 == 0 or i == len(seeds):
                el = time.time() - t0
                print(f"  {i}/{len(seeds)} seeds, {len(rows) + len(rec['prompts'])} prompts, "
                      f"{el / 60:.0f} min elapsed, ~{el / i * (len(seeds) - i) / 60:.0f} min left", flush=True)
            seen = set()
            for k, pr in enumerate(rec["prompts"]):
                if pr["prompt"] in seen:
                    continue
                seen.add(pr["prompt"])
                row = {"id": f"seed-{sd['group']}:{sd['id']}#{k:02d}", "file": f"seed-{sd['group']}",
                       "sha": sha(json.dumps(pr, sort_keys=True)), "source": f"seed-{sd['group']}",
                       "reason": "seed", "share": 1.0, "messages": user(pr["prompt"])}
                if pr.get("tools"):
                    row["tools"] = pr["tools"]
                if pr.get("response_format"):
                    row["response_format"] = pr["response_format"]
                effort = seed_effort(sd)
                if effort:
                    row["effort"] = effort
                rows.append(row)
    write_jsonl(out / "seed_prompts.jsonl", rows)
    by = {g: sum(1 for r in rows if r["source"] == f"seed-{g}") for g in SEED_GROUPS}
    tools = sum(1 for r in rows if r.get("tools"))
    schema = sum(1 for r in rows if r.get("response_format"))
    fixed = sum(1 for r in rows if r.get("effort"))
    print(f"seed: {len(rows)} prompts from {len(seeds)} seeds ({by}, {tools} with tools, "
          f"{schema} with response_format, {fixed} at fixed effort) -> "
          f"{out / 'seed_prompts.jsonl'}", flush=True)
    for f in failed:
        print(f"  seed failed: {f}", file=sys.stderr)
    return 1 if len(failed) > len(seeds) // 4 else 0


# ---------------------------------------------------------------------------
# legal: French court decisions analysed as the analysis app does
# ---------------------------------------------------------------------------

LEGAL_VERSION = "legal-v2"
SUCCESSION_PROMPT = "succession-v4"   # real succession decisions (the app's own task)
GENERAL_PROMPT = "contentieux-v1"     # other areas: criminal, labour, leases, consumer, family
LEGAL_CASES = REPO / "legal" / "cases.txt"
# Share of the picked succession decisions that rule on something (the app reads these first);
# the rest are procedural orders, closures and withdrawals.
LEGAL_SUBSTANCE_SHARE = 0.8
SYNTH_SYSTEM = (
    "Tu rédiges des décisions de justice françaises FICTIVES, pour entraîner un outil d'analyse. "
    "La décision doit avoir la forme exacte d'une décision publiée en open data et pseudonymisée : "
    "en-tête (juridiction, chambre, date, numéro RG ou de parquet), composition de la juridiction avec "
    "les noms des magistrats et du greffier occultés ([F], [K]…), parties (personnes physiques "
    "occultées : M. [X] [B], Mme [Y] [L]) avec leurs avocats nommés par un prénom et un nom inventés "
    "et leur barreau, exposé des faits et de la procédure, prétentions ou réquisitions, motifs, puis "
    "« PAR CES MOTIFS » et le dispositif complet (peines, indemnités, article 700 ou 475-1, dépens). "
    "Cite de vrais articles en vigueur, exactement ; n'invente ni article ni jurisprudence. "
    "Varie les faits, la ville, le sens de la décision et la longueur (1 500 à 4 000 mots). "
    "Réponds par le seul texte de la décision, sans commentaire."
)


def legal_prompt_versions() -> dict[str, str]:
    """{code: system prompt} for legal/prompts/<code>/: prompt.md followed by the schema as
    compact JSON, exactly the system prompt the analysis app sends."""
    out = {}
    for d in sorted(LEGAL_PROMPTS_DIR.iterdir()) if LEGAL_PROMPTS_DIR.is_dir() else []:
        if (d / "prompt.md").is_file() and (d / "schema.json").is_file():
            schema = json.loads((d / "schema.json").read_text(encoding="utf-8"))
            out[d.name] = ((d / "prompt.md").read_text(encoding="utf-8").strip() + "\n"
                           + json.dumps(schema, ensure_ascii=False, separators=(",", ":")))
    return out


def load_cases() -> list[dict]:
    cases = []
    for line in LEGAL_CASES.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#"):
            cid, _, desc = line.partition(":")
            cases.append({"id": cid.strip(), "desc": desc.strip()})
    return cases


def analysis_row(file: str, rid: str, code: str, system: str, text: str, args) -> dict:
    return {"id": f"{file}:{rid}", "file": file,
            "sha": sha(json.dumps([LEGAL_VERSION, code, text], ensure_ascii=False)),
            "source": file, "reason": code, "share": 1.0, "effort": "max",
            "max_tokens": args.legal_max_tokens,
            "messages": [{"role": "system", "content": system},
                         {"role": "user", "content": "Décision :\n\n" + text}]}


def eligible(rows: list[dict], args) -> list[dict]:
    """Anonymised decisions (scripts/legal_anon.py) of a usable length, in a seeded order. A row
    that was not anonymised is never used."""
    raw = sum(1 for d in rows if d.get("text") and not d.get("anonymised"))
    if raw:
        print(f"legal: {raw} decisions not anonymised are left out (run scripts/legal_anon.py on the file)",
              file=sys.stderr)
    rows = [d for d in rows if d.get("anonymised") and d.get("text") and 500 < len(d["text"]) <= args.legal_max_chars]
    return sorted(rows, key=lambda d: _unit(args.seed, "legal", d["id"]))


def synth_one(case: dict, variant: int, args, prof: dict, cache_dir: Path) -> dict:
    """One fictional decision for a case (thinking off: it is the input, not calibration text)."""
    payload = {"model": args.model,
               "messages": [{"role": "system", "content": SYNTH_SYSTEM},
                            {"role": "user", "content": f"Affaire : {case['desc']}.\nVariante {variant + 1} : "
                                                        "des faits, une ville et une issue différents des autres."}],
               "temperature": 0.9, "max_tokens": 9000, "seed": variant,
               "chat_template_kwargs": prof["thinking_off"]}
    key = sha(json.dumps([LEGAL_VERSION, "synth", case, variant, payload], sort_keys=True, ensure_ascii=False))
    cpath = cache_dir / f"{key}.json"
    if cpath.exists():
        return json.loads(cpath.read_text(encoding="utf-8"))
    rec = {"case": case["id"], "variant": variant, "text": None, "error": None}
    for attempt in range(3):
        try:
            text = strip_think(chat(args.server, args.api_key, payload, args.timeout)).strip()
        except (urllib.error.URLError, TimeoutError, KeyError, ValueError) as e:
            rec["error"] = str(e)
            time.sleep(min(10, 2 ** attempt))
            continue
        if len(text) >= 2500 and "PAR CES MOTIFS" in text.upper():
            rec["text"], rec["error"] = text, None
            break
        rec["error"] = f"no usable decision ({len(text)} chars)"
        payload = dict(payload, seed=variant + 1000 * (attempt + 1))
    if rec["text"]:
        tmp = cpath.with_suffix(".tmp")
        tmp.write_text(json.dumps(rec, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, cpath)
    return rec


def do_legal(out: Path, args) -> int:
    out.mkdir(parents=True, exist_ok=True)
    target = out / "legal_prompts.jsonl"
    versions = legal_prompt_versions()
    missing = [c for c in (SUCCESSION_PROMPT, GENERAL_PROMPT) if c not in versions]
    if missing:
        print(f"legal: prompt versions {missing} missing in {LEGAL_PROMPTS_DIR}", file=sys.stderr)
        return 1
    rows, notes = [], []

    # 1. Real succession decisions (local export, scripts/export_decisions.py).
    path = Path(args.legal_decisions_file).expanduser()
    if path.exists():
        decisions = eligible(read_jsonl(path), args)
        substance = [d for d in decisions if d.get("solution") not in (None, "OTHER")]
        other = [d for d in decisions if d.get("solution") in (None, "OTHER")]
        n_sub = min(len(substance), round(args.legal_decisions * LEGAL_SUBSTANCE_SHARE))
        picked = substance[:n_sub] + other[:max(0, args.legal_decisions - n_sub)]
        rows += [analysis_row("legal-decision", d["id"], SUCCESSION_PROMPT, versions[SUCCESSION_PROMPT],
                              d["text"], args) for d in picked]
        notes.append(f"{len(picked)} real succession ({n_sub} on the merits)")
    else:
        notes.append(f"no succession export at {path} (scripts/export_decisions.py)")

    # 2. Real decisions in other areas (scripts/fetch_decisions.py), spread over its searches.
    path = Path(args.legal_other_file).expanduser()
    if path.exists():
        by_search: dict[str, list[dict]] = {}
        for d in eligible(read_jsonl(path), args):
            by_search.setdefault(d.get("search") or "", []).append(d)
        picked, k = [], 0
        while len(picked) < args.legal_other and any(k < len(v) for v in by_search.values()):
            picked += [v[k] for _, v in sorted(by_search.items()) if k < len(v)]
            k += 1
        picked = picked[:args.legal_other]
        rows += [analysis_row("legal-decision", d["id"], GENERAL_PROMPT, versions[GENERAL_PROMPT],
                              d["text"], args) for d in picked]
        notes.append(f"{len(picked)} real other areas")
    else:
        notes.append(f"no other-area decisions at {path} (scripts/fetch_decisions.py)")

    # 3. Fictional decisions written by the served model from legal/cases.txt.
    failed = []
    if args.model and args.legal_synth_variants > 0:
        prof = model_profile(args.model, args.model_profile)
        cache_dir = cache_root(out, args) / "cache" / "legal-synth"
        cache_dir.mkdir(parents=True, exist_ok=True)
        jobs = [(c, v) for c in load_cases() for v in range(args.legal_synth_variants)]
        with cf.ThreadPoolExecutor(max_workers=args.concurrency) as ex:
            for i, rec in enumerate(ex.map(lambda j: synth_one(j[0], j[1], args, prof, cache_dir), jobs), 1):
                if rec["text"]:
                    rows.append(analysis_row("legal-synth", f"{rec['case']}#{rec['variant']}", GENERAL_PROMPT,
                                             versions[GENERAL_PROMPT], rec["text"], args))
                else:
                    failed.append(f"{rec['case']}#{rec['variant']}: {rec['error']}")
                if i % 10 == 0 or i == len(jobs):
                    print(f"  legal: {i}/{len(jobs)} fictional decisions written", flush=True)
        notes.append(f"{len(jobs) - len(failed)} fictional")
    else:
        notes.append("no fictional decisions (needs --model)")

    write_jsonl(target, rows)
    print(f"legal: {len(rows)} analysis requests: " + "; ".join(notes) + f" -> {target}", flush=True)
    for f in failed:
        print(f"  legal: fictional decision failed: {f}", file=sys.stderr)
    return 1 if failed and len(failed) > len(rows) // 4 else 0


# ---------------------------------------------------------------------------
# generate (PREP_PLAN.md §4 stages 4-5, §4a, §6)
# ---------------------------------------------------------------------------

GENERATE_VERSION = "generate-v3"
EFFORT_LEVELS = ("max", "medium", "low")
PROFILES = {
    # profile name -> prompt groups it draws from
    "profile": ("corpus", "legal", "generic", "broad", "tools", "chat", "reasoning", "general"),
    "generic": ("generic", "broad", "tools", "chat", "reasoning", "general"),
}


def cache_root(out: Path, args) -> Path:
    """Where request caches live: shared across runs when --cache-root is given."""
    return Path(args.cache_root).expanduser() if getattr(args, "cache_root", None) else out


def parse_effort_mix(text: str) -> list[tuple[str, float]]:
    """'max=70,medium=15,low=15' -> cumulative thresholds."""
    parts = []
    for item in text.split(","):
        name, _, val = item.partition("=")
        name = name.strip()
        if name not in EFFORT_LEVELS:
            raise SystemExit(f"--effort-mix: unknown level {name!r} (use {', '.join(EFFORT_LEVELS)})")
        parts.append((name, float(val)))
    total = sum(v for _, v in parts)
    if total <= 0:
        raise SystemExit("--effort-mix must have a positive total")
    acc, out = 0.0, []
    for name, v in parts:
        acc += v / total
        out.append((name, acc))
    return out


MIX_GROUPS = ("corpus", "agent", "legal", "generic", "broad", "tools", "chat", "reasoning",
              "general")
DEFAULT_MIX = "corpus=38,agent=21,legal=13,generic=11,broad=3,tools=4,chat=4,reasoning=4,general=2"
# Within the legal group: share of its budget spent analysing decisions (the analysis app's own
# task), and the real decisions' part of that; the rest goes to the legal seeds and 49-droit-francais.
LEGAL_ANALYSIS_SHARE = 0.5
LEGAL_REAL_SHARE = 0.7
# Render repeats agent sessions to reach the agent share, at most this many copies each.
MAX_AGENT_COPIES = 3


def _mix_weights(text: str) -> dict[str, float]:
    raw = {}
    for item in text.split(","):
        name, _, val = item.partition("=")
        name = name.strip()
        if name not in MIX_GROUPS:
            raise SystemExit(f"--mix: unknown group {name!r} (use {', '.join(MIX_GROUPS)})")
        raw[name] = float(val)
    return raw


def agent_share(text: str, profile: str) -> float | None:
    """Agent sessions' share of the short-window bundle, or None when the mix does not set one
    (then every session goes in once, outside the budget). Only the corpus profile has sessions."""
    raw = _mix_weights(text)
    if "agent" not in raw or "corpus" not in PROFILES[profile]:
        return None
    total = sum(raw.get(g, 0.0) for g in ("agent", *PROFILES[profile]))
    return raw["agent"] / total if total > 0 else None


def parse_mix(text: str, profile: str) -> dict[str, float]:
    """Prompt groups of 'corpus=55,agent=25,generic=15,broad=5' that the profile has, normalized
    among themselves: they split the generation budget. The agent weight is applied by render."""
    groups = PROFILES[profile]
    raw = _mix_weights(text)
    sel = {g: raw.get(g, 0.0) for g in groups}
    total = sum(sel.values())
    if total <= 0:
        raise SystemExit(f"--mix gives no weight to the groups of profile {profile!r}")
    return {g: v / total for g, v in sel.items() if v > 0}


def _unit(*parts) -> float:
    """Deterministic number in [0, 1) from the given parts."""
    h = hashlib.sha256("|".join(str(p) for p in parts).encode()).digest()
    return int.from_bytes(h[:8], "big") / 2**64


def group_of_file(file: str) -> str:
    """corpus, legal, generic or broad: the prompt group of a prompt's (or answer's) file."""
    if file in LEGAL_FILES or file.startswith("legal-"):
        return "legal"
    return file.split("-", 1)[1] if file.startswith("seed-") else "corpus"


def prompt_group(p: dict) -> str:
    return group_of_file(p.get("file", ""))


def plan_requests(prompts: list[dict], args) -> list[dict]:
    """Samples per prompt from the file's manifest share, deterministic order."""
    mix = parse_effort_mix(args.effort_mix)
    by_file: dict[str, float] = {}
    for p in prompts:
        by_file[p["file"]] = float(p.get("share") or 0.0)
    live = [v for v in by_file.values() if v > 0]
    mean_share = sum(live) / len(live) if live else 1.0
    items = []
    for p in prompts:
        share = float(p.get("share") or 0.0)
        if share <= 0:
            continue                      # unweighted files (29/30) are skipped
        spp = max(1, min(args.max_samples, round(args.samples_per_prompt * share / mean_share)))
        for k in range(spp):
            u = _unit(args.seed, "effort", p["id"], p["sha"], k)
            # A prompt may fix its effort (a decision is analysed at the app's own setting).
            effort = p.get("effort") or next(name for name, cut_ in mix if u < cut_)
            items.append({"prompt": p, "sample": k, "effort": effort,
                          "order": _unit(args.seed, "order", p["id"], p["sha"], k)})
    # Coverage first: every prompt's first answer comes before any prompt's
    # second one, so a budget that cannot cover everything still buys the most
    # distinct prompts (new activations) instead of repeats of the same ones.
    items.sort(key=lambda it: (it["sample"], it["order"]))
    return items


JSON_TYPES = {"object": dict, "array": list, "string": str, "integer": int,
              "number": (int, float), "boolean": bool, "null": type(None)}


def _schema_problem(schema, value, path: str = "$") -> str | None:
    """First place a JSON value disagrees with the JSON Schema structured outputs use
    (type, enum, const, required, properties, additionalProperties, items, anyOf,
    oneOf, allOf, minItems, maxItems); None when it agrees."""
    if not isinstance(schema, dict):
        return None if schema is True else f"{path}: malformed schema"
    types = schema.get("type")
    if isinstance(types, str):
        types = [types]
    if isinstance(types, list) and types:
        ok = False
        for t in types:
            want = JSON_TYPES.get(t)
            if want is None:
                ok = True
            elif t in ("integer", "number") and isinstance(value, bool):
                ok = False
            else:
                ok = isinstance(value, want)
            if ok:
                break
        if not ok:
            return f"{path}: {type(value).__name__} is not {types}"
    if "enum" in schema and value not in schema["enum"]:
        return f"{path}: not in enum"
    if "const" in schema and value != schema["const"]:
        return f"{path}: not the const value"
    if isinstance(schema.get("anyOf"), list):
        if not any(_schema_problem(sub, value, path) is None for sub in schema["anyOf"]):
            return f"{path}: matches no anyOf branch"
    if isinstance(schema.get("oneOf"), list):
        hits = sum(1 for sub in schema["oneOf"] if _schema_problem(sub, value, path) is None)
        if hits != 1:
            return f"{path}: matches {hits} oneOf branches"
    for sub in schema.get("allOf") or []:
        why = _schema_problem(sub, value, path)
        if why:
            return why
    if isinstance(value, dict):
        for key in schema.get("required") or []:
            if key not in value:
                return f"{path}: missing {key!r}"
        props = schema.get("properties") if isinstance(schema.get("properties"), dict) else {}
        extra = schema.get("additionalProperties", True)
        for key, sub in value.items():
            if key in props:
                why = _schema_problem(props[key], sub, f"{path}.{key}")
            elif extra is False:
                return f"{path}: unexpected {key!r}"
            elif isinstance(extra, dict):
                why = _schema_problem(extra, sub, f"{path}.{key}")
            else:
                why = None
            if why:
                return why
    if isinstance(value, list):
        items = schema.get("items")
        if isinstance(items, dict):
            for i, sub in enumerate(value):
                why = _schema_problem(items, sub, f"{path}[{i}]")
                if why:
                    return why
        if "minItems" in schema and len(value) < schema["minItems"]:
            return f"{path}: fewer than {schema['minItems']} items"
        if "maxItems" in schema and len(value) > schema["maxItems"]:
            return f"{path}: more than {schema['maxItems']} items"
    return None


def json_answer_problem(content: str, response_format) -> str | None:
    """Why an answer to a response_format request is not the JSON it asked for
    (None when it is). The model's own text is parsed, fences included, as oMLX
    returns it after its grammar has constrained every token."""
    text = content.strip()
    if text.startswith("```"):
        text = re.sub(r"^```[A-Za-z0-9_-]*\s*\n?", "", text)
        text = re.sub(r"\n?```\s*$", "", text).strip()
    try:
        value = json.loads(text)
    except ValueError:
        return "not JSON"
    if response_format.get("type") == "json_schema":
        spec = response_format.get("json_schema") or {}
        why = _schema_problem(spec.get("schema") or {}, value)
        if why:
            return f"JSON schema: {why}"
    return None


def verdict(content: str, reasoning: str, finish: str | None, tool_calls=None,
            response_format=None) -> tuple[bool, str]:
    import zlib

    text = f"{reasoning}\n{content}".strip()
    if not text and not tool_calls:
        return False, "empty"
    if len(text) > 4000:
        ratio = len(zlib.compress(text.encode("utf-8"))) / len(text.encode("utf-8"))
        if ratio < 0.08:
            return False, "repetition loop"
    if len(content) < 400 and not tool_calls and re.search(
            r"(?i)\b(i can(no|')t (help|assist)|i'm not able to help|i won't (help|provide))", content):
        return False, "refusal"
    if response_format and not tool_calls:
        # The grammar should have guaranteed this; a tool call turn is not the
        # final answer, so only the answer is checked against the schema.
        problem = json_answer_problem(content, response_format)
        if problem:
            return False, problem
    if finish == "length":
        # Thinking that hit the token cap is still the model's own text, so it
        # stays useful for calibration; it is kept and counted separately.
        return True, "truncated (kept)"
    return True, "ok"


def _form_value(schema, fallback=None):
    """A small deterministic value for a JSON Schema type, for a synthetic tool result."""
    if not isinstance(schema, dict):
        return fallback
    if schema.get("enum"):
        return schema["enum"][0]
    t = schema.get("type")
    if isinstance(t, list):
        t = next((x for x in t if x != "null"), None)
    if t == "string":
        return "sample"
    if t == "integer":
        return 1
    if t == "number":
        return 1.0
    if t == "boolean":
        return True
    if t == "array":
        return []
    if t == "object":
        return _form_object(schema)
    return fallback


def _form_object(schema) -> dict:
    props = schema.get("properties") if isinstance(schema.get("properties"), dict) else {}
    required = schema.get("required") if isinstance(schema.get("required"), list) else []
    keys = [k for k in required if k in props] or list(props)
    return {k: _form_value(props[k]) for k in keys}


def tool_result_content(tools: list[dict], call: dict) -> str:
    """The tool message content for a call, filled deterministically from the
    tool's parameter schema. The pipeline never executes the agent's tools, so
    this is a synthetic result: enough for the model to continue to a final answer."""
    fn = call.get("function") or {}
    name = fn.get("name") or ""
    try:
        args = json.loads(fn.get("arguments") or "{}")
    except (TypeError, ValueError):
        args = {}
    spec = next((t.get("function") or {} for t in tools
                 if (t.get("function") or {}).get("name") == name), {})
    params = spec.get("parameters") if isinstance(spec.get("parameters"), dict) else {}
    value = _form_object(params)
    if isinstance(args, dict):
        for k, v in args.items():
            if k in value and isinstance(v, type(value[k])):
                value[k] = v
    return json.dumps(value if value else {"ok": True})


def _ask(args, payload: dict) -> tuple[dict, float]:
    """One chat request, three tries on transport errors; (body, seconds)."""
    last = None
    for attempt in range(3):
        try:
            t0 = time.time()
            body = chat_raw(args.server, args.api_key, payload, args.timeout)
            return body, time.time() - t0
        except (urllib.error.URLError, TimeoutError, KeyError, ValueError, IndexError) as e:
            last = e
            time.sleep(min(30, 3 * 2 ** attempt))
    raise last


def _reply(body: dict) -> tuple[str, str, list | None, str | None, int]:
    """(content, reasoning, tool_calls, finish_reason, completion tokens) of a reply."""
    choice = body["choices"][0]
    msg = choice.get("message") or {}
    content = strip_think(msg.get("content") or "")
    reasoning = (msg.get("reasoning_content") or "").strip()
    if not reasoning:
        m = re.search(r"(?s)<think>(.*?)</think>", msg.get("content") or "")
        reasoning = m.group(1).strip() if m else ""
    tool_calls = msg.get("tool_calls") or None
    usage = body.get("usage") or {}
    tokens = int(usage.get("completion_tokens")
                 or (len(content) + len(reasoning) + len(json.dumps(tool_calls or ""))) // 4)
    return content, reasoning, tool_calls, choice.get("finish_reason"), tokens


def generate_one(item: dict, args, prof: dict, cache_dir: Path) -> dict:
    p = item["prompt"]
    f = prof
    payload = {
        "model": args.model,
        "messages": p["messages"],
        **f["sampling"],
        "max_tokens": int(p.get("max_tokens") or args.max_tokens),
        "seed": int(_unit(args.seed, "seed", p["id"], item["sample"]) * 2**31),
        "chat_template_kwargs": {**f["thinking_on"], "reasoning_effort": f["effort"][item["effort"]]},
    }
    if p.get("tools"):
        payload["tools"] = p["tools"]
    if p.get("response_format"):
        payload["response_format"] = p["response_format"]
    key = sha(json.dumps([GENERATE_VERSION, p["sha"], p["messages"], item["sample"], payload],
                         sort_keys=True))
    cpath = cache_dir / f"{key}.json"
    if cpath.exists():
        rec = json.loads(cpath.read_text(encoding="utf-8"))
        rec["cached"] = True
        rec["group"] = prompt_group(p)
        return rec
    last_err = None
    for attempt in range(3):
        try:
            body, seconds = _ask(args, payload)
            content, reasoning, tool_calls, finish, tokens = _reply(body)
            messages = p["messages"]
            tool_results = None
            # A tool call from a tools prompt gets a synthetic result and a second
            # turn, as an API client continues the conversation; the final text
            # after the tool result is the answer that gets rendered.
            if p.get("tools") and tool_calls:
                calls = []
                for i, call in enumerate(tool_calls):
                    if isinstance(call, dict):
                        c = dict(call)
                        c.setdefault("id", f"call_{i}")
                        calls.append(c)
                if calls:
                    turns = [{"role": "assistant", "content": "", "tool_calls": calls}]
                    tool_results = []
                    for c in calls:
                        out = tool_result_content(p["tools"], c)
                        turns.append({"role": "tool", "tool_call_id": c["id"], "content": out})
                        tool_results.append({"tool_call_id": c["id"], "content": out})
                    messages = [*p["messages"], *turns]
                    follow = dict(payload)
                    follow["messages"] = messages
                    body2, seconds2 = _ask(args, follow)
                    content, reasoning, tool_calls, finish, tokens2 = _reply(body2)
                    tokens += tokens2
                    seconds += seconds2
            ok, why = verdict(content, reasoning, finish, tool_calls, p.get("response_format"))
            rec = {"key": key, "id": p["id"], "file": p["file"], "sha": p["sha"],
                   "sample": item["sample"], "effort": item["effort"],
                   "model": args.model, "messages": messages, "tools": p.get("tools"),
                   "response_format": p.get("response_format"), "tool_results": tool_results,
                   "reasoning": reasoning, "content": content, "tool_calls": tool_calls,
                   "finish_reason": finish, "tokens": tokens,
                   "seconds": round(seconds, 2), "keep": ok, "why": why,
                   "version": GENERATE_VERSION}
            tmp = cpath.with_suffix(".tmp")
            tmp.write_text(json.dumps(rec, ensure_ascii=False), encoding="utf-8")
            os.replace(tmp, cpath)
            rec["cached"] = False
            rec["group"] = prompt_group(p)
            return rec
        except (urllib.error.URLError, TimeoutError, KeyError, ValueError, IndexError) as e:
            last_err = e
            time.sleep(min(30, 3 * 2 ** attempt))
    return {"id": p["id"], "file": p["file"], "error": str(last_err), "keep": False,
            "why": "request failed", "tokens": 0, "cached": False, "group": prompt_group(p)}


def model_tag(name: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]+", "_", name)


def answers_dir(out: Path, args) -> Path:
    return out / "answers" / model_tag(args.model)


def _run_group(group: str, items: list[dict], budget: int, args, prof: dict, cache_dir: Path,
               clock: dict) -> tuple[list[dict], int]:
    """Generate one prompt group up to its token budget (shared progress clock)."""
    results: list[dict] = []
    tokens_done = 0
    failures_in_row = 0
    it = iter(items)
    pending: dict = {}
    with cf.ThreadPoolExecutor(max_workers=args.concurrency) as ex:
        def submit_next():
            if tokens_done >= budget:
                return False
            nxt = next(it, None)
            if nxt is None:
                return False
            if clock["fresh_start"] is None:
                clock["fresh_start"] = time.time()
            pending[ex.submit(generate_one, nxt, args, prof, cache_dir)] = nxt
            return True

        for _ in range(args.concurrency):
            if not submit_next():
                break
        while pending:
            done, _ = cf.wait(list(pending), return_when=cf.FIRST_COMPLETED)
            for fut in done:
                pending.pop(fut)
                rec = fut.result()
                results.append(rec)
                tokens_done += int(rec.get("tokens") or 0)
                clock["tokens"] += int(rec.get("tokens") or 0)
                clock["answers"] += 1
                if not rec.get("cached"):
                    clock["fresh_tokens"] += int(rec.get("tokens") or 0)
                failures_in_row = failures_in_row + 1 if rec.get("why") == "request failed" else 0
                if failures_in_row >= 10:
                    print("generate: 10 failed requests in a row; is the server up? "
                          f"last error: {rec.get('error')}", file=sys.stderr, flush=True)
                    ex.shutdown(cancel_futures=True)
                    raise SystemExit(2)
                n = clock["answers"]
                rate = clock["fresh_tokens"] / max(time.time() - (clock["fresh_start"] or clock["t0"]), 1e-6)
                if not clock["pilot_reported"] and clock["fresh_tokens"] and n >= args.pilot:
                    remaining = max(clock["budget"] - clock["tokens"], 0)
                    print(f"generate: pilot {n} answers, {rate:.0f} tokens/s overall -> "
                          f"about {remaining / max(rate, 1e-6) / 3600:.1f} h for the remaining "
                          f"{remaining:,} tokens", flush=True)
                    clock["pilot_reported"] = True
                # A line per new answer (each can take minutes); cached ones in batches.
                if not rec.get("cached") or n % args.log_every == 0:
                    el = time.time() - clock["t0"]
                    eta = (max(clock["budget"] - clock["tokens"], 0) / max(rate, 1e-6)
                           if clock["fresh_tokens"] else 0)
                    this = ("" if rec.get("cached") else
                            f" (+{int(rec.get('tokens') or 0):,} {rec.get('effort') or ''}"
                            f"{'' if rec.get('keep') else ', dropped: ' + str(rec.get('why'))})")
                    print(f"generate: [{group}] {n} answers{this}, {clock['tokens']:,}/{clock['budget']:,} "
                          f"tokens, {el / 60:.0f} min elapsed, ~{eta / 60:.0f} min left", flush=True)
                submit_next()
    return results, tokens_done


def do_generate(out: Path, args) -> int:
    prompts = (read_jsonl(out / "prompts.jsonl") + read_jsonl(out / "seed_prompts.jsonl")
               + read_jsonl(out / "legal_prompts.jsonl"))
    if not prompts:
        print("no prompts (run extract, derive and seed first)", file=sys.stderr)
        return 1
    prof = model_profile(args.model, args.model_profile)
    adir = answers_dir(out, args)
    adir.mkdir(parents=True, exist_ok=True)
    cache_dir = cache_root(out, args) / "answers" / model_tag(args.model) / "cache"
    cache_dir.mkdir(parents=True, exist_ok=True)
    mix = parse_mix(args.mix, args.profile)
    budget = int(args.budget_tokens)
    groups = {g: [p for p in prompts if prompt_group(p) == g] for g in mix}
    missing = [g for g, ps in groups.items() if not ps]
    if missing:
        print(f"generate: no prompts for group(s) {missing}; run the seed stage first "
              "(and the legal stage for the legal group)", file=sys.stderr)
        return 1
    print(f"generate: profile {args.profile}, mix "
          + ", ".join(f"{g} {f:.0%} ({len(groups[g])} prompts)" for g, f in mix.items())
          + f"; budget {budget:,} tokens; model {args.model}; concurrency {args.concurrency}", flush=True)
    clock = {"t0": time.time(), "fresh_start": None, "fresh_tokens": 0, "tokens": 0,
             "answers": 0, "pilot_reported": False, "budget": budget}
    results: list[dict] = []
    group_tokens = {}
    for g, frac in mix.items():
        for sub, ps, share in split_group(g, groups[g]):
            items = plan_requests(ps, args)
            res, tok = _run_group(sub, items, int(round(budget * frac * share)), args, prof, cache_dir, clock)
            results += res
            group_tokens[sub] = tok

    kept = [r for r in results if r.get("keep")]
    write_jsonl(adir / f"answers-{args.profile}.jsonl", sorted(kept, key=lambda r: (r["id"], r["sample"])))
    why_counts: dict[str, int] = {}
    effort_counts: dict[str, int] = {}
    for r in results:
        why_counts[r["why"]] = why_counts.get(r["why"], 0) + 1
        if r.get("keep"):
            effort_counts[r["effort"]] = effort_counts.get(r["effort"], 0) + 1
    by_file: dict[str, list[int]] = {}
    for r in results:
        acc = by_file.setdefault(r["file"], [0, 0, 0])
        acc[0 if r.get("keep") else 1] += 1
        acc[2] += int(r.get("tokens") or 0)
    summary = {"model": args.model, "profile": args.profile, "mix": mix,
               "requests": len(results), "kept": len(kept), "tokens": clock["tokens"],
               "tokens_by_group": group_tokens, "budget": budget, "verdicts": why_counts,
               "kept_by_effort": effort_counts,
               "with_tool_calls": sum(1 for r in kept if r.get("tool_calls")),
               "with_response_format": sum(1 for r in kept if r.get("response_format")),
               "by_file": {k: {"kept": a, "dropped": b, "tokens": t} for k, (a, b, t) in sorted(by_file.items())},
               "minutes": round((time.time() - clock["t0"]) / 60, 1),
               "speed": generation_speed(results)}
    (adir / f"generate-{args.profile}.json").write_text(json.dumps(summary, indent=1), encoding="utf-8")
    print(f"generate: done — {len(kept)}/{len(results)} answers kept, {clock['tokens']:,} tokens "
          f"{group_tokens}, verdicts {why_counts} -> {adir}", flush=True)
    sp = summary["speed"]
    if sp["answers"]:
        print(f"generate: speed {sp['tokens_per_second']:.1f} tokens/s over {sp['answers']} answers "
              f"({sp['new_answers']} new this time)", flush=True)
    return 0


def split_group(group: str, prompts: list[dict]) -> list[tuple[str, list[dict], float]]:
    """(name, prompts, share of the group's budget) per sub-run. In the legal group, analyses of
    decisions get LEGAL_ANALYSIS_SHARE of the budget (real ones first, LEGAL_REAL_SHARE of that):
    their answers are long (maximum effort), and pooled with the short ones they would take what
    their count does not justify. Empty parts give their share to the others."""
    if group != "legal":
        return [(group, prompts, 1.0)]
    parts = [("legal-decision", [p for p in prompts if p.get("file") == "legal-decision"],
              LEGAL_ANALYSIS_SHARE * LEGAL_REAL_SHARE),
             ("legal-synth", [p for p in prompts if p.get("file") == "legal-synth"],
              LEGAL_ANALYSIS_SHARE * (1 - LEGAL_REAL_SHARE)),
             ("legal", [p for p in prompts if p.get("file") not in ("legal-decision", "legal-synth")],
              1 - LEGAL_ANALYSIS_SHARE)]
    parts = [x for x in parts if x[1]]
    total = sum(w for _, _, w in parts)
    return [(n, ps, w / total) for n, ps, w in parts]


def generation_speed(results: list[dict]) -> dict:
    """Decode speed as the client saw it: tokens / request time (prompt
    processing included), over every answer that recorded its time."""
    timed = [r for r in results if r.get("seconds") and r.get("tokens")]
    new = [r for r in timed if not r.get("cached")]
    rate = lambda rs: round(sum(r["tokens"] for r in rs) / max(sum(r["seconds"] for r in rs), 1e-6), 2) if rs else None
    return {"answers": len(timed), "tokens_per_second": rate(timed),
            "new_answers": len(new), "new_tokens_per_second": rate(new)}


# ---------------------------------------------------------------------------
# agent (PREP_PLAN.md §5): the model works as a coding agent on task repos
# ---------------------------------------------------------------------------

AGENT_VERSION = "agent-v1"
AGENT_TASKS_DIR = REPO / "agent_tasks" / "tasks"


def do_agent(out: Path, args) -> int:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import agent_harness as ah

    prof = model_profile(args.model, args.model_profile)
    f = prof
    tasks_dir = Path(args.agent_tasks).expanduser() if args.agent_tasks else AGENT_TASKS_DIR
    tasks = [ah.load_task(d) for d in sorted(tasks_dir.iterdir()) if (d / "task.json").exists()]
    tasks = [t for t in tasks if not t.get("holdout")]
    if not tasks:
        print(f"agent: no tasks in {tasks_dir}", file=sys.stderr)
        return 1
    root = cache_root(out, args)
    cache_dir = root / "answers" / model_tag(args.model) / "agent-cache"
    cache_dir.mkdir(parents=True, exist_ok=True)
    work_root = root / "agent-work"
    work_root.mkdir(parents=True, exist_ok=True)
    mix = parse_effort_mix(args.effort_mix)
    jobs = []
    for t in tasks:
        for k in range(args.agent_samples):
            u = _unit(args.seed, "agent-effort", t["id"], k)
            effort = next(name for name, cut_ in mix if u < cut_)
            base = {"model": args.model, **f["sampling"], "max_tokens": args.agent_turn_tokens,
                    "seed": int(_unit(args.seed, "agent-seed", t["id"], k) * 2**31),
                    "chat_template_kwargs": {**f["thinking_on"], "reasoning_effort": f["effort"][effort]}}
            key = sha(json.dumps([AGENT_VERSION, t["hash"], k, base, args.agent_max_steps], sort_keys=True))
            jobs.append((t, k, effort, base, key))
    if args.check_cache:
        missing = sum(1 for j in jobs if not (cache_dir / f"{j[4]}.json").exists())
        print(f"agent: {len(jobs) - missing}/{len(jobs)} sessions cached")
        return 0 if missing == 0 else 1
    print(f"agent: {len(jobs)} sessions over {len(tasks)} tasks ({args.agent_samples} per task), "
          f"sandbox {args.sandbox}, concurrency {args.agent_concurrency}", flush=True)

    def run_job(job):
        t, k, effort, base, key = job
        cpath = cache_dir / f"{key}.json"
        if cpath.exists():
            rec = json.loads(cpath.read_text(encoding="utf-8"))
            rec["cached"] = True
            return rec
        try:
            rec = ah.run_session(t, lambda payload: chat_raw(args.server, args.api_key, payload, args.timeout),
                                 base, work_root=work_root, sandbox_kind=args.sandbox,
                                 max_steps=args.agent_max_steps)
        except Exception as e:  # sandbox or server failure: report, do not cache
            return {"task": t["id"], "keep": False, "why": f"session failed: {e}", "tokens": 0,
                    "cached": False, "sample": k}
        rec.update({"key": key, "sample": k, "effort": effort, "model": args.model,
                    "version": AGENT_VERSION})
        tmp = cpath.with_suffix(".tmp")
        tmp.write_text(json.dumps(rec, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, cpath)
        rec["cached"] = False
        return rec

    results = []
    t0 = time.time()
    with cf.ThreadPoolExecutor(max_workers=args.agent_concurrency) as ex:
        for i, rec in enumerate(ex.map(run_job, jobs), 1):
            results.append(rec)
            status = "cached" if rec.get("cached") else rec.get("why")
            solved = {True: "solved", False: "not solved", None: "-"}[rec.get("check_passed")]
            print(f"agent: {i}/{len(jobs)} {rec['task']} #{rec.get('sample')} "
                  f"steps={rec.get('steps', '-')} {rec.get('stop_reason', '')} {solved} [{status}] "
                  f"{(time.time() - t0) / 60:.0f} min", flush=True)
    kept = [r for r in results if r.get("keep")]
    adir = answers_dir(out, args)
    adir.mkdir(parents=True, exist_ok=True)
    write_jsonl(adir / "agent-sessions.jsonl", sorted(kept, key=lambda r: (r["task"], r["sample"])))
    failed = [r for r in results if str(r.get("why", "")).startswith("session failed")]
    summary = {"model": args.model, "sessions": len(results), "kept": len(kept),
               "solved": sum(1 for r in kept if r.get("check_passed")),
               "failed_to_run": len(failed),
               "tokens": sum(int(r.get("tokens") or 0) for r in results),
               "mean_steps": round(sum(r.get("steps", 0) for r in kept) / max(len(kept), 1), 1),
               "by_task": {t["id"]: sum(1 for r in kept if r["task"] == t["id"]) for t in tasks},
               "minutes": round((time.time() - t0) / 60, 1)}
    (adir / "agent.json").write_text(json.dumps(summary, indent=1), encoding="utf-8")
    print(f"agent: done — {summary['kept']}/{summary['sessions']} sessions kept, {summary['solved']} solved "
          f"by their check, {summary['failed_to_run']} failed to run -> {adir}", flush=True)
    for r in failed[:5]:
        print(f"  {r['task']}: {r['why']}", file=sys.stderr)
    return 1 if failed and len(failed) == len(results) else 0


# ---------------------------------------------------------------------------
# render (needs transformers: run with the oMLX venv python)
# ---------------------------------------------------------------------------


def template_messages(messages: list[dict]) -> list[dict]:
    """Messages as chat templates expect them: tool-call arguments as a mapping.

    The OpenAI API returns ``arguments`` as a JSON string, but Qwen-style
    templates iterate it with ``|items``. Arguments that are not a JSON object
    (the model wrote broken JSON) are kept as {"arguments": <raw text>}, so the
    text the model produced still reaches the calibration.
    """
    fixed = []
    for m in messages:
        if not m.get("tool_calls"):
            fixed.append(m)
            continue
        calls = []
        for tc in m["tool_calls"]:
            fn = dict(tc.get("function") or {})
            raw = fn.get("arguments")
            if not isinstance(raw, dict):
                try:
                    parsed = json.loads(raw) if isinstance(raw, str) else None
                except ValueError:
                    parsed = None
                fn["arguments"] = parsed if isinstance(parsed, dict) else {"arguments": "" if raw is None else str(raw)}
            calls.append({**tc, "function": fn})
        fixed.append({**m, "tool_calls": calls})
    return fixed


def answer_group(r: dict) -> str:
    """corpus, legal, generic or broad: the prompt group an answer belongs to."""
    return group_of_file(r.get("file", ""))


def split_holdout(rows: list[dict], unit_of, group_of, share: float, seed) -> tuple[list[dict], dict]:
    """Keep a deterministic share of whole units (a prompt, a task) out of the
    calibration, per group. Returns (calibration rows, {group: held-out rows}).

    Whole units, never single samples: two answers to one prompt are near-twins,
    and an eval text whose twin was calibrated on measures memory, not quality.
    A group with at least 5 units always holds out at least one."""
    if share <= 0:
        return rows, {}
    units: dict[str, set] = {}
    for r in rows:
        units.setdefault(group_of(r), set()).add(unit_of(r))
    held_units = set()
    for g, us in units.items():
        pick = {u for u in us if _unit(seed, "holdout", u) < share}
        if not pick and len(us) >= 5:
            pick = {min(us, key=lambda u: _unit(seed, "holdout", u))}
        held_units |= {(g, u) for u in pick}
    keep, held = [], {}
    for r in rows:
        g = group_of(r)
        if (g, unit_of(r)) in held_units:
            held.setdefault(g, []).append(r)
        else:
            keep.append(r)
    return keep, held


def make_renderer(source: str, prof: dict):
    """(tokenizer, render) where render(messages, tools) -> text in the source
    model's own chat template with the profile's settings; (None, None) when the
    source has no chat template."""
    from transformers import AutoTokenizer
    tok = AutoTokenizer.from_pretrained(source)
    if not getattr(tok, "chat_template", None):
        print(f"{source} has no chat template", file=sys.stderr)
        return None, None
    kwargs = prof["render_kwargs"]
    fix = template_messages if prof["tool_arguments"] == "mapping" else (lambda m: m)

    def render(messages, tools):
        extra = {"tools": tools} if tools else {}
        return tok.apply_chat_template(fix(messages), tokenize=False,
                                       add_generation_prompt=False, **extra, **kwargs)
    return tok, render


def json_system_prompt(response_format, *, tools_available: bool = False) -> str | None:
    """The leading-system instruction oMLX adds for a response_format request
    (omlx/api/tool_calling.py, build_json_system_prompt): the grammar constrains
    the tokens, so the instruction tells the model what its final answer must
    contain, leaving reasoning and any tool calls before it free."""
    if not response_format:
        return None
    kind = response_format.get("type")
    if kind == "json_object":
        if not tools_available:
            return ("You must respond with valid JSON only. "
                    "Do not include any explanation or text outside the JSON object.")
        prompt = ("Your final answer must be valid JSON only. "
                  "Do not include Markdown or text outside the final JSON object.")
    elif kind == "json_schema":
        spec = response_format.get("json_schema") or {}
        schema = spec.get("schema") or {}
        name = spec.get("name") or "response"
        description = spec.get("description") or ""
        if tools_available:
            prompt = f"Your final answer must be valid JSON matching the '{name}' schema."
        else:
            prompt = f"You must respond with valid JSON matching the '{name}' schema."
        if description:
            prompt += f" {description}"
        prompt += f"\n\nJSON Schema:\n```json\n{json.dumps(schema, indent=2)}\n```\n\n"
        if tools_available:
            prompt += ("For the final answer, return only the JSON value, "
                       "with no Markdown or text outside it.")
        else:
            prompt += "Respond with only the JSON object, no additional text or explanation."
    else:
        return None
    if tools_available:
        prompt += ("\nYou may call available tools as needed before your final answer. "
                   "The JSON format requirement applies only to the final answer, "
                   "not to tool calls or tool results.")
    return prompt


def inject_json_instruction(messages: list[dict], instruction: str) -> list[dict]:
    """Append the instruction to a leading system message, or prepend one
    (omlx/server.py, _inject_json_instruction): a mid-conversation system
    message stays where it is, as the prefix cache keeps it."""
    messages = list(messages)
    if messages and messages[0].get("role") == "system":
        first = dict(messages[0])
        first["content"] = f"{first.get('content', '')}\n\n{instruction}"
        messages[0] = first
    else:
        messages.insert(0, {"role": "system", "content": instruction})
    return messages


def do_check(args) -> int:
    """Render one conversation shaped like the pipeline's (thinking, a tool call
    with JSON-string arguments as the API returns them, a tool result) through
    the source's chat template: a template the profile does not fit fails here,
    in seconds, instead of after hours of generation."""
    try:
        import transformers  # noqa: F401
    except ImportError:
        print("check needs `transformers`: run it with the oMLX venv python", file=sys.stderr)
        return 1
    if not args.source:
        print("check needs --source <source model dir>", file=sys.stderr)
        return 1
    prof = model_profile(args.model or "", args.model_profile)
    tools = [{"type": "function", "function": {
        "name": "read_file", "description": "read a file",
        "parameters": {"type": "object", "properties": {"path": {"type": "string"}}, "required": ["path"]}}}]
    messages = [
        {"role": "system", "content": "you are a coding assistant."},
        {"role": "user", "content": "what does setup.py do?"},
        {"role": "assistant", "content": "", "reasoning_content": "i should read checkmarkthinking first.",
         "tool_calls": [{"id": "c1", "type": "function",
                         "function": {"name": "read_file", "arguments": json.dumps({"path": "checkmarkpath"})}}]},
        {"role": "tool", "tool_call_id": "c1", "content": "checkmarkresult"},
        {"role": "assistant", "content": "checkmarkanswer", "reasoning_content": "checkmarklast"},
    ]
    try:
        _, render = make_renderer(args.source, prof)
        text = render(messages, tools) if render else None
    except Exception as e:  # the template rejected the conversation
        print(f"check: the chat template of {args.source} fails on a tool-call conversation "
              f"with profile {prof['id']}: {type(e).__name__}: {e}", file=sys.stderr)
        return 1
    if text is None:
        return 1
    missing = [m for m in ("checkmarkthinking", "checkmarkpath", "checkmarkresult", "checkmarkanswer")
               if m not in text]
    if missing:
        print(f"check: the rendered conversation lost {missing} (profile {prof['id']}: "
              "render.template_kwargs must keep thinking, render.tool_arguments must fit the template)",
              file=sys.stderr)
        return 1
    print(f"check: chat template renders thinking, tool calls and tool results "
          f"({len(text):,} chars, profile {prof['id']})")
    rf = {"type": "json_schema", "json_schema": {
        "name": "file_summary", "description": "",
        "schema": {"type": "object", "properties": {
            "path": {"type": "string"}, "size": {"type": "integer"}},
            "required": ["path", "size"], "additionalProperties": False},
        "strict": True}}
    instruction = json_system_prompt(rf, tools_available=bool(tools))
    try:
        text2 = render(inject_json_instruction(messages, instruction), tools)
    except Exception as e:  # the template rejected the conversation
        print(f"check: the chat template of {args.source} fails on a response_format "
              f"conversation with profile {prof['id']}: {type(e).__name__}: {e}", file=sys.stderr)
        return 1
    missing = [m for m in ("checkmarkthinking", "checkmarkpath", "checkmarkresult",
                           "checkmarkanswer", "file_summary", "JSON Schema:") if m not in text2]
    if missing:
        print(f"check: the rendered response_format conversation lost {missing} (profile "
              f"{prof['id']}: the template must keep its leading system message)",
              file=sys.stderr)
        return 1
    print(f"check: chat template renders the JSON schema instruction with tools "
          f"({len(text2):,} chars, profile {prof['id']})")
    return 0


def place_agent_sessions(session_texts: list[tuple[str, str]], other: list[tuple[str, str]],
                         share: float | None, tok, seed) -> dict:
    """Agent session texts for the bundle at ``share`` of its tokens.

    Without a share, every session goes in once. Otherwise sessions are taken in a fixed
    pseudo-random order, whole, until their tokens reach share/(1-share) of the other text:
    subsampled when there is more than that, repeated (at most MAX_AGENT_COPIES times each)
    when there is less. Long documents are not affected: they hold every session once.
    """
    sized = sorted(((sha(f"{seed}|agent|{k}"), t, len(tok(t, add_special_tokens=False)["input_ids"]))
                    for k, t in session_texts), key=lambda x: x[0])
    total = sum(n for _, _, n in sized)
    if share is None or not sized:
        chosen = [(key, t) for key, t, _ in sized]
        tokens, target = total, None
    else:
        other_tokens = sum(len(tok(t, add_special_tokens=False)["input_ids"]) for _, t in other)
        want = share / (1.0 - share) * other_tokens if share < 1 else float("inf")
        chosen, tokens = [], 0
        for copy in range(MAX_AGENT_COPIES):
            for key, t, n in sized:
                if tokens >= want:
                    break
                # Take a session when it brings the total closer to the target.
                if tokens + n <= want or (tokens + n - want) < (want - tokens):
                    chosen.append((sha(f"{key}|copy{copy}"), t))
                    tokens += n
            if tokens >= want or len(chosen) < (copy + 1) * len(sized):
                break
        target = share
        total = tokens + other_tokens
    if share is not None:
        achieved = tokens / total if total else 0.0
    else:
        achieved = None
    return {"texts": chosen, "sessions": len(sized), "copies": len(chosen), "tokens": tokens,
            "target_share": target, "share": achieved}


def do_render(out: Path, args) -> int:
    try:
        import transformers  # noqa: F401
    except ImportError:
        print("render needs `transformers`: run it with the oMLX venv python", file=sys.stderr)
        return 1
    if not args.source:
        print("render needs --source <source model dir> (for its tokenizer and chat template)",
              file=sys.stderr)
        return 1
    adir = answers_dir(out, args)
    answers = read_jsonl(adir / f"answers-{args.profile}.jsonl")
    sessions = (read_jsonl(adir / "agent-sessions.jsonl")
                if "corpus" in PROFILES[args.profile] and not args.no_agent else [])
    if not answers:
        print(f"no kept answers for profile {args.profile} in {adir} (run generate first)",
              file=sys.stderr)
        return 1
    # The held-out eval: a share of the model's own conversations, kept out of the
    # calibration (short and long windows alike) and written as heldout files.
    # Agent sessions are held out per task.
    answers, held = split_holdout(answers, lambda r: r["id"], answer_group, args.holdout_share, args.seed)
    sessions, held_agent = split_holdout(sessions, lambda r: r["task"], lambda r: "agent",
                                         args.holdout_share, args.seed)
    held.update(held_agent)
    tok, render = make_renderer(args.source, model_profile(args.model, args.model_profile))
    if render is None:
        return 1

    mode = "template"
    texts = []
    doc_meta: dict[str, dict] = {}
    tools_dropped = 0
    json_dropped = 0

    def prompt_messages(r):
        # What oMLX puts in the model's prompt for a response_format request:
        # the JSON instruction in the leading system message, kept across turns.
        msgs = r["messages"]
        if r.get("response_format"):
            instruction = json_system_prompt(r["response_format"],
                                            tools_available=bool(r.get("tools")))
            if instruction:
                msgs = inject_json_instruction(msgs, instruction)
        return msgs

    def answer_text(r):
        nonlocal mode, tools_dropped, json_dropped
        assistant = {"role": "assistant", "content": r["content"]}
        if r.get("reasoning"):
            assistant["reasoning_content"] = r["reasoning"]
        if r.get("tool_calls"):
            assistant["tool_calls"] = r["tool_calls"]
        msgs = [*prompt_messages(r), assistant]
        if mode == "template":
            text = render(msgs, r.get("tools"))
            if r.get("reasoning") and r["reasoning"][:80] not in text:
                # This template drops reasoning_content: put the thinking in
                # the content as <think> blocks, the format the model emits.
                mode = "inline-think"
        if mode == "inline-think":
            inline = dict(assistant)
            inline.pop("reasoning_content", None)
            if r.get("reasoning"):
                inline["content"] = f"<think>\n{r['reasoning']}\n</think>\n\n{r['content']}"
            text = render([*msgs[:-1], inline], r.get("tools"))
        if r.get("tool_calls"):
            names = [((c.get("function") or {}).get("name") or "") for c in r["tool_calls"]]
            if not all(n and n in text for n in names):
                tools_dropped += 1
        if r.get("response_format"):
            instruction = json_system_prompt(r["response_format"],
                                            tools_available=bool(r.get("tools")))
            if instruction and instruction.splitlines()[0][:48] not in text:
                json_dropped += 1
        return text

    for r in answers:
        k = sha(f"{args.seed}|{r['key']}")
        texts.append((k, answer_text(r)))
        doc_meta[k] = {"group": answer_group(r), "id": r.get("id"),
                       "file": r.get("file"), "key": r.get("key"),
                       "kind": "answer"}

    # A whole agent session: system, task, assistant turns with thinking and
    # tool calls, and tool results, rendered with its tool definitions.
    session_texts = [(r["key"], render(r["messages"], r.get("tools"))) for r in sessions]
    session_docs: dict[str, dict] = {}
    for r, (k, _text) in zip(sessions, session_texts):
        doc = {"group": "agent", "task": r.get("task"), "id": r.get("key"),
               "kind": "agent"}
        orig = sha(f"{args.seed}|agent|{k}")
        session_docs[orig] = {**doc, "copy": 0}
        for copy in range(MAX_AGENT_COPIES):
            session_docs[sha(f"{orig}|copy{copy}")] = {**doc, "copy": copy}

    passages = []
    passage_rows = []
    if "corpus" in PROFILES[args.profile]:
        passage_rows = [b for b in read_jsonl(out / "blocks.jsonl") if b["mode"] == "passage"]
        passages = [b["text"] for b in passage_rows]
    for b in passage_rows:
        t = b["text"]
        k = sha(f"{args.seed}|passage|{t}")
        texts.append((k, t))
        doc_meta[k] = {"group": "passage", "kind": "passage",
                       "file": b.get("file"), "id": b.get("id")}

    agent = place_agent_sessions(session_texts, texts, agent_share(args.mix, args.profile), tok, args.seed)
    texts += agent.pop("texts")
    for k, _text in texts:
        if k not in doc_meta and k in session_docs:
            doc_meta[k] = session_docs[k]
    texts.sort(key=lambda x: x[0])
    bundle = "\n".join(t for _, t in texts) + "\n"

    document_path = adir / f"documents-{args.profile}.jsonl"
    documents = []
    for k, text in texts:
        meta = doc_meta.get(k, {"group": "unknown", "kind": "unknown"})
        documents.append({"key": k, "text": text,
                          "tokens": len(tok(text, add_special_tokens=False)["input_ids"]),
                          **meta})
    write_jsonl(document_path, documents)

    # Long documents for long-context windows: every agent session, plus chained
    # conversations (consecutive answers from the same file as one multi-turn
    # session) grown to about the window length. Short leftovers are dropped.
    long_docs = []
    long_meta = []
    target_chars = int(args.long_len * 3.5)
    for r in sessions:
        long_docs.append(render(r["messages"], r.get("tools")))
        long_meta.append({"group": "agent", "task": r.get("task"),
                          "id": r.get("key"), "kind": "agent"})
    by_file: dict[str, list[dict]] = {}
    for r in answers:
        if not r.get("tools") and not r.get("response_format"):
            by_file.setdefault(r["file"], []).append(r)
    for _, rows in sorted(by_file.items()):
        rows.sort(key=lambda r: (r["id"], r["sample"]))
        chain, size = [], 0
        for r in rows:
            turn_user = r["messages"][-1]
            turn_asst = {"role": "assistant", "content": r["content"]}
            if r.get("reasoning"):
                turn_asst["reasoning_content"] = r["reasoning"]
            if not chain and r["messages"][0]["role"] == "system":
                chain.append(r["messages"][0])
            chain += [turn_user, turn_asst]
            size += len(turn_user["content"]) + len(r["content"]) + len(r.get("reasoning") or "")
            if size >= target_chars:
                long_docs.append(render(chain, None))
                long_meta.append({"group": answer_group(rows[0]), "kind": "chained",
                                  "file": rows[0].get("file")})
                chain, size = [], 0
        if chain and size >= target_chars // 4:
            long_docs.append(render(chain, None))
            long_meta.append({"group": answer_group(rows[0]), "kind": "chained",
                              "file": rows[0].get("file")})
    long_path = (Path(args.long_bundle).expanduser() if args.long_bundle
                 else adir / f"bundle-long-{args.profile}.jsonl")
    write_jsonl(long_path, [{"text": t} for t in long_docs])
    long_meta_path = adir / f"long-documents-{args.profile}.jsonl"
    write_jsonl(long_meta_path, [{"text": t, **m} for t, m in zip(long_docs, long_meta)])

    hdir = Path(args.heldout_dir).expanduser() if args.heldout_dir else adir / f"heldout-{args.profile}"
    hdir.mkdir(parents=True, exist_ok=True)
    for old in hdir.glob("heldout-*.txt"):
        old.unlink()
    heldout = {}
    for g in (*PROFILES[args.profile], "agent"):
        rows = sorted(held.get(g, []), key=lambda r: r["key"])
        if not rows:
            continue
        docs = ([render(r["messages"], r.get("tools")) for r in rows] if g == "agent"
                else [answer_text(r) for r in rows])
        text = "\n".join(docs) + "\n"
        hpath = hdir / f"heldout-{g}.txt"
        hpath.write_text(text, encoding="utf-8")
        heldout[g] = {"file": str(hpath), "items": len(rows),
                      "tokens": len(tok(text, add_special_tokens=False)["input_ids"]),
                      "units": sorted({r["task"] if g == "agent" else r["id"] for r in rows})}

    specials = set(getattr(tok, "all_special_tokens", []) or [])
    for t in (getattr(tok, "added_tokens_decoder", {}) or {}).values():
        specials.add(getattr(t, "content", str(t)))
    broken = []
    for sp in sorted(specials):
        if sp and sp in bundle:
            ids = tok.encode(sp, add_special_tokens=False)
            if len(ids) != 1:
                broken.append((sp, ids))
    if broken:
        print(f"special tokens do not survive as single tokens: {broken[:5]}", file=sys.stderr)
        return 1

    path = Path(args.bundle).expanduser() if args.bundle else adir / f"bundle-{args.profile}.txt"
    tmp = path.with_suffix(".tmp")
    tmp.write_text(bundle, encoding="utf-8")
    os.replace(tmp, path)
    n_tokens = len(tok(bundle, add_special_tokens=False)["input_ids"])
    summary = {"bundle": str(path), "profile": args.profile, "sha256": sha(bundle),
               "source": str(Path(args.source).expanduser()),
               "conversations": len(answers), "agent_sessions": len(sessions), "passages": len(passages),
               "with_tools": sum(1 for r in answers if r.get("tools")),
               "with_response_format": sum(1 for r in answers if r.get("response_format")),
               "tool_calls_missing_after_render": tools_dropped,
               "json_instructions_missing_after_render": json_dropped,
               "tokens": n_tokens, "mode": mode, "agent": agent,
               "long_documents": len(long_docs), "long_bundle": str(long_path),
               "long_documents_meta": str(long_meta_path),
               "documents": str(document_path), "document_count": len(documents),
               "long_tokens_est": int(sum(len(t) for t in long_docs) / 3.5),
               "special_tokens_checked": sorted(sp for sp in specials if sp and sp in bundle),
               "holdout_share": args.holdout_share, "heldout": heldout}
    (adir / f"render-{args.profile}.json").write_text(json.dumps(summary, indent=1), encoding="utf-8")
    if tools_dropped:
        print(f"render: WARNING {tools_dropped} answers had tool calls that the chat template did "
              "not render; check the template's tool-call support", file=sys.stderr)
    if json_dropped:
        print(f"render: WARNING {json_dropped} answers had a response_format instruction that "
              "the chat template did not render; check its leading system message support",
              file=sys.stderr)
    print(f"render: [{args.profile}] {len(answers)} conversations ({summary['with_tools']} with tools, "
          f"{summary['with_response_format']} with response_format), "
          f"{len(sessions)} agent sessions, {len(long_docs)} long documents "
          f"+ {len(passages)} passages, {n_tokens:,} tokens, mode {mode} -> {path}", flush=True)
    if agent["target_share"] is not None:
        print(f"render: agent sessions {agent['share']:.1%} of the bundle (target {agent['target_share']:.1%}; "
              f"{agent['copies']} copies of {agent['sessions']} sessions)", flush=True)
        if agent["share"] < agent["target_share"] - 0.02:
            print(f"render: WARNING agent share short of its target: more agent tasks or AGENT_SAMPLES, "
                  f"or a lower agent weight in the mix (each session is used at most {MAX_AGENT_COPIES} times)",
                  file=sys.stderr, flush=True)
    if heldout:
        print("render: held out (not calibrated on): " + ", ".join(
            f"{g} {h['items']} ({h['tokens']:,} tokens)" for g, h in heldout.items()) + f" -> {hdir}", flush=True)
    return 0


# ---------------------------------------------------------------------------
# I/O and report
# ---------------------------------------------------------------------------


def read_jsonl(path: Path) -> list[dict]:
    if not path.exists():
        return []
    return [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines() if x.strip()]


def write_jsonl(path: Path, rows: list[dict]) -> None:
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8")
    os.replace(tmp, path)


def write_report(out: Path, table, problems, derive_results) -> None:
    path = out / "report-step1.md"
    old = path.read_text(encoding="utf-8") if path.exists() else ""
    sections = dict(re.findall(r"(?ms)^## (\w+)\n(.*?)(?=^## |\Z)", old))
    if table is not None:
        lines = ["| file | blocks | rule | derive | passage | unaccounted | share |",
                 "|---|---:|---:|---:|---:|---:|---:|"]
        for stem, n, c, s in table:
            lines.append(f"| {stem} | {n} | {c['rule']} | {c['derive']} | {c['passage']} | "
                         f"{c['unaccounted']} | {s:g} |")
        if problems:
            lines += ["", "Unaccounted:", *[f"- {p}" for p in problems]]
        sections["extract"] = "\n".join(lines) + "\n\n"
    if derive_results is not None:
        by_file: dict[str, list[int]] = {}
        for r in derive_results:
            acc = by_file.setdefault(r["row"]["file"], [0, 0])
            acc[0 if r["status"] == "accepted" else 1] += 1
        lines = ["| file | accepted | rejected |", "|---|---:|---:|"]
        lines += [f"| {k} | {a} | {b} |" for k, (a, b) in sorted(by_file.items())]
        sections["derive"] = "\n".join(lines) + "\n\n"
    body = "# Prep step 1 report\n\n" + "".join(f"## {k}\n{v}" for k, v in sections.items())
    path.write_text(body, encoding="utf-8")


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("stage", choices=["check", "extract", "derive", "seed", "legal", "agent", "generate", "render",
                                      "all"])
    ap.add_argument("--run", default="default", help="run name (output folder)")
    ap.add_argument("--out", help="output folder (default ~/oqup/prep/<run>)")
    ap.add_argument("--only", help="comma-separated file stems to process")
    ap.add_argument("--model", help="served model name (derive)")
    ap.add_argument("--model-profile", help="models/<id>.json profile id or path (default: matched by --model)")
    ap.add_argument("--server", default=os.environ.get("OMLX_SERVER", "http://127.0.0.1:8000"))
    ap.add_argument("--api-key", default=os.environ.get("OMLX_API_KEY"))
    ap.add_argument("--concurrency", type=int, default=4)
    ap.add_argument("--temperature", type=float, default=0.3)
    ap.add_argument("--max-attempts", type=int, default=3)
    ap.add_argument("--timeout", type=float, default=300)
    ap.add_argument("--limit", type=int, help="derive at most N blocks (pilot)")
    ap.add_argument("--dry-run", action="store_true", help="derive: print the first request, send nothing")
    g = ap.add_argument_group("generate / render")
    g.add_argument("--budget-tokens", type=int, default=1_000_000,
                   help="stop generating once this many tokens were produced (thinking included)")
    g.add_argument("--effort-mix", default="max=70,medium=15,low=15")
    g.add_argument("--samples-per-prompt", type=float, default=1.5,
                   help="average answers per prompt, scaled by the file's manifest share")
    g.add_argument("--max-samples", type=int, default=3)
    g.add_argument("--max-tokens", type=int, default=16384, help="per answer")
    g.add_argument("--seed", type=int, default=0)
    g.add_argument("--pilot", type=int, default=20, help="answers before the time estimate")
    g.add_argument("--log-every", type=int, default=25)
    g.add_argument("--profile", choices=sorted(PROFILES), default="profile",
                   help="generate/render: 'profile' = all groups, 'generic' = no corpus/legal")
    g.add_argument("--mix", default=DEFAULT_MIX,
                   help="token shares: corpus, legal and the seed groups split the generation "
                        "budget; agent is the share of agent sessions in the rendered bundle "
                        "(restricted to the profile's groups)")
    g.add_argument("--prompts-per-seed", type=int, default=8, help="seed: prompts written per seed")
    g.add_argument("--cache-root", help="share request caches across runs (default: the run folder)")
    lg = ap.add_argument_group("legal")
    lg.add_argument("--legal-decisions-file", default="~/oqup/legal/decisions.jsonl",
                    help="local export of real decisions (scripts/export_decisions.py); never in the repo")
    lg.add_argument("--legal-decisions", type=int, default=120,
                    help="succession decisions turned into analysis requests (a fixed, seeded pick)")
    lg.add_argument("--legal-other-file", default="~/oqup/legal/decisions-other.jsonl",
                    help="local real decisions in other areas (scripts/fetch_decisions.py); never in the repo")
    lg.add_argument("--legal-other", type=int, default=120, help="of those, how many to analyse")
    lg.add_argument("--legal-synth-variants", type=int, default=2,
                    help="fictional decisions written per case of legal/cases.txt (needs --model)")
    lg.add_argument("--legal-max-chars", type=int, default=60000,
                    help="leave out longer decisions (their answer would not fit the window)")
    lg.add_argument("--legal-max-tokens", type=int, default=32768,
                    help="max tokens of a decision's answer (maximum effort, as the app asks)")
    ag = ap.add_argument_group("agent")
    ag.add_argument("--agent-tasks", help="task folder (default agent_tasks/tasks)")
    ag.add_argument("--agent-samples", type=int, default=2, help="sessions per task")
    ag.add_argument("--agent-max-steps", type=int, default=30)
    ag.add_argument("--agent-turn-tokens", type=int, default=8192, help="max tokens per model turn")
    ag.add_argument("--agent-concurrency", type=int, default=2)
    ag.add_argument("--check-cache", action="store_true",
                    help="agent: exit 0 when every session is already cached (sends nothing)")
    ag.add_argument("--sandbox", choices=["docker", "local"], default="docker",
                    help="local runs commands on the host: tests only")
    g.add_argument("--no-agent", action="store_true", help="render: leave agent sessions out")
    g.add_argument("--long-len", type=int, default=32768, help="render: target length of long documents")
    g.add_argument("--long-bundle", help="render: long documents output (JSONL with a text field)")
    g.add_argument("--holdout-share", type=float, default=0.05,
                   help="render: share of prompts and agent tasks kept out of the calibration as the held-out eval")
    g.add_argument("--heldout-dir", help="render: where the heldout-<group>.txt files go")
    g.add_argument("--source", help="render: source model dir (tokenizer + chat template)")
    g.add_argument("--bundle", help="render: output path (default <out>/answers/<model>/bundle.txt)")
    args = ap.parse_args(argv)

    out = Path(args.out).expanduser() if args.out else Path.home() / "oqup" / "prep" / args.run
    only = {x.strip() for x in args.only.split(",")} if args.only else None

    rc = 0
    if args.stage == "check":
        return do_check(args)
    if args.stage in ("extract", "all"):
        rc = do_extract(out, only)
        if rc:
            return rc
    if args.stage in ("derive", "all"):
        if not args.model:
            ap.error("derive needs --model (the served model name)")
        rc = do_derive(out, args, only)
    if args.stage == "seed":
        if not args.model:
            ap.error("seed needs --model (the served model name)")
        rc = do_seed(out, args)
    if args.stage == "legal":
        rc = do_legal(out, args)
    if args.stage == "agent":
        if not args.model:
            ap.error("agent needs --model (the served model name)")
        if args.timeout == 300:
            args.timeout = 3600
        rc = do_agent(out, args)
    if args.stage == "generate":
        if not args.model:
            ap.error("generate needs --model (the served model name)")
        if args.timeout == 300:
            args.timeout = 3600           # long thinking answers
        rc = do_generate(out, args)
    if args.stage == "render":
        if not args.model:
            ap.error("render needs --model (whose answers to render)")
        rc = do_render(out, args)
    return rc


if __name__ == "__main__":
    sys.exit(main())
