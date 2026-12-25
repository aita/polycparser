"""Compares polycparser with the other C parsers for Python, on the source of Lua in one file.

    pip install pycparser pycparserext tree-sitter tree-sitter-c libclang pcpp
    git clone --depth 1 -b v5.4.7 https://github.com/lua/lua
    git clone --depth 1 -b release_v3.12 https://github.com/eliben/pycparser    # for its headers
    python3 tools/bench.py lua pycparser/utils/fake_libc_include

It needs GCC. Each parser runs in a process of its own, one at a time, in rounds, so that a busy moment of the
machine does not hit one parser only; the times are the best. A parser that is not installed is left out.
"""

import importlib.metadata
import json
import os
import platform
import resource
import subprocess
import sys
import tempfile
import time
import typing as t

# The dialect that all the parsers read: without GCC's extensions, and with headers that only declare names
COMMON = ["-std=c99", "-U__GNUC__", "-DLLONG_MAX=0x7fffffffffffffff", "-DLLONG_MIN=(-LLONG_MAX-1)",
          "-DULLONG_MAX=0xffffffffffffffff"]  # fmt: skip
ROUNDS = 4
# What takes a type as an argument, which not all parsers know
START = """#include <stdarg.h>
#include <stddef.h>
#undef va_arg
#define va_arg(a, t) (*(t *)(a))
#undef offsetof
#define offsetof(t, m) ((size_t)&((t *)0)->m)
#include "onelua.c"
"""


def slots(node: t.Any) -> int:
    """Visits a tree of polycparser: the number of its nodes"""
    from polycparser.c import FrozenList

    n, todo = 0, [node]
    while todo:
        x = todo.pop()
        if hasattr(x, "__match_args__"):
            n += 1
            todo.extend(getattr(x, f) for f in x.__match_args__)
        elif isinstance(x, (FrozenList, tuple)):
            todo.extend(x)
    return n


def children(node: t.Any) -> int:
    n, todo = 0, [node]
    while todo:
        n += 1
        todo.extend(c for _, c in todo.pop().children())
    return n


def cursor(tree: t.Any) -> int:
    n, c = 1, tree.walk()
    while True:
        if c.goto_first_child() or c.goto_next_sibling():
            n += 1
            continue
        while c.goto_parent():
            if c.goto_next_sibling():
                n += 1
                break
        else:
            return n


Case = tuple[t.Callable[[], t.Any], t.Callable[[t.Any], int], t.Callable[[t.Any], str]]


def ok(_: t.Any) -> str:
    return ""


def parser(name: str, path: str, std: str) -> Case:
    with open(path, encoding="utf-8") as f:
        src = f.read()
    if name.startswith("polycparser"):
        import polycparser
        from polycparser import c

        assert (c._SPEEDUPS is None) == ("plain" in name), "are the extension modules there?"
        check = "without" not in name
        return lambda: polycparser.parse(src, std=std, preprocess=False, check=check), slots, ok
    if name == "pycparser":
        import pycparser

        return lambda: pycparser.CParser().parse(src, path), children, ok
    if name == "pycparserext":
        from pycparserext.ext_c_parser import GnuCParser

        return lambda: GnuCParser().parse(src, path), children, ok
    if name == "tree-sitter-c":
        import tree_sitter
        import tree_sitter_c

        p = tree_sitter.Parser(tree_sitter.Language(tree_sitter_c.language()))
        data = src.encode()
        return lambda: p.parse(data), cursor, lambda tree: "has errors" if tree.root_node.has_error else ""
    if name == "libclang":
        from clang import cindex

        def errors(tu: t.Any) -> str:
            n = sum(d.severity >= 3 for d in tu.diagnostics)
            return f"{n} errors" if n else ""

        index = cindex.Index.create()
        args = ["-x", "cpp-output", f"-std={std}", "-ferror-limit=0"]
        return lambda: index.parse(path, args), lambda tu: sum(1 for _ in tu.cursor.walk_preorder()), errors
    raise ValueError(name)


def preprocessor(name: str, path: str, args: list[str]) -> Case:
    std = next(a[5:] for a in args if a.startswith("-std="))
    if name.startswith("polycparser"):
        import polycparser
        dirs = [a[2:] for a in args if a.startswith("-I")]
        defs = [a[2:] for a in args if a.startswith("-D")]

        def run() -> t.Any:
            # (a new one each time: it would keep the lexed headers)
            return polycparser.Preprocessor(std, system_include_dirs=dirs, defines=defs).preprocess_file(path)

        return run, lambda r: len(r.text.split()), ok
    if name == "pcpp":
        import io

        import pcpp

        def pc() -> t.Any:
            p = pcpp.Preprocessor()
            for a in args:
                if a.startswith("-I"):
                    p.add_path(a[2:])
                elif a.startswith("-D"):
                    k, _, v = a[2:].partition("=")
                    p.define(f"{k} {v or 1}")
            p.define("__STDC_VERSION__ 199901L")
            with open(path) as f:
                p.parse(f.read(), path)
            out = io.StringIO()
            p.write(out)
            return out.getvalue()

        return pc, lambda s: len(s.split()), ok
    if name == "gcc -E":
        return lambda: subprocess.run(["gcc", "-E", *args, path], capture_output=True, check=True).stdout, lambda s: len(s.split()), ok
    raise ValueError(name)


