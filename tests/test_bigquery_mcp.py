"""The opt-in local BigQuery server reuses the bounded operator-only core."""

from __future__ import annotations

import pytest
from fastmcp import Client

from mcp_trendpulse import bigquery_mcp, bigquery_trends

TOOL = "discover_bigquery_trends"


async def test_separate_connector_has_no_credential_or_raw_sql_fields():
    async with Client(bigquery_mcp.create_server()) as client:
        tools = await client.list_tools()
    assert [tool.name for tool in tools] == [TOOL]
    assert set(tools[0].inputSchema["properties"]) == {
        "country", "kind", "limit", "snapshot_date", "region_code", "dma_id", "execute",
    }
    assert tools[0].inputSchema["properties"]["execute"]["default"] is False


async def test_preview_uses_no_google_credentials(monkeypatch):
    monkeypatch.setattr(bigquery_trends, "_google_client", lambda _: pytest.fail("preview reached Google"))
    async with Client(bigquery_mcp.create_server("free-sandbox-123")) as client:
        result = await client.call_tool(TOOL, {"country": "GB", "kind": "rising", "limit": 5})
    report = result.structured_content
    assert report["status"] == "planned"
    assert report["network_performed"] is False and report["query_jobs_started"] == 0
    assert "international_top_rising_terms" in report["sql"]


async def test_missing_project_refuses_execution_before_google(monkeypatch):
    monkeypatch.setattr(bigquery_trends, "_google_client", lambda _: pytest.fail("missing project reached Google"))
    async with Client(bigquery_mcp.create_server()) as client:
        result = await client.call_tool(TOOL, {"country": "US", "execute": True})
    assert result.structured_content["reason"] == "no_sandbox_project"
    assert result.structured_content["query_jobs_started"] == 0


async def test_operator_project_and_core_refusal_propagate(monkeypatch):
    calls = []

    def no_credentials(project_id):
        calls.append(project_id)
        raise bigquery_trends.SandboxUnavailable("no_sandbox_credentials")

    monkeypatch.setattr(bigquery_trends, "_google_client", no_credentials)
    async with Client(bigquery_mcp.create_server("free-sandbox-123")) as client:
        result = await client.call_tool(TOOL, {"country": "US", "execute": True})
    assert calls == ["free-sandbox-123"]
    assert result.structured_content["reason"] == "no_sandbox_credentials"
    assert result.structured_content["query_jobs_started"] == 0
    assert "free-sandbox-123" not in str(result.structured_content)


async def test_http_context_refuses_before_core(monkeypatch):
    monkeypatch.setattr(bigquery_mcp, "get_http_request", lambda: object())
    monkeypatch.setattr(bigquery_trends, "discover_sandbox_trends", lambda **_: pytest.fail("HTTP reached core"))
    async with Client(bigquery_mcp.create_server("free-sandbox-123")) as client:
        result = await client.call_tool(TOOL, {"country": "US", "execute": True})
    assert result.structured_content["reason"] == "local_stdio_only"
    assert result.structured_content["network_performed"] is False


def test_entrypoint_uses_stdio_and_disables_networked_banner(monkeypatch):
    seen = []

    class LocalServer:
        def run(self, **kwargs):
            seen.append(kwargs)

    def create(project_id):
        assert project_id == "free-sandbox-123"
        return LocalServer()

    monkeypatch.setenv(bigquery_mcp.PROJECT_ENV, "free-sandbox-123")
    monkeypatch.setattr(bigquery_mcp, "create_server", create)
    bigquery_mcp.main()
    assert seen == [{"transport": "stdio", "show_banner": False}]
