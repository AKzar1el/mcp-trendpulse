# V8.05b — Official MCP conformance and Inspector

This manual, Windows x64 development-only gate tests the installed public
wheel using the official MCP conformance runner and Inspector. It is not
an SDK certification or a full specification conformance claim.

## Reproduce

Use an isolated installed-wheel environment as described in
[V8.05a](intelligence-packaged-contracts.md). In a fresh ignored build
directory, copy the two JSON files in `tools/mcp-conformance/`. Run
`npm ci --ignore-scripts --no-audit --no-fund` in that directory. The lock
includes the official runner 0.1.16, Inspector 2.18.0, and a portable
Node 22.23.4 Windows x64 binary. This avoids changing system Node; no
new Python or public runtime dependency. The toolchain is excluded from
the public source distribution. Run the script with the wheel interpreter:

```text
python -I scripts/run_official_mcp_checks.py --toolchain build/official-tools --output build/official-results
```

The script requires a fresh output directory and checks the exact
development lock and top-level package integrities. It starts a
temporary, authentication-disabled loopback hosted server, installs the
Python socket audit guard from V8.05a, discovers advertised capabilities,
and invokes the official server runner once per selected scenario.
Inspector uses legacy protocol negotiation, strict schema checking and
noninteractive stored-auth-only mode. There are no production
credentials, deliberate live provider calls or external service targets.
The Python guard is not an OS/native/Node network sandbox.

## Historical checkpoint (before the V8 migration)

The original Windows Python 3.13.5 receipt negotiated MCP 2025-11-25. This is not a result for the migrated branch; rerun the gate against the current exact wheel. Official runner
0.1.16: initialization, ping, tools/list, DNS rebinding (two checks),
logging/setLevel, resources/list and prompts/list all passed (7 scenarios,
8 checks). No expected-failure baseline used. Inspector 2.18.0: all three
strict-mode processes exit 0; community 16, intelligence 17 and hosted 6
tool definitions; no error-severity schema findings. Current expected counts are 16, 19 and 6 respectively. One historical warning:
`intelligence_analyze_job_postings.public_board_json` accepts unconstrained
array items. The existing offline normalizer deliberately skips
non-object entries; narrowing this input type would break that tolerance.
Preserve the warning rather than silently change the contract.
The isolated npm audit reported zero known vulnerabilities at the time.

Official runner result files and Inspector JSON/stderr are retained in
the selected ignored output directory. The summary records the npm lock
fingerprint and exit statuses. Feature-specific fixture tools (audio,
images, embedded resources, progress/sampling/elicitation, test resource
and prompt contents, completion, SSE reconnection and multiple streams)
are not included. Hosted HTTP is intentionally stateless. The official
suite is primarily SDK-oriented; the chosen scenarios are applicable
generic protocol tests, not evidence for every advertised optional
operation. No actual hosted authentication, external proxy or provider
acceptance, public release, or independent certification is asserted.

Upstream references:
- https://github.com/modelcontextprotocol/conformance
- https://github.com/modelcontextprotocol/inspector
- https://github.com/modelcontextprotocol/inspector/blob/main/clients/cli/README.md
