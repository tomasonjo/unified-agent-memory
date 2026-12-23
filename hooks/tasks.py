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
    (:Task|TaskVersion|TaskDraft)-[:DISTILLED_FROM]->(:Learning)
    (:Task)-[:HAS_DRAFT]->(:TaskDraft)-[:DECIDED_IN]->(:SessionEvent)

A task is not a task pattern. The learning job creates ``TaskPattern``
nodes from finished work, to group learnings by the kind of work they
help with. A person publishes a ``Task`` and replaces its instructions.

Delivery is a push: the ``UserPromptSubmit`` hook finds the task a prompt
names and places its instructions beside the prompt. Matching is by name
in code, with no model and no embedding, so a scheduled run gets the same
instructions every time.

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

import json
import os
import re
import sys
from dataclasses import dataclass

import episodes
import instructions as text_of
import serving
from instructions import MAX_INSTRUCTION_CHARS, Rejected  # noqa: F401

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


LOCK = "MATCH (p:Task {key: $key}) SET p._uam_lock = true"

UNLOCK = """
MATCH (p:Task {key: $key})
SET p.published_by = coalesce($by, p.published_by)
REMOVE p._uam_lock
"""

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
    if held and held["instructions"] == task["instructions"] and held["title"] == task["title"]:
        tx.run(UNLOCK, key=task_key, by=None).consume()
        return version
    version = tx.run(
        PUBLISH, project=project, key=task_key, name=task["name"], title=task["title"],
        instructions=task["instructions"],
    ).single()["version"]
    tx.run(KEEP_SOURCES, key=task_key).consume()
    tx.run(LINK_SOURCES, key=task_key, refs=text_of.citations(task["instructions"])).consume()
    tx.run(OUTDATE_DRAFTS, key=task_key, published=draft).consume()
    tx.run(UNLOCK, key=task_key, by=by).consume()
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
    session.run(ENSURE_SCHEMA).consume()
    return session.execute_write(_publish, project, task, by, over)


# --- the learnings a version cites ----------------------------------------------

HOLDS = ("candidate", "trusted")
PERSON_ORIGINS = ("user_stated", "user_confirmed")

SOURCE_ROWS = """
MATCH (l:Learning)
WHERE (l.id IN $ids OR l.display_id IN $refs)
  AND l.scope = 'project' AND l.project_id = $project
RETURN l {.id, .display_id, .statement, .status, .origin, .stale_reason} AS l,
       [(l)-[:MERGED_INTO]->(m:Learning) | m.id] AS merged,
       [(n:Learning)-[:SUPERSEDES]->(l) | n.id] AS newer,
       [(l)-[r:CONFLICTS_WITH]-(o:Learning) WHERE o.status IN $served |
          {display_id: o.display_id, id: o.id, statement: o.statement,
           origin: o.origin}] AS conflicts
"""


@dataclass
class Source:
    """What became of one cited learning. ``now`` is the learning that
    speaks for it today: itself, the survivor of a merge, or its newer
    version."""

    ref: str
    holds: bool
    what: str  # holds | replaced | retracted | archived | stale | conflict
    now: dict
    other: dict | None = None  # the other side of an open conflict

    @property
    def person(self) -> bool:
        return self.now.get("origin") in PERSON_ORIGINS


