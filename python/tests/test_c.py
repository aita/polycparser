"""End-to-end test of the C grammar (grammar/c.polypact).

Checks the AST of expressions, declarations and statements, typedef names and their scopes, which
dialect accepts what (C89 to C23, with and without GNU extensions), and error messages.
"""

from polycparser import _parse_unit, c
from polycparser.c import FuncDef, ParseError, Std

ALL = [(std, gnu) for std in Std for gnu in (False, True)]


def parse(src: str, std: Std = Std.C17, gnu: bool = False, typedefs: tuple[str, ...] = ()) -> c.TranslationUnit:
    return _parse_unit(src, c.Features(std=std, gnu=gnu), typedefs)


def sx(src: str, std: Std = Std.C17, gnu: bool = False, typedefs: tuple[str, ...] = ()) -> str:
    return c.to_sexp(parse(src, std=std, gnu=gnu, typedefs=typedefs))


def body(src: str, std: Std = Std.C17, gnu: bool = False, typedefs: tuple[str, ...] = ()) -> list[str]:
    """The block items of `void f(void) { src }`."""
    u = parse("void f(void) {" + src + "}", std=std, gnu=gnu, typedefs=typedefs)
    f = u.decls[0]
    assert isinstance(f, FuncDef)
    return [c.to_sexp(b) for b in f.function.body]


def expr(e: str, typedefs: tuple[str, ...] = (), std: Std = Std.C17, gnu: bool = False) -> str:
    [s] = body(e + ";", std=std, gnu=gnu, typedefs=typedefs)
    assert s.startswith("(BStmt :stmt (ExprStmt :expr (Some ") and s.endswith(")))"), s
    return s[len("(BStmt :stmt (ExprStmt :expr (Some "):-3]


def accepts(src: str, std: Std, gnu: bool) -> bool:
    try:
        parse(src, std=std, gnu=gnu)
        return True
    except ParseError:
        return False


def dialects(src: str) -> set[str]:
    """The dialects that accept src, as names like `c99` and `gnu99`."""
    return {("gnu" if g else "c") + s.name[1:] for s, g in ALL if accepts(src, s, g)}


def from_(first: str, gnu_from: str | None = None) -> set[str]:
    """The dialects from `first` on (`c99`), plus the GNU ones from `gnu_from` on."""
    names = [s.name[1:] for s in Std]
    out = {"c" + n for n in names[names.index(first[1:]):]} | {"gnu" + n for n in names[names.index(first[1:]):]}
    if gnu_from is not None:
        out |= {"gnu" + n for n in names[names.index(gnu_from[3:]):]}
    return out


EVERY = from_("c89")
GNU = {"gnu" + s.name[1:] for s in Std}

# ---------------- Expressions ----------------

assert expr("a + b * c") == '(Binary :op Add :left (Ident :name "a") :right (Binary :op Mul :left (Ident :name "b") :right (Ident :name "c")))'
assert expr("a - b - c") == '(Binary :op Sub :left (Binary :op Sub :left (Ident :name "a") :right (Ident :name "b")) :right (Ident :name "c"))'
assert expr("a = b = c") == '(AssignExpr :op Assign :target (Ident :name "a") :value (AssignExpr :op Assign :target (Ident :name "b") :value (Ident :name "c")))'
assert expr("a ? b : c ? d : e") == \
    '(Cond :cond (Ident :name "a") :if_true (Ident :name "b") :if_false (Cond :cond (Ident :name "c") :if_true (Ident :name "d") :if_false (Ident :name "e")))'
assert expr("a, b") == '(Comma :left (Ident :name "a") :right (Ident :name "b"))'
assert expr("*p++") == '(Unary :op Deref :arg (PostInc :arg (Ident :name "p")))'
assert expr("-~!x") == '(Unary :op Neg :arg (Unary :op BitNot :arg (Unary :op LogNot :arg (Ident :name "x"))))'
assert expr("a[i].f->g(1, 2)") == \
    '(Call :callee (PtrMember :base (Member :base (Index :base (Ident :name "a") :index (Ident :name "i")) :field "f") :field "g") :args [(IntConst :text "1") (IntConst :text "2")])'
