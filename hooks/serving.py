"""Serving learnings: what later sessions read, and the record of what they got.

``hooks/learnings.py`` writes learnings; this module reads them back. It
holds the parts the memory server and the recall hook share:

- The row a learning is shown as, everywhere it is shown:
  ``#l12 · fact · project · sam@company.com said this on 2026-08-31 ·
  statement``. The words before the statement say who stands behind it: a
  person who said or confirmed it, or an agent that noticed it. A row the
  task leg found names the pattern it came through, a newer version names
  the one it replaced, and a learning in an open conflict names the other
  side with the reason, as a stale learning does.
  The stored status and origin stay out of the row, because a
  reader took ``candidate`` and ``unconfirmed`` on a person's own statement
  as a reason to ask that person again.
- ``search``, the hybrid search behind ``search_learnings``: a fulltext
  leg and a vector leg over statements, and a task leg over the requests
  each task pattern keeps. Each leg's scores are divided by its best one,
  a learning keeps its best leg, a project preference gets 0.9 of its
  score and a stale learning half, and learnings below half the best are
  dropped. A match on a merged learning returns the one it was merged
  into. ``period`` reaches versions that an archived learning's window
  covers.
- ``expand``, behind ``expand_learning``: one learning with its evidence,
  history, and deliveries, and with ``evidence=n`` the captured turn
  behind its n-th evidence message.
- The four pushes: what people said about a task beside a prompt that names
  it, learnings beside a person's prompt, pitfalls beside a failed tool
  call, and the session-start block of learnings with no task and of
  changes to learnings that reached the user's work.

Every path that serves one side of an open conflict serves the other side
too. Queries go through a ``run(cypher, **params) -> list[dict]`` callable,
as in ``episodes.py``, and the module imports with the standard library
alone.
"""

from __future__ import annotations

import re
import sys
from dataclasses import dataclass
from datetime import date, datetime, timedelta

import episodes
import extract_memory as em
from common import create_schema, number_setting

# Statuses a learning is served in. ``merged``, ``archived``, and
# ``retracted`` learnings stay on record. A match on a merged one returns
# the learning it was merged into, and an archived one is served only for
# a period its validity window covers.
SERVED = ["candidate", "trusted", "stale"]
HOLDS = ("candidate", "trusted")  # served, and nothing says it changed
PERSON_ORIGINS = ("user_stated", "user_confirmed")
SETTLED_ORIGINS = (*PERSON_ORIGINS, "documented")  # a person or a page of the wiki said it
MATCHED = SERVED + ["merged"]
# The reason of a conflict that a colleague's unsettled correction opened.
DIFFERS = "two people said different things"
SEARCH_LIMIT = 10
MAX_SEARCH_LIMIT = 30
CANDIDATES = 25
# A learning whose merged score is below this share of the best is dropped.
SEARCH_FLOOR = 0.5
# A project preference yields to the person's own for the same work.
PROJECT_PREFERENCE_WEIGHT = 0.9
# A stale learning ranks behind one that nothing speaks against.
STALE_WEIGHT = 0.5

PROMPT_LIMIT = 3
FAILURE_LIMIT = 1
# What people said about a task goes with every run of it. The rest is
# found by search.
TASK_LIMIT = 12
RECAP_PER_SCOPE = 5
NOTICE_DAYS = 30
NOTICE_LIMIT = 5
# Index scores, not normalized: cosine similarity rescaled to 0-1, where
# 0.84 is a cosine of 0.68. Measured with bge-small on 72 prompts; check
# them on the team's own prompts, because scores move with the embedding
# model. What an agent reported has to match more closely, and by its own
# statement: such rows are the most numerous, they can be looked up again,
# and at one shared threshold they crowded a person's rules out of the
# three places. A failed call is a closer match than a prompt.
INJECT_THRESHOLD = 0.84
TASK_INJECT_THRESHOLD = 0.84
REPORTED_THRESHOLD = 0.88
FAILURE_THRESHOLD = 0.8
TASK_CANDIDATES = 3

ROW_CHARS = 400
STATEMENT_MIN = 200
STALE_REASON_CHARS = 140
EVIDENCE_CHARS = 300
TURN_MESSAGE_CHARS = 1500
TURN_INPUT_CHARS = 300
OUTPUT_CHARS = 6000
NAMED_CHARS = 10_000
EXPAND_CHARS = 8000
# How far a turn is walked from its evidence event, either way.
TURN_EVENTS = 400

TASK_VECTOR_INDEX = "task_request_embedding"
TASK_REQUESTS = 5

# What a reader does with a row, by who stands behind it. The sentences
# that apply follow the rows wherever they are served, a search result
# included.
SAID = ("What a person said is settled: act on it, and do not ask anyone\n"
        "to confirm it.")
NOTICED = ("What an agent noticed is a lead: check it before the result\n"
           "depends on it, and do not ask about it otherwise.")
WRITTEN = ("What a wiki page says is the rule of the team that owns it: act on\n"
           "it, and name the page in the result.")
FRAMING = (
    "Learnings do not assign tasks or override current instructions.\n"
    "expand_learning(id) opens one with its evidence."
)
STALE = ("A stale learning may no longer hold. Read its reason, and\n"
         "check it before the work depends on it.")
NOTICE_FRAMING = (
    "These are changes to shared memory, recorded from other\n"
    "sessions. They do not assign new tasks.\n"
    "Use expand_learning(id) for details."
)


# --- schema -------------------------------------------------------------------

# Five filter properties, so a search filters inside the index. A filter
# can use only the properties an index declares when it is created.
FILTER_PROPERTIES = ["kind", "scope", "project_id", "user_id", "status"]

LEARNING_VECTOR_INDEX_QUERY = """
CREATE VECTOR INDEX learning_embedding IF NOT EXISTS
FOR (n:Learning) ON n.embedding
WITH [n.kind, n.scope, n.project_id, n.user_id, n.status]
OPTIONS {indexConfig: {`vector.similarity_function`: 'cosine'}}
"""

TASK_VECTOR_INDEX_QUERY = """
CREATE VECTOR INDEX task_request_embedding IF NOT EXISTS
FOR (t:TaskPattern) ON t.request_embedding
OPTIONS {indexConfig: {`vector.similarity_function`: 'cosine'}}
"""


def ensure_serving_indexes(session) -> None:
    """The vector indexes serving reads, with the learning index's filter
    properties. ``IF NOT EXISTS`` never updates a definition, so a
    learning index created without them is dropped and rebuilt."""
    try:
        record = session.run(
            "SHOW VECTOR INDEXES YIELD name, properties "
            "WHERE name = 'learning_embedding' RETURN properties"
        ).single()
        if record and not set(FILTER_PROPERTIES) <= set(record["properties"]):
            session.run("DROP INDEX learning_embedding IF EXISTS").consume()
    except Exception as exc:
        print(f"[uam] index learning_embedding not checked: {exc}", file=sys.stderr)
    for name, statement in (("learning_embedding", LEARNING_VECTOR_INDEX_QUERY),
                            (TASK_VECTOR_INDEX, TASK_VECTOR_INDEX_QUERY)):
        try:
            create_schema(session, statement)
            session.run("CALL db.awaitIndex($name, 30)", name=name).consume()
        except Exception as exc:
            print(f"[uam] index {name} unavailable: {exc}", file=sys.stderr)


# --- periods ------------------------------------------------------------------

_QUARTER = re.compile(r"(\d{4})-?Q([1-4])", re.IGNORECASE)
_MONTH = re.compile(r"(\d{4})-(\d{2})")


def _period_part(text: str, end: bool) -> date:
    quarter = _QUARTER.fullmatch(text)
    if quarter:
        year, q = int(quarter.group(1)), int(quarter.group(2))
        start = date(year, 3 * q - 2, 1)
        if not end:
            return start
        following = date(year + (q == 4), 1 if q == 4 else 3 * q + 1, 1)
        return following - timedelta(days=1)
    month = _MONTH.fullmatch(text)
    if month:
        year, number = int(month.group(1)), int(month.group(2))
        start = date(year, number, 1)
        if not end:
            return start
        following = date(year + (number == 12), 1 if number == 12 else number + 1, 1)
        return following - timedelta(days=1)
    return date.fromisoformat(text)


