"""Tasks: a project's recurring work and its instructions, kept in the graph.

A task is a unit of work that a project repeats, such as a weekly brief.
Its node holds the task's instructions as one ordered text with a version.
A plugin bundles the first version as a Markdown file and seeds it into
the graph. From then on the graph holds the current instructions, and
every harness wired to the same store receives them, whichever machine the
work runs on.

    (:Project)-[:HAS_TASK]->(:Task {key, name, title, description, instructions, version,
                                    prompt, schedule, tools})
    (:Task)-[:REPLACES]->(:TaskVersion)-[:REPLACES]->...
    (:Task)-[:INJECTED_AT]->(:SessionEvent)
    (:Task)-[:SUGGESTED_AT {via: 'name' | 'meaning'}]->(:SessionEvent)
    (:Session {scheduled: true} | {on_demand: true})-[:RUN_OF]->(:Task)
    (:Task|TaskVersion|TaskDraft)-[:DISTILLED_FROM]->(:Learning)
    (:Task)-[:HAS_DRAFT]->(:TaskDraft)-[:DECIDED_IN]->(:SessionEvent)

``prompt``, ``schedule``, and ``tools`` are what a person needs to put the
task on a schedule: what the saved prompt says below its ``Task:`` line, how
often the task makes sense, and what a run has to be allowed. The schedule
is a suggestion. The person's own times stay in the app that starts the runs.

A task is not a task pattern. The learning job creates ``TaskPattern``
nodes from finished work, to group learnings by the kind of work they
help with. A person publishes a ``Task`` and replaces its instructions.

Instructions go out for a task's exact name only. A task run gets them
pushed: the ``UserPromptSubmit`` hook reads the name from the prompt's
``Task:`` line, or else from the scheduled task, and places them beside the
prompt. In a chat the hook gives only the title of a task that the prompt
mentions, or comes close to in meaning, and the agent pulls the instructions
with the ``run_task`` tool and the name beside the title (``hooks/runs.py``).
Both ways go through ``deliver``.

The instructions cite the learnings they were distilled from, as
``[l12]``. Publishing a version links it to them, and delivery checks that
each one still holds: a line whose learning was corrected, retracted, or
disputed since gets a notice above the instructions.

``hooks/distill.py`` proposes changes as a ``TaskDraft``. Only a person
publishes one. These instructions steer runs that nobody watches, so
``decide`` establishes from the captured record, and not from what the
agent says, that a person approved this very draft (see "who may
publish" below).
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import sys
from dataclasses import dataclass

import episodes
import instructions as text_of
import learnings
import serving
from common import create_schema, number_setting, prompt_origin, scheduled_task_name
from instructions import MAX_INSTRUCTION_CHARS, Rejected  # noqa: F401
from presence import CALL, Refused, approval, caller, check_prompt, typed_refusal

_FRONTMATTER = re.compile(r"\A---\n(.*?)\n---\n?(.*)\Z", re.S)
_TASK_LINE = re.compile(r"^[ \t]*Task:[ \t]*(\S.*?)[ \t]*$", re.M)


# What a task file can say in its front matter besides the name and the title,
# each on one line. The description stands beside prompts, so it is a sentence
# or two.
DETAILS = ("description", "prompt", "schedule", "tools")
DETAIL_CHARS = 300


def parse_file(text: str) -> dict:
    """A task file: ``name``, ``title``, and the ``DETAILS`` in the front
    matter, the instructions as the body. A detail that the file does not
    have leaves the task's own as it is."""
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
            **{part: fields[part] for part in DETAILS if part in fields},
            "instructions": instructions}


def as_file(task: dict) -> str:
    """The task as ``parse_file`` reads it."""
    details = "".join(f"{part}: {task[part]}\n" for part in DETAILS if task.get(part))
    return (f"---\nname: {task['name']}\ntitle: {task['title']}\n{details}---\n\n"
            f"{task['instructions']}")


def changed(held: dict | None, task: dict) -> bool:
    """Whether publishing ``task`` would change what the graph holds."""
    return held is None or any(
        (held.get(part) or "") != task[part]
        for part in ("title", *DETAILS, "instructions") if task.get(part) is not None)


def key(project: str, name: str) -> str:
    return f"{project}:{name}"


ENSURE_SCHEMA = (
    "CREATE CONSTRAINT uam_task_key IF NOT EXISTS "
    "FOR (p:Task) REQUIRE p.key IS UNIQUE"
)

CURRENT = """
MATCH (p:Task {key: $key})
RETURN p.name AS name, p.title AS title, p.description AS description,
       p.prompt AS prompt, p.schedule AS schedule, p.tools AS tools,
       p.instructions AS instructions, p.version AS version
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
                              description: p.description, prompt: p.prompt,
                              schedule: p.schedule, tools: p.tools,
                              version: version, instructions: old,
                              replaced_at: datetime()})
  WITH p, v
  OPTIONAL MATCH (p)-[r:REPLACES]->(earlier:TaskVersion)
  FOREACH (_ IN CASE WHEN earlier IS NULL THEN [] ELSE [1] END |
    CREATE (v)-[:REPLACES]->(earlier) DELETE r)
  CREATE (p)-[:REPLACES]->(v)
}
SET p.instructions = $instructions, p.title = $title,
    p.description = coalesce($description, p.description),
    p.prompt = coalesce($prompt, p.prompt),
    p.schedule = coalesce($schedule, p.schedule),
    p.tools = coalesce($tools, p.tools),
    p.version = version + CASE WHEN old IS NULL THEN 0 ELSE 1 END,
    p.updated_at = datetime()
RETURN p.version AS version
"""


def current(run, project: str, name: str) -> dict | None:
    rows = run(CURRENT, key=key(project, name))
    return rows[0] if rows else None


# Held until the transaction ends.
LOCK = "MATCH (p:Task {key: $key}) SET p._uam_lock = true REMOVE p._uam_lock"

PUBLISHED_BY = "MATCH (p:Task {key: $key}) SET p.published_by = $by"

# The replaced version keeps the citations and the publisher it had.
KEEP_SOURCES = """
MATCH (p:Task {key: $key})-[:REPLACES]->(v:TaskVersion)
SET v.published_by = p.published_by
REMOVE p.published_by
WITH p, v
MATCH (p)-[r:DISTILLED_FROM]->(l:Learning)
MERGE (v)-[:DISTILLED_FROM]->(l)
DELETE r
"""

LINK_SOURCES = """
MATCH (p:Task {key: $key})
UNWIND $refs AS ref
MATCH (l:Learning {display_id: ref})
WHERE l.scope = 'project' AND l.project_id = p.project_id
MERGE (p)-[:DISTILLED_FROM]->(l)
"""

# A draft edits the text it was made for. Once another version is current,
# its line numbers and its reasons are about a text nobody follows.
OUTDATE_DRAFTS = """
MATCH (p:Task {key: $key})-[:HAS_DRAFT]->(d:TaskDraft {status: 'open'})
WHERE d.id <> $published
SET d.status = 'outdated', d.outdated_at = datetime()
"""