assert expr("x += 0x1fUL") == '(AssignExpr :op AddAssign :target (Ident :name "x") :value (IntConst :text "0x1fUL"))'
assert expr("1.5e3f + .5 + 0x1p-3") == \
    '(Binary :op Add :left (Binary :op Add :left (FloatConst :text "1.5e3f") :right (FloatConst :text ".5")) :right (FloatConst :text "0x1p-3"))'
assert expr('"ab" u8"cd"') == '(StringLit :parts ["\\"ab\\"" "u8\\"cd\\""])'
assert expr("sizeof x + sizeof(int)") == \
    '(Binary :op Add :left (SizeofExpr :arg (Ident :name "x")) :right (SizeofType :ty {TypeName :specs [(SType :spec Int)] :decl None}))'
assert expr("_Generic(x, int: 1, default: 0)").startswith('(Generic :control (Ident :name "x") :assocs [(AssocType')
# Cast versus parenthesized expression, decided by the typedef name
assert expr("(T)*p", ("T",)) == \
    '(Cast :ty {TypeName :specs [(SType :spec (TypedefName :name "T"))] :decl None} :arg (Unary :op Deref :arg (Ident :name "p")))'
assert expr("(a)*p") == '(Binary :op Mul :left (Ident :name "a") :right (Ident :name "p"))'
assert expr("(struct pt){ .x = 1, [2] = 3, }").startswith("(CompoundLit :storage [] :ty")
# A typedef name can be a member name
assert expr("s.T + p->T", ("T",)) == '(Binary :op Add :left (Member :base (Ident :name "s") :field "T") :right (PtrMember :base (Ident :name "p") :field "T"))'
# C23
assert expr("true && nullptr", std=Std.C23) == "(Binary :op LogAnd :left (BoolConst :value true) :right Nullptr)"
assert expr("1'000'000wb", std=Std.C23) == "(IntConst :text \"1'000'000wb\")"
assert expr("(static int){1}", std=Std.C23).startswith("(CompoundLit :storage [Static]")
# GNU
assert expr("({ int y = 1; y; })", gnu=True).startswith("(StmtExpr :body [(BDecl")
assert expr("a ?: b", gnu=True) == '(Elvis :cond (Ident :name "a") :if_false (Ident :name "b"))'
assert expr("&&lab", gnu=True) == '(LabelAddr :label "lab")'
assert expr("__builtin_offsetof(struct s, a.b[2])", gnu=True) == \
    '(Offsetof :ty {TypeName :specs [(SType :spec (StructSpec :kind Struct :attrs [] :tag (Some "s") :fields None))] ' \
    ':decl None} :path [(OField :name "a") (OField :name "b") (OIndex :index (IntConst :text "2"))])'
assert expr("__extension__ 1", gnu=True) == '(IntConst :text "1")'

# ---------------- Declarations ----------------

assert sx("int x, *y = 0, z[10];").count("InitDeclarator") == 3
assert '(DName :name "signal")' in sx("void (*signal(int sig, void (*func)(int)))(int);")
assert "{Declarator :pointers [[Const] [Volatile Restrict]] :direct (DName :name \"p\")}" in sx("int *const *volatile restrict p;")
assert ":specs [(SStorage :storage Static) (SFunc :spec Inline) (SFunc :spec Noreturn) (SType :spec Void)]" in sx("static inline _Noreturn void die(void);")
assert "{ArrayBound :quals [Const] :static true :size (Size :value (Ident :name \"n\"))}" in sx("void g(int n, int a[static const n]);")
assert '(DOldFunc :inner (DName :name "f") :names ["a" "b"])' in sx("int f(a, b) int a; int b; { return a + b; }")
assert '(DOldFunc :inner (DName :name "f") :names [])' in sx("int f();")
assert '(DFunc :inner (DName :name "f") :params {Params :params [] :variadic false})' in sx("int f();", std=Std.C23)
assert "(Enumerator :name \"BLUE\"" not in sx("enum color { RED, GREEN = 2, BLUE, };")  # it is a record
assert '{Enumerator :name "BLUE" :attrs [] :value None}' in sx("enum color { RED, GREEN = 2, BLUE, };")
assert ':underlying (Some [(SType :spec Unsigned) (SType :spec Char)])' in sx("enum E : unsigned char { A };", std=Std.C23)
assert ':message None' in sx("static_assert(1);", std=Std.C23)
assert "(SAttr :attr (StdAttribute :items [{AttrItem :prefix (Some \"gnu\") :name \"packed\" :args None}]))" in \
    sx("struct [[gnu::packed]] s { int a; };", std=Std.C23) or \
    "StdAttribute :items [{AttrItem :prefix (Some \"gnu\") :name \"packed\"" in sx("struct [[gnu::packed]] s { int a; };", std=Std.C23)
