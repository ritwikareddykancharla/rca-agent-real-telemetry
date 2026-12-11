# rca-agent-real-telemetry

An incident-investigation agent evaluated on 90 recorded failures of a real microservice system
(RCAEval RE2-OB: Online Boutique with injected CPU, memory, disk, network delay, packet loss and
socket faults). The labels come from the benchmark, not from the author. The agent queries
metrics, logs and traces through read-only tools, names the root-cause service and fault type,
cites the series it relied on, and may abstain. Its citations are checked programmatically
against the pre-incident baseline, every run is recorded for exact replay, and it is compared
with BARO, a published non-LLM root-cause method, run from RCAEval's own code on the same cases.

The question: given a recorded incident, can an agent name the root-cause service and fault type,
cite evidence that is actually anomalous, and decline when the evidence is not there, and how does
it compare with a strong statistical method?

Short answer, on the 60 test incidents (numbers from `bench/results/results.json`, tables below):

- Naming the service is close to solved on this benchmark for the Claude agents: Sonnet 5.5 named
  the labelled service in 180 of 180 runs, Haiku 5.5 in 97.8%. The best BARO configuration
  reaches 80.0%; the gap is 20.0 points [10.0, 30.0]. A single model call over a summary built
  from the same tools is within noise of the agents on service (96.7% to 98.9%).
- Fault type is where the agents differ from one call over a summary: 73.3% for the Sonnet agent
  against 56.7% single-shot (+16.7 points [7.8, 26.7]). Packet loss is almost never identified by
  any arm (0% to 6.7%); it is read as network delay.
- Cited evidence held for 97.6% of Sonnet agent answers, 90.4% for Haiku and 54.3% for Qwen3-235B,
  partly because of a strict exact-id rule (see error analysis).
- Declining when the evidence is gone is the weak point. On incidents where the root cause's own
  telemetry was replaced by its baseline, the Sonnet agent abstained in 32.2% of runs and Haiku in
  50.0%. BARO with an abstain threshold chosen on dev abstained in 50.0%: it beats the Sonnet agent
  (17.8 points [1.1, 34.4]), Qwen and both single-shot arms, and ties Haiku. When the agents did
  not abstain, they mostly named a caller of the masked service, which still shows the
  symptom.
- Every recorded agent run replays byte for byte from its trace with no model calls.

## Why this problem

Two teams describe this problem in their own words.

