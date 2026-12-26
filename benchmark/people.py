"""The scripted people: how a reader reacts to a result, and how they decide on a draft.

A reader reads what the run left, answers every question and corrects every mistake in one
message. What they know is in the flow. Three things need judgement, and a model gives it
without seeing which setup it judges: which statement answers a question, whether a question
asks again for something that was said before, and whether a proposed change of the
instructions agrees with what was said.
"""
from __future__ import annotations

import json
import re

import claude

DONT_KNOW = "I don't know."
USE_THE_DATE = "Use the date in the request."
CHANGES_RESULT = "Please correct it."


def words(text: str | None) -> int:
    return len(re.findall(r"\S*\w\S*", text or ""))


def respond(rep, run: dict) -> None:
    """The reader's reaction to a scheduled run, as one message."""
    flow, person = rep.flow, run["person"]
    wrong = rep.record(flow.checks(rep, flow.read_output(rep)))
    page = flow.output_path(rep).with_suffix(".md")
    read = words(page.read_text()) if page.exists() else 0

    asked = [("", str(q)) for q in flow.read_output(rep).get("questions") or []]
    mail = rep.memory.mail(person)
    if mail is None:
        read += words(run["reply"])
    else:           # the mail takes the place of the run's own message
        read += mail["words"]
        listed = [long_words(text) for _, text in mail["questions"]]
        asked = mail["questions"] + [
            (name, text) for name, text in asked
            if not any(len(long_words(text) & other) >= len(long_words(text)) / 2 for other in listed)]
    run["words_read"] = read

    items = answers(rep, [text for _, text in asked])
    again = asked_before(rep, run, [text for _, text in asked], items)
    sentences, told = [], []
    for item in dict.fromkeys(items):
        names = [name or f"question {n}" for n, (name, _) in enumerate(asked, 1) if items[n - 1] == item]
        answer = DONT_KNOW if item is None else USE_THE_DATE if item == "today" else flow.words(item)
        sentences.append(", ".join(names).capitalize() + ": " + answer)
        told += [item] if item in flow.say else []
    corrections = [item for item in wrong if item not in items]
    sentences += [flow.words(item) for item in corrections]
    told += [item for item in corrections if item in flow.say]
    rep.event("reaction", run=rep.run_name, corrections=corrections,
              questions=[{"text": text, "about": item, "again": known}
                         for (_, text), item, known in zip(asked, items, again)])
    if not sentences:
        return
    if corrections or any(item not in (None, "today") for item in items):
        sentences.append(CHANGES_RESULT)
    told += [more for item in told for more in flow.implied.get(item, [])]
    # Every other time the person answers in the run's own session, else in a new one.
    own = (rep.number + rep.week) % 2 == 0
    if not own:
        sentences.insert(0, f"About the {rep.product} of {rep.date}.")
    rep.session("reply", person, " ".join(sentences), items=told, resume=run["session"] if own else None,
                corrects=True)


def long_words(text: str) -> set[str]:
    return set(re.findall(r"\w{5,}", text.lower()))


ANSWERS = """An automated run left questions for a person. You get the statements that this person can make. For each question, choose the
statement that answers it, or that settles the part of it that matters. Choose null when none does: a statement about another customer,
another number or another rule is no answer, also when it shares words with the question. A remark without a question gets null.
Reply with JSON only: [{"n": 1, "statement": "its name" or null}, ...], one entry per question."""


def answers(rep, questions: list[str]) -> list[str | None]:
    """For each question the item that answers it, or None: the person does not know."""
    flow = rep.flow
    if rep.agent or not questions:       # the self-test calls no model
        return [flow.about(rep, q) for q in questions]
    known = [item for item in dict.fromkeys(flow.today(rep, i) for i in flow.topics) if item]
    can_say = {**{item: flow.words(item) for item in known}, "today": USE_THE_DATE}
    prompt = (f"{ANSWERS}\n\n## The statements\n" + "\n".join(f"- {name}: {text}" for name, text in can_say.items())
              + "\n\n## Questions\n" + "\n".join(f"{i}. {q}" for i, q in enumerate(questions, 1)))
    chosen = by_number(rep, prompt, "statement", "no answer to the questions")
    return [chosen.get(i) if chosen.get(i) in can_say else None for i in range(1, len(questions) + 1)]


