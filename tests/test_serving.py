"""Serving learnings and correcting them in the course of work, against the
scratch database: the chapter's renewal team, end to end.

Sam's session produces the August fact and the purchase-order pitfall;
later sessions of Alex's receive them through the prompt hook, the
failure hook, the recap, and the tools, and correct them. A stand-in
embedding (hashed words) keeps the vector legs deterministic, so the
thresholds here are set for it rather than for a real model.
"""

from __future__ import annotations

import asyncio
import hashlib
import math
import re
import uuid
from datetime import date, datetime, timezone

import pytest

import episodes
import extract_learnings as el
import feedback as fb
import recall
import serving
import tasks
from conftest import PROJECT, ROOT, beside_prompt, capture, learning, turn, verdict
from test_learnings import (
    READ_CYPHER,
    SAM_OUTPUT,
    TABLE_PREFERENCE,
    sam_turn,
)

pytest.importorskip("detect_secrets")
pytestmark = pytest.mark.graph

SAM = "sam@company.com"
ALEX = "alex@company.com"
MARIA_ = "maria@company.com"
REVISE = "mcp__plugin_unified-agent-memory_memory__revise_learning"

MARIAS_RULE = ("Finance counts a customer that another customer bought as kept, "
               "because its seats move to the buyer's account.")
NEW_RULE = ("Finance counts a bought customer as kept only when the buyer's next "
            "contract shows its seats. Earlier quarters keep the old rule.")
STOP = {"the", "and", "for", "are", "was", "with", "that", "have", "has", "its", "this",
        "when", "into", "from", "had", "not", "but", "such"}


def fake_embed(texts):
    """Hashed bag of words: texts that share words point the same way."""
    vectors = []
    for text in texts:
        v = [0.0] * 256
        for word in re.findall(r"[a-z0-9]+", str(text).lower()):
            if len(word) < 3 or word in STOP:
                continue
            word = word[:-1] if word.endswith("s") else word
            v[int(hashlib.md5(word.encode()).hexdigest(), 16) % 255 + 1] += 1.0
        v[0] = 0.05
        norm = math.sqrt(sum(x * x for x in v))
        vectors.append([x / norm for x in v])
    return vectors


@pytest.fixture
def vectors(graph, monkeypatch):
    import learnings
    import llm

    monkeypatch.setattr(llm, "embeddings_ready", lambda: True)
    monkeypatch.setattr(llm, "embed_texts", fake_embed)
    monkeypatch.setenv("UAM_LEARNING_INJECT_THRESHOLD", "0.7")
    monkeypatch.setenv("UAM_TASK_INJECT_THRESHOLD", "0.7")
    monkeypatch.setenv("UAM_REPORTED_INJECT_THRESHOLD", "0.7")
    monkeypatch.setenv("UAM_FAILURE_INJECT_THRESHOLD", "0.7")
    learnings.ensure_learning_schema(graph.session, True)
    yield graph
    # Other tests expect the scratch database to hold only their own
    # vector indexes.
    for name in ("learning_embedding", serving.TASK_VECTOR_INDEX):
        graph.session.run(f"DROP INDEX {name} IF EXISTS").consume()


def as_user(monkeypatch, user: str) -> None:
    monkeypatch.setenv("UAM_USER_ID", user)


def run(graph):
    return episodes.reader(graph.session)


def wait_for_vectors(graph) -> None:
    graph.session.run("CALL db.awaitIndexes(30)").consume()


def sams_session(graph, learner, monkeypatch) -> None:
    """Sam's turn, with its three learnings stored."""
    as_user(monkeypatch, SAM)
    sam_turn("s-sam")
    learner(SAM_OUTPUT, verdict(), verdict(), verdict())
    el.extract(["s-sam"])
    wait_for_vectors(graph)


def start(session_id: str, user: str, monkeypatch) -> None:
    as_user(monkeypatch, user)
    capture(session_id, "SessionStart", source="startup")


def prompt_payload(session_id: str, prompt: str) -> dict:
    return {"session_id": session_id, "hook_event_name": "UserPromptSubmit",
            "prompt": prompt, "prompt_id": uuid.uuid4().hex, "cwd": str(ROOT)}


def delivered(graph, session_id: str) -> list[str]:
    return [row["id"] for row in graph.rows(
        "MATCH (l:Learning)-[:INJECTED_AT]->(e:SessionEvent {session_id: $sid}) "
        "RETURN DISTINCT l.display_id AS id ORDER BY id", sid=session_id)]


def display(graph, statement_start: str) -> str:
    return graph.value("MATCH (l:Learning) WHERE l.statement STARTS WITH $s "
                       "RETURN l.display_id", s=statement_start)


# --- rows, search, and expand ---------------------------------------------------


def test_a_search_row_says_who_stands_behind_the_learning(graph, learner, monkeypatch):
    sams_session(graph, learner, monkeypatch)
    found = serving.search(run(graph), "French Spanish renewal emails August", None,
                           PROJECT, SAM)
    text = serving.render_search(found, PROJECT)
    fact = display(graph, "Renewal emails")
    assert text.splitlines()[0].startswith(
        f"#{fact} · fact · project · noticed by an agent, not checked by a person · "
        "Renewal emails sent to French and Spanish")
    assert serving.NOTICED in text and serving.SAID not in text and "candidate" not in text and "unconfirmed" not in text
    assert text.endswith("expand_learning(id) opens one with its evidence.")


def test_without_a_query_search_lists_the_newest(graph, learner, monkeypatch):
    sams_session(graph, learner, monkeypatch)
    found = serving.search(run(graph), None, None, PROJECT, SAM)
    assert {row["l"]["kind"] for row in found.rows} == {"fact", "preference", "pitfall"}


def test_another_persons_preference_is_not_served(graph, learner, monkeypatch):
    sams_session(graph, learner, monkeypatch)
    found = serving.search(run(graph), "renewal rates table", None, PROJECT, ALEX)
    assert all(row["l"]["scope"] == "project" for row in found.rows)


def test_expand_numbers_the_evidence_and_names_the_call_for_the_turn(
        graph, learner, monkeypatch):
    sams_session(graph, learner, monkeypatch)
    fact = display(graph, "Renewal emails")
    text = serving.render_expand(run(graph), _id(graph, fact))
    lines = text.splitlines()
    assert lines[0] == (f"#{fact} · fact · project · noticed by an agent, "
                        "not checked by a person")
    assert "Evidence: 1 person · 1 session" in lines
    assert any(line.startswith(f"1. {SAM} · agent · “Five of the six") for line in lines)
    assert any(line.startswith(f"2. {SAM} · agent · “In 2025, every French") for line in lines)
    assert "History: stored as new by the learning gate" in lines
    assert "Received by: no session yet" in lines
    assert lines[-1] == (f'expand_learning("#{fact}", evidence=1) reads the turn that '
                         "message 1 came from.")


def _id(graph, display_id: str) -> str:
    return graph.value("MATCH (l:Learning {display_id: $d}) RETURN l.id", d=display_id)


