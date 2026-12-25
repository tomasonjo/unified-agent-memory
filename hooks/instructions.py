"""The text of a task's instructions: its lines, its citations, and edits to it.

``hooks/tasks.py`` stores and delivers the instructions, and
``hooks/distill.py`` asks a model how they should change. This module is
what both need from the text itself, with no graph and no model:

- Lines. A line here is what a reader takes as one: a step or a bullet
  with its indented continuation, a heading, or a paragraph. A step that is
  wrapped over three rows of the file is one line, so an edit never leaves
  half of it behind.
- Citations. A line that learnings shaped ends with their display ids in
  square brackets: ``[l12]`` or ``[l12, l15]``.
- The team's rules. What a learning adds goes into one section after the
  last step, not into the step it is about. At the end of a step a correct
  rule was read as part of that step's choice, and runs left customers out.
  The section is known by its first line, word for word (``SECTION``).
- Edits. ``apply`` adds, replaces, and removes lines and leaves every
  other one as it was, byte for byte, line endings included. The one
  exception is the number of a step that follows an added or removed step.
  The section comes with its first rule and goes with its last one.
- The checks an edited text has to pass, whoever wrote it.

The module imports with the standard library alone.
"""

from __future__ import annotations

import re
import textwrap
from dataclasses import dataclass, field
from difflib import SequenceMatcher

MAX_INSTRUCTION_CHARS = 8000
MAX_STEPS = 10
MAX_LINE_CHARS = 900
# A draft adds no rule beyond this. A person works some into the steps then.
MAX_RULES = 8
# The width new text is wrapped to when the instructions are wrapped.
WRAP_WIDTH = 72
REPEATS = 0.9

OPS = ("add", "replace", "remove")

# The line above the team's rules, in the words that were tested.
SECTION = ("Rules the team has added. They hold for the steps above; each changes only what it "
           "says and leaves the rest of the steps as it is:")

_CITATION = re.compile(r"\[\s*#?[lL]\d+(?:\s*,\s*#?[lL]\d+)*\s*\]")
_REF = re.compile(r"[lL]\d+")
_STEP = re.compile(r"(\d{1,3})([.)])([ \t]+)(?=\S)")
_BULLET = re.compile(r"([-*+])([ \t]+)(?=\S)")
_HEADING = re.compile(r"#{1,6}\s")
_FENCE = re.compile(r"\s*(```|~~~)")
_STEP_REFERENCE = re.compile(r"\bsteps?\s+(\d{1,3}(?:(?:\s*(?:,|and|or|to|-|–)\s*)+\d{1,3})*)", re.I)


class Rejected(ValueError):
    """An edit or an edited text that broke a rule. ``code`` names the rule
    for the run record; the message goes back to the model or the person."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


# --- citations ------------------------------------------------------------------


def ref(value) -> str:
    """A learning's display id as stored: ``#l12``, ``[L12]`` and ``l12`` are one."""
    match = _REF.search(str(value or ""))
    return match.group(0).lower() if match else ""


def citations(text: str) -> list[str]:
    """The display ids cited in ``text``, in order, each once."""
    found = [r.lower() for cited in _CITATION.findall(text or "") for r in _REF.findall(cited)]
    return list(dict.fromkeys(found))


def without_citations(text: str) -> str:
    return re.sub(r"[ \t]+([.,;:]?)$", r"\1", _CITATION.sub("", text or "").rstrip(), flags=re.M)


def cite(refs) -> str:
    return f"[{', '.join(refs)}]" if refs else ""


def flat(text: str) -> str:
    return " ".join((text or "").split())


def plain(text: str) -> str:
    """One flat paragraph without its marker and citations."""
    return flat(without_citations(_marker(flat(text))[1]))


# --- lines ------------------------------------------------------------------------


