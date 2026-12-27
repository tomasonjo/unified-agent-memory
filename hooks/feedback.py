"""Feedback on stored learnings, and the versions a correction creates.

A person can deliver four verdicts about a learning: ``confirm`` it,
``correct`` it, ``retract`` it, or make an ``exception`` to it for the
current session. A fifth, ``separate``, is about a learning that the
maintenance pass merged into another one: the two mean different things,
and the merge is undone. The other verdicts on a merged learning are about
the one it is served as. Feedback reaches memory two ways:

- ``revise_learning`` on the memory server, which the agent calls when a
  person disputes a learning the session received. The server checks the
  delivery record, applies the policy below, asks the person through an
  elicitation form when the learning rests on another person's words, and
  records a Feedback node.
- The learning job, which reports what the agent did not pass on (a
  confirmation, a change to the user's own preferences) as a ``feedback``
  list beside ``learnings``. Code checks each item as it checks evidence.

The learning writer applies accepted feedback inside its own transaction.
A correction never edits a learning in place: it stores a new version and
links it to the old one with ``SUPERSEDES``, whose ``reason`` is
``outdated`` (the old statement held until a date) or ``mistaken`` (it
never held)::

    (:User)-[:GAVE]->(:Feedback {verdict, status})
    (:Feedback)-[:ABOUT]->(:Learning)
    (:Feedback)-[:FROM_EVENT]->(:SessionEvent)      the person's words
    (:Feedback)-[:READ_BACK_AT]->(:SessionEvent)    the restated change
    (:Feedback)-[:ANSWERED_AT]->(:SessionEvent)     the person's answer
    (:Feedback)-[:PRODUCED]->(:Learning)            the new version

Feedback statuses: ``accepted`` waits for the writer, ``applied`` is done,
``exception`` leaves the learning as it is, ``dismissed`` was declined. An
exception with ``applies_to: "open"`` is a correction of another person's
words that no form settled; the writer stores it as a second statement
that ``CONFLICTS_WITH`` the first. Queries go
through a ``run(cypher, **params)`` callable or a transaction; the module
imports with the standard library alone.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from datetime import date

import learnings
import presence
import serving

VERDICTS = ("confirm", "correct", "retract", "exception", "separate")
REASONS = ("outdated", "mistaken")
MIN_WORDS = 3


# --- the policy ---------------------------------------------------------------

TARGET = """
MATCH (l:Learning {id: $id})
OPTIONAL MATCH (l)-[x:EVIDENCED_BY]->(e:SessionEvent) WHERE x.role = 'user'
RETURN l {.id, .display_id, .statement, .origin, .scope, .kind, .status,
          .user_id, .project_id, .confirmed_by, .created_at, .valid_from, .page,
          .page_owner} AS l,
       [u IN collect(DISTINCT e.user_id) WHERE u IS NOT NULL] AS stated_by,
       [(l)-[:CONFLICTS_WITH]-(p:Learning) WHERE p.page IS NOT NULL
         AND p.status IN ['candidate', 'trusted', 'stale'] | p.page_owner] AS deciders
"""


def target(run, learning_id: str) -> dict | None:
    rows = run(TARGET, id=learning_id)
    if not rows:
        return None
    row = rows[0]
    people = set(row["stated_by"] or [])
    if row["l"].get("confirmed_by"):
        people.add(row["l"]["confirmed_by"])
    return {**row["l"], "people": sorted(people), "deciders": row["deciders"]}


def policy(learning: dict, user: str) -> str:
    """Whether a correction needs a sign-off, from whose words the learning
    rests on: ``own`` for the person's own user learning, ``apply`` for an
    agent's report or the same person's statement, ``ask`` for another
    person's statement. What a wiki page says stays until its owner decides,
    so a correction of it is stored ``beside`` it. The owner's word also
    settles a statement that speaks against the page (``deciders``)."""
    if learning.get("scope") == "user":
        return "own"
    if user in (learning.get("deciders") or []):
        return "apply"
    if learning.get("page"):
        return "apply" if learning.get("page_owner") == user else "beside"
    if learning.get("origin") not in serving.PERSON_ORIGINS:
        return "apply"
    others = [person for person in learning.get("people") or [] if person != user]
    return "ask" if others else "apply"


SUCCESSOR = """
MATCH (new:Learning)-[:SUPERSEDES*1..20]->(:Learning {id: $id})
WHERE new.status IN $current
RETURN new.id AS id ORDER BY new.created_at DESC LIMIT 1
"""


def successor(run, learning: dict) -> dict:
    """The version in service of a learning that was corrected since a
    session received it: a second correction is about that one."""
    if learning.get("status") not in ("archived", "retracted"):
        return learning
    rows = run(SUCCESSOR, id=learning["id"], current=serving.SERVED)
    return target(run, rows[0]["id"]) if rows else learning


STATED_BY = """
MATCH (l:Learning) WHERE l.id IN $ids
OPTIONAL MATCH (l)-[x:EVIDENCED_BY]->(e:SessionEvent) WHERE x.role = 'user'
WITH l, collect(DISTINCT e.user_id) + collect(DISTINCT l.confirmed_by) AS people
RETURN l.id AS id, people,
       [(l)-[:CONFLICTS_WITH]-(p:Learning) WHERE p.page IS NOT NULL
         AND p.status IN ['candidate', 'trusted', 'stale'] | p.page_owner] AS deciders
