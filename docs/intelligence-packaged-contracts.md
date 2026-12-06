# V8.05a — Installed wheel contract gate

Package CI exports the existing universal lock with archive hashes, installs
its platform-selected runtime requirements into a fresh environment with
`uv pip sync --require-hashes`, installs the built wheel without resolving
dependencies, and runs `uv pip check`. The isolated interpreter must load
TrendPulse from site-packages, not the repository or caller PYTHONPATH.
The public V1/V2 wheel must exclude the source-only V3 pilot. Existing
distribution metadata security-floor assertions remain in effect.

Run `python -I scripts/verify_packaged_contracts.py` with that installed
wheel interpreter. The gate uses the installed pinned MCP SDK:

- CLI help and strict JSON doctor in a temporary configuration directory;
  doctor must not imply provider reachability.
- Real subprocess stdio initialize, ping, exact community (16) and
  intelligence (17) tool catalogs, unknown-tool rejection, and one V2
  plan-only operation that must report zero provider requests.
- Real loopback Uvicorn/ASGI Streamable HTTP initialize, ping, exact hosted
  (6) tool catalog, unknown-tool rejection, health, and no session ID.
- Canonical SHA-256 fingerprints of complete tool definitions, installed
  entry-point metadata, and negotiated protocol versions.

The test uses temporary paths, a narrow environment, disabled update
checks, an auth-disabled local fixture, and Python socket audit hooks to
deny external DNS/connect. This is not a native-code or operating-system
network sandbox. No live provider requests, production credentials,
remote deployment, paid service or public tool additions are intended.
The gate covers the installed package's project-owned contracts; it is
not MCP Inspector or official MCP conformance certification. It does not
exercise actual Clerk, external hosted ingress, all tool arguments,
client implementations, published artifacts or live data accuracy.
Hash-verified locked runtime installation does not establish byte-for-byte
reproducible wheel/sdist builds or pin every build-time dependency.
Official applicable scenarios, Inspector, build reproducibility and all
previous independent evaluation, source-rights and release gates remain
separate work under V8.05 and later checkpoints.
