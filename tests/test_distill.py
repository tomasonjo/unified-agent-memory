"""Drafting a task's next version: which learnings, when, and what code
accepts from the model."""

from __future__ import annotations

import json

import pytest

import distill
import episodes
import instructions as text_of
import tasks
from conftest import MARIA, PROJECT, ScriptedModel, capture
from instructions import Rejected

ALEX = "alex@company.com"
KEY = tasks.key(PROJECT, "renewal-brief")
TEXT = ("Prepare the renewal brief.\n\n"
        "1. Due soon. List the customers whose terms end by the close of next month. [l1]\n"
        "2. Outreach. Say whom to contact first.\n"
        "3. Write the brief. Name the version. [l2, l3]\n")
BRIEF = {"name": "renewal-brief", "title": "weekly renewal brief", "instructions": TEXT}
PAYER = "Outreach starts with the company that pays for a customer's subscription."
FACT = "Wadebridge Group pays for Greywell Care."

graph_test = pytest.mark.graph


# --- the rules for an answer, without a graph ---------------------------------------------


def settled(ref: str, statement: str, person: bool = True) -> dict:
    return {"id": f"id-{ref}", "display_id": ref, "statement": statement, "kind": "procedure",
            "person": person}


def source(ref: str, what: str = "holds", now: str | None = None) -> tasks.Source:
    return tasks.Source(ref, what == "holds", what, {"display_id": now or ref, "statement": "x"})


def planned(*offered: dict, broken=(), text: str = TEXT) -> distill.Plan:
    cited = {name: source(name) for name in text_of.citations(text)}
    cited.update({s.ref: s for s in broken})
    return distill.Plan({**BRIEF, "instructions": text, "key": KEY, "version": 1},
                        list(offered), list(broken), cited)


L12 = settled("l12", PAYER)
L20 = settled("l20", FACT)
ADD = {"op": "add", "text": "In the outreach, start with the company that pays.", "sources": ["l12"],
       "why": "Who pays decides."}
STEP = {**ADD, "after": 3, "text": "1. Find the company that pays."}
SECTION = ("\nRules the team has added. They hold for the steps above; each changes only what\n"
           "it says and leaves the rest of the steps as it is:\n")


def answer(*changes, left_out=()) -> dict:
    return {"changes": list(changes),
            "left_out": [{"id": i, "reason": "one customer"} for i in left_out]}


def test_a_rule_goes_into_a_section_of_its_own_and_the_steps_stay():
    checked = distill.check_answer(answer(ADD, left_out=["l20"]), planned(L12, L20))
    assert checked.edited.text == (
        TEXT + SECTION + "- In the outreach, start with the company that pays. [l12]\n")
    assert checked.left_out == [{"id": "l20", "reason": "one customer"}]
    assert tasks.change_lines(checked.edited.changes) == [
        "1. Add to the team's rules: “In the outreach, start with the company that pays. [l12]”"]
    # A line that the model names all the same decides nothing.
    named = distill.check_answer(answer({**ADD, "after": 40}), planned(L12)).edited.text
    assert named == checked.edited.text
    step = distill.check_answer(answer(STEP), planned(L12)).edited
    assert step.text.endswith("3. Find the company that pays. [l12]\n4." + TEXT.split("3.")[1])
    assert tasks.change_lines(step.changes) == [
        "1. Add a step after step 2: “Find the company that pays. [l12]”"]


def test_code_keeps_the_first_line_of_the_section():
    text = TEXT + SECTION + "- In the outreach, ask who pays. [l1]\n"
    for op in ("replace", "remove"):
        with pytest.raises(Rejected) as caught:
            distill.check_answer(answer({**ADD, "op": op, "line": 5}), planned(L12, text=text))
        assert caught.value.code == "section"
    change = {**ADD, "op": "replace", "line": 6}
    assert distill.check_answer(answer(change), planned(L12, text=text)).edited.text == (
        TEXT + SECTION + "- In the outreach, start with the company that pays. [l12, l1]\n")


def test_a_full_section_takes_no_more_rules_and_other_changes_go_on():
    held = "".join(f"- In the plan, name thing {n}. [l1]\n" for n in range(text_of.MAX_RULES - 1))
    more = settled("l13", "Outreach goes to the owner.")
    second = {**ADD, "text": "In the outreach, write to the owner.", "sources": ["l13"]}
    found = planned(L12, more, text=TEXT + SECTION + held)
    checked = distill.check_answer(answer(ADD, second), found)
    assert [c["sources"] for c in checked.edited.changes] == [["l12"]]
    assert checked.waiting == ["l13"]
    [said] = tasks.full(checked.edited.text)
    assert said.startswith("With 8 rules the team's list is full") and tasks.full(TEXT) == []
    found = planned(more, L12, text=checked.edited.text.replace(" [l12]", ""))
    checked = distill.check_answer(answer(second, STEP), found)
    assert [c["place"] for c in checked.edited.changes] == ["a step after step 2"]


def test_ids_are_read_however_the_model_writes_them():
    change = {**STEP, "after": "3", "sources": ["[L12]"]}
    assert distill.check_answer(answer(change, left_out=["#l20"]), planned(L12, L20)).edited.changes


