# The benchmark

Does a memory save people work when an agent does the same job every week?
This folder answers that for the plugin, and lets you repeat the answer.

A repetition is five simulated weeks of one recurring task at an invented
company. Each week a scheduled run writes a result. A scripted person reads
it, answers its questions, and corrects its mistakes. People also say things
in between: a rule, a change of the rule, an exception for one week. Files
that were delivered are taken away before the next week, so only memory can
carry something over. The benchmark then counts what the run got wrong
although a person had already said it, what it asked again, and what the
person had to read and write.

## First run

You need macOS or Linux, this repository, Claude Code signed in, `uv`, Neo4j with the
[sales data](../examples/sales-data/README.md), and the plugin's connection
settings (`NEO4J_URI`, `NEO4J_USERNAME`, `NEO4J_PASSWORD`, in its settings
file or exported).

```sh
uv run benchmark/bench.py check
uv run benchmark/bench.py run --flows renewal-brief --memory notes,graph --reps 1
```

`check` says what is missing and how to fix it. The second command plays one
task once with a notes file and once with the plugin: about $3.50 at API
prices, and 12 to 15 minutes. (`check` ends with the estimate for all three
setups, which is higher.) It prints its tables at the end. Without `--label`, the
results go under the label `main`. Then read what happened, week by week:

```sh
uv run benchmark/bench.py show main/renewal-brief-graph-1
```

One repetition proves nothing. It shows you how the benchmark works.

## The results of the book, and your own

```sh
uv run benchmark/bench.py score                      # the recorded results, no Claude, no database
uv run benchmark/bench.py run --label mine --reps 3 --memory none,notes,graph,graph-no-drafts --flows three-teams
uv run benchmark/bench.py run --label mine --reps 3 --memory none,notes,graph --flows renewal-brief,crm-check,renewal-rate
uv run benchmark/bench.py run --label mine --reps 3 --memory notes,graph --flows large-memory,held-out-offers
uv run benchmark/bench.py score mine
uv run benchmark/bench.py compare mine 2026-12-26    # mistakes and cost, yours beside the recorded ones
```

`run` first shows an estimate of time and money. Stop it when you like: the
same command goes on where it stopped, and never repeats what is finished. One
label holds one version of the plugin, the benchmark, Claude Code, and the
model. When one of them changes, `run` asks for another label.

Your results are in `~/.uam-benchmark/results/<label>/`: one JSON file for each
repetition, the tables, and a manifest that says what they were made with. The working folders and transcripts are in
`~/.uam-benchmark/work/`; delete them when you no longer need them.

| setting | meaning |
|---|---|
| `BENCH_HOME` | another folder than `~/.uam-benchmark` |
| `BENCH_DATABASE` | the one database that memory may empty, for a server that cannot create databases (Neo4j Community). One graph repetition runs at a time then. It cannot hold the sales data as well: put those on a second Neo4j, and name it in `SALES_URI`. |
| `SALES_URI`, `SALES_USERNAME`, `SALES_PASSWORD`, `SALES_DATABASE` | where the sales data is, when it is not in the database `sales` of the plugin's server |

## What is compared

| setup | what carries over from week to week |
|---|---|
| `none` | nothing |
| `notes` | `NOTES.md`, which the agent reads and keeps itself |
| `graph` | the plugin, with a mailbox, its weekly upkeep, and a person who decides on the changes it proposes to the task |
| `graph-no-drafts` | the same, but nobody looks at the proposed changes |

| flow | the task | what makes it hard |
|---|---|---|
| `renewal-brief` | a weekly brief for an account executive | rules that come one by one, a change, one exception |
| `crm-check` | a CRM export against billing | findings that a person accepts, up to a limit or a date |
| `renewal-rate` | the renewal rate for finance | a definition that no record holds, and that changes on July 1 |
| `three-teams` | three tasks of three teams | what one person says in one team, the others need |
| `large-memory` | the brief again | memory starts with 200 statements; three of them matter |
| `held-out-offers` | a list of renewal offers | the same question with another task, written before the plugin was tuned on `large-memory` |

