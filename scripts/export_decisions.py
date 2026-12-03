#!/usr/bin/env python3
"""export_decisions.py — copy real French court decisions to a local file for the legal slice.

The legal slice (prep stage `legal`, OQT.md) asks the model to analyse real decisions with the
succession prompt in legal/prompts/, exactly as the analysis app that the quant serves does.
The decisions are court texts with the names of lawyers, judges and clerks in them: they are
anonymised before they are written (scripts/legal_anon.py: invented names, the same within a
decision; a decision where a name may survive is left out), and the file stays on this machine,
outside the repository (default ~/oqup/legal/decisions.jsonl, mode 600).

Reads a Postgres database that holds the analysis app's tables (schema with `decisions` and
`analyses`), over ssh, read-only:

  python3 scripts/export_decisions.py --ssh <host> --db <database> --schema <schema>
  python3 scripts/export_decisions.py --psql "psql -d mydb" --schema <schema>   # a local database

One JSON object per line: id, date, court (jurisdiction_type), title, solution, text, and the
app's own answers to it (prompt code, state, raw answer), kept for evaluation, never calibrated on.
Standard library only.
"""

from __future__ import annotations

import argparse
from legal_anon import anonymise_rows, write_rows
import json
import os
import shlex
import subprocess
import sys
from pathlib import Path

QUERY = """
SELECT json_build_object(
  'id', d.lj_id,
  'date', d.decision_date,
  'court', d.document->>'jurisdiction_type',
  'title', d.title,
  'solution', d.document->>'solution',
  'text', d.document->>'text',
  'answers', COALESCE((SELECT json_agg(json_build_object('prompt', a.prompt_code, 'state', a.state,
                                                         'answer', a.raw_answer) ORDER BY a.prompt_code)
                       FROM {schema}.analyses a WHERE a.lj_id = d.lj_id AND a.raw_answer IS NOT NULL), '[]'::json))
FROM {schema}.decisions d
WHERE d.document IS NOT NULL AND length(d.document->>'text') > 500
ORDER BY d.lj_id
"""


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    src = ap.add_mutually_exclusive_group(required=True)
    src.add_argument("--ssh", help="ssh host that runs the database (psql as the postgres user, read-only)")
    src.add_argument("--psql", help="local psql command, e.g. \"psql -d justice\"")
    ap.add_argument("--db", help="database name (with --ssh)")
    ap.add_argument("--schema", required=True, help="schema holding the decisions and analyses tables")
    ap.add_argument("--out", default="~/oqup/legal/decisions.jsonl")
    args = ap.parse_args(argv)
    if not args.schema.replace("_", "").isalnum():
        ap.error("--schema: letters, digits and _ only")
    sql = QUERY.format(schema=args.schema)
    psql_args = ["-X", "-At", "-v", "ON_ERROR_STOP=1", "-c",
                 "SET default_transaction_read_only = on; " + " ".join(sql.split())]
    if args.ssh:
        if not args.db:
            ap.error("--ssh needs --db")
        remote = "sudo -u postgres psql -d " + shlex.quote(args.db) + " " + " ".join(map(shlex.quote, psql_args))
        cmd = ["ssh", "-o", "BatchMode=yes", args.ssh, remote]
    else:
        cmd = shlex.split(args.psql) + psql_args
    out = Path(args.out).expanduser()
    out.parent.mkdir(parents=True, exist_ok=True)
    os.chmod(out.parent, 0o700)
    rows = []
    with subprocess.Popen(cmd, stdout=subprocess.PIPE, text=True, encoding="utf-8") as proc:
        for line in proc.stdout:
            line = line.strip()
            if line.startswith("{"):          # not the SET's own output line
                rows.append(json.loads(line))
    if proc.returncode:
        print(f"export: psql failed (exit {proc.returncode})", file=sys.stderr)
        return 1
    kept, dropped = anonymise_rows(rows)
    write_rows(out, kept)
    print(f"export: {len(kept)} decisions anonymised -> {out} ({len(dropped)} left out: a name may have survived)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
