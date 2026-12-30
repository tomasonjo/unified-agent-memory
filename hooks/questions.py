"""Questions: what an unattended run needs a person to decide.

A scheduled run meets things it cannot know. It asks through ``report_run``,
says what it did in the meantime, and ends. The question then waits in the
graph until a person answers it in a session, days later and often in
another session than the run's own::

    (:Session)-[:ASKED]->(:Question {display_id, text, meanwhile, for_user, status})
    (:Question)-[:ABOUT]->(:Learning)
    (:Question)-[:ANSWERED_IN {answer, quote, by, at, status}]->(:SessionEvent)
    (:Question)-[:INJECTED_AT {channel}]->(:SessionEvent)

Statuses of a question:

- ``open``: waits for ``for_user``.
- ``held``: the run was told that it resembles an earlier question, and has
  not said yet whether it is another one. When the run ends without saying
  so, ``release_held`` opens it, so no question is lost.
- ``answered``, ``not_needed``: closed by the person it was for.
- ``settled``: the open conflict it was about is gone.
- ``withdrawn``: the run took an earlier answer instead.
- ``passed``: it was about the result of one date (``only_for``), and a run
  of the task has started after that date. No run, mail, or session brings
  it up again. An answer is still taken.

Only a person closes a question. The memory server checks in the captured
record that a person is there (``presence.py``), that the session had shown
the question before they wrote, and that the words the agent passes on as
the answer stand in what they wrote. So a message prepared elsewhere, by a
link in an email for example, answers nothing the session has not shown.
An answer from someone the question was not for is kept as a suggestion, and
the question stays open.

What a later run receives as the decision is the person's own words beside
the question. The agent's wording of them is stored too, and it is shown only
with a reply that opens with a few words, such as "yes", and as an agent's
reading. In a benchmark an agent had added "for all customers" to a general
answer, and the next run dropped a customer's stored exception because of it.
An answer reaches memory in two ways, as feedback does: the agent calls
``answer_question``, and the learning job reports what the agent did not
pass on.

An answered question is delivered to later runs of the same task, so a run
does not depend on what the learning job made of the answer. The module
imports with the standard library alone.
"""

from __future__ import annotations

import re
import unicodedata
import uuid
from datetime import date

import episodes
import learnings
import presence
import serving
from common import create_all

TEXT_CHARS = 300
MEANWHILE_CHARS = 200
ANSWER_CHARS = 400
QUOTE_CHARS = 600  # a longer one is refused: what it loses could be a limit
READING_WORDS = 4  # a reply that opens with so few, and no number, may need the agent's reading
MAX_NEW = 3  # questions one run may ask
SESSION_ROWS = 5  # with every detail at session start; the next ones as one line each
SESSION_SHORT = 10
ELSEWHERE_ROWS = 3
RUN_ANSWERS = 8  # delivered to a run; list_questions returns the others
COMPARED = 200
EARLIER_WORDS = 2  # of replaced answers, shown beside the newest

ENSURE_SCHEMA = (
    ("uam_question_id", "CREATE CONSTRAINT uam_question_id IF NOT EXISTS "
                        "FOR (q:Question) REQUIRE q.id IS UNIQUE"),
    ("uam_question_display_id", "CREATE CONSTRAINT uam_question_display_id IF NOT EXISTS "
                                "FOR (q:Question) REQUIRE q.display_id IS UNIQUE"),
    ("uam_question_for", "CREATE INDEX uam_question_for IF NOT EXISTS "
                         "FOR (q:Question) ON (q.for_user, q.status)"),
)


def ensure_schema(session) -> None:
    create_all(session, ENSURE_SCHEMA)


# --- text -----------------------------------------------------------------------

def plain(value) -> str:
    """One line of text without control, zero-width, or direction marks."""
    text = "".join(" " if unicodedata.category(c) in ("Cc", "Zl", "Zp") else
                   "" if unicodedata.category(c) in ("Cf", "Co", "Cs") else c
                   for c in str(value or ""))
    return " ".join(text.split())


def clean(value, limit: int) -> str:
    return episodes.clip(learnings.redact(plain(value)), limit)


def today() -> str:
    return date.today().isoformat()


def one_date(value) -> str | None:
    """``value`` as an ISO date, or None when it is not one."""
    try:
        return date.fromisoformat(plain(value)).isoformat()
    except ValueError:
        return None


# --- telling questions apart --------------------------------------------------------

_STOP = frozenset(
    "a an the of for to in on at by with from and or is are was were be been do does did "
    "should shall will would can could may might must has have had it its this that these those "
    "they them their we us our you your i me my he she his her who whom what which when where "
    "why how if then as also still any all both each there here about into than so".split())
_NOT = frozenset("no not never without none stop cancel".split())


def _tokens(text: str) -> list[str]:
    out = []
    text = re.sub(r"['’]s\b", "", (text or "").lower())
    for word in re.findall(r"[^\W_]+", text):
        if word in _STOP:
            continue
        if len(word) > 3 and word.endswith("s") and not word.endswith("ss"):
            word = word[:-1]
        out.append(word)
    return out


def subject_key(text: str) -> str:
    """The words that carry a question's meaning, in a fixed order."""
    return " ".join(sorted(set(_tokens(text))))


def _names(text: str) -> set[str]:
    """Words written with a capital, as the names of customers and people are."""
    return {t for word in re.findall(r"\b[A-Z][\w-]+", text or "") for t in _tokens(word)}


def compare(new: str, old: str) -> str | None:
    """``same`` for one question in nearly the same words, ``alike`` for one
    that may be, None for another question.

    Only ``same`` is settled by code. Two questions about one customer can
    share most of their words and ask for different things, and a question
    taken for another one is never asked, so the run decides on ``alike``.
    """
    a, b = set(_tokens(new)), set(_tokens(old))
    if not a or not b:
        return None
    shared = a & b
    ratio = len(shared) / len(a | b)
    # One other name, number, or "not" makes another question of the same words.
    exact = not any(w in _NOT or w in _names(new) | _names(old) or any(c.isdigit() for c in w)
                    for w in a ^ b)
    if ratio >= 0.8 and exact:
        return "same"
    if (ratio >= 0.34 or (len(shared) >= 3 and len(shared) / min(len(a), len(b)) >= 0.6)
            or (_names(new) & _names(old) and ratio >= 0.12)):
        return "alike"
    return None


