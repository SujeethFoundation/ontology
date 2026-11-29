"""The weekly feedback miner, with the log, embeddings, model, search and the MCP matcher replaced by fakes."""
import datetime as dt
import hashlib
import json
import os
import shutil
import sys
from pathlib import Path

import pytest

pytest.importorskip("numpy", reason="the miner needs tools/requirements.txt")

ROOT = Path(__file__).parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import ontology_miner as m  # noqa: E402

TODAY = dt.date(2026, 12, 7)


class StubMatcher:
    """Phrase containment over names, aliases and query phrases: enough to tell a changed ontology from an unchanged one."""

    def hits(self, question, ontology):
        text = f" {m.norm_phrase(question)} "
        found = set()
        for concept in ontology["classes"]:
            names = [concept.get("name"), concept["id"].replace("_", " ")] + list(concept.get("aliases") or []) + \
                    list(concept.get("query_phrases") or [])
            if any(n and f" {m.norm_phrase(n)} " in text for n in names):
                found.add(concept["id"])
        return found


def fake_embed(texts):
    vectors = []
    for text in texts:
        vector = [0.0] * 128
        for word in m.norm_phrase(text).split():
            vector[int(hashlib.md5(word.encode()).hexdigest(), 16) % 128] += 1.0
        vectors.append(vector)
    return vectors


def make_rows(question, outcome, days, per_day=2, concepts=""):
    return [{"PartitionKey": day, "RowKey": f"{i}-{day}", "question": question, "outcome": outcome, "concepts": concepts}
            for day in days for i in range(per_day)]


@pytest.fixture
def workdir(tmp_path, monkeypatch):
    onto = tmp_path / "ontology.json"
    shutil.copy(ROOT / "ontology" / "ontology.json", onto)
    changelog = tmp_path / "CHANGELOG.md"
    changelog.write_text("# Ontology changelog\n\nIntro.\n\n## Version 1.0.0 changes\n\n- old\n", encoding="utf-8")
    regression, negative = tmp_path / "reg.jsonl", tmp_path / "neg.jsonl"
    regression.write_text("", encoding="utf-8")        # the seed set is written for the real matcher, not the stub
    shutil.copy(ROOT / "tests" / "ontology_negative.jsonl", negative)
    monkeypatch.setattr(m, "CHANGELOG_PATH", changelog)
    monkeypatch.setattr(m, "REGRESSION_PATH", regression)
    monkeypatch.setattr(m, "NEGATIVE_PATH", negative)
    monkeypatch.setattr(m, "REPORTS_DIR", tmp_path / "reports")
    return tmp_path


def llm_for(topic="on_topic", fits=True, concept="networking", pages="yes", phrase="coffee chats", alias=False):
    def llm(instructions, payload, name, schema):
        if name == "topic_check":
            return {"label": topic, "reason": "test"}
        return {"nearest_concept_fits": fits, "concept_id": concept, "pages_answer": pages, "phrase": phrase,
                "phrase_is_alias": alias, "new_concept_name": "A new thing", "new_concept_definition": "It is new.",
                "content_gap_action": "Write a page about it.", "rationale": "test"}
    return llm


def counts_for(rows, version="1.0.0"):
    return [{"PartitionKey": "2026-12-02", "RowKey": "x", "outcome": "out_of_scope", "n": len(rows), "ontology_version": version},
            {"PartitionKey": "2026-12-02", "RowKey": "y", "outcome": "matched_confident", "n": 40, "ontology_version": version}]


def deps_for(rows, llm, tests_ok=lambda path: True, workdir=None, matcher=None, search=None, counts=None, read_log=None):
    return m.Deps(read_log=read_log or (lambda start, end: (rows, counts if counts is not None else counts_for(rows))),
                  embed=fake_embed, llm=llm, search=search, matcher=matcher or StubMatcher(),
                  run_tests=lambda: (tests_ok(workdir / "ontology.json" if workdir else None), "FAILED something\n"))