assert ':attrs [(StdAttribute :items [{AttrItem :prefix None :name "nodiscard" :args (Some (AttrTokens :tokens [(ATok :text "\\"why\\"")]))}])]' \
    in sx('[[nodiscard("why")]] int f(void);', std=Std.C23)
assert "(GnuAttribute :items [{AttrItem :prefix None :name \"aligned\" :args (Some (AttrExprs :args [(IntConst :text \"8\")]))}])" in \
    sx("int x __attribute__((aligned(8)));", gnu=True)
assert ':asm_name (Some ["\\"real_name\\""])' in sx('int x asm("real_name");', gnu=True)
assert "(SType :spec Int128)" in sx("__int128 x;", gnu=True)
assert "Typeof :unqual false :arg (TypeofExpr" in sx("typeof(1 + 2) x;", std=Std.C23)
assert "(SType :spec (BitInt :width (IntConst :text \"7\")))" in sx("_BitInt(7) x;", std=Std.C23)
assert "(SStorage :storage Auto)" in sx("auto x = 1;", std=Std.C23)

# ---------------- Typedef names and scopes ----------------

src = """
typedef unsigned long size_t;
typedef struct node { int v; struct node *next; } node, *link;
size_t length(link l) { size_t n = 0; for (; l; l = l->next) n++; return n; }
"""
assert '(TypedefName :name "size_t")' in sx(src) and '(TypedefName :name "link")' in sx(src)
# Out of scope after the block
assert not accepts("void f(void) { typedef int T; } T x;", Std.C17, False)
# An inner ordinary declaration hides an outer typedef name; `T T;` declares a variable
b = body("int T; T = 1;", typedefs=("T",))
assert b[1] == '(BStmt :stmt (ExprStmt :expr (Some (AssignExpr :op Assign :target (Ident :name "T") :value (IntConst :text "1")))))', b
b = body("T T; T = 1;", typedefs=("T",))
assert b[0].startswith('(BDecl :decl (Declaration :attrs [] :specs [(SType :spec (TypedefName :name "T"))]'), b
assert b[1] == '(BStmt :stmt (ExprStmt :expr (Some (AssignExpr :op Assign :target (Ident :name "T") :value (IntConst :text "1")))))', b
# `unsigned T;` declares a variable named T, here as in `T T;`
assert body("unsigned T; T = 2;", typedefs=("T",))[1].startswith("(BStmt :stmt (ExprStmt")
assert body("T * x;", typedefs=("T",))[0].startswith('(BDecl :decl (Declaration :attrs [] :specs [(SType :spec (TypedefName :name "T"))]')
assert body("T * x;")[0] == '(BStmt :stmt (ExprStmt :expr (Some (Binary :op Mul :left (Ident :name "T") :right (Ident :name "x")))))'
# Parameters hide typedef names in the body, and only there
assert sx("typedef int T; int f(T T) { return T; } T y;").count('(TypedefName :name "T")') == 2
assert '(Return :value (Some (Binary :op Mul :left (Ident :name "T") :right (Ident :name "x"))))' in sx("typedef int T; int f(int T, int x) { return T * x; }")
# Prototype scope ends at `)`
assert '(TypedefName :name "T")' in sx("typedef int T; void g(int T); T z;").split("DName :name \"g\"")[1]
# Enumeration constants hide typedef names
assert '(Binary :op Mul :left (Ident :name "T") :right (Ident :name "x"))' in sx("typedef int T; void f(int x) { enum { T }; T * x; }")
# `for` scope
assert not accepts("void f(void) { for (typedef int T;;) ; T x; }", Std.C17, False)
# A typedef name as a label, in a goto and as a struct tag or member
assert accepts("typedef int T; void f(void) { T: goto T; struct T { T T; } s; s.T = 1; }", Std.C17, False)
# The declarator's scope starts right after it: `int T = sizeof(T)` uses the new T
assert '(SizeofExpr :arg (Ident :name "T"))' in sx("typedef int T; void f(void) { int T = sizeof(T); }")
# GNU predefined typedef names
assert '(TypedefName :name "__builtin_va_list")' in sx("__builtin_va_list ap;", gnu=True)