SAME_MEANING = 0.8  # cosine on the default local model; the run has the last word


# --- asking ---------------------------------------------------------------------

# The lock is held until the transaction ends, so two runs that ask the same
# thing at once are compared with each other.
LOCK_PROJECT = """
MATCH (p:Project {id: $project}) SET p._uam_lock = true REMOVE p._uam_lock
"""

ROW = """
OPTIONAL MATCH (q)<-[:ASKED]-(by:Session)
RETURN q {.id, .display_id, .project_id, .for_user, .asked_for, .scope, .kind, .task_key, .title, .text,
          .meanwhile, .status, .created_at, .answered_at, .answered_by, .answer, .quote,
          .handed_by, .resembles, .reminded_at, .put_off_at, .put_off_words, .embedding, .rank,
          .only_for,
          session_id: by.session_id} AS q,
       [(q)-[:ABOUT]->(l:Learning) | l {.id, .display_id, .statement, .status}] AS about,
       [(q)-[r:ANSWERED_IN {status: 'suggested'}]->() |
          r {.answer, .quote, .by, .at}] AS suggested,
       [(q)-[r:ANSWERED_IN {status: 'replaced'}]->() WHERE r.by = q.answered_by |
          r {.quote, .at}] AS replaced
"""

EARLIER = """
MATCH (q:Question {project_id: $project})
WHERE q.status <> 'withdrawn'
  AND (q.asked_for = $user OR q.for_user = $user OR q.scope = 'project')
WITH q ORDER BY q.created_at DESC LIMIT $limit
""" + ROW

CREATE = """
MATCH (s:Session {session_id: $session_id})
CREATE (q:Question)
SET q = $props, q.created_at = datetime()
CREATE (s)-[:ASKED]->(q)
WITH q
UNWIND $about AS id
MATCH (l:Learning {id: id})
MERGE (q)-[:ABOUT]->(l)
"""

# The question goes to the project's people, so a person's own preference
# that conflicts with a project learning stays out of it.
IN_CONFLICT = """
MATCH (a:Learning)-[:CONFLICTS_WITH]-(b:Learning)
WHERE a.id IN $ids AND a.status IN $served AND b.status IN $served
  AND (b.scope = a.scope OR a.scope = 'user')
RETURN collect(DISTINCT a.id) + collect(DISTINCT b.id) AS ids
"""

SET_STATUS = """
MATCH (q:Question) WHERE q.id IN $ids
SET q.status = $status, q.closed_at = CASE WHEN $status = 'open' THEN null ELSE datetime() END
"""

SHOWN = """
MATCH (e:SessionEvent {event_id: $event_id})
UNWIND $ids AS id
MATCH (q:Question {id: id})
MERGE (q)-[x:INJECTED_AT]->(e)
ON CREATE SET x.channel = $channel
SET x.fresh = CASE WHEN id IN $fresh THEN true ELSE x.fresh END
"""


def _row(row: dict) -> dict:
    q = dict(row["q"])
    q["about"] = row.get("about") or []
    since = episodes._native(q.get("answered_at"))
    newest = sorted(row.get("suggested") or [], key=lambda s: str(s.get("at")), reverse=True)
    q["suggested"] = [s for s in newest if since is None
                      or (episodes._native(s.get("at")) or since) > since][:1]
    before = sorted(row.get("replaced") or [], key=lambda r: str(r.get("at")))
    q["before"] = [r["quote"] for r in before if r.get("quote")][-EARLIER_WORDS:]
    return q


def _next_ids(tx, count: int) -> list[str]:
    import extract_memory as em

    last = tx.run(em.NEXT_DISPLAY_IDS, prefix="q", count=count).single()["last"]
    return [f"q{n}" for n in range(last - count + 1, last + 1)]


def record_shown(tx, event_id: str, rows: list[dict], channel: str) -> None:
    """The questions a session was shown, and the learnings they quote."""
    if not rows:
        return
    tx.run(SHOWN, event_id=event_id, ids=[q["id"] for q in rows], channel=channel,
           fresh=[q["id"] for q in rows if q.get("fresh")]).consume()
    quoted = [a["id"] for q in rows for a in q["about"]]
    if quoted:
        serving.record_delivery(tx, event_id, None, "question", quoted)


def words(answered: dict) -> str:
    """What a person decided: their words, and the agent's reading of them
    when they are too few to say it beside the question. The first sentence
    counts: agents quote what follows a "yes" along with it."""
    quote = answered.get("quote") or ""
    text = f"“{quote}”"
    bare = _ID.sub("", quote).strip()
    opening = re.split(r"(?<=[.!?])\s", bare, maxsplit=1)[0]
    if (len(_tokens(opening)) <= READING_WORDS and not re.search(r"\d", bare)
            and _folded(answered.get("answer")) != _folded(quote)):
        text += f" (an agent's reading of these words: {answered['answer']})"
    return text


def said(q: dict) -> str:
    """The answer to a question, in the words of the person who gave it."""
    if q["status"] == "not_needed":
        return f"{q['answered_by']} said that it needs no answer: “{q.get('quote')}”"
    day = serving._day(episodes._native(q.get("answered_at"))) or "?"
    text = f"{q['answered_by']} answered on {day}: {words(q)}"
    if q.get("before"):
        text += (" (before that: " + ", then ".join(f"“{w}”" for w in q["before"])
                 + "; where they differ, the newest words hold)")
    return text


ASKED_BY = """
MATCH (:Session {session_id: $session_id})-[:ASKED]->(q:Question {status: 'open'})
WITH q ORDER BY q.created_at, q.rank
""" + ROW


