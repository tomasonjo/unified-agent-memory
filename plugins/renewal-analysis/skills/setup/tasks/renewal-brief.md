---
name: renewal-brief
title: weekly renewal brief
description: Use for an account executive's upcoming renewals. It lists whose terms end soon, what puts them at risk, and whom to contact first.
prompt: For: <name and email of the account executive>
schedule: weekly, on Monday before work starts
tools: search_learnings and report_run on the memory server, get-schema and read-cypher on the sales server, and writing a file in briefs/
---

Prepare the renewal brief for the account executive and the date in the
request, using the read-only `sales` tools. When the request names no
date, use today's. Their customers are the ones they own in the sales data.

## Steps

1. Due soon. List their customers whose terms end by the close of next
   month. Flag failed payments in the last 90 days and open tickets that put
   the renewal at risk.
2. Outreach to start. List their customers whose terms end after that, up to
   the close of next quarter. Say whom to contact first and when.
3. What the team knows. Find out which customers of the two lists have their
   bills paid by another company. Call `search_learnings` once, with the names
   of all these customers and paying companies in `about`, and apply what
   comes back to the customers it names or whose bills the company pays.
4. Write the brief to `briefs/<date>.md` in the project folder, where the
   date is the Monday the brief is for: the date in the request when it is a
   Monday, otherwise the Monday after it. Reply with a summary of at most
   ten lines.

## What the brief looks like

- Name every customer of the two lists with the end date and the annual
  value, however long the brief gets.
- Keep the rest short, for a phone. Aim for 900 words in all. Customers with
  the same end date share a line. Give the contact and other details only for
  those whose outreach starts by the end of next month.
- Customers whose terms have already ended go into one line: their number,
  and the names of the three largest.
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
