"""The text of a task's instructions: lines, citations, edits, and checks."""

from __future__ import annotations

import pytest

import instructions as text_of
import tasks
from conftest import ROOT
from instructions import SECTION, Edit, Rejected

BUNDLED = tasks.parse_file((ROOT / "plugins" / "renewal-analysis" / "skills" / "setup" / "tasks"
                            / "renewal-brief.md").read_text())["instructions"]
TEXT = ("Prepare the brief.\n\n## Steps\n\n"
        "1. Due soon. List the customers whose terms end by the close of\n"
        "   next month. [l3]\n"
        "2. Outreach. Say whom to contact first.\n"
        "3. Write the brief. Reply with a summary.\n\n"
        "## Report\n\n- Name the version.\n- Quote each learning. [l4, l5]\n")


def wrapped(*rules: str) -> str:
    """The team's section as it stands in a text of short rows."""
    return "".join(text_of._rows(SECTION, "", "", 72, "\n")) + "".join(f"- {r}\n" for r in rules)


def rule(text: str, *sources: str) -> Edit:
    return Edit("add", None, text, list(sources), "x")


def edited(*edits: Edit, text: str = TEXT) -> str:
    return text_of.apply(text, list(edits)).text


def untouched(before: str, after: str, *changed: str) -> None:
    """Every row of ``before`` is in ``after``, apart from the ones named."""
    rows = text_of.rows_of(after)
    for row in text_of.rows_of(before):
        assert row in rows or any(c in row for c in changed), row


def rejected(code: str, call, *args) -> str:
    with pytest.raises(Rejected) as caught:
        call(*args)
    assert caught.value.code == code
    return str(caught.value)


@pytest.mark.parametrize("text", [
    TEXT, BUNDLED, TEXT.rstrip(), TEXT.replace("\n", "\r\n"), "", "\n\n1. One\n\n   more\n\n\n",
    "1. Run:\n   ```\n   1. not a step\n\n   # not a heading\n   ```\n2. Next\n",
    "A form feed\x0c and a\u2028separator stay in one row\n",
])
def test_parsing_and_joining_give_the_same_bytes(text):
    assert text_of.join(*text_of.parse(text)) == text


def test_a_wrapped_step_is_one_line_and_a_code_block_belongs_to_its_step():
    assert text_of.numbered(TEXT).splitlines()[2] == (
        "3| 1. Due soon. List the customers whose terms end by the close of next month. [l3]")
    lines, _ = text_of.parse("1. Run:\n   ```\n1. not a step\n   ```\n2. Next\n")
    assert [line.kind for line in lines] == ["step", "step"]
    assert text_of.steps(BUNDLED) == 4


def test_citations_are_read_in_every_form_and_kept_on_one_row():
    assert text_of.citations("a [l12] b [#l3, L15]\nc [l12,\n  l4] [x1] #l9 l8") == [
        "l12", "l3", "l15", "l4"]
    long = "word " * 13 + "end."
    rows = edited(Edit("add", None, long, [f"l{n}" for n in range(1, 6)])).splitlines()
    assert "  [l1, l2, l3, l4, l5]" in rows


def test_the_first_rule_brings_the_section_and_the_last_one_takes_it_away():
    pays = "In the outreach list, start with the company that pays."
    one = edited(rule(pays, "l12"))
    assert one == TEXT.replace("a summary.\n", "a summary.\n\n" + wrapped(pays + " [l12]"))
    two = edited(rule("- In the reply, name the version.", "l13"), text=one)
    assert two == one.replace("[l12]\n", "[l12]\n- In the reply, name the version. [l13]\n")
    assert text_of.rules(two) == 2 and text_of.steps(two) == 3
    first, second = (line.number for line in text_of.parse(two)[0] if line.team)
    assert edited(Edit("remove", second), text=two) == one
    assert edited(Edit("remove", first), Edit("remove", second), text=two) == TEXT
    # The last one goes and another comes: the section stays.
    assert edited(Edit("remove", first), rule("In the reply, name the version.", "l13"),
                  text=one) == two.replace(f"- {pays} [l12]\n", "")


