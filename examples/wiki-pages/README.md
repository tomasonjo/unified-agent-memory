# Four wiki pages, and one edit

The pages of an invented company: how finance calculates the renewal rate, its
discount policy, a runbook of data engineering, and a reporting guideline.
`october/` holds a later version of the first one.

You need an empty Neo4j database and Claude Code signed in (or `UAM_LLM_MODEL`
set to a model that LiteLLM knows).

```
export NEO4J_DATABASE=wikidemo UAM_PROJECT_ID=renewal-analysis
uv run sample_memory.py                                      # what sessions had taught
cp -R wiki /tmp/wiki
uv run ../../hooks/sync_pages.py /tmp/wiki --today 2026-09-08
cp -R october/. /tmp/wiki/
uv run ../../hooks/sync_pages.py /tmp/wiki --today 2026-10-07
uv run ../../hooks/maintain.py --now                         # compares, and drafts the task's instructions
```

The first sync adds the pages' rules and cites the pages on three learnings
that sessions had found. It asks Lena about the runbook, because memory knows
of a change that is newer than the page. The second one replaces finance's
rule for customers that another customer bought. The renewal report's
instructions cite the old rule, so the last command drafts a new version for a
person to approve.

A model reads the pages, so the wording and the ids of the learnings differ
from run to run.