def ask(tx, *, session_id: str, event_id: str, project: str, user: str, task_key: str | None,
        items: list[dict], vectors: list | None = None) -> list[str]:
    """Store a run's questions inside the caller's transaction, and return
    a line about each for the run.

    ``items`` hold ``text``, ``meanwhile``, ``about`` (learnings the session
    may read, as rows with ``id`` and ``scope``), and ``differs_from``. The
    project lock makes two runs that end together ask one question once. A
    later call of the same run adds to the first; a question it was asked
    about and leaves out is withdrawn.
    """
    tx.run(LOCK_PROJECT, project=project).consume()
    earlier = [_row(r) for r in tx.run(EARLIER, project=project, user=user,
                                       limit=COMPARED).data()]
    own = [q for q in earlier if q["session_id"] == session_id]
    held = {q["id"] for q in own if q["status"] == "held"}
    asked = sum(q["status"] == "open" for q in own)
    lines, shown = [], []
    for number, item in enumerate(items, start=1):
        text = item["text"]
        distinct = {str(r).lstrip("#").lower() for r in item.get("differs_from") or []}
        vector = vectors[number - 1] if vectors else None
        mine = next((q for q in own if compare(text, q["text"]) == "same"
                     and q["status"] in ("open", "held")), None)
        if mine and (mine["status"] == "open" or set(mine["resembles"] or []) <= distinct):
            if mine["status"] == "held":
                tx.run(SET_STATUS, ids=[mine["id"]], status="open").consume()
                held.discard(mine["id"])
                asked += 1
            lines.append(f"Question {number} is stored as {mine['display_id']}.")
            continue
        about = {a["id"] for a in item.get("about") or []}
        alike, same = [], None
        for q in earlier:
            if q["session_id"] == session_id or q["status"] in ("held", "settled", "passed"):
                continue
            how = compare(text, q["text"])
            # Another occasion of an answered question can be asked in the
            # same words. One that still waits cannot, whoever it waits for.
            if q["display_id"] in distinct and not (how == "same" and q["status"] == "open"):
                continue
            if how is None and (about & {a["id"] for a in q["about"]} or (
                    vector and q.get("embedding")
                    and learnings.cosine(vector, q["embedding"]) >= SAME_MEANING)):
                how = "alike"
            if how == "same":
                same = same or q
            elif how:
                alike.append(q)
        if same and same["status"] == "open":
            shown.append(same)
            lines.append(f"Question {number} already waits for an answer as "
                         f"{same['display_id']} since {episodes.age(same['created_at'])}"
                         + (f", for {same['for_user']}" if same["for_user"] != user else "")
                         + ". It is "
                         "not asked again. Refer to it by that id.")
            continue
        if same:
            shown.append(same)
            lines.append(f"Question {number} is not asked: it is {same['display_id']}, and "
                         f"{said(same)}. Apply that, and correct your result if it says "
                         "otherwise. If the answer no longer fits, ask what changed since, "
                         f"with differs_from [\"{same['display_id']}\"].")
            continue
        if asked >= MAX_NEW:
            lines.append(f"Question {number} is not stored: a run asks at most {MAX_NEW}. Keep "
                         "it in your result under \"Needs your decision\".")
            continue
        # The closest few, answered ones first: those the run can apply now.
        alike.sort(key=lambda q: q["status"] == "open")
        alike = alike[:3]
        status = "held" if alike else "open"
        if mine:  # held before, and still not told apart
            display_id = mine["display_id"]
            held.discard(mine["id"])
        else:
            conflict = tx.run(IN_CONFLICT, ids=sorted(about),
                              served=serving.SERVED).single()["ids"] if about else []
            private = any(a.get("scope") == "user" for a in item.get("about") or [])
            display_id = _next_ids(tx, 1)[0]
            props = {
                "id": f"question:{uuid.uuid4().hex}", "display_id": display_id,
                "project_id": project, "for_user": user, "asked_for": user,
                "scope": "user" if private else "project",
                "kind": "conflict" if conflict else "question", "task_key": task_key,
                "text": text, "title": item.get("title") or None, "meanwhile": item.get("meanwhile") or None,
                # Two learnings that disagree still do on the day after.
                "only_for": None if conflict else item.get("only_for"),
                "subject_key": subject_key(text), "status": status, "rank": number,
                "resembles": [q["display_id"] for q in alike] or None, "embedding": vector,
            }
            tx.run(CREATE, session_id=session_id,
                   props={k: v for k, v in props.items() if v is not None},
                   about=sorted(about | set(conflict))).consume()
        if status == "open":
            asked += 1
            lines.append(f"Question {number} is stored as {display_id}.")
            continue
        shown += alike
        known = "\n".join(
            f"  - {q['display_id']}, {'still open' if q['status'] == 'open' else 'answered'}: "
            f"“{q['text']}”" + ("" if q["status"] == "open" else f" {said(q)}") for q in alike)
        ids = ", ".join(f'"{q["display_id"]}"' for q in alike)
        lines.append(
            f"Question {number} waits, because it resembles an earlier one:\n{known}\n"
            "  When one of these covers it, apply the answer, correct your result, and call "
            f"report_run again without question {number}. When it asks for something else, call "
            f"report_run again with the same text and differs_from [{ids}].")
    if held:
        tx.run(SET_STATUS, ids=sorted(held), status="withdrawn").consume()
    mine = [_row(r) for r in tx.run(ASKED_BY, session_id=session_id).data()]
    record_shown(tx, event_id, list({q["id"]: q for q in shown + mine}.values()), "ask")
    return lines


RELEASE_HELD = """
MATCH (:Session {session_id: $session_id})-[:ASKED]->(q:Question {status: 'held'})
OPTIONAL MATCH (old:Question {status: 'open', project_id: q.project_id})
WHERE old.display_id IN q.resembles
WITH q, count(old) AS waiting
SET q.status = CASE WHEN waiting > 0 THEN 'withdrawn' ELSE 'open' END
"""


def release_held(tx, session_id: str) -> None:
    """A run ended without telling a held question apart. It is dropped when
    the one it resembles is still open, and asked otherwise: a question
    asked twice costs a line, a lost one is never heard of."""
    tx.run(RELEASE_HELD, session_id=session_id).consume()


# --- what is open or answered ---------------------------------------------------------

# An open conflict that someone resolved meanwhile leaves nothing to ask.
SETTLE = """
MATCH (q:Question {project_id: $project, kind: 'conflict', status: 'open'})
WHERE NOT EXISTS {
  MATCH (q)-[:ABOUT]->(a:Learning)-[:CONFLICTS_WITH]-(b:Learning)
  WHERE a.status IN $served AND b.status IN $served
}
SET q.status = 'settled', q.closed_at = datetime()
"""

# A question about the result of one date, once the task runs after that date.
PASS = """
MATCH (q:Question {project_id: $project, status: 'open'})
WHERE q.only_for < $today AND (q.asked_for = $user OR q.for_user = $user)
  AND (q.task_key = $task_key OR ($task_key IS NULL AND q.task_key IS NULL))
SET q.status = 'passed', q.closed_at = datetime()
"""

