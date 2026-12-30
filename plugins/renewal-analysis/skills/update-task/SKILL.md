---
name: update-task
description: Revise the instructions of one of the project's tasks in the memory graph from the learnings stored for it. Use when the person who maintains the task asks to update its instructions from memory or from the graph.
disable-model-invocation: true
argument-hint: "[task-name]"
---

# Update a task's instructions from stored learnings

A task is work that the project repeats, such as the weekly renewal brief.
The memory graph holds its current instructions, and the memory plugin
delivers them to every harness wired to the graph. What the team finds out
while doing the work is stored as learnings. This skill moves the learnings
that have settled into the instructions, with the id of each learning
beside the line it shaped, and publishes the result as a new version.

It needs the memory tools of the unified-agent-memory plugin and a person
to approve the change. Stop and say so when either is missing. Run it in
the project folder, because a task belongs to the project of the folder it
is published from.

Publishing needs the person's own message, checked against the captured
session. A bare "yes" is refused. Never tell them that something was
published before the tool or the script says so.

## With an open draft

The maintenance pass drafts a change once learnings have settled.

1. Call `show_task_draft` with the name in `$ARGUMENTS`, or `renewal-brief`
   when none is given. When there is no open draft, go to the next section.
2. Show the person the changes as the tool returns them, with the
   learnings behind each, and the ones left out. "The team's rules" are
   the section after the last step. Then wait. One decision covers the
   whole draft.
3. Carry out what they say:
   - They answer `publish draft-N`: call `decide_task_draft` with
     `publish`, and repeat the changed lines it returns.
   - They want a change worded otherwise or dropped: call it with `change`,
     the number of the change as `item`, and their words as `text`, or no
     text to drop it. It returns a new draft with a new id. Show that one
     and wait again.
   - They turn all of it down: call it with `reject` and their reason as
     `note`. The next draft is written with that reason in view.

## Without a draft

Use this when the person wants a change now. `SEED` stands for
`uv run --script "${CLAUDE_PLUGIN_ROOT}/skills/setup/scripts/seed_tasks.py"`.

1. Write the current instructions to a working file. Run
   `SEED --show <name>` and save what it prints as `tasks/<name>.md` in
   the project folder. The output is the instructions in the graph, or the
   bundled ones when the graph holds none.
2. Read the learnings. Call `search_learnings` with the title as the query
   and a limit of 20. Call `expand_learning` for a row whose statement
   leaves you unsure what it rests on.
3. Choose what belongs in the instructions. Keep a learning only when all
   of these hold:
   - It says how this task is done for any customer and in any week. A fact
     about one customer or one period stays a learning, which the steps
     look up when they run.
   - Its scope is the project. A person's own preference stays with that
     person.
   - A person stated or confirmed it, or the sessions of two people back it.
   - It is not in an open conflict.
4. Edit the working file. Add or reword at most four lines, and end each
   with the ids of the learnings behind it, in square brackets.
   - Reword a sentence where it stands when a learning contradicts it.
   - Put a rule that a learning adds into the team's rules, not into a step.
     They are one section after the last step, with a blank line before and
     after it. Start the section with this line, word for word, or add to it
     when the text has it already:

     ```
     Rules the team has added. They hold for the steps above; each changes only what it says and leaves the rest of the steps as it is:
     - In the plan, ... [l12]
     ```

     Begin each rule with what it applies to, in the words of the steps.
     Then keep the learning's own words. Add no "each", "every", or "all"
     that it lacks, because another learning may hold an exception.
   - Add a step only for work that no step covers.
   Keep the front matter and every other line. Remove or weaken a step only
   when the person asks for that. Keep the instructions at ten steps or
   fewer. At eight rules drafts add no more, so offer to work some of them
   into the steps' own sentences, or to drop them.
5. Show the person the change with `SEED --diff <name>`, then the learnings
   you left out with the reason for each. Its last line names the version
   the graph holds. Ask them to answer `publish <name>`, and wait.
6. Publish with `SEED --publish <name> --over N` and repeat the line it
   prints. Do not edit the plugin's bundled file, and do not commit the
   working file unless the person asks.

The graph keeps the replaced instructions as an earlier version. The
learnings stay in memory after the update. From then on, every task run and
every chat that fetches the instructions receives the new version, and the
ids in its text lead back to the evidence. When one of those learnings is corrected
later, the run is told above the instructions which line it concerns.