"""


def with_people(run, rows: list[dict]) -> list[dict]:
    """The rows with the people whose words each learning rests on, which
    ``policy`` needs. A row without them would pass as an agent's report."""
    if not rows:
        return rows
    found = {row["id"]: {"people": sorted({p for p in row["people"] if p}),
                         "deciders": row["deciders"]}
             for row in run(STATED_BY, ids=[row["id"] for row in rows])}
    nobody = {"people": [], "deciders": []}
    return [{**row, **found.get(row["id"], nobody)} for row in rows]


# --- recording ----------------------------------------------------------------

# One statement per relationship type, after the node is created.
_LINK = """
MATCH (f:Feedback {id: $id})
MATCH (e:SessionEvent {event_id: $event_id})
MERGE (f)-[:%s]->(e)
"""

RECORD_NODE = """
MATCH (l:Learning {id: $learning})
MERGE (u:User {user_id: $user})
CREATE (f:Feedback)
SET f = $props, f.created_at = datetime(),
    f.valid_from = CASE WHEN $valid_from IS NULL THEN null ELSE date($valid_from) END
CREATE (u)-[:GAVE]->(f)
CREATE (f)-[:ABOUT]->(l)
RETURN f.id AS id
"""


def feedback_id(*parts) -> str:
    digest = hashlib.sha1("|".join(str(p) for p in parts).encode("utf-8")).hexdigest()
    return f"feedback:{digest[:16]}"


@dataclass
class Item:
    """One piece of feedback, before it is stored."""

    learning: str  # stored id
    verdict: str
    user: str
    session_id: str
    project: str | None
    source: str  # tool | extraction
    status: str  # accepted | exception | dismissed
    from_event: str | None = None
    statement: str | None = None
    valid_from: str | None = None
    reason: str | None = None
    requested: str | None = None  # the verdict asked for, when it became an exception
    applies_to: str | None = None
    answer: str | None = None  # accept | decline | cancel, for a form
    read_back: str | None = None
    answered: str | None = None
    extra: dict = field(default_factory=dict)

    @property
    def id(self) -> str:
        return feedback_id(self.learning, self.verdict, self.session_id,
                           self.from_event, self.statement, self.source)

    def unsettled(self, requested: str) -> None:
        """A change to another person's words that nobody signed off. The
        learning stays; a corrected statement is stored beside it as this
        person's own, so later work sees both."""
        self.status, self.requested, self.verdict = "exception", requested, "exception"
        self.applies_to = "open" if requested == "correct" and self.statement else "task"

    def props(self) -> dict:
        props = {
            "id": self.id, "verdict": self.verdict, "status": self.status,
            "source": self.source, "user_id": self.user, "session_id": self.session_id,
            "project_id": self.project, "statement": self.statement,
            "reason": self.reason, "requested": self.requested,
            "applies_to": self.applies_to, "answer": self.answer, **self.extra,
        }
        return {k: v for k, v in props.items() if v is not None}


def record(tx, item: Item) -> str:
    """Store one Feedback node with its links, inside the caller's
    transaction. Recording the same feedback twice changes nothing."""
    exists = tx.run("MATCH (f:Feedback {id: $id}) RETURN f.id AS id", id=item.id).single()
    if exists:
        return item.id
    tx.run(RECORD_NODE, learning=item.learning, user=item.user, props=item.props(),
           valid_from=item.valid_from).consume()
    for rel, event_id in (("FROM_EVENT", item.from_event),
                          ("READ_BACK_AT", item.read_back),
                          ("ANSWERED_AT", item.answered)):
        if event_id:
            tx.run(_LINK % rel, id=item.id, event_id=event_id).consume()
    return item.id