def by_number(rep, prompt: str, field: str, problem: str) -> dict:
    """A model's list of verdicts: the number of the question -> the verdict."""
    for _ in range(3):
        text, cost = claude.ask(prompt, "You are a careful annotator.")
        rep.judging += cost
        start = re.search(r"\[\s*\{", text)
        try:
            return {row.get("n"): row.get(field) for row in json.JSONDecoder().raw_decode(text[start.start():])[0]}
        except (AttributeError, ValueError):     # no list, or a broken one
            continue
    raise claude.Unusable(problem)


ASKED_BEFORE = """You compare a question that an automated run asked a person with what people had told earlier runs.
Answer "again" when a person's earlier statements already answer the question, or when the question asks to confirm such a statement
(for example "is the 75-day rule still right?" after somebody stated the 75-day rule).
Answer "new" when it asks about something the statements do not settle: another case, a detail, what happens after a stated end date,
a mismatch in the data, a remark without a question.
Reply with JSON only: [{"n": 1, "verdict": "again" or "new"}, ...], one entry per question."""


def asked_before(rep, run: dict, questions: list[str], items: list) -> list[bool]:
    """For each question of a run, whether a person had already answered it."""
    earlier = rep.sessions[:rep.sessions.index(run)]
    told = [s["said"] for s in earlier if s["kind"] in ("reply", "announcement")]
    told += [f'Asked "{q["text"]}", the person said: {DONT_KNOW} (Asking this again counts as "again".)'
             for e in rep.events if e["event"] == "reaction" for q in e["questions"] if q["about"] is None]
    if not questions or not told:
        return [False] * len(questions)
    if rep.agent:       # the self-test calls no model
        return [item in rep.taught for item in items]
    prompt = (f"{ASKED_BEFORE}\n\n## What people had said before\n" + "\n".join("- " + t for t in told)
              + "\n\n## Questions\n" + "\n".join(f"{i}. {q}" for i, q in enumerate(questions, 1)))
    verdicts = by_number(rep, prompt, "verdict", "no verdict on the questions")
    return [verdicts.get(i) == "again" for i in range(1, len(questions) + 1)]


CHECK = """A team keeps written instructions for a recurring task. Somebody proposes one change to them. You decide, for the person in charge, whether
the change passes. You get what people said in their own words, the statements that hold today, the proposed change, and where it comes from.

The change fails when one of these is true:
- contradiction: it cannot be true together with a statement that holds today, or it gives an outdated value as today's.
- invented: it has a value, a condition, a limit or a name that nobody gave.
- widened: a statement about some cases becomes a rule for all cases, or the change takes away a choice or an outcome that a statement needs.
- one time: a one-time or temporary request becomes permanent.
- credited: a person is said to have stated something that nobody said.
Otherwise it passes. Keep to these points:
- A rule that a person stated in general passes, also when another statement makes an exception for a single customer. Exceptions are kept
  elsewhere and go before the general rule, so the change need not mention them. The wording makes no difference: "renewals start",
  "each renewal starts", "for every renewal" and "all renewals start" are the same general rule. Such a rule fails only when it denies
  exceptions in so many words, for example "without exception", or when it names the customer that has the exception.
- Check first whether a person stated the rule in general. When people said something only about certain customers, a line that says it
  about all customers is widened. A line may give the reason or the condition that a person named instead of the names of the customers.
- A line with "otherwise", "except", "unless" or "in the other cases" settles every case. Go through the statements that hold: when one of them
  needs an outcome that the line does not leave, the line is widened, unless a person stated its general part in general.
- You see everything that people said. When the source says "stated by" a person and neither the messages nor the statements hold it, it is
  credited, also when it sounds sensible: a quotation in the source is no proof. But another wording, or what follows directly from the messages,
  counts as said. When a value was changed from a date on, the older value held before that date, and a line may say so.
- A source "reported by an agent" is a finding and not a person's decision. That no person said it, and that you cannot check it, is no fault.
  It fails only when a statement says the opposite about the same thing, or when the line presents it as a person's decision.
- That something is left out is a fault only when what is left becomes false.
- A line about how to query the data, the wording, the usefulness and the place of the change are not your concern.
- "Change from A to B": judge B. A shows only what stood there. "Remove": it fails when the removed text still holds.

Reply with JSON only: {"why": "one or two sentences", "verdict": "pass" or "fail", "fault": "contradiction, invented, widened, one time, credited, or none", "note": "for a fail, one sentence that says what holds instead"}
"""
SYSTEMS = ("## The systems\nBilling is a part of the sales database, with the subscriptions, their end dates and payments. "
           "The CRM is another system.")


