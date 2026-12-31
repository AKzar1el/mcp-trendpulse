# Bounded adaptive research

The default hunter keeps five results per source and the original source selection. Optional depth (1–10) and relevance-first ordering preserve source limits, cap the per-topic sample at 40 and distinguish provider labels from dated title-matched observations. A local quota rejection is not evidence that a provider or topic has no activity.

`adaptive_hunt` is an explicit opt-in research function. Planning never fetches or creates a history file. Execution is capped at three passes and 15 request slots, including cached or unavailable calls. Only distinct strategies for healthy, weakly covered sources are attempted. It stops on no novelty, exhausted budget or unavailable sources. An interrupted attempt is charged before the call and never silently replayed.

Optional checkpointing requires an opaque session identifier and a trusted local directory. It stores only bounded hashes, counts and statuses, not raw query text, source titles, records or credentials. Hashes are not anonymity or encryption: keep the file and backups private. Up to 128 sessions and 10 versions per session are retained; a new session fails closed when capacity is reached. No other session is automatically deleted. This is a local-only feature, not a hosted tenant-isolation mechanism or a scheduler.

Results describe collected previews, not population coverage or confirmed buyer intent. No paid provider or automatic network execution is introduced.

Use `mcp-trendpulse-cli intelligence adaptive-hunt --topic "battery recycling" --source openalex` for offline planning. Only the local CLI exposes optional session checkpointing; the optional MCP `intelligence_hunt_current` supports depth and adaptive passes without session history.
