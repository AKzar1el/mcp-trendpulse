"""Opt-in local stdio connector for the Google Trends BigQuery sandbox.

This is deliberately separate from the public and hosted TrendPulse servers.
The operator provides ADC and a project ID at launch, never in MCP tool input.
"""

from __future__ import annotations

import os
from functools import partial
from typing import Annotated, Any, Literal

import anyio
from fastmcp import FastMCP
from fastmcp.server.dependencies import get_http_request
from pydantic import Field

from mcp_trendpulse import bigquery_trends
from mcp_trendpulse._transport_log_privacy import transport_log_privacy

PROJECT_ENV = "TRENDPULSE_BIGQUERY_PROJECT_ID"


def create_server(project_id: str | None = None) -> FastMCP:
    """Build a separate operator-configured server; no credentials loaded here."""
    mcp = FastMCP(
        name="mcp-trendpulse-bigquery",
        instructions=(
            "Discover curated Google Trends public BigQuery Top 25 and Rising rankings. "
            "This local connector plans an offline SQL preview by default. Only execute=true "
            "with explicit user approval runs an independently verified billing-free sandbox "
            "query, subject to strict scan and daily limits. These ranks are not absolute "
            "search volumes, arbitrary keyword lookups, or keyword difficulty."
        ),
    )

    @mcp.tool(
        description=(
            "Get curated Google Trends public BigQuery top or rising ranks for a supported country "
            "and optional region/date. Default execute=false previews SQL offline. Set execute=true "
            "only on explicit user request, with the operator's configured no-billing sandbox. "
            "Never treat no data as zero demand or ranks as search volume or keyword difficulty."
        ),
        tags={"google", "trends", "bigquery", "local"},
        annotations={"readOnlyHint": True, "openWorldHint": True, "destructiveHint": False},
    )
    async def discover_bigquery_trends(
        country: Annotated[str, Field(description="Two-letter ISO country code.", pattern=r"^[A-Za-z]{2}$")],
        kind: Literal["top", "rising"] = "top",
        limit: Annotated[int, Field(ge=1, le=25)] = 10,
        snapshot_date: Annotated[str | None, Field(description="YYYY-MM-DD in the last 30 days.")] = None,
        region_code: Annotated[str | None, Field(description="International ISO 3166-2 subdivision.")] = None,
        dma_id: Annotated[str | None, Field(description="Three-digit US metro code.")] = None,
        execute: Annotated[bool, Field(description="Explicitly authorize one bounded sandbox execution.")] = False,
    ) -> dict[str, Any]:
        # Never make this operator credential path remotely callable, even if a
        # developer accidentally mounts this separate server in an HTTP app.
        try:
            get_http_request()
        except RuntimeError:
            pass
        else:
            return {
                "status": "unavailable", "reason": "local_stdio_only",
                "network_performed": False, "query_jobs_started": 0, "signals": [],
            }
        return await anyio.to_thread.run_sync(partial(
            bigquery_trends.discover_sandbox_trends,
            country=country, kind=kind, limit=limit, snapshot_date=snapshot_date,
            region_code=region_code, dma_id=dma_id, project_id=project_id, execute=execute,
        ))

    return mcp


def main() -> None:
    """Read operator configuration once and run only local stdio transport."""
    with transport_log_privacy():
        create_server(os.environ.get(PROJECT_ENV)).run(transport="stdio", show_banner=False)


if __name__ == "__main__":
    main()
