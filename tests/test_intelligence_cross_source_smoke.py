"""Reject malformed observations and dishonest cache replays in the MCP smoke."""
from __future__ import annotations

import copy
import runpy
from pathlib import Path
from types import SimpleNamespace

import pytest


PROVENANCE = {
    "cordis": (
        "https://cordis.europa.eu/datalab/sparql-api",
        "https://cordis.europa.eu/about/sparql",
    ),
    "cellar": (
        "https://publications.europa.eu/webapi/rdf/sparql",
        "https://op.europa.eu/en/web/cellar/cellar-data/metadata/knowledge-graph",
    ),
    "usaspending": (
        "https://api.usaspending.gov/api/v2/search/spending_by_award/",
        "https://api.usaspending.gov/docs/endpoints",
    ),
}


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
            "source_documentation": PROVENANCE[source][1],
            "source_url": PROVENANCE[source][0],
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


@pytest.mark.parametrize("first", [
    {"source_url": None},
    {"source_url": PROVENANCE["cellar"][0]},
    {"source_url": PROVENANCE["cordis"][0] + "?unexpected=1"},
    {"source_url": "https://cordis.europa.eu/datalab/sparql/query"},
    {"source_documentation": True},
    {"source_documentation": PROVENANCE["cellar"][1]},
    {"retrieved_at": True},
    {"retrieved_at": "not-a-date"},
    {"retrieved_at": "2026-11-18T00:00:00"},
    {"cache_hit": True},
    {"cache_hit": 0},
    {"cache_hit": None},
])
async def test_invalid_cold_provenance_cannot_pass(probe_sources, first):
    # Identical invalid metadata must not become trusted just because it replays.
    replay = {key: value for key, value in first.items() if key != "cache_hit"}
    with pytest.raises(AssertionError, match="provenance|retrieval time|cold cache"):
        await probe_sources(Session(first=first, replay=replay))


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
