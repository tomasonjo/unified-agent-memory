"""What the review reads from the memory graph and writes to it, through the plugin's own modules."""
from __future__ import annotations

import os
import re
import subprocess
import sys
from datetime import date
from pathlib import Path

HOOKS = Path(__file__).resolve().parents[2] / "hooks"
sys.path.insert(0, str(HOOKS))

WORKFLOW = "renewal-risk-review"
REVOPS = "hannah@company.com"      # looks after the customers without an account executive
DRAFTER = "risk-note-drafter"
QUERY = "reading support tickets to judge whether a customer will renew"


def project() -> str:
    from common import project_id
    return project_id()


def session():
    """A session on the memory graph. The caller closes it with ``with``."""
    from contextlib import contextmanager

    from common import graph_driver, neo4j_config

    @contextmanager
    def opened():
        with graph_driver() as driver, driver.session(database=neo4j_config()[3]) as db:
            yield db
    return opened()


# --- what the run reads ------------------------------------------------------------

def search(exclude: list[str]) -> list[dict]:
    """The project's learnings about the drafters' work, without those that the rule steps apply. A person's own
    preferences stay out, because the notes go to other people."""
    import episodes
    import llm
    import serving
    from common import user_id
    try:
        vector = llm.embed_texts([QUERY])[0] if llm.embeddings_ready() else None
    except Exception:
        vector = None               # the text search still works
    with session() as db:
        found = serving.search(episodes.reader(db), QUERY, vector, project(), user_id(), scope="project")
    return [{"id": row["l"]["id"], "display_id": row["l"]["display_id"], "text": serving.render_row(row)}
            for row in found.rows if row["l"]["display_id"] not in exclude]


EARLIER = """
MATCH (q:Question {project_id: $project, task_key: $task})
WHERE q.status IN ['answered', 'not_needed'] AND q.quote IS NOT NULL AND NOT q.id STARTS WITH $run
RETURN toInteger(split(q.id, ':')[2]) AS customer_id, q.for_user AS owner, q.only_for AS day, q.quote AS words
ORDER BY q.only_for
"""


def earlier_answers(run_id: str) -> dict[str, dict]:
    """What the owners said about each customer in the reviews before this one, the newest for each."""
    import tasks
    with session() as db:
        rows = db.run(EARLIER, project=project(), task=tasks.key(project(), WORKFLOW), run=f"question:{run_id}:").data()
    return {str(row["customer_id"]): {"day": row["day"], "text": f"{row['owner']}, review of {row['day']}: {row['words']}"}
            for row in rows}


def changed_rules(compiled_from: dict[str, list[str]]) -> list[dict]:
    """The steps whose learning was replaced, withdrawn, or disputed after the step was written."""
    import episodes
    import tasks
    refs = sorted({ref for sources in compiled_from.values() for ref in sources})
    with session() as db:
        found = tasks.sources(episodes.reader(db), project(), refs)
    return [{"step": step, "learning": ref, "what": found[ref].what, "now": found[ref].now["display_id"]}
            for step, sources in compiled_from.items() for ref in sources
            if ref in found and not found[ref].holds]


LINK_STEPS = """
UNWIND $steps AS step
MERGE (w:WorkflowStep {workflow: $workflow, name: step.name})
SET w.version = $version, w.project_id = $project
WITH w, step
OPTIONAL MATCH (w)-[old:COMPILED_FROM]->(:Learning)
DELETE old
WITH DISTINCT w, step
UNWIND step.compiled_from AS ref
MATCH (l:Learning {project_id: $project, display_id: ref})
MERGE (w)-[:COMPILED_FROM]->(l)
RETURN w.name AS step, l.display_id AS learning
"""


def link_steps(compiled_from: dict[str, list[str]], version: str) -> list[dict]:
    with session() as db:
        return db.run(LINK_STEPS, workflow=WORKFLOW, version=version, project=project(),
                      steps=[{"name": name, "compiled_from": refs} for name, refs in compiled_from.items()]).data()


# --- the questions to the owners ------------------------------------------------------

def day(value: str) -> str:
    when = date.fromisoformat(value)
    return f"{when:%B} {when.day}"


def question_text(note: dict) -> str:
    return (f"{note['name']} (${note['arr_usd']:,.0f} a year, term ends {day(note['end_date'])}): {note['note']} "
            "What do you want to do about this renewal?")


def leave_questions(run_id: str, owner: str, notes: list[dict]) -> list[dict]:
    """One question per note, for the owner's next session. Returns the new ones: a second call adds none."""
    import questions
    import tasks
    from common import user_id
    with session() as db:
        questions.ensure_schema(db)

        def write(tx) -> list[dict]:
            tx.run(questions.LOCK_PROJECT, project=project()).consume()
            stored = {r["id"] for r in tx.run("MATCH (q:Question) WHERE q.id STARTS WITH $run RETURN q.id AS id",
                                              run=f"question:{run_id}:")}
            new = []
            for note in notes:
                key = f"question:{run_id}:{note['customer_id']}"
                if key in stored:
                    continue
                display_id = questions._next_ids(tx, 1)[0]
                text = questions.clean(question_text(note), 500)
                props = {
                    "id": key, "display_id": display_id, "project_id": project(), "for_user": owner,
                    "asked_for": user_id(), "scope": "project", "kind": "question",
                    "task_key": tasks.key(project(), WORKFLOW), "text": text, "title": note["name"],
                    "meanwhile": note.get("meanwhile"),
                    "only_for": note["as_of"], "subject_key": questions.subject_key(text),
                    "status": "open", "rank": len(new) + 1}
                tx.run(questions.CREATE, session_id=run_id, about=[],
                       props={name: value for name, value in props.items() if value is not None}).consume()
                new.append({"question": display_id, "text": text})
            return new
        return db.execute_write(write)