class Changed(RuntimeError):
    """The task is not in the state the caller decided on."""


def _publish(tx, project: str, task: dict, by: str | None = None, over: int | None = None,
             draft: str = "") -> int:
    """Store a version inside the caller's transaction, under the task's
    lock, so two people who publish at once do so one after the other.
    ``over`` is the version the caller saw; another one raises ``Changed``."""
    task_key = key(project, task["name"])
    tx.run(LOCK, key=task_key).consume()
    held = tx.run(CURRENT, key=task_key).single()
    version = held["version"] if held else 0
    if over is not None and over != version:
        raise Changed(f"{task['name']} is at version {version} now, not {over}")
    if not changed(held, task):
        return version
    version = tx.run(
        PUBLISH, project=project, key=task_key, name=task["name"], title=task["title"],
        instructions=task["instructions"], **{part: task.get(part) for part in DETAILS},
    ).single()["version"]
    tx.run(KEEP_SOURCES, key=task_key).consume()
    tx.run(LINK_SOURCES, key=task_key, refs=text_of.citations(task["instructions"])).consume()
    tx.run(OUTDATE_DRAFTS, key=task_key, published=draft).consume()
    tx.run(PUBLISHED_BY, key=task_key, by=by).consume()
    return version


def publish(session, project: str, task: dict, by: str | None = None,
            over: int | None = None) -> int:
    """Store the task's instructions, keep the text they replace, and link
    the learnings the text cites.

    Returns the new version. Publishing the text the graph already holds
    changes nothing and returns the version it has. A text that delivery
    would cut is refused. This function trusts its caller:
    whoever offers it to an agent asks ``decide`` or ``shell_refusal`` first.
    """
    if len(task["instructions"]) > MAX_INSTRUCTION_CHARS:
        raise Rejected("too_long", f"the instructions have {len(task['instructions'])} "
                                   f"characters; the limit is {MAX_INSTRUCTION_CHARS}")
    for part in DETAILS:
        if len(task.get(part) or "") > DETAIL_CHARS:
            raise Rejected("too_long", f"the {part} has {len(task[part])} characters; "
                                       f"the limit is {DETAIL_CHARS}")
    create_schema(session, ENSURE_SCHEMA)
    return session.execute_write(_publish, project, task, by, over)


# --- the learnings a version cites ----------------------------------------------

# A person's own preference that conflicts with a project learning is left
# out: the notice about it would go to everyone who runs the task.
SOURCE_ROWS = """
MATCH (l:Learning)
WHERE (l.id IN $ids OR l.display_id IN $refs)
  AND l.scope = 'project' AND l.project_id = $project
RETURN l {.id, .display_id, .statement, .status, .origin, .stale_reason, .user_id, .page,
           .valid_until} AS l,
       [(l)-[:MERGED_INTO]->(m:Learning) | m.id] AS merged,
       [(n:Learning)-[:SUPERSEDES]->(l) | n.id] AS newer,
       [(l)-[c:CONFLICTS_WITH]-(o:Learning) WHERE o.status IN $served AND o.scope = 'project'
          AND coalesce(c.reason, '') <> $differs |
          {display_id: o.display_id, id: o.id, statement: o.statement,
           origin: o.origin}] AS conflicts,
       [(l)<-[c:CONFLICTS_WITH {reason: $differs}]-(o:Learning)
          WHERE o.status IN $served AND o.scope = 'project'
            AND (l.confirmed_at IS NULL OR l.confirmed_at < c.recorded_at) |
          {display_id: o.display_id, id: o.id, statement: o.statement,
           origin: o.origin}] AS disputes
"""


@dataclass
class Source:
    """What became of one cited learning. ``now`` is the learning that
    speaks for it today: itself, the survivor of a merge, or its newer
    version."""

    ref: str
    holds: bool
    what: str  # holds | replaced | retracted | archived | stale | conflict | disputed
    now: dict
    # The other side of an open conflict, or what a person said about a
    # disputed one later.
    other: dict | None = None
    # Who stated the cited learning, or None for an agent's report.
    by: str | None = None
    # A replaced learning's last day, when it was right until then. A task
    # that looks at an earlier period still needs it.
    until: str | None = None

    @property
    def person(self) -> bool:
        return self.now.get("origin") in serving.PERSON_ORIGINS


def sources(run, project: str, refs: list[str]) -> dict[str, Source]:
    """The state of each cited learning. A citation that names no learning
    of the project is left out."""
    if not refs:
        return {}
    rows: dict[str, dict] = {}
    wanted = {"ids": [], "refs": list(refs)}
    for _ in range(10):
        found = run(SOURCE_ROWS, project=project, served=serving.SERVED,
                    differs=serving.DIFFERS, **wanted)
        rows.update({row["l"]["id"]: row for row in found})
        ahead = {i for row in found for i in row["merged"] + row["newer"]} - set(rows)
        if not ahead:
            break
        wanted = {"ids": sorted(ahead), "refs": []}
    by_ref = {row["l"]["display_id"]: row for row in rows.values()}

    def survivor(row: dict) -> dict:
        seen = set()
        while row["l"]["status"] == "merged" and row["l"]["id"] not in seen:
            seen.add(row["l"]["id"])
            row = next((rows[i] for i in row["merged"] if i in rows), row)
        return row

    def newest(row: dict) -> dict | None:
        """The served version that replaced ``row``, however many steps on."""
        seen, queue = set(), [row]
        while queue:
            for i in queue.pop(0)["newer"]:
                if i in rows and i not in seen:
                    seen.add(i)
                    after = survivor(rows[i])
                    if after["l"]["status"] in serving.SERVED:
                        return after
                    queue.append(after)
        return None

    out = {}
    for name in refs:
        if name not in by_ref:
            continue
        cited = by_ref[name]["l"]
        by = (cited["user_id"] if cited["origin"] in serving.PERSON_ORIGINS else
              f"the wiki page {cited['page']}" if cited["page"] else None)
        row = survivor(by_ref[name])
        status, what, other = row["l"]["status"], "holds", None
        if status in serving.SERVED and row["disputes"]:
            what, other = "disputed", row["disputes"][-1]
        elif status in serving.SERVED and row["conflicts"]:
            what, other = "conflict", row["conflicts"][0]
        elif status not in serving.HOLDS:
            after = newest(row) if status != "stale" else None
            what = ("stale" if status == "stale" else "replaced" if after
                    else "retracted" if status == "retracted" else "archived")
            row = after or row
        # Only the version right before the current one says what held then.
        until = (serving._day(cited.get("valid_until"))
                 if what == "replaced" and cited["status"] == "archived" and any(
                     survivor(rows[i]) is row for i in by_ref[name]["newer"] if i in rows)
                 else None)
        out[name] = Source(name, what == "holds", what, row["l"], other, by, until)
    return out


