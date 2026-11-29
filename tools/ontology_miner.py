"""Weekly ontology feedback miner.

Reads last week's anonymous question outcomes (written by the MCP server's outcome log, mcp repo `outcome_log.py`, whose row
fields and outcome names are the contract this file depends on and tests/test_outcome_log_contract.py checks), groups the
misses into clusters of similar questions, and turns the clusters that matter into a reviewable change to
ontology/ontology.json plus a short report. A person approves by merging the pull request the workflow opens. Nothing here
merges anything.

It uses what the log records, not only the question text: the concepts the service matched say whether a miss is a matching
problem (nothing matched: wording) or a content problem (a concept matched and no good pages came back: a content gap, which
no phrase can fix), the outcome counts give the real denominator, and the ontology version on each count shows whether a change
that was merged has moved the miss rate. The window is the seven complete UTC days before the run, so consecutive weeks never
overlap and a day that is still being written is never half counted.

What it changes on its own, behind tests:
  * add a question-wording phrase (`query_phrases`) to the concept the questions are about. A question phrase only helps a
    question match; it does not change which pages get tagged.
  * add an alias, in the rare case the wording is another name for the concept (aliases do change page tagging, so these are
    capped and marked in the report).
  * add an entry to `content_gaps` when the concept fits but the pages do not answer the question.

What it never applies, only proposes in the report: a new concept (it needs relationships, domains and persona stages that
need a person), borderline topics, and anything an automatic check rejected.

Every proposal must pass: the replay (the cluster's own questions match the concept better than before, using the MCP server's
real local matcher), the regression set, the negative set (questions that must stay refused), a collision check, and the
repo's test suite. Clearly off-topic clusters are dropped before any proposal is drafted.

The model, embeddings, search and the log are passed in (`Deps`), so the tests run without any of them.
"""
from __future__ import annotations

import argparse
import collections
import copy
import datetime as dt
import importlib
import json
import os
import random
import re
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from catalog import slim_catalog  # noqa: E402

ONTOLOGY_PATH = ROOT / "ontology" / "ontology.json"
CHANGELOG_PATH = ROOT / "CHANGELOG.md"
REGRESSION_PATH = ROOT / "tests" / "ontology_regression.jsonl"
NEGATIVE_PATH = ROOT / "tests" / "ontology_negative.jsonl"
REPORTS_DIR = ROOT / "reports"

# Mirrors the writer's outcome_log.py (MISS_OUTCOMES, OUTCOMES); tests/test_outcome_log_contract.py fails if they drift.
MISS_OUTCOMES = ("out_of_scope", "no_good_results", "matched_low_conf")
OUTCOMES = ("matched_confident", "matched_low_conf", "out_of_scope", "no_good_results", "service_error")
ON_TOPIC, OFF_TOPIC, BORDERLINE = "on_topic", "off_topic", "borderline"


@dataclass
class Config:
    lookback_days: int = 7
    min_count: int = 3            # misses in a cluster before it is looked at
    min_days: int = 2             # on at least this many distinct days, so one burst is not a pattern
    cluster_similarity: float = 0.80
    max_clusters: int = 40
    neighbors: int = 6
    max_examples: int = 8
    max_aliases: int = 3
    max_changes: int = 15
    spot_check: int = 10
    today: dt.date = field(default_factory=lambda: dt.datetime.now(dt.timezone.utc).date())


@dataclass
class Deps:
    read_log: Callable          # (start, end) -> (rows, counts), for the UTC days start <= day < end, as YYYY-MM-DD
    embed: Callable             # list[str] -> list[list[float]]
    llm: Callable               # (instructions, payload, schema_name, schema) -> dict
    search: Callable | None     # (question, concept_id, domains) -> list[{"title","snippet","url"}] or None
    matcher: "Matcher"
    run_tests: Callable         # () -> (ok, output)


# ----- the MCP server's matcher, used for replay ---------------------------------------------------------------------

class Matcher:
    """Which concepts the MCP server's local matcher finds in a question, for a given ontology. It imports the real
    `local_concept_hits` from the mcp repo, so a proposal is judged by the code that will run in production."""

    def __init__(self, hits_fn):
        self._hits, self._catalogs = hits_fn, {}

    @classmethod
    def from_mcp_checkout(cls, path):
        path = str(Path(path).resolve())
        os.environ.setdefault("MCP_TRUSTED_RANGE_URLS", "none")
        sys.path.insert(0, path)
        module = importlib.import_module("mcp_server")
        return cls(module.local_concept_hits)

    def hits(self, question, ontology):
        key = id(ontology)
        if key not in self._catalogs:
            self._catalogs[key] = (ontology, slim_catalog(ontology))   # keep the ontology alive so its id is not reused
        return set(self._hits(question, self._catalogs[key][1]))


# ----- reading and grouping the log ----------------------------------------------------------------------------------

class ContractError(Exception):
    """The log is not shaped the way the writer in the mcp repo's outcome_log.py promises. Better a failed run that someone
    sees than a quiet week with no pull request, which would read as 'nothing needed changing'."""


