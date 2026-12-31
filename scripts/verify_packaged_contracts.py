"""Exercise the installed public wheel through the pinned MCP SDK, offline.

Run with the wheel-smoke interpreter in isolated mode (-I). This is a
project-owned contract gate, not the official MCP conformance suite.
"""
from __future__ import annotations

import asyncio
import hashlib
import importlib.metadata
import importlib.util
import ipaddress
import json
import os
import socket
import subprocess
import sys
import sysconfig
import tempfile
from datetime import timedelta
from pathlib import Path
from unittest.mock import patch

import httpx
import uvicorn
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from mcp.client.streamable_http import streamable_http_client
from mcp.shared.exceptions import McpError


COMMUNITY = frozenset("""
get_news_by_keyword get_news_by_location get_news_by_topic get_top_news
get_trending_terms get_trends get_growth get_ranked_trends get_top_trends
get_news_by_site get_article_content get_interest_by_region get_related_queries
get_related_topics get_suggestions get_categories
""".split())
INTELLIGENCE = frozenset("""
intelligence_source_catalog intelligence_plan intelligence_collect
intelligence_analyze_job_postings intelligence_provider_settings intelligence_provider_setup
intelligence_observe_source_snapshots intelligence_discover_current intelligence_hunt_current
intelligence_opportunity_lanes intelligence_evaluate_opportunities intelligence_walk_forward_backtest
intelligence_dependency_graph intelligence_repository_scorecard intelligence_repository_star_history
intelligence_release_lifecycle intelligence_hf_catalog
intelligence_review_devpost_candidates intelligence_validate_concept
""".split())
HOSTED = frozenset("""
discover_trends analyze_keyword_trend compare_keyword_trends discover_related_demand
get_trend_context find_seo_opportunities
""".split())
TIMEOUT = 120


def install_egress_guard():
    """Block non-loopback Python socket resolution/connect, not an OS sandbox."""
    def check(host):
        if host is None or host in ("localhost", b"localhost"):
            return
        try:
            local = ipaddress.ip_address(host.decode("ascii") if isinstance(host, bytes) else host).is_loopback
        except (ValueError, TypeError, UnicodeError):
            local = False
        if not local:
            raise RuntimeError("External socket access forbidden by packaged contract gate")

    def audit(event, args):
        if event in ("socket.getaddrinfo", "socket.gethostbyname", "socket.gethostbyaddr"):
            check(args[0])
        elif event == "socket.connect":
            address = args[1]
            if not isinstance(address, tuple):
                raise RuntimeError("Non-IP socket access forbidden by packaged contract gate")
            check(address[0])
        elif event == "socket.getnameinfo":
            check(args[0][0])

    sys.addaudithook(audit)


def clean_environment(root):
    allowed = {"PATH", "SYSTEMROOT", "WINDIR", "COMSPEC", "PATHEXT", "SYSTEMDRIVE", "LD_LIBRARY_PATH"}
    env = {k: v for k, v in os.environ.items() if k.upper() in allowed}
    for key in ("HOME", "USERPROFILE", "APPDATA", "LOCALAPPDATA", "TEMP", "TMP", "TMPDIR"):
        env[key] = str(root)
    env.update({
        "FASTMCP_CHECK_FOR_UPDATES": "off",
        "TRENDPULSE_AUTH_MODE": "disabled",
        "TRENDPULSE_INTEL_CACHE_DIR": str(root / "cache"),
        "TRENDPULSE_SHARED_STATE_DIR": "",
    })
    return env


def module_command(module, *args):
    # -I prevents a source checkout or caller PYTHONPATH from shadowing the wheel.
    # The test bootstrap installs the same socket guard before server imports.
    bootstrap = (
        "import runpy,sys;"
        "guard=runpy.run_path(sys.argv[1])['install_egress_guard'];guard();"
        "module=sys.argv[2];sys.argv=[module,*sys.argv[3:]];"
        "runpy.run_module(module,run_name='__main__',alter_sys=True)"
    )
    return [sys.executable, "-I", "-c", bootstrap, str(Path(__file__).resolve()), module, *args]