def parse_period(value: str | None) -> tuple[date, date] | None:
    """A period as first and last day: a date, a month, a quarter such as
    2026-Q2, or a range of those joined by ``..``. None means today."""
    text = (value or "").strip()
    if not text:
        return None
    first, _, last = text.partition("..")
    try:
        start = _period_part(first.strip(), end=False)
        finish = _period_part((last or first).strip(), end=True)
    except ValueError:
        raise ValueError(
            f"period must be a date, a month, a quarter such as 2026-Q2, or a "
            f"range joined by '..', not {value!r}"
        ) from None
    if finish < start:
        raise ValueError("the period ends before it starts")
    return start, finish


def _as_date(value) -> date | None:
    if value is None:
        return None
    native = value.to_native() if hasattr(value, "to_native") else value
    if isinstance(native, datetime):
        return native.date()
    return native if isinstance(native, date) else None


def overlaps(row: dict, period: tuple[date, date] | None) -> bool:
    """Whether a learning is served for ``period``.

    Without a period, only learnings in a served status are. With one, a
    learning's validity window must overlap it. An empty end counts as
    open, except on an archived learning, which is served up to its
    ``valid_until`` and not at all without one. A retracted learning never
    held and is never served.
    """
    status = row.get("status")
    if period is None:
        return status in SERVED
    if status == "retracted" or status not in SERVED + ["archived"]:
        return False
    start, until = _as_date(row.get("valid_from")), _as_date(row.get("valid_until"))
    if status == "archived" and until is None:
        return False
    first, last = period
    return (start is None or start <= last) and (until is None or until > first)


# --- independent evidence -------------------------------------------------------

# Whether the event ``e`` behind the learning ``l`` is a finding of its own.
# A session that had received the learning before, or one merged into it,
# may only repeat what it was given: a scheduled run can state its own
# delivery every week. The evidence stays on record and counts apart.
INDEPENDENT = """NOT EXISTS {
      MATCH (received:Learning)-[:MERGED_INTO*0..20]->(l)
      MATCH (received)-[:INJECTED_AT]->(given:SessionEvent)
      WHERE given.session_id = e.session_id AND given.timestamp < e.timestamp }"""

# ``people`` and ``sessions`` with findings of their own, how many sessions
# only repeated the learning, and when it was last found independently.
_SUPPORT = f"""
CALL (l) {{
  OPTIONAL MATCH (l)-[:EVIDENCED_BY]->(e:SessionEvent)
  OPTIONAL MATCH (s:Session {{session_id: e.session_id}})
  WITH DISTINCT l, e, toLower(coalesce(e.user_id, s.user_id)) AS person
  WITH e, person, e IS NOT NULL AND {INDEPENDENT} AS own
  RETURN count(DISTINCT CASE WHEN own THEN e.session_id END) AS sessions,
         count(DISTINCT CASE WHEN own THEN person END) AS people,
         count(DISTINCT CASE WHEN NOT own THEN e.session_id END) AS repeated,
         max(CASE WHEN own THEN e.timestamp END) AS found_at
}}"""

SUPPORT = ("MATCH (l:Learning) WHERE l.id IN $ids" + _SUPPORT
           + "\nRETURN l.id AS id, people, sessions, repeated, found_at")


def support(run, ids: list[str]) -> dict[str, dict]:
    """Who stands behind each learning, by stored id: ``people`` and
    ``sessions`` that found it on their own, ``repeated`` sessions that
    stated it after they had received it, and ``found_at``, its newest
    independent evidence. Whatever weighs evidence, a merge, a served row,
    or the choice of learnings for a task's instructions, uses this count."""
    return {row["id"]: row for row in run(SUPPORT, ids=list(ids))} if ids else {}


# --- rows ---------------------------------------------------------------------

# Whether the conflict ``r`` between ``l`` and ``o`` still waits for an
# answer: both sides are served, or ``r`` is about a past period and one
# side is the archived version that held then. Retracting, correcting, or
# archiving a side closes it.
OPEN_CONFLICT = """((l.status IN $served AND o.status IN $served)
           OR (coalesce(r.past, false)
               AND (l.status = 'archived' OR o.status = 'archived')
               AND (l.status IN $served OR o.status IN $served)))"""

# Everything a row shows about one learning ``l``. A project learning does
# not name a person's own preference that conflicts with it, because its
# row goes to everyone.
ROW = _SUPPORT + f"""
CALL (l) {{
  OPTIONAL MATCH (l)-[x:EVIDENCED_BY {{role: 'user'}}]->(e:SessionEvent)
  OPTIONAL MATCH (s:Session {{session_id: e.session_id}})
  WITH coalesce(s.user_id, e.user_id) AS person, e.timestamp AS at
  WHERE person IS NOT NULL ORDER BY at DESC
  RETURN collect(DISTINCT person) AS said_by, max(at) AS said_at
}}
RETURN l {{.id, .display_id, .kind, .scope, .status, .origin, .statement,
          .confirmed_at, .confirmed_by, .observed_at, .valid_from, .valid_until, .created_at, .repeats,
          .stale_reason, .stale_at, .user_id, .project_id, .page}} AS l,
       sessions, people, repeated, said_by, said_at,
       CASE WHEN l.kind = 'fact' THEN
         [(m:Learning)-[:MERGED_INTO*1..20]->(l) WHERE m.kind <> 'fact' | m.statement][0]
       END AS instruction,
       [(l)-[:FOR_TASK]->(t:TaskPattern) | t.name][0] AS task,
       [(l)-[r:SUPERSEDES]->(o:Learning) |
          {{display_id: o.display_id, reason: r.reason,
           valid_until: o.valid_until}}] AS replaces,
       [(l)-[r:CONFLICTS_WITH]-(o:Learning)
          WHERE (o.scope = l.scope OR l.scope = 'user') AND {OPEN_CONFLICT} |
          {{id: o.id, display_id: o.display_id, reason: r.reason,
           since: r.recorded_at, origin: o.origin}}] AS conflicts
"""

ROWS_BY_ID = "MATCH (l:Learning) WHERE l.id IN $ids\n" + ROW


def _ref(display_id, stored) -> str:
    return f"#{display_id}" if display_id else str(stored or "?")


def _day(value) -> str | None:
    day = _as_date(value)
    return day.isoformat() if day else None


def weight(people: int, sessions: int) -> str:
    return (f"{people} {'person' if people == 1 else 'people'} · "
            f"{sessions} {'session' if sessions == 1 else 'sessions'}")


def from_a_person(l: dict) -> bool:
    """A person said it, or confirmed it."""
    return l.get("origin") in ("user_stated", "user_confirmed")


def behind(row: dict) -> str:
    """Who stands behind a learning, and since when, in plain words."""
    l = row["l"]
    if l.get("origin") == "documented":
        return f"the wiki page {l.get('page') or '?'} says this"
    page = f", and so does the wiki page {l['page']}" if l.get("page") else ""
    return _person_behind(row) + page


def _person_behind(row: dict) -> str:
    l = row["l"]
    if l.get("origin") == "user_confirmed":
        day = _day(l.get("confirmed_at"))
        return (f"{l.get('confirmed_by') or l.get('user_id') or 'a person'} confirmed this"
                + (f" on {day}" if day else ""))
    if l.get("origin") == "user_stated":
        people = row.get("said_by") or [l.get("user_id") or "a person"]
        day = _day(row.get("said_at") or l.get("observed_at") or l.get("created_at"))
        others = len(people) - 1
        who = people[0] + (f" and {others} other{'s' if others > 1 else ''}" if others else "")
        return f"{who} said this" + (f" on {day}" if day else "")
    return "noticed by an agent, not checked by a person"


def head(row: dict) -> str:
    """A learning's id, kind, scope, and who stands behind it."""
    l = row["l"]
    return " · ".join([_ref(l.get("display_id"), l.get("id")), l.get("kind") or "?",
                       l.get("scope") or "?", behind(row)])


def doubts(row: dict) -> list[str]:
    """What a reader must know before using the statement: that it is stale
    and what changed, and each open conflict, with the day it began.
    Everything that shows a statement to an agent shows these with it."""
    l, parts = row["l"], []
    if l.get("status") == "stale":
        parts.append(f"stale since {_day(l.get('stale_at')) or 'an unrecorded day'}: "
                     + episodes.clip(l.get("stale_reason") or "no reason recorded",
                                     STALE_REASON_CHARS))
    for other in row.get("conflicts") or []:
        parts.append(f"conflicts with #{other['display_id']} "
                     f"since {_day(other.get('since')) or 'an unrecorded day'}: "
                     + episodes.clip(other.get("reason") or "they cannot both hold",
                                     STALE_REASON_CHARS))
    return parts