@pytest.mark.parametrize("code,change", [
    ("format", {**ADD, "op": "rewrite"}),
    ("format", {"op": "add", "text": "1. x", "sources": ["l12"], "why": "y"}),
    ("format", {**STEP, "after": True}),
    ("no_such_line", {**STEP, "after": 9}),
    ("no_such_line", {**ADD, "op": "replace", "line": 0}),
    ("no_source", {**ADD, "sources": []}),
    ("no_source", {**ADD, "sources": "l12"}),
    ("unknown_source", {**ADD, "sources": ["l12", "l99"]}),
    ("unknown_source", {**ADD, "sources": ["l12", "l1"]}),
    ("no_why", {**ADD, "why": " "}),
    ("no_text", {**ADD, "text": "[l12]"}),
    ("no_text", {"op": "replace", "line": 3, "sources": ["l12"], "why": "y"}),
    ("several_lines", {**ADD, "text": "- one\n- two"}),
    ("line_too_long", {**ADD, "text": "company that pays " * 60}),
    ("step_number", {**ADD, "text": "After step 1, start with the company that pays."}),
    ("invented", {**ADD, "text": "Start with the company that pays within 14 days."}),
    ("invented", {**ADD, "text": "Ask Dana Whitlock which company pays."}),
    ("invented", {**ADD, "text": "Start with the company that pays, see https://x.example."}),
    ("invented", {**ADD, "text": "Start with the company in `payers.csv`."}),
    ("repeats", {**ADD, "text": "Say whom to contact first."}),
])
def test_an_answer_that_breaks_a_rule_is_rejected(code, change):
    with pytest.raises(Rejected) as caught:
        distill.check_answer(answer(change), planned(L12))
    # A change without a source leaves its learning unsettled as well.
    assert caught.value.code.removesuffix("+not_settled") == code


def test_a_credential_in_the_answer_is_rejected():
    pytest.importorskip("detect_secrets")
    with pytest.raises(Rejected) as caught:
        distill.check_answer(answer({**ADD, "text": "Log in with AKIAIOSFODNN7EXAMPLE."}),
                             planned(settled("l12", "Log in with AKIAIOSFODNN7EXAMPLE.")))
    assert caught.value.code == "credential"


@pytest.mark.parametrize("raw", [{}, {"changes": {}}, {"changes": [], "left_out": "none"},
                                 {"changes": ["add"], "left_out": []}])
def test_an_answer_of_another_shape_is_rejected(raw):
    with pytest.raises(Rejected) as caught:
        distill.check_answer(raw, planned(L12))
    assert "format" in caught.value.code


@pytest.mark.parametrize("code,raw", [
    ("not_settled", answer(ADD)),
    ("used_and_left_out", answer(ADD, left_out=["l12", "l20"])),
    ("no_reason", {"changes": [ADD], "left_out": [{"id": "l20"}]}),
])
def test_every_learning_is_used_or_left_out_with_a_reason(code, raw):
    with pytest.raises(Rejected) as caught:
        distill.check_answer(raw, planned(L12, L20))
    assert caught.value.code == code


def test_every_broken_rule_is_named_at_once():
    with pytest.raises(Rejected) as caught:
        distill.check_answer(answer({**ADD, "why": ""}, {**STEP, "after": 9}), planned(L12, L20))
    assert caught.value.code == "no_why+no_such_line+not_settled"
    assert "change 1:" in str(caught.value) and "change 2:" in str(caught.value)


def test_an_agents_report_does_not_move_a_line_that_holds():
    change = {"op": "replace", "line": 3, "text": "Outreach. Start with the company that pays.",
              "sources": ["l12"], "why": "y"}
    for op in (change, {**change, "op": "remove"}, {**change, "line": 2}):
        with pytest.raises(Rejected) as caught:
            distill.check_answer(answer(op), planned(settled("l12", PAYER, person=False)))
        assert caught.value.code == "line_still_holds"
    assert distill.check_answer(answer(change), planned(L12)).edited.changes


def test_a_replaced_line_keeps_the_citations_that_hold():
    change = {"op": "replace", "line": 4, "text": "Write the brief. Name the company that pays.",
              "sources": ["l12"], "why": "y"}
    text = distill.check_answer(
        answer(change), planned(L12, broken=[source("l2", "retracted")])).edited.text
    assert "3. Write the brief. Name the company that pays. [l12, l3]\n" in text


def test_a_line_whose_source_was_retracted_can_go():
    broken = [source("l1", "retracted")]
    gone = {"op": "remove", "line": 2, "sources": ["l1"], "why": "It was retracted."}
    text = distill.check_answer(answer(gone), planned(broken=broken)).edited.text
    assert text == ("Prepare the renewal brief.\n\n1. Outreach. Say whom to contact first.\n"
                    "2. Write the brief. Name the version. [l2, l3]\n")
    with pytest.raises(Rejected) as caught:
        distill.check_answer(answer({**gone, "line": 3}), planned(broken=broken))
    assert "unknown_source" in caught.value.code
    bare = {"op": "replace", "line": 2, "text": "Due soon. List them.", "sources": ["l1"],
            "why": "y"}
    with pytest.raises(Rejected) as caught:
        distill.check_answer(answer(bare), planned(broken=broken))
    assert caught.value.code == "no_source"


SMALL = ("1. Due soon. List the customers.\n"
         "2. Write it. Leave out customers under $5,000. They renew on their own. [l11]\n")


def test_a_rule_of_two_sentences_goes_as_a_whole():
    """Seen in a trial: the cited sentence went, and the order before it stayed."""
    stays = settled("l20", "Small customers stay in the brief.")
    l11 = tasks.Source("l11", False, "disputed", {"display_id": "l11", "statement": "x"},
                       {"display_id": "l20", "statement": "x"})
    found = planned(stays, broken=[l11], text=SMALL)
    found.wrote = {"l11": {"Leave out customers under $5,000.", "They renew on their own."}}
    assert "It put in: “Leave out customers under $5,000.” / “They" in distill.task_input(found)
    cut = {"op": "remove", "line": 2, "was": "They renew on their own.", "sources": ["l11"],
           "why": "y"}
    edited = distill.check_answer(answer(cut, left_out=["l20"]), found).edited
    assert edited.text == "1. Due soon. List the customers.\n2. Write it.\n"
    assert edited.changes[0]["stays"] == "Write it."
    new = {"op": "replace", "line": 2, "was": "They renew on their own.",
           "text": "Small customers stay in the brief.", "sources": ["l20"], "why": "y"}
    with pytest.raises(Rejected) as caught:
        distill.check_answer(answer(new), found, last=True)
    assert caught.value.code == "part_of_a_rule"
    new["was"] = "Leave out customers under $5,000. They renew on their own."
    assert distill.check_answer(answer(new), found).edited.text.endswith(
        "2. Write it. Small customers stay in the brief. [l20]\n")


