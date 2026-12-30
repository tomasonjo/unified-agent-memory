---
name: setup
description: Set up or check Unified Agent Memory on this machine. Use when a person asks to set up, configure, onboard onto, or troubleshoot the memory plugin, or asks whether memory is working.
---

# Set up Unified Agent Memory

The plugin is installed when this skill runs. This skill takes the machine
from installed to working: the hooks reach a Neo4j database of their own,
and a session leaves events in it.

The connection settings live in one file, `~/.unified-agent-memory/.env`.
It holds a password, so never read it, print it, or write to it. The check
script reports each setting as set or not set, and the person edits the
file themselves.

1. Run the check:

   ```bash
   uv run --script "${CLAUDE_PLUGIN_ROOT}/skills/setup/scripts/check_setup.py" --session "${CLAUDE_SESSION_ID}"
   ```

   Each line starts with `ok`, `warn`, or `FAIL`. When `uv` itself is
   missing, say so and point to https://docs.astral.sh/uv/. The hooks need
   it too.
2. When a connection setting is not set or the connection fails, ask the
   person to open `~/.unified-agent-memory/.env` in their editor and set
   `NEO4J_URI`, `NEO4J_USERNAME`, `NEO4J_PASSWORD`, and `NEO4J_DATABASE`.
   Ask for a database that holds nothing but memory. The first run of the
   check creates the file as a commented template. Do not ask for the
   password in the conversation.
3. Run the check again after they say the file is saved. Repeat until no
   line starts with `FAIL`.
4. Explain each remaining `warn` line in a sentence and say what fixes it:
   - APOC missing: only the memory server's graph tools are lost. Capture
     and injection work without it.
   - No custom instructions yet: the next session start stores the
     bundled text. The `seed-prompt` skill publishes a different text.
   - Sales data in the same database: it works, and a separate database
     keeps the agent's view of each schema clean.
   - The `claude` CLI not on the PATH: the background jobs that build
     episodes and learnings cannot run until it is, or until another
     backend is set in the same file.
   - The mail lines: see step 5.
5. Mail from unattended runs is optional. Offer it when the person has a
   scheduled task, wants tasks done in the background with `run_task`, or
   asks about either. A run that nobody attends then reports by mail, one
   mail per run. A scheduled run sends it only with news. The person answers in a
   session, since nothing reads the mailbox.
   - Ask them to make a mail account for the agent, never to use their own,
     and to fill in the `UAM_MAIL_` lines of the same file themselves:
     `UAM_MAIL_HOST`, `UAM_MAIL_USER`, `UAM_MAIL_PASSWORD` (many providers
     want an app password), and `UAM_MAIL_TO`, which is their address. Do
     not make the account, and do not ask for its password.
   - Run the check once more with `--mail`. It logs in and sends nothing.
   - Such a run cannot answer a permission prompt. The memory tools it
     calls, `report_run` above all, have to be allowed in the project's
     settings first: `mcp__plugin_unified-agent-memory_memory`. Say which
     rule it is and add it only when the person agrees. One run started by
     hand shows whether anything else still asks.
6. Tasks on a schedule are optional too. Call `list_tasks` and show the
   person the project's tasks by name, with what each is for and its
   suggested schedule. When there are none, say that a project plugin's
   setup or `seed-task` publishes them, and go on. For a task they ask about,
   call `list_tasks` with its name and show them the prompt and, if they want
   to read them, the instructions. When they want it on a schedule, follow
   what the tool says about setting it up. The suggested schedule is only a
   start: ask which days and times suit them. One task can have several
   schedules, such as one for each person it is for.
7. When this session has no captured events but the connection works, the
   hooks started before the settings were right. Ask the person to start a
   new session and run this skill once more.
8. Report what works in three or four lines. Then offer the project plugin
   once: `claude plugin install renewal-analysis@uam` adds the sales data
   connection and the renewal brief that the book's examples use, and its
   own `setup` skill loads the sample data. Install it only when the
   person asks, and do not run its setup from here.
