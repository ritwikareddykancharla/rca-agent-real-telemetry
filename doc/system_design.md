# System design

![architecture](architecture.svg)

## Goal and scope

Evaluate an incident-investigation agent on recorded telemetry with labels the author did not
write, and report the things an on-call team would need before trusting it: accuracy against a
non-LLM baseline, whether its cited evidence is real, whether it declines when the evidence is
gone, how much its answer changes between runs, and what each run costs. This is an offline
evaluation system with an HTTP service for inspection; it is not a production on-call service.

## Data path

1. `bench/download_data.py` downloads the RE2-OB part of the RCAEval dataset from Hugging Face at
   a pinned revision and writes `bench/data_manifest.json`: the case list, the label of each case
   (from the case path, as RCAEval defines it) and a sha256 for every file. `--verify` re-checks the
   files against the manifest.
2. `rca_agent.data.derive_case` converts each case once into `data/derived/<case>/`: metrics
   (one column per `<service>_<indicator>`, one row per second), log lines with a masked template
   id, spans limited to the window, and caller-to-callee edges built from parent and child spans.
3. `load_case` cuts the window [-600 s, +600 s) around the inject time and keeps times relative to
   it. The ablation variant is produced on load by `ablation.mask_root_cause`, so no second copy
   of the data exists.

## Tools and ids

`tools.Toolkit` wraps one case. Each tool returns rounded, sorted JSON so the same call returns
the same bytes, which replay depends on. Every series in a result carries an id that encodes the
service, the signal and the window; the toolkit records every id it has returned during a run.
The agent can only cite what it has seen, and the evidence check can tell an invented id from a
real one.

Output size was a design constraint: the frontend has many operations, so `trace_stats` aliases
operations (`op0`, `op1`, ...) and packs before/after statistics into short lists, and a 12-call
budget bounds the context of a run.

## Agent loop

`agent.run_agent` is a plain loop over Bedrock Converse (no agent framework): send the
conversation and the tool list, execute every tool call in the response, append the results,
repeat until `submit_verdict` or 16 model turns. Two details matter:

- The tool list never changes during a run. The first version removed every tool except
  `submit_verdict` once the 12-call budget was spent; Claude 5.5 rejects that request because its
  thinking blocks are bound to the tool list of the request that produced them. 14 of 30 masked
  dev runs ended in that error before the fix. Now the loop keeps the list and answers further
  calls with an error result plus a nudge.
- Prompt caching marks the system prompt, the tool list and the latest user turn, so each turn
  pays the cache-read price for the prefix.

`BedrockClient` holds a process-wide semaphore of 8 in-flight requests and retries throttling
with exponential backoff; a run that still fails is saved with `status: error` and scored as no
verdict rather than dropped.

## Verdict and evidence check

`submit_verdict` takes `abstain`, `root_cause_service`, `fault_type`, `ranked_services`,
`evidence` (ids) and `confidence`. Invalid arguments (unknown service, unknown fault type) are
returned to the model as a tool error, so it can correct them.

`evidence.check_verdict` passes when (1) at least one cited id is an anomaly series (metric, log
template or trace statistic), (2) every cited id was returned by a tool in that run, and (3)
every cited window has at least two post-alarm 15-second buckets with robust z above 3 that also
differ from the baseline median by more than 10%. The 10% rule exists for near-constant series
(health checks, idle latencies), where a robust z-score turns tiny jitter into large values. The rule's false
positive rate on fault-free windows is measured in `bench/checker_calibration.py`.

## Replay and checkpoints

The trace of a run holds the system prompt version, the first user message, every model turn as
returned (including reasoning blocks and their signatures) and every tool call with its result.

- `replay.replay_trace` feeds the recorded turns back through a `ReplayClient` and re-executes the
  tools. Identical means every tool result, the verdict and the evidence check match byte for
  byte. It costs no model calls.
- `replay.fork_trace` resumes from the checkpoint after model turn n: the first n turns and their
  tool results come from the recording and the live model takes over. Forking just before the
  verdict turn re-samples only the final decision on the same gathered evidence.

## Baselines

- BARO from RCAEval's own code (`RCAEval.e2e.baro`), on metrics as RCAEval's `main.py` prepares
  them, with and without RCAEval's `drop_extra` preprocessing; and multi-source BARO with log and
  trace series built by RCAEval's own `convert.derive` functions.
- BARO with an abstention threshold on its top score, chosen on the dev split.
- A single-shot LLM given a summary built from the same tools (top anomalies per modality and the
  per-metric scores of the five highest-scoring services), so the ids it may cite are the same
  kind the agent sees.

## Scoring

`scoring.py` turns each trace into one row and reports means with 95% bootstrap intervals over
cases (runs of one case resampled together, 2,000 resamples, fixed seed), paired differences on
shared cases, abstention precision and recall pooled over original and masked runs, flip rate,
pass@k and pass^k over the three repeats, cost per run and per correct answer, and p50/p95 wall
time. `summarize.py` writes `bench/results/results.json`; `render_readme.py` writes every table in
the README from it, and CI fails if the README and the results file disagree.

## Service

`api.py` (FastAPI) exposes the tools, the evidence check, recorded runs, replay and an optional
live investigation (off by default), and serves the static UI. The Dockerfile and
docker-compose file were written but not built: Docker is not installed on the machine this was
developed on.

## What would change for production use

- Telemetry would come from live stores (Prometheus, a log index, a trace store) behind the same
  tool interface; the id scheme and the evidence check carry over unchanged.
- The evidence check would run before a verdict is shown to anyone, and a failing check would turn
  the verdict into an abstention.
- Traces would be stored per investigation for audit and replay, with retention limits; they hold
  log text and would need the same access controls as the logs.
