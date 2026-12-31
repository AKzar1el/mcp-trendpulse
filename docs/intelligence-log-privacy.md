# V8.04g — Application log minimization

An audit of the article pipeline identified diagnostic statements that
included raw publisher URLs (including query strings), caller-provided
keyword/location/site strings, article object representations and raw
exception messages. These are unnecessary for operational diagnosis and
can leak research intent or credentials embedded in URLs.

The affected application log statements now use fixed event text and,
where useful, bounded article indexes. Underlying return values, failure
receipts, provider classifications, fallback behavior, network admission
and timeout/size policies are unchanged. Existing article export logs
were already redacted under V8.04e. Tests inject a synthetic private
sentinel through each selected input/error path at DEBUG log level.

Community and hosted MCP middleware now explicitly disable request and
response payload logging and traceback inclusion in the SDK error
middleware. FastMCP documents these flags at
https://github.com/PrefectHQ/fastmcp/blob/main/docs/servers/middleware.mdx .
The error middleware's existing transformation behavior is retained.
Disabling tracebacks does not guarantee omission of exception messages
in the SDK's own logs. This slice does not change framework exception
mapping or globally suppress other libraries' diagnostics.

See [V8.04j transport log privacy](intelligence-transport-log-privacy.md) for the subsequent dedicated-launcher policy and its remaining boundaries.

This is targeted application-log minimization, not certification of every
SDK, transport, third-party library, hosted access log, tracing exporter,
process configuration or operator terminal output. Raw evidence in tool
responses or intentionally exported files is not redacted by this change.
The complete deployed log configuration and end-to-end redaction across
authenticated tenants still require separate review. No production changes,
network requests, new tool registration, paid services or dependencies.