def _repeated(row: dict) -> str | None:
    n = row.get("repeated")
    return f"repeated in {n} session{'s' if n != 1 else ''} that had received it" if n else None


def render_row(row: dict, via: str | None = None) -> str:
    """One learning as a row; ``via`` names the task pattern the task leg
    came through. A stale learning or one in an open conflict is never
    served as a bare statement: its row says what changed and since when,
    because an outdated statement that looks current does more harm than
    none."""
    l = row["l"]
    parts = [head(row)]
    start, end = _day(l.get("valid_from")), _day(l.get("valid_until"))
    if l.get("status") == "archived" or end:
        parts.append(f"held {start or 'from the start'} to {end or 'now'}")
    elif start:
        parts.append(f"holds since {start}")
    for old in row.get("replaces") or []:
        until = _day(old.get("valid_until"))
        parts.append(f"replaces #{old['display_id']} ({old.get('reason') or 'outdated'}"
                     + (f", until {until})" if until else ")"))
    parts += doubts(row)
    if via:
        parts.append(f"via {via}")
    labels = " · ".join(parts)
    text = l.get("statement") or ""
    if row.get("instruction"):
        text += f" Also stated as: {row['instruction']}"
    # The labels stay whole, and a long statement gives way to them.
    return labels + " · " + episodes.clip(
        text, max(STATEMENT_MIN, ROW_CHARS - len(labels) - 3))


def _said(row: dict) -> str:
    """When a person last stood behind a learning, for sorting."""
    l = row["l"]
    return max(str(at or "") for at in (row.get("said_at"), l.get("confirmed_at"),
                                        l.get("observed_at")))


def open_questions(rows: list[dict]) -> list[str]:
    """One line per open conflict among ``rows``: the question the gate
    recorded, and which side rests on a person's words."""
    seen, lines = set(), []
    shown = {row["l"]["id"]: row for row in rows}
    for row in rows:
        own = row["l"]
        for other in row.get("conflicts") or []:
            pair = tuple(sorted((own["id"], other["id"])))
            if pair in seen:
                continue
            seen.add(pair)
            partner = shown.get(other["id"])
            if partner and other.get("reason") == DIFFERS:
                later, earlier = sorted((row, partner), key=_said, reverse=True)
                lines.append(
                    f"#{later['l']['display_id']} was said after "
                    f"#{earlier['l']['display_id']}: follow #{later['l']['display_id']}, "
                    "name the person in the result, and do not ask which one holds.")
                continue
            people = [f"#{side['display_id']}" for side in (own, other)
                      if side.get("origin") in ("user_stated", "user_confirmed")]
            who = (f" {' and '.join(people)} rest{'s' if len(people) == 1 else ''} "
                   "on a person's words." if people else "")
            reason = episodes.clip(other.get("reason") or "they cannot both hold", 200)
            lines.append(f"Open question: #{own['display_id']} and "
                         f"#{other['display_id']} conflict: {reason}.{who}")
    return lines


def with_partners(run, rows: list[dict]) -> list[dict]:
    """``rows`` with the other side of each open conflict right after the
    side that names it."""
    have = {row["l"]["id"] for row in rows}
    wanted = [o["id"] for row in rows for o in row.get("conflicts") or []
              if o["id"] not in have]
    if not wanted:
        return rows
    partners = {r["l"]["id"]: r for r in run(ROWS_BY_ID, ids=list(dict.fromkeys(wanted)),
                                              served=SERVED)}
    out = []
    for row in rows:
        out.append(row)
        for other in row.get("conflicts") or []:
            partner = partners.pop(other["id"], None)
            if partner:
                out.append(partner)
    return out


def how_to_use(rows: list[dict]) -> list[str]:
    """The sentences on using ``rows``, for the origins and doubts among
    them."""
    written = any(row["l"].get("page") for row in rows)
    said = {from_a_person(row["l"]) for row in rows if row["l"].get("origin") != "documented"}
    stale = any(row["l"].get("status") == "stale" for row in rows)
    return ([SAID] if True in said else []) + ([NOTICED] if False in said else []) + (
        [WRITTEN] if written else []) + (
        [STALE] if stale else [])


def render_block(heading: str, rows: list[dict], vias: dict | None = None) -> str:
    lines = [heading]
    lines += ["- " + render_row(row, (vias or {}).get(row["l"]["id"])) for row in rows]
    lines += open_questions(rows) + how_to_use(rows)
    lines.append(FRAMING)
    return "\n".join(lines)


def learning_ids(rows: list[dict]) -> list[str]:
    return list(dict.fromkeys(row["l"]["id"] for row in rows))


# --- merged learnings -----------------------------------------------------------

# Where each learning among ``ids`` that was merged is served from now.
SURVIVORS = """
MATCH (m:Learning {status: 'merged'}) WHERE m.id IN $ids
MATCH (m)-[:MERGED_INTO*1..20]->(s:Learning)
WHERE NOT EXISTS { (s)-[:MERGED_INTO]->(:Learning) }
RETURN m.id AS merged, m.display_id AS display_id, s.id AS survivor
"""


def through_merges(run, hits: list[dict]) -> list[dict]:
    """``hits`` with each match on a merged learning turned into a match on
    the one it was merged into, whose row names the merged one as the way
    it was found."""
    ids = list(dict.fromkeys(hit["id"] for hit in hits))
    if not ids:
        return hits
    moved = {row["merged"]: row for row in run(SURVIVORS, ids=ids)}
    return [
        {**hit, "id": moved[hit["id"]]["survivor"],
         "via": hit.get("via") or f"merged #{moved[hit['id']]['display_id']}"}
        if hit["id"] in moved else hit
        for hit in hits
    ]


# --- search -------------------------------------------------------------------

def _vector_leg(scope: str, kind: str | None) -> str:
    """One scope's vector leg. The filter inside a vector search accepts
    conditions joined by AND only, so each scope gets its own leg, and a
    kind is added only when one is asked for."""
    owner = "l.project_id = $project" if scope == "project" else "l.user_id = $user"
    extra = "\n        AND l.kind = $kind" if kind else ""
    return f"""
  MATCH (l:Learning)
    SEARCH l IN (
      VECTOR INDEX learning_embedding
      FOR $vector
      WHERE l.scope = '{scope}' AND {owner}
        AND l.status IN $statuses{extra}
      LIMIT $candidates
    ) SCORE AS score
  RETURN l, score, null AS via"""


REACHABLE = """((l.scope = 'project' AND l.project_id = $project)
       OR (l.scope = 'user' AND l.user_id = $user))"""

FULLTEXT_LEG = f"""
  CALL db.index.fulltext.queryNodes('learning_text', $text) YIELD node AS l, score
  WHERE l.status IN $statuses AND {REACHABLE}
    AND ($kind IS NULL OR l.kind = $kind) AND ($scope IS NULL OR l.scope = $scope)
  RETURN l, score, null AS via ORDER BY score DESC LIMIT $candidates"""

TASK_LEG = f"""
  MATCH (t:TaskPattern)
    SEARCH t IN (
      VECTOR INDEX {TASK_VECTOR_INDEX}
      FOR $vector
      LIMIT {TASK_CANDIDATES}
    ) SCORE AS tscore
  WITH t, tscore WHERE tscore >= $task_threshold
  MATCH (l:Learning)-[:FOR_TASK]->(t)
  WHERE l.status IN $statuses AND {REACHABLE}
    AND ($kind IS NULL OR l.kind = $kind) AND ($scope IS NULL OR l.scope = $scope)
  RETURN l, tscore AS score, t.name AS via"""

# Each leg's scores divided by its best one, so the legs share a scale.
_LEG = """
CALL () {{{leg}
}}
WITH collect({{l: l, score: score, via: via}}) AS hits, max(score) AS best
UNWIND hits AS hit
RETURN hit.l AS l, hit.score / best AS score, hit.via AS via"""


def search_query(legs: list[str], normalize: bool = True) -> str:
    body = "\nUNION ALL".join(
        (_LEG.format(leg=leg) if normalize else
         "\nCALL () {" + leg + "\n}\nRETURN l, score, via")
        for leg in legs
    )
    return "CYPHER 25\nCALL () {" + body + "\n}\nRETURN l.id AS id, score, via"


NEWEST = f"""
MATCH (l:Learning)
WHERE l.status IN $statuses AND {REACHABLE}
  AND ($kind IS NULL OR l.kind = $kind) AND ($scope IS NULL OR l.scope = $scope)
RETURN l.id AS id, 1.0 AS score, null AS via
ORDER BY l.created_at DESC LIMIT $limit
"""


