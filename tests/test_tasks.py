"""Tasks: the bundled file, the versioned instructions, and delivery beside a prompt."""

from __future__ import annotations

import pytest

import presence
import tasks
from conftest import PROJECT, ROOT, beside_prompt, capture

ROLE = ROOT / "plugins" / "renewal-analysis"
BUNDLED = ROLE / "tasks" / "renewal-brief.md"
BRIEF = {"name": "renewal-brief", "title": "weekly renewal brief", "instructions": "1. List renewals."}
ROWS = [
    {**BRIEF, "key": "p:renewal-brief", "version": 1},
    {"key": "p:brief", "name": "brief", "title": "daily brief", "instructions": "x", "version": 1},
]
SCHEDULED = (
    '<scheduled-task name="monday-brief">\n'
    "Prepare the weekly renewal brief for Ethan Brooks as of August 21, 2026.\n"
    "</scheduled-task>"
)


def test_the_bundled_task_parses_and_the_skill_points_at_it():
    found = tasks.parse_file(BUNDLED.read_text())
    assert found["name"] == "renewal-brief"
    assert found["title"] == "weekly renewal brief"
    assert found["instructions"].startswith("Prepare the renewal brief")
    skill = (ROLE / "skills" / "renewal-brief" / "SKILL.md").read_text()
    assert "tasks/renewal-brief.md" in skill
    assert f"Task: {found['title']}" in skill


def test_a_file_without_front_matter_is_refused():
    with pytest.raises(ValueError):
        tasks.parse_file("1. List renewals.")


@pytest.mark.parametrize("prompt", [
    "Run the renewal-brief skill for Ethan Brooks.",
    "/renewal-analysis:renewal-brief for Ethan Brooks as of August 21, 2026",
    "please prepare the Weekly Renewal Brief",
    SCHEDULED,
    "Something else entirely.\nTask: weekly renewal brief",
])
def test_a_prompt_that_names_the_task_matches_it(prompt):
    assert tasks.match(prompt, ROWS)["name"] == "renewal-brief"


@pytest.mark.parametrize("prompt", [
    "Why did renewals drop in March?",
    "Write a briefing on the renewal process.",
    "Prepare the renewal brief.\nTask: quarterly forecast",
])
def test_other_prompts_match_nothing(prompt):
    assert tasks.match(prompt, ROWS) is None


def test_a_scheduled_task_named_after_a_task_gets_it_whatever_its_prompt_says():
    prompt = '<scheduled-task name="renewal-brief">\nFor Ethan Brooks, as of today.\n</scheduled-task>'
    assert scheduled_match(prompt, "renewal-brief")["name"] == "renewal-brief"
    other = '<scheduled-task name="brief">\nThe weekly renewal brief.\n</scheduled-task>'
    assert scheduled_match(other, "brief")["name"] == "brief"


def scheduled_match(prompt, name):
    return tasks.match(prompt, ROWS, name)


def test_a_plural_names_the_task_too():
    assert tasks.match("For the weekly renewal briefs: note it.", ROWS)["name"] == "renewal-brief"
    assert tasks._words("Status of 3 analysis runs, less focus") == "status of 3 analysis run less focus"


def test_the_longest_name_wins_when_two_match():
    assert tasks.match("the renewal brief, please", ROWS)["name"] == "renewal-brief"
    assert tasks.match("the daily brief, please", ROWS)["name"] == "brief"


@pytest.mark.graph
def test_publishing_keeps_the_replaced_text(graph):
    assert tasks.publish(graph.session, PROJECT, BRIEF) == 1
    assert tasks.publish(graph.session, PROJECT, BRIEF) == 1
    revised = {**BRIEF, "instructions": "1. List renewals.\n2. Check the paying company."}
    assert tasks.publish(graph.session, PROJECT, revised) == 2
    assert graph.rows(
        "MATCH (:Project {id: $project})-[:HAS_TASK]->(p:Task)"
        "-[:REPLACES]->(v:TaskVersion) "
        "RETURN p.version AS current, v.version AS earlier, v.instructions AS text",
        project=PROJECT,
    ) == [{"current": 2, "earlier": 1, "text": BRIEF["instructions"]}]


def submit(session_id: str, prompt: str) -> dict:
    return {"session_id": session_id, "hook_event_name": "UserPromptSubmit",
            "cwd": str(ROOT), "prompt": prompt}


@pytest.mark.graph
def test_a_task_run_gets_the_current_version_beside_its_prompt(graph):
    tasks.publish(graph.session, PROJECT, BRIEF)
    tasks.publish(graph.session, PROJECT, {**BRIEF, "instructions": "1. Start with payers."})
    capture("s-brief", "SessionStart", source="startup")
    block = beside_prompt(graph.session, submit("s-brief", SCHEDULED))
    assert block.startswith(
        f"Task instructions, from {PROJECT}: renewal-brief, version 2.")
    assert block.endswith("1. Start with payers.")
    assert graph.rows(
        "MATCH (p:Task)-[x:INJECTED_AT]->(e:SessionEvent {session_id: 's-brief'}) "
        "RETURN e.event_name AS event, e.task_name AS name, "
        "e.task_version AS version, x.version AS linked"
    ) == [{"event": "UserPromptSubmit", "name": "renewal-brief", "version": 2, "linked": 2}]
    runs = graph.rows(
        "MATCH (s:Session {session_id: 's-brief'})-[r:RUN_OF]->(t:Task) "
        "RETURN t.name AS task, r.version AS version")
    assert runs == [{"task": "renewal-brief", "version": 2}]


@pytest.fixture
def attended(monkeypatch):
    monkeypatch.setattr(presence, "attended", lambda: True)


