"""A task on request: the ``run_task`` tool.

The prompt hook delivers a task's instructions when a prompt names the task,
and a schedule starts runs that nobody attends (``hooks/tasks.py``). This tool
does both when a person asks:

- ``in_chat`` returns the current instructions, for a request in other words
  than the task's name. The agent follows them in the chat, where the person
  can answer, so nothing in the reply speaks of a run that nobody attends.
- ``in_background`` starts Claude Code without a window, in the same folder.
  The new session gets what a scheduled run gets, from the same hooks: the
  custom instructions, the task's instructions, and how to report.

    (:Task)-[:INJECTED_AT {channel: 'tool', version}]->(:SessionEvent)
    (:Session {on_demand: true})-[:STARTED_FROM {request}]->(:SessionEvent)
    (:Session {on_demand: true})-[:RUN_OF {version}]->(:Task)

``STARTED_FROM`` leads to the prompt in which the person asked. A run on
request is not ``scheduled``: the plugin reads a schedule's rhythm from the
scheduled runs, to notice one that did not start.

The server creates the run's Session node first and starts Claude Code with
its id. The hooks of the new session then find it marked from their first
event on.

A run costs money and works unseen, so only a person starts one: the captured
record has to show that a person wrote the latest prompt (``presence.py``). A
run therefore cannot start further runs. It gets no permissions of its own.
What the project's settings do not allow is denied, since nobody can be asked.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import threading
import time
import uuid

import notices
import presence
import questions
import tasks
from common import data_dir, log_file

REQUEST_CHARS = 4000
# A start that fails, for a missing login or an unknown option, fails soon.
# The tool waits this long to be able to say so.
START_WAIT = 5.0
KEEP_LOGS_DAYS = 14

# What tells a ``claude`` that it belongs to another session, or that a person
# attends it.
OF_THE_CALLER = re.compile(
    r"CLAUDECODE$|CLAUDE_(PID|EFFORT|PROJECT_DIR|JOB_DIR|PLUGIN_ROOT|PLUGIN_DATA)$"
    r"|CLAUDE_CODE_(SESSION|CHILD|HOST|MESSAGING|TERMINAL)")

PROMPT = """\
<on-demand-run name="{name}">
A person asked for this run in another session. Nobody is in this one to answer a question or to \
approve a tool call. Do the work without asking, and say in the result what you chose.