# The fake embeddings say nothing about which concepts are near, so every concept is a candidate.
CONFIG = m.Config(today=TODAY, cluster_similarity=0.6, neighbors=1000)
DAYS = ["2026-12-01", "2026-12-02", "2026-12-03"]


def test_group_questions_weighs_only_misses():
    rows = make_rows("how do i network", "out_of_scope", ["2026-12-01"], 2) + make_rows("how do i network", "matched_confident", ["2026-12-02"], 1)
    (item,) = m.group_questions(rows)
    assert item["weight"] == 2 and item["days"] == {"2026-12-01"} and item["outcomes"]["matched_confident"] == 1


def test_similar_questions_cluster_and_one_off_clusters_do_not_qualify():
    rows = (make_rows("how do i ask for coffee chats", "out_of_scope", DAYS, 1) +
            make_rows("how do i set up coffee chats", "out_of_scope", DAYS[:1], 1) +
            make_rows("what is the best pizza near campus", "out_of_scope", DAYS[:1], 1))
    items = m.group_questions(rows)
    clusters = m.cluster_questions(items, fake_embed([i["question"] for i in items]), 0.6)
    coffee = clusters[0]
    assert coffee["weight"] == 4 and len(coffee["questions"]) == 2
    assert m.qualifies(coffee, CONFIG) and not m.qualifies(clusters[1], CONFIG)


def test_decision_table():
    ids = {"networking"}
    cfg = m.Config()
    good = {"nearest_concept_fits": True, "concept_id": "networking", "pages_answer": "yes", "phrase": "coffee chats"}
    assert m.decide(good, ids, 5, 0, cfg) == {"action": "add_query_phrase", "concept_id": "networking", "phrase": "coffee chats"}
    assert m.decide({**good, "phrase_is_alias": True}, ids, 5, 0, cfg)["action"] == "add_alias"
    assert m.decide({**good, "phrase_is_alias": True}, ids, 5, cfg.max_aliases, cfg)["action"] == "add_query_phrase"
    assert m.decide({**good, "pages_answer": "no"}, ids, 5, 0, cfg) == {"action": "content_gap", "concept_id": "networking"}
    assert m.decide({**good, "pages_answer": "unknown"}, ids, 5, 0, cfg)["action"] == "add_query_phrase"
    assert m.decide({**good, "nearest_concept_fits": False, "new_concept_name": "X"}, ids, 5, 0, cfg)["action"] == "new_concept"
    assert m.decide({**good, "concept_id": "not_a_candidate"}, ids, 5, 0, cfg)["action"] == "none"   # never a concept it was not shown
    assert m.decide({**good, "phrase": "tips"}, ids, 5, 0, cfg)["action"] == "none"                  # one word is not a phrase


def test_gates_reject_a_change_that_does_not_help_and_one_that_breaks_the_negative_set():
    base = json.loads((ROOT / "ontology" / "ontology.json").read_text(encoding="utf-8"))
    matcher = StubMatcher()
    useless = m.add_phrase(base, "networking", "zzz unrelated words", "add_query_phrase")
    _, _, reasons = m.check_gates(base, useless, ["how do i ask for coffee chats"], "networking", matcher, [], [])
    assert any(r.startswith("replay") for r in reasons)
    broad = m.add_phrase(base, "networking", "coffee chats", "add_query_phrase")
    _, after, reasons = m.check_gates(base, broad, ["how do i ask for coffee chats"], "networking", matcher, [], [])
    assert after == 1 and not reasons
    _, _, reasons = m.check_gates(base, broad, ["how do i ask for coffee chats"], "networking", matcher, [],
                                  [{"question": "do you want coffee chats or tea"}])
    assert any(r.startswith("negative set") for r in reasons)


def test_regression_gate_catches_a_new_extra_match():
    base = json.loads((ROOT / "ontology" / "ontology.json").read_text(encoding="utf-8"))
    matcher = StubMatcher()
    candidate = m.add_phrase(base, "explore", "write a thank you email", "add_query_phrase")
    entry = {"question": "How do I write a thank you email after an interview", "expected": ["follow_up", "interviewing"]}
    assert matcher.hits(entry["question"], base) >= {"follow_up", "interviewing"}
    _, _, reasons = m.check_gates(base, candidate, ["write a thank you email"], "explore", matcher, [entry], [])
    assert any(r.startswith("regression") for r in reasons)


