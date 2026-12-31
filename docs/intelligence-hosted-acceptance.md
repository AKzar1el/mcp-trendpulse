# V8.06 hosted acceptance

This gate is for a private, synthetic, zero-provider-cost acceptance
environment. It is not approval for public traffic or a substitute for
provider rights, independent evaluation, or production tenant testing.

## Reproduce

With the locked Python environment, run:

```text
python -I scripts/verify_hosted_acceptance.py
```

The Container workflow also builds the exact candidate image and runs
this script as the image's non-root user with Docker's `--network none`.
The test starts an ephemeral HTTPS issuer and DigestSEO control-plane
fixture on loopback. Ephemeral CA, TLS and JWT keys are deleted with
the fixture. TLS verification stays enabled. The actual JWTVerifier,
JWKS retrieval, OAuth protected-resource metadata, ASGI transport and
DigestSEO HTTPS client are exercised. Only the Trends provider is
synthetic. No external service, real user data or production credentials
are used. Local execution uses a Python socket guard; the container
test separately disables non-loopback networking at the runtime level.

## Acceptance criteria

- Six hosted tool names and stateless responses with no-store and
  request IDs; missing/invalid JWT, issuer, audience, scope, signature,
  expiry and duplicate Authorization rejected.
- Unexpected Host and Origin rejected; ambiguous configured auth URLs
  and reserved or ambiguous MCP paths fail configuration validation.
- Two concurrent identities with the same project ID receive only
  their own synthetic data. Reject project mismatch and access denial;
  no redirect follows a bearer token. A synthetic upstream 429 returns
  the bounded retryable result without retrying.
- Sixteen unknown signing keys do not trigger a JWKS refresh storm.
  A warm instance retains its cached key during an issuer outage.
  A new process during the outage fails closed; a fresh process after
  rotation accepts the new key and rejects the retired one.
- Captured child process logs contain no synthetic credential or
  private context sentinel. All replicas exit cooperatively.

## Results and limitations

The historical development-branch Windows run passed with three actual JWKS requests,
seven synthetic private-context requests and zero external provider requests.
Re-establish that receipt for each new candidate, including the installed image.
The pinned SSE library retains process-global shutdown state; the
harness therefore uses fresh processes instead of restarting Uvicorn
in an already stopped interpreter. This exercises the intended
one-process-per-container lifecycle. It does not certify same-process
embedded server restart.

The SDK retains fresh JWKS cache entries and throttles refreshes.
Cold rotation acceptance is not evidence of immediate revocation or
uninterrupted warm rotation. Production revocation latency and
issuer-specific rotation behavior must be assessed separately.
Tenant context isolation depends on the real DigestSEO control plane
enforcing ownership for every project request. The synthetic upstream
proves forwarding and response handling, not that control plane's
actual authorization or database isolation.

## Public release hold

No public deployment, registry submission or provider calls are
authorized by a passing synthetic test. [Issue #22](https://github.com/AKzar1el/mcp-trendpulse/issues/22)
requires a documented permitted Trends and news provider and a
capability mapping for all hosted tools. Real Clerk OAuth, actual
DigestSEO ownership enforcement, target ingress, egress, resource
limits, logging, cross-replica quota isolation, sustained load and
rollback remain environment-specific gates. The independent evidence
and human evaluation requirements in V8.01 and V8.02 are also open.
No release promotion until the actual evidence is reviewed and the
owner approves the exact candidate. Keep the free local core usable.
