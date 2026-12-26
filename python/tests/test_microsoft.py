"""Tests of Microsoft's extensions (targets with microsoft), as the headers of Windows have them."""

from __future__ import annotations

import polycparser
from polycparser import types
from polycparser.targets import X86_64_LINUX, X86_64_WINDOWS


def check(source: str) -> types.TypeInfo:
    info = types.TypeInfo()
    warnings: list[polycparser.Diagnostic] = []
    polycparser.parse(source, target=X86_64_WINDOWS, types=info, warnings=warnings)
    assert not warnings, warnings
    return info


def record(info: types.TypeInfo, tag: str) -> types.RecordDecl:
    d = info.tags[tag]
    assert isinstance(d, types.RecordDecl)
    return d


def test_keywords() -> None:
    info = check("""
        __declspec(dllexport) unsigned __int64 __stdcall f(__int8 a, __int16 b, __int32 c);
        typedef int (__cdecl *callback)(int);
        void (__stdcall * __cdecl g(int x))(int);
        static __forceinline int h(void) { return 1; }
        extern __declspec(thread) int tls;
        __declspec(noreturn) void die(void);
        __declspec(noinline deprecated("two") dllexport) void many(void);
        const __unaligned int * __ptr64 p;
        void i(int a) { __assume(a > 0); __noop(a); if (a) __assume(0); __debugbreak(); h(); }
    """)
    assert str(info.symbols["f"].type) == "long long unsigned int (char, short int, int)"
    assert str(info.symbols["callback"].type) == "int (*)(int)"
    assert str(info.symbols["g"].type) == "void (*(int))(int)"


def test_numbers() -> None:
    info = check("""
        #if 5i64 > 4 && 0xffffffffffffffffui64 > 1 && 1UI32
        enum { A = 1 };
        #endif
        #define LONG_ONE(x) x##i64
        enum { B = sizeof(1i64), C = sizeof 1ui32, D = LONG_ONE(9223372036854775807) == 0x7fffffffffffffffI64, E = _Generic(2ui64, unsigned long long: 5) };
        const char *s = "1i64";
    """)
    assert [info.symbols[n].value for n in "ABCDE"] == [1, 8, 4, 1, 5]
    # Those of GNU C are imaginary numbers
    assert "1i64" in polycparser.preprocess("1i64", target=X86_64_LINUX).text


def test_alignment() -> None:
    # As Clang has it
    info = check("""
        __declspec(align(16)) struct A { int a; };
        struct __declspec(align(16)) B { int a; };
        __declspec(align(16)) struct C { int a; } c;
        typedef __declspec(align(16)) struct D { int a; } D;
        struct E { char a; __declspec(align(8)) int b; };
        __declspec(align(64)) int v;
    """)
    assert [(record(info, n).size, record(info, n).align) for n in "ABCDE"] == [(16, 16)] * 4 + [(16, 8)]
    assert info.symbols["v"].align == 64


def test_pragmas() -> None:
    info = check("""
        __pragma(pack(push, 1)) struct P { char a; int b; }; __pragma(pack(pop))
        #define SIZE 2
        __pragma(pack(push, SIZE)) struct Q { char a; int b; }; __pragma(pack(pop))
        typedef struct
        #pragma warning(push)
        #pragma warning(disable: 4845)
        R {
        #pragma warning(pop)
            char a; int b;
        } R;
        int f(int a) { return a + __pragma(warning(suppress: 4127)) 1; }
    """)
    assert [record(info, n).size for n in "PQR"] == [5, 6, 8]


def test_unnamed_members() -> None:
    info = check("""
        typedef struct { int x, y; } POINT; struct S { short s; };
        struct R { POINT; struct S; int z; union { int n; char data[]; }; };
        int f(struct R *p) { return p->y + p->s + p->z + p->data[0]; }
    """)
    d = record(info, "R")
    assert (d.size, [m.offset for m in d.members or ()]) == (20, [0, 8, 12, 16])


def test_line_after_pragma() -> None:
    """The lines of messages after a #pragma that goes to the output."""
    files = {"a.h": "int a;\n#pragma x\n", "b.h": "#pragma y\nint b;\n"}
    for gap in (0, 1, 12):
        source = '#pragma z\n#include "a.h"\n#include "b.h"\n#pragma x\n' + "\n" * gap + "int c = ;\n"
        try:
            polycparser.parse(source, files=files, include_dirs=["."])
        except polycparser.CSyntaxError as e:
            assert (e.file, e.line) == ("<stdin>", 5 + gap)
        else:
            raise AssertionError


def main() -> None:
    for name, test in list(globals().items()):
        if name.startswith("test_"):
            test()
    print("test_microsoft: ok")


if __name__ == "__main__":
    main()
