"""Tasks: the bundled file, the versioned instructions, and delivery beside a prompt."""

from __future__ import annotations

import pytest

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
@pytest.mark.parametrize("prompt", [
    "Run the renewal-brief skill for Ethan Brooks.",
    SCHEDULED,
])
def test_the_prompt_hook_delivers_the_current_version(graph, prompt):
    tasks.publish(graph.session, PROJECT, BRIEF)
    tasks.publish(graph.session, PROJECT, {**BRIEF, "instructions": "1. Start with payers."})
    capture("s-brief", "SessionStart", source="startup")
    block = beside_prompt(graph.session, submit("s-brief", prompt))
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
    assert runs == ([{"task": "renewal-brief", "version": 2}] if prompt == SCHEDULED else [])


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
