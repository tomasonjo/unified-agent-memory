---
name: seed-prompt
description: Publish a revised version of the standing instructions that the plugin injects at session start. Use when the person maintaining the plugin asks to update, revise, or reseed the system prompt or standing instructions in the graph.
---

# Seed the standing instructions

The session-start hook injects the text of `(:SystemPrompt {name})` from the
graph, and seeds that node from `hooks/default_system_prompt.md` only when it
does not exist yet. A store that already has the node keeps its text until
someone publishes a new version with this skill.

1. Ask which text to publish if the person did not say. The default is the
   bundled `hooks/default_system_prompt.md`; a path to another file is fine.
2. Show the person a diff between the text in the graph and the new text:

   ```bash
   uv run --script "${CLAUDE_PLUGIN_ROOT}/skills/seed-prompt/scripts/seed_prompt.py" --diff
   ```

3. Publish only after the person agrees:

   ```bash
   uv run --script "${CLAUDE_PLUGIN_ROOT}/skills/seed-prompt/scripts/seed_prompt.py" --publish
   ```

   Add `--file PATH` for a text other than the bundled one, and `--name NAME`
   for a prompt other than `default`.

The script keeps the text it replaces as a `(:SystemPromptVersion)` node,
linked from the current `SystemPrompt` with `REPLACES`, so earlier versions
stay on record. Sessions already running keep the text they started with;
the next session start injects the new version.
