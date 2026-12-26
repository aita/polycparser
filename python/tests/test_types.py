"""Tests of the types of expressions (polycparser.types). GCC 13 agrees with each of REPORTS: it reports the same at the same line.

    POLYCPARSER_GCC=gcc python3 test_types.py   # also compare with GCC, and print differences
"""

from __future__ import annotations

import os
import re
import subprocess
import typing as t

import polycparser
from polycparser import c, types

DECLS = """
typedef unsigned char u8; typedef struct node { struct node *next; int value : 5; union { long l; double d; }; char name[10]; } node;
enum color { RED, GREEN = 5 }; enum big { HUGE = 0x100000000 };
int i; unsigned u; long l; char ch; u8 b; float f; double d; node n, *p; const node *cp; enum color e; int a[3][4]; int fn(int, char *);
int (*fp)(int, char *); void *vp; volatile int vi; const char *s;
"""

# (An expression after DECLS, its type)
TYPES = [
    ("i", "int"), ("i + 1L", "long int"), ("ch + ch", "int"), ("b << 2", "int"), ("u + i", "unsigned int"), ("u + l", "long int"),
    ("f + i", "float"), ("f * d", "double"), ("i == l", "int"), ("!d", "int"), ("-ch", "int"), ("-u", "unsigned int"), ("vi", "volatile int"),
    ("vi + 0", "int"), ("n", "struct node"), ("n.next", "struct node *"), ("p->next->value", "int"), ("n.d", "double"), ("p->l", "long int"),
    ("cp->name", "const char[10]"), ("cp->name[0]", "const char"), ("&n.name", "char (*)[10]"), ("*p", "struct node"), ("p + 1", "struct node *"),
    ("p - p", "long int"), ("a", "int[3][4]"), ("a[1]", "int[4]"), ("*a", "int[4]"), ("&a[1]", "int (*)[4]"), ("a + 1", "int (*)[4]"),
    ("1[a][2]", "int"), ("fn", "int (int, char *)"), ("&fn", "int (*)(int, char *)"), ("fn(1, 0)", "int"), ("fp", "int (*)(int, char *)"),
    ("(*fp)(1, 0)", "int"), ("e", "enum color"), ("e + 1", "unsigned int"), ("RED", "int"), ("HUGE", "long unsigned int"), ("sizeof i", "long unsigned int"),
    ("(char)i", "char"), ("(void)i", "void"), ("i ? p : 0", "struct node *"), ("i ? p : vp", "void *"), ("i ? cp : p", "const struct node *"),
    ("i ? 1 : 2.0f", "float"), ("i ?: l", "long int"), ("i = 3.5", "int"), ("i, d", "double"), ('"abc"', "char[4]"), ('L"ab"', "int[3]"),
    ("'a'", "int"), ("1", "int"), ("2147483648", "long int"), ("0x80000000", "unsigned int"), ("1ull", "long long unsigned int"), ("1.5f", "float"),
    ("1.0L", "long double"), ("2.0i", "_Complex double"), ("(node){0}.value", "int"), ("(int[]){1, 2, 3}", "int[3]"), ("({ int x = 1; x + 1L; })", "long int"),
    ("_Generic(ch, int: 1, char: 2.0, default: s)", "double"), ("&i ? s : s", "const char *"), ("__real__ 2.0i", "double"), ("s[0]", "const char"),
    ("__builtin_strlen(s)", "long unsigned int"), ("__builtin_expect(i, 1)", "long int"), ("_Alignof(int)", "long unsigned int"),
]