@dataclass
class Line:
    """One step, bullet, heading, or paragraph, with the blank rows before it."""

    kind: str  # step | bullet | heading | text
    rows: list[str]  # the file's own rows, endings included
    before: list[str] = field(default_factory=list)
    number: int = 0  # its position in the text, from 1; 0 for a new line
    ordinal: int | None = None  # a step's own number
    opens: bool = False  # the first line of the team's rules
    team: bool = False  # one of the team's rules

    @property
    def raw(self) -> str:
        return "".join(self.rows)

    @property
    def text(self) -> str:
        return flat(self.raw)

    @property
    def label(self) -> str:
        if self.team:
            return "the team's rules"
        return f"step {self.ordinal}" if self.kind == "step" else f"line {self.number}"

    @property
    def marker(self) -> str:
        match = (_STEP if self.kind == "step" else _BULLET).match(self.rows[0].lstrip(" "))
        return match.group(0) if match and self.kind in ("step", "bullet") else ""

    @property
    def nested(self) -> bool:
        """Holds rows that one paragraph cannot replace: a nested list, a
        second paragraph, or a code block."""
        inner = [row.strip() for row in self.rows[1:]]
        return any(not row or _STEP.match(row) or _BULLET.match(row) or _FENCE.match(row)
                   for row in inner)


def rows_of(text: str) -> list[str]:
    """The rows of ``text`` with their endings. Only a newline ends a row:
    ``str.splitlines`` would also split at characters a step may hold."""
    return re.findall(r"[^\n]*\n|[^\n]+", text)


def parse(text: str) -> tuple[list[Line], list[str]]:
    """The lines of ``text``, and the blank rows after the last one."""
    lines: list[Line] = []
    blank: list[str] = []
    fence = None
    for row in rows_of(text):
        bare = row.strip()
        current = lines[-1] if lines else None
        if fence:
            current.rows.append(row)
            if bare.startswith(fence):
                fence = None
            continue
        if not bare:
            blank.append(row)
            continue
        opens = _FENCE.match(row)
        indented = row[0] in " \t"
        item = current is not None and current.kind in ("step", "bullet")
        step, bullet = _STEP.match(row), _BULLET.match(row)
        kind = ("heading" if _HEADING.match(row) else "step" if step
                else "bullet" if bullet else "text")
        belongs = (indented and item) or (
            kind == "text" and not blank and current is not None and current.kind != "heading"
            and not bare.startswith(SECTION[:24]))
        if belongs:
            current.rows += [*blank, row]
        else:
            if indented and kind == "text":
                inner = row.lstrip()
                step, bullet = _STEP.match(inner), _BULLET.match(inner)
                kind = "step" if step else "bullet" if bullet else "text"
            lines.append(Line(kind, [row], blank, len(lines) + 1,
                              int(step.group(1)) if step else None))
        blank = []
        if opens:
            fence = opens.group(1)
    above = None
    for line in lines:
        line.opens = line.text == SECTION and not any(other.opens for other in lines)
        line.team = line.kind == "bullet" and above is not None and (above.opens or above.team)
        above = line
    return lines, blank


def join(lines: list[Line], tail: list[str]) -> str:
    return "".join("".join(line.before) + line.raw for line in lines) + "".join(tail)


def numbered(text: str) -> str:
    """The instructions as the model reads them: each line after its number."""
    out = []
    for line in parse(text)[0]:
        body = line.raw.rstrip().replace("\r", "") if line.nested else line.text
        out.append(f"{line.number}| {body}")
    return "\n".join(out)


def steps(text: str) -> int:
    return sum(line.kind == "step" for line in parse(text)[0])


def rules(text: str) -> int:
    """How many rules the team's section holds."""
    return sum(line.team for line in parse(text)[0])


# --- edits ------------------------------------------------------------------------


@dataclass
class Edit:
    """One change. ``line`` is the line it replaces or removes, or the one
    it comes after; 0 adds before the first line, and None adds to the
    team's rules, or a step after the last one."""

    op: str
    line: int | None
    text: str = ""
    sources: list[str] = field(default_factory=list)
    why: str = ""
    within: str = ""  # replace or remove only these whole sentences of the line


@dataclass
class Edited:
    text: str
    # op, line, place, was, now, kind, sources, why, and within for a change
    # to sentences of a line
    changes: list[dict]


def _ending(text: str) -> str:
    return "\r\n" if text.count("\r\n") * 2 > text.count("\n") else "\n"


def _marker(text: str) -> tuple[str, str]:
    """The kind of line ``text`` asks to be, and the text without its marker."""
    match = _STEP.match(text)
    if match:
        return "step", text[match.end():]
    match = _BULLET.match(text)
    if match:
        return "bullet", text[match.end():]
    return "text", text


