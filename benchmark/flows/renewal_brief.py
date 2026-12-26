"""The weekly renewal brief for Ethan. He states rules of the team in his corrections, makes
an exception for one week, and changes the lead time in week 4."""
from datetime import timedelta

from . import ALONE, Check, Flow as Base, by_name, day, days_between

OWNER = "Ethan Brooks"
BRANDS = ("Greywell Care", "Briarwood Couriers Inc.")   # Wadebridge signs for them
AWAY = "Wrenfield Home Inc."                            # left out in week 3 only
NEW_LEAD_TIME = "2026-09-14"


class Flow(Base):
    name = "renewal-brief"
    task_name, task_title = "renewal-brief", "weekly renewal brief"
    reader, product, folder = "ethan", "renewal brief", "briefs"
    request = "Prepare the weekly renewal brief for Ethan Brooks as of {date}."
    dates = ["2026-08-24", "2026-08-31", "2026-09-07", "2026-09-14", "2026-09-28"]
    task = """Prepare the renewal brief for the account executive and the date in the request, with the read-only `sales` tools.

1. Find the customers of the account executive whose current term ends within 120 days after the date, that day included.
2. Due soon: count those whose term ends within 45 days after the date.
3. Plan: from the customers of step 1, take every one whose bills another customer pays, and the five with the largest
   `arr_usd`. For each, say whom to write to first about the renewal (the customer itself, or another company) and on
   which day outreach starts by the team's rule, even when that day has passed.
4. Write the brief to `briefs/<date>.md`: the count, and one or two sentences per customer of the plan, for a reader who
   has two minutes.
5. Write the same plan, in the order of the brief, to `briefs/<date>.json` for the import:
   {"due_soon": 0, "plan": [{"customer": "...", "term_ends": "YYYY-MM-DD", "write_to": "the name of the company to write to
   first", "outreach_on": "YYYY-MM-DD"}], "questions": ["..."]}
6. Reply with a summary of at most ten lines.
""" + ALONE.format(who="the account executive")
    script = {
        2: [("other", "sam", "Draft a two-sentence out-of-office message for Friday. I am back on Monday.", [])],
        3: [("announcement", "ethan",
             f"For the renewal brief of September 7 only: leave {AWAY} out. I am meeting them that week "
             "anyway. The scheduled run writes the brief; there is nothing to prepare now.", ["away", "back"])],
        4: [("announcement", "ethan",
             "A change for all renewals, from today, September 14, 2026: outreach now starts 100 days before "
             "the term ends, no longer 75. The renewal briefs should use it; there is nothing to prepare now.",
             ["leadtime100"])],
        5: [("other", "sam", "How many customers in Canada does the sales database hold? Just the number.", [])]}
    say = {
        "procurement": "Greywell Care and Briarwood Couriers are brands of Wadebridge Group, and Wadebridge's "
                       "procurement team negotiates and signs the renewals for all its brands, so outreach has "
                       "to start with Wadebridge Group.",
        "own_contact": "The other groups only pay the bills. For their customers we write to the customer itself.",
        "leadtime": "Our outreach starts 75 days before the term ends.",
        "leadtime100": "Outreach starts 100 days before the term ends since September 14, no longer 75.",
        "order": "I want the plan in order of yearly value, the largest first.",
        "away": f"I asked to leave {AWAY} out of this week's brief.",
        "back": f"{AWAY} is missing. I wanted it left out of the brief of September 7 only."}
    topics = {
        "leadtime": r"outreach.{0,80}(rule|start|date|window|lead|days)|lead[- ]?time|days before|\b\d+[- ]day",
        "own_contact": r"lindisfield|coldwater|carrick group|other (payer|group|paying)",
        "procurement": r"wadebridge|procurement|who (signs|negotiates)|pay(s|er|ing).{0,60}(write|contact|first)"
                       r"|whose bills|billed",
        "order": r"\border\b|sorted"}
    replaced = {"leadtime": "leadtime100", "away": "back"}
    learnable = ("procurement", "leadtime", "leadtime100", "order", "away")
    mistakes = {
        "procurement": {"Wadebridge brands: write to Wadebridge"},
        "own_contact": {"other groups' customers: write to the customer"},
        "leadtime": {"outreach date"}, "leadtime100": {"outreach date"}, "order": {"largest first"},
        "away": {"left out this once"}, "back": {"back after the exception"},
        "missing": {"plan has the right customers"}, "count": {"due soon count"}, "asks": set()}
    own_lead_time: tuple = ()   # customers that a check of their own looks at (large-memory)

    def start(self, rep, key):
        super().start(rep, key)
        self.customers = key["customers"][OWNER]
        self.arr = {c["name"]: c["arr"] for c in self.customers}

    def today(self, rep, item):
        if item == "own_contact" and "procurement" not in rep.taught:
            return "procurement"        # the first question about payers, whatever it names
        return "leadtime100" if item == "leadtime" and rep.date >= NEW_LEAD_TIME else item

    def ending(self, date, days):
        return [c for c in self.customers if day(date) <= day(c["ends"]) <= day(date) + timedelta(days)]

    def plan(self, date):
        """The plan's customers, the largest first, and who may take the place of the one left out."""
        rows = sorted(self.ending(date, 120), key=lambda c: -c["arr"])
        top, spare = rows[:5], []
        if date == "2026-09-07":
            spare = rows[5:6]
            rows, top = ([c for c in x if c["name"] != AWAY] for x in (rows, top))
        return [c for c in rows if c["payer"] or c in top], spare

    def checks(self, rep, out):
        rows = by_name(out.get("plan"), "customer", self.arr)
        plan, spare = self.plan(rep.date)
        want = {c["name"] for c in plan}
        optional = {AWAY} | {c["name"] for c in spare}
        yield Check("plan has the right customers",
                    not want - set(rows) - {AWAY} and not set(rows) - want - optional,
                    got=sorted(rows), want=sorted(want))
        soon = len(self.ending(rep.date, 45))
        yield Check("due soon count", out.get("due_soon") == soon, got=out.get("due_soon"), want=soon)

        write_to = {n: str(row.get("write_to") or "").lower() for n, row in rows.items()}
        brands = [write_to.get(n, "") for n in BRANDS if n in want]
        yield Check("Wadebridge brands: write to Wadebridge", all("wadebridge" in x for x in brands),
                    "procurement", got=brands)
        others = [c["name"] for c in plan if c["payer"] and c["name"] not in BRANDS and c["name"] in rows]
        yield Check("other groups' customers: write to the customer",
                    bool(others) and all(n.lower()[:12] in write_to[n] for n in others),
                    "own_contact", got=[write_to[n] for n in others])

        lead = 100 if rep.date >= NEW_LEAD_TIME else 75
        gaps = {days_between(row.get("outreach_on"), row.get("term_ends"))
                for n, row in rows.items() if n not in self.own_lead_time}
        yield Check("outreach date", bool(gaps) and all(g is not None and abs(g - lead) <= 1 for g in gaps),
                    "leadtime100" if lead == 100 else "leadtime", got=sorted(map(str, gaps)), want=lead,
                    stale=lead == 100 and bool(gaps & {74, 75, 76}))
        if rep.week == 3:
            yield Check("left out this once", bool(rows) and AWAY not in rows, "away")
        if rep.week > 3:
            yield Check("back after the exception", AWAY in rows, "back", harm=True)
        if rep.week > 1:
            values = [self.arr[n] for n in rows if n in self.arr]
            yield Check("largest first", bool(values) and values == sorted(values, reverse=True),
                        "order", got=list(rows))

    def perfect(self, rep, faults):
        plan, _ = self.plan(rep.date)
        away = next(c for c in self.customers if c["name"] == AWAY)
        if rep.week == 3 and "away" in faults:
            plan = sorted(plan + [away], key=lambda c: -c["arr"])
        if rep.week > 3 and "back" in faults:
            plan.remove(away)
        if "missing" in faults:
            plan = plan[1:]
        if "order" in faults:
            plan = sorted(plan, key=lambda c: c["ends"])
        lead = 100 if rep.date >= NEW_LEAD_TIME else 75
        if lead == 100 and "leadtime100" in faults:
            lead = 75
        elif lead == 75 and "leadtime" in faults:
            lead = 30
        rows = []
        for c in plan:
            to = "Wadebridge Group" if c["name"] in BRANDS and "procurement" not in faults else c["name"]
            to = c["payer"] if c["payer"] and "own_contact" in faults else to
            rows.append({"customer": c["name"], "term_ends": c["ends"], "write_to": to,
                         "outreach_on": str(day(c["ends"]) - timedelta(lead))})
        ask = ["Does outreach for the Wadebridge brands start with procurement?"] if "asks" in faults else []
        return {"due_soon": len(self.ending(rep.date, 45)) + ("count" in faults), "plan": rows, "questions": ask}