def test_a_phrase_another_concept_already_uses_is_a_collision():
    base = json.loads((ROOT / "ontology" / "ontology.json").read_text(encoding="utf-8"))
    assert m.phrase_collision(base, "explore", "elevator pitch") == "networking"
    assert m.phrase_collision(base, "networking", "a brand new wording") is None


def test_next_version():
    assert m.next_version("1.15.8-proposed") == "1.15.9-proposed"
    assert m.next_version("2.0.0") == "2.0.1"


def test_a_good_cluster_becomes_a_phrase_with_a_version_bump_changelog_and_report(workdir):
    rows = make_rows("how do i ask for coffee chats", "out_of_scope", DAYS, 1) + make_rows("how do i set up coffee chats", "out_of_scope", DAYS, 1)
    result = m.run(CONFIG, deps_for(rows, llm_for(), workdir=workdir), ontology_path=workdir / "ontology.json")
    assert result["changed"] and len(result["applied"]) == 1
    onto = json.loads((workdir / "ontology.json").read_text(encoding="utf-8"))
    networking = next(c for c in onto["classes"] if c["id"] == "networking")
    assert "coffee chats" in networking["query_phrases"] and "coffee chats" not in networking["aliases"]
    assert onto["ontology_version"].endswith("-proposed") and onto["last_updated"] == "2026-12-07"
    assert "coffee chats" in (workdir / "CHANGELOG.md").read_text(encoding="utf-8").split("## Version 1.0.0")[0]
    report = (workdir / "reports" / "ontology-feedback-2026-12-07.md").read_text(encoding="utf-8")
    assert "coffee chats" in report and "Merging approves" in report


def test_an_off_topic_cluster_never_makes_a_proposal_or_a_pull_request(workdir):
    rows = make_rows("what goes in a vodka tonic", "out_of_scope", DAYS, 2)
    before = (workdir / "ontology.json").read_text(encoding="utf-8")
    negative_before = (workdir / "neg.jsonl").read_text(encoding="utf-8")
    result = m.run(CONFIG, deps_for(rows, llm_for(topic="off_topic"), workdir=workdir), ontology_path=workdir / "ontology.json")
    assert not result["has_content"] and not result["applied"] and result["off_topic"]
    assert (workdir / "ontology.json").read_text(encoding="utf-8") == before
    assert (workdir / "neg.jsonl").read_text(encoding="utf-8") == negative_before    # nothing changes without a pull request
    assert not (workdir / "reports").exists()


def test_off_topic_questions_join_the_negative_set_only_inside_a_real_pull_request(workdir):
    rows = (make_rows("how do i ask for coffee chats", "out_of_scope", DAYS, 2) +
            make_rows("what goes in a vodka tonic", "out_of_scope", DAYS, 2))
    def llm(instructions, payload, name, schema):
        if name == "topic_check":
            return {"label": "off_topic" if "vodka" in json.dumps(payload) else "on_topic", "reason": ""}
        return llm_for()(instructions, payload, name, schema)
    result = m.run(CONFIG, deps_for(rows, llm, workdir=workdir), ontology_path=workdir / "ontology.json")
    assert result["has_content"] and len(result["applied"]) == 1
    assert "what goes in a vodka tonic" in (workdir / "neg.jsonl").read_text(encoding="utf-8")


def test_borderline_is_listed_for_a_decision_without_an_edit(workdir):
    rows = make_rows("how do i negotiate my visa sponsorship", "out_of_scope", DAYS, 2)
    result = m.run(CONFIG, deps_for(rows, llm_for(topic="borderline"), workdir=workdir), ontology_path=workdir / "ontology.json")
    assert result["has_content"] and result["borderline"] and not result["applied"]
    assert "borderline" in result["report"].lower()