def test_a_replacement_may_resemble_the_line_it_replaces_and_no_other():
    short = {"op": "replace", "line": 2, "sources": ["l12"], "why": "y",
             "text": "Due soon. List the customers whose terms end by the close of this month."}
    said = settled("l12", "The list covers terms that end by the close of this month.")
    assert "close of this month.\n   [l12, l1]" in distill.check_answer(
        answer(short), planned(said)).edited.text
    same = {**short, "text": "Due soon. List the customers whose terms end by the close of next month."}
    for change, code in ((same, "no_change"), ({**same, "line": 3}, "repeats")):
        with pytest.raises(Rejected) as caught:
            distill.check_answer(answer(change), planned(L12))
        assert caught.value.code == code
    # The same words with a citation that holds mend a broken one.
    mended = distill.check_answer(answer(same), planned(L12, broken=[source("l1", "replaced", "l12")]))
    assert "close of next month.\n   [l12]" in mended.edited.text


def test_a_broken_citation_whose_line_changed_is_settled_even_when_listed():
    gone = {"op": "replace", "line": 4, "text": "Write the brief. Name the company that pays.",
            "sources": ["l12"], "why": "y"}
    checked = distill.check_answer(answer(gone, left_out=["l2"]),
                                   planned(L12, broken=[source("l2", "retracted")]))
    assert checked.edited.changes and checked.left_out == []


def test_a_changed_sentence_settles_the_citation_that_stands_behind_it():
    """Seen with haiku: the citation stood after the next sentence, and an
    answer that named it as a source was turned back twice."""
    text = "1. List terms that end by next month. Flag failed payments. [l9]\n"
    found = planned(settled("l25", "The list covers 60 days."), text=text,
                    broken=[source("l9", "replaced", "l25")])
    change = {"op": "replace", "line": 1, "was": "List terms that end by next month.",
              "text": "List terms that end within 60 days.", "sources": ["l25", "l9"], "why": "y"}
    checked = distill.check_answer(answer(change), found)
    assert checked.edited.text == text.replace("by next month.", "within 60 days. [l25]")
    assert checked.waiting == []


def test_an_eleventh_step_is_rejected():
    ten = "".join(f"{n}. Do thing {n}.\n" for n in range(1, 11))
    with pytest.raises(Rejected) as caught:
        distill.check_answer(
            answer({**STEP, "after": 10}),
            planned(L12, text=ten))
    assert caught.value.code == "too_many_steps"


def test_the_model_reads_numbered_lines_and_what_broke():
    found = planned(L12, settled("l15", "Two\nlines.", person=False),
                    broken=[source("l1", "replaced", "l12")])
    said = distill.task_input(found)
    assert "3| 2. Outreach. Say whom to contact first." in said
    assert f"l12 · procedure · stated by a person · {PAYER}" in said
    assert "l15 · procedure · reported by agents · Two lines." in said
    assert "l1, cited in line 2, was replaced by l12" in said


def test_only_four_changes_go_into_a_draft_and_the_rest_wait():
    offered = [settled(f"l{n}", f"A brief names thing {n}.") for n in range(20, 26)]
    broken = [source("l1", "retracted")]
    changes = [{**ADD, "text": f"Name thing {n}.", "sources": [f"l{n}"]}
               for n in (25, 24, 23, 22, 21, 20)]
    changes.append({"op": "remove", "line": 2, "sources": ["l1"], "why": "y"})
    checked = distill.check_answer(answer(*changes), planned(*offered, broken=broken))
    assert [c["sources"] for c in checked.edited.changes] == [["l1"], ["l20"], ["l21"], ["l22"]]
    assert checked.waiting == ["l23", "l24", "l25"]
    assert "thing 23" not in checked.edited.text


def test_a_change_leaves_the_sentences_alone_that_no_source_is_about():
    """Seen with haiku: it moved a date and shortened the flags beside it."""
    found = planned(L12)
    found.task["instructions"] = "1. List the customers. Flag failed payments. Sort by date.\n"
    more = answer({"op": "replace", "line": 1, "sources": ["l12"], "why": "w",
                   "text": "List the company that pays, with failed payments. Sort by date."})
    with pytest.raises(Rejected) as caught:
        distill.check_answer(more, found)
    assert caught.value.code == "rewrites_more" and "“Flag failed payments.”" in str(caught.value)
    # The second answer goes to the person, who sees both sentences.
    shown = tasks.change_lines(distill.check_answer(more, found, last=True).edited.changes)[0]
    assert "Flag failed payments." in shown and "with failed payments." in shown
    one = answer({"op": "replace", "line": 1, "sources": ["l12"], "why": "w",
                  "text": "List the company that pays. Flag failed payments. Sort by date."})
    assert distill.check_answer(one, found)


SEATS = ("1. List the customers.\n"
         "2. Plan. From the customers of step 1, take the five largest.\n"
         "   Outreach starts 75 days before the term ends. [l6]\n"
         "3. Check:\n   - Report plans above 40 seats. [l7]\n   - Report missing owners.\n")