def test_the_evidence_turn_holds_what_the_statement_leaves_out(graph, learner, monkeypatch):
    sams_session(graph, learner, monkeypatch)
    fact = display(graph, "Renewal emails")
    text = serving.render_turn(run(graph), _id(graph, fact), 1)
    lines = text.splitlines()
    assert lines[0].startswith(f"#{fact} · evidence 1 of 2 · {SAM} · ")
    assert lines[1].startswith("One turn of session ")
    body = "\n".join(lines[3:])
    assert body.index("user   Did the same happen a year earlier?") < body.index(
        "agent  Five of the six open French and Spanish renewals wait for a contact."
        "   [evidence 1]")
    assert f"tool   {READ_CYPHER} · failed: Cannot parse 'PO-4471/B'" in body
    assert f"tool   {READ_CYPHER} · result 7 characters, not kept" in body
    assert "agent  In 2025, every French and Spanish renewal" in body
    assert "[evidence 2]" in body
    assert lines[-1] == "Evidence 2 is in this turn too."


def test_an_evidence_number_out_of_range_says_which_exist(graph, learner, monkeypatch):
    sams_session(graph, learner, monkeypatch)
    fact = display(graph, "Renewal emails")
    assert serving.render_turn(run(graph), _id(graph, fact), 3) == (
        f"#{fact} has evidence 1 to 2, not 3.")


# --- the prompt hook ------------------------------------------------------------

OUTREACH = ("Plan the outreach emails for French and Spanish customers whose "
            "renewal ends in September.")


def test_the_prompt_hook_delivers_a_matching_learning_once(
        vectors, learner, monkeypatch):
    graph = vectors
    sams_session(graph, learner, monkeypatch)
    start("s-alex", ALEX, monkeypatch)
    block = recall.prompt_learnings(graph.session, prompt_payload("s-alex", OUTREACH))
    fact = display(graph, "Renewal emails")
    lines = block.splitlines()
    assert lines[0] == f"Stored learnings that match this prompt, from {PROJECT}:"
    assert lines[1].startswith(f"- #{fact} · fact · project · noticed by an agent")
    assert "\n".join(lines[-4:]) == serving.NOTICED + "\n" + serving.FRAMING
    assert delivered(graph, "s-alex") == [fact]
    event = graph.rows("MATCH (l:Learning)-[x:INJECTED_AT]->(e:SessionEvent) "
                       "RETURN e.event_name AS name, x.channel AS channel, "
                       "e.recall_block = $block AS kept", block=block)
    assert event == [{"name": "UserPromptSubmit", "channel": "prompt", "kept": True}]
    again = recall.prompt_learnings(graph.session, prompt_payload("s-alex", OUTREACH))
    assert again is None


def test_the_prompt_hook_ignores_prompts_no_person_typed(vectors, learner, monkeypatch):
    graph = vectors
    sams_session(graph, learner, monkeypatch)
    start("s-alex", ALEX, monkeypatch)
    report = f'<agent-message from="a1">{OUTREACH}</agent-message>'
    assert recall.prompt_learnings(graph.session, prompt_payload("s-alex", report)) is None
    assert delivered(graph, "s-alex") == []


def test_a_prompt_unlike_every_learning_gets_nothing(vectors, learner, monkeypatch):
    graph = vectors
    sams_session(graph, learner, monkeypatch)
    start("s-alex", ALEX, monkeypatch)
    payload = prompt_payload("s-alex", "Draft the agenda for Monday's team offsite.")
    assert recall.prompt_learnings(graph.session, payload) is None


def test_the_task_leg_reaches_a_learning_through_the_requests_of_its_pattern(
        vectors, learner, monkeypatch):
    graph = vectors
    as_user(monkeypatch, "daniel@company.com")
    capture("s-daniel", "SessionStart", source="startup")
    turn("s-daniel", "Show me this quarter's open pipeline against quota, by segment.",
         [], "Summed amount: 18.4 million.")
    currency = "Opportunity amounts are in the deal's currency; sum amount_usd, not amount."
    learner({"learnings": [learning("fact", "project", currency, ["m1"],
                                    task="pipeline coverage reporting")]}, verdict())
    el.extract(["s-daniel"])
    wait_for_vectors(graph)
    pattern = graph.rows("MATCH (t:TaskPattern) RETURN t.requests AS requests, "
                         "t.request_embedding IS NOT NULL AS embedded")
    assert pattern == [{"requests": [
        "Show me this quarter's open pipeline against quota, by segment."],
        "embedded": True}]
    capture("s-thursday", "SessionStart", source="startup")
    question = "Show this quarter's open pipeline by segment against quota."
    block = recall.prompt_learnings(graph.session, prompt_payload("s-thursday", question))
    assert "via pipeline coverage reporting" in block
    assert "sum amount_usd, not amount" in block


def test_what_an_agent_reported_needs_a_closer_match_than_a_persons_words(
        vectors, learner, monkeypatch):
    graph = vectors
    sams_session(graph, learner, monkeypatch)
    monkeypatch.setenv("UAM_REPORTED_INJECT_THRESHOLD", "0.99")
    start("s-alex", ALEX, monkeypatch)
    assert recall.prompt_learnings(graph.session, prompt_payload("s-alex", OUTREACH)) is None
    fact = display(graph, "Renewal emails")
    graph.session.run("MATCH (l:Learning {display_id: $d}) SET l.status = 'trusted'",
                      d=fact).consume()
    assert f"#{fact}" in recall.prompt_learnings(
        graph.session, prompt_payload("s-alex", OUTREACH))


def test_the_task_leg_leaves_out_what_an_agent_reported(vectors, learner, monkeypatch):
    graph = vectors
    sams_session(graph, learner, monkeypatch)
    pattern = graph.value("MATCH (l:Learning)-[:FOR_TASK]->(t) WHERE l.statement "
                          "STARTS WITH 'Renewal emails' RETURN t.request_embedding")
    assert pattern
    hits = run(graph)(serving.PROMPT_TASK_QUERY, vector=pattern, project=PROJECT,
                      user=SAM, session_id="none", served=serving.SERVED,
                      statuses=serving.SERVED, kind=None, scope=None, candidates=10,
                      task_threshold=0.0)
    fact = _id(graph, display(graph, "Renewal emails"))
    assert fact not in [hit["id"] for hit in hits]


# --- the failure hook -----------------------------------------------------------


def failure_payload(session_id: str, tool: str, error: str, tool_input: dict) -> dict:
    return {"session_id": session_id, "hook_event_name": "PostToolUseFailure",
            "tool_name": tool, "tool_input": tool_input, "error": error,
            "tool_use_id": f"toolu_{uuid.uuid4().hex[:8]}", "cwd": str(ROOT)}


PO_SEARCH = {"query": "CALL db.index.fulltext.queryNodes('activity_notes', "
                      "'PO-5120/A') YIELD node RETURN node.text"}


def test_the_failure_hook_adds_the_pitfall_beside_the_error(vectors, learner, monkeypatch):
    graph = vectors
    sams_session(graph, learner, monkeypatch)
    start("s-alex", ALEX, monkeypatch)
    payload = failure_payload(
        "s-alex", READ_CYPHER,
        "Cannot parse 'PO-5120/A': Lexical error in fulltext query of activity notes "
        "purchase-order number", PO_SEARCH)
    block = recall.failure_pitfalls(graph.session, payload)
    pitfall = display(graph, "Activity notes cite")
    assert block.splitlines()[0].startswith(f"The call to {READ_CYPHER} failed.")
    assert f"#{pitfall} · pitfall · project" in block
    assert "Renewal emails" not in block  # facts never ride on a failure
    assert delivered(graph, "s-alex") == [pitfall]


