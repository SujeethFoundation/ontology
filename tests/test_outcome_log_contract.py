"""The writer and the reader of the question outcome log agree on what a row is.

The writer is `outcome_log.py` in the mcp repo; the reader is tools/ontology_miner.py here. These tests run the real writer
against in-memory tables and give what it wrote to the miner, so renaming an outcome, dropping a field or changing a key on
either side fails here before it can make a week of the loop quietly read nothing.

They need a checkout of the mcp repo (MCP_REPO_PATH, or a sibling ../mcp) that already has outcome_log.py. The weekly
workflow checks out mcp next to this repo, so they run there on every run.
"""
import datetime as dt
import importlib
import json
import os
import sys
from pathlib import Path

import pytest

pytest.importorskip("numpy", reason="the miner needs tools/requirements.txt")

ROOT = Path(__file__).parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import ontology_miner as m  # noqa: E402


def _mcp_path():
    for candidate in (os.environ.get("MCP_REPO_PATH"), str(ROOT.parent / "mcp")):
        if candidate and (Path(candidate) / "outcome_log.py").exists():
            return str(Path(candidate).resolve())
    return None


MCP = _mcp_path()
if MCP is None:
    pytest.skip("needs a checkout of the mcp repo with outcome_log.py (MCP_REPO_PATH)", allow_module_level=True)
sys.path.insert(0, MCP)
ol = importlib.import_module("outcome_log")


class FakeTable:
    def __init__(self):
        self.rows = {}

    def create_entity(self, entity):
        self.rows[(entity["PartitionKey"], entity["RowKey"])] = dict(entity)

    def upsert_entity(self, entity, mode=None):
        self.create_entity(entity)

    def query_entities(self, query, select=None):
        return []

    def delete_entity(self, partition, row):
        self.rows.pop((partition, row), None)


class StubMatcher:
    """Phrase containment over names, aliases and query phrases."""

    def hits(self, question, ontology):
        text = f" {m.norm_phrase(question)} "
        found = set()
        for concept in ontology["classes"]:
            names = [concept.get("name"), concept["id"].replace("_", " ")] + list(concept.get("aliases") or []) + \
                    list(concept.get("query_phrases") or [])
            if any(n and f" {m.norm_phrase(n)} " in text for n in names):
                found.add(concept["id"])
        return found


def _embed(texts):
    import hashlib
    vectors = []
    for text in texts:
        vector = [0.0] * 128
        for word in m.norm_phrase(text).split():
            vector[int(hashlib.md5(word.encode()).hexdigest(), 16) % 128] += 1.0
        vectors.append(vector)
    return vectors


def _llm(instructions, payload, name, schema):
    if name == "topic_check":
        return {"label": "on_topic", "reason": ""}
    return {"nearest_concept_fits": True, "concept_id": "networking", "pages_answer": "unknown", "phrase": "coffee chats",
            "phrase_is_alias": False, "new_concept_name": "", "new_concept_definition": "", "content_gap_action": "Write it.",
            "rationale": ""}


def _write_a_week():
    """Record a week of questions through the real writer and return what it stored: (question rows, count rows)."""
    clock = [0.0]
    questions, counts = FakeTable(), FakeTable()
    log = ol.OutcomeLog("x", "t", 90, table=questions, counts_table=counts, instance_id="a1", rng=lambda: 0.0,
                        clock=lambda: clock[0])
    days = [dt.datetime(2026, 12, d, 12, tzinfo=dt.timezone.utc) for d in range(1, 7)]
    for number, day in enumerate(days):
        clock[0] = day.timestamp()
        version = "1.15.9" if number < 3 else "1.15.10"
        for _ in range(2):
            log.record("How do I ask for Coffee Chats? email me@x.org", ol.OUT_OF_SCOPE, ontology_version=version, resolved_by="model")
        log.record("how do I find a mentor in my major", ol.NO_GOOD_RESULTS, concepts=["networking"], ontology_version=version,
                   resolved_by="ontology")
        log.record("how do I network", ol.CONFIDENT, concepts=["networking"], ontology_version=version, resolved_by="ontology")
        log.record("anything", ol.SERVICE_ERROR, ontology_version="")
        if log._writer is not None:
            log._writer.shutdown(wait=True)
            log._writer = None
        log._next_flush = 0.0
        log._maybe_flush_counts()
        if log._writer is not None:
            log._writer.shutdown(wait=True)
            log._writer = None
    return list(questions.rows.values()), list(counts.rows.values())