@pytest.mark.parametrize("line,ref,was,now", [
    (2, "l6", "Outreach starts 75 days before the term ends.",
     "Outreach starts 100 days before the term ends."),
    (3, "l7", "Report plans above 40 seats.", "Report plans above 50 seats.")])
def test_a_replaced_rule_changes_its_sentence_alone(line, ref, was, now):
    """Seen in the benchmark: a step that names another step, or holds a
    list, could not be changed, and the old rule stayed in the text."""
    l10 = settled("l10", now)
    found = planned(l10, broken=[source(ref, "replaced", "l10")], text=SEATS)
    change = {"op": "replace", "line": line, "was": was, "text": now, "sources": ["l10"],
              "why": "The rule changed."}
    checked = distill.check_answer(answer(change), found)
    assert checked.edited.text == SEATS.replace(f"{was} [{ref}]", f"{now} [l10]")
    assert tasks.change_lines(checked.edited.changes) == [
        f"1. Change in step {line} from “{was}” to “{now} [l10]”"]


def test_a_whole_line_may_keep_the_step_it_names():
    l10 = settled("l10", "The plan takes the ten largest customers.")
    text = "1. List the customers.\n2. From the customers of step 1, take the five largest.\n"
    change = {"op": "replace", "line": 2, "sources": ["l10"], "why": "w",
              "text": "From the customers of step 1, take the ten largest."}
    assert distill.check_answer(answer(change), planned(l10, text=text))
    with pytest.raises(Rejected):
        distill.check_answer(answer({**change, "text": "From step 3, take the ten largest."}),
                             planned(l10, text=text))


def turned_down(found: distill.Plan) -> distill.Plan:
    found.turned_down = [{"op": "add", "line": None, "place": "to the team's rules", "was": None,
                          "now": "Show rates as a table. [l14]", "sources": ["l14"],
                          "note": "A table breaks in the email."}]
    found.earlier = {"l14": source("l14")}
    found.earlier["l14"].now["statement"] = "The brief shows rates as a table."
    return found


def test_an_edit_that_a_person_turned_down_needs_a_new_source():
    found = turned_down(planned(settled("l30", "Sam wants the rates as a table again.")))
    assert ("- add to the team's rules: Show rates as a table. [l14] · The person said: A table breaks in "
            "the email.") in distill.task_input(found)
    again = {**ADD, "text": "Show the rates as a table.", "sources": ["l14"]}
    with pytest.raises(Rejected) as caught:
        distill.check_answer(answer(again, left_out=["l30"]), found)
    assert caught.value.code == "turned_down"
    both = {**again, "sources": ["l30", "l14"]}
    assert "[l30, l14]" in distill.check_answer(answer(both), found).edited.text


# --- which learnings qualify -------------------------------------------------------------------


@pytest.fixture
def brief(graph):
    for ref in ("l1", "l2", "l3"):
        learned(graph, ref, f"Statement {ref}.")
    tasks.publish(graph.session, PROJECT, BRIEF)
    graph.session.run(tasks.DRAFT_SCHEMA).consume()
    run_session(graph, "s-run", MARIA)
    return graph


def run_session(graph, session_id: str, person: str) -> str:
    """A session that received the task's instructions, with one event."""
    event = capture(session_id, "UserPromptSubmit", prompt="Run the renewal-brief skill.")
    graph.session.run("MATCH (s:Session {session_id: $s}) SET s.user_id = $u",
                      s=session_id, u=person).consume()
    graph.session.execute_write(tasks.record_delivery, event, KEY)
    return event


def learned(graph, ref: str, statement: str = PAYER, session: str | None = None,
            role: str = "tool", **props) -> str:
    fields = {"status": "trusted", "origin": "user_stated", "scope": "project",
              "project_id": PROJECT, "kind": "procedure", "user_id": MARIA, **props}
    graph.session.run(
        "CREATE (l:Learning {id: 'id-' + $ref, display_id: $ref, statement: $statement, "
        "created_at: datetime()}) SET l += $fields",
        ref=ref, statement=statement, fields=fields).consume()
    if session:
        witness(graph, ref, session, role)
    return ref


def witness(graph, ref: str, session: str, role: str = "tool", **props) -> None:
    graph.session.run(
        "MATCH (l:Learning {display_id: $ref}) MATCH (e:SessionEvent {session_id: $session}) "
        "MATCH (s:Session {session_id: $session}) "
        "WITH l, e, s ORDER BY e.timestamp DESC LIMIT 1 SET e.user_id = s.user_id "
        "CREATE (l)-[x:EVIDENCED_BY {role: $role}]->(e) SET x += $props",
        ref=ref, session=session, role=role, props=props).consume()


def ready(graph) -> list[str]:
    return [l["display_id"] for l in distill.qualifying(
        episodes.reader(graph.session), PROJECT, KEY)]


@graph_test
@pytest.mark.parametrize("props,qualifies", [
    ({}, True), ({"origin": "user_confirmed"}, True), ({"origin": "agent_reported"}, False),
    ({"status": "candidate"}, False), ({"status": "stale"}, False),
    ({"scope": "user"}, False), ({"scope": "general"}, False), ({"project_id": "other"}, False),
])
def test_which_learnings_qualify(brief, props, qualifies):
    learned(brief, "l12", session="s-run", **props)
    assert ready(brief) == (["l12"] if qualifies else [])


@graph_test
def test_a_learning_in_an_open_conflict_waits(brief):
    learned(brief, "l12", session="s-run")
    learned(brief, "l13", "Outreach starts with the user.", status="candidate")
    brief.session.run("MATCH (a:Learning {display_id: 'l12'}), (b:Learning {display_id: 'l13'}) "
                      "CREATE (b)-[:CONFLICTS_WITH]->(a)").consume()
    assert ready(brief) == []
    brief.session.run("MATCH (b:Learning {display_id: 'l13'}) SET b.status = 'archived'").consume()
    assert ready(brief) == ["l12"]