# --- checking the learning job's feedback ---------------------------------------


def _clean(value) -> str:
    return value.strip() if isinstance(value, str) else ""


def _statement(text: str | None) -> str | None:
    """A corrected statement on one line, without anything that looks like
    a credential: no judge reads a correction before it is stored."""
    return " ".join(learnings.redact(text or "").split()) or None


def _date(value) -> str | None:
    text = _clean(value)
    if not text:
        return None
    try:
        return date.fromisoformat(text).isoformat()
    except ValueError:
        return None


def _ref(value) -> str:
    return _clean(str(value) if value is not None else "").lstrip("#[").rstrip("]").lower()


@dataclass
class Checked:
    items: list[Item]
    dropped: list[dict]


def check(raw, refs: dict, received: dict, own: dict, recorded: set[str],
          owner: str, session_id: str, project: str) -> Checked:
    """The learning job's ``feedback`` list through the checks in code.

    ``refs`` maps window ids to window items, ``received`` and ``own`` map
    display ids to the learnings the session received (from
    ``with_people``) and the owner's own user learnings, and ``recorded`` holds the learnings the memory server
    already took feedback on in this window. The cited message must be a
    prompt the session's owner typed, and the target must be a learning
    the session received, or one of the owner's own user learnings. A
    correction or retraction of another person's statement cannot be
    asked about after the turn: the statement stays, and a correction is
    stored beside it (see ``Item.unsettled``).
    """
    items, dropped = [], []
    for position, entry in enumerate(raw if isinstance(raw, list) else [], start=1):
        if not isinstance(entry, dict):
            dropped.append({"position": position, "reason": "fields"})
            continue
        verdict = _clean(entry.get("verdict")).lower()
        key = _ref(entry.get("target"))
        learning = received.get(key) or own.get(key)
        message = refs.get(_ref(entry.get("message")))
        if verdict not in VERDICTS:
            dropped.append({"position": position, "reason": "verdict"})
            continue
        if learning is None:
            dropped.append({"position": position, "reason": "target_not_received"})
            continue
        if verdict == "separate" and not learning.get("survivor"):
            dropped.append({"position": position, "reason": "not_merged"})
            continue
        if verdict != "separate":
            learning = learning.get("survivor") or learning
        verdict = intended(verdict, _statement(_clean(entry.get("statement"))), learning)
        if verdict == "correct":
            learning = learning.get("now") or learning
        if learning.get("scope") == "user" and learning.get("user_id") != owner:
            dropped.append({"position": position, "reason": "another_persons"})
            continue
        if message is None or message.role != "user":
            dropped.append({"position": position, "reason": "not_the_users_words"})
            continue
        if learning["id"] in recorded:
            dropped.append({"position": position, "reason": "already_recorded"})
            continue
        statement = _statement(_clean(entry.get("statement")))
        if verdict == "correct" and (not statement or len(statement.split()) < MIN_WORDS):
            dropped.append({"position": position, "reason": "no_statement"})
            continue
        valid_from = _date(entry.get("valid_from"))
        ask = verdict in ("correct", "retract") and policy(learning, owner) in ("ask", "beside")
        item = Item(
            learning=learning["id"], verdict=verdict, user=owner, session_id=session_id,
            project=project, source="extraction",
            status="exception" if verdict == "exception" else "accepted",
            from_event=message.event_id,
            statement=statement if verdict == "correct" else None,
            valid_from=valid_from if verdict == "correct" else None,
            reason=_clean(entry.get("reason")).lower() or None if verdict != "confirm" else None,
        )
        if ask:
            item.unsettled(verdict)
        items.append(item)
    return Checked(items, dropped)


def intended(verdict: str, statement: str | None, learning: dict) -> str:
    """A retraction that says what holds instead is a correction."""
    if (verdict == "retract" and statement and len(statement.split()) >= MIN_WORDS
            and _clean(statement).lower() != _clean(learning.get("statement")).lower()):
        return "correct"
    return verdict


def reason_for(item: dict) -> str:
    """Why the old version stopped being served. A correction with a date
    says the old statement held until then; without one, it never held."""
    reason = (item.get("reason") or "").lower()
    if reason in REASONS:
        return reason
    return "outdated" if item.get("valid_from") else "mistaken"


# --- applying feedback ----------------------------------------------------------