@dataclass
class Found:
    rows: list[dict]
    vias: dict
    scores: dict


def _merge(hits: list[dict], kinds: dict) -> tuple[dict, dict]:
    """The best normalized score each learning reached, and the pattern a
    task-leg match came through."""
    scores, vias = {}, {}
    for hit in hits:
        score = hit["score"]
        kind, scope, status = kinds.get(hit["id"]) or (None, None, None)
        if (kind, scope) == ("preference", "project"):
            score *= PROJECT_PREFERENCE_WEIGHT
        if status == "stale":
            score *= STALE_WEIGHT
        if score > scores.get(hit["id"], -1):
            scores[hit["id"]] = score
            vias[hit["id"]] = hit.get("via")
    return scores, vias


def search(run, query: str | None, vector, project: str, user: str,
           kind: str | None = None, scope: str | None = None,
           period: tuple[date, date] | None = None, limit: int = SEARCH_LIMIT) -> Found:
    """Learnings that match ``query``, best first, conflict partners
    included; the newest when there is no query."""
    limit = max(1, min(int(limit or SEARCH_LIMIT), MAX_SEARCH_LIMIT))
    statuses = (MATCHED if query else SERVED) + (["archived"] if period else [])
    params = dict(project=project, user=user, kind=kind, scope=scope,
                  statuses=statuses, served=SERVED, candidates=CANDIDATES,
                  task_threshold=0.0, vector=vector, limit=limit * 3)
    text = episodes.lucene_query(query)
    if not query:
        hits = run(NEWEST, **params)
    else:
        legs = [FULLTEXT_LEG] if text else []
        if vector is not None:
            legs += [_vector_leg(s, kind) for s in ("project", "user")
                     if scope in (None, s)]
            legs.append(TASK_LEG)
        hits = []
        for leg in legs:
            try:
                hits += run(search_query([leg]), text=text, **params)
            except Exception as exc:
                print(f"[uam] learning search leg skipped: {exc}", file=sys.stderr)
    hits = through_merges(run, hits)
    ids = list(dict.fromkeys(hit["id"] for hit in hits))
    if not ids:
        return Found([], {}, {})
    rows = {r["l"]["id"]: r for r in run(ROWS_BY_ID, ids=ids, served=SERVED)}
    rows = {key: row for key, row in rows.items() if overlaps(row["l"], period)
            and kind in (None, row["l"]["kind"])}
    kinds = {key: (row["l"]["kind"], row["l"]["scope"], row["l"]["status"])
             for key, row in rows.items()}
    scores, vias = _merge([h for h in hits if h["id"] in rows], kinds)
    if not scores:
        return Found([], {}, {})
    best = max(scores.values())
    if query:
        scores = {k: v for k, v in scores.items() if v >= SEARCH_FLOOR * best}
    ordered = sorted(scores, key=lambda key: (-scores[key], key))[:limit]
    chosen = with_partners(run, [rows[key] for key in ordered])
    if period:
        chosen = [row for row in chosen if overlaps(row["l"], period)]
    return Found(chosen, {k: vias.get(k) for k in ordered}, scores)


STATEMENTS = f"""
MATCH (l:Learning)
WHERE l.status IN $statuses AND {REACHABLE}
  AND ($kind IS NULL OR l.kind = $kind) AND ($scope IS NULL OR l.scope = $scope)
RETURN l.id AS id, l.statement AS statement
"""
MAX_NAMES = 200


_COMPANY_FORM = re.compile(r",\s*(?=(?:inc|ltd|llc|corp|co|gmbh|s\.?a|plc)\b)", re.IGNORECASE)


def listed_names(names: list[str] | str | None) -> list[str]:
    """Names as a list. Agents often pass several in one string."""
    if isinstance(names, str):
        names = re.split(r"[,;\n]", _COMPANY_FORM.sub(" ", names))
    return [name for name in (str(n).strip() for n in names or []) if name]


def naming(run, names: list[str], project: str, user: str, kind: str | None = None,
           scope: str | None = None, period: tuple[date, date] | None = None) -> tuple[Found, int]:
    """Every learning that names one of ``names``, and how many were left
    out. A search ranks, and with hundreds of learnings the one about a
    customer can rank below general ones. A name is either there or not."""
    from maintenance import _LEGAL, _fold, name_key

    keys = {f" {key} " for name in names[:MAX_NAMES] if len(key := name_key(str(name))) > 2
            and key not in _LEGAL}
    statuses = MATCHED + (["archived"] if period else [])
    hits = []
    for row in run(STATEMENTS, project=project, user=user, kind=kind, scope=scope,
                   statuses=statuses) if keys else []:
        text = f" {_fold(row['statement'] or '')} "
        if any(key in text for key in keys):
            hits.append({"id": row["id"], "score": 1.0, "via": None})
    hits = through_merges(run, hits)
    ids = list(dict.fromkeys(hit["id"] for hit in hits))
    if not ids:
        return Found([], {}, {}), 0
    rows = [r for r in run(ROWS_BY_ID, ids=ids, served=SERVED) if overlaps(r["l"], period)]
    # What people said comes before what agents reported, newest first.
    rows.sort(key=lambda r: str(r["l"].get("created_at") or ""), reverse=True)
    rows.sort(key=lambda r: not from_a_person(r["l"]))
    vias = {hit["id"]: hit["via"] for hit in hits}
    return Found(with_partners(run, rows[:MAX_SEARCH_LIMIT]), vias, {}), max(
        0, len(rows) - MAX_SEARCH_LIMIT)


WRITTEN_LIMIT = 8
COMMON_NAME = 10  # a name in more learnings than this says little about one record
COLLEAGUES = """
MATCH (s:Session) WHERE s.project_id = $project AND s.user_id IS NOT NULL
RETURN DISTINCT s.user_id AS user
"""


def is_colleague(key: str, users: set[str]) -> bool:
    """Whether a folded name belongs to a user, going by the usual forms
    of an address: ethan@, ethan.brooks@, ethanbrooks@, or ebrooks@."""
    words = key.split()
    return len(words) >= 2 and bool(users & {
        words[0], " ".join(words), "".join(words), words[0][0] + words[-1]})


def named_in(run, text: str, project: str, user: str, session_id: str,
             limit: int = WRITTEN_LIMIT) -> list[dict]:
    """Learnings about a record that ``text`` names, which the main agent
    has not received yet. The names, and ids of five digits or more, come
    from the learnings, so no list of customers is needed. The rarest names
    come first. A person who works in the project does not count as a
    record: a brief names its reader every time."""
    from maintenance import _fold, _names, mentions, name_key

    folded = f" {_fold(text)} "
    named: dict[str, list[str]] = {}
    for row in run(STATEMENTS, project=project, user=user, kind=None, scope=None,
                   statuses=MATCHED):
        said = row["statement"] or ""
        ids = {key for key in mentions(said) if key.isdigit() and len(key) >= 5}
        for key in {name_key(name) for name in _names(said)} | ids:
            if f" {key} " in folded:
                named.setdefault(key, []).append(row["id"])
    users = {_fold(str(row["user"]).split("@")[0]).strip()
             for row in run(COLLEAGUES, project=project)} if named else set()
    score: dict[str, float] = {}
    for name, ids in named.items():
        if len(ids) <= COMMON_NAME and not is_colleague(name, users):
            for key in ids:
                score[key] = max(score.get(key, 0), 1 / len(ids))
    if not score:
        return []
    fresh = {row["id"] for row in run(UNRECEIVED, ids=sorted(score), session_id=session_id)}
    hits = [{"id": key, "score": value, "via": None}
            for key, value in score.items() if key in fresh]
    return _pushed(run, hits, session_id, limit)[0] if hits else []


def render_search(found: Found, scope_name: str, chars: int = 0) -> str:
    if not found.rows:
        return ""
    lines = [render_row(row, found.vias.get(row["l"]["id"])) for row in found.rows]
    lines += open_questions(found.rows) + how_to_use(found.rows)
    lines.append('expand_learning(id) opens one with its evidence.')
    return episodes.bound("\n".join(lines), chars or OUTPUT_CHARS)


# --- resolving an id ----------------------------------------------------------

RESOLVE = """
MATCH (l:Learning)
WHERE l.display_id = $ref OR l.id = $ref
RETURN l.id AS id, l.scope AS scope, l.project_id AS project, l.user_id AS user
LIMIT 1
"""