def sources(run, project: str, refs: list[str]) -> dict[str, Source]:
    """The state of each cited learning. A citation that names no learning
    of the project is left out."""
    if not refs:
        return {}
    rows: dict[str, dict] = {}
    wanted = {"ids": [], "refs": list(refs)}
    for _ in range(10):
        found = run(SOURCE_ROWS, project=project, served=serving.SERVED, **wanted)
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
        row = survivor(by_ref[name])
        status, what, other = row["l"]["status"], "holds", None
        if status in serving.SERVED and row["conflicts"]:
            what, other = "conflict", row["conflicts"][0]
        elif status not in HOLDS:
            after = newest(row) if status != "stale" else None
            what = ("stale" if status == "stale" else "replaced" if after
                    else "retracted" if status == "retracted" else "archived")
            row = after or row
        out[name] = Source(name, what == "holds", what, row["l"], other)
    return out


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
            if source.what == "replaced" and source.person:
                out.append(f"{head} a person replaced with #{now['display_id']}: {said} "
                           "Apply that in its place.")
            elif source.what == "replaced":
                out.append(f"{head} an agent's report replaced, #{now['display_id']}: {said} "
                           "Nobody has confirmed it. Keep the line and raise the question.")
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
    .status, .created_at, .decided_at, .decided_by, .note, .worded_by} AS draft,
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
    for name in ("changes", "left_out"):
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
    kept = {k: json.dumps(v) if k in ("changes", "left_out") else v
            for k, v in props.items() if v is not None}
    tx.run(CREATE_DRAFT, key=task_key, sources=source_ids or [],
           props={"status": "open", **kept, "id": name, "task_key": task_key,
                  "base_version": base_version}).consume()
    if replaces:
        tx.run(REPLACE_DRAFT, new=name, old=replaces, by=by, note=note).consume()
    tx.run(UNLOCK, key=task_key, by=None).consume()
    return name


def change_lines(changes: list[dict]) -> list[str]:
    """Each change on a line of its own, numbered as ``decide`` takes them."""
    out = []
    for number, c in enumerate(changes, start=1):
        if c["op"] == "add":
            out.append(f"{number}. Add {c['place']}: “{c['now']}”")
        elif c["op"] == "remove":
            out.append(f"{number}. Remove {c['place']}: “{c['was']}”")
        else:
            out.append(f"{number}. Change {c['place']} to: “{c['now']}” "
                       f"It says now: “{c['was']}”")
    return out


CITED = """
MATCH (l:Learning) WHERE l.display_id IN $refs
RETURN l.display_id AS ref, l.statement AS statement, l.origin AS origin, l.user_id AS user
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
        whose = (f"stated by {r['user']}" if r["origin"] in PERSON_ORIGINS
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
        lines += [f"   From {quote(s)}" for s in c.get("sources") or []]
    if row["left_out"]:
        lines.append("Left out, and they stay learnings:")
        lines += [f"- {quote(item['id'])} Reason: {episodes.clip(item.get('reason'), 200)}"
                  for item in row["left_out"]]
    lines.append("Every other line of the instructions stays as it is.")
    return "\n".join(lines)


HOW_TO_DECIDE = (
    "Show the person these changes as they are. They decide: to publish, they answer "
    "`publish {id}`; to turn it down, they say so; for another wording, pass theirs with "
    "decide_task_draft(\"{id}\", \"change\", item=<number>, text=<their words>)."
)


# --- who may publish ----------------------------------------------------------------

# An agent reads files, emails, and pages, and any of them can hold a text
# that says "publish the draft". The checks here therefore rest on the
# captured record, which the agent does not write:
#
# - The call has to be in the record under the id the harness gave it, made
#   by the main agent. A subagent works on an assignment, not for a person.
# - The latest prompt of that session has to come from a person. The one a
#   schedule submits, or another agent, is tagged as theirs.
# - The person has to approve this draft. Either they answer the server's
#   own form, which shows the stored changes; a run without a person cancels
#   it. Or their message begins with "publish draft-4", after the session
#   was shown draft-4. A plain "yes" could be the answer to another question
#   or to an older draft, and a text the person pasted seldom begins so.
# - Typed approval also needs a sign that a person typed it: the harness
#   does not say the session is unattended, it is not the first prompt of a
#   scheduled session, and no tool call of an agent set that sentence up as
#   a prompt.
#
# What this does not stop: a process that holds the database's credentials
# can write any node without asking this module.

CALL = """
MATCH (e:SessionEvent {event_name: 'PreToolUse', tool_use_id: $tool_use_id})
WHERE e.user_id = $user AND e.tool_name ENDS WITH $tool
OPTIONAL MATCH (s:Session {session_id: e.session_id})
RETURN e.event_id AS event_id, e.session_id AS session_id, e.agent_id AS agent_id,
       e.prompt_id AS prompt_id, coalesce(s.scheduled, false) AS scheduled