def catalog_summary(tools, expected):
    rows = sorted(
        [tool.model_dump(mode="json", by_alias=True, exclude_none=True) for tool in tools],
        key=lambda tool: tool["name"],
    )
    assert len(rows) == len(expected) and {row["name"] for row in rows} == expected
    assert all(row["inputSchema"].get("type") == "object" for row in rows)
    return {
        "tool_count": len(rows),
        "catalog_sha256": hashlib.sha256(
            json.dumps(rows, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
        ).hexdigest(),
    }


async def probe(session, expected, *, plan=False):
    initialized = await session.initialize()
    await session.send_ping()
    tools = await session.list_tools()
    assert tools.nextCursor is None
    summary = catalog_summary(tools.tools, expected)
    try:
        missing = await session.call_tool("synthetic_nonexistent_contract_tool", {})
    except McpError as exc:
        assert exc.error.code < 0
    else:
        assert missing.isError
    if plan:
        result = await session.call_tool("intelligence_dependency_graph", {
            "ecosystem": "npm", "package": "is-odd", "version": "3.0.1", "execute": False,
        })
        assert not result.isError
        data = result.structuredContent
        if data is None:
            assert len(result.content) == 1 and result.content[0].type == "text"
            data = json.loads(result.content[0].text)
        if "status" not in data:
            data = data["result"]
        assert data["status"] == "planned"
        assert data["requests_attempted"] == 0 and data["network_performed"] is False
        summary["plan_only_no_provider_work"] = True
    await session.send_ping()
    return {**summary, "protocol": initialized.protocolVersion, "unknown_tool_rejected": True}


async def stdio_probe(root, env, module, expected, *, plan=False):
    command = module_command(module)
    launch = StdioServerParameters(command=command[0], args=command[1:], cwd=str(root), env=env)
    async with stdio_client(launch) as (read, write):
        async with ClientSession(read, write, read_timeout_seconds=timedelta(seconds=TIMEOUT)) as session:
            return await probe(session, expected, plan=plan)


async def hosted_probe():
    from mcp_trendpulse._transport_log_privacy import transport_log_privacy
    from mcp_trendpulse.asgi import app

    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen(128)
        port = listener.getsockname()[1]
        server = uvicorn.Server(uvicorn.Config(
            app, host="127.0.0.1", port=port, http="h11", access_log=False, use_colors=False, log_level="warning",
        ))
        with transport_log_privacy():
            task = asyncio.create_task(server.serve(sockets=[listener]))
            try:
                async with asyncio.timeout(30):
                    while not server.started:
                        if task.done():
                            await task
                            raise AssertionError("Hosted server exited before readiness")
                        await asyncio.sleep(0.05)
                url = f"http://127.0.0.1:{port}"
                async with httpx.AsyncClient(trust_env=False, timeout=30) as client:
                    assert (await client.get(url + "/health")).status_code == 200
                    async with streamable_http_client(
                        url + "/mcp", http_client=client, terminate_on_close=False,
                    ) as (read, write, session_id):
                        async with ClientSession(
                            read, write, read_timeout_seconds=timedelta(seconds=TIMEOUT),
                        ) as session:
                            result = await probe(session, HOSTED)
                            assert session_id() is None
                    return {**result, "stateless": True, "loopback_http": True}
            finally:
                server.should_exit = True
                await asyncio.wait_for(task, timeout=15)


async def run(root, env):
    help_result = subprocess.run(
        module_command("mcp_trendpulse.cli", "--help"), cwd=root, env=env,
        capture_output=True, text=True, timeout=TIMEOUT, check=True,
    )
    assert "doctor" in help_result.stdout
    doctor = subprocess.run(
        module_command("mcp_trendpulse.cli", "doctor", "--format", "json", "--strict"),
        cwd=root, env=env, capture_output=True, text=True, timeout=TIMEOUT, check=True,
    )
    report = json.loads(doctor.stdout)
    assert report["mode"] == "offline_configuration_only"
    assert report["provider_reachability"] == "not_checked" and report["issues"] == []
    return {
        "cli": {"help": True, "doctor": True, "provider_reachability": "not_checked"},
        "community": await stdio_probe(root, env, "mcp_trendpulse", COMMUNITY),
        "intelligence": await stdio_probe(root, env, "mcp_trendpulse.intelligence_mcp", INTELLIGENCE, plan=True),
        "hosted": await hosted_probe(),
    }


def main():
    assert sys.flags.isolated, "Use python -I with the installed wheel interpreter"
    import mcp_trendpulse

    assert Path(sysconfig.get_path("purelib")).resolve() in Path(mcp_trendpulse.__file__).resolve().parents
    assert importlib.util.find_spec("mcp_trendpulse.mjau_v3") is None
    entry_points = {e.name: e.value for e in importlib.metadata.distribution("mcp-trendpulse").entry_points}
    assert entry_points["mcp-trendpulse"] == "mcp_trendpulse.server:main"
    assert entry_points["mcp-trendpulse-cli"] == "mcp_trendpulse.cli:cli"
    install_egress_guard()
    with tempfile.TemporaryDirectory(prefix="trendpulse-wheel-contract-") as directory:
        root = Path(directory)
        env = clean_environment(root)
        previous = Path.cwd()
        try:
            os.chdir(root)
            with patch.dict(os.environ, env, clear=True):
                result = asyncio.run(run(root, env))
        finally:
            os.chdir(previous)
    print(json.dumps({
        "result": "PASS", "scope": "installed-public-wheel-project-contract",
        "official_mcp_conformance": False, "native_network_sandbox": False,
        "v3_excluded": True, **result,
    }, sort_keys=True))


if __name__ == "__main__":
    main()
