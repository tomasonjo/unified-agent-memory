# /// script
# requires-python = ">=3.11,<3.15"
# dependencies = ["neo4j>=5.26.0", "litellm>=1.0", "fastembed>=0.4", "detect-secrets>=1.5"]
# ///
"""Puts an empty memory graph in the state that the example starts from.

  NEO4J_DATABASE=<an empty database> uv run sample_memory.py

It writes four learnings of the renewal team, as their sessions left them
early in September 2026, and the instructions of one task that cites two of
them. It stops when the project has learnings already.
"""
from __future__ import annotations

import os
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "hooks"))

import episodes  # noqa: E402
import extract_memory as em  # noqa: E402
import learnings  # noqa: E402
import serving  # noqa: E402
import tasks  # noqa: E402
from common import append_event, load_env, project_id  # noqa: E402

SAID = [
    ("maria@company.com", "2026-03-05", "fact", "project",
     "Finance counts a customer that another customer bought as kept in its renewal rate."),
    ("alex@company.com", "2026-08-26", "fact", "project",
     "Since July 1, 2026, finance counts a customer that another customer bought as kept only when the buyer's next "
     "contract shows the bought company's seats."),
    ("maria@company.com", "2026-08-28", "pitfall", "project",
     "Do not treat every discount above 20 percent as needing finance's approval. It is needed only when the term is "
     "also longer than 12 months."),
    ("sam@company.com", "2026-06-10", "pitfall", "project",
     "Contract events can be missing the morning after the nightly load timed out. Check again the next day before "
     "reporting a drop."),
]
TASK = {"name": "renewal-report", "title": "Quarterly renewal report", "instructions": """\
Write the renewal report for the quarter named in the prompt.

1. List the customers whose term ends in the quarter.
2. Count a customer that another customer bought as kept only when the
   buyer's next contract shows the bought company's seats. [{alex}]
3. List the open quotes that need finance's approval: a discount above 20
   percent and a term longer than 12 months. [{maria}]
4. Compare the rate with the quarter before, and name the customers behind
   the difference."""}
STALE = ("change 2.4.1 of 2026-08-24: the nightly load now retries contract-event writes that time out, so a gap in "
         "the morning is no longer explained by a timeout")


def main() -> None:
    os.environ.setdefault("UAM_PROJECT_ID", "renewal-analysis")
    load_env()
    project = project_id()
    with em.worker_session() as db:
        episodes.ensure_episode_schema(db)
        learnings.ensure_learning_schema(db, True)
        if db.run("MATCH (l:Learning {project_id: $project}) RETURN count(l) AS n", project=project).single()["n"]:
            sys.exit(f"The project {project} has learnings already, so nothing was changed.")
        ids: list[str] = []
        for number, (user, day, kind, scope, text) in enumerate(SAID, start=1):
            os.environ["UAM_USER_ID"] = user
            session, at = f"sample-{number}", datetime.fromisoformat(f"{day}T10:00:00+00:00")
            append_event(db, session, "SessionStart", {"source": "startup", "cwd": os.getcwd()})
            event = append_event(db, session, "UserPromptSubmit", {"prompt": text, "cwd": os.getcwd()})
            db.run("MATCH (e:SessionEvent {session_id: $session}) SET e.timestamp = $at", session=session, at=at)
            item = learnings.Item("m1", event, "user", user, at, text)
            proposal = learnings.Proposal(1, kind, scope, text, "A person said so.", None, None, [item], "user_stated",
                                          (em._embeddings([text]) or [None])[0])
            # Alex's correction replaced what Maria had said in March.
            decision = learnings.Decision("new", proposal) if number != 2 else learnings.Decision(
                "supersede", proposal, {"id": ids[0]}, "2026-07-01", "outdated", settled=True)

            def write(tx):
                tx.run(em.CREATE_RUN, props={"id": f"sample:{number}", "status": "completed"}, event_ids=[]).consume()
                return learnings.write(tx, [decision], f"sample:{number}", session, "1", project, user, {},
                                       lambda count: range(number, number + count)).ids
            ids += db.execute_write(write)
        db.run("MATCH (l:Learning {id: $id}) SET l.status = 'stale', l.stale_reason = $reason, "
               "l.stale_at = datetime('2026-08-25'), l.stale_date = date('2026-08-24'), l.stale_change = '2.4.1'",
               id=ids[3], reason=STALE).consume()
        db.run("MERGE (c:DisplayIdCounter {prefix: 'l'}) SET c.value = $n", n=len(SAID)).consume()
        # Sam's session of September 3 worked with Alex's rule.
        os.environ["UAM_USER_ID"] = "sam@company.com"
        event = append_event(db, "sample-sam", "UserPromptSubmit",
                             {"prompt": "What is this quarter's renewal rate so far?", "cwd": os.getcwd()})
        db.execute_write(lambda tx: serving.record_delivery(tx, event, None, "prompt", [ids[1]]))
        tasks.publish(db, project, {**TASK, "instructions": TASK["instructions"].format(alex="l2", maria="l3")},
                      by="alex@company.com")
        for row in db.run("MATCH (l:Learning {project_id: $project}) RETURN l.display_id AS id, l.user_id AS by, "
                          "l.status AS status, l.statement AS text ORDER BY l.display_id", project=project):
            print(f"#{row['id']} {row['by']} · {row['status']} · {row['text']}")


if __name__ == "__main__":
    main()
