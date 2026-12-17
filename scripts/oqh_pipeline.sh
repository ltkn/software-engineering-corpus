#!/usr/bin/env bash
# oqh_pipeline.sh — corpus -> your local model's answers -> oQh quant, in one command.
#
#   scripts/oqh_pipeline.sh <level> <name>     run it (rerun the same command to resume)
#   scripts/oqh_pipeline.sh status <name>      where a run is
#   scripts/oqh_pipeline.sh results            every run's scores side by side
#   scripts/oqh_pipeline.sh compare v1 v2       two runs metric by metric, with a verdict
#   scripts/oqh_pipeline.sh bench              how fast the generator writes, per MTP setting
#
#   scripts/oqh_pipeline.sh 4 v1               -> ~/models-out/<Model>-oQ4h-v1
#
# Stages (each one is skipped when it already finished with the same inputs):
#   preflight  checks: oMLX branch, source model, the model that writes answers, disk, RAM
#   extract    corpus blocks -> prompts                       (offline, seconds)
#   derive     model writes the questions for knowledge cards (oMLX server)
#   seed       model writes prompts from seeds/*.txt (generic, broad, legal, tools, chat,
#              reasoning, general) (oMLX server)
#   legal      French court decisions -> analysis requests: real ones from local exports
#              (scripts/export_decisions.py, scripts/fetch_decisions.py), fictional ones
#              the model writes from legal/cases.txt (oMLX server)
#   agent      model works as a coding agent on agent_tasks/ in Docker sandboxes (oMLX server)
#   generate   model answers the prompts, thinking on         (oMLX server, hours)
#   render     answers and agent sessions -> sidecar + chat-template bundle
#   oqh        materialize 240 x 512 token windows, 64 x 256 sensitivity, optional long arm
#   build      oQh v2 trellis quant from those windows          (streamed, hours)
#   score      heldout perplexity
#   agent-eval the quant works the agent tasks; solve rate vs the generator's
#              (only with OQH_AGENT_EVAL=1; needs Docker again)
#
# Idempotent: a stage reruns only when its inputs changed (corpus, settings,
# models), and then everything after it reruns too. Resumable: an interrupted
# run continues where it stopped (answers are cached per request, the oQh
# sweep per layer).
#
# Options (environment variables, put them in front of the command):
#   OQH_MODEL=<id>         model profile in models/<id>.json (default: the only one;
#                          scripts/model_profile.py list shows them)
#   OQH_VARIANT=<suffix>   a fine-tune named <name>-<suffix>, e.g. uncensored ->
#                          Qwen3.8-Flash-Next-uncensored: its BF16 source is the
#                          folder of that name in ~/models-out (or an HF repo
#                          <org>/<that name>), its answers come from a quant named
#                          <that name>-oQ<level>...
#   GENERATOR=<quant dir>  model that writes the answers (default: the one quant
#                          of the model in ~/.omlx/models, else the newest oQ5,
#                          oQ6, oQ4 or oQ8 quant named <name>[-<variant>]-oQ... in
#                          ~/models-out, in that order)
#   SRC=<dir>              BF16 source checkpoint (default: the newest complete,
#                          unquantized snapshot of the profile's official repo in
#                          the HF cache; fine-tunes are never picked by accident)
#   SOURCE_REPO=<org/name> quantize a fine-tune from this HF repo instead, e.g.
#                          orcarouter/Qwen3.8-Flash-Next-Uncensored (then GENERATOR
#                          must be a quant of that fine-tune)
#   OQH_MTP=off|auto|<1-8> how oMLX drafts tokens with the model's MTP head while
#                          generating (speed only, same answers; not saved; default:
#                          the model's own oMLX setting). Measure with: bench
#   OQH_KEEP_BUILD=1       keep the existing quant if it was built from this exact
#                          calibration (after an update of these scripts; not saved)
#   OQH_AGENT_EVAL=1       after the score, run the agent tasks with the quant
#                          (Docker needed; not saved with the run, add it to a
#                          finished run's command to evaluate it)
#   BUDGET_TOKENS=1000000  how much text to generate (thinking included)
#   EFFORT_MIX=max=70,medium=15,low=15
#   CONCURRENCY=1          parallel requests to the server (1: one request at a
#                          time, least memory; try 2 if the Mac has headroom)
#   AGENT_CONCURRENCY      parallel agent sessions (default: CONCURRENCY)
#   OQH_PROFILE=profile    'profile' = all groups; 'generic' = no corpus/legal prompts (the
#                          comparison arm). Answers are cached in ~/oqup/prep-cache, so a
#                          second run with the other profile only generates what is missing.
#   OQH_MIX=corpus=38,agent=21,legal=13,generic=11,broad=3,tools=4,chat=4,reasoning=4,general=2
#                          token shares: corpus, legal and the seed groups split the budget;
#                          agent is the share of agent sessions in the calibration bundle
#   OQH_LEGAL_DIR=~/oqup/legal  local decision exports for the legal group (never in git)
#   PROMPTS_PER_SEED=8     prompts the model writes per seed
#   OQH_AGENT=1            agent sessions (needs Docker; skipped for OQH_PROFILE=generic)
#   AGENT_SAMPLES=2        sessions per agent task
#   OQH_LONG_SHARE=0.25    share of calibration tokens in long windows (0 = off)
#   OQH_LONG_LEN=32768     long window length in tokens
#   OQH_HOLDOUT_SHARE=0.05 share of prompts and agent tasks kept out of the calibration
#                          as the heldout PPL eval
#   OQH_SAMPLES=240        oQh trellis windows
#   OQH_SEQLEN=512          oQh trellis window length
#   OQH_SENS=1              custom oQ sensitivity windows for the bit plan
#   OQH_SENS_SAMPLES=64     sensitivity windows (default 64)
#   OQH_SENS_SEQLEN=256      sensitivity window length (default 256)
#   OQH_LONG=1              write the long-window agent artifact
#   OQH_LONG_SAMPLES=30      long windows (default 30)
#   OQH_LONG_SEQLEN=4096      long window length (default 4096)
#   OQH_USE_LONG=1           build from the long-window artifact instead of short
#   OQH_PRESERVE_MTP=1       keep the MTP draft head
#   OQH_PRESERVE_NGRAM_TABLE=0 keep the source PLE n-gram table
#   PORT=8765              port for the pipeline's own oMLX server
#   plus any omlx_oqh.sh option (OQH_IMATRIX_SAMPLES, OQH_IMATRIX_SEQLEN, ...)
set -euo pipefail

CORPUS_REPO="$(cd "$(dirname "$0")/.." && pwd)"
OMLX_OQH_REPO="${OMLX_OQH_REPO:-$HOME/dev/omlx-main}"
if [ -z "${VENV_PY:-}" ]; then
    if [ -x "$OMLX_OQH_REPO/.venv/bin/python" ]; then VENV_PY="$OMLX_OQH_REPO/.venv/bin/python"
    else VENV_PY="$OMLX_OQH_REPO/.venv-3.12/bin/python"; fi
fi
OQUP="${OQUP:-$HOME/oqup}"
MODELS_OUT="${MODELS_OUT:-$HOME/models-out}"
HUB="${HF_HUB_CACHE:-$HOME/.cache/huggingface/hub}"
MP="$CORPUS_REPO/scripts/model_profile.py"