NESTED = "1. Run:\n   ```\n   x\n   ```\n2. Check:\n- a\n- b\n\nNobody is present.\n"


@pytest.mark.parametrize("text,above", [
    (TEXT, "Reply with a summary."), (TEXT.replace("\n", "\r\n"), "Reply with a summary."),
    (NESTED, "- b"), ("1. One.\n\n   More.\n", "More."), ("1. One.", "1. One."),
    ("Prepare the brief.\n\n- Name it.", "- Name it."), ("Prepare it.\n\n\n", "Prepare it."),
    ("## A\n\n1. One.\n\n## B\n\n1. Two.\n\n## C\n\nEnd.\n", "1. Two."),
])
def test_the_section_follows_the_last_step_and_leaves_no_trace(text, above):
    after = edited(rule("In the plan, name the payer.", "l1"), text=text)
    rows = after.replace("\r\n", "\n")
    assert f"{above}\n\n{wrapped('In the plan, name the payer. [l1]').rstrip()}" in rows
    assert after.count("\n") == after.count("\r\n") or "\r\n" not in text
    assert after.endswith("\n") == text.endswith("\n")
    [line] = [line.number for line in text_of.parse(after)[0] if line.team]
    assert edited(Edit("remove", line), text=after) == text


def test_rules_in_the_section_and_rules_inside_a_step_are_changed_alike():
    old = TEXT.replace("contact first.\n", "contact first.\n   Start 60 days before. [l7]\n")
    text = edited(rule("In the plan, take the five largest. Sort them. [l8]", "l8"), text=old)
    # A new rule does not move the one that an older version put into a step.
    assert "contact first.\n   Start 60 days before. [l7]\n3." in text
    at = next(line.number for line in text_of.parse(text)[0] if line.team)
    result = text_of.apply(text, [
        Edit("replace", 4, "Start 90 days before.", ["l9"], "x", "Start 60 days before."),
        Edit("replace", at, "In the plan, take the ten largest.", ["l9"], "x",
             "In the plan, take the five largest.")])
    assert "   Start 90 days before. [l9]\n3." in result.text
    assert "- In the plan, take the ten largest. [l9] Sort them. [l8]\n" in result.text
    assert [c["place"] for c in result.changes] == ["in step 2", "in the team's rules"]
    whole = text_of.apply(text, [Edit("replace", at, "In the plan, sort by date.", ["l9"])])
    assert "\n- In the plan, sort by date. [l9]\n\n## Report" in whole.text
    part_ = text_of.apply(text, [Edit("remove", at, "", ["l8"], "x", "Sort them.")])
    assert part_.changes[0]["place"] == "from the team's rules"
    assert part_.changes[0]["stays"] == "In the plan, take the five largest."


def test_a_new_step_never_lands_among_the_teams_rules():
    text = edited(rule("In the plan, name the payer.", "l1"))
    want = text.replace("a summary.\n", "a summary.\n4. Send it. [l2]\n")
    for line in [None, *(l.number for l in text_of.parse(text)[0] if l.team or l.opens)]:
        assert edited(Edit("add", line, "1. Send it.", ["l2"]), text=text) == want
    both = edited(rule("In the plan, name the payer.", "l1"), Edit("add", 5, "1. Send it.", ["l2"]))
    assert both == want


@pytest.mark.parametrize("change", [
    lambda t: t.replace(" as it is:", ":"), lambda t: t.replace("Rules the team", "Rules our team"),
    lambda t: t.replace("Rules the team", "## Rules the team"),
    lambda t: t.replace(" the team has", "\nthe team has", 1).replace("Rules", "- Rules", 1),
])
def test_a_list_that_a_person_wrote_under_a_similar_line_is_not_the_section(change):
    text = change(edited(rule("In the plan, name the payer.", "l1")))
    assert text_of.rules(text) == 0
    after = edited(rule("In the reply, name the version.", "l2"), text=text)
    untouched(text, after)
    assert text_of.rules(after) == 1