OPEN_FOR = """
MATCH (q:Question {for_user: $user, status: 'open'})
WITH q ORDER BY q.created_at DESC, q.rank
""" + ROW

RUN_ROWS = """
MATCH (q:Question {project_id: $project})
WHERE (q.asked_for = $user OR q.for_user = $user)
  AND (q.task_key = $task_key OR ($task_key IS NULL AND q.task_key IS NULL))
  AND q.status IN ['open', 'answered', 'not_needed']
WITH q, NOT EXISTS {
  MATCH (q)-[x:INJECTED_AT {channel: 'run'}]->(e:SessionEvent)
  WHERE e.timestamp >= q.answered_at AND e.session_id <> $session_id
} AS fresh
ORDER BY coalesce(q.answered_at, q.created_at) DESC
""" + ROW.rstrip() + ", fresh\n"

# What replaced a learning that rests on the message with the answer.
# What a person said after an answer, about a learning that the answer
# produced or that the question was about.
CHANGED_SINCE = """
MATCH (q:Question)-[r:ANSWERED_IN {status: 'current'}]->(e:SessionEvent)
WHERE q.id IN $ids
CALL (q, e) {
  MATCH (l:Learning)-[:EVIDENCED_BY]->(e) RETURN l
  UNION
  MATCH (q)-[:ABOUT]->(l:Learning) RETURN l
}
MATCH (new:Learning)-[s:SUPERSEDES|CONFLICTS_WITH]->(l)
WHERE new.status IN $served AND s.recorded_at > q.answered_at
  AND (type(s) = 'SUPERSEDES' OR s.reason = $differs)
  AND (new.scope = 'project' OR new.user_id = $user)
RETURN q.id AS id, l.statement AS was, new.display_id AS display_id,
       new.statement AS statement
"""


def settle(session, project: str) -> None:
    session.execute_write(
        lambda tx: tx.run(SETTLE, project=project, served=serving.SERVED).consume())


def pass_by(session, project: str, user: str, task_key: str | None) -> None:
    """A run of the task starts: what only an earlier date's result needed
    is no question any more. Until then it waits for the person, who may
    answer on the day after."""
    session.execute_write(lambda tx: tx.run(
        PASS, project=project, user=user, task_key=task_key, today=today()).consume())


def open_for(run, user: str) -> list[dict]:
    """The questions that wait for a person, in every project, newest first."""
    return [_row(r) for r in run(OPEN_FOR, user=user)] if user else []


def for_run(run, project: str, user: str, task_key: str | None, session_id: str) -> list[dict]:
    """Earlier questions of this task and person, for a new run of it."""
    rows = []
    for r in run(RUN_ROWS, project=project, user=user, task_key=task_key,
                 session_id=session_id):
        rows.append({**_row(r), "fresh": bool(r["fresh"]) and r["q"]["status"] != "open"})
    closed = [q for q in rows if q["status"] != "open"]
    kept = ([q for q in closed if q["fresh"]]
            + [q for q in closed if not q["fresh"]])[:RUN_ANSWERS]
    changed: dict[str, dict] = {}
    if kept:
        for c in run(CHANGED_SINCE, ids=[q["id"] for q in kept], served=serving.SERVED,
                     differs=serving.DIFFERS, user=user):
            q = next(q for q in kept if q["id"] == c["id"])
            # One message can answer several questions; only a learning that
            # shares the answer's words is about this one.
            if compare(c["was"], f"{q['text']} {q.get('quote') or ''} {q['answer']}"):
                changed[c["id"]] = c
    for q in kept:
        q["changed"] = changed.get(q["id"])
    return kept + [q for q in rows if q["status"] == "open"]


def _suggestion(q: dict) -> str:
    if not q["suggested"]:
        return ""
    s = q["suggested"][0]
    return f" {s['by']} suggested: “{s['quote']}”"


def _put_off(q: dict) -> str:
    return " They put it off" + (f" (“{q['put_off_words']}”)" if q.get("put_off_words") else "")


def _quoted(q: dict) -> str:
    return "".join(f" About #{a['display_id']}: “{episodes.clip(a['statement'], 160)}”"
                   for a in q["about"] if a["status"] in serving.SERVED)


def render_run(rows: list[dict], user: str) -> str:
    """The block beside the instructions of a run: what was answered, and
    what still waits."""
    closed = [q for q in rows if q["status"] != "open"]
    waiting = [q for q in rows if q["status"] == "open"]
    lines = []
    if closed:
        lines.append("Answers to questions that earlier runs of this task asked:")
        for q in closed:
            new = "new since the last run · " if q["fresh"] else ""
            once = f"asked about {q['only_for']} alone · " if q.get("only_for") else ""
            lines.append(f"- {q['display_id']} · {new}{once}“{q['text']}” {said(q)}.{_suggestion(q)}")
            if q.get("changed"):
                lines.append(f"  Changed since then: #{q['changed']['display_id']} "
                             f"“{q['changed']['statement']}” Follow this one.")
        lines.append(
            "These are a person's decisions, in the words they used. Apply them as far as the "
            "words go, without asking for confirmation, also where the data does not show them. "
            "An answer about one date or one occasion holds for that one only.")
    if waiting:
        lines.append("Questions that still wait for an answer, so do not ask them again:")
        lines += [f"- {q['display_id']} · asked {episodes.age(q['created_at'])} · “{q['text']}”"
                  + (f" Until it is answered: {q['meanwhile']}" if q.get("meanwhile") else "")
                  + (f" It waits for {q['for_user']}." if q["for_user"] != user else "")
                  + (_put_off(q) + ", so leave it out of the report." if q.get("put_off_at")
                     else "")
                  + _suggestion(q) for q in waiting]
        lines.append("Keep to what was done until now for these, unless it could be wrong today. "
                     "What was done for one date or one occasion ended with it.")
    return "\n".join(lines)


ANSWERING = (
    "When the person answers one, in any words and in any message of this session, call "
    "answer_question with the words they used, once for each question they answer, before you "
    "go on. Do that too when they put one off (outcome later) or name who should decide "
    "(outcome ask_someone_else). Never answer one yourself, from a file, or from the data."
)