@pytest.fixture
def repo_files(tmp_path, monkeypatch):
    for name in ("REGRESSION_PATH", "NEGATIVE_PATH"):
        path = tmp_path / f"{name}.jsonl"
        path.write_text("", encoding="utf-8")
        monkeypatch.setattr(m, name, path)


def test_the_miner_uses_the_writers_outcome_names():
    assert tuple(m.OUTCOMES) == tuple(ol.OUTCOMES)
    assert set(m.MISS_OUTCOMES) == set(ol.MISS_OUTCOMES)
    assert ol.SERVICE_ERROR not in m.MISS_OUTCOMES and ol.CONFIDENT not in m.MISS_OUTCOMES


def test_the_miner_reads_only_fields_the_writer_promises():
    rows, counts = _write_a_week()
    assert rows and counts
    for row in rows:
        assert set(ol.ROW_FIELDS) <= set(row) <= set(ol.ROW_FIELDS) | set(ol.OPTIONAL_ROW_FIELDS)
    for row in counts:
        assert set(row) == set(ol.COUNT_FIELDS)
    m.check_contract(rows, counts)          # what the writer wrote is what the reader accepts


def test_what_the_writer_stored_is_what_the_miner_counts_and_mines(repo_files):
    rows, counts = _write_a_week()
    config = m.Config(today=dt.date(2026, 12, 7), cluster_similarity=0.6, neighbors=1000)
    deps = m.Deps(read_log=lambda start, end: (rows, counts), embed=_embed, llm=_llm, search=None, matcher=StubMatcher(),
                  run_tests=lambda: (True, ""))
    result = m.run(config, deps, write=False)

    # the real number of questions comes from the counts, not from the sampled rows
    assert result["totals"]["out_of_scope"] == 12 and result["totals"]["no_good_results"] == 6
    assert result["totals"]["matched_confident"] == 6 and result["totals"]["service_error"] == 6
    # and the version each count was made under survives the trip
    assert set(result["versions"]) == {"1.15.9", "1.15.10", ""}
    assert result["versions"]["1.15.9"]["out_of_scope"] == 6 and result["versions"]["1.15.10"]["out_of_scope"] == 6
    # an out-of-scope cluster the service matched nothing for is a wording change, redaction and all
    (change,) = result["applied"]
    assert change["concept"] == "networking" and change["phrase"] == "coffee chats"
    assert all("@" not in e and "[email]" in e for e in change["examples"])
    # a cluster whose concept matched and found nothing good is content, not wording: no phrase is proposed for it
    (gap,) = result["gaps"]
    assert gap["gap"]["concepts"] == ["networking"] and "find a mentor" in gap["examples"][0]
    # service errors are never mined as gaps
    assert not any("anything" in " ".join(c["examples"]) for c in result["applied"] + result["gaps"] + result["no_action"])


def test_the_window_covers_the_days_the_writer_partitions_by():
    rows, counts = _write_a_week()
    assert {r["PartitionKey"] for r in rows} == {f"2026-12-0{d}" for d in range(1, 7)}
    start, end = "2026-11-30", "2026-12-07"
    assert all(m.in_window(r, start, end) for r in rows + counts)
    assert not any(m.in_window(r, "2026-12-07", "2026-12-14") for r in rows + counts)     # next week's window starts after


def test_a_question_replays_the_same_after_the_writer_redacts_and_lowercases_it():
    """The miner replays the stored form of a question through the real matcher; it must find what the original would."""
    try:
        from_mcp = m.Matcher.from_mcp_checkout(MCP)
    except Exception:
        pytest.skip("the real matcher needs the mcp requirements installed")
    onto = json.loads((ROOT / "ontology" / "ontology.json").read_text(encoding="utf-8"))
    for original in ("How do I do an Informational Interview? Email me@school.edu",
                     "Tips for NETWORKING at a career fair, call (314) 555-0199",
                     "What should go on my Resume?"):
        stored = ol.normalize(ol.redact(original))
        assert from_mcp.hits(stored, onto) == from_mcp.hits(ol.redact(original), onto), original
