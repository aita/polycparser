"""Tests of what polycparser.types tells a compiler: values, conversions, symbols and the places of initializers."""

from __future__ import annotations

import enum
import typing as t

import polycparser
from polycparser import c, types


def walk(x: t.Any) -> t.Iterator[t.Any]:
    """The nodes of a tree, in the order of the source."""
    if isinstance(x, (str, int, float, c.Loc, enum.Enum)) or x is None:
        return
    if hasattr(type(x), "__match_args__"):
        yield x
        for name in type(x).__match_args__:
            yield from walk(getattr(x, name))
    else:
        for y in x:
            yield from walk(y)


def check(source: str, std: str = "gnu17") -> tuple[c.TranslationUnit, types.TypeInfo]:
    info = types.TypeInfo()
    unit = polycparser.parse(source, std=std, preprocess=False, types=info, warnings=[])
    return unit, info


DECLS = """
struct s { int b : 3; unsigned u : 9; int m[4]; } x, *p; union w { int i; } w; enum e { A = 5, B } e;
char ch; unsigned char uc; short sh; int i; unsigned u; long l; float f; double d; int a[3]; void *vp; const int ci; int *ip; const int *cip;
int fn(double, char); int old(); int va(const char *, ...); _Bool b; typedef int v4 __attribute__((vector_size(16))); v4 v;
"""

# (An expression after DECLS; its operands in the order of the source, as text; the conversions of each)
CONVERSIONS: list[tuple[str, list[str]]] = [
    ("ch + l", ["load char, arithmetic long int", "load long int"]),
    ("ch + sh", ["load char, arithmetic int", "load short int, arithmetic int"]),
    ("i + u", ["load int, arithmetic unsigned int", "load unsigned int"]),
    ("i * f", ["load int, arithmetic float", "load float"]),
    ("i < 2.0", ["load int, arithmetic double", ""]),
    ("ch << l", ["load char, arithmetic int", "load long int"]),
    ("i && f", ["load int", "load float"]),
    ("a + 1", ["decay int *", ""]),
    ("ip == 0", ["load int *", "arithmetic int *"]),
    ("vp == ip", ["load void *", "load int *, arithmetic void *"]),
    ("ip == (void *)0", ["load int *", "arithmetic int *"]),
    ("i = ch", ["", "load char, assign int"]),
    ("i = ci", ["", "load int"]),
    ("ch = 300", ["", "assign char"]),
    ("b = d", ["", "load double, assign _Bool"]),
    ("cip = ip", ["", "load int *, assign const int *"]),
    ("ch += d", ["load char, arithmetic double", "load double"]),
    ("ch <<= l", ["load char, arithmetic int", "load long int"]),
    ("ip += 1", ["load int *", ""]),
    ("v * 2", ["load __vector(4) int", "arithmetic __vector(4) int"]),
    ("i, ch", ["", "load char"]),
]

# (An expression after DECLS, the conversions of it by its place in the tree)
PARTS: list[tuple[str, t.Callable[[t.Any], t.Any], str]] = [
    ("-ch", lambda e: e.arg, "load char, arithmetic int"),
    ("!ch", lambda e: e.arg, "load char"),
    ("&ch", lambda e: e.arg, ""),
    ("&a", lambda e: e.arg, ""),
    ("*a", lambda e: e.arg, "decay int *"),
    ("sizeof a", lambda e: e.arg, ""),
    ("(long)ch", lambda e: e.arg, "load char"),
    ("a[ch]", lambda e: e.base, "decay int *"),
    ("p->m", lambda e: e.base, "load struct s *"),
    ("x.b + 1", lambda e: e.left, "load int:3, arithmetic int"),
    ("fn(i, i)", lambda e: e.callee, "decay int (*)(double, char)"),
    ("fn(i, i)", lambda e: e.args[0], "load int, assign double"),
    ("fn(i, i)", lambda e: e.args[1], "load int, assign char"),
    ("old(ch, f)", lambda e: e.args[0], "load char, argument int"),
    ("old(ch, f)", lambda e: e.args[1], "load float, argument double"),
    ('va("%d", a, uc)', lambda e: e.args[0], "decay char *, assign const char *"),
    ('va("%d", a, uc)', lambda e: e.args[1], "decay int *"),
    ('va("%d", a, uc)', lambda e: e.args[2], "load unsigned char, argument int"),
    ("i ? ch : 1.0", lambda e: e.if_true, "load char, arithmetic double"),
    ("i ? ip : 0", lambda e: e.if_false, "arithmetic int *"),
    ("i ? vp : ip", lambda e: e.if_false, "load int *, arithmetic void *"),
    ("x = *p", lambda e: e.value, "load struct s"),
    ("({ ch; }) + 1", lambda e: e.left.body[0].stmt.expr, "load char"),
]

