"""Dedicated hosted launcher with the transport logging privacy policy."""

from __future__ import annotations

import argparse

import uvicorn

from mcp_trendpulse._transport_log_privacy import transport_log_privacy


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8000)
    args = parser.parse_args()
    with transport_log_privacy():
        # The default access formatter consumes raw request targets and expects
        # a specific argument tuple. Disable it instead of rewriting that tuple.
        # Disable color_message formatting, which can bypass LogRecord.msg.
        uvicorn.run(
            "mcp_trendpulse.asgi:app", host=args.host, port=args.port,
            workers=1, access_log=False, use_colors=False,
        )


if __name__ == "__main__":
    main()
