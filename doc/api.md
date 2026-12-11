# HTTP API

`uv run uvicorn rca_agent.api:app --port 8000` (or `make serve`). The UI is served at `/`.
Everything except `mode: "live"` works offline from the downloaded cases (`make data`) and the
recorded traces in `bench/results/raw/`.

Cases are named as in the dataset manifest, for example `re2ob_checkoutservice_cpu_2`. A
`variant` is `original` (as recorded) or `mask_root_cause` (the ablation: the root-cause
service's post-alarm telemetry replaced by its own pre-alarm telemetry).

## `GET /health`

```json
{"status": "ok", "cases": 90, "live_enabled": false}
```

## `GET /api/cases`

The 90 cases with label and split.

```json
[{"case": "re2ob_checkoutservice_cpu_1", "service": "checkoutservice", "fault": "cpu", "repetition": 1, "split": "dev"}]
```

## `GET /api/tools`

The tool specifications given to the model (name, description, JSON input schema).

## `POST /api/tools/call`

Runs one read-only tool on one case. `submit_verdict` is refused with 422.

```json
{"case": "re2ob_checkoutservice_cpu_2", "variant": "original",
 "name": "query_metric", "args": {"service": "checkoutservice", "indicator": "cpu", "start": -300, "end": 600}}
```

Response: `{"result": {...}, "returned_ids": ["metric:checkoutservice_cpu@-300..600"]}`. Tool
errors (unknown service, bad window) come back inside `result.error`, as the agent sees them.

Evidence ids:

| Form | Meaning |
|---|---|
| `metric:<service>_<indicator>@a..b` | one metric column, window [a, b) seconds from the alarm |
| `log:<service>:<template id>@a..b` | count of one log template per 15 s bucket |
| `trace:<service>\|op<k>\|<p90, err or rate>@a..b` | one operation of a service (alias from `trace_stats`) |
| `line:L<n>` | one log line (context only) |
| `graph:<caller>-><callee>` | one call-graph edge (context only, not anomaly evidence) |

## `POST /api/evidence/check`

Applies the evidence rule to a list of ids. Here no tool-provenance requirement applies (that part
of the check needs a run's `returned_ids`).

```json
{"case": "re2ob_checkoutservice_cpu_2", "evidence": ["metric:checkoutservice_cpu@0..600"], "service": "checkoutservice"}
```

Response: `{"holds": true, "cites_anomaly": true, "on_named_service": true, "reason": "...", "items": [{"id": "...", "exists": true, "anomalous": true, "max_abs_z": 271.9, "reason": "...", "ok": true}]}`.

## `GET /api/runs/{arm}/{case}?variant=original&repeat=0`

The full recorded trace of one run: every model turn as returned by Bedrock, every tool call with
its result, the verdict, the evidence check, token usage, cost and timings. 404 when that run was
not recorded.

## `POST /api/investigate`

```json
{"case": "re2ob_checkoutservice_cpu_2", "variant": "original", "arm": "agent-sonnet-5.5", "repeat": 0, "mode": "replay"}
```

- `mode: "replay"` re-runs the recorded run with its recorded model turns and the live tools and
  returns `{"trace": ..., "replay": {"identical": true, "tool_results": {"matched": 9, "recorded": 9, "replayed": 9}, ...}}`.
  No model call, no credentials.
- `mode: "live"` runs a new investigation on Bedrock with `model`. Disabled unless the server was
  started with `RCA_ALLOW_LIVE=1`, and then it needs AWS credentials with Bedrock access.