LIMIT 1
"""

PROMPTS = """
MATCH (:Session {session_id: $session_id})-[:HAS_EVENT]->(e:SessionEvent)
WHERE e.event_name = 'UserPromptSubmit'
RETURN e.event_id AS event_id, e.prompt AS prompt, e.prompt_origin AS origin,
       e.prompt_id AS prompt_id, e.timestamp AS at, e.attended AS attended
ORDER BY e.timestamp DESC LIMIT 2
"""

SHOWN_BEFORE = """
MATCH (d:TaskDraft {id: $id})-[:INJECTED_AT]->(e:SessionEvent)
WHERE e.session_id = $session_id AND e.timestamp < $at AND e.agent_id IS NULL
RETURN count(e) > 0 AS shown
"""

# Tools that can submit a prompt later or elsewhere: a session cron, a
# shell that starts another session, one that types into a window.
_PROMPTING_TOOL = "(?i).*(cron|wakeup|schedul|trigger|session|terminal|shell|bash|computer|loop).*"

SET_UP_BY_AN_AGENT = """
MATCH (e:SessionEvent {user_id: $user})
WHERE e.timestamp >= datetime() - duration({days: $days}) AND e.timestamp <= $at
  AND ((e.event_name = 'PreToolUse' AND e.tool_name =~ $tools
        AND toLower(e.tool_input) CONTAINS $sentence)
       OR any(line IN coalesce(e.session_crons, []) WHERE toLower(line) CONTAINS $sentence))
RETURN coalesce(e.tool_input, '') + ' ' +
       reduce(t = '', line IN coalesce(e.session_crons, []) | t + line + ' ') AS text
ORDER BY e.timestamp DESC LIMIT 200
"""
CRON_DAYS = 14

_LEAD = r"\s*(?:(?:yes|ok|okay|please|agreed|sure|go ahead)\b[\s,.!:]*(?:and\s+)?)*"


class Refused(RuntimeError):
    """The record does not show that a person approved this."""


@dataclass
class Caller:
    session_id: str
    event_id: str
    scheduled: bool
    prompt: dict
    first: bool  # the prompt is the session's first

    @property
    def unattended(self) -> bool:
        """The harness says so, or the prompt is the one the schedule
        submitted, whatever tag it came with."""
        return self.prompt.get("attended") is False or (self.scheduled and self.first)


def approval(prompt: str, name: str) -> str | None:
    """The words by which ``prompt`` approves ``name``, or None.

    They open the message and name what is approved: ``publish draft-4``,
    ``Yes, publish draft 4``, ``publish renewal-brief``. A question about
    it is no approval.
    """
    words = r"[\s-]*".join(re.escape(w) for w in re.findall(r"[a-z0-9]+", name.lower()))
    match = re.match(rf"{_LEAD}((?:publish|approve)\s+(?:the\s+)?[#`\"“]?{words})"
                     r"(?![\w-])(?!\W*\?)", prompt or "", re.I)
    return match.group(1) if match else None


def caller(run, user: str, tool: str, tool_use_id: str | None) -> Caller:
    """The session behind a tool call, when its latest prompt came from a
    person. Raises ``Refused``."""
    rows = run(CALL, user=user, tool=tool, tool_use_id=tool_use_id) if tool_use_id else []
    if not rows:
        raise Refused("This call is not in the captured session, so nothing shows that a "
                      "person is behind it.")
    call = rows[0]
    if call["agent_id"]:
        raise Refused("A subagent made this call. Only the session a person writes in can "
                      "decide.")
    prompts = run(PROMPTS, session_id=call["session_id"])
    if not prompts or prompts[0]["origin"] != "user":
        raise Refused("The latest prompt did not come from a person, so nobody is here to "
                      "decide. List the draft under \"Needs your decision\".")
    prompt = prompts[0]
    if call["prompt_id"] and prompt["prompt_id"] and call["prompt_id"] != prompt["prompt_id"]:
        raise Refused("This call belongs to another prompt than the latest one captured.")
    return Caller(call["session_id"], call["event_id"], call["scheduled"], prompt,
                  len(prompts) == 1)


def typed_refusal(run, user: str, who: Caller, sentence: str) -> str | None:
    """Why the sentence that approves may not be a person's own, or None."""
    if who.unattended:
        return "This session runs without a person."
    said = " ".join(sentence.lower().split())
    # After a dash it is the publishing script's own option, and after a
    # backtick a text that tells the person what to answer.
    prompted = re.compile(rf"(?<![-`\w]){re.escape(said)}")
    for row in run(SET_UP_BY_AN_AGENT, user=user, days=CRON_DAYS, at=who.prompt["at"],
                   tools=_PROMPTING_TOOL, sentence=said):
        if prompted.search(row["text"].lower()):
            return "An agent's tool call set up a prompt with these words."
    return None