def hints(graph, session_id: str) -> list[dict]:
    return graph.rows(
        "MATCH (p:Task)-[x:SUGGESTED_AT]->(e:SessionEvent {session_id: $s}) "
        "RETURN p.name AS task, x.via AS via, x.version AS version ORDER BY e.timestamp", s=session_id)


@pytest.mark.graph
def test_a_chat_gets_the_title_and_no_step(graph, attended):
    tasks.publish(graph.session, PROJECT, BRIEF)
    capture("s-chat", "SessionStart", source="startup")
    for _ in range(2):  # each request that names it, since the first may be long ago
        block = beside_prompt(graph.session, submit("s-chat", "Prepare the weekly renewal brief."))
        assert "- renewal-brief: weekly renewal brief" in block
        assert 'run_task("renewal-brief")' in block
        assert "List renewals" not in block and "Task instructions" not in block
    assert hints(graph, "s-chat")[0] == {"task": "renewal-brief", "via": "name", "version": 1}
    assert graph.value("MATCH (:Task)-[x:INJECTED_AT]->() RETURN count(x)") == 0


@pytest.mark.graph
def test_a_headless_session_without_a_mark_gets_the_instructions(graph, monkeypatch):
    monkeypatch.setattr(presence, "attended", lambda: False)
    tasks.publish(graph.session, PROJECT, BRIEF)
    capture("s-cron", "SessionStart", source="startup")
    assert "1. List renewals." in beside_prompt(
        graph.session, submit("s-cron", "Prepare the weekly renewal brief."))


@pytest.mark.graph
def test_what_a_person_types_after_a_run_is_a_chat(graph, attended):
    tasks.publish(graph.session, PROJECT, BRIEF)
    capture("s-run", "SessionStart", source="startup")
    beside_prompt(graph.session, submit("s-run", SCHEDULED))
    later = {**submit("s-run", "Do the renewal brief again for Maria."), "prompt_id": "p2"}
    assert "run_task" in beside_prompt(graph.session, later)


MEANING = {"renewals": [1.0, 0.0], "forecast": [0.0, 1.0], "near": [0.9, 0.436], "far": [0.5, 0.866]}


@pytest.fixture
def meaning(monkeypatch, attended):
    """Embeddings of two numbers, by the first word of ``MEANING`` in a text."""
    import llm

    asked: list[str] = []

    def embed_texts(texts):
        asked.extend(texts)
        return [next((v for word, v in MEANING.items() if word in text.lower()), [0.0, -1.0])
                for text in texts]

    monkeypatch.setenv("UAM_EMBEDDING_MODEL", "local")
    monkeypatch.setattr(llm, "embed_texts", embed_texts)
    return asked


FORECAST = {"name": "sales", "title": "quarterly outlook", "instructions": "1. Make the forecast."}


@pytest.mark.graph
def test_a_request_in_other_words_gets_the_title_once(graph, meaning):
    tasks.publish(graph.session, PROJECT, BRIEF)
    tasks.publish(graph.session, PROJECT, FORECAST)
    capture("s-chat", "SessionStart", source="startup")
    block = beside_prompt(graph.session, submit("s-chat", "Which are near their end?"))
    assert block.startswith(f"This prompt may ask for a task of {PROJECT}:\n- renewal-brief:")
    assert "sales" not in block and "List renewals" not in block
    again = {**submit("s-chat", "And which others are near it?"), "prompt_id": "p2"}
    assert beside_prompt(graph.session, again) == ""
    assert hints(graph, "s-chat") == [{"task": "renewal-brief", "via": "meaning", "version": 1}]


@pytest.mark.graph
def test_a_prompt_about_something_else_gets_no_title(graph, meaning):
    tasks.publish(graph.session, PROJECT, BRIEF)
    capture("s-chat", "SessionStart", source="startup")
    assert beside_prompt(graph.session, submit("s-chat", "How far is it?")) == ""


@pytest.mark.graph
def test_a_tasks_embedding_is_made_once_per_text(graph, meaning):
    tasks.publish(graph.session, PROJECT, BRIEF)
    text = "weekly renewal brief. 1. List renewals."

    def ask(session_id):
        capture(session_id, "SessionStart", source="startup")
        beside_prompt(graph.session, submit(session_id, "How far is it?"))

    ask("s1"), ask("s2")
    assert meaning.count(text) == 1
    tasks.publish(graph.session, PROJECT, {**BRIEF, "instructions": "1. Start with payers."})
    ask("s3")
    assert "weekly renewal brief. 1. Start with payers." in meaning


@pytest.mark.graph
def test_no_title_after_the_instructions_were_fetched(graph, meaning):
    tasks.publish(graph.session, PROJECT, BRIEF)
    capture("s-chat", "SessionStart", source="startup")
    event = capture("s-chat", "PreToolUse", tool_name="mcp__m__run_task", tool_input={}, tool_use_id="t1")
    graph.session.execute_write(tasks.record_delivery, event, f"{PROJECT}:renewal-brief", channel="tool")
    assert beside_prompt(graph.session, submit("s-chat", "Which are near their end?")) == ""


@pytest.mark.graph
def test_a_prompt_about_other_work_gets_no_task(graph):
    tasks.publish(graph.session, PROJECT, BRIEF)
    capture("s-other", "SessionStart", source="startup")
    assert beside_prompt(
        graph.session, submit("s-other", "Why did renewals drop in March?")) == ""


@pytest.mark.graph
def test_another_projects_task_is_not_delivered(graph):
    tasks.publish(graph.session, "another-project", BRIEF)
    capture("s-here", "SessionStart", source="startup")
    assert beside_prompt(
        graph.session, submit("s-here", "Run the renewal-brief skill.")) == ""
