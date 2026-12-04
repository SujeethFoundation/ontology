import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parents[1]))
from catalog import slim_body, slim_catalog  # noqa: E402

from function_app import load_ontology  # noqa: E402

# What the services are served: the file with the audit defaults applied. The raw file leaves out defaults the loader supplies.
FULL = load_ontology()
SLIM = slim_catalog(FULL)


def test_slim_is_a_fraction_of_the_file():
    body, _ = slim_body(FULL)
    assert len(body) < 0.4 * len(json.dumps(FULL, separators=(",", ":")))


def test_every_class_and_relationship_survives():
    assert [c["id"] for c in SLIM["classes"]] == [c["id"] for c in FULL["classes"]]
    full_pairs = [(r["subject"], r["object"]) for r in FULL["relationships"]]
    slim_pairs = [(r["subject"], r["object"]) for r in SLIM["relationships"]] + [tuple(p) for p in SLIM["feelings_api_edges"]]
    assert sorted(slim_pairs) == sorted(full_pairs)   # every edge is either a full relationship or a compact pair
    assert SLIM["ontology_version"] == FULL["ontology_version"]


def test_matching_fields_are_kept():
    full = {c["id"]: c for c in FULL["classes"]}
    for c in SLIM["classes"]:
        for key in ("name", "definition", "aliases", "query_phrases"):
            assert c.get(key) == full[c["id"]].get(key)


def test_feelings_stay_feelings_without_the_grid():
    feelings = [c for c in FULL["classes"] if isinstance(c.get("mood_meter"), dict)]
    assert feelings
    slim = {c["id"]: c for c in SLIM["classes"]}
    for c in feelings:
        assert slim[c["id"]]["mood_meter"] == {"quadrant": c["mood_meter"].get("quadrant")}


def test_edges_keep_what_decides_expansion_and_drop_the_prose():
    full = {r["id"]: r for r in FULL["relationships"]}
    for r in SLIM["relationships"]:
        source = full[r["id"]]
        assert (r["subject"], r["predicate"], r["object"]) == (source["subject"], source["predicate"], source["object"])
        assert r.get("search_behavior") == source.get("search_behavior")
        for flag in ("general_search_expand", "search_expansion"):
            assert (r.get("retrieval") or {}).get(flag) == (source.get("retrieval") or {}).get(flag)
        assert not {"definition", "audit_status", "provenance", "cardinality"} & set(r)


def test_etag_ignores_changes_the_services_do_not_read():
    _, before = slim_body(FULL)
    changed = json.loads(json.dumps(FULL))
    changed["program_structure"] = {"edited": True}
    changed["relationships"][0]["definition"] = "reworded"
    assert slim_body(changed)[1] == before
    changed["classes"][0]["aliases"] = ["a new alias"]
    assert slim_body(changed)[1] != before


def test_feelings_api_edges_are_compact_and_complete():
    only = [r for r in FULL["relationships"] if r["predicate"] == "illustrates"
            and (r.get("retrieval") or {}).get("general_search_expand") is False]
    assert only and len(SLIM["feelings_api_edges"]) == len(only)
    assert {tuple(p) for p in SLIM["feelings_api_edges"]} == {(r["subject"], r["object"]) for r in only}
    assert not any((r.get("retrieval") or {}).get("general_search_expand") is False for r in SLIM["relationships"])
    tags = {t for r in only for t in r["retrieval"].get("intent_tags", [])}
    assert tags and set(SLIM["feeling_intents"]) == tags
    assert SLIM["catalog_version"] == 2


def test_mcp_rebuilds_the_same_linked_pairs_and_intents():
    """What MCP derives from the slim catalog matches what it derived from version 1, using MCP's own code."""
    import os
    mcp = os.environ.get("MCP_REPO_PATH") or str(Path(__file__).parents[2] / "mcp")
    if not (Path(mcp) / "mcp_server.py").exists():
        import pytest
        pytest.skip("needs a checkout of the mcp repo (MCP_REPO_PATH)")
    sys.path.insert(0, mcp)
    try:
        import mcp_server as server
    except Exception:
        import pytest
        pytest.skip("the mcp requirements are not installed")
    if not hasattr(server, "expand_feelings_edges"):
        import pytest
        pytest.skip("this mcp checkout predates catalog version 2")
    v1 = {**SLIM, "relationships": [{k: v for k, v in r.items() if k != "audit_note"} for r in FULL["relationships"]]}
    v1.pop("feelings_api_edges"); v1.pop("feeling_intents")
    rebuilt = server.expand_feelings_edges(SLIM)
    assert server.pairs_from_ontology(rebuilt) == server.pairs_from_ontology(v1)
    assert server.feeling_intents(SLIM) == server.feeling_intents(v1)
    assert sum(server.is_feelings_api_only_edge(r) for r in rebuilt["relationships"]) == len(SLIM["feelings_api_edges"])


def test_the_catalog_carries_search_domains_and_quick_links():
    """One request covers what MCP needs, so the ETag covers it too."""
    search = [d for d in FULL["domains"] if d["search_enabled"]]
    assert [d["domain"] for d in SLIM["domains"]] == [d["domain"] for d in search]
    assert all(set(d) == {"domain", "search_enabled", "manual_only", "associated_concepts"} for d in SLIM["domains"])
    assert SLIM["quick_links"] == FULL["quick_links"]


def test_a_domain_change_changes_the_etag():
    import copy
    _, before = slim_body(FULL)
    changed = copy.deepcopy(FULL)
    next(d for d in changed["domains"] if d["search_enabled"])["associated_concepts"].append("career_ascent_x")
    assert slim_body(changed)[1] != before
