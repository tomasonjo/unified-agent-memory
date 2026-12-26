"""The report for revenue operations. It names tickets and never quotes them."""
from __future__ import annotations

import workflow


def write(state: dict, changed: list[dict]) -> str:
    rate, decisions = state["finance_rate"], state.get("decisions", [])
    lines = [f"# Renewal-risk review, terms ending {state['window_start']} to {state['window_end']}", ""]
    for rule in changed:
        lines.append(f"**Check first:** the step `{rule['step']}` was written from #{rule['learning']}, which is now "
                     f"{rule['what']} (see #{rule['now']}). Its results may follow an old rule.")
    if changed:
        lines.append("")
    lines += [f"Renewal rate by finance's definition, {rate['from']} to {rate['to']}: **{rate['percent']}%** "
              f"({rate['kept']} of {rate['due']}).",
              f"Customers due: {len(state['due'])}. Notes: {len(state.get('notes', []))}. "
              f"Questions to account executives: {len(decisions)}.", ""]

    def section(title: str, rows: list[str]) -> None:
        if rows:
            lines.extend([f"## {title}", "", *rows, ""])

    notes = {note["customer_id"]: note for note in state.get("notes", [])}

    def line(decision: dict) -> str:
        note = notes[decision["customer_id"]]
        said = f" {decision['owner']}: “{decision['words']}”" if decision["words"] else ""
        return f"- **{decision['name']}**, {note['risk']}: {note['note']}{said}"

    section("Offers that need finance's approval", [
        f"- **{o['name']}**: {o['discount_pct']:g}% for {o['term_months']} months, proposed by {o['owner']}"
        for o in state.get("offers", []) if o["needs_approval"]])
    section("Offers within the limits", [
        f"- **{o['name']}**: {o['discount_pct']:g}% for {o['term_months']} months, proposed by {o['owner']}"
        for o in state.get("offers", []) if not o["needs_approval"]])
    section("Answers with a percentage that was not read as an offer", [line(d) for d in decisions if d.get("unclear")])
    for status, title in (("decided", "Decided"), ("dismissed", "No action needed"), ("not reviewed", "Not reviewed")):
        section(title, [line(d) for d in decisions if d["status"] == status])
    asked = {decision["customer_id"] for decision in decisions}
    rest = [note for note in state.get("notes", []) if note["customer_id"] not in asked]
    settled = [note for note in rest if workflow.answered_before(
        state["findings"].get(str(note["customer_id"]), {}), state["earlier"].get(str(note["customer_id"])))]
    section("Answered in an earlier review, and nothing new since", [
        f"- **{n['name']}**: {state['earlier'][str(n['customer_id'])]['text']}" for n in settled])
    rest = [note for note in rest if note not in settled]
    section("Failed payments of customers without an account executive", [
        f"- **{n['name']}** (${n['arr_usd']:,.0f} a year): {n['note']}" for n in rest if n["risk"] == "payment"])
    section("Good to know, nothing to decide", [
        f"- **{n['name']}** ({n['owner'] or 'no account executive'}): {n['note']}" for n in rest if n["risk"] == "low"])
    section("Tickets whose claims no record confirms", [
        f"- {', '.join(sorted({c['ticket'] for c in n['claims']}))} ({n['name']})"
        for n in notes.values() if n["claims"]])
    return "\n".join(lines).rstrip() + "\n"
