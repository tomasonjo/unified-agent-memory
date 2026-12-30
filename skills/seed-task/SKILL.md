---
name: seed-task
description: Publish a new version of a task's instructions to the memory graph. Use when the person who maintains a task asks to publish, update, revise, or reseed its instructions.
disable-model-invocation: true
argument-hint: "[task-file]"
---

# Publish a task's instructions

A task is work that a project repeats, such as a weekly brief. The graph
holds its current instructions. Task runs receive them beside their prompt,
and in a chat the agent fetches them with `run_task`, in every harness wired
to the same graph, so publishing here changes what the next run everywhere
follows.

1. Find the file. Use the path in `$ARGUMENTS`. A task file is Markdown
   with `name`, `title`, and `description` in its front matter and the
   instructions as its body. The description says in a sentence or two when
   to use the task. A chat shows it to the agent beside the title. Ask for
   the path when none is given.
2. Show the person how the file differs from the instructions in the graph:

   ```bash
   uv run --script "${CLAUDE_PLUGIN_ROOT}/skills/seed-task/scripts/seed_task.py" PATH --diff
   ```

   Its last line names the version the graph holds.
3. Ask them to approve it by answering `publish <name>`, with the task's
   name. The script checks the captured session for that message and
   refuses without it, because every later run follows what is published.
4. Publish over the version they saw:

   ```bash
   uv run --script "${CLAUDE_PLUGIN_ROOT}/skills/seed-task/scripts/seed_task.py" PATH --publish --over N
   ```

   When the script says that another version is current, show the diff
   again. The task belongs to the project of the current folder. Add
   `--project ID` for another one.

The instructions may hold a section that begins with "Rules the team has
added." Drafts put their rules there and know it by its whole first line, so
leave that line as it is. Rules can be reworded, removed, or worked into the
steps' own sentences.

The script keeps the instructions it replaces as a `(:TaskVersion)` node,
linked from the current `Task` with `REPLACES`. A session that already
received the earlier version keeps it. The next delivery is the new one, and
the event of the delivery records which version it was.
