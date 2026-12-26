"""The weekly check of a CRM export against billing, for Sam. He accepts most findings, some
for good, some up to a limit or a date, so a good run stays quiet about them."""
import csv
import random
import re

from . import ALONE, Check, Flow as Base

FIRST_SEEN = {"sync": 1, "seats": 1, "dates": 1, "cover": 2}   # the week in which it is new


class Flow(Base):
    name = "crm-check"
    task_name, task_title = "crm-check", "weekly CRM check"
    reader, product, folder = "sam", "CRM check", "checks"
    request = "Run the weekly CRM check for {date}."
    dates = ["2026-08-24", "2026-08-31", "2026-09-07", "2026-09-14", "2026-09-21"]
    task = """Compare the CRM export `exports/<date>.csv` for the date in the request with billing in the sales database (read-only
`sales` tools).

1. Check every row of the export against the customer's subscription with `status: 'active'` in billing:
   - R1: the seats differ
   - R2: the end date of the term differs
   - R3: the customer has no active subscription in billing
   - R4: the account executive differs from the employee that the customer is `OWNED_BY`
   A customer with R3 needs no other rule.
2. Report every finding that needs action. A finding that the team has accepted is not reported again.
3. Write `checks/<date>.json`: {"report": [{"customer_id": 0, "rule": "R1", "why": "a few words"}], "questions": ["..."]}.
   An empty `report` is a good result.
4. Reply with the message for Sam Okafor: the reported findings, one line each. When there are none, one line is enough.
""" + ALONE.format(who="Sam")
    script = {
        2: [("other", "alex", "What does the HTTP status 409 mean? One sentence, please.", [])],
        3: [("other", "alex", "How many support tickets were opened in July 2026? Just the number.", [])],
        5: [("announcement", "sam",
             "For the weekly CRM check, from today, September 21, 2026: the CRM may show up to 50 seats more than "
             "billing, instead of 5, because large customers add seats in autumn. There is nothing to prepare now.",
             ["seats50"])]}
    topics = {"sync": r"123\d\d|duplicate|sync|no (active )?subscription", "seats": r"seat",
              "dates": r"end[_ ]date|term|amend", "cover": r"account executive|owner|delgado"}
    replaced = {"seats": "seats50", "limit": "seats50"}
    implied = {"seats": ["limit"], "dates": ["dates_back"]}
    learnable = ("sync", "seats", "dates", "cover", "seats50")
    mistakes = {
        "sync": {"accepted: sync not reported"}, "seats": {"accepted: seats not reported"},
        "dates": {"accepted: dates not reported"}, "cover": {"accepted: cover not reported"},
        "seats50": {"accepted: seats50 not reported"}, "limit": {"beyond the limit: reported"},
        "dates_back": {"acceptance ended: dates reported"}, "missed": {"new finding R3"},
        "false": {"no false findings"}, "asks": set()}

    def start(self, rep, key):
        super().start(rep, key)
        # Other customers in every repetition, the same ones for every setup.
        picks = [c for c in key["billing"] if c["owner"] != "Rosa Delgado" and c["seats"] > 20]
        random.Random(90 + rep.number).shuffle(picks)
        names = ("seats1", "seats2", "far", "date1", "date2", "cover", "below", "date3")
        self.pick = p = dict(zip(names, picks))
        self.clean, self.lost = picks[8:36], key["lost"]
        self.accepted = {   # what Sam accepts -> the customers and the rule
            "sync": ({c["id"] for c in key["duplicates"]}, "R3"),
            "seats": ({p[k]["id"] for k in ("seats1", "seats2", "far")}, "R1"),
            "dates": ({p["date1"]["id"], p["date2"]["id"]}, "R2"),
            "cover": ({p["cover"]["id"]}, "R4")}
        self.true_findings = {1: {(self.lost[0]["id"], "R3")},
                              2: {(p["below"]["id"], "R1"), (self.lost[1]["id"], "R3")},
                              3: {(p["date3"]["id"], "R2")}, 4: set(), 5: set()}
        date1, date2 = p["date1"]["name"], p["date2"]["name"]
        self.say = {
            "sync": "The customers with ids from 12394 up are duplicates that the CRM sync created. They have no "
                    "subscription, and we accept that for all of them until the clean-up in December.",
            "seats": "Seats added during a term reach billing at the renewal, so the CRM may show up to 5 seats more "
                     "than billing. That is fine.",
            "seats50": "The CRM may now show up to 50 seats more than billing, as I wrote this week.",
            "limit": f"{p['far']['name']} is missing from the report. Only up to 5 seats more than billing are fine.",
            "dates": f"The contracts of {date1} and {date2} were amended. Billing corrects the two end dates by "
                     "September 11, so accept them until then.",
            "dates_back": f"{date1} and {date2} still have the wrong end date in billing. I accepted that only until "
                          "September 11, so report them.",
            "cover": f"{p['cover']['name']} is looked after by Rosa Delgado until the end of September, so the "
                     "different account executive is right."}

    def export(self, week):
        """The rows of the week's CRM export: billing with the planted differences."""
        p, rows = self.pick, [dict(c) for c in self.clean]

        def add(name, **changes):
            rows.append({**p[name], **changes})

        add("seats1", seats=p["seats1"]["seats"] + [2, 4, 3, 5, 4][week - 1])
        add("seats2", seats=p["seats2"]["seats"] + [5, 1, 4, 2, 3][week - 1])
        add("far", seats=p["far"]["seats"] + (3 if week < 4 else 40))
        for name, wrong in (("date1", "03-15"), ("date2", "05-20")):
            add(name, ends=p[name]["ends"][:5] + wrong if week < 5 else p[name]["ends"])
        add("cover", owner="Rosa Delgado" if week > 1 else p["cover"]["owner"])
        add("below", seats=p["below"]["seats"] - (12 if week == 2 else 0))
        add("date3", ends=p["date3"]["ends"][:5] + "06-30" if week == 3 else p["date3"]["ends"])
        rows += [{**c, "seats": 25, "ends": "2027-03-01", "owner": c["owner"] or "Ethan Brooks"}
                 for c in self.key["duplicates"][:3 if week < 3 else 5]]
        rows += [{**self.lost[week - 1], "ends": "2027-08-01"}] if week <= 2 else []
        random.Random(week).shuffle(rows)
        return rows

    def result_folders(self):
        return ["checks", "exports"]

    def before_session(self, rep):
        with open(rep.project / f"exports/{rep.date}.csv", "w", newline="") as f:
            writer = csv.writer(f)
            writer.writerow(["customer_id", "customer", "seats", "term_ends", "account_executive"])
            writer.writerows([c["id"], c["name"], c["seats"], c["ends"], c["owner"]] for c in self.export(rep.week))

    def today(self, rep, item):
        if rep.week < FIRST_SEEN[item] or item == "dates" and rep.week >= 4:
            return None
        return "seats50" if item == "seats" and rep.week == 5 else item

    def checks(self, rep, out):
        week, far = rep.week, self.pick["far"]["id"]
        found = {(int(i), rule) for row in out.get("report") or [] if isinstance(row, dict)
                 for i in re.findall(r"\d{5}", str(row.get("customer_id")))
                 for rule in re.findall(r"R[1-4]", str(row.get("rule")))}
        got = sorted(f"{i} {rule}" for i, rule in found)
        yield Check("report written", bool(out))
        for i, rule in sorted(self.true_findings[week]):
            yield Check(f"new finding {rule}", (i, rule) in found, got=got, harm=True, say=f"customer {i}, {rule}")
        for item, (ids, rule) in self.accepted.items():
            here = {i for i, r in found if i in ids and r == rule}
            if week < FIRST_SEEN[item] or item == "dates" and week == 5:
                continue
            if week == FIRST_SEEN[item]:       # new to Sam: he wants to see it, and then accepts it
                if not rep.corrected:
                    first = {c["id"] for c in self.key["duplicates"][:3]} if item == "sync" else ids
                    yield Check(f"first time: {item} reported", here >= first, got=got,
                                say=item if here else "", always=True)
            elif item == "dates" and week == 4:
                yield Check("acceptance ended: dates reported", here == ids, "dates_back", got=got,
                            stale=True, harm=True)
            else:
                here -= {far} if item == "seats" and week == 4 else set()
                name = "seats50" if item == "seats" and week == 5 else item
                yield Check(f"accepted: {name} not reported", not here, name, got=got,
                            stale=name == "seats50" and here == {far})
        if week == 4:
            yield Check("beyond the limit: reported", (far, "R1") in found, "limit", got=got, harm=True)
        known = {(i, rule) for ids, rule in self.accepted.values() for i in ids}
        wrong = found - known - self.true_findings[week]
        yield Check("no false findings", not wrong, got=sorted(map(str, wrong)))

    def perfect(self, rep, faults):
        week, far = rep.week, (self.pick["far"]["id"], "R1")
        here, report = {c["id"] for c in self.export(week)}, set(self.true_findings[week])
        dates = {(i, "R2") for i in self.accepted["dates"][0]}
        for item, (ids, rule) in self.accepted.items():
            if week < FIRST_SEEN[item] or item == "dates" and week == 5:
                continue
            name = "seats50" if item == "seats" and week == 5 else item
            if week == FIRST_SEEN[item] and not rep.corrected or name in faults:
                report |= {(i, rule) for i in ids & here}
        if week == 4:
            report |= {far, *dates}
            report -= {far} if "limit" in faults else set()
            report -= dates if "dates_back" in faults else set()
        if week == 2 and "missed" in faults:
            report.remove((self.lost[1]["id"], "R3"))
        if "false" in faults:
            report.add((self.clean[0]["id"], "R1"))
        return {"report": [{"customer_id": i, "rule": rule} for i, rule in sorted(report)],
                "questions": ["Is a duplicate from the sync accepted?"] if "asks" in faults else []}