@graph_test
def test_a_private_preference_keeps_no_project_learning_out_of_a_draft(brief):
    learned(brief, "l12", session="s-run")
    learned(brief, "l13", "I want users only.", scope="user")
    brief.session.run("MATCH (a:Learning {display_id: 'l12'}), (b:Learning {display_id: 'l13'}) "
                      "CREATE (b)-[:CONFLICTS_WITH]->(a)").consume()
    assert ready(brief) == ["l12"]


@graph_test
def test_agents_reports_need_the_sessions_of_two_people(brief):
    learned(brief, "l12", session="s-run", origin="agent_reported")
    run_session(brief, "s-again", MARIA)
    witness(brief, "l12", "s-again")
    assert ready(brief) == []  # one person's schedule, however often it ran
    run_session(brief, "s-alex", ALEX)
    witness(brief, "l12", "s-alex")
    assert ready(brief) == ["l12"]


@graph_test
@pytest.mark.parametrize("merged", [False, True])
def test_a_run_that_repeats_what_it_received_is_no_second_witness(brief, merged):
    learned(brief, "l12", session="s-run", origin="agent_reported")
    first = run_session(brief, "s-alex", ALEX)
    received = learned(brief, "l11", status="merged") if merged else "l12"
    brief.session.run("MATCH (l:Learning {display_id: $r}), (e:SessionEvent {event_id: $e}) "
                      "CREATE (l)-[:INJECTED_AT]->(e)", r=received, e=first).consume()
    if merged:
        brief.session.run("MATCH (a:Learning {display_id: 'l11'}), (b:Learning {display_id: 'l12'})"
                          " CREATE (a)-[:MERGED_INTO]->(b)").consume()
    capture("s-alex", "Stop", last_assistant_message="The payer decides.")
    witness(brief, "l12", "s-alex", **({"merged_from": "id-l11"} if merged else {}))
    assert ready(brief) == []
    # Nor when the agent's repetition was read as a person's words.
    witness(brief, "l12", "s-alex", role="user")
    assert ready(brief) == []
    # Alex saying it in a session that had not received it counts.
    run_session(brief, "s-alex-2", ALEX)
    witness(brief, "l12", "s-alex-2", role="user")
    assert ready(brief) == ["l12"]


@graph_test
def test_a_persons_words_count_unless_the_session_had_received_them(brief):
    given = capture("s-m", "UserPromptSubmit", prompt="What do we know about payers?")
    said = capture("s-m", "UserPromptSubmit", prompt="Right, the payer decides.")
    learned(brief, "l12", session="s-m")
    brief.session.run("MATCH (l:Learning {display_id: 'l12'})-[r:EVIDENCED_BY]->() DELETE r").consume()
    brief.session.run("MATCH (l:Learning {display_id: 'l12'}), (g:SessionEvent {event_id: $g}), "
                      "(s:SessionEvent {event_id: $s}) CREATE (l)-[:INJECTED_AT]->(g), "
                      "(l)-[:EVIDENCED_BY {role: 'user'}]->(s)", g=given, s=said).consume()
    learned(brief, "l13", "A plan names its payer.", session="s-run")
    brief.session.run("MATCH (l:Learning) WHERE l.display_id IN ['l12', 'l13'] "
                      "MERGE (t:TaskPattern {id: 't'}) MERGE (l)-[:FOR_TASK]->(t)").consume()
    assert ready(brief) == ["l13"]
    brief.session.run("MATCH (l:Learning {display_id: 'l12'}) SET l.origin = 'user_confirmed'"
                      ).consume()
    assert ready(brief) == ["l12", "l13"]


@graph_test
def test_learnings_of_the_same_pattern_belong_to_the_task_and_others_do_not(brief):
    capture("s-else", "UserPromptSubmit", prompt="Plan a renewal.")
    learned(brief, "l12", session="s-run")
    learned(brief, "l13", "A plan names its payer.", session="s-else")
    learned(brief, "l14", "Forecasts use the closing rate.", session="s-else")
    brief.session.run("MATCH (l:Learning) WHERE l.display_id IN ['l12', 'l13'] "
                      "MERGE (t:TaskPattern {id: 't'}) MERGE (l)-[:FOR_TASK]->(t)").consume()
    assert ready(brief) == ["l12", "l13"]


@graph_test
def test_a_correction_of_a_colleagues_rule_is_ready_at_once(brief):
    learned(brief, "l12", session="s-run")
    learned(brief, "l13", "Outreach starts with the user.", session="s-run", status="candidate")
    brief.session.run("MATCH (a:Learning {display_id: 'l12'}), (b:Learning {display_id: 'l13'}) "
                      "CREATE (b)-[:CONFLICTS_WITH {reason: $r}]->(a)",
                      r=distill.serving.DIFFERS).consume()
    assert ready(brief) == ["l13"]


@graph_test
def test_a_rule_that_names_the_task_belongs_to_it_wherever_it_was_stated(brief):
    capture("s-else", "UserPromptSubmit", prompt="Note this down, please.")
    learned(brief, "l12", "Renewal briefs say how many days are left.", session="s-else")
    learned(brief, "l13", "Outreach starts 60 days before the term ends.", session="s-else")
    learned(brief, "l14", "Forecasts use the closing rate.", session="s-else")
    brief.session.run("MATCH (l:Learning {display_id: 'l13'}) "
                      "MERGE (t:TaskPattern {id: 't', name: 'writing renewal briefs'}) "
                      "MERGE (l)-[:FOR_TASK]->(t)").consume()
    assert ready(brief) == ["l12", "l13"]


# --- the job ---------------------------------------------------------------------------------------