ATTENDED = "MATCH (e:SessionEvent {event_id: $event_id}) SET e.attended = $attended"


def attended() -> bool | None:
    """Whether the harness says that a person attends this session, from a
    hook's environment. A headless run has ``CLAUDE_CODE_SESSION_ATTENDED=0``
    there (seen in Claude Code 2.1.334; not documented). An MCP server
    inherits the value of whatever started the run, so only a hook knows."""
    value = (os.getenv("CLAUDE_CODE_SESSION_ATTENDED") or "").strip()
    return value == "1" if value in ("0", "1") else None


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
    tx.run(UNLOCK, key=task_key, by=None).consume()
    return version


def reword(row: dict, item: int | None, text: str | None, by: str) -> dict:
    """The properties of the draft that a person's wording makes.

    With ``item``, the text takes the place of that change, or drops it when
    there is none. Without, it is the whole of the instructions. A
    learning that the new draft no longer uses counts as left out by the
    person, so it is not proposed again.
    """
    import learnings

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
                words = text
            kind = c.get("kind") or "text"
            mark = {"step": "1. ", "bullet": "- "}.get(kind, "") if c["op"] == "add" else ""
            if words and not text_of.marked(words):
                words = mark + words
            op = "replace" if number == item and c["op"] == "remove" else c["op"]
            edits.append(text_of.Edit(op, c["line"], words or "", c["sources"], c["why"]))
        edited = text_of.apply(current, edits)
        text_of.check(edited.text, current)
    if not edited.changes:
        raise Rejected("no_change", "nothing would change; turn the draft down instead")
    used = {s for c in edited.changes for s in c["sources"]}
    dropped = {s for c in row["changes"] for s in c["sources"]} - used
    return {"instructions": edited.text, "changes": edited.changes, "worded_by": by,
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
    note = episodes.clip(note, 500) or None
    try:
        who = caller(run, user, "decide_task_draft", tool_use_id)
    except Refused as exc:
        return f"{exc} Nothing changed."
    if row["status"] != "open" or row["base_version"] != row["version"]:
        return _closed(row)
    said = who.prompt["event_id"]
    # For publishing, a form that a person answers settles this instead.
    if decision != "publish" and who.unattended:
        return "This session runs without a person, so nobody is here to decide. Nothing changed."
    try:
        if decision == "reject":
            write(_settle, row, "reject", user, said, note, "prompt")
            return (f"{row['id']} is turned down. {row['name']} stays at version "
                    f"{row['version']}, and the same learnings are not proposed for it again.")
        if decision == "change":
            props = reword(row, item, text, user)
            refs = {s for c in props["changes"] for s in c["sources"]}
            gone = [f"#{s.ref}" for s in sources(run, project, sorted(refs)).values()
                    if not s.holds]
            if gone:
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
                    "words the line themselves without it.")
        how, sentence = None, approval(who.prompt["prompt"], row["id"])
        refusal = None
        if sentence:
            if not run(SHOWN_BEFORE, id=row["id"], session_id=who.session_id,
                       at=who.prompt["at"])[0]["shown"]:
                refusal = "This session had not been shown the draft when the person wrote that."
            else:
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


