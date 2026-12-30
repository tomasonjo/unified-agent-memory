# renewal-analysis

A plugin for one project. It holds the work that is expected of the people
on `renewal-analysis`, the project that the examples in *Unified Agent
Memory* follow, and leaves what the team learns to the memory graph.

It ships two things:

- `mcp.json` connects the sales data as a server named `sales`. The server
  is the Neo4j MCP server in read-only mode, so no session can write to the
  sales data through it.
- `setup` checks both databases, loads the project's tasks, asks which ones
  you want to focus on, and puts them on a schedule. It brings the first
  version of the weekly renewal brief in
  `skills/setup/tasks/renewal-brief.md`. Setup publishes that file to the
  memory graph when the project has no such task, and from then on the graph
  holds the current text.

## Install

The plugin depends on `unified-agent-memory`, which provides the memory
tools the skills call.

```
claude plugin marketplace add tomasonjo/unified-agent-memory
claude plugin install unified-agent-memory@uam
claude plugin install renewal-analysis@uam
```

Enabling the plugin asks for the sales database's URI, database name,
user, and password. The password is stored in Claude Code's credential
store. Use a database user that can only read. The sample data comes from
[examples/sales-data/](../../examples/sales-data/README.md).

The sales server starts with `uv`, which fetches `neo4j-mcp-server` on
first use.

## Setup

In a session, after the memory plugin's own setup:

```
/renewal-analysis:setup
```

1. It checks that the memory tools answer, and counts the customers through
   the `sales` tools.
2. It publishes the tasks that the memory graph does not have yet, and reads
   the current version of each one from the graph.
3. It shows the tasks by name and asks which ones you want to focus on. You
   can read the prompt and the instructions of each.
4. It asks whom a task is for and when it should run, and creates the
   scheduled task.

Run it again to see what is there or to add another schedule.

When the sales database is empty, setup offers to load the sample data. It
does a dry run, asks which database to load, and waits for you to agree
before it writes. Loading needs a user that can write, so the script takes
its connection from the memory plugin's settings file and leaves the
plugin's own read-only user for reading. Export `NEO4J_URI`,
`NEO4J_USERNAME`, and `NEO4J_PASSWORD` to load into another server.

The load script looks for the generator in the `unified-agent-memory`
plugin beside this one. Set `UAM_PLUGIN_ROOT` to that plugin's folder when
it is somewhere else.

## Running the brief

Ask for it in a session in the project folder:

```
Prepare the renewal brief for Ethan Brooks as of August 21, 2026.
```

The memory plugin's prompt hook names the task beside this prompt, and the
agent fetches the current instructions with `run_task`.

Start a scheduled task in the project folder too, with the task's exact name
on a line of its own and what this run is for below it:

```
Task: renewal-brief
For: Ethan Brooks (ethan@company.com), as of August 21, 2026
```

The memory plugin's prompt hook places the current task instructions beside
this prompt. Without the `Task:` line, the scheduled task's own name has to
be `renewal-brief`. When the line gives a name that the project has no task
for, the run gets no instructions and reports the problem.

A plugin cannot ship the schedule. Each person has their own scheduled task
in the Claude desktop app, at the times they choose. `setup` offers to create
it, and so does any session in the project folder that is asked to put the
renewal brief on a schedule. A run in the default permission mode stops at the
first call of each tool and waits for an answer. The brief calls
`search_learnings` on the memory server, `get-schema` and `read-cypher` on
the `sales` server, and writes one file under `briefs/`. Start the task
once with Run now and allow each of them for the task, or give the task a
permission mode that covers them.

## What goes where

| Kind of text | Where it lives | When it changes |
| --- | --- | --- |
| The steps every brief follows | The instructions of the `renewal-brief` task in the memory graph | When a maintainer publishes a version |
| The first version of those steps | `skills/setup/tasks/renewal-brief.md` | With a release of this plugin |
| What the team found out, such as who signs a customer's renewals | Learnings in the memory graph | In any session |
| Steps that learnings have settled | The task's instructions | When a maintainer publishes a draft or a change of their own |

The steps live in the graph because people change harnesses and machines.
A skill file reaches one harness on one machine, and the graph reaches
every session wired to it. A session that cannot reach the graph has no
instructions for the brief.

The memory plugin drafts changes of the brief from settled learnings, and a
person publishes them. Facts about one customer stay in memory. To change the
brief by hand, ask for the change or run `/unified-agent-memory:setup`.

## Changing the expected work

Add a file under `skills/setup/tasks/` for another task the project expects, with
`name` and `title` in its front matter, and run setup again to publish it.
The file can also give the details that `list_tasks` shows for a schedule. A
task needs no skill. A project that wants its own variant of a
skill keeps it in the project's `.claude/skills/` under another name,
because a plugin skill and a project skill of the same name both load.
