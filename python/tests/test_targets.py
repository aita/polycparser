"""Tests of polycparser.targets: the types, layouts and predefined macros of each target.

    POLYCPARSER_CLANG=clang python3 test_targets.py   # also check TYPES and LAYOUTS with Clang
"""

from __future__ import annotations

import dataclasses
import os
import subprocess
import typing as t

import polycparser
from polycparser import targets, types
from polycparser.targets import AARCH64_LINUX, AARCH64_MACOS, TARGETS, WASM32, X86_64_LINUX, X86_64_WINDOWS

ORDER = (X86_64_LINUX, AARCH64_LINUX, AARCH64_MACOS, WASM32, X86_64_WINDOWS)
TRIPLES = {"x86_64-linux": "x86_64-linux-gnu", "aarch64-linux": "aarch64-linux-gnu", "aarch64-macos": "arm64-apple-macos14",
           "wasm32": "wasm32-unknown-unknown", "x86_64-windows": "x86_64-pc-windows-msvc"}


def values(source: str, exprs: t.Sequence[str], target: targets.Target | None) -> list[int | None]:
    """The values of constant expressions after this source."""
    info = types.TypeInfo()
    enum = ", ".join(f"v{k} = (int)({x})" for k, x in enumerate(exprs))
    polycparser.parse(f"{source}\nenum {{ {enum} }};\n", target=target, types=info)
    return [info.symbols[f"v{k}"].value for k in range(len(exprs))]


# (An expression, its value for each target)
TYPES: list[tuple[str, tuple[int | None, ...]]] = [
    ("sizeof(long)", (8, 8, 8, 4, 4)),
    ("sizeof(void *)", (8, 8, 8, 4, 8)),
    ("sizeof(long double)", (16, 16, 8, 16, 8)),
    ("_Alignof(long long)", (8, 8, 8, 8, 8)),
    ("sizeof(__builtin_va_list)", (24, 32, 8, 4, 8)),
    ("sizeof(L'a')", (4, 4, 4, 4, 2)),
    ("sizeof(L\"\\U0001F600\")", (8, 8, 8, 8, 6)),
    ("(char)200 < 0", (1, 0, 1, 1, 1)),
    ("'\\xff' < 0", (1, 0, 1, 1, 1)),
    ("L'\\xffffffff' < 0", (1, 0, 1, 1, None)),
    ("sizeof(2147483648)", (8, 8, 8, 8, 8)),
    ("_Generic(2147483648, long: 1, long long: 2)", (1, 1, 1, 2, 2)),
    ("_Generic(sizeof 1, unsigned long: 1, unsigned long long: 2)", (1, 1, 1, 1, 2)),
    ("_Generic((char *)0 - (char *)0, long: 1, long long: 2)", (1, 1, 1, 1, 2)),
    ("_Generic(1L + 1u, long: 1, unsigned long: 2)", (1, 1, 1, 2, 2)),
    ("_Generic(__builtin_strlen(\"\"), unsigned long: 1, unsigned long long: 2)", (1, 1, 1, 1, 2)),
]

# (A struct or union R, its size and alignment for each target)
LAYOUTS = [
    ("struct R { char a; long b; char c; }", ((24, 8), (24, 8), (24, 8), (12, 4), (12, 4))),
    ("struct R { char a; int b : 4; char c; }", ((4, 4), (4, 4), (4, 4), (4, 4), (12, 4))),
    ("struct R { int a : 4; char b : 4; int c : 4; }", ((4, 4), (4, 4), (4, 4), (4, 4), (12, 4))),
    ("struct R { char a; int : 5; char b; }", ((3, 1), (4, 4), (3, 1), (3, 1), (12, 4))),
    ("struct R { char a; int : 0; char b; }", ((5, 1), (8, 4), (5, 1), (5, 1), (2, 1))),
    ("struct R { }", ((0, 1), (0, 1), (0, 1), (0, 1), (4, 1))),
    ("union R { char a; int b : 3; }", ((4, 4), (4, 4), (4, 4), (4, 4), (4, 1))),
    ("struct R { char a[5]; int x __attribute__((aligned(2))); } __attribute__((packed))", ((10, 2), (10, 2), (10, 2), (10, 2), (10, 2))),
]


def test_types() -> None:
    for expr, wanted in TYPES:
        for target, value in zip(ORDER, wanted):
            if value is not None:
                assert values("", [expr], target) == [value], (expr, target.name)


def test_layouts() -> None:
    for record, wanted in LAYOUTS:
        kind = record.split()[0]
        for target, value in zip(ORDER, wanted):
            assert values(record + ";", [f"sizeof({kind} R)", f"_Alignof({kind} R)"], target) == list(value), (record, target.name)


def test_microsoft_pack() -> None:
    source = """
        #pragma pack(push, 1)
        struct P { char a; int b; };
        #pragma pack(pop)
        struct __attribute__((aligned(8))) A { char a; };
        #pragma pack(1)
        struct Q { char a; struct A b; };
    """
    # (An alignment that is asked for stays, whatever the pack)
    assert values(source, ["sizeof(struct P)", "__builtin_offsetof(struct Q, b)", "sizeof(struct Q)"], X86_64_WINDOWS) == [5, 8, 16]
    assert values(source, ["sizeof(struct P)", "__builtin_offsetof(struct Q, b)", "sizeof(struct Q)"], X86_64_LINUX) == [5, 1, 9]


def test_enums() -> None:
    info = types.TypeInfo()
    polycparser.parse("enum E { A = 1u } e; enum F { B = 0xffffffff } f;", target=X86_64_WINDOWS, types=info)
    e, f = info.symbols["e"].type, info.symbols["B"]
    assert isinstance(e, types.Enum) and e.decl.underlying == types.INT
    assert f.value == -1


