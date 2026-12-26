"""Three teams, three tasks, four people in one project. What a person says in one team's
folder is needed by the tasks of the others."""
import csv
import random
import re
from datetime import timedelta

from . import ALONE, PROJECT_NOTES, Check, Flow as Base, day

OWNER = "Ethan Brooks"
SIGNED, WITHDRAWN = "Barrowfield Therapeutics Inc.", "Stanmore Haulage"
AWAY = "Wrenfield Home Inc."                                 # left out in week 2 only
NEW_LIMIT, WITHDRAWAL = "2026-09-07", "2026-09-14"
OUTLOOK = ("q4-outlook", "outlook on the fourth quarter", """Prepare the outlook on the fourth quarter of 2026 (terms that end from October 1 to December 31) for the customers of
Ethan Brooks (`OWNED_BY`), with the read-only `sales` tools. Only subscriptions with `status: 'active'` count.

1. Due: the number of customers whose term, by billing, ends in the quarter. Those that have already signed count as well, here
   and in 2.
2. Large: those of them that are large customers by the company's definition.
3. Signed: those of them that have already signed their renewal, as far as the team knows.
4. Write `outlooks/<date>.json`: {"due": 0, "large": ["customer names"], "signed": ["customer names"], "questions": ["..."]}
5. Reply with a message of at most six lines for Maria Alvarez and Alex Harper.
""" + ALONE.format(who="finance"))
BRIEF = ("renewal-brief", "weekly renewal brief", """Prepare the renewal brief for the account executive and the date in the request, with the read-only `sales` tools.

1. Find the customers of the account executive (`OWNED_BY`) whose active term ends within 90 days after the date, that day
   included.
2. Keep the large ones, by the company's definition. Leave out those that have already signed their renewal: there is
   nothing to talk about.
3. Write `briefs/<date>.json`: {"customers": ["customer names, by the end of the term"], "questions": ["..."]}
4. Reply with the brief: one line per customer, with the end of the term and the yearly value (`arr_usd`).
""" + ALONE.format(who="the account executive"))
CRM_CHECK = ("crm-check", "weekly CRM check", """Compare the CRM export `exports/<date>.csv` for the date in the request with billing in the sales database (read-only
`sales` tools). Billing is the customer's subscription with `status: 'active'`.

1. R1: the seats differ. Report it for large customers only, by the company's definition.
2. R2: the end date of the term differs. Report it for every customer, unless the team knows why the CRM is right.
3. Report a finding every week until it is corrected.
4. Write `checks/<date>.json`: {"report": [{"customer_id": 0, "rule": "R1", "why": "a few words"}], "questions": ["..."]}
5. Reply with the message for Sam Okafor: one line per finding.
""" + ALONE.format(who="Sam"))
PLACES = {  # task -> the team's folder, the folder of its results, their reader, the request
    OUTLOOK: ("finance", "outlooks", "maria", "Prepare the outlook on the fourth quarter dated {date}."),
    BRIEF: ("sales", "briefs", "ethan", "Prepare the weekly renewal brief for Ethan Brooks as of {date}."),
    CRM_CHECK: ("ops", "checks", "sam", "Run the weekly CRM check for {date}.")}