def who_stated(found: dict[str, Source]) -> str:
    """Whose words the cited lines are. Without it, a run that has to say
    whose rule it followed takes the person it works for."""
    whose: dict[str, list[str]] = {}
    for name, source in found.items():
        whose.setdefault(source.by or "an agent's report, no person", []).append(f"[{name}]")
    return "; ".join(f"{', '.join(names)} {by}" for by, names in whose.items())


STATEMENT_CHARS = 300


def source_notices(instructions: str, found: dict[str, Source]) -> list[str]:
    """One sentence or two for each line that cites a learning which no
    longer holds: which line, what happened, and what to do about it.

    A replacement is followed only when a person stated it. An agent's
    report did not pass the approval that the line itself did, so it is
    named as a question.
    """
    out = []
    for line in text_of.parse(instructions)[0]:
        where = line.label if line.kind == "step" else (
            f"the line “{episodes.clip(text_of.without_citations(line.text), 60)}”")
        where = where[0].upper() + where[1:]
        for name in text_of.citations(line.raw):
            source = found.get(name)
            if source is None or source.holds:
                continue
            now = source.now
            said = f"“{episodes.clip(now.get('statement'), STATEMENT_CHARS)}”"
            head = f"{where} rests on #{name}, which"
            instead = ("Apply that in its place." if not source.until else
                       f"Apply that from {source.until} on. For the time before, the line "
                       "holds as it is.")
            if source.what == "replaced" and now.get("page"):
                out.append(f"{head} the wiki page {now['page']}, replaced with "
                           f"#{now['display_id']}: {said} {instead}")
            elif source.what == "replaced" and source.person:
                out.append(f"{head} a person replaced with #{now['display_id']}: {said} "
                           f"{instead}")
            elif source.what == "replaced":
                out.append(f"{head} an agent's report replaced, #{now['display_id']}: {said} "
                           "Nobody has confirmed it. Keep the line and raise the question.")
            elif source.what == "disputed":
                other = source.other
                out.append(f"{head} a person disputed later with #{other['display_id']}: "
                           f"“{episodes.clip(other.get('statement'), STATEMENT_CHARS)}” "
                           "Apply that in its place, and say so in the result.")
            elif source.what == "conflict":
                other = source.other
                out.append(f"{head} is in an open conflict with #{other['display_id']}: "
                           f"“{episodes.clip(other.get('statement'), STATEMENT_CHARS)}” "
                           "Keep the line and raise the question.")
            elif source.what == "stale":
                reason = episodes.clip(now.get("stale_reason"), 200)
                out.append(f"{head} may no longer hold{': ' + reason if reason else '.'} "
                           "Check it before you rely on that line.")
            elif source.what == "retracted":
                out.append(f"{head} was retracted. Do not apply what it says.")
            else:
                out.append(f"{head} is no longer current. Check it before you rely on "
                           "that line.")
    return out


# --- drafts -----------------------------------------------------------------------

DRAFT_SCHEMA = (
    "CREATE CONSTRAINT uam_task_draft_id IF NOT EXISTS "
    "FOR (d:TaskDraft) REQUIRE d.id IS UNIQUE"
)

DRAFT_FIELDS = """d {.id, .task_key, .base_version, .instructions, .changes, .left_out,
    .status, .created_at, .decided_at, .decided_by, .note, .worded_by,
    .waiting_refs, .turned_down} AS draft,
  p.name AS name, p.title AS title, p.version AS version, p.project_id AS project,
  p.instructions AS current, [(n:TaskDraft)-[:REPLACES]->(d) | n.id][0] AS replaced_by"""

DRAFT = f"""
MATCH (p:Task)-[:HAS_DRAFT]->(d:TaskDraft {{id: $id}})
RETURN {DRAFT_FIELDS}
"""

OPEN_DRAFT = f"""
MATCH (p:Task {{key: $key}})-[:HAS_DRAFT]->(d:TaskDraft {{status: 'open'}})
WHERE d.base_version = p.version
RETURN {DRAFT_FIELDS}
ORDER BY d.created_at DESC LIMIT 1
"""

NEXT_DRAFT_ID = """
MERGE (c:DisplayIdCounter {prefix: 'draft-'})
ON CREATE SET c.value = 0
SET c.value = c.value + 1
RETURN 'draft-' + toString(c.value) AS id
"""

CREATE_DRAFT = """
MATCH (p:Task {key: $key})
CREATE (d:TaskDraft)
SET d = $props, d.created_at = datetime()
CREATE (p)-[:HAS_DRAFT]->(d)
WITH d
UNWIND $sources AS source
MATCH (l:Learning {id: source})
MERGE (d)-[:DISTILLED_FROM]->(l)
"""

REPLACE_DRAFT = """
MATCH (new:TaskDraft {id: $new})
MATCH (old:TaskDraft {id: $old})
SET old.status = 'superseded', old.decided_at = datetime(), old.decided_by = $by,
    old.note = coalesce($note, old.note)
MERGE (new)-[:REPLACES]->(old)
"""

DECIDE = """
MATCH (d:TaskDraft {id: $id})
SET d.status = $status, d.decided_at = datetime(), d.decided_by = $by, d.note = $note,
    d.decided_how = $how
WITH d
OPTIONAL MATCH (e:SessionEvent {event_id: $event_id})
FOREACH (_ IN CASE WHEN e IS NULL THEN [] ELSE [1] END | MERGE (d)-[:DECIDED_IN]->(e))
"""

LINK_DECISION = """
MATCH (d:TaskDraft {id: $id})
MATCH (e:SessionEvent {event_id: $event_id})
MERGE (d)-[:DECIDED_IN]->(e)
"""

SHOWN = """
MATCH (d:TaskDraft {id: $id})
MATCH (e:SessionEvent {event_id: $event_id})
MERGE (d)-[x:INJECTED_AT]->(e)
ON CREATE SET x.channel = $channel
"""


def _draft(rows: list[dict]) -> dict | None:
    if not rows:
        return None
    row = dict(rows[0])
    row.update(row.pop("draft"))
    for name in ("changes", "left_out", "turned_down"):
        row[name] = json.loads(row.get(name) or "[]")
    return row


def draft_id(value) -> str:
    """``draft-4`` from what a person or an agent calls it."""
    match = re.search(r"(\d+)\s*$", str(value or "").strip())
    return f"draft-{int(match.group(1))}" if match else ""


def draft(run, name: str) -> dict | None:
    return _draft(run(DRAFT, id=draft_id(name)))


def open_draft(run, task_key: str) -> dict | None:
    return _draft(run(OPEN_DRAFT, key=task_key))