def check_contract(rows, counts):
    for row in rows:
        if not row.get("question") or row.get("outcome") not in OUTCOMES:
            raise ContractError(
                f"A log row does not have the fields or outcome names this miner reads: {sorted(row)[:12]} outcome="
                f"{row.get('outcome')!r}. The writer (mcp outcome_log.py) and this miner must change together.")
    for row in counts:
        if row.get("outcome") not in OUTCOMES or "n" not in row:
            raise ContractError(f"A count row does not have the fields this miner reads: {sorted(row)[:12]}.")


def in_window(row, start, end):
    """Whether a row's UTC day (its PartitionKey) is start <= day < end. Today is excluded: it is still being written, and
    the next run starts where this one stops, so no day is counted twice."""
    return start <= str(row.get("PartitionKey") or "") < end


def group_questions(rows):
    """One entry per distinct question. `weight` is how many times it missed; answered rows only feed the spot check.
    `miss_concepts` are the concepts the service matched on the misses: what a miss was about when something did match."""
    groups = {}
    for row in rows:
        text = row.get("question") or ""
        if not text:
            continue
        item = groups.setdefault(text, {"question": text, "weight": 0, "days": set(), "outcomes": collections.Counter(),
                                        "concepts": collections.Counter(), "miss_concepts": collections.Counter(),
                                        "seen": 0})
        item["seen"] += 1
        outcome = row.get("outcome")
        item["outcomes"][outcome] += 1
        miss = outcome in MISS_OUTCOMES
        if miss:
            item["weight"] += 1
            item["days"].add(row.get("PartitionKey"))
        for concept in str(row.get("concepts") or "").split(","):
            if concept:
                item["concepts"][concept] += 1
                if miss:
                    item["miss_concepts"][concept] += 1
    return list(groups.values())


def outcome_totals(counts):
    totals = collections.Counter()
    for row in counts:
        totals[row.get("outcome")] += int(row.get("n") or 0)
    return totals


def version_totals(counts):
    """{ontology version: outcome counts}. Counts written before versions were recorded have none ('')."""
    versions = {}
    for row in counts:
        versions.setdefault(str(row.get("ontology_version") or ""), collections.Counter())[row.get("outcome")] += int(row.get("n") or 0)
    return versions


def already_handled(item, ontology, matcher):
    """A question that matched nothing when it was logged but names exactly one concept in the current ontology: a change
    made since (usually an earlier pull request of this miner) has fixed it, so it is not a gap to propose again.
    Judged on the ontology in the repo rather than on version strings, so a merge that is not deployed yet still counts."""
    return not item["miss_concepts"] and len(matcher.hits(item["question"], ontology)) == 1


def _unit(vectors):
    import numpy as np
    matrix = np.asarray(vectors, dtype="float64")
    norms = np.linalg.norm(matrix, axis=1, keepdims=True)
    norms[norms == 0] = 1.0
    return matrix / norms


def cluster_questions(items, vectors, threshold):
    """Greedy grouping of similar questions, heaviest first. Returns clusters with members, centroid, weight and days."""
    import numpy as np
    matrix = _unit(vectors)
    clusters = []
    for index in sorted(range(len(items)), key=lambda i: -items[i]["weight"]):
        vector, best, best_score = matrix[index], None, threshold
        for cluster in clusters:
            score = float(cluster["centroid"] @ vector)
            if score >= best_score:
                best, best_score = cluster, score
        if best is None:
            clusters.append({"members": [index], "sum": vector.copy(), "centroid": vector.copy()})
        else:
            best["members"].append(index)
            best["sum"] += vector
            norm = float(np.linalg.norm(best["sum"])) or 1.0
            best["centroid"] = best["sum"] / norm
    for cluster in clusters:
        members = [items[i] for i in cluster["members"]]
        cluster["questions"] = sorted(members, key=lambda m: -m["weight"])
        cluster["weight"] = sum(m["weight"] for m in members)
        cluster["days"] = set().union(*(m["days"] for m in members))
        cluster["outcomes"] = sum((m["outcomes"] for m in members), collections.Counter())
        cluster["miss_concepts"] = sum((m["miss_concepts"] for m in members), collections.Counter())
    return sorted(clusters, key=lambda c: -c["weight"])


def qualifies(cluster, config):
    return cluster["weight"] >= config.min_count and len(cluster["days"]) >= config.min_days


# ----- concepts ------------------------------------------------------------------------------------------------------

def concept_text(concept):
    parts = [concept.get("name") or concept["id"], str(concept.get("definition") or "")[:240]]
    if concept.get("aliases"):
        parts.append("Also called: " + "; ".join(concept["aliases"][:10]))
    if concept.get("query_phrases"):
        parts.append("Asked as: " + "; ".join(concept["query_phrases"][:10]))
    return ". ".join(p for p in parts if p)[:700]


def nearest_concepts(centroid, concept_ids, concept_matrix, k):
    import numpy as np
    scores = concept_matrix @ centroid
    order = np.argsort(-scores)[:k]
    return [(concept_ids[i], float(scores[i])) for i in order]