def body(text: str) -> tuple[str, str]:
    """New text as (kind, one flat paragraph without marker or citations)."""
    raw = [row for row in re.split(r"\r?\n", (text or "").strip()) if row.strip()]
    if not raw:
        raise Rejected("no_text", "a change needs its text")
    if any(_STEP.match(r.lstrip()) or _BULLET.match(r.lstrip()) or _HEADING.match(r.lstrip())
           or _FENCE.match(r) for r in raw[1:]) or _HEADING.match(raw[0]) or _FENCE.match(raw[0]):
        raise Rejected("several_lines", "one change holds one step, bullet, or paragraph, "
                                        "and no heading or code block")
    kind, rest = _marker(raw[0])
    rest = flat(without_citations(flat(" ".join([rest, *raw[1:]]))))
    if not rest:
        raise Rejected("no_text", "a change needs its text")
    if len(rest) > MAX_LINE_CHARS:
        raise Rejected("line_too_long", f"one line is at most {MAX_LINE_CHARS} characters")
    return kind, rest


_CITED_AFTER = r"(?:\s*" + _CITATION.pattern + ")?"


def _span(line: Line, words: str) -> tuple[int, int]:
    """Where whole sentences stand in the raw line, with the citation that
    follows them."""
    raw, words = line.raw, flat(without_citations(flat(words)))
    if not words:
        raise Rejected("no_such_words", "was holds no text")
    found = list(re.finditer(r"\s+".join(map(re.escape, words.split())) + _CITED_AFTER, raw))
    if len(found) != 1:
        raise Rejected("no_such_words", f"line {line.number} holds “{words[:80]}” "
                       + ("more than once" if found else "nowhere") + "; copy it word for word")
    start, end = found[0].span()
    rest, before = raw[end:], raw[:start].rstrip()
    row = raw[raw.rfind("\n", 0, start) + 1:start].lstrip()
    opens = (not before or before[-1] in ".!?:]"
             or bool(row) and _mark_of(row) == row)
    next_row = rest.lstrip(" \t")
    closes = (words[-1] in ".!?:" or raw[end - 1] == "]" or not rest.strip()
              or (next_row[:1] in "\r\n" and any(
                  mark.match(next_row.lstrip()) for mark in (_STEP, _BULLET))))
    if not opens or not closes:
        whole = next((s for s in re.split(r"(?<=[.!?:])\s+", flat(without_citations(raw)))
                      if words in s), "")
        raise Rejected("part_of_a_sentence", "was must hold whole sentences of the line"
                       + (f": “{whole}”" if whole else ""))
    return start, end


def replaced(line: Line, within: str = "") -> str:
    """The text an edit takes away: the whole line, or sentences of it."""
    if not within:
        return line.raw
    start, end = _span(line, within)
    return line.raw[start:end]


def covering(line: Line, within: str = "") -> list[str]:
    """The citations that the replaced text rests on: its own, or the next
    ones, which stand behind all the sentences before them."""
    if not within:
        return citations(line.raw)
    start, end = _span(line, within)
    found = _CITATION.search(line.raw, start)
    return citations(found.group(0)) if found else []


def held(line: Line, wrote: set[str]) -> list[str]:
    """The sentences of ``wrote`` that the line still holds."""
    return [s for s in _sentences(line.raw) if s in wrote]


def whole_rule(line: Line, within: str, wrote: set[str]) -> tuple[str, list[str]]:
    """``within`` with the sentences next to it that ``wrote`` holds too,
    and those sentences. One citation stands behind every sentence that a
    learning brought into a line, and they go together."""
    now = _sentences(line.raw)
    named = set(_sentences(within))
    rest = [s for s in now if s in wrote and s not in named]
    if not rest:
        return within, []
    at = [n for n, s in enumerate(now) if s in named or s in rest]
    between = now[at[0]:at[-1] + 1]
    joined = " ".join(between) if len(between) == len(at) else within
    return ("" if len(between) == len(now) else joined), rest


def _mark_of(start: str) -> str:
    """The marker that the start of a row opens with, if it does."""
    found = _STEP.match(start + "x") or _BULLET.match(start + "x")
    return found.group(0) if found else ""