def store_draft(tx, task_key: str, base_version: int, props: dict, source_ids: list[str],
                replaces: str | None = None, by: str | None = None,
                note: str | None = None) -> str:
    """Store a draft inside the caller's transaction and return its id.

    A task has one open draft at most. The caller names the one it saw as
    ``replaces``; when another is open by now, or the version moved on,
    ``Changed`` is raised and nothing is stored.
    """
    tx.run(LOCK, key=task_key).consume()
    held = tx.run(CURRENT, key=task_key).single()
    if held is None or held["version"] != base_version:
        raise Changed("the task has another version by now")
    row = tx.run(OPEN_DRAFT, key=task_key).single()
    is_open = row["draft"]["id"] if row else None
    if is_open != replaces:
        raise Changed(f"{is_open or 'no draft'} is open now, not {replaces or 'none'}")
    props = {**props, "left_out_refs": [item["id"] for item in props.get("left_out") or []]}
    name = tx.run(NEXT_DRAFT_ID).single()["id"]
    kept = {k: json.dumps(v) if k in ("changes", "left_out", "turned_down") else v
            for k, v in props.items() if v is not None}
    tx.run(CREATE_DRAFT, key=task_key, sources=source_ids or [],
           props={"status": "open", **kept, "id": name, "task_key": task_key,
                  "base_version": base_version}).consume()
    if replaces:
        tx.run(REPLACE_DRAFT, new=name, old=replaces, by=by, note=note).consume()
    return name


def change_lines(changes: list[dict]) -> list[str]:
    """Each change on a line of its own, numbered as ``decide`` takes them.
    A changed line shows the sentences that differ, and an address is
    pointed out, because a run may send something there."""
    out = []
    for number, c in enumerate(changes, start=1):
        if c["op"] == "add":
            out.append(f"{number}. Add {c['place']}: “{c['now']}”")
        elif c["op"] == "remove":
            out.append(f"{number}. Remove {c['place']}: “{c['was']}”")
        else:
            was, now = text_of.differing(c["was"], c["now"])
            out.append(f"{number}. Change {c['place']} from “{was}” to “{now}”")
        new = set(text_of.addresses(f"{c['now'] or ''}")) - set(text_of.addresses(c["was"] or ""))
        if new:
            out[-1] += f" Check the address: {', '.join(sorted(new))}."
    return out


def full(instructions: str) -> list[str]:
    """What a person has to know once the team's rules take no more."""
    count = text_of.rules(instructions)
    return [f"With {count} rules the team's list is full, and further learnings wait. To make "
            "room, work rules into the steps' own sentences or drop some, in a new version."
            ] if count >= text_of.MAX_RULES else []


CITED = """
MATCH (l:Learning) WHERE l.display_id IN $refs
RETURN l.display_id AS ref, l.statement AS statement, l.origin AS origin, l.user_id AS user,
       l.page AS page
"""


def render_draft(run, row: dict) -> str:
    """A draft in full, for the person who decides."""
    refs = sorted({s for c in row["changes"] for s in c.get("sources") or []}
                  | {item["id"] for item in row["left_out"]})
    said = {r["ref"]: r for r in run(CITED, refs=refs)}

    def quote(name: str) -> str:
        r = said.get(name)
        if not r:
            return f"#{name}"
        whose = (f"stated on the wiki page {r['page']}" if r["origin"] == "documented"
                 else f"stated by {r['user']}" if r["origin"] in serving.PERSON_ORIGINS
                 else "reported by an agent")
        return f"#{name}, {whose}: “{episodes.clip(r['statement'], STATEMENT_CHARS)}”"

    head = [row["id"], row["name"], f"changes version {row['base_version']}", row["status"],
            episodes.age(row.get("created_at"))]
    if row.get("worded_by"):
        head.append(f"worded by {row['worded_by']}")
    lines = [" · ".join(head)]
    for text, c in zip(change_lines(row["changes"]), row["changes"]):
        lines.append(text)
        if c.get("why"):
            lines.append(f"   Why: {episodes.clip(c['why'], STATEMENT_CHARS)}")
        if c.get("stays"):
            lines.append(f"   What stays there: “{episodes.clip(c['stays'], STATEMENT_CHARS)}”")
        lines += [f"   From {quote(s)}" for s in c.get("sources") or []]
    if row["left_out"]:
        lines.append("Left out, and they stay learnings:")
        lines += [f"- {quote(item['id'])} Reason: {episodes.clip(item.get('reason'), 200)}"
                  for item in row["left_out"]]
    if row.get("waiting_refs"):
        lines.append("Waiting for the next draft: "
                     + ", ".join(f"#{name}" for name in row["waiting_refs"]) + ".")
    lines += full(row["instructions"])
    lines.append("Every other line of the instructions stays as it is. One decision covers "
                 "the whole draft.")
    return "\n".join(lines)


HOW_TO_DECIDE = (
    "Show the person these changes as they are. They decide: to publish, they answer "
    "`publish {id}`; to turn all of it down, they say so; to drop or reword one change, pass theirs with "
    "decide_task_draft(\"{id}\", \"change\", item=<number>, text=<their words, or none to drop it>)."
)


# --- who may publish ----------------------------------------------------------------

# ``presence.py`` establishes that a person is behind the call. Publishing
# asks for one thing more, because it steers every later run: the person
# approved this very draft, which the session showed before they wrote.
# Either they answer the server's own form, which shows the stored changes;
# a run without a person cancels it. Or their message begins with "publish
# draft-4". A plain "yes" could be the answer to another question or to an
# older draft, and a text the person pasted seldom begins so.

SHOWN_BEFORE = """
MATCH (d:TaskDraft {id: $id})-[:INJECTED_AT]->(e:SessionEvent)
WHERE e.session_id = $session_id AND e.timestamp < $at AND e.agent_id IS NULL
RETURN count(e) > 0 AS shown
"""


# --- deciding on a draft ------------------------------------------------------------

DECISIONS = ("publish", "reject", "change")


def _closed(row: dict) -> str:
    """Why a draft can no longer be decided."""
    name, status = row["id"], row["status"]
    if status == "superseded" and row.get("replaced_by"):
        return (f"{name} was replaced by {row['replaced_by']}. Nothing changed. Show "
                f"{row['replaced_by']} and ask again.")
    if status == "published":
        return f"{name} was already published by {row['decided_by']}. Nothing changed."
    if status == "rejected":
        return f"{name} was already turned down by {row['decided_by']}. Nothing changed."
    return (f"{name} was made for version {row['base_version']} of {row['name']}, and version "
            f"{row['version']} is current. Nothing changed. The next maintenance pass makes "
            "a new draft if one is still due.")


def _settle(tx, row: dict, decision: str, by: str, event_id: str, note: str | None,
            how: str | None) -> int | None:
    """Close a draft under its task's lock, and publish it when that is the
    decision. Whoever gets the lock second finds the draft closed."""
    task_key = row["task_key"]
    tx.run(LOCK, key=task_key).consume()
    now = _draft([tx.run(DRAFT, id=row["id"]).single()])
    if now["status"] != "open" or now["base_version"] != now["version"]:
        raise Changed(_closed(now))
    version = None
    if decision == "publish":
        version = _publish(tx, now["project"], {
            "name": now["name"], "title": now["title"], "instructions": now["instructions"],
        }, by, over=now["base_version"], draft=now["id"])
    tx.run(DECIDE, id=row["id"], status="published" if version else "rejected", by=by,
           note=note, how=how, event_id=event_id).consume()
    return version


