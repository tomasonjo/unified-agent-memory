"""``run_task``: a task's instructions on request, in the chat or in a subagent."""

from __future__ import annotations

import pytest

import episodes
import learnings
import notices
import runs
import tasks
from conftest import MARIA, PROJECT
from test_questions import BRIEF, SIGNER, Run, answer, call, person


def instructions(graph, session_id: str | None, name: str = "renewal-brief", use=None) -> str:
    return runs.instructions(
        episodes.reader(graph.session), graph.session.execute_write, user=MARIA, project=PROJECT,
        name=name, tool_use_id=use or (call(session_id, "run_task") if session_id else None))


def test_its_calls_stay_out_of_the_learning_window():
    assert learnings.own_tool("mcp__plugin_unified-agent-memory_memory__run_task")


# --- in the chat -------------------------------------------------------------------------


@pytest.mark.graph
def test_a_request_in_other_words_gets_the_current_instructions(graph):
    tasks.publish(graph.session, PROJECT, BRIEF)
    tasks.publish(graph.session, PROJECT, {**BRIEF, "instructions": "1. Start with payers."})
    here = person(graph, "Which renewals should Ethan worry about?")
    block = instructions(graph, here)
    assert block.startswith(f"Task instructions, from {PROJECT}: renewal-brief, version 2.")
    assert "1. Start with payers." in block
    assert "Nobody attends" not in block and "report_run" not in block
    assert graph.rows(
        "MATCH (:Task)-[x:INJECTED_AT]->(e:SessionEvent {session_id: $s}) "
        "RETURN e.event_name AS event, e.task_name AS name, x.channel AS channel, "
        "x.version AS version", s=here,
    ) == [{"event": "PreToolUse", "name": "renewal-brief", "channel": "tool", "version": 2}]
    assert graph.value("MATCH (:Session)-[r:RUN_OF]->() RETURN count(r)") == 0


@pytest.mark.graph
def test_the_answers_of_earlier_runs_come_with_it(graph):
    Run(graph).report(SIGNER)
    answer(graph, person(graph, "Yes, procurement signs for them."), "q1", "Yes, procurement signs")
    here = person(graph, "Which renewals should Ethan worry about?")
    assert "procurement signs" in instructions(graph, here)
    assert graph.value("MATCH (:Question)-[x:INJECTED_AT]->(e {session_id: $s, "
                       "event_name: 'PreToolUse'}) RETURN x.channel", s=here) == "task"


@pytest.mark.graph
def test_an_open_question_is_not_shown_as_an_answer(graph):
    Run(graph).report(SIGNER)
    assert SIGNER not in instructions(graph, person(graph, "Which renewals matter?"))


@pytest.mark.graph
def test_an_unknown_task_names_the_ones_there_are(graph):
    here = person(graph, "Run the forecast.")
    assert "It has no tasks yet" in instructions(graph, here, "forecast")
    tasks.publish(graph.session, PROJECT, BRIEF)
    for name in ("forecast", "weekly renewal brief", "Renewal-Brief"):
        assert "It has: renewal-brief." in instructions(graph, here, name)


@pytest.mark.graph
def test_a_call_that_was_not_captured_still_gets_the_text(graph):
    tasks.publish(graph.session, PROJECT, BRIEF)
    assert "1. List renewals." in instructions(graph, None)
    assert "1. List renewals." in instructions(graph, None, use="toolu_unknown")
    assert graph.value("MATCH ()-[x:INJECTED_AT]->() RETURN count(x)") == 0


# --- in a subagent -----------------------------------------------------------------------


@pytest.mark.graph
def test_a_subagent_gets_the_same_text_and_who_it_answers_to(graph):
    tasks.publish(graph.session, PROJECT, BRIEF)
    here = person(graph, "Do Ethan's renewal brief in the background.")
    alone = instructions(graph, here)
    use = call(here, "run_task", agent_id="a1")
    assert instructions(graph, here, use=use) == f"{alone}\n\n{runs.FOR_A_SUBAGENT}"
    assert graph.rows(
        "MATCH (:Task)-[x:INJECTED_AT]->(e:SessionEvent {tool_use_id: $use}) "
        "RETURN e.agent_id AS agent, x.channel AS channel, x.version AS version", use=use,
    ) == [{"agent": "a1", "channel": "tool", "version": 1}]
    assert graph.value("MATCH (:Session)-[r:RUN_OF]->() RETURN count(r)") == 0
    assert "not a subagent" in notices.report(
        episodes.reader(graph.session), graph.session.execute_write, user=MARIA, outcome="ok",
        summary="The brief is ready.", tool_use_id=call(here, "report_run", agent_id="a1"))