ACCEPTED = """
MATCH (f:Feedback {session_id: $session_id})-[:ABOUT]->(l:Learning)
WHERE f.status = 'accepted' OR (f.status = 'exception' AND f.applies_to = 'open'
                                AND NOT EXISTS { (f)-[:PRODUCED]->(:Learning) })
OPTIONAL MATCH (f)-[:FROM_EVENT]->(e:SessionEvent)
OPTIONAL MATCH (f)-[:ANSWERED_AT]->(a:SessionEvent)
RETURN f {.id, .verdict, .statement, .reason, .answer, .user_id, .session_id,
          .project_id, .valid_from, .created_at, .applies_to} AS f,
       l.id AS about, e.event_id AS from_event, e.timestamp AS said_at, a.event_id AS answered
ORDER BY f.created_at
"""

# A stale learning that holds again is a candidate until the next
# maintenance pass has compared it: a conflict can have opened meanwhile.
CONFIRM = """
MATCH (f:Feedback {id: $id}), (l:Learning {id: $learning})
OPTIONAL MATCH (f)-[:FROM_EVENT]->(e:SessionEvent)
FOREACH (_ IN CASE WHEN e IS NULL THEN [] ELSE [1] END |
  MERGE (l)-[x:EVIDENCED_BY]->(e)
  ON CREATE SET x.role = 'user', x.ref = 'feedback', x.run_id = $run_id
)
WITH f, l, e,
     e IS NOT NULL
     AND EXISTS { MATCH (l)-[:INJECTED_AT]->(d:SessionEvent)
                  WHERE d.session_id = f.session_id AND d.timestamp <= e.timestamp }
     AND NOT EXISTS { MATCH (l)-[:APPLIED_AT]->(r:SessionEvent)
                      WHERE r.session_id = f.session_id AND r.timestamp <= e.timestamp }
     AS repeat
SET l.origin = 'user_confirmed', l.confirmed_at = datetime(), l.confirmed_by = f.user_id,
    l.status = CASE WHEN l.status = 'stale' THEN 'candidate' ELSE l.status END,
    f.repeat = repeat,
    l.repeats = coalesce(l.repeats, 0) + CASE WHEN repeat THEN 1 ELSE 0 END
"""

# The page's owner confirmed what the page says, so a person's statement
# against it is answered. Another page's stays for that page's owner.
OWNER_DECIDED = """
MATCH (f:Feedback {id: $id}), (l:Learning {id: $learning})
WHERE l.page_owner = f.user_id
MATCH (l)-[:CONFLICTS_WITH]-(old:Learning)
WHERE old.scope = 'project' AND old.page IS NULL
  AND old.status IN ['candidate', 'trusted', 'stale']
WITH DISTINCT f, l, old
SET old.status = 'retracted', old.retracted_at = datetime()
MERGE (l)-[s:SUPERSEDES]->(old)
SET s.reason = 'mistaken', s.recorded_at = datetime(), s.by = f.user_id, s.feedback = f.id
"""

RETRACT = """
MATCH (f:Feedback {id: $id}), (l:Learning {id: $learning})
SET l.status = 'retracted', l.retracted_at = datetime(), f.reason = $reason
"""

_REPLACES = """MERGE (l)-[s:SUPERSEDES]->(old)
SET s.reason = $reason, s.recorded_at = datetime(), s.by = f.user_id, s.feedback = f.id
SET old.status = CASE WHEN $reason = 'mistaken' THEN 'retracted' ELSE 'archived' END,
    old.valid_until = CASE WHEN $reason = 'outdated' THEN coalesce(l.valid_from, old.valid_until)
                           ELSE old.valid_until END"""
_DIFFERS = f"""MERGE (l)-[s:CONFLICTS_WITH]->(old)
SET s.reason = CASE WHEN old.page IS NULL THEN '{serving.DIFFERS}'
                    ELSE 'a person says otherwise than the page ' + old.page END,
    s.recorded_at = datetime(),
    s.date = l.valid_from"""