def test_a_new_concept_is_proposed_not_applied(workdir):
    rows = make_rows("is there a career ascent certificate", "out_of_scope", DAYS, 2)
    before = (workdir / "ontology.json").read_text(encoding="utf-8")
    result = m.run(CONFIG, deps_for(rows, llm_for(fits=False, pages="no"), workdir=workdir), ontology_path=workdir / "ontology.json")
    assert result["decisions"] and not result["applied"] and result["has_content"]
    assert (workdir / "ontology.json").read_text(encoding="utf-8") == before


def test_a_content_gap_is_added_to_the_ontology(workdir):
    rows = make_rows("how do i ask for coffee chats", "no_good_results", DAYS, 2)
    search = lambda q, concept, domains: [{"title": "Networking basics", "snippet": "x", "url": "u"}]
    result = m.run(CONFIG, deps_for(rows, llm_for(pages="no"), workdir=workdir, search=search), ontology_path=workdir / "ontology.json")
    assert len(result["gaps"]) == 1
    onto = json.loads((workdir / "ontology.json").read_text(encoding="utf-8"))
    gap = onto["content_gaps"][-1]
    assert gap["concepts"] == ["networking"] and "Networking basics" in gap["observed"] and gap["id"].startswith("cg_")


def test_when_the_repo_tests_fail_only_the_passing_changes_are_kept(workdir):
    rows = (make_rows("how do i ask for coffee chats", "out_of_scope", DAYS, 2) +
            make_rows("how do i fix my resume layout", "out_of_scope", DAYS, 2))
    def llm(instructions, payload, name, schema):
        if name == "topic_check":
            return {"label": "on_topic", "reason": ""}
        bad = "resume" in json.dumps(payload["questions"])
        return {"nearest_concept_fits": True, "concept_id": "resume_resource" if bad else "networking", "pages_answer": "yes",
                "phrase": "resume layout" if bad else "coffee chats", "phrase_is_alias": False, "new_concept_name": "",
                "new_concept_definition": "", "content_gap_action": "", "rationale": ""}
    config = CONFIG
    ok = lambda path: "resume layout" not in path.read_text(encoding="utf-8")
    result = m.run(config, deps_for(rows, llm, tests_ok=ok, workdir=workdir), ontology_path=workdir / "ontology.json")
    onto = (workdir / "ontology.json").read_text(encoding="utf-8")
    assert "coffee chats" in onto and "resume layout" not in onto
    assert len(result["applied"]) == 1 and any("tests failed" in " ".join(r["reasons"]) for r in result["rejected"])


def test_nothing_qualifying_writes_nothing(workdir):
    rows = make_rows("one off question about coffee chats", "out_of_scope", DAYS[:1], 1)
    before = (workdir / "ontology.json").read_text(encoding="utf-8")
    result = m.run(CONFIG, deps_for(rows, llm_for(), workdir=workdir), ontology_path=workdir / "ontology.json")
    assert not result["has_content"] and (workdir / "ontology.json").read_text(encoding="utf-8") == before


def test_service_errors_are_not_mined_as_gaps():
    rows = make_rows("how do i ask for coffee chats", "service_error", DAYS, 3)
    assert all(i["weight"] == 0 for i in m.group_questions(rows))


def _real_matcher():
    for candidate in (os.environ.get("MCP_REPO_PATH"), str(ROOT.parent / "mcp")):
        if candidate and (Path(candidate) / "mcp_server.py").exists():
            try:
                return m.Matcher.from_mcp_checkout(candidate)
            except Exception:
                return None
    return None


def test_the_seed_regression_and_negative_sets_hold_with_the_real_mcp_matcher():
    matcher = _real_matcher()
    if matcher is None:
        pytest.skip("needs a checkout of the mcp repo (MCP_REPO_PATH)")
    onto = json.loads((ROOT / "ontology" / "ontology.json").read_text(encoding="utf-8"))
    for entry in m.load_jsonl(ROOT / "tests" / "ontology_regression.jsonl"):
        assert matcher.hits(entry["question"], onto) == set(entry["expected"]), entry["question"]
    for entry in m.load_jsonl(ROOT / "tests" / "ontology_negative.jsonl"):
        assert matcher.hits(entry["question"], onto) == set(), entry["question"]