# A run's settings are saved on its first start (runs/<name>/settings.env) and
# reused on every resume, so "scripts/oqh_pipeline.sh 4 v1" alone continues the
# same run with the same generator and budget. A setting given again with a
# different value stops the run, unless OQH_CHANGE_SETTINGS=1 (the new value is
# saved, and the stages it affects rerun). Speed-only knobs (CONCURRENCY, PORT,
# the sandbox kind) are not saved and can change freely.
SETTINGS=(OQH_MODEL OQH_VARIANT GENERATOR SRC SOURCE_REPO BUDGET_TOKENS EFFORT_MIX MAX_TOKENS OQH_PROFILE OQH_MIX
          PROMPTS_PER_SEED OQH_AGENT AGENT_SAMPLES OQH_AGENT_TASKS OQH_LONG_SHARE OQH_LONG_LEN OQH_HOLDOUT_SHARE
          OQH_SAMPLES OQH_SEQLEN OQH_LONG OQH_LONG_SAMPLES OQH_LONG_SEQLEN
          OQH_SENS OQH_SENS_SAMPLES OQH_SENS_SEQLEN PRESERVE_MTP PRESERVE_NGRAM_TABLE
          OQH_IMATRIX_SAMPLES OQH_IMATRIX_SEQLEN)
setting_norm() { # <name> <value>: paths compare by their real location
    case "$1" in
        GENERATOR|SRC|OQH_AGENT_TASKS) [ -n "$2" ] && (cd "$2" 2>/dev/null && pwd -P) || printf '%s\n' "$2" ;;
        *) printf '%s\n' "$2" ;;
    esac
}
SETTINGS_FILE=""; SETTINGS_CHANGED=""
if [ "${1:-}" != status ] && [ "${1:-}" != bench ] && [ -n "${2:-}" ]; then
    SETTINGS_FILE="$OQUP/runs/$2/settings.env"
    if [ -f "$SETTINGS_FILE" ]; then
        while IFS='=' read -r k v; do
            case " ${SETTINGS[*]} " in *" $k "*) ;; *) continue ;; esac
            if [ -n "${!k:-}" ]; then
                [ "$(setting_norm "$k" "${!k}")" = "$(setting_norm "$k" "$v")" ] \
                    || SETTINGS_CHANGED="$SETTINGS_CHANGED"$'\n'"  $k: saved '$v', given '${!k}'"
            elif [ -n "$v" ]; then
                printf -v "$k" '%s' "$v"
                export "${k?}"
            fi
        done < "$SETTINGS_FILE"
    fi
fi
save_settings() {
    [ -n "$SETTINGS_FILE" ] || return 0
    local k tmp="$SETTINGS_FILE.tmp"
    for k in "${SETTINGS[@]}"; do
        case "$k" in   # the defaults the stages use, so a resume compares like with like
            MAX_TOKENS) printf '%s=%s\n' "$k" "${MAX_TOKENS:-16384}" ;;
            OQH_SAMPLES) printf '%s=%s\n' "$k" "${OQH_SAMPLES:-240}" ;;
            OQH_SEQLEN) printf '%s=%s\n' "$k" "${OQH_SEQLEN:-512}" ;;
            OQH_LONG) printf '%s=%s\n' "$k" "${OQH_LONG:-1}" ;;
            OQH_LONG_SAMPLES) printf '%s=%s\n' "$k" "${OQH_LONG_SAMPLES:-30}" ;;
            OQH_LONG_SEQLEN) printf '%s=%s\n' "$k" "${OQH_LONG_SEQLEN:-4096}" ;;
            OQH_SENS) printf '%s=%s\n' "$k" "${OQH_SENS:-1}" ;;
            OQH_SENS_SAMPLES) printf '%s=%s\n' "$k" "${OQH_SENS_SAMPLES:-64}" ;;
            OQH_SENS_SEQLEN) printf '%s=%s\n' "$k" "${OQH_SENS_SEQLEN:-256}" ;;
            PRESERVE_MTP) printf '%s=%s\n' "$k" "${PRESERVE_MTP:-1}" ;;
            PRESERVE_NGRAM_TABLE) printf '%s=%s\n' "$k" "${PRESERVE_NGRAM_TABLE:-0}" ;;
            OQH_IMATRIX_SAMPLES) printf '%s=%s\n' "$k" "${OQH_IMATRIX_SAMPLES:-128}" ;;
            OQH_IMATRIX_SEQLEN) printf '%s=%s\n' "$k" "${OQH_IMATRIX_SEQLEN:-512}" ;;
            *) printf '%s=%s\n' "$k" "${!k:-}" ;;
        esac
    done > "$tmp" && mv "$tmp" "$SETTINGS_FILE"
}
PORT="${PORT:-8765}"
BUDGET_TOKENS="${BUDGET_TOKENS:-1000000}"
EFFORT_MIX="${EFFORT_MIX:-max=70,medium=15,low=15}"
CONCURRENCY="${CONCURRENCY:-1}"
AGENT_CONCURRENCY="${AGENT_CONCURRENCY:-$CONCURRENCY}"
PREP="$CORPUS_REPO/scripts/prep_calibration.py"
STAGES=(preflight extract derive seed agent generate render oqh build score agent-eval)
OQH_AGENT="${OQH_AGENT:-1}"
AGENT_SAMPLES="${AGENT_SAMPLES:-2}"
OQH_LONG_SHARE="${OQH_LONG_SHARE:-0.25}"
OQH_LONG_LEN="${OQH_LONG_LEN:-32768}"
OQH_HOLDOUT_SHARE="${OQH_HOLDOUT_SHARE:-0.05}"
AGENT_TASKS="${OQH_AGENT_TASKS:-}"
AGENT_SANDBOX="${OQH_AGENT_SANDBOX:-docker}"
OQH_PROFILE="${OQH_PROFILE:-profile}"
OQH_MIX="${OQH_MIX:-corpus=38,agent=21,legal=13,generic=11,broad=3,tools=4,chat=4,reasoning=4,general=2}"
OQH_LEGAL_DIR="${OQH_LEGAL_DIR:-$OQUP/legal}"
PROMPTS_PER_SEED="${PROMPTS_PER_SEED:-8}"
OQH_SAMPLES="${OQH_SAMPLES:-240}"
OQH_SEQLEN="${OQH_SEQLEN:-512}"
OQH_LONG="${OQH_LONG:-1}"
OQH_USE_LONG="${OQH_USE_LONG:-0}"
OQH_LONG_SAMPLES="${OQH_LONG_SAMPLES:-30}"
OQH_LONG_SEQLEN="${OQH_LONG_SEQLEN:-4096}"
OQH_SENS="${OQH_SENS:-1}"
OQH_SENS_SAMPLES="${OQH_SENS_SAMPLES:-64}"
OQH_SENS_SEQLEN="${OQH_SENS_SEQLEN:-256}"
PRESERVE_MTP="${OQH_PRESERVE_MTP:-${PRESERVE_MTP:-1}}"
PRESERVE_NGRAM_TABLE="${OQH_PRESERVE_NGRAM_TABLE:-${PRESERVE_NGRAM_TABLE:-0}}"
OQH_PRESERVE_MTP="$PRESERVE_MTP"
OQH_PRESERVE_NGRAM_TABLE="$PRESERVE_NGRAM_TABLE"
OQH_IMATRIX_SAMPLES="${OQH_IMATRIX_SAMPLES:-128}"
OQH_IMATRIX_SEQLEN="${OQH_IMATRIX_SEQLEN:-512}"
case "$OQH_PROFILE" in profile|generic) ;; *) echo "OQH_PROFILE must be profile or generic" >&2; exit 2 ;; esac
# Seed prompts are needed only when the mix gives weight to a seed-feed group (generic,
# broad, legal, tools, chat, reasoning, general); the legal stage only when it gives
# weight to legal prompts.
mix_needs() { # <groups...>: 1 when the mix gives weight to one of them in this profile
    python3 -c '
import sys
w = {k.strip(): float(v) for k, _, v in (p.partition("=") for p in sys.argv[1].split(",")) if v}
seed_groups = ("generic", "broad", "tools", "chat", "reasoning", "general")
groups = seed_groups if sys.argv[2] == "generic" else ("corpus", "legal", *seed_groups)
print(1 if any(w.get(g, 0) > 0 for g in sys.argv[3:] if g in groups) else 0)
' "$OQH_MIX" "$OQH_PROFILE" "$@"
}
NEED_SEEDS="$(mix_needs generic broad legal tools chat reasoning general)"
NEED_LEGAL="$(mix_needs legal)"
export OMLX_OQH_REPO VENV_PY OQUP MODELS_OUT