ANSWERS = """
MATCH (q:Question) WHERE q.id STARTS WITH $run AND q.for_user = $owner
RETURN q.id AS id, q.display_id AS question, q.status AS status, q.quote AS words, q.answer AS reading
"""


def answers(run_id: str, owner: str) -> dict[int, dict]:
    """What the owner has said so far, by customer."""
    run = f"question:{run_id}:"
    with session() as db:
        return {int(row["id"][len(run):]): row for row in db.run(ANSWERS, run=run, owner=owner).data()}


OFFER = re.compile(r"\b(?:offer|propose|give|quote)\b[^.!?]*?(\d+(?:\.\d+)?)\s*(?:%|percent)[^.!?]*", re.I)
NEGATED = re.compile(r"\b(?:no|not|never|don't|without)\b", re.I)
TERM = re.compile(r"(\d+)[\s-]*(month|year)", re.I)


def offer_in(words: str | None, quoted_term: int) -> dict | None:
    """A discount that the owner wants to offer. Without a term in their words, the open quote's term counts."""
    for sentence in re.split(r"(?<=[.!?])\s+", words or ""):
        found = OFFER.search(sentence)
        if found and not NEGATED.search(sentence):
            term = TERM.search(sentence)
            months = int(term[1]) * (12 if term[2].lower() == "year" else 1) if term else quoted_term
            return {"discount_pct": float(found[1]), "term_months": months}
    return None


def decisions(owner: str, notes: list[dict], said: dict[int, dict]) -> list[dict]:
    out = []
    for note in notes:
        answer = said.get(note["customer_id"]) or {}
        status = {"answered": "decided", "not_needed": "dismissed"}.get(answer.get("status"), "not reviewed")
        words = answer.get("words") if status != "not reviewed" else None
        offer = offer_in(words, note.get("term_months") or 12) if status == "decided" else None
        out.append({"owner": owner, "customer_id": note["customer_id"], "name": note["name"], "status": status,
                    "question": answer.get("question"), "words": words,
                    "offer": offer, "unclear": bool(words and not offer and re.search(r"\d\s*(?:%|percent)", words))})
    return out


# --- the record of the run ------------------------------------------------------------

class Recorder:
    """Writes the run as a session, with the events that the plugin's hooks write for Claude Code. A memory graph
    that is down costs the record and never the run."""

    def __init__(self, run_id: str):
        self.run_id = run_id

    def write(self, *events: tuple[str, dict], learnings: list[str] = ()) -> None:
        import serving
        from common import append_event, harness
        try:
            with session() as db:
                for name, props in events:
                    event_id = append_event(db, self.run_id, name, {
                        "cwd": os.getcwd(), "harness": harness(), **props})
                if learnings:
                    db.execute_write(lambda tx: serving.record_delivery(
                        tx, event_id, None, "search_learnings", list(learnings)))
        except Exception as error:
            print(f"memory: {error}", file=sys.stderr)

    def step(self, name: str, result: dict) -> None:
        if name == "read_memory":
            rows = result["learnings"]
            self.write(("PostToolUse", {"tool_name": "search_learnings", "tool_input": QUERY,
                                        "tool_response_chars": sum(len(r["text"]) for r in rows)}),
                       learnings=[r["id"] for r in rows])
        else:
            self.write(("PostToolUse", {"tool_name": name, "tool_response_chars": len(str(result))}))

    def drafter(self, note: dict) -> None:
        agent = {"agent_id": f"{self.run_id}:{note['customer_id']}", "agent_type": DRAFTER}
        self.write(("SubagentStart", agent),
                   ("PostToolUse", {**agent, "tool_name": "read_tickets", "tool_input": str(note["customer_id"])}),
                   ("SubagentStop", {**agent, "last_assistant_message": f"{note['risk']}: {note['note']}"}))

    def failure(self, name: str, error: str) -> None:
        self.write(("PostToolUseFailure", {"tool_name": name, "error": error[:500]}))

    def stop(self, text: str) -> None:
        """Ends the turn, and starts the plugin's job that writes the run's episode."""
        self.write(("Stop", {"last_assistant_message": text}))
        try:
            from common import log_file
            job = HOOKS / "extract_memory.py"
            with log_file() as log:
                subprocess.Popen([sys.executable, str(job), "--session", self.run_id], stdin=subprocess.DEVNULL,
                                 stdout=subprocess.DEVNULL, stderr=log, start_new_session=True)
        except Exception as error:
            print(f"memory: {error}", file=sys.stderr)