# (A snippet, "line: severity[code]: message" of each report in gnu17)
REPORTS: list[tuple[str, list[str]]] = [
    ("int f(void) { return x; }", ["error[PC1001]: 'x' undeclared (first use in this function)"]),
    ("int a[n];", ["error[PC1001]: 'n' undeclared here (not in a function)"]),
    ("int f(void) { return g(); }", ["warning[PC1051]: implicit declaration of function 'g'"]),
    ("struct s { int a; } x; int f(void) { return x.b; }", ["error[PC1002]: 'struct s' has no member named 'b'"]),
    ("int x; int f(void) { return x.b; }", ["error[PC1002]: request for member 'b' in something not a structure or union"]),
    ("struct s *p; int f(void) { return p->b; }", ["error[PC1003]: invalid use of undefined type 'struct s'"]),
    ("struct s; void f(void) { struct s x; }", ["error[PC1003]: storage size of 'x' isn't known"]),
    ("struct s { struct t x; };", ["error[PC1003]: field 'x' has incomplete type"]),
    ("int f(char *p) { return p * 2; }", ["error[PC1004]: invalid operands to binary * (have 'char *' and 'int')"]),
    ("int f(int x) { return *x; }", ["error[PC1004]: invalid type argument of unary '*' (have 'int')"]),
    ("int f(int x) { return x[1]; }", ["error[PC1004]: subscripted value is neither array nor pointer nor vector"]),
    ("struct s { int a; }; int f(struct s x) { if (x) return 1; return 0; }", ["error[PC1004]: used struct type value where scalar is required"]),
    ("void f(int x) { (x + 1) = 2; }", ["error[PC1005]: lvalue required as left operand of assignment"]),
    ("int *f(void) { return &1; }", ["error[PC1005]: lvalue required as unary '&' operand"]),
    ("void f(void) { const int x = 1; x = 2; }", ["error[PC1006]: assignment of read-only variable 'x'"]),
    ("struct s { const int a; } x, y; void f(void) { x = y; }", ["error[PC1006]: assignment of read-only variable 'x'"]),
    ("struct s { int a; } x; void f(void) { x = 1; }", ["error[PC1007]: incompatible types when assigning to type 'struct s' from type 'int'"]),
    ("struct s { int a; } x; void g(int); void f(void) { g(x); }",
     ["error[PC1007]: incompatible type for argument 1 of 'g'; have 'struct s', expected 'int'"]),
    ("void g(void); int f(void) { return g(); }", ["error[PC1008]: void value not ignored as it ought to be"]),
    ("int x; void f(void) { x(); }", ["error[PC1009]: called object 'x' is not a function or function pointer"]),
    ("void g(int); void f(void) { g(); }", ["error[PC1010]: too few arguments to function 'g'"]),
    ("void g(int); void f(void) { g(1, 2); }", ["error[PC1010]: too many arguments to function 'g'"]),
    ("int f(int); long f(int);", ["error[PC1011]: conflicting types for 'f'; have 'long int (int)'"]),
    ("struct s { int a; } x; int *f(void) { return (int *)x; }", ["error[PC1012]: cannot convert to a pointer type"]),
    ("struct s { int a; } x = 1;", ["error[PC1013]: invalid initializer"]),
    ("int a[2] = { [3] = 1 };", ["error[PC1013]: array index in initializer exceeds array bounds"]),
    ("int g(void); int x = g();", ["error[PC1014]: initializer element is not constant"]),
    ("extern int x; int a = (int)(long)&x;", ["error[PC1014]: initializer element is not constant"]),
    ("extern int x; long a = (long)&x + 4; _Bool b = (_Bool)&x; int c = (int)(long)&((struct { int a, b; } *)8)->b;", []),
    ("int f(void); unsigned a = (unsigned)(unsigned long)f;", ["error[PC1014]: initializer element is not constant"]),
    ("int x; int y = x;", ["error[PC1014]: initializer element is not constant"]),
    ("int *p; int *q = p;", ["error[PC1014]: initializer element is not constant"]),
    ("struct s { int a; } v; int x = v.a;", ["error[PC1014]: initializer element is not constant"]),
    ("int a[2]; void f(void) { static int x = a[0]; }", ["error[PC1014]: initializer element is not constant"]),
    ("extern const int n; int x = n;", ["error[PC1014]: initializer element is not constant"]),
    ("void f(void) { static int *p = (int[]){ 1 }; }", ["error[PC1014]: initializer element is not constant"]),
    ("const int n = 3; int x = n; const struct { int a; } s = { 1 }; int y = s.a; int *p = (int[]){ 1 }; int z = (int){ 1 };", []),
    ("const int n = 3; enum { A = n };", ["error[PC1014]: enumerator value for 'A' is not an integer constant"]),
    ("const int n = 3; struct s { int a : n; };", ["error[PC1014]: bit-field 'a' width not an integer constant"]),
    ("const int n = 3; _Static_assert(n == 3, \"\");", ["error[PC1014]: expression in static assertion is not constant"]),
    ("const int n = 3; void f(int x) { switch (x) { case n: ; } }", ["error[PC1014]: case label does not reduce to an integer constant"]),
    ("const int n = 3; int a[n];", ["error[PC1015]: variably modified type at file scope"]),
    ("const int n = 2; int a[__builtin_constant_p(n) ? 1 : 1]; int b[sizeof(n + 1.0) > 1.5 ? 1 : 2]; int c[0 ? n : 3];", []),
    ("struct s { int n; int a[]; }; void f(void) { struct s x = { 1, { 2 } }; }", ["error[PC1013]: non-static initialization of a flexible array member"]),
    ("struct s { int n; int a[]; }; struct s x[1] = { { 1, { 2 } } };",
     ["error[PC1013]: initialization of flexible array member in a nested context"]),
    ("struct s { int n; int a[]; }; void f(void) { static struct s x = { 1, { 2 } }; struct s y = { 1 }; } struct s z = { 1, 2, 3 };", []),
    # What GCC knows of const variables
    ("const int a[2] = { 1 }; int x = a[0]; const struct { int a[2]; } s = { { 1 } }; int y = s.a[0]; const int n = 1; int z = *&n;", []),
    ("void f(void) { const int n = 1; static int x = n + 1; static const int k = 1; static int b[] = { k, -k }; }", []),
    ("static const char *const s[] = { \"a\" }; const char *p = s[0]; const char *const *q = &s[0];", []),
    ("extern const int n; const int n = 3; int x = n; struct s { int a; }; const struct s a = { 1 }; struct s b = a;", []),
    ("void f(const int n) { static int x = n; }", ["error[PC1014]: initializer element is not constant"]),
    ("void f(void) { const int a[2] = { 1 }; static int x = a[1]; }", ["error[PC1014]: initializer element is not constant"]),
    ("const int a[2] = { 1 }; int x = *a;", ["error[PC1014]: initializer element is not constant"]),
    ("char c = *\"abc\";", ["error[PC1014]: initializer element is not constant"]),
    ("int a = ((void)0, 1);", ["error[PC1014]: initializer element is not constant"]),
    ("int a = 1 || (0, 1); int b = sizeof((0, 1)); int c = 1 ? 2 : (0, 1); void f(void) { int d = (0, 1), e[(0, 1)]; }", []),
    ("_Complex double z; double *p = &__real__ z;", ["error[PC1014]: initializer element is not constant"]),
    ("void f(int n) { static int b[n]; }", ["error[PC1015]: storage size of 'b' isn't constant"]),
    ("void f(int n) { typedef int T[2][n]; static T b; }", ["error[PC1015]: storage size of 'b' isn't constant"]),
    ("void f(int n) { extern int (*b)[n]; }", ["error[PC1015]: object with variably modified type must have no linkage"]),
    ("void f(int n) { static int (*b)[n]; enum { N = 3 }; static int c[N]; extern int g(int a[n]); }", []),
    ("double x = 1.0dF;", ["error[PC1024]: invalid suffix 'dF' on floating constant"]),
    ("char *s = \"\\\\ud800\" \"\\ud800\";", ["error[PC1024]: \\ud800 is not a valid universal character"]),
    ("[[gnu::aligned(3)]] int a;", ["error[PC1023]: requested alignment '3' is not a positive power of 2"]),
    ("[[gnu::section(1)]] int a;", ["error[PC1023]: section attribute argument not a string constant"]),
    ("[[gnu::__aligned__(16)]] int a; _Static_assert(_Alignof(a) == 16, \"\"); [[gnu::format(printf, 1, 2)]] void f(const char *, ...);", []),
    ("_Atomic(const int) a;", ["error[PC1015]: '_Atomic' applied to a qualified type"]),
    ("typedef int A[2]; _Atomic A a;", ["error[PC1015]: '_Atomic'-qualified array type"]),
    ("int (*restrict f)(void);", ["error[PC1015]: invalid use of 'restrict'"]),
    ("int *restrict a[2]; typedef int *P; restrict P b; typedef P Q[2]; restrict Q c;", []),
    ("int a[static 3];", ["error[PC1015]: static or type qualifiers in non-parameter array declarator"]),
    ("void f(int (*a)[static 3]);", ["error[PC1015]: static or type qualifiers in non-parameter array declarator"]),
    ("void f(int a[*]) { }", ["error[PC1015]: '[*]' not allowed in other than function prototype scope"]),
    ("int f(int a[const static 3][2], int [static 2], int [*], int (*d)(int [*])); int g(int (*d)(int [*])) { return 0; }", []),
    ("int f(a) int a[static 2]; { return a[0]; }", []),
    ("int x = 08;", ["error[PC1024]: invalid digit '8' in octal constant"]),
    ("int x = 1uu;", ["error[PC1024]: invalid suffix 'uu' on integer constant"]),
    ("int x = 1lLu;", ["error[PC1024]: invalid suffix 'lLu' on integer constant"]),
    ("double x = 1.e;", ["error[PC1024]: exponent has no digits"]),
    ("double x = 1.0u;", ["error[PC1024]: invalid suffix 'u' on floating constant"]),
    ("char *s = \"\\\\x\\x41\" \"\\xg\";", ["error[PC1024]: '\\x' used with no following hex digits"]),
    ("char *s = \"\\u12\";", ["error[PC1024]: incomplete universal character name \\u"]),
    ("int x = 0xFFu + 0XfL + 0b11 + 100UL + 1Lu + 1llU + 1i; double y = 09.5 + 1e08 + .5e+3L + 0x1.p0L + 1.0F64 + 1.0f32x + 1.0Q + 1.0fi;", []),
    # A warning of the checks without types does not hide an error
    ("enum { A = 1.0 };", ["error[PC1014]: enumerator value for 'A' is not an integer constant"]),
    ("void f(int x) { switch (x) { case x: ; } }", ["error[PC1014]: case label does not reduce to an integer constant"]),
    ("typedef void v; static v x;", ["error[PC1015]: variable or field 'x' declared void"]),
    ("int n; int a[n];", ["error[PC1015]: variably modified type at file scope"]),
    ("int x = _Generic(1.0, int: 1);", ["error[PC1016]: '_Generic' selector of type 'double' is not compatible with any association"]),
    ("struct s { int a : 3; } x; int *p = &x.a;", ["error[PC1017]: cannot take address of bit-field 'a'"]),
    ("void f(double d) { switch (d) ; }", ["error[PC1018]: switch quantity not an integer"]),
    ("void f(int n) { goto l; { int a[n]; l: ; } }", ["error[PC1019]: jump into scope of identifier with variably modified type"]),
    ("void f(int n) { switch (n) { int (*p)[n]; case 1: ; } }", ["error[PC1019]: switch jumps into scope of identifier with variably modified type"]),
    ("inline int f(void) { return 1; }\nint f(void) { return 2; }", ["error[PC1020]: redefinition of 'f'"]),
    ("int *p = 1;", ["warning[PC1052]: initialization of 'int *' from 'int' makes pointer from integer without a cast"]),
    ("void g(int *); void f(long *p) { g(p); }", ["warning[PC1053]: passing argument 1 of 'g' from incompatible pointer type"]),
    ("char *f(const char *p) { return p; }",
     ["warning[PC1054]: returning 'const char *' from a function with return type 'char *' discards 'const' qualifier from pointer target type"]),
    ("int f(int *p, long *q) { return p == q; }", ["warning[PC1055]: comparison of distinct pointer types lacks a cast"]),
    ("void f(void) { return 1; }", ["warning[PC1056]: 'return' with a value, in function returning void"]),
    ("int a[2] = { 1, 2, 3 };", ["warning[PC1057]: excess elements in array initializer"]),
    ("_Static_assert(sizeof(int) == 8, \"\");", ["warning[PC1058]: static assertion failed"]),
    ("void f(int x) { switch (x) { case 0:\ncase 0x100000000: ; } }", ["warning[PC1059]: duplicate case value"]),
    ("void f(long x) { switch (x) { case 1 ... 5:\ncase sizeof(int): ; } }", ["warning[PC1059]: duplicate case value"]),
    ("void f(unsigned char x) { switch (x) { case 1: case 257: ; } }", ["warning[PC1060]: case label value exceeds maximum value for type"]),
    # Builtins
    ("void f(char *p) { __builtin_memcpy(p, 5, 3); }",
     ["warning[PC1052]: passing argument 2 of '__builtin_memcpy' makes pointer from integer without a cast"]),
    ("void f(char *p) { __builtin_memcpy(p, p); }", ["error[PC1010]: too few arguments to function '__builtin_memcpy'"]),
    ("struct s { int a; } x; double f(void) { return __builtin_sinf(x); }",
     ["error[PC1007]: incompatible type for argument 1 of '__builtin_sinf'; have 'struct s', expected 'float'"]),
    ("void f(char *p, const char *q) { strcpy(q, p); }",
     ["warning[PC1051]: implicit declaration of function 'strcpy'",
      "warning[PC1054]: passing argument 1 of 'strcpy' discards 'const' qualifier from pointer target type"]),
    ("int f(int x) { return __builtin_isnan(x); }", ["error[PC1021]: non-floating-point argument in call to function '__builtin_isnan'"]),
    ("int f(int x) { return __builtin_isless(x, 1); }", ["error[PC1021]: non-floating-point arguments in call to function '__builtin_isless'"]),
    ("int f(int x) { return __builtin_isless(x); }", ["error[PC1010]: too few arguments to function '__builtin_isless'"]),
    ("int f(int k, float x) { return __builtin_fpclassify(0, 1, 2, k, 4, x); }",
     ["error[PC1021]: non-const integer argument 4 in call to function '__builtin_fpclassify'"]),
    ("int f(float x) { return __builtin_add_overflow(x, 1, &x); }",
     ["error[PC1021]: argument 1 in call to function '__builtin_add_overflow' does not have integral type"]),
    ("int f(float x) { return __builtin_mul_overflow(1, 1, &x); }",
     ["error[PC1021]: argument 3 in call to function '__builtin_mul_overflow' does not have pointer to integral type"]),
    ("int f(_Bool x) { return __builtin_sub_overflow_p(1, 1, x); }",
     ["error[PC1021]: argument 3 in call to function '__builtin_sub_overflow_p' has boolean type"]),
    ("void *f(int n) { return __builtin_alloca_with_align(n, 24); }",
     ["error[PC1021]: second argument to function '__builtin_alloca_with_align' must be a constant integer power of 2 between '8' and '2147483648' bits"]),
    ("void f(int n) { __builtin_va_list ap; __builtin_va_start(ap, n); }", ["error[PC1021]: 'va_start' used in function with fixed arguments"]),
    ("int f(int n) { return __builtin_va_arg(n, int); }", ["error[PC1021]: first argument to 'va_arg' not of type 'va_list'"]),
    ("int f(int n) { return __builtin_choose_expr(n, 1, 2); }", ["error[PC1021]: first argument to '__builtin_choose_expr' not a constant"]),
    ("_Complex double f(int n) { return __builtin_complex(n, 2.0); }", ["error[PC1021]: '__builtin_complex' operand not of real binary floating-point type"]),
    ("int f(float *p) { return __sync_fetch_and_add(p, 1); }",
     ["error[PC1021]: operand type 'float *' is incompatible with argument 1 of '__sync_fetch_and_add'"]),
    ("int f(int *p) { return __atomic_load_n(p); }", ["error[PC1010]: too few arguments to function '__atomic_load_n'"]),
    ("int *f(int *p) { return __atomic_load_n(p, 0); }",
     ["warning[PC1052]: returning 'int' from a function with return type 'int *' makes pointer from integer without a cast"]),
    ("void f(int *p, long *q) { __atomic_load(p, q, 0); }", ["error[PC1021]: size mismatch in argument 2 of '__atomic_load'"]),
    ("typedef int v4 __attribute__((vector_size(16))); v4 f(v4 a) { return __builtin_shuffle(a, 1); }",
     ["error[PC1021]: '__builtin_shuffle' last argument must be an integer vector"]),
    # asm
    ("void f(void) { __asm__(\"\" : \"=r\"(3)); }", ["error[PC1005]: lvalue required in 'asm' statement"]),
    ("void f(const int x) { __asm__(\"\" : \"=r\"(x)); }", ["error[PC1006]: read-only variable 'x' used as 'asm' output"]),
    ("void f(int x) { __asm__(\"\" : \"r\"(x)); }", ["error[PC1022]: output operand constraint lacks '='"]),
    ("void f(int x) { __asm__(\"\" : \"=0\"(x)); }", ["error[PC1022]: matching constraint not valid in output operand"]),
    ("void f(int x) { __asm__(\"\" : : \"=r\"(x)); }", ["error[PC1022]: input operand constraint contains '='"]),
    ("void f(int x) { __asm__(\"\" : \"=r\"(x) : \"1\"(x)); }", ["error[PC1022]: matching constraint references invalid operand number"]),
    ("void f(int x) { __asm__(\"%[y]\" : : [x]\"r\"(x)); }", ["error[PC1022]: undefined named operand 'y'"]),
    ("void f(int x) { __asm__(\"\" : [x]\"=r\"(x) : [x]\"r\"(x)); }", ["error[PC1022]: duplicate 'asm' operand name 'x'"]),
    ("void f(int x) { __asm__(\"\" : : \"r\"((void)x)); }", ["error[PC1008]: invalid use of void expression"]),
    ("void f(struct { int b : 3; } *p) { __asm__(\"\" : \"=m\"(p->b)); }", ["error[PC1017]: cannot take address of bit-field 'b'"]),
    # Attributes
    ("int x __attribute__((aligned(3)));", ["error[PC1023]: requested alignment '3' is not a positive power of 2"]),
    ("int n; int x __attribute__((aligned(n)));", ["error[PC1023]: requested alignment is not an integer constant"]),
    ("_Alignas(3) int x;", ["error[PC1015]: requested alignment '3' is not a positive power of 2"]),
    ("int x __attribute__((vector_size(6)));", ["error[PC1023]: vector size not an integral multiple of component size"]),
    ("struct s { int a; } x __attribute__((vector_size(8)));", ["error[PC1023]: invalid vector type for attribute 'vector_size'"]),
    ("void f(void) __attribute__((noreturn(1)));", ["error[PC1023]: wrong number of arguments specified for 'noreturn' attribute"]),
    ("void f(void) __attribute__((constructor(70000)));", ["error[PC1023]: constructor priorities must be integers from 0 to 65535 inclusive"]),
    ("int x __attribute__((section(1)));", ["error[PC1023]: section attribute argument not a string constant"]),
    ("int x __attribute__((visibility(\"none\")));",
     ["error[PC1023]: attribute 'visibility' argument must be one of 'default', 'hidden', 'protected', or 'internal'"]),
    ("void f(int *) __attribute__((access(readonly, 1)));",
     ["error[PC1023]: attribute 'access' invalid mode 'readonly'; expected one of 'read_only', 'read_write', 'write_only', or 'none'"]),
    ("void f(int, const char *) __attribute__((format(printf, 1, 0)));",
     ["error[PC1023]: 'format' attribute argument 2 value '1' refers to parameter type 'int'"]),
    ("int f(void) { int x __attribute__((cleanup(g))) = 1; return x; }", ["error[PC1023]: cleanup argument not a function"]),
    ("enum __attribute__((mode(QI))) e { A = 300 };", ["error[PC1023]: specified mode too small for enumerated values"]),
    ("void f(int x) __attribute__((nonnull(1)));", ["warning[PC1061]: 'nonnull' attribute argument value '1' refers to parameter type 'int'"]),
    ("void *f(int x) __attribute__((alloc_size(2)));",
     ["warning[PC1061]: 'alloc_size' attribute argument value '2' exceeds the number of function parameters 1"]),
    ("int x[1] __attribute__((aligned(n))), y __attribute__((aligned(n)));", ["error[PC1001]: 'n' undeclared here (not in a function)"]),
    ("struct {} x[] = { f() };", ["warning[PC1051]: implicit declaration of function 'f'", "warning[PC1057]: excess elements in struct initializer"]),
    # What GCC rejects, but whose meaning is clear
    ("void f(void) { static int b[(int)(1.5 * 2)]; }", ["warning[PC1062]: storage size of 'b' isn't constant"]),
    ("void f(int m) { const int n = m; static int y = n; }", ["warning[PC1062]: initializer element is not constant"]),
    ("typedef char T __attribute__((mode(XX)));", ["warning[PC1061]: unknown machine mode 'XX'"]),
    ('int x __attribute__((unused)) __asm__("y");', ["warning[PC1063]: attributes before an 'asm' label (GCC takes them only after it)"]),
    ("void f(void) __attribute__((noinline)) { }", ["warning[PC1063]: attributes should be specified before the declarator in a function definition"]),
    # Statement expressions: only that of one constant has a value
    ("void f(int n) { static int y = ({ n; }); }", ["error[PC1014]: initializer element is not constant"]),
    ("void f(void) { enum { A = ({ 1; 2; }) }; }", ["error[PC1014]: enumerator value for 'A' is not an integer constant"]),
    ("int x = ({ 1; });", ["error[PC1014]: braced-group within expression allowed only inside a function"]),
    ("struct y; extern struct y a; void f(void) { a; }", ["error[PC1003]: 'a' has an incomplete type 'struct y'"]),
    ("struct y; void f(struct y *a) { *a; }", ["error[PC1003]: invalid use of undefined type 'struct y'"]),
    ("typedef void V; void a(int, V);", ["error[PC1015]: 'void' must be the only parameter"]),
    ("typedef void V; void a(V, ...);", ["error[PC1015]: 'void' must be the only parameter"]),
    ("typedef const void V; void a(V);", ["error[PC1015]: 'void' as only parameter may not be qualified"]),
    ("typedef unsigned char v __attribute__((vector_size(8))); v f(v a, int i) { return a + i; }",
     ["error[PC1012]: conversion of scalar 'int' to vector '__vector(8) unsigned char' involves truncation"]),
    ("typedef float v __attribute__((vector_size(8))); v f(v a) { return a * 0.1; }",
     ["error[PC1012]: conversion of scalar 'double' to vector '__vector(2) float' involves truncation"]),
    ("typedef int v __attribute__((vector_size(8))); v f(v a, float i) { return a + i; }", ["error[PC1012]: cannot convert value to a vector"]),
    ("void *p = __builtin_trap;", ["error[PC1021]: built-in function '__builtin_trap' must be directly called"]),
    ('int i[] = { "ab" };', ["error[PC1013]: cannot initialize array of 'int' from a string literal with type array of 'char'"]),
    ("struct e {}; long f(struct e *a, struct e *b) { return a - b; }", ["error[PC1004]: arithmetic on pointer to an empty aggregate"]),
    ("struct s { int n; int a[] __attribute__((counted_by(m))); };",
     ["error[PC1023]: argument 'm' to the 'counted_by' attribute is not a field declaration in the same structure as 'a'"]),
    ("struct S { int c; }; int a = __builtin_offsetof(struct S, c->f);", ["error[PC1004]: invalid type argument of '->' (have 'int')"]),
]