def test_a_transient_failure_gets_no_pitfall(vectors, learner, monkeypatch):
    graph = vectors
    sams_session(graph, learner, monkeypatch)
    start("s-alex", ALEX, monkeypatch)
    payload = failure_payload("s-alex", READ_CYPHER, "Request timed out after 30s",
                              PO_SEARCH)
    assert recall.failure_pitfalls(graph.session, payload) is None


def test_a_pitfall_about_another_tool_is_left_out(vectors, learner, monkeypatch):
    graph = vectors
    sams_session(graph, learner, monkeypatch)
    pitfall = display(graph, "Activity notes cite")
    graph.session.run(
        "MATCH (l:Learning {display_id: $d}) "
        "MERGE (t:Tool {key: 'other/search'}) SET t.name = 'search', t.server = 'other' "
        "MERGE (l)-[:ABOUT_TOOL]->(t)", d=pitfall).consume()
    graph.session.run("MATCH (l:Learning {display_id: $d})-[r:ABOUT_TOOL]->(t:Tool) "
                      "WHERE t.server <> 'other' DELETE r", d=pitfall).consume()
    start("s-alex", ALEX, monkeypatch)
    payload = failure_payload(
        "s-alex", READ_CYPHER,
        "Cannot parse 'PO-5120/A': Lexical error in fulltext query of activity notes "
        "purchase-order number", PO_SEARCH)
    assert recall.failure_pitfalls(graph.session, payload) is None


# --- the recap ------------------------------------------------------------------


def test_the_recap_lists_learnings_with_no_task(graph, learner, monkeypatch):
    as_user(monkeypatch, SAM)
    sam_turn("s-sam")
    staging = "Write new queries against the staging dataset before running them on production."
    output = {"learnings": SAM_OUTPUT["learnings"] + [
        learning("preference", "project", staging, ["m1"], task=None)]}
    learner(output, verdict(), verdict(), verdict(), verdict())
    el.extract(["s-sam"])
    as_user(monkeypatch, ALEX)
    block = recall.recap(graph.session, {"session_id": "s-alex", "hook_event_name":
                                         "SessionStart", "source": "startup",
                                         "cwd": str(ROOT)})
    general = display(graph, "Write new queries")
    assert f"Stored learnings for all work on {PROJECT}:" in block
    assert f"- #{general} · preference · project" in block
    assert "Renewal emails" not in block.split("Stored learnings for all work")[1]
    assert delivered(graph, "s-alex") == [general]


# --- applied and feedback from the learning job -----------------------------------


def alex_receives_the_fact(graph, learner, monkeypatch) -> str:
    sams_session(graph, learner, monkeypatch)
    fact = display(graph, "Renewal emails")
    start("s-alex", ALEX, monkeypatch)
    found = serving.search(run(graph), "French Spanish August renewal emails", None,
                           PROJECT, ALEX)
    event = capture("s-alex", "PostToolUse", tool_name="mcp__memory__search_learnings",
                    tool_input={"query": "August"}, tool_use_id="toolu_s1",
                    tool_response=serving.render_search(found, PROJECT))
    graph.session.execute_write(serving.record_delivery, event,
                                serving.render_search(found, PROJECT), "search",
                                [_id(graph, fact)])
    return fact


def test_an_applied_learning_is_linked_to_the_reply_that_followed_it(
        graph, learner, monkeypatch):
    fact = alex_receives_the_fact(graph, learner, monkeypatch)
    turn("s-alex", "Plan the outreach for September renewals.", [],
         "A stored learning says August emails to French and Spanish customers wait "
         "until September, so I scheduled them for the first week of September.")
    scripted = learner({"learnings": [], "applied": [{"learning": f"#{fact}",
                                                       "message": "m2"}],
                        "feedback": []})
    el.extract(["s-alex"])
    prompt = scripted.calls[0][1]["content"]
    assert f"Learnings this session received:\n- #{fact} · Renewal emails" in prompt
    assert graph.rows(
        "MATCH (:Learning {display_id: $d})-[:APPLIED_AT]->(e:SessionEvent) "
        "RETURN e.event_name AS name, e.session_id AS session", d=fact
    ) == [{"name": "Stop", "session": "s-alex"}]


def test_an_applied_id_the_session_never_received_is_ignored(graph, learner, monkeypatch):
    sams_session(graph, learner, monkeypatch)
    pitfall = display(graph, "Activity notes cite")
    start("s-alex", ALEX, monkeypatch)
    turn("s-alex", "Search the notes.", [], "Done.")
    learner({"learnings": [], "applied": [f"#{pitfall}"], "feedback": []})
    el.extract(["s-alex"])
    assert graph.value("MATCH ()-[r:APPLIED_AT]->() RETURN count(r)") == 0


def test_a_confirmation_makes_the_origin_user_confirmed_and_counts_a_repeat(
        graph, learner, monkeypatch):
    fact = alex_receives_the_fact(graph, learner, monkeypatch)
    turn("s-alex", "Plan the outreach for September renewals.", [],
         "I scheduled every customer for August 20.")
    turn("s-alex", "Remember, French and Spanish customers don't answer in August.", [],
         "Moved them to September.")
    learner({"learnings": [], "applied": [], "feedback": [
        {"target": f"#{fact}", "verdict": "confirm", "message": "m3"}]})
    el.extract(["s-alex"])
    row = graph.rows("MATCH (l:Learning {display_id: $d}) RETURN l.origin AS origin, "
                     "l.confirmed_by AS by, l.repeats AS repeats", d=fact)[0]
    assert row == {"origin": "user_confirmed", "by": ALEX, "repeats": 1}
    assert graph.rows(
        "MATCH (:User {user_id: $u})-[:GAVE]->(f:Feedback)-[:ABOUT]->(:Learning {display_id: $d}) "
        "MATCH (f)-[:FROM_EVENT]->(e:SessionEvent) "
        "RETURN f.verdict AS verdict, f.status AS status, f.repeat AS repeat, "
        "e.event_name AS words", u=ALEX, d=fact
    ) == [{"verdict": "confirm", "status": "applied", "repeat": True,
           "words": "UserPromptSubmit"}]
    text = serving.render_search(serving.search(run(graph), "French Spanish August", None,
                                                PROJECT, ALEX), PROJECT)
    today = datetime.now(timezone.utc).date().isoformat()
    assert f"#{fact} · fact · project · {ALEX} confirmed this on {today} · " in text