def listed(rows: list[dict], project: str) -> list[dict]:
    """The questions that ``render_session`` writes out."""
    return ([q for q in rows if q["project_id"] == project][:SESSION_ROWS + SESSION_SHORT]
            + [q for q in rows if q["project_id"] != project][:ELSEWHERE_ROWS])


def for_screen(rows: list[dict], project: str) -> str:
    """The same questions as the person reads them on the screen, without
    the ones they put off."""
    rows = [q for q in rows if not q.get("put_off_at")]
    shown = listed(rows, project)
    if not shown:
        return ""
    many = len(rows) > 1
    lines = [f"{len(rows)} question{'s' if many else ''} from scheduled runs "
             f"{'wait' if many else 'waits'} for you:"]
    lines += [f"{q['display_id']}. {q['text']}"
              + (f" ({q['project_id']})" if q["project_id"] != project else "") for q in shown]
    if len(rows) > len(shown):
        lines.append(f"and {len(rows) - len(shown)} more")
    return "\n".join(lines)


def render_session(rows: list[dict], project: str, user: str) -> str:
    """The block at the start of a session that a person opens."""
    here = [q for q in rows if q["project_id"] == project]
    elsewhere = [q for q in rows if q["project_id"] != project]
    lines = []
    if here:
        lines.append(f"Questions that scheduled runs left for {user}:")
        for q in here[:SESSION_ROWS]:
            task = (q.get("task_key") or "").split(":", 1)[-1]
            lines.append(
                f"- {q['display_id']} · {episodes.age(q['created_at'])}"
                + (f" · {task}" if task else "")
                + (f" · from {q['handed_by']}" if q.get("handed_by") else "")
                + f" · “{q['text']}”"
                + (f" Until it is answered: {q['meanwhile']}" if q.get("meanwhile") else "")
                + (" They put it off, so do not raise it." if q.get("put_off_at") else "")
                + _quoted(q) + _suggestion(q))
        lines += [f"- {q['display_id']} · {episodes.age(q['created_at'])} · “{q['text']}”"
                  for q in here[SESSION_ROWS:SESSION_ROWS + SESSION_SHORT]]
    if elsewhere:
        lines.append(f"{'Also' if here else 'Questions'} waiting for {user} in other projects:")
        lines += [f"- {q['display_id']} · {q['project_id']} · “{q['text']}”"
                  for q in elsewhere[:ELSEWHERE_ROWS]]
    left = len(rows) - len(listed(rows, project))
    if left:
        lines.append(f"{left} more: list_questions(everywhere=true) returns them all.")
    if not lines:
        return ""
    if here:
        lines.append("First do what the person asks. When none of it is about these questions, "
                     "end your first reply with one line that names the newest one or two in "
                     "plain words, with their ids. Leave out those they put off.")
    lines.append(ANSWERING)
    return "\n".join(lines)


BY_DISPLAY = "MATCH (q:Question) WHERE q.display_id IN $ids\n" + ROW
_ID = re.compile(r"(?<![\w-])q(\d{1,6})\b", re.I)

ASKED_HERE = """
MATCH (s:Session {session_id: $session_id})-[:ASKED]->(q:Question {status: 'open'})
WHERE (s.scheduled OR s.on_demand) AND NOT EXISTS {
  MATCH (q)-[x:INJECTED_AT {channel: 'prompt'}]->(e:SessionEvent)
  WHERE e.session_id = $session_id
}
WITH q ORDER BY q.rank
""" + ROW


# Both times are compared in the store. Neo4j orders two equal instants by
# their zone, so a time that went through the driver ("UTC") can come after
# the one it was read from ("Z").
SHOWN_BEFORE = """
MATCH (message:SessionEvent {event_id: $event_id})
UNWIND $ids AS id
MATCH (q:Question {id: id})-[:INJECTED_AT]->(e:SessionEvent)
WHERE e.session_id = message.session_id AND e.timestamp < message.timestamp
RETURN DISTINCT q.id AS id
"""


def shown_before(run, ids: list[str], event_id: str) -> set[str]:
    """Which questions a session had shown before one of its messages."""
    return {r["id"] for r in run(SHOWN_BEFORE, ids=ids, event_id=event_id)}


def named(text: str) -> list[str]:
    return list(dict.fromkeys(f"q{int(n)}" for n in _ID.findall(text or "")))


def reachable(q: dict, user: str) -> bool:
    return q["scope"] == "project" or user in (q["for_user"], q["asked_for"])


def for_prompt(run, prompt: str, user: str, session_id: str) -> list[dict]:
    """The questions a person's message names by id, and, when the person
    writes in the session of a run, the ones that run asked."""
    ids = named(prompt)
    rows = [_row(r) for r in run(BY_DISPLAY, ids=ids)] if ids else []
    rows = [q for q in rows if reachable(q, user)]
    seen = {q["id"] for q in rows}
    return rows + [q for q in (_row(r) for r in run(ASKED_HERE, session_id=session_id))
                   if q["id"] not in seen]


def render_prompt(rows: list[dict], user: str, seen: set[str]) -> str:
    """The questions beside a person's message. One that this session shows
    only now is put to the person first: the message may have been written
    somewhere else."""
    lines = ["Questions that this message may answer:"]
    for q in rows:
        state = ("open" if q["status"] == "open" and q["for_user"] == user
                 else f"open, for {q['for_user']}" if q["status"] == "open"
                 else said(q) if q["status"] in ("answered", "not_needed") else q["status"])
        lines.append(f"- {q['display_id']} · {q['project_id']} · “{q['text']}” · {state}."
                     + _quoted(q) + _suggestion(q))
    new = [q["display_id"] for q in rows if q["id"] not in seen and q["status"] == "open"]
    if new:
        lines.append(f"This session had not shown {', '.join(new)} before the message. Tell the "
                     "person what is asked and what you take their answer to be, and wait for "
                     "their yes before you record it.")
    lines.append("A person is here now. " + ANSWERING)
    return "\n".join(lines)


def render_list(rows: list[dict], user: str) -> str:
    if not rows:
        return "No questions."
    lines = []
    for q in rows:
        head = (f"- {q['display_id']} · {q['project_id']} · asked "
                f"{episodes.age(q['created_at'])} · “{q['text']}”")
        if q["status"] == "open":
            head += (" · open" + (f" for {q['for_user']}" if q["for_user"] != user else "")
                     + (f". Until it is answered: {q['meanwhile']}" if q.get("meanwhile") else ""))
        else:
            head += f" · {said(q)}"
        lines.append(head + _quoted(q) + _suggestion(q))
    return "\n".join(lines + [ANSWERING])