VALUES: list[tuple[str, int | None]] = [
    ("1 + 2 * 3", 7), ("sizeof x", 20), ("A + B", 11), ("(char)300", 44), ("-1 < 0u", 0), ("~0u", 0xFFFFFFFF), ("'a'", 97), ("i", None), ("0 && i", 0),
    ("__builtin_offsetof(struct s, m[2])", 12), ("1 / 0", None), ("i ? 1 : 1", None), ("1 ? 2 : i", 2), ("1.5", None), ("(int)1.5", 1),
    ("_Alignof(double)", 8), ("sizeof(int[i])", None), ("_Generic(i, int: 7, default: 8)", 7), ("0x7fffffff + 1", None), ("L'\\xffff'", 65535),
]


def shown(info: types.TypeInfo, e: t.Any) -> str:
    return ", ".join(f"{k} {ty}" for k, ty in info.conversions_of(e))


def expression(e: str) -> tuple[t.Any, types.TypeInfo]:
    unit, info = check(f"{DECLS} void test(void) {{ {e}; }}")
    return t.cast(t.Any, unit.decls[-1]).function.body[0].stmt.expr, info


def test_expressions() -> list[str]:
    failures: list[str] = []
    for e, want in CONVERSIONS:
        x, info = expression(e)
        got = [shown(info, y) for y in ((x.target, x.value) if isinstance(x, c.AssignExpr) else (x.left, x.right))]
        if got != want:
            failures.append(f"{e}: {got}, not {want}")
    for e, part, want_ in PARTS:
        x, info = expression(e)
        if (got_ := shown(info, part(x))) != want_:
            failures.append(f"{e}: {got_}, not {want_}")
    for e, value in VALUES:
        x, info = expression(e)
        if info.value_of(x) != value:
            failures.append(f"{e}: {info.value_of(x)}, not {value}")
    x, info = expression("ch += d")
    assert info.computed_type_of(x) == types.DOUBLE and str(info.type_of(x)) == "char"
    for e in ("_Generic(i, long: 1, int: ch, default: d)", "_Generic(i, default: d, int: ch)", "__builtin_choose_expr(1, ch, d)"):
        x, info = expression(e)
        chosen = info.selected_of(x)
        assert isinstance(chosen, c.Ident) and chosen.name == "ch", e
        x, info = expression(e + " + 1")
        assert shown(info, x.left) == "load char, arithmetic int", (e, shown(info, x.left))
    x, info = expression("_Generic(i, char: 1, default: d)")
    assert t.cast(c.Ident, info.selected_of(x)).name == "d"
    assert types.converted(300, types.CHAR) == 44 and types.converted(200, types.CHAR) == -56 and types.converted(5, types.BOOL) == 1
    return failures