def reword(row: dict, item: int | None, text: str | None, by: str,
           note: str | None = None, gone=()) -> dict:
    """The properties of the draft that a person's wording makes.

    With ``item``, the text takes the place of that change, or drops it when
    there is none. Without, it is the whole of the instructions. A
    learning that the new draft no longer uses counts as left out by the
    person, so it is not proposed again. ``gone`` names the learnings that
    no longer hold: the line a person worded does not rest on them.
    """
    current = row["current"]
    if learnings.credential(text or ""):
        raise Rejected("credential", "the text holds a credential")
    if item is None:
        whole = re.sub(r"\r\n?", "\n", text or "").strip()
        if "\r\n" in current:
            whole = whole.replace("\n", "\r\n")
        text_of.check(whole, current)
        edited = text_of.Edited(whole, text_of.compare(current, whole))
    else:
        if not 1 <= item <= len(row["changes"]):
            raise Rejected("item", f"{row['id']} has changes 1 to {len(row['changes'])}")
        edits = []
        for number, c in enumerate(row["changes"], start=1):
            words = c["now"]
            if number == item:
                if not (text or "").strip():
                    continue
                words = (text_of.in_place(text, c["was"], c["now"])
                         if c["op"] == "replace" else text)
            kind = c.get("kind") or "text"
            mark = {"step": "1. ", "bullet": "- "}.get(kind, "") if c["op"] == "add" else ""
            if words and text_of.kind_of(words) == "text":
                words = mark + words
            op = "replace" if number == item and c["op"] == "remove" else c["op"]
            # A line that rested on a learning that failed now rests on the
            # person's words.
            names = [] if op != c["op"] else [
                s for s in c["sources"] if number != item or s not in gone]
            # An open draft of an older version adds a rule inside a step.
            line = None if op == "add" and c["place"].startswith("in ") else c["line"]
            edits.append(text_of.Edit(op, line, words or "", names, c["why"],
                                      c.get("within") or ""))
        edited = text_of.apply(current, edits)
        text_of.check(edited.text, current)
    if not edited.changes:
        raise Rejected("no_change", "nothing would change; turn the draft down instead")
    used = {s for c in edited.changes for s in c["sources"]}
    dropped = {s for c in row["changes"] for s in c["sources"]} - used
    return {"instructions": edited.text, "changes": edited.changes, "worded_by": by,
            "waiting_refs": row.get("waiting_refs"),
            "turned_down": row["turned_down"] + [
                {**c, "note": note} for c in row["changes"] if not set(c["sources"]) & used],
            "left_out": row["left_out"] + [
                {"id": s, "reason": f"{by} left it out"} for s in sorted(dropped)]}


LEARNING_IDS = """
MATCH (l:Learning) WHERE l.display_id IN $refs AND l.project_id = $project
RETURN l.id AS id, l.display_id AS ref
"""


def learning_ids(run, project: str, refs) -> dict[str, str]:
    found = run(LEARNING_IDS, refs=sorted(set(refs)), project=project) if refs else []
    return {row["ref"]: row["id"] for row in found}


FORM = {
    "type": "object",
    "properties": {"decision": {
        "type": "string", "title": "These changes",
        "oneOf": [{"const": "publish", "title": "Publish them for every later run"},
                  {"const": "keep", "title": "Leave the draft open"}],
    }},
    "required": ["decision"],
}


async def decide(run, write, *, user: str, project: str, name: str, decision: str,
                 text: str | None = None, item: int | None = None, note: str | None = None,
                 tool_use_id: str | None = None, elicit=None) -> str:
    """What ``decide_task_draft`` does, apart from the MCP plumbing.

    ``write(fn, *args)`` runs ``fn(tx, *args)`` in a write transaction, and
    ``elicit(message, schema)`` returns ``(action, content)``; None means
    that the client cannot show a form.
    """
    decision = (decision or "").strip().lower()
    if decision not in DECISIONS:
        return f"decision must be one of {', '.join(DECISIONS)}."
    row = draft(run, name)
    if row is None or row["project"] != project:
        return f"No draft {name} in project {project}. Nothing changed."
    note = episodes.clip(learnings.redact(note), 500) or None
    try:
        who = caller(run, user, "decide_task_draft", tool_use_id)
    except Refused as exc:
        return f"{exc} Nothing changed."
    if row["status"] != "open" or row["base_version"] != row["version"]:
        return _closed(row)
    said = who.prompt["event_id"]
    if not run(SHOWN_BEFORE, id=row["id"], session_id=who.session_id,
               at=who.prompt["at"])[0]["shown"]:
        return (f"This session had not been shown {row['id']} when the person wrote their "
                f"latest message. Nothing changed. Show it with show_task_draft"
                f"(\"{row['name']}\") and let them decide in their next message.")
    # For publishing, a form that a person answers settles this instead.
    if decision != "publish" and who.unattended:
        return "This session runs without a person, so nobody is here to decide. Nothing changed."
    try:
        if decision == "reject":
            write(_settle, row, "reject", user, said, note, "prompt")
            return (f"{row['id']} is turned down. {row['name']} stays at version "
                    f"{row['version']}. Its changes are remembered as turned down, and they come "
                    "back only when a new learning supports them.")
        if decision == "change":
            cited = sorted({s for c in row["changes"] for s in c["sources"]})
            failed = {s.ref for s in sources(run, project, cited).values() if not s.holds}
            props = reword(row, item, text, user, note, failed)
            refs = {s for c in props["changes"] if c["op"] != "remove" for s in c["sources"]}
            gone = [f"#{s.ref}" for s in sources(run, project, sorted(refs)).values()
                    if not s.holds]
            # Another change can still wait for its own wording; publishing
            # checks them all.
            if gone and item is None:
                return (f"{', '.join(gone)} no longer holds, so the text cannot rest on it. "
                        "Nothing changed.")
            ids = learning_ids(run, project, refs)

            def store(tx) -> str:
                new = store_draft(tx, row["task_key"], row["base_version"], props,
                                  list(ids.values()), replaces=row["id"], by=user, note=note)
                tx.run(LINK_DECISION, id=row["id"], event_id=said).consume()
                tx.run(SHOWN, id=new, event_id=who.event_id, channel="show").consume()
                return new

            new = write(store)
            return (f"{row['id']} is replaced by {new}. Nothing is published yet.\n"
                    f"{render_draft(run, draft(run, new))}\n"
                    f"{HOW_TO_DECIDE.format(id=new)}")
        refs = sorted({s for c in row["changes"] if c["op"] != "remove" for s in c["sources"]})
        gone = [s for s in sources(run, project, refs).values() if not s.holds]
        if gone:
            why = "; ".join(f"#{s.ref} is {'in an open conflict' if s.what == 'conflict' else s.what}"
                            for s in gone)
            return (f"{row['id']} rests on a learning that changed since: {why}. Nothing is "
                    "published. The next maintenance pass makes a new draft, or the person "
                    "words the change that cites it themselves (decision change, with item).")
        how, sentence = None, approval(who.prompt["prompt"], row["id"])
        refusal = None
        if sentence:
            refusal = typed_refusal(run, user, who, sentence)
            how = None if refusal else "prompt"
        if how is None and elicit is not None:
            try:
                action, content = await elicit(
                    f"{render_draft(run, row)}\nPublish this as version {row['version'] + 1} "
                    f"of {row['name']}?", FORM)
            except Exception as exc:
                print(f"[memory] the form could not be shown: {exc!r}", file=sys.stderr)
                action, content = None, None
            if action == "accept" and (content or {}).get("decision") == "publish":
                how = "form"
            elif action in ("accept", "decline"):
                return f"The person left {row['id']} open. Nothing changed."
        if how is None:
            return (f"{refusal + ' ' if refusal else ''}Nothing is published. Show the person "
                    f"{row['id']} with show_task_draft(\"{row['name']}\"), and let them answer "
                    f"`publish {row['id']}` in their own message.")
        version = write(_settle, row, "publish", user, said, note, how)
    except Changed as exc:
        text = str(exc)
        return text if "Nothing changed" in text else f"{text[0].upper()}{text[1:]}. Nothing changed."
    except Rejected as exc:
        return f"The change was not stored: {exc}. Nothing changed."
    return "\n".join([
        f"Published version {version} of {row['name']}. Version {row['version']} is kept. The "
        "next prompt that names the task receives the new text. Repeat to the person what "
        "changed:", *change_lines(row["changes"])])


