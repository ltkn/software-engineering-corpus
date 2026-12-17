# software-engineering-corpus

Domain-focused calibration corpus for oQh v2 (oMLX, MLX) quants of coding models and coding agents.

Goal: low-bit quants that keep our stack (Java/Spring, TS 6→7, Vue/TanStack, Postgres, Kafka, Rust, embedded firmware) with strong security — and keep reasoning first. The corpus is mostly prompts: the model being quantized answers them, and its own answers (thinking, tool calls, real agent sessions) become the calibration text.

The pipeline is oQh v2 only. oQ-T and the M3 scorer were removed; the old branch is in git history. All calibration is 100% this corpus's rendered data: nothing from the stock oQh calibration set is blended in.

## Corpus

50 UTF-8 `.txt` files: the core stack and reasoning/security files 01–31, the task-first domains 32–48 and 50, and French law 49. The default generation mix is `corpus=38,agent=21,legal=13,generic=11,broad=3,tools=4,chat=4,reasoning=4,general=2`; agent sessions are included in the calibration bundle and long documents. All files are filled; see `SPEC.md` for per-file scope and actuals.

```text
calibration/
├── 01-instruction-following.txt
├── ...
├── 31-offensive-security.txt
├── 32-godot.txt
├── 33-arduino.txt
├── 34-rust.txt
├── 35-rust-embedded.txt
├── 36-esp-idf.txt
├── 37-git-code-review.txt
├── 38-shell-cli.txt
├── 39-cicd-iac.txt
├── 40-c-cpp.txt
├── 41-data-stores.txt
├── 42-distributed-systems.txt
├── 43-performance.txt
├── 44-frontend-platform.txt
├── 45-docs-writing.txt
├── 46-supply-chain.txt
├── 47-lora-reticulum.txt
├── 48-sensors-edge-ml.txt
├── 49-droit-francais.txt
└── 50-transit-gtfs.txt
```

Format: plain blocks separated by blank-line `---` blank-line. No frontmatter or headings in `.txt`. Mix per file: real code, why-explanations, bad→diagnosis→fix, short agent traces. No secrets.

Security is cross-cutting: `11` (@PreAuthorize, ownership, JWT, CSRF/CORS), `12` (roles/GRANT/RLS, SECURITY DEFINER, search_path, params), `13` (TLS/SASL/ACLs), `16` (XSS, token storage, CSP), `14` (BOLA/BFLA, auth, SSRF, resource limits). `21` spans Linux, Docker, Nginx, CI/CD, K8s. `31` is the attacker's side of the same estate; `06` keeps the mechanism, `08` keeps the probe.

French law is the second domain: `49-droit-francais` (task-first prompts in French), `seeds/legal.txt`, and real and fictional decisions analysed with the prompts in `legal/prompts/` make the `legal` group, 15% of the default mix. Real decisions are local exports and never enter the repository.

Live transit is the task-first domain `50-transit-gtfs`: static GTFS timetables merged with a protobuf real-time feed into a departure board, platform resolution from assigned stops, delay propagation and cancellation, service alerts, feed polling and staleness, and the board's own data model. The platform patterns (tenant-scoped authorization, host-bound security chains, CSRF token transport, column grants and RLS, structured tasks), the embedded patterns (bounded event delivery, config-to-Rust generation, signed OTA and rollback, provisioning), the tax-engine patterns (share matching, tax-year computation, golden and differential tests, exact decimals) and the LLM analysis patterns are spread over `06`, `07`, `10`, `11`, `12`, `16`, `17`, `18`, `23`, `35`, `36` and `48`.

Long-form chat and multi-step reasoning are synthetic too, like tool calls: `[chat]` and `[reasoning]` seeds in `seeds/broad.txt` ask the seed model for those prompts, `seed` pins their answers to medium and max effort, and `generate` → `render` produce the answers in the source model's chat template.

Weights (default): ~65–70% stack, ~20% thinking (01–05), ~10% finance+anchor. The security band (06–09 plus 31) holds 18%, with `31` funded inside the band: 06 3.5, 07 5.0, 08 3.5, 09 3.0, 31 3.0. A weight scales how many answers a file's prompts get; the generation budget sets the volume. Block counts and weights live in `manifest.json`.

## oQh v2 quants — one command

`scripts/oqh_pipeline.sh 5 v1` runs everything on the 128 GB Mac:

1. extract the corpus prompts and have the served model answer them with thinking on;
2. run real coding-agent sessions in Docker sandboxes and render every answer/session in the source chat template;
3. materialize **240 × 512** token windows (`oqh-calib-<profile>.json`) stratified by corpus file and agent task, optionally 64 × 256 sensitivity windows and 30 × 4096 long-window agent windows;
4. build an oQh v2 trellis quant with those exact windows (current-main oMLX, separate from the old `feat/oqt` checkout);
5. score heldout perplexity on the independent written stack files in `eval/` plus the run's held-out conversations, and optionally run the agent eval on the quant.

`scripts/oqh_pipeline.sh` is idempotent and resumable; settings live in `~/oqup/runs/<name>/settings.env`. Step-by-step setup, options and troubleshooting: **[OQH.md](OQH.md)**. Models are profiles in `models/`; a fine-tune is a variant (`OQH_VARIANT=uncensored`). `scripts/oqh_pipeline.sh results` lists runs; `compare v1 v2` gives a verdict. `scripts/omlx_oqh.sh <level> <name>` builds an oQh quant directly from an existing `oqh-calib` file.

## Layout

```text
.
├── calibration/   # corpus prompts (the model answers them)
├── seeds/         # generic.txt, broad.txt, legal.txt, tools.txt, chat.txt, reasoning.txt, general.txt: seed lists the model writes prompts from
├── legal/         # French law: analysis prompts, fictional cases, LibreJustice searches
├── agent_tasks/   # 51 coding-agent tasks and their Docker sandbox images
├── eval/          # independent written heldouts: SE, Spring, Vue, Rust/embedded, ESP32/mesh, transit, reasoning, general
├── models/        # one profile per model: architecture, official repo, request and template settings
├── manifest.json  # blocks and sampling shares per corpus file (2,342 blocks)
├── OQH.md         # oQh v2 pipeline: setup, calibration, run, options, troubleshooting
├── PREP_PLAN.md   # design of the on-policy calibration data
├── SPEC.md        # agreed scope per file
├── TODO.md        # next high-level steps
├── scripts/       # oqh_pipeline.sh, omlx_oqh.sh, oqh_calibration.py, oqh_runner.py,
│                  # prep_calibration.py, agent_harness.py, ppl_heldout.py, results.py,
│                  # export_decisions.py, fetch_decisions.py, legal_anon.py,
│                  # model_profile.py; lints (lint_format, lint_duplicates, recompute_gate); testing/
├── README.md
└── .gitignore
```

License: TBD, must be permissive before first release.
