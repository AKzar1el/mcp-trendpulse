"""Conservative process-local logging policy for dedicated MCP launchers."""

from __future__ import annotations

import logging
from contextlib import contextmanager
from collections.abc import Iterator


# Match complete namespace components, including child loggers created later.
# The SDK shared session also calls module-level logging.warning/debug/error,
# so root records must be treated conservatively in these dedicated processes.
_PRIVATE_NAMESPACES = (
    "root", "fastmcp", "mcp", "httpx", "httpcore", "urllib3", "requests",
    "gnews", "trendspy", "cloudscraper", "googlenewsdecoder", "newspaper",
    "uvicorn", "starlette", "anyio", "asyncio", "sse_starlette", "httpx_sse",
    "authlib", "jwt", "google.auth", "google.api_core", "google.cloud", "websockets",
)


@contextmanager
def transport_log_privacy() -> Iterator[None]:
    """Minimize selected dependency records before any logging handler sees them.

    Use only around a dedicated service process, not per request or at library
    import time. Do not rely on a root-logger filter: child loggers may own their
    handlers, and FastMCP can reconfigure its handlers after startup.
    """
    previous = logging.getLogRecordFactory()

    def private_record(name, level, fn, lno, msg, args, exc_info, func=None, sinfo=None, **kwargs):
        for namespace in _PRIVATE_NAMESPACES:
            if name == namespace or name.startswith(namespace + "."):
                # Never render an untrusted message, exception or stack trace.
                msg = f"Dependency diagnostic details withheld ({namespace})."
                args = ()
                exc_info = None
                sinfo = None
                break
        return previous(name, level, fn, lno, msg, args, exc_info, func, sinfo, **kwargs)

    logging.setLogRecordFactory(private_record)
    try:
        yield
    finally:
        if logging.getLogRecordFactory() is private_record:
            logging.setLogRecordFactory(previous)