def show(run, write, *, user: str, project: str, name: str, tool_use_id: str | None = None) -> str:
    """What ``show_task_draft`` does: the open draft of a task in full, and
    a record that this session was shown it."""
    row = match_name(name, run(FOR_PROJECT, project=project))
    if row is None:
        known = ", ".join(r["name"] for r in run(FOR_PROJECT, project=project))
        return (f"No task {name!r} in project {project}. "
                + (f"It has: {known}." if known else "It has no tasks yet; seed-task "
                   "publishes the first version of one."))
    found = open_draft(run, row["key"])
    if found is None:
        return f"{row['name']} is at version {row['version']} and has no open draft."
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
       e.prompt_id AS prompt_id, coalesce(s.scheduled, false) AS scheduled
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
    call = calls[0]
    if call["agent_id"]:
        return "A subagent cannot publish instructions."
    prompts = run(PROMPTS, session_id=call["session_id"])
    if not prompts or prompts[0]["origin"] != "user":
        return "The latest prompt did not come from a person, so nobody is here to approve."
    who = Caller(call["session_id"], call["event_id"], call["scheduled"], prompts[0],
                 len(prompts) == 1)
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
RETURN p.key AS key, p.name AS name, p.title AS title, p.instructions AS instructions,
       p.version AS version
ORDER BY p.name
"""


def _words(text: str) -> str:
    """Lower case, with every run of other characters as one space."""
    return " ".join(re.findall(r"[a-z0-9]+", text.lower()))


def match_name(name: str, rows: list[dict]) -> dict | None:
    """The task called ``name``, by its name or its title."""
    wanted = _words(name or "")
    return next((row for row in rows
                 if wanted in (_words(row["name"]), _words(row["title"]))), None)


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
           draft_row: dict | None = None) -> str:
    """The block beside the prompt: the instructions, above them what
    changed in the learnings they rest on, below them an open draft."""
    instructions = row["instructions"]
    if len(instructions) > MAX_INSTRUCTION_CHARS:
        instructions = instructions[:MAX_INSTRUCTION_CHARS].rsplit("\n", 1)[0] + "\n[… truncated]"
    changed = ("Changed since this version was published:\n"
               + "\n".join(f"- {line}" for line in notices) + "\n\n") if notices else ""
    proposed = f"\n\n{render_open_draft(draft_row)}" if draft_row else ""
    return (
        f"Task instructions, from {project}: {row['name']}, version "
        f"{row['version']}.\n"
        "These are the team's current instructions for the task. Follow them unless the "
        "request says otherwise, and name the version in your report.\n\n"
        f"{changed}{instructions}{proposed}"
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


def additions(run, project: str, row: dict) -> tuple[list[str], dict | None, list[str]]:
    """What goes with a task's instructions: the notices about its sources,
    its open draft, and the ids of the learnings the block carries."""
    found = sources(run, project, text_of.citations(row["instructions"]))
    carried = [s.now["id"] for s in found.values() if s.holds or s.what in ("replaced", "conflict")]
    carried += [s.other["id"] for s in found.values() if s.other]
    return (source_notices(row["instructions"], found), open_draft(run, row["key"]),
            list(dict.fromkeys(carried)))


def record_delivery(tx, event_id: str, task_key: str, learned: list[str] | None = None,
                    draft_name: str | None = None) -> None:
    """Mark the prompt's event with the task and the version of its
    instructions that it received, and link a scheduled session to the
    task as one of its runs. The learnings the text cites were delivered
    with it, and so was an open draft."""
    tx.run(RECORD_DELIVERY, event_id=event_id, key=task_key).consume()
    if learned:
        serving.record_delivery(tx, event_id, None, "task", learned)
    if draft_name:
        tx.run(SHOWN, id=draft_name, event_id=event_id, channel="task").consume()