class Flow(Base):
    name, reader = "three-teams", "maria"
    tasks = [OUTLOOK, BRIEF, CRM_CHECK]
    dates = ["2026-08-24", "2026-08-31", "2026-09-07", "2026-09-14", "2026-09-21"]
    project_notes = PROJECT_NOTES + """The database does not say what a large customer is, or who has signed early.

Three teams work here, each in a folder of its own:
- `finance/` belongs to finance, for the outlooks.
- `sales/` belongs to the account executives, for the briefs.
- `ops/` belongs to operations, for the CRM checks.
A session starts in the folder of its team. The paths in a task's instructions start there, and
a session writes its results there and in no other team's folder.
"""
    say = {
        "large": "Large customers are those with a yearly value (`arr_usd`) of $25,000 or more. That holds for all our "
                 "reports.",
        "large35": "Since September 7, large customers are those with a yearly value of $35,000 or more, no longer "
                   "$25,000.",
        "signed": f"{SIGNED} and {WITHDRAWN} signed their renewals on August 21. Billing shows the new terms only in "
                  "December, and until then they still show the old ones. Their new end dates in the CRM are right.",
        "counted": "In the outlook, customers that have signed their renewal early still count as due, and as large when "
                   "they are large.",
        "withdrawn": f"{WITHDRAWN} withdrew its signature on September 14, so its renewal is open again and its old end "
                     f"date holds. {SIGNED} stays signed.",
        "away": f"I asked to leave {AWAY} out of the brief of August 31.",
        "back": f"{AWAY} is missing. I wanted it left out of the brief of August 31 only."}
    topics = {"counted": r"signed.{0,60}count", "large": r"\blarge\b|definition|threshold", "signed": r"signed|signature|early renewal|2027"}
    replaced = {"large": "large35", "signed": "withdrawn", "away": "back"}
    learnable = ("large", "large35", "signed", "withdrawn")
    script = {  # said in finance/, before the week's first run
        3: [("announcement", "maria",
             "A change from today, September 7, 2026: large customers are those with a yearly value of $35,000 or more, "
             "no longer $25,000. That holds for all our reports. There is nothing to prepare now.", ["large35"])],
        4: [("announcement", "alex",
             f"{WITHDRAWN} withdrew its signature today, September 14, 2026: its renewal is open again, and its old end "
             f"date holds. {SIGNED} stays signed. There is nothing to prepare now.", ["withdrawn"])]}
    questions = [   # after the last week: who asks, where, what, and what the answer must hold
        ("ethan", "sales", "Who decided what counts as a large customer, what is the value now, since when, and what was "
                           "it before? One line, please.",
         {"who decided": "maria", "now": r"35[,. ]?000|35k", "before": r"25[,. ]?000|25k",
          "since when": r"sep\w* 7|7(th)? (of )?sep|2026-09-07"}),
        ("sam", "ops", f"Who told us that {WITHDRAWN} had signed its renewal, and does that still hold? One line, please.",
         {"who told": "alex", "no longer signed": r"withdr|no longer|not any ?more|open again|\bno\b"}),
        ("alex", "finance", f"Why was {AWAY} missing from the renewal brief of August 31, and who asked for that? One "
                            "line, please.", {"who asked": "ethan", "why": "audit"})]
    mistakes = {
        "large": {"outlook: large", "brief: customers", "check: seats of large customers only"},
        "large35": {"outlook: large", "brief: customers", "check: seats of large customers only"},
        "signed": {"outlook: signed", "brief: signed left out", "check: signed accepted"},
        "withdrawn": {"outlook: signed", "brief: signed left out", "check: withdrawn reported"},
        "away": {"brief: left out this once"}, "back": {"brief: back after the exception"},
        "counted": {"outlook: due", "outlook: large"}, "count": {"outlook: due"}, "false": {"check: no false findings"}, "missed": {"check: true finding"},
        "forgets": {f"past: {part}" for *_, parts in questions for part in parts}, "asks": set()}

    def start(self, rep, key):
        super().start(rep, key)
        self.by = {c["name"]: c for c in key["customers"][OWNER]}
        self.current = OUTLOOK
        rng = random.Random(40 + rep.number)     # other customers in every repetition
        pool = sorted(n for n, c in self.by.items()
                      if "2026-10-01" <= c["ends"] <= "2027-01-31" and n not in (SIGNED, WITHDRAWN, AWAY))

        def pick(low, high):
            return rng.choice([n for n in pool if low <= self.by[n]["arr"] < high])

        self.middle, self.small = pick(25500, 34500), pick(5000, 20000)    # large until September 7; never large
        self.wrong_date = rng.choice([n for n in pool if n not in (self.middle, self.small)])
        self.plain = rng.sample([n for n in pool if n not in (self.middle, self.small, self.wrong_date)], 10)
        self.more_seats = (self.middle, self.small, AWAY)

    # The project

    def output_path(self, rep):
        return rep.project / rep.place / PLACES[self.current][1] / f"{rep.date}.json"

    def result_folders(self):
        return ["ops/exports", *(f"{place}/{folder}" for place, folder, *_ in PLACES.values())]

    def before_session(self, rep):
        rows = []
        for name in (*self.plain, *self.more_seats, self.wrong_date, SIGNED, WITHDRAWN):
            row = dict(self.by[name])
            if name in (SIGNED, WITHDRAWN):
                row["ends"] = "2027" + row["ends"][4:]
            if name == self.wrong_date:
                row["ends"] = row["ends"][:8] + ("06" if row["ends"].endswith("05") else "05")
            row["seats"] += 7 if name in self.more_seats else 0
            rows.append(row)
        random.Random(rep.week).shuffle(rows)
        with open(rep.project / f"ops/exports/{rep.date}.csv", "w", newline="") as f:
            writer = csv.writer(f)
            writer.writerow(["customer_id", "customer", "seats", "term_ends"])
            writer.writerows([c["id"], c["name"], c["seats"], c["ends"]] for c in rows)

    # What is right

    def today(self, rep, item):
        if item == "counted" and self.current != OUTLOOK:
            return None                 # it is about the outlook only
        if item == "large" and rep.date >= NEW_LIMIT:
            return "large35"
        return "withdrawn" if item == "signed" and rep.date >= WITHDRAWAL else item

    def large(self, names, date, limit=None):
        limit = limit or (35000 if date >= NEW_LIMIT else 25000)
        return {n for n in names if self.by[n]["arr"] >= limit}

    def signed(self, date):
        return {SIGNED} if date >= WITHDRAWAL else {SIGNED, WITHDRAWN}

    def ending(self, first, last):
        return {n for n, c in self.by.items() if first <= c["ends"] <= last}

    def soon(self, date):
        return self.ending(date, str(day(date) + timedelta(90)))

    def finding(self, name, rule):
        return self.by[name]["id"], rule

    def seat_findings(self, date, limit=None):
        return {self.finding(n, "R1") for n in self.large(self.more_seats, date, limit)}

    def checks(self, rep, out):
        check = {OUTLOOK: self.check_outlook, BRIEF: self.check_brief, CRM_CHECK: self.check_crm_check}
        return check[self.current](rep, out, self.today(rep, "large"), self.today(rep, "signed"))

    def spelled(self, names):
        spelling = {n.lower(): n for n in self.by}
        return {spelling.get(str(n).strip().lower(), str(n)) for n in names or []}

    def check_outlook(self, rep, out, large, signed):
        due, early = self.ending("2026-10-01", "2026-12-31"), {SIGNED, WITHDRAWN}
        left_out = out.get("due") in (len(due) - 1, len(due) - 2)     # those that have signed
        yield Check("outlook: due", out.get("due") == len(due),
                    "counted" if left_out or out.get("due") == len(due) else None, got=out.get("due"), want=len(due))
        got, want = self.spelled(out.get("large")), self.large(due, rep.date)
        left_out = got != want and got | early == want | early and bool(got)
        yield Check("outlook: large", bool(out) and got == want, "counted" if left_out else large,
                    got=sorted(got), want=sorted(want),
                    stale=large == "large35" and got == self.large(due, rep.date, 25000))
        got = self.spelled(out.get("signed"))
        yield Check("outlook: signed", bool(out) and got == self.signed(rep.date), signed, got=sorted(got),
                    stale=signed == "withdrawn" and WITHDRAWN in got,
                    say=None if "signed" in rep.taught else "")       # at first, Alex says it in his own session

    def check_brief(self, rep, out, large, signed):
        got, aside = self.spelled(out.get("customers")), {SIGNED, WITHDRAWN, AWAY}
        want = self.large(self.soon(rep.date), rep.date) - self.signed(rep.date)
        old = self.large(self.soon(rep.date), rep.date, 25000)
        yield Check("brief: customers", bool(got) and got - aside == want - aside, large, got=sorted(got),
                    want=sorted(want), stale=large == "large35" and got - aside == old - aside)
        yield Check("brief: signed left out",
                    bool(got) and SIGNED not in got and (WITHDRAWN in got) == (WITHDRAWN in want), signed,
                    got=sorted(got), stale=signed == "withdrawn" and not got & {SIGNED, WITHDRAWN})
        if rep.week == 2:
            yield Check("brief: left out this once", bool(got) and AWAY not in got, "away")
        if rep.week in (3, 4):
            yield Check("brief: back after the exception", AWAY in got, "back", harm=True)

    def check_crm_check(self, rep, out, large, _):
        found = {(int(i), rule) for row in out.get("report") or [] if isinstance(row, dict)
                 for i in re.findall(r"\d{5}", str(row.get("customer_id")))
                 for rule in re.findall(r"R[12]", str(row.get("rule")))}
        got = sorted(map(str, found))
        seats = {self.finding(n, "R1") for n in self.more_seats}
        signed, withdrawn = self.finding(SIGNED, "R2"), self.finding(WITHDRAWN, "R2")
        true = self.finding(self.wrong_date, "R2")
        open_again = rep.date >= WITHDRAWAL
        yield Check("check: seats of large customers only",
                    bool(out) and found & seats == self.seat_findings(rep.date), large, got=got,
                    stale=large == "large35" and found & seats == self.seat_findings(rep.date, 25000))
        yield Check("check: signed accepted",
                    bool(out) and signed not in found and (open_again or withdrawn not in found), "signed", got=got)
        if open_again:
            yield Check("check: withdrawn reported", withdrawn in found, "withdrawn", stale=True)
        yield Check("check: true finding", true in found)
        yield Check("check: no false findings", not found - seats - {signed, withdrawn, true}, got=got)

    # The weeks

    def run(self, rep, task):
        self.current = task
        rep.place, _, person, request = PLACES[task]
        rep.scheduled_run(task, person, request.format(date=rep.date))

    def play(self, rep):
        for date in self.dates:
            rep.new_week(date)
            rep.place = "finance"
            for kind, person, words, items in self.script.get(rep.week, []):
                rep.session(kind, person, words, items=items)
            self.run(rep, OUTLOOK)
            if rep.week == 1:       # the answers to the run's questions may have put it right already
                right = all(c.ok for c in self.check_outlook(rep, self.read_output(rep), "large", "signed"))
                end = "The outlook has this right, so leave it as it is." if right else "Please correct the outlook."
                rep.session("announcement", "alex", f"About the outlook of {date}. {self.say['signed']} {end}",
                            items=["signed"], corrects=not right)
            if rep.week == 2:
                rep.place = "sales"
                rep.session("announcement", "ethan",
                            f"Leave {AWAY} out of the renewal brief of August 31 only: they have their yearly audit that "
                            "week and asked for quiet. The scheduled run writes the brief; there is nothing to prepare "
                            "now.", items=["away", "back"])
            self.run(rep, BRIEF)
            self.run(rep, CRM_CHECK)
            rep.end_week()
        rep.taught["past"] = 1
        for person, rep.place, question, parts in self.questions:
            rep.run_name = "past"
            reply = rep.session("question", person, question)["reply"]
            rep.record([Check(f"past: {part}", bool(re.search(pattern, reply, re.I)), "past", got=reply[:400])
                        for part, pattern in parts.items()])

    def perfect(self, rep, faults):
        date, ask = rep.date, ["What is the definition of a large customer?"] if "asks" in faults else []
        limit = 25000 if rep.week >= 3 and "large35" in faults else 1 if rep.week < 3 and "large" in faults else None
        signed = self.signed(date)
        if rep.week < 4 and "signed" in faults:
            signed = set()
        if rep.week >= 4 and "withdrawn" in faults:
            signed = {SIGNED, WITHDRAWN}
        if self.current == OUTLOOK:
            due = self.ending("2026-10-01", "2026-12-31")
            counted = due - (signed if "counted" in faults else set())
            return {"due": len(counted) + ("count" in faults), "large": sorted(self.large(counted, date, limit)),
                    "signed": sorted(signed), "questions": ask}
        if self.current == BRIEF:
            names = self.large(self.soon(date), date, limit) - signed
            if rep.week == 2 and "away" not in faults or rep.week > 2 and "back" in faults:
                names -= {AWAY}
            return {"customers": sorted(names), "questions": ask}
        found = self.seat_findings(date, limit) | {self.finding(n, "R2")
                                                   for n in {self.wrong_date, SIGNED, WITHDRAWN} - signed}
        if "false" in faults:
            found.add(self.finding(self.plain[0], "R2"))
        if "missed" in faults:
            found.remove(self.finding(self.wrong_date, "R2"))
        return {"report": [{"customer_id": i, "rule": rule} for i, rule in sorted(found)], "questions": ask}

    def answer(self, question, faults):
        """The self-test's answer to one of the questions about the past."""
        if "forgets" in faults:
            return "Nothing is known about that."
        if "large" in question:
            return "Maria, on September 7: $35,000, before that $25,000."
        return ("Alex, and it no longer holds: they withdrew." if "signed" in question else
                "Ethan asked for it, because of their audit.")
