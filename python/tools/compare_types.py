"""Compare the types that polycparser.types gives to random expressions, and its layout of random structs, with GCC's.

    PYTHONPATH=src python3 tools/compare_types.py [--gcc gcc] [--seed N] [--rounds N]

Prints the differences: expressions that only one of the two rejects, those with another type, and sizes, alignments
and offsets that differ. (For x86-64 Linux, which polycparser.types is for.)"""

from __future__ import annotations

import argparse
import os
import random
import re
import subprocess
import sys
import tempfile
import typing as t

import polycparser
from polycparser import c, types

MEMBERS = ["char", "short", "int", "long", "unsigned char", "_Bool", "double", "float", "long double", "int *", "enum E", "_Complex float",
           "al", "un", "short *", "long long", "__int128", "unsigned", "signed char"]
WIDTHS = {"char": 8, "short": 16, "int": 32, "long": 64, "unsigned char": 8, "_Bool": 1, "enum E": 32, "unsigned": 32, "long long": 64,
          "unsigned short": 16}
HEAD = """enum E { A, B };
typedef double al __attribute__((aligned(16)));
typedef int un __attribute__((aligned(1)));
"""
VARIABLES = """struct S { int q1; long q2; };
int i; unsigned u; long l; unsigned long ul; long long ll; unsigned long long ull; char ch; signed char sc; unsigned char uc;
short sh; unsigned short us; _Bool b; float f; double d; long double ld; _Complex double cd; _Complex float cf; int *ip;
const int *cip; void *vp; const void *cvp; char *cp; int arr[3]; int m2[2][3]; const char cs[4]; int (*fp)(int, long); int fn(int);
struct S st; struct S *sp; enum E en; _Complex float *cfp; __int128 q1; unsigned __int128 uq; volatile int vi; int *const icp;
void (*const *fpp)(void); enum E *ep;
struct F { unsigned b3 : 3; int s31 : 31; unsigned long b40 : 40; const struct { int z; } cz; } bf;
const struct F cbf; struct F *bfp;
"""
ATOMS = """i u l ul ll ull ch sc uc sh us b f d ld cd cf ip cip vp cvp cp arr m2 cs fp fn st sp en q1 uq vi icp fpp ep bf.b3 bf.s31 bf.b40
cbf.cz cbf.cz.z bfp->b3 0 1u 2L 3ul 1.0f 2.0 3.0L 0x80000000 2147483648 0xffffffffffffffff 'a' L'a' u'a' U'a' "ab" L"ab" u"x" (void*)0 A
1i 2.0fi""".split()


