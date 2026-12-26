"""Semantic checks of a parsed translation unit: the constraints of the C standard (and GCC's own
rules) that a context-free grammar cannot express.

    diagnostics = semantics.check(unit, text=preprocessed_text)

The checks themselves are the `#[check]` function of the grammar (`check_unit` in
grammar/c.polypact), so that every parser generated from it runs the same ones; the generated
module exposes them as polycparser.c.check_translation_unit. This module is the glue that places
their reports in the source files: it maps the lines of the parser's input to the source files
through the linemarkers (or the preprocessor's line map), drops the pedantic reports located in
system headers (linemarker flag 3), as GCC does, and returns them in the order of the source.

Each report has a diagnostic with a code (PC0101, ...) and a name (`duplicate-case`), as listed in
SEMANTICS.md; its level is that of the check function (error, or warning for the results of
constant evaluation), unless levels (polycparser.c.Levels) sets another.
"""

from __future__ import annotations

import re
import typing as t

from . import c, types
from ._safety import AST_DEPTH, recursion_limit
from .c import Level, Levels, TranslationUnit
from .preprocessor import Diagnostic

__all__ = ["check", "levels", "type_levels"]


def check(unit: TranslationUnit, *, text: str = "", filename: str = "<stdin>",
          origin: t.Callable[[int], tuple[str, int]] | None = None, levels: Levels | None = None,
          reports: t.Iterable[c.Report] | None = None, werror: bool = False,
          type_reports: t.Iterable[types.Report] = (), type_levels: t.Mapping[str, str] | None = None,
          excused: t.Collection[tuple[str, c.Loc]] = ()) -> list[Diagnostic]:
    """The diagnostics (errors and warnings) of unit, a translation unit parsed from text.

    text (the parser's input) gives, through its linemarkers, the system headers; origin maps a
    line of text to its source (file, line), as Preprocessed.origin does (by default, from the
    linemarkers in text, or filename and the line). levels sets the level of diagnostics; reports
    are those of the parse, which has run the checks (else they run here); with
    werror, warnings are reported as errors. type_reports: those of polycparser.types to put among them, but for those on a line
    that has another as severe; type_levels: from type_levels. excused: the codes and places (around them) of diagnostics that the types show to be wrong. The diagnostics are in the order of the source."""
    # The check function recurses as deep as the AST, and along lists (GCC's limits tests nest
    # declarators by the thousand, and have 100000 declarations)
    if reports is None:
        with recursion_limit(AST_DEPTH):
            reports = c.check_translation_unit(unit, levels=levels)
    lines = _Lines(text, filename)
    found: list[tuple[int, int, Diagnostic]] = []
    seen: set[tuple[int, int, str, str]] = set()
    for r in reports:
        line, col = r.loc.start.line, r.loc.start.col
        if line == 0:
            continue
        info = c.diagnostic_info(r.diagnostic) if r.diagnostic is not None else None
        if info is not None and info.name.startswith("pedantic-") and lines.in_system_header(line):
            continue
        key = (line, col, str(r.level), r.message)
        if key in seen:
            continue
        seen.add(key)
        file, src_line = origin(line) if origin is not None else lines.origin(line)
        code = info.code if info is not None else None
        if any(code == x and (at.start.line, at.start.col) <= (line, col) <= (at.end.line, at.end.col) for x, at in excused):
            continue
        severity = "error" if werror else str(r.level)
        found.append((line, col, Diagnostic(severity, r.message, file, src_line, col, code)))
    # (A warning of theirs, which know no types, does not hide an error)
    taken = {line: d.severity for line, _, d in sorted(found, key=lambda x: x[2].severity == "error")}
    for x in type_reports:
        line, col = x.loc.start.line, x.loc.start.col
        severity = (type_levels or {}).get(x.code) or ("error" if werror else x.severity)
        if line == 0 or severity == "none" or line in taken and (taken[line] == "error" or severity != "error") or x.severity == "warning" and lines.in_system_header(line):
            continue
        file, src_line = origin(line) if origin is not None else lines.origin(line)
        found.append((line, col, Diagnostic(severity, x.message, file, src_line, col, x.code)))
    found.sort(key=lambda x: (x[0], x[1]))  # stable: the order of the reports at one place
    return [d for _, _, d in found]


