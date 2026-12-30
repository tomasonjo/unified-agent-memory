# Change the custom instructions

The session-start hook gives every session the text of
`(:SystemPrompt {name})` from the graph. It fills that node from the bundled
`hooks/default_system_prompt.md` only when the graph has none, so a store
that has the node keeps its text until someone publishes a new version here.

`SEED_PROMPT` is the command that the setup skill names.

1. Look at the current text with `SEED_PROMPT --show`. When the person only
   wants to see it, stop here.
2. Write the new text to a working file in the project folder, such as
   `custom-instructions.md`. Start from the current text and make the change
   they ask for. Keep every other line. When they have a file of their own,
   use that. Do not edit the plugin's bundled file.
3. Run `SEED_PROMPT --file custom-instructions.md --diff` and show them the
   difference. End your turn there and ask whether to publish it, also when
   they dictated the change word for word. Every later session of everyone on
   this graph starts from this text, and they have not seen it in place yet.
4. Publish only after they agree in a later message, with
   `SEED_PROMPT --file custom-instructions.md --publish`, and repeat the line
   it prints.

Without `--file`, the commands use the bundled text. Publish that only when
the person asks to go back to it, because it replaces what the team has
changed. Add `--name NAME` for a prompt other than `default`.

The script keeps the text it replaces as a `(:SystemPromptVersion)` node,
linked from the current `SystemPrompt` with `REPLACES`. Sessions already
running keep the text they started with, and the next session start gives the
new version.