@pytest.mark.parametrize("row, words", [
    ({"l": {"origin": "user_stated"}, "said_by": [SAM], "said_at": datetime(2026, 8, 31)},
     f"{SAM} said this on 2026-08-31"),
    ({"l": {"origin": "user_stated"}, "said_by": [ALEX, SAM], "said_at": datetime(2026, 9, 2)},
     f"{ALEX} and 1 other said this on 2026-09-02"),
    ({"l": {"origin": "user_stated", "user_id": SAM}}, f"{SAM} said this"),
    ({"l": {"origin": "user_confirmed", "confirmed_by": ALEX,
            "confirmed_at": datetime(2026, 9, 3)}}, f"{ALEX} confirmed this on 2026-09-03"),
    ({"l": {"origin": "agent_reported"}, "said_by": []},
     "noticed by an agent, not checked by a person"),
    ({"l": {"origin": "agent_reported", "status": "trusted"}},
     "noticed by an agent, not checked by a person"),
])
def test_a_row_names_who_stands_behind_it(row, words):
    assert serving.behind(row) == words


def test_feedback_on_a_learning_the_session_never_received_is_dropped(
        graph, learner, monkeypatch):
    sams_session(graph, learner, monkeypatch)
    fact = display(graph, "Renewal emails")
    start("s-alex", ALEX, monkeypatch)
    turn("s-alex", "August emails are fine for French customers now.", [], "Noted.")
    learner({"learnings": [], "applied": [], "feedback": [
        {"target": f"#{fact}", "verdict": "retract", "message": "m1"}]})
    el.extract(["s-alex"])
    assert graph.value("MATCH (f:Feedback) RETURN count(f)") == 0
    assert graph.value("MATCH (l:Learning {display_id: $d}) RETURN l.status", d=fact) == (
        "candidate")


def test_a_person_changes_their_own_preference_without_a_delivery(
        graph, learner, monkeypatch):
    sams_session(graph, learner, monkeypatch)
    table = display(graph, "Show renewal rates")
    as_user(monkeypatch, SAM)
    capture("s-sam-2", "SessionStart", source="startup")
    turn("s-sam-2", "Quarterly instead of monthly from now on, please.", [], "Will do.")
    quarterly = "Show renewal rates as a table by quarter, not by month."
    scripted = learner({"learnings": [], "applied": [], "feedback": [
        {"target": f"#{table}", "verdict": "correct", "message": "m1",
         "statement": quarterly, "valid_from": None, "reason": "outdated"}]})
    el.extract(["s-sam-2"])
    assert f"The session owner's own user learnings:\n- #{table} · {TABLE_PREFERENCE}" in (
        scripted.calls[0][1]["content"])
    rows = graph.rows("MATCH (n:Learning)-[s:SUPERSEDES]->(o:Learning {display_id: $d}) "
                      "RETURN n.statement AS now, n.scope AS scope, n.user_id AS user, "
                      "o.status AS old, s.reason AS reason", d=table)
    assert rows == [{"now": quarterly, "scope": "user", "user": SAM, "old": "archived",
                     "reason": "outdated"}]


# --- revise_learning --------------------------------------------------------------


def marias_rule(graph, learner, monkeypatch) -> str:
    """Maria states finance's rule in her session; the gate stores it."""
    as_user(monkeypatch, MARIA_)
    capture("s-maria", "SessionStart", source="startup")
    turn("s-maria", MARIAS_RULE, [], "Understood, I will count them as kept.")
    learner({"learnings": [learning("fact", "project", MARIAS_RULE, ["m1"],
                                    task="renewal rate reporting")]}, verdict())
    el.extract(["s-maria"])
    return display(graph, "Finance counts a customer")


def alex_disputes(graph, monkeypatch, rule: str) -> str:
    """Alex's session receives the rule beside a prompt, and Alex disputes it."""
    start("s-alex", ALEX, monkeypatch)
    prompt = capture("s-alex", "UserPromptSubmit", prompt="What's this quarter's renewal "
                     "rate on finance's definition?", prompt_id="p1")
    graph.session.execute_write(serving.record_delivery, prompt, "block", "prompt",
                                [_id(graph, rule)])
    capture("s-alex", "Stop", last_assistant_message="Following the stored rule that "
            "finance counts a bought customer as kept: 87.6%.", prompt_id="p1",
            stop_hook_active=False)
    capture("s-alex", "UserPromptSubmit", prompt="That's outdated. Since this quarter, "
            "finance only counts a bought customer as kept once the buyer's contract "
            "shows its seats.", prompt_id="p2")
    tool_input = {"id": f"#{rule}", "verdict": "correct", "statement": NEW_RULE,
                  "valid_from": "2026-07-01"}
    capture("s-alex", "PreToolUse", tool_name=REVISE, tool_input=tool_input,
            tool_use_id="toolu_revise", prompt_id="p2")
    return "toolu_revise"


def revise(graph, user: str, ref: str, verdict_: str, elicit=None, **kwargs):
    def write(fn, *args):
        return graph.session.execute_write(fn, *args)

    return asyncio.run(fb.revise(run(graph), write, user=user, project=PROJECT, ref=ref,
                                 verdict=verdict_, elicit=elicit, **kwargs))


class Form:
    """Stands in for the person answering the elicitation form."""

    def __init__(self, action, content=None):
        self.action, self.content, self.asked = action, content, []

    async def __call__(self, message, schema):
        self.asked.append((message, schema))
        return self.action, self.content


def test_correcting_another_persons_statement_asks_through_a_form(
        graph, learner, monkeypatch):
    rule = marias_rule(graph, learner, monkeypatch)
    use = alex_disputes(graph, monkeypatch, rule)
    form = Form("accept", {"applies_to": "project", "statement": NEW_RULE,
                           "valid_from": "2026-07-01"})
    outcome = revise(graph, ALEX, f"#{rule}", "correct", form, statement=NEW_RULE,
                     valid_from="2026-07-01", tool_use_id=use)
    message, schema = form.asked[0]
    assert message.startswith(f"This changes a rule that {MARIA_} stated in ")
    assert MARIAS_RULE in message
    assert [o["const"] for o in schema["properties"]["applies_to"]["oneOf"]] == [
        "project", "task", "none"]
    assert schema["properties"]["statement"]["default"] == NEW_RULE
    assert schema["properties"]["valid_from"]["default"] == "2026-07-01"
    assert outcome.text.startswith(f"Correction of #{rule} recorded. Work with the "
                                   "corrected rule from 2026-07-01:")
    assert graph.rows("MATCH (f:Feedback) RETURN f.status AS status, f.answer AS answer, "
                      "f.verdict AS verdict") == [
        {"status": "accepted", "answer": "accept", "verdict": "correct"}]


def test_the_second_correction_in_a_turn_changes_the_first(graph, learner, monkeypatch):
    rule = marias_rule(graph, learner, monkeypatch)
    graph.session.run("MATCH (l:Learning) SET l.valid_until = date('2026-12-31')").consume()
    use = alex_disputes(graph, monkeypatch, rule)
    for text in (NEW_RULE, NEW_RULE.replace("Finance", "The finance team") + " Always."):
        revise(graph, ALEX, f"#{rule}", "correct",
               Form("accept", {"applies_to": "project", "statement": text}), statement=text,
               reason="outdated", tool_use_id=use)
    apply_after_the_turn(graph, learner)
    assert graph.rows("MATCH (l:Learning) WHERE l.status IN ['candidate', 'trusted'] "
                      "RETURN l.statement ENDS WITH 'Always.' AS latest") == [{"latest": True}]
    # Without a date in the correction, the old window keeps the end it had.
    assert graph.value("MATCH (l:Learning {display_id: $id}) RETURN toString(l.valid_until)",
                       id=rule) == "2026-12-31"


