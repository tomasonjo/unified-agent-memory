# The monthly renewal-risk review

A LangGraph workflow over the sales data of [examples/sales-data](../sales-data/README.md), with the memory graph of
this plugin on both sides of it. Every month it looks at the customers whose terms end by the close of the next month,
reads the tickets of those that need reading, and asks each account executive about the renewals at risk.

| Step | What it does | Calls a model |
| --- | --- | --- |
| `select_due`, `flag_payments`, `flag_tickets`, `check_quotes`, `finance_rate` | apply settled rules with queries | no |
| `read_memory` | searches the learnings, and the owners' earlier answers | no |
| `draft_note` | one copy for each customer with tickets | yes, without tools |
| `collect`, `check_offers`, `write_report` | put the results together | no |
| `review` | one copy for each account executive with something to decide; it waits | no |

## What you need

- Neo4j with the sales data in a database named `sales`
- Claude Code with this plugin, and [uv](https://docs.astral.sh/uv/)
- an **empty** database for the memory graph, so the trial stays apart from your own memory:

```bash
export NEO4J_DATABASE=reviewtest        # create it first: CREATE DATABASE reviewtest
export UAM_PROJECT_ID=renewal-analysis
export UAM_USER_ID=hannah@company.com   # who the run belongs to
```

The connection comes from `~/.unified-agent-memory/.env`, as for the plugin's hooks. If the sales data is on another
server, set `SALES_URI`, `SALES_USERNAME`, `SALES_PASSWORD`, and `SALES_DATABASE`.

## Run it

```bash
cd examples/renewal-risk-review
uv run sample_memory.py                      # five messages of the team, and what the learning job makes of them
uv run review.py deploy                      # links the rule steps to their learnings
uv run review.py run --as-of 2026-08-21      # about 92 short model calls, then it waits for answers
```

`deploy` prints which step rests on which learning. Compare it with what `sample_memory.py` printed. The learning job
words the learnings itself, so the numbers can come out in another order, and then `COMPILED_FROM` in `steps.py` needs
yours.

Stop the run in the middle with Ctrl+C or `kill -9`, and start the same command again. It goes on with the customers
that have no note yet.

To answer as an account executive, start Claude Code in a folder of your choice with the same three variables, but with
their address in `UAM_USER_ID`. The session lists the questions. Say what you decide, with the question's number:

> q1: they signed, so I renew them on the open quote.

Then call `review.py resume`. It goes on with every review that has not ended and starts none, so a daily job can call it
while a monthly job calls `review.py run`. `review.py resume --deadline` finishes without the answers that are missing.
The report and the saved state are in `reviews/`.

## Mail

With a mail account in the plugin's settings (`UAM_MAIL_HOST` and so on), the review sends one mail for each account
executive with their questions, and the finished report for Hannah. All of it goes to your own `UAM_MAIL_TO`, with the
person's address in the subject, because the addresses in the sample data are invented. With your own data, set
`REVIEW_MAIL_OWNERS=1` to send each mail to the account executive. The mail takes no answers.

## Tests

```bash
uv run --script tests/run.py                                       # what needs a database is skipped without it
REVIEW_TEST_DATABASE=reviewtest2 uv run --script tests/run.py      # with an empty memory database
```

`test_sales_data.py` replays the numbers behind each rule on the sales data. `test_review.py` runs the whole workflow
with a scripted model. `test_memory_graph.py` checks the questions and the record of a run.
