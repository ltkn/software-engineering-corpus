#!/usr/bin/env bash
# omlx_oqh.sh — build an oQh v2 quant with this corpus's own calibration data.
#
#   scripts/omlx_oqh.sh <level> <version>  [--dry-run]
#
#   OQH_CALIB_JSON=~/oqup/runs/v2/prep/answers/<model>/oqh-calib-profile.json \
#   scripts/omlx_oqh.sh 5 v3
#
# It uses the current-main oMLX checkout (oQh v2 trellis), never the old
# feat/oqt branch. The runner monkeypatches oMLX's oQh refine loader with the
# token windows from scripts/oqh_calibration.py; no stock/German/Spanish blend.
#
# Options (environment):
#   OQH_CALIB_JSON       short-window artifact (required)
#   OQH_SENS_CALIB_JSON  optional sensitivity artifact (bit plan custom)
#   OQH_MODEL=<id>       model profile (default: the only one)
#   OQH_VARIANT=<suffix>  fine-tune variant
#   SRC=<dir>             source BF16 checkpoint
#   SOURCE_REPO=<org/name> alternate HF source repo
#   OMLX_OQH_REPO         current-main oMLX checkout (default ~/dev/omlx-main)
#   VENV_PY               venv python (default $OMLX_OQH_REPO/.venv/bin/python)
#   OQUP, MODELS_OUT       work and output roots
#   OQH_PRESERVE_MTP=1     keep the MTP draft head
#   OQH_PRESERVE_NGRAM_TABLE=0  keep the source n-gram table
#   OQH_OVERWRITE=1        replace an existing output
#   OQH_SEARCH_HELPERS     comma-separated CUDA helper node ids
#   --dry-run              print the plan, do not load the model
set -euo pipefail