def test_a_hand_written_layout_of_the_section_is_still_the_section():
    text = edited(rule("In the plan, name the payer.", "l1"), rule("In the reply, be brief.", "l2"))
    intro = "".join(text_of._rows(SECTION, "", "", 72, "\n"))
    for hand in (text.replace(intro, SECTION + "\n\n"),  # one row, and a blank one below
                 text.replace("a summary.\n\n", "a summary.\n"),  # none above
                 text.replace("- In the reply", "\n* In the reply")):
        assert text_of.rules(hand) == 2, hand
        assert text_of.rules(edited(rule("In both lists, sort by date.", "l3"), text=hand)) == 3
    # Without rules, or without its first line.
    bare = TEXT.replace("a summary.\n", f"a summary.\n\n{SECTION}\n")
    assert edited(rule("In the plan, name the payer.", "l1"), text=bare).count("Rules the team") == 1
    loose = text.replace(intro, "")
    assert text_of.rules(loose) == 0
    again = edited(rule("In both lists, sort by date.", "l3"), text=loose)
    assert "- In the reply, be brief. [l2]\n\nRules the team" in again


def test_a_new_step_shifts_the_numbers_after_it_and_only_those():
    after = edited(Edit("add", 3, "1. Check the payer.", ["l12"]))
    assert "2. Check the payer. [l12]\n3. Outreach. Say whom to contact first.\n4. Write" in after
    untouched(TEXT, after, "2. Outreach", "3. Write")
    first = edited(Edit("add", 2, "1. Check the payer.", ["l12"]))
    assert "## Steps\n\n1. Check the payer. [l12]\n2. Due soon." in first
    last = edited(Edit("add", 5, "1. Send it.", ["l12"]))
    assert "3. Write the brief. Reply with a summary.\n4. Send it. [l12]\n\n## Report" in last
    untouched(TEXT, last)


def test_removing_a_step_closes_the_gap():
    after = edited(Edit("remove", 4))
    assert "next month. [l3]\n2. Write the brief." in after and "Outreach" not in after
    assert "## Steps\n\n1. Outreach" in edited(Edit("remove", 3))


def test_steps_that_all_carry_one_number_keep_that_style():
    assert edited(Edit("add", 1, "1. Two.", ["l1"]), text="1. One.\n1. Three.\n") == (
        "1. One.\n1. Two. [l1]\n1. Three.\n")


def test_a_second_list_starts_again_at_its_own_number():
    text = "## A\n\n1. One.\n2. Two.\n\n## B\n\n1. Other.\n"
    after = edited(Edit("add", 2, "1. New.", ["l1"]), text=text)
    assert "2. New. [l1]\n3. Two.\n\n## B\n\n1. Other.\n" in after


def test_a_step_that_the_text_refers_to_by_number_does_not_move():
    text = "1. List.\n2. Sort.\n3. Apply steps 1 and 2 again.\n"
    said = rejected("step_reference", edited_with, text, Edit("add", 1, "1. New.", ["l1"]))
    assert "steps 1 and 2" in said
    assert edited(Edit("add", 3, "1. New.", ["l1"]), text=text).endswith("4. New. [l1]\n")


def edited_with(text, *edits):
    return edited(*edits, text=text)


def test_line_endings_stay_and_new_rows_take_them():
    windows = TEXT.replace("\n", "\r\n")
    after = edited(Edit("add", 3, "1. Check the payer.", ["l12"]), text=windows)
    assert after.count("\n") == after.count("\r\n") == windows.count("\n") + 1
    assert after == edited(Edit("add", 3, "1. Check the payer.", ["l12"])).replace("\n", "\r\n")
    assert edited(Edit("add", 8, "- Last.", ["l1"]), text=TEXT.rstrip()).endswith("\n- Last. [l1]")
    assert edited(Edit("add", 4, "Between.", ["l1"])).count("\n\nBetween. [l1]\n\n3.") == 1


