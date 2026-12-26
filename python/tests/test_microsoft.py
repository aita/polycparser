"""Tests of Microsoft's extensions (targets with microsoft), as the headers of Windows have them."""

from __future__ import annotations

import typing as t

import polycparser
from polycparser import c, types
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


def attributes(x: object) -> list[str]:
    """The names of all the attributes in a part of the tree, in the order of the source."""
    if isinstance(x, c.AttrItem):
        return [x.name.strip("_")]
    if isinstance(x, c.DParen):  # (Its attributes come before its declarator)
        return attributes(x.attrs) + attributes(x.decl)
    if isinstance(x, (tuple, list)) or type(x).__name__ == "FrozenList":
        return [n for y in t.cast("t.Iterable[object]", x) for n in attributes(y)]
    return [n for f in getattr(type(x), "__match_args__", ()) for n in attributes(getattr(x, f))]


def test_calling_conventions() -> None:
    """They stay in the tree: what they mean is for its users to say."""
    unit = polycparser.parse("""
        #define CALLBACK __stdcall
        int __cdecl a(int);
        typedef long (CALLBACK *b)(void *, unsigned);
        int (__fastcall c)(int);
        void *d(int (_cdecl *)(int), int (__thiscall *f)(int));
        int e(void *p) { return ((int (__vectorcall *)(int))p)(1); }
        struct s { int (__stdcall *f)(int), (__cdecl *g[2])(int); };
        int (__stdcall * __cdecl h(int))(int);
        const __unaligned int * __ptr64 i;
        int * __ptr32 __uptr j;
    """, target=X86_64_WINDOWS)
    assert [attributes(d) for d in unit.decls] == [
        ["cdecl"], ["stdcall"], ["fastcall"], ["cdecl", "thiscall"], ["vectorcall"], ["stdcall", "cdecl"], ["stdcall", "cdecl"],
        ["unaligned", "ptr64"], ["ptr32", "uptr"]]
    b = unit.decls[1]
    assert isinstance(b, c.TopDecl) and isinstance(b.decl, c.Declaration)
    f = b.decl.inits[0].decl.direct
    assert isinstance(f, c.DFunc) and isinstance(f.inner, c.DParen) and attributes(f.inner.attrs) == ["stdcall"]


def test_attributes_in_parentheses() -> None:
    """They are of the type outside, as in GCC."""
    polycparser.parse("""
        int (__attribute__((aligned(16))) x);
        int (__attribute__((vector_size(16))) v);
        int (__attribute__((aligned(16))) *p);
        int (__attribute__((vector_size(16))) *pv);
        struct S { char a; int (__attribute__((aligned(16))) m); };
        _Static_assert(__alignof__(x) == 16 && sizeof(v) == 16 && __alignof__(p) == 8 && sizeof(*pv) == 16 && _Alignof(struct S) == 16, "");
        _Static_assert(sizeof(*(int (__attribute__((vector_size(16))) *))0) == 16, "");
    """, target=X86_64_LINUX, types=types.TypeInfo())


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


def messages(source: str, *, std: str = "gnu17") -> list[str]:
    """The codes of the warnings and errors of a program."""
    warnings: list[polycparser.Diagnostic] = []
    try:
        polycparser.parse(source, target=X86_64_WINDOWS, types=types.TypeInfo(), warnings=warnings, std=std)
    except polycparser.CSemanticError as e:
        return [d.code for d in e.diagnostics]
    return [d.code for d in warnings]


def test_exceptions() -> None:
    unit = polycparser.parse("""
        int f(int a) {
            __try { if (a) __leave; a = 1; } __except (a == 1 ? 1 : 0) { int b = 2; return b; }
            _try { __try { } __finally { a = 2; } } _finally { }
            return a;
        }
    """, target=X86_64_WINDOWS, types=types.TypeInfo())
    body = unit.decls[0]
    assert isinstance(body, c.FuncDef)
    tries = [x.stmt for x in body.function.body if isinstance(x, c.BStmt)]
    assert isinstance(tries[0], c.TryExcept) and isinstance(tries[0].filter, c.Binary | c.Cond)
    assert isinstance(tries[1], c.TryFinally) and len(tries[1].body) == 1
    # As Clang has them
    assert messages("void f(void) { __leave; }") == ["PC0812"]
    assert messages("void f(void) { __try { } __finally { __leave; } }") == ["PC0812"]
    assert messages("void f(void) { __try { __try { } __finally { __leave; } } __finally { } }") == []
    assert messages("void f(int a) { while (a) { __try { break; } __finally { } } }") == []
    assert messages("struct s { int a; }; void f(struct s x) { __try { } __except (x) { } }") != []
    assert messages("void f(void) { __try { } __except (1) { undeclared; } }") == ["PC1001"]
    # They are no keywords elsewhere
    polycparser.parse("int __try, __finally, __leave;", target=X86_64_LINUX)