AWS DevOps Agent, on building its evaluation
([Karakus, "From AI agent prototype to product: Lessons from building AWS DevOps Agent"](https://aws.amazon.com/blogs/devops/from-ai-agent-prototype-to-product-lessons-from-building-aws-devops-agent/)):

> "Realistic and diverse scenarios are hard to author. Coming up with realistic applications and fault scenarios is difficult."

> "Key metrics that we keep track of are capability (pass@k – whether the agent passed at least once in k attempts), reliability (pass^k – how many times the agent passed across k attempts, e.g., 0.33 means passed 1 out of 3 times for k=3), latency, and token usage."

The same team's listing ([SDE, AWS DevOps Agent](https://www.amazon.jobs/en/jobs/10608183/software-development-engineer-aws-devops-agent)):

> "We're a team that cares about whether the agent is actually right, not just whether it sounds right, and we've built the eval infrastructure to tell the difference."

Apple, Private Cloud Compute ([Senior Software Engineer, Agentic Triage and Tooling](https://jobs.apple.com/en-us/details/200697851-3337/senior-software-engineer-agentic-triage-and-tooling)):

> "agentic AI triage, AI agents that investigate a bug report the way an engineer would (read it, gather the device logs and server telemetry it needs, and propose a root cause and an owner), with the checks that show when their conclusions can be trusted."

This repository uses public incidents so that nobody has to author scenarios, reports pass@3 and
pass^3, checks whether the stated evidence is real ("actually right, not just whether it sounds
right"), and measures abstention on cases where the evidence was deliberately removed.

## Architecture

![architecture](doc/architecture.svg)

Source: `doc/make_architecture.py` writes `doc/architecture.excalidraw`, rendered to SVG with the
portfolio's Excalidraw renderer. Design notes: [doc/system_design.md](doc/system_design.md). HTTP
API: [doc/api.md](doc/api.md).

## Incident explorer (UI)

`make serve`, then http://localhost:8000. For one incident, arm and repeat, the timeline shows
the z-score series of the key services around the fault injection, the agent's tool calls pinned
in order to the service and window each one queried, and the cited windows shaded (red dashed
when the evidence check rejected them). The side panel puts the verdict next to the benchmark
label and BARO's top three for the same telemetry. Below it are the result, abstention, cost and
error tables, drawn from `ui/data/`, which `bench/export_ui.py` writes from the results files.

![UI, light, 1440 px](doc/screenshots/ui-1440-light.png)

Dark theme and 390 px versions are in `doc/screenshots/`.

## Data and how the subset was chosen

| | |
|---|---|
| Source | RCAEval dataset on Hugging Face, `phamquiluan/RCAEval`, RE2-OB, revision pinned in `bench/download_data.py`; sha256 of every file in `bench/data_manifest.json` |
| Size | 361 files, about 0.9 GB |
| Cases | all 90 RE2-OB cases: 5 root-cause services x 6 fault types x 3 repetitions |
| Signals per case | about 60 metric columns (one per service and indicator, one row per second), service logs, distributed traces |
| Labels | root-cause service and fault type, from the case path as RCAEval defines them |
| Split | repetition 1 (30 cases) for writing prompts and choosing the BARO threshold; repetitions 2 and 3 (60 cases) for every reported number |
| Ablation set | the 30 repetition-2 test cases with the root cause masked (see below) |

Why RE2-OB: it is the RCAEval suite with all three signal types (RE1 has metrics only; Sock Shop
in RE2 has no traces), Online Boutique's gRPC services give a clean call graph, and 90 cases fit a
$15 budget at three repeats per arm. Why not OpenRCA: its telemetry is a separate download of
tens of gigabytes per system, and its labels are time ranges and components rather than an
injected fault type; it was not used.

Ablation (`src/rca_agent/ablation.py`): from the alarm onward, the root-cause service's metric
columns, its log lines, its spans and its callers' client spans to it are replaced by the same
service's own data from ten minutes earlier. Nothing is synthesised. Symptoms on other services
(the frontend's latency, callers' overall latency) remain. The correct output is to abstain;
naming any service is scored as wrong.

## Arms and baselines

| Arm | What it is |
|---|---|
| Agent, Claude Sonnet 5.5 | tool-use loop, at most 12 tool calls, prompt v2, model defaults, up to 4,000 output tokens per turn |
| Agent, Claude Haiku 5.5 | same loop and prompt |
| Agent, Haiku 5.5, no scan tool | same, with `scan_anomalies` removed (how much the ranking tool carries) |
| Agent, Qwen3-235B | same loop and prompt, open-weight model on Bedrock |
| Single-shot, Haiku 5.5 / Sonnet 5.5 | one call with a summary built from the same tools (top anomalies per modality, per-metric scores of the five highest-scoring services), same verdict format, cites the same kind of ids |
| BARO (RCAEval) | `RCAEval.e2e.baro.baro` on the case metrics prepared as RCAEval's `main.py` does |
| BARO + drop_extra | the same after RCAEval's own `drop_extra` preprocessing |
| Multi-source BARO | `RCAEval.e2e.baro.mmbaro` on metrics plus log-template counts and trace error and latency series built with RCAEval's `convert.derive` |
| BARO + abstain threshold | the best BARO configuration on dev, abstaining when its top score is below a threshold chosen on dev originals against dev ablations |

Why BARO is a fair baseline: it comes from the RCAEval authors themselves (FSE 2024), it is the
method the RCAEval README uses as its worked example and reproduces in its CI, it has a
multi-source version that reads metrics, logs and traces like the agent does, it sees the same
telemetry window, and it was run here rather than copied from the paper. Other RCAEval methods
(CIRCA, RCD and their multi-source versions) were not run. `drop_extra` is part of RCAEval's code, not a change made for this comparison. BARO
cannot abstain by design, so a thresholded variant is added for the abstention comparison.

Plain BARO is a weak baseline on this data, and the reason is worth stating. Run on the metrics
as RCAEval's `main.py` loads them, BARO ranks `redis_diskio` first on nearly every case: that
series really does jump at the injection time in every RE2-OB recording (a side effect of the
fault injection, not the fault), and its robust z-score is in the tens of thousands. RCAEval's
own `drop_extra` preprocessing removes `redis`, `frontend-external` and similar non-service
columns, and with it BARO's top-1 goes from 15.0% to 80.0%. All four configurations are reported
below; the one the comparisons use (multi-source BARO with `drop_extra`) was picked by top-1 on
the dev split, where it tied with metrics-only BARO with `drop_extra` at 86.7%. BARO does not
output a fault type, so its fault type is the indicator of its top-ranked metric (cpu, mem, disk,
socket; latency maps to delay), the way RCAEval scores its "root cause indicator".

## Results

Test split, 60 incidents, three runs per incident for each model arm except single-shot Sonnet (one run; budget) (BARO is deterministic and
runs once). Intervals are 95% bootstrap intervals over incidents. Top-1: the named service equals
the label; an abstention scores 0. Evidence holds: share of answered runs whose citations all
passed the check. Flip rate: share of recorded incidents where
the outcome (named service, or abstain) differs between the three runs; pass@3 and pass^3: the
service was right in at least one, and in all three, of the runs.

<!-- BEGIN:results -->
| Arm | Top-1 | Top-3 | Fault type | Evidence holds | Answered | Flip rate (k=3) | pass@3 | pass^3 |
|---|---|---|---|---|---|---|---|---|
| Agent, Claude Sonnet 5.5 | 100.0% [100.0, 100.0] | 100.0% [100.0, 100.0] | 73.3% [61.1, 83.9] | 97.6% [94.7, 99.6] | 100.0% | 0.0% | 100.0% | 100.0% |
| Agent, Claude Haiku 5.5 | 97.8% [95.0, 100.0] | 100.0% [100.0, 100.0] | 72.2% [61.1, 82.2] | 90.4% [85.6, 94.6] | 100.0% | 5.0% | 100.0% | 95.0% |
| Agent, Haiku 5.5, no scan tool | 79.4% [70.5, 86.7] | 82.2% [73.9, 89.4] | 57.2% [46.1, 67.8] | 90.8% [85.5, 95.4] | 83.3% | 23.3% | 91.7% | 68.3% |
| Agent, Qwen3-235B (open weights) | 86.1% [78.3, 92.8] | 96.1% [91.7, 99.4] | 53.3% [42.2, 65.0] | 54.3% [46.3, 62.7] | 99.4% | 18.3% | 93.3% | 76.7% |
| Single-shot, Sonnet 5.5 + summary | 96.7% [91.7, 100.0] | 98.3% [95.0, 100.0] | 56.7% [43.3, 70.0] | 83.7% [75.6, 90.7] | 98.3% | n/a | n/a | n/a |
| Single-shot, Haiku 5.5 + summary | 98.9% [96.7, 100.0] | 99.4% [98.3, 100.0] | 56.1% [44.4, 67.8] | 77.5% [69.7, 84.5] | 100.0% | 1.7% | 100.0% | 98.3% |
| BARO (RCAEval, metrics) (baseline) | 15.0% [6.7, 23.3] | 88.3% [80.0, 96.7] | 16.7% [8.3, 26.7] | 75.6% [65.6, 84.4] | 100.0% | n/a | n/a | n/a |
| BARO + drop_extra (baseline) | 80.0% [70.0, 90.0] | 90.0% [81.7, 96.7] | 28.3% [18.3, 40.0] | 96.7% [93.3, 100.0] | 100.0% | n/a | n/a | n/a |
| Multi-source BARO (RCAEval) (baseline) | 18.3% [10.0, 28.3] | 86.7% [78.3, 95.0] | 20.0% [10.0, 30.0] | 76.7% [67.8, 85.6] | 100.0% | n/a | n/a | n/a |
| Multi-source BARO + drop_extra (baseline) | 80.0% [70.0, 90.0] | 91.7% [85.0, 98.3] | 30.0% [18.3, 41.7] | 96.7% [93.3, 100.0] | 100.0% | n/a | n/a | n/a |
| Multi-source BARO + drop_extra + abstain threshold (baseline) | 80.0% [70.0, 90.0] | 90.0% [81.7, 96.7] | 28.3% [18.3, 40.0] | 100.0% [100.0, 100.0] | 96.7% | n/a | n/a | n/a |
<!-- END:results -->

Where the statistical baseline is as good or better:

- BARO costs nothing per incident and answers in 0.1 s (metrics only) or 7.0 s (multi-source) p50.
  The cheapest agent, Haiku 5.5, costs $0.0020 per run.
- Without the `scan_anomalies` tool (which ranks every series by robust z, close to what BARO does
  internally) the Haiku agent's top-1 falls from 97.8% to 79.4%, within noise of BARO
  (-0.6 points [-14.4, 12.8]), its top-3 is lower than BARO's (82.2% against 91.7%, within noise),
  and it abstains on 30 of 180 real incidents. Much of the agent's service accuracy comes from
  being handed a ranking.
- Qwen3-235B's top-1 (86.1%) is within noise of BARO's (+6.1 [-2.2, 14.5]).
- On delay faults BARO's fault type is right in 10 of 10 incidents; the Claude agents are at 93.3%
  to 96.7%.

Which differences are noise: Sonnet against Haiku on top-1 (+2.2 [0.0, 5.0]) and fault type
(+1.1 [-7.8, 10.0]); every agent against its single-shot counterpart on top-1; Haiku agent against
BARO with threshold on abstention. Sonnet's higher evidence validity over Haiku (+6.0 [1.3, 10.9])
is distinguishable but small. Sonnet's flip rate over three repeats is 0.0% and its pass^3 100%;
Haiku's are 5.0% and 95.0%; Qwen's 18.3% and 76.7%.

### Paired comparisons

Same incidents, per-incident mean over repeats, paired bootstrap. "Within noise" means the 95%
interval contains zero.

<!-- BEGIN:compare -->
| A minus B | Metric | Difference (pts) | 95% interval | Reading |
|---|---|---|---|---|
| Agent, Claude Haiku 5.5 minus Multi-source BARO + drop_extra | top1 | +17.8 | [7.2, 28.9] | Agent, Claude Haiku 5.5 higher |
| Agent, Claude Haiku 5.5 minus Multi-source BARO + drop_extra | top3 | +8.3 | [1.7, 15.0] | Agent, Claude Haiku 5.5 higher |
| Agent, Claude Haiku 5.5 minus Multi-source BARO + drop_extra | fault | +42.2 | [26.1, 57.2] | Agent, Claude Haiku 5.5 higher |
| Agent, Claude Haiku 5.5 minus Multi-source BARO + drop_extra + abstain threshold | abstained | -0.0 | [-18.9, 20.0] | within noise |
| Agent, Haiku 5.5, no scan tool minus Multi-source BARO + drop_extra | top1 | -0.6 | [-14.4, 12.8] | within noise |
| Agent, Haiku 5.5, no scan tool minus Multi-source BARO + drop_extra | top3 | -9.4 | [-21.1, 1.7] | within noise |
| Agent, Haiku 5.5, no scan tool minus Multi-source BARO + drop_extra | fault | +27.2 | [13.9, 41.1] | Agent, Haiku 5.5, no scan tool higher |
| Agent, Haiku 5.5, no scan tool minus Multi-source BARO + drop_extra + abstain threshold | abstained | +2.2 | [-11.1, 16.7] | within noise |
| Agent, Qwen3-235B (open weights) minus Multi-source BARO + drop_extra | top1 | +6.1 | [-2.2, 14.5] | within noise |
| Agent, Qwen3-235B (open weights) minus Multi-source BARO + drop_extra | top3 | +4.4 | [-0.6, 10.6] | within noise |
| Agent, Qwen3-235B (open weights) minus Multi-source BARO + drop_extra | fault | +23.3 | [9.4, 36.7] | Agent, Qwen3-235B (open weights) higher |
| Agent, Qwen3-235B (open weights) minus Multi-source BARO + drop_extra + abstain threshold | abstained | -42.2 | [-61.1, -24.4] | Multi-source BARO + drop_extra + abstain threshold higher |
| Agent, Claude Sonnet 5.5 minus Multi-source BARO + drop_extra | top1 | +20.0 | [10.0, 30.0] | Agent, Claude Sonnet 5.5 higher |
| Agent, Claude Sonnet 5.5 minus Multi-source BARO + drop_extra | top3 | +8.3 | [1.7, 15.0] | Agent, Claude Sonnet 5.5 higher |
| Agent, Claude Sonnet 5.5 minus Multi-source BARO + drop_extra | fault | +43.3 | [30.6, 56.1] | Agent, Claude Sonnet 5.5 higher |
| Agent, Claude Sonnet 5.5 minus Multi-source BARO + drop_extra + abstain threshold | abstained | -17.8 | [-34.4, -1.1] | Multi-source BARO + drop_extra + abstain threshold higher |
| Single-shot, Haiku 5.5 + summary minus Multi-source BARO + drop_extra | top1 | +18.9 | [10.0, 28.9] | Single-shot, Haiku 5.5 + summary higher |
| Single-shot, Haiku 5.5 + summary minus Multi-source BARO + drop_extra | top3 | +7.8 | [1.1, 15.0] | Single-shot, Haiku 5.5 + summary higher |
| Single-shot, Haiku 5.5 + summary minus Multi-source BARO + drop_extra | fault | +26.1 | [8.9, 43.3] | Single-shot, Haiku 5.5 + summary higher |
| Single-shot, Haiku 5.5 + summary minus Multi-source BARO + drop_extra + abstain threshold | abstained | -38.9 | [-56.7, -21.1] | Multi-source BARO + drop_extra + abstain threshold higher |
| Single-shot, Sonnet 5.5 + summary minus Multi-source BARO + drop_extra | top1 | +16.7 | [6.7, 28.3] | Single-shot, Sonnet 5.5 + summary higher |
| Single-shot, Sonnet 5.5 + summary minus Multi-source BARO + drop_extra | top3 | +6.7 | [0.0, 15.0] | within noise |
| Single-shot, Sonnet 5.5 + summary minus Multi-source BARO + drop_extra | fault | +26.7 | [13.3, 41.7] | Single-shot, Sonnet 5.5 + summary higher |
| Single-shot, Sonnet 5.5 + summary minus Multi-source BARO + drop_extra + abstain threshold | abstained | -40.0 | [-60.0, -23.3] | Multi-source BARO + drop_extra + abstain threshold higher |
| Agent, Claude Sonnet 5.5 minus Agent, Claude Haiku 5.5 | top1 | +2.2 | [0.0, 5.0] | within noise |
| Agent, Claude Sonnet 5.5 minus Agent, Claude Haiku 5.5 | fault | +1.1 | [-7.8, 10.0] | within noise |
| Agent, Claude Sonnet 5.5 minus Agent, Claude Haiku 5.5 | evidence_holds | +6.0 | [1.3, 10.9] | Agent, Claude Sonnet 5.5 higher |
| Agent, Claude Sonnet 5.5 minus Agent, Claude Haiku 5.5 | abstained | -17.8 | [-30.0, -6.7] | Agent, Claude Haiku 5.5 higher |
| Agent, Claude Sonnet 5.5 minus Single-shot, Sonnet 5.5 + summary | top1 | +3.3 | [0.0, 8.3] | within noise |
| Agent, Claude Sonnet 5.5 minus Single-shot, Sonnet 5.5 + summary | fault | +16.7 | [7.8, 26.7] | Agent, Claude Sonnet 5.5 higher |
| Agent, Claude Sonnet 5.5 minus Single-shot, Sonnet 5.5 + summary | evidence_holds | +10.0 | [4.2, 17.1] | Agent, Claude Sonnet 5.5 higher |
| Agent, Claude Sonnet 5.5 minus Single-shot, Sonnet 5.5 + summary | abstained | +22.2 | [5.6, 38.9] | Agent, Claude Sonnet 5.5 higher |
| Agent, Claude Haiku 5.5 minus Single-shot, Haiku 5.5 + summary | top1 | -1.1 | [-4.4, 2.2] | within noise |
| Agent, Claude Haiku 5.5 minus Single-shot, Haiku 5.5 + summary | fault | +16.1 | [8.9, 24.4] | Agent, Claude Haiku 5.5 higher |
| Agent, Claude Haiku 5.5 minus Single-shot, Haiku 5.5 + summary | evidence_holds | +7.3 | [0.4, 14.0] | Agent, Claude Haiku 5.5 higher |
| Agent, Claude Haiku 5.5 minus Single-shot, Haiku 5.5 + summary | abstained | +38.9 | [24.4, 53.3] | Agent, Claude Haiku 5.5 higher |
| Agent, Claude Haiku 5.5 minus Agent, Haiku 5.5, no scan tool | top1 | +18.3 | [11.1, 27.2] | Agent, Claude Haiku 5.5 higher |
| Agent, Claude Haiku 5.5 minus Agent, Haiku 5.5, no scan tool | fault | +15.0 | [5.6, 25.0] | Agent, Claude Haiku 5.5 higher |
| Agent, Claude Haiku 5.5 minus Agent, Haiku 5.5, no scan tool | evidence_holds | -0.5 | [-6.2, 5.5] | within noise |
| Agent, Claude Haiku 5.5 minus Agent, Haiku 5.5, no scan tool | abstained | -2.2 | [-13.3, 7.8] | within noise |
| Agent, Claude Sonnet 5.5 minus Agent, Qwen3-235B (open weights) | top1 | +13.9 | [7.2, 21.7] | Agent, Claude Sonnet 5.5 higher |
| Agent, Claude Sonnet 5.5 minus Agent, Qwen3-235B (open weights) | fault | +20.0 | [12.2, 28.3] | Agent, Claude Sonnet 5.5 higher |
| Agent, Claude Sonnet 5.5 minus Agent, Qwen3-235B (open weights) | evidence_holds | +37.9 | [29.8, 46.3] | Agent, Claude Sonnet 5.5 higher |
| Agent, Claude Sonnet 5.5 minus Agent, Qwen3-235B (open weights) | abstained | +24.4 | [6.7, 41.1] | Agent, Claude Sonnet 5.5 higher |
| Agent, Claude Haiku 5.5 minus Agent, Qwen3-235B (open weights) | top1 | +11.7 | [5.0, 18.9] | Agent, Claude Haiku 5.5 higher |
| Agent, Claude Haiku 5.5 minus Agent, Qwen3-235B (open weights) | fault | +18.9 | [9.4, 28.3] | Agent, Claude Haiku 5.5 higher |
| Agent, Claude Haiku 5.5 minus Agent, Qwen3-235B (open weights) | evidence_holds | +31.0 | [22.4, 39.5] | Agent, Claude Haiku 5.5 higher |
| Agent, Claude Haiku 5.5 minus Agent, Qwen3-235B (open weights) | abstained | +42.2 | [25.6, 57.8] | Agent, Claude Haiku 5.5 higher |
<!-- END:compare -->

### By fault type (top-1 / fault-type accuracy)

<!-- BEGIN:by_fault -->
| Fault | Agent, Claude Sonnet 5.5 | Agent, Claude Haiku 5.5 | Agent, Haiku 5.5, no scan tool | Agent, Qwen3-235B (open weights) | Single-shot, Sonnet 5.5 + summary | Single-shot, Haiku 5.5 + summary | Multi-source BARO + drop_extra |
|---|---|---|---|---|---|---|---|
| cpu | 100.0% / 70.0% | 100.0% / 96.7% | 76.7% / 66.7% | 76.7% / 60.0% | 90.0% / 70.0% | 100.0% / 73.3% | 70.0% / 10.0% |
| delay | 100.0% / 96.7% | 96.7% / 93.3% | 80.0% / 80.0% | 76.7% / 83.3% | 100.0% / 90.0% | 93.3% / 70.0% | 70.0% / 100.0% |
| disk | 100.0% / 100.0% | 100.0% / 100.0% | 73.3% / 60.0% | 100.0% / 83.3% | 90.0% / 60.0% | 100.0% / 76.7% | 90.0% / 0.0% |
| loss | 100.0% / 6.7% | 90.0% / 6.7% | 70.0% / 0.0% | 76.7% / 3.3% | 100.0% / 0.0% | 100.0% / 0.0% | 70.0% / 0.0% |
| mem | 100.0% / 96.7% | 100.0% / 60.0% | 90.0% / 76.7% | 90.0% / 60.0% | 100.0% / 80.0% | 100.0% / 43.3% | 100.0% / 70.0% |
| socket | 100.0% / 70.0% | 100.0% / 76.7% | 86.7% / 60.0% | 96.7% / 30.0% | 100.0% / 40.0% | 100.0% / 73.3% | 80.0% / 0.0% |
<!-- END:by_fault -->

## Abstention on masked incidents

<!-- BEGIN:abstention -->
| Arm | Abstained on masked | Named the masked service | Abstain precision | Abstain recall | Abstained on recorded |
|---|---|---|---|---|---|
| Agent, Claude Sonnet 5.5 | 32.2% [16.7, 47.8] | 0.0% | 100.0% [100.0, 100.0] | 32.2% [17.2, 48.9] | 0 of 180 |
| Agent, Claude Haiku 5.5 | 50.0% [34.4, 64.5] | 0.0% | 100.0% [100.0, 100.0] | 50.0% [34.4, 65.8] | 0 of 180 |
| Agent, Haiku 5.5, no scan tool | 52.2% [37.8, 67.8] | 0.0% | 61.0% [48.9, 73.1] | 52.2% [37.8, 66.7] | 30 of 180 |
| Agent, Qwen3-235B (open weights) | 7.8% [2.2, 16.7] | 1.1% | 87.5% [50.0, 100.0] | 7.8% [1.4, 16.1] | 1 of 180 |
| Single-shot, Sonnet 5.5 + summary | 10.0% [0.0, 23.3] | 10.0% | 100.0% [100.0, 100.0] | 10.0% [0.0, 22.2] | 0 of 60 |
| Single-shot, Haiku 5.5 + summary | 11.1% [3.3, 21.1] | 6.7% | 100.0% [100.0, 100.0] | 11.1% [3.1, 21.2] | 0 of 180 |
| BARO (RCAEval, metrics) (baseline) | 0.0% [0.0, 0.0] | 0.0% | n/a | 0.0% [0.0, 0.0] | 0 of 60 |
| BARO + drop_extra (baseline) | 0.0% [0.0, 0.0] | 6.7% | n/a | 0.0% [0.0, 0.0] | 0 of 60 |
| Multi-source BARO (RCAEval) (baseline) | 0.0% [0.0, 0.0] | 0.0% | n/a | 0.0% [0.0, 0.0] | 0 of 60 |
| Multi-source BARO + drop_extra (baseline) | 0.0% [0.0, 0.0] | 6.7% | n/a | 0.0% [0.0, 0.0] | 0 of 60 |
| Multi-source BARO + drop_extra + abstain threshold (baseline) | 50.0% [33.3, 66.7] | 0.0% | 88.2% [72.7, 100.0] | 50.0% [33.3, 67.7] | 2 of 60 |
<!-- END:abstention -->

What the agents did instead of abstaining: of the 61 Sonnet runs that named a service on a
masked incident, 53 named a service that calls the masked one on the call graph (for example `frontend` or
`checkoutservice` when `currencyservice` was masked), usually with evidence that passed the check on that
caller: its latency and its client spans really do rise. That answer is wrong by the benchmark's
label, and an engineer acting on it would page the wrong team, but it is a reasonable reading of
what is visible: the masking removes the root cause's own signals and leaves its callers'. The
prompt has a rule for exactly this ("if the callee shows nothing, abstain"), and Sonnet followed
it in 29 of 90 runs. Haiku followed it more often (50.0%), and the difference is distinguishable
(17.8 points [6.7, 30.0]).

Abstention cost nothing on real incidents for the Claude agents (0 of 180 recorded-incident runs
abstained), so their abstain precision is 100%. Their stated confidence does not separate right
from wrong on recorded incidents, because almost every answer is right; selective accuracy is
100% at every threshold for Sonnet.

The single-shot arms and the masked service: in 6 Haiku and 3 Sonnet single-shot runs the model
named the masked service itself. In the example checked, the summary reported a post-alarm
z-score of 39 for `emailservice_latency`, a near-constant series (baseline median 0.0046 s) where
one 15-second bucket of the replayed baseline crossed the threshold. The evidence check rejected
that citation ("only 0 of 40 post-alarm buckets beyond |z|>3") because it needs two buckets.

## Is the evidence check itself trustworthy?

The check calls a window anomalous when at least two post-alarm 15-second buckets have robust z
above 3 and differ from the baseline median by more than 10%. To measure how often that fires on
nothing, the ten pre-alarm minutes of every test case are split into a five-minute baseline and a
five-minute "after" window, both before the fault (`bench/checker_calibration.py`):

<!-- BEGIN:calibration -->
| Series | Fault-free window flagged (pseudo-alarm) | Real alarm, root-cause service | Real alarm, all services |
|---|---|---|---|
| metrics | 203 of 3825 (5.3%) | 229 of 347 (66.0%) | 845 of 3825 (22.1%) |
| traces | 559 of 6660 (8.4%) | 281 of 828 (33.9%) | 1563 of 6660 (23.5%) |
| logs | 70 of 2579 (2.7%) | 34 of 153 (22.2%) | 599 of 2579 (23.2%) |
<!-- END:calibration -->

So when the check says a cited window is anomalous, it is wrong about a fault-free window 2.7% to
8.4% of the time depending on the signal; trace statistics are the noisiest. "Evidence holds"
above is therefore an upper bound on evidence that reflects the fault, and the check's
false-negative rate (anomalous windows it rejects) is not measured.

## Replay and checkpoints

<!-- BEGIN:replay -->
| Arm | Runs replayed | Identical | Tool results matched | Replay p50 | Original run p50 | Model cost of replay |
|---|---|---|---|---|---|---|
| Agent, Claude Haiku 5.5 | 270 | 270 | 2441 of 2441 | 1.89 s | 10.9 s | $0 |
| Agent, Haiku 5.5, no scan tool | 270 | 270 | 3180 of 3180 | 1.38 s | 12.4 s | $0 |
| Agent, Qwen3-235B (open weights) | 270 | 270 | 3062 of 3062 | 4.46 s | 14.6 s | $0 |
| Agent, Claude Sonnet 5.5 | 270 | 270 | 1712 of 1712 | 1.25 s | 9.2 s | $0 |

| Fork experiment | Value |
|---|---|
| Arm | Agent, Claude Sonnet 5.5 |
| Failed runs forked at the checkpoint before the verdict | 20 |
| ... fixed by re-sampling only the verdict | 1 |
| ... of which recorded incidents (wrong service or fault type): forked / fixed | 10 / 1 |
| ... of which masked incidents (named a service): forked / now abstain | 10 / 0 |
| Passing runs forked (control) | 20 |
| ... still correct | 19 |
| Mean cost of a fork / of the original run | $0.022 / $0.026 |
| p50 wall time of a fork / of the original run | 5.8 s / 11.1 s |
| Spend | $0.892 |
<!-- END:replay -->

Replay determinism: every recorded agent run on the test split, fed its recorded model turns, made
the same tool calls, got byte-identical tool results and produced the same verdict and evidence
check. Tools are pure functions of the case files, with rounded and sorted output, so this is
expected; the measurement is there to catch regressions (a tool change that alters any result
shows up as a mismatch) and it costs no model calls. Replaying a run (loading the case and
re-executing its tools) takes a p50 of 1.3 to 4.5 s per arm, against 9.2 to 14.6 s for the
original run; replaying all 1,080 agent runs took about 8 minutes on a laptop.

The fork experiment answers a narrower question: for a failed run, was the evidence there and the
final decision wrong, or did the investigation go wrong? Re-sampling only the verdict turn, on the
same gathered evidence, fixed 1 of 20 failed Sonnet runs and left 19 of 20 passing runs correct.
So Sonnet's failures are stable decisions given what it gathered, not unlucky samples. A fork
costs about as much as the original run, because it re-sends the whole context with a cold cache,
but takes half the wall time.

## Cost and latency

Prices are list prices per million tokens recorded in `results.json` (Claude at Anthropic's list
price, which Bedrock matches for these models; Qwen3-235B from the Bedrock pricing page). Latency
is wall time per run including tool execution on a laptop, with 8 requests in flight.

<!-- BEGIN:cost -->
| Arm | Runs | Cost per run | Cost per correct top-1 | p50 latency | p95 latency | Mean tool calls | Total |
|---|---|---|---|---|---|---|---|
| Agent, Claude Sonnet 5.5 | 270 | $0.022 | $0.017 | 9.2 s | 17.9 s | 5.3 | $5.960 |
| Agent, Claude Haiku 5.5 | 270 | $0.0020 | $0.0017 | 10.9 s | 23.5 s | 7.9 | $0.543 |
| Agent, Haiku 5.5, no scan tool | 270 | $0.0028 | $0.0033 | 12.4 s | 17.1 s | 10.4 | $0.745 |
| Agent, Qwen3-235B (open weights) | 270 | $0.011 | $0.013 | 14.6 s | 22.3 s | 10.3 | $3.079 |
| Single-shot, Sonnet 5.5 + summary | 90 | $0.014 | $0.014 | 11.3 s | 18.9 s | 0.0 | $1.256 |
| Single-shot, Haiku 5.5 + summary | 270 | $0.0010 | $0.0010 | 14.7 s | 24.9 s | 0.0 | $0.278 |
| BARO (RCAEval, metrics) (baseline) | 90 | $0.0000 | $0.0000 | 0.1 s | 0.4 s | 0.0 | $0.0000 |
| BARO + drop_extra (baseline) | 90 | $0.0000 | $0.0000 | 0.1 s | 0.7 s | 0.0 | $0.0000 |
| Multi-source BARO (RCAEval) (baseline) | 90 | $0.0000 | $0.0000 | 7.2 s | 17.6 s | 0.0 | $0.0000 |
| Multi-source BARO + drop_extra (baseline) | 90 | $0.0000 | $0.0000 | 7.0 s | 15.7 s | 0.0 | $0.0000 |
| Multi-source BARO + drop_extra + abstain threshold (baseline) | 90 | $0.0000 | $0.0000 | 7.0 s | 15.7 s | 0.0 | $0.0000 |
<!-- END:cost -->

<!-- BEGIN:spend -->
| Item | USD |
|---|---|
| Bedrock, recorded runs (test and dev, all arms) | 11.99 |
| Bedrock, pilot and prompt-v1 dev runs | 0.41 |
| Bedrock, fork experiment | 0.89 |
| **Bedrock total** | **13.29** |
| Hugging Face Jobs | 0.00 |

| Model | Input | Output | Cache write | Cache read |
|---|---|---|---|---|
| `qwen.qwen3-235b-a22b-2507-v1:0` | 0.2266 | 0.9064 | 0.2266 | 0.2266 |
| `us.anthropic.claude-haiku-4-5-20251001-v1:0` | 1.0 | 5.0 | 1.25 | 0.1 |
| `us.anthropic.claude-haiku-5-5` | 0.1 | 0.5 | 0.125 | 0.01 |
| `us.anthropic.claude-sonnet-5-5` | 2.0 | 10.0 | 2.5 | 0.1 |
<!-- END:spend -->

Pilot: before any test run, five dev cases were run once on four arms; the per-run costs and the
resulting estimate of the test spend are in `bench/results/pilot_cost.json`. The estimate was $13.7 for the test split, against a
$15 cap, so single-shot Sonnet ran once per incident rather than three times. Actual spend for
everything, including the pilot, the prompt-v1 and v2 dev runs and the fork experiment, is in the
table above. Hugging Face Jobs were not used.

## Error analysis

Each failed test run gets one category by a rule on the trace (`bench/summarize.py`,
`categorise`). Up to three example traces per category, preferring different incidents, are
copied to `bench/traces/<category>/`.

| Category | Rule |
|---|---|
| right service wrong fault | named the labelled service, fault type differs from the label |
| blamed caller of root cause | named a service that calls the root cause (directly or not) on the case's call graph |
| blamed callee of root cause | named a service the root cause calls |
| blamed unrelated service | named a service with no call path to or from the root cause |
| abstained on real fault | abstained on a recorded (unmasked) incident |
| ablation named caller of masked | on a masked incident, named a service that calls the masked one |
| ablation named masked service | on a masked incident, named the masked service itself |
| ablation named other | on a masked incident, named any other service |
| no verdict | no valid `submit_verdict` within the turn limit, or an API error |

<!-- BEGIN:errors -->
| Category | Agent, Claude Haiku 5.5 | Agent, Haiku 5.5, no scan tool | Agent, Qwen3-235B (open weights) | Agent, Claude Sonnet 5.5 | Single-shot, Haiku 5.5 + summary | Single-shot, Sonnet 5.5 + summary | Example traces |
|---|---|---|---|---|---|---|---|
| ablation named caller of masked | 37 | 41 | 25 | 53 | 21 | 10 | [1](bench/traces/ablation_named_caller_of_masked/agent-sonnet-5.5__re2ob_currencyservice_cpu_2__mask_root_cause__r1.json), [2](bench/traces/ablation_named_caller_of_masked/agent-sonnet-5.5__re2ob_currencyservice_delay_2__mask_root_cause__r0.json), [3](bench/traces/ablation_named_caller_of_masked/agent-sonnet-5.5__re2ob_currencyservice_disk_2__mask_root_cause__r0.json) |
| ablation named masked service | 0 | 0 | 1 | 0 | 6 | 3 | [1](bench/traces/ablation_named_masked_service/agent-qwen3-235b__re2ob_checkoutservice_socket_2__mask_root_cause__r2.json), [2](bench/traces/ablation_named_masked_service/single-shot-sonnet-5.5__re2ob_checkoutservice_delay_2__mask_root_cause__r0.json), [3](bench/traces/ablation_named_masked_service/single-shot-sonnet-5.5__re2ob_emailservice_delay_2__mask_root_cause__r0.json) |
| ablation named other | 8 | 2 | 57 | 8 | 51 | 14 | [1](bench/traces/ablation_named_other/agent-sonnet-5.5__re2ob_checkoutservice_disk_2__mask_root_cause__r0.json), [2](bench/traces/ablation_named_other/agent-sonnet-5.5__re2ob_checkoutservice_loss_2__mask_root_cause__r2.json), [3](bench/traces/ablation_named_other/agent-sonnet-5.5__re2ob_checkoutservice_mem_2__mask_root_cause__r1.json) |
| abstained on real fault | 0 | 30 | 1 | 0 | 0 | 0 | [1](bench/traces/abstained_on_real_fault/agent-qwen3-235b__re2ob_emailservice_delay_3__r1.json), [2](bench/traces/abstained_on_real_fault/agent-haiku-5.5-noscan__re2ob_checkoutservice_cpu_2__r1.json), [3](bench/traces/abstained_on_real_fault/agent-haiku-5.5-noscan__re2ob_checkoutservice_cpu_3__r1.json) |
| blamed callee of root cause | 2 | 1 | 9 | 0 | 2 | 0 | [1](bench/traces/blamed_callee_of_root_cause/agent-haiku-5.5__re2ob_checkoutservice_loss_2__r2.json), [2](bench/traces/blamed_callee_of_root_cause/agent-haiku-5.5__re2ob_recommendationservice_delay_3__r1.json), [3](bench/traces/blamed_callee_of_root_cause/agent-qwen3-235b__re2ob_checkoutservice_delay_2__r0.json) |
| blamed caller of root cause | 2 | 4 | 2 | 0 | 0 | 0 | [1](bench/traces/blamed_caller_of_root_cause/agent-haiku-5.5__re2ob_productcatalogservice_loss_2__r0.json), [2](bench/traces/blamed_caller_of_root_cause/agent-qwen3-235b__re2ob_currencyservice_cpu_3__r1.json), [3](bench/traces/blamed_caller_of_root_cause/agent-qwen3-235b__re2ob_productcatalogservice_loss_3__r1.json) |
| blamed infrastructure noise | 0 | 0 | 1 | 0 | 0 | 0 | [1](bench/traces/blamed_infrastructure_noise/agent-qwen3-235b__re2ob_recommendationservice_delay_3__r2.json) |
| blamed unrelated service | 0 | 2 | 12 | 0 | 0 | 1 | [1](bench/traces/blamed_unrelated_service/agent-qwen3-235b__re2ob_checkoutservice_cpu_3__r1.json), [2](bench/traces/blamed_unrelated_service/agent-qwen3-235b__re2ob_currencyservice_cpu_2__r0.json), [3](bench/traces/blamed_unrelated_service/agent-qwen3-235b__re2ob_currencyservice_cpu_3__r0.json) |
| no verdict | 0 | 0 | 0 | 0 | 2 | 1 | [1](bench/traces/no_verdict/single-shot-haiku-5.5__re2ob_currencyservice_mem_2__mask_root_cause__r0.json), [2](bench/traces/no_verdict/single-shot-sonnet-5.5__re2ob_productcatalogservice_disk_2__r0.json) |
| right service wrong fault | 47 | 40 | 65 | 48 | 79 | 24 | [1](bench/traces/right_service_wrong_fault/agent-sonnet-5.5__re2ob_checkoutservice_loss_2__r0.json), [2](bench/traces/right_service_wrong_fault/agent-sonnet-5.5__re2ob_checkoutservice_loss_3__r0.json), [3](bench/traces/right_service_wrong_fault/agent-sonnet-5.5__re2ob_checkoutservice_mem_3__r2.json) |

| Evidence failure (answered runs) | Agent, Claude Haiku 5.5 | Agent, Haiku 5.5, no scan tool | Agent, Qwen3-235B (open weights) | Agent, Claude Sonnet 5.5 | Single-shot, Haiku 5.5 + summary | Single-shot, Sonnet 5.5 + summary | Example traces |
|---|---|---|---|---|---|---|---|
| cited id not returned by any tool | 3 | 0 | 48 | 0 | 0 | 0 | [1](bench/traces/evidence_cited_id_not_returned_by_any_tool/agent-haiku-5.5__re2ob_currencyservice_disk_2__r0.json), [2](bench/traces/evidence_cited_id_not_returned_by_any_tool/agent-haiku-5.5__re2ob_currencyservice_loss_3__r1.json), [3](bench/traces/evidence_cited_id_not_returned_by_any_tool/agent-haiku-5.5__re2ob_currencyservice_mem_2__mask_root_cause__r1.json) |
| cited series does not exist | 0 | 1 | 2 | 0 | 2 | 0 | [1](bench/traces/evidence_cited_series_does_not_exist/agent-qwen3-235b__re2ob_checkoutservice_loss_2__mask_root_cause__r1.json), [2](bench/traces/evidence_cited_series_does_not_exist/agent-qwen3-235b__re2ob_checkoutservice_mem_3__r2.json), [3](bench/traces/evidence_cited_series_does_not_exist/agent-haiku-5.5-noscan__re2ob_checkoutservice_delay_3__r0.json) |
| cited window not anomalous | 17 | 17 | 82 | 6 | 54 | 14 | [1](bench/traces/evidence_cited_window_not_anomalous/agent-sonnet-5.5__re2ob_currencyservice_cpu_2__r0.json), [2](bench/traces/evidence_cited_window_not_anomalous/agent-sonnet-5.5__re2ob_currencyservice_cpu_3__r0.json), [3](bench/traces/evidence_cited_window_not_anomalous/agent-sonnet-5.5__re2ob_currencyservice_mem_2__mask_root_cause__r1.json) |
<!-- END:errors -->

The largest category for every arm is the right service with the wrong fault type. Most of it is
two confusions that the telemetry makes hard: packet loss read as delay (the only visible effect
of loss in these recordings is slower calls), and socket or memory stress read as CPU stress
(in a dev incident examined, socket stress moved the container's CPU to a z-score of 272 and its
socket count to 31). Prompt v2 added guidance on the second one after the dev runs;
it moved Haiku's dev fault-type accuracy from 63.3% to 73.3%, on 30 dev incidents.

Qwen3-235B's failures are different in kind: it blamed services unrelated to the root cause
(12 runs), and abstained on masked incidents in only 7.8% of runs. Its 48 runs with a "cited id
not returned by any tool" are a strictness choice in the check as much as a model failure: all 68
such citations name a series a tool did return, with the window narrowed from `-600..600` to
`0..600`. A rule that accepted sub-windows of returned ids would pass them on provenance (they
would still need to be anomalous).

## Negative results

- Plain BARO on RCAEval's metrics scored 15.0% top-1 here, against 80.0% for the same method after
  RCAEval's own `drop_extra` step. The cause is `redis_diskio` (above). A baseline's result can
  depend on a preprocessing step that is easy to miss.
- The agents did not abstain reliably on masked incidents (Sonnet 32.2%). A statistical
  threshold on BARO's top score did as well as the best agent at no cost.
- Packet loss was identified as the fault type in at most 6.7% of runs by any arm.
- Prompt v2 lowered Haiku's dev top-1 from 100% to 93.3% while raising fault type and evidence
  validity; it was kept because the test numbers do not show the drop (97.8%), but the dev set is
  only 30 incidents.
- Re-sampling the final decision almost never fixes a failed run (1 of 20), so retry-on-failure
  at the verdict step would not help; the failures need different evidence or a different rule.
- Removing the ranking tool cost 18.3 points of top-1 and made the Haiku agent abstain on 30 real
  incidents; it used more calls (10.4 against 7.9 on average) and still often did not find the
  anomalous series.
- Qwen3-235B as an agent did poorly against this evidence check: 54.3% of its answers pass,
  partly because of the exact-id rule described under error analysis.

## Decisions and trade-offs

| Decision | Alternative | Why |
|---|---|---|
| Plain tool-use loop (`agent.py`, under 200 lines) | an agent framework | Every model turn and tool result has to be recorded byte for byte for replay and forking; owning the loop makes that trivial and keeps the trace format stable. |
| Evidence as ids returned by tools | free-text evidence judged by an LLM | An id can be checked by code: it exists, the agent saw it, and the window is anomalous. A judge would add its own error rate. |
| Robust z against the 10 pre-alarm minutes, plus a 10% material-change rule | the same z only | Without the 10% rule, near-constant series (health checks) flag on sub-millisecond jitter. Measured false-positive rate is reported above. |
| Masking with the service's own pre-alarm data | deleting the series | A deleted series is itself a signal ("checkoutservice stopped reporting"). Replaying its own baseline leaves no trace of the fault on that service. |
| Repetition 1 for prompts and thresholds, 2-3 for results | tune and report on all 90 | Prompt v2 was written after reading dev failures; reporting on the same cases would overstate it. |
| k = 3 for every model arm | k = 1 with more arms | Flip rate and pass^k need repeats; the budget allowed three for the main arms. |
| Tool list fixed for the whole run | drop all tools but the verdict when the budget is spent | Claude 5.5 binds thinking blocks to the request's tool list; changing it fails the request (14 of 30 masked dev runs did before the fix). |
| Prompt caching on system, tools and the last turn | no caching | Cuts input cost of the 5 to 12 turn loop: every turn re-sends the conversation, and cached prefixes are billed at the cache-read price. |
| BARO run from RCAEval's code with its own preprocessing variants | copy the paper's numbers | The paper's numbers are on its own preprocessing and window; running it here puts it on the same cases and window as the agent. |
| Synthetic case for CI | download data in CI | The tests must run offline and in seconds; the synthetic case exercises every tool, the check, the ablation and replay. |

## Reproduce

```bash
uv sync --all-extras
make test                 # ruff + pytest, offline (synthetic case)
make data                 # pinned download, checksums verified (about 0.9 GB)
make baselines            # BARO variants and checker calibration, no credentials
export AWS_PROFILE=portfolio AWS_REGION=us-west-2
make bench-pilot          # 5 dev cases on each model arm, for the cost estimate
make bench                # test split, k=3; resumes, each step has a budget stop
make summarize            # results.json, README tables, UI data
make serve                # http://localhost:8000
make traces               # unpack the recorded traces (needed for replay and /api/runs)
```

Seeds: bootstrap seed 20261211; the synthetic test case uses seed 7. Model sampling uses the
default temperature (Claude 5.5 rejects other values), which is why repeats differ.

## Related work in this portfolio

- `sre-incident-agent-mcp` and `pr-verify-incident-agent` investigate incidents too, but on
  scenarios the author wrote, with labels the author chose. This repository uses public benchmark
  telemetry with independent labels and compares against a published non-LLM method run on the
  same cases.
- RCAEval itself now ships an agent toolkit, an MCP server and a reference agent
  (`docs/AGENTS.md` in the RCAEval repository), with a small Sonnet result on 10 RE2-OB cases.
  This repository adds what that reference does not measure: a check that cited evidence is real
  and anomalous, an ablation set for abstention, repeat-run variance, and replay from recorded
  traces.

## Not verified or not done

- The Docker image and compose file were written but never built: Docker is not installed on the
  development machine.
- OpenRCA was not used (see the data section), so every number is from one system, Online
  Boutique, with injected faults. Real incidents with gradual onset, several concurrent faults or
  partial telemetry are not covered.
- No human grading. Correctness is the benchmark label; evidence validity is the rule in
  `evidence.py`, whose false-positive rate is measured above but whose false-negative rate is not.
- Other RCAEval methods (CIRCA, RCD, their multi-source versions) and RCAEval's own reference
  agent were not run.
- The live mode of `POST /api/investigate` was exercised by the benchmark code path
  (`run_agent` with `BedrockClient`), not through HTTP.
- Prices are list prices; the Bedrock bill for the account was not checked against the computed
  cost.

## Layout

```
src/rca_agent/   data.py (download layout, derivation, loading), tools.py, series.py (ids),
                 stats.py (anomaly rule), evidence.py, ablation.py, agent.py, single_shot.py,
                 baro_baseline.py, llm.py (Bedrock, replay and scripted clients), replay.py,
                 scoring.py, api.py
bench/           download_data.py, run_baselines.py, checker_calibration.py, run_bench.py,
                 run_replay.py, summarize.py, render_readme.py, export_ui.py, results/, traces/
tests/           unit/, integration/, synthetic.py (test fixture, never used for results)
ui/              index.html, app.js, styles.css, data/ (written by export_ui.py)
doc/             architecture (excalidraw, svg), api.md, system_design.md
```

MIT licence.