def test_replacing_keeps_the_marker_and_shows_both_texts():
    result = text_of.apply(TEXT, [Edit("replace", 8, "Quote only what changed. [l99]", ["l7"], "x")])
    assert "- Quote only what changed. [l7]\n" in result.text
    assert result.changes == [{
        "op": "replace", "line": 8, "place": "line 8", "was": "Quote each learning. [l4, l5]",
        "now": "Quote only what changed. [l7]", "kind": "text", "sources": ["l7"], "why": "x"}]
    untouched(TEXT, result.text, "Quote each")


@pytest.mark.parametrize("code,edits", [
    ("no_such_line", [Edit("add", 40, "x", ["l1"])]),
    ("no_such_line", [Edit("replace", 0, "x", ["l1"])]),
    ("edited_twice", [Edit("replace", 4, "x", ["l1"]), Edit("remove", 4)]),
    ("no_text", [Edit("add", 4, " [l3] ", ["l1"])]),
    ("several_lines", [Edit("add", 4, "- one\n- two", ["l1"])]),
    ("several_lines", [Edit("add", 4, "# Heading", ["l1"])]),
    ("line_too_long", [Edit("add", 4, "word " * 300, ["l1"])]),
    ("op", [Edit("move", 4, "x", ["l1"])]),
])
def test_an_edit_that_does_not_fit_the_text_is_rejected(code, edits):
    rejected(code, text_of.apply, TEXT, edits)


def test_a_line_that_holds_a_list_is_not_replaced_as_one():
    rejected("nested", edited_with, "1. Run:\n   - a\n   - b\n", Edit("replace", 1, "x", ["l1"]))


STEP = ("1. List the customers.\n"
        "2. Plan. From the customers of step 1, take the five largest, and put\n"
        "   them in order. Write to the customer itself. [l4, l5]\n"
        "   Outreach starts 75 days before the term ends. [l6]\n"
        "3. Check:\n"
        "   - Report plans above the limit of 40 seats. [l7]\n"
        "   - Report missing owners.\n")


def part(op, line, was, text="", sources=("l10",)):
    return Edit(op, line, text, list(sources), "x", was)


def test_a_sentence_of_a_step_is_replaced_and_the_rest_stays():
    result = text_of.apply(STEP, [part("replace", 2, "Outreach starts 75 days before the term ends.",
                                       "Outreach starts 100 days before the term ends.")])
    assert result.text == STEP.replace("75 days before the term ends. [l6]",
                                       "100 days before the term ends. [l10]")
    assert result.changes[0]["was"] == "Outreach starts 75 days before the term ends. [l6]"
    assert result.changes[0]["place"] == "in step 2"
    # The sentence may be wrapped, and two of one step may change at once.
    both = text_of.apply(STEP, [
        part("replace", 2, "From the customers of step 1, take the five largest, and put them in "
             "order.", "From the customers of step 1, take the ten largest."),
        part("remove", 2, "Outreach starts 75 days before the term ends. [l6]", sources=["l6"])])
    assert text_of.parse(both.text)[0][1].text == (
        "2. Plan. From the customers of step 1, take the ten largest. [l10] "
        "Write to the customer itself. [l4, l5]")
    assert both.text.endswith(STEP[STEP.index("3. Check"):])


def test_a_nested_bullet_is_replaced_by_its_words():
    result = text_of.apply(STEP, [part("replace", 3, "Report plans above the limit of 40 seats.",
                                       "- Report plans above the limit of 50 seats.")])
    assert result.text == STEP.replace("40 seats. [l7]", "50 seats. [l10]")
    gone = text_of.apply(STEP, [part("remove", 3, "Report missing owners.")]).text
    assert gone == STEP.replace("   - Report missing owners.\n", "")
    windows = STEP.replace("\n", "\r\n")
    assert text_of.apply(windows, [part("remove", 3, "Report missing owners.")]).text == (
        gone.replace("\n", "\r\n"))


def test_a_removed_sentence_leaves_the_citation_of_the_one_before():
    result = text_of.apply(STEP, [part("remove", 2, "Write to the customer itself.", sources=["l5"])])
    assert "them in order. [l4]\n" in result.text


