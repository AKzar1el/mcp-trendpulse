"""Run selected official MCP conformance and Inspector probes on a local wheel.

Requires the explicitly pinned external development-only npm toolchain.
Never points at a deployed server or invokes a live-provider tool.
"""
from __future__ import annotations

import argparse
import asyncio
import hashlib
import importlib.util
import json
import os
import runpy
import socket
import sys
import sysconfig
import tempfile
from datetime import timedelta
from pathlib import Path
from unittest.mock import patch

import httpx
import uvicorn
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

from mcp_trendpulse._transport_log_privacy import transport_log_privacy


ROOT = Path(__file__).resolve().parent
CONFORMANCE = "0.1.16"
INSPECTOR = "2.18.0"
NODE = "22.23.4"
EXPECTED = {
    "@modelcontextprotocol/conformance": CONFORMANCE,
    "@modelcontextprotocol/inspector": INSPECTOR,
    "node-win-x64": NODE,
}
INTEGRITY = {
    "@modelcontextprotocol/conformance": "sha512-GI7qiN0r39/MH2srVUR3AXaEN0YLCro20lIBbnvc1frBhszenxvUifBuTzxeVQVagILfBzCIcnungUOma8OrgA==",
    "@modelcontextprotocol/inspector": "sha512-LUjXAQ+lzHUEYakbs8gYwKHbo8DiEO/gkT0yZxtC1LVDPX/3KgprBQpPvyneyZVflYDhAy+dX6/1A/UX3xDB/w==",
    "node-win-x64": "sha512-huo+na0+5+/jIQiOBRVVauXiGEuuyd9KTe1JPu+BcJDtHbv35cVWmQaO/O5L0940EP5tU9flaZm3hnAMSIf60g==",
}


async def command(args, *, cwd, env, timeout=90):
    child = await asyncio.create_subprocess_exec(
        *map(str, args), cwd=str(cwd), env=env,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
    )
    try:
        stdout, stderr = await asyncio.wait_for(child.communicate(), timeout)
    except TimeoutError:
        if child.returncode is None:
            child.kill()
        await child.communicate()
        raise
    return child.returncode, stdout, stderr


def verify_toolchain(directory):
    lock = (directory / "package-lock.json").read_bytes()
    reference = ROOT.parent / "tools/mcp-conformance/package-lock.json"
    # Git on Windows can normalize newline encodings; compare parsed content.
    assert json.loads(lock) == json.loads(reference.read_bytes()), "Development toolchain lock differs"
    packages = json.loads(lock)["packages"]
    for name, version in EXPECTED.items():
        path = directory / "node_modules" / name
        assert json.loads((path / "package.json").read_text(encoding="utf-8"))["version"] == version
        row = packages[f"node_modules/{name}"]
        assert row["version"] == version and row["integrity"] == INTEGRITY[name]
    return hashlib.sha256(lock).hexdigest()


async def run_conformance(url, capabilities, toolchain, out, env):
    node = toolchain / "node_modules/node-win-x64/bin/node.exe"
    cli = toolchain / "node_modules/@modelcontextprotocol/conformance/dist/index.js"
    scenarios = ["server-initialize", "ping", "tools-list", "dns-rebinding-protection"]
    for capability, scenario in (
        ("logging", "logging-set-level"), ("resources", "resources-list"), ("prompts", "prompts-list"),
    ):
        if capability in capabilities:
            scenarios.append(scenario)
    summary = {}
    for name in scenarios:
        target = out / name
        target.mkdir()
        code, stdout, stderr = await command([
            node, cli, "server", "--url", url, "--scenario", name, "--output-dir", target,
        ], cwd=target, env=env)
        (target / "stdout.txt").write_bytes(stdout)
        (target / "stderr.txt").write_bytes(stderr)
        files = list(target.rglob("checks.json"))
        checks = [check for path in files for check in json.loads(path.read_text(encoding="utf-8"))]
        assert checks, f"{name}: official runner did not produce checks.json"
        counts = {}
        for check in checks:
            status = check["status"]
            counts[status] = counts.get(status, 0) + 1
        summary[name] = {"exit_code": code, "checks": counts}
        print(name, json.dumps(summary[name], sort_keys=True), flush=True)
    return summary


