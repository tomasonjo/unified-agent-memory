"""A task on request: the ``run_task`` tool.

In a chat, the prompt hook names a task that the prompt may be about
(``hooks/tasks.py``). With this tool the agent gets the current instructions
and does the task where the person can answer, so nothing in the reply speaks
of a run that nobody attends.

When the person wants the task done in the background, a subagent of the
harness does it and calls the tool itself. The call then lies on the
subagent's branch of the timeline, and the result comes back to the chat.

    (:Task)-[:INJECTED_AT {channel: 'tool', version}]->(:SessionEvent)
"""

from __future__ import annotations

import presence
import questions
import tasks

# A subagent also has the prompt it was started with, which the main agent
# wrote without the instructions.
FOR_A_SUBAGENT = (
    "You are a subagent, and these are the team's instructions for the whole task. Do every step, "
    "and write each file they ask for. Where the prompt you were started with gives other steps, "
    "follow these. A person is present in the session that started you, so do not call report_run. "
    "Return the summary the instructions ask for, the path of each file, and what the person has "
    "to decide.")


def instructions(run, write, *, user: str, project: str, name: str,
                 tool_use_id: str | None = None) -> str:
    """The current instructions of the task ``name``, and the answers that
    people gave to its earlier runs. Any session may read them."""
    row = tasks.by_name(name, run(tasks.FOR_PROJECT, project=project))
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
    if calls and calls[0]["agent_id"]:
        blocks.append(FOR_A_SUBAGENT)
    return "\n\n".join(blocks)