def candidate_concepts(cluster, concept_ids, concept_matrix, k, logged=3):
    """The concepts the service matched for these misses come first (it already tied the questions to them), then the
    nearest by meaning, k in all. Returns (concept id, similarity) pairs."""
    ranked = nearest_concepts(cluster["centroid"], concept_ids, concept_matrix, len(concept_ids))
    score = dict(ranked)
    first = [cid for cid, _ in cluster["miss_concepts"].most_common() if cid in score][:logged]
    rest = [cid for cid, _ in ranked if cid not in first]
    return [(cid, score[cid]) for cid in (first + rest)[:k]]


def norm_phrase(text):
    return " ".join(re.sub(r"[^a-z0-9]+", " ", str(text).lower()).split())


# ----- the model's two judgments -------------------------------------------------------------------------------------

TOPIC_SCHEMA = {
    "type": "object", "additionalProperties": False, "required": ["label", "reason"],
    "properties": {"label": {"type": "string", "enum": [ON_TOPIC, OFF_TOPIC, BORDERLINE]},
                   "reason": {"type": "string"}},
}
TOPIC_INSTRUCTIONS = (
    "You judge whether visitors' questions fall inside what the Sujeeth Foundation can help with. Answer with one label. "
    "on_topic: a student, mentor, donor or school-partner question about the Foundation, its program, or career help such as "
    "networking, resumes, interviews, job search, career exploration. off_topic: clearly unrelated (cooking, drinks, weather, "
    "directions, entertainment, general trivia). borderline: career-adjacent but not obviously the Foundation's job (salary "
    "negotiation, visa sponsorship, legal or medical questions about work). When unsure choose borderline, never on_topic."
)

PROPOSE_SCHEMA = {
    "type": "object", "additionalProperties": False,
    "required": ["nearest_concept_fits", "concept_id", "pages_answer", "phrase", "phrase_is_alias", "new_concept_name",
                 "new_concept_definition", "content_gap_action", "rationale"],
    "properties": {
        "nearest_concept_fits": {"type": "boolean"}, "concept_id": {"type": "string"},
        "pages_answer": {"type": "string", "enum": ["yes", "partly", "no", "unknown"]},
        "phrase": {"type": "string"}, "phrase_is_alias": {"type": "boolean"},
        "new_concept_name": {"type": "string"}, "new_concept_definition": {"type": "string"},
        "content_gap_action": {"type": "string"}, "rationale": {"type": "string"}},
}
PROPOSE_INSTRUCTIONS = (
    "You help maintain a career-guidance ontology. Visitors asked the example questions and the ontology did not match them "
    "well. Decide: (1) nearest_concept_fits: does one of the candidate concepts clearly cover what these questions ask? Set "
    "concept_id to that candidate's id, or to the closest candidate when it does not fit. (2) pages_answer: using only the "
    "search results provided, do the pages answer the questions? yes, partly, no, or unknown when no results were provided. "
    "(3) phrase: a short wording (2 to 5 words) copied from how the visitors asked, specific to the topic, that would make "
    "these questions match the concept. It must contain a topic word, never only filler like 'what is', 'how to', 'tips'. "
    "Empty when the concept does not fit. phrase_is_alias is true only when the phrase is another NAME for the concept itself, "
    "not just a way of asking about it. (4) If the concept does not fit, give a new concept name and a one-sentence "
    "definition. (5) content_gap_action: one sentence saying what page or content would answer the questions, or empty. "
    "Never invent facts about the Foundation. Judge only from what you are given. `service_matched` lists concepts the search "
    "service itself matched for these questions (with how many questions); prefer one of them when it fits. `outcomes` says how "
    "the questions ended: no_good_results means a concept matched and the pages found did not answer, out_of_scope means nothing "
    "matched, matched_low_conf means the service had to ask the visitor to clarify."
)


def judge_topic(cluster, purpose, deps, config):
    examples = [q["question"] for q in cluster["questions"][:config.max_examples]]
    reply = deps.llm(TOPIC_INSTRUCTIONS, {"foundation_purpose": purpose, "questions": examples},
                     "topic_check", TOPIC_SCHEMA)
    label = reply.get("label")
    return label if label in (ON_TOPIC, OFF_TOPIC, BORDERLINE) else BORDERLINE   # a bad answer is never on_topic


def judge_cluster(cluster, neighbors, evidence, deps, config):
    examples = [q["question"] for q in cluster["questions"][:config.max_examples]]
    candidates = [{"id": c["id"], "name": c.get("name"), "definition": str(c.get("definition") or "")[:200],
                   "aliases": (c.get("aliases") or [])[:8], "query_phrases": (c.get("query_phrases") or [])[:8],
                   "similarity": round(score, 3)} for c, score in neighbors]
    matched = [{"id": cid, "questions": n} for cid, n in cluster["miss_concepts"].most_common(3)]
    outcomes = {o: cluster["outcomes"][o] for o in MISS_OUTCOMES if cluster["outcomes"].get(o)}
    return deps.llm(PROPOSE_INSTRUCTIONS, {"questions": examples, "candidates": candidates, "search_results": evidence,
                                           "service_matched": matched, "outcomes": outcomes},
                    "ontology_proposal", PROPOSE_SCHEMA)


# ----- proposals, gates and applying ---------------------------------------------------------------------------------