async def run_inspector(url, toolchain, out, env, helpers, fixture):
    node = toolchain / "node_modules/node-win-x64/bin/node.exe"
    cli = toolchain / "node_modules/@modelcontextprotocol/inspector/clients/launcher/build/index.js"
    servers = {}
    for name, module in (
        ("community", "mcp_trendpulse"), ("intelligence", "mcp_trendpulse.intelligence_mcp"),
    ):
        command_line = helpers["module_command"](module)
        servers[name] = {"command": command_line[0], "args": command_line[1:], "env": env, "cwd": str(fixture)}
    config = fixture / "inspector-config.json"
    config.write_text(json.dumps({"mcpServers": servers}), encoding="utf-8")
    summary = {}
    for name, expected, target in (
        ("community", helpers["COMMUNITY"], ["--config", str(config), "--server", "community"]),
        ("intelligence", helpers["INTELLIGENCE"], ["--config", str(config), "--server", "intelligence"]),
        ("hosted", helpers["HOSTED"], ["--server-url", url, "--transport", "http"]),
    ):
        code, stdout, stderr = await command([
            node, cli, "--cli", *target, "--stored-auth-only", "--protocol-era", "legacy",
            "--connect-timeout", "120000", "--method", "tools/list", "--strict", "--format", "json",
        ], cwd=fixture, env=env, timeout=150)
        (out / f"inspector-{name}.json").write_bytes(stdout)
        (out / f"inspector-{name}.stderr.txt").write_bytes(stderr)
        payload = json.loads(stdout)
        result = payload.get("result", payload)
        tools = result["tools"]
        assert len(tools) == len(expected) and {tool["name"] for tool in tools} == expected
        findings = payload.get("schemaFindings", [])
        summary[name] = {"exit_code": code, "tools": len(tools), "schema_findings": len(findings)}
        print(f"inspector-{name}", json.dumps(summary[name], sort_keys=True), flush=True)
    return summary


async def run(toolchain, out, env, helpers, fixture):
    from mcp_trendpulse.asgi import app

    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen(128)
        port = listener.getsockname()[1]
        server = uvicorn.Server(uvicorn.Config(
            app, host="127.0.0.1", port=port, http="h11",
            access_log=False, use_colors=False, log_level="warning",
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
                url = f"http://127.0.0.1:{port}/mcp"
                async with httpx.AsyncClient(trust_env=False, timeout=20) as client:
                    async with streamable_http_client(
                        url, http_client=client, terminate_on_close=False,
                    ) as (read, write, _):
                        async with ClientSession(read, write, read_timeout_seconds=timedelta(seconds=30)) as session:
                            initialized = await session.initialize()
                capabilities = initialized.capabilities.model_dump(mode="json", exclude_none=True)
                print("negotiated", initialized.protocolVersion, "capabilities", sorted(capabilities), flush=True)
                return {
                    "protocol": initialized.protocolVersion,
                    "capabilities": sorted(capabilities),
                    "conformance": await run_conformance(url, capabilities, toolchain, out, env),
                    "inspector": await run_inspector(url, toolchain, out, env, helpers, fixture),
                }
            finally:
                server.should_exit = True
                await asyncio.wait_for(task, timeout=15)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--toolchain", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    assert sys.flags.isolated, "Use python -I with the installed wheel interpreter"
    import mcp_trendpulse

    assert Path(sysconfig.get_path("purelib")).resolve() in Path(mcp_trendpulse.__file__).resolve().parents
    assert importlib.util.find_spec("mcp_trendpulse.mjau_v3") is None
    toolchain, out = args.toolchain.resolve(), args.output.resolve()
    assert not out.exists(), "Use a fresh output directory"
    lock_sha = verify_toolchain(toolchain)
    out.mkdir(parents=True)
    helpers = runpy.run_path(str(ROOT / "verify_packaged_contracts.py"))
    helpers["install_egress_guard"]()
    with tempfile.TemporaryDirectory(prefix="trendpulse-official-probes-") as directory:
        fixture = Path(directory)
        env = helpers["clean_environment"](fixture)
        node_dir = toolchain / "node_modules/node-win-x64/bin"
        env["PATH"] = str(node_dir) + os.pathsep + env.get("PATH", "")
        env["MCP_AUTO_OPEN_ENABLED"] = "false"
        old = Path.cwd()
        try:
            os.chdir(fixture)
            with patch.dict(os.environ, env, clear=True):
                result = asyncio.run(run(toolchain, out, env, helpers, fixture))
        finally:
            os.chdir(old)
    result.update({
        "toolchain": EXPECTED, "npm_lock_sha256": lock_sha,
        "scope": "selected applicable server scenarios and Inspector schema probes",
        "certification": False,
    })
    result["passed"] = all(
        row["exit_code"] == 0 and not row["checks"].get("FAILURE", 0)
        for row in result["conformance"].values()
    ) and all(row["exit_code"] == 0 for row in result["inspector"].values())
    (out / "summary.json").write_text(json.dumps(result, indent=2, sort_keys=True), encoding="utf-8")
    print(json.dumps(result, sort_keys=True), flush=True)
    return 0 if result["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