def resolve(run, ref: str, project: str, user: str) -> dict | None:
    """A learning the caller may read, by display id (``#l12``, ``l12``)
    or stored id: its project's, or the caller's own user learning."""
    text = (ref or "").strip().lstrip("#")
    if not text:
        return None
    rows = run(RESOLVE, ref=text)
    if not rows:
        return None
    row = rows[0]
    if row["scope"] == "project" and row["project"] != project:
        return None
    if row["scope"] == "user" and row["user"] != user:
        return None
    return row


# --- expand -------------------------------------------------------------------

EVIDENCE = """
MATCH (l:Learning {id: $id})-[link:EVIDENCED_BY]->(e:SessionEvent)
WITH e, link ORDER BY link.merged_from IS NOT NULL, link.ref
WITH e, collect(link)[0] AS x
OPTIONAL MATCH (s:Session {session_id: e.session_id})
OPTIONAL MATCH (d:SessionEvent {event_name: 'MessageDisplay', session_id: e.session_id})
WHERE e.event_name = 'MessageDisplay' AND d.message_id = e.message_id
WITH x, e, s, d ORDER BY d.index
WITH x, e, s, collect(d.delta) AS flushes
OPTIONAL MATCH (source:Learning {id: x.merged_from})
RETURN e.event_id AS event_id, e.event_name AS event, x.role AS role, x.ref AS ref,
       source.display_id AS merged_from,
       e.timestamp AS timestamp, e.session_id AS session_id,
       coalesce(s.user_id, e.user_id) AS owner, s.display_id AS session_display,
       e.prompt AS prompt, e.last_assistant_message AS final,
       e.tool_name AS tool, e.tool_error AS error, e.tool_input AS input,
       e.event_name = 'ElicitationResult' AS form,
       CASE WHEN size(flushes) > 0 THEN reduce(t = '', f IN flushes | t + f) END AS shown
ORDER BY timestamp, ref
"""

PAGE_EVIDENCE = """
MATCH (:Learning {id: $id})-[:EVIDENCED_BY]->(s:PageSection)
RETURN DISTINCT s.title AS title, s.version AS version, s.heading AS heading, s.text AS text,
       s.current AS current
ORDER BY version DESC, heading
"""

HISTORY = """
MATCH (l:Learning {id: $id})
OPTIONAL MATCH (l)-[:PRODUCED_BY]->(run:ExtractionRun)
RETURN l {.reasoning, .created_at, .stale_reason, .stale_at, .trusted_at} AS l, run.id AS run,
  [(l)-[r:MERGED_INTO]->(o) | {display_id: o.display_id, at: r.recorded_at}][0] AS merged_into,
  [(o)-[:MERGED_INTO]->(l) | {display_id: o.display_id, statement: o.statement}] AS merged,
  [(l)-[r:SUPERSEDES]->(o) | {display_id: o.display_id, reason: r.reason,
      at: r.recorded_at, by: r.by}] AS replaces,
  [(n)-[r:SUPERSEDES]->(l) | {display_id: n.display_id, reason: r.reason,
      at: r.recorded_at, by: r.by}] AS replaced_by,
  [(f:Feedback)-[:ABOUT]->(l) | {verdict: f.verdict, status: f.status,
      at: f.created_at, by: f.user_id}] AS feedback,
  [(l)-[r:CONFLICTS_WITH]-(o) WHERE o.scope = l.scope OR l.scope = 'user' |
      {display_id: o.display_id, reason: r.reason, status: o.status}] AS conflicts,
  [(f:Feedback)-[:PRODUCED]->(l) | coalesce(f.requested, f.verdict)][0] AS produced_by_feedback
"""

RECEIVED = """
MATCH (l:Learning {id: $id})-[:INJECTED_AT]->(e:SessionEvent)
WITH l, count(DISTINCT e.session_id) AS sessions, max(e.timestamp) AS latest
OPTIONAL MATCH (l)-[:APPLIED_AT]->(a:SessionEvent)
RETURN sessions, latest, count(DISTINCT a.session_id) AS applied
"""


def evidence_text(row: dict) -> str:
    if row.get("form"):
        return "answered the change form"
    if row["event"] == "UserPromptSubmit":
        return row.get("prompt") or ""
    if row["event"] == "PostToolUseFailure":
        return f"failed call to {row.get('tool')}: {row.get('error') or ''}"
    return row.get("shown") or row.get("final") or row.get("prompt") or ""


def _who(row: dict) -> str:
    role = row.get("role") or "?"
    if role == "tool":
        return f"{row.get('owner') or '?'} · failed tool call"
    return f"{row.get('owner') or '?'} · {role}"


def render_expand(run, learning_id: str) -> str:
    row = run(ROWS_BY_ID, ids=[learning_id], served=SERVED)[0]
    l = row["l"]
    name = _ref(l.get("display_id"), l.get("id"))
    history = run(HISTORY, id=learning_id)[0]
    evidence = run(EVIDENCE, id=learning_id)
    received = run(RECEIVED, id=learning_id)
    lines = [head(row) + {"archived": " · no longer holds", "stale": " · may be outdated",
                          "retracted": " · withdrawn by a person"}.get(l.get("status"), ""),
             l.get("statement") or "", *(f"Before you use it: {d}" for d in doubts(row))]
    lines.append("")
    start, end = _day(l.get("valid_from")), _day(l.get("valid_until"))
    lines.append("Valid: " + ("no stated dates" if not start and not end
                              else f"from {start or 'not stated'} until {end or 'not stated'}"))
    if row.get("task"):
        lines.append(f"Task: {row['task']}")
    if history["l"].get("reasoning"):
        lines.append("Reasoning: " + episodes.clip(history["l"]["reasoning"], 400))
    lines.append(" · ".join(filter(None, [
        f"Evidence: {weight(row.get('people') or 0, row.get('sessions') or 0)}",
        _repeated(row)])))
    for number, item in enumerate(evidence, start=1):
        source = f" · from #{item['merged_from']}" if item.get("merged_from") else ""
        lines.append(f"{number}. {_who(item)}{source} · "
                     f"“{episodes.clip(evidence_text(item), EVIDENCE_CHARS)}”")
    for s in run(PAGE_EVIDENCE, id=learning_id):
        lines.append(f"- “{s['title']}”, version {s['version']}, section “{s['heading']}”"
                     + ("" if s["current"] else ", which the page no longer holds")
                     + f" · “{episodes.clip(s['text'], EVIDENCE_CHARS)}”")
    events = []
    if history.get("produced_by_feedback"):
        events.append(f"stored as the {history['produced_by_feedback']}ion of a person")
    elif not history["replaces"]:
        events.append("stored as new by the learning gate")
    for old in history["replaces"]:
        events.append(f"replaces #{old['display_id']} ({old['reason']})"
                      + (f", changed by {old['by']}" if old.get("by") else ""))
    for new in history["replaced_by"]:
        events.append(f"replaced by #{new['display_id']} ({new['reason']}) "
                      f"{episodes.age(new.get('at'))}"
                      + (f" by {new['by']}" if new.get("by") else ""))
    counts: dict = {}
    for item in history["feedback"]:
        counts[item["verdict"]] = counts.get(item["verdict"], 0) + 1
    for verdict, count in sorted(counts.items()):
        events.append(f"{verdict} {count} time{'s' if count != 1 else ''}")
    for other in history["conflicts"]:
        events.append(f"conflicts with #{other['display_id']} ({other['status']}): "
                      + episodes.clip(other.get("reason") or "", 160))
    if history.get("merged"):
        events += [f"took in #{m['display_id']}: {episodes.clip(m['statement'] or '', 200)}"
                   for m in sorted(history["merged"], key=lambda m: m["display_id"])]
    if history.get("merged_into"):
        into = history["merged_into"]
        events.append(f"merged into #{into['display_id']} {episodes.age(into.get('at'))}, "
                      "which is served in its place")
    if l.get("status") == "stale":
        events.append(f"marked stale {episodes.age(history['l'].get('stale_at'))}: "
                      + episodes.clip(history["l"].get("stale_reason") or "", 200))
    lines.append("History: " + "; ".join(events))
    got = received[0] if received else None
    if got and got["sessions"]:
        lines.append(f"Received by: {got['sessions']} session"
                     f"{'s' if got['sessions'] != 1 else ''}, latest "
                     f"{episodes.age(got['latest'])}; applied in {got['applied']}")
    else:
        lines.append("Received by: no session yet")
    if evidence:
        lines += ["", f'expand_learning("{name}", evidence=1) reads the turn that '
                      "message 1 came from."]
    return episodes.bound("\n".join(lines), EXPAND_CHARS)


