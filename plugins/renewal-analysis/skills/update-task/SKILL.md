---
name: update-task
description: Revise the instructions of one of the project's tasks in the memory graph from the learnings stored for it. Use when the person who maintains the task asks to update its instructions from memory or from the graph.
disable-model-invocation: true
argument-hint: "[task-name]"
---

# Update a task's instructions from stored learnings

A task is work that the project repeats, such as the weekly renewal brief.
The memory graph holds its current instructions, and the prompt hook
delivers them to every harness wired to the graph. What the team finds out
while doing the work is stored as learnings. This skill moves the learnings
that have settled into the instructions, with the id of each learning
beside the line it shaped, and publishes the result as a new version.

It needs the memory tools of the unified-agent-memory plugin and a person
to approve the change. Stop and say so when either is missing. Run it in
the project folder, because a task belongs to the project of the folder it
is published from.

The commands below use `SEED`, which stands for
`uv run --script "${CLAUDE_PLUGIN_ROOT}/skills/setup/scripts/seed_tasks.py"`.

1. Pick the task. Use the name in `$ARGUMENTS`, or `renewal-brief` when
   none is given. The bundled file is
   `${CLAUDE_PLUGIN_ROOT}/tasks/<name>.md`.
2. Write the current instructions to a working file. Run
   `SEED --show <name>` and save what it prints as `tasks/<name>.md` in
   the project folder. The output is the instructions in the graph, or the
   bundled ones when the graph holds none. Note its `title` line.
3. Read the learnings. Call `search_learnings` with the title as the query
   and a limit of 20. Call `expand_learning` for a row whose statement
   leaves you unsure what it rests on.
4. Choose what belongs in the instructions. Keep a learning only when all
   of these hold:
   - It is a procedure, a pitfall, or a project preference about how this
     task is done. A fact about one customer or one period stays a
     learning, which the steps look up when they run.
   - Its scope is the project. A person's own preference stays with that
     person.
   - A person stated or confirmed it, or more than one session backs it.
   - It is not in an open conflict.
5. Edit the working file. Add or reword steps, and end each changed line
   with the ids of the learnings behind it, in square brackets. Keep the
   front matter and every existing step. Remove or weaken a step only when
   the person asks for that. Keep the instructions at ten steps or fewer.
6. Show the person the change with `SEED --diff <name>`, then the learnings
   you left out with the reason for each. Wait for them to agree.
7. Publish with `SEED --publish <name>` and repeat the line it prints. The
   graph keeps the replaced instructions as an earlier version. Do not edit
   the plugin's bundled file, and do not commit the working file unless
   the person asks.

The learnings stay in memory after the update. From the next prompt on,
every session that names the task receives the new version, and the ids in
its text lead back to the evidence.
