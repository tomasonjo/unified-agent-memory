---
name: setup
description: Prepare the renewal-analysis project on this machine by checking the memory and sales databases, loading the project's tasks, and putting the ones the person chooses on a schedule. Use when a person asks to set up, seed, or check the sales data or this plugin, or which of its tasks to run.
---

# Set up the renewal-analysis project

The plugin is installed and enabled when this skill runs, so Claude Code has
already asked for the sales database's address, name, user, and password.
This skill can be run again at any time. It then shows what is there and adds
what the person asks for.

Never ask for a password in the conversation and never print one.

## 1. Check the connections

1. Memory: call `search_learnings` with the query `renewal brief`. An empty
   result is fine. When the tool is missing or fails, stop and ask the person
   to run `/unified-agent-memory:setup`.
2. Sales: call `get-schema` on the `sales` server, then `read-cypher` with
   `MATCH (c:Customer) RETURN count(c) AS customers`. This uses the read-only
   user that the person entered when they enabled the plugin.
   - Customers come back: the connection works and the data is loaded. Go to
     step 2, and do not offer the sample data.
   - The call fails: say what the error names, and ask the person to correct
     the address, the database, or the user in the plugin's settings in
     Claude Code.
   - No customers: the database is empty, or the settings name another one
     than the person means. Ask which. For an empty one, offer the sample
     data that the book's examples query, and follow "Load the sample data"
     below.

## 2. Load the tasks

Publish the tasks that the graph does not have yet. Run this in the project
folder, because a task belongs to the project of the folder it is published
from:

```bash
uv run --script "${CLAUDE_PLUGIN_ROOT}/skills/setup/scripts/seed_tasks.py"
```

It leaves a task that the graph already has as it is, with every change the
team has made. Then call `list_tasks`, which reads the current versions from
the graph.

When the list shows no suggested schedule for `renewal-brief`, the graph
holds it from before the task files had one. Its `description`, `prompt`,
`schedule`, and `tools` lines are in
`${CLAUDE_PLUGIN_ROOT}/skills/setup/tasks/renewal-brief.md`. Offer to add
them to the team's version with "Change or add a task" in
`/unified-agent-memory:setup`, and leave its instructions as they are.

## 3. Ask what to focus on

Show the person each task by name, with its version, what it is for, and its
suggested schedule. Ask which ones they want to work with, and which of those
should run on a schedule. None is a fine answer. For a task they want to look
at, call `list_tasks` with its name and show the prompt and the instructions.

## 4. Set up the schedules

For each task they want on a schedule, call `list_tasks` with its name and
follow what it says about setting it up. Ask whom the task is for and which
days and times suit them. One task can have several schedules, such as one
for each account executive. For the sample data, add `, as of August 21,
2026` to the `For:` line of the brief.

## Report

Say in three or four lines which sales database is connected and how many
customers it holds, which tasks the person chose, and which schedules exist
now. They can also start the brief by asking for it: "Prepare the renewal
brief for Ethan Brooks." With the sample data, they add "as of August 21,
2026", because the data stops on that date.

## Load the sample data

The load script takes its connection from the memory plugin's settings,
because it needs a user that can write.

1. Generate the data without writing, to confirm the script runs:

   ```bash
   uv run --script "${CLAUDE_PLUGIN_ROOT}/skills/setup/scripts/seed_sales.py" --dry-run
   ```

2. Ask which database to load. The default is `sales`, the plugin's own
   default. On a Neo4j edition with one database, the memory database can
   hold both, because the labels do not overlap. Say that a separate database
   keeps the schema the agent reads free of memory nodes.
3. Tell the person what the load will do, name the server and database from
   the dry run's first line, and wait for them to agree. Then load:

   ```bash
   uv run --script "${CLAUDE_PLUGIN_ROOT}/skills/setup/scripts/seed_sales.py" --database sales
   ```

   - When the script says the database does not exist, ask the person to
     create it or to name another one. Do not create it yourself.
   - When it says the database already holds seed data, the data is loaded.
     Add `--reset` only when the person asks to replace it.
   - When the sales data lives on another server, the person exports
     `NEO4J_URI`, `NEO4J_USERNAME`, and `NEO4J_PASSWORD` in their own
     terminal and runs the same command there.
4. Check the sales connection again as in step 1. When it still finds no
   customers, the plugin's settings point at a different database from the
   one just loaded.
