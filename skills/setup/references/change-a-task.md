# Change or add a task

The memory graph holds the current instructions of each task, and every
later run follows them. So a person approves each change in their own
message, and the script or the tool checks the captured session for it. A
bare "yes" is refused. Never say that something was published before the
script or the tool says so.

`SEED` is the command that the setup skill names. Run it in the project
folder, because a task belongs to the project of that folder.

## An open draft

The maintenance pass drafts a change once learnings about a task have
settled. Look for one before you write a change yourself.

1. Call `show_task_draft` with the task's exact name. When there is no open
   draft, go to the next section.
2. Show the person the changes as the tool returns them, with the learnings
   behind each, and the ones left out. "The team's rules" are the section
   after the last step. Then wait. One decision covers the whole draft.
3. Carry out what they say:
   - They answer `publish draft-N`: call `decide_task_draft` with
     `publish`, and repeat the changed lines it returns.
   - They want a change worded otherwise or dropped: call it with `change`,
     the number of the change as `item`, and their words as `text`, or no
     text to drop it. It returns a new draft with a new id. Show that one
     and wait again.
   - They turn all of it down: call it with `reject` and their reason as
     `note`. The next draft is written with that reason in view.

## A change the person wants now

1. Write the current text to a working file. Run `SEED <name> --show` and
   save what it prints as `tasks/<name>.md` in the project folder. When the
   person has a file of their own, use that.
2. Make the change they ask for. When they want what the team has learned
   worked in, follow "From learnings" below. Keep every other line.
3. Run `SEED tasks/<name>.md --diff` and show them the difference. Its last
   line names the version the graph holds. Ask them to answer
   `publish <name>`, and wait.
4. Run `SEED tasks/<name>.md --publish --over N`, where N is that version,
   and repeat the line it prints. When the script says that another version
   is current, show the difference again.

Do not edit a plugin's bundled file, and do not commit the working file
unless the person asks. The graph keeps the replaced text as an earlier
version.

## A new task

Write `tasks/<name>.md` with the person, then follow steps 3 and 4 above.
The version is 0. The body is the instructions. The front matter has
`name` and `title`, and each of these on one line when it applies:

- `description`: when to use the task, in a sentence or two. A chat shows
  it to the agent beside the title.
- `prompt`: what a scheduled run has to be told besides the task's name,
  with the parts that a person fills in as `<...>`.
- `schedule`: how often the task makes sense. People pick their own times.
- `tools`: what a run must be allowed to use without asking.

## From learnings

Call `search_learnings` with the task's title as the query and a limit of
20. Call `expand_learning` for a row whose statement leaves you unsure what
it rests on. Keep a learning only when all of these hold:

- It says how the task is done for any customer and in any week. A fact
  about one customer or one period stays a learning, which the steps look up
  when they run.
- Its scope is the project. A person's own preference stays with them.
- A person stated or confirmed it, or the sessions of two people back it.
- It is not in an open conflict.

Add or reword at most four lines, and end each with the ids of the learnings
behind it, in square brackets.

- Reword a sentence where it stands when a learning contradicts it.
- Put a rule that a learning adds into the team's rules, not into a step.
  They are one section after the last step, with a blank line before and
  after it. Start the section with this line, word for word, or add to it
  when the text has it already:

     ```
     Rules the team has added. They hold for the steps above; each changes only what it says and leaves the rest of the steps as it is:
     - In the plan, ... [l12]
     ```

  Begin each rule with what it applies to, in the words of the steps. Then
  keep the learning's own words. Add no "each", "every", or "all" that it
  lacks, because another learning may hold an exception.
- Add a step only for work that no step covers.

Remove or weaken a step only when the person asks for that. Keep the
instructions at ten steps or fewer. At eight rules drafts add no more, so
offer to work some of them into the steps' own sentences, or to drop them.
Beside the difference, show the learnings you left out with the reason for
each.
