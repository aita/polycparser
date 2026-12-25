"""The preprocessor gives the same as an extension module and as plain Python, for changed pieces of the other tests.

    POLYCPARSER_FUZZ_SECONDS=600 POLYCPARSER_FUZZ_SEED=7 python3 test_extensions.py   # a longer run
"""

from __future__ import annotations

import ast
import glob
import importlib.util
import os
import random
import sys
import time
import typing as t

from polycparser import preprocessor

SECONDS = float(os.environ.get("POLYCPARSER_FUZZ_SECONDS", "0"))
SEED = int(os.environ.get("POLYCPARSER_FUZZ_SEED", "1"))
INPUTS = 3000  # of a run without a time
STDS = ["c89", "iso9899:199409", "c99", "c11", "c17", "c23", "gnu89", "gnu99", "gnu17", "gnu23"]
PIECES = r""""a" L"a u8"b" U'c' R"(x)" ' " \ $ $a a$ a\u00c1 \N{DIGIT ONE} é · 1.5e+3 0x1p-2 1'000 .5 1..2 0b1 9 12ab ... .. . -> - -- -= : :: :> <: <% %: %:%:
# ## / // /* */ /*x*/ ? ?? ??= ??/ ~ ! != = == & && | || ^ ^= < <<= << <= > >>= ( ) [ ] { } , ; * % + ++ a b f g __VA_ARGS__ __VA_OPT__
#define #undef #if #ifdef #else #endif #elif #include #line #pragma #error defined __LINE__ __FILE__ __COUNTER__ _Pragma f(a) a(b) f(""".split()
PIECES += [" ", " ", " ", "\n", "\n", "\n", "\t", "\\\n", "\r\n", "\f", "\x00", "\x7f", "\ufeff", "\udc80", "#define f(x) ", "#define a ", "#define g(...) ",
           "\n#define f(x, y...) #x x##y , ##y\n", "\n#if 1\n", "\n#endif\n"]


def plain() -> t.Any:
    """preprocessor.py itself, as another module."""
    path = os.path.join(os.path.dirname(preprocessor.__file__), "preprocessor.py")
    spec = importlib.util.spec_from_file_location("polycparser._preprocessor_py", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def result(module: t.Any, source: str, std: str) -> object:
    limits = module.Limits(expansion_tokens=20000, output_bytes=200000)
    try:
        r = module.Preprocessor(std, limits=limits, date=module.datetime.datetime(2026, 1, 2)).preprocess(source, "t.c")
    except module.PreprocessError as e:
        return [str(d) for d in e.diagnostics]
    return r.text, r.origins, [str(d) for d in r.diagnostics], r.macros


def seeds() -> list[str]:
    out = []
    for path in sorted(glob.glob(os.path.join(os.path.dirname(os.path.abspath(__file__)), "test_*.py"))):
        with open(path, encoding="utf-8") as file:
            tree = ast.parse(file.read())
        out += [x.value for x in ast.walk(tree) if isinstance(x, ast.Constant) and isinstance(x.value, str) and "#" in x.value and len(x.value) < 2000]
    return out


def main() -> None:
    if not preprocessor.__name__.endswith("_c"):
        print("test_extensions: ok (no extension module)")
        return
    other = plain()
    rand = random.Random(SEED)
    sources = seeds()
    end = time.monotonic() + SECONDS
    count = 0
    while count < INPUTS if not SECONDS else time.monotonic() < end:
        count += 1
        if rand.random() < .5:
            source = "".join(rand.choice(PIECES) + rand.choice(["", "", " ", "\n"]) for _ in range(rand.randint(1, 60)))
        else:
            source = rand.choice(sources)
            for _ in range(rand.randint(0, 4)):
                at = rand.randint(0, len(source))
                source = source[:at] + rand.choice(PIECES) + source[at + rand.choice([0, 0, 1, 5]):]
        std = rand.choice(STDS)
        a, b = result(preprocessor, source, std), result(other, source, std)
        assert a == b, f"{std}: {ascii(source)}\n  extension: {a!a}\n  plain:     {b!a}"
    print(f"test_extensions: ok ({count} inputs)")


if __name__ == "__main__":
    main()