# The new version takes the old one's labels; the person's words, and the
# form's answer when there was one, are its evidence.
_NEW = """
MATCH (f:Feedback {id: $id}), (old:Learning {id: $learning})
MATCH (r:ExtractionRun {id: $run_id})
MERGE (u:User {user_id: f.user_id})
CREATE (l:Learning)
SET l = $props, l.created_at = datetime(),
    l.valid_from = f.valid_from,
    l.confirmed_at = CASE WHEN l.origin = 'user_confirmed' THEN datetime() END
CREATE (l)-[:PRODUCED_BY]->(r)
CREATE (l)-[:FROM_USER]->(u)
CREATE (f)-[:PRODUCED]->(l)
WITH f, old, l
OPTIONAL MATCH (s:Session {session_id: f.session_id})
FOREACH (_ IN CASE WHEN s IS NULL THEN [] ELSE [1] END | CREATE (l)-[:FROM_SESSION]->(s))
WITH f, old, l
OPTIONAL MATCH (p:Project {id: l.project_id})
FOREACH (_ IN CASE WHEN p IS NULL OR l.scope <> 'project' THEN [] ELSE [1] END |
  CREATE (l)-[:IN_PROJECT]->(p))
WITH f, old, l
OPTIONAL MATCH (old)-[:FOR_TASK]->(t:TaskPattern)
FOREACH (_ IN CASE WHEN t IS NULL THEN [] ELSE [1] END | MERGE (l)-[:FOR_TASK]->(t))
WITH DISTINCT f, old, l
OPTIONAL MATCH (old)-[:ABOUT_TOOL]->(tool:Tool)
FOREACH (_ IN CASE WHEN tool IS NULL THEN [] ELSE [1] END | MERGE (l)-[:ABOUT_TOOL]->(tool))
WITH DISTINCT f, old, l
OPTIONAL MATCH (f)-[:FROM_EVENT]->(e:SessionEvent)
FOREACH (_ IN CASE WHEN e IS NULL THEN [] ELSE [1] END |
  MERGE (l)-[x:EVIDENCED_BY]->(e) ON CREATE SET x.role = 'user', x.ref = 'feedback',
                                                 x.run_id = $run_id)
WITH f, old, l
OPTIONAL MATCH (f)-[:ANSWERED_AT]->(a:SessionEvent)
FOREACH (_ IN CASE WHEN a IS NULL THEN [] ELSE [1] END |
  MERGE (l)-[x:EVIDENCED_BY]->(a) ON CREATE SET x.role = 'user', x.ref = 'form',
                                                 x.run_id = $run_id)
WITH f, old, l
%s
WITH l, old
MATCH (l)-[:EVIDENCED_BY]->(ev:SessionEvent)
WITH l, max(ev.timestamp) AS newest
SET l.observed_at = coalesce(newest, datetime())
RETURN l.id AS id
"""
NEW_VERSION = _NEW % _REPLACES
# A colleague's correction that no form settled: their statement stands
# beside the one it disputes, which stays as it is.
SECOND_STATEMENT = _NEW % _DIFFERS

MARK_APPLIED = """
MATCH (f:Feedback {id: $id})
SET f.status = 'applied', f.applied_at = datetime(), f.run_id = $run_id
"""


# What a learning is served as by now: itself, or the one it was merged into.
CURRENT_TARGET = """
MATCH (t:Learning {id: $id})-[:MERGED_INTO*0..20]->(l:Learning)
WHERE NOT EXISTS { (l)-[:MERGED_INTO]->(:Learning) }
RETURN t.status = 'merged' AS merged,
       l {.id, .kind, .scope, .project_id, .user_id, .status, .display_id} AS l
"""

MARK_EXCEPTION = """
MATCH (f:Feedback {id: $id})
SET f.requested = f.verdict, f.status = 'exception', f.run_id = $run_id
SET f.verdict = 'exception'
"""


@dataclass
class Applied:
    confirmed: int = 0
    corrected: int = 0
    retracted: int = 0
    separated: int = 0
    versions: list[str] = field(default_factory=list)


def version_props(f: dict, old: dict, learning_id: str, display_id: str, embedding) -> dict:
    props = {
        "id": learning_id,
        "display_id": display_id,
        "statement": f["statement"],
        "reasoning": "A person corrected the earlier version in their session.",
        "kind": old["kind"],
        "scope": old["scope"],
        "origin": "user_confirmed" if f.get("answer") == "accept" else "user_stated",
        "status": "candidate",
        "user_id": f["user_id"] if old["scope"] == "project" else old["user_id"],
        "session_id": f["session_id"],
    }
    if old["scope"] == "project":
        props["project_id"] = old["project_id"]
    if f.get("answer") == "accept":
        props["confirmed_by"] = f["user_id"]
    if embedding is not None:
        props["embedding"] = embedding
    return props