def unknown(run, project: str, name: str) -> str:
    """What a caller hears who named a task the project does not have."""
    known = ", ".join(r["name"] for r in run(FOR_PROJECT, project=project))
    return (f"No task {name!r} in project {project}. "
            + (f"It has: {known}." if known else "It has no tasks yet; the setup "
               "skill adds one."))


ALL = """
MATCH (:Project {id: $project})-[:HAS_TASK]->(p:Task)
RETURN p.name AS name, p.title AS title, p.description AS description,
       p.schedule AS schedule, p.version AS version
ORDER BY p.name
"""


# One text for every session in which a person asks for a schedule.
TO_SCHEDULE = (
    "To set it up, ask the person for the parts in <> and for the days and times they want, and "
    "check that no scheduled task does this already. It has to be a scheduled task of the Claude "
    "desktop app on this computer. A cloud task has neither this plugin nor its database, and a "
    "timer inside this session ends with the session, so use neither. When you have the app's tool "
    "create_scheduled_task, show them the prompt and the times, and create it once they agree. Use "
    "this prompt and add no steps to it. Without that tool, give them the prompt to create it in "
    "the app: Code tab, Scheduled, New task, this folder. Then have them start it once with Run "
    "now and allow what it asks for.")


def saved_prompt(task: dict) -> str:
    """What a scheduled task's prompt says so that its runs do ``task``."""
    return f"Task: {task['name']}" + (f"\n{task['prompt']}" if task.get("prompt") else "")


def listing(run, project: str, name: str | None = None) -> str:
    """What ``list_tasks`` does: the project's tasks, or one of them with its
    instructions and what a schedule for it needs."""
    if not name:
        rows = run(ALL, project=project)
        if not rows:
            return (f"Project {project} has no tasks in the memory graph. A project plugin's setup "
                    "publishes them, and /unified-agent-memory:setup adds one of your own.")
        return (f"Tasks of {project} in the memory graph:\n"
                + "\n".join(f"- {r['name']}, version {r['version']}: {r['title']}"
                            + (f". {r['description']}" if r["description"] else "")
                            + (f" Suggested schedule: {r['schedule']}." if r["schedule"] else "")
                            for r in rows)
                + "\nlist_tasks with a name shows its instructions and the prompt for a schedule.")
    task = current(run, project, name.strip())
    if task is None:
        return unknown(run, project, name)
    lines = [f"{task['name']}, version {task['version']}, of {project}: {task['title']}"]
    if task["description"]:
        lines.append(task["description"])
    lines += ["", "To run it on a schedule, a scheduled task in this project's folder needs this "
                  "prompt, with the parts in <> filled in:", "", "```", saved_prompt(task), "```", ""]
    if task["schedule"]:
        lines.append(f"Suggested schedule: {task['schedule']}. The person picks their own days and times.")
    if task["tools"]:
        lines.append(f"A run has to be allowed, without asking: {task['tools']}.")
    lines += ["The steps are not part of the prompt. Each run gets the version that is current then.",
              TO_SCHEDULE, "", "Its instructions, to look at. To do the task, call run_task:", "",
              task["instructions"]]
    return "\n".join(lines)


def show(run, write, *, user: str, project: str, name: str, tool_use_id: str | None = None) -> str:
    """What ``show_task_draft`` does: the open draft of a task in full, and
    a record that this session was shown it."""
    row = by_name(name, run(FOR_PROJECT, project=project))
    if row is None:
        return unknown(run, project, name)
    found = open_draft(run, row["key"])
    if found is None:
        return " ".join([f"{row['name']} is at version {row['version']} and has no open draft. "
                         "To write a change with the person, load the skill "
                         "unified-agent-memory:setup and follow \"Change or add a task\".",
                         *full(row["instructions"])])
    calls = (run(CALL, user=user, tool="show_task_draft", tool_use_id=tool_use_id)
             if tool_use_id else [])
    if calls:
        write(lambda tx: tx.run(SHOWN, id=found["id"], event_id=calls[0]["event_id"],
                                channel="show").consume())
    return f"{render_draft(run, found)}\n{HOW_TO_DECIDE.format(id=found['id'])}"


# --- publishing from a shell -------------------------------------------------------

SHELL_CALL = """
MATCH (e:SessionEvent {event_name: 'PreToolUse'})
WHERE e.timestamp >= datetime() - duration({seconds: $seconds})
  AND e.tool_input CONTAINS 'seed_task' AND e.tool_input CONTAINS $option
  AND (e.session_id = $session_id OR ($session_id IS NULL AND e.user_id = $user))
OPTIONAL MATCH (s:Session {session_id: e.session_id})
RETURN e.event_id AS event_id, e.session_id AS session_id, e.agent_id AS agent_id,
       e.prompt_id AS prompt_id, coalesce(s.scheduled, s.on_demand, false) AS scheduled
ORDER BY e.timestamp DESC LIMIT 1
"""