# Nothing is reported for these
GOOD = [
    # Values that GCC knows
    "void f(void) { static int x = sizeof(int[({ 1; })]); static int b[({ 1; })]; static int y = ({ 1 + 2; }) + 1; static int *p = ({ &y; }); }",
    '_Static_assert(sizeof(int[(int)(1.5 * 2)]) == 12 && (int)-1.5 == -1 && 1.5 < 2 && 0.1f != 0.1 && 0.1 + 0.2 != 0.3 && !0.0, "");',
    "int n; int x = sizeof(int(*)[n]); int (*p)[] = (int (*)[n])0;",
    'struct A { int n; char s[]; }; struct B { struct A a; } b = { { 1, "abc" } };',
    'struct S { int c; struct { float f; } sa[2]; }; _Static_assert(__builtin_offsetof(struct S, sa->f) == 4, "");',
    "int f(double x) { return __builtin_issignaling(x); } void *p = __builtin_memcpy; __builtin_sysv_va_list ap;",
    r"""const char a[] = "\x{41}\u{e000}\o{101}\N{LATIN SMALL LETTER A}"; _Static_assert(sizeof(a) == 7 && '\x{41}' == 65, "");""",
    "enum e : unsigned char { A }; struct s { enum e : 3; const enum e : 2, y : 2; }; int f(enum e x) { return _Generic(x, enum e : 1, default: 2); }",
    "void f(int n) { if (n)\n#pragma foo\n n = 1; else\n#pragma bar\n n = 2; }",
    "typedef unsigned char v __attribute__((vector_size(8))); v f(v a, unsigned char i, int s) { return a + i + 3 << s; }",
    "typedef float v __attribute__((vector_size(8))); v f(v a, short i) { return a + i + 1 + 2.0; }",
    "extern void x; void y;",
    "int x = sizeof(struct { char c; double d; }) == 16 ? 1 : -1; int a[sizeof(struct { char c; double d; }) == 16 ? 1 : -1];",
    "extern int a[]; int a[3]; extern int a[]; int f(void) { return sizeof a; }",
    "int f(); int f(int x) { return x; } int g(void) { return f(1); }",
    "float f(float, short); float f(x, y) float x; short y; { return x + y; }",
    "typedef union { int *i; long *l; } u __attribute__((transparent_union)); void f(u); void g(long *p) { f(p); f(0); }",
    "struct s { int a; struct { int b; union { int c; }; }; } x = { .c = 1, .b = 2 }; int f(void) { return x.c; }",
    "struct p { int x, y; } a[] = { 1, 2, 3, 4, { 5 }, [7].y = 3 }; _Static_assert(sizeof a == 64, \"\");",
    "char s[] = \"abc\", t[2][4] = { \"abc\", { \"de\" } }; int n[sizeof s == 4 ? 1 : -1];",
    "void *f(int x) { return x ? 0 : (void *)0; } int (*g)(void) = 0; void *p = sizeof(int) - sizeof(int);",
    "void f(int n) { int a[n][n]; int (*p)[n] = a; p[1][2] = sizeof a; }",
    "int f(void) { __label__ l; void *p = &&l; goto *p; l: return 0; }",
    "enum e; enum e *p; enum e { A }; enum e x = 1; int *q = 0; unsigned *r = &x;",
    "void f(void *p) { int *q = p; p = q; const void *r = q; (void)r; (void)(q == p); }",
    "struct s; struct s *g(void); void f(struct s **p) { *p = g(); }",
    "#pragma pack(1)\nstruct a { char c; int i; };\n#pragma pack()\nstruct b { char c; int i; };\nint x[sizeof(struct a) == 5 && sizeof(struct b) == 8 ? 1 : -1];",
    "int f(int); int g(void) { extern int f(int); return f(1) + ({ int f = 1; f; }); }",
    "static int v[4]; static int *w = v + 2, *x = &v[1]; static long d = (long)v; void f(void) { static int *y = &v[3]; (void)y; }",
    "void g(int a[static 3], int f(void)); void h(int *a, int (*f)(void)) { g(a, f); }",
    "typedef int v4 __attribute__((vector_size(16))); v4 f(v4 a, v4 b) { v4 c = a + b; c[1] = 2; return -c * 3; }",
    "void f(int n) { { int a[n]; l: ; goto l; } { int b[n]; goto m; } m: ; for (;;) { int c[n]; if (n) goto m; break; } }",
    "void f(int n) { int a[n]; switch (n) { case 1: ; int b[n]; } switch (n) { case 2: { int c[n]; } case 3: ; } }",
    "void f(int n) { { __label__ l; int a[n]; l: ; goto l; } { __label__ l; goto l; l: ; } }",
    "extern inline __attribute__((gnu_inline)) int f(void) { return 1; } int f(void) { return 2; }",
    "void f(unsigned x, signed char y) { switch (x) { case -1: case 0xfffffffe: ; } switch (y) { case -128 ... -1: case 0 ... 127: ; } }",
    "int f(union { int a; }); int f(int a);",
    ("typedef int v[4] __attribute__((aligned(16))); typedef v w; w x; struct { char c; w a[2]; } y; int a[sizeof y == 48 ? 1 : -1];"
     " int b[_Alignof(w) == 16 && _Alignof(w[2]) == 16 ? 1 : -1];"),
    "int x; __typeof__(x) *p = &x; __auto_type q = &x; void f(void) { p = q; }",
    ("void f(int n, ...) { __builtin_va_list a, b; __builtin_va_start(a, n); __builtin_va_copy(b, a); __builtin_va_end(a); __builtin_va_end(b); }"
     " void g(__builtin_va_list a) { (void)__builtin_va_arg(a, int); __builtin_vprintf(\" \", a); }"),
    ("int f(double d, float g, int i, unsigned long *p) { return __builtin_isnan(g) + __builtin_isless(d, i) + __builtin_add_overflow(i, 1L, p)"
     " + __builtin_fpclassify(0, 1, 2, 3, 4, d) + __builtin_sadd_overflow(i, i, &i) + __builtin_memcmp(p, &d, 8) + __builtin_printf(\"%d\", i); }"),
    ("int x; void *f(int **p, void *q) { x = __sync_fetch_and_add(&x, 1) + __atomic_fetch_or(&x, 1, 5); __atomic_store_n(p, 0, 0); __sync_synchronize();"
     " int *r = __atomic_load_n(p, 0); __atomic_load(p, &r, 0); return __sync_val_compare_and_swap(&q, 0, r); }"),
    ("typedef int v4 __attribute__((vector_size(16))); typedef float f4 __attribute__((vector_size(16)));"
     " v4 f(v4 a, f4 b) { b = __builtin_shuffle(b, a); a = __builtin_shufflevector(a, a, 0, 5, 2, -1); return a + __builtin_convertvector(b, v4); }"),
    "void f(int x, long y, char *p) { __asm__(\"%[a] %w1 %%[b]\" : [a]\"=&r\"(x), \"+m,r\"(*p) : \"%[a],0\"(y), \"ri,m\"(3), \"m\"(*p) : \"cc\", \"memory\"); }",
    "void f(int x) { __asm__(\"\" : \"=r\"((unsigned)x) : \"0\"(x)); __asm__ goto(\"%l[out]\" : : \"i\"(1) : : out); out: ; }",
    ("void *g(void *, char *, unsigned long) __attribute__((nonnull(1, 2), alloc_size(3), returns_nonnull, access(read_only, 2, 3), malloc));"
     " void f(const char *, ...) __attribute__((format(printf, 1, 2), nonnull)); extern int x __attribute__((aligned, section(\".x\"), visibility(\"hidden\")));"),
    "void done(int *); void f(void) { int x __attribute__((cleanup(done), aligned(1 << 4), unused)) = 1; (void)x; }",
    "void (*f)(char *, int (*)(int)) __attribute__((nonnull(1, 2))); typedef void *g(int) __attribute__((alloc_size(1))); struct s { int x __attribute__((aligned(8))); };",
    "enum { A = 200 } __attribute__((mode(QI))) x; __attribute__((nonnull(2))) void h(int, int *), k(int, int *);",
]