def service_found_nothing_good(concept, cluster_weight, matched, outcomes):
    """The service matched this concept for at least half of the misses, and most of them ended in no good results: the
    wording already reached the concept, so the gap is in the content."""
    if not matched or not outcomes or not concept:
        return False
    no_results = outcomes.get("no_good_results", 0)
    misses = sum(outcomes.get(o, 0) for o in MISS_OUTCOMES)
    return matched.get(concept, 0) * 2 >= cluster_weight and no_results * 2 >= misses > 0


def decide(judgment, neighbor_ids, cluster_weight, aliases_used, config, matched=None, outcomes=None):
    """The rule that maps the model's judgments to an action. The model never chooses the action.
    `matched` (concept -> misses it was matched on) and `outcomes` come from the log and let a miss that is plainly about
    content skip the wording route, which could never fix it."""
    concept = judgment.get("concept_id") if judgment.get("concept_id") in neighbor_ids else None
    phrase = " ".join(str(judgment.get("phrase") or "").split())
    claims_fit, pages = bool(judgment.get("nearest_concept_fits")), judgment.get("pages_answer")
    if claims_fit and not concept:
        return {"action": "none", "concept_id": None}      # it named a concept it was not shown: not a usable answer
    fits = claims_fit and concept
    if fits and service_found_nothing_good(concept, cluster_weight, matched, outcomes):
        # Search pages that answer them now (content was added since) means nothing is left to do; otherwise it is a gap.
        return {"action": "none" if pages == "yes" else "content_gap", "concept_id": concept}
    if fits and pages == "no":
        return {"action": "content_gap", "concept_id": concept}
    if fits and pages in ("yes", "partly", "unknown") and 1 < len(phrase.split()) <= 6:
        alias = bool(judgment.get("phrase_is_alias")) and aliases_used < config.max_aliases
        return {"action": "add_alias" if alias else "add_query_phrase", "concept_id": concept, "phrase": phrase}
    if not fits and judgment.get("new_concept_name"):
        return {"action": "new_concept", "concept_id": concept}
    return {"action": "none", "concept_id": concept}


def add_phrase(ontology, concept_id, phrase, kind):
    candidate = copy.deepcopy(ontology)
    concept = next(c for c in candidate["classes"] if c["id"] == concept_id)
    field_name = "aliases" if kind == "add_alias" else "query_phrases"
    concept.setdefault(field_name, []).append(phrase)
    return candidate


def phrase_collision(ontology, concept_id, phrase):
    """Another concept that already names these words, or the concept itself already has them."""
    wanted = norm_phrase(phrase)
    for concept in ontology["classes"]:
        names = [concept.get("name"), concept["id"].replace("_", " ")]
        names += list(concept.get("aliases") or []) + list(concept.get("query_phrases") or [])
        if any(norm_phrase(n) == wanted for n in names if n):
            return concept["id"]
    return None


def load_jsonl(path):
    if not Path(path).exists():
        return []
    return [json.loads(line) for line in Path(path).read_text(encoding="utf-8").splitlines() if line.strip()]


def check_gates(base, candidate, examples, target, matcher, regression, negative):
    """(examples matching before, after, reasons it must be rejected)."""
    reasons = []
    before = sum(target in matcher.hits(q, base) for q in examples)
    after = sum(target in matcher.hits(q, candidate) for q in examples)
    if after <= before:
        reasons.append(f"replay: {after} of {len(examples)} example questions match {target}, no better than before ({before})")
    for q in examples:
        gained = matcher.hits(q, candidate) - matcher.hits(q, base) - {target}
        if gained:
            reasons.append(f"adds {sorted(gained)} to the question {q!r}, which would send it to the model")
    for entry in regression:
        expected, q = set(entry["expected"]), entry["question"]
        now, was = matcher.hits(q, candidate), matcher.hits(q, base)
        if not expected <= now or len(now) > max(len(was), len(expected)):
            reasons.append(f"regression: {q!r} now matches {sorted(now)}, expected {sorted(expected)}")
    for entry in negative:
        q = entry["question"]
        new = matcher.hits(q, candidate) - matcher.hits(q, base)
        if new:
            reasons.append(f"negative set: the off-topic question {q!r} would now match {sorted(new)}")
    return before, after, reasons


def next_version(version):
    match = re.match(r"^(\d+)\.(\d+)\.(\d+)(.*)$", str(version))
    if not match:
        return version
    major, minor, patch, rest = match.groups()
    return f"{major}.{minor}.{int(patch) + 1}{rest}"


def slug(text):
    return "_".join(norm_phrase(text).split()[:6])[:48] or "gap"


# ----- the run -------------------------------------------------------------------------------------------------------

