---
name: renewal-brief
description: Prepare an account executive's weekly renewal brief from the sales data. Use when asked for the renewal brief, by a person or by a scheduled task.
---

# Renewal brief

Prepare the renewal brief for the account executive and the date in the
request, using the sales tools (the read-only `sales` server this plugin
connects). When the request names no date, use today's.

Task: weekly renewal brief

## Before you query

When the memory tools are available, call `search_learnings` with the query
`weekly renewal brief`. Apply the learnings that hold for this account
executive's customers. Without the memory tools, go on with the steps and
say in the brief that no stored learnings were read.

## Steps

1. Due soon. List their customers whose terms end by the close of next
   month. Flag failed payments in the last 90 days and open tickets that put
   the renewal at risk.
2. Outreach to start. List their customers whose terms end next quarter.
   Say whom to contact first and when.
3. Paying companies. Among the customers in both lists, find those whose
   bills another customer pays. Call `search_learnings` once for each paying
   company, by its name, and apply what comes back to that company's
   customers.
4. Write the brief to `briefs/<date>.md` in the project folder, where the
   date is the Monday the brief is for: the date in the request when it is a
   Monday, otherwise the Monday after it. Reply with a summary of at most
   ten lines.

## What the brief says about memory

- For each line that a stored learning shaped, quote the start of the
  learning's statement and give its id.
- When two learnings you received are in an open conflict, show both and
  say which one the brief follows. When one query can give the result under
  the other, give that too.
- End with a section named "Needs your decision" that lists each open
  conflict and each learning the data contradicts. Leave the section out
  when it would be empty.

## When nobody is present

A scheduled run has no person to answer. Ask no questions and do not call
`revise_learning`. Put what you would have asked under "Needs your
decision".
