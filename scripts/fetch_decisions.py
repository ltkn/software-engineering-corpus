#!/usr/bin/env python3
"""fetch_decisions.py — real French decisions outside successions, from the LibreJustice API.

The legal slice analyses real decisions with legal/prompts/contentieux-v1 (criminal law, labour,
leases, consumer, liability, family). This script fetches a few per area listed in
legal/searches.txt into a local file (default ~/oqup/legal/decisions-other.jsonl, mode 600)
that never reaches git. Each decision is anonymised before it is written (scripts/legal_anon.py:
lawyers, judges, clerks, notaries and experts get invented names; a decision where a name may
survive is left out). The legal stage reads the file beside the succession export.

  LJ_API_KEY=ljk_... python3 scripts/fetch_decisions.py [--per-search 8]

A free key is made at https://librejustice.fr/profile. Calls count against the same quota as the
key owner's own use of the site, so the script is polite: one request at a time, --interval
seconds apart, at most --max-requests per run, and it stops at the first 429. A rerun skips the
decisions it already has. Decisions come from LibreJustice (librejustice.fr), which publishes
the courts' open data; their source is kept on every row.
Standard library only.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from legal_anon import anonymise_rows, read_texts, write_rows

REPO = Path(__file__).resolve().parent.parent
BASE = "https://librejustice.fr"
ID_RE = re.compile(r"^[A-Za-z0-9_-]{4,64}$")


class Stop(Exception):
    pass


def load_searches(path: Path) -> list[dict]:
    """legal/searches.txt: 'id | legal_domain(s, comma) | court types | query' per line."""
    out = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        sid, domains, courts, query = (x.strip() for x in line.split("|", 3))
        out.append({"id": sid, "domains": [d for d in domains.split(",") if d],
                    "courts": [c for c in courts.split(",") if c], "query": query})
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--searches", default=str(REPO / "legal" / "searches.txt"))
    ap.add_argument("--out", default="~/oqup/legal/decisions-other.jsonl")
    ap.add_argument("--per-search", type=int, default=8)
    ap.add_argument("--interval", type=float, default=3.0, help="seconds between requests")
    ap.add_argument("--max-requests", type=int, default=150)
    ap.add_argument("--min-chars", type=int, default=3000)
    ap.add_argument("--max-chars", type=int, default=60000)
    args = ap.parse_args(argv)
    key = os.environ.get("LJ_API_KEY", "").strip()
    if not key:
        print("set LJ_API_KEY (a free key from https://librejustice.fr/profile)", file=sys.stderr)
        return 2

    out = Path(args.out).expanduser()
    out.parent.mkdir(parents=True, exist_ok=True)
    reference = read_texts(["~/oqup/legal/decisions.jsonl"])
    left_out = 0
    have = {}
    if out.exists():
        for line in out.read_text(encoding="utf-8").splitlines():
            if line.strip():
                r = json.loads(line)
                have[r["id"]] = r
    state = {"requests": 0, "last": 0.0}

    def get(path: str, params: list[tuple[str, str]] | None = None) -> dict:
        if state["requests"] >= args.max_requests:
            raise Stop(f"request cap reached ({args.max_requests})")
        wait = state["last"] + args.interval - time.time()
        if wait > 0:
            time.sleep(wait)
        url = BASE + path + ("?" + urllib.parse.urlencode(params) if params else "")
        req = urllib.request.Request(url, headers={"Authorization": f"Bearer {key}",
                                                   "User-Agent": "software-engineering-corpus",
                                                   "Accept": "application/json"})
        state["requests"] += 1
        state["last"] = time.time()
        try:
            with urllib.request.urlopen(req, timeout=60) as resp:
                return json.loads(resp.read(8_000_000))
        except urllib.error.HTTPError as e:
            if e.code == 429:
                raise Stop(f"429 from the API (Retry-After {e.headers.get('Retry-After')}); rerun later")
            if e.code in (401, 403):
                raise Stop(f"{e.code}: the key was refused")
            raise

    added = 0
    try:
        for s in load_searches(Path(args.searches)):
            already = sum(1 for r in have.values() if r.get("search") == s["id"] and r.get("text"))
            if already >= args.per_search:
                continue
            params = [("query", s["query"]), ("limit", "30"), ("sort", "relevance"), ("ai_rerank", "false"),
                      ("date_from", "2021-01-01")]
            params += [("legal_domain", d) for d in s["domains"]]
            params += [("jurisdiction_type", c) for c in s["courts"]]
            try:
                page = get("/api/search", params)
            except urllib.error.HTTPError as e:
                print(f"  {s['id']}: search failed ({e.code})", file=sys.stderr)
                continue
            got = already
            for hit in page.get("hits") or []:
                if got >= args.per_search:
                    break
                m = re.search(r"/decision/([^/?#]+)$", hit.get("url") or "")
                if not m or not ID_RE.match(m.group(1)) or m.group(1) in have:
                    continue
                if not args.min_chars <= int(hit.get("chars") or 0) <= args.max_chars:
                    continue
                try:
                    doc = get(f"/api/decision/{m.group(1)}")
                except urllib.error.HTTPError as e:
                    print(f"  {m.group(1)}: {e.code}", file=sys.stderr)
                    continue
                text = doc.get("text") or ""
                if not args.min_chars <= len(text) <= args.max_chars:
                    continue
                row = {"id": m.group(1), "date": doc.get("date"), "court": doc.get("jurisdiction_type"),
                       "title": doc.get("title"), "solution": doc.get("solution"), "text": text,
                       "search": s["id"], "source": BASE + f"/decision/{m.group(1)}", "answers": []}
                kept, dropped = anonymise_rows([row], reference)
                if dropped:
                    left_out += 1
                    have[row["id"]] = {"id": row["id"], "search": s["id"], "skipped": "a name may survive"}
                    continue
                have[row["id"]] = kept[0]
                got += 1
                added += 1
            print(f"  {s['id']}: {got} decisions", flush=True)
    except Stop as e:
        print(f"fetch: stopped: {e}", file=sys.stderr)
    write_rows(out, list(have.values()))
    print(f"fetch: {added} new anonymised decisions, {left_out} left out (a name may survive), "
          f"{sum(1 for r in have.values() if r.get('text'))} in all, {state['requests']} requests -> {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