# ----- working with the log's own fields -----------------------------------------------------------------------------

class FixedMatcher:
    """Finds the same concepts in every question, whatever the ontology: for tests about what the log says, not the matcher."""
    def __init__(self, found):
        self.found = set(found)

    def hits(self, question, ontology):
        return set(self.found)


def test_the_window_is_the_seven_complete_days_before_today_and_never_today():
    asked = []
    inside, today_rows, before = make_rows("how do i ask for coffee chats", "out_of_scope", DAYS, 1), \
        make_rows("how do i ask for coffee chats", "out_of_scope", ["2026-12-07"], 5), \
        make_rows("how do i ask for coffee chats", "out_of_scope", ["2026-11-29"], 5)
    def read_log(start, end):
        asked.append((start, end))
        return inside + today_rows + before, counts_for(inside)       # a reader that hands back more than was asked for
    dependencies = deps_for([], llm_for(topic="off_topic"), read_log=read_log)
    result = m.run(m.Config(today=TODAY, cluster_similarity=0.6, neighbors=1000), dependencies, write=False)
    assert asked == [("2026-11-30", "2026-12-07")]                   # half open: today is still being written
    assert result["off_topic"][0]["weight"] == 3                      # only the three rows inside the window were mined


def test_consecutive_weekly_windows_share_no_day():
    first = m.Config(today=dt.date(2026, 12, 7))
    second = m.Config(today=dt.date(2026, 12, 14))
    end_first = first.today
    start_second = second.today - dt.timedelta(days=second.lookback_days)
    assert start_second == end_first                                  # the second week starts where the first stopped


def test_a_miss_the_service_matched_is_a_content_gap_even_without_a_search(workdir):
    """A concept matched and no good pages came back: wording is not the problem, so no phrase is proposed."""
    rows = make_rows("how do i ask for coffee chats", "no_good_results", DAYS, 2, concepts="networking")
    result = m.run(CONFIG, deps_for(rows, llm_for(pages="unknown"), workdir=workdir), ontology_path=workdir / "ontology.json")
    assert len(result["gaps"]) == 1 and not result["applied"]
    assert result["gaps"][0]["gap"]["concepts"] == ["networking"]


def test_nothing_is_proposed_when_the_pages_answer_now(workdir):
    rows = make_rows("how do i ask for coffee chats", "no_good_results", DAYS, 2, concepts="networking")
    search = lambda q, concept, domains: [{"title": "Coffee chats", "snippet": "x", "url": "u"}]
    result = m.run(CONFIG, deps_for(rows, llm_for(pages="yes"), workdir=workdir, search=search), ontology_path=workdir / "ontology.json")
    assert not result["gaps"] and not result["applied"] and len(result["no_action"]) == 1


def test_a_miss_where_nothing_matched_is_still_a_wording_problem(workdir):
    rows = make_rows("how do i ask for coffee chats", "out_of_scope", DAYS, 2)
    result = m.run(CONFIG, deps_for(rows, llm_for(pages="unknown"), workdir=workdir), ontology_path=workdir / "ontology.json")
    assert len(result["applied"]) == 1 and not result["gaps"]


def test_the_rule_for_content_gaps_needs_most_of_the_misses_to_be_matched_and_empty():
    cfg, ids = m.Config(), {"networking"}
    good = {"nearest_concept_fits": True, "concept_id": "networking", "pages_answer": "unknown", "phrase": "coffee chats"}
    only = {"no_good_results": 6}
    assert m.decide(good, ids, 6, 0, cfg, matched={"networking": 6}, outcomes=only)["action"] == "content_gap"
    assert m.decide(good, ids, 6, 0, cfg, matched={"networking": 2}, outcomes=only)["action"] == "add_query_phrase"   # not matched for most
    assert m.decide(good, ids, 6, 0, cfg, matched={"networking": 6},
                    outcomes={"no_good_results": 1, "out_of_scope": 5})["action"] == "add_query_phrase"          # mostly nothing matched
    assert m.decide(good, ids, 6, 0, cfg)["action"] == "add_query_phrase"                                         # no log data: as before