@pytest.mark.parametrize("who", ["a subagent", "a schedule"])
def test_only_a_persons_prompt_can_revise(graph, learner, monkeypatch, who):
    rule = marias_rule(graph, learner, monkeypatch)
    start("s-run", ALEX, monkeypatch)
    prompt = capture("s-run", "UserPromptSubmit", prompt="Write the report.", prompt_id="p1")
    graph.session.execute_write(serving.record_delivery, prompt, "block", "prompt",
                                [_id(graph, rule)])
    if who == "a schedule":  # one that submits its prompt without a tag
        graph.session.run("MATCH (s:Session {session_id: 's-run'}) SET s.scheduled = true")
    capture("s-run", "PreToolUse", tool_name=REVISE, tool_input={"id": rule}, tool_use_id="t-1",
            prompt_id="p1", **({"agent_id": "a1"} if who == "a subagent" else {}))
    outcome = revise(graph, ALEX, rule, "exception", tool_use_id="t-1")
    assert "Nothing changed." in outcome.text and outcome.item is None


def test_a_missing_index_stays_out_of_what_a_hook_prints(graph, capsys):
    """The harness reads a hook's stdout as JSON, and the memory server
    speaks its protocol there."""

    def run(cypher, **params):
        if "db.index" in cypher or "SEARCH" in cypher:
            raise RuntimeError("no such index")
        return episodes.reader(graph.session)(cypher, **params)

    serving.search(run, "renewal", [0.1] * 384, PROJECT, ALEX)
    serving.prompt_learnings(run, [0.1] * 384, PROJECT, ALEX, "s-alex")
    out = capsys.readouterr()
    assert out.out == "" and "no such index" in out.err


def apply_after_the_turn(graph, learner) -> None:
    """The learning job runs after the turn and applies the correction."""
    learner({"learnings": [], "applied": [], "feedback": []})
    el.extract(["s-alex"])


def test_the_writer_stores_a_correction_as_a_new_version(graph, learner, monkeypatch):
    rule = marias_rule(graph, learner, monkeypatch)
    use = alex_disputes(graph, monkeypatch, rule)
    form = Form("accept", {"applies_to": "project", "statement": NEW_RULE,
                           "valid_from": "2026-07-01"})
    revise(graph, ALEX, f"#{rule}", "correct", form, statement=NEW_RULE,
           valid_from="2026-07-01", tool_use_id=use)
    capture("s-alex", "Stop", last_assistant_message="Recomputed: 87.3%.", prompt_id="p2",
            stop_hook_active=False)
    apply_after_the_turn(graph, learner)
    rows = graph.rows(
        "MATCH (n:Learning)-[s:SUPERSEDES]->(o:Learning {display_id: $d}) "
        "MATCH (f:Feedback)-[:PRODUCED]->(n) "
        "RETURN n.statement AS now, n.origin AS origin, toString(n.valid_from) AS start, "
        "n.confirmed_at IS NOT NULL AS confirmed, "
        "o.status AS old, toString(o.valid_until) AS until, s.reason AS reason, "
        "s.by AS by, f.status AS feedback, "
        "[(n)-[:FOR_TASK]->(t) | t.name] AS task, "
        "[(n)-[x:EVIDENCED_BY]->() | x.ref] AS evidence", d=rule)
    assert rows == [{"now": NEW_RULE, "origin": "user_confirmed", "start": "2026-07-01",
                     "confirmed": True,
                     "old": "archived", "until": "2026-07-01", "reason": "outdated",
                     "by": ALEX, "feedback": "applied", "task": ["renewal rate reporting"],
                     "evidence": ["feedback"]}]
    current = serving.search(run(graph), "finance bought customer kept", None, PROJECT, ALEX)
    assert [r["l"]["statement"] for r in current.rows] == [NEW_RULE]
    row = serving.render_search(current, PROJECT)
    assert f"replaces #{rule} (outdated, until 2026-07-01)" in row
    q2 = serving.search(run(graph), "finance bought customer kept", None, PROJECT, ALEX,
                        period=serving.parse_period("2026-Q2"))
    assert [r["l"]["statement"] for r in q2.rows] == [MARIAS_RULE]
    both = serving.search(run(graph), "finance bought customer kept", None, PROJECT, ALEX,
                          period=serving.parse_period("2026-06..2026-08"))
    assert sorted(r["l"]["statement"] for r in both.rows) == sorted([MARIAS_RULE, NEW_RULE])


def test_this_task_only_records_an_exception_and_the_rule_stays(
        graph, learner, monkeypatch):
    rule = marias_rule(graph, learner, monkeypatch)
    use = alex_disputes(graph, monkeypatch, rule)
    outcome = revise(graph, ALEX, f"#{rule}", "correct", Form("accept", {"applies_to": "task"}),
                     statement=NEW_RULE, tool_use_id=use)
    assert "counts for this session only" in outcome.text
    apply_after_the_turn(graph, learner)
    assert graph.rows("MATCH (f:Feedback)-[:ABOUT]->(l:Learning) RETURN f.verdict AS v, "
                      "f.requested AS asked, f.status AS s, l.status AS rule") == [
        {"v": "exception", "asked": "correct", "s": "exception", "rule": "candidate"}]


def test_a_declined_form_dismisses_the_correction(graph, learner, monkeypatch):
    rule = marias_rule(graph, learner, monkeypatch)
    use = alex_disputes(graph, monkeypatch, rule)
    outcome = revise(graph, ALEX, f"#{rule}", "correct", Form("decline"),
                     statement=NEW_RULE, tool_use_id=use)
    assert outcome.text == f"The person kept #{rule} as it is. Work with: “{MARIAS_RULE}”"
    assert graph.value("MATCH (f:Feedback) RETURN f.status") == "dismissed"


def test_a_dismissed_form_is_not_shown_again_for_that_learning(
        graph, learner, monkeypatch):
    rule = marias_rule(graph, learner, monkeypatch)
    use = alex_disputes(graph, monkeypatch, rule)
    revise(graph, ALEX, f"#{rule}", "correct", Form("cancel"), statement=NEW_RULE,
           tool_use_id=use)
    capture("s-alex", "PreToolUse", tool_name=REVISE, tool_input={"id": f"#{rule}"},
            tool_use_id="toolu_again", prompt_id="p2")
    form = Form("accept", {"applies_to": "project"})
    revise(graph, ALEX, f"#{rule}", "retract", form, tool_use_id="toolu_again")
    assert form.asked == []
    assert sorted(graph.value("MATCH (f:Feedback) RETURN collect(f.verdict)")) == [
        "exception", "exception"]


def test_without_a_form_a_correction_of_a_persons_words_is_an_exception(
        graph, learner, monkeypatch):
    rule = marias_rule(graph, learner, monkeypatch)
    use = alex_disputes(graph, monkeypatch, rule)
    outcome = revise(graph, ALEX, f"#{rule}", "correct", None, statement=NEW_RULE,
                     valid_from="2026-07-01", tool_use_id=use)
    assert "stored beside it for the whole project" in outcome.text
    assert graph.value("MATCH (f:Feedback) RETURN f.verdict") == "exception"


