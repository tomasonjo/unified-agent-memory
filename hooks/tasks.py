"""Tasks: a project's recurring work and its instructions, kept in the graph.

A task is a unit of work that a project repeats, such as a weekly brief.
Its node holds the task's instructions as one ordered text with a version.
A plugin bundles the first version as a Markdown file and seeds it into
the graph. From then on the graph holds the current instructions, and
every harness wired to the same store receives them, whichever machine the
work runs on.

    (:Project)-[:HAS_TASK]->(:Task {key, name, title, instructions, version})
    (:Task)-[:REPLACES]->(:TaskVersion)-[:REPLACES]->...
    (:Task)-[:INJECTED_AT]->(:SessionEvent)
    (:Session {scheduled: true})-[:RUN_OF]->(:Task)

A task is not a task pattern. The learning job creates ``TaskPattern``
nodes from finished work, to group learnings by the kind of work they
help with. A person publishes a ``Task`` and replaces its instructions.

Delivery is a push: the ``UserPromptSubmit`` hook finds the task a prompt
names and places its instructions beside the prompt. Matching is by name
in code, with no model and no embedding, so a scheduled run gets the same
instructions every time.
"""

from __future__ import annotations

import re

MAX_INSTRUCTION_CHARS = 8000

_FRONTMATTER = re.compile(r"\A---\n(.*?)\n---\n?(.*)\Z", re.S)
_TASK_LINE = re.compile(r"^\s*Task:\s*(.+?)\s*$", re.M | re.I)


def parse_file(text: str) -> dict:
    """A task file: ``name`` and ``title`` in the front matter, the
    instructions as the body."""
    match = _FRONTMATTER.match(text.replace("\r\n", "\n"))
    if not match:
        raise ValueError("a task file starts with a front matter block")
    fields = {}
    for line in match.group(1).splitlines():
        if ": " in line:
            key, value = line.split(": ", 1)
            fields[key.strip()] = value.strip()
    if not fields.get("name"):
        raise ValueError("the front matter needs a name")
    instructions = match.group(2).strip()
    if not instructions:
        raise ValueError("the task has no instructions")
    return {"name": fields["name"], "title": fields.get("title") or fields["name"],
            "instructions": instructions}


def key(project: str, name: str) -> str:
    return f"{project}:{name}"


ENSURE_SCHEMA = (
    "CREATE CONSTRAINT uam_task_key IF NOT EXISTS "
    "FOR (p:Task) REQUIRE p.key IS UNIQUE"
)

CURRENT = """
MATCH (p:Task {key: $key})
RETURN p.name AS name, p.title AS title, p.instructions AS instructions, p.version AS version
"""

PUBLISH = """
MERGE (project:Project {id: $project})
ON CREATE SET project.name = $project
MERGE (p:Task {key: $key})
ON CREATE SET p.created_at = datetime(), p.version = 1,
              p.name = $name, p.project_id = $project
MERGE (project)-[:HAS_TASK]->(p)
WITH p, p.instructions AS old, p.title AS old_title, p.version AS version
CALL (p, old, old_title, version) {
  WITH p, old, old_title, version WHERE old IS NOT NULL
  CREATE (v:TaskVersion {key: p.key, name: p.name, title: old_title,
                              version: version, instructions: old,
                              replaced_at: datetime()})
  WITH p, v
  OPTIONAL MATCH (p)-[r:REPLACES]->(earlier:TaskVersion)
  FOREACH (_ IN CASE WHEN earlier IS NULL THEN [] ELSE [1] END |
    CREATE (v)-[:REPLACES]->(earlier) DELETE r)
  CREATE (p)-[:REPLACES]->(v)
}
SET p.instructions = $instructions, p.title = $title,
    p.version = version + CASE WHEN old IS NULL THEN 0 ELSE 1 END,
    p.updated_at = datetime()
RETURN p.version AS version
"""


def current(run, project: str, name: str) -> dict | None:
    rows = run(CURRENT, key=key(project, name))
    return rows[0] if rows else None