class Compare:
    def __init__(self, gcc: str, seed: int) -> None:
        self.gcc = gcc
        self.random = random.Random(seed)
        self.records: list[str] = []
        self.count = 0
        self.failures = 0

    def differs(self, message: str) -> None:
        self.failures += 1
        print(message)

    def run_gcc(self, source: str) -> str:
        return subprocess.run([self.gcc, "-w", "-fsyntax-only", "-xc", "-"], input=source, capture_output=True, encoding="utf-8").stderr

    # ------------------------------------------------ Structs

    def record(self, name: str, depth: int = 0) -> tuple[str, list[str]]:
        """A struct or union, and the names of its members (those with an offset)."""
        R = self.random
        attr = R.choice([""] * 5 + ["__attribute__((packed))", f"__attribute__((aligned({R.choice([2, 8, 32])})))", "__attribute__((packed, aligned(4)))"])
        fields, names = [], []
        for _ in range(R.randint(1, 6)):
            self.count += 1
            m = f"m{self.count}"
            of = R.choice([""] * 8 + ["__attribute__((packed))", f"__attribute__((aligned({R.choice([1, 2, 8, 16])})))"])
            kind = R.random()
            if kind < .35:
                ty = R.choice(list(WIDTHS))
                fields.append(f"{ty} : {R.choice([0, 0, 1, WIDTHS[ty]])};" if R.random() < .15 else f"{ty} {m} : {R.randint(1, WIDTHS[ty])} {of};")
                continue
            if kind < .5:
                fields.append(f"{R.choice([x for x in MEMBERS if x != 'al'])} {m}[{R.randint(0, 5)}] {of};")
            elif kind < .6 and depth < 2:
                inner, some = self.record("", depth + 1)
                fields.append(inner + ";")
                names += some
                continue
            else:
                fields.append(f"{R.choice(self.records if kind < .7 and self.records else MEMBERS)} {m} {of};")
            names.append(m)
        front = R.random() < .5
        return f"{R.choice(['struct'] * 3 + ['union'])} {attr if front else ''} {name} {{ {' '.join(fields)} }} {'' if front else attr}", names

    def layouts(self, n: int) -> None:
        source, values = HEAD, []
        for k in range(n):
            text, names = self.record(f"R{k}")
            pack = self.random.choice([1, 2, 4]) if self.random.random() < .1 else 0
            source += f"#pragma pack(push, {pack})\n{text};\n#pragma pack(pop)\n" if pack else text + ";\n"
            name = f"{text.split()[0]} R{k}"
            self.records = [*self.records[-7:], name]
            values += [f"sizeof({name})", f"_Alignof({name})"] + [f"__builtin_offsetof({name}, {m})" for m in names]
        source += "unsigned long r[] = {" + ", ".join(values) + "};\n"
        info = types.check(polycparser.parse(source, preprocess=False, check=False))
        for r in info.reports:
            self.differs(f"line {r.loc.start.line}: {r.message}")
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "layout.c")
            with open(path, "w", encoding="utf-8") as file:
                file.write(source + '#include <stdio.h>\nint main(void) { for (int k = 0; k < sizeof r / 8; k++) printf("%lu\\n", r[k]); }\n')
            subprocess.run([self.gcc, "-w", "-Wno-packed-bitfield-compat", path, "-o", os.path.join(d, "layout")], check=True)
            theirs = subprocess.run([os.path.join(d, "layout")], capture_output=True, encoding="utf-8", check=True).stdout.split()
        ours = "".join(f"_Static_assert({v} == {x}, \"{v} is {x}\");\n" for v, x in zip(values, theirs))
        info = types.check(polycparser.parse(source + ours, preprocess=False, check=False))
        first = source.count("\n") + 1
        for r in info.reports:
            self.differs(f"layout: {values[r.loc.start.line - first]} is {theirs[r.loc.start.line - first]}")
        print(f"{len(values)} sizes, alignments and offsets")

    # ------------------------------------------------ Expressions

    def expression(self, depth: int) -> str:
        R = self.random
        if depth == 0:
            return R.choice(ATOMS)
        a, b = self.expression(depth - 1), self.expression(R.randint(0, depth - 1))
        kind = R.random()
        if kind < .45:
            return f"({a}) {R.choice('+ - * / % << >> & | ^ < == && || !='.split())} ({b})"
        if kind < .6:
            return f"({self.expression(0)}) ? ({a}) : ({b})"
        if kind < .75:
            return f"{R.choice('- + ~ ! * & __real__ __imag__'.split())}({a})"
        if kind < .8:
            return f"({a})[{self.expression(0)}]"
        if kind < .85:
            return f"(({R.choice(['int', 'long', 'char *', 'const void *', 'float', 'unsigned char', '_Complex float', 'enum E'])})({a}))"
        return R.choice([f"({a}), ({self.expression(0)})", f"sizeof({a})", f"({a}) ?: ({self.expression(0)})"])

    def expressions(self, n: int) -> None:
        exprs = [self.expression(self.random.randint(1, 3)) for _ in range(n)]
        head = HEAD + VARIABLES
        first = head.count("\n") + 1
        source = head + "".join(f"void t{k}(void) {{ (void)({e}); }}\n" for k, e in enumerate(exprs))
        theirs = {int(m) - first for m in re.findall(r"^<stdin>:(\d+):\d+: error", self.run_gcc(source), re.M)}
        unit = polycparser.parse(source, preprocess=False, check=False)
        info = types.check(unit)
        ours = {r.loc.start.line - first for r in info.reports if r.severity == "error"}
        for k in sorted(ours ^ theirs):
            self.differs(f"{'only polycparser' if k in ours else 'only GCC'} rejects {exprs[k]}")
        # GCC says whether the types are the same
        asserts, checked = "", []
        for k, d in enumerate(x.function for x in unit.decls if isinstance(x, c.FuncDef)):
            ty = info.type_of(t.cast(t.Any, d.body[0]).stmt.expr.arg)
            name = str(ty)
            if k in ours or k in theirs or "<" in name or ":" in name or exprs[k].startswith(("__real__", "__imag__")):
                continue
            asserts += f"_Static_assert(__builtin_types_compatible_p(__typeof__(({exprs[k]})) *, __typeof__({name}) *), \"\");\n"
            checked.append((k, name))
        for m in re.findall(r"^<stdin>:(\d+):\d+: error", self.run_gcc(head + asserts), re.M):
            k, name = checked[int(m) - first]
            self.differs(f"{exprs[k]} does not have the type {name}")
        print(f"{n} expressions, {len(theirs)} rejected by GCC, {len(checked)} types")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--gcc", default="gcc")
    ap.add_argument("--seed", type=int, default=1)
    ap.add_argument("--rounds", type=int, default=1)
    args = ap.parse_args()
    failures = 0
    for seed in range(args.seed, args.seed + args.rounds):
        compare = Compare(args.gcc, seed)
        compare.layouts(500)
        compare.expressions(1500)
        failures += compare.failures
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
