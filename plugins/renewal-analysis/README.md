# renewal-analysis

A plugin for one project. It holds the work that is expected of the people
on `renewal-analysis`, the project that the examples in *Unified Agent
Memory* follow, and leaves what the team learns to the memory graph.

It ships three things:

- `mcp.json` connects the sales data as a server named `sales`. The server
  is the Neo4j MCP server in read-only mode, so no session can write to the
  sales data through it.
- `renewal-brief` prepares an account executive's weekly renewal brief. It
  searches the stored learnings for its task before it queries, names the
  learnings it used, and reports an open conflict instead of settling it.
- `update-skill` revises one of the plugin's skills from the learnings
  stored for its task. A person starts it by name and approves the change.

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

## Running the brief

In a session in the project folder:

```
/renewal-analysis:renewal-brief for Ethan Brooks as of August 21, 2026
```

A scheduled task names the skill in a sentence, because a scheduled run
has nobody to type the command:

```
Run the renewal-brief skill for Ethan Brooks (ethan@company.com) as of
August 21, 2026.
```

A plugin cannot ship the schedule. Each person creates their own task in
the Claude desktop app. A run in the default permission mode stops at the
first call of each tool and waits for an answer. The brief calls
`search_learnings` on the memory server, `get-schema` and `read-cypher` on
the `sales` server, and writes one file under `briefs/`. Start the task
once with Run now and allow each of them for the task, or give the task a
permission mode that covers them.

## What goes where

| Kind of text | Where it lives | When it changes |
| --- | --- | --- |
| The steps every brief follows | `skills/renewal-brief/SKILL.md` | With a release of this plugin |
| What the team found out, such as who signs a customer's renewals | Learnings in the memory graph | In any session |
| Steps that learnings have settled | The skill, written by `update-skill` | When a maintainer runs it |

`update-skill` keeps facts about one customer in memory. It moves
procedures, pitfalls, and project preferences that a person stated or
that more than one session backs, and it leaves out anything in an open
conflict.

## Changing the expected work

Add a skill folder under `skills/` for another task the project expects,
with a `Task:` line that names the task in the words people use for it.
Remove a folder to drop one. A project that wants its own variant of a
skill keeps it in the project's `.claude/skills/` under another name,
because a plugin skill and a project skill of the same name both load.