def apply(tx, rows: list[dict], run_id: str, next_display_ids, embeddings: dict) -> Applied:
    """Apply accepted feedback inside the writer's transaction.

    ``rows`` come from ``ACCEPTED``; ``embeddings`` maps a feedback id to
    the embedding of its corrected statement, computed before the
    transaction. A correction of a learning that is no longer current
    (another change got there first) is kept on record and applies
    nothing. When the learning was merged into another person's statement
    in the meantime, a change becomes an exception, because nobody can be
    asked after the turn.
    """
    import maintenance

    def run(cypher: str, **params) -> list[dict]:
        return tx.run(cypher, **params).data()

    learnings.lock(tx, [row["about"] for row in rows])
    applied = Applied()
    newer: dict[str, str] = {}  # what this run corrected, and the version it wrote
    for row in rows:
        f, verdict, about = row["f"], row["f"]["verdict"], row["about"]
        # A second correction in the same turn changes the first one's version.
        while about in newer:
            about = newer[about]
        held = run(CURRENT_TARGET, id=about)[0]
        merged, old = held["merged"], held["l"]
        if merged and verdict in ("correct", "retract") and policy(
                target(run, old["id"]), f["user_id"]) in ("ask", "beside"):
            run(MARK_EXCEPTION, id=f["id"], run_id=run_id)
            continue
        change = dict(id=f["id"], learning=old["id"])
        beside = f.get("applies_to") == "open"
        if verdict == "separate":
            if merged:
                applied.separated += maintenance.undo_merge(tx, about, f["user_id"], f["id"])
        elif old["status"] not in serving.SERVED:
            pass
        elif verdict == "confirm":
            run(CONFIRM, **change, run_id=run_id)
            run(OWNER_DECIDED, **change)
            applied.confirmed += 1
        elif verdict == "retract":
            run(RETRACT, **change, reason=reason_for({**f, "valid_from": None}))
            applied.retracted += 1
        elif (verdict == "correct" or beside) and f.get("statement"):
            learning_id = f"learning:{f['session_id']}:{f['id']}"
            number = next_display_ids(1)[0]
            props = version_props(f, old, learning_id, f"l{number}", embeddings.get(f["id"]))
            if beside:
                props["reasoning"] = "A person said something else than the stored learning."
            run(SECOND_STATEMENT if beside else NEW_VERSION, **change, run_id=run_id,
                props=props, reason=reason_for(f))
            applied.versions.append(learning_id)
            if beside:
                continue  # it stays an exception: nothing was replaced
            newer[old["id"]] = learning_id
            applied.corrected += 1
        run(MARK_APPLIED, id=f["id"], run_id=run_id)
    return applied


# --- revise_learning ------------------------------------------------------------

RECEIVED_IN = """
MATCH (l:Learning)-[:INJECTED_AT]->(e:SessionEvent)
WHERE l.id IN $ids AND e.session_id = $session_id
RETURN count(e) > 0 AS received
"""

DISMISSED_BEFORE = """
MATCH (:User {user_id: $user})-[:GAVE]->(f:Feedback {answer: 'cancel'})
      -[:ABOUT]->(:Learning {id: $id})
RETURN count(f) > 0 AS dismissed
"""

STATED_WHEN = """
MATCH (l:Learning {id: $id})-[x:EVIDENCED_BY]->(e:SessionEvent)
WHERE x.role = 'user'
RETURN min(e.timestamp) AS at
"""

# The form's own events, captured by the hook on Elicitation and
# ElicitationResult, newest after the call.
FORM_EVENT = """
MATCH (call:SessionEvent {event_id: $call})
MATCH (:Session {session_id: call.session_id})-[:HAS_EVENT]->(e:SessionEvent)
WHERE e.event_name = $name AND e.timestamp >= call.timestamp
RETURN e.event_id AS event_id ORDER BY e.timestamp DESC LIMIT 1
"""


def form_schema(project: str, statement: str | None, valid_from: str | None) -> dict:
    """The read-back form: one choice settles the verdict and its reach,
    and the agent's restatement and date are defaults the person edits."""
    properties = {
        "applies_to": {
            "type": "string", "title": "Apply the change to",
            "oneOf": [
                {"const": "project", "title": f"Everyone on {project}"},
                {"const": "task", "title": "This session only"},
                {"const": "none", "title": "Leave the rule as it is"},
            ],
        },
    }
    if statement is not None:
        properties["statement"] = {"type": "string", "title": "New rule",
                                   "default": statement}
        properties["valid_from"] = {"type": "string", "format": "date",
                                    "title": "In effect from", "default": valid_from or ""}
    return {"type": "object", "properties": properties, "required": ["applies_to"]}