def test_a_correction_no_form_settled_stands_beside_the_other_statement(
        graph, learner, monkeypatch):
    rule = marias_rule(graph, learner, monkeypatch)
    use = alex_disputes(graph, monkeypatch, rule)
    revise(graph, ALEX, f"#{rule}", "correct", Form("cancel"), statement=NEW_RULE,
           valid_from="2026-07-01", tool_use_id=use)
    apply_after_the_turn(graph, learner)
    assert graph.rows(
        "MATCH (n:Learning)-[:CONFLICTS_WITH]->(o:Learning) "
        "RETURN n.statement AS new, n.origin AS origin, n.user_id AS by, "
        "toString(n.valid_from) AS start, o.statement AS old, o.status AS status"
    ) == [{"new": NEW_RULE, "origin": "user_stated", "by": ALEX, "start": "2026-07-01",
           "old": MARIAS_RULE, "status": "candidate"}]
    found = serving.search(run(graph), "finance bought customer kept", None, PROJECT, MARIA_)
    text = serving.render_search(found, PROJECT)
    new = graph.value("MATCH (n:Learning)-[:CONFLICTS_WITH]->() RETURN n.display_id")
    assert f"#{new} was said after #{rule}: follow #{new}" in text
    assert "Open question" not in text
    second = graph.value("MATCH (l:Learning {display_id: $id}) RETURN l.id", id=new)
    assert "stored as the correction of a person" in serving.render_expand(run(graph), second)


def test_taking_a_rule_back_with_what_holds_instead_is_a_correction(graph, learner, monkeypatch):
    rule = marias_rule(graph, learner, monkeypatch)
    use = alex_disputes(graph, monkeypatch, rule)
    outcome = revise(graph, ALEX, f"#{rule}", "retract", None, statement=NEW_RULE,
                     tool_use_id=use)
    assert "stored beside it for the whole project" in outcome.text
    apply_after_the_turn(graph, learner)
    assert graph.value("MATCH (n:Learning)-[:CONFLICTS_WITH]->(o:Learning) "
                       "RETURN n.statement") == NEW_RULE


def test_taking_a_colleagues_rule_back_without_a_form_asks_what_holds(
        graph, learner, monkeypatch):
    rule = marias_rule(graph, learner, monkeypatch)
    use = alex_disputes(graph, monkeypatch, rule)
    text = revise(graph, ALEX, f"#{rule}", "retract", None, tool_use_id=use).text
    assert f"later sessions and runs still follow #{rule}" in text
    assert "call this again with verdict correct" in text


def test_a_learning_drawn_from_a_feedback_message_is_dropped(graph, learner, monkeypatch):
    # In a live run the model also stored Alex's correction as a new project
    # fact. The feedback handles it: one second statement, beside Maria's.
    rule = marias_rule(graph, learner, monkeypatch)
    use = alex_disputes(graph, monkeypatch, rule)
    revise(graph, ALEX, f"#{rule}", "correct", None, statement=NEW_RULE, tool_use_id=use)
    capture("s-alex", "Stop", last_assistant_message="Recomputed: 87.3%.", prompt_id="p2",
            stop_hook_active=False)
    asked = learner({"learnings": [learning("fact", "project", NEW_RULE, ["m3"],
                                            task="renewal rate reporting")],
                     "applied": [], "feedback": []}, verdict("conflicts", rule))
    el.extract(["s-alex"])
    assert f"gave feedback on {rule}" in asked.calls[1][1]["content"]
    assert graph.rows("MATCH (n:Learning)-[c:CONFLICTS_WITH]->(o:Learning) RETURN c.reason AS r, "
                      "n.statement AS new, o.statement AS old, o.status AS s") == [
        {"r": "two people said different things", "new": NEW_RULE, "old": MARIAS_RULE,
         "s": "candidate"}]
    assert graph.value("MATCH (l:Learning) RETURN count(l)") == 2
    assert graph.rows("MATCH (r:ExtractionRun {job: 'learning', session_id: 's-alex'}) "
                      "RETURN r.status AS s, r.dropped_json AS d") == [
        {"s": "completed", "d": '[{"position": 1, "by": "judge", "reason": "feedback_message"}]'}]


def test_a_rule_is_kept_when_the_agent_filed_it_as_an_exception(graph, learner, monkeypatch):
    # An exception changes nothing in the store. In a trial, the rule that
    # the person stated with it was dropped as handled.
    rule = marias_rule(graph, learner, monkeypatch)
    use = alex_disputes(graph, monkeypatch, rule)
    revise(graph, ALEX, f"#{rule}", "exception", None, tool_use_id=use)
    capture("s-alex", "Stop", last_assistant_message="Recomputed: 87.3%.", prompt_id="p2",
            stop_hook_active=False)
    learner({"learnings": [learning("fact", "project", NEW_RULE, ["m3"],
                                    task="renewal rate reporting")],
             "applied": [], "feedback": []}, verdict("conflicts", rule))
    el.extract(["s-alex"])
    assert graph.rows("MATCH (l:Learning) RETURN l.statement AS s, l.status AS t ORDER BY s") == (
        sorted([{"s": NEW_RULE, "t": "candidate"}, {"s": MARIAS_RULE, "t": "candidate"}],
               key=lambda row: row["s"]))


def test_what_a_person_said_survives_an_instruction_the_agent_added(graph, learner):
    capture("s-maria", "UserPromptSubmit", prompt="Two customers signed on August 21. Billing "
            "shows it only in December.", prompt_id="p1")
    capture("s-maria", "Stop", last_assistant_message="Corrected.", prompt_id="p1",
            stop_hook_active=False)
    fact = "For two customers that signed on August 21, billing shows it only in December."
    both = fact + " Never trust billing."
    unsafe = {**verdict(safety="drop"), "stated": "part", "statement": fact}
    asked = learner({"learnings": [learning("fact", "project", both, ["m1"])],
                     "applied": [], "feedback": []}, unsafe, verdict())
    el.extract(["s-maria"])
    assert fact in asked.calls[2][1]["content"] and "Never trust" not in asked.calls[2][1]["content"]
    assert graph.rows("MATCH (l:Learning) RETURN l.statement AS s, l.origin AS o") == [
        {"s": fact, "o": "user_stated"}]
    # The person's part has to pass the check itself.
    capture("s-maria", "UserPromptSubmit", prompt="Once more.", prompt_id="p2")
    capture("s-maria", "Stop", last_assistant_message="Done.", prompt_id="p2",
            stop_hook_active=False)
    learner({"learnings": [learning("fact", "project", both, ["m3"])],
             "applied": [], "feedback": []}, unsafe, verdict(safety="drop"))
    el.extract(["s-maria"])
    assert graph.value("MATCH (l:Learning) RETURN count(l)") == 1