def check(source: str, std: str = "gnu17") -> tuple[c.TranslationUnit, types.TypeInfo]:
    unit = polycparser.parse(source, std=std, preprocess=False)
    return unit, types.check(unit)


def gcc_lines(gcc: str, source: str, *options: str) -> set[int]:
    r = subprocess.run([gcc, *options, "-std=gnu17", "-x", "c", "-"], input=source, capture_output=True, encoding="utf-8")
    return {int(m) for m in re.findall(r"^<stdin>:(\d+):\d+: (?:error|warning): ", r.stderr, re.M)}


def reports(source: str, **options: t.Any) -> list[str]:
    warnings: list[polycparser.Diagnostic] = []
    options = {"types": True, "warnings": warnings, "preprocess": False, "filename": "t.c", **options}
    try:
        polycparser.parse(source, **options)
    except polycparser.CSemanticError as e:
        warnings += e.diagnostics
    return [str(d) for d in warnings]


def main() -> None:
    failures: list[str] = []
    source = DECLS + "void test(void) {\n" + "".join(f"  {e};\n" for e, _ in TYPES) + "}\n"
    unit, info = check(source)
    failures += [str(r) for r in info.reports]
    [body] = [d.function.body for d in unit.decls if isinstance(d, c.FuncDef)]
    for (e, want), s in zip(TYPES, body):
        got = str(info.type_of(t.cast(t.Any, s).stmt.expr))
        if got != want:
            failures.append(f"{e}: {got}, not {want}")
    for snippet, want_reports in REPORTS:
        try:
            found = check(snippet)[1].reports
        except polycparser.CSyntaxError as e:
            failures.append(f"{snippet!r}: {e}")
            continue
        got_reports = [f"{r.severity}[{r.code}]: {r.message}" for r in found]
        if got_reports != want_reports:
            failures.append(f"{snippet!r}\n  expected {want_reports}\n  got      {got_reports}")
    for snippet in GOOD:
        try:
            if found := check(snippet)[1].reports:
                failures.append(f"{snippet!r}: {found}")
        except polycparser.CSyntaxError as e:
            failures.append(f"{snippet!r}: {e}")
    assert not failures, "\n".join(failures)
    codes = {m[1] for _, rs in REPORTS for r in rs if (m := re.search(r"\[(\w+)\]", r))}
    assert codes == set(types.CODES), set(types.CODES) - codes
    assert all(types.is_warning(m[2]) == (m[1] == "warning") for _, rs in REPORTS for r in rs if (m := re.match(r"(\w+)\[(\w+)\]", r)))

    # The options of parse: errors raise, warnings go to the list, and werror and disable take the names and codes
    bad = "struct s { int a; } x;\nint *p = 1;\nint f(void) { return x.b; }\nvoid g(void) { break; }\n"
    pointer = "t.c:2:10: warning[PC1052]: initialization of 'int *' from 'int' makes pointer from integer without a cast"
    member = "t.c:3:22: error[PC1002]: 'struct s' has no member named 'b'"
    broken = "t.c:4:16: error[PC0801]: break statement not within loop or switch"
    assert reports(bad) == [pointer, member, broken], reports(bad)
    assert reports(bad, types=False) == [broken]
    assert reports(bad, check=False) == [pointer, member]
    assert reports(bad, disable=["int-conversion"]) == reports(bad, disable=["PC1052"]) == [member, broken]
    for werror in (True, ["int-conversion"], ["PC1052"]):
        assert reports(bad, werror=werror)[0] == pointer.replace("warning", "error")
    try:
        reports(bad, disable=["no-such-member"])
    except ValueError:
        pass
    else:
        raise AssertionError("an error was disabled")
    # Located in the source, and no warnings for system headers
    header = '# 1 "s.h" 1 3\nstatic int *p = 1;\nstruct s x;\n# 3 "t.c" 2\nint *q = 1;\n'
    assert reports(header) == [pointer.replace("t.c:2:10", "t.c:3:10"), "s.h:2:10: error[PC1003]: storage size of 'x' isn't known"], reports(header)

    # The types are asked for with a TypeInfo
    info = polycparser.TypeInfo()
    unit = polycparser.parse("struct s { char c; int i : 3; int j : 30; long l; } x; long y = 1 + 2L;", preprocess=False, types=info)
    assert info.unit is unit and info.reports == []
    init = t.cast(t.Any, unit.decls[1]).decl.inits[0].init.value
    assert info.type_of(init) == types.LONG and str(info.type_of(init.left)) == "int"
    assert isinstance(info.type_of(c.IntConst("1")), types.Unknown)
    unit, info = check("struct s { char c; int i : 3; int j : 30; long l; } x; void f(void) { x; }")
    ty = info.type_of(t.cast(t.Any, unit.decls[1]).function.body[0].stmt.expr)
    assert isinstance(ty, types.Record) and types.sizeof(ty) == 16 and types.alignof(ty) == 8
    assert [(m.name, m.offset, m.bit_offset, m.bits) for m in ty.decl.members or ()] == [("c", 0, 0, None), ("i", 1, 0, 3), ("j", 4, 0, 30), ("l", 8, 0, None)]

    # Dialects: C89 has implicit functions, C23 does not
    call = "int f(void) { return g(); }"
    constant = "constexpr struct s { int x; } v = { 1 }; int a[v.x]; void f(int k) { switch (k) case v.x: ; }"
    assert check(constant, "gnu23")[1].reports == []
    assert [r.message for r in check(constant + " void g(void) { v.x = 1; }", "gnu23")[1].reports] == ["assignment of read-only member 'x'"]
    assert [r.severity for r in check(call, "gnu89")[1].reports] == [] and [r.severity for r in check(call, "gnu23")[1].reports] == ["error"]

    # C23: a struct, union or enum may be defined again with the same members, and is the same type in another scope
    same = "struct s { int x; struct { int a; }; } a; struct s { int x; struct { int a; }; } b; enum e { A, B = 3 }; enum e { A, B = 3 };"
    assert reports(same + "void f(void) { struct s { int x; struct { int a; }; } c = a; enum e { A, B = 3 } *p; enum e *q = p; b = c; }", std="gnu23") == []
    for other, code in (("struct s { int x; }", "PC0712"), ("enum e { A, B = 4 }", "PC0713")):
        assert any(code in r for r in reports(same + other + ";", std="gnu23"))
    assert any("PC0712" in r for r in reports(same, std="gnu17"))
    for source, wrong in (("constexpr volatile int x = 1;", "invalid qualifiers for 'constexpr' object"),
                          ("struct v { volatile int a; }; constexpr struct v x = { 1 };", "invalid qualifiers for field of 'constexpr' object")):
        assert [r.message for r in check(source, "gnu23")[1].reports] == [wrong]
    # In C23, `f(a) int a; { }` does not say what its arguments are either
    assert check("static int b(a) int a; { return a; } int c(void) { return b(1); }", "gnu23")[1].reports == []

    # A comma that is not evaluated: only since C99 does it leave a constant expression, here a null pointer constant
    comma = "int *a; long *c; void f(void) { c = 1 ? a : (void *)(1 ? 0L : (0, 0L)); }"
    assert [r.code for r in check(comma)[1].reports] == ["PC1053"] and check(comma, "gnu89")[1].reports == []

    # Sources made to take long, or much memory
    n = 3000
    for src in (
        "int x = " + "(" * n + "1" + ")" * n + ";", "int x = " + "1+" * n + "1;", "int f(int); int x(void) { return " + "f(" * n + "1" + ")" * n + "; }",
        "int " + "*" * n + "x; int " + "*" * n + "x; int y = x;", "int x" + "[1]" * n + "; char x" + "[1]" * n + ";",
        # A type that takes 2 ** 60 words
        "typedef int T0(int);" + "".join(f"typedef T{k} *T{k + 1}(T{k} *, T{k} *);" for k in range(60)) + " T60 *a; int b = a; T59 *c = a;",
        "int a0;" + "".join(f"__typeof__(&a{k}) a{k + 1};" for k in range(n)),
        "".join(f"struct S{k} {{" for k in range(n)) + "int z;" + "".join(f"}} m{k};" for k in range(n)),
        "".join(f"struct {{ int a{k}; " for k in range(200)) + "int z;" + "};" * 200,
        "unsigned long x = 1ul << 99999999999; __int128 y = 1 << (unsigned)-1; int w[1000000000][1000000000][1000000000][100000000];",
        "int a[] = { [0 ... 2000000000] = 1 }; int b = sizeof a;", "int x = " + "9" * 5000 + "; int y = 0x" + "f" * 100000 + ";",
        "int x[] = " + "{" * n + "1" + "}" * n + ";",
    ):
        types.check(polycparser.parse(src, preprocess=False, check=False))

    if gcc := os.environ.get("POLYCPARSER_GCC"):
        for snippet, _ in REPORTS:
            # (Some reports are only of a compilation: that of va_start)
            if not gcc_lines(gcc, snippet, "-S", "-o", "-"):
                print(f"GCC accepts {snippet!r}")
        for snippet in GOOD:
            if gcc_lines(gcc, snippet, "-fsyntax-only"):
                print(f"GCC reports {snippet!r}")
    print("test_types: ok")


if __name__ == "__main__":
    main()