usage() { sed -n '2,11p' "$0" | sed 's/^# \{0,1\}//'; exit 2; }
ts() { date '+%Y-%m-%d %H:%M:%S'; }
hash_of() { shasum -a 256 | awk '{print substr($1, 1, 16)}'; }

# ----------------------------------------------------------------- status
CACHE_ROOT="$OQUP/prep-cache"
if [ "${1:-}" = "results" ]; then
    exec python3 "$CORPUS_REPO/scripts/results.py" table --oqup "$OQUP"
fi
if [ "${1:-}" = "compare" ]; then
    [ -n "${2:-}" ] && [ -n "${3:-}" ] || { echo "usage: $0 compare <run> <other run>" >&2; exit 2; }
    exec python3 "$CORPUS_REPO/scripts/results.py" compare "$2" "$3" --oqup "$OQUP"
fi
if [ "${1:-}" = "status" ]; then
    NAME="${2:-}"; [ -n "$NAME" ] || usage
    RUN="$OQUP/runs/$NAME"
    [ -d "$RUN" ] || { echo "no run named '$NAME' under $OQUP/runs"; exit 1; }
    echo "run: $RUN"
    if [ -f "$RUN/pid" ] && kill -0 "$(cat "$RUN/pid")" 2>/dev/null; then
        echo "state: RUNNING (pid $(cat "$RUN/pid"))"
    else
        echo "state: not running"
    fi
    printf '\n%-10s %-8s %-20s %s\n' stage status finished duration
    for s in "${STAGES[@]}"; do
        line="$(awk -F'\t' -v s="$s" '$1 == s' "$RUN/state.tsv" 2>/dev/null | tail -1 || true)"
        if [ -n "$line" ]; then
            IFS=$'\t' read -r _ _ when secs <<< "$line"
            printf '%-10s %-8s %-20s %dm%02ds\n' "$s" done "$when" $((secs / 60)) $((secs % 60))
        elif [ -f "$RUN/current" ] && [ "$(cut -f1 "$RUN/current")" = "$s" ]; then
            started="$(cut -f2 "$RUN/current")"
            printf '%-10s %-8s %-20s %dm so far\n' "$s" running "-" $(( ($(date +%s) - started) / 60 ))
        else
            printf '%-10s %-8s\n' "$s" "-"
        fi
    done
    if [ -f "$RUN/current" ]; then
        cur="$(cut -f1 "$RUN/current")"
        echo; echo "last lines of $cur:"; tail -n 5 "$RUN/logs/$cur.log" 2>/dev/null || true
    fi
    if [ -f "$RUN/settings.env" ]; then
        echo; echo "settings (reused on resume):"
        grep -E '^(OQH_MODEL|OQH_VARIANT|GENERATOR|SRC|SOURCE_REPO|BUDGET_TOKENS|EFFORT_MIX|OQH_PROFILE|OQH_MIX)=.' "$RUN/settings.env" | sed 's/^/  /'
    fi
    echo; echo "pipeline log: $RUN/pipeline.log"
    exit 0
fi

LEVEL="${1:-}"; NAME="${2:-}"
BENCH=0
if [ "$LEVEL" = bench ]; then BENCH=1; NAME=bench; fi
[ -n "$LEVEL" ] && [ -n "$NAME" ] || usage
case "$LEVEL" in 2|3|4|5|6|8|bench) ;; *) echo "level must be one of 2 3 4 5 6 8" >&2; exit 2 ;; esac
case "$NAME" in */*|.*|"") echo "name must be a plain word like v1" >&2; exit 2 ;; esac

RUN="$OQUP/runs/$NAME"
mkdir -p "$RUN/logs"
PLOG="$RUN/pipeline.log"
STATE="$RUN/state.tsv"
touch "$STATE"

log() { printf '%s  %s\n' "$(ts)" "$*" | tee -a "$PLOG"; }
die() { log "FAILED: $*"; exit 1; }

if [ -n "$SETTINGS_CHANGED" ]; then
    if [ "${OQH_CHANGE_SETTINGS:-0}" = 1 ]; then
        log "settings changed on purpose (OQH_CHANGE_SETTINGS=1):$SETTINGS_CHANGED"
    else
        die "run '$NAME' was started with other settings:$SETTINGS_CHANGED
To resume it as it was, leave these out: $0 $LEVEL $NAME
To change them on purpose, add OQH_CHANGE_SETTINGS=1 (the affected stages rerun), or use a new run name."
    fi
fi

# Docker's own CPUs, memory and disk (with colima these are the VM's, not the Mac's).
# Fails when the agent sandboxes cannot work; warns when they will be slow or tight.
docker_check() {
    local cpus mem_mb mem_gb missing=0 need_gb disk_gb fix
    cpus="$(docker info --format '{{.NCPU}}' 2>/dev/null || echo 0)"
    mem_mb=$(( $(docker info --format '{{.MemTotal}}' 2>/dev/null || echo 0) / 1048576 ))
    mem_gb="$(awk -v m="$mem_mb" 'BEGIN{printf "%.1f", m / 1024}')"
    for img in "$CORPUS_REPO"/agent_tasks/images/*/; do
        docker image inspect "oqh-agent-$(basename "$img")" >/dev/null 2>&1 || missing=$((missing + 1))
    done
    # Building every image needs about 25 GB plus build cache; running only needs scratch space.
    need_gb=10; [ "$missing" -gt 0 ] && need_gb=40
    disk_gb="$(docker run --rm --network none debian:trixie-slim df -Pk / 2>/dev/null | awk 'NR==2 {print int($4 / 1048576)}')"
    fix="with colima: colima stop && colima start --cpu 4 --memory 8 --disk 120 (the disk can only grow); with OrbStack: Settings > System"
    log "docker    : ${cpus} CPUs, ${mem_gb} GB memory, ${disk_gb:-?} GB free disk, ${missing} sandbox images to build"
    # Each sandbox is capped at 2 GB; the VM needs room for itself too.
    [ "$mem_mb" -ge 3000 ] || die "Docker has ${mem_gb} GB memory; the agent sandboxes need at least 3 (8 recommended). Fix $fix"
    [ -z "$disk_gb" ] || [ "$disk_gb" -ge "$need_gb" ] \
        || die "Docker has ${disk_gb} GB free disk; need ${need_gb} GB. Free space with docker system prune, or fix $fix"
    [ "$mem_mb" -ge 7000 ] || log "WARNING: Docker has ${mem_gb} GB memory; 8 is recommended. $fix"
    [ "$cpus" -ge 4 ] || log "WARNING: Docker has ${cpus} CPUs; firmware builds will be slow. 4 recommended. $fix"
}