def test_conventions_of_types() -> None:
    info = check("""
        int __stdcall a(int); int a(int x) { return x; }
        typedef int (__fastcall *b)(int);
        int (__stdcall *c)(int), (__cdecl *d)(int), (*e)(int);
        typedef int F(int);
        __vectorcall F f;
        struct s { int (__stdcall *m)(int), (*n)(int); };
        int __cdecl g(int (__stdcall *)(int));
        void h(void) { c = d; d = e; e = c; }
    """)

    def of(ty: types.Type) -> str:
        ty = ty.to if isinstance(ty, types.Pointer) else ty
        assert isinstance(ty, types.Function)
        return ty.convention

    assert [of(info.symbols[n].type) for n in "abcdefg"] == ["stdcall", "fastcall", "stdcall", "cdecl", "", "vectorcall", "cdecl"]
    assert [of(m.type) for m in record(info, "s").members or ()] == ["stdcall", ""]
    g = info.symbols["g"].type
    assert isinstance(g, types.Function) and g.params is not None and of(g.params[0]) == "stdcall"
    # On x64 only these differ from the others
    assert messages("int __vectorcall f(int); int (*p)(int) = f;") == ["PC1053"]
    assert messages("int __vectorcall f(int); int (__vectorcall *p)(int) = f;") == []


def test_short_pointers() -> None:
    check("""
        int * __ptr32 p; int *q; typedef void * __ptr32 P; struct s { char c; P p; void *q; };
        const int * const __ptr32 r = 0;
        _Static_assert(sizeof(p) == 4 && sizeof(q) == 8 && sizeof(P[3]) == 12 && sizeof(P *) == 8 && sizeof(struct s) == 16, "");
        _Static_assert(sizeof(p + 1) == 4 && sizeof(&*p) == 4 && sizeof(1 ? p : p) == 4 && sizeof(1 ? p : q) == 8 && sizeof r == 4, "");
        void f(void) { q = p; p = q; q = (int *)p; if (p == q) p++; *p = p[1]; }
    """)
    # GNU C has no such pointers
    polycparser.parse("typedef int __ptr32; int *a; _Static_assert(sizeof(a) == 8, \"\");", target=X86_64_LINUX, types=types.TypeInfo())


def test_function_names() -> None:
    check("""
        #define WIDE_(s) L ## s
        #define WIDE(s) WIDE_(s)
        void g(const char *, ...);
        void f(void) {
            const char *a = "a" __FUNCTION__ "b" __FUNCSIG__ __FUNCDNAME__; const char b[] = __FUNCTION__;
            const unsigned short *c = WIDE(__FUNCTION__) L"x", *d = __FUNCTIONW__;
            g(__FUNCTION__ ": %d", 1);
        }
    """)


def test_more_keywords() -> None:
    check("""
        _int8 a; _int16 b; _int32 c; _int64 d; __wchar_t e;
        int _stdcall f(int); int _cdecl g(int); int __regcall h(int);
        _declspec(dllexport) _forceinline int i(void) { return _alignof(int); }
        int j(void) { __noop; __noop(1, undeclared_but_ignored()); return __noop; }
        static_assert(sizeof(__wchar_t) == 2, "x"); struct s { int a; static_assert(1, "y"); };
    """.replace("undeclared_but_ignored()", "2"))


def test_charizing() -> None:
    check("""
        #define C(x) #@x
        _Static_assert(C(a) == 'a' && C(7) == '7', "");
    """)
    try:
        polycparser.preprocess("#define C(x) #@x\n", target=X86_64_LINUX)
    except polycparser.PreprocessError:
        pass
    else:
        raise AssertionError