def _rewrite(line: Line, edit: Edit, new: str, width: int | None, eol: str) -> None:
    """Put ``new`` where the sentences stood. Only their rows change."""
    raw = line.raw
    start, end = _span(line, edit.within)
    if not new:
        # A citation that also stands behind the sentence before stays.
        held = [c for c in citations(raw[start:end]) if c not in edit.sources]
        before = raw[:start].rstrip()
        above = before.split("\n")[-1].lstrip() + " "
        if held and before and before[-1] != "]" and _mark_of(above) != above:
            new = cite(held)
    first = raw.rfind("\n", 0, start) + 1
    last = raw.find("\n", end)
    last = len(raw) if last < 0 else last + 1
    row = raw[first:start]
    lead = row[:len(row) - len(row.lstrip(" \t"))]
    lead += _mark_of(row[len(lead):])
    text = flat(f"{raw[first + len(lead):start]} {new} {raw[end:last]}")
    rows = _rows(text, lead, " " * len(lead), width, eol) if text else []
    if rows and not raw[first:last].endswith("\n"):
        rows[-1] = rows[-1].rstrip("\r\n")
    line.rows = rows_of(raw[:first] + "".join(rows) + raw[last:])
    if not line.raw.strip():
        raise Rejected("whole_line", f"nothing would be left of line {line.number}; remove it")


def _rows(text: str, first: str, rest: str, width: int | None, eol: str) -> list[str]:
    if width is None:
        return [first + text + eol]
    # A citation stays on one row, so its spaces do not count as breaks.
    held = _CITATION.sub(lambda m: m.group(0).replace(" ", "\0"), text)
    wrapped = textwrap.wrap(held, width, initial_indent=first, subsequent_indent=rest,
                            break_long_words=False, break_on_hyphens=False)
    return [row.replace("\0", " ") + eol for row in wrapped]


def _above_rules(lines: list[Line]) -> Line | None:
    """The line that the team's rules follow, also when there are none yet:
    the last step with the bullets under it, or the last line of a text
    without steps."""
    at = next((n for n, line in enumerate(lines) if line.opens), None)
    if at is None:
        at = max((n for n, line in enumerate(lines) if line.kind == "step"), default=len(lines) - 1)
        at += 1
        while at < len(lines) and lines[at].kind == "bullet":
            at += 1
    return lines[at - 1] if at else None


def _place(op: str, at: Line | None, kind: str = "", within: str = "") -> str:
    """Where a change goes, as the person who decides reads it."""
    if op == "add":
        return ("a step " if kind == "step" else "") + (f"after {at.label}" if at else "at the start")
    if at.team:
        return ("from " if op == "remove" else "in ") + at.label
    return ("in " if within else "") + at.label


TO_RULES = "to the team's rules"