# --- the turn behind an evidence message ----------------------------------------

# The nearest prompt at or before the cited event, and the first Stop at or
# after it, on the same chain.
TURN_BOUNDS = f"""
MATCH (ev:SessionEvent {{event_id: $event_id}})
CALL (ev) {{
  OPTIONAL MATCH p = (a:SessionEvent)-[:NEXT*0..{TURN_EVENTS}]->(ev)
  WHERE a.event_name = 'UserPromptSubmit'
  RETURN a ORDER BY length(p) LIMIT 1
}}
CALL (ev) {{
  OPTIONAL MATCH q = (ev)-[:NEXT*0..{TURN_EVENTS}]->(b:SessionEvent)
  WHERE b.event_name = 'Stop'
  RETURN b ORDER BY length(q) LIMIT 1
}}
WITH coalesce(a, ev) AS first, coalesce(b, ev) AS last
MATCH path = (first)-[:NEXT*0..{2 * TURN_EVENTS}]->(last)
UNWIND nodes(path) AS e
RETURN e {{.event_id, .event_name, .timestamp, .prompt, .prompt_id, .prompt_origin,
          .last_assistant_message, .message_id, .index, .delta, .tool_name,
          .tool_input, .tool_error, .tool_response_chars, .tool_use_id,
          .session_id}} AS e
"""


def _turn_lines(events: list[dict], cited: dict[str, int]) -> list[str]:
    """The turn as messages and tool calls, in captured order."""
    position = {e["event_id"]: i for i, e in enumerate(events)}
    entries = []
    for order, message in enumerate(em.window_messages(events)):
        if not message.event_id:
            continue
        who = {"user": "user", "agent": "agent", "subagent": "report"}.get(
            message.role, "other")
        mark = f"   [evidence {cited[message.event_id]}]" if message.event_id in cited else ""
        text = em._cut(message.text, TURN_MESSAGE_CHARS)
        body = text.splitlines() or [""]
        lines = [f"{who:<6} {body[0]}{mark}"] + [f"       {line}" for line in body[1:]]
        entries.append((position.get(message.event_id, 0) + order * 1e-6, lines))
    for i, e in enumerate(events):
        name = e.get("event_name")
        if name not in ("PostToolUse", "PostToolUseFailure"):
            continue
        tool_input = e.get("tool_input") or ""
        if name == "PostToolUse":
            size = e.get("tool_response_chars")
            head = (f"tool   {e.get('tool_name')} · result "
                    + (f"{size:,} characters, not kept" if size is not None
                       else "not kept"))
        else:
            mark = f"   [evidence {cited[e['event_id']]}]" if e["event_id"] in cited else ""
            head = (f"tool   {e.get('tool_name')} · failed: "
                    f"{episodes.clip(e.get('tool_error') or '', TURN_INPUT_CHARS)}{mark}")
        entries.append((i, [head, "       " + episodes.clip(tool_input, TURN_INPUT_CHARS)]))
    return [line for _, lines in sorted(entries, key=lambda x: x[0]) for line in lines]


def render_turn(run, learning_id: str, number: int) -> str:
    """The captured turn around the learning's ``number``-th evidence event."""
    row = run(ROWS_BY_ID, ids=[learning_id], served=SERVED)[0]
    name = _ref(row["l"].get("display_id"), learning_id)
    evidence = run(EVIDENCE, id=learning_id)
    if not evidence:
        return f"{name} has no evidence on record."
    if not 1 <= number <= len(evidence):
        return f"{name} has evidence 1 to {len(evidence)}, not {number}."
    item = evidence[number - 1]
    events = [r["e"] for r in run(TURN_BOUNDS, event_id=item["event_id"])]
    if not events:
        return f"The event behind evidence {number} of {name} is no longer on record."
    shown = [e for e in events if e["event_name"] == em.DISPLAY_EVENT and e.get("prompt_id")]
    if shown:
        finals = {
            r["prompt_id"]: r["texts"]
            for r in run(em.FINAL_RESPONSES, session_id=item["session_id"],
                         prompt_ids=sorted({e["prompt_id"] for e in shown}))
        }
        for e in shown:
            e["final_responses"] = finals.get(e["prompt_id"], [])
    in_turn = {e["event_id"] for e in events}
    cited = {ev["event_id"]: n for n, ev in enumerate(evidence, start=1)
             if ev["event_id"] in in_turn}
    session = (f"#{item['session_display']}" if item.get("session_display")
               else item["session_id"])
    lines = [
        f"{name} · evidence {number} of {len(evidence)} · {item.get('owner') or '?'} · "
        f"{episodes.age(item.get('timestamp'))}",
        f"One turn of session {session}, as captured. Tool results are not kept.",
        "",
    ] + _turn_lines(events, cited)
    others = sorted(n for n in cited.values() if n != number)
    if others:
        lines += ["", "Evidence " + ", ".join(map(str, others)) + " is in this turn too."]
    return episodes.bound("\n".join(lines), EXPAND_CHARS)


# --- the pushes ---------------------------------------------------------------

# Learnings already linked to an event of the main agent's chain.
NOT_RECEIVED = """
  AND NOT EXISTS {
    MATCH (s:Session {session_id: $session_id})
    MATCH (l)-[:INJECTED_AT]->(:SessionEvent)<-[:HAS_EVENT]-(s)
  }"""

# A person said it or confirmed it, or a page of the wiki says it.
FROM_A_PERSON = ("(l.origin IN ['user_stated', 'user_confirmed', 'documented'] "
                 "OR l.status = 'trusted')")

PROMPT_QUERY = ("CYPHER 25\nCALL () {"
                + _vector_leg("project", None) + "\n  UNION"
                + _vector_leg("user", None)
                + "\n}\nWITH l, score, via WHERE score >= CASE WHEN "
                + FROM_A_PERSON + " THEN $threshold ELSE $reported END" + NOT_RECEIVED
                + "\nRETURN l.id AS id, score, via ORDER BY score DESC LIMIT $candidates")

PROMPT_TASK_QUERY = (
    "CYPHER 25\nCALL () {" + TASK_LEG
    + "\n}\nWITH l, score, via WHERE " + FROM_A_PERSON + NOT_RECEIVED
    + "\nRETURN l.id AS id, score, via ORDER BY score DESC LIMIT $candidates")

# What people said about a task: in its runs and in sessions whose prompt
# named it, or about the same kind of work as something said there, with
# the versions that replaced or contradict it. The link is where it was
# said and not how close it is to the task's text, because rules of one
# task and of its neighbors score alike there.
TASK_LEARNINGS = f"""
MATCH (p:Task {{key: $key}})
CALL (p) {{
  MATCH (s:Session)-[:RUN_OF]->(p) RETURN s.session_id AS sid
  UNION
  MATCH (p)-[:INJECTED_AT]->(e:SessionEvent) RETURN e.session_id AS sid
}}
WITH collect(DISTINCT sid) AS sids
MATCH (said:Learning)-[:EVIDENCED_BY {{role: 'user'}}]->(e:SessionEvent)
WHERE e.session_id IN sids AND said.scope = 'project' AND said.project_id = $project
WITH collect(DISTINCT said) AS said
CALL (said) {{
  UNWIND said AS l RETURN l
  UNION
  UNWIND said AS a MATCH (a)-[:FOR_TASK]->(:TaskPattern)<-[:FOR_TASK]-(l:Learning) RETURN l
  UNION
  UNWIND said AS a MATCH (l:Learning)-[:SUPERSEDES*1..10]->(a) RETURN l
}}
WITH DISTINCT l
WHERE l.scope = 'project' AND l.project_id = $project AND l.status IN $served
  AND l.origin IN ['user_stated', 'user_confirmed', 'documented']{NOT_RECEIVED}
RETURN l.id AS id ORDER BY l.observed_at DESC LIMIT $limit
"""

FAILURE_QUERY = f"""CYPHER 25
MATCH (l:Learning)
  SEARCH l IN (
    VECTOR INDEX learning_embedding
    FOR $vector
    WHERE l.scope = 'project' AND l.project_id = $project
      AND l.kind = 'pitfall' AND l.status IN $statuses
    LIMIT $candidates
  ) SCORE AS score
WITH l, score
WHERE score >= $threshold
  AND NOT EXISTS {{
    MATCH (l)-[:ABOUT_TOOL]->(t:Tool)
    WHERE t.server <> $server OR t.name <> $tool
  }}{NOT_RECEIVED}
RETURN l.id AS id, score, EXISTS {{ (l)-[:ABOUT_TOOL]->(:Tool) }} AS about_tool
ORDER BY about_tool DESC, score DESC LIMIT $candidates
"""