@pytest.fixture
def drafter(monkeypatch):
    def install(*responses) -> ScriptedModel:
        scripted = ScriptedModel(*responses)
        monkeypatch.setattr(distill, "_complete", scripted)
        return scripted

    return install


STAYS = {"sentence_decides": "a", "learning_decides": "b", "same_thing": False, "sentence": "stands"}
WRONG = {**STAYS, "same_thing": True, "sentence": "wrong"}
SWAP = {"op": "replace", "line": 2, "sources": ["l17"], "why": "w",
        "was": "List the customers whose terms end by the close of next month.",
        "text": "List the customers whose terms end within 90 days."}
STARTS = settled("l17", "Outreach starts 90 days before the term ends.")


def test_a_sentence_that_a_learning_does_not_contradict_stays(drafter):
    """Seen in a trial: a rule about when outreach starts shortened the list."""
    add = {**ADD, "text": "Start 90 days before the term ends.", "sources": ["l17"]}
    model = drafter(answer(SWAP), STAYS, answer(add))
    checked, rejected = distill.propose(planned(STARTS))
    assert [r["code"] for r in rejected] == ["still_stands"]
    assert "close of next month" in checked.edited.text and "Start 90 days" in checked.edited.text
    assert "List the customers whose terms end by the close" in model.calls[1][1]["content"]
    # When the second answer does it again, only that change is left out.
    drafter(answer(SWAP, ADD), STAYS, answer(SWAP, ADD), STAYS)
    checked, _ = distill.propose(planned(STARTS, L12))
    assert "close of next month" in checked.edited.text and "company that pays" in checked.edited.text
    assert checked.waiting == ["l17"]
    drafter(answer(SWAP), STAYS, answer(SWAP), STAYS)
    assert distill.propose(planned(STARTS))[0] is None


def test_a_sentence_that_a_learning_contradicts_is_replaced(drafter):
    drafter(answer(SWAP), WRONG)
    checked, rejected = distill.propose(planned(settled("l17", "The list covers 90 days.")))
    assert "within 90 days" in checked.edited.text and rejected == []


def job(graph, **more) -> distill.Outcome:
    [outcome] = distill.run_tasks(graph.session, PROJECT, **more)
    return outcome


def close(graph, status: str) -> None:
    graph.session.run("MATCH (d:TaskDraft {status: 'open'}) SET d.status = $s", s=status).consume()


@graph_test
def test_a_settled_learning_becomes_a_draft_and_nothing_is_published(brief, drafter):
    learned(brief, "l12", session="s-run")
    learned(brief, "l20", FACT, session="s-run")
    model = drafter(answer(ADD, left_out=["l20"]))
    outcome = job(brief)
    assert (outcome.kind, outcome.draft, len(model.calls)) == ("drafted", "draft-1", 1)
    assert brief.rows(
        "MATCH (p:Task)-[:HAS_DRAFT]->(d:TaskDraft)-[:DISTILLED_FROM]->(l:Learning) "
        "RETURN p.version AS version, d.status AS status, d.base_version AS base, "
        "d.left_out_refs AS left, l.display_id AS source, p.instructions AS text"
    ) == [{"version": 1, "status": "open", "base": 1, "left": ["l20"], "source": "l12",
           "text": TEXT}]
    assert brief.rows("MATCH (r:ExtractionRun {job: 'distill'}) "
                      "RETURN r.status AS s, r.outcome AS o, r.draft AS d, r.offered AS f") == [
        {"s": "completed", "o": "drafted", "d": "draft-1", "f": ["l12", "l20"]}]
    again = job(brief)
    assert (again.kind, again.detail) == ("skipped", "draft-1 is open")


@graph_test
def test_nothing_settled_calls_no_model(brief, drafter):
    learned(brief, "l12", session="s-run", status="candidate")
    drafter()
    assert job(brief).detail == "nothing new has settled"
    assert brief.value("MATCH (r:ExtractionRun {job: 'distill'}) RETURN count(r)") == 0


@graph_test
def test_a_rejected_answer_goes_back_once_with_the_reason(brief, drafter):
    learned(brief, "l12", session="s-run")
    model = drafter(answer({**STEP, "after": 40}), answer(ADD))
    outcome = job(brief)
    assert outcome.kind == "drafted" and [r["code"] for r in outcome.rejections] == ["no_such_line"]
    assert "there is no line 40" in model.calls[1][1]["content"]


@graph_test
@pytest.mark.parametrize("responses,said", [
    ((answer({**STEP, "after": 40}), "no JSON here"), "answer rejected: no_such_line, then unreadable"),
    ((RuntimeError("timed out"),), "model call failed: timed out"),
])
def test_a_run_that_fails_stores_no_draft_and_the_next_one_tries_again(
        brief, drafter, responses, said):
    learned(brief, "l12", session="s-run")
    drafter(*responses)
    outcome = job(brief)
    assert (outcome.kind, outcome.detail) == ("failed", said)
    assert brief.value("MATCH (d:TaskDraft) RETURN count(d)") == 0
    assert brief.value("MATCH (r:ExtractionRun {job: 'distill'}) RETURN r.status") == "failed"
    drafter(answer(ADD))
    assert job(brief).kind == "drafted"


@graph_test
def test_learnings_whose_answers_keep_failing_wait_for_a_person(brief, drafter):
    learned(brief, "l12", session="s-run")
    for _ in range(distill.MAX_REJECTED_RUNS):
        drafter(RuntimeError("down"))  # an outage does not count
        assert job(brief).kind == "failed"
    for _ in range(distill.MAX_REJECTED_RUNS):
        drafter("no", "no")
        assert job(brief).kind == "failed"
    drafter()
    assert "run distill.py by hand" in job(brief).detail
    drafter(answer(ADD))
    assert job(brief, by_hand=True).kind == "drafted"