def shell_refusal(run, user: str, name: str, *, first: bool = False) -> str | None:
    """Why a shell command may not publish ``name``, or None when it may.

    A person at their own terminal may. Inside an agent's session, the
    session's latest prompt has to be a person's that begins with ``publish
    <name>``. ``first`` is for a task the project does not have yet, which
    setup stores: there a person has to be present, in any words.
    """
    session_id = (os.getenv("CLAUDE_CODE_SESSION_ID") or "").strip() or None
    inside = bool(session_id or (os.getenv("CLAUDECODE") or "").strip())
    # Without the harness's variables, only a call captured seconds ago is
    # taken for this one: the variables can be cleared, the record cannot.
    calls = run(SHELL_CALL, session_id=session_id, user=user, option="" if first else "--publish",
                seconds=600 if inside else 20)
    if not calls:
        if not inside or first:
            return None
        return ("This session's record does not hold the call, so nothing shows that a person "
                "asked for it. Run the command in a terminal of your own.")
    try:
        who = check_prompt(run, calls[0])
    except Refused as exc:
        return str(exc)
    if first:
        return "This session runs without a person." if who.unattended else None
    sentence = approval(who.prompt["prompt"], name)
    if not sentence:
        return (f"Show the person the change. They approve it by answering `publish {name}` in "
                "their own message.")
    return typed_refusal(run, user, who, sentence)


# --- delivery -----------------------------------------------------------------

FOR_PROJECT = """
MATCH (:Project {id: $project})-[:HAS_TASK]->(p:Task)
RETURN p.key AS key, p.name AS name, p.title AS title, p.description AS description,
       p.instructions AS instructions, p.version AS version
ORDER BY p.name
"""


def _words(text: str) -> str:
    """Lower case, with every run of other characters as one space and
    without a plural s: a rule for "the renewal briefs" is about the task
    that a run calls "the renewal brief"."""
    return " ".join(re.sub(r"(?<=[a-z]{2}[^siu])s$", "", word)
                    for word in re.findall(r"[a-z0-9]+", text.lower()))


def by_name(name: str | None, rows: list[dict]) -> dict | None:
    """The task with exactly this name. Instructions go out for nothing less:
    a guess would have a run follow the wrong ones."""
    return next((row for row in rows if row["name"] == (name or "").strip()), None)


def requested(prompt: str, rows: list[dict]) -> tuple[dict | None, str | None]:
    """The task a run is told to do, and the name it was told when no task
    has it.

    The line ``Task: <name>`` in the prompt says which one. Without that
    line, it is the task that has the scheduled task's own name. A run that
    ``run_task`` started carries the name in its tag, which code wrote, so a
    line in the person's request does not change it.
    """
    line = _TASK_LINE.search(prompt)
    if line and prompt_origin(prompt) != "on-demand-run":
        row = by_name(line.group(1), rows)
        return row, None if row else line.group(1)
    return by_name(scheduled_task_name(prompt), rows), None


def render_missing(project: str, name: str, rows: list[dict]) -> str:
    """What a scheduled run gets whose ``Task:`` line fits no task."""
    return (f"This run asks for the task \"{name}\", and {project} has no task with exactly that "
            f"name. It has: {', '.join(row['name'] for row in rows)}. So no instructions came with "
            "this prompt. Do not pick one of these and do not do the work without instructions. "
            "Report a problem, with the name that was asked for and the names there are, so that "
            "the person can correct the Task line of the scheduled task.")


def match(prompt: str, rows: list[dict]) -> dict | None:
    """The task a text mentions, or None: its name or its title as whole
    words, so ``renewal-brief``, ``Renewal Brief`` and their plural all do.
    When more than one matches, the longest name wins.

    A mention is enough to show a title or to say what a learning is about.
    It delivers no instructions.
    """
    if not isinstance(prompt, str) or not rows:
        return None
    text = f" {_words(prompt)} "
    found = [
        row for row in rows
        if f" {_words(row['name'])} " in text or f" {_words(row['title'])} " in text
    ]
    return max(found, key=lambda row: len(row["name"])) if found else None


DRAFT_BLOCK_CHARS = 1800


def render_open_draft(row: dict) -> str:
    """The few lines about an open draft that go with the instructions."""
    lines = [f"Proposed change to these instructions, {row['id']}. No person has approved it, "
             "so do not follow it:"]
    lines += change_lines(row["changes"])
    if sum(map(len, lines)) > DRAFT_BLOCK_CHARS:
        lines = [lines[0], f"It has {len(row['changes'])} changes; "
                           f"show_task_draft(\"{row['name']}\") returns them."]
    lines.append(
        "In a run without a person, list these changes under \"Needs your decision\" and say "
        f"that the answer is `publish {row['id']}`, given in a session after it has shown the "
        "draft. When a person is here, offer to show it with "
        f"show_task_draft(\"{row['name']}\") once their request is done. Only they decide.")
    return "\n".join(lines)


def render(row: dict, project: str, notices: list[str] | None = None,
           draft_row: dict | None = None, stated: str = "") -> str:
    """The block beside the prompt: the instructions, above them what
    changed in the learnings they rest on, below them who stated the cited
    lines and an open draft."""
    instructions = row["instructions"]
    if len(instructions) > MAX_INSTRUCTION_CHARS:
        instructions = instructions[:MAX_INSTRUCTION_CHARS].rsplit("\n", 1)[0] + "\n[… truncated]"
    changed = ("Changed since this version was published:\n"
               + "\n".join(f"- {line}" for line in notices) + "\n\n") if notices else ""
    said = f"\n\nWho stated the cited lines: {stated}." if stated else ""
    proposed = f"\n\n{render_open_draft(draft_row)}" if draft_row else ""
    return (
        f"Task instructions, from {project}: {row['name']}, version "
        f"{row['version']}.\n"
        "These are the team's current instructions for the task. Follow them unless the "
        "request says otherwise, and name the version in your report.\n\n"
        f"{changed}{instructions}{said}{proposed}"
    )


RECORD_DELIVERY = """
MATCH (e:SessionEvent {event_id: $event_id})
MATCH (p:Task {key: $key})
SET e.task_name = p.name, e.task_version = p.version
MERGE (p)-[x:INJECTED_AT]->(e)
ON CREATE SET x.channel = $channel, x.version = p.version
WITH p, e
MATCH (s:Session {session_id: e.session_id}) WHERE (s.scheduled OR s.on_demand) AND $channel = 'prompt'
MERGE (s)-[r:RUN_OF]->(p)
ON CREATE SET r.version = p.version
"""


# --- the title beside a prompt in a chat --------------------------------------------

# How close a prompt must be to a task, as the index scores of serving.py.
# Lower than for a learning: a title too many costs a line that the agent can
# pass over, and a missing one leaves the work without its instructions.
# On 66 invented prompts and three tasks with bge-small, 0.81 found 23 of 26
# requests in other words and named a task beside 9 of 40 other prompts.
HINT_THRESHOLD = 0.81
HINT_LIMIT = 2
# The title and how the instructions begin. The title alone confused tasks, and
# the description found no more requests. It is there for the agent to judge by.
HINT_CHARS = 400

