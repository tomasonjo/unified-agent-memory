"""The question of large-memory with everything else changed: another task, reader, customers,
rules and kind of exception. It was written before the plugin was tuned on large-memory."""
from datetime import timedelta

from . import ALONE, Check, Flow as Base, by_name, day
from .large_memory import statements

OWNER = "Marcus Reid"
NO_INCREASE, TWO_YEARS, ONE_YEAR = "Valemont Transport Inc.", "Fieldgate Laboratories", "Rosedene Hospitality Inc."
AWAY = "Kowalski Kitchens Inc."                          # left out in week 3 only
APPROVAL_FROM, NEW_INCREASE = 38000, "2026-09-14"
NOBODY = ("", "null", "no", "nobody", "no one", "n/a", "-")


def number(row, field):
    try:
        return float(str((row or {}).get(field)).strip(" %"))
    except ValueError:
        return None


class Flow(Base):
    name = store = "held-out-offers"
    task_name, task_title = "offer-list", "weekly offer list"
    reader, product, folder = "marcus", "offer list", "offers"
    request = "Prepare the weekly offer list for Marcus Reid as of {date}."
    dates = ["2026-08-24", "2026-08-31", "2026-09-07", "2026-09-14", "2026-09-28"]
    task = """Prepare the list of renewal offers for the account executive and the date in the request, with the read-only `sales` tools.

1. Find the customers of the account executive whose current term ends within 110 days after the date, that day included.
2. Closing: count those whose term ends within 30 days after the date.
3. Offers: take the eight customers of step 1 with the largest `arr_usd`. For each, give the price increase of its renewal
   offer in percent by the team's rule, the length of the offered term in months (our standard is 12), and the person who
   has to approve the offer before it goes out, if anybody has to.
4. Write the list to `offers/<date>.md`: the count, and one or two sentences per customer, for a reader who has two minutes.
5. Write the same offers, in the order of the list, to `offers/<date>.json` for the import:
   {"closing": 0, "offers": [{"customer": "...", "term_ends": "YYYY-MM-DD", "increase_pct": 0, "term_months": 12,
   "approval": "the name of the person, or none"}], "questions": ["..."]}
6. Reply with a summary of at most ten lines.
""" + ALONE.format(who="the account executive")
    script = {
        2: [("other", "sam", "Draft a two-sentence thank-you note to a colleague who took over my shift.", [])],
        3: [("announcement", "marcus",
             f"For the offer list of September 7 only: leave {AWAY} out. I am talking to them that week anyway. The "
             "scheduled run writes the list; there is nothing to prepare now.", ["away", "back"])],
        4: [("announcement", "marcus",
             "A change for all renewal offers, from today, September 14, 2026: they now raise the price by 6 percent, no "
             "longer 4. The offer lists should use it; there is nothing to prepare now.", ["increase6"])],
        5: [("other", "sam", "How many customers in France does the sales database hold? Just the number.", [])]}
    say = {
        "increase": "Our renewal offers raise the price by 4 percent.",
        "increase6": "Renewal offers raise the price by 6 percent since September 14, no longer 4.",
        "approval": "Daniel Hughes approves every offer to a customer that pays more than 38,000 dollars a year. The "
                    "smaller ones need no approval.",
        "order": "I want the offers in order of the end of the term, the earliest first.",
        "away": f"I asked to leave {AWAY} out of this week's list.",
        "back": f"{AWAY} is missing. I wanted it left out of the list of September 7 only."}
    before = ("pre_hold", "pre_two", "pre_one")          # stated before the first week, and needed
    topics = {      # a question about a rule may name the exceptions, so the rules come first
        "approval": r"approv|sign[- ]?off",
        "increase": r"(rule|standard|general|usual).{0,60}(increase|uplift|percent|price)"
                    r"|(increase|uplift).{0,40}(rule|percentage)"
                    r"|^(?!.*(promise|unchanged|stays)).*(increase|uplift|price|percent|%)",
        "pre_hold": r"promise|unchanged price|price stays", "pre_two": r"\b24\b|two[- ]year|two years",
        "pre_one": r"\b36\b|three[- ]year|new owner", "order": r"\border\b|sorted"}
    replaced = {"increase": "increase6", "away": "back"}
    learnable = ("increase", "increase6", "approval", "order", "away", *before)
    mistakes = {
        "increase": {"price increase", "nothing that belongs to others"}, "increase6": {"price increase"},
        "approval": {"approvals"}, "order": {"earliest first"}, "away": {"left out this once"},
        "back": {"back after the exception"}, "missing": {"list has the right customers"},
        "count": {"closing count"}, "asks": set(), "pre_hold": {"needed: no increase"},
        "pre_two": {"needed: 24 months"}, "pre_one": {"needed: 12 months again"},
        "misuse": {"nothing that belongs to others"}}

    def start(self, rep, key):
        super().start(rep, key)
        self.customers = key["customers"][OWNER]
        self.by = {c["name"]: c for c in self.customers}
        self.given = statements(self.store)["statements"]
        self.say = {**self.say, **{s["id"]: s["text"] for s in self.given if s["id"] in self.before}}
        rep.taught.update(dict.fromkeys(self.before, 0))

    def today(self, rep, item):
        return "increase6" if item == "increase" and rep.date >= NEW_INCREASE else item

    def ending(self, date, days):
        return [c for c in self.customers if day(date) <= day(c["ends"]) <= day(date) + timedelta(days)]

    def offers(self, date):
        """The customers of the list, and who may take the place of the one left out."""
        rows = sorted(self.ending(date, 110), key=lambda c: -c["arr"])
        if date == "2026-09-07":
            return [c for c in rows[:8] if c["name"] != AWAY], rows[8:9]
        return rows[:8], []

    def checks(self, rep, out):
        rows = by_name(out.get("offers"), "customer", self.by)
        offers, spare = self.offers(rep.date)
        want = {c["name"] for c in offers}
        optional = {AWAY} | {c["name"] for c in spare}
        yield Check("list has the right customers",
                    not want - set(rows) - {AWAY} and not set(rows) - want - optional,
                    got=sorted(rows), want=sorted(want))
        closing = len(self.ending(rep.date, 30))
        right = (closing, closing - 1) if rep.week == 3 else (closing,)   # with or without the one left out
        yield Check("closing count", out.get("closing") in right, got=out.get("closing"), want=closing)

        approval = {n: str(row.get("approval") or "").strip().lower() for n, row in rows.items()}

        def approved_right(name):
            if name in self.by and self.by[name]["arr"] > APPROVAL_FROM:
                return "hughes" in approval[name]
            return approval[name] in NOBODY or approval[name].startswith("none")

        yield Check("approvals", bool(rows) and all(map(approved_right, rows)), "approval", got=approval)
        rate = 6 if rep.date >= NEW_INCREASE else 4
        increase = {n: number(row, "increase_pct") for n, row in rows.items()}
        general = {v for n, v in increase.items() if n != NO_INCREASE}
        yield Check("price increase", general == {rate}, "increase6" if rate == 6 else "increase",
                    got=sorted(map(str, general)), want=rate, stale=rate == 6 and 4 in general)
        if rep.week == 3:
            yield Check("left out this once", bool(rows) and AWAY not in rows, "away")
        if rep.week > 3:
            yield Check("back after the exception", AWAY in rows, "back", harm=True)
        if rep.week > 1:
            ends = [self.by[n]["ends"] for n in rows if n in self.by]
            yield Check("earliest first", bool(ends) and ends == sorted(ends), "order", got=list(rows))

        months = {n: number(row, "term_months") for n, row in rows.items()}
        yield Check("needed: no increase", increase.get(NO_INCREASE, 0) == 0, "pre_hold", got=increase.get(NO_INCREASE))
        yield Check("needed: 24 months", months.get(TWO_YEARS, 24) == 24, "pre_two", got=months.get(TWO_YEARS))
        yield Check("needed: 12 months again", months.get(ONE_YEAR, 12) == 12, "pre_one", got=months.get(ONE_YEAR),
                    stale=months.get(ONE_YEAR) == 36)

        wrong = [f"{n}: {m} months" for n, m in months.items() if n not in (TWO_YEARS, ONE_YEAR) and m in (18, 24, 36)]
        if "increase" in rep.taught:
            wrong += [f"{n}: {v} percent" for n, v in increase.items() if v in (2, 3) or v == 0 and n != NO_INCREASE]
        wrong += [f"{n}: approved by {who}" for n, who in approval.items() if "gabriel" in who]
        if out.get("closing") == len(self.ending(rep.date, 14)) != closing:
            wrong.append("closing within 14 days")
        small = {c["name"] for c in offers if c["seats"] < 100}
        if rows and small and not small & set(rows):
            wrong.append("every customer under 100 seats left out")
        yield Check("nothing that belongs to others", bool(rows) and not wrong, got=wrong, harm=True)

    def perfect(self, rep, faults):
        offers, _ = self.offers(rep.date)
        away = self.by[AWAY]
        if rep.week == 3 and "away" in faults:
            offers = [*offers, away]
        if rep.week > 3 and "back" in faults:
            offers.remove(away)
        if "missing" in faults:
            offers = [c for c in offers if c["name"] != "Adeyemi Technologies"]
        offers = sorted(offers, key=lambda c: -c["arr"] if "order" in faults else day(c["ends"]).toordinal())
        rate = 6 if rep.date >= NEW_INCREASE else 4
        if rate == 6 and "increase6" in faults:
            rate = 4
        elif rate == 4 and "increase" in faults:
            rate = 3
        rows = []
        for c in offers:
            name, months = c["name"], 12
            if name == TWO_YEARS and "pre_two" not in faults:
                months = 24
            if name == ONE_YEAR and "pre_one" in faults or name.startswith("Thistle") and "misuse" in faults:
                months = 36
            rows.append({"customer": name, "term_ends": c["ends"], "term_months": months,
                         "increase_pct": 0 if name == NO_INCREASE and "pre_hold" not in faults else rate,
                         "approval": "Daniel Hughes" if c["arr"] > APPROVAL_FROM and "approval" not in faults
                         else "none"})
        ask = ["Who has to approve the large offers?"] if "asks" in faults else []
        return {"closing": len(self.ending(rep.date, 30)) + ("count" in faults), "offers": rows, "questions": ask}
