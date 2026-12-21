"""Playbooks: the bundled file, the versioned node, and delivery beside a prompt."""

from __future__ import annotations

import pytest

import playbooks
import recall
from conftest import PROJECT, ROOT, capture

ROLE = ROOT / "plugins" / "renewal-analysis"
BUNDLED = ROLE / "playbooks" / "renewal-brief.md"
BRIEF = {"name": "renewal-brief", "task": "weekly renewal brief", "content": "1. List renewals."}
ROWS = [
    {**BRIEF, "key": "p:renewal-brief", "version": 1},
    {"key": "p:brief", "name": "brief", "task": "daily brief", "content": "x", "version": 1},
]
SCHEDULED = (
    '<scheduled-task name="monday-brief">\n'
    "Prepare the weekly renewal brief for Ethan Brooks as of August 21, 2026.\n"
    "</scheduled-task>"
)


def test_the_bundled_playbook_parses_and_the_skill_points_at_it():
    found = playbooks.parse_file(BUNDLED.read_text())
    assert found["name"] == "renewal-brief"
    assert found["task"] == "weekly renewal brief"
    assert found["content"].startswith("Prepare the renewal brief")
    skill = (ROLE / "skills" / "renewal-brief" / "SKILL.md").read_text()
    assert "playbooks/renewal-brief.md" in skill
    assert f"Task: {found['task']}" in skill


def test_a_file_without_front_matter_is_refused():
    with pytest.raises(ValueError):
        playbooks.parse_file("1. List renewals.")


@pytest.mark.parametrize("prompt", [
    "Run the renewal-brief skill for Ethan Brooks.",
    "/renewal-analysis:renewal-brief for Ethan Brooks as of August 21, 2026",
    "please prepare the Weekly Renewal Brief",
    SCHEDULED,
    "Something else entirely.\nTask: weekly renewal brief",
])
def test_a_prompt_that_names_the_playbook_matches_it(prompt):
    assert playbooks.match(prompt, ROWS)["name"] == "renewal-brief"


@pytest.mark.parametrize("prompt", [
    "Why did renewals drop in March?",
    "Write a briefing on the renewal process.",
    "Prepare the renewal brief.\nTask: quarterly forecast",
])
def test_other_prompts_match_nothing(prompt):
    assert playbooks.match(prompt, ROWS) is None


def test_the_longest_name_wins_when_two_match():
    assert playbooks.match("the renewal brief, please", ROWS)["name"] == "renewal-brief"
    assert playbooks.match("the daily brief, please", ROWS)["name"] == "brief"


@pytest.mark.graph
def test_publishing_keeps_the_replaced_text(graph):
    assert playbooks.publish(graph.session, PROJECT, BRIEF) == 1
    assert playbooks.publish(graph.session, PROJECT, BRIEF) == 1
    revised = {**BRIEF, "content": "1. List renewals.\n2. Check the paying company."}
    assert playbooks.publish(graph.session, PROJECT, revised) == 2
    assert graph.rows(
        "MATCH (:Project {id: $project})-[:HAS_PLAYBOOK]->(p:Playbook)"
        "-[:REPLACES]->(v:PlaybookVersion) "
        "RETURN p.version AS current, v.version AS earlier, v.content AS text",
        project=PROJECT,
    ) == [{"current": 2, "earlier": 1, "text": BRIEF["content"]}]


def submit(session_id: str, prompt: str) -> dict:
    return {"session_id": session_id, "hook_event_name": "UserPromptSubmit",
            "cwd": str(ROOT), "prompt": prompt}


@pytest.mark.graph
@pytest.mark.parametrize("prompt", [
    "Run the renewal-brief skill for Ethan Brooks.",
    SCHEDULED,
])
def test_the_prompt_hook_delivers_the_current_version(graph, prompt):
    playbooks.publish(graph.session, PROJECT, BRIEF)
    playbooks.publish(graph.session, PROJECT, {**BRIEF, "content": "1. Start with payers."})
    capture("s-brief", "SessionStart", source="startup")
    block = recall.prompt_context(graph.session, submit("s-brief", prompt))
    assert block.startswith(
        f"Playbook for this task, from {PROJECT}: renewal-brief, version 2.")
    assert block.endswith("1. Start with payers.")
    assert graph.rows(
        "MATCH (p:Playbook)-[x:INJECTED_AT]->(e:SessionEvent {session_id: 's-brief'}) "
        "RETURN e.event_name AS event, e.playbook_name AS name, "
        "e.playbook_version AS version, x.version AS linked"
    ) == [{"event": "UserPromptSubmit", "name": "renewal-brief", "version": 2, "linked": 2}]


@pytest.mark.graph
def test_a_prompt_about_other_work_gets_no_playbook(graph):
    playbooks.publish(graph.session, PROJECT, BRIEF)
    capture("s-other", "SessionStart", source="startup")
    assert recall.prompt_context(
        graph.session, submit("s-other", "Why did renewals drop in March?")) is None


@pytest.mark.graph
def test_another_projects_playbook_is_not_delivered(graph):
    playbooks.publish(graph.session, "another-project", BRIEF)
    capture("s-here", "SessionStart", source="startup")
    assert recall.prompt_context(
        graph.session, submit("s-here", "Run the renewal-brief skill.")) is None
