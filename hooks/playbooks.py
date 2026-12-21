"""Playbooks: the expected steps of a recurring task, kept in the graph.

A playbook is one ordered text, such as the steps of a weekly brief. A
plugin bundles the first version as a Markdown file and seeds it into the
graph. From then on the graph holds the current text, and every harness
wired to the same store receives it, whichever machine the work runs on.

    (:Project)-[:HAS_PLAYBOOK]->(:Playbook {key, name, task, content, version})
    (:Playbook)-[:REPLACES]->(:PlaybookVersion)-[:REPLACES]->...
    (:Playbook)-[:INJECTED_AT]->(:SessionEvent)

A playbook is not a learning. A learning is one statement that the
learning job drew from finished work, and its kind may be ``procedure``. A
playbook is the whole expected method, which a person publishes and
replaces.

Delivery is a push: the ``UserPromptSubmit`` hook finds the playbook a
prompt names and places its text beside the prompt. Matching is by name
in code, with no model and no embedding, so a scheduled run gets the same
playbook every time.
"""

from __future__ import annotations

import re

MAX_PLAYBOOK_CHARS = 8000

_FRONTMATTER = re.compile(r"\A---\n(.*?)\n---\n?(.*)\Z", re.S)
_TASK_LINE = re.compile(r"^\s*Task:\s*(.+?)\s*$", re.M | re.I)


def parse_file(text: str) -> dict:
    """A bundled playbook file: ``name`` and ``task`` in the front matter,
    the steps as the body."""
    match = _FRONTMATTER.match(text.replace("\r\n", "\n"))
    if not match:
        raise ValueError("a playbook file starts with a front matter block")
    fields = {}
    for line in match.group(1).splitlines():
        if ": " in line:
            key, value = line.split(": ", 1)
            fields[key.strip()] = value.strip()
    if not fields.get("name"):
        raise ValueError("the front matter needs a name")
    content = match.group(2).strip()
    if not content:
        raise ValueError("the playbook has no text")
    return {"name": fields["name"], "task": fields.get("task") or fields["name"],
            "content": content}


def key(project: str, name: str) -> str:
    return f"{project}:{name}"


ENSURE_SCHEMA = (
    "CREATE CONSTRAINT uam_playbook_key IF NOT EXISTS "
    "FOR (p:Playbook) REQUIRE p.key IS UNIQUE"
)

CURRENT = """
MATCH (p:Playbook {key: $key})
RETURN p.name AS name, p.task AS task, p.content AS content, p.version AS version
"""

PUBLISH = """
MERGE (project:Project {id: $project})
ON CREATE SET project.name = $project
MERGE (p:Playbook {key: $key})
ON CREATE SET p.created_at = datetime(), p.version = 1,
              p.name = $name, p.project_id = $project
MERGE (project)-[:HAS_PLAYBOOK]->(p)
WITH p, p.content AS old, p.task AS old_task, p.version AS version
CALL (p, old, old_task, version) {
  WITH p, old, old_task, version WHERE old IS NOT NULL
  CREATE (v:PlaybookVersion {key: p.key, name: p.name, task: old_task,
                              version: version, content: old,
                              replaced_at: datetime()})
  WITH p, v
  OPTIONAL MATCH (p)-[r:REPLACES]->(earlier:PlaybookVersion)
  FOREACH (_ IN CASE WHEN earlier IS NULL THEN [] ELSE [1] END |
    CREATE (v)-[:REPLACES]->(earlier) DELETE r)
  CREATE (p)-[:REPLACES]->(v)
}
SET p.content = $content, p.task = $task,
    p.version = version + CASE WHEN old IS NULL THEN 0 ELSE 1 END,
    p.updated_at = datetime()
RETURN p.version AS version
"""


def current(run, project: str, name: str) -> dict | None:
    rows = run(CURRENT, key=key(project, name))
    return rows[0] if rows else None


def publish(session, project: str, playbook: dict) -> int:
    """Store ``playbook`` as the current text and keep the text it replaces.

    Returns the new version. Publishing the text the graph already holds
    changes nothing and returns the version it has.
    """
    session.run(ENSURE_SCHEMA).consume()
    held = current(lambda cypher, **params: [r.data() for r in session.run(cypher, **params)],
                   project, playbook["name"])
    if held and held["content"] == playbook["content"] and held["task"] == playbook["task"]:
        return held["version"]
    return session.execute_write(
        lambda tx: tx.run(
            PUBLISH, project=project, key=key(project, playbook["name"]),
            name=playbook["name"], task=playbook["task"], content=playbook["content"],
        ).single()["version"]
    )


# --- delivery -----------------------------------------------------------------

FOR_PROJECT = """
MATCH (:Project {id: $project})-[:HAS_PLAYBOOK]->(p:Playbook)
RETURN p.key AS key, p.name AS name, p.task AS task, p.content AS content,
       p.version AS version
ORDER BY p.name
"""


def _words(text: str) -> str:
    """Lower case, with every run of other characters as one space."""
    return " ".join(re.findall(r"[a-z0-9]+", text.lower()))


def match(prompt: str, rows: list[dict]) -> dict | None:
    """The playbook a prompt names, or None.

    A ``Task:`` line in the prompt decides when it is there. Otherwise a
    playbook matches when the prompt contains its name or its task as
    whole words, so ``renewal-brief``, ``renewal brief`` and
    ``/renewal-analysis:renewal-brief`` all name the same one. When more
    than one matches, the longest name wins.
    """
    if not isinstance(prompt, str) or not rows:
        return None
    stated = _TASK_LINE.search(prompt)
    if stated:
        wanted = _words(stated.group(1))
        for row in rows:
            if wanted in (_words(row["name"]), _words(row["task"])):
                return row
        return None
    text = f" {_words(prompt)} "
    found = [
        row for row in rows
        if f" {_words(row['name'])} " in text or f" {_words(row['task'])} " in text
    ]
    return max(found, key=lambda row: len(row["name"])) if found else None


def render(row: dict, project: str) -> str:
    content = row["content"]
    if len(content) > MAX_PLAYBOOK_CHARS:
        content = content[:MAX_PLAYBOOK_CHARS].rsplit("\n", 1)[0] + "\n[… truncated]"
    return (
        f"Playbook for this task, from {project}: {row['name']}, version "
        f"{row['version']}.\n"
        "This is the team's current method for the task. Follow it unless the "
        "request says otherwise, and name the version in your report.\n\n"
        f"{content}"
    )


RECORD_DELIVERY = """
MATCH (e:SessionEvent {event_id: $event_id})
MATCH (p:Playbook {key: $key})
SET e.playbook_name = p.name, e.playbook_version = p.version
MERGE (p)-[x:INJECTED_AT]->(e)
ON CREATE SET x.channel = 'prompt', x.version = p.version
"""


def for_prompt(run, project: str, prompt: str) -> dict | None:
    return match(prompt, run(FOR_PROJECT, project=project))


def record_delivery(tx, event_id: str, playbook_key: str) -> None:
    """Mark the prompt's event with the playbook and version it received."""
    tx.run(RECORD_DELIVERY, event_id=event_id, key=playbook_key).consume()