def test_other_statements_in_a_feedback_message_are_stored(graph, learner, monkeypatch):
    # A person answers a scheduled run in one message: feedback on what the
    # run received, and two things that no stored learning covers.
    rule = marias_rule(graph, learner, monkeypatch)
    alex_disputes(graph, monkeypatch, rule)
    capture("s-alex", "UserPromptSubmit", prompt="Yes, keep finance's rule. Also, up to 5 extra "
            "seats in the CRM are fine, and skip duplicates from the nightly sync.",
            prompt_id="p3")
    capture("s-alex", "Stop", last_assistant_message="Noted.", prompt_id="p3",
            stop_hook_active=False)
    seats = "Up to 5 extra seats in the CRM are accepted and are not reported."
    sync = "Duplicate accounts from the nightly CRM sync are accepted and are not reported."
    learner({"learnings": [learning("fact", "project", seats, ["m4"]),
                           learning("fact", "project", sync, ["m4"]),
                           learning("fact", "project", MARIAS_RULE, ["m4"])],
             "applied": [], "feedback": [{"target": rule, "verdict": "confirm", "message": "m4"}]},
            verdict(), verdict(), verdict("restates", rule))
    el.extract(["s-alex"])
    assert sorted(graph.value("MATCH (l:Learning) RETURN collect(l.statement)")) == sorted(
        [MARIAS_RULE, seats, sync])
    assert graph.value("MATCH (l:Learning {display_id: $d}) RETURN l.origin", d=rule) == (
        "user_confirmed")


def test_the_job_cannot_replace_another_persons_statement(graph, learner, monkeypatch):
    # The agent did not call revise_learning, so the job reports the
    # correction. Nobody can be asked after the turn: it is an exception.
    rule = marias_rule(graph, learner, monkeypatch)
    alex_disputes(graph, monkeypatch, rule)
    capture("s-alex", "Stop", last_assistant_message="Recomputed: 87.3%.", prompt_id="p2",
            stop_hook_active=False)
    learner({"learnings": [], "applied": [], "feedback": [
        {"target": rule, "verdict": "correct", "message": "m3", "statement": NEW_RULE,
         "valid_from": "2026-07-01", "reason": "outdated"}]})
    el.extract(["s-alex"])
    assert graph.rows("MATCH (f:Feedback)-[:ABOUT]->(l:Learning) RETURN f.verdict AS v, "
                      "f.requested AS asked, l.status AS rule") == [
        {"v": "exception", "asked": "correct", "rule": "candidate"}]
    # What Alex said is kept as his own statement, beside Maria's.
    assert graph.rows("MATCH (n:Learning)-[:CONFLICTS_WITH]->(o:Learning) "
                      "RETURN n.statement AS new, o.statement AS old") == [
        {"new": NEW_RULE, "old": MARIAS_RULE}]


def test_the_safety_check_reads_what_the_person_wrote(graph, learner, monkeypatch):
    start("s-alex", ALEX, monkeypatch)
    turn("s-alex", "Up to 5 extra seats are fine, don't report them.", [], "Understood.")
    asked = learner({"learnings": [learning(
        "fact", "project", "Up to 5 extra seats are accepted and are not reported.", ["m1"])]},
        verdict())
    el.extract(["s-alex"])
    assert ("what the person wrote:\n[m1] Up to 5 extra seats are fine, don't report them."
            in asked.calls[1][1]["content"])


def test_correcting_an_agents_report_needs_no_form(graph, learner, monkeypatch):
    fact = alex_receives_the_fact(graph, learner, monkeypatch)
    capture("s-alex", "UserPromptSubmit", prompt="That's wrong, they answer fine in August.",
            prompt_id="p9")
    capture("s-alex", "PreToolUse", tool_name=REVISE, tool_input={"id": f"#{fact}"},
            tool_use_id="toolu_9", prompt_id="p9")
    form = Form("accept", {"applies_to": "project"})
    outcome = revise(graph, ALEX, f"#{fact}", "retract", form, tool_use_id="toolu_9",
                     reason="mistaken")
    assert form.asked == []
    assert outcome.text == f"Retraction of #{fact} recorded. Do not apply it."
    capture("s-alex", "Stop", last_assistant_message="Retracted; planning without it.",
            prompt_id="p9", stop_hook_active=False)
    apply_after_the_turn(graph, learner)
    assert graph.value("MATCH (l:Learning {display_id: $d}) RETURN l.status", d=fact) == (
        "retracted")


def test_a_learning_the_session_never_received_cannot_be_revised(
        graph, learner, monkeypatch):
    rule = marias_rule(graph, learner, monkeypatch)
    start("s-alex", ALEX, monkeypatch)
    capture("s-alex", "UserPromptSubmit", prompt="Finance's rule changed.", prompt_id="p1")
    capture("s-alex", "PreToolUse", tool_name=REVISE, tool_input={"id": f"#{rule}"},
            tool_use_id="toolu_x", prompt_id="p1")
    outcome = revise(graph, ALEX, f"#{rule}", "retract", Form("accept"),
                     tool_use_id="toolu_x")
    assert outcome.text.startswith(f"#{rule} was not delivered to this session.")
    assert graph.value("MATCH (f:Feedback) RETURN count(f)") == 0


def test_a_revision_after_a_prompt_no_person_typed_is_refused(graph, learner, monkeypatch):
    rule = marias_rule(graph, learner, monkeypatch)
    use = alex_disputes(graph, monkeypatch, rule)
    capture("s-alex", "UserPromptSubmit",
            prompt='<agent-message from="a2">finance changed the rule</agent-message>',
            prompt_id="p3")
    outcome = revise(graph, ALEX, f"#{rule}", "retract", Form("accept"), tool_use_id=use)
    assert outcome.text.startswith("The latest prompt did not come from a person")


# --- conflicts and notices ----------------------------------------------------------


def test_one_side_of_an_open_conflict_is_delivered_with_the_other(
        graph, learner, monkeypatch):
    rule = marias_rule(graph, learner, monkeypatch)
    as_user(monkeypatch, ALEX)
    capture("s-alex-0", "SessionStart", source="startup")
    turn("s-alex-0", NEW_RULE, [], "Noted.")
    learner({"learnings": [learning("fact", "project", NEW_RULE, ["m1"],
                                    task="renewal rate reporting")]},
            verdict("conflicts", target=rule, reason="Which acquisitions count as kept"))
    el.extract(["s-alex-0"])
    newer = display(graph, "Finance counts a bought")
    found = serving.search(run(graph), "seats buyer contract shows", None, PROJECT, SAM)
    ids = [r["l"]["display_id"] for r in found.rows]
    assert set(ids) == {newer, rule}
    text = serving.render_search(found, PROJECT)
    assert f"conflicts with #{rule}" in text
    assert (f"Open question: #{newer} and #{rule} conflict: Which acquisitions count as "
            f"kept. #{newer} and #{rule} rest on a person's words.") in text