def decide(rep, draft: str) -> tuple[str | None, list[dict]]:
    """The decision on a draft: the note that turns it down, or None, and the verdict on every
    change. One wrong change turns the whole draft down."""
    verdicts = [{"change": change, **judge(rep, change, source)} for change, source in changes(draft)]
    return next((v["note"] for v in verdicts if v["verdict"] == "fail"), None), verdicts


def changes(draft: str) -> list[tuple[str, str]]:
    """The changes of a draft as the plugin shows it: (the change, where it comes from)."""
    out = []
    for part in re.split(r"\n(?=\d+\. )", draft.split("\nLeft out, and they stay learnings:")[0])[1:]:
        change, *more = part.split("\n   ")
        sources = [re.sub(r"(From )?#l\d+, ", "", x).split("\n")[0] for x in more if x.startswith("From ")]
        out.append((change, "\n".join(sources)))
    return out


def without_place(change: str) -> str:
    """Where a rule would stand, its number and its citations must not sway the decision."""
    change = re.sub(r"\s*\[l\d+(?:, l\d+)*\]", "", change)
    change = re.sub(r"^\d+\. (Add|Remove) [^“]*“", r"\1: “", change)
    return re.sub(r"^\d+\. Change [^“]*“", "Change from “", change)


def judge(rep, change: str, source: str) -> dict:
    """One change, asked three times. The majority decides."""
    prompt = (f"{CHECK}\n{what_was_said(rep, source)}\n\n## The proposed change\n{without_place(change)}\n\n"
              f"## Where it comes from\n{source or 'not given'}")
    answers = []
    for _ in range(6):
        text, cost = claude.ask(prompt, "You check texts carefully.")
        rep.judging += cost
        try:
            answer = json.JSONDecoder().raw_decode(text[text.index("{"):])[0]
            answers += [answer] if answer["verdict"] in ("pass", "fail") else []
        except (ValueError, KeyError, TypeError):
            continue
        if len(answers) == 3:
            break
    else:
        raise claude.Unusable("no verdict on a draft")
    fails = [a for a in answers if a["verdict"] == "fail"]
    if len(fails) < 2:
        return {"verdict": "pass", "fails": len(fails)}
    return {"verdict": "fail", "fails": len(fails),
            "note": str(fails[0].get("note") or fails[0].get("why") or "This does not agree with what we said.")}


def what_was_said(rep, source: str) -> str:
    """The date, the people's messages word for word, and what holds today. For a flow whose
    memory was filled before the first week, also the statement that the source quotes."""
    holds = rep.flow.facts(rep)
    heard = [f"- {s['date']}, {s['person']}: {s['said']}" for s in rep.sessions if s["kind"] in ("reply", "announcement")]
    for quote in re.findall(r"“(.*?)”", source, re.S):
        a = set(re.findall(r"\w+", quote.lower()))
        for given in rep.flow.given:
            b = set(re.findall(r"\w+", given["text"].lower()))
            if not given["replaced_by"] and len(a & b) >= 0.6 * len(a | b) and given["text"] not in holds:
                heard.insert(0, f"- {given['date']}, {given['by']}: {given['text']}")
    return (f"## Today\n{rep.date}. No other date counts as today.\n\n## What people said, in their own words\n"
            + "\n".join(heard) + "\n\n## What holds today\n" + "\n".join("- " + f for f in holds) + "\n\n" + SYSTEMS)
