# /// script
# requires-python = ">=3.12,<3.15"
# dependencies = [
#   "langgraph==1.2.19",
#   "langgraph-checkpoint-sqlite==3.1.3",
#   "neo4j>=5.26.0",
#   "litellm>=1.0",
#   "fastembed>=0.4",
#   "detect-secrets>=1.5",
# ]
#
# [tool.uv]
# constraint-dependencies = [
#   "aiosqlite==0.22.1",
#   "distro==1.9.0",
#   "httpcore2==2.16.0",
#   "httpx2==2.16.0",
#   "jsonpatch==1.41",
#   "jsonpointer==3.8",
#   "langchain-core==1.7.4",
#   "langchain-protocol==0.0.20",
#   "langgraph-checkpoint==4.3.1",
#   "langgraph-prebuilt==1.1.1",
#   "langgraph-sdk==0.4.11",
#   "langsmith==0.14.17",
#   "orjson==3.13.0",
#   "ormsgpack==1.13.0",
#   "requests-toolbelt==1.0.0",
#   "sqlite-vec==0.1.9",
#   "truststore==0.10.5",
#   "uuid-utils==0.19.0",
#   "websockets==17.4",
#   "xxhash==4.0.2",
#   "zstandard==0.25.0",
# ]
# ///
"""The monthly renewal-risk review.

  uv run review.py run                 start the review, or go on after an outage
  uv run review.py resume              go on with every review that has not ended, and start none
  uv run review.py resume --deadline   close it with the answers that are there
  uv run review.py status              what it waits for
  uv run review.py deploy              link the rule steps to the learnings they were written from

A monthly job calls `run`, and a daily job calls `resume`. A review that an outage stopped goes on after its last
finished step. One that waits for people looks for their answers, which they give in a session of their
own with Claude Code, and goes on for every owner who has answered everything.
"""
from __future__ import annotations

import argparse
import os
import subprocess
import sys
import uuid
from calendar import monthrange
from datetime import date, timedelta
from pathlib import Path

import memory
import steps

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "hooks"))
WORKERS = 256       # more than there are drafters; drafter.py limits the model calls


def first_input(as_of: str) -> dict:
    """From the day after ``as_of`` to the end of the next month."""
    day = date.fromisoformat(as_of)
    year, month = (day.year + 1, 1) if day.month == 12 else (day.year, day.month + 1)
    return {"run_id": run_id(as_of), "as_of": as_of, "window_start": (day + timedelta(1)).isoformat(),
            "window_end": date(year, month, monthrange(year, month)[1]).isoformat(), "findings": {}}


def run_id(as_of: str) -> str:
    return f"{memory.WORKFLOW}-{as_of[:7]}"


def mail(to: str, subject: str, body: str) -> bool:
    """One-way mail from the agent's own account. False when no account is set or the server refused it. It goes to
    the address in the settings, unless REVIEW_MAIL_OWNERS=1: the sample data's addresses belong to nobody we know."""
    import notices
    try:
        account = notices.account()
        if account is None:
            return False
        if os.getenv("REVIEW_MAIL_OWNERS") == "1":
            account.to = to
        else:
            subject = f"[for {to}] {subject}"
        notices.send(account, notices.message(account, subject, body, f"<{uuid.uuid4().hex}@{memory.WORKFLOW}>"))
        return True
    except Exception as error:
        print(f"mail to {to}: {error}", file=sys.stderr)
        return False


def ask_owners(state) -> None:
    """Leaves the questions of every paused branch. A second call finds them there and adds nothing."""
    for pending in state.interrupts:
        owner, notes = pending.value["owner"], pending.value["notes"]
        new = memory.leave_questions(state.values["run_id"], owner, notes)
        if new:
            mail(owner, f"Renewals: {len(new)} question{'s' if len(new) > 1 else ''} for you", owner_mail(new))


def owner_mail(asked: list[dict]) -> str:
    import notices
    return ("\n\n".join(f"{q['question']}: {notices.unlinked(q['text'])}" for q in asked)
            + f"\n\nTo answer, start a session on {memory.project()} in Claude Code, on your computer or through Remote "
              "Control, and name the question's number. Replies to this mail are not read.")


def ready(state, deadline: bool) -> dict:
    """The answers of every owner who has none left to give. At the deadline, of all."""
    out = {}
    for pending in state.interrupts:
        owner, notes = pending.value["owner"], pending.value["notes"]
        said = memory.answers(state.values["run_id"], owner)
        waiting = [n for n in notes if (said.get(n["customer_id"]) or {"status": "open"})["status"] == "open"]
        if deadline or not waiting:
            out[pending.id] = memory.decisions(owner, notes, said)
    return out