def form_message(learning: dict, verdict: str, stated_at) -> str:
    """Written from the stored learning, so the agent that was just
    corrected does not word the case for the old rule."""
    people = " and ".join(learning.get("people") or []) or "another person"
    when = ""
    native = stated_at.to_native() if hasattr(stated_at, "to_native") else stated_at
    if native is not None and hasattr(native, "strftime"):
        when = f" in {native.strftime('%B %Y')}"
    change = "changes" if verdict == "correct" else "retracts"
    return (f"This {change} a rule that {people} stated{when}: "
            f"“{learning.get('statement')}” Choose who the change applies to.")


@dataclass
class Outcome:
    text: str
    item: Item | None = None


def _done(learning: dict, item: Item) -> str:
    name = f"#{learning.get('display_id')}"
    if learning.get("page") and item.requested:
        head = (f"{name} rests on the wiki page {learning['page']}, so it stays until the page's "
                f"owner, {learning.get('page_owner')}, decides. ")
        if item.applies_to == "open":
            return (f"{head}What your user said is stored beside it, and the next sync of the wiki "
                    f"asks the owner. Tell your user. Work with “{item.statement}” here.")
        return (f"{head}Your user's change counts for this session only. If they said what holds "
                "instead, call this again with verdict correct and that as the statement.")
    if item.status == "dismissed":
        return (f"The person kept {name} as it is. Work with: “{learning.get('statement')}”")
    if item.status == "exception" and item.applies_to == "open":
        return (f"{name} stays as the other person's statement, and what your user said is "
                f"stored beside it for the whole project. Later work gets both and follows "
                f"the later one. Work with “{item.statement}”")
    if item.status == "exception":
        rule = f" Work with “{item.statement}” here." if item.statement else ""
        instead = ("" if item.requested != "retract" or item.answer == "accept" else
                   " It rests on another person's words. If your user said what holds "
                   "instead, call this again with verdict correct and that as the statement, "
                   "so that later work gets it.")
        return (f"{name} stays as it is. Your user's change counts for this session only, and "
                f"later sessions and runs still follow {name}: tell them.{rule}{instead}")
    if item.verdict == "confirm":
        return f"Confirmation of {name} recorded."
    if item.verdict == "retract":
        return f"Retraction of {name} recorded. Do not apply it."
    if item.verdict == "separate":
        return (f"Recorded: {name} means something else than the learning it was merged "
                f"into. The memory layer serves {name} again after this turn: "
                f"“{learning.get('statement')}”")
    if item.verdict == "exception":
        return f"Exception to {name} recorded for this session only; {name} stays as it is."
    since = f" from {item.valid_from}" if item.valid_from else ""
    return (f"Correction of {name} recorded. Work with the corrected rule{since}: "
            f"“{item.statement}” The memory layer stores it as a new version after "
            f"this turn, and tells the people who relied on {name}.")


def _in_instructions(run, project: str, item: Item, name: str) -> str:
    """What the agent tells the person when published instructions rest on
    the learning they just changed."""
    import tasks

    if item.status == "dismissed" or item.verdict in ("confirm", "separate"):
        return ""
    titles = [f"{row['title']} (version {row['version']})"
              for row in run(tasks.FOR_PROJECT, project=project)
              if name.lstrip("#") in tasks.text_of.citations(row["instructions"])]
    if not titles:
        return ""
    after = ("Runs still follow that line."
             if item.status == "exception" and item.applies_to != "open" else
             "Runs are told about the change, and the next maintenance pass proposes new "
             "instructions, which a person approves.")
    return f" The instructions of {' and '.join(titles)} rest on {name}. {after}"


