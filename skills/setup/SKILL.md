---
name: setup
description: Set up or check Unified Agent Memory on this machine, choose, schedule, change, or add the project's tasks, and change the custom instructions. Use when a person asks to set up, configure, onboard onto, or troubleshoot the memory plugin, asks whether memory is working, wants to change a task's instructions or add a task, or wants to see, change, or reset the custom instructions or system prompt in the graph.
---

# Set up Unified Agent Memory

The plugin is installed when this skill runs. This skill takes the machine
from installed to working: the hooks reach a Neo4j database of their own, a
session leaves events in it, and the person has the project's tasks they
want. It can be run again at any time, and shows what is there.

When the person only wants to change or add a task, or to change the custom
instructions, go to that section at the end.

## 1. Check the connection

The settings live in one file, `~/.unified-agent-memory/.env`. It holds a
password, so never read it, print it, or write to it. The check script
reports each setting as set or not set, and the person edits the file
themselves.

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
     bundled text. "Change the custom instructions" below publishes a
     different one.
   - Sales data in the same database: it works, and a separate database
     keeps the agent's view of each schema clean.
   - The `claude` CLI not on the PATH: the background jobs that build
     episodes and learnings cannot run until it is, or until another
     backend is set in the same file.
   - The mail lines: see "Mail" below.
5. When this session has no captured events but the connection works, the
   hooks started before the settings were right. Ask the person to start a
   new session and run this skill once more.

## 2. Load the tasks

Call `list_tasks`. It reads the project's tasks from the graph, each in its
current version. When there are none, say so and offer two ways to get one:

- A project plugin brings its own. `claude plugin install
  renewal-analysis@uam` adds the sales data connection and the renewal brief
  that the book's examples use, and its own `setup` publishes the brief.
  Install it only when the person asks, and do not run its setup from here.
- They describe a task of their own. See "Change or add a task".

Without a task, go to the report.

## 3. Ask what to focus on

Show each task by name, with what it is for and its suggested schedule. Ask
which ones the person wants to work with, and which of those should run on a
schedule. None is a fine answer. For a task they want to look at, call
`list_tasks` with its name and show the prompt and the instructions.

## 4. Set up the schedules

For each task they want on a schedule, call `list_tasks` with its name and
follow what it says about setting it up. The suggested schedule is only a
start, so ask which days and times suit them. One task can have several
schedules, such as one for each person it is for.

### Mail

Mail is optional. Offer it when a task goes on a schedule, or when the person
wants tasks done in the background with `run_task`. A run that nobody attends
then reports by mail, one mail per run. A scheduled run sends it only with
news. The person answers in a session, since nothing reads the mailbox.

- Ask them to make a mail account for the agent, never to use their own,
  and to fill in the `UAM_MAIL_` lines of the settings file themselves:
  `UAM_MAIL_HOST`, `UAM_MAIL_USER`, `UAM_MAIL_PASSWORD` (many providers
  want an app password), and `UAM_MAIL_TO`, which is their address. Do
  not make the account, and do not ask for its password.
- Run the check once more with `--mail`. It logs in and sends nothing.
- Such a run cannot answer a permission prompt. The memory tools it
  calls, `report_run` above all, have to be allowed in the project's
  settings first: `mcp__plugin_unified-agent-memory_memory`. Say which
  rule it is and add it only when the person agrees. One run started by
  hand shows whether anything else still asks.

## Report

Say in three or four lines what works, which tasks the person chose, and
which schedules exist now.

## Change or add a task

Read `${CLAUDE_PLUGIN_ROOT}/skills/setup/references/change-a-task.md` and
follow the section that fits. `SEED` in that file stands for:

```bash
uv run --script "${CLAUDE_PLUGIN_ROOT}/skills/setup/scripts/seed_task.py"
```

When the person did not name the task, call `list_tasks` and ask which one
they mean, unless the project has only one.

## Change the custom instructions

These are the rules that every session starts with. Read
`${CLAUDE_PLUGIN_ROOT}/skills/setup/references/change-custom-instructions.md`
and follow it. `SEED_PROMPT` in that file stands for:

```bash
uv run --script "${CLAUDE_PLUGIN_ROOT}/skills/setup/scripts/seed_prompt.py"
```