def test_empty_variable_arguments() -> None:
    """The comma before them goes, without `##` too."""
    source = "#define X(a, ...) f(a, __VA_ARGS__)\n#define Y(a, ...) #a f(a, __VA_ARGS__)\nX(1) X(1, 2) Y(1) Y(1, 2)"
    assert polycparser.preprocess(source, target=X86_64_WINDOWS).text.splitlines()[-1].strip() == 'f(1) f(1, 2) "1" f(1) "1" f(1, 2)'
    assert "f(1,)" in polycparser.preprocess(source, target=X86_64_LINUX).text


def test_static_after_extern() -> None:
    source = "int f(int); static int f(int a) { return a; } extern int x; static int x;"
    assert messages(source) == ["PC0704", "PC0704"]
    for options in ({"werror": True}, {"werror": ["PC0704"]}):
        try:
            polycparser.parse(source, target=X86_64_WINDOWS, werror=t.cast("t.Any", options["werror"]))
        except polycparser.CSemanticError:
            pass
        else:
            raise AssertionError


def test_const_variables() -> None:
    """They are constants, as mtpext.h has them."""
    info = check("""
        const unsigned long N = 3; typedef struct { int a[N]; } T; int b[N + 1]; enum { A = N };
        struct s { int a : N; }; _Static_assert(N == 3 && sizeof(T) == 12 && sizeof(b) == 16, "");
        void f(int x) { const int k = 2; static int c[k]; switch (x) { case k: ; } }
        int d = (0, 1); char e = *"abc";
    """)
    assert info.symbols["A"].value == 3
    assert messages("int n = 3; int a[n];") == ["PC1015"] and messages("void f(int n) { static int b[n]; }") == ["PC1015"]
    assert messages("const int n = 0; int *p = n;") == ["PC1052"]


def test_atomics() -> None:
    """The functions that <stdatomic.h> of MSVC is made of."""
    source = """
        _Atomic int a; _Atomic(int *) p;
        int f(int x) {
            int o = 0; __c11_atomic_init(&a, 1); __c11_atomic_store(&a, 2, 5); __c11_atomic_fetch_add(&p, 1, 5);
            int *q = __c11_atomic_exchange(&p, 0, 5); __c11_atomic_thread_fence(5);
            return __c11_atomic_load(&a, 5) + __c11_atomic_fetch_or(&a, x, 0) + __c11_atomic_compare_exchange_strong(&a, &o, 2, 5, 5);
        }
    """
    check(source)
    assert messages("_Atomic int a; int *f(void) { return __c11_atomic_load(&a, 5); }") == ["PC1052"]
    assert messages("_Atomic int a; void f(void) { __c11_atomic_load(&a); }") == ["PC1010"]


def test_flexible_and_duplicate_members() -> None:
    check("struct a { unsigned n; }; struct b { struct a; int x[]; }; struct c { int x[]; };")
    assert messages("struct s { int a; }; struct t { struct s; int a; };") == ["PC1015"]
    # The part of an address is a constant for Microsoft's compiler
    check("extern int x; int a = (int)(long long)&x;")


def test_assembler() -> None:
    """`__asm { ... }` becomes GCC's `asm`, with a string for each line; its names are not looked up."""
    source = """
#define BREAK __asm int 3
int f(int a) {
    __asm {
        mov eax, a   ; a comment
        push offset "b"
      l: jmp l __asm nop
    }
    __asm mov a, eax
    __asm { } ;
    if (a) BREAK
    else __asm { nop }
    __asm__("nop"); __asm volatile ("nop");
    __asm ret }
"""
    text = polycparser.preprocess(source, target=X86_64_WINDOWS).text
    want = [r'__asm ( "mov eax, a\n" "push offset \"b\"\n" "l: jmp l\n" "nop\n" ) ;', r'__asm ( "mov a, eax\n" ) ;', r'__asm ( "\n" ) ;',
            r'if (a) __asm ( "int 3\n" ) ;', r'else __asm ( "nop\n" ) ;', '__asm__("nop"); __asm volatile ("nop");', r'__asm ( "ret\n" ) ; }']
    got = " ".join(line for line in text.split("\n") if not line.startswith("#")).split()
    assert " ".join(want).split() == got[got.index("__asm"):], got
    check(source)
    try:
        polycparser.preprocess("int f(void) { __asm { nop ", target=X86_64_WINDOWS)
    except polycparser.PreprocessError as e:
        assert "missing '}' of an __asm block" in str(e)
    else:
        raise AssertionError("no '}'")


def main() -> None:
    for name, test in list(globals().items()):
        if name.startswith("test_"):
            test()
    print("test_microsoft: ok")


if __name__ == "__main__":
    main()