def run(config: Config, deps: Deps, ontology_path=ONTOLOGY_PATH, write=True):
    """Returns a dict with the report text, whether files changed, and the numbers. Writes files only when write=True."""
    start = (config.today - dt.timedelta(days=config.lookback_days)).isoformat()
    end = config.today.isoformat()          # exclusive: the seven complete days before today, so weeks never overlap
    rows, counts = deps.read_log(start, end)
    rows, counts = [r for r in rows if in_window(r, start, end)], [c for c in counts if in_window(c, start, end)]
    check_contract(rows, counts)
    base = json.loads(Path(ontology_path).read_text(encoding="utf-8"))
    totals = outcome_totals(counts)
    items = group_questions(rows)
    mined = [i for i in items if i["weight"] > 0]
    handled = [i for i in mined if already_handled(i, base, deps.matcher)]
    mined = [i for i in mined if not any(i is h for h in handled)]
    result = {"changed": False, "applied": [], "gaps": [], "decisions": [], "borderline": [], "off_topic": [],
              "rejected": [], "no_action": [], "totals": totals, "mined_questions": len(mined),
              "already_handled": sum(i["weight"] for i in handled), "versions": version_totals(counts)}

    clusters = []
    if mined:
        vectors = deps.embed([i["question"] for i in mined])
        clusters = [c for c in cluster_questions(mined, vectors, config.cluster_similarity) if qualifies(c, config)]
        clusters = clusters[:config.max_clusters]
    result["clusters"] = len(clusters)

    classes = base["classes"]
    concept_ids = [c["id"] for c in classes]
    by_id = {c["id"]: c for c in classes}
    concept_matrix = _unit(deps.embed([concept_text(c) for c in classes])) if clusters else None
    full_purpose = base.get("foundation_purpose", {})
    purpose = {k: full_purpose.get(k) for k in ("mission", "serves", "problem", "how_it_works")}
    regression, negative = load_jsonl(REGRESSION_PATH), load_jsonl(NEGATIVE_PATH)

    current = base
    aliases_used = 0
    queue = []
    for cluster in clusters:
        examples = [q["question"] for q in cluster["questions"][:config.max_examples]]
        label = judge_topic(cluster, purpose, deps, config)
        if label == OFF_TOPIC:
            result["off_topic"].append({"examples": examples[:3], "weight": cluster["weight"]})
            continue
        if label == BORDERLINE:
            result["borderline"].append({"examples": examples[:3], "weight": cluster["weight"]})
            continue
        neighbors = [(by_id[cid], score) for cid, score in
                     candidate_concepts(cluster, concept_ids, concept_matrix, config.neighbors)]
        top = neighbors[0][0]["id"]
        domains = [d["domain"] for d in base.get("domains", []) if top in d.get("associated_concepts", []) and d.get("search_enabled")]
        evidence = []
        if deps.search is not None:
            try:
                for q in examples[:2]:
                    evidence += (deps.search(q, top, domains) or [])[:3]
            except Exception:
                evidence = []
        judgment = judge_cluster(cluster, neighbors, evidence, deps, config)
        decision = decide(judgment, {c["id"] for c, _ in neighbors}, cluster["weight"], aliases_used, config,
                          matched=cluster["miss_concepts"], outcomes=cluster["outcomes"])
        queue.append({"cluster": cluster, "examples": examples, "judgment": judgment, "decision": decision,
                      "evidence": evidence})
        if decision["action"] == "add_alias":
            aliases_used += 1

    applied_files = False
    for item in queue:
        decision, examples, cluster = item["decision"], item["examples"], item["cluster"]
        action, concept_id = decision["action"], decision.get("concept_id")
        row = {"examples": examples[:3], "weight": cluster["weight"], "days": len(cluster["days"]), "concept": concept_id,
               "rationale": item["judgment"].get("rationale", "")}
        if action == "none":
            result["no_action"].append(row)
        elif action == "new_concept":
            result["decisions"].append({**row, "name": item["judgment"].get("new_concept_name"),
                                        "definition": item["judgment"].get("new_concept_definition"),
                                        "action_needed": item["judgment"].get("content_gap_action")})
        elif action == "content_gap":
            if len(result["applied"]) + len(result["gaps"]) >= config.max_changes:
                continue
            gap_id = f"cg_{slug(examples[0])}"
            if any(g.get("id") == gap_id for g in current.get("content_gaps", [])):
                continue
            titles = "; ".join(sorted({e.get("title", "") for e in item["evidence"] if e.get("title")})[:3])
            observed = (f"{cluster['weight']} questions in the week to {config.today.isoformat()} such as {examples[0]!r} "
                        f"matched {concept_id}, but the pages found did not answer them" + (f" ({titles})." if titles else "."))
            gap = {"id": gap_id, "concepts": [concept_id], "observed": observed,
                   "suggested_action": item["judgment"].get("content_gap_action") or "Decide whether this needs a page."}
            current = copy.deepcopy(current)
            current.setdefault("content_gaps", []).append(gap)
            result["gaps"].append({**row, "gap": gap})
        else:
            if len(result["applied"]) + len(result["gaps"]) >= config.max_changes:
                continue
            phrase = decision["phrase"]
            clash = phrase_collision(current, concept_id, phrase)
            if clash:
                result["rejected"].append({**row, "phrase": phrase, "reasons": [
                    f"{phrase!r} is already a name or phrase of {clash}"]})
                continue
            candidate = add_phrase(current, concept_id, phrase, action)
            before, after, reasons = check_gates(current, candidate, examples, concept_id, deps.matcher, regression, negative)
            if reasons:
                result["rejected"].append({**row, "phrase": phrase, "reasons": reasons})
                continue
            current = candidate
            result["applied"].append({**row, "kind": "alias" if action == "add_alias" else "query phrase", "phrase": phrase,
                                      "before": before, "after": after, "of": len(examples)})

    changed = bool(result["applied"] or result["gaps"])
    # A pull request is worth a person's time only when there is something to apply or to decide. Off-topic traffic and
    # rejected proposals are reported inside one that opens, but never open one on their own.
    worth_a_pr = changed or bool(result["decisions"] or result["borderline"])
    if changed and write:
        # Apply, then let the repo's own tests have the last word; if they fail, keep only the changes that pass alone.
        version = next_version(base.get("ontology_version"))
        current["ontology_version"] = version
        current["last_updated"] = config.today.isoformat()
        write_ontology(ontology_path, current)
        ok, output = deps.run_tests()
        if not ok:
            result = _keep_passing(config, deps, ontology_path, base, result)
            changed = bool(result["applied"] or result["gaps"])
            current = json.loads(Path(ontology_path).read_text(encoding="utf-8")) if changed else base
        if changed:
            add_changelog(config, current.get("ontology_version"), result)
        else:
            write_ontology(ontology_path, base)
        worth_a_pr = changed or bool(result["decisions"] or result["borderline"])
    if write and worth_a_pr and result["off_topic"]:
        add_negative_questions(result["off_topic"])
    result["changed"] = changed
    result["spot_check"] = _spot_check(items, config)
    result["has_content"] = worth_a_pr
    result["report"] = render_report(config, result, rows, counts)
    if write and worth_a_pr:
        REPORTS_DIR.mkdir(exist_ok=True)
        (REPORTS_DIR / f"ontology-feedback-{config.today.isoformat()}.md").write_text(result["report"], encoding="utf-8")
    return result


