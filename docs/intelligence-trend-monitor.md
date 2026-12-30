# V7.03 — Opt-in durable typed manual Watch

Existing normalized manual Watch and its CLI remain unchanged. The new
internal `PersistentWatchStore` uses the same preceding/recent comparison
arithmetic and the V6.04 safe local SQLite transaction/path helper, with a
separate schema/application ID and explicitly selected absolute database
path. It cannot migrate or overwrite legacy Watch, provider cache or history
databases. Construction and preview do not create or modify files.

```python
from mcp_trendpulse.intelligence_trend_monitor import MonitorRule, PersistentWatchStore

rule = MonitorRule.from_signal(original_m00_signal, window=4,
                              enter_growth_bps=3000, exit_growth_bps=1000,
                              minimum_current_count=20, cooldown_days=7,
                              max_age_days=3)
store = PersistentWatchStore(absolute_monitor_db)
saved = store.create(rule, permit_local_metadata=True,
                     rights_reference=reviewed_public_terms_url, retention_days=30)
preview = store.evaluate(saved["rule_id"], history_path=absolute_history_db)
recorded = store.evaluate(saved["rule_id"], history_path=absolute_history_db, record=True)
```

All policy and data selection are explicit: exact M13 series digest, original
raw-term digest, source, metric/unit and grain. Original count units only;
normalized 0–100 indices cannot carry thresholds across normalization batches,
so remain unsupported in this extension. No inferred cross-source equivalence.
Reuse two adjacent complete windows (2–12 periods each); all selected records
must be observed, aligned, closed before capture, nonconflicting and exact
safe counts. Use rational window means/threshold comparisons; a zero baseline
does not establish finite growth. Explicit freshness in UTC date labels.
No source/coverage authenticity or buying claim.

## Durable state transitions

Start armed; entry occurs when growth reaches the higher threshold and the
current mean meets the minimum. Trigger once locally, move active. A continuing
condition is not a new trigger. Rearm when growth reaches the lower exit
threshold or the current mean falls below minimum. Reentry is subject to
elapsed UTC cooldown from the last recorded trigger; expiry alone cannot
trigger without new evidence. Zero baseline, missing, partial, conflicting,
stale or incompatible data do not reset active/armed state. Evidence high-water
dates never move backward. Same complete period/value window recaptures are
duplicates; changed same-period windows require review, never a new trigger.
The caller selects the explicit history path each time; switching to an older or changed same-period history cannot reset the high-water mark. Full correction propagation across later windows belongs to V7.04.
Unavailable and no-data source receipts are shown at source-family level only,
not falsely matched to a particular rule. A valid measurement is not source
availability verification. Preview reports proposed state without consuming
cooldown; record explicitly under SQLite write lock at current local UTC
transaction anchor. No backdated durable operation. Identical current
semantic input does not append another decision. Metadata events are retained
for status changes and distinct evaluations, including abstentions.

## Budgets, rights and operational boundaries

One bounded read-only V6.04 source export per evaluation, zero provider
requests, zero retries, zero outbound actions. Existing 120-record export
and byte caps apply. 32 rules, 4096 events, at most 12 distinct recorded
evaluations per rule/UTC day, 16 MiB main database cap; budget exhaustion
fails without committing state changes. A rule has explicit caller-attested
local metadata retention rights, 1–90 days (default 30), no extension through
duplicate creation. Store only policy, timing, phase/status and fingerprints,
not source measurements, receipts or raw source content. Caller must verify
metadata retention rights and protect the private directory. Expired rules
cannot be evaluated or read; explicit prune_expired or delete removes rule
and events transactionally with secure_delete enabled. No guarantee of
secure erasure from backups/filesystem. The stored fingerprints are integrity
checks, not source authentication or tamper-proof audit signatures.

Polling design only: a future separately authorized local runner should
select explicit existing source adapters, enforce shared provider cache,
quotas and backoff (no hidden retry), collect into V6.04 with retention
permission, then evaluate the matching rules once. Plan and budget each
source before I/O, deduplicate identical source requests, preserve partial
failure receipts, and use an exclusive local runner lease. No scheduler,
polling, alert transport, credentials, background worker, new tool registration,
new dependencies or release change is implemented here. V7.04 adds
correction-aware digest previews; actual outbound delivery remains gated.