#: Warnings in the GNU dialects, errors in the ISO ones
_RELAXED = frozenset(("PC0117", "PC0118", "PC0504", "PC0506", "PC0810", "PC0811"))


def levels(werror: bool | t.Iterable[str] = False, disable: t.Iterable[str] = (), microsoft: bool = False) -> Levels | None:
    """The levels of the diagnostics for these options (None: the defaults).

    werror: names or codes (`duplicate-case`, `PC0901`) of diagnostics to report as errors (a
    `pedantic-...` one then in the GNU dialects too); True (every warning) is check's werror, so
    it needs no levels. disable: names or codes of diagnostics not to report; only warnings (those that
    are errors in the ISO dialects too) and pedantic errors (`pedantic-...`, reported in the ISO dialects only) can be disabled, not the
    errors of C's constraints. Raises ValueError for an unknown name or code, or a diagnostic that
    cannot be disabled. microsoft: what Microsoft's compiler takes is no error."""
    if (werror is True or werror is False) and not disable and not microsoft:
        return None
    lv = Levels()
    if microsoft:
        lv.set("flexible-array-in-union", Level.NONE)
        lv.set("flexible-array-alone", Level.NONE)  # (after a member that is a struct with a name, too)
        lv.set("static-follows-non-static", Level.WARNING)
        lv.set("long-long-long", Level.WARNING)  # `long __int64`
    if werror is not True and werror is not False:
        for name in werror:
            if not lv.set(name, Level.ERROR) and _type_code(name) is None:
                raise ValueError(f"unknown diagnostic: {name}")
    for name in disable:
        info = _info(name)
        code = _type_code(name)
        if code is not None and types.is_warning(code):
            continue
        if info is None and code is None:
            raise ValueError(f"unknown diagnostic: {name}")
        if info is None or not (info.name.startswith("pedantic-") or (info.code or "").startswith("PC09") or info.code in _RELAXED):
            raise ValueError(f"{name} is an error of C's constraints and cannot be disabled")
        lv.set(name, Level.NONE)
    return lv


def type_levels(werror: bool | t.Iterable[str] = False, disable: t.Iterable[str] = ()) -> dict[str, str]:
    """The severities ("error", or "none") that these options, as those of levels, give to codes of polycparser.types."""
    names = [] if werror is True or werror is False else list(werror)
    return {code: severity for severity, some in (("error", names), ("none", disable)) for name in some if (code := _type_code(name)) is not None}


def _type_code(name: str) -> str | None:
    """The code that a name or code is, if it is one of polycparser.types."""
    return next((code for code, n in types.CODES.items() if name in (code, n)), None)


def _info(name: str) -> c.DiagnosticInfo | None:
    for info in c.DIAGNOSTICS:
        if name in (info.code, info.name):
            return info
    return None


# ---------------------------------------------------------------- Lines and system headers

_LINEMARKER = re.compile(r'#\s*(?:line\s+)?([0-9]{1,18})\s+"((?:[^"\\]|\\.)*)"([\s0-9]*)$')


class _Lines:
    """The source (file, line) of each line of a text with linemarkers, and whether it comes from
    a system header."""

    def __init__(self, text: str, filename: str) -> None:
        self.origins: list[tuple[str, int]] = []
        self.system: list[bool] = []
        file, line, system = filename, 1, False
        for ln in text.split("\n"):
            self.origins.append((file, line))
            self.system.append(system)
            m = _LINEMARKER.match(ln.lstrip()) if ln.lstrip().startswith("#") else None
            if m:
                line = int(m.group(1))
                file = m.group(2).replace('\\"', '"').replace("\\\\", "\\")
                system = "3" in m.group(3).split()
            else:
                line += 1

    def origin(self, line: int) -> tuple[str, int]:
        if 1 <= line <= len(self.origins):
            return self.origins[line - 1]
        return self.origins[-1] if self.origins else ("<unknown>", line)

    def in_system_header(self, line: int) -> bool:
        return 1 <= line <= len(self.system) and self.system[line - 1]