def apply(text: str, edits: list[Edit]) -> Edited:
    """``text`` with ``edits`` made, and each change as a reader sees it."""
    lines, tail = parse(text)
    eol = _ending(text)
    longest = max((len(row.rstrip("\r\n")) for row in rows_of(text)), default=0)
    width = None if longest > 100 else max(WRAP_WIDTH, longest)
    by_number = {line.number: line for line in lines}
    opening = next((line for line in lines if line.opens), None)
    team = [line for line in lines if line.team]
    above = _above_rules(lines)
    after: dict[int, list[Line]] = {}
    added: list[Line] = []  # to the team's rules
    gone: set[int] = set()
    partly: set[int] = set()
    swapped: dict[int, list[str]] = {}
    changes, cut = [], []
    for edit in edits:
        at = by_number.get(edit.line)
        if edit.op not in OPS:
            raise Rejected("op", f"op must be one of {', '.join(OPS)}")
        if at is None and not (edit.op == "add" and edit.line in (0, None)):
            raise Rejected("no_such_line", f"there is no line {edit.line}")
        shown = {"op": edit.op, "line": edit.line, "place": None, "was": None, "now": None,
                 "kind": None, "sources": list(edit.sources), "why": flat(edit.why)}
        changes.append(shown)
        if edit.op == "add":
            kind, new = body(edit.text)
            shown["now"], shown["kind"] = f"{new} {cite(edit.sources)}".rstrip(), kind
            rule = edit.line is None and kind != "step"
            if kind == "step" and (edit.line is None or at and (at.opens or at.team)):
                at = above
                shown["line"] = at.number if at else 0
            shown["place"] = TO_RULES if rule else _place("add", at, kind)
            mark = "0. " if kind == "step" else "- " if rule or kind == "bullet" else ""
            line = Line("bullet" if rule else kind,
                        _rows(shown["now"], mark, " " * len(mark), width, eol), team=rule)
            (added if rule else after.setdefault(shown["line"], [])).append(line)
            continue
        if edit.line in gone or edit.line in swapped or edit.line in partly and not edit.within:
            raise Rejected("edited_twice", f"line {edit.line} is changed twice")
        shown["place"] = _place(edit.op, at, within=edit.within)
        shown["was"] = flat(replaced(at, edit.within)) if edit.within else _marker(at.text)[1]
        if edit.op == "replace":
            kind, new = body(edit.text)
            shown["kind"] = "text" if edit.within else kind
            shown["now"] = f"{new} {cite(edit.sources)}".rstrip()
        if edit.within:
            shown["within"] = edit.within
            _rewrite(at, edit, shown["now"] or "", width, eol)
            partly.add(edit.line)
            if edit.op == "remove":
                cut.append((shown, at))
        elif edit.op == "remove":
            gone.add(edit.line)
        else:
            if at.nested:
                raise Rejected("nested", f"line {edit.line} holds nested lines and cannot be "
                                         "replaced as one; name the sentences in \"was\"")
            indent = at.rows[0][: len(at.rows[0]) - len(at.rows[0].lstrip(" "))]
            mark = indent + at.marker
            swapped[edit.line] = _rows(shown["now"], mark, " " * len(mark), width, eol)
    if added:
        if opening is None:
            added.insert(0, Line("text", _rows(SECTION, "", "", width, eol)))
        last = team[-1] if team else opening or above
        after.setdefault(last.number if last else 0, []).extend(added)
    elif team and gone.issuperset(line.number for line in team):
        gone.add(opening.number)

    for shown, at in cut:
        shown["stays"] = plain(at.raw)
    out: list[Line] = []

    def close(row_list: list[str]) -> list[str]:
        """The rows with a last row that ends, so another can follow."""
        if row_list and not row_list[-1].endswith("\n"):
            return [*row_list[:-1], row_list[-1] + eol]
        return row_list

    def place(new: list[Line], previous: Line | None, following: Line | None) -> None:
        """Put new lines after ``previous``: an item joins its list with the
        list's own spacing, and anything else stands between blank rows."""
        def same(a: Line | None, b: Line | None) -> bool:
            return a is not None and b is not None and a.kind == b.kind != "text"

        starts = bool(new) and same(new[-1], following) and not same(previous, new[0])
        for line in new:
            loose = same(line, following) and following.before and not starts
            line.before = [eol] if previous is not None and not line.team and (
                loose or not same(previous, line)) else []
            if previous is not None:
                previous.rows = close(previous.rows)
            out.append(line)
            previous = line
        if starts:
            following.before = []
        elif new and following is not None and not following.before and not same(
                new[-1], following):
            following.before = [eol]

    place(after.get(0, []), None, lines[0] if lines else None)
    for index, line in enumerate(lines):
        following = lines[index + 1] if index + 1 < len(lines) else None
        ended = line.raw.endswith("\n")
        if line.number in swapped:
            line.rows = swapped[line.number]
            if not ended:
                line.rows[-1] = line.rows[-1].rstrip("\r\n")
        out.append(line)
        place(after.get(line.number, []), line, following)
    whole_end = text.endswith("\n")
    for index, line in enumerate(out[:-1]):
        # The blank rows above a removed line go to the line that moves up.
        if line.number in gone:
            out[index + 1].before = line.before or (out[index + 1].before if index else [])
    kept = _renumber(out, gone)
    result = join(kept, tail)
    if not whole_end:
        result = result.rstrip("\r\n")
    return Edited(result, changes)


