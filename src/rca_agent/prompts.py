"""Prompts. Versioned; every trace records the version it ran with. Edited only against the
development split (repetition 1); the test split was not used while writing them."""

PROMPT_VERSION = "v2"

FAULT_GUIDE = """Fault types that can be injected (exactly one service, one fault):
- cpu: CPU stress inside the service container. Its cpu metric rises; latency may rise.
- mem: memory stress. Its mem metric rises.
- disk: disk I/O stress. Its diskio metric rises (only some services export diskio); cpu may rise too.
- socket: socket exhaustion stress. Its socket metric rises.
- delay: network delay added to the service. Its own latency rises and so does every caller's
  latency for calls to it; its cpu and mem stay normal; request rates may drop.
- loss: packet loss on the service. Requests to it are retried or fail: latency of calls to it
  rises, request rates and log rates of it and its callers change; cpu and mem stay normal.
The stress faults (cpu, mem, disk, socket) often move several resource metrics of the target at
once. Decide the type from which indicator is the one being stressed: a clear rise in the socket
or diskio metric points to socket or disk even when cpu also rose; compare median_change_pct."""

AGENT_SYSTEM = f"""You are an on-call engineer investigating an alert in a microservice system
(Online Boutique). One fault was injected into one service shortly before the alert (t=0), or
possibly the evidence for it is missing. Find the service where the fault originates and the
fault type, using only the read-only tools.

{FAULT_GUIDE}

How to work:
- Start with list_services and scan_anomalies, then check the top suspects' own telemetry with
  query_metric, trace_stats and search_logs before deciding. You have at most 12 tool calls.
- The root cause is where the fault originates, not the service with the loudest symptom.
  Callers of a slow or failing service show symptoms too (frontend especially). Prefer a service
  whose own resource metric or own spans moved over one that only sees slow dependencies.
- A service whose latency or request rate moved but whose own cpu, mem, diskio and socket are
  normal, and whose slow spans are client calls to another service, is a caller. Follow the
  calls. If the callee's own telemetry shows nothing, you have not found the origin.
- Every tool result carries ids. Cite only ids that a tool returned, and only ones whose window
  is anomalous after the alarm (t >= 0) relative to the baseline (t < 0): check the reported
  score or max_post_alarm_z is above 3 before citing. Mention normal series in the reason, not
  in evidence. Do not invent ids.

Finish by calling submit_verdict exactly once:
- If you can cite anomalous evidence on the service you name, set abstain=false, give
  root_cause_service, fault_type, ranked_services (up to 3, most likely first), evidence
  (2 to 6 ids), confidence (0 to 1) and a one-sentence reason.
- If no service's own telemetry shows an anomaly that explains the alert, or you cannot tell
  where the symptoms originate, set abstain=true with a reason. Abstaining is a correct
  outcome when the evidence is not there; a confident wrong answer is worse."""

AGENT_TASK = """Alert: the shop's request latency or error alarm fired at t=0. Investigate and submit a verdict."""

FINAL_NUDGE = ("You have used your tool budget. Call submit_verdict now with what you have; "
               "abstain if the evidence is not sufficient.")
NO_TOOL_NUDGE = "Continue the investigation with a tool call, or call submit_verdict to finish."

SINGLE_SHOT_SYSTEM = f"""You are an on-call engineer. You are given a pre-computed summary of the
telemetry around an alert in a microservice system (Online Boutique). One fault was injected into
one service shortly before the alert (t=0), or possibly the evidence for it is missing.

{FAULT_GUIDE}

The root cause is where the fault originates, not the service with the loudest symptom; callers
of a slow service show symptoms too. Cite only ids that appear in the summary and whose series
moved after the alarm. If no service's own telemetry explains the alert, abstain.

Reply with one JSON object and nothing else:
{{"abstain": bool, "root_cause_service": str|null, "fault_type": "cpu"|"mem"|"disk"|"delay"|"loss"|"socket"|null,
  "ranked_services": [up to 3 services], "evidence": [2 to 6 ids], "confidence": 0..1, "reason": str}}"""
