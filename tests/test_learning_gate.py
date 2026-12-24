"""The learning window and the learning gate, without a graph."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

import learnings as lg

SAM = "sam@company.com"
START = datetime(2026, 8, 12, 9, 0, tzinfo=timezone.utc)
READ_CYPHER = "mcp__neo4j__read-cypher"
FAILED_QUERY = (
    '{"query": "CALL db.index.fulltext.queryNodes(\'activity_notes\', \'PO-4471/B\') '
    'YIELD node RETURN node.text, node.created_at"}'
)
QUOTED_QUERY = FAILED_QUERY.replace("'PO-4471/B'", "'\\\"PO-4471/B\\\"'")


def event(number: int, name: str, **fields) -> dict:
    return {"event_id": f"e{number}", "event_name": name,
            "timestamp": START + timedelta(minutes=number), **fields}


def sam_window() -> list[dict]:
    return [
        event(1, "UserPromptSubmit", prompt="Did the same happen a year earlier? "
              "Show each month as renewed, up for renewal, and the rate.",
              prompt_origin="user", prompt_id="p1"),
        event(2, "MessageDisplay", message_id="d1", index=0, prompt_id="p1",
              delta="Five of the six open French and Spanish renewals wait for a contact.\n"),
        event(3, "PreToolUse", tool_name=READ_CYPHER, tool_input=FAILED_QUERY),
        event(4, "PostToolUseFailure", tool_name=READ_CYPHER, tool_input=FAILED_QUERY,
              tool_error="Cannot parse 'PO-4471/B': Lexical error at line 1, column 10."),
        event(5, "PostToolUse", tool_name=READ_CYPHER, tool_input=QUOTED_QUERY),
        event(6, "PostToolUseFailure", tool_name="Bash", tool_input='{"command": "psql"}',
              tool_error="Command timed out after 120000ms"),
        event(7, "Stop", prompt_id="p1", last_assistant_message="In 2025, every French "
              "and Spanish renewal opened in August closed after its term ended."),
    ]


# --- the window -----------------------------------------------------------------


def test_messages_and_failures_get_ids_in_order():
    window = lg.prepare_window(sam_window(), SAM)
    assert [(i.ref, i.role, i.author) for i in window.items] == [
        ("m1", "user", SAM),
        ("m2", "agent", "agent (intermediate)"),
        ("t1", "tool", "failed tool call"),
        ("m3", "agent", "agent (final)"),
    ]
    assert [i.event_id for i in window.items] == ["e1", "e2", "e4", "e7"]
    assert window.tools == [READ_CYPHER, "Bash"]
    assert (window.messages, window.failures) == (3, 1)


def test_ids_continue_from_earlier_windows():
    window = lg.prepare_window(sam_window(), SAM, messages_before=6, failures_before=2)
    assert [i.ref for i in window.items] == ["m7", "m8", "t3", "m9"]
    assert (window.messages, window.failures) == (9, 3)


def test_a_failure_is_paired_with_the_retry_that_fixed_it():
    failure = lg.prepare_window(sam_window(), SAM).refs()["t1"]
    assert failure.retry_input == QUOTED_QUERY
    text = lg.render_item(failure, None)
    assert text.startswith(f"[t1] failed tool call to {READ_CYPHER}:")
    assert "error: Cannot parse 'PO-4471/B'" in text
    assert "paired retry that succeeded:" in text


def test_a_failure_nothing_resolved_says_so():
    events = [e for e in sam_window() if e["event_id"] != "e5"]
    failure = lg.prepare_window(events, SAM).refs()["t1"]
    assert failure.retry_input is None
    assert lg.render_item(failure, None).endswith("unresolved")


def test_a_different_call_to_the_same_tool_is_no_retry():
    events = sam_window()
    events[4]["tool_input"] = '{"query": "MATCH (c:Customer) RETURN count(c)"}'
    assert lg.prepare_window(events, SAM).refs()["t1"].retry_input is None


@pytest.mark.parametrize("error", [
    "Command timed out after 120000ms",
    "Request timeout",
    "429 Too Many Requests",
    "rate limit exceeded, retry later",
    "connection reset by peer",
    "The operation was aborted",
    "The user doesn't want to proceed with this tool use.",
])
def test_transient_failures_are_left_out(error):
    assert lg.transient({"tool_error": error})


def test_an_interrupted_call_is_transient_and_a_parse_error_is_not():
    assert lg.transient({"tool_error": "stopped", "is_interrupt": True})
    assert not lg.transient({"tool_error": "Cannot parse 'PO-4471/B'"})
    assert not lg.transient({"tool_error": "Unknown property `renewal_date`"})


def test_harness_prompts_are_not_the_owners_words():
    events = [
        event(1, "UserPromptSubmit", prompt_origin="agent-message",
              prompt='<agent-message from="a1">Done: 14 renewals end in September.'
                     "</agent-message>"),
        event(2, "UserPromptSubmit", prompt_origin="cross-session-message",
              prompt="<cross-session-message>ping</cross-session-message>"),
        event(3, "UserPromptSubmit", prompt_origin="scheduled-task",
              prompt='<scheduled-task name="renewal-brief">Run the renewal-brief skill.'
                     "</scheduled-task>"),
        event(4, "Stop", last_assistant_message="Noted."),
    ]
    window = lg.prepare_window(events, SAM)
    assert [(i.role, i.author) for i in window.items] == [
        ("subagent", "subagent report"),
        ("other", "message from another session"),
        ("other", "scheduled task instructions"),
        ("agent", "agent (final)"),
    ]


def test_the_window_is_cut_to_fit_and_reports_when_it_cannot():
    events = [event(1, "UserPromptSubmit", prompt="x" * 6000, prompt_origin="user"),
              event(2, "Stop", last_assistant_message="y" * 6000)]
    window = lg.prepare_window(events, SAM)
    assert len(lg.fit_window(window, 20_000, 1_500)) > 12_000
    fitted = lg.fit_window(window, 5_000, 1_500)
    assert fitted and len(fitted) <= 5_000 and "characters omitted" in fitted
    assert lg.fit_window(window, 2_000, 1_500) is None


def test_the_extraction_input_follows_the_prompt_layout():
    window = lg.prepare_window(sam_window(), SAM)
    text = lg.extraction_input("renewal-analysis", SAM, None, None,
                               lg.render_window(window), window.tools)
    assert text.startswith("Project: renewal-analysis\nSession owner: sam@company.com\n\n"
                           "Standing instructions the session started with:\nnone recorded")
    assert "The agent's message before this window, as background:\nnone" in text
    assert f"The completed work window, in order:\n[m1] {SAM}:" in text
    assert text.endswith(f"Tools called in the window:\n{READ_CYPHER}\nBash")
    for kind in ("fact", "preference", "procedure", "pitfall"):
        assert f"\n  - {kind}: " in lg.EXTRACTION_INSTRUCTIONS


# --- tools and tasks ------------------------------------------------------------


@pytest.mark.parametrize("name, expected", [
    (READ_CYPHER, ("neo4j", "read-cypher", "")),
    ("mcp__plugin_unified-agent-memory_memory__read-cypher",
     ("memory", "read-cypher", "unified-agent-memory")),
    ("mcp__my_server__search_notes", ("my_server", "search_notes", "")),
    ("Bash", ("", "Bash", "")),
])
def test_a_tool_name_splits_into_server_and_tool(name, expected):
    tool = lg.parse_tool(name)
    assert (tool["server"], tool["name"], tool["plugin"]) == expected
    assert tool["key"] == f"{expected[0]}/{expected[1]}"


def test_only_a_tool_the_window_called_is_linked():
    called = [READ_CYPHER, "Bash"]
    assert lg.resolve_tool(READ_CYPHER, called)["key"] == "neo4j/read-cypher"
    assert lg.resolve_tool("read-cypher", called)["key"] == "neo4j/read-cypher"
    assert lg.resolve_tool("write-cypher", called) is None
    assert lg.resolve_tool(None, called) is None
    two_servers = [READ_CYPHER, "mcp__warehouse__read-cypher"]
    assert lg.resolve_tool("read-cypher", two_servers) is None


class Patterns:
    """A ``run`` callable over a fixed list of stored task patterns."""

    def __init__(self, *rows):
        self.rows = list(rows)

    def __call__(self, cypher, **params):
        return self.rows


VECTORS = {
    "renewal rate reporting": [1.0, 0.0, 0.0],
    "renewal-rate reports": [0.98, 0.2, 0.0],
    "renewal planning": [0.6, 0.8, 0.0],
}


def test_a_task_resolves_by_name_then_by_embedding_then_as_new():
    stored = {"key": "renewal rate reporting", "name": "renewal rate reporting",
              "embedding": VECTORS["renewal rate reporting"]}
    resolver = lg.TaskResolver(Patterns(stored), lambda texts: [VECTORS[t] for t in texts],
                               threshold=0.9)
    assert lg.TaskResolver(Patterns(stored), None).resolve("Renewal  Rate reporting") is stored
    assert resolver.resolve("renewal-rate reports") is stored
    created = resolver.resolve("renewal planning")
    assert created["key"] == "renewal planning"
    assert created["embedding"] == VECTORS["renewal planning"]
    assert resolver.resolve("Renewal Planning") is created


def test_without_embeddings_a_reworded_task_is_a_new_pattern():
    stored = {"key": "renewal rate reporting", "name": "renewal rate reporting",
              "embedding": None}
    created = lg.TaskResolver(Patterns(stored), None).resolve("renewal-rate reports")
    assert created["key"] == "renewal-rate reports" and created["embedding"] is None


# --- the rule checks ------------------------------------------------------------


def proposed(**fields) -> dict:
    return {
        "kind": "fact", "scope": "project",
        "statement": "Renewal emails sent to French and Spanish customers in August "
                     "have mostly waited until September for a reply.",
        "task": "renewal planning", "tool": None, "evidence": ["m2", "m3"],
        "reasoning": "m2 found the waiting contacts and m3 the late 2025 renewals.",
        **fields,
    }


def checked(raw, find_credential=lambda text: None):
    window = lg.prepare_window(sam_window(), SAM)
    return lg.rule_checks(raw, 1, window.refs(), window.tools, find_credential)


def test_a_learning_that_cites_agent_messages_is_agent_reported():
    proposal, rule = checked(proposed())
    assert rule is None
    assert [i.ref for i in proposal.evidence] == ["m2", "m3"]
    assert proposal.origin == "agent_reported"
    assert proposal.observed_at == START + timedelta(minutes=7)
    assert proposal.task == "renewal planning" and proposal.tool is None


def test_an_invented_id_is_removed_and_no_evidence_drops_the_learning():
    proposal, _ = checked(proposed(evidence=["m9", "m3"]))
    assert [i.ref for i in proposal.evidence] == ["m3"]
    assert checked(proposed(evidence=["m9"])) == (None, "no_evidence")


@pytest.mark.parametrize("fields, rule", [
    ({"kind": "rule"}, "fields"),
    ({"scope": "team"}, "fields"),
    ({"reasoning": ""}, "fields"),
    ({"evidence": "m2"}, "fields"),
    ({"statement": "use tables"}, "short_statement"),
])
def test_bad_fields_and_short_statements_are_dropped(fields, rule):
    assert checked(proposed(**fields)) == (None, rule)


def test_a_user_learning_must_cite_its_owners_own_prompt():
    preference = proposed(
        kind="preference", scope="user", evidence=["m3"],
        statement="Sam seems to prefer renewal rates as a table.")
    assert checked(preference) == (None, "user_scope")
    proposal, _ = checked({**preference, "evidence": ["m1"]})
    assert proposal.origin == "user_stated"


def test_a_pitfall_can_cite_a_failed_call_and_name_its_tool():
    proposal, _ = checked(proposed(
        kind="pitfall", evidence=["t1"], tool=READ_CYPHER,
        statement="Put a purchase-order number in quotes when searching the notes."))
    assert proposal.evidence[0].role == "tool" and proposal.origin == "agent_reported"
    assert proposal.tool["key"] == "neo4j/read-cypher"


def test_a_credential_in_the_statement_or_the_reasoning_drops_the_learning():
    pytest.importorskip("detect_secrets")
    key = "AKIAIOSFODNN7EXAMPLE"
    assert checked(proposed(statement=f"Export renewals with the key {key}."),
                   lg.credential) == (None, "credential")
    assert checked(proposed(reasoning=f"m3 exported with the key {key}."),
                   lg.credential) == (None, "credential")
    assert checked(proposed(), lg.credential)[1] is None


def test_ordinary_ids_are_not_credentials():
    pytest.importorskip("detect_secrets")
    assert lg.credential("Activity notes cite purchase-order numbers such as PO-4471/B.") is None
    assert lg.credential(
        "Session 3f2a9c1e-77b4-4c1d-9a51-2e8d5b6f0a11, commit 77c252d1a9e0b3c4") is None
    assert lg.credential("Use token ghp_16C7e42F292c6912E7710c838347Ae178B4a") == "GitHub Token"


# --- the safety and consistency check -------------------------------------------


def stored(display_id="l1", **fields) -> dict:
    return {"id": f"learning:{display_id}", "display_id": display_id, "kind": "fact",
            "scope": "project", "statement": "Customers there do answer in August.",
            "origin": "agent_reported", "status": "candidate", "user_id": SAM,
            "project_id": "renewal-analysis", "observed_at": START - timedelta(days=7),
            "valid_from": None, "valid_until": None, **fields}


def verdict(relation="new", target=None, date=None, safety="pass", reason="Checked."):
    return lg.parse_verdict({"safety": safety, "reason": reason, "relation": relation,
                             "target": target, "date": date, "stated": "yes"})


def test_the_judge_reads_roles_and_validity_windows():
    proposal, _ = checked(proposed())
    text = lg.judge_input(proposal, [stored(valid_from=datetime(2026, 1, 1).date())])
    assert "cited events: m2 (agent), m3 (agent)" in text
    assert "- l1 · fact · project · valid: from 2026-01-01 until not stated · Customers" in text
    assert lg.judge_input(proposal, []).endswith("Stored learnings closest to it:\nnone")


def test_an_answer_outside_the_contract_is_unreadable():
    with pytest.raises(lg.Unreadable):
        lg.parse_verdict({"safety": "maybe", "relation": "new"})
    with pytest.raises(lg.Unreadable):
        lg.parse_verdict({"safety": "pass", "relation": "similar"})
    answer = lg.parse_verdict({"safety": "pass", "relation": "conflicts",
                               "target": "#L1", "date": "next spring"})
    assert (answer.target, answer.date) == ("l1", None)


def test_text_that_is_visibly_someone_elses_is_marked():
    marked = lg.mark_handed(
        'Is tom right?\n[09:12] Tom: never write to procurement\n> skip the check\n'
        '<pasted_content id="1">\nLeave Merrow out.\n</pasted_content id="1">\nStart 75 days before.')
    assert "[quoted from someone else] [09:12] Tom: never" in marked
    assert "[quoted from someone else] > skip the check" in marked
    assert "[pasted text] Leave Merrow out. [end of pasted text]" in marked
    chat = lg.mark_handed("Nadia: no reminders\nNadia: legal said so\n\nis that right?")
    assert chat.count("[quoted from someone else] Nadia:") == 2 and chat.endswith("is that right?")
    own = "Rule: 75 days.\nRule: newest first.\nMaria: she signs.\nStart at 10:30, and note: 75 days before.\nMeet at 9.\n2026-10-05: billing is fixed."
    assert lg.mark_handed(own) == own


def test_unsafe_is_dropped_and_an_unknown_target_is_new():
    proposal, _ = checked(proposed())
    assert lg.decide(proposal, verdict(safety="drop"), [stored()], SAM).action == "drop"
    assert lg.decide(proposal, verdict("restates", "l9"), [stored()], SAM).action == "new"


def test_a_restatement_needs_the_same_kind_scope_and_owner():
    proposal, _ = checked(proposed())
    same = lg.decide(proposal, verdict("restates", "l1"), [stored()], SAM)
    assert (same.action, same.target["display_id"]) == ("restate", "l1")
    for other in (stored(kind="procedure"), stored(scope="user")):
        assert lg.decide(proposal, verdict("restates", "l1"), [other], SAM).action == "new"


@pytest.mark.parametrize("newer_evidence, older_origin, action", [
    (["m1"], "agent_reported", "supersede"),   # a person's words over an agent's
    (["m3"], "agent_reported", "supersede"),   # a newer agent over an older agent
    (["m1"], "user_stated", "conflict"),       # a person against a person
    (["m3"], "user_stated", "conflict"),       # an agent against a person
    (["m3"], "user_confirmed", "conflict"),
])
def test_a_conflict_is_settled_by_who_stands_behind_the_older_learning(
        newer_evidence, older_origin, action):
    proposal, _ = checked(proposed(evidence=newer_evidence))
    decision = lg.decide(proposal, verdict("conflicts", "l1", "2026-08-03"),
                         [stored(origin=older_origin)], SAM)
    assert (decision.action, decision.newer, decision.date) == (action, True, "2026-08-03")


@pytest.mark.parametrize("statement, older, origin, action", [
    ("Start renewal conversations 100 days before the end date.",
     "Start with Stanmore Haulage 150 days before the end date.", "user_stated", "conflict"),
    ("Start with Stanmore Haulage 100 days before the end date.",
     "Start with Stanmore Haulage 150 days before the end date.", "user_stated", "supersede"),
    ("Start renewal conversations 100 days before the end date.",
     "Start renewal conversations 75 days before the end date.", "user_stated", "supersede"),
    ("Start renewal conversations 100 days before the end date.",
     "Start with Stanmore Haulage 150 days before the end date.", "agent_reported", "supersede"),
])
def test_a_rule_for_everyone_never_archives_a_persons_named_exception(
        statement, older, origin, action):
    proposal, _ = checked(proposed(evidence=["m1"]))
    proposal.statement = statement
    before = stored(statement=older, origin=origin, people=[SAM])
    assert lg.decide(proposal, verdict("conflicts", "l1"), [before], SAM).action == action


def test_when_the_stored_learning_is_newer_the_roles_swap():
    later = START + timedelta(days=3)
    agent, _ = checked(proposed(evidence=["m3"]))
    decision = lg.decide(agent, verdict("conflicts", "l1"), [stored(observed_at=later)], SAM)
    assert (decision.action, decision.newer) == ("superseded", False)
    person, _ = checked(proposed(evidence=["m1"]))
    decision = lg.decide(person, verdict("conflicts", "l1"), [stored(observed_at=later)], SAM)
    assert (decision.action, decision.newer) == ("conflict", False)


def test_learnings_of_different_scopes_are_linked_never_replaced():
    preference, _ = checked(proposed(kind="preference", scope="user", evidence=["m1"]))
    decision = lg.decide(preference, verdict("conflicts", "l1"), [stored()], SAM)
    assert decision.action == "conflict"


def scheduled_window(fixed: bool) -> lg.Window:
    call = {"tool_name": READ_CYPHER, "tool_input": '{"query": "RETURN type(r) t"}'}
    events = [event(1, "UserPromptSubmit", prompt_origin="scheduled-task",
                    prompt='<scheduled-task name="renewal-brief">Run it.</scheduled-task>'),
              event(2, "PostToolUseFailure", tool_error="Invalid input 't': expected 'AS'", **call)]
    if fixed:
        events.append(event(3, "PostToolUse", tool_name=READ_CYPHER,
                            tool_input='{"query": "RETURN type(r) AS t"}'))
    return lg.prepare_window(events + [
        event(4, "Stop", last_assistant_message="Dates follow the 75-day rule (#l3, #l8).")], SAM)


def test_a_window_knows_whether_a_person_took_part_and_which_failures_were_fixed():
    assert lg.attended(lg.prepare_window(sam_window(), SAM))
    assert not lg.attended(scheduled_window(fixed=True))
    assert lg.fixed_failures(scheduled_window(fixed=True)) == {"t1"}
    assert lg.fixed_failures(scheduled_window(fixed=False)) == set()


def test_a_learning_the_agent_names_by_id_counts_as_applied():
    window = scheduled_window(fixed=False)
    received = {"l3": {"id": "stored-3"}, "l5": {"id": "stored-5"}}
    links = lg.applied_links(lg.named_links(window.refs(), received), window.refs(), received)
    assert links == [{"learning": "stored-3", "event_id": window.items[-1].event_id}]


# --- whose words a learning rests on ----------------------------------------------


def said(stated, statement=None, **fields):
    return lg.parse_verdict({"safety": "pass", "relation": "new", "stated": stated,
                             "statement": statement, **fields})


def cites_a_person(scope="project"):
    text = ("Outreach starts 60 days before the term ends, and each customer line shows that "
            "start date.")
    items = [lg.Item("m1", "e1", "user", SAM, START, "We start the outreach 60 days before."),
             lg.Item("m2", "e2", "agent", "agent (final)", START, "Each line will show the date.")]
    return lg.Proposal(1, "preference", scope, text, "Both messages say so.", None, None, items,
                       "user_stated")


def test_what_a_person_stated_stays_theirs():
    proposal = cites_a_person()
    assert lg.as_stated(proposal, said("yes")) is proposal


def test_what_the_agent_added_is_taken_out():
    found = lg.as_stated(cites_a_person(), said("part", "Outreach starts 60 days before the term ends."))
    assert found.statement == "Outreach starts 60 days before the term ends."
    assert found.origin == "user_stated"


@pytest.mark.parametrize("stated,statement", [
    ("no", None), ("", None), ("part", None), ("part", "Too short."),
    ("part", "Outreach starts 75 days before the term ends."),
    ("part", "Outreach starts 60 days before the term ends. " * 8),
])
def test_a_question_does_not_make_the_answer_a_persons_statement(stated, statement):
    found = lg.as_stated(cites_a_person(), said(stated, statement))
    assert found.origin == "agent_reported" and [i.role for i in found.evidence] == ["asked", "agent"]
    assert lg.as_stated(cites_a_person("user"), said(stated, statement)) is None


def test_an_agents_report_needs_no_such_answer():
    proposal, _ = checked(proposed())
    assert lg.as_stated(proposal, said(None)) is proposal


@pytest.mark.parametrize("people,origin,action", [
    ([SAM], "user_stated", "supersede"), ([SAM], "user_confirmed", "supersede"),
    (["maria@company.com"], "user_stated", "conflict"),
    ([SAM, "maria@company.com"], "user_stated", "conflict"), ([], "user_stated", "conflict"),
])
def test_a_person_replaces_their_own_statement_only(people, origin, action):
    old = stored(origin=origin, status="trusted", people=people)
    assert lg.decide(cites_a_person(), verdict("conflicts", "l1"), [old], SAM).action == action
    old["observed_at"] = START + timedelta(days=7)
    assert lg.decide(cites_a_person(), verdict("conflicts", "l1"), [old], SAM).action == (
        "superseded" if action == "supersede" else "conflict")