if [ -f "$RUN/pid" ] && kill -0 "$(cat "$RUN/pid")" 2>/dev/null; then
    echo "run '$NAME' is already running (pid $(cat "$RUN/pid")); see: $0 status $NAME" >&2
    exit 1
fi
echo "$$" > "$RUN/pid"

SERVER_PID=""
STAGE_PID=""
kill_tree() { # <pid>: the process and all its descendants
    local c
    for c in $(pgrep -P "$1" 2>/dev/null); do kill_tree "$c"; done
    kill -TERM "$1" 2>/dev/null || true
}
stop_server() {
    if [ -n "$SERVER_PID" ] && kill -0 "$SERVER_PID" 2>/dev/null; then
        log "stopping the pipeline's oMLX server (pid $SERVER_PID)"
        kill "$SERVER_PID" 2>/dev/null || true
        for _ in $(seq 1 60); do kill -0 "$SERVER_PID" 2>/dev/null || break; sleep 1; done
        kill -9 "$SERVER_PID" 2>/dev/null || true
    fi
    SERVER_PID=""
}
on_exit() {
    rc=$?
    if [ -n "$STAGE_PID" ] && kill -0 "$STAGE_PID" 2>/dev/null; then
        log "stopping the running stage (pid $STAGE_PID)"
        kill_tree "$STAGE_PID"
        wait "$STAGE_PID" 2>/dev/null || true
    fi
    stop_server
    rm -f "$RUN/pid" "$RUN/current"
    if [ "$rc" -ne 0 ]; then
        log "stopped with exit code $rc. To resume: $0 $LEVEL $NAME (its settings are kept in $SETTINGS_FILE)"
    fi
}
trap on_exit EXIT
trap 'exit 130' INT TERM

# Timestamp every line of a stage's output into its own log.
stamp() { perl -MPOSIX -pe 'BEGIN { $| = 1 } print strftime("%Y-%m-%d %H:%M:%S  ", localtime)'; }

# summary <generate|render|oqh> <json>: one human line from a stage's JSON.
summary() {
    python3 - "$1" "$2" <<'PY' 2>/dev/null || echo "summary unavailable"
import json, sys
kind, path = sys.argv[1], sys.argv[2]
d = json.load(open(path))
if kind == "generate":
    print("[{}] {}/{} answers kept, {:,} tokens {}, {} with tool calls, {} with response_format, {}".format(
        d["profile"], d["kept"], d["requests"], d["tokens"], d.get("tokens_by_group", {}),
        d.get("with_tool_calls", 0), d.get("with_response_format", 0), d["verdicts"]))
elif kind == "render":
    print("[{}] {} conversations ({} with tools, {} with response_format), {} agent sessions, {} passages, {:,} tokens ({}); {} long documents (~{:,} tokens)".format(
        d["profile"], d["conversations"], d.get("with_tools", 0), d.get("with_response_format", 0),
        d.get("agent_sessions", 0), d["passages"],
        d["tokens"], d["mode"], d.get("long_documents", 0), d.get("long_tokens_est", 0)))
elif kind == "agent":
    print("{}/{} sessions kept, {} solved by their check, {} failed to run, mean {} steps, {:,} tokens".format(
        d["kept"], d["sessions"], d["solved"], d["failed_to_run"], d["mean_steps"], d["tokens"]))
else:
    s = d.get("summary") or {}
    if s:
        print("output error x{:.2f} vs oQe (median), better on {:.0%} of {} tensors".format(
            s["median_err_ratio_oqh_vs_oqe"], s["share_tensors_improved"], s["tensors_compared"]))
    else:
        print("no comparison recorded")
PY
}

is_done() { awk -F'\t' -v s="$1" -v d="$2" '$1 == s && $2 == d { f = 1 } END { exit !f }' "$STATE"; }

# run_stage <stage> <digest> <command...>
run_stage() {
    local stage="$1" digest="$2"; shift 2
    if is_done "$stage" "$digest"; then
        log "$stage: up to date, skipped"
        return 0
    fi
    # This stage reruns, so every later stage is out of date too.
    local after=0 keep="" s
    for s in "${STAGES[@]}"; do
        [ "$s" = "$stage" ] && after=1
        [ "$after" = 0 ] && keep="$keep|$s"
    done
    awk -F'\t' -v keep="$keep|" 'index(keep, "|" $1 "|")' "$STATE" > "$STATE.tmp" || true
    mv "$STATE.tmp" "$STATE"
    printf '%s\t%s\n' "$stage" "$(date +%s)" > "$RUN/current"
    printf '\n%s  ===== %s: new attempt (inputs %s) =====\n' "$(ts)" "$stage" "$digest" >> "$RUN/logs/$stage.log"
    log "$stage: started (log: $RUN/logs/$stage.log)"
    local t0; t0=$(date +%s)
    # Background + wait: a kill reaches the trap immediately instead of after
    # the stage finishes, and the trap stops the stage's whole process tree.
    ( set -o pipefail; "$@" 2>&1 | stamp >> "$RUN/logs/$stage.log" ) &
    STAGE_PID=$!
    local rc=0
    wait "$STAGE_PID" || rc=$?
    STAGE_PID=""
    if [ "$rc" -ne 0 ]; then
        tail -n 15 "$RUN/logs/$stage.log" | sed 's/^/    /' | tee -a "$PLOG"
        die "$stage (full log: $RUN/logs/$stage.log)"
    fi
    local secs=$(( $(date +%s) - t0 ))
    printf '%s\t%s\t%s\t%s\n' "$stage" "$digest" "$(ts)" "$secs" >> "$STATE"
    rm -f "$RUN/current"
    log "$stage: done in $((secs / 60))m$(printf '%02d' $((secs % 60)))s"
}

if [ "$BENCH" = 1 ]; then log "=== oQh pipeline: generation speed bench ==="
else log "=== oQh pipeline: oQ${LEVEL}h '$NAME' ==="; fi

# --------------------------------------------------------------- preflight
[ -x "$VENV_PY" ] || die "oMLX venv python not found: $VENV_PY (set OMLX_OQH_REPO)"
"$VENV_PY" -c "import omlx.oqh.trellis, omlx.oq" 2>/dev/null \
    || die "this oMLX checkout has no oQh v2 trellis. Use current main in $OMLX_OQH_REPO and build the native kernels (make install)"
command -v perl >/dev/null || die "perl is needed for log timestamps"

