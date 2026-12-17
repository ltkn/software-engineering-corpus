# oQh v2 quants: how to build them

oQh v2 is oMLX's high-precision trellis quantization: at the same file size it is much closer to the full model than oQe, especially at 2–3.5 bits. The files run in current-main oMLX; they do not run in mlx-lm, mlx-vlm, A8/ANE prefill or cluster tensor parallel. MoE expert offload and the CUDA prefill helper support oQh v2 in current main.

This repository builds **only oQh v2**, with **100% its own rendered calibration data**. No stock oQh calibration set, German or Spanish data is blended in. The old oQ-T pipeline and M3 scorer were removed.

## One command

```bash
cd ~/dev/software-engineering-corpus
scripts/oqh_pipeline.sh 5 v1
```

Stages: `preflight → extract → derive → seed → legal → agent → generate → render → oqh → build → score` (then `agent-eval` with `OQH_AGENT_EVAL=1`). A stage reruns only when its inputs change. The run directory is `~/oqup/runs/<name>/`; settings are saved in `settings.env` and reused on resume. A bare `scripts/oqh_pipeline.sh 5 v1` continues the same run.

`oqh_pipeline.sh status v1` shows the stages and last log lines; `oqh_pipeline.sh results` lists all runs; `oqh_pipeline.sh compare v1 v2` compares heldout PPL and agent solve rate.

## One-time setup on the 128 GB Mac

Use **current main** oMLX for oQh v2. Do not use the old `feat/oqt` checkout: that branch holds oQ-T and oQh v1 and cannot load v2.

```bash
cd ~/dev/omlx-main          # a current-main oMLX checkout, separate from feat/oqt
git fetch && git checkout main && git pull
make install                 # builds the native oQh v2 Metal kernels
source .venv/bin/activate
python -m pytest tests/test_oqh.py -q
```

Then this repository:

```bash
cd ~/dev/software-engineering-corpus
python3 scripts/testing/test_model_profile.py
python3 scripts/testing/test_oqh_calibration.py
python3 scripts/testing/test_prep_seeds.py
python3 scripts/testing/test_legal_anon.py
agent_tasks/build_images.sh  # once; images are named oqh-agent-*
agent_tasks/verify_tasks.sh  # expect one "ok" per task
```

You need:
- the original **Qwen3.8-Flash-Next** weights in the Hugging Face cache (or `SRC=<dir>`);
- a **serving quant** that writes the answers, e.g. your `Qwen3.8-Flash-Next-oQ6e-...` (`GENERATOR=<dir>`);
- **Docker** (colima or OrbStack) for the agent stage; stop it before the build to free memory;
- current-main oMLX with the native oQh kernels; set `OMLX_OQH_REPO` if it is not `~/dev/omlx-main`.

## Calibration for oQh v2

oQh v2 does **not** consume the old oQ-T bundle. It has three calibration inputs:

| Stage | Artifact | What it controls |
|---|---|---|
| Bit plan sensitivity | `oqh-calib-sens-<profile>.json`, 64 × 256 tokens by default | oQ sensitivity / per-tensor bit plan (same role as oQ's sensitivity set) |
| oQh trellis/refine | `oqh-calib-<profile>.json`, 240 × 512 tokens by default | input Grams / block LDLQ rounding of the trellis codes |
| Long-window arm (optional) | `oqh-calib-long-<profile>.json`, 30 × 4096 tokens by default | long-context agent sessions; use with `OQH_USE_LONG=1` for a separate build arm |

The exporter `scripts/oqh_calibration.py` reads the rendered `documents-<profile>.jsonl` sidecar and samples windows by group, then **by stratum**: corpus and legal by file (using `manifest.json` shares), agent by task. Every stratum gets at least one window when the budget allows; the rest follow the shares. Use `--no-stratify` for the old flat group draw. It is 100% the run's own answers and agent sessions, with a fixed seed. Heldout units in the sidecar are a hard error. It writes token IDs, not raw text, so the oQh loader cannot shift a window by re-tokenizing.

The default group mix is `OQH_MIX=corpus=38,agent=21,legal=13,generic=11,broad=3,tools=4,chat=4,reasoning=4,general=2`; the exporter allocates windows by those shares over the groups present, then stratifies corpus/legal files and agent tasks. `passage` is folded into `corpus`. Short windows may cross short answer boundaries; long windows stay inside whole agent sessions/documents. The seed files map one-to-one to groups: `seeds/generic.txt`, `broad.txt`, `tools.txt`, `chat.txt`, `reasoning.txt`, `general.txt` and `legal.txt` (with the legal prompts and decisions); the mix is the only lever over how much of each gets generated.

Tool calling and structured outputs come from seed tags in the current oMLX formats (not the old stock ChatML samples). A seed tagged `[tools]` (`seeds/generic.txt`, `seeds/broad.txt`, `seeds/legal.txt`) makes prompts carrying 1–4 OpenAI function definitions with strict JSON Schema (every property required, `additionalProperties: false`); a `[schema]` seed makes prompts with an OpenAI `response_format` (`{"type": "json_schema", "json_schema": {"name", "description", "schema", "strict"}}`); `[tools] [schema]` asks for tool calls before the structured final answer. `seed` writes both into `seed_prompts.jsonl`; `generate` passes `tools` and `response_format` to oMLX, keeps tool-call turns (the model's own tool-call format, per model family), and checks a structured final answer against its schema (malformed JSON is dropped as `not JSON`); `render` gives `tools` to the source model's chat template and, for `response_format`, prepends oMLX's own leading-system instruction (`build_json_system_prompt` and `_inject_json_instruction`), so the calibrated text matches what the server sends the model at inference. `prep_calibration.py check` renders a tool + `response_format` conversation through the template before a run starts.

On a `[tools]` prompt whose first reply is a tool call, `generate` adds a tool message with a deterministic result shaped from the tool's parameter schema and asks one more turn, so the answer that gets rendered is the final text after the tool result (messages: user → tool call → tool result → assistant). The result is synthetic — the pipeline never runs the agent's tools — and agent sessions remain the place where real tool results come from. `generate` caches both turns and checks the final answer's schema as usual.

Long-form chat and multi-step reasoning are synthetic the same way: a `[chat]` seed in `seeds/broad.txt` asks the seed model for long-form writing prompts (2–5 paragraphs of context, 800–2,500-word answers, no tools or JSON), and a `[reasoning]` seed asks for multi-step math, logic, scheduling or estimation problems. `seed` records `effort: medium` for chat prompts and `effort: max` for reasoning prompts, so those answers are generated at a fixed effort instead of the sampled `EFFORT_MIX`; everything after that is the ordinary generate → render path. Because these live in the `broad` seed group (4% of the default mix, 10 of 42 seeds), raise `PROMPTS_PER_SEED`, `OQH_MIX` or the broad seed count if they should be more than a small share of the bundle.

The oQe imatrix pass still runs inside oQh because `hadamard=True` forces `enhanced=True`, but the trellis codes themselves are built by the oQh refine walk, not by the imatrix. There is no M3/KL scorer; heldout PPL (`ppl_heldout.py`) and agent solve rate are the quality measures.

`scripts/omlx_oqh.sh <level> <name>` builds directly from an existing `oqh-calib` JSON; `oQh` naming is `oQ<level>h-<name>`. It monkeypatches current oMLX's `_load_oqe_refine_calibration` (and the sensitivity loader when `OQH_SENS_CALIB_JSON` is set) to return the artifact's token windows. The build output is a normal oQh v2 checkpoint with `config["omlx_oqh"]["version"] == 2`; use current-main oMLX to serve it.

## Options

| Option | Default | Effect |
|---|---|---|
| `OQH_MODEL=<id>` | the only profile | model profile in `models/` |
| `OQH_VARIANT=<suffix>` | none | fine-tune named `<name>-<suffix>`; own source/generator/output |
| `GENERATOR=<quant dir>` | the newest oQ5/oQ6/oQ4/oQ8 of the model | model that writes the answers |
| `SRC=<dir>` | HF BF16 snapshot | source checkpoint |
| `OQH_PROFILE=profile\|generic` | `profile` | full corpus or corpus-free generic arm |
| `OQH_MIX=corpus=38,agent=21,legal=13,generic=11,broad=3,tools=4,chat=4,reasoning=4,general=2` | shown | group token shares |
| `BUDGET_TOKENS=1000000` | 1M | generated text budget (thinking included) |
| `EFFORT_MIX=max=70,medium=15,low=15` | shown | thinking effort mix |
| `OQH_AGENT=1` | on | run agent sessions (needs Docker; off for generic arm) |
| `AGENT_SAMPLES=2` | 2 | sessions per task |
| `OQH_HOLDOUT_SHARE=0.05` | 5% | prompts/tasks kept out of calibration for heldout PPL |
| `OQH_LONG_SHARE=0.25` | 25% | share of bundle tokens from long documents |
| `OQH_LONG_LEN=32768` | 32768 | long-document target length |
| `OQH_SAMPLES=240` | 240 | oQh trellis windows |
| `OQH_SEQLEN=512` | 512 | oQh trellis window length |
| `OQH_SENS=1` | on | generate/use custom sensitivity windows for the bit plan |
| `OQH_SENS_SAMPLES=64`, `OQH_SENS_SEQLEN=256` | shown | sensitivity artifact shape |
| `OQH_LONG=1` | on | generate the long-window artifact |
| `OQH_LONG_SAMPLES=30`, `OQH_LONG_SEQLEN=4096`, `OQH_USE_LONG=0` | shown | long arm shape; `1` builds from it |
| `OQH_PRESERVE_MTP=1` | keep | keep the MTP draft head |
| `OQH_PRESERVE_NGRAM_TABLE=0` | 0 | keep the source PLE n-gram table |
| `OQH_IMATRIX_SAMPLES=128`, `OQH_IMATRIX_SEQLEN=512` | shown | oQe imatrix pass inside the oQh build |
| `OQH_OVERWRITE=1` | off | replace an existing output |
| `OQH_KEEP_BUILD=1` | off | keep an existing build made from this exact calibration |
| `OQH_AGENT_EVAL=1` | off | after score, run the quant on the agent tasks |
| `OQH_CHANGE_SETTINGS=1` | off | allow changing saved run settings and rerun affected stages |
| `OMLX_OQH_REPO=~/dev/omlx-main` | shown | current-main oMLX checkout |
| `VENV_PY` | `$OMLX_OQH_REPO/.venv/bin/python` | current-main venv python |
| `OQUP=~/oqup`, `MODELS_OUT=~/models-out` | shown | work/output roots |
| `OQH_MTP=off\|auto\|<1-8>` | model's setting | generation speed only; not saved |
| `PORT=8765` | 8765 | pipeline's own oMLX server port |

## Watch it

```bash
scripts/oqh_pipeline.sh status v1
tail -f ~/oqup/runs/v1/pipeline.log
```

The generation stage takes hours; the build is a streamed trellis pass (hours on a large model; no 1M-token answer generation is needed for the build itself). Stop Docker after the agent stage and before `build`: `colima stop`.

If the run stops, run the same command again. Answers, agent sessions and finished stages are reused. The oQh writer resumes an unfinished build (`model-*-of-PLACEHOLDER.safetensors`, no `config.json`); a finished output needs `OQH_OVERWRITE=1` to rebuild.

## Score and compare

The score stage writes `~/oqup/ppl-<quant>.json` with pooled perplexity and per-file perplexity for every `eval/heldout-written-*.txt` (SE, Spring, Vue, Rust/embedded, ESP32/mesh, transit, reasoning, general) and the run's `heldout/heldout-<group>.txt`. `results.py` uses heldout PPL and agent eval; lower PPL is better. Compare the written-SE PPL freely across runs; compare each run's own heldout conversations only within that run. For agent eval, uses the same tasks/samples/efforts as the generator and compares task by task; differences under ~10 points are noise on 56 sessions.

## Where things go

| What | Where |
|---|---|
| Run state, settings, logs | `~/oqup/runs/<name>/` |
| Rendered documents sidecar | `~/oqup/runs/<name>/prep/answers/<model>/documents-<profile>.jsonl` |
| oQh calibration artifacts | `~/oqup/runs/<name>/prep/answers/<model>/oqh-calib-*.json` |
| Heldout conversations | `~/oqup/runs/<name>/heldout/heldout-<group>.txt` |
| oQh quant | `~/models-out/<Model>-oQ<level>h-<name>/` |
| oQh build log | `~/oqup/oqh-<model>-oQ<level>-<name>.log` |
| PPL score | `~/oqup/ppl-<quant>.json` |
| Result summary | `~/oqup/runs/<name>/result.json` |

## Limits

- oQh v2 is oMLX-only; use current-main oMLX with the native kernels. No mlx-lm/mlx-vlm, no A8/ANE prefill, no cluster tensor parallel; Splash support is partial.
- The oQh trellis walk always uses its own refine calibration; custom data enters through the runner patch (`scripts/oqh_calibration.py` + `scripts/omlx_oqh.sh`). There is no upstream `calib_dataset` flag for oQh.
- The old oQ-T branch and `oqt` fork are archived in git history; they are not used by this pipeline.