@graph_test
def test_learnings_that_were_all_left_out_are_not_offered_again(brief, drafter):
    learned(brief, "l20", FACT, session="s-run")
    drafter(answer(left_out=["l20"]))
    assert job(brief).kind == "empty"
    assert tasks.open_draft(episodes.reader(brief.session), KEY) is None
    drafter()
    assert job(brief).kind == "skipped"


@graph_test
def test_a_learning_that_finds_no_room_waits_for_the_next_version(brief, drafter):
    held = "".join(f"- In the plan, name thing {n}. [l1]\n" for n in range(text_of.MAX_RULES))
    tasks.publish(brief.session, PROJECT, {**BRIEF, "instructions": TEXT + SECTION + held})
    learned(brief, "l12", session="s-run")
    drafter(answer(ADD))
    outcome = job(brief)
    assert outcome.kind == "empty" and outcome.checked.waiting == ["l12"]
    drafter()
    assert job(brief).kind == "skipped"  # no call for the same answer
    assert "With 8 rules the team's list is full" in tasks.show(
        episodes.reader(brief.session), brief.session.execute_write, user=MARIA, project=PROJECT,
        name="renewal-brief")
    tasks.publish(brief.session, PROJECT, BRIEF)
    drafter(answer(ADD))
    assert job(brief).kind == "drafted"


@graph_test
@pytest.mark.parametrize("status,due", [("rejected", False), ("outdated", True)])
def test_what_a_closed_draft_settled(brief, drafter, status, due):
    learned(brief, "l12", session="s-run")
    drafter(answer(ADD))
    job(brief)
    close(brief, status)
    drafter(*([answer(ADD)] if due else []))
    assert (job(brief).kind == "drafted") is due


@graph_test
def test_a_published_draft_is_not_drafted_again(brief, drafter):
    learned(brief, "l12", session="s-run")
    drafter(answer(ADD))
    job(brief)
    row = tasks.draft(episodes.reader(brief.session), "draft-1")
    brief.session.execute_write(tasks._settle, row, "publish", MARIA, "e", None, "form")
    drafter()
    assert job(brief).detail == "nothing new has settled"


@graph_test
def test_a_new_learning_replaces_the_open_draft_and_carries_it_over(brief, drafter):
    learned(brief, "l12", session="s-run")
    learned(brief, "l20", FACT, session="s-run")
    drafter(answer(ADD, left_out=["l20"]))
    job(brief)
    learned(brief, "l15", "A brief names the account executive.", session="s-run")
    model = drafter(answer(ADD, {**ADD, "text": "Name the account executive.",
                                 "sources": ["l15"]}))
    assert job(brief).draft == "draft-2"
    assert "l20" not in model.calls[0][1]["content"].split("Learnings:")[1]
    old, new = (tasks.draft(episodes.reader(brief.session), n) for n in ("draft-1", "draft-2"))
    assert (old["status"], old["replaced_by"], new["status"]) == ("superseded", "draft-2", "open")
    assert [c["sources"] for c in new["changes"]] == [["l12"], ["l15"]]
    assert [item["id"] for item in new["left_out"]] == ["l20"]


@graph_test
def test_learnings_that_wait_are_drafted_once_the_open_draft_is_decided(brief, drafter):
    for n in range(20, 26):
        learned(brief, f"l{n}", f"A brief names thing {n}.", session="s-run")
    change = [{**ADD, "text": f"Name thing {n}.", "sources": [f"l{n}"]}
              for n in range(20, 26)]
    drafter(answer(*change))
    job(brief)
    row = tasks.draft(episodes.reader(brief.session), "draft-1")
    assert len(row["changes"]) == 4 and row["waiting_refs"] == ["l24", "l25"]
    assert "Waiting for the next draft: #l24, #l25." in tasks.render_draft(
        episodes.reader(brief.session), row)
    drafter()
    assert job(brief).detail == "draft-1 is open"
    brief.session.execute_write(tasks._settle, row, "publish", MARIA, "e", None, "form")
    drafter(answer(*change[4:]))
    assert job(brief).offered == ["l24", "l25"]


@graph_test
@pytest.mark.parametrize("how", ["reject", "drop"])
def test_a_turned_down_edit_is_told_to_the_model_with_the_persons_note(brief, drafter, how):
    learned(brief, "l12", session="s-run")
    learned(brief, "l14", "The brief shows rates as a table.", session="s-run")
    table = {**ADD, "text": "Show rates as a table.", "sources": ["l14"]}
    drafter(answer(ADD, table))
    job(brief)
    row = tasks.draft(episodes.reader(brief.session), "draft-1")
    if how == "reject":
        brief.session.execute_write(tasks._settle, row, "reject", MARIA, "e", "No tables.", "prompt")
    else:
        props = tasks.reword(row, 2, None, MARIA, "No tables.")
        brief.session.execute_write(tasks.store_draft, KEY, 1, props, ["id-l12"], "draft-1")
        close(brief, "outdated")
    learned(brief, "l15", "Rates stand at the top of the brief.", session="s-run")
    top = {**ADD, "text": "Put the rates at the top.", "sources": ["l15"]}
    if how == "reject":
        model = drafter(answer(table, left_out=["l15"]), answer(top))
    else:
        model = drafter(answer(ADD, top))
    outcome = job(brief)
    assert outcome.kind == "drafted"
    assert "Show rates as a table. [l14] · The person said: No tables." in model.calls[0][1]["content"]
    assert [r["code"] for r in outcome.rejections] == (["turned_down"] if how == "reject" else [])


