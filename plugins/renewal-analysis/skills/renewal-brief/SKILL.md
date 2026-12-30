---
name: renewal-brief
description: Prepare an account executive's weekly renewal brief from the sales data. Use when asked for the renewal brief, by a person or by a scheduled task.
---

# Renewal brief

Task: renewal-brief

This skill holds no steps. The brief is a task of the project, and its
instructions are in the memory graph, so that every harness and every
person follows the same current version.

## Find the instructions

In a task run, the memory plugin's prompt hook places the current version
beside the request, in a block that starts with "Task instructions". Follow
that block.

When there is no such block, as in a chat, call the memory tool `run_task`
with `renewal-brief`, and follow what it returns.

When the tool is missing, fails, or does not know the task, the graph was
unreachable or the task was never published. Read
`${CLAUDE_PLUGIN_ROOT}/tasks/renewal-brief.md`, follow it, and say in the
brief that the bundled version was used.

## Before you query

When the memory tools are available, call `search_learnings` with the query
`weekly renewal brief`. Apply the learnings that hold for this account
executive's customers. Without the memory tools, go on with the
instructions and say in the brief that no stored learnings were read.