def advance(graph, given, config, recorder) -> None:
    """Runs the graph until it ends, pauses, or fails, and records each step."""
    for task in graph.stream(given, config, stream_mode="tasks", durability="sync"):
        if "result" not in task and "error" not in task:
            continue
        if task.get("error"):
            recorder.failure(task["name"], str(task["error"]))
        elif task["name"] == "draft_note":
            recorder.drafter(task["result"]["notes"][0])
        elif not task.get("interrupts"):
            recorder.step(task["name"], task["result"])


def describe(state) -> str:
    values = state.values
    if not values:
        return "No review has started."
    about = f"The monthly renewal-risk review of the {len(values.get('due', []))} customers whose terms end from " \
            f"{values['window_start']} to {values['window_end']}"
    if state.interrupts:
        waits = {p.value["owner"]: len(p.value["notes"]) for p in state.interrupts}
        return (f"{about} has {len(values['notes'])} notes. {sum(waits.values())} need a decision, and it waits for "
                + ", ".join(f"{owner} ({count})" for owner, count in sorted(waits.items())) + ".")
    if state.next:
        return f"{about} stopped before {', '.join(sorted(set(state.next)))}. Run it again to go on."
    said = [d["status"] for d in values.get("decisions", [])]
    return (f"{about} is finished. Of {len(said)} questions to account executives, {said.count('not reviewed')} got no "
            f"answer. Offers that need approval from finance: {sum(o['needs_approval'] for o in values.get('offers', []))}.")


def run(graph, config, as_of: str, deadline: bool, folder: Path) -> str:
    recorder = memory.Recorder(run_id(as_of))
    state = graph.get_state(config)
    if not state.values:
        recorder.write(("SessionStart", {"source": "startup"}))
        given = first_input(as_of)
    elif state.interrupts:
        ask_owners(state)
        answers = ready(state, deadline)
        if not answers:
            return describe(state)
        from langgraph.types import Command
        given = Command(resume=answers)
    elif state.next:
        given = None
    else:
        return finish(state, folder)
    try:
        advance(graph, given, config, recorder)
    finally:
        state = graph.get_state(config)
        recorder.stop(describe(state))
    ask_owners(state)
    return describe(state) if state.next else finish(state, folder)


def unfinished(graph, saver) -> list[str]:
    """The days of the reviews that have not ended, the oldest first."""
    threads = {saved.config["configurable"]["thread_id"] for saved in saver.list(None)}
    states = [graph.get_state({"configurable": {"thread_id": thread}}) for thread in threads]
    return sorted(state.values["as_of"] for state in states if state.next and state.values)


def resume(graph, saver, deadline: bool, folder: Path) -> str:
    """For the daily job. It goes on with every review that has not ended, in whichever month it began, and starts none."""
    days = unfinished(graph, saver)
    return "\n".join(run(graph, settings(day), day, deadline, folder) for day in days) or "No review is waiting."


def settings(as_of: str) -> dict:
    return {"configurable": {"thread_id": run_id(as_of)}, "max_concurrency": WORKERS}


def finish(state, folder: Path) -> str:
    path = folder / f"{state.values['run_id']}.md"
    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(state.values["report"])
        mail(memory.REVOPS, "The renewal-risk review is finished", state.values["report"])
    return f"{describe(state)} The report: {path}"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("command", choices=["run", "resume", "status", "deploy"])
    parser.add_argument("--as-of", default=date.today().isoformat(), help="the day of the review; the sample data ends "
                                                                          "on 2026-08-21")
    parser.add_argument("--deadline", action="store_true")
    parser.add_argument("--folder", type=Path, default=Path("reviews"), help="for the saved state and the reports")
    args = parser.parse_args()
    os.environ["UAM_HARNESS"] = "langgraph"
    os.environ["LANGSMITH_TRACING"] = os.environ["LANGCHAIN_TRACING_V2"] = "false"
    from common import load_env
    load_env()
    if args.command == "deploy":
        here = Path(__file__).parent
        version = subprocess.run(["git", "-C", str(here), "rev-parse", "--short", "HEAD"], capture_output=True,
                                 text=True).stdout.strip() or "unknown"
        for link in memory.link_steps(steps.COMPILED_FROM, version):
            print(f"{link['step']} <- #{link['learning']}")
        return
    from langgraph.checkpoint.sqlite import SqliteSaver

    import workflow
    args.folder.mkdir(parents=True, exist_ok=True)
    with SqliteSaver.from_conn_string(str(args.folder / "state.db")) as saver:
        graph = workflow.build().compile(checkpointer=saver)
        config = settings(args.as_of)
        if args.command == "resume":
            print(resume(graph, saver, args.deadline, args.folder))
        elif args.command == "status":
            print(describe(graph.get_state(config)))
        else:
            print(run(graph, config, args.as_of, args.deadline, args.folder))


if __name__ == "__main__":
    main()