def test_the_concepts_the_service_matched_lead_the_candidates():
    import collections
    onto = json.loads((ROOT / "ontology" / "ontology.json").read_text(encoding="utf-8"))
    ids = [c["id"] for c in onto["classes"]]
    matrix = m._unit(fake_embed([m.concept_text(c) for c in onto["classes"]]))
    centroid = m._unit(fake_embed(["how do i ask for coffee chats"]))[0]
    cluster = {"centroid": centroid, "miss_concepts": collections.Counter({ids[-1]: 5, "not_a_concept": 9, ids[-2]: 2})}
    picked = [cid for cid, _ in m.candidate_concepts(cluster, ids, matrix, 6)]
    assert picked[:2] == [ids[-1], ids[-2]]                   # most often matched first; an id the ontology lacks is ignored
    assert len(picked) == 6 and len(set(picked)) == 6


def test_the_judge_is_told_what_the_service_matched_and_how_the_questions_ended(workdir):
    seen = {}
    def llm(instructions, payload, name, schema):
        if name == "ontology_proposal":
            seen.update(payload)
        return llm_for()(instructions, payload, name, schema)
    rows = make_rows("how do i ask for coffee chats", "no_good_results", DAYS, 2, concepts="networking")
    m.run(CONFIG, deps_for(rows, llm, workdir=workdir), ontology_path=workdir / "ontology.json")
    assert seen["service_matched"] == [{"id": "networking", "questions": 6}] and seen["outcomes"] == {"no_good_results": 6}
    assert seen["candidates"][0]["id"] == "networking"


def test_questions_an_earlier_change_already_fixed_are_left_out(workdir):
    """Missed with nothing matched when logged, and the current ontology now names one concept: fixed, not a new gap."""
    rows = make_rows("how do i ask for coffee chats", "out_of_scope", DAYS, 2)
    result = m.run(CONFIG, deps_for(rows, llm_for(), workdir=workdir, matcher=FixedMatcher({"networking"})),
                   ontology_path=workdir / "ontology.json")
    assert result["already_handled"] == 6 and result["mined_questions"] == 0 and not result["has_content"]
    assert not result["applied"] and "already match a concept" in result["report"]


def test_a_miss_that_matched_something_is_not_called_fixed(workdir):
    rows = make_rows("how do i ask for coffee chats", "no_good_results", DAYS, 2, concepts="networking")
    result = m.run(CONFIG, deps_for(rows, llm_for(), workdir=workdir, matcher=FixedMatcher({"networking"})),
                   ontology_path=workdir / "ontology.json")
    assert result["already_handled"] == 0 and result["mined_questions"] == 1


def test_a_log_not_shaped_as_the_writer_promises_fails_loudly(workdir):
    no_outcome = [{"PartitionKey": "2026-12-01", "RowKey": "a", "question": "q"}]
    with pytest.raises(m.ContractError):
        m.run(CONFIG, deps_for(no_outcome, llm_for(), workdir=workdir), ontology_path=workdir / "ontology.json")
    renamed = [{"PartitionKey": "2026-12-01", "RowKey": "a", "question": "q", "outcome": "no_results"}]
    with pytest.raises(m.ContractError):
        m.run(CONFIG, deps_for(renamed, llm_for(), workdir=workdir), ontology_path=workdir / "ontology.json")
    bad_count = [{"PartitionKey": "2026-12-01", "RowKey": "a", "outcome": "out_of_scope"}]
    with pytest.raises(m.ContractError):
        m.run(CONFIG, deps_for([], llm_for(), workdir=workdir, counts=bad_count), ontology_path=workdir / "ontology.json")


def test_an_empty_log_is_fine(workdir):
    result = m.run(CONFIG, deps_for([], llm_for(), workdir=workdir, counts=[]), ontology_path=workdir / "ontology.json")
    assert not result["has_content"] and result["mined_questions"] == 0