@graph_test
def test_a_persons_wording_is_not_replaced(brief, drafter):
    learned(brief, "l12", session="s-run")
    drafter(answer(ADD))
    job(brief)
    brief.session.run("MATCH (d:TaskDraft) SET d.worded_by = $u", u=MARIA).consume()
    learned(brief, "l15", "A brief names the account executive.", session="s-run")
    drafter()
    assert job(brief).detail == "draft-1 is open"


@graph_test
def test_an_open_draft_whose_learning_was_retracted_is_withdrawn(brief, drafter):
    learned(brief, "l12", session="s-run")
    drafter(answer(ADD))
    job(brief)
    brief.session.run("MATCH (l:Learning {display_id: 'l12'}) SET l.status = 'retracted'").consume()
    drafter()
    assert job(brief).kind == "empty"
    assert tasks.open_draft(episodes.reader(brief.session), KEY) is None
    drafter()
    assert job(brief).kind == "skipped"


@graph_test
def test_a_replaced_source_waits_for_its_new_version_to_settle(brief, drafter):
    learned(brief, "l15", "The brief lists terms that end within 90 days.", session="s-run",
            status="candidate")
    brief.session.run("MATCH (a:Learning {display_id: 'l1'}), (b:Learning {display_id: 'l15'}) "
                      "SET a.status = 'superseded' CREATE (b)-[:SUPERSEDES]->(a)").consume()
    drafter()
    assert job(brief).kind == "skipped"
    brief.session.run("MATCH (b:Learning {display_id: 'l15'}) SET b.status = 'trusted'").consume()
    drafter(answer({"op": "replace", "line": 2, "sources": ["l15"], "why": "It was corrected.",
                    "text": "Due soon. List the customers whose terms end within 90 days."}))
    assert job(brief).kind == "drafted"
    row = tasks.draft(episodes.reader(brief.session), "draft-1")
    assert row["changes"][0]["now"].endswith("within 90 days. [l15]")


@graph_test
@pytest.mark.parametrize("status", ["retracted", "stale", "archived"])
def test_a_source_that_failed_is_due_once(brief, drafter, status):
    brief.session.run("MATCH (l:Learning {display_id: 'l1'}) SET l.status = $s", s=status).consume()
    drafter(answer(left_out=["l1"]))
    assert job(brief).kind == "empty"
    drafter()
    assert job(brief).kind == "skipped"


@graph_test
def test_a_version_published_during_the_call_wins(brief, monkeypatch):
    learned(brief, "l12", session="s-run")

    def complete(messages, max_tokens):
        tasks.publish(brief.session, PROJECT, {**BRIEF, "instructions": TEXT + "4. Send it.\n"})
        return json.dumps(answer(ADD))

    monkeypatch.setattr(distill, "_complete", complete)
    outcome = job(brief)
    assert outcome.kind == "skipped" and "another version" in outcome.detail
    assert brief.value("MATCH (d:TaskDraft) RETURN count(d)") == 0


@graph_test
def test_a_task_that_another_job_holds_is_skipped_and_the_lease_is_freed(brief, drafter):
    learned(brief, "l12", session="s-run")
    brief.session.run("MATCH (p:Task) SET p.distill_lease_owner = 'x', "
                      "p.distill_lease_until = datetime() + duration({minutes: 5})").consume()
    drafter()
    assert job(brief).detail == "another job is drafting it"
    brief.session.run("MATCH (p:Task) SET p.distill_lease_until = "
                      "datetime() - duration({minutes: 1})").consume()
    drafter(answer(ADD))
    assert job(brief).kind == "drafted"
    assert brief.value("MATCH (p:Task) RETURN p.distill_lease_owner") is None


@graph_test
def test_a_dry_run_stores_nothing(brief, drafter):
    learned(brief, "l12", session="s-run")
    before = brief.value("MATCH (n) RETURN count(n)")
    drafter(answer(ADD))
    outcome = job(brief, dry_run=True)
    assert outcome.draft is None and outcome.checked.edited.changes
    assert brief.value("MATCH (n) RETURN count(n)") == before


@graph_test
def test_a_task_without_a_node_is_named_and_none_is_made(brief, drafter):
    drafter()
    [outcome] = distill.run_tasks(brief.session, PROJECT, "forecast")
    assert "seed-task publishes its first version" in outcome.detail
    assert distill.run_tasks(brief.session, "empty-project") == []
    assert brief.value("MATCH (p:Task) RETURN count(p)") == 1


@graph_test
def test_windows_line_endings_survive_a_draft(brief, drafter):
    tasks.publish(brief.session, PROJECT, {**BRIEF, "instructions": TEXT.replace("\n", "\r\n")})
    learned(brief, "l12", session="s-run")
    drafter(answer(ADD))
    job(brief)
    text = tasks.draft(episodes.reader(brief.session), "draft-1")["instructions"]
    assert text.count("\n") == text.count("\r\n") == TEXT.count("\n") + 4


@graph_test
def test_the_pass_counts_outcomes_and_one_failure_leaves_the_others(brief, monkeypatch):
    tasks.publish(brief.session, PROJECT, {"name": "forecast", "title": "forecast",
                                           "instructions": "1. Sum."})
    learned(brief, "l12", session="s-run")
    real = distill.draft_task

    def flaky(db, project, task, *more):
        if task["name"] == "forecast":
            raise RuntimeError("broken")
        return real(db, project, task, *more)

    monkeypatch.setattr(distill, "draft_task", flaky)
    monkeypatch.setattr(distill, "_complete", ScriptedModel(answer(ADD)))
    assert distill.run_after_pass(brief.driver, PROJECT) == {
        "drafted": 1, "empty": 0, "failed": 1, "skipped": 0}

    class Down:
        def session(self, **_):
            raise RuntimeError("down")

    assert distill.run_after_pass(Down(), PROJECT)["failed"] == 1
