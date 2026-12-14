"""The injection hook and capture's narration against the scratch database."""

from __future__ import annotations

import io
import json
import sys

import pytest

import inject_system_prompt as isp
import log_event
from conftest import ROOT

pytestmark = pytest.mark.graph

SESSION = "s-inject"


def start(session_id: str = SESSION) -> dict:
    return {"session_id": session_id, "hook_event_name": "SessionStart",
            "source": "startup", "cwd": str(ROOT)}


def run_hook(main, payload: dict, monkeypatch, capsys):
    raw = io.BytesIO(json.dumps(payload).encode("utf-8"))
    monkeypatch.setattr(sys, "stdin", io.TextIOWrapper(raw, encoding="utf-8"))
    assert main() == 0
    return capsys.readouterr()


def session_start(graph) -> dict:
    return graph.rows(
        "MATCH (:Session {session_id: $id})-[:HAS_EVENT]->(e:SessionEvent "
        "{event_name: 'SessionStart'}) RETURN properties(e) AS e",
        id=SESSION,
    )[0]["e"]


@pytest.fixture
def agent(monkeypatch):
    monkeypatch.setenv("UAM_AGENT_NAME", "default")


def test_an_empty_graph_is_seeded_once_from_the_bundled_default(graph, agent):
    assert isp.resolve_prompt("default") == (isp.read_bundled_prompt(), "neo4j")
    node = graph.value("MATCH (p:SystemPrompt {name: 'default'}) RETURN properties(p)")
    assert sorted(node) == ["content", "created_at", "name"]

    graph.session.run(
        "MATCH (p:SystemPrompt {name: 'default'}) SET p.content = 'Team instructions.'"
    ).consume()
    assert isp.resolve_prompt("default") == ("Team instructions.", "neo4j")
    assert graph.value("MATCH (p:SystemPrompt) RETURN count(p)") == 1


def test_the_event_names_the_prompt_and_links_to_it(graph, agent, monkeypatch, capsys):
    out = run_hook(isp.main, start(), monkeypatch, capsys)
    assert "systemMessage" not in json.loads(out.out)
    injected = json.loads(out.out)["hookSpecificOutput"]
    assert injected["hookEventName"] == "SessionStart"
    assert injected["additionalContext"] == isp.read_bundled_prompt()

    event = session_start(graph)
    assert event["prompt_name"] == "default"
    assert event["prompt_source"] == "neo4j"
    assert "prompt_content" not in event and "prompt_version" not in event
    links = graph.rows(
        "MATCH (:SessionEvent {session_id: $id})-[r:INJECTED_PROMPT]->(p:SystemPrompt) "
        "RETURN p.name AS name, properties(r) AS props",
        id=SESSION,
    )
    assert links == [{"name": "default", "props": {}}]


def test_a_bundled_prompt_is_recorded_without_a_link(graph, agent, monkeypatch, capsys):
    monkeypatch.setattr(isp, "fetch_prompt_from_neo4j", lambda name: None)
    out = run_hook(isp.main, start(), monkeypatch, capsys)
    assert json.loads(out.out)["hookSpecificOutput"]["additionalContext"]
    assert "from bundled" in out.err

    assert session_start(graph)["prompt_source"] == "bundled"
    assert graph.value("MATCH ()-[r:INJECTED_PROMPT]->() RETURN count(r)") == 0


def test_capture_and_injection_share_one_session_start(graph, agent, monkeypatch, capsys):
    out = run_hook(log_event.main, start(), monkeypatch, capsys)
    assert out.out == ""
    assert f"[log_event] captured SessionStart for session {SESSION}" in out.err
    run_hook(isp.main, start(), monkeypatch, capsys)

    assert graph.value(
        "MATCH (:Session {session_id: $id})-[:HAS_EVENT]->(e:SessionEvent) "
        "RETURN count(e)",
        id=SESSION,
    ) == 1
    assert session_start(graph)["prompt_name"] == "default"


RUNS = """
UNWIND $runs AS run
CREATE (r:ExtractionRun {id: run.id, session_id: run.session, job: run.job,
                         status: run.status, error: run.error,
                         created_at: datetime() - duration({hours: run.hours_ago})})
"""


def run(n: int, session: str, job: str, status: str, hours_ago: int) -> dict:
    return {"id": f"run-{n}", "session": session, "job": job, "status": status,
            "hours_ago": hours_ago, "error": f"error {n}" if status == "failed" else None}


def test_failed_background_jobs_reach_the_session_start(graph, agent, monkeypatch, capsys):
    from conftest import ANALYST, MARIA

    graph.rows("CREATE (:Session {session_id: 's-jobs', user_id: $maria}), "
               "(:Session {session_id: 's-other', user_id: $other})",
               maria=MARIA, other=ANALYST)
    graph.rows(RUNS, runs=[
        # The episode job failed twice since its last completed run.
        run(1, "s-jobs", "episode", "failed", 5),
        run(2, "s-jobs", "episode", "completed", 3),
        run(3, "s-jobs", "episode", "failed", 2),
        run(4, "s-jobs", "episode", "failed", 1),
        # The learning job failed, then completed.
        run(5, "s-jobs", "learning", "failed", 4),
        run(6, "s-jobs", "learning", "completed", 1),
        # Another person's failure, and one older than the window.
        run(7, "s-other", "learning", "failed", 1),
        run(8, "s-jobs", "learning", "failed", 24 * 8),
    ])
    assert [(row["job"], row["count"], row["error"]) for row in isp.failed_jobs(MARIA)] == [
        ("episode", 2, "error 4")]
    assert [(row["job"], row["count"]) for row in isp.failed_jobs(ANALYST)] == [("learning", 1)]

    out = run_hook(isp.main, start(), monkeypatch, capsys)
    output = json.loads(out.out)
    assert "episode: 2. Newest error: error 4." in output["systemMessage"]
    assert output["hookSpecificOutput"]["additionalContext"].endswith(
        isp.context_notice(output["systemMessage"]))

    # A completed run ends the warning.
    graph.rows(RUNS, runs=[run(9, "s-jobs", "episode", "completed", 0)])
    assert isp.failed_jobs(MARIA) == []
    out = run_hook(isp.main, start("s-inject-2"), monkeypatch, capsys)
    assert "systemMessage" not in json.loads(out.out)
