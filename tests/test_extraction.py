"""Consolidation against the scratch database, with a scripted model."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
import uuid

import pytest

import common
import episodes
import extract_memory as em
from conftest import (
    MARIA,
    PROJECT,
    ROOT,
    TEST_DATABASE,
    capture,
    flushes,
    observation,
    summary,
    turn,
)

pytestmark = pytest.mark.graph

FINDING = "Renewal drop traced to March pipeline change"
FIX = "Dashboard query corrected for reactivated contracts"
FINAL_RESPONSE = (
    "The drop comes from the March 3 pipeline change that reclassified "
    "reactivated contracts; analytics confirmed it. I corrected the dashboard "
    "query. Historical reports that cross March 3 still need checking."
)
FIRST_PASS = {
    "observations": [observation("discovery", FINDING), observation("bugfix", FIX)],
    "summary": summary(
        "Renewal drop explained; dashboard query corrected",
        "Corrected the current dashboard query. Historical reports that "
        "cross March 3 are not yet checked.",
    ),
}


def maria_first_turn(session_id: str = "s-maria") -> None:
    capture(session_id, "SessionStart", source="startup")
    turn(
        session_id,
        "Investigate the apparent drop in customer renewals.",
        [("Bash", {"command": "psql -f renewals.sql"}),
         ("Edit", {"file_path": "dashboards/renewals.sql"})],
        FINAL_RESPONSE,
    )


def test_a_turn_becomes_observations_and_a_summary(graph, model):
    maria_first_turn()
    scripted = model(FIRST_PASS)
    em.consolidate(["s-maria"])

    assert len(scripted.calls) == 1
    system, user = (m["content"] for m in scripted.calls[0])
    assert "Write one observation for each distinct piece of work" in system
    assert "Project: renewal-analysis\nSession owner: maria@company.com" in user
    assert "Messages in the completed work window:" in user
    assert "Investigate the apparent drop in customer renewals." in user
    assert FINAL_RESPONSE in user and "psql -f renewals.sql" not in user  # tool calls stay unread
    assert user.endswith("Previous session summary:\nnone yet")

    rows = graph.rows(
        "MATCH (:Project {id: $p})-[:HAS_OBSERVATION]->(o:Observation)"
        "-[:FROM_SESSION]->(:Session {session_id: 's-maria'}) "
        "RETURN o.type AS type, o.id AS id, o.display_id AS display_id, "
        "o.project_id AS project, o.source_end > o.source_start AS spans, "
        "o.created_at >= o.source_end AS written_after ORDER BY o.display_id",
        p=PROJECT,
    )
    assert [r["type"] for r in rows] == ["discovery", "bugfix"]
    assert [r["display_id"] for r in rows] == ["o1", "o2"]
    assert all(r["id"].startswith("obs:renewal-analysis:s-maria:") for r in rows)
    assert all(r["project"] == PROJECT and r["spans"] and r["written_after"] for r in rows)
    assert graph.value(
        "MATCH (:Observation {display_id: 'o1'})-[:NEXT]->(n) RETURN n.display_id"
    ) == "o2"
    assert graph.value(
        "MATCH (:Project {id: $p})-[:LATEST_OBSERVATION]->(o) RETURN o.display_id",
        p=PROJECT,
    ) == "o2"

    head = graph.rows(
        "MATCH (s:Session {session_id: 's-maria'})-[:HAS_SUMMARY]->(sum) "
        "RETURN s.display_id AS display_id, sum.version AS version, "
        "sum.id AS id, sum.progress AS progress, sum.project_id AS project"
    )[0]
    assert head == {
        "display_id": "s1", "version": 1, "id": "sum:s-maria",
        "progress": "Corrected the current dashboard query. Historical reports that cross March 3 are not yet checked.",
        "project": PROJECT,
    }

    run = graph.rows(
        "MATCH (r:ExtractionRun {status: 'completed'}) RETURN r.id AS id, "
        "r.llm_model AS model, r.event_count AS events, "
        "r.input_summary_json AS input, r.output_summary_version AS version, "
        "COUNT { (r)-[:PROCESSED_EVENT]->() } AS processed, "
        "COUNT { (r)-[:PRODUCED]->() } AS produced"
    )
    assert len(run) == 1
    # SessionStart, the prompt, two Pre/Post pairs, and the Stop: the run
    # marks the whole window processed, though the model read two messages.
    # The side agent's SubagentStop comes after the Stop, so it waits for the
    # next window.
    assert run[0]["events"] == run[0]["processed"] == 7
    assert run[0]["produced"] == 2 and run[0]["version"] == 1
    assert run[0]["input"] is None  # no summary before: no snapshot
    assert run[0]["model"].startswith("claude-cli/")


def test_a_completed_window_is_never_processed_again(graph, model):
    maria_first_turn()
    model(FIRST_PASS)
    em.consolidate(["s-maria"])
    before = graph.value("MATCH (n) RETURN count(n)")
    untouched = model()  # any call would fail the test
    em.consolidate(["s-maria"])
    assert untouched.calls == []
    assert graph.value("MATCH (n) RETURN count(n)") == before


def test_the_next_turn_adds_an_observation_and_a_summary_version(graph, model):
    maria_first_turn()
    model(FIRST_PASS)
    em.consolidate(["s-maria"])

    turn("s-maria", "Check the historical reports.",
         [("Bash", {"command": "python check_reports.py --since 2026-03-03"})],
         "All historical reports that cross March 3 were checked; two needed a rerun.")
    scripted = model({
        "observations": [observation("change", "Historical renewal reports rerun")],
        "summary": summary("Renewal drop explained; history checked",
                           "Corrected the query and reran two reports."),
    })
    em.consolidate(["s-maria"])

    user = scripted.calls[0][1]["content"]
    window = user.split("Messages in the completed work window:\n", 1)[1]
    window = window.split("\n\nPrevious session summary:", 1)[0]
    assert "Investigate the apparent drop" not in window  # earlier turns: the summary
    assert "Historical reports that cross March 3 are not yet checked." in user
    assert "yes, commit it" not in user  # the side agent's guess is not work

    assert graph.value(
        "MATCH (:Session {session_id: 's-maria'})-[:HAS_SUMMARY]->(s) RETURN s.version"
    ) == 2
    assert graph.value(
        "MATCH (o:Observation)-[:FROM_SESSION]->(:Session {session_id: 's-maria'}) "
        "WITH o ORDER BY toInteger(substring(o.display_id, 1)) "
        "RETURN collect(o.title) AS titles"
    ) == [FINDING, FIX, "Historical renewal reports rerun"]
    assert graph.value(
        "MATCH (:Observation {display_id: 'o2'})-[:NEXT]->(n) RETURN n.display_id"
    ) == "o3"
    second = graph.rows(
        "MATCH (r:ExtractionRun {status: 'completed'}) WHERE r.input_summary_version = 1 "
        "RETURN r.output_summary_version AS out, r.input_summary_json AS input, "
        "r.output_summary_json AS output"
    )[0]
    assert second["out"] == 2
    assert json.loads(second["input"])["progress"].endswith("are not yet checked.")
    assert json.loads(second["output"])["progress"] == "Corrected the query and reran two reports."


def test_what_the_assistant_said_during_a_turn_reaches_the_model(graph, model):
    capture("s-maria", "SessionStart", source="startup")
    prompt_id = uuid.uuid4().hex
    capture("s-maria", "UserPromptSubmit", prompt_id=prompt_id,
            prompt="Investigate the apparent drop in customer renewals.")
    for flush in flushes(prompt_id, "Checking the renewal query first.\n"):
        capture("s-maria", "MessageDisplay", **flush)
    capture("s-maria", "PreToolUse", tool_name="Bash", tool_use_id="toolu_1",
            tool_input={"command": "psql -f renewals.sql"}, prompt_id=prompt_id)
    capture("s-maria", "PostToolUse", tool_name="Bash", tool_use_id="toolu_1",
            tool_input={"command": "psql -f renewals.sql"}, tool_response="ok",
            prompt_id=prompt_id)
    said = ("The March 3 change reclassified reactivated contracts.\n"
            "Correcting the dashboard query.\n")
    for flush in flushes(prompt_id, said):
        capture("s-maria", "MessageDisplay", **flush)
    final = ("I corrected the dashboard query.\n"
               "Analytics confirmed the fix on the March numbers.")
    first_line, last_line = flushes(prompt_id, final)
    capture("s-maria", "MessageDisplay", **first_line)
    capture("s-maria", "Stop", last_assistant_message=final, stop_hook_active=False,
            prompt_id=prompt_id)
    capture("s-maria", "MessageDisplay", **last_line)  # lands after its Stop

    scripted = model(FIRST_PASS)
    em.consolidate(["s-maria"])
    user = scripted.calls[0][1]["content"]
    assert "Agent intermediate response:\nChecking the renewal query first." in user
    assert "Agent intermediate response:\n" + said.strip() in user
    assert "Agent final response:\n" + final in user
    assert user.count("I corrected the dashboard query.") == 1  # its displayed copy is dropped
    assert "psql -f renewals.sql" not in user

    # The final response's last line is in the next window, and stays unread.
    turn("s-maria", "Check the historical reports.", [], "Two reports needed a rerun.")
    scripted = model({
        "observations": [observation("change", "Historical renewal reports rerun")],
        "summary": summary("Renewal drop explained; history checked",
                           "Corrected the query and reran two reports."),
    })
    em.consolidate(["s-maria"])
    user = scripted.calls[0][1]["content"]
    assert "Two reports needed a rerun." in user
    assert "Analytics confirmed the fix" not in user
    assert graph.value(
        "MATCH (:ExtractionRun {status: 'completed'})-[:PROCESSED_EVENT]->"
        "(e:SessionEvent {event_name: 'MessageDisplay', message_id: $m}) "
        "RETURN count(e)", m=last_line["message_id"]
    ) == 2  # both lines processed, one per window


def test_a_background_subagents_report_reaches_the_model_as_its_own(graph, model):
    capture("s-maria", "SessionStart", source="startup")
    asked = uuid.uuid4().hex
    capture("s-maria", "UserPromptSubmit", prompt_id=asked,
            prompt="Investigate the apparent drop in customer renewals.")
    capture("s-maria", "SubagentStart", agent_id="a-explore", agent_type="Explore",
            prompt_id=asked)
    capture("s-maria", "Stop", last_assistant_message="An Explore agent is tracing it.",
            stop_hook_active=False, prompt_id=asked, background_tasks=[
                {"id": "a-explore", "type": "subagent", "status": "running",
                 "agent_type": "Explore", "description": "Trace the renewal drop"}])
    # The subagent works on after the turn ended, then reports back.
    capture("s-maria", "PreToolUse", tool_name="Bash", tool_use_id="toolu_1",
            tool_input={"command": "psql -f renewals.sql"}, agent_id="a-explore",
            agent_type="Explore", prompt_id=asked)
    capture("s-maria", "SubagentStop", agent_id="a-explore", agent_type="Explore",
            last_assistant_message="Traced it to March 3.", prompt_id=asked,
            agent_transcript_path="/p/s-maria/subagents/agent-a-explore.jsonl")
    report = ('<agent-message from="a-explore">\n[Subagent hand-back] '
              "Renewal drop traced to the March 3 pipeline change.")
    delivered = uuid.uuid4().hex
    capture("s-maria", "UserPromptSubmit", prompt=report, prompt_id=delivered)
    capture("s-maria", "Stop", last_assistant_message=FINAL_RESPONSE,
            stop_hook_active=False, prompt_id=delivered, background_tasks=[])

    paused = {"observations": [], "summary": summary(
        "Renewal drop under investigation", "An Explore agent is tracing the drop.")}
    scripted = model(paused, FIRST_PASS)
    em.consolidate(["s-maria"])

    first, second = (call[1]["content"] for call in scripted.calls)
    assert "Agent final response:\nAn Explore agent is tracing it.\n" in first
    assert ("Background work at turn end:\nStill running:\n"
            "- subagent (running): Explore · Trace the renewal drop") in first
    assert first.index("tracing it.") < first.index("Background work at turn end")
    assert "Subagent report:\n" + report in second
    assert "User prompt:\n<agent-message" not in second
    assert "Background work at turn end" not in second  # nothing left in flight
    assert "psql -f renewals.sql" not in first + second
    assert graph.value(
        "MATCH (e:SessionEvent {event_name: 'UserPromptSubmit', prompt_id: $p}) "
        "RETURN e.prompt_origin", p=delivered) == "agent-message"


def test_a_background_session_keeps_its_job_and_each_restart(graph, monkeypatch):
    monkeypatch.setenv("CLAUDE_JOB_DIR", "/Users/maria/.claude/jobs/bb776ea2")
    monkeypatch.setenv("CLAUDE_PID", "100")
    capture("s-bg", "SessionStart", source="startup")
    capture("s-bg", "SessionEnd", reason="other")
    for pid in ("200", "300"):  # two wake-ups by the supervisor
        monkeypatch.setenv("CLAUDE_PID", pid)
        capture("s-bg", "SessionStart", source="resume")
        capture("s-bg", "SessionStart", source="resume")  # a parallel hook
    assert graph.value("MATCH (s:Session {session_id: 's-bg'}) RETURN s.job_id") == "bb776ea2"
    assert graph.rows(
        "MATCH (:Session {session_id: 's-bg'})-[:FIRST_EVENT]->(f) "
        "MATCH p = (f)-[:NEXT*0..]->(e) WITH e ORDER BY length(p) "
        "RETURN e.source AS source, e.harness_pid AS pid"
    ) == [{"source": "startup", "pid": "100"}, {"source": None, "pid": "100"},
          {"source": "resume", "pid": "200"}, {"source": "resume", "pid": "300"}]

    # A session never backgrounded has no job.
    monkeypatch.delenv("CLAUDE_JOB_DIR")
    capture("s-maria", "SessionStart", source="startup")
    assert graph.value("MATCH (s:Session {session_id: 's-maria'}) RETURN s.job_id") is None


def test_a_scheduled_session_is_marked_with_its_task(graph, monkeypatch):
    monkeypatch.delenv("CLAUDE_CODE_HOST_SCHEDULED_RUN", raising=False)
    stored = ('<scheduled-task name="renewal-brief" file="/x/SKILL.md">\n'
              "Run the renewal-brief skill.\n</scheduled-task>")
    # The tag alone marks the session, from the prompt on.
    capture("s-sched", "SessionStart", source="startup")
    assert graph.value("MATCH (s:Session {session_id: 's-sched'}) RETURN s.scheduled") is None
    capture("s-sched", "UserPromptSubmit", prompt=stored)
    capture("s-sched", "Stop", last_assistant_message="Brief written.")
    assert graph.rows(
        "MATCH (s:Session {session_id: 's-sched'}) "
        "RETURN s.scheduled AS scheduled, s.scheduled_task AS task"
    ) == [{"scheduled": True, "task": "renewal-brief"}]

    # The variable marks it from the first event, before any prompt.
    monkeypatch.setenv("CLAUDE_CODE_HOST_SCHEDULED_RUN", "1")
    capture("s-sched-env", "SessionStart", source="startup")
    assert graph.rows(
        "MATCH (s:Session {session_id: 's-sched-env'}) "
        "RETURN s.scheduled AS scheduled, s.scheduled_task AS task"
    ) == [{"scheduled": True, "task": None}]

    # A prompt a person types marks nothing.
    monkeypatch.delenv("CLAUDE_CODE_HOST_SCHEDULED_RUN")
    capture("s-typed", "UserPromptSubmit", prompt="Run the renewal-brief skill.")
    assert graph.value("MATCH (s:Session {session_id: 's-typed'}) RETURN s.scheduled") is None


def test_a_failed_call_leaves_the_window_eligible(graph, model):
    maria_first_turn()
    model(RuntimeError("provider down"))
    em.consolidate(["s-maria"])
    failed = graph.rows(
        "MATCH (r:ExtractionRun) RETURN r.status AS status, r.error AS error, "
        "COUNT { (r)--() } AS edges"
    )
    assert failed == [{"status": "failed",
                       "error": "model call failed: provider down", "edges": 0}]
    assert graph.value("MATCH (o:Observation) RETURN count(o)") == 0

    model(FIRST_PASS)
    em.consolidate(["s-maria"])
    assert graph.value("MATCH (o:Observation) RETURN count(o)") == 2


def test_invalid_output_is_retried_with_the_reason(graph, model):
    maria_first_turn()
    too_long = json.loads(json.dumps(FIRST_PASS))
    too_long["observations"][0]["title"] = "Possible pipeline cause, " + "x" * 120
    scripted = model(too_long, FIRST_PASS)
    em.consolidate(["s-maria"])
    assert len(scripted.calls) == 2
    assert "Your previous response was rejected: observation 1 title is" in (
        scripted.calls[1][1]["content"]
    )
    assert graph.value("MATCH (o:Observation) RETURN count(o)") == 2
    assert graph.value(
        "MATCH (r:ExtractionRun {status: 'failed'}) RETURN count(r)"
    ) == 1


def test_three_invalid_responses_stop_the_worker(graph, model):
    maria_first_turn()
    scripted = model("no json", "no json", "no json")
    em.consolidate(["s-maria"])
    assert len(scripted.calls) == 3
    assert graph.value("MATCH (r:ExtractionRun {status: 'failed'}) RETURN count(r)") == 3
    assert graph.value("MATCH (r:ExtractionRun {status: 'completed'}) RETURN count(r)") == 0


def test_truncated_output_splits_at_the_turn_boundary_and_never_commits_the_parent(graph, model):
    capture("s-maria", "SessionStart", source="startup")
    turn("s-maria", "Profile the renewal job.", [("Bash", {"command": "make profile"})],
         final_response=None)  # interrupted: no Stop fired
    turn("s-maria", "Now fix the slow join.", [("Edit", {"file_path": "job.sql"})],
         "Rewrote the join; the job runs in 4 minutes instead of 40.")
    whole = {"observations": [observation("problem", "Renewal job profiling interrupted"),
                              observation("bugfix", "Slow renewal join rewritten")],
             "summary": summary("Renewal job fixed", "Join rewritten.")}
    scripted = model(
        json.dumps(whole)[:-40],
        {"observations": [observation("problem", "Renewal job profiling interrupted")],
         "summary": summary("Renewal job performance", "Profiling started; the join still needs a fix.")},
        {"observations": [observation("bugfix", "Slow renewal join rewritten")],
         "summary": summary("Renewal job fixed", "Join rewritten.")},
    )
    em.consolidate(["s-maria"])
    assert len(scripted.calls) == 3
    assert "Profile the renewal job." in scripted.calls[1][1]["content"]
    assert "Now fix the slow join." not in scripted.calls[1][1]["content"]

    runs = graph.rows(
        "MATCH (r:ExtractionRun) RETURN r.status AS status, r.window_key AS key, "
        "r.event_count AS events ORDER BY r.created_at"
    )
    assert [r["status"] for r in runs] == ["truncated", "completed", "completed"]
    parent = runs[0]["key"]
    assert parent not in {r["key"] for r in runs[1:]}
    assert runs[0]["events"] == runs[1]["events"] + runs[2]["events"]
    # No event was processed twice.
    assert graph.value(
        "MATCH (e:SessionEvent)<-[:PROCESSED_EVENT]-(r:ExtractionRun) "
        "WITH e, count(r) AS n WHERE n > 1 RETURN count(e)"
    ) == 0


def test_a_lifecycle_only_window_needs_no_model_call(graph, model):
    maria_first_turn()
    model(FIRST_PASS)
    em.consolidate(["s-maria"])
    capture("s-maria", "SessionEnd", reason="prompt_input_exit")
    untouched = model()
    em.consolidate(["s-maria"])
    assert untouched.calls == []
    last = graph.rows(
        "MATCH (r:ExtractionRun {status: 'completed'}) WITH r ORDER BY r.created_at DESC "
        "LIMIT 1 RETURN r.event_count AS events, r.llm_model AS model"
    )[0]
    assert last == {"events": 2, "model": None}  # the side agent's stop and SessionEnd


def test_the_lease_admits_one_worker_at_a_time(graph):
    maria_first_turn()
    first = em.Worker(graph.session, "s-maria")
    second = em.Worker(graph.session, "s-maria")
    assert first.lease.acquire() and not second.lease.acquire()
    first.lease.release()
    assert second.lease.acquire()


def test_two_workers_racing_for_the_lease_get_one_between_them(graph):
    maria_first_turn()
    for _ in range(10):
        graph.session.run(
            "MATCH (s:Session {session_id: 's-maria'}) "
            "REMOVE s.extraction_lease_owner, s.extraction_lease_until"
        ).consume()
        barrier = threading.Barrier(2)
        results: list[bool] = []

        def contend() -> None:
            # A driver each, so the two requests really meet at the database.
            with common.graph_driver(connection_timeout=5.0) as driver:
                with driver.session(database=TEST_DATABASE) as db:
                    worker = em.Worker(db, "s-maria")
                    barrier.wait()
                    results.append(worker.lease.acquire())

        threads = [threading.Thread(target=contend) for _ in range(2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        assert sorted(results) == [False, True]


def test_a_worker_whose_lease_expired_cannot_commit(graph, model):
    maria_first_turn()
    stale = em.Worker(graph.session, "s-maria")
    assert stale.lease.acquire()
    window = stale.pending_window()
    key = em.window_key(window)
    context = stale.context(window)
    rendered = em.render_window(window, 20_000)
    extraction = em.validate(FIRST_PASS, None, set())

    # The model call outlived the lease, and another worker took over.
    graph.session.run(
        "MATCH (s:Session {session_id: 's-maria'}) "
        "SET s.extraction_lease_until = datetime() - duration({minutes: 1})"
    ).consume()
    model(FIRST_PASS)
    em.Worker(graph.session, "s-maria").run()

    with pytest.raises(em.Stale):
        stale.commit(window, key, context, rendered, extraction, "claude-cli/haiku", 1)
    assert graph.value("MATCH (o:Observation) RETURN count(o)") == 2


def test_a_worker_that_read_an_older_summary_cannot_commit(graph, model):
    maria_first_turn()
    worker = em.Worker(graph.session, "s-maria")
    assert worker.lease.acquire()
    window = worker.pending_window()
    context = worker.context(window)
    graph.session.run(
        "MATCH (s:Session {session_id: 's-maria'}) "
        "CREATE (s)-[:HAS_SUMMARY]->(:SessionSummary {id: 'sum:s-maria', version: 1})"
    ).consume()
    with pytest.raises(em.Stale, match="summary changed"):
        worker.commit(window, em.window_key(window), context,
                      em.render_window(window, 20_000),
                      em.validate(FIRST_PASS, None, set()), "m", 1)


def test_the_worker_commits_the_closing_event_it_was_started_for(graph, model):
    # Capture of the Stop has not landed yet: the worker's own append makes
    # the window ready, and capture's later copy collapses into the same node.
    capture("s-maria", "SessionStart", source="startup")
    capture("s-maria", "UserPromptSubmit", prompt="Investigate the renewal drop.",
            prompt_id="p1")
    stop = {"session_id": "s-maria", "hook_event_name": "Stop", "cwd": str(ROOT),
            "prompt_id": "p1", "last_assistant_message": FINAL_RESPONSE,
            "stop_hook_active": False}
    model(FIRST_PASS)
    em.consolidate(em.closed_session(stop))
    assert graph.value("MATCH (o:Observation) RETURN count(o)") == 2
    capture("s-maria", "Stop", prompt_id="p1", last_assistant_message=FINAL_RESPONSE,
            stop_hook_active=False)
    assert graph.value(
        "MATCH (e:SessionEvent {session_id: 's-maria', event_name: 'Stop'}) RETURN count(e)"
    ) == 1


def test_other_work_between_turns_joins_the_timeline_not_the_session(graph, model, monkeypatch):
    maria_first_turn()
    model(FIRST_PASS)
    em.consolidate(["s-maria"])

    monkeypatch.setenv("UAM_USER_ID", "alex@company.com")
    capture("s-alex", "SessionStart", source="startup")
    turn("s-alex", "Rotate the auth tokens.", [("Bash", {"command": "vault rotate"})],
         "Rotated the tokens.")
    model({"observations": [observation("change", "Auth tokens rotated")],
           "summary": summary("Auth tokens rotated", "Rotated.")})
    em.consolidate(["s-alex"])

    monkeypatch.setenv("UAM_USER_ID", MARIA)
    turn("s-maria", "Check the historical reports.", [], "Checked; all fine.")
    scripted = model({"observations": [observation("change", "Historical reports checked")],
                      "summary": summary("History checked", "Checked.")})
    em.consolidate(["s-maria"])

    assert "Rotate" not in scripted.calls[0][1]["content"]
    timeline = graph.value(
        "MATCH (:Project {id: $p})-[:LATEST_OBSERVATION]->(last) "
        "MATCH path = (first:Observation)-[:NEXT*]->(last) "
        "WHERE NOT EXISTS { (:Observation)-[:NEXT]->(first) } "
        "RETURN [o IN nodes(path) | o.title]", p=PROJECT,
    )
    assert timeline == [FINDING, FIX, "Auth tokens rotated", "Historical reports checked"]
    assert graph.value(
        "MATCH (o:Observation)-[:FROM_SESSION]->(:Session {session_id: 's-maria'}) "
        "RETURN count(o)"
    ) == 3
    assert graph.value(
        "MATCH (:User {user_id: 'alex@company.com'})-[:HAS_SESSION]->(s) RETURN s.session_id"
    ) == "s-alex"


def test_an_observations_evidence_is_exactly_its_run_window(graph, model):
    maria_first_turn()
    model(FIRST_PASS)
    em.consolidate(["s-maria"])
    page = episodes.expand(episodes.reader(graph.session), "#o1", events=True)
    lines = page.splitlines()
    assert lines[0] == "Captured events behind #o1: the 7 its extraction run processed."
    assert "SessionStart" in lines[1] and "Stop" in lines[-1]
    assert "yes, commit it" not in page


def test_the_stop_hook_returns_at_once_and_its_worker_records_the_outcome(graph, tmp_path):
    maria_first_turn()
    env = {
        **os.environ,
        "NEO4J_DATABASE": TEST_DATABASE,
        "UAM_DATA_DIR": str(tmp_path),
        "UAM_LLM_BACKEND": "claude-cli",
        "UAM_LLM_NUM_RETRIES": "0",
        "PATH": "/nonexistent",  # no claude on PATH: the call fails at once
    }
    payload = {"session_id": "s-maria", "hook_event_name": "SessionEnd",
               "cwd": str(ROOT), "reason": "other"}
    started = time.monotonic()
    done = subprocess.run(
        [sys.executable, str(ROOT / "hooks" / "extract_memory.py")],
        input=json.dumps(payload), text=True, capture_output=True, env=env, timeout=30,
    )
    assert done.returncode == 0 and done.stdout == ""
    assert time.monotonic() - started < 5
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        if graph.value("MATCH (r:ExtractionRun) RETURN count(r)"):
            break
        time.sleep(0.5)
    run = graph.rows("MATCH (r:ExtractionRun) RETURN r.status AS status, r.error AS error")
    assert run and run[0]["status"] == "failed"
    assert run[0]["error"].startswith("model call failed")
    assert "SessionEnd" in graph.value(
        "MATCH (:Session {session_id: 's-maria'})-[:LATEST_EVENT]->(e) RETURN e.event_name"
    )
    assert "outcome=failed" in (tmp_path / "logs" / "extract.log").read_text()