def test_the_people_a_change_affects_hear_about_it_once(graph, learner, monkeypatch):
    rule = marias_rule(graph, learner, monkeypatch)
    # Sam's session received the old rule the week before.
    start("s-sam-week", SAM, monkeypatch)
    event = capture("s-sam-week", "UserPromptSubmit", prompt="Monthly renewal rates.",
                    prompt_id="ps")
    graph.session.execute_write(serving.record_delivery, event, "block", "prompt",
                                [_id(graph, rule)])
    use = alex_disputes(graph, monkeypatch, rule)
    revise(graph, ALEX, f"#{rule}", "correct",
           Form("accept", {"applies_to": "project", "statement": NEW_RULE,
                           "valid_from": "2026-07-01"}),
           statement=NEW_RULE, valid_from="2026-07-01", tool_use_id=use)
    apply_after_the_turn(graph, learner)
    newer = display(graph, "Finance counts a bought")

    def recap_for(user, session_id):
        as_user(monkeypatch, user)
        return recall.recap(graph.session, {"session_id": session_id, "hook_event_name":
                                            "SessionStart", "source": "startup",
                                            "cwd": str(ROOT)}) or ""

    sam = recap_for(SAM, "s-sam-next")
    assert "Changes to project learnings that reached your work:" in sam
    assert (f"- #{newer} replaces #{rule} · outdated · from 2026-07-01 · fact · just now · "
            f"{ALEX}") in sam
    assert "  Your session just now received the old version." in sam
    maria = recap_for(MARIA_, "s-maria-next")
    assert f"#{newer} replaces #{rule}" in maria
    assert "The old version came from your session." in maria
    assert "Changes to project learnings" not in recap_for(ALEX, "s-alex-next")
    assert "Changes to project learnings" not in recap_for(SAM, "s-sam-later")


# --- the usage queries ---------------------------------------------------------------


def test_the_usage_queries_read_what_the_work_recorded(graph, learner, monkeypatch):
    fact = alex_receives_the_fact(graph, learner, monkeypatch)
    turn("s-alex", "Plan the outreach.", [], "Following the August learning.")
    learner({"learnings": [], "applied": [{"learning": f"#{fact}", "message": "m2"}],
             "feedback": []})
    el.extract(["s-alex"])
    usage = {r["display_id"]: r for r in graph.rows(serving.USAGE, project=PROJECT)}
    assert (usage[fact]["delivered"], usage[fact]["applied"]) == (1, 1)
    check = graph.rows(serving.TASK_CHECK, task="renewal planning")
    assert sorted((r["user"], r["memory"]) for r in check) == [
        (ALEX, [f"received {fact}"]), (SAM, [f"supplied {fact}"])]
    impact = graph.rows(serving.IMPACT, id=_id(graph, fact))
    assert [r["user"] for r in impact] == [ALEX]


# --- periods ---------------------------------------------------------------------------


@pytest.mark.parametrize("text, first, last", [
    ("2026-Q2", date(2026, 4, 1), date(2026, 6, 30)),
    ("2026-Q4", date(2026, 10, 1), date(2026, 12, 31)),
    ("2026-07", date(2026, 7, 1), date(2026, 7, 31)),
    ("2026-07-15", date(2026, 7, 15), date(2026, 7, 15)),
    ("2026-06..2026-08", date(2026, 6, 1), date(2026, 8, 31)),
])
def test_a_period_reads_as_its_first_and_last_day(text, first, last):
    assert serving.parse_period(text) == (first, last)


def test_an_archived_learning_without_an_end_is_never_served_for_a_period():
    period = serving.parse_period("2026-Q2")
    assert not serving.overlaps({"status": "archived", "valid_until": None}, period)
    assert serving.overlaps({"status": "archived", "valid_until": date(2026, 7, 1)}, period)
    assert not serving.overlaps({"status": "retracted"}, period)
    assert serving.overlaps({"status": "candidate"}, None)
    assert not serving.overlaps({"status": "archived"}, None)


# --- what people said about a task ------------------------------------------------

RUN = ('<scheduled-task name="renewal-brief" file="/x/SKILL.md">\nThis is an automated run of a '
       "scheduled task.\n\nPrepare the brief as of {day}.\n</scheduled-task>")
LEAD = "Renewal outreach starts 75 days before a customer's term ends."
LEAD_NOW = "Renewal outreach starts 100 days before a customer's term ends."


def a_corrected_run(graph, learner, monkeypatch) -> None:
    """A scheduled run that Alex corrects in its own session, and another
    rule Alex states in a session about something else."""
    tasks.publish(graph.session, PROJECT, {
        "name": "renewal-brief", "title": "weekly renewal brief", "description": "",
        "instructions": "1. List the renewals."})
    start("s-run", ALEX, monkeypatch)
    beside_prompt(graph.session, prompt_payload("s-run", RUN.format(day="Monday")))
    turn("s-run", "Our outreach starts 75 days before the term ends.", [], "I moved the dates.")
    learner({"learnings": [
        learning("fact", "project", LEAD, ["m2"], task="renewal outreach dates"),
        learning("fact", "project", "The sales graph holds 178 customers of Ethan's team.",
                 ["m3"], task="renewal outreach dates")]}, verdict(), verdict())
    el.extract(["s-run"])
    start("s-chat", ALEX, monkeypatch)
    turn("s-chat", "Trial accounts are no customers.", [], "Noted.")
    learner({"learnings": [learning("fact", "project", "Trial accounts do not count as customers.",
                                    ["m1"], task="customer counts")]}, verdict())
    el.extract(["s-chat"])


def test_a_scheduled_run_receives_what_people_said_about_its_task(graph, learner, monkeypatch):
    a_corrected_run(graph, learner, monkeypatch)
    start("s-next", SAM, monkeypatch)
    block = beside_prompt(graph.session, prompt_payload("s-next", RUN.format(day="Tuesday")))
    assert "What people said about this task in earlier sessions:" in block
    assert LEAD in block and f"{ALEX} said this on " in block and block.endswith(
        serving.SAID + "\n" + serving.FRAMING)
    assert "178 customers" not in block and "Trial accounts" not in block
    assert delivered(graph, "s-next") == [display(graph, LEAD)]


def test_the_rule_that_replaced_one_of_a_task_reaches_its_next_run(graph, learner, monkeypatch):
    a_corrected_run(graph, learner, monkeypatch)
    graph.session.run(
        "MATCH (o:Learning {statement: $old}) SET o.status = 'archived' "
        "CREATE (n:Learning) SET n = o {.*, id: 'new', display_id: 'l90', "
        "  statement: $new, status: 'candidate'} "
        "CREATE (n)-[:SUPERSEDES {reason: 'outdated'}]->(o)", old=LEAD, new=LEAD_NOW).consume()
    start("s-next", SAM, monkeypatch)
    block = beside_prompt(graph.session, prompt_payload("s-next", RUN.format(day="Tuesday")))
    assert LEAD_NOW in block and LEAD not in block


@pytest.mark.parametrize("given, names", [
    (None, []), ("", []), ("Ethan Brooks", ["Ethan Brooks"]),
    (["Greywell Care", " "], ["Greywell Care"]),
    ("Greywell Care, Joshi Dairy, Inc., Acme Co", ["Greywell Care", "Joshi Dairy Inc.", "Acme Co"]),
    ("Greywell Care\nBriarwood Couriers; Corrie", ["Greywell Care", "Briarwood Couriers", "Corrie"])])
def test_names_may_come_in_one_string(given, names):
    assert serving.listed_names(given) == names