def test_va_list() -> None:
    source = "int f(int n, ...) { __builtin_va_list ap; __builtin_va_start(ap, n); int x = __builtin_va_arg(ap, int); __builtin_va_end(ap); return x; }"
    for target in ORDER:
        polycparser.parse(source, target=target, types=True)
        try:
            polycparser.parse(source.replace("va_arg(ap", "va_arg(n"), target=target, types=True)
        except polycparser.CSemanticError:
            pass
        else:
            raise AssertionError(target.name)


def test_macros() -> None:
    """The macros say what the types are."""
    for target in ORDER:
        check_macros(target)


def check_macros(target: targets.Target) -> None:
    macros = polycparser.preprocess("", target=target).macros
    exprs = [f"{macros[n].split(' ', 1)[1]} == {x}" for n, x in (
        ("__SIZEOF_LONG__", "sizeof(long)"), ("__SIZEOF_POINTER__", "sizeof(void *)"), ("__SIZEOF_LONG_DOUBLE__", "sizeof(long double)"),
        ("__SIZEOF_WCHAR_T__", "sizeof(L'a')"), ("__SIZEOF_SIZE_T__", "sizeof(sizeof 1)"), ("__SIZEOF_LONG_LONG__", "sizeof(long long)"),
        ("__LONG_MAX__", "(long)(~0ul >> 1)"), ("__SIZE_MAX__", "(__SIZE_TYPE__)-1"), ("__WCHAR_MAX__", "((__WCHAR_TYPE__)-1 < 0 ? 0x7fffffff : (__WCHAR_TYPE__)-1)"),
    )]
    exprs += [f"_Generic({x}, {macros[n].split(' ', 1)[1]}: 1, default: 0)" for n, x in (
        ("__SIZE_TYPE__", "sizeof 1"), ("__PTRDIFF_TYPE__", "(char *)0 - (char *)0"), ("__WCHAR_TYPE__", "L'a'"), ("__INTMAX_TYPE__", "__INTMAX_MAX__"),
        ("__UINTMAX_TYPE__", "__UINTMAX_C(0)"), ("__INT64_TYPE__", "__INT64_MAX__"), ("__UINT64_TYPE__", "__UINT64_C(1)"))]
    exprs += ["sizeof(__INT64_TYPE__) == 8", "sizeof(__UINTPTR_TYPE__) == sizeof(void *)", "(__WINT_TYPE__)__WINT_MAX__ == __WINT_MAX__"]
    assert values("", exprs, target) == [1] * len(exprs), exprs
    assert ("__CHAR_UNSIGNED__" in macros) == (not target.char_signed)
    # In #if too
    source = "#if '\\377' < 0\nsigned\n#endif\n#if L'\\xffffffff' < 0\nwide\n#endif\n#if L'\\xffff' == 0xffff && __SIZE_MAX__ > 0\nmax\n#endif\n"
    text = polycparser.preprocess(source, target=target).text
    assert ("signed" in text, "wide" in text, "max" in text) == (target.char_signed, target.wchar_t == "int", True)


def test_macros_of_systems() -> None:
    for name, only in (("__linux__", {"x86_64-linux", "aarch64-linux"}), ("_WIN32", {"x86_64-windows"}), ("__APPLE__", {"aarch64-macos"}),
                       ("__wasm__", {"wasm32"}), ("__STDC__", set(TARGETS) - {"x86_64-windows"}), ("linux", {"x86_64-linux", "aarch64-linux"})):
        assert {n for n, x in TARGETS.items() if name in polycparser.preprocess("", target=x).macros} == only, name
    assert "linux" not in polycparser.preprocess("", std="c17", target=X86_64_LINUX).macros
    assert "__linux__" not in polycparser.preprocess("").macros


def test_own_target() -> None:
    mine = dataclasses.replace(WASM32, name="mine", char_signed=False, defines="#define __mine__ 1\n")
    assert values("#ifndef __mine__\n#error\n#endif", ["(char)-1", "sizeof(long)"], mine) == [255, 4]


def test_without_target() -> None:
    assert values("", ["sizeof(long)", "(char)200 < 0"], None) == [8, 1]


def test_sizeof() -> None:
    info = types.TypeInfo()
    polycparser.parse("long *p; long q[3];", target=WASM32, types=info)
    assert (info.sizeof(info.symbols["p"].type), info.sizeof(info.symbols["q"].type), info.alignof(info.symbols["q"].type)) == (4, 12, 4)
    assert info.target is WASM32


def main() -> None:
    clang = os.environ.get("POLYCPARSER_CLANG")
    if clang:
        for k, target in enumerate(ORDER):
            source = "".join(f'_Static_assert(({x}) == {v[k]}, "");\n' for x, v in TYPES if v[k] is not None)
            for n, (record, sizes) in enumerate(LAYOUTS):
                kind = record.split()[0]
                source += f'{record.replace(" R ", f" R{n} ", 1)}; _Static_assert(sizeof({kind} R{n}) == {sizes[k][0]} && _Alignof({kind} R{n}) == {sizes[k][1]}, "");\n'
            run = subprocess.run([clang, "-target", TRIPLES[target.name], "-std=gnu17", "-w", "-fsyntax-only", "-xc", "-"], input=source, encoding="utf-8")
            assert run.returncode == 0, target.name
    for name, test in list(globals().items()):
        if name.startswith("test_"):
            test()
    print("test_targets: ok")


if __name__ == "__main__":
    main()
