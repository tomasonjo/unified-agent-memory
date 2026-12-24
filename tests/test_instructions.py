"""The text of a task's instructions: lines, citations, edits, and checks."""

from __future__ import annotations

import pytest

import instructions as text_of
import tasks
from conftest import ROOT
from instructions import Edit, Rejected

BUNDLED = tasks.parse_file((ROOT / "plugins" / "renewal-analysis" / "tasks"
                            / "renewal-brief.md").read_text())["instructions"]
TEXT = ("Prepare the brief.\n\n## Steps\n\n"
        "1. Due soon. List the customers whose terms end by the close of\n"
        "   next month. [l3]\n"
        "2. Outreach. Say whom to contact first.\n"
        "3. Write the brief. Reply with a summary.\n\n"
        "## Report\n\n- Name the version.\n- Quote each learning. [l4, l5]\n")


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
    rows = edited(Edit("add", 4, long, [f"l{n}" for n in range(1, 6)])).splitlines()
    assert "   [l1, l2, l3, l4, l5]" in rows


def test_text_after_a_step_joins_it_and_nothing_else_changes():
    after = edited(Edit("add", 4, "Start with the company that pays.", ["l12"]))
    assert "2. Outreach. Say whom to contact first.\n   Start with the company that pays. [l12]\n3." in after
    untouched(TEXT, after)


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
    return Edit(op, line, text, list(sources), "x", "", was)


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


CHECKED = TEXT + ("\n## Before you finish\n\n" + text_of.CHECKS_INTRO
                  + "\n\n- Every term ends next month. [l3]\n- Each quote has an id. [l4]\n")


def test_a_check_joins_the_others_and_leaves_with_its_line():
    more = text_of.compose(CHECKED, [Edit("add", 4, "Start with the payer.", ["l12"], "",
                                          "- The payer comes first.")])
    assert more.text.endswith("has an id. [l4]\n- The payer comes first. [l12]\n")
    assert more.changes[0]["check"] == "The payer comes first. [l12]" and len(more.changes) == 1
    swapped = text_of.compose(CHECKED, [Edit("replace", 3, "Due soon. List them all.", ["l9"], "",
                                             "All are listed.")])
    assert "Every term ends" not in swapped.text
    assert swapped.text.endswith("- Each quote has an id. [l4]\n- All are listed. [l9]\n")
    assert swapped.changes[0]["unchecked"] == ["Every term ends next month. [l3]"]
    # A check that also rests on another line's learning stays.
    assert "Each quote" in text_of.compose(CHECKED, [Edit("remove", 3)]).text


def test_the_last_check_takes_its_heading_along():
    one = text_of.compose(TEXT, [Edit("add", 3, "All of them.", ["l3"], "", "All are listed.")])
    assert "Before you finish" in one.text
    gone = text_of.compose(one.text, [Edit("remove", 3)])
    assert "Before you finish" not in gone.text and text_of.CHECKS_INTRO not in gone.text


def test_five_checks_are_the_limit_and_the_change_itself_stays():
    text, results = TEXT, []
    for n in range(7):
        results.append(text_of.compose(text, [Edit("add", 4, f"Do thing {n}.", ["l12"], "",
                                                   f"Thing {n} is done.")]))
        text = results[-1].text
    assert len(text_of.check_lines(text)) == text_of.MAX_CHECKS and "Do thing 6." in text
    assert "check" in results[4].changes[0] and "check" not in results[5].changes[0]


@pytest.mark.parametrize("text", [TEXT.rstrip(), TEXT.replace("\n", "\r\n")])
def test_checks_keep_the_line_endings(text):
    after = text_of.compose(text, [Edit("add", 4, "x y z.", ["l1"], "", "It is done.")]).text
    assert after.endswith("\n") == text.endswith("\n")
    assert ("\r\n" in text) == (after.count("\n") == after.count("\r\n"))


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
        ("add", "after step 1", None, "Check the payer. [l12]", ["l12"]),
        ("remove", "line 7", "Name the version.", None, [])]
    assert text_of.compare(TEXT, TEXT.replace("\n", "\r\n")) == []
