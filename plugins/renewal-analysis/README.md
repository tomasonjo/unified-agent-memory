# renewal-analysis

A plugin for one project. It holds the work that is expected of the people
on `renewal-analysis`, the project that the examples in *Unified Agent
Memory* follow, and leaves what the team learns to the memory graph.

It ships five things:

- `mcp.json` connects the sales data as a server named `sales`. The server
  is the Neo4j MCP server in read-only mode, so no session can write to the
  sales data through it.
- `renewal-brief` names the task of preparing an account executive's
  weekly renewal brief. It holds no steps. It tells the agent to follow the
  task instructions that the memory plugin delivers, and to search the
  stored learnings for the task before it queries.
- `tasks/renewal-brief.md` is the first version of the brief's
  instructions.
  Setup publishes it to the memory graph, and from then on the graph holds
  the current text.
- `update-task` revises a task's instructions in the graph from the
  learnings stored for it. It starts from the open draft when there is one.
  A person starts it by name and approves the change by answering
  `publish draft-N`.
- `setup` loads the sample sales data and checks that the `sales` tools
  can read it.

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

The skill runs a dry run, asks which database to load, and waits for you
to agree before it writes. Its last step publishes the bundled tasks
to the memory graph, leaving alone any that the project already has. Loading needs a user that can write, so the
script takes its connection from the memory plugin's settings file and
leaves the plugin's own read-only user for reading. Export `NEO4J_URI`,
`NEO4J_USERNAME`, and `NEO4J_PASSWORD` to load into another server. The
last step counts the customers through the `sales` tools, which shows that
the plugin's settings point at the database that was loaded.

The load script looks for the generator in the `unified-agent-memory`
plugin beside this one. Set `UAM_PLUGIN_ROOT` to that plugin's folder when
it is somewhere else.

## Running the brief

In a session in the project folder:

```
/renewal-analysis:renewal-brief for Ethan Brooks as of August 21, 2026
```

A scheduled task needs no skill. Start it in the project folder, with the
task's exact name on a line of its own and what this run is for below it:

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
| The first version of those steps | `tasks/renewal-brief.md` | With a release of this plugin |
| What the team found out, such as who signs a customer's renewals | Learnings in the memory graph | In any session |
| Steps that learnings have settled | The task's instructions, revised by `update-task` | When a maintainer runs it |

The steps live in the graph because people change harnesses and machines.
A skill file reaches one harness on one machine, and the graph reaches
every session wired to it. The skill and the bundled file remain as the
fallback for a session that cannot reach the graph.

`update-task` keeps facts about one customer in memory. It moves
procedures, pitfalls, and project preferences that a person stated or
that the sessions of two people back, and it leaves out anything in an open
conflict.

## Changing the expected work

Add a file under `tasks/` for another task the project expects, with
`name` and `title` in its front matter, and run setup again to publish it.
Add a skill folder under `skills/` when people should be able to start the
task with a command. A project that wants its own variant of a
skill keeps it in the project's `.claude/skills/` under another name,
because a plugin skill and a project skill of the same name both load.