LISTED = """
MATCH (q:Question)
WHERE (q.for_user = $user OR q.asked_for = $user)
  AND ($everywhere OR q.project_id = $project)
  AND q.status IN $statuses
WITH q ORDER BY q.created_at DESC LIMIT 30
""" + ROW


def listing(run, write, *, user: str, project: str, answered: bool = False,
            everywhere: bool = False, tool_use_id: str | None = None) -> str:
    """What ``list_questions`` does, and a record that the session saw them."""
    rows = [_row(r) for r in run(LISTED, user=user, project=project, everywhere=everywhere,
                                 statuses=["answered", "not_needed"] if answered else ["open"])]
    calls = (run(presence.CALL, user=user, tool="list_questions", tool_use_id=tool_use_id)
             if tool_use_id else [])
    if calls and rows:
        write(record_shown, calls[0]["event_id"], rows, "tool")
    return render_list(rows, user)


# --- answering ------------------------------------------------------------------------

OUTCOMES = ("answered", "ask_someone_else", "not_needed", "later")

TYPED = """
MATCH (:Session {session_id: $session_id})-[:HAS_EVENT]->(e:SessionEvent)
WHERE e.event_name = 'UserPromptSubmit'
RETURN e.event_id AS event_id, e.prompt AS prompt,
       CASE WHEN e.user_id <> $user THEN 'other' ELSE coalesce(e.prompt_origin, 'user') END AS origin,
       e.attended AS attended, e.timestamp AS at
ORDER BY e.timestamp
"""

PEOPLE = """
MATCH (:Project {id: $project})-[:HAS_SESSION]->(s:Session)
WHERE s.user_id IS NOT NULL AND s.user_id <> 'unknown'
RETURN DISTINCT s.user_id AS user ORDER BY user
"""

REPLACE = """
MATCH (q:Question {id: $id})-[old:ANSWERED_IN {status: $status}]->(:SessionEvent)
WHERE $status = 'current' OR old.by = $by
SET old.status = 'replaced'
"""

ANSWER = """
MATCH (q:Question {id: $id})
MATCH (e:SessionEvent {event_id: $event_id})
CREATE (q)-[:ANSWERED_IN {answer: $answer, quote: $quote, by: $by, at: datetime(),
                          status: $status, source: $source}]->(e)
"""

CLOSE = """
MATCH (q:Question {id: $id})
SET q.status = $status, q.answer = $answer, q.quote = $quote, q.answered_by = $by,
    q.answered_at = datetime()
"""

HAND_OVER = """
MATCH (q:Question {id: $id})
SET q.for_user = $to, q.handed_by = $by, q.handed_at = datetime()
REMOVE q.reminded_at, q.put_off_at, q.put_off_words
"""

# Mails stop naming it. Runs see what the person said about the meantime.
PUT_OFF = """
MATCH (q:Question {id: $id})
SET q.put_off_at = datetime(), q.reminded_at = datetime(),
    q.put_off_words = $words
"""

LOCK = """
MATCH (q:Question {id: $id}) SET q._uam_lock = true REMOVE q._uam_lock
RETURN q.status AS status, q.answer AS answer, q.quote AS quote
"""

# A message that opens like this leaves the question open.
_UNDECIDED = re.compile(
    r"\s*(?:i\s+(?:do\s*n[o'’]?t|do\s+not)\s+know|(?:i\s*['’]?a?m\s+)?not\s+sure|no\s+idea"
    r"|later\b|not\s+now|let\s+me\s+(?:think|check|get\s+back)"
    r"|i\s*(?:['’]ll|\s+will|\s+need\s+to|\s+have\s+to)\s+(?:think|check|ask|get\s+back))", re.I)
_ASK = re.compile(r"\b(?:ask|check\s+with|talk\s+to)\s+([A-Z][\w@-]*(?:\.[\w@-]+)*)")


def _folded(text: str) -> str:
    text = unicodedata.normalize("NFKC", text or "").casefold()
    for a, b in (("’", "'"), ("‘", "'"), ("“", '"'), ("”", '"')):
        text = text.replace(a, b)
    return " ".join(text.split())


def find_quote(prompts: list[dict], quote: str, display_id: str, scheduled: bool) -> dict | None:
    """The newest message of a person in the session that holds ``quote``.

    The first prompt of a scheduled session is the schedule's, whatever tag
    it came with. In a session the harness calls unattended, a message
    counts when it opens with a question's number, as the mail asks for, and
    names this one. A cron's ``claude -p`` opens with the work.
    """
    wanted = _folded(quote).strip(" \"'")
    if not re.search(r"\w", _ID.sub("", wanted)):
        return None
    for index in range(len(prompts) - 1, -1, -1):
        p = prompts[index]
        if p["origin"] != "user" or (scheduled and index == 0):
            continue
        if p["attended"] is False and not (
                _ID.match(p["prompt"].lstrip(" #*-")) and display_id in named(p["prompt"])):
            continue
        if re.search(rf"(?<!\w){re.escape(wanted)}(?!\w)", _folded(p["prompt"])):
            return p
    return None


def person(run, project: str, name: str) -> list[str]:
    """The people of a project that ``name`` can mean."""
    wanted = (name or "").strip().lower()
    known = [r["user"] for r in run(PEOPLE, project=project)]
    if wanted in (k.lower() for k in known):
        return [k for k in known if k.lower() == wanted]
    first = re.split(r"[\s@]", wanted)[0] if wanted else ""
    return [k for k in known if first and first in re.split(r"[.@_+-]", k.lower())]


def _same_words(a: dict, b: dict) -> bool:
    return _folded(words(a)) == _folded(words(b))