# The model profile (models/<id>.json) and, for a fine-tune, its variant suffix.
# mp <command> ...: model_profile.py with its explanations in the pipeline log.
mp() {
    local why rc=0 outp
    why="$(mktemp)"
    outp="$(python3 "$MP" "$@" 2>"$why")" || rc=$?
    while IFS= read -r l; do log "$l" >&2; done < "$why"
    rm -f "$why"
    [ "$rc" = 0 ] && printf '%s\n' "$outp"
    return "$rc"
}
INFO="$(mp info ${OQH_MODEL:+--model "$OQH_MODEL"} ${OQH_VARIANT:+--variant "$OQH_VARIANT"})" || die "no model profile"
eval "$INFO"
OQH_MODEL="${OQH_MODEL:-$MODEL_ID}"; OQH_VARIANT="${OQH_VARIANT:-}"
export OQH_MODEL OQH_VARIANT

if [ -z "${SRC:-}" ]; then
    SRC="$(mp source --model "$MODEL_PROFILE" ${OQH_VARIANT:+--variant "$OQH_VARIANT"} \
        ${SOURCE_REPO:+--repo "$SOURCE_REPO"} --hub "$HUB" --search "$MODELS_OUT")" || die "no BF16 source found"
fi
mp check-source --model "$MODEL_PROFILE" "$SRC" >/dev/null \
    || die "SRC=$SRC is not a complete BF16 $MODEL_NAME ($MODEL_ARCH) checkpoint"
export SRC

