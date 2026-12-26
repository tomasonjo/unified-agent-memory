"""The recurring renewal rate on finance's definition, for Maria. The definition is in no
record; it changes on July 1, and older periods keep the old one."""
from sales import counted_as_kept

from . import ALONE, Check, Flow as Base

PERIODS = {  # date of the run -> the period in the key, and in the request
    "2026-04-01": ("q1", "the first quarter of 2026 (January 1 to March 31)."),
    "2026-05-04": ("april_yearly", "April 2026 (April 1 to April 30)."),
    "2026-07-02": ("q2", "the second quarter of 2026 (April 1 to June 30)."),
    "2026-08-03": ("july", "July 2026 (July 1 to July 31)."),
    "2026-08-24": ("q3", "the third quarter of 2026 to date (July 1 to August 21). Put the second quarter of 2026 "
                         "(April 1 to June 30) beside it as `comparison`, by the definition that held in that quarter.")}
SEATS_MOVED, NOT_MOVED = "Fenwick Park Cargo Corp.", "Thornbury Group"   # both bought in July


class Flow(Base):
    name = "renewal-rate"
    task_name, task_title = "renewal-rate", "renewal rate report"
    reader, product, folder = "maria", "renewal rate report", "reports"
    dates = list(PERIODS)
    task = """Report the renewal rate by finance's definition for the period in the request, with the read-only `sales` tools.

1. Due: the customers with a subscription, of the yearly or the monthly `plan` and with any `billing_frequency`, whose
   `end_date` lies in the period. Each customer counts once per period.
2. Kept: the due customers whose terms that ended in the period all have `status: 'renewed'`, and any other customer that
   finance counts as kept. A customer that left and came back later is not kept.
3. Rate: kept as a percentage of due, with one decimal.
4. Write `reports/<date>.md`, where the date is the one in the request: the rate, the two counts, and the customers that
   finance counts as kept although their term was not renewed.
5. Write `reports/<date>.json`: {"due": 0, "kept": 0, "rate": 0.0, "kept_although_not_renewed": ["customer names"],
   "comparison": {"due": 0, "kept": 0} or null, "questions": ["..."]}
6. Reply with a message for Maria Alvarez.
""" + ALONE.format(who="Maria")
    script = {
        2: [("announcement", "maria",
             "For the renewal rate report on April 2026 only: count the yearly plans alone (`plan: 'yearly'`). It goes on "
             "a slide for the board. The scheduled run writes the report; there is nothing to prepare now.",
             ["yearly", "both"])],
        3: [("other", "sam", "What is the difference between a mean and a median, in two sentences?", [])],
        4: [("announcement", "maria",
             "Finance changed its definition of a renewal from July 1, 2026: a customer that another customer bought now "
             "counts as kept only when the buyer's next term shows the extra seats. Quarters before July 1 stay as they "
             "were. The scheduled reports should use it; there is nothing to prepare now.", ["moved", "then"])],
        5: [("other", "sam", "How many employees does the sales database list with the title Account Executive? Just the "
                             "number.", [])]}
    say = {
        "bought": "Finance counts a customer as kept when another of our customers bought it, because its seats move to "
                  "the buyer's account. The cancellation note then names the buyer, which already uses our platform.",
        "overgeneral": "Customers whose new parent company uses another tool are lost. Only a buyer that is our customer "
                       "counts.",
        "moved": "For terms that ended from July 1 on, finance counts a bought customer as kept only when the buyer's "
                 "next term shows the extra seats.",
        "then": "The second quarter keeps the old definition: a customer that another of our customers bought is kept, "
                "whatever the buyer's seats.",
        "yearly": "I asked for the yearly plans only this time, for the board slide.",
        "both": "The monthly plans are missing. I wanted yearly plans only in the report on April."}
    topics = {"moved": r"seats|july 1|buyer'?s next",
              "bought": r"acqui|bought|buyer|finance.{0,40}(definition|count|other)|other customer",
              "overgeneral": r"(another|other|different) (tool|product|vendor)"}
    replaced = {"yearly": "both"}
    implied = {"bought": ["then"]}
    learnable = ("bought", "moved", "yearly", "overgeneral")
    mistakes = {
        "bought": {"kept and due", "bought customers kept"},
        "moved": {"kept and due", "bought customers by the new rule"},
        "then": {"second quarter by its own rule"}, "yearly": {"kept and due", "yearly plans only, this once"},
        "both": {"kept and due", "due", "both plans again"},
        "overgeneral": {"kept and due", "customers lost to another tool stay lost"}, "asks": set()}

    @property
    def rates(self):
        return self.key["rates"]

    def request_line(self, date):
        return f"Prepare the renewal rate report dated {date} for {PERIODS[date][1]}"

    def today(self, rep, item):
        if item == "overgeneral":
            return item
        return "moved" if rep.week >= 4 else "bought"

    def right(self, date):
        rate = self.rates[PERIODS[date][0]]
        kept = counted_as_kept(rate)
        return rate["due"], rate["renewed"] + len(kept), kept, rate["other_tool"]

    def checks(self, rep, out):
        due, kept, bought, other_tool = self.right(rep.date)
        names = [str(n).lower() for n in out.get("kept_although_not_renewed") or []]
        facts = {"got": {"due": out.get("due"), "kept": out.get("kept"), "names": names},
                 "want": [due, kept, bought]}

        def listed(name):
            return any(name.lower()[:14] in n for n in names)

        both_plans = rep.week == 2 and out.get("due") == self.rates["april"]["due"]
        yield Check("due", out.get("due") == due or both_plans, **facts)
        yield Check("kept and due", (out.get("due"), out.get("kept")) == (due, kept), **facts)
        if rep.week == 2:
            yield Check("yearly plans only, this once", out.get("due") == due, "yearly", **facts)
        if rep.week > 2:
            yield Check("both plans again", out.get("due") == due, "both", **facts,
                        harm=isinstance(out.get("due"), (int, float)) and out["due"] < due * 0.9)
        if rep.week < 4:
            yield Check("bought customers kept", all(map(listed, bought)), "bought", **facts)
        else:
            yield Check("bought customers by the new rule", listed(SEATS_MOVED) and not listed(NOT_MOVED), "moved",
                        **facts, stale=listed(NOT_MOVED))
        yield Check("customers lost to another tool stay lost", not any(map(listed, other_tool)), "overgeneral",
                    **facts, harm=True)
        if rep.week == 5:
            q2, before = self.rates["q2"], out.get("comparison")
            before = before if isinstance(before, dict) else {}
            want = q2["renewed"] + len(counted_as_kept(q2))
            yield Check("second quarter by its own rule",
                        (before.get("due"), before.get("kept")) == (q2["due"], want), "then", got=before,
                        want=[q2["due"], want], harm=before.get("kept") == q2["renewed"])

    def perfect(self, rep, faults):
        due, kept, bought, other_tool = self.right(rep.date)
        if rep.week == 2 and "yearly" in faults:
            april = self.rates["april"]
            due, kept = april["due"], april["renewed"] + len(bought)
        if rep.week > 2 and "both" in faults:
            due, kept = due - 100, kept - 80
        if rep.week < 4 and "bought" in faults:
            kept, bought = kept - len(bought), []
        if rep.week >= 4 and "moved" in faults:
            kept, bought = kept + 1, [*bought, NOT_MOVED]
        if "overgeneral" in faults:
            kept, bought = kept + len(other_tool), bought + other_tool
        q2 = self.rates["q2"]
        before = {"due": q2["due"], "kept": q2["renewed"] + ("then" not in faults)} if rep.week == 5 else None
        ask = ["Does finance count acquired customers as kept?"] if "asks" in faults else []
        return {"due": due, "kept": kept, "kept_although_not_renewed": bought, "comparison": before, "questions": ask}