async def revise(run, write, *, user: str, project: str, ref: str, verdict: str,
                 statement: str | None = None, valid_from: str | None = None,
                 reason: str | None = None, tool_use_id: str | None = None,
                 elicit=None) -> Outcome:
    """What ``revise_learning`` does, apart from the MCP plumbing.

    ``write(fn, *args)`` runs ``fn(tx, *args)`` in a write transaction, and
    ``elicit(message, schema)`` returns ``(action, content)`` or raises when
    the client cannot show a form; None means no form can be shown.
    """
    verdict = (verdict or "").strip().lower()
    if verdict not in VERDICTS:
        return Outcome(f"verdict must be one of {', '.join(VERDICTS)}.")
    statement = _statement(statement)
    if verdict == "correct" and (not statement or len(statement.split()) < MIN_WORDS):
        return Outcome("A correction needs the corrected statement in one sentence.")
    if valid_from:
        valid_from = _date(valid_from)
        if valid_from is None:
            return Outcome("valid_from must be a date such as 2026-07-01.")
    if reason and reason.lower() not in REASONS:
        return Outcome("reason must be outdated or mistaken.")
    found = serving.resolve(run, ref, project, user)
    if not found:
        return Outcome(f"No learning {ref} in project {project}. Nothing changed.")
    learning = target(run, found["id"])
    name = f"#{learning.get('display_id')}"
    ids = [learning["id"]]
    if learning["status"] == "merged":
        into = run(serving.SURVIVORS, ids=ids)
        ids += [row["survivor"] for row in into]
        if verdict != "separate" and into:
            learning = target(run, into[0]["survivor"])
            name = f"#{learning.get('display_id')}"
    elif verdict == "separate":
        return Outcome(f"{name} was not merged into another learning. Pass the id of the "
                       "merged one. Nothing changed.")
    if intended(verdict, statement, learning) != verdict:
        verdict, reason = "correct", reason or "mistaken"
    if verdict == "correct":
        learning = successor(run, learning)
        name = f"#{learning.get('display_id')}"
    if verdict != "separate" and learning["status"] not in serving.SERVED:
        return Outcome(f"{name} is {learning['status']} and no longer served. Nothing changed.")
    try:
        who = presence.caller(run, user, "revise_learning", tool_use_id)
    except presence.Refused as exc:
        return Outcome(f"{exc} Nothing changed.")
    if who.unattended or presence.agent_wrote(run, user, who.prompt):
        return Outcome("Nothing shows that a person said this about the learning. "
                       "Nothing changed.")
    own = learning["scope"] == "user"
    if own and learning.get("user_id") != user:
        return Outcome(f"{name} is another person's preference. Nothing changed.")
    if not own and not run(RECEIVED_IN, ids=ids, session_id=who.session_id)[0]["received"]:
        return Outcome(f"{name} was not delivered to this session. Only a learning the "
                       "session received can be revised here. Nothing changed.")
    item = Item(learning=learning["id"], verdict=verdict, user=user,
                session_id=who.session_id, project=learning.get("project_id"), source="tool",
                status="accepted", from_event=who.prompt["event_id"],
                statement=statement if verdict == "correct" else None,
                valid_from=valid_from if verdict == "correct" else None,
                reason=(reason or "").lower() or None, applies_to="project")
    if verdict == "exception":
        item.status, item.applies_to = "exception", "task"
    elif verdict in ("correct", "retract") and policy(learning, user) == "beside":
        item.unsettled(verdict)
    elif verdict in ("correct", "retract") and policy(learning, user) == "ask":
        if run(DISMISSED_BEFORE, user=user, id=learning["id"])[0]["dismissed"]:
            item.unsettled(verdict)
        elif elicit is None:
            item.unsettled(verdict)
        else:
            stated_at = run(STATED_WHEN, id=learning["id"])[0]["at"]
            try:
                action, content = await elicit(
                    form_message(learning, verdict, stated_at),
                    form_schema(project, statement if verdict == "correct" else None,
                                valid_from))
            except Exception as exc:
                import sys

                print(f"[memory] the form could not be shown: {exc!r}", file=sys.stderr)
                action, content = None, None
            content = content or {}
            read_back = run(FORM_EVENT, call=who.event_id, name="Elicitation")
            answered = run(FORM_EVENT, call=who.event_id, name="ElicitationResult")
            item.read_back = read_back[0]["event_id"] if read_back else None
            item.answered = answered[0]["event_id"] if answered else None
            item.answer = action
            choice = content.get("applies_to")
            if action == "accept" and choice == "project":
                if verdict == "correct":
                    item.statement = _statement(str(content.get("statement") or statement))
                    item.valid_from = _date(content.get("valid_from")) or valid_from
            elif action == "accept" and choice == "none":
                item.status = "dismissed"
            elif action == "decline":
                item.status = "dismissed"
            elif action == "accept":  # this session only
                item.status, item.requested, item.verdict = "exception", verdict, "exception"
                item.applies_to = "task"
            else:  # a dismissed form, or no form at all
                item.unsettled(verdict)
    write(record, item)
    return Outcome(_done(learning, item) + _in_instructions(run, project, item, name), item)