def write_ontology(path, data):
    Path(path).write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def _keep_passing(config, deps, ontology_path, base, result):
    """The tests failed with every change in. Apply each change alone, keep the ones the tests accept, and say why not."""
    kept = {"applied": [], "gaps": []}
    current = copy.deepcopy(base)
    for kind in ("applied", "gaps"):
        for change in result[kind]:
            trial = copy.deepcopy(current)
            if kind == "applied":
                trial = add_phrase(trial, change["concept"], change["phrase"], "add_alias" if change["kind"] == "alias" else "add_query_phrase")
            else:
                trial.setdefault("content_gaps", []).append(change["gap"])
            write_ontology(ontology_path, trial)
            ok, output = deps.run_tests()
            if ok:
                current = trial
                kept[kind].append(change)
            else:
                result["rejected"].append({**change, "reasons": ["the repo's tests failed: " + output.strip().splitlines()[-1][:200]]})
    result["applied"], result["gaps"] = kept["applied"], kept["gaps"]
    if kept["applied"] or kept["gaps"]:
        current["ontology_version"] = next_version(base.get("ontology_version"))
        current["last_updated"] = config.today.isoformat()
        write_ontology(ontology_path, current)
    return result


def add_changelog(config, version, result):
    lines = [f"## Version {version} changes (weekly feedback, {config.today.isoformat()})", ""]
    for change in result["applied"]:
        lines.append(f"- Added the {change['kind']} \"{change['phrase']}\" to `{change['concept']}`, from {change['weight']} "
                     f"questions that missed.")
    for change in result["gaps"]:
        lines.append(f"- Added content gap `{change['gap']['id']}` for `{change['concept']}`.")
    lines.append("")
    text = CHANGELOG_PATH.read_text(encoding="utf-8")
    marker = "## Version "
    index = text.index(marker)
    CHANGELOG_PATH.write_text(text[:index] + "\n".join(lines) + "\n" + text[index:], encoding="utf-8")


def add_negative_questions(off_topic):
    existing = {e["question"] for e in load_jsonl(NEGATIVE_PATH)}
    new = [q for cluster in off_topic for q in cluster["examples"] if q not in existing]
    if new:
        with NEGATIVE_PATH.open("a", encoding="utf-8") as handle:
            for q in new:
                handle.write(json.dumps({"question": q}, ensure_ascii=False) + "\n")


def _spot_check(items, config):
    confident = [i for i in items if i["outcomes"].get("matched_confident")]
    random.Random(config.today.toordinal()).shuffle(confident)
    return [{"question": i["question"], "concepts": ", ".join(c for c, _ in i["concepts"].most_common(3))}
            for i in confident[:config.spot_check]]


# ----- the report ----------------------------------------------------------------------------------------------------

def _rate(part, whole):
    return f"{100 * part / whole:.1f}%" if whole else "n/a"


def _version_key(version):
    """Oldest first by number (1.15.9 before 1.15.10); a version that was not recorded goes last."""
    return (not version, [int(n) for n in re.findall(r"\d+", version)], version)