def store_answer(tx, q: dict, *, by: str, event_id: str, answer: str, quote: str,
                 outcome: str, source: str) -> str:
    """Write an answer inside the caller's transaction: ``closed`` when it
    came from the person the question was for, ``suggested`` otherwise,
    ``known`` when it changes nothing, ``overtaken`` when ``q`` is out of date. The learning job never replaces an
    answer that is there."""
    now = tx.run(LOCK, id=q["id"]).single()
    own = by == q["for_user"]
    if source == "extraction" and now["status"] != "open":
        how = "known"
    elif own and ((now["status"], now["answer"], now["quote"])
                  != (q["status"], q.get("answer"), q.get("quote"))):
        how = "overtaken"  # answered in another session since ``q`` was read
    elif (own and now["status"] in ("answered", "not_needed")
          and _same_words(now, {"answer": answer, "quote": quote})):
        how = "known"
    else:
        how = "closed" if own else "suggested"
        link = "current" if own else "suggested"
        tx.run(REPLACE, id=q["id"], status=link, by=by).consume()
        tx.run(ANSWER, id=q["id"], event_id=event_id, by=by, answer=answer, quote=quote,
               status=link, source=source).consume()
        if own:
            tx.run(CLOSE, id=q["id"], status=outcome, answer=answer, quote=quote,
                   by=by).consume()
    return how


def answer(run, write, *, user: str, project: str, ref: str, quote: str,
           text: str | None = None, outcome: str = "answered", to: str | None = None,
           replaces: bool = False, tool_use_id: str | None = None) -> str:
    """What ``answer_question`` does, apart from the MCP plumbing."""
    outcome = (outcome or "answered").strip().lower()
    if outcome not in OUTCOMES:
        return f"outcome must be one of {', '.join(OUTCOMES)}."
    ids = named(ref) if ref else []
    rows = [_row(r) for r in run(BY_DISPLAY, ids=ids)] if len(ids) == 1 else []
    q = rows[0] if rows and reachable(rows[0], user) else None
    if q is None:
        return f"No question {ref}. list_questions() returns the open ones. Nothing changed."
    name = q["display_id"]
    try:
        who = presence.caller(run, user, "answer_question", tool_use_id)
    except presence.Refused as exc:
        return f"{exc} {name} stays as it is."
    if q["status"] in ("settled", "withdrawn", "held"):
        return f"{name} is {q['status']} and needs no answer. Nothing changed."
    found = find_quote(run(TYPED, session_id=who.session_id, user=user), quote, name,
                       who.scheduled)
    if found is None or presence.agent_wrote(run, user, found):
        return (f"The quote is not in a message that a person wrote in this session, so {name} "
                "stays as it is. Copy the words of theirs that answer it, or ask them.")
    if (outcome == "ask_someone_else" and q["for_user"] != user and q["for_user"] in
            [p for p in person(run, q["project_id"], to or "")]):
        return f"{name} waits for {q['for_user']} already. Nothing changed."
    if not shown_before(run, [q["id"]], found["event_id"]):
        if q["status"] in ("answered", "not_needed"):
            return (f"{name} has an answer already: {words(q)} Nothing changed. When the "
                    "person's words say the same, that is settled: do not ask them again. When "
                    f"they change it, tell them the question (“{q['text']}”) and that answer, and "
                    "call this again with replaces true and the words of their reply.")
        return (f"This session had not shown {name} when the person wrote that. Put it to them "
                f"now: “{q['text']}” Say what you take their answer to be, and call this again "
                "with the words of their reply. Nothing changed.")
    if len(plain(quote)) > QUOTE_CHARS:
        return (f"The quote is longer than {QUOTE_CHARS} characters. Copy only the part that "
                f"answers {name}, with every limit in it. Nothing changed.")
    quote = clean(quote, QUOTE_CHARS)
    text = clean(text or "", ANSWER_CHARS) or quote
    owner = q["for_user"] == user
    asked = _ASK.search(quote) if outcome == "answered" else None
    asked = asked and [p for p in person(run, q["project_id"], asked[1]) if p != user] and asked[1]
    undecided = outcome == "answered" and not asked and _UNDECIDED.match(_ID.sub("", quote).lstrip(" :,.-"))
    if undecided and owner and q["status"] == "open":
        outcome = "later"  # what they do say then holds until they decide
    if outcome == "later":
        if not owner or q["status"] != "open":
            return f"{name} is not open for {user}. Nothing changed."

        def put_off(tx):
            tx.run(PUT_OFF, id=q["id"], words=quote).consume()
            tx.run(ANSWER, id=q["id"], event_id=found["event_id"], by=user, quote=quote,
                   answer=text, status="put_off", source="tool").consume()

        write(put_off)
        return (f"{name} stays open, and no mail names it again. "
                + "Later runs see these words of theirs. The person can answer it in any session."
                + (f" It counts as put off, because “{quote}” leaves it undecided. When they did "
                   "decide it, call this again with the words that do." if undecided else ""))
    if outcome == "ask_someone_else":
        if not owner:
            return f"{name} is for {q['for_user']}, who can pass it on. Nothing changed."
        if q["scope"] == "user":
            return f"{name} is about {user}'s own preferences, so nobody else gets it."
        people = [p for p in person(run, q["project_id"], to or "") if p != user]
        if len(people) != 1:
            known = ", ".join(people or [p["user"] for p in run(PEOPLE, project=q["project_id"])
                                         if p["user"] != user])
            return (f"{name} stays open for {user}: {to or 'nobody'} "
                    + ("could be " if people else "is not a known user of the project. It has: ")
                    + (known or "nobody else") + ". Tell the person.")

        def hand(tx):
            tx.run(HAND_OVER, id=q["id"], to=people[0], by=user).consume()
            tx.run(ANSWER, id=q["id"], event_id=found["event_id"], by=user, quote=quote,
                   answer=f"passed on to {people[0]}", status="handed_over",
                   source="tool").consume()

        write(hand)
        return (f"{name} now waits for {people[0]}, who sees it at the start of their next "
                f"session in {q['project_id']}. No email goes to them. Say so to the person.")
    if undecided:
        return (f"“{quote}” decides nothing about {name}. Nothing changed. When the person said "
                "more than that, quote the part that decides it.")
    if asked:
        return (f"“{quote}” names {asked}, who works on {q['project_id']}. To pass "
                f"{name} on, call this again with outcome ask_someone_else and to "
                f"\"{asked}\". When that is one part of the question, quote the words that "
                f"decide the rest.")
    before = q if q["status"] in ("answered", "not_needed") else None
    if (before and owner and not replaces
            and not _same_words(before, {"answer": text, "quote": quote})):
        return (f"{name} has an answer already: {words(before)} Nothing changed. When the "
                "words you quote change that, call this again with replaces true. Later runs then "
                "see both, the newest first. When you are not sure that they meant this "
                "question, ask them.")
    how = write(lambda tx: store_answer(tx, q, by=user, event_id=found["event_id"], answer=text,
                                        quote=quote, outcome=outcome, source="tool"))
    if how == "overtaken":
        return (f"{name} was answered in another session just now. Nothing changed. Read that "
                "answer with list_questions(answered=true), and tell the person.")
    if how == "known":
        return f"{name} already has this answer. Nothing changed."
    if how == "suggested":
        state = "stays open" if before is None else "keeps the answer it has"
        return (f"{name} is for {q['for_user']}, so it {state}. What {user} said is kept beside "
                f"it, and {q['for_user']} and later runs will see it.")
    lines = [f"{name} is " + ("closed as not needed." if outcome == "not_needed"
                              else "answered: " + words({"answer": text, "quote": quote}))]
    if before:
        lines.append(f"It replaces the earlier answer: {words(before)} Tell the person what "
                     "changed.")
    lines.append("Later runs receive the question and these words. Repeat them to the person "
                 "briefly, so they can correct them. When the two do not say what was decided, "
                 "ask for it in one sentence, and call this again with that and replaces true."
                 if outcome == "answered" else "Tell the person.")
    current = [a for a in q["about"] if a["status"] in serving.SERVED]
    if current and outcome == "answered":
        lines.append("It is about " + " and ".join(
            f"#{a['display_id']} (“{episodes.clip(a['statement'], 160)}”)" for a in current)
            + ". Where the answer says otherwise, also call revise_learning with that id.")
    others = [o for o in open_for(run, user) if o["id"] != q["id"]]
    seen = shown_before(run, [o["id"] for o in others], found["event_id"])
    rest = [o for o in others if o["id"] in seen]
    if rest:
        lines.append("Still open: " + "; ".join(
            f"{o['display_id']} “{episodes.clip(o['text'], 100)}”" for o in rest[:5])
            + ". Did the message answer one of these too?")
    return "\n".join(lines)