ANY_TASK = "RETURN EXISTS { MATCH (p:Task) } AS any"

# Tasks that this session has not heard of.
UNNAMED = """
MATCH (:Project {id: $project})-[:HAS_TASK]->(p:Task)
WHERE NOT EXISTS { (p)-[:SUGGESTED_AT|INJECTED_AT]->(:SessionEvent {session_id: $session_id}) }
RETURN p.key AS key, p.name AS name, p.title AS title, p.description AS description,
       p.instructions AS instructions, p.version AS version, p.embedding AS embedding, p.embedding_of AS embedding_of
ORDER BY p.name
"""

STORE_EMBEDDINGS = """
UNWIND $rows AS row
MATCH (p:Task {key: row.key})
SET p.embedding = row.embedding, p.embedding_of = row.embedding_of
"""

RECORD_HINT = """
MATCH (e:SessionEvent {event_id: $event_id})
UNWIND $rows AS row
MATCH (p:Task {key: row.key})
MERGE (p)-[x:SUGGESTED_AT]->(e)
ON CREATE SET x.via = $via, x.version = row.version, x.score = row.score
"""


def _with_embeddings(write, rows: list[dict]) -> list[dict]:
    """``rows`` with the embedding of each task's current text. A text that
    changed, or another model, makes a new one."""
    from llm import embed_texts, embedding_model

    missing = []
    for row in rows:
        text = f"{row['title']}. {row['instructions'][:HINT_CHARS]}"
        of = hashlib.sha256(f"{embedding_model()}\n{text}".encode()).hexdigest()[:16]
        if row["embedding"] is None or row["embedding_of"] != of:
            row["embedding_of"] = of
            missing.append((row, text))
    if missing:
        for (row, _), vector in zip(missing, embed_texts([text for _, text in missing])):
            row["embedding"] = [float(value) for value in vector]
        write(lambda tx: tx.run(STORE_EMBEDDINGS, rows=[
            {k: row[k] for k in ("key", "embedding", "embedding_of")}
            for row, _ in missing]).consume())
    return rows


def _score(a: list[float], b: list[float]) -> float:
    size = math.sqrt(sum(x * x for x in a)) * math.sqrt(sum(y * y for y in b))
    return (sum(x * y for x, y in zip(a, b)) / size + 1) / 2 if size else 0.0


def similar(run, write, project: str, vector, session_id: str) -> list[dict]:
    """The project's tasks that a prompt may ask for without their name, the
    closest first. A project has few tasks, so no index is needed."""
    rows = run(UNNAMED, project=project, session_id=session_id)
    if not rows:
        return []
    least = number_setting("UAM_TASK_HINT_THRESHOLD", HINT_THRESHOLD)
    found = [{**row, "score": _score(vector, row["embedding"])}
             for row in _with_embeddings(write, rows)]
    return sorted((row for row in found if row["score"] >= least),
                  key=lambda row: -row["score"])[:HINT_LIMIT]


TO_CHANGE = "To change its instructions, load the skill unified-agent-memory:setup instead."


def render_hint(project: str, rows: list[dict], named: bool = False) -> str:
    """The titles, when to use each task, and how to get the instructions,
    without a step of them."""
    listed = "\n".join(f"- {row['name']}: {row['title']}"
                       + (f". {row['description']}" if row.get("description") else "")
                       for row in rows)
    if named:
        return (f"This prompt mentions a task of {project}:\n{listed}\n"
                "The team keeps instructions for it. Before you start on that work, call the "
                f"memory tool run_task(\"{rows[0]['name']}\") and follow what it returns. To show the "
                f"task or to put it on a schedule, call list_tasks(\"{rows[0]['name']}\") instead. "
                f"{TO_CHANGE}")
    return (f"This prompt may ask for a task of {project}:\n{listed}\n"
            "The team keeps instructions for it. If the request is for that work, call the "
            "memory tool run_task with its name before you start, and follow what it returns. "
            "To show the task or to put it on a schedule, call list_tasks with its name instead. "
            f"{TO_CHANGE} Otherwise ignore this.")


def record_hint(tx, event_id: str, rows: list[dict], via: str) -> None:
    """Which titles the prompt received. The instructions were not delivered,
    so this is no ``INJECTED_AT``."""
    tx.run(RECORD_HINT, event_id=event_id, via=via, rows=[
        {"key": row["key"], "version": row["version"], "score": row.get("score")}
        for row in rows]).consume()


def additions(run, project: str, row: dict) -> tuple[list[str], dict | None, list[str], str]:
    """What goes with a task's instructions: the notices about its sources,
    its open draft, the ids of the learnings the block carries, and who
    stated them."""
    found = sources(run, project, text_of.citations(row["instructions"]))
    carried = [s.now["id"] for s in found.values() if s.holds or s.what in ("replaced", "conflict")]
    carried += [s.other["id"] for s in found.values() if s.other]
    return (source_notices(row["instructions"], found), open_draft(run, row["key"]),
            list(dict.fromkeys(carried)), who_stated(found))


def record_delivery(tx, event_id: str, task_key: str, learned: list[str] | None = None,
                    draft_name: str | None = None, channel: str = "prompt") -> None:
    """Mark the event with the task and the version of its instructions
    that it received: the prompt's event for the hook, the call's for the
    ``run_task`` tool. The hook also links a session that nobody attends to
    the task as one of its runs. The learnings the text cites were delivered with it, and
    so was an open draft."""
    tx.run(RECORD_DELIVERY, event_id=event_id, key=task_key, channel=channel).consume()
    if learned:
        serving.record_delivery(tx, event_id, None, "task", learned)
    if draft_name:
        tx.run(SHOWN, id=draft_name, event_id=event_id, channel="task").consume()


def deliver(run, write, project: str, row: dict, session_id: str, event_id: str | None,
            channel: str = "prompt") -> str:
    """The instructions of the task ``row`` with what belongs to them, and
    the record of the delivery on ``event_id``. Without an event, the call
    was not captured and only the text goes out."""
    try:
        notices, proposed, learned, stated = additions(run, project, row)
    except Exception as exc:  # the instructions go out without what belongs to them
        print(f"[tasks] task sources not checked: {exc!r}", file=sys.stderr)
        notices, proposed, learned, stated = [], None, [], ""
    if event_id:
        write(record_delivery, event_id, row["key"], learned,
              proposed["id"] if proposed else None, channel)
    block = render(row, project, notices, proposed, stated)
    try:
        said = serving.task_learnings(run, project, row["key"], session_id)
    except Exception as exc:
        print(f"[tasks] task learnings skipped: {exc!r}", file=sys.stderr)
        said = []
    if not said:
        return block
    if event_id:
        write(serving.record_delivery, event_id, None, "task", serving.learning_ids(said))
    return block + "\n\n" + serving.render_block(
        "What people said about this task in earlier sessions:", said)
