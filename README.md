# Unified Agent Memory

A starter Claude Code plugin that gives an agent a persistent memory
system, one piece per chapter of the book it accompanies:

1. **Hook event capture.** Every lifecycle event (session start, prompts,
   tool calls, subagents and workflow agents, stop, compaction, session
   end) is appended to Neo4j as a
   per-session chain of `(:SessionEvent)` nodes, the same episodic shape
   the meta-knowledge-graph sister project uses. This is the raw material
   every later memory stage is built from.
2. **System prompt injection.** At session start the plugin injects a
   system prompt as additional context. It ships with a bundled default
   that is harness-agnostic and use-case-agnostic, and it can instead fetch
   the prompt from a `(:SystemPrompt)` node in Neo4j, so the prompt
   becomes data you manage rather than text baked into the harness.
3. **Episodic consolidation.** After each turn, a background worker reads
   the turn's captured events once and writes *episodes*: observations
   (one finding, fix, or decision each) and a rolling summary of where the
   session's work stands, linked to the project, the session, and the
   events they came from.
4. **Recall.** A new session starts with a recap of recent project
   activity, and the `memory` MCP server lets the agent search and open
   episodes on its own.
5. **Learnings.** After each turn, a second background worker draws
   *learnings* from the same events: short, self-contained statements that
   should change how later work is done. Each one cites the messages or
   failed tool calls behind it and passes a gate (rule checks in code, then
   a safety and consistency check by a model) before it is stored. Nothing
   serves learnings to a session yet; they are read with Cypher.

It also ships one skill. `/orchestrate` turns the agent into a subagent
orchestrator: hand each phase only the context it needs, verify the
evidence between phases, and state what was learned in the final reply.