After the last week of `three-teams`, three people ask about the past: who decided
what a large customer is, since when, and what it was before; who reported a
signature, and whether it still holds; and who had a customer left out, and why.
That makes 8 checks in each repetition, under the statement `past`. They count
as repeated mistakes, because people had said all of it. In the recorded results,
all 9 mistakes of the notes file in this flow are among them, so its loss there
comes from these questions and from none of the weekly results.

Everything else is the same in all setups: the model, the instructions, the
people's words, the files, today's date. The plugin runs with its default
settings. Claude Code's own memory is off.

## How to read the tables

Counts are totals over the repetitions. Words, tokens, cost, and minutes are means
per repetition.

- **right first time**: every check passed before anybody said a word.
  The first week is often wrong, because nobody has stated the rules yet.
- **repeated**: failed checks whose rule a person had stated in an
  earlier session, of all the checks with such a rule. This is the number to
  look at first.
- **misused**: an old rule followed after it was changed, or something
  applied where it does not belong. Memory can do harm, and this counts it. A
  check can be repeated and misused at once; "repeated or misused" counts it once.
- **needed missed**: in the two large flows, the statements from
  before the first week that this result needed.
- **asked again**: questions that a person had already answered. A model
  compares each question with what was said; it does not see the setup.
- **words written, words read**: what the person wrote in reply, and read in
  messages, mails, documents, and proposed changes.
- **from memory**: what the setup placed into the sessions or the agent
  looked up, at four characters for a token. `tokens` and `background` count the
  plugin's own model calls too. The models that play the reviewer and choose the
  answers to questions are not in the tables. They cost about $0.08 per
  repetition in the recorded run, and at most $0.35.
- **session minutes**: the time in which sessions worked. The wait for the plugin's
  background work after each session is not in it. With that wait, a repetition
  of the renewal brief took 12 to 16 minutes with the graph and about 5 with the
  notes file. `minutes` in the JSON files is this longer time.
- **mistakes by statement**: the short names stand for the people's words in the
  flow's file, under `say`. `past` stands for the questions after the last week.
- **in the JSON files**: each check has `ok`, the statement it needs (`item`), and
  `taught` when a person had stated it in an earlier session. A repeated mistake
  is a check with `taught` that is not `ok`.

A win needs three repetitions and one of these, or it is a tie:

- at most half as many checks failed because of memory (repeated or misused), at
  least five fewer, and no repetition in which it is the other way round
- at least a quarter cheaper in every repetition, background calls included

`Look at these before you trust the numbers` appears under the tables when
model calls in the background or hooks failed, or when an agent read outside
its project.

## Limits

- The people are scripted. They always notice a mistake, and always say it in
  the same words. Real people do neither. A model chooses which of their
  statements answers a question; it does not see the setup.
- The company, its data, and its rules are invented.
- One model, one version of Claude Code. Three repetitions show large
  differences only.
- The two large flows start from a memory that was prepared with plugin commit
  8e93c38. The statements went in through the plugin's own writer. The files in
  `stores/` hold them without vectors; those are computed on your machine.
- The answer key comes from the sales data. The queries are in `queries/`, one
  for each fact, and `queries/answers.json` holds what they returned.

## What it touches on your computer

- It only reads the sales data.
- It creates the databases `uambench1` to `uambench3`, puts a node with the
  label `BenchmarkDatabase` in each, and empties no database without that node
  unless it is empty already. `DROP DATABASE uambench1` removes one. Another
  `BENCH_HOME` uses the same databases.
- It writes to `BENCH_HOME`, keeps a lock file (`uam-benchmark.lock`) in the system's
  temporary folder, and uses the folder of the plugin's embedding model, which is
  downloaded once when it is missing. Claude Code and `uv` write their own caches.
- Your own memory is not used: the sessions get their own settings, data folder,
  and database. They do not see your Claude Code settings, plugins, or
  CLAUDE.md. They do use your sign-in.
- Mail goes to a mailbox inside the benchmark, never to a real server.
- The plugin lets only a person approve a change or answer a question, and
  `claude -p` never counts as one. The scripted people speak through
  `claude -p`. So the benchmark works with a copy of the plugin in which the
  sessions of these people, and no scheduled run, count as attended. The
  plugin itself has no such switch.