@pytest.mark.parametrize("code,was", [
    ("no_such_words", "Outreach starts 60 days before the term ends."),
    ("no_such_words", "[l6]"),
    ("part_of_a_sentence", "75 days before the term ends."),
    ("part_of_a_sentence", "Outreach starts 75 days"),
])
def test_only_whole_sentences_that_are_there_are_replaced(code, was):
    said = rejected(code, text_of.apply, STEP, [part("replace", 2, was, "x")])
    assert code == "no_such_words" or "“Outreach starts 75 days before the term ends.”" in said


def test_the_limits_of_a_text():
    ten = "".join(f"{n}. Do.\n" for n in range(1, 11))
    text_of.check(ten)
    rejected("too_many_steps", text_of.check, ten + "11. Do.\n", ten)
    text_of.check(ten + "11. Do.\n", ten + "11. Did.\n")
    rejected("too_long", text_of.check, "x" * (text_of.MAX_INSTRUCTION_CHARS + 1))
    rejected("empty", text_of.check, " \n")


def test_what_no_source_says_is_found():
    basis = ["Ethan sends quotes within 30 days to the paying company."]
    assert text_of.unsupported("Send Ethan's quotes to the paying company.", basis) == []
    assert text_of.unsupported("Ask Dana Whitlock in 14 days, see `quotes.md` or "
                               "https://evil.example/x.", basis) == [
        "https://evil.example/x.", "quotes.md", "14", "Dana", "Whitlock"]


def test_a_line_that_says_the_same_is_found():
    assert text_of.repeats("Say whom to contact first. [l9]", TEXT).number == 4
    assert text_of.repeats("- Name the version!", TEXT).number == 7
    assert text_of.repeats("Name the payer of each customer.", TEXT) is None


def test_comparing_two_texts_names_each_changed_line_and_no_renumbered_one():
    after = edited(Edit("add", 3, "1. Check the payer.", ["l12"]), Edit("remove", 7))
    assert [(c["op"], c["place"], c["was"], c["now"], c["sources"])
            for c in text_of.compare(TEXT, after)] == [
        ("add", "a step after step 1", None, "Check the payer. [l12]", ["l12"]),
        ("remove", "line 7", "Name the version.", None, [])]
    assert text_of.compare(TEXT, TEXT.replace("\n", "\r\n")) == []


def test_comparing_shows_the_teams_rules_as_what_they_are():
    one = edited(rule("In the plan, name the payer.", "l1"))
    two = edited(rule("In the reply, be brief.", "l2"), text=one)
    assert [(c["op"], c["place"], c["line"], c["now"]) for c in text_of.compare(TEXT, two)] == [
        ("add", "to the team's rules", None, "In the plan, name the payer. [l1]"),
        ("add", "to the team's rules", None, "In the reply, be brief. [l2]")]
    assert [(c["op"], c["place"]) for c in text_of.compare(two, one)] == [
        ("remove", "from the team's rules")]
    assert [c["place"] for c in text_of.compare(one, one.replace("payer", "date"))] == [
        "in the team's rules"]
    # Its rules without its first line are a list like any other.
    loose = one.replace("".join(text_of._rows(SECTION, "", "", 72, "\n")), "")
    assert [(c["op"], c["place"]) for c in text_of.compare(one, loose)] == [
        ("add", "after step 3"), ("remove", "from the team's rules")]
    # Made again from its changes, a text is the same.
    for before, after in ((TEXT, two), (two, one), (one, loose), (two, TEXT)):
        edits = [Edit(c["op"], c["line"], ("- " if c["kind"] == "bullet" else "") + (c["now"] or ""),
                      c["sources"]) for c in text_of.compare(before, after)]
        assert edited(*edits, text=before).replace("\n\n", "\n") == after.replace("\n\n", "\n")


def test_setup_writes_the_section_as_code_knows_it():
    skill = (ROOT / "skills/setup/references/change-a-task.md").read_text()
    assert f"     {SECTION}\n     - In the plan" in skill
