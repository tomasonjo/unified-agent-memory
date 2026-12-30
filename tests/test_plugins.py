"""The marketplace and the plugins it lists agree with the files on disk."""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
MARKETPLACE = json.loads((ROOT / ".claude-plugin" / "marketplace.json").read_text())
PLUGINS = {entry["name"]: ROOT / entry["source"] for entry in MARKETPLACE["plugins"]}
ROLE = PLUGINS["renewal-analysis"]


def manifest(folder: Path) -> dict:
    return json.loads((folder / ".claude-plugin" / "plugin.json").read_text())


def frontmatter(path: Path) -> dict:
    head = re.match(r"---\n(.*?)\n---\n", path.read_text(), re.S).group(1)
    return dict(line.split(": ", 1) for line in head.splitlines())


@pytest.mark.parametrize("entry", MARKETPLACE["plugins"], ids=lambda e: e["name"])
def test_each_listed_plugin_matches_its_manifest(entry):
    found = manifest(ROOT / entry["source"])
    assert found["name"] == entry["name"]
    assert found["version"] == entry["version"]


@pytest.mark.parametrize("folder", sorted(PLUGINS.values()), ids=lambda f: f.name or "root")
def test_each_skill_is_named_after_its_folder(folder):
    skills = sorted((folder / "skills").glob("*/SKILL.md"))
    assert skills
    for skill in skills:
        fields = frontmatter(skill)
        assert fields["name"] == skill.parent.name
        assert fields["description"].strip()


def test_the_sales_connection_is_read_only_and_holds_no_credentials():
    found = manifest(ROLE)
    servers = json.loads((ROLE / found["mcpServers"]).read_text())["mcpServers"]
    env = servers["sales"]["env"]
    assert env["NEO4J_MCP_READ_ONLY"] == "true"
    asked = found["userConfig"]
    assert asked["sales_password"]["sensitive"] is True
    for key, value in env.items():
        if key == "NEO4J_MCP_READ_ONLY":
            continue
        name = re.fullmatch(r"\$\{user_config\.(\w+)\}", value)
        assert name and name.group(1) in asked


def test_the_role_plugin_depends_on_memory_and_reads_it():
    assert "unified-agent-memory" in manifest(ROLE)["dependencies"]
    for skill in (ROLE / "skills").glob("*/SKILL.md"):
        assert "search_learnings" in skill.read_text()


@pytest.mark.parametrize("folder", sorted(PLUGINS.values()), ids=lambda f: f.name or "root")
def test_the_files_a_skill_names_exist(folder):
    for skill in (folder / "skills").glob("*/SKILL.md"):
        for path in re.findall(r"\$\{CLAUDE_PLUGIN_ROOT\}/([\w./-]+)", skill.read_text()):
            assert (folder / path).is_file(), path


@pytest.mark.graph
def test_the_custom_instructions_are_shown_changed_and_kept(graph, tmp_path):
    file = tmp_path / "custom-instructions.md"

    def run(*args):
        return subprocess.run([sys.executable, str(ROOT / "skills/setup/scripts/seed_prompt.py"), *args],
                              capture_output=True, text=True, timeout=30).stdout.strip()

    assert "holds no SystemPrompt" in run("--show")
    for version, text in enumerate(("Recall first.", "Recall first.\nSay the date."), 1):
        file.write_text(text)
        assert f"Published version {version} " in run("--file", str(file), "--publish")
        assert run("--show") == text
    file.write_text("Recall first.")
    assert "-Say the date." in run("--file", str(file), "--diff")
    assert graph.rows("MATCH (:SystemPrompt)-[:REPLACES]->(v:SystemPromptVersion) "
                      "RETURN v.version AS v, v.content AS text") == [{"v": 1, "text": "Recall first."}]


def test_the_project_setup_publishes_its_tasks_with_the_memory_plugins_script(tmp_path):
    """The path between the two plugins, with a stand-in for uv that prints its arguments."""
    uv = tmp_path / "uv"
    uv.write_text('#!/bin/sh\necho "$@"\n')
    uv.chmod(0o755)
    script = ROLE / "skills" / "setup" / "scripts" / "seed_tasks.py"
    said = subprocess.run([sys.executable, str(script)], capture_output=True, text=True, timeout=30,
                          env={**os.environ, "PATH": f"{tmp_path}:{os.environ['PATH']}",
                               "UAM_PLUGIN_ROOT": str(ROOT)}).stdout
    assert str(ROOT / "skills" / "setup" / "scripts" / "seed_task.py") in said
    assert "renewal-brief.md --if-absent" in said
