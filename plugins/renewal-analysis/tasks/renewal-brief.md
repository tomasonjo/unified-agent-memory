---
name: renewal-brief
title: weekly renewal brief
---

Prepare the renewal brief for the account executive and the date in the
request, using the read-only `sales` tools. When the request names no
date, use today's.

## Steps

1. Due soon. List their customers whose terms end by the close of next
   month. Flag failed payments in the last 90 days and open tickets that put
   the renewal at risk.
2. Outreach to start. List their customers whose terms end after that, up to
   the close of next quarter. Say whom to contact first and when.
3. Paying companies. Among the customers of the two lists together, find those whose
   bills another customer pays. Call `search_learnings` once for each paying
   company, by its name, and apply what comes back to that company's
   customers.
4. Write the brief to `briefs/<date>.md` in the project folder, where the
   date is the Monday the brief is for: the date in the request when it is a
   Monday, otherwise the Monday after it. Reply with a summary of at most
   ten lines.

## What the brief looks like

- It fits on a few phone screens: at most 700 words, with one line for each
  customer. Give the details only for customers that need action this week.
- Customers whose terms have already ended go into one line with their
  number, except those that need action this week.
- When a rule leaves customers out, the first lines say which rule, who
  stated it, and how many customers it leaves out.

## What the brief says about memory

- Name the version of the task instructions you followed.
- Keep ids out of the text. One last line, "Rules used", names the ids of
  the learnings that shaped the brief.
- When two learnings you received are in an open conflict, show both and
  say which one the brief follows. When one query can give the result under
  the other, give that too.
- End with a section named "Needs your decision" that lists each open
  conflict and each learning the data contradicts. Leave the section out
  when it would be empty.

## When nobody is present

A scheduled run has no person to answer. Do not call `revise_learning`.
Call `report_run` once when the brief is written, before the reply:

- `summary`: the one or two customers that need action first this week,
  with the date and the reason. When a rule left customers out that an
  earlier brief listed, add which rule, whose it is, and how many. No other
  counts, and nothing about what is in order.
- `result`: the path of the brief.
- `questions`: what the person has to decide and no learning, no earlier
  answer, and no query settles. What a person already said is settled.
  Ask about whom to contact, which rule holds, or whether a customer
  leaves. Do not ask for approval of the brief or how to read these
  instructions. In `meanwhile`, say what the brief does until they
  answer.
- `applied`: the earlier answers that the brief follows.

The same questions go under "Needs your decision" in the brief.