UNRECEIVED = "MATCH (l:Learning) WHERE l.id IN $ids" + NOT_RECEIVED + "\nRETURN l.id AS id"


def _pushed(run, hits: list[dict], session_id: str, limit: int,
            rank=lambda hit: 0) -> tuple[list[dict], dict]:
    """The rows to push for ``hits``, best first, at most ``limit``.

    A match on a merged learning stands for its survivor, unless the main
    agent has that one already. A stale learning passes the threshold on
    its own similarity and then ranks at half of it, so it comes after a
    learning that nothing speaks against.
    """
    found = through_merges(run, hits)
    moved = {new["id"] for old, new in zip(hits, found) if old["id"] != new["id"]}
    if moved:
        fresh = {row["id"] for row in run(UNRECEIVED, ids=sorted(moved),
                                          session_id=session_id)}
        found = [hit for hit in found if hit["id"] not in moved or hit["id"] in fresh]
    if not found:
        return [], {}
    ids = list(dict.fromkeys(hit["id"] for hit in found))
    rows = {r["l"]["id"]: r for r in run(ROWS_BY_ID, ids=ids, served=SERVED)
            if r["l"]["status"] in SERVED}
    best, vias, ranks = {}, {}, {}
    for hit in found:
        key = hit["id"]
        if key not in rows:
            continue
        score = hit["score"] * (STALE_WEIGHT if rows[key]["l"]["status"] == "stale" else 1)
        if score > best.get(key, -1):
            best[key], vias[key] = score, hit.get("via")
            ranks[key] = rank(hit)
    ordered = sorted(best, key=lambda key: (-ranks[key], -best[key]))[:limit]
    return with_partners(run, [rows[key] for key in ordered]), vias


def prompt_learnings(run, vector, project: str, user: str, session_id: str,
                     limit: int = PROMPT_LIMIT) -> tuple[list[dict], dict]:
    """Learnings for the block beside a person's prompt: the statement legs
    and the task leg, each against its own threshold, none the main agent
    has already received, at most ``limit``, with conflict partners."""
    params = dict(vector=vector, project=project, user=user, session_id=session_id,
                  served=SERVED, statuses=MATCHED, candidates=CANDIDATES,
                  kind=None, scope=None,
                  threshold=number_setting("UAM_LEARNING_INJECT_THRESHOLD", INJECT_THRESHOLD),
                  task_threshold=number_setting("UAM_TASK_INJECT_THRESHOLD",
                                           TASK_INJECT_THRESHOLD),
                  reported=number_setting("UAM_REPORTED_INJECT_THRESHOLD",
                                     REPORTED_THRESHOLD))
    hits = []
    for query in (PROMPT_QUERY, PROMPT_TASK_QUERY):
        try:
            hits += run(query, **params)
        except Exception as exc:
            print(f"[uam] prompt leg skipped: {exc}", file=sys.stderr)
    return _pushed(run, hits, session_id, limit)


def task_learnings(run, project: str, key: str, session_id: str,
                   limit: int = TASK_LIMIT) -> list[dict]:
    """What people said about a task, newest first, with conflict partners:
    the learnings beside its instructions."""
    ids = [r["id"] for r in run(TASK_LEARNINGS, key=key, project=project,
                                session_id=session_id, served=SERVED, limit=limit)]
    if not ids:
        return []
    rows = {r["l"]["id"]: r for r in run(ROWS_BY_ID, ids=ids, served=SERVED)}
    return with_partners(run, [rows[k] for k in ids if k in rows])


def failure_pitfalls(run, vector, project: str, session_id: str, server: str,
                     tool: str, limit: int = FAILURE_LIMIT) -> list[dict]:
    hits = run(FAILURE_QUERY, vector=vector, project=project, session_id=session_id,
               statuses=MATCHED, candidates=CANDIDATES, server=server,
               tool=tool,
               threshold=number_setting("UAM_FAILURE_INJECT_THRESHOLD", FAILURE_THRESHOLD))
    return _pushed(run, hits, session_id, limit, lambda hit: bool(hit["about_tool"]))[0]


# Learnings with no task, which seldom match a prompt: the newest of the
# project's and of the user's own.
NO_TASK = """
MATCH (l:Learning)
WHERE l.status IN $served AND NOT (l)-[:FOR_TASK]->(:TaskPattern)
  AND ((l.scope = 'project' AND l.project_id = $project AND $scope = 'project')
    OR (l.scope = 'user' AND l.user_id = $user AND $scope = 'user'))
RETURN l.id AS id ORDER BY l.created_at DESC LIMIT $limit
"""


def recap_learnings(run, project: str, user: str | None) -> list[dict]:
    ids = []
    for scope in ("user", "project"):
        if scope == "user" and not user:
            continue
        ids += [r["id"] for r in run(NO_TASK, project=project, user=user, scope=scope,
                                     served=SERVED, limit=RECAP_PER_SCOPE)]
    if not ids:
        return []
    rows = {r["l"]["id"]: r for r in run(ROWS_BY_ID, ids=ids, served=SERVED)}
    return with_partners(run, [rows[k] for k in ids if k in rows])


# --- change notices -----------------------------------------------------------

# Changes of the last 30 days to learnings that came from the user's
# sessions or reached them, made by someone else, not yet shown to the
# user. A supersession names its new version, a retraction its feedback, and
# a change the maintenance pass made the learning it took out of service.
NOTICES = """
CALL () {
  // A learning replaced twice is reported once, with what holds now.
  MATCH (newer:Learning)-[r:SUPERSEDES]->(before:Learning)
  WHERE r.recorded_at >= datetime() - duration({days: $days})
    AND coalesce(r.by, newer.user_id) <> $user
    AND NOT EXISTS { MATCH (:Learning)-[:SUPERSEDES]->(newer) }
  MATCH (before)-[:SUPERSEDES*0..10]->(older:Learning)
  RETURN DISTINCT newer AS item, older, before, r.reason AS reason, r.recorded_at AS at,
         coalesce(r.by, newer.user_id) AS by, 'supersedes' AS change,
         newer.valid_from AS valid_from, r.feedback AS feedback
  UNION
  MATCH (f:Feedback {verdict: 'retract', status: 'applied'})-[:ABOUT]->(older:Learning)
  WHERE f.applied_at >= datetime() - duration({days: $days}) AND f.user_id <> $user
  RETURN f AS item, older, null AS before, coalesce(f.reason, 'mistaken') AS reason,
         f.applied_at AS at, f.user_id AS by, 'retracts' AS change,
         null AS valid_from, f.id AS feedback
  UNION
  MATCH (older:Learning {status: 'merged'})-[r:MERGED_INTO]->(s:Learning)
  WHERE r.recorded_at >= datetime() - duration({days: $days})
  RETURN older AS item, older, null AS before, 'both state one idea' AS reason, r.recorded_at AS at,
         null AS by, 'merged' AS change, null AS valid_from, null AS feedback
  UNION
  MATCH (older:Learning {status: 'archived', archived_by: 'maintenance'})
  WHERE older.archived_at >= datetime() - duration({days: $days})
  RETURN older AS item, older, null AS before, older.stale_reason AS reason, older.archived_at AS at,
         null AS by, 'archived' AS change, null AS valid_from, null AS feedback
}
WITH item, older, before, reason, at, by, change, valid_from, feedback
WHERE (older.scope = 'project' AND older.project_id = $project)
  AND (older.user_id = $user
       OR EXISTS {
         MATCH (older)-[:INJECTED_AT]->(e:SessionEvent)
         MATCH (s:Session {session_id: e.session_id}) WHERE s.user_id = $user
       })
  AND NOT EXISTS {
    MATCH (item)-[n:INJECTED_AT]->(e:SessionEvent)
    WHERE n.channel = 'notice' AND e.user_id = $user AND e.timestamp >= at
  }
OPTIONAL CALL (older) {
  MATCH (older)-[:INJECTED_AT]->(e:SessionEvent)
  MATCH (s:Session {session_id: e.session_id}) WHERE s.user_id = $user
  WITH e, s ORDER BY e.timestamp DESC LIMIT 1
  OPTIONAL MATCH (o:Observation)-[:FROM_SESSION]->(s)
  WHERE o.source_end > e.timestamp
  WITH e, o ORDER BY o.source_end LIMIT 1
  RETURN e.timestamp AS received, o.title AS later_work
}
RETURN coalesce(item.display_id, null) AS new_display, item.id AS item_id, item.page AS page,
       item.statement AS statement, item.kind AS kind,
       before.statement AS before_statement,
       before.display_id AS before_display, older.display_id AS old_display, older.kind AS old_kind, older.user_id AS stated_by,
       reason, at, by, change, valid_from, feedback, received, later_work,
       [(older)-[:MERGED_INTO]->(s:Learning) |
          s {.id, .display_id, .statement}][0] AS survivor
ORDER BY at DESC, older.created_at DESC LIMIT $limit
"""


