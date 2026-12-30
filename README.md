# Unified Agent Memory

A Claude Code plugin that gives an agent a memory which outlives the
session. It is the companion to a book, and each part follows from the one
before it:

1. **Capture.** Every lifecycle event of a session is stored in Neo4j.
2. **Custom instructions.** A session starts with a system prompt that is
   kept in the graph, so changing it is a data update.
3. **Episodes.** After each turn a background job reads the captured events
   and writes what was found, fixed, or decided, and where the work stands.
4. **Learnings.** A second job draws short statements that should change
   later work, each with the messages behind it. A person can confirm,
   correct, or retract one.
5. **Maintenance.** A daily pass over the stored learnings merges
   duplicates, links conflicts, and marks what has gone stale.
6. **Tasks and profiles.** Settled learnings become a proposed change to a
   task's instructions, which a person publishes. A person's own
   preferences become a short profile.
7. **Recall.** Hooks place some of this in a session, and a memory server
   lets the agent search the rest.
8. **Questions and mail.** A scheduled run reports by mail and leaves
   questions that a person answers in a later session.

## Install

```
claude plugin marketplace add tomasonjo/unified-agent-memory
claude plugin install unified-agent-memory@uam
```

Then run `/unified-agent-memory:setup` in a new session. It checks `uv`,
Neo4j, and the settings file, says which settings to fill in, and confirms
that the session's events reach the graph.

You need:

- [`uv`](https://docs.astral.sh/uv/). The hooks are PEP 723 scripts, and uv
  builds their environments on the first run.
- A Neo4j database that memory has to itself. The plugin writes `User`,
  `Project`, and `Observation` nodes, labels that other applications use too.
- The `claude` CLI, logged in, for the background jobs. Another model
  provider works as well ([Background-agent LLM](#background-agent-llm)).
- APOC (`meta` component) in the database, for the memory server's
  `get-schema` and `read-cypher` only.

Without Neo4j a session still gets the bundled custom instructions, and
capture drops the event with a line on stderr.

To try a checkout without installing it, use
`claude --plugin-dir /path/to/unified-agent-memory`.

The marketplace lists a second plugin, `renewal-analysis`, with the wiring
that one project needs: a read-only connection to its data, the first
version of its `renewal-brief` task, and the skill that names the task. The
book's examples run on the invented sales data in
[examples/sales-data](examples/sales-data/README.md), which
`/renewal-analysis:setup` loads.

## Which file does what

```
hooks/
  hooks.json               which script runs on which event
  common.py                settings, identity, schema, and the event writer
  log_event.py             capture
  inject_system_prompt.py  the custom instructions (default_system_prompt.md)
  recall.py                what is placed in a session, and the record of it
  notify.py                an unattended run's report: prompts, mail worker

  extract_memory.py        job: events to episodes
  extract_learnings.py     job: events to learnings, then the profile
  maintain.py              job: the pass over stored learnings, then the drafts
  lease.py                 keeps two workers off the same work
  llm.py                   the jobs' model, and embeddings

  episodes.py              reads episodes
  learnings.py             the learning window, the gate, and the writer
  serving.py               reads learnings: search, rows, notices
  feedback.py              a person's verdict on a learning
  maintenance.py           groups, merges, conflicts, stale, trusted
  profiles.py              a person's preferences as one text
  tasks.py                 a task's versions and drafts, and who may publish
  runs.py                  a task on request, in the chat or in the background
  instructions.py          a task's text: lines, citations, edits, checks
  distill.py               settled learnings to a proposed change of a task
  sync_pages.py            reads the team's wiki pages into memory
  pages.py                 pages, sections, and who wins a disagreement
  questions.py             what a run asks, and the answers
  notices.py               the mail about a run
  presence.py              whether a person is behind a tool call
mcp/server.py              the memory server
skills/                    setup, orchestrate
plugins/renewal-analysis/  the plugin for one project
examples/sales-data/       the invented data
examples/wiki-pages/       four pages for sync_pages.py, and one edit
examples/renewal-risk-review/  a LangGraph workflow that reads and writes the memory graph
tests/                     against a scratch database, with a scripted model
```

Each module's docstring describes its rules and the part of the graph it
writes. This file gives the overview.

`mcp.json` has the file name that the
[Agent Plugins Specification](https://agent-plugins.org/specification)
gives it. `plugin.json` points to it.

## Capture

`log_event.py` appends one node per event to the session's chain:

```
(:User)-[:HAS_SESSION]->(:Session)<-[:HAS_SESSION]-(:Project)
(:Session)-[:FIRST_EVENT]->(:SessionEvent)-[:NEXT]->(:SessionEvent)-...
(:Session)-[:HAS_EVENT]->(every event of the main agent)
(:Session)-[:LATEST_EVENT]->(the newest of them)
```

A subagent's events carry its `agent_id` and form a branch of their own:

```
(the Agent call's PostToolUse)-[:SPAWNED]->(:SessionEvent {SubagentStart})
(SubagentStart)-[:NEXT]->...
(SubagentStop)-[:RETURNED_TO]->(the event that delivered its report)
```

What to know about the record:

- An event's id is a hash of its content, so two hooks that get the same
  payload write one node. Appends to a session queue on its lock.
- Prompts, tool inputs, and the agent's responses are stored, at most 8,000
  characters each. A longer prompt keeps its start and its end. Tool results
  are not stored. The record says only how long they were.
- The harness submits subagent reports, messages of other sessions, and
  scheduled prompts as prompts. `prompt_origin` tells them from what a
  person typed. A prompt that `/loop` or a script submits arrives without a
  mark and reads as `user`. The learning job and the memory server therefore
  also check whether a person attended the session and whether an agent's
  tool call had set up the same words.
- `user_id` is `UAM_USER_ID`, else the account logged in to the harness,
  else git's `user.email`. `project_id` is `UAM_PROJECT_ID`, else the
  directory name of the repository's main checkout. Both are written when
  the session is created and kept.
- A session that a schedule started is marked `scheduled`. The mark comes
  from the `<scheduled-task>` tag on its prompt and from
  `CLAUDE_CODE_HOST_SCHEDULED_RUN=1`, an undocumented variable of the
  desktop app (seen in Claude Code 2.1.345).
- A session that `run_task` started is marked `on_demand` and not
  `scheduled`. The plugin treats both as unattended, and reads a schedule's
  rhythm from the scheduled ones only.

A session as a timeline:

```
MATCH (:Session {session_id: $session_id})-[:FIRST_EVENT]->(first)
MATCH path = (first)-[:NEXT*0..]->(e)
RETURN e.timestamp, e.event_name, e.tool_name
ORDER BY length(path)
```

## Custom instructions

`inject_system_prompt.py` runs when a conversation begins empty (`startup`
and `clear`). It reads `(:SystemPrompt {name})`, with the name from
`UAM_AGENT_NAME`, and creates that node from
`hooks/default_system_prompt.md` when the graph has none. When the graph
cannot be reached, the session gets the bundled text and a warning. The
`SessionStart` event records which prompt it received.

To see or change them, ask for it or run `/unified-agent-memory:setup`. It
shows a diff first, publishes a new version, and keeps the replaced text.

## Episodes

On `Stop` and `SessionEnd`, `extract_memory.py` starts a detached worker and
returns, so no model call holds up the session. The worker reads the turn's
messages from the graph, makes one model call, and writes observations and
the session's summary:

```
(:Project)-[:HAS_OBSERVATION]->(:Observation)-[:FROM_SESSION]->(:Session)
(:Observation)-[:NEXT]->(:Observation)          the project's timeline
(:Session)-[:HAS_SUMMARY]->(:SessionSummary)    one, versioned
(:ExtractionRun)-[:PROCESSED_EVENT]->(:SessionEvent)
(:ExtractionRun)-[:PRODUCED]->(:Observation)
```

A failed call leaves the window for the next try, and a finished window is
not read again. At `startup` the script also looks for windows that an
interrupted worker left behind.

## Learnings

`extract_learnings.py` works the same way on its own `ExtractionRun`s. A
learning has a kind (`fact`, `preference`, `procedure`, `pitfall`), a scope
(`user` or `project`), and the messages or failed calls it rests on. Before
it is stored, code checks the evidence, the scope, and that it holds no
credential. A model then checks that it is safe to serve, and whether it is
new, restates a stored learning, or conflicts with one. From a run that
nobody attended, the job keeps only a failure together with its fix. A
window whose model call fails three times is stored without learnings, and
tries during an outage do not count.

```
(:Learning)-[:EVIDENCED_BY {role, ref}]->(:SessionEvent)
(:Learning)-[:IN_PROJECT]->(:Project)
(:Learning)-[:FROM_USER]->(:User)
(:Learning)-[:FOR_TASK]->(:TaskPattern)
(:Learning)-[:ABOUT_TOOL]->(:Tool)
(newer)-[:SUPERSEDES {reason, recorded_at}]->(older)
(one)-[:CONFLICTS_WITH {reason, date}]->(other)
```

| status | meaning |
|---|---|
| `candidate` | served; no pass has compared it with the others yet |
| `trusted` | served; a pass compared it and it is in no conflict (project learnings only) |
| `stale` | served with the reason; nobody confirmed it for long, or a change overtook it |
| `merged` | a match on it returns the learning it was merged into |
| `archived` | replaced by a newer version, or stale for long; served for a past period only |
| `retracted` | withdrawn by a person |

The origin says who stands behind a learning: `user_stated`,
`user_confirmed`, `documented` (a wiki page, see [Pages](#pages)), or
`agent_reported`. The gate compares a learning that
cites a person with what the person wrote. It cuts what the agent added, and
the answer to a question stays the agent's report.

A newer learning that contradicts an agent's report replaces it, and so does
a person's newer statement when the older one rests on their words alone.
When it contradicts someone else's words, both stay, linked as a conflict,
until a person decides. One person's preference cannot replace a project
learning.

**Feedback.** `revise_learning` passes on what a person said about a
learning the session received: `confirm`, `correct`, `retract`, `exception`
(for this session only), or `separate` (undo a merge). The server asks the
person through a form when the learning rests on someone else's words. A
correction is stored as a new version, and the people who received the old
one see a notice. A correction of a colleague's words that no form settled
replaces nothing. It is stored beside them, linked as a conflict, and later
work sees both.

**Maintenance.** At `startup`, `maintain.py` starts a pass over the
project's learnings and one over the person's own, when 20 learnings have
arrived or a day has gone by. Code forms groups of learnings that share a
record, a task, a tool, or a close meaning. One model call per group says
which pairs restate, conflict, or differ, and code checks the answer.
Restatements are merged into the one with the strongest evidence. An
agent's report turns `stale` after 90 days without a confirmation or a new
finding and is archived 30 days later. Nothing is deleted.

```
(:Learning {status: 'merged'})-[:MERGED_INTO]->(:Learning)
(:Learning)-[:DIFFERS_FROM]->(:Learning)        a person told them apart
(:Learning)-[:COMPARED_IN]->(:Comparison)
```

A session that repeats a learning it had received adds nothing to the
evidence, so a weekly run that writes the same sentence counts once.

**Two connections to the team's own data**, off by default.
`UAM_RECORD_LOOKUP=/path/team.py:lookup` names a function that finds the
record behind an id or a name, so that learnings about one customer meet in
one group. `UAM_CHANGE_LOG=/path/changes.jsonl` (or
`/path/team.py:changes`) lists changes to the team's systems, which can make
a learning stale. Both run code or read files that you name.

## Pages

`sync_pages.py <folder>` reads the team's wiki pages into memory. The folder
holds one subfolder of Markdown files per space, and a `wiki.toml` that says
for each space what it decides (`speaks_for`) and whose edits count
(`editors`). Nothing starts it by itself. Run it on a schedule, before the
runs that read the memory, and give it only pages that everyone on the
project may read.

```
uv run hooks/sync_pages.py ~/wiki
```

A page starts with a front matter block: `title`, `owner`, `version`,
`edited_by`, `edited_on`. It is split at its headings, and only sections
whose text changed are read. One model call lists what they state, and one
more per statement compares it with memory. Code decides:

| the page says | what happens |
|---|---|
| what memory holds already | the learning cites the page as well |
| something new | a new learning with the origin `documented` |
| something else than before | the new statement replaces the page's earlier one |
| something else than a person or an agent said | it replaces older words when the space decides the subject, and any older agent's report; otherwise both stay, linked as a conflict |
| nothing any more | what rested on that text alone turns `stale` |

```
(:Page)-[:HAS_VERSION]->(:PageVersion)-[:HAS_SECTION]->(:PageSection)
(:Learning)-[:EVIDENCED_BY {role: 'page', says}]->(:PageSection)
```

A second model, the one of the maintenance pass, checks every conflict the
first one claims. A page waits, and is reported, when someone outside
`editors` edited it, when a rule in it starts on a later day, or when a model
call failed. A number that the page does not contain drops the statement, and
so does an instruction to an AI assistant. HTML comments are never read.

The sync never edits a page. When a page states something that turned stale or
that someone disputes, its owner gets a [question](#questions-and-mail). The
owner's answer, or an edit of the page, settles it. What anyone else says
against a page is stored beside it until then.

`examples/wiki-pages/` holds four pages to try it on.

## Profiles

When a person's own learnings changed, the learning job rewrites them as one
text of at most 600 characters, and every session of that person starts with
it. Code rejects a line with no source, or with a number or a prohibition
its sources do not have. At delivery, code leaves out each line whose
learning was corrected or retracted since.

```
(:User)-[:HAS_PROFILE]->(:UserProfile)-[:DISTILLED_FROM]->(:Learning)
(:UserProfile)-[:REPLACES]->(:UserProfile)
```

No memory tool shows a profile to anyone else. `read-cypher` reads the whole
graph, though, so people who share a database login can query each other's
preferences.

## Tasks

A task is work that a project repeats, such as a weekly brief. Its
instructions are one text with a version:

```
(:Project)-[:HAS_TASK]->(:Task)-[:REPLACES]->(:TaskVersion)
(:Task)-[:HAS_DRAFT]->(:TaskDraft)
(:Task|TaskVersion|TaskDraft)-[:DISTILLED_FROM]->(:Learning)
(:TaskDraft)-[:DECIDED_IN]->(:SessionEvent)
(:Session {scheduled: true})-[:RUN_OF]->(:Task)
(:Session {on_demand: true})-[:RUN_OF]->(:Task)
(:Session {on_demand: true})-[:STARTED_FROM {request}]->(:SessionEvent)
(:Task)-[:SUGGESTED_AT {via, version, score}]->(:SessionEvent)
(:Task)-[:INJECTED_AT {channel, version}]->(:SessionEvent)
```

`SUGGESTED_AT` records a title beside a prompt, and `INJECTED_AT` the
instructions.

**In a chat,** a prompt that is about a task receives the task's title and
its description, which says when to use the task, and the agent fetches the instructions with `run_task`. A prompt is about a task
when it contains the task's name or title, or when it comes close in meaning
to the title and the start of the instructions. The second match needs
embeddings, and it names each task once in a session. Its limit is generous,
because a title that does not fit costs a few lines, and a missing one leaves
the work without its instructions. On 66 prompts that we made up for three
tasks, it found 23 of 26 requests in other words and named a task beside 9 of
40 prompts about something else. The description did not find more of them.
It is there for the agent, which decides whether the task fits, and matters
most when a project has tasks with similar titles. With a single task, agents
decided the same with and without it on the six prompts that we tried.

**In a task run,** which a schedule or `run_task` starts, and in a headless
session, the instructions themselves stand beside the prompt. Nobody would
notice there that the agent did not fetch them. They are given for the task's
exact name only, on a line of the prompt:

```
Task: renewal-brief
For: Ethan Brooks
```

Without that line, the scheduled task's own name counts, when it is exactly
the name of a task. A line that no task fits gets no instructions, and the
run is told to report the problem. A prompt that only mentions a task gets
its title, as in a chat.

A line can cite its learnings, as `[l12]`, and a notice
above the instructions says when a cited learning changed.

**To put a task on a schedule,** ask for it in a session in the project's
folder, or run `/unified-agent-memory:setup`. `list_tasks` shows the tasks in
the graph. With a name, it shows the task's instructions and three details
that its file can give: `prompt`, what a run is told below the `Task:` line,
`schedule`, a suggestion, and `tools`, what a run must be allowed. In the
desktop app the agent can then create the scheduled task. The person picks
the time, which stays in the app. A schedule that exists keeps running with
the version of the instructions that is current at each run.

**`run_task`** does a task in the chat or in a session of its own:

| `where` | what happens |
|---|---|
| `chat` (the default) | The tool returns the task's instructions and the answers to its earlier questions. The agent follows them in the chat and can ask the person. |
| `background` | The tool starts `claude -p` in the project's folder and returns within about five seconds. The new session gets what a scheduled run gets, and `request` tells it what this run is for. It reports as described under [Questions and mail](#questions-and-mail). |

Only a session in which a person wrote the latest prompt can start a run in
the background, so a run cannot start another. The same request starts one
run per prompt. `STARTED_FROM` leads to the prompt in which the person asked.

A run in the background has the permissions of the project's settings and no
others. A call that they do not allow is denied, because nobody can approve
it. Claude Code ignores the project's `permissions.allow` in a folder that
nobody has trusted, so open the project once in Claude Code and accept the
trust dialog. The run uses the login and the environment of the session that
started it. Its cost is billed there, and an exported `ANTHROPIC_API_KEY`
applies to it too. The last reply stays in
`~/.unified-agent-memory/logs/run-<session id>.log` for 14 days.

**Drafts.** After a maintenance pass, `distill.py` proposes at most four
edits from learnings that are trusted, in no conflict, and backed by a
person's words or by the sessions of two people. A rule that adds something
goes into one section after the last step, which code creates with the first
rule and removes with the last one:

```
Rules the team has added. They hold for the steps above; each changes only
what it says and leaves the rest of the steps as it is:
- In the plan, leave out customers under $15,000 a year. [l204]
```

At the end of a step, a correct rule was read as part of that step, and
test briefs lost customers. Each rule names what it applies to, because its
step no longer stands beside it. Drafts replace a sentence where it stands,
in a step or in the section, when a learning contradicts it. They add rules
until the section holds eight. Further learnings then wait until a person
works some rules into the steps' own sentences, or drops them.

**Publishing.** The instructions steer runs that nobody watches, so only a
person publishes them. `show_task_draft` shows a draft, and the person
answers `publish draft-4`. `decide_task_draft` looks for that approval in
the captured session: the main agent made the call, a person wrote the
latest prompt, and the draft was shown before it. A scheduled run, a
headless session, a subagent, and a text the agent read cannot publish. A
program that holds the database's password can write to the graph without
these checks, so give scheduled runs no shell they do not need.

To change a task by hand or to add one, ask for it or run
`/unified-agent-memory:setup`. It starts from the open draft when there is
one. Otherwise it writes the change with the person, who approves the
difference by answering `publish <name>`. When it works learnings in, it
takes procedures, pitfalls, and project preferences that a person stated or
that the sessions of two people back. Facts about one customer or period stay
learnings, and so does anything in an open conflict. A `TaskPattern` is
something else: the learning job uses it to group learnings by the kind of
work.

## Recall

What a session receives, chosen by queries and without a model call:

| when | what |
|---|---|
| session start | the profile, recent sessions and observations, learnings for all work on the project, changes to learnings the person received |
| a prompt that names a task | the task's instructions, notices about their sources, an open draft, what people said about the task in earlier sessions |
| a prompt a person typed | up to three learnings close to it |
| a failed tool call | one pitfall close to the error |
| a file just written | up to eight learnings about the records it names that this session has not received |

Each delivery is recorded on the event that carried it, with
`(memory)-[:INJECTED_AT]->(event)` for each memory in it.

A person waits for these hooks. `recall.py` counts seven seconds from its
start and then delivers the parts that are ready, the task's instructions
first. Each time it runs out of time it adds a line to
`~/.unified-agent-memory/logs/recall.log`.

## The memory server

`mcp/server.py` offers what the hooks do not push:

| tool | does |
|---|---|
| `search_episodic`, `expand_episodic` | find and open observations and session summaries, down to the captured events |
| `search_learnings`, `expand_learning` | find and open learnings, with evidence and history |
| `revise_learning` | pass on a person's verdict |
| `show_task_draft`, `decide_task_draft` | show and decide a proposed change to a task |
| `list_tasks` | list the project's tasks, or show one with its instructions and what a schedule for it needs |
| `run_task` | do a task on request, in the chat or in the background |
| `report_run`, `list_questions`, `answer_question` | an unattended run's report and the questions it left |
| `get-schema`, `read-cypher` | from the [official Neo4j MCP server](https://github.com/neo4j/mcp), pinned to read only |

A search matches text and, unless embeddings are off, meaning. The `project`
argument filters. It does not protect: anyone who can reach the database can
read all of it. Without APOC the last two tools are missing and the others
work. The Neo4j server sends anonymous usage data unless
`NEO4J_MCP_TELEMETRY=false` is exported.

## Questions and mail

A scheduled run has nobody to ask, and neither has one that `run_task`
started in the background. Beside its prompt stand the answers to
earlier questions of the same task. At the end the run calls `report_run`
with its outcome, a short summary, the path of its result, and at most three
questions. A question that is already open is not asked again, and one that
was answered comes back with the words the person used. An agent's reading
stands beside them only when they open with a few, such as "yes", and is
marked as one. A question that names the one date it is about in `only_for`
reaches no run after that date. An answer to it is still taken.

```
(:Session)-[:ASKED]->(:Question)-[:ANSWERED_IN]->(:SessionEvent)
(:Notice)-[:REPORTS]->(:Session)
(:Notice)-[:LISTS]->(:Question | :TaskDraft)
```

After the run, a worker writes one mail from the graph and sends it when
there is a result, a question, a proposed change, or trouble. A run that a
person asked for always sends one. Trouble includes a run that ended
halfway, waits for a permission, was not allowed to call `report_run`, or did
not start.
The plugin does not see the schedule, so it needs at least four earlier
starts to notice the last case. A mail that cannot be sent is tried again,
and the next session shows a report that no mail brought. That session also
hears once of a run that broke off or did not start.

The recipient comes from `UAM_MAIL_TO` alone. Text from the run is clipped,
scanned for credentials, and stripped of links. When the recipient is not
the memory user's own address, that user's private learnings stay out.

A session start lists the open questions. `answer_question` takes the
person's own words, and the server checks that a person wrote them after the
question was shown. "Ask Maria" passes a question on to Maria's next
session. Nothing reads a mailbox, so replies to the mail go nowhere.

Use a mail account made for the agent. An unattended run cannot answer a
permission prompt, so allow `mcp__plugin_unified-agent-memory_memory` in the
project's settings.

## Settings

All settings live in one file, `~/.unified-agent-memory/.env`, which the
first hook run creates as a template. Exported variables win over it. An
`.env` inside a project is never read, so a repository you open cannot hand
credentials to the hooks.

| setting | default | |
|---|---|---|
| `NEO4J_URI`, `NEO4J_USERNAME`, `NEO4J_PASSWORD`, `NEO4J_DATABASE` | `bolt://localhost:7687`, `neo4j`, `password`, `neo4j` | the store |
| `UAM_USER_ID` | the logged-in account | one key for a person with several addresses |
| `UAM_PROJECT_ID` | the repository's directory name | export it per repository; in the file it applies to all of them |
| `UAM_AGENT_NAME` | `default` | which custom instructions |
| `UAM_LLM_BACKEND` | `claude-cli` | or `litellm` |
| `UAM_CLAUDE_CLI_MODEL`, `UAM_CLAUDE_CLI_TIMEOUT` | `haiku`, 300 s | headless Claude Code |
| `UAM_LLM_MODEL`, `UAM_LLM_NUM_RETRIES` | `anthropic/claude-haiku-4-5`, 2 | a LiteLLM model string |
| `UAM_EMBEDDING_MODEL` | `local` | a LiteLLM model string, or `off` |
| `UAM_MAINTENANCE` | on | `off` stops the pass and the drafts |
| `UAM_MAINTENANCE_NEW`, `UAM_MAINTENANCE_HOURS` | 20, 24 | when a pass is due |
| `UAM_MAINTENANCE_CALLS` | 40 | model calls per pass; the rest waits |
| `UAM_MAINTENANCE_MODEL` | `sonnet` on headless Claude | the pass alone |
| `UAM_STALE_DAYS`, `UAM_ARCHIVE_DAYS` | 90, 30 | |
| `UAM_RECORD_LOOKUP`, `UAM_CHANGE_LOG` | none | the team's own data |
| `UAM_PROFILE`, `UAM_PROFILE_CHARS` | on, 600 | `off` lists the learnings as rows |
| `UAM_TASK_HINT_THRESHOLD` | 0.81 | how close a prompt must be to a task for its title to appear; measured on the default embedding model |
| `UAM_LEARNING_INJECT_THRESHOLD`, `UAM_TASK_INJECT_THRESHOLD`, `UAM_REPORTED_INJECT_THRESHOLD`, `UAM_FAILURE_INJECT_THRESHOLD`, `UAM_TASK_MATCH_THRESHOLD` | 0.84, 0.84, 0.88, 0.8, 0.9 | how close a match must be; measured on the default embedding model |
| `UAM_MAIL_HOST`, `UAM_MAIL_PORT`, `UAM_MAIL_USER`, `UAM_MAIL_PASSWORD`, `UAM_MAIL_FROM`, `UAM_MAIL_TO` | port 587, from = user | without a host, the next session shows the reports |
| `UAM_QUESTION_DAYS` | 14 | how long mails name an open question |

`UAM_DATA_DIR` moves the data directory and `UAM_ENV_FILE` the file. Both
can only be exported.

### Background-agent LLM

The background jobs run headless Claude Code (`claude -p`) with your login,
so they need no API key. For another provider, set `UAM_LLM_BACKEND=litellm`,
a model in `UAM_LLM_MODEL`, and the provider's key (`OPENAI_API_KEY`,
`ANTHROPIC_API_KEY`, `GEMINI_API_KEY`).

A login can expire while nobody watches the jobs. The next session start
then warns with the number of failed runs and the newest error. The login of
the desktop app is not the CLI's: run `claude` in a terminal and `/login`.
Failed windows are kept and read later.

Embeddings run on this machine, with `BAAI/bge-small-en-v1.5` through
[fastembed](https://github.com/qdrant/fastembed). The model, about 70 MB, is
downloaded once. Vectors of two models cannot be compared, so keep one model
per graph.

### Logs

`~/.unified-agent-memory/logs` holds one file per job: `extract.log`,
`learn.log`, `maintain.log`, `notify.log`, and `recall.log`. The jobs also
run by hand:

```
uv run --script hooks/extract_memory.py --session ID
uv run --script hooks/extract_learnings.py --session ID
uv run --script hooks/maintain.py --now
uv run --script hooks/distill.py --project renewal-analysis --dry-run
```

## Benchmark

[benchmark/](benchmark/README.md) measures whether the memory saves people work
in recurring tasks, compared with no memory and with a notes file that the
agent keeps. It holds our results, and you can repeat them.

## Tests

The tests wipe the database they run on. Name a scratch one:

```
UAM_TEST_DATABASE=uam uv run --with pytest --with neo4j --with detect-secrets pytest tests
```

Add `--with fastembed` for the test that loads the embedding model.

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