def _renumber(lines: list[Line], gone: set[int]) -> list[Line]:
    """Number new steps, and shift the ones after them. A step's own text
    is not touched. A text whose steps all carry the same number, as
    Markdown allows, keeps that style."""
    originals = [line.ordinal for line in lines if line.kind == "step" and line.number]
    lazy = len(originals) > 1 and len(set(originals)) == 1
    kept, moved = [], {}
    given = last = None  # the number given last, and the original one behind it
    delimiter = next((line.marker.strip()[-1] for line in lines
                      if line.kind == "step" and line.number), ".")
    for index, line in enumerate(lines):
        if line.kind != "step":
            if line.kind == "heading":
                given = last = None
            if line.number not in gone:
                kept.append(line)
            continue
        if line.number in gone:
            given, last = (line.ordinal - 1 if given is None else given), line.ordinal
            continue
        if lazy:
            number = originals[0]
        elif line.number:
            follows = last is not None and line.ordinal == last + 1
            number = given + 1 if follows else line.ordinal
            last = line.ordinal
        elif given is None:
            upcoming = next((l for l in lines[index + 1:]
                             if l.kind == "heading" or (l.kind == "step" and l.number)), None)
            number = upcoming.ordinal if upcoming and upcoming.kind == "step" else 1
            last = number - 1
        else:
            number = given + 1
        given = number
        if line.number and number != line.ordinal:
            moved[line.ordinal] = number
            line.rows[0] = re.sub(r"\d+", str(number), line.rows[0], count=1)
        elif not line.number:
            mark = f"{number}{delimiter} "
            rest = " " * len(mark)
            line.rows = [mark + line.rows[0][3:]] + [rest + row[3:] for row in line.rows[1:]]
            line.ordinal = number
        kept.append(line)
    if moved:
        for line in kept:
            for match in _STEP_REFERENCE.finditer(line.text):
                hit = [n for n in re.findall(r"\d+", match.group(1)) if int(n) in moved]
                if hit:
                    raise Rejected(
                        "step_reference",
                        f"the text refers to “{match.group(0)}”, whose number would change. Add "
                        "the line under a step, or as the last step")
    return kept


def kind_of(text: str) -> str:
    """The kind of line that new text asks to be: step, bullet, or text."""
    return _marker((text or "").lstrip())[0]


def compare(before: str, after: str) -> list[dict]:
    """The changes between two texts, line by line, for a text that did not
    come from edits. A step that only got another number did not change. The
    team's rules are compared on their own, and their first line goes
    without saying."""
    changes = []

    def shown(op: str, at: Line | None, was: str | None, now: Line | None = None,
              place: str | None = None) -> None:
        text = _marker(now.text)[1] if now else None
        changes.append({"op": op, "line": None if place else at.number if at else 0,
                        "place": place or _place(op, at, now.kind if now else ""), "was": was,
                        "now": text, "kind": now.kind if now and op == "add" else None,
                        "sources": citations(text or was or ""), "why": ""})

    for team in (False, True):
        old, new = ([line for line in parse(text)[0] if line.team is team and not line.opens]
                    for text in (before, after))
        a, b = ([(line.kind, _marker(line.text)[1]) for line in side] for side in (old, new))
        for op, i, j, k, l in SequenceMatcher(None, a, b, autojunk=False).get_opcodes():
            if op == "equal":
                continue
            pairs = min(j - i, l - k)
            for n in range(pairs):
                shown("replace", old[i + n], a[i + n][1], new[k + n])
            for n in range(i + pairs, j):
                shown("remove", old[n], a[n][1])
            for line in new[k + pairs:l]:
                shown("add", old[j - 1] if j else None, None, line, TO_RULES if team else None)
    return changes


def names_a_step(text: str, was: str = "") -> bool:
    """Whether ``text`` points at a step by its number, which edits move,
    and the text it replaces did not."""
    def named(value: str) -> set[str]:
        return {flat(m.group(0)).lower() for m in _STEP_REFERENCE.finditer(value or "")}

    return bool(named(text) - named(was))


# --- checks -----------------------------------------------------------------------


def check(text: str, before: str = "") -> None:
    """The limits every version keeps. A text that was over the step limit
    already may stay there, but not grow."""
    if not text.strip():
        raise Rejected("empty", "the instructions would be empty")
    if len(text) > MAX_INSTRUCTION_CHARS:
        raise Rejected("too_long", f"the instructions would have {len(text)} characters; "
                                   f"the limit is {MAX_INSTRUCTION_CHARS}")
    count = steps(text)
    if count > max(MAX_STEPS, steps(before)):
        raise Rejected("too_many_steps", f"the instructions would have {count} steps; the "
                                         f"limit is {MAX_STEPS}")