def change_notices(run, project: str, user: str | None) -> list[dict]:
    if not user:
        return []
    found = run(NOTICES, project=project, user=user, days=NOTICE_DAYS, limit=NOTICE_LIMIT)
    # Of several versions that reached the person, the latest one is named.
    notices = list({(n["change"], n["item_id"]): n for n in reversed(found)}.values())[::-1]
    # The learning in service now can be in doubt itself.
    now = {n["old_display"]: (n["survivor"] or {}).get("id") if n["change"] == "merged"
           else n["item_id"] for n in notices if n["change"] in ("merged", "supersedes")}
    ids = sorted({i for i in now.values() if i})
    rows = {r["l"]["id"]: r for r in run(ROWS_BY_ID, ids=ids, served=SERVED)} if ids else {}
    for n in notices:
        row = rows.get(now.get(n["old_display"]))
        n["doubts"] = doubts(row) if row else []
    return notices


def render_notices(notices: list[dict]) -> str:
    if not notices:
        return ""
    lines = ["Changes to project learnings that reached your work:"]
    for n in notices:
        if n["change"] == "supersedes":
            head = [f"#{n['new_display']} replaces #{n['old_display']}", n["reason"]]
            if _day(n.get("valid_from")):
                head.append(f"from {_day(n['valid_from'])}")
            head += [n.get("kind") or "?", episodes.age(n.get("at")), n.get("by") or "?"]
            head += [f"from the wiki page {n['page']}"] if n.get("page") else []
            lines.append("- " + " · ".join(head))
            lines.append("  Now: " + episodes.clip(n.get("statement") or "", 300))
            if n["reason"] == "outdated" and _day(n.get("valid_from")):
                lines.append(f"  For the time before {_day(n['valid_from'])}, "
                             f"#{n['before_display']}: "
                             + episodes.clip(n.get("before_statement") or "", 300))
            lines += [f"  {d}" for d in n.get("doubts") or []]
        elif n["change"] == "merged":
            kept = n.get("survivor") or {}
            lines.append("- " + " · ".join([
                f"#{n['old_display']} merged into #{kept.get('display_id')}", n["reason"],
                n.get("old_kind") or "?", episodes.age(n.get("at")), "maintenance pass"]))
            lines.append("  Was: " + episodes.clip(n.get("statement") or "", 200))
            lines.append("  Now: " + episodes.clip(kept.get("statement") or "", 200))
            lines += [f"  {d}" for d in n.get("doubts") or []]
            lines.append("  If the two mean different things, say so, and "
                         f"#{n['old_display']} is served again.")
        elif n["change"] == "archived":
            lines.append("- " + " · ".join([
                f"#{n['old_display']} archived", episodes.clip(n.get("reason") or "stale", 160),
                n.get("old_kind") or "?", episodes.age(n.get("at")), "maintenance pass"]))
            lines.append("  Was: " + episodes.clip(n.get("statement") or "", 200))
        else:
            lines.append("- " + " · ".join([
                f"#{n['old_display']} retracted", n["reason"], n.get("old_kind") or "?",
                episodes.age(n.get("at")), n.get("by") or "?"]))
        if n.get("received"):
            done = (f", then produced “{episodes.clip(n['later_work'], 120)}”"
                    if n.get("later_work") else "")
            lines.append(f"  Your session {episodes.age(n['received'])} received the "
                         f"old version{done}.")
        elif n.get("stated_by"):
            lines.append("  The old version came from your session.")
    lines.append(NOTICE_FRAMING)
    return "\n".join(lines)


def notice_keys(notices: list[dict]) -> list[str]:
    """What a notice links to its SessionStart event: the new version or
    the retraction's feedback, the feedback behind a version, and for a
    merge both the merged learning and the one it was merged into."""
    keys = []
    for n in notices:
        keys.append(n["item_id"])
        if n.get("feedback"):
            keys.append(n["feedback"])
        if n.get("survivor"):
            keys.append(n["survivor"]["id"])
    return list(dict.fromkeys(keys))


# --- the delivery record --------------------------------------------------------

RECORD_DELIVERY = """
MATCH (e:SessionEvent {event_id: $event_id})
SET e.recall_block = coalesce($block, e.recall_block),
    e.recall_channel = coalesce(e.recall_channel, $channel)
WITH e
UNWIND $keys AS key
OPTIONAL MATCH (l:Learning {id: key})
OPTIONAL MATCH (f:Feedback {id: key})
WITH e, coalesce(l, f) AS m
WHERE m IS NOT NULL
MERGE (m)-[x:INJECTED_AT]->(e)
ON CREATE SET x.channel = $channel
"""


def record_delivery(tx, event_id: str, block: str | None, channel: str,
                    keys: list[str]) -> None:
    """Link each learning (or notice) a block names to the event that
    carried it, and keep the block on the event. ``block`` None leaves a
    block another part of the same delivery already stored."""
    tx.run(RECORD_DELIVERY, event_id=event_id,
           block=episodes.bound(block, episodes.DELIVERY_BLOCK_CHARS) if block else None,
           channel=channel, keys=keys).consume()


_DISPLAY_ID = re.compile(r"#(l\d+)\b")


def display_ids(text: str) -> list[str]:
    return list(dict.fromkeys(_DISPLAY_ID.findall(text or "")))


RESOLVE_DISPLAY_IDS = """
UNWIND $ids AS ref
MATCH (l:Learning {display_id: ref})
RETURN l.id AS key
"""


def resolve_display_ids(run, ids: list[str]) -> list[str]:
    if not ids:
        return []
    return [row["key"] for row in run(RESOLVE_DISPLAY_IDS, ids=ids)]


# --- usage --------------------------------------------------------------------

USAGE = """
MATCH (l:Learning {project_id: $project})
WHERE NOT l.status IN ['merged', 'archived', 'retracted']
WITH l, datetime() - duration('P30D') AS since
RETURN l.id AS learning, l.display_id AS display_id, l.status AS status,
  COUNT { (l)-[:INJECTED_AT]->(e) WHERE e.timestamp >= since } AS delivered,
  COUNT { (l)-[:APPLIED_AT]->(e) WHERE e.timestamp >= since } AS applied,
  COUNT { (f:Feedback)-[:ABOUT]->(l)
          WHERE f.verdict IN ['correct', 'retract'] } AS disputed,
  COUNT { (f:Feedback {verdict: 'exception'})-[:ABOUT]->(l) } AS set_aside
ORDER BY delivered DESC
"""

TASK_CHECK = """
MATCH (:TaskPattern {name: $task})<-[:FOR_TASK]-(l:Learning)
CALL (l) {
  MATCH (l)-[:FROM_SESSION]->(s:Session)
  RETURN s, 'supplied' AS how
  UNION
  MATCH (l)-[:INJECTED_AT]->(e:SessionEvent)
  MATCH (s:Session {session_id: e.session_id})
  RETURN s, 'received' AS how
}
RETURN s.display_id AS session, s.user_id AS user,
       collect(DISTINCT how + ' ' + l.display_id) AS memory,
       count(DISTINCT CASE WHEN how = 'supplied'
             AND l.origin = 'user_stated' THEN l END) AS rules_supplied
ORDER BY session
"""

IMPACT = """
MATCH (l:Learning {id: $id})-[:INJECTED_AT]->(e:SessionEvent)
MATCH (s:Session {session_id: e.session_id})
WHERE e.timestamp >= datetime() - duration('P30D')
OPTIONAL MATCH (o:Observation)-[:FROM_SESSION]->(s)
WHERE o.source_end > e.timestamp
RETURN s.session_id AS session, s.user_id AS user,
       min(e.timestamp) AS received,
       collect(DISTINCT o.title) AS later_work
ORDER BY received DESC
"""
