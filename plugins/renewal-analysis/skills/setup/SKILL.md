---
name: setup
description: Prepare the renewal-analysis project on this machine by loading the sample sales data and checking the sales tools. Use when a person asks to set up, seed, or check the sales data or this plugin.
---

# Set up the renewal-analysis project

The plugin is installed and enabled when this skill runs, so Claude Code
has already asked for the sales database's address, name, user, and
password. This skill loads the sample data that the book's examples query
and checks that the `sales` tools can read it.

Never ask for a password in the conversation and never print one. The
load script takes its connection from the memory plugin's settings.

1. Check the memory plugin first, because this plugin's skills call its
   tools. Call `search_learnings` with the query `renewal brief`. An empty
   result is fine. When the tool is missing, stop and ask the person to run
   `/unified-agent-memory:setup`.
2. Generate the data without writing, to confirm the script runs:

   ```bash
   uv run --script "${CLAUDE_PLUGIN_ROOT}/skills/setup/scripts/seed_sales.py" --dry-run
   ```

3. Ask which database holds the sales data. The default is `sales`, the
   plugin's own default. On a Neo4j edition with one database, the memory
   database can hold both, because the labels do not overlap. Say that a
   separate database keeps the schema the agent reads free of memory
   nodes.
4. Tell the person what the load will do, name the server and database
   from the dry run's first line, and wait for them to agree. Then load:

   ```bash
   uv run --script "${CLAUDE_PLUGIN_ROOT}/skills/setup/scripts/seed_sales.py" --database sales
   ```

   - When the script says the database does not exist, ask the person to
     create it or to name another one. Do not create it yourself.
   - When it says the database already holds seed data, the data is
     loaded. Add `--reset` only when the person asks to replace it.
   - When the sales data lives on another server, the person exports
     `NEO4J_URI`, `NEO4J_USERNAME`, and `NEO4J_PASSWORD` in their own
     terminal and runs the same command there.
5. Read the data back through the plugin's own connection. Call
   `get-schema` on the `sales` server, then `read-cypher` with
   `MATCH (c:Customer) RETURN count(c) AS customers`. This uses the
   read-only user that the person entered when they enabled the plugin.
   When the call fails or returns zero, the plugin's settings point at a
   different database from the one just loaded. Ask the person to correct
   them in the plugin's settings in Claude Code.
6. Publish the plugin's tasks to the memory graph. Run this in the
   project folder, because a task belongs to the project of the
   folder it is published from:

   ```bash
   uv run --script "${CLAUDE_PLUGIN_ROOT}/skills/setup/scripts/seed_tasks.py"
   ```

   It stores each bundled task only when the project has none of that
   name, so instructions the team has revised are left alone. Repeat the line it
   prints.
7. Show what can run on a schedule. Call `list_tasks` and tell the person the
   tasks by name, what each is for, and its suggested schedule. Offer to show
   a task's prompt and instructions, and to set up a schedule at the days and
   times they choose. When they want one, call `list_tasks` with the task's
   name and follow what it says about setting it up. For the sample data, add
   `, as of August 21, 2026` to the `For:` line of the brief.
8. Report the server, the database, and the customer count in two or three
   lines. Mention that the data stops on August 21, 2026, so questions
   about "this quarter" need that date, and that they start the brief by
   asking for it: "Prepare the renewal brief for Ethan Brooks as of August
   21, 2026."
