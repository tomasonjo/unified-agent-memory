---
name: renewal-brief
description: Prepare an account executive's weekly renewal brief from the sales data. Use when asked for the renewal brief, by a person or by a scheduled task.
---

# Renewal brief

Task: weekly renewal brief

This skill holds no steps. The team's method for the brief is a playbook
in the memory graph, so that every harness and every person follows the
same current version.

## Find the playbook

The memory plugin's prompt hook places the current version beside the
request, in a block that starts with "Playbook for this task". Follow that
block.

When the conversation holds no such block, the graph was unreachable or the
playbook was never published. Read
`${CLAUDE_PLUGIN_ROOT}/playbooks/renewal-brief.md`, follow it, and say in
the brief that the bundled version was used.

## Before you query

When the memory tools are available, call `search_learnings` with the query
`weekly renewal brief`. Apply the learnings that hold for this account
executive's customers. Without the memory tools, go on with the playbook
and say in the brief that no stored learnings were read.