# ---------------- Statements ----------------

b = body("if (a) if (b) x(); else y(); do --i; while (i); for (int k = 0; k < 3; k++); "
         "switch (c) { case 1: case 2: break; default: ; } goto end; end: return;")
assert b[0] == '(BStmt :stmt (If :cond (Ident :name "a") :if_true (If :cond (Ident :name "b") :if_true (ExprStmt :expr (Some (Call :callee (Ident :name "x") :args []))) ' \
    ':if_false (Some (ExprStmt :expr (Some (Call :callee (Ident :name "y") :args []))))) :if_false None))', b[0]
assert b[2].startswith("(BStmt :stmt (For :init (ForDecl :decl (Declaration :attrs [] :specs [(SType :spec Int)]"), b[2]
assert '(Labeled :label LDefault :body (ExprStmt :expr None))' in b[3], b[3]
assert b[5] == '(BStmt :stmt (Labeled :label (LName :name "end") :body (Return :value None)))', b[5]
# C23 and GNU: labels are block items, also before declarations and at the end of a block
assert body("x: int y; z:", std=Std.C23) == [
    '(BLabel :attrs [] :label (LName :name "x"))',
    '(BDecl :decl (Declaration :attrs [] :specs [(SType :spec Int)] :inits [{InitDeclarator :decl '
    '{Declarator :pointers [] :direct (DName :name "y")} :asm_name None :attrs [] :init None}] :extension false :loc @1:18-1:24))',
    '(BLabel :attrs [] :label (LName :name "z"))',
]
# GNU statements
b = body("__label__ out; void inner(void) { } goto *p; case 1 ... 3: ; "
         "asm volatile (\"nop\" : \"=r\"(x) : \"r\"(y) : \"memory\"); out:;", gnu=True)
assert b[0] == '(BDecl :decl (LocalLabels :names ["out"]))', b[0]
assert b[1].startswith("(BFunc :function {FunctionDef"), b[1]
assert b[2] == '(BStmt :stmt (GotoPtr :target (Ident :name "p")))'
assert b[3] == '(BLabel :attrs [] :label (LCaseRange :first (IntConst :text "1") :last (IntConst :text "3")))', b[3]
assert b[5].startswith('(BStmt :stmt (AsmStmt :code {Asm :quals [AsmVolatile] :template ["\\"nop\\""] :sections [[(AsmOperand'), b[5]
# Directives stand between declarations, statements and members
assert sx("#pragma once\nint x;\nvoid f(void) {\n#if 1\nx = 1;\n#endif\n}\nstruct s {\n#define N 2\nint a[N];\n};\n").count("(Hash ") == 4

# ---------------- Dialects ----------------