CORPUS_REPO="$(cd "$(dirname "$0")/.." && pwd)"
LEVEL="${1:-}"; VERSION="${2:-}"
[ -n "$LEVEL" ] && [ -n "$VERSION" ] || { sed -n '2,26p' "$0" | sed 's/^# \{0,1\}//'; exit 2; }
case "$LEVEL" in 2|3|4|5|6) ;; *) echo "level must be one of 2 3 4 5 6 for oQh v2 (got '$LEVEL')" >&2; exit 2 ;; esac
case "$VERSION" in */*|.*|"") echo "version must be a plain name like v1" >&2; exit 2 ;; esac
DRY_RUN=0; [ "${3:-}" = "--dry-run" ] && DRY_RUN=1

OMLX_OQH_REPO="${OMLX_OQH_REPO:-$HOME/dev/omlx-main}"
if [ -z "${VENV_PY:-}" ]; then
    if [ -x "$OMLX_OQH_REPO/.venv/bin/python" ]; then VENV_PY="$OMLX_OQH_REPO/.venv/bin/python"
    elif [ -x "$OMLX_OQH_REPO/.venv-3.12/bin/python" ]; then VENV_PY="$OMLX_OQH_REPO/.venv-3.12/bin/python"
    else VENV_PY="$OMLX_OQH_REPO/.venv/bin/python"; fi
fi
OQUP="${OQUP:-$HOME/oqup}"
MODELS_OUT="${MODELS_OUT:-$HOME/models-out}"
HUB="${HF_HUB_CACHE:-$HOME/.cache/huggingface/hub}"
MP="$CORPUS_REPO/scripts/model_profile.py"
CALIB="${OQH_CALIB_JSON:-}"; CALIB="${CALIB/#\~/$HOME}"
SENS="${OQH_SENS_CALIB_JSON:-}"; SENS="${SENS/#\~/$HOME}"
mkdir -p "$OQUP" "$MODELS_OUT"

say() { printf '\n== %s ==\n' "$*"; }
die() { echo "ERROR: $*" >&2; exit 1; }

[ -n "$CALIB" ] || die "OQH_CALIB_JSON is required; run scripts/oqh_calibration.py and pass its output"
[ -s "$CALIB" ] || die "OQH_CALIB_JSON is missing or empty: $CALIB"
[ -z "$SENS" ] || [ -s "$SENS" ] || die "OQH_SENS_CALIB_JSON is missing or empty: $SENS"

if [ "$DRY_RUN" = 0 ]; then
    [ -x "$VENV_PY" ] || die "current-main oMLX venv python not found: $VENV_PY (set OMLX_OQH_REPO or VENV_PY)"
    "$VENV_PY" -c "import omlx.oqh.trellis, omlx.oq" 2>/dev/null \
        || die "this oMLX checkout has no oQh v2 trellis; use current main and build the native kernels (make install)"
fi

INFO="$(python3 "$MP" info ${OQH_MODEL:+--model "$OQH_MODEL"} ${OQH_VARIANT:+--variant "$OQH_VARIANT"})" || die "no model profile"
eval "$INFO"
if [ "$DRY_RUN" = 0 ] && [ -z "${SRC:-}" ]; then
    SRC="$(python3 "$MP" source --model "$MODEL_PROFILE" ${OQH_VARIANT:+--variant "$OQH_VARIANT"} \
        ${SOURCE_REPO:+--repo "$SOURCE_REPO"} --hub "$HUB" --search "$MODELS_OUT")" \
        || die "no BF16 source found (see above)"
fi
SRC="${SRC:-/path/to/bf16-source}"
if [ "$DRY_RUN" = 0 ]; then
    python3 "$MP" check-source --model "$MODEL_PROFILE" "$SRC" \
        || die "SRC=$SRC is not a complete BF16 $MODEL_NAME ($MODEL_ARCH) checkpoint"
fi

case "$SRC" in
    *models--*) _t="${SRC%%/snapshots/*}"; _t="${_t##*models--}"; MODEL_TAG="${_t#*--}" ;;
    *) MODEL_TAG="$(basename "$SRC")" ;;
esac
OUT="$MODELS_OUT/$MODEL_TAG-oQ${LEVEL}h-$VERSION"
LOG="$OQUP/oqh-$MODEL_TAG-oQ${LEVEL}-$VERSION.log"
IMATRIX="$OQUP/oqh-imatrix-$MODEL_TAG-oQ${LEVEL}-$VERSION.npz"
[ -n "${OQH_IMATRIX_CACHE:-}" ] && IMATRIX="$OQH_IMATRIX_CACHE"

if [ -e "$OUT" ] && [ "$DRY_RUN" = 0 ]; then
    if [ "${OQH_OVERWRITE:-0}" = 1 ]; then
        rm -rf "$OUT"
    elif [ ! -f "$OUT/config.json" ] && ls "$OUT"/model-*-of-PLACEHOLDER.safetensors >/dev/null 2>&1; then
        echo "resuming unfinished oQh build: $OUT"
    else
        die "$OUT exists. Pass OQH_OVERWRITE=1 to replace it"
    fi
fi

cat <<EOF
source      : $SRC
level       : oQ${LEVEL}h (oQh v2 trellis)
output      : $OUT
calibration : $CALIB
sensitivity : ${SENS:-stock (bit plan)}
imatrix     : $IMATRIX
log         : $LOG
omlx        : $OMLX_OQH_REPO ($(git -C "$OMLX_OQH_REPO" rev-parse --short HEAD 2>/dev/null || echo unknown))
EOF

if [ "$DRY_RUN" = 1 ]; then
    say "dry run: nothing launched"
    echo "runner: $CORPUS_REPO/scripts/oqh_runner.py"
    exit 0
fi

say "building oQ${LEVEL}h (streamed trellis search; this can take hours)"
start=$(date +%s)
export OQH_SRC="$SRC" OQH_OUT="$OUT" OQH_LEVEL="$LEVEL"
export OQH_CALIB_JSON="$CALIB" OQH_SENS_CALIB_JSON="$SENS"
export OQH_IMATRIX_CACHE="$IMATRIX"
export OQH_PRESERVE_MTP="${OQH_PRESERVE_MTP:-1}"
export OQH_PRESERVE_NGRAM_TABLE="${OQH_PRESERVE_NGRAM_TABLE:-0}"
export OQH_IMATRIX_SAMPLES="${OQH_IMATRIX_SAMPLES:-128}"
export OQH_IMATRIX_SEQLEN="${OQH_IMATRIX_SEQLEN:-512}"
export OQH_SEARCH_HELPERS="${OQH_SEARCH_HELPERS:-}"
export OQH_DTYPE="${OQH_DTYPE:-bfloat16}"
if ! "$VENV_PY" "$CORPUS_REPO/scripts/oqh_runner.py" > "$LOG" 2>&1; then
    tail -n 40 "$LOG" >&2
    die "oQh build failed (log: $LOG)"
fi
echo "built in $(( ($(date +%s) - start) / 60 )) min"

say "checking the output"
"$VENV_PY" - "$OUT" "$LEVEL" <<'PY'
import json, sys
from pathlib import Path
out, level = Path(sys.argv[1]), int(sys.argv[2])
cfg = json.loads((out / "config.json").read_text())
q = cfg.get("quantization") or cfg.get("quantization_config") or {}
assert q.get("bits") == level, f"config quantization bits {q.get('bits')} != {level}"
qh = cfg.get("omlx_oqh") or {}
assert int(qh.get("version", 0)) == 2, f"config omlx_oqh version {qh.get('version')} != 2"
assert qh.get("tensors"), "config lists no oQh tensors"
assert list(out.glob("*.safetensors")), "no weight shards written"
print(f"oQh v2 tensors: {len(qh['tensors'])}")
print(f"shards        : {len(list(out.glob('*.safetensors')))}")
PY

crepo="$(git -C "$CORPUS_REPO" rev-parse HEAD 2>/dev/null || true)"
ocommit="$(git -C "$OMLX_OQH_REPO" rev-parse HEAD 2>/dev/null || true)"
obranch="$(git -C "$OMLX_OQH_REPO" rev-parse --abbrev-ref HEAD 2>/dev/null || true)"
cat > "$OUT/build.json" <<EOF
{
  "method": "oQh v2",
  "src": "$SRC",
  "oq_level": $LEVEL,
  "calibration": "$CALIB",
  "calibration_sha256": "$(shasum -a 256 "$CALIB" | awk '{print $1}')",
  "sensitivity": "${SENS:-}",
  "sensitivity_sha256": "$( [ -n "$SENS" ] && shasum -a 256 "$SENS" | awk '{print $1}' || true )",
  "corpus_repo_commit": "$crepo",
  "omlx_branch": "$obranch",
  "omlx_commit": "$ocommit",
  "created": "$(date +"%Y-%m-%dT%H:%M:%S%z")"
}
EOF

say "done: $OUT"
echo "serve it: ln -s \"$OUT\" ~/.omlx/models/"
