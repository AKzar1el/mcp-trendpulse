"""Reject malformed observations and dishonest cache replays in the MCP smoke."""
from __future__ import annotations

import copy
import runpy
from pathlib import Path
from types import SimpleNamespace

import pytest


@pytest.fixture
def probe_sources():
    script = Path(__file__).resolve().parents[1] / "scripts" / "intelligence_cross_source_smoke.py"
    return runpy.run_path(str(script))["probe_sources"]


class Session:
    def __init__(self, *, first=None, replay=None):
        self.first = first or {}
        self.replay = replay or {}
        self.seen = set()

    async def call_tool(self, name, arguments, **kwargs):
        source = arguments["source"]
        cached = source in self.seen
        self.seen.add(source)
        payload = {
            "source": source,
            "status": "observed",
            "source_documentation": "fixture",
            "source_url": "https://example.invalid",
            "retrieved_at": "2026-11-18T00:00:00+00:00",
            "evidence_level": "public_source_snapshot_not_purchasing_validation",
            "observations": {"record_count": 1, "sample": [{"topic": "battery"}]},
            "cache_hit": cached,
        }
        if source == "cordis":
            payload.update(copy.deepcopy(self.replay if cached else self.first))
        return SimpleNamespace(isError=False, structuredContent=payload)


@pytest.mark.parametrize("observations", [
    {"record_count": True, "sample": [{"topic": "battery"}]},
    {"record_count": 1, "sample": "battery"},
    {"record_count": 1, "sample": [{"topic": "battery"}, {"topic": "extra"}]},
    {"record_count": 1, "sample": ["battery"]},
    {"record_count": 1, "sample": [{}]},
])
async def test_malformed_observations_cannot_pass(probe_sources, observations):
    with pytest.raises(AssertionError, match="no usable evidence rows"):
        await probe_sources(Session(first={"observations": observations}))


@pytest.mark.parametrize("replay", [
    {"source": "cellar"},
    {"status": "unavailable"},
    {"source_url": "https://other.invalid"},
    {"evidence_level": "purchasing_validation"},
    {"observations": {"record_count": 1, "sample": [{"topic": "different"}]}},
    {"observations": {"record_count": True, "sample": [{"topic": "battery"}]}},
])
async def test_cache_hit_flag_does_not_prove_replay(probe_sources, replay):
    with pytest.raises(AssertionError, match="Replay unexpectedly changed"):
        await probe_sources(Session(replay=replay))


async def test_unchanged_replay_passes(probe_sources):
    rows = await probe_sources(Session())
    assert len(rows) == 3
    assert all(row["cache_replayed"] for row in rows)