def publish(session, project: str, task: dict) -> int:
    """Store the task's instructions and keep the text they replace.

    Returns the new version. Publishing the text the graph already holds
    changes nothing and returns the version it has.
    """
    session.run(ENSURE_SCHEMA).consume()
    held = current(lambda cypher, **params: [r.data() for r in session.run(cypher, **params)],
                   project, task["name"])
    if held and held["instructions"] == task["instructions"] and held["title"] == task["title"]:
        return held["version"]
    return session.execute_write(
        lambda tx: tx.run(
            PUBLISH, project=project, key=key(project, task["name"]),
            name=task["name"], title=task["title"], instructions=task["instructions"],
        ).single()["version"]
    )


# --- delivery -----------------------------------------------------------------

FOR_PROJECT = """
MATCH (:Project {id: $project})-[:HAS_TASK]->(p:Task)
RETURN p.key AS key, p.name AS name, p.title AS title, p.instructions AS instructions,
       p.version AS version
ORDER BY p.name
"""


def _words(text: str) -> str:
    """Lower case, with every run of other characters as one space."""
    return " ".join(re.findall(r"[a-z0-9]+", text.lower()))


def match(prompt: str, rows: list[dict], scheduled_task: str | None = None) -> dict | None:
    """The task a prompt names, or None.

    A scheduled task with the same name as a task in the graph is that
    task, whatever its stored prompt says: the name and the project are
    then the whole key, and the instructions live in the graph. Next, a
    ``Task:`` line in the prompt decides when it is there. Otherwise a
    task matches when the prompt contains its name or its title as
    whole words, so ``renewal-brief``, ``renewal brief`` and
    ``/renewal-analysis:renewal-brief`` all name the same one. When more
    than one matches, the longest name wins.
    """
    if not isinstance(prompt, str) or not rows:
        return None
    if scheduled_task:
        for row in rows:
            if _words(scheduled_task) == _words(row["name"]):
                return row
    stated = _TASK_LINE.search(prompt)
    if stated:
        wanted = _words(stated.group(1))
        for row in rows:
            if wanted in (_words(row["name"]), _words(row["title"])):
                return row
        return None
    text = f" {_words(prompt)} "
    found = [
        row for row in rows
        if f" {_words(row['name'])} " in text or f" {_words(row['title'])} " in text
    ]
    return max(found, key=lambda row: len(row["name"])) if found else None


def render(row: dict, project: str) -> str:
    instructions = row["instructions"]
    if len(instructions) > MAX_INSTRUCTION_CHARS:
        instructions = instructions[:MAX_INSTRUCTION_CHARS].rsplit("\n", 1)[0] + "\n[… truncated]"
    return (
        f"Task instructions, from {project}: {row['name']}, version "
        f"{row['version']}.\n"
        "These are the team's current instructions for the task. Follow them unless the "
        "request says otherwise, and name the version in your report.\n\n"
        f"{instructions}"
    )


RECORD_DELIVERY = """
MATCH (e:SessionEvent {event_id: $event_id})
MATCH (p:Task {key: $key})
SET e.task_name = p.name, e.task_version = p.version
MERGE (p)-[x:INJECTED_AT]->(e)
ON CREATE SET x.channel = 'prompt', x.version = p.version
WITH p, e
MATCH (s:Session {session_id: e.session_id}) WHERE s.scheduled
MERGE (s)-[r:RUN_OF]->(p)
ON CREATE SET r.version = p.version
"""


def for_prompt(run, project: str, prompt: str,
               scheduled_task: str | None = None) -> dict | None:
    return match(prompt, run(FOR_PROJECT, project=project), scheduled_task)


def record_delivery(tx, event_id: str, task_key: str) -> None:
    """Mark the prompt's event with the task and the version of its
    instructions that it received, and link a scheduled session to the
    task as one of its runs."""
    tx.run(RECORD_DELIVERY, event_id=event_id, key=task_key).consume()
