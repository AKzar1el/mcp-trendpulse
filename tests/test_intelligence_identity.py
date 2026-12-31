"""Conservative DOI normalization without resolution or fuzzy matching."""
import pytest

from mcp_trendpulse.intelligence_identity import canonical_doi


@pytest.mark.parametrize("value", ["10.1234/Ab.C", " DOI:10.1234/AB.C ", "https://doi.org/10.1234/ab.c", "http://doi.org/10.1234/AB.C"])
def test_exact_doi_variants(value):
    assert canonical_doi(value) == "10.1234/ab.c"


@pytest.mark.parametrize("value", [None, 42, "10.123/ab", "10.1234/", "https://example.test/10.1234/ab", "https://doi.org/10.1234/ab?x=y", "10.1234/a b", "10.1234/" + "a" * 111, "10.1234/日本"])
def test_ambiguous_or_oversized_doi_is_rejected(value):
    assert canonical_doi(value) is None
