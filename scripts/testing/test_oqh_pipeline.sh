#!/usr/bin/env bash
# test_oqh_pipeline.sh — fast checks for the oQh-only pipeline (no model load).
#   scripts/testing/test_oqh_pipeline.sh
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
REPO="$(cd "$HERE/../.." && pwd)"
cd "$REPO"
echo "== syntax =="
bash -n "$REPO/scripts/oqh_pipeline.sh"
bash -n "$REPO/scripts/omlx_oqh.sh"
python3 -m py_compile "$REPO"/scripts/*.py "$REPO"/scripts/testing/*.py
echo "ok   syntax"
echo "== calibration exporter =="
python3 "$HERE/test_oqh_calibration.py"
echo "== seeds and structured outputs =="
python3 "$HERE/test_prep_seeds.py"
echo "== model profiles and results =="
python3 "$HERE/test_model_profile.py"
echo "== legal anonymiser =="
python3 "$HERE/test_legal_anon.py"
echo "== agent tasks (syntax) =="
python3 - <<'PY'
import json
from pathlib import Path
for p in sorted(Path("agent_tasks/tasks").glob("*/task.json")):
    d = json.loads(p.read_text())
    assert d.get("id") == p.parent.name, (p, d.get("id"))
    assert d.get("image", "").startswith("oqh-agent-"), (p, d.get("image"))
    assert d.get("check") and d.get("prompt"), p
print(f"ok   {len(list(Path('agent_tasks/tasks').glob('*/task.json')))} agent task specs valid")
PY
echo "all fast oQh pipeline checks passed"
