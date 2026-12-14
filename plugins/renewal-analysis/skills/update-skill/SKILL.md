---
name: update-skill
description: Revise one of this plugin's skills from the learnings stored for its task. Use when the person who maintains the plugin asks to update a skill from memory or from the graph.
disable-model-invocation: true
argument-hint: "[skill-name]"
---

# Update a skill from stored learnings

The skills in this plugin describe the work expected on the project. What
the team finds out while doing that work is stored as learnings in the
memory graph, and each skill reads them when it runs. This skill moves the
learnings that have settled into a skill's own text, with the id of each
learning beside the line it shaped.

It needs the memory tools of the unified-agent-memory plugin and a person
to approve the change. Stop and say so when either is missing.

1. Pick the skill. Use the name in `$ARGUMENTS`, or `renewal-brief` when
   none is given. Read `${CLAUDE_PLUGIN_ROOT}/skills/<name>/SKILL.md` and
   note its `Task:` line.
2. Read the learnings. Call `search_learnings` with the task as the query
   and a limit of 20. Call `expand_learning` for a row whose statement
   leaves you unsure what it rests on.
3. Choose what belongs in the skill. Keep a learning only when all of these
   hold:
   - It is a procedure, a pitfall, or a project preference about how this
     task is done. A fact about one customer or one period stays in memory,
     where the skill finds it when it runs.
   - Its scope is the project. A person's own preference stays with that
     person.
   - A person stated or confirmed it, or more than one session backs it.
   - It is not in an open conflict.
4. Draft the change. Add or reword steps, and end each changed line with
   the ids of the learnings behind it, in square brackets. Keep the `Task:`
   line, the sections about memory, and every existing step. A step that
   ships with the plugin is expected work, so remove or weaken one only
   when the person asks for that. Keep the skill at ten steps or fewer.
5. Show the person the diff, then the learnings you left out with the
   reason for each. Wait for them to agree.
6. Write the file where the change will last. Run
   `git -C "${CLAUDE_PLUGIN_ROOT}" rev-parse --show-toplevel`. When it
   prints a folder, the plugin is loaded from a checkout of its repository,
   so edit the skill there. When it fails, the plugin is an installed copy
   that the next update replaces. Say so, ask for the path of a checkout,
   and write there.
7. Raise the patch number of `version` in the plugin's
   `.claude-plugin/plugin.json` and in its entry in the marketplace file.
   Installed copies pick up a change only when the version changes. Do not
   commit unless the person asks.

The learnings stay in memory after the update. From then on the skill
states what they say, and their ids in the text lead back to the evidence.
