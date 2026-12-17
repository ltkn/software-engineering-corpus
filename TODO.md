## Where we are — project state

**Goal.** Produce a calibrated coding-knowledge corpus for low-bit **oQh v2** (oMLX trellis) quantization of Qwen3.8-Flash-Next and fine-tunes, with strong coverage of the domains we use (Java/Spring, Rust, embedded firmware, TS/Vue/TanStack, Postgres, Kafka, security, French law) and honest heldout numbers.

**Quant path.** oQh v2 only, with 100% this corpus's own rendered answers and agent sessions. The old oQ-T path, M3 scorer, oQ-T+ routing protection and expert allocation were removed on the `oqh-only` branch. Calibration artifacts:
- `oqh-calib-<profile>.json`: 240 × 512 tokens, group mix `OQH_MIX` (default corpus 47 / agent 21 / legal 15 / generic 13 / broad 4), 100% custom, deterministic.
- `oqh-calib-sens-<profile>.json`: 64 × 256 tokens for the oQ bit plan.
- `oqh-calib-long-<profile>.json`: 30 × 4096 tokens from whole agent sessions and long documents (optional arm via `OQH_USE_LONG=1`).

**In place today:**
- **Corpus:** 50 files, 2,342 blocks; `manifest.json` shares rebalanced toward Spring/Java, Vue/TanStack, Rust/embedded/ESP32, Matter/Zigbee/OTA/NVS/mesh; the platform patterns (tenant-scoped authorization, host-bound security chains, CSRF token transport, column grants and RLS, schema guard tests), the embedded patterns (bounded event delivery, config-to-Rust generation, signed OTA and rollback, provisioning) and the tax-engine patterns (share matching, tax-year computation, golden and differential tests, exact decimals) are in the stack files, and `50-transit-gtfs` adds live departure boards, GTFS/real-time feeds, platforms, delays and service alerts; prompts are extracted, answered by the served model, rendered in its chat template, and exported as oQh token windows by `scripts/oqh_calibration.py` (file/task stratified). Long-form chat and multi-step reasoning are synthesized from `[chat]`/`[reasoning]` seeds (`seeds/chat.txt`, `seeds/reasoning.txt`); the task-first files 32–48 and 50 and 49 received longer narrative blocks.
- **Agent sessions:** `scripts/agent_harness.py` runs coding-agent tasks in Docker; per-task `max_steps`/`max_context_chars` overrides support long sessions; agent sessions are rendered into the calibration bundle and long documents.
- **Pipeline:** `scripts/oqh_pipeline.sh` chains preflight → extract → derive → seed → legal → agent → generate → render → oqh → build → score → agent-eval; idempotent and resumable.
- **Build:** `scripts/omlx_oqh.sh` + `scripts/oqh_runner.py` build on current-main oMLX with the native oQh v2 trellis kernels; `feat/oqt` is not used.
- **Evaluation:** heldout PPL (`scripts/ppl_heldout.py`) on `eval/heldout-written-{se,spring,vue,rust-embedded,esp32-mesh,transit,reasoning,general}.txt` and agent eval (`results.py agent-eval` / `agent-eval` stage). M3/KL scoring was removed with oQ-T.
- **Coverage:** 51 agent tasks: Spring 13, Java 5, embedded Rust 4, Godot 3, Python 4, Arduino 2, ESP-IDF 2, Rust 2, shell 2, TypeScript 3, C++ 2, Go 1, git 2, postgres 1, kafka 1, vue 1, observability 1, lora 1, cicd 1. Added `git-diff-review`, `pg-keyset-upsert`, `kafka-partition-assign`, `ts-polling-plan`, `py-burn-rate`, `lora-airtime` and `cicd-matrix-expand`; long multi-file debug (`py-large-repo-debug`), query cache (`ts-query-cache`), merge conflicts (`py-merge-conflict`) and sanitizer C++ (`cpp-sanitizer-ub`) were already in place.
- **Tool results:** `generate` follows a seed tool call with a synthetic tool result (shaped from the tool schema) and one more turn; real tool results come from the agent sessions.
- **Heldouts:** `eval/heldout-written-{se,spring,vue,rust-embedded,esp32-mesh,transit,reasoning,general}.txt`; the pipeline scores every `heldout-written-*.txt`.

**Next high-value steps:**
1. **Validate the custom oQh build** on Qwen3.5-9B (stock vs 100% custom; 512 baseline), then Qwen3.8-Flash-Next Q5/Q4. Compare heldout PPL and agent solve rate against the old v2 oQ5t.
2. **Long-window arm:** if long agent sessions matter, build with `OQH_USE_LONG=1` (30 × 4096) and compare the same heldouts.
3. **Coverage still open:** agent tasks for Kubernetes/IaC apply tests, Splunk/SPL queries and a Reticulum mesh; corpus-wide, the stock categories not mirrored in `calibration/` are tool-calling text (seeded now, generated per run), long-form chat, long reasoning, general short prose and CJK/mixed (skipped by decision). Prefer tasks that reuse existing images.
4. **Docs/tests:** keep `scripts/testing/test_oqh_calibration.py` and the task verifier green; run the full pipeline on a tiny model when current-main oMLX and Docker are available.