def render_report(config, result, rows, counts):
    totals, out = result["totals"], []
    total = sum(n for outcome, n in totals.items() if outcome != "service_error")
    misses = sum(totals.get(o, 0) for o in MISS_OUTCOMES)
    out.append(f"# Ontology feedback, week to {config.today.isoformat()}\n")
    out.append(f"{total} questions counted, {misses} missed ({_rate(misses, total)}). Out of scope "
               f"{totals.get('out_of_scope', 0)}, no good results {totals.get('no_good_results', 0)}, asked to clarify "
               f"{totals.get('matched_low_conf', 0)}, service errors {totals.get('service_error', 0)} (not counted as misses). "
               f"{result['mined_questions']} distinct missed questions formed {result['clusters']} clusters worth reviewing.\n")
    if result.get("already_handled"):
        out.append(f"{result['already_handled']} missed questions already match a concept in the current ontology, so an earlier "
                   f"change has fixed them; they are left out.\n")
    off = sum(c["weight"] for c in result["off_topic"])
    if off:
        out.append(f"{off} of the missed questions were off-topic and are excluded from any proposal.\n")
    versions = result.get("versions") or {}
    if len(versions) > 1:
        out.append("<details><summary>Miss rate by ontology version (did a merged change help?)</summary>\n")
        out.append("| Version | Questions | Missed | Miss rate |\n|---|---|---|---|")
        for version in sorted(versions, key=_version_key):
            seen = versions[version]
            asked = sum(n for outcome, n in seen.items() if outcome != "service_error")
            missed = sum(seen.get(o, 0) for o in MISS_OUTCOMES)
            out.append(f"| {version or '(not recorded)'} | {asked} | {missed} | {_rate(missed, asked)} |")
        out.append("\nA change shows here once its version is live. Small counts move a lot, so read a trend, not one week.\n")
        out.append("</details>\n")
    out.append("## Applied in this pull request\n")
    if result["applied"] or result["gaps"]:
        out.append("| Concept | Change | Misses | Replay (examples matching, before to after) |\n|---|---|---|---|")
        for c in result["applied"]:
            note = " (alias: also changes page tagging, so check it)" if c["kind"] == "alias" else ""
            out.append(f"| `{c['concept']}` | {c['kind']} \"{c['phrase']}\"{note} | {c['weight']} | {c['before']} to {c['after']} of {c['of']} |")
        for c in result["gaps"]:
            out.append(f"| `{c['concept']}` | content gap `{c['gap']['id']}` | {c['weight']} | n/a |")
        out.append("\nExamples behind each change:\n")
        for c in result["applied"] + result["gaps"]:
            out.append(f"- `{c['concept']}`: " + "; ".join(f"\"{e}\"" for e in c["examples"]))
    else:
        out.append("Nothing was applied.")
    if result["decisions"]:
        out.append("\n## Your decision: possible new concepts\n")
        out.append("No existing concept covers these. A new concept needs relationships, domains and persona stages, so none was added.\n")
        for d in result["decisions"]:
            out.append(f"- **{d['name']}** ({d['weight']} misses, closest existing: `{d['concept']}`). {d['definition']} "
                       f"Examples: " + "; ".join(f"\"{e}\"" for e in d["examples"]) +
                       (f" Content needed: {d['action_needed']}" if d.get("action_needed") else ""))
    if result["borderline"]:
        out.append("\n## Your decision: borderline topics\n")
        out.append("Career-adjacent, not clearly the Foundation's job. No edit was drafted.\n")
        for b in result["borderline"]:
            out.append(f"- {b['weight']} misses: " + "; ".join(f"\"{e}\"" for e in b["examples"]))
    if result["rejected"]:
        out.append("\n## Proposals the checks rejected\n")
        for r in result["rejected"]:
            out.append(f"- `{r.get('concept')}` \"{r.get('phrase', '')}\": " + " ".join(r["reasons"][:2]))
    if result["off_topic"]:
        out.append("\n<details><summary>Off-topic questions added to the negative set (check the labels)</summary>\n")
        for c in result["off_topic"]:
            out.append("- " + "; ".join(f"\"{e}\"" for e in c["examples"]))
        out.append("\n</details>")
    if result["spot_check"]:
        out.append("\n<details><summary>Spot check: answered questions, to eyeball for wrong matches</summary>\n")
        out.append("| Question | Matched |\n|---|---|")
        for s in result["spot_check"]:
            out.append(f"| {s['question']} | {s['concepts']} |")
        out.append("\n</details>")
    out.append("\nMerging approves these changes, including the off-topic additions to `tests/ontology_negative.jsonl`. "
               "Closing the pull request discards them.")
    return "\n".join(out) + "\n"


# ----- wiring --------------------------------------------------------------------------------------------------------

def _responses_url(endpoint):
    endpoint = str(endpoint or "").strip().rstrip("/")
    if endpoint.endswith("/openai/v1/responses"):
        return endpoint
    return endpoint + ("/responses" if endpoint.endswith("/openai/v1") else "/openai/v1/responses")