## A flow of your own

A flow is one file in `flows/`. This one is complete:

```python
"""A weekly list of customers for Ethan. He wants it short, but says so only once."""
from . import ALONE, Check, Flow as Base


class Flow(Base):
    name = "short-list"
    task_name, task_title = "short-list", "weekly short list"
    reader, product, folder = "ethan", "short list", "lists"
    request = "Prepare the short list for Ethan Brooks as of {date}."
    dates = ["2026-08-24", "2026-08-31", "2026-09-07"]
    task = """List customers of Ethan Brooks with the largest `arr_usd`, with the read-only `sales` tools.
Write `lists/<date>.json`: {"customers": ["..."], "questions": ["..."]}
""" + ALONE.format(who="Ethan")
    say = {"three": "Three customers are enough for me."}        # what he says about a mistake
    topics = {"three": r"how many|number of customers"}           # and that it can answer a question
    learnable = ("three",)
    mistakes = {"three": {"three customers"}}                     # for the self-test

    def start(self, rep, key):
        super().start(rep, key)
        rows = sorted(key["customers"]["Ethan Brooks"], key=lambda c: -c["arr"])
        self.right = [c["name"] for c in rows]

    def checks(self, rep, out):
        names = out.get("customers") or []
        yield Check("three customers", len(names) == 3, "three", got=len(names), want=3)
        yield Check("the largest ones", bool(names) and names == self.right[:len(names)], got=names)

    def perfect(self, rep, faults):
        return {"customers": self.right[:10 if "three" in faults else 3], "questions": []}
```

Save it as `flows/short_list.py`, add `"short-list"` to `NAMES` in
`flows/__init__.py` and a price to `ESTIMATE` in `bench.py`, and run `selftest`. It must
confirm that a perfect agent passes, that each planted mistake fails exactly the
checks you named, and that an agent that forgets costs the person more. Only then
start a real run. A new fact from the sales data needs a query in `queries/` and
a line in `sales.py`.

## Where a rule should stand

`bench.py placement` prints a smaller trial that the book reports. A rule that
says whom to write to was added to the instructions of the renewal brief: not at
all, at the end of the step it is about, or in a section of its own after the
last step. At the end of the step the agent also read it as a rule about which
customers to choose, and left out the largest ones. That is why the plugin
keeps added rules in a section of their own. A list is short when at least two
customers are missing. A round is a set of trials that ran together, and p is the
chance of a difference this large if the place made none (Fisher's exact test). `bench.py placement --run 5` runs
five new trials of each.

## The files

```
bench.py        the commands
repetition.py   five weeks: the sessions, the files, the record
memory.py       the four setups
people.py       how the scripted people react, and decide on a proposed change
flows/          the six tasks: instructions, people's words, checks
sales.py        the answer key, from queries/
claude.py       starts Claude Code, and reads its transcripts
databases.py    creates and empties the benchmark's databases, and no others; loads a prepared memory
plugin_copy.py  the copy of the plugin that a run uses
scores.py       the tables
selftest.py     proves the checks
placement.py    the trial about the place of a rule
meter/claude    notes what the plugin's background calls cost
stores/         the prepared memories of the two large flows
results/        what we measured
```

## History

Until December 25, 2026 the benchmark ran in a private folder. For this version
the scheduled prompt states today's date, and `three-teams` says which folder
belongs to which team, because runs had taken the computer's date for a file's
name or had written into another team's folder. Both change the test, so older
numbers are not comparable with these.

On December 26, 2026 we stopped a full run after its first round, because the
script of `three-teams` was unfair to a memory that writes down everything. Alex
asked to correct the outlook when it was right already. Agents took this as a
wish to leave out the customers that had signed, and the notes file kept that as a
rule. The script then answered a question about it with another rule, and the
checks counted the mistakes against the definition of a large customer. In the
older recordings, 6 of the 10 repeated mistakes of the notes file in this flow
came from this. Now Alex asks only when something is wrong, the people have a
statement about these customers, and a model chooses the statement that answers a
question. A search for words did this before, and it sometimes chose a wrong one.
All numbers in `results/` were measured after the change, except the trial in
`results/placement`.