def test_statements() -> None:
    unit, info = check("char ch; long f(short s) { switch (ch) { case 1L: ; } if (s) return s; const char x = s; char y[] = \"ab\"; return 0; }")
    [f] = [d.function for d in unit.decls if isinstance(d, c.FuncDef)]
    got = {n.name: shown(info, n) for n in walk(f.body) if isinstance(n, c.Ident) and n.name == "ch"}
    assert got == {"ch": "load char, arithmetic int"}, got
    assert [shown(info, n) for n in walk(f.body) if isinstance(n, c.Ident) and n.name == "s"] == [
        "load short int", "load short int, assign long int", "load short int, assign char"]
    constants = [shown(info, n) for n in walk(f.body) if isinstance(n, (c.IntConst, c.StringLit))]
    assert constants == ["arithmetic int", "", "assign long int"], constants
    [s] = info.parameters_of(f)
    assert s is not None and s.kind == "parameter" and str(s.type) == "short int"


SYMBOLS = """
extern int x; int x = 1; static int x2; int f(int n, int a[3]); typedef struct t { int m; } T; T t1;
int f(int n, int a[3]) { static long s; register int r = n; int x = x2; { extern int x; x = sizeof(T); } g(r); return A2 + a[0]; }
int arr[] = { 1, 2, 3 }; _Thread_local int tl; int al __attribute__((aligned(32))); _Alignas(16) char al2; int *q = &x;
"""


def test_symbols() -> None:
    unit, info = check("enum { A1, A2 = 7, A3 }; " + SYMBOLS)
    g = info.symbols
    assert list(g) == ["A1", "A2", "A3", "x", "x2", "f", "T", "t1", "arr", "tl", "al", "al2", "q"], list(g)
    assert [(g[n].kind, g[n].value) for n in ("A1", "A2", "A3")] == [("enumerator", 0), ("enumerator", 7), ("enumerator", 8)]
    inits = {info.symbol_of(i): i for d in unit.decls if isinstance(d, c.TopDecl) for i in t.cast(t.Any, d).decl.inits}
    assert g["x"].node is t.cast(t.Any, unit.decls[2]).decl.inits[0] and g["x"].defined and g["x"].linkage == "external" and g["x"].static
    assert all(info.symbol_of(t.cast(t.Any, unit.decls[k]).decl.inits[0]) is g["x"] for k in (1, 2))
    assert g["x2"].linkage == "internal" and not g["x2"].defined and set(g.values()) >= set(inits)
    assert str(g["arr"].type) == "int[3]" and g["tl"].thread and g["al"].align == 32 and g["al2"].align == 16 and g["x"].align == 0
    assert g["T"].kind == "typedef" and g["T"].linkage == "" and info.tags["t"] is t.cast(types.Record, g["T"].type).decl

    [f] = [d.function for d in unit.decls if isinstance(d, c.FuncDef)]
    assert info.symbol_of(f) is g["f"] and g["f"].node is f and not g["f"].static
    n, a = info.parameters_of(f)
    assert n is not None and a is not None and (str(n.type), str(a.type), n.linkage) == ("int", "int *", "")
    assert info.symbol_of(t.cast(t.Any, f.decl.direct).params.params[0]) is n
    names: dict[str, list[types.Symbol | None]] = {}
    for x in walk(f.body):
        if isinstance(x, (c.Ident, c.TypedefName)):
            names.setdefault(x.name, []).append(info.symbol_of(x))
    assert names["n"] == [n] and names["a"] == [a] and names["A2"] == [g["A2"]] and names["x2"] == [g["x2"]] and names["T"] == [g["T"]]
    [inner] = names["x"]
    assert inner is not None and inner is not g["x"] and inner.linkage == "external" and inner.static
    [called] = names["g"]
    assert called is not None and called.implicit and called.node is None and str(called.type) == "int ()"
    local = {s.name: s for i in walk(f.body) if isinstance(i, c.InitDeclarator) and (s := info.symbol_of(i)) is not None and s is not inner}
    assert {k: (v.static, v.auto, v.linkage) for k, v in local.items()} == {
        "s": (True, False, ""), "r": (False, True, ""), "x": (False, True, "")}, local

    # What the specifiers of a declaration and a type name name
    unit, info = check("struct a { int x; }; int y = sizeof(struct a *);")
    d, e = (t.cast(t.Any, x).decl for x in unit.decls)
    assert str(info.type_of(d)) == "struct a" and str(info.type_of(e.inits[0].init.value.ty)) == "struct a *"
    unit, info = check("enum e { P = -1, Q = P + 3 }; enum { R } r;")
    assert t.cast(types.EnumDecl, info.tags["e"]).values == {"P": -1, "Q": 2}
    # In the style of K&R
    unit, info = check("int f(a, b) char a; { return a + b; } static int h(void); int h(void) { return 0; }")
    f = t.cast(c.FuncDef, unit.decls[0]).function
    ps = info.parameters_of(f)
    assert [(p.name, str(p.type), p.kind, p.node is None) for p in ps if p is not None] == [("a", "char", "parameter", False), ("b", "int", "parameter", True)]
    assert info.symbols["h"].linkage == "internal" and info.symbols["h"].defined