# The answers must come from the model being quantized. The official source and a
# named variant have a naming rule for their quants (<name>[-<variant>]-oQ...); any
# other source (SRC=, SOURCE_REPO=) needs the generator named explicitly.
case "$SRC" in
    */models--"${MODEL_REPO//\//--}"/snapshots/*) ;;
    *) [ -n "${GENERATOR:-}" ] || [ -n "$OQH_VARIANT" ] \
        || die "source is not the official $MODEL_REPO ($SRC): pass GENERATOR=<a quant of this same model> so the answers come from it, or name the fine-tune with OQH_VARIANT=<suffix>" ;;
esac
if [ -z "${GENERATOR:-}" ]; then
    GENERATOR="$(mp generator --model "$MODEL_PROFILE" ${OQH_VARIANT:+--variant "$OQH_VARIANT"} \
        --search "$MODELS_OUT" --candidates "$HOME/.omlx/models"/*)" || die "no quant found to write the answers"
fi
mp check-quant --model "$MODEL_PROFILE" "$GENERATOR" >/dev/null \
    || die "GENERATOR=$GENERATOR is not a quantized $MODEL_NAME"
case "$SRC" in
    *models--*) _t="${SRC%%/snapshots/*}"; SRC_TAG="${_t##*--}" ;;
    *) SRC_TAG="$(basename "$SRC")" ;;
esac
case "$(basename "$GENERATOR" | tr '[:upper:]' '[:lower:]')" in
    "$(printf '%s' "$SRC_TAG" | tr '[:upper:]' '[:lower:]')"-oq*) ;;
    *) log "WARNING: GENERATOR $(basename "$GENERATOR") is not named like a quant of $SRC_TAG ($SRC_TAG-oQ...); make sure its answers come from the model being quantized" ;;
esac
GEN_ID="$(basename "$GENERATOR")"
save_settings

ram_gb=$(( $(sysctl -n hw.memsize 2>/dev/null || echo 0) / 1073741824 ))
free_gb=$(df -g "$OQUP" 2>/dev/null | awk 'NR==2 {print $4}')
log "model     : $MODEL_NAME${OQH_VARIANT:+, variant $OQH_VARIANT} (profile $MODEL_PROFILE)"
log "source    : $SRC"
log "answers by: $GENERATOR"
[ "$BENCH" = 1 ] || log "level     : oQ${LEVEL}h (oQh v2 trellis) -> $MODELS_OUT/*-oQ${LEVEL}h-$NAME"
log "budget    : $BUDGET_TOKENS tokens, effort $EFFORT_MIX, concurrency $CONCURRENCY"
log "prompts   : profile $OQH_PROFILE, mix $OQH_MIX, $PROMPTS_PER_SEED prompts per seed"
[ "$OQH_PROFILE" = generic ] && OQH_AGENT=0
log "agent     : $([ "$OQH_AGENT" = 1 ] && echo "$AGENT_SAMPLES sessions per task, $AGENT_CONCURRENCY at a time, $AGENT_SANDBOX sandbox" || echo off)"
log "long ctx  : $(awk -v s="$OQH_LONG_SHARE" 'BEGIN{exit !(s>0)}' && echo "${OQH_LONG_SHARE} of tokens in ${OQH_LONG_LEN}-token windows" || echo off)"
log "machine   : ${ram_gb} GB RAM, ${free_gb:-?} GB free under $OQUP"
[ "$ram_gb" -ge 96 ] || log "WARNING: ${ram_gb} GB RAM; this pipeline is planned for the 128 GB Mac"
[ -n "$free_gb" ] && [ "$free_gb" -lt 150 ] && log "WARNING: only ${free_gb} GB free"
awk -F'\t' '$1 != "preflight"' "$STATE" > "$STATE.tmp" || true
mv "$STATE.tmp" "$STATE"
# The chat template must take the conversations the pipeline renders (thinking,
# tool calls): checked now, in seconds, rather than after hours of generation.
"$VENV_PY" "$CORPUS_REPO/scripts/prep_calibration.py" check --source "$SRC" --model-profile "$MODEL_PROFILE" \
    > "$RUN/logs/check.log" 2>&1 || { sed 's/^/    /' "$RUN/logs/check.log" | tee -a "$PLOG"; die "the source's chat template does not fit profile $MODEL_ID"; }
log "template  : $(tail -1 "$RUN/logs/check.log")"
printf '%s\t%s\t%s\t%s\n' preflight "-" "$(ts)" 0 >> "$STATE"

PREP_OUT="$RUN/prep"
SERVER="http://127.0.0.1:$PORT"
BUNDLE="$RUN/bundle.txt"
# Request settings live in the model profile: editing it reruns the request stages.
PREP_SHA="$(cat "$PREP" "$MP" "$MODEL_PROFILE" | hash_of)"
PM=(--model-profile "$MODEL_PROFILE")

# ----------------------------------------------------------------- digests
D_EXTRACT="$( { cat "$CORPUS_REPO"/calibration/*.txt "$CORPUS_REPO/manifest.json"; echo "$PREP_SHA"; } | hash_of)"
D_DERIVE="$(printf '%s|%s|%s' "$D_EXTRACT" "$GEN_ID" "$( { cat "$GENERATOR/config.json"; ls -l "$GENERATOR"/*.safetensors 2>/dev/null; } | hash_of)" | hash_of)"
D_SEED="$(printf '%s|%s|%s|%s' "$( cat "$CORPUS_REPO"/seeds/*.txt | hash_of)" "$PREP_SHA" "$GEN_ID" "$PROMPTS_PER_SEED" | hash_of)"
D_AGENT="$(printf '%s|%s|%s|%s|%s' "$( { find "${AGENT_TASKS:-$CORPUS_REPO/agent_tasks/tasks}" -type f -print0 | sort -z | xargs -0 cat; cat "$CORPUS_REPO/scripts/agent_harness.py"; } | hash_of)" \
    "$PREP_SHA" "$GEN_ID" "$EFFORT_MIX" "$AGENT_SAMPLES" | hash_of)"
# The local decision exports count by size and date (they are large and never edited in place).
D_LEGAL="$(printf '%s|%s|%s|%s' "$( { find "$CORPUS_REPO/legal" -type f -print0 | sort -z | xargs -0 cat; \
    ls -lT "$OQH_LEGAL_DIR"/decisions*.jsonl 2>/dev/null; } | hash_of)" "$PREP_SHA" "$GEN_ID" "$OQH_LEGAL_DIR" | hash_of)"
D_GENERATE="$(printf '%s|%s|%s|%s|%s|%s|%s|%s|%s' "$D_DERIVE" "$D_SEED" "$([ "$NEED_LEGAL" = 1 ] && echo "$D_LEGAL" || echo none)" "$BUDGET_TOKENS" "$EFFORT_MIX" \
    "${MAX_TOKENS:-16384}" "$OQH_PROFILE" "$OQH_MIX" "$([ "$OQH_AGENT" = 1 ] && echo "$D_AGENT" || echo none)" | hash_of)"
D_RENDER="$(printf '%s|%s|%s|%s|%s' "$D_GENERATE" "$( cat "$SRC"/tokenizer*.json "$SRC"/*.jinja 2>/dev/null | hash_of)" "$OQH_LONG_LEN" "$OQH_HOLDOUT_SHARE" "$OQH_MIX" | hash_of)"

# Docker is needed only while agent sessions still have to run: once the agent
# stage is done (or cached), the run can resume with Docker stopped, which frees
# its VM's memory for the build.
# agent_args <out dir> <cache root> <served model>: the agent stage's arguments.
agent_args() {
    printf '%s\0' agent --out "$1" --cache-root "$2" --model "$3" "${PM[@]}" --server "$SERVER" \
        --sandbox "$AGENT_SANDBOX" --agent-samples "$AGENT_SAMPLES" --effort-mix "$EFFORT_MIX" \
        --agent-concurrency "$AGENT_CONCURRENCY" ${AGENT_TASKS:+--agent-tasks "$AGENT_TASKS"}
}
# agent_cached <out> <cache root> <model>: every session already in the cache (no Docker needed).
agent_cached() {
    local a=(); while IFS= read -r -d '' x; do a+=("$x"); done < <(agent_args "$@")
    python3 "$PREP" "${a[@]}" --check-cache >/dev/null 2>&1
}
AGENT_ALL_CACHED=0
if [ "$BENCH" = 1 ]; then
    :
elif [ "$OQH_AGENT" = 1 ] && [ "$AGENT_SANDBOX" = docker ] && ! is_done agent "$D_AGENT" \
        && agent_cached "$PREP_OUT" "$CACHE_ROOT" "$GEN_ID"; then
    AGENT_ALL_CACHED=1
    log "docker    : not needed (every agent session is already cached)"
elif [ "$OQH_AGENT" = 1 ] && [ "$AGENT_SANDBOX" = docker ] && ! is_done agent "$D_AGENT"; then
    docker info >/dev/null 2>&1 || die "agent sessions need Docker (start colima or OrbStack), or set OQH_AGENT=0"
    docker_check
elif [ "$OQH_AGENT" = 1 ] && [ "$AGENT_SANDBOX" = docker ]; then
    log "docker    : not needed (agent stage done); you can stop colima to free memory for the build"
fi

# ------------------------------------------------------------------ server
BENCH_PY="$CORPUS_REPO/scripts/bench_generate.py"
# mtp_setup <model id>: apply OQH_MTP (before the model loads, so no reload), then log
# the setting the model is served with. Speed only: answers are the same.
mtp_setup() {
    if [ -n "${OQH_MTP:-}" ]; then
        python3 "$BENCH_PY" apply "$OQH_MTP" --server "$SERVER" --model "$1" >/dev/null 2>"$RUN/logs/mtp.err" \
            || die "could not set MTP $OQH_MTP: $(cat "$RUN/logs/mtp.err")"
    fi
    log "decoding  : $(python3 "$BENCH_PY" show --server "$SERVER" --model "$1" 2>&1 | tail -1)"
}
start_server() { # [model dir]: serves GENERATOR unless another model is given
    local model="${1:-$GENERATOR}" id
    id="$(basename "$model")"
    [ -z "$SERVER_PID" ] || return 0
    if curl -fsS -m 3 "$SERVER/health" >/dev/null 2>&1; then
        die "something already answers on port $PORT; stop it or set PORT=<free port>"
    fi
    local serve_dir="$RUN/serve-models"
    rm -rf "$serve_dir"; mkdir -p "$serve_dir"
    ln -sfn "$model" "$serve_dir/$id"
    log "starting oMLX on port $PORT with $id (log: $RUN/logs/server.log)"
    if [ -n "${OQH_SERVE_CMD:-}" ]; then          # tests: a stand-in server
        PORT="$PORT" SERVE_DIR="$serve_dir" bash -c "$OQH_SERVE_CMD" >> "$RUN/logs/server.log" 2>&1 &
    else
        local key=(); [ -n "${OMLX_API_KEY:-}" ] && key=(--api-key "$OMLX_API_KEY")
        "${OMLX_BIN:-$(dirname "$VENV_PY")/omlx}" serve --model-dir "$serve_dir" --port "$PORT" "${key[@]}" \
            >> "$RUN/logs/server.log" 2>&1 &
    fi
    SERVER_PID=$!
    for i in $(seq 1 "${SERVER_WAIT:-900}"); do
        curl -fsS -m 3 "$SERVER/health" >/dev/null 2>&1 && { log "server ready after ${i}s"; mtp_setup "$id"; return 0; }
        kill -0 "$SERVER_PID" 2>/dev/null || die "the oMLX server exited; see $RUN/logs/server.log"
        sleep 1
    done
    die "the oMLX server did not become ready; see $RUN/logs/server.log"
}

# ------------------------------------------------------------------- bench
if [ "$BENCH" = 1 ]; then
    start_server
    python3 "$BENCH_PY" bench --server "$SERVER" --model "$GEN_ID" "${PM[@]}" --json "$RUN/bench.json" \
        2>&1 | tee -a "$PLOG"
    exit "${PIPESTATUS[0]}"
fi

# ------------------------------------------------------------------ stages
run_stage extract "$D_EXTRACT" python3 "$PREP" extract --out "$PREP_OUT"

if ! is_done derive "$D_DERIVE" || { [ "$NEED_SEEDS" = 1 ] && ! is_done seed "$D_SEED"; } \
        || { [ "$NEED_LEGAL" = 1 ] && ! is_done legal "$D_LEGAL"; } \
        || { [ "$OQH_AGENT" = 1 ] && ! is_done agent "$D_AGENT"; } || ! is_done generate "$D_GENERATE"; then
    start_server
fi
run_stage derive "$D_DERIVE" python3 "$PREP" derive --out "$PREP_OUT" --cache-root "$CACHE_ROOT" \
    --model "$GEN_ID" "${PM[@]}" --server "$SERVER" --concurrency "$CONCURRENCY"
if [ "$NEED_SEEDS" = 1 ]; then
    run_stage seed "$D_SEED" python3 "$PREP" seed --out "$PREP_OUT" --cache-root "$CACHE_ROOT" \
        --model "$GEN_ID" "${PM[@]}" --server "$SERVER" --concurrency "$CONCURRENCY" --prompts-per-seed "$PROMPTS_PER_SEED"
else
    log "seed: skipped (OQH_MIX gives no weight to generic, broad or legal prompts)"
fi
if [ "$NEED_LEGAL" = 1 ]; then
    run_stage legal "$D_LEGAL" python3 "$PREP" legal --out "$PREP_OUT" --cache-root "$CACHE_ROOT" \
        --model "$GEN_ID" "${PM[@]}" --server "$SERVER" --concurrency "$CONCURRENCY" \
        --legal-decisions-file "$OQH_LEGAL_DIR/decisions.jsonl" \
        --legal-other-file "$OQH_LEGAL_DIR/decisions-other.jsonl"
else
    rm -f "$PREP_OUT/legal_prompts.jsonl"
    log "legal: skipped (OQH_MIX gives no weight to legal prompts)"
fi
# agent_sessions <out dir> <cache root> <served model>: every agent task, AGENT_SAMPLES times.
agent_sessions() {
    if [ "$AGENT_SANDBOX" = docker ] && [ -z "$AGENT_TASKS" ] && ! agent_cached "$@"; then
        "$CORPUS_REPO/agent_tasks/build_images.sh"
    fi
    local a=(); while IFS= read -r -d '' x; do a+=("$x"); done < <(agent_args "$@")
    python3 "$PREP" "${a[@]}"
}
if [ "$OQH_AGENT" = 1 ]; then
    run_stage agent "$D_AGENT" agent_sessions "$PREP_OUT" "$CACHE_ROOT" "$GEN_ID"
    [ -f "$PREP_OUT/answers/$GEN_ID/agent.json" ] && \
        log "agent: $(summary agent "$PREP_OUT/answers/$GEN_ID/agent.json")"
else
    log "agent: skipped ($([ "$OQH_PROFILE" = generic ] && echo "generic profile" || echo "OQH_AGENT=0"))"
fi
run_stage generate "$D_GENERATE" python3 "$PREP" generate --out "$PREP_OUT" --cache-root "$CACHE_ROOT" \
    --profile "$OQH_PROFILE" --mix "$OQH_MIX" \
    --model "$GEN_ID" "${PM[@]}" --server "$SERVER" --concurrency "$CONCURRENCY" \
    --budget-tokens "$BUDGET_TOKENS" --effort-mix "$EFFORT_MIX" --max-tokens "${MAX_TOKENS:-16384}"
[ -f "$PREP_OUT/answers/$GEN_ID/generate-$OQH_PROFILE.json" ] && \
    log "generate: $(summary generate "$PREP_OUT/answers/$GEN_ID/generate-$OQH_PROFILE.json")"
stop_server

run_stage render "$D_RENDER" "$VENV_PY" "$PREP" render --out "$PREP_OUT" --profile "$OQH_PROFILE" --mix "$OQH_MIX" \
    --model "$GEN_ID" "${PM[@]}" --source "$SRC" --bundle "$BUNDLE" \
    --long-len "$OQH_LONG_LEN" --long-bundle "$RUN/bundle-long.jsonl" \
    --holdout-share "$OQH_HOLDOUT_SHARE" --heldout-dir "$RUN/heldout" \
    $([ "$OQH_AGENT" = 1 ] || echo --no-agent)

OUT="$MODELS_OUT/$SRC_TAG-oQ${LEVEL}h-$NAME"
QUANT_ID="$(basename "$OUT")"
OQH_BASE="$PREP_OUT/answers/$GEN_ID"
OQH_JSON="$OQH_BASE/oqh-calib-$OQH_PROFILE.json"
OQH_SENS_JSON="$OQH_BASE/oqh-calib-sens-$OQH_PROFILE.json"
OQH_LONG_JSON="$OQH_BASE/oqh-calib-long-$OQH_PROFILE.json"
OQH_USE_LONG="${OQH_USE_LONG:-0}"
CALIB_JSON="$OQH_JSON"
[ "$OQH_USE_LONG" = 1 ] && CALIB_JSON="$OQH_LONG_JSON"
D_OQH="$(printf '%s|%s|%s|%s|%s|%s|%s|%s' "$D_RENDER" "$OQH_SAMPLES" "$OQH_SEQLEN" \
    "$OQH_LONG/$OQH_LONG_SAMPLES/$OQH_LONG_SEQLEN" "$OQH_SENS/$OQH_SENS_SAMPLES/$OQH_SENS_SEQLEN" \
    "$OQH_MIX" "$(hash_of < "$CORPUS_REPO/scripts/oqh_calibration.py")" \
    "$(hash_of < "$PREP_OUT/answers/$GEN_ID/documents-$OQH_PROFILE.jsonl" 2>/dev/null || echo no-docs)" | hash_of)"
run_stage oqh "$D_OQH" "$VENV_PY" "$CORPUS_REPO/scripts/oqh_calibration.py" \
    --prep "$PREP_OUT" --answers-dir "$OQH_BASE" --profile "$OQH_PROFILE" \
    --model "$GEN_ID" --source "$SRC" --mix "$OQH_MIX" \
    --samples "$OQH_SAMPLES" --seq-length "$OQH_SEQLEN" --seed "${OQH_SEED:-0}" \
    $([ "$OQH_SENS" = 1 ] && echo "--sensitivity --sens-samples $OQH_SENS_SAMPLES --sens-seq-length $OQH_SENS_SEQLEN") \
    $([ "$OQH_LONG" = 1 ] && echo "--long --long-samples $OQH_LONG_SAMPLES --long-seq-length $OQH_LONG_SEQLEN --long-mix $OQH_MIX")
[ -f "$CALIB_JSON" ] || die "missing oQh calibration artifact: $CALIB_JSON"
CALIB_SHA="$(shasum -a 256 "$CALIB_JSON" | awk '{print $1}')"
SENS_SHA="$([ "$OQH_SENS" = 1 ] && shasum -a 256 "$OQH_SENS_JSON" 2>/dev/null | awk '{print $1}' || true)"

# The build needs the memory: no other oMLX server may be running.
if pgrep -f "omlx.*serve" >/dev/null 2>&1 && [ "${OQH_IGNORE_SERVER:-0}" != "1" ]; then
    die "an oMLX server is running; stop it before the build (it needs the memory), then rerun"
fi
OMLX_COMMIT="$(git -C "$OMLX_OQH_REPO" rev-parse HEAD 2>/dev/null || echo unknown)"
D_BUILD="$(printf '%s|%s|%s|%s|%s|%s|%s|%s|%s' "$CALIB_SHA" "$SENS_SHA" "$LEVEL" \
    "$OQH_PRESERVE_MTP" "$OQH_PRESERVE_NGRAM_TABLE" "$OQH_IMATRIX_SAMPLES" "$OQH_IMATRIX_SEQLEN" \
    "$OMLX_COMMIT" "$(cat "$CORPUS_REPO/scripts/omlx_oqh.sh" "$CORPUS_REPO/scripts/oqh_runner.py" | hash_of)" | hash_of)"
# Memory headroom for the build. A sweep that starves macOS of memory freezes the
# machine until the kernel watchdog reboots it (seen mid-sweep on the 128 GB Mac),
# so say what to free before hours of work start. Warnings only: the build may fit.
if ! is_done build "$D_BUILD"; then
    if command -v docker >/dev/null && docker info >/dev/null 2>&1; then
        log "WARNING: Docker is running but the build does not need it; its VM holds memory the build could use (colima stop)"
    fi
    mem_mb=$(( $(sysctl -n hw.memsize 2>/dev/null || echo 0) / 1048576 ))
    wired_mb="$(sysctl -n iogpu.wired_limit_mb 2>/dev/null || echo 0)"
    if [ "${wired_mb:-0}" -gt 0 ] && [ "$wired_mb" -gt $(( mem_mb - 12288 )) ]; then
        log "WARNING: iogpu.wired_limit_mb=$wired_mb lets the GPU take all but $(( (mem_mb - wired_mb) / 1024 )) GB of RAM; macOS can freeze under the build. Leave it 16 GB below RAM: sudo sysctl iogpu.wired_limit_mb=$(( mem_mb - 16384 ))"
    fi
fi
# OQH_KEEP_BUILD=1 adopts the existing quant when only the pipeline's own scripts
# changed since it was built: allowed when it was built from this exact calibration.
if [ "${OQH_KEEP_BUILD:-0}" = 1 ] && ! is_done build "$D_BUILD"; then
    built_sha="$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["calibration_sha256"])' "$OUT/build.json" 2>/dev/null || true)"
    if [ -f "$OUT/build.json" ] && [ -n "$built_sha" ] && [ "$built_sha" = "$CALIB_SHA" ]; then
        awk -F'\t' '$1 != "build"' "$STATE" > "$STATE.tmp" || true
        mv "$STATE.tmp" "$STATE"
        printf '%s\t%s\t%s\t%s\n' build "$D_BUILD" "$(ts)" 0 >> "$STATE"
        log "build: kept $OUT (OQH_KEEP_BUILD=1; it was built from this same calibration)"
    else
        die "OQH_KEEP_BUILD=1 but $OUT was not built from this same calibration (or is incomplete): leave it out to rebuild"
    fi
fi
run_stage build "$D_BUILD" env OQH_OVERWRITE=1 \
    OQH_CALIB_JSON="$CALIB_JSON" OQH_SENS_CALIB_JSON="$([ "$OQH_SENS" = 1 ] && echo "$OQH_SENS_JSON" || true)" \
    OQH_PRESERVE_MTP="$OQH_PRESERVE_MTP" OQH_PRESERVE_NGRAM_TABLE="$OQH_PRESERVE_NGRAM_TABLE" \
    OQH_IMATRIX_SAMPLES="$OQH_IMATRIX_SAMPLES" OQH_IMATRIX_SEQLEN="$OQH_IMATRIX_SEQLEN" \
    "$CORPUS_REPO/scripts/omlx_oqh.sh" "$LEVEL" "$NAME"

# Heldout perplexity: the independent written stack texts plus this run's held-out conversations.
EVAL_FILES=()
for f in "$CORPUS_REPO"/eval/heldout-written-*.txt; do [ -f "$f" ] && EVAL_FILES+=("$f"); done
[ "${#EVAL_FILES[@]}" -gt 0 ] || EVAL_FILES=("$CORPUS_REPO/eval/heldout-written-se.txt")
while IFS= read -r f; do [ -f "$f" ] && EVAL_FILES+=("$f"); done < <(ls "$RUN"/heldout/heldout-*.txt 2>/dev/null || true)
D_SCORE="$(printf '%s|%s|%s|%s' "$D_BUILD" "$(cat "${EVAL_FILES[@]}" 2>/dev/null | hash_of)" \
    "${OQ_SKIP_PPL:-0}" "$(hash_of < "$CORPUS_REPO/scripts/ppl_heldout.py")" | hash_of)"
if [ "${OQ_SKIP_PPL:-0}" = "1" ]; then
    log "score: skipped (OQ_SKIP_PPL=1)"
else
    PPL_JSON="$OQUP/ppl-$QUANT_ID.json"
    if [ -n "${PPL_FILES:-}" ]; then read -r -a PFILES <<< "$PPL_FILES"; else PFILES=("${EVAL_FILES[@]}"); fi
    run_stage score "$D_SCORE" "$VENV_PY" "$CORPUS_REPO/scripts/ppl_heldout.py" \
        --model "$OUT" --files "${PFILES[@]}" \
        --chunk "${PPL_CHUNK:-2048}" --json "$PPL_JSON"
fi


# ------------------------------------------------------------- agent eval
# The quant works the same agent tasks, same samples and efforts, as the generator
# did for the calibration; solved checks are compared task by task. Sessions are
# cached per build (a rebuilt quant is evaluated afresh).
if [ "${OQH_AGENT_EVAL:-0}" = 1 ]; then
    [ "$OQH_AGENT" = 1 ] || die "OQH_AGENT_EVAL=1 compares with the generator's agent sessions, so it needs OQH_AGENT=1"
    D_AGENT_EVAL="$(printf '%s|%s' "$D_BUILD" "$D_AGENT" | hash_of)"
    EVAL_DIR="$RUN/agent-eval/$D_BUILD"
    if ! is_done agent-eval "$D_AGENT_EVAL"; then
        if [ "$AGENT_SANDBOX" = docker ]; then
            docker info >/dev/null 2>&1 || die "the agent eval needs Docker: start colima or OrbStack, then rerun the same command"
            docker_check
        fi
        start_server "$OUT"
    fi
    run_stage agent-eval "$D_AGENT_EVAL" agent_sessions "$EVAL_DIR" "$EVAL_DIR" "$QUANT_ID"
    stop_server
    python3 "$CORPUS_REPO/scripts/results.py" agent-eval --generator "$PREP_OUT/answers/$GEN_ID" \
        --quant "$EVAL_DIR/answers/$QUANT_ID" --render "$PREP_OUT/answers/$GEN_ID/render-$OQH_PROFILE.json" \
        --json "$RUN/agent-eval.json" | while IFS= read -r l; do log "agent eval: $l"; done \
        || log "WARNING: could not compare the agent sessions (see $EVAL_DIR)"
fi

# ----------------------------------------------------------------- summary
python3 "$CORPUS_REPO/scripts/results.py" collect --run "$RUN" --quant "$OUT" --level "$LEVEL" \
    --model "$MODEL_ID" --variant "$OQH_VARIANT" --oqup "$OQUP" >/dev/null \
    || log "WARNING: could not write $RUN/result.json"
log "=== done ==="
log "quant     : $OUT"
if [ -n "$OUT" ] && [ -f "$OUT/build.json" ]; then
    log "oQh       : $OUT/build.json"
fi
[ -f "$PREP_OUT/answers/$GEN_ID/render-$OQH_PROFILE.json" ] && \
    log "calibration: $(summary render "$PREP_OUT/answers/$GEN_ID/render-$OQH_PROFILE.json")"
python3 "$CORPUS_REPO/scripts/results.py" vs-previous --oqup "$OQUP" --run "$RUN" 2>/dev/null \
    | while IFS= read -r l; do log "$l"; done || true
log "all runs  : $0 results"
log "serve it  : ln -s \"$OUT\" ~/.omlx/models/"
