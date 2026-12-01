# V7.05 — Bounded research and forecast workflow

The internal synchronous `run_research_workflow` composes existing V6.01
source planning/collection, V6.07 validation and V7.01/V7.02 forecast
preview/evaluation. Default is local/plan-only. No scheduler, new tool,
paid inference, automatic source selection, autonomous query expansion,
background operation, automatic ingestion or alert delivery.

```python
from mcp_trendpulse.intelligence_trend_workflow import ResearchBudget, run_research_workflow

report = run_research_workflow(
    requests=explicit_typed_signal_requests,
    imported_signals=permitted_original_signals,
    history_path=absolute_history_path,
    forecast_target=explicit_forecast_target,
    # Optional: calibration_origins=earlier_origins, evaluation_origins=later_origins
    budget=ResearchBudget(max_provider_requests=0, max_seconds=30),
)
```

With explicit `execute=True` and positive request budget, only the
selected existing Wikimedia, HN, npm, PyPI or Stack Exchange adapters
can execute. V6 preflight validates all selected requests, combined
capacity and supplied context; V6 validation checks supplied news before
provider I/O. No explicit historical cutoff with live collection.
Local history validation, forecast and optional evaluation use the fixed
initial UTC cutoff. Original live receipts and signal origins are
preserved in the canonical V6 report; its integrated validation follows
at completion if time allows. No newly collected signals or caller
imports become historical training data. History, forecasts and optional
evaluation stay read-only; retention is a separate explicit operation.

## Stopping policy and budgets

- Zero requests by default; explicit ceiling 1–5 for live work, max four
  distinct source adapters per V6 call. Canonical source order. Before
  dispatch reserve capacity for the entire source's maximum (Wikimedia
  two, others one); do not start an unaffordable source. Actual started
  transport calls consume the run ceiling; existing provider quotas can
  conservatively reserve more. No quota refund or alternate cache.
- A monotonic elapsed budget 1–120 seconds (default 30) gates the start
  of every later stage, adapter dispatch and individual provider GET
  via existing fetcher injection. Preserve the completed in-flight
  operation, including provider backoff or failure, then stop new work.
  **Not a hard wall-clock timeout**: existing synchronous transport
  connect/read inactivity timeouts (5/12 s), DNS, stream reads, local
  SQLite and bounded CPU stages may overrun; no background thread/process
  or forced termination. Report elapsed time and deadline status.
- Optional stopping target counts complete observed source receipts with
  signals, not population coverage, corroboration or evidence adequacy.
  Unknown adapter accounting stops further dispatch; provider failures
  remain explicit and independent authorized sources may proceed when
  budget permits. No retries, fallback, paid APIs or Google Trends quota
  changes. Local guard-denied calls are distinguished from legacy
  adapter attempts and actual transport starts; no fake success receipt.
- Always preserve the explicit plan, canonical source receipt projection
  and operation accounting, including planned-but-not-started sources.
  Partial output when local history is missing, a source fails, an
  output/stage budget is exceeded, or deadline stops work. If final live
  synthesis fails, completed projected receipts and accepted signal rows
  remain separately recoverable with original request IDs; the fragment
  is not a canonical validation report. Unknown accounting is explicit.
  Preflight
  invalid caller inputs fail closed before any live I/O. Original
  investigation/validation/forecast/evaluation status and uncertainty
  remain in each retained stage. No automatic decision or best model.
- Aggregate stage details capped at 3 MiB (existing stage-specific bounds
  remain); complete report cap 4 MiB. Omitted payloads carry stage ID,
  status and byte count. Results are not silently truncated into valid
  reports. Use narrower explicit source selection if details are omitted.
  Original source receipts, stage status and request counters remain.
  `format_research_workflow_markdown` produces an escaped summary.

No independent live-provider acceptance, held-out predictive superiority,
calibrated coverage, verified demand or causal conclusions follow from the
workflow. The source-count stop and deadline defaults are design policy,
not empirical optimization. Existing retention rights, source limitations
and V8 release gates remain in force.