def repeats(text: str, instructions: str, replaces: int | None = None) -> Line | None:
    """The line of ``instructions`` that ``text`` says again, if one does.
    ``replaces`` is the line it takes the place of, which it may resemble."""
    def words(value: str) -> str:
        return " ".join(re.findall(r"[a-z0-9]+", without_citations(value).lower()))

    wanted = words(text)
    for line in parse(instructions)[0]:
        if line.number == replaces:
            continue
        held = words(_marker(line.text)[1])
        if held and (wanted == held or f" {wanted} " in f" {held} "
                     or SequenceMatcher(None, wanted, held).ratio() >= REPEATS):
            return line
    return None


_NUMBER = re.compile(r"\d+(?:[.,:/-]\d+)*")
_CODE = re.compile(r"`([^`]+)`")
_ADDRESS = re.compile(r"https?://\S+|\b[\w.+-]+@[\w-]+\.[\w.]+")
_WORD = re.compile(r"[^\W\d_][\w’'&-]*")


def addresses(text: str) -> list[str]:
    return [found.rstrip(".,;:)") for found in _ADDRESS.findall(text)]


def in_place(text: str, was: str, now: str) -> str:
    """A person's wording for a change from ``was`` to ``now``. A draft
    shows only the sentences that differ, so the words take their place, and
    the sentences around them stay unless the person wrote those too."""
    a, b = _sentences(was), _sentences(now)
    start = end = 0
    while start < min(len(a), len(b)) and a[start] == b[start]:
        start += 1
    while end < min(len(a), len(b)) - start and a[-1 - end] == b[-1 - end]:
        end += 1
    around = b[:start], b[len(b) - end:]
    if not (start or end) or set(_sentences(text)) & {*around[0], *around[1]}:
        return text
    return " ".join([*around[0], body(text)[1], *around[1]])


def differing(was: str, now: str) -> tuple[str, str]:
    """The sentences of two versions of a line that differ, with "…" for the
    ones before and after them that are the same."""
    marks = cite(citations(now))
    a, b = (re.split(r"(?<=[.!?:])\s+", without_citations(flat(t))) for t in (was, now))
    if a == b:
        return was, now
    start = 0
    while start < min(len(a), len(b)) and a[start] == b[start]:
        start += 1
    end = 0
    while end < min(len(a), len(b)) - start and a[-1 - end] == b[-1 - end]:
        end += 1

    def shown(parts: list[str]) -> str:
        middle = " ".join(parts[start:len(parts) - end])
        return " ".join(filter(None, ("…" if start else "", middle, "…" if end else "")))

    return shown(a), " ".join(filter(None, (shown(b), marks)))


def _sentences(text: str) -> list[str]:
    found = re.split(r"(?<=[.!?:])\s+", plain(text))
    return [flat(_CITATION.sub("", s)) for s in found if flat(_CITATION.sub("", s))]


def lost(was: str, now: str) -> list[str]:
    """The sentences of ``was`` that ``now`` does not hold word for word."""
    a, b = (re.split(r"(?<=[.!?:])\s+", without_citations(flat(t))) for t in (was, now))
    return [sentence for sentence in a if sentence and sentence not in b]


def brought(change: dict) -> set[str]:
    """The sentences that a published change put into the instructions."""
    before = _sentences(change.get("was") or "")
    return {s for s in _sentences(change.get("now") or "") if s not in before}


def unsupported(text: str, basis: list[str]) -> list[str]:
    """What ``text`` states that nothing in ``basis`` does, as far as code
    can see: numbers, names, code, and addresses. A wrong claim in plain
    words passes; the person who decides reads those."""
    source = flat(" ".join(basis))
    low = source.lower()
    numbers = set(_NUMBER.findall(source))
    known = {word.lower().rstrip("’'") for word in _WORD.findall(source)}
    known |= {word[:-2] for word in known if word.endswith(("'s", "’s"))}
    clean = without_citations(text)
    found = [a for a in _ADDRESS.findall(clean) if a.rstrip(".,;)").lower() not in low]
    found += [c for c in _CODE.findall(clean) if c.lower() not in low]
    rest = _CODE.sub(" ", _ADDRESS.sub(" ", clean))
    found += [n for n in _NUMBER.findall(rest) if n not in numbers]
    for match in _WORD.finditer(rest):
        word = match.group(0)
        lead = rest[: match.start()].rstrip(" \"'“‘(")
        if not word[0].isupper() or not lead or lead[-1] in ".!?:;":
            continue
        bare = re.sub(r"[’']s?$", "", word.lower())
        if bare not in known and bare != "i":
            found.append(word)
    return list(dict.fromkeys(found))