{work}
</on-demand-run>"""

# The lock is the prompt's event, so two equal calls start one run.
CREATE = """
MATCH (e:SessionEvent {event_id: $event_id})
SET e._uam_lock = true
REMOVE e._uam_lock
WITH e
MATCH (t:Task {key: $key})
OPTIONAL MATCH (before:Session)-[f:STARTED_FROM]->(e)
WHERE f.request = $request AND f.failed IS NULL AND EXISTS { (before)-[:RUN_OF]->(t) }
WITH e, t, count(before) AS running
FOREACH (_ IN CASE WHEN running = 0 THEN [1] ELSE [] END |
    CREATE (s:Session {session_id: $session_id, user_id: $user, project_id: $project,
                       on_demand: true, created_at: datetime()})
    CREATE (s)-[:STARTED_FROM {request: $request}]->(e)
    CREATE (s)-[:RUN_OF {version: t.version}]->(t)
)
RETURN running = 0 AS created
"""

# A run that did not start leaves nothing behind, unless its hooks had
# already recorded something.
FAILED = """
MATCH (s:Session {session_id: $session_id})-[f:STARTED_FROM]->()
SET f.failed = true
WITH DISTINCT s WHERE NOT EXISTS { (s)-[:HAS_EVENT]->() }
DETACH DELETE s
"""


class NotStarted(RuntimeError):
    """Claude Code did not start, with the reason in words."""


def in_chat(run, write, *, user: str, project: str, name: str,
            tool_use_id: str | None = None) -> str:
    """The current instructions of the task ``name``, and the answers that
    people gave to its earlier runs. Any session may read them."""
    row = tasks.match_name(name, run(tasks.FOR_PROJECT, project=project))
    if row is None:
        return tasks.unknown(run, project, name)
    calls = (run(presence.CALL, user=user, tool="run_task", tool_use_id=tool_use_id)
             if tool_use_id else [])
    session_id, event_id = ((calls[0]["session_id"], calls[0]["event_id"]) if calls
                            else ("", None))
    blocks = [tasks.deliver(run, write, project, row, session_id, event_id, "tool")]
    # A person who does the task by hand works by the same answers.
    closed = [{**q, "fresh": False}
              for q in questions.for_run(run, project, user, row["key"], session_id)
              if q["status"] != "open"]
    if closed:
        if event_id:
            write(questions.record_shown, event_id, closed, "task")
        blocks.append(questions.render_run(closed, user))
    return "\n\n".join(blocks)


def in_background(run, write, *, user: str, project: str, name: str, request: str | None,
                  tool_use_id: str | None, env: dict, cwd: str) -> str:
    """Start a run of the task ``name`` in a session of its own, for the
    person who wrote the latest prompt, and return without waiting for it."""
    row = tasks.match_name(name, run(tasks.FOR_PROJECT, project=project))
    if row is None:
        return tasks.unknown(run, project, name)
    request = (request or "").strip()
    if len(request) > REQUEST_CHARS:
        return (f"The request has {len(request)} characters, and {REQUEST_CHARS} is the most. "
                "Nothing was started.")
    try:
        who = presence.caller(run, user, "run_task", tool_use_id)
    except presence.Refused as exc:
        return f"{exc} Nothing was started."
    if who.unattended or presence.agent_wrote(run, user, who.prompt):
        return "Only a person can start a run, and nobody attends this session. Nothing was started."
    session_id = str(uuid.uuid4())
    created = write(lambda tx: tx.run(
        CREATE, event_id=who.prompt["event_id"], key=row["key"], request=request,
        session_id=session_id, user=user, project=project).single())
    if not created or not created["created"]:
        return (f"A run of {row['name']} with this request was already started for this message. "
                "Nothing more was started.")
    try:
        start(prompt(row, request), session_id, env, cwd)
    except NotStarted as exc:
        write(lambda tx: tx.run(FAILED, session_id=session_id).consume())
        return f"The run did not start: {exc}"
    return (f"Started a run of {row['name']}, version {row['version']}, as session {session_id}. "
            f"It works on its own and does not report here. {_where_it_reports()} Tell the person, "
            "and do not do the task here as well.")


def _where_it_reports() -> str:
    try:
        account = notices.account()
    except notices.Settings:
        account = None
    return (f"It reports by mail to {account.to} when it ends." if account else
            "No mail account is set up, so its report is shown at the start of the person's next "
            "session.")


def prompt(row: dict, request: str) -> str:
    """The run's first prompt. The tag marks it as not typed by a person, and
    its name lets the prompt hook find the task."""
    said = re.sub(r"<(?=/?\s*on-demand-run)", "&lt;", request, flags=re.I)
    return PROMPT.format(name=row["name"].replace('"', "'"),
                         work="\n\n".join(filter(None, [f"Task: {row['title']}", said])))


def start(text: str, session_id: str, env: dict, cwd: str) -> None:
    """``claude -p`` in ``cwd``, in a process group of its own, so that it
    outlives the session that asked for it. Its last reply goes to
    ``logs/run-<session id>.log``."""
    program = shutil.which("claude", path=env.get("PATH"))
    if not program:
        raise NotStarted("the claude command is not on the PATH.")
    _drop_old_logs()
    with log_file(f"run-{session_id}.log") as log:
        try:
            process = subprocess.Popen(
                [program, "-p", "--session-id", session_id], stdin=subprocess.PIPE, stdout=log,
                stderr=subprocess.STDOUT, cwd=cwd, start_new_session=True,
                env={k: v for k, v in env.items() if not OF_THE_CALLER.match(k)})
        except OSError as exc:
            raise NotStarted(str(exc)) from None
        path = log.name
    try:
        process.stdin.write(text.encode("utf-8"))
        process.stdin.close()
    except OSError:  # it ended before it read the prompt; the exit code tells
        pass
    try:
        code = process.wait(timeout=START_WAIT)
    except subprocess.TimeoutExpired:
        # Collects the exit status, for as long as this server runs.
        threading.Thread(target=process.wait, daemon=True).start()
        return
    if code:
        with open(path, encoding="utf-8", errors="replace") as log:
            said = " ".join(log.read().split())
        raise NotStarted(notices.safe(said, 300) or f"claude exited with status {code}.")


def _drop_old_logs() -> None:
    oldest = time.time() - KEEP_LOGS_DAYS * 86400
    for path in (data_dir() / "logs").glob("run-*.log"):
        try:
            if path.stat().st_mtime < oldest:
                os.unlink(path)
        except OSError:
            pass