And it mounts memory back into the session as tools: `mcp.json` runs the
plugin's own `memory` MCP server. It offers `search_episodic` and
`expand_episodic` over the records consolidation writes. Through a
read-only proxy of the
[official Neo4j MCP server](https://github.com/neo4j/mcp), it also offers
schema introspection and read Cypher over the same graph the hooks push
into. The write path stays with the hooks.

This repo is the companion to the plugin and episodic-memory chapters of
the book: [docs/episodic-memory.md](docs/episodic-memory.md) turns the
episodic-memory chapter into this implementation and records the choices
it made. The full, self-learning system it grows into (typed memory,
learning extraction, consolidation, recall) lives in the sister project,
[meta-knowledge-graph](https://github.com/neo4j-labs/meta-knowledge-graph).

## Layout

```
.claude-plugin/
  plugin.json          # plugin manifest
  marketplace.json     # lets this repo act as its own marketplace
hooks/
  hooks.json           # event wiring (which script runs on which event)
  common.py            # shared env loading, Neo4j config, event writer, anchors
  log_event.py         # capture: every event -> :SessionEvent chain in Neo4j
  inject_system_prompt.py  # recall: system prompt -> session context
  default_system_prompt.md # the bundled default prompt (injection's fallback)
  extract_memory.py    # consolidation: captured events -> observations + summary
  extract_learnings.py # learning job: captured events -> gated learnings
  learnings.py         # the learning window, the learning gate, the learning writer
  maintain.py          # maintenance job: reads the stored learnings as a whole
  maintenance.py       # its parts: groups, merges, conflicts, stale, trusted
  recall.py            # recall: session-start recap, delivery records
  tasks.py             # task versions, drafts, and who may publish one
  instructions.py      # a task's text: lines, citations, edits, checks
  distill.py           # drafts a task's next version from settled learnings
  presence.py          # whether a person is behind a tool call
  profiles.py          # a person's preferences as one text in every session
  llm.py               # background-agent LLM: headless claude (default) or LiteLLM
  episodes.py          # episodic reads and delivery records (memory server, recall)
skills/
  orchestrate/
    SKILL.md             # on-demand skill: subagent orchestration
  setup/
    SKILL.md             # checks the machine and walks through configuration
  seed-prompt/
    SKILL.md             # publishes a new version of the standing instructions
  seed-task/
    SKILL.md             # publishes a new version of a task's instructions
mcp/
  server.py              # the "memory" server: episodic and read-only graph tools
mcp.json                 # mounts the server above under the name "memory"
docs/
  episodic-memory.md     # episodic memory design (chapter 3)
examples/
  sales-data/            # the invented sales data the book's agents query
plugins/
  renewal-analysis/      # a second plugin: the work expected on one project
tests/                   # consolidation, recall, and learnings against a scratch database
```

`mcp.json` carries the file name the
[Agent Plugins Specification](https://agent-plugins.org/specification)
standardizes rather than Claude Code's default `.mcp.json`; one line in
`plugin.json` (`"mcpServers": "./mcp.json"`) wires it in.

## Install

From GitHub:

```
claude plugin marketplace add tomasonjo/unified-agent-memory
claude plugin install unified-agent-memory@uam
```

The marketplace lists a second plugin, `renewal-analysis`, described
[below](#a-plugin-for-one-project). Install it the same way when you want
the book's renewal brief:

```
claude plugin install renewal-analysis@uam
```

After installing, run the setup skill in a new session:

```
/unified-agent-memory:setup
```

It checks that `uv`, Neo4j, and the settings file are in place, tells you
which settings to fill in, and confirms that the session's events reach
the graph. `renewal-analysis` has a setup skill of its own,
`/renewal-analysis:setup`, which loads the sample sales data and reads it
back through the plugin's tools.

For development, load a checkout for a single session instead of
installing:

```
claude --plugin-dir /path/to/unified-agent-memory
```

Requirements: [`uv`](https://docs.astral.sh/uv/) for the hooks (they are
PEP 723 scripts; uv builds a tiny cached environment with the Neo4j driver
on first run) and a reachable Neo4j for event capture. Without Neo4j the
plugin still runs: the bundled default prompt is injected, and capture
reports to stderr and drops the event instead of blocking the session. The
memory server's graph tools additionally need APOC (`meta` component)
installed in the database. Without it only those tools are lost;
`search_episodic` and `expand_episodic` keep working. Consolidation needs
the background-agent LLM ([below](#background-agent-llm)); by default that
is the `claude` CLI, logged in.

Give memory a database of its own. Capture anchors sessions to `User` and
`Project` nodes and consolidation writes `Observation` nodes, labels other
applications use too; set `NEO4J_DATABASE` to a dedicated database rather
than sharing one.

## Sample data

The book's examples query an invented B2B software company's sales data.
[examples/sales-data/](examples/sales-data/README.md) generates it
deterministically and loads it into Neo4j:

```
uv run --script examples/sales-data/seed_sales_data.py --dry-run
uv run --script examples/sales-data/seed_sales_data.py
```

With the `renewal-analysis` plugin installed, `/renewal-analysis:setup`
runs the same script for you and checks the result.

## What each hook does

**`log_event.py`** runs on every event, reads the hook payload from stdin,
and appends one `(:SessionEvent)` node to the session's chain in Neo4j,
the same episodic shape the
[meta-knowledge-graph](https://github.com/neo4j-labs/meta-knowledge-graph)
sister project uses:

```
(:Session)-[:FIRST_EVENT]->(:SessionEvent)-[:NEXT]->(:SessionEvent)-...
(:Session)-[:HAS_EVENT]->(every main-agent :SessionEvent)
(:Session)-[:LATEST_EVENT]->(the newest main-agent :SessionEvent)
```

A subagent's events (those that carry an `agent_id`) form a branch of
their own, with no relationship to the session. The branch starts at the
subagent's `SubagentStart`. The `Agent` call's `PostToolUse`, which names
the subagent in `tool_response.agentId`, links to that start, and the
subagent's `SubagentStop` links to the event that delivered its report:
the same `PostToolUse` for a foreground subagent, the prompt the harness
submits for a background one. A subagent whose report never arrives has
no `RETURNED_TO`.

```
(Agent call's PostToolUse)-[:SPAWNED]->(:SessionEvent {SubagentStart})
(SubagentStart)-[:NEXT]->(subagent event)-[:NEXT]->...
(SubagentStart)-[:BRANCH_LATEST]->(the branch's newest event)
(SubagentStop)-[:RETURNED_TO]->(the event that delivered its report)
```

A `SubagentStop` with no start to join, as the harness's own
prompt-suggestion agent fires after every turn, stays on the main chain.

Each event's id is a hash of its content, so the same payload delivered to
two parallel hook configs collapses to one node. The content includes the
process id of the Claude Code instance that fired the hook
(`harness_pid`, from `CLAUDE_PID`). Every hook of one process shares it,
and a restarted session gets a new one, so a background session the
supervisor wakes twice keeps both resumes even though their payloads
are identical. Appends to one session queue on its lock, so a workflow's
agents writing at once keep a single linear chain. A field Neo4j cannot
hold as a property, such as one that arrives as an object, is stored as
JSON text, and an unreachable database fails a hook in milliseconds.
Two storage decisions shape the record. Tool results are not stored:
they are the bulk of a session and regenerable, so the record keeps only
that the tool ran, what it was asked, and how many characters came back
(`tool_response_chars`).
Inputs are stored: prompts, tool inputs, and the agent's responses (each
bounded at 8,000 characters; a longer
prompt keeps its start and its end), a failed call's reason (1,000), and which
prompt the injection hook injected, recorded on the `SessionStart` event
itself (`prompt_name` and `prompt_source`). The agent's responses arrive
two ways: each `Stop` carries the turn's final response, and
`MessageDisplay` carries every response as it streams to the screen,
including the intermediate responses written between tool calls, one
event per batch of lines (`message_id`, `index`, `final`, `delta`).

Subagents run in the background by default, and a workflow runs dozens of
them. Their hooks fire under the parent's session id, so their tool calls
land on the parent's chain, told apart by `agent_id` and `agent_type`
(`workflow-subagent` for a workflow's agents). A background subagent's
report does not come back as the `Agent` tool's result: the harness
submits it to the session as a new prompt, as it does a teammate's,
another session's, or a channel's message. Nothing in the payload marks
these, so each prompt records its `prompt_origin`: `user`, or the wrapper
tag that opens it (`agent-message`, `task-notification`,
`teammate-message`, `cross-session-message`, `channel`,
`scheduled-task`). The desktop app wraps a scheduled task's stored
prompt in `<scheduled-task>` (seen in Claude Code 2.1.345), so a
scheduled run's first prompt is not read as its owner's words and gets
no learnings beside it. A prompt that `/loop` or a session cron submits
arrives bare and still reads as `user`. The main
agent's `Stop` records what was still in flight when the turn ended,
`background_tasks` and `session_crons`, one line each (at most 20), so a
session waiting on its agents is not mistaken for a finished one.

The newer lifecycle events are captured too: `PostCompact` keeps the
harness's own `compact_summary`, `StopFailure` the API `error` that ended
a turn, `PermissionDenied` the auto-mode `reason`, `UserPromptExpansion`
the command a prompt expanded (`command_name`, `command_args`),
`PostModelSwitch` the `from_model` and `to_model`, `TaskCreated` and
`TaskCompleted` the task, and `InstructionsLoaded` which `CLAUDE.md` or
rules file entered context. Every event keeps its `permission_mode` and
`effort_level`. `WorktreeCreate` and `WorktreeRemove` are left alone: a
hook on either replaces the harness's own worktree handling.

A background session (`claude --bg`, `/background`, or a dispatch from
agent view) is stamped with its `job_id`, the short id `claude agents`
shows, read from the `CLAUDE_JOB_DIR` the harness sets. A session that a
scheduled task of the desktop app started is marked `scheduled: true`,
with the task's name as `scheduled_task`. The mark comes from the
`<scheduled-task>` tag on its prompt and from
`CLAUDE_CODE_HOST_SCHEDULED_RUN=1`, an undocumented variable the app set
in scheduled sessions under Claude Code 2.1.345. A session forked
with `/fork` or `--fork-session` starts with `SessionStart` source `fork`
and a new session id, and nothing in the payload names the session it
was copied from, so the graph cannot link the two. A headless run (`-p`,
the Agent SDK) exits as soon as an API error ends its turn and sends
SIGTERM to the hooks still running; `log_event.py` ignores it, so the
`StopFailure` record is still written.

Injection is not a lifecycle event, so nothing invented enters the chain:
the injection hook appends the same `SessionStart` event the capture hook
does, the shared content hash collapses the two writes into one node, and
the injection's properties are set on that node. Every `(:Session)` and `(:SessionEvent)`
is also stamped with a `user_id`, an email address resolved at runtime:
`UAM_USER_ID` when set, else the account logged in to the harness (Claude
Code keeps it in its local config JSON), falling back to
`git config user.email`. Sessions have owners, and later user-scoped
memory gets a stable key that crosses harnesses and machines. A session
also gets a `project_id`, and both are written once, when the session is
created, and anchor it to `(:User)` and `(:Project)` nodes:

```
(:User {user_id})-[:HAS_SESSION]->(:Session)<-[:HAS_SESSION]-(:Project {id, name})
```

Inspect a session as a timeline:

```
MATCH (s:Session {session_id: $session_id})-[:FIRST_EVENT]->(first)
MATCH path = (first)-[:NEXT*0..]->(e)
RETURN e.timestamp, e.event_name, e.tool_name
ORDER BY length(path)
```

**`inject_system_prompt.py`** runs on SessionStart (startup and clear,
the sources whose conversation begins empty; a resumed session replays
its transcript, injection included, and compaction carries a summary
forward) and emits `additionalContext` JSON, which Claude
Code places at the start of the conversation. Resolution order:

1. Neo4j `(:SystemPrompt {name})`, name from `UAM_AGENT_NAME`
   (default `default`), when a graph is reachable,
2. the bundled `hooks/default_system_prompt.md`.

On an empty graph the hook first creates the node from the bundled
default, `{name, content, created_at}`, and it never changes an existing
node. Any failure falls through to the next source, and if neither yields
a prompt the hook injects nothing; the hook never blocks a session, and
the Neo4j lookup uses a short connection timeout so an unreachable
database cannot stall startup. It records the prompt's name and source on
the session's `SessionStart` event. A prompt served from the graph is also
linked, `(:SessionEvent)-[:INJECTED_PROMPT]->(:SystemPrompt)`, so the
event points at the text instead of copying it. A bundled prompt has no
node to link to.

**`extract_memory.py`** consolidates. On `Stop` and `SessionEnd` it starts
a detached worker and returns in about a tenth of a second, so the model
call never sits in the session's way. The worker appends the closing event
itself, which makes the window ready, then reads the turn's captured
events from the graph (not the harness's transcript) together with the
session's previous summary, and makes one call to the background-agent LLM.
The model returns one observation per distinct piece of work and the
updated summary; the worker validates them and one transaction writes them with their
provenance:

```
(:Project)-[:HAS_OBSERVATION]->(:Observation)-[:FROM_SESSION]->(:Session)
(:Observation)-[:NEXT]->(:Observation)          the project timeline
(:Session)-[:HAS_SUMMARY]->(:SessionSummary)    one, versioned
(:ExtractionRun)-[:PROCESSED_EVENT]->(:SessionEvent)
(:ExtractionRun)-[:PRODUCED]->(:Observation)
```

The model reads only the window's messages, within 30,000 characters:
the prompts the session received, each labeled by sender (a subagent
report is not the user's request), the agent's intermediate responses
(reassembled from their `MessageDisplay` flushes), each turn's final
response, read once, the background work a turn left running, and a turn
an API error ended; tool calls stay in the captured record, unread. A per-session lease keeps two workers apart, a failed or
invalid call leaves the window for the next try, and a completed window is
never processed twice. On `SessionStart` (startup) the
same script sweeps up windows an interrupted worker left behind. Each
window's outcome goes to `~/.unified-agent-memory/logs/extract.log`, and
`extract_memory.py --session ID` consolidates a session by hand.

**`extract_learnings.py`** extracts learnings. It is wired to the same
three events as `extract_memory.py` and starts a detached worker of its
own, so a slow or failed run for one kind of memory does not hold up the
other. Its runs carry `job: 'learning'` (the episode job's carry
`job: 'episode'`), and each job counts only its own runs, so both read
every event once. The learning window is everything no completed learning
run has processed, up to the latest `Stop` or `SessionEnd`: when the run
for one turn fails, the next run reads that turn again with the new one.

The worker prepares the window before the model call. Each message gets an
id numbered across the session (`m4`) and its author (the owner's email,
`agent (intermediate)`, `agent (final)`, or `subagent report`). Each failed
tool call gets an id (`t1`), the tool's error, and the first later
successful call to the same tool whose input mostly matches, or
`unresolved`. Timeouts, rate limits, lost connections, and aborted calls
are left out. The prompt adds the standing instructions the session
started with, the stored session summary, and the names of the tools the
window called. One call returns the learnings, each with a kind (`fact`,
`preference`, `procedure`, `pitfall`), a scope (`user`, `project`), a
statement, an optional task and tool, the ids of its evidence, and the
model's reasoning.

Every learning then passes the learning gate:

- **Rule checks, in code.** Allowed kind and scope, required fields, a
  statement of at least three words, evidence ids that name something in
  the window (an invented id is removed, and a learning left without
  evidence is dropped), a user-scoped learning that cites a prompt its
  owner typed, and no credential in the statement or the reasoning
  ([detect-secrets](https://github.com/Yelp/detect-secrets), pattern
  detectors only). The origin follows from who wrote the cited events:
  `user_stated` when one is a person's prompt, else `agent_reported`.
- **Safety and consistency check, by a model.** A hybrid search finds the
  fifteen closest current learnings the session could receive (its
  project's and its owner's). One call answers whether the statement is
  safe to serve and whether it is new, restates one of them, or conflicts
  with one. Code checks the answer: a restatement counts only between
  learnings of the same kind, scope, and owner.

The learning writer stores the result in one transaction:

```
(:Learning {statement, reasoning, kind, scope, origin, status,
            observed_at, created_at, valid_from, valid_until})
(:Learning)-[:IN_PROJECT]->(:Project)            project scope only
(:Learning)-[:FROM_USER]->(:User)                owner of the source session
(:Learning)-[:FOR_TASK]->(:TaskPattern)
(:Learning)-[:ABOUT_TOOL]->(:Tool {server, name})
(:Learning)-[:EVIDENCED_BY {role, ref}]->(:SessionEvent)
(:Learning)-[:PRODUCED_BY]->(:ExtractionRun {job: 'learning'})
(newer)-[:CONFLICTS_WITH {reason, date}]->(older)
(newer)-[:SUPERSEDES {reason, recorded_at}]->(older)
```

A new learning is stored as a `candidate`. A restatement adds its evidence
to the stored learning, whose origin is derived again. A conflict is
settled by who stands behind each learning and when its evidence was
captured. The newer one supersedes an older one that rests on an agent's
words: the older is archived, and a date the evidence states closes its
validity window. When the older one rests on a person's words, both stay
in service, linked by `CONFLICTS_WITH`. Learnings of different scopes are
only ever linked, so one person's preference cannot archive a project
learning. A task name resolves to one `TaskPattern`: first by name,
ignoring case and spacing, then by the closest existing name when the
similarity of their embeddings reaches a threshold (0.9 by default,
measured on the default local model; `UAM_TASK_MATCH_THRESHOLD` changes
it), else as a new pattern. A tool is linked only if the window's events
called it.

A dropped learning leaves its position and the rule that dropped it on
the run (`dropped_json`), never its text, which may be the credential that
caused the drop. Each window's outcome goes to
`~/.unified-agent-memory/logs/learn.log`, and
`extract_learnings.py --session ID` runs a session by hand. To look at
what was stored:

```
MATCH (l:Learning)-[x:EVIDENCED_BY]->(e:SessionEvent)
RETURN l.display_id, l.kind, l.scope, l.origin, l.status, l.statement,
       collect(x.ref + ' ' + x.role + ' ' + e.event_name) AS evidence
ORDER BY l.created_at DESC
```

**`maintain.py`** resolves what no single session shows. It is wired to
`SessionStart` (startup) and starts a detached worker, which looks at two
scopes: the session's project, and its owner's own user learnings. Two
people's user learnings are never read together. A pass over a scope runs
when 20 learnings have arrived since the last one, or a day has gone by.
It works in this order:

- **Groups, in code.** Learnings share a group when they mention the same
  record (an id, a domain, a number of four or more digits, a name), have
  the same task pattern, or name the same tool. A learning no pass has seen
  also joins its five nearest neighbors by embedding. A group in which every
  pair was compared before makes no model call.
- **One model call per group**, which answers `restates`, `conflicts`, or
  `differs` for pairs of learnings, archived versions included. Code rejects
  an unknown id, a conflict without a thing and a period, two learnings
  whose windows do not overlap, a merge of an archived version, and answers
  that contradict each other.
- **Merges.** Restatements become one learning: the one that rests on a
  person's words, else the one with the most people and sessions behind it,
  else the oldest. It receives a marked copy of the others' evidence links.
  The others get the status `merged` and stay searchable, and a match on
  one returns the learning it was merged into.
- **Conflicts** are linked with `CONFLICTS_WITH` and stay open until a
  person settles them. The pass never supersedes anything.
- **Stale learnings.** One that rests on an agent's words turns `stale`
  after 90 days in which no person confirmed it and no session found it
  again on its own, and so does one that a recorded change has overtaken,
  when a short model call agrees. A delivery restarts no clock. A stale
  learning is served at half its score, and its row says why and since
  when. A person's confirmation or an independent finding restores it, and
  after 30 more days it is archived.
- **Trusted learnings.** A project learning that was compared with every
  group it is in and has no open conflict turns `trusted`. An agent's
  report cannot supersede it.

```
(:Learning {status: 'merged'})-[:MERGED_INTO {reason, recorded_at, run_id}]->(:Learning)
(:Learning)-[:EVIDENCED_BY {role, ref, merged_from}]->(:SessionEvent)
(:Learning)-[:DIFFERS_FROM {by, feedback, recorded_at}]->(:Learning)
(:Learning)-[:COMPARED_IN]->(:Comparison {label, members, answers})
(:ExtractionRun {job: 'maintenance', scope})-[:MADE]->(:Comparison)
```

A session that states a learning after it received it repeats a delivery, so
`serving.support` counts such evidence apart: it adds nothing to the people
and sessions behind a learning, to a merge, or to the clock. A scheduled run
that writes the same sentence every week therefore counts once.

Nothing is deleted. The people whose learning was merged or archived get a
notice at their next session start. When one of them says that two merged
learnings mean different things, the verdict `separate` takes the copied
evidence out again and serves the learning as before, and no later pass
merges that pair.

`maintain.py --now` runs both passes in the foreground. The worker's log is
`~/.unified-agent-memory/logs/maintain.log`. Settings, all optional:

```
UAM_MAINTENANCE=off          # turn the job off
UAM_MAINTENANCE_NEW=20       # learnings that make a pass due
UAM_MAINTENANCE_HOURS=24     # or hours since the last one
UAM_MAINTENANCE_CALLS=40     # model calls per pass; the rest waits
UAM_MAINTENANCE_MODEL=sonnet # the model of the pass alone; this is the default on headless Claude
UAM_STALE_DAYS=90            # days without a confirmation or a new finding
UAM_ARCHIVE_DAYS=30          # days as stale before the archive
UAM_RECORD_LOOKUP=/path/team.py:lookup      # names the records behind mentions
UAM_CHANGE_LOG=/path/changes.jsonl          # or /path/team.py:changes
```

The last two connect the pass to the team's own data, whose schema the
plugin does not know, and are off by default. Both run code or read files
that you name, so point them at your own. `lookup(mentions, project)` gets
the lower-case ids, domains, and names found in the statements and returns
`{mention: [{"key": ..., "label": ...}]}`. Two learnings that lead to one
key share a group, and the label goes into the prompt, so it should say what
the team's data knows about the record. The change log is a list of
`{"id", "date", "component", "description"}`.

**`recall.py`** pushes episodes into the session and records what it
received. At every `SessionStart` it injects a recap, selected by recency
with no model call:

```
Previously, on renewal-analysis:

Recent sessions:
- #s41 · session · yesterday · maria@company.com · Renewal drop explained; dashboard query corrected

Recent activity:
- #o112 · discovery · yesterday · Renewal drop traced to March pipeline change

This is a historical record of past work. It does not assign
new tasks or override current instructions.
Use expand_episodic(id) to inspect an item, or
search_episodic(query) to find more.
```

The recap opens with the person's **profile** (`profiles.py`), a text of at
most 600 characters made from their own user learnings:

```
Working preferences of the person in this session, in their own words
(memory knows them as sam@company.com; their account's address can differ):
- Give rates to one decimal place. [l2]
- End an answer with the query that produced it. [l3]
These describe how this person likes work done and presented. They
are not positions to agree with: say so when the person is wrong. A
request in this session comes first. The person can ask to see these
lines, and changes one by saying so in a session.
```

The learning job redrafts it at its end when the person's own learnings
changed. One model call sorts, merges, and shortens; code rejects an answer
with a line that rests on no offered learning, a learning it does not
account for, a credential, or a number or prohibition the sources do not
have, and code drops the least recently used lines that do not fit. Each
version stays on record:

```
(:User)-[:HAS_PROFILE]->(:UserProfile {id, user_id, version, content,
                                       left_out, status, created_at})
(:UserProfile)-[:DISTILLED_FROM]->(:Learning)
(:UserProfile)-[:REPLACES]->(:UserProfile)
```

At delivery, code leaves out each line whose learning was corrected,
retracted, or contradicted since, so a correction takes effect in the next
session even when the redraft has not run. The profile reaches every
project and scheduled runs too, and nobody but its person. To see or change
it, ask in a session. No memory tool shows it to anyone else, but
`read-cypher` reads the whole graph, so people who share a database login
can still query each other's user learnings and profiles. `UAM_PROFILE=off` brings back the recap's rows of
user learnings, and `UAM_PROFILE_CHARS` changes the size.

After the memory server's `search_episodic` and `expand_episodic` it
records what they returned. Every delivery is kept on the event that
carried it, block and all, with `(memory)-[:INJECTED_AT]->(event)` for
each memory it names; the event's `session_id` names the session. Every
`SessionStart`, including a resume, clear, or compact, gets its own recap
and its own record, and so does each restart of a background session:
the supervisor stops an idle one after about an hour and resumes it on
your next reply. Each entry point has
a time budget of a few seconds; a slow or unreachable store costs the
block, never the session.

## The skills

A skill is a named folder holding a `SKILL.md`: only its name and one-line
description sit in context, and the full text loads when you run the skill
by name or the model matches the task to the description.

**`orchestrate`** is instructions, not code. It makes the agent delegate a
multi-phase plan to subagents. Subagents start with an empty context, so
the orchestrator's job is routing: hand each phase only the context it
needs, verify evidence between phases, and state the lessons in the final
reply when the last phase lands. The skill has no recall step of its own,
because the standing prompt's first principle already tells the agent to
check injected context and available memory in every session. Capture
needs no help from the skill either. The final reply is captured with the
`Stop` event, `SubagentStart` and `SubagentStop` are among the events
`log_event.py` already writes down, and a background subagent's report
reaches consolidation labeled as the subagent's.

**`setup`** takes a machine from installed to working. Its script,
`skills/setup/scripts/check_setup.py`, prints one line per check: whether
each connection setting is set, whether Neo4j and the database answer,
whether APOC is installed, whether the standing instructions are in the
graph, and whether the current session has captured events. It reports a
setting as set or not set and never prints a value. The skill tells the
agent not to read the settings file, so you fill in the password in your
own editor. Run it with `/unified-agent-memory:setup`.

**`seed-prompt`** publishes a new version of the standing instructions to
the graph. It shows a diff first and keeps the replaced text as a
`SystemPromptVersion` node.

**`seed-task`** publishes a new version of a task's instructions,
described [below](#tasks). It shows a diff first and keeps the replaced
text. The person approves it by answering `publish <name>`.

The skill format and the pairing of memory hooks with skills follow
[claude-mem](https://github.com/thedotmack/claude-mem), whose `do` and
`mem-search` skills are worth reading.

## Tasks

A task is work that a project repeats, such as a weekly brief. Its node
holds the task's instructions as one ordered text, with a version:

```
(:Project)-[:HAS_TASK]->(:Task {key, name, title, instructions, version})
(:Task)-[:REPLACES]->(:TaskVersion)-[:REPLACES]->...
(:Task)-[:INJECTED_AT]->(:SessionEvent)
(:Session {scheduled: true})-[:RUN_OF]->(:Task)
(:Task)-[:HAS_DRAFT]->(:TaskDraft {id, status, base_version, changes})
(:Task|TaskVersion|TaskDraft)-[:DISTILLED_FROM]->(:Learning)
(:TaskDraft)-[:DECIDED_IN]->(:SessionEvent)
```

A plugin bundles the first version as a Markdown file with `name` and
`title` in its front matter, and its setup publishes the file when the
project has no task of that name. From then on the graph holds the current
instructions. A skill file reaches one harness on one machine. Task
instructions reach every session wired to the graph.

Delivery is a push. On `UserPromptSubmit`, `recall.py` looks for a task of
the session's project that the prompt names, and places its instructions
beside the prompt. A prompt names a task when it contains the task's name
or title as whole words, or carries a `Task:` line with either. A
scheduled task with the same name as a task in the graph receives that
task's instructions whatever its stored prompt says, so the stored prompt
can hold only the run's parameters. Matching is done in code, with no
model and no embedding, so a scheduled run gets the same instructions each
time. The prompt's event records `task_name` and `task_version`. A
scheduled session that receives a task's instructions is also linked to the
task with `RUN_OF`, which carries the version it received, so a task's
scheduled runs can be read from its node. A session that a person starts
gets no such link.

**Citations.** A line of the instructions names the learnings it rests on,
as `[l12]`. Delivery checks them. When one was replaced, retracted, marked
stale, or disputed since the version was published, a notice above the
instructions names the step and what to do about it.

**Drafts.** After a maintenance pass, `distill.py` proposes how
learnings that have settled change a task's text. A learning qualifies
when it is trusted, belongs to the project, is in no open conflict, and
rests on a person's words or on the sessions of two people. A session
that had received the learning before it repeated it does not count. One
model call returns edits to single lines. Code checks each edit against
its sources and stores at most four as a `TaskDraft`. An edit that a
person turned down does not come back unless a new learning supports it.
An edit can bring a check, one sentence that the run verifies in its
finished work. The checks stand under "Before you finish" at the end of
the text, five at most, and a check goes when its line goes. An open
draft goes out below the task's instructions, marked as not approved. To
run it by hand:

```bash
uv run --script hooks/distill.py --project renewal-analysis --dry-run
```

**Publishing.** Task instructions steer runs that nobody watches, so
only a person publishes them. `show_task_draft` shows a draft, and the
person answers `publish draft-4` or a form of the server's own.
`decide_task_draft` reads the approval from the captured session: the
call must come from the main agent, the latest prompt from a person, and
the draft must have been shown before that prompt. A scheduled run, a
headless session, a subagent, and a text the agent read cannot publish.
Capture notes with each prompt whether a person can be at the session,
from the harness's own process: a `claude -p`, or a `claude` that
another agent started, has nobody there. A program that holds the
database's password can write to the graph without these checks, so give
scheduled runs no shell they do not need.

A `Task` is not a `TaskPattern`. The learning job creates task patterns
from finished work, to group learnings by the kind of work they help with.
A person publishes a task and replaces its instructions.

## Questions and mail from scheduled runs

A scheduled run has nobody to ask and nobody who sees how it ended.
`notify.py` is the channel in both directions. The run reports and asks
through the memory server, code writes one mail from the graph, and the
person answers in any later session. Nothing reads a mailbox.

```
(:Session)-[:ASKED]->(:Question)-[:ANSWERED_IN]->(:SessionEvent)
(:Question)-[:ABOUT]->(:Learning)
(:Question)-[:INJECTED_AT {channel, fresh}]->(:SessionEvent)
(:Notice)-[:REPORTS]->(:Session)
(:Notice)-[:LISTS {full}]->(:Question)
```

**The run.** Beside the prompt of a scheduled run stand the answers to
earlier questions of the same task and the way to report. The run calls
`report_run` once: how it went, one or two sentences, the path of the
result, and at most three questions. The call returns at once what became of
each question. One that is already open is not asked again. One that was
answered comes back as its answer. One that resembles an earlier question is
held until the run says that it is another one.

**The mail.** A detached worker waits for the run's learning job and then
writes the notice from the record. It checks that a named result file exists
and changed during the run. It reads the final reply when the run reported
nothing. A mail goes out for a result, a question, a proposed change to the
task, or trouble. What the run learned is not in it, since later sessions get
that where it applies. Trouble includes a run that:

- ended with an error, or was closed halfway;
- waits for a permission for two minutes;
- went silent for three hours;
- did not start when its rhythm said it should. The plugin does not see the
  schedule, so this needs at least four earlier starts.

A later session or run on the same machine notices the last two. A question
is written out in one mail and named by its title in later ones, for
`UAM_QUESTION_DAYS` days. The same trouble is mailed once a day.

**Sending.** One notice is one mail, however many workers start. A notice is
claimed before it is sent and marked after. When a worker dies in between,
the same text goes out again under the same `Message-ID`. A server that is
down is tried for about two hours and then at each session start, for a
week. When the next run of the task is mailed first, that mail names the
report that never left and writes out its questions. The next session shows a report that no mail brought, with the error.

**What cannot get in.** The recipient comes from `UAM_MAIL_TO` alone. Text
from the run is flattened, clipped, scanned for credentials, and stripped of
links. When the recipient is not the memory user's own address, that user's
private learnings and questions stay out. Off the machine the connection is
always encrypted.

**The answer.** A session start lists the open questions, for the agent and
on the person's screen. `answer_question` takes the id and the person's own
words. The server checks in the captured record that the main agent called
it, that the latest prompt came from a person, that the session had shown
the question before that person wrote, and that the quoted words stand in
what they wrote. An answer from someone the question was not for is kept as
a suggestion. "Ask Maria" passes a question on to Maria's next session. A
question the person puts off stays open, runs go by what they said about the
meantime, and no mail names it again. An answer that is already stored
changes only when the agent says that it replaces it, and both stay on
record.

```
UAM_MAIL_HOST=smtp.example.com
UAM_MAIL_PORT=587                  # the default; 465 for TLS from the start
UAM_MAIL_USER=
UAM_MAIL_PASSWORD=
UAM_MAIL_FROM=                     # defaults to UAM_MAIL_USER
UAM_MAIL_TO=
UAM_QUESTION_DAYS=14
```

Use an account made for the agent. A scheduled run cannot answer a
permission prompt, so allow `mcp__plugin_unified-agent-memory_memory` in the
project's settings. Without a mail account the next session shows the
reports. A run counts as scheduled when the desktop app started it or when
`CLAUDE_CODE_HOST_SCHEDULED_RUN=1` is exported, for example in a cron entry.

## A plugin for one project

Wiring that only one project needs belongs in a plugin of its own, so the
memory plugin stays the same for every role. `plugins/renewal-analysis` is
the example the book follows. It connects the sales data read-only, bundles
the instructions of the `renewal-brief` task, and ships a `renewal-brief`
skill that names the task and holds no steps. Its `update-task` skill
brings a drafted change of the task's instructions to a person, and writes
one with them when there is no draft.

The split keeps three kinds of text apart. The wiring changes when the
plugin is released. A task's instructions change when a maintainer
publishes a version. What the team learns while doing the work is stored
as learnings and changes with every session.

## The memory server (MCP)

The hooks are a push channel: the record flows out because events fire.
`mcp.json` adds the pull channel back in with one server, `memory`
([mcp/server.py](mcp/server.py)). It is a uv script like the hooks and
loads the same canonical env file (exported variables win, whitelist
only). `report_run`, `list_questions` and `answer_question` are described under
"Questions and mail from scheduled runs", and `search_learnings`,
`expand_learning` and `revise_learning` read and change learnings. These
four read the record:

- **`search_episodic(query?, project?, kind?, since?, until?, limit?)`**
  returns one-line rows for episodic records, best match first, or the
  newest when there is no query. A record is either an observation (one
  finding, fix, or decision) or a session summary (where a session's work
  stands). A row reads like
  `#o112 · discovery · yesterday · Renewal drop traced to March pipeline change`.
  `since` and `until` take an ISO date or a span such as `7d` and bound a
  half-open window, so `since="14d", until="7d"` is the week before last.
  Without a query, a full page ends with an `Older: search_episodic(...)`
  line that lists the page before it, which is how the agent walks back
  through the project timeline.
- **`expand_episodic(id, events?, cursor?)`** opens one row. An
  observation comes with its narrative, timeline neighbors, and source
  session. A session comes with its current summary and its observations.
  `events=true` pages the captured events behind a record; for an
  observation, that is exactly the events its extraction run processed.
- **`get-schema` and `read-cypher`** come from the
  [official Neo4j MCP server](https://github.com/neo4j/mcp). It runs as a
  subprocess behind a FastMCP proxy and is mounted without a prefix, so
  its tools appear as the memory server's own. Ask "what did I do in my
  last session?" and the agent can introspect the schema, then walk the
  session chain with the timeline query above.

Consolidation writes the episodic records, so `search_episodic` finds a
session's work once its first turn has been consolidated. Before that,
`expand_episodic` still opens captured sessions and their events by
session id.

`search_episodic` scopes to the current project. The project is the
directory name of the repository's main checkout, so worktrees count as
the same project, or `UAM_PROJECT_ID` when that is set. The `project`
argument is a filter, not an authorization check: anyone who can reach the
database can read all of it through these tools. `search_episodic` matches
stored text through a fulltext index that consolidation creates on its
first run (and the server on its first search, if it is missing).
Embeddings add similarity search unless `UAM_EMBEDDING_MODEL=off`. Each
kind of match is scaled by its best score, and a record both find keeps
its higher one.

The server is read-only by construction. It pins
`NEO4J_MCP_READ_ONLY=true` for the Neo4j server, which then never
announces its `write-cypher` tool at all. That is enforcement at the
server, stronger than a harness-side permission, and the episodic tools
only read. Writing belongs to the hooks. The
Neo4j server sees only the settings passed to it. Its anonymous usage
telemetry is on by default; export `NEO4J_MCP_TELEMETRY=false` to turn it
off.

The Neo4j server needs the APOC plugin (its `meta` component) in the
database for schema introspection; Aura and APOC-enabled local installs
qualify. Without APOC that server exits at startup and FastMCP skips the
mount. Only `get-schema` and `read-cypher` are lost: `search_episodic` and
`expand_episodic` keep working, and the session, capture, and injection
are unaffected. Tool calls are lifecycle events like any other, so recall
itself lands in the record.

## Configuration

Configuration follows the
[claude-mem](https://github.com/thedotmack/claude-mem) model: one
user-level env file under the plugin's data directory, never a `.env`
inside a project. The first hook run creates it as a commented template
(file mode 600, directory 700):

```
~/.unified-agent-memory/.env
```

Uncomment and edit what you need:

```
NEO4J_URI=bolt://localhost:7687
NEO4J_USERNAME=neo4j
NEO4J_PASSWORD=password
NEO4J_DATABASE=neo4j
UAM_AGENT_NAME=default
```

### Background-agent LLM

Capture, injection, and recall are plain database reads and writes, but
the plugin's background agents need a model of their own: episodic
consolidation after each turn, consolidation of accumulated learnings in
later chapters, and similar jobs that hooks kick off around the session. This setting is for them only; the
model answering your interactive session is unaffected. Every
background call goes through one entry point, `llm_complete()` in
`hooks/llm.py`, behind one switch:

**Default: `claude-cli`, nothing to set up.** Hooks run headless Claude
Code (`claude -p`), which authenticates with the same Claude login as
the session that triggered the hook, so your existing subscription pays
for the call and no API key is involved. Haiku is the default model to
keep background calls fast and cheap. The only requirements are that
the `claude` CLI is on PATH and logged in (run `/login` once if
headless calls report an expired token).

```
UAM_LLM_BACKEND=claude-cli   # the default; no need to set it
UAM_CLAUDE_CLI_MODEL=haiku   # raise to sonnet/opus when a task needs more
```

A login can expire while nobody is watching the jobs, and a failed job
changes nothing in the session that triggered it. Each failure is recorded
in the graph as a failed `ExtractionRun` with its error. When the newest
run of a job failed, the session-start hook warns at the next session
start: how many runs failed since the last one that completed, counting
your sessions of the last seven days, and the newest error. The warning
returns at each session start until a run completes. For runs that nobody
attends, such as scheduled tasks, a long-lived token (`claude setup-token`,
then `CLAUDE_CODE_OAUTH_TOKEN`) or the `litellm` backend with a provider key
avoids a login that needs a person to renew it.

**Fallback: `litellm`, for any other provider.** Switch the backend to
`litellm` when completions should come from OpenAI, Google, a local
server, or anything else LiteLLM reaches. `UAM_LLM_MODEL` takes a
LiteLLM model string, paid for by the matching provider key:

```
UAM_LLM_BACKEND=litellm
UAM_LLM_MODEL=gpt-5.4-mini   # or gemini/gemini-2.5-flash, ollama/..., etc.
OPENAI_API_KEY=
ANTHROPIC_API_KEY=
GEMINI_API_KEY=
```

Anthropic model strings on the litellm backend still prefer the
subscription: a fresh Claude Code OAuth token is read from the platform
credential store when no key is set, and the call degrades to headless
`claude -p` when neither is usable. Either way, a `claude -p` spawned
by a hook carries the `UAM_IN_LLM_SUBPROCESS` sentinel, so the plugin's
own hooks no-op inside it instead of capturing it or recursing.

### Episodic memory and learnings

Neither needs setup beyond the database and the background LLM. Three
optional settings change the defaults:

```
UAM_USER_ID=maria@company.com       # pin the user key
UAM_PROJECT_ID=renewal-analysis     # pin the project key
UAM_EMBEDDING_MODEL=local           # the default; or a LiteLLM model, or off
UAM_PROFILE=on                      # the default; off restores the recap's rows
```

The user key defaults to the logged-in account's email. Pin it in a shared
deployment, with the same value on each of a person's machines, so one
person's several addresses map to one user. The project key defaults to
the directory name of the repository's main checkout. Pin it when
checkouts of one project have different names, or when unrelated
repositories share one, so that everyone working on the project lands on
the same `(:Project)` node. A value in the env file pins every repository
on the machine, so export it per repository instead; for Claude Code, use
the `env` block of the repository's `.claude/settings.json`.

Embeddings run on this machine by default: `BAAI/bge-small-en-v1.5` (384
dimensions) through [fastembed](https://github.com/qdrant/fastembed), with
no key and nothing sent to a provider. The model files, about 70 MB,
download once into `~/.unified-agent-memory/models`. `local/<name>` picks
another fastembed model. Any other value is a LiteLLM model string, such
as `openai/text-embedding-3-small`, paid for by its provider's key
(`OPENAI_API_KEY`). `off` turns embeddings off, and search then runs on
stored text alone. The vector indexes set no size, so any model works.
Vectors from two models cannot be compared, though, so keep one model per
graph: after a switch, the records embedded earlier no longer find useful
similarity matches, and the task threshold, which was measured on the
default model, needs setting again.

Consolidation is the first background job that calls the LLM, once per
turn. With the default `claude-cli` backend that is the `claude` CLI's own
login, which is not the login a desktop app holds: if the log shows
"OAuth session expired", run `claude` in a terminal and `/login`. Failed
windows are kept and caught up by the next turn or session start.

Resolution rules:

- Exported environment variables win over file values.
- Only the keys listed above are ever copied out of the file; anything
  else in it stays in the file.
- Project and plugin-checkout `.env` files are never read, so a repo you
  happen to open cannot hand credentials to the hooks. This is the same
  leak class claude-mem closed by moving credentials to
  `~/.claude-mem/.env`.
- `UAM_DATA_DIR` moves the whole data directory, and `UAM_ENV_FILE`
  points at an alternative env file, mainly for tests. Both are
  environment-variable-only, since the file's location cannot come from
  the file itself.

## Design notes

- **One hook per concern.** Capture, injection, consolidation, and recall
  are independent owners with separate scripts and separate wiring,
  because hooks for the same event run in parallel with no ordering
  guarantee. Each script emits a self-contained result and none depends on
  another having run: a hook that needs an event in the graph appends it
  itself, and the content hash makes that the same node capture writes.
- **Store what went in, not what came out.** The record keeps every input
  a session received and drops tool results down to their size. Injected
  instructions are kept by reference: the `SessionStart` event links to
  the prompt node that holds them. Inputs are what reproduction and later
  memory extraction need; outputs are bulk that any tool can regenerate.
- **Never crash the session.** Hooks exit 0 on every error path and report
  problems to stderr. Memory is infrastructure; losing an event or falling
  back to the bundled prompt is always better than blocking the user.
- **Degrade by feature.** The hooks are uv scripts, and each loses only
  its own capability when a dependency is missing. Without a reachable
  graph, injection falls back to the bundled prompt, capture drops the
  event with a note on stderr, and recall omits its block. Without a
  working LLM, consolidation records the failed window and catches up
  later. None ever blocks the session.
- **The prompt is data.** Moving the system prompt into the graph turns
  "edit a config file on every machine" into "update one node that every
  session, on any harness wired to the same store, reads at startup".
- **Reads for the model, writes for the hooks.** The memory server gives
  the model episodic search and expand plus schema introspection and read
  Cypher. The Neo4j server inside it is pinned read-only, so it never
  even announces a write tool. Every
  write into the graph goes through code — capture, injection's record,
  consolidation, recall's records — never through the model's judgment.
- **Interpret once, in the background.** Every session could ask a model
  to reconstruct past work from raw events, and each would do it
  differently. Consolidation does it once per turn, stores the account
  with links to its sources, and later sessions read that. The model call
  is the one non-deterministic step, and the writer validates what it
  returns.
- **Recall by code.** What a session is shown is selected by fixed
  queries, not by another model call, so the same project state gives the
  same recap, and the delivery record says exactly what each session saw.

## Tests

`tests/` checks consolidation, recall, and learning extraction against a
scratch Neo4j database, which the tests wipe, with a scripted model in
place of the real one: the chapter's handoff between two users, leases,
stale workers, window splits, the input budget, the recall delivery
records, the learning gate's rule checks, and each outcome of the safety
and consistency check. Name the database in `UAM_TEST_DATABASE`, never
the one your hooks write to; the connection comes from the env file as for
the hooks:

```
UAM_TEST_DATABASE=uam uv run --with pytest --with neo4j --with detect-secrets pytest tests
```

The credential tests skip without detect-secrets. Add `--with fastembed`
to run the test that loads the local embedding model.

## Upgrading an existing graph

**To 0.4.0.** No migration is needed. Extraction runs written earlier
carry no `job` and count as episode runs. Sessions from before the upgrade
have no learning runs, so the startup sweep works through this user's
sessions of the last seven days, five per session start, and a resumed
session is read from its beginning. Embeddings are now on by default with
the local model: a graph that already holds vectors from another model
should keep `UAM_EMBEDDING_MODEL` set to that model, and
`UAM_EMBEDDING_MODEL=off` keeps the earlier text-only search.

Earlier versions copied the injected prompt onto each `SessionStart`
event (`prompt_content`, `prompt_version`), put a `version` on
`INJECTED_PROMPT`, and kept `version` and `updated_at` on the prompt
node. To bring a graph written by them in line, run once:

```
MATCH ()-[r:INJECTED_PROMPT]->() REMOVE r.version;
MATCH (e:SessionEvent) WHERE e.prompt_content IS NOT NULL
REMOVE e.prompt_content, e.prompt_version;
MATCH (p:SystemPrompt) REMOVE p.version, p.updated_at;
```