def azure_deps(matcher):
    import requests
    from azure.data.tables import TableServiceClient

    def need(name):
        value = os.environ.get(name, "")
        if not value:
            raise SystemExit(f"Missing {name}. See the Weekly ontology feedback section of the README for the secrets to set.")
        return value

    connection = need("OUTCOME_LOG_CONNECTION")
    table = os.environ.get("OUTCOME_LOG_TABLE", "mcpoutcomes")
    embed_endpoint, embed_key = need("AZURE_OPENAI_ENDPOINT").rstrip("/"), need("AZURE_OPENAI_API_KEY")
    deployment = os.environ.get("AZURE_OPENAI_EMBEDDING_DEPLOYMENT", "sf-embeddings")
    model_endpoint, model_key = need("MINER_MODEL_ENDPOINT"), need("MINER_MODEL_API_KEY")
    model_name = os.environ.get("MINER_MODEL_NAME", "gpt-6-luna")
    search_url, search_key = os.environ.get("WEBSEARCH_URL", "").rstrip("/"), os.environ.get("WEBSEARCH_FUNCTION_KEY", "")

    def read_log(start, end):
        service = TableServiceClient.from_connection_string(connection)
        flt = f"PartitionKey ge '{start}' and PartitionKey lt '{end}'"      # complete days only: today is still being written
        rows = [dict(e) for e in service.get_table_client(table).query_entities(flt)]
        counts = [dict(e) for e in service.get_table_client(table + "counts").query_entities(flt)]
        return rows, counts

    def embed(texts):
        vectors = []
        for i in range(0, len(texts), 64):
            reply = requests.post(f"{embed_endpoint}/openai/v1/embeddings", headers={"api-key": embed_key},
                                  json={"model": deployment, "input": texts[i:i + 64], "dimensions": 1536}, timeout=60)
            reply.raise_for_status()
            vectors += [d["embedding"] for d in sorted(reply.json()["data"], key=lambda d: d["index"])]
        return vectors

    def llm(instructions, payload, name, schema):
        reply = requests.post(_responses_url(model_endpoint), headers={"api-key": model_key}, timeout=90, json={
            "model": model_name, "instructions": instructions, "store": False,
            "input": json.dumps(payload, ensure_ascii=False, separators=(",", ":")),
            "max_output_tokens": 1200, "reasoning": {"effort": "low"},
            "text": {"format": {"type": "json_schema", "name": name, "strict": True, "schema": schema}}})
        reply.raise_for_status()
        body = reply.json()
        text = body.get("output_text") if isinstance(body.get("output_text"), str) else next(
            part["text"] for item in body.get("output", []) for part in item.get("content", []) if isinstance(part.get("text"), str))
        return json.loads(text)

    search = None
    if search_url and search_key:
        def search(question, concept_id, domains):
            reply = requests.post(f"{search_url}/api/search", headers={"x-functions-key": search_key}, timeout=60, json={
                "query": question, "queries": [question], "concepts": [concept_id], "domains": domains,
                "purpose": "search", "limit": 3})
            reply.raise_for_status()
            return [{"title": r.get("title"), "snippet": str(r.get("snippet") or "")[:300], "url": r.get("url")}
                    for r in reply.json().get("results", [])]

    def run_tests():
        done = subprocess.run([sys.executable, "-m", "pytest", "-q", "-x", str(ROOT / "tests")], capture_output=True, text=True)
        return done.returncode == 0, done.stdout + done.stderr

    return Deps(read_log, embed, llm, search, matcher, run_tests)


TEST_PR_BANNER = ("> **This is a test pull request.** It only checks that the weekly job can open one. Close it without merging "
                  "and delete its branch. If it lists proposals below, they are this week's real ones: to keep them, close this and "
                  "run the job again without the test option.\n\n")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--mcp-path", default=os.environ.get("MCP_REPO_PATH", ""), help="checkout of the mcp repo (its matcher is used for replay)")
    parser.add_argument("--dry-run", action="store_true", help="print the report; change no files")
    parser.add_argument("--today", default="", help="YYYY-MM-DD, for testing")
    parser.add_argument("--test-pr", action="store_true",
                        help="open a draft pull request even when nothing qualified, to check that opening one works")
    args = parser.parse_args(argv)
    if not args.mcp_path:
        raise SystemExit("Pass --mcp-path (or set MCP_REPO_PATH) to a checkout of SujeethFoundation/mcp.")
    config = Config(today=dt.date.fromisoformat(args.today) if args.today else dt.datetime.now(dt.timezone.utc).date())
    try:
        result = run(config, azure_deps(Matcher.from_mcp_checkout(args.mcp_path)), write=not args.dry_run)
    except ContractError as error:
        raise SystemExit(f"The outcome log does not match what this miner reads, so nothing was proposed.\n{error}")
    out = ROOT / "out"
    out.mkdir(exist_ok=True)
    test_pr = args.test_pr and not args.dry_run
    report = result["report"]
    if test_pr:
        report = TEST_PR_BANNER + report
        if not result["has_content"]:                  # the workflow commits reports/, so give the test branch something to commit
            REPORTS_DIR.mkdir(exist_ok=True)
            (REPORTS_DIR / f"ontology-feedback-TEST-{config.today.isoformat()}.md").write_text(report, encoding="utf-8")
    (out / "pr_body.md").write_text(report, encoding="utf-8")
    print(report)
    flag = "true" if (result["has_content"] or test_pr) and not args.dry_run else "false"
    if os.environ.get("GITHUB_OUTPUT"):
        with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as handle:
            handle.write(f"open_pr={flag}\ntest_pr={'true' if test_pr else 'false'}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