def places(source: str) -> list[str]:
    unit, info = check(source)

    def step(x: types.Step) -> str:
        if isinstance(x, types.Member):
            return f".{x.name or '?'}"
        return f"[{x[0]}]" if x[0] == x[1] else f"[{x[0]}...{x[1]}]"

    return ["none" if (p := info.place_of(i)) is None else "".join(map(step, p)) for i in walk(unit) if isinstance(i, c.Init)]


def test_initializers() -> None:
    for source, want in [
        ("int x = { 1 };", [""]),
        ("char s[] = { \"abc\" };", [""]),
        ("int a[3] = { 1, 2 };", ["[0]", "[1]"]),
        ("int a[2] = { 1, 2, 3 };", ["[0]", "[1]", "none"]),
        ("int a[2][2] = { 1, 2, 3 };", ["[0][0]", "[0][1]", "[1][0]"]),
        ("int a[2][2] = { { 1 }, { 3 } };", ["[0]", "[0]", "[1]", "[0]"]),
        ("int a[9] = { [2 ... 4] = 1, 2, [0] = 3 };", ["[2...4]", "[5]", "[0]"]),
        ("struct p { int x, y; } v = { .y = 1, .x = 2, 3 };", [".y", ".x", ".y"]),
        ("struct p { int x, y; } v[2] = { [1].y = 1, [0] = { 5 } };", ["[1].y", "[0]", ".x"]),
        ("struct p { int x; struct { int a, b; }; int z; } v = { .b = 1, 2 };", [".?.b", ".z"]),
        ("struct p { int x; union { int a; float b; } u; int z; } v = { 1, 2, 3 };", [".x", ".u.a", ".z"]),
        ("struct p { int x; union { int a; float b; } u; int z; } v = { .u.b = 2, 3 };", [".u.b", ".z"]),
        ("struct p { int x : 3; int : 2; int y : 4; } v = { 1, 2 };", [".x", ".y"]),
        ("struct p { int x; char s[4]; } v = { 1, \"abc\" };", [".x", ".s"]),
        ("struct p { int x[2]; } v[4] = { [1 ... 2].x[0 ... 1] = 7, 8 };", ["[1...2].x[0...1]", "[3].x[0]"]),
    ]:
        assert (got := places(source)) == want, (source, got)


def main() -> None:
    failures = test_expressions()
    assert not failures, "\n".join(failures)
    test_statements()
    test_symbols()
    test_initializers()
    # A value that is looked at more than once has its conversions once
    unit, info = check("void f(char x) { constexpr int k = 'a'; int a[k]; __asm__(\"\" : : \"r\"((int)x)); }", "gnu23")
    [k] = [s for i in walk(unit) if isinstance(i, c.InitDeclarator) and (s := info.symbol_of(i)) is not None and s.name == "k"]
    assert k.value == 97 and [shown(info, n) for n in walk(unit) if isinstance(n, c.Ident) and n.name == "x"] == ["load char"]
    print("test_lowering: ok")


if __name__ == "__main__":
    main()