# Keywords of later editions are identifiers in earlier ones
assert dialects("int bool, true, typeof;") == {"c89", "c99", "c11", "c17"}
assert dialects("int restrict = 1;") == {"c89", "gnu89"}
assert dialects("int inline = 1;") == {"c89"}
# `//` comments from c99, or with GNU
assert dialects("int x; // c\n") == EVERY - {"c89"}
# Declarations after statements in a block from c99, or with GNU
assert dialects("void f(void) { f(); int x; }") == EVERY - {"c89"}
# Implicit int: c89, and GNU C (GCC 13 takes it in every edition)
assert dialects("static x; f(void) { return 0; }") == {"c89"} | GNU
# K&R definitions until c17, and in GNU C
assert dialects("int f(a) int a; { return a; }") == EVERY - {"c23"}
# C99 features
assert dialects("void f(int n) { int a[n]; for (int i = 0; i < n; i++) a[i] = (int){i}; }") == EVERY - {"c89", "gnu89"}
assert dialects("struct s { int a; } x = { .a = 1 };") == EVERY - {"c89"}
assert dialects("int *restrict p;") == from_("c99")
# C11 keywords have reserved names, so they are keywords in every dialect (as in GCC)
assert dialects("_Static_assert(1, \"\"); _Alignas(8) int a; _Atomic int b; _Thread_local int c;") == EVERY
# C23
assert dialects("[[nodiscard]] int f(void);") == from_("c23", "gnu89")
assert dialects("constexpr int x = 1;") == from_("c23")
assert dialects("enum E : long { A };") == from_("c23", "gnu89")
assert dialects("void f(...);") == from_("c23", "gnu89")
assert dialects("int x = {};") == from_("c23", "gnu89")
# GNU extensions spelled with reserved names are in every dialect, as in GCC's -std=c89 ... c23
for src in [
    "int x __attribute__((unused)), __attribute__((unused)) y;",
    "__extension__ typedef long long ll; __typeof__(1) t; __inline__ int f(void) { return 0; }",
    "int x __asm__(\"y\"); void f(void) { __asm__ __volatile__ (\"nop\"); } __thread int t; int *__restrict p;",
    "int f(void) { return __extension__ ({ 1; }); }",
    "void f(void) { __builtin_va_list ap; int n = __builtin_offsetof(struct s, a); }",
    "int f(void) { return __builtin_offsetof(struct s, a->b); }",
    "__int128 x; _Float128 y; _Bool b; _Complex double z;",
]:
    assert dialects(src) == EVERY, (src, dialects(src))
# A directive between `if (x)`, `else`, `for (...)`, ... and the statement
src = "void f(int n) { if (n)\n#pragma a\nn = 1; else\n#pragma b\nn = 2; for (;;)\n#pragma c\n#pragma d\nfor (;;) ; }"
assert dialects(src) == EVERY
# The rest of GNU C is GNU only
for src in [
    "void f(void) { int x = ({ 1; }); }",
    "void f(void) { __label__ l; l: ; }",
    "int f(int x) { return x ?: 1; }",
    "void f(void) { void *p = &&l; l: goto *p; }",
    "struct s { };",
    "void f(int x) { switch (x) { case 1 ... 2: ; } }",
    "int a[] = { [0 ... 3] = 1 };",
    "struct s { ; int a; }; struct t { int a };",
]:
    assert dialects(src) == GNU, (src, dialects(src))

# ---------------- Errors ----------------

try:
    parse("int f(void) { return 1 }")
    raise AssertionError("expected an error")
except ParseError as e:
    assert str(e) == '1:24: expected ";" before "}"', str(e)

try:
    parse("void f(void) { f(); int x; }", std=Std.C89)
    raise AssertionError("expected an error")
except ParseError as e:
    assert str(e) == "1:16: a declaration after a statement needs C99 or GNU C", str(e)

# ---------------- A whole file ----------------

# A file of every kind of declaration, in each dialect that accepts its features
sample = """
typedef struct { const char *key; int value; } entry;
typedef int (*cmp_fn)(const void *, const void *);
static entry table[] = { { "a", 1 }, { "b", 2 } };
static int cmp(const void *a, const void *b) { return ((const entry *)a)->value - ((const entry *)b)->value; }
int lookup(const char *k, cmp_fn f) { entry e = { k, 0 }; (void)f; return e.value; }
"""
for std, gnu in ALL:
    u = parse(sample, std=std, gnu=gnu)
    assert len(u.decls) == 5, (std, gnu)

print("test_c: ok")