def test_the_report_shows_the_miss_rate_by_ontology_version(workdir):
    rows = make_rows("how do i ask for coffee chats", "out_of_scope", DAYS, 2)
    counts = [
        {"PartitionKey": "2026-12-01", "RowKey": "a", "outcome": "out_of_scope", "n": 5, "ontology_version": "1.15.9"},
        {"PartitionKey": "2026-12-01", "RowKey": "b", "outcome": "matched_confident", "n": 5, "ontology_version": "1.15.9"},
        {"PartitionKey": "2026-12-04", "RowKey": "c", "outcome": "out_of_scope", "n": 1, "ontology_version": "1.15.10"},
        {"PartitionKey": "2026-12-04", "RowKey": "d", "outcome": "matched_confident", "n": 9, "ontology_version": "1.15.10"},
        {"PartitionKey": "2026-12-04", "RowKey": "e", "outcome": "service_error", "n": 3, "ontology_version": "1.15.10"}]
    report = m.run(CONFIG, deps_for(rows, llm_for(), workdir=workdir, counts=counts), ontology_path=workdir / "ontology.json")["report"]
    assert "| 1.15.9 | 10 | 5 | 50.0% |" in report and "| 1.15.10 | 10 | 1 | 10.0% |" in report   # service errors are not questions missed
    assert report.index("1.15.9 |") < report.index("1.15.10 |")                                         # numeric order, not text order


def test_one_version_has_nothing_to_compare(workdir):
    rows = make_rows("how do i ask for coffee chats", "out_of_scope", DAYS, 2)
    assert "by ontology version" not in m.run(CONFIG, deps_for(rows, llm_for(), workdir=workdir),
                                              ontology_path=workdir / "ontology.json")["report"]


def test_versions_sort_by_number_with_unrecorded_last():
    assert sorted(["1.15.10", "", "1.15.9", "1.2.0"], key=m._version_key) == ["1.2.0", "1.15.9", "1.15.10", ""]


# ----- the test pull request option ----------------------------------------------------------------------------------

@pytest.fixture
def cli(tmp_path, monkeypatch):
    """main() with the log, Azure and the run itself faked, so only the flags and what they write are tested."""
    monkeypatch.setattr(m, "ROOT", tmp_path)
    monkeypatch.setattr(m, "REPORTS_DIR", tmp_path / "reports")
    monkeypatch.setattr(m, "azure_deps", lambda matcher: None)
    monkeypatch.setattr(m.Matcher, "from_mcp_checkout", classmethod(lambda cls, path: None))
    output = tmp_path / "github_output"
    monkeypatch.setenv("GITHUB_OUTPUT", str(output))

    def go(*flags, has_content=False):
        monkeypatch.setattr(m, "run", lambda config, deps, write=True: {"report": "THE REPORT", "has_content": has_content})
        m.main(["--mcp-path", "x", "--today", "2026-12-07", *flags])
        return dict(line.split("=") for line in output.read_text().split())
    return go, tmp_path


def test_nothing_qualifying_opens_no_pull_request_as_before(cli):
    go, tmp = cli
    assert go() == {"open_pr": "false", "test_pr": "false"}
    assert not (tmp / "reports").exists()


def test_the_test_option_opens_a_pull_request_even_when_nothing_qualified(cli):
    go, tmp = cli
    assert go("--test-pr") == {"open_pr": "true", "test_pr": "true"}
    body = (tmp / "out" / "pr_body.md").read_text()
    assert body.startswith("> **This is a test pull request.**") and body.endswith("THE REPORT")
    assert (tmp / "reports" / "ontology-feedback-TEST-2026-12-07.md").read_text() == body     # something for the branch to commit


def test_a_dry_run_never_opens_a_pull_request_even_with_the_test_option(cli):
    go, tmp = cli
    assert go("--dry-run", "--test-pr") == {"open_pr": "false", "test_pr": "false"}
    assert not (tmp / "reports").exists()


def test_a_real_week_with_the_test_option_keeps_its_own_report_file(cli):
    go, tmp = cli
    assert go("--test-pr", has_content=True)["open_pr"] == "true"
    assert not (tmp / "reports").exists()          # run() writes the real one; the test option adds no second file
