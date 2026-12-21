---
name: seed-playbook
description: Publish a new version of a task's playbook to the memory graph. Use when the person who maintains a playbook asks to publish, update, revise, or reseed it.
disable-model-invocation: true
argument-hint: "[playbook-file]"
---

# Publish a playbook

A playbook is the team's method for a recurring task, such as the steps
of a weekly brief. The graph holds the current text. The prompt hook
places it beside any prompt that names the playbook, in every harness
wired to the same graph, so publishing here changes what the next run
everywhere follows.

1. Find the file. Use the path in `$ARGUMENTS`. A playbook file is
   Markdown with `name` and `task` in its front matter and the steps as its
   body. Ask for the path when none is given.
2. Show the person how the file differs from the text in the graph:

   ```bash
   uv run --script "${CLAUDE_PLUGIN_ROOT}/skills/seed-playbook/scripts/seed_playbook.py" PATH --diff
   ```

3. Publish only after the person agrees:

   ```bash
   uv run --script "${CLAUDE_PLUGIN_ROOT}/skills/seed-playbook/scripts/seed_playbook.py" PATH --publish
   ```

   The playbook belongs to the project of the current folder. Add
   `--project ID` for another one.

The script keeps the text it replaces as a `(:PlaybookVersion)` node,
linked from the current `Playbook` with `REPLACES`. A session that already
received the earlier version keeps it. The next prompt that names the
playbook receives the new one, and the prompt's event records which
version it got.