def child(kind: str, name: str, path: str, args: list[str]) -> dict[str, t.Any]:
    try:
        run, visit, problems = parser(name, path, args[0]) if kind == "parse" else preprocessor(name, path, args)
    except ImportError:
        return {"missing": True}
    before = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    best = both = float("inf")
    memory = nodes = 0
    note = ""
    begin = time.perf_counter()
    for i in range(5):
        start = time.perf_counter()
        try:
            result = run()
        except Exception as e:
            return {"error": f"{type(e).__name__}: {e}"}
        parsed = time.perf_counter()
        if i == 0:
            memory = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss - before
            note = problems(result)
        walk = time.perf_counter()
        nodes = visit(result)
        end = time.perf_counter()
        best = min(best, parsed - start)
        both = min(both, parsed - start + end - walk)
        del result
        if i >= 1 and time.perf_counter() - begin > 3:
            break
    return {"time": best, "visited": both, "memory": memory / 1024, "nodes": nodes, "note": note}


def measure(kind: str, name: str, path: str, args: list[str]) -> dict[str, t.Any]:
    env = {**os.environ, **({"POLYPACT_NO_SPEEDUPS": "1"} if "plain" in name else {})}
    out = subprocess.run([sys.executable, __file__, "--child", kind, name, path, *args], env=env, capture_output=True, text=True)
    return t.cast("dict[str, t.Any]", json.loads(out.stdout)) if out.returncode == 0 else {"error": out.stderr[-300:]}


def machine() -> str:
    cpu = memory = system = ""
    if os.path.exists("/proc/cpuinfo"):
        with open("/proc/cpuinfo") as f:
            cpu = next((x.split(":")[1].strip() for x in f if x.startswith("model name")), "")
        with open("/proc/meminfo") as f:
            memory = f"{int(f.readline().split()[1]) / (1 << 20):.0f} GiB"
        system = platform.freedesktop_os_release().get("PRETTY_NAME", "")
    versions = []
    for p in ("pycparser", "pycparserext", "tree-sitter", "tree-sitter-c", "libclang", "pcpp"):
        try:
            versions.append(f"{p} {importlib.metadata.version(p)}")
        except importlib.metadata.PackageNotFoundError:
            pass
    gcc = subprocess.run(["gcc", "-dumpfullversion"], capture_output=True, text=True).stdout.strip()
    return (f"{cpu or platform.processor()}, {os.cpu_count()} cores, {memory}; {system}, Linux {platform.release()}; "
            f"Python {platform.python_version()} ({platform.python_compiler()}); GCC {gcc}; {', '.join(versions)}")  # fmt: skip


def main() -> None:
    lua, headers = sys.argv[1:3]
    print(machine())
    common = [*COMMON, f"-I{headers}", f"-I{lua}"]
    with tempfile.TemporaryDirectory() as tmp:
        one = os.path.join(tmp, "one.c")
        with open(one, "w") as f:
            f.write(START)
        for title, std, args in (("C99, simple headers", "c99", ["-nostdinc", *common]), ("GNU C, glibc's headers", "gnu99", ["-std=gnu99", f"-I{lua}"])):
            path = os.path.join(tmp, "lua.i")
            subprocess.run(["gcc", "-E", "-P", *args, one, "-o", path], check=True)
            print(f"\n{title}: {os.path.getsize(path) / 1024:.0f} KiB\n")
            print(f"{'':32}{'parse':>9}{'and visit':>11}{'memory':>10}{'nodes':>9}")
            names = ["polycparser", "polycparser without checks", "polycparser (plain)", "pycparser", "pycparserext", "tree-sitter-c", "libclang"]
            table(names, lambda name: measure("parse", name, path, [std]))
        print("\nPreprocessing the first\n")
        names = ["polycparser", "polycparser (plain)", "pcpp", "gcc -E"]
        table(names, lambda name: measure("preprocess", name, one, [*(["-nostdinc"] if name == "gcc -E" else []), *common]))


def table(names: list[str], run: t.Callable[[str], dict[str, t.Any]]) -> None:
    results = {name: run(name) for name in names}
    for _ in range(ROUNDS - 1):
        for name, r in results.items():
            if "time" in r:
                again = run(name)
                r.update({k: min(r[k], again[k]) for k in ("time", "visited")})
    for name, r in results.items():
        show(name, r)


def show(name: str, r: dict[str, t.Any]) -> None:
    if "error" in r:
        print(f"{name:32}  {r['error'][:150]}")
    elif "missing" not in r:
        print(f"{name:32}{r['time']:>7.3f} s{r['visited']:>9.3f} s{r['memory']:>6.0f} MiB{r['nodes']:>9}  {r['note']}", flush=True)


if __name__ == "__main__":
    if sys.argv[1:2] == ["--child"]:
        print(json.dumps(child(*sys.argv[2:5], sys.argv[5:])))
    else:
        main()