# --- the learning job -------------------------------------------------------------------

FOR_WINDOW = """
MATCH (q:Question)-[:INJECTED_AT]->(shown:SessionEvent) WHERE shown.session_id = $session_id
WITH DISTINCT q WHERE q.for_user = $owner OR EXISTS {
  MATCH (q)-[r:ANSWERED_IN]->(e:SessionEvent) WHERE e.event_id IN $event_ids }
OPTIONAL MATCH (q)-[r:ANSWERED_IN]->(e:SessionEvent)
WHERE e.event_id IN $event_ids AND r.status IN ['current', 'suggested']
WITH q, collect({event_id: e.event_id, answer: r.answer, quote: r.quote, by: r.by})[0] AS here
WHERE q.status = 'open' OR here.event_id IS NOT NULL
""" + ROW.rstrip() + ", here\n"

WINDOW_INSTRUCTIONS = """\

The session was shown questions that earlier unattended runs asked. They
are listed under "Questions in this session". Also return:
- answers: the open ones that the session's owner answered in a message
  of the window, each as {"question": "<id>", "message": "<id of the
  user's message>", "quote": "<their words, copied exactly, with every
  limit they gave>", "answer": "<what they agreed to, when words such as
  yes do not say it>" | null}
  Skip a question they left undecided, passed on to someone else, or
  only talked about, and one whose answer is already recorded.
An answer states something about the work in few words. When it should
change how later work is done, return it as a learning as well: join the
question and the answer into one statement, and cite the user's message.
Add no limit, scope, or name to it that they did not say or agree to.
Skip that for a question of another project, and for an answer that holds
for one occasion only.
"""


def for_window(run, session_id: str, owner: str, event_ids: list[str]) -> list[dict]:
    return [{**_row(r), "here": r["here"] if (r["here"] or {}).get("event_id") else None}
            for r in run(FOR_WINDOW, session_id=session_id, owner=owner, event_ids=event_ids)]


def window_part(rows: list[dict], refs: dict, project: str) -> str:
    """The questions as the extraction prompt lists them."""
    by_event = {item.event_id: ref for ref, item in refs.items()}
    lines = ["Questions in this session:"]
    for q in rows:
        state = "open"
        if q["here"]:
            ref = by_event.get(q["here"]["event_id"], "an earlier message")
            state = f"answered in {ref}, already recorded: {words(q['here'])}"
        other = f" · of another project, {q['project_id']}" if q["project_id"] != project else ""
        lines.append(f"- {q['display_id']}{other} · {q['text']} · {state}")
    return "\n".join(lines)


def check_answers(raw, rows: list[dict], refs: dict, run, session_id: str,
                  owner: str) -> list[dict]:
    """The learning job's ``answers`` through the checks in code: an open
    question the session was shown, a message its owner typed, and a quote
    that stands in that message."""
    waiting = {q["display_id"]: q for q in rows if q["status"] == "open" and not q["here"]}
    if not waiting or not isinstance(raw, list):
        return []
    state = run("MATCH (s:Session {session_id: $id}) RETURN coalesce(s.scheduled, s.on_demand, false) AS s",
                id=session_id)
    scheduled = bool(state and state[0]["s"])
    typed = run(TYPED, session_id=session_id, user=owner)
    found = []
    for entry in raw:
        if not isinstance(entry, dict):
            continue
        q = waiting.get((named(str(entry.get("question") or "")) or [""])[0])
        ref = str(entry.get("message") or "").strip().lstrip("#[").rstrip("]").lower()
        message, quote = refs.get(ref), str(entry.get("quote") or "")
        if q is None or message is None or message.role != "user":
            continue
        event = find_quote(typed, quote, q["display_id"], scheduled)
        if (event is None or event["event_id"] != message.event_id
                or not shown_before(run, [q["id"]], event["event_id"])):
            continue
        if _UNDECIDED.match(_ID.sub("", quote).lstrip(" :,.-")):
            continue
        asked = _ASK.search(quote)
        if asked and person(run, q["project_id"], asked.group(1)):
            continue
        waiting.pop(q["display_id"])
        found.append({"q": q, "event_id": message.event_id, "quote": clean(quote, QUOTE_CHARS),
                      "answer": clean(entry.get("answer") or quote, ANSWER_CHARS)})
    return found
