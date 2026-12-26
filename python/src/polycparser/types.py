"""The types of a parsed translation unit: of its expressions, and the errors of types.

    unit = polycparser.parse_file("hello.c")
    info = polycparser.types.check(unit)
    info.type_of(expr)       # the Type of an expression of unit
    info.symbol_of(node)     # what a name refers to, or a declaration declares
    info.reports             # what the types do not allow, as GCC reports it

    unit = polycparser.parse_file("hello.c", types=True)   # raises CSemanticError for the errors

The types are those of a target (polycparser.targets), by default of GCC for x86-64 Linux: int has 32 bits, long and
pointers 64, long double is the x87 format, char is signed. The constants here (LONG, CHAR, ...) are of that one. The type of an expression is that before the conversions of its
context: the type of an array's name is an Array. TypeInfo.conversions_of has those conversions.

What the checker does not know has the type Unknown, and causes no reports: a builtin function
that it has no signature of, and all that follows from an error reported already.
"""

from __future__ import annotations

import bisect
import dataclasses
import functools
import math
import re
import struct
import typing as t
import unicodedata

from . import _builtins, c
from ._safety import AST_DEPTH, recursion_limit
from .targets import Target, X86_64_LINUX

__all__ = [
    "Array", "Complex", "Conversion", "Enum", "EnumDecl", "Floating", "Function", "Integer", "Member", "NullptrT", "Pointer", "Record",
    "RecordDecl", "Report", "Symbol", "Type", "TypeInfo", "Unknown", "Vector", "Void", "alignof", "check", "compatible", "converted", "sizeof",
]

# ---------------------------------------------------------------- Types

CONST, VOLATILE, RESTRICT, ATOMIC = 1, 2, 4, 8
_QUAL_NAMES = ((CONST, "const"), (VOLATILE, "volatile"), (RESTRICT, "restrict"), (ATOMIC, "_Atomic"))


@dataclasses.dataclass(unsafe_hash=True, kw_only=True, slots=True)
class Type:
    """The base of the types. They are not to be changed. str(...) gives the type as C writes it.

    quals: CONST, VOLATILE, RESTRICT and ATOMIC, or'ed. The qualifiers of an array are those of its elements."""

    quals: int = 0

    def __str__(self) -> str:
        return _spell(self, "")

    @property
    def is_const(self) -> bool:
        return bool(self.quals & CONST)


@dataclasses.dataclass(unsafe_hash=True, slots=True)
class Unknown(Type):
    """A type that is not known: no report follows from it."""


@dataclasses.dataclass(unsafe_hash=True, slots=True)
class Void(Type):
    pass


@dataclasses.dataclass(unsafe_hash=True, slots=True)
class NullptrT(Type):
    """The type of C23's nullptr."""


@dataclasses.dataclass(unsafe_hash=True, slots=True)
class Integer(Type):
    """An integer type, _Bool included. bits: its width; size: in bytes; rank: that of the conversions."""

    name: str
    bits: int
    size: int
    signed: bool
    rank: int


@dataclasses.dataclass(unsafe_hash=True, slots=True)
class Floating(Type):
    name: str
    size: int
    rank: int


@dataclasses.dataclass(unsafe_hash=True, slots=True)
class Complex(Type):
    of: Floating | Integer


@dataclasses.dataclass(unsafe_hash=True, slots=True)
class Pointer(Type):
    """size: in bytes, if it is not that of the target's pointers (Microsoft's __ptr32)."""

    to: Type
    size: int = 0
    weight: int = dataclasses.field(init=False, compare=False, repr=False)  # how many types it is made of

    def __post_init__(self) -> None:
        self.weight = 1 + _weight(self.to)


@dataclasses.dataclass(unsafe_hash=True, slots=True)
class Array(Type):
    """length: None if it is not given, or if it is not constant (vla)."""

    of: Type
    length: int | None = None
    vla: bool = False
    align: int = dataclasses.field(default=0, compare=False, repr=False)  # if a typedef gives it, or its elements, another
    varies: bool = dataclasses.field(default=False, compare=False, repr=False)  # the length is known to be no constant (with one: GCC knows it all the same)
    weight: int = dataclasses.field(init=False, compare=False, repr=False)  # how many types it is made of

    def __post_init__(self) -> None:
        self.weight = 1 + _weight(self.of)


@dataclasses.dataclass(unsafe_hash=True, slots=True)
class Vector(Type):
    """GNU's __attribute__((vector_size(n)))."""

    of: Type
    length: int


@dataclasses.dataclass(unsafe_hash=True, slots=True)
class Function(Type):
    """params: None for `f()` before C23, and for definitions in the style of K&R. convention: the calling convention that
    it is declared with ("stdcall", "ms_abi", ...), whatever that means on the target; types are equal without it."""

    returns: Type
    params: tuple[Type, ...] | None
    variadic: bool = False
    convention: str = dataclasses.field(default="", compare=False)
    weight: int = dataclasses.field(init=False, compare=False, repr=False)  # how many types it is made of

    def __post_init__(self) -> None:
        self.weight = 1 + _weight(self.returns) + sum(map(_weight, self.params or ()))


@dataclasses.dataclass(eq=False, slots=True)
class Member:
    """A member of a struct or union. name: None for an anonymous struct or union, and for a bit-field without a
    name. offset: in bytes; bits: the width of a bit-field, which starts at bit_offset after offset."""

    name: str | None
    type: Type
    bits: int | None = None
    offset: int = 0
    bit_offset: int = 0
    align: int = 0
    type_align: int = 0  # that of its type, if a typedef changes it
    packed: bool = False


@dataclasses.dataclass(eq=False, slots=True)
class RecordDecl:
    """A struct or union: every Record of it refers to the same RecordDecl. members: None while it is not complete."""

    kind: str  # "struct" or "union"
    tag: str | None
    members: list[Member] | None = None
    size: int | None = None  # None: not complete, or not known
    align: int = 1
    flexible: bool = False
    transparent: bool = False
    required: int = 1  # the alignment that Microsoft's compiler does not let #pragma pack take away
    pointer: int = 8  # the size of pointers of the target
    # The member with each name, or the anonymous one that it is in
    names: dict[str, Member] = dataclasses.field(default_factory=dict, repr=False)
    depth: int = 0  # of anonymous members in anonymous members
    same: RecordDecl | None = dataclasses.field(default=None, repr=False)  # C23: the first with this tag and the same members, if another

    def find(self, name: str) -> tuple[Member, ...] | None:
        """The way to the member with this name: it, or the anonymous members around it and it."""
        way: list[Member] = []
        d = self
        while (m := d.names.get(name)) is not None:
            way.append(m)
            if m.name is not None or not isinstance(m.type, Record):
                return tuple(way)
            d = m.type.decl
        return None


@dataclasses.dataclass(unsafe_hash=True, slots=True)
class Record(Type):
    decl: RecordDecl


@dataclasses.dataclass(eq=False, slots=True)
class EnumDecl:
    tag: str | None
    underlying: Integer | None = None  # None: not complete
    fixed: bool = False
    #: The enumerators and their values (None: not known), once complete
    values: dict[str, int | None] = dataclasses.field(default_factory=dict, repr=False)
    same: EnumDecl | None = dataclasses.field(default=None, repr=False)  # as of RecordDecl


@dataclasses.dataclass(unsafe_hash=True, slots=True)
class Enum(Type):
    decl: EnumDecl


def _weight(ty: Type) -> int:
    return ty.weight if isinstance(ty, (Pointer, Array, Function)) else 1


UNKNOWN = Unknown()
VOID = Void()
NULLPTR_T = NullptrT()
BOOL = Integer("_Bool", 1, 1, False, 0)
CHAR = Integer("char", 8, 1, True, 1)
SCHAR = Integer("signed char", 8, 1, True, 1)
UCHAR = Integer("unsigned char", 8, 1, False, 1)
SHORT = Integer("short int", 16, 2, True, 2)
USHORT = Integer("short unsigned int", 16, 2, False, 2)
INT = Integer("int", 32, 4, True, 3)
UINT = Integer("unsigned int", 32, 4, False, 3)
LONG = Integer("long int", 64, 8, True, 4)
ULONG = Integer("long unsigned int", 64, 8, False, 4)
LLONG = Integer("long long int", 64, 8, True, 5)
ULLONG = Integer("long long unsigned int", 64, 8, False, 5)
INT128 = Integer("__int128", 128, 16, True, 6)
UINT128 = Integer("__int128 unsigned", 128, 16, False, 6)
FLOAT = Floating("float", 4, 10)
DOUBLE = Floating("double", 8, 20)
LDOUBLE = Floating("long double", 16, 30)
_UNSIGNED = {CHAR: UCHAR, SCHAR: UCHAR, SHORT: USHORT, INT: UINT, LONG: ULONG, LLONG: ULLONG, INT128: UINT128,
             # Of other targets
             Integer("char", 8, 1, False, 1): UCHAR, Integer("long int", 32, 4, True, 4): Integer("long unsigned int", 32, 4, False, 4)}
_EXT_FLOATS = {
    "_Float16": Floating("_Float16", 2, 5), "__fp16": Floating("__fp16", 2, 4), "__bf16": Floating("__bf16", 2, 3),
    "_Float32": Floating("_Float32", 4, 11), "_Float32x": Floating("_Float32x", 8, 19), "_Float64": Floating("_Float64", 8, 22),
    "_Float64x": Floating("_Float64x", 16, 31), "__float80": LDOUBLE, "__float128": Floating("_Float128", 16, 40),
    "_Float128": Floating("_Float128", 16, 40), "__ibm128": Floating("__ibm128", 16, 29),
    "_Decimal32": Floating("_Decimal32", 4, 50), "_Decimal64": Floating("_Decimal64", 8, 51),
    "_Decimal128": Floating("_Decimal128", 16, 52),
}
_CHAR_PTR = Pointer(CHAR)


def _spell(ty: Type, inner: str) -> str:
    """ty around inner, the declarator so far."""
    quals = " ".join(n for q, n in _QUAL_NAMES if ty.quals & q)
    if isinstance(ty, Pointer):
        quals = f"__ptr{8 * ty.size} {quals}".rstrip() if ty.size else quals
        text = "*" + quals + (" " if quals and inner else "") + inner
        if isinstance(ty.to, (Array, Function)):
            text = f"({text})"
        return _spell(ty.to, text)
    if isinstance(ty, Array):
        return _spell(ty.of, f"{inner}[{'*' if ty.vla else '' if ty.length is None else ty.length}]")
    if isinstance(ty, Function):
        if ty.convention in _REGISTERS:
            inner = f"(__{ty.convention} {inner[1:]}" if inner[:1] == "(" else f"__{ty.convention} {inner}"
        params = "" if ty.params is None else ", ".join([str(p) for p in ty.params] + (["..."] if ty.variadic else [])) or "void"
        return _spell(ty.returns, f"{inner}({params})")
    if isinstance(ty, (Integer, Floating)):
        name = ty.name
    elif isinstance(ty, Complex):
        name = f"_Complex {ty.of}"
    elif isinstance(ty, Vector):
        name = f"__vector({ty.length}) {ty.of}"
    elif isinstance(ty, Record):
        name = f"{ty.decl.kind} {ty.decl.tag or '<anonymous>'}"
    elif isinstance(ty, Enum):
        name = f"enum {ty.decl.tag or '<anonymous>'}"
    elif isinstance(ty, Void):
        name = "void"
    elif isinstance(ty, NullptrT):
        name = "nullptr_t"
    else:
        name = "<unknown>"
    if quals:
        name = f"{quals} {name}"
    return f"{name} {inner}" if inner and inner[0] != "[" else name + inner


def qualified(ty: Type, quals: int) -> Type:
    """ty with these qualifiers too."""
    if not quals:
        return ty
    if isinstance(ty, Array):
        return dataclasses.replace(ty, of=qualified(ty.of, quals))
    if ty.quals | quals == ty.quals or isinstance(ty, (Function, Unknown)):
        return ty
    return dataclasses.replace(ty, quals=ty.quals | quals)


_UNQUALIFIED = {dataclasses.replace(x, quals=q): x for x in (
    VOID, BOOL, CHAR, SCHAR, UCHAR, SHORT, USHORT, INT, UINT, LONG, ULONG, LLONG, ULLONG, FLOAT, DOUBLE) for q in (1, 2, 3)}


_BASIC = (Void, Integer, Floating)


def unqualified(ty: Type) -> Type:
    """ty without the qualifiers at its top (of an array: of its elements)."""
    if isinstance(ty, Array):
        of = unqualified(ty.of)
        return ty if of is ty.of else dataclasses.replace(ty, of=of)
    if not ty.quals:
        return ty
    return isinstance(ty, _BASIC) and _UNQUALIFIED.get(ty) or dataclasses.replace(ty, quals=0)


# A type that is made of more types than this (beside the parameters of one function) is Unknown. With typedefs, a few lines
# can make one of billions.
_MAX_WEIGHT = 2000
# So is a struct with more anonymous ones around each other than this
_MAX_ANONYMOUS = 100


def _limited(ty: Type) -> Type:
    return UNKNOWN if _weight(ty) > _MAX_WEIGHT + (len(ty.params or ()) if isinstance(ty, Function) else 0) else ty


def _bit_field(ty: Type, bits: int | None, declared: bool) -> Type:
    """The type of the value of a bit-field, which GCC takes for a type with this width. declared: only if it fits in an int."""
    n = _int_of(ty)
    if bits is None or not isinstance(n, Integer) or bits == n.bits or n is BOOL or declared and bits > 32:
        return ty
    return Integer(f"{n.name}:{bits}", bits, n.size, n.signed, n.rank)


def _element(ty: Type) -> Type:
    while isinstance(ty, Array):
        ty = ty.of
    return ty


def _quals_of(ty: Type) -> int:
    while isinstance(ty, Array):
        ty = ty.of
    return ty.quals


def sizeof(ty: Type, target: Target = X86_64_LINUX) -> int | None:
    """The size of a type in bytes; None if it is not complete, not constant or not known. As in GNU C, void and
    functions have the size 1. target: that of the types (or ask TypeInfo.sizeof)."""
    return _size(ty, target.pointer)


def alignof(ty: Type, target: Target = X86_64_LINUX) -> int | None:
    """The alignment of a type in bytes; None if it is not known."""
    return _align(ty, target.pointer, target.bit_int_aligned)


def _size(ty: Type, pointer: int) -> int | None:
    if isinstance(ty, (Integer, Floating)):
        return ty.size
    if isinstance(ty, (Pointer, NullptrT)):
        return isinstance(ty, Pointer) and ty.size or pointer
    if isinstance(ty, Array):
        n = _size(ty.of, pointer)
        return None if n is None or ty.length is None else n * ty.length
    if isinstance(ty, Record):
        return ty.decl.size
    if isinstance(ty, Enum):
        return ty.decl.underlying.size if ty.decl.underlying is not None else None
    if isinstance(ty, Complex):
        return 2 * ty.of.size
    if isinstance(ty, Vector):
        n = _size(ty.of, pointer)
        return None if n is None else n * ty.length
    if isinstance(ty, (Void, Function)):
        return 1
    return None


def _align(ty: Type, pointer: int, bit_int: int) -> int | None:
    while isinstance(ty, Array):
        if ty.align:
            return ty.align
        ty = ty.of
    if isinstance(ty, Record):
        return ty.decl.align if ty.decl.size is not None else None
    if isinstance(ty, Complex):
        ty = ty.of
    n = _size(ty, pointer)
    if isinstance(ty, Integer) and n is not None and ty.name.startswith(("_BitInt", "unsigned _BitInt")):
        return min(n, bit_int)
    return n


def is_complete(ty: Type) -> bool:
    """Whether objects can have this type. (An Unknown is taken for complete.)"""
    if isinstance(ty, Array):
        return (ty.length is not None or ty.vla) and is_complete(ty.of)
    if isinstance(ty, Record):
        return ty.decl.members is not None
    if isinstance(ty, Enum):
        return ty.decl.underlying is not None
    return not isinstance(ty, (Void, Function))


def _arith(ty: Type) -> bool:
    return isinstance(ty, (Integer, Floating, Enum, Complex))


def _integral(ty: Type) -> bool:
    return isinstance(ty, (Integer, Enum))


def _scalar(ty: Type) -> bool:
    return isinstance(ty, (Integer, Pointer, Floating, Enum, Complex, NullptrT))


def _int_of(ty: Type) -> Type:
    """The integer type under an enumeration."""
    return ty.decl.underlying or UINT if isinstance(ty, Enum) else ty


def _known(ty: Type) -> bool:
    """Whether no part of a type is Unknown."""
    if isinstance(ty, Unknown):
        return False
    if isinstance(ty, Pointer):
        return _known(ty.to)
    if isinstance(ty, (Array, Vector)):
        return _known(ty.of)
    if isinstance(ty, Function):
        return _known(ty.returns) and all(map(_known, ty.params or ()))
    return True


def promoted(ty: Type) -> Type:
    """The integer promotions (6.3.1.1), and those of arguments without a parameter for _Bool ... short."""
    ty = _int_of(unqualified(ty))
    if isinstance(ty, Integer) and (ty.rank < 3 or ty.bits < 32) and "_BitInt" not in ty.name:
        return INT
    return ty


def _common(a: Type, b: Type) -> Type:
    """The usual arithmetic conversions (6.3.1.8) of two arithmetic types."""
    a, b = unqualified(a), unqualified(b)
    if isinstance(a, Complex) or isinstance(b, Complex):
        x, y = a.of if isinstance(a, Complex) else a, b.of if isinstance(b, Complex) else b
        r = _common(x, y)
        return Complex(r) if isinstance(r, (Floating, Integer)) else UNKNOWN
    if isinstance(a, Floating) or isinstance(b, Floating):
        if not isinstance(b, Floating):
            return a
        if not isinstance(a, Floating):
            return b
        return a if a.rank >= b.rank else b
    a, b = promoted(a), promoted(b)
    if a == b:
        return a
    if not isinstance(a, Integer) or not isinstance(b, Integer):
        return UNKNOWN
    if "_BitInt" in a.name or "_BitInt" in b.name:
        if a.bits != b.bits:
            return a if a.bits > b.bits else b
        if ("_BitInt" in a.name) != ("_BitInt" in b.name):
            a, b = (b, a) if "_BitInt" in a.name else (a, b)
            return a if a.signed == b.signed or not a.signed else _UNSIGNED.get(a, a)
        return b if a.signed else a
    # (By the width first, for the values of wide bit-fields)
    if a.signed == b.signed:
        return a if (a.bits, a.rank) >= (b.bits, b.rank) else b
    s, u = (a, b) if a.signed else (b, a)
    if (u.bits, u.rank) >= (s.bits, s.rank):
        return u
    return s if s.bits > u.bits else _UNSIGNED.get(s, s)


def compatible(a: Type, b: Type) -> bool:
    """Whether two types are compatible (6.2.7). The qualifiers at the top count. An Unknown is compatible with all."""
    if a is b:
        return True
    if isinstance(a, Unknown) or isinstance(b, Unknown):
        return True
    if a.quals != b.quals:
        return False
    if isinstance(a, Enum) != isinstance(b, Enum):
        x, y = _int_of(a), _int_of(b)
        return isinstance(x, Integer) and isinstance(y, Integer) and x.name == y.name
    if type(a) is not type(b):
        return False
    if isinstance(a, Pointer):
        return a.size == t.cast(Pointer, b).size and compatible(a.to, t.cast(Pointer, b).to)
    if isinstance(a, Array):
        y = t.cast(Array, b)
        return compatible(a.of, y.of) and (a.length is None or y.length is None or a.length == y.length)
    if isinstance(a, Function):
        f = t.cast(Function, b)
        if a.convention != f.convention and (a.convention in _REGISTERS or f.convention in _REGISTERS):
            return False
        if not compatible(unqualified(a.returns), unqualified(f.returns)):
            return False
        if a.params is None or f.params is None:
            return True
        return a.variadic == f.variadic and len(a.params) == len(f.params) and all(
            compatible(unqualified(x), unqualified(z)) or _transparent(x, z) for x, z in zip(a.params, f.params))
    if isinstance(a, Record):
        k = t.cast(Record, b).decl
        return a.decl is k or (a.decl.same or a.decl) is (k.same or k)
    if isinstance(a, Enum):
        e = t.cast(Enum, b).decl
        return a.decl is e or (a.decl.same or a.decl) is (e.same or e)
    return a == b


def _alike(a: RecordDecl, b: RecordDecl) -> bool:
    """Whether two structs or unions with the same tag are the same type in C23."""
    if a.kind != b.kind or a.members is None or b.members is None or len(a.members) != len(b.members) or a.size != b.size or a.align != b.align:
        return False
    old, a.same = a.same, b.same or b  # (Members may point to them)
    try:
        return all(x.name == y.name and x.bits == y.bits and x.offset == y.offset and not isinstance(x.type, Unknown) and (
            _alike(x.type.decl, y.type.decl) if isinstance(x.type, Record) and isinstance(y.type, Record) and x.type.decl.tag is None and y.type.decl.tag is None
            else compatible(x.type, y.type)) for x, y in zip(a.members, b.members))
    finally:
        a.same = old


def _transparent(a: Type, b: Type) -> bool:
    for x, y in ((a, b), (b, a)):
        # (An old extension: also a union without a tag, if the sizes are the same)
        if isinstance(x, Record) and (x.decl.transparent or x.decl.kind == "union" and x.decl.tag is None and x.decl.size == _size(y, x.decl.pointer)) and any(compatible(unqualified(m.type), unqualified(y)) for m in x.decl.members or ()):
            return True
    return False


def composite(a: Type, b: Type) -> Type:
    """The composite type (6.2.7) of two compatible types."""
    if isinstance(a, Array) and isinstance(b, Array):
        return dataclasses.replace(a if a.length is not None or a.vla and b.length is None else b, of=composite(a.of, b.of))
    if isinstance(a, Function) and isinstance(b, Function):
        r = composite(a.returns, b.returns)
        if a.params is None or b.params is None:
            return dataclasses.replace(b if a.params is None else a, returns=r)
        return dataclasses.replace(a, returns=r, params=tuple(composite(x, y) for x, y in zip(a.params, b.params)))
    if isinstance(a, Pointer) and isinstance(b, Pointer):
        return dataclasses.replace(a, to=composite(a.to, b.to))
    return b if isinstance(a, Unknown) else a


# ---------------------------------------------------------------- Results


@dataclasses.dataclass(slots=True)
class Report:
    """An error or a warning, at a place in the parser's input."""

    severity: str  # "error" or "warning"
    code: str
    message: str
    loc: c.Loc


class Symbol:
    """What a name is declared as: a variable, a parameter, a function, a typedef name or an enumerator.

    Declarations of one thing at file scope have one Symbol. A declaration in a block of something with linkage has a
    Symbol of its own: those with a linkage and the same name are the same thing."""

    __slots__ = ("align", "auto", "defined", "implicit", "inline", "kind", "linkage", "linked", "loc", "name", "node", "reg", "thread", "ty", "unsure", "val")

    def __init__(self, kind: str, ty: Type, val: int | None = None, name: str = "", node: t.Any = None, loc: c.Loc = c.NO_LOC) -> None:
        self.kind = kind  #: "variable" (or a function), "parameter", "typedef" or "enumerator"
        self.name = name
        self.ty = ty
        self.val = val
        #: The part of the tree that declares it (the definition, if there is one): an InitDeclarator, a Param, a
        #: FunctionDef or an Enumerator. None: a builtin, a function that is only called, a parameter without a declaration
        self.node = node
        self.loc = loc
        self.align = 0  #: the alignment that the declaration asks for, 0 if none
        self.reg = False
        self.auto = False  # with automatic storage
        self.implicit = False  #: a function that was called before a declaration
        self.linked = False  # with linkage: its declarations in other scopes are of the same thing
        self.linkage = ""  #: "external", "internal" or "" for none
        self.thread = False  #: a variable of each thread
        self.defined = False  #: with a definition (not for `int x;` at file scope, a tentative one)
        self.unsure = False  # const, and the initializer is known to be no constant
        self.inline = ""  # of a function definition: "inline", "extern" if another definition may follow, "" if neither

    @property
    def type(self) -> Type:
        """Its type; of an array, with the length that its initializer gives."""
        return self.ty

    @property
    def value(self) -> int | None:
        """The value of an enumerator, or of a constexpr variable with an integer type."""
        return self.val

    @property
    def static(self) -> bool:
        """Whether it is a variable that lives as long as the program (or its thread)."""
        return self.kind == "variable" and not self.auto and not isinstance(self.ty, Function)

    def __repr__(self) -> str:
        return f"<Symbol {self.kind} {self.name}: {self.ty}>"


class Conversion(t.NamedTuple):
    """An implicit conversion of a value.

    kind: "load" (the value of an lvalue: without qualifiers; of a bit-field, a type with its width), "decay" (of an array or
    function to a pointer), "arithmetic" (the integer promotions and the usual arithmetic conversions, and of null
    pointer constants and pointers in `==` and `?:`), "assign" (to what is assigned, initialized, returned or passed to)
    or "argument" (the promotions of an argument without a parameter)."""

    kind: str
    type: Type


#: A part of an object: a member, or the first and the last index of elements
Step = t.Union[Member, tuple[int, int]]


class TypeInfo:
    """The types of a translation unit: the result of check, or what the option `types` of polycparser.parse fills.

    unit: the translation unit (None: not checked yet). reports: what the types do not allow. symbols: the names at
    the end of the file. tags: the structs, unions and enums there. target: what the types are for. The methods take nodes of the unit (the
    objects, not equal ones)."""

    def __init__(self) -> None:
        self.unit: c.TranslationUnit | None = None
        self.target = X86_64_LINUX
        self.reports: list[Report] = []
        self._excused: list[tuple[str, c.Loc]] = []  # reports of the checks without types that are wrong: the code and the place
        self.symbols: dict[str, Symbol] = {}
        self.tags: dict[str, RecordDecl | EnumDecl] = {}
        self._types: dict[int, Type] = {}
        self._values: dict[int, int] = {}
        self._conversions: dict[int, list[tuple[str, Type]]] = {}
        self._computed: dict[int, Type] = {}
        self._selected: dict[int, c.Expr] = {}
        self._symbols: dict[int, Symbol] = {}
        self._parameters: dict[int, tuple[Symbol | None, ...]] = {}
        self._places: dict[int, tuple[Step, ...]] = {}

    def type_of(self, node: c.Expr | c.TypeName | c.Declaration) -> Type:
        """The type of an expression, that a type name names, or that the specifiers of a declaration do. Unknown for one
        that was not looked at, such as an argument of an attribute."""
        return self._types.get(id(node), UNKNOWN)

    def sizeof(self, ty: Type) -> int | None:
        """The size of a type in bytes, as sizeof."""
        return sizeof(ty, self.target)

    def alignof(self, ty: Type) -> int | None:
        return alignof(ty, self.target)

    def value_of(self, expr: c.Expr) -> int | None:
        """The value of an expression with an integer type, where it is known when compiling: that of an integer constant
        expression, and of what GCC folds as one. Before the conversions of its context. None: not known."""
        return self._values.get(id(expr))

    def conversions_of(self, expr: c.Expr) -> tuple[Conversion, ...]:
        """The implicit conversions of an expression's value, in order. () if there are none, as for the operand of
        sizeof and the left one of `=`, and a string literal that initializes an array. For the left operand of `+=`,
        those before the operation."""
        return tuple(Conversion(*x) for x in self._conversions.get(id(expr), ()))

    def computed_type_of(self, expr: c.AssignExpr) -> Type:
        """The type of what `a += b` assigns, before it is converted to that of a. Of `a = b`: Unknown."""
        return self._computed.get(id(expr), UNKNOWN)

    def selected_of(self, expr: c.Expr) -> c.Expr | None:
        """The expression that a `_Generic` or `__builtin_choose_expr` stands for."""
        return self._selected.get(id(expr))

    def symbol_of(self, node: c.Ident | c.TypedefName | c.InitDeclarator | c.Param | c.FunctionDef | c.Enumerator) -> Symbol | None:
        """What a name refers to, or what a declarator, parameter, function definition or enumerator declares. None for a
        builtin function without a declaration, and a name that is not declared."""
        return self._symbols.get(id(node))

    def parameters_of(self, function: c.FunctionDef) -> tuple[Symbol | None, ...]:
        """The parameters of a function definition; None for one without a name."""
        return self._parameters.get(id(function), ())

    def place_of(self, init: c.Init) -> tuple[Step, ...] | None:
        """Which part of the object an item of an initializer list initializes: the way to it from the object that the list
        is for, as members (the anonymous ones too) and ranges of elements. () for the whole object, as in `int x = { 1 };`.
        None if there is none (an excess element). Later items replace what earlier ones gave."""
        return self._places.get(id(init))


#: The codes of the reports, and their names
CODES = {
    "PC1001": "undeclared",
    "PC1002": "no-such-member",
    "PC1003": "incomplete-type",
    "PC1004": "invalid-operands",
    "PC1005": "not-an-lvalue",
    "PC1006": "read-only",
    "PC1007": "incompatible-types",
    "PC1008": "void-value",
    "PC1009": "not-callable",
    "PC1010": "argument-count",
    "PC1011": "conflicting-types",
    "PC1012": "invalid-conversion",
    "PC1013": "invalid-initializer",
    "PC1014": "not-constant",
    "PC1015": "invalid-declaration",
    "PC1016": "generic-selection",
    "PC1017": "invalid-address",
    "PC1018": "not-an-integer",
    "PC1019": "jump-into-scope",
    "PC1020": "function-redefinition",
    "PC1021": "invalid-builtin-argument",
    "PC1022": "invalid-asm-operand",
    "PC1023": "invalid-attribute-argument",
    "PC1024": "invalid-constant",
    "PC1051": "implicit-function-declaration",
    "PC1052": "int-conversion",
    "PC1053": "incompatible-pointer-types",
    "PC1054": "discarded-qualifiers",
    "PC1055": "pointer-comparison",
    "PC1056": "return-mismatch",
    "PC1057": "excess-initializers",
    "PC1058": "static-assertion-failed",
    "PC1059": "duplicate-case-value",
    "PC1060": "case-outside-range",
    "PC1061": "ignored-attribute",
    "PC1062": "non-constant",
    "PC1063": "misplaced-attribute",
}


def is_warning(code: str) -> bool:
    """Whether a code of CODES is that of a warning."""
    return code > "PC1050"


def check(unit: c.TranslationUnit, info: TypeInfo | None = None, *, conversions: bool = True,
          target: Target = X86_64_LINUX) -> TypeInfo:
    """The types of the expressions of unit, and what they do not allow, in info (by default a new TypeInfo).
    conversions: whether to note what conversions_of tells, which takes a third of the time."""
    info = info if info is not None else TypeInfo()
    with recursion_limit(AST_DEPTH):
        checker = _Checker(unit, conversions, _table(target))
        checker.run()
    info.unit, info.reports, info._types, info._values = unit, checker.reports, checker.types, checker.values
    info._conversions, info._computed, info._selected = checker.conversions, checker.computed, checker.selected
    info._symbols, info._parameters, info._places = checker.symbols, checker.parameters, checker.places
    info._excused = checker.excused
    info.symbols = {n: s for n, s in checker.globals.items() if n not in checker.t.predefined}
    info.tags = dict(checker.tags[0])
    info.target = target
    return info


# ---------------------------------------------------------------- The checker


class _V:
    """What is known of an expression beside its type."""

    __slots__ = ("at", "bits", "expr", "folded", "lv", "nc", "null_ptr", "of_var", "num", "reg", "ty", "val", "var")

    def __init__(self, ty: Type, lv: bool = False, val: int | None = None, nc: bool = False) -> None:
        self.ty = ty
        self.lv = lv  # an lvalue
        self.val = val  # the value of an integer constant expression
        self.nc = nc  # certainly not constant
        self.var = False  # an lvalue that is, or is in, a variable whose value is not constant
        self.num: float | None = None  # the value of one with a floating type
        self.of_var: bool | None = None  # of `&x`: var of x
        self.null_ptr = False  # (void *)0
        self.folded = False  # val is not that of a constant expression, though GCC knows it
        self.reg = False  # in a register variable
        self.bits: int | None = None  # a bit-field with this width
        self.expr: c.Expr | None = None  # the expression that it is the value of,
        self.at = 0  # after so many of its conversions

    @property
    def null(self) -> bool:
        """Whether it is a null pointer constant."""
        return self.null_ptr or self.val == 0 and _integral(self.ty) and not self.folded


#: The variably modified declarations in scope: the last one, and those before it
_VM = tuple[t.Any, str]
_BAD = _V(UNKNOWN)
_T = t.TypeVar("_T")
_IMPLICIT = Function(INT, None)
_Names = dict[str, Symbol]
_Tags = dict[str, RecordDecl | EnumDecl]


@functools.cache
def _signatures() -> dict[str, tuple[str, bool, bool]]:
    """The functions of _builtins.py by name: the type, whether it is of a family with suffixes, and whether it is of the library."""
    out = {}
    for text, family, library in ((_builtins.ONLY_T, True, False), (_builtins.ONLY, False, False),
                                  (_builtins.LIBRARY_T, True, True), (_builtins.LIBRARY, False, True)):
        for line in text.replace("\n    ", " ").splitlines():
            signature, _, names = line.rpartition("): ")
            for name in names.split():
                out[name] = (signature + ")", family, library)
    return out


_SIGNED_CHARS = {True: CHAR, False: Integer("char", 8, 1, False, 1)}
_VA_LISTS: dict[str, tuple[str, int, list[tuple[str, Type]]]] = {
    "x86-64": ("__va_list_tag", 24, [("gp_offset", UINT), ("fp_offset", UINT), ("overflow_arg_area", Pointer(VOID)), ("reg_save_area", Pointer(VOID))]),
    "aapcs64": ("__va_list", 32, [("__stack", Pointer(VOID)), ("__gr_top", Pointer(VOID)), ("__vr_top", Pointer(VOID)), ("__gr_offs", INT), ("__vr_offs", INT)]),
}


class _Table:
    """The types of a target."""

    def __init__(self, target: Target) -> None:
        self.target = target
        n = target.long
        self.char = char = _SIGNED_CHARS[target.char_signed]
        self.long = LONG if n == 8 else Integer("long int", 32, 4, True, 4)
        self.ulong = ULONG if n == 8 else Integer("long unsigned int", 32, 4, False, 4)
        size, rank = {"double": (8, 30), "x87": (16, 30), "ieee128": (16, 30)}[target.long_double]
        self.ldouble = LDOUBLE if size == 16 else Floating("long double", size, rank)
        names: dict[str, Type] = {"ushort": USHORT, "int": INT, "uint": UINT, "long": self.long, "ulong": self.ulong, "llong": LLONG, "ullong": ULLONG}

        def integer(name: str) -> Integer:
            return t.cast(Integer, names[name])

        self.size, self.ptrdiff, self.wchar = integer(target.size_t), integer(target.ptrdiff_t), integer(target.wchar_t)
        int64 = integer(target.int64_t)
        self.va_list = self._va_list()
        self.predefined: dict[str, Type] = {"__builtin_va_list": self.va_list, "__builtin_sysv_va_list": self.va_list, "__int128_t": INT128, "__uint128_t": UINT128}
        self.ext_floats = dict(_EXT_FLOATS)
        if "__x86_64__" not in target.defines:
            del self.ext_floats["__float80"]
        self.words: dict[str, Type] = names | {
            "void": VOID, "char": char, "uchar": UCHAR, "u128": UINT128, "double": DOUBLE, "float": FLOAT, "ldouble": self.ldouble, "_Bool": BOOL,
            "va_list": self.va_list, "size_t": self.size, "uint64": _UNSIGNED[int64] if int64 in _UNSIGNED else ULONG,
            **{f"_Decimal{k}": _EXT_FLOATS[f"_Decimal{k}"] for k in (32, 64, 128)}}
        self.suffixes: dict[str, Type] = {
            "": DOUBLE, "f": FLOAT, "l": self.ldouble, "f16b": _EXT_FLOATS["__bf16"],
            **{f"f{k}": _EXT_FLOATS[f"_Float{k}"] for k in ("16", "32", "64", "128", "32x", "64x")}, **{f"d{k}": _EXT_FLOATS[f"_Decimal{k}"] for k in (32, 64, 128)}}
        di = (self.long, self.ulong) if n == 8 else (LLONG, ULLONG)
        word = (self.ptrdiff, self.size)
        self.modes: dict[str, tuple[Integer, Integer]] = {
            "QI": (SCHAR, UCHAR), "HI": (SHORT, USHORT), "SI": (INT, UINT), "DI": di, "TI": (INT128, UINT128), "byte": (SCHAR, UCHAR), "word": word,
            "pointer": word, "unwind_word": word, "libgcc_cmp_return": word, "libgcc_shift_count": (INT, UINT)}
        self.float_modes: dict[str, Floating] = {
            "SF": FLOAT, "DF": DOUBLE, "XF": self.ldouble, "TF": _EXT_FLOATS["_Float128"], "HF": _EXT_FLOATS["_Float16"],
            "SD": _EXT_FLOATS["_Decimal32"], "DD": _EXT_FLOATS["_Decimal64"], "TD": _EXT_FLOATS["_Decimal128"]}
        self.complex_modes: dict[str, Floating] = {
            "SC": FLOAT, "DC": DOUBLE, "XC": self.ldouble, "TC": _EXT_FLOATS["_Float128"], "HC": _EXT_FLOATS["_Float16"]}
        self.int_specs: dict[tuple[str, ...], Integer] = {}
        for words, ty in (
            ("Char", char), ("Char Signed", SCHAR), ("Char Unsigned", UCHAR), ("Bool", BOOL), ("Short", SHORT), ("Short Unsigned", USHORT),
            ("Int", INT), ("Signed", INT), ("Unsigned", UINT), ("", INT), ("Long", self.long), ("Long Unsigned", self.ulong),
            ("Long Long", LLONG), ("Long Long Unsigned", ULLONG), ("Int128", INT128), ("Int128 Unsigned", UINT128),
        ):
            spec = words.split()
            for extra in ((), ("Signed",), ("Int",), ("Int", "Signed")):
                if "Char" not in spec and "Bool" not in spec and not ("Unsigned" in spec and "Signed" in extra) and not (
                        "Int128" in spec and "Int" in extra) and not any(x in spec for x in extra) or not extra:
                    self.int_specs.setdefault(tuple(sorted((*spec, *extra))), ty)
        for q in (1, 2, 3):
            _UNQUALIFIED.update({dataclasses.replace(x, quals=q): x for x in (char, self.long, self.ulong, self.ldouble)})
        self._builtins: dict[tuple[str, bool], Function | None] = {}

    def _va_list(self) -> Type:
        kind = self.target.va_list
        if kind not in _VA_LISTS:
            return Pointer(self.char if kind == "char *" else VOID)
        tag, size, fields = _VA_LISTS[kind]
        members, at = [], 0
        for name, ty in fields:
            members.append(Member(name, ty, offset=at))
            at += _size(ty, 8) or 0
        d = RecordDecl("struct", tag, members, size, 8)
        d.names = {m.name: m for m in members if m.name}
        return Array(Record(d), 1) if kind == "x86-64" else Record(d)

    def is_va_list(self, ty: Type) -> bool:
        """Whether an argument of va_arg has the type va_list, or that of a parameter with it."""
        if isinstance(self.va_list, Array) and isinstance(ty, (Array, Pointer)):
            return compatible(unqualified(ty.of if isinstance(ty, Array) else ty.to), self.va_list.of)
        return compatible(unqualified(ty), self.va_list)

    def fitting(self, value: int) -> Integer:
        """The first type for an enumerator with a value that does not fit in an int."""
        return next((k for k in (UINT, self.long, self.ulong, LLONG, ULLONG) if _wrap(k, value) == value), ULLONG)

    def _signature_type(self, text: str, floating: Type) -> Type:
        """A type as _builtins.py has it; floating: for T."""
        if "(*)" in text:
            return Pointer(Function(VOID, None))
        ty: Type | None = None
        quals = 0
        is_complex = False
        for word in re.findall(r"\w+|\*", text):
            if word == "*":
                ty = Pointer(qualified(ty or UNKNOWN, quals))
                quals = 0
            elif word in ("const", "volatile"):
                quals |= CONST if word == "const" else VOLATILE
            elif word == "_Complex":
                is_complex = True
            else:
                ty = floating if word == "T" else self.words[word]
                if is_complex:
                    ty = Complex(t.cast("Floating | Integer", ty))
        return qualified(ty or UNKNOWN, quals)

    def _signature(self, text: str, floating: Type) -> Function:
        at = text.index("(")
        params = re.findall(r"void \(\*\)\(\)|[^,]+", text[at + 1:-1])
        returns = self._signature_type(text[:at], floating)
        if params == ["?"]:
            return Function(returns, None)
        variadic = bool(params) and params[-1].strip() == "..."
        types = [self._signature_type(p, floating) for p in (params[:-1] if variadic else params)]
        return Function(returns, tuple(Pointer(p.of) if isinstance(p, Array) else p for p in types), variadic)

    def builtin(self, name: str, library: bool = False) -> Function | None:
        """The type of the builtin function with a name (after `__builtin_`); library: only if it is one of the library."""
        if (name, library) not in self._builtins:
            self._builtins[name, library] = self._find_builtin(name, library)
        return self._builtins[name, library]

    def _find_builtin(self, name: str, library: bool) -> Function | None:
        all_ = _signatures()
        found = all_.get(name)
        if found is not None and not found[1]:
            return None if library and not found[2] else self._signature(found[0], DOUBLE)
        m = _SUFFIXED.match(name)
        for stem, suffix in ((name, ""), (m[1], m[2]) if m is not None else ("", "")):
            found = all_.get(stem)
            if found is not None and found[1]:
                return None if library and not found[2] else self._signature(found[0], self.suffixes[suffix])
        return None


@functools.cache
def _table(target: Target) -> _Table:
    return _Table(target)


_SUFFIXED = re.compile(r"(\w+?)(f16b|f(?:16|32|64|128|32x|64x)|d(?:32|64|128)|f|l)\Z")
#: The number of arguments of the generic builtins that check() knows, and what they return if that is always the same
_GENERIC: dict[str, tuple[int, int, Type]] = {
    **{n: (1, 1, INT) for n in ("isfinite", "isinf", "isinf_sign", "isnan", "isnormal", "issignaling", "signbit", "constant_p")},
    **{n: (2, 2, INT) for n in ("isgreater", "isgreaterequal", "isless", "islessequal", "islessgreater", "isunordered", "iseqsig")},
    "fpclassify": (6, 6, INT), "assume_aligned": (2, 3, Pointer(VOID)),
    **{f"{n}_overflow{p}": (3, 3, BOOL) for n in ("add", "sub", "mul") for p in ("", "_p")},
    "clear_padding": (1, 1, VOID), "choose_expr": (3, 3, UNKNOWN), "complex": (2, 2, UNKNOWN),
    **{n: (1, 2, INT) for n in ("clzg", "ctzg")}, **{n: (1, 1, INT) for n in ("clrsbg", "ffsg", "parityg", "popcountg")},
}
def _each(names: str, value: _T) -> dict[str, _T]:
    return dict.fromkeys(names.split(), value)


_CONVENTIONS = ("cdecl", "stdcall", "fastcall", "thiscall", "vectorcall", "regcall", "ms_abi", "sysv_abi")
#: The calling conventions that differ from the others on 64-bit machines too
_REGISTERS = ("vectorcall", "regcall")
#: The attributes that matter for types
_USED = frozenset(("aligned", "counted_by", "packed", "vector_size", "mode", "transparent_union", "copy", "ms_struct", "gnu_inline", "ptr32", *_CONVENTIONS))
#: The number of arguments (the least, the most; None: any) of GCC's attributes, but for those that take one or none and check nothing
_ATTRIBUTES: dict[str, tuple[int, int | None]] = {
    **_each("cdecl stdcall fastcall thiscall ms_abi sysv_abi packed nocommon common noreturn volatile noinline noclone no_icf noipa leaf always_inline gnu_inline artificial flatten used "
            "unused const transparent_union weak no_instrument_function returns_twice pure novops nothrow may_alias "
            "warn_unused_result cold hot returns_nonnull designated_init nonstring noinit", (0, 0)),
    **_each("scalar_storage_order mode section strict_flex_array counted_by ifunc alias vector_size visibility tls_model cleanup warning "
            "error alloc_align zero_call_used_regs copy format_arg", (1, 1)),
    **_each("constructor destructor aligned warn_if_not_aligned weakref deprecated unavailable sentinel", (0, 1)),
    **_each("alloc_size assume_aligned patchable_function_entry", (1, 2)),
    **_each("no_sanitize target target_clones optimize symver", (1, None)),
    "nonnull": (0, None), "malloc": (0, 2), "access": (1, 3), "format": (3, 3),
}
#: Those that need a look even without arguments
_BARE = frozenset(n for n, (least, _) in _ATTRIBUTES.items() if least) | {"nonnull", "returns_nonnull", "sentinel"}
#: What GCC says if the argument is no string
_STRINGS = {
    "section": "section attribute argument not a string constant", "visibility": "visibility argument not a string",
    "tls_model": "'tls_model' argument not a string", "alias": "attribute 'alias' argument not a string", "ifunc": "attribute 'ifunc' argument not a string",
    "weakref": "attribute 'alias' argument not a string", "no_sanitize": "'no_sanitize' argument not a string",
    "target": "attribute 'target' argument is not a string", "deprecated": "deprecated message is not a string",
    "unavailable": "the message attached to 'unavailable' is not a string",
}
#: The strings that an attribute takes
_CHOICES = {
    "visibility": ("attribute 'visibility'", ("default", "hidden", "protected", "internal")),
    "tls_model": ("'tls_model'", ("local-exec", "initial-exec", "local-dynamic", "global-dynamic")),
    "scalar_storage_order": ("attribute 'scalar_storage_order'", ("big-endian", "little-endian")),
}
#: Those whose arguments are the numbers of parameters, or that ask for a kind of function
_OF_FUNCTIONS = frozenset(_each("nonnull returns_nonnull sentinel alloc_size alloc_align assume_aligned access format format_arg", None))
_ACCESS = ("read_only", "read_write", "write_only", "none")
_MOST_ALIGNMENT = 1 << 28
_ATOMICS: dict[str, int] = {
    **{f"__sync_fetch_and_{n}": 2 for n in ("add", "sub", "or", "and", "xor", "nand")},
    **{f"__sync_{n}_and_fetch": 2 for n in ("add", "sub", "or", "and", "xor", "nand")},
    "__sync_bool_compare_and_swap": 3, "__sync_val_compare_and_swap": 3, "__sync_lock_test_and_set": 2, "__sync_lock_release": 1,
    **{f"__atomic_fetch_{n}": 3 for n in ("add", "sub", "or", "and", "xor", "nand")},
    **{f"__atomic_{n}_fetch": 3 for n in ("add", "sub", "or", "and", "xor", "nand")},
    "__atomic_load_n": 2, "__atomic_store_n": 3, "__atomic_exchange_n": 3, "__atomic_compare_exchange_n": 6,
    "__atomic_load": 3, "__atomic_store": 3, "__atomic_exchange": 4, "__atomic_compare_exchange": 6,
}

_C11_ATOMICS = frozenset(("init", "load", "store", "exchange", "compare_exchange_strong", "compare_exchange_weak",
                          *(f"fetch_{n}" for n in ("add", "sub", "or", "and", "xor", "nand", "max", "min"))))

_ESCAPE = re.compile(r"\\(?:x([0-9a-fA-F]+)|([0-7]{1,3})|u([0-9a-fA-F]{4})|U([0-9a-fA-F]{8})|([xu]\{[0-9a-fA-F]+\}|o\{[0-7]+\}|N\{[^{}]+\})|(.))", re.DOTALL)
_SIMPLE_ESCAPES = {"n": 10, "t": 9, "r": 13, "a": 7, "b": 8, "f": 12, "v": 11, "e": 27, "E": 27}
#: An escape sequence: its letter, if digits are to follow and do not
_ESCAPED = re.compile(r"\\(?:(x)(?!\{?[0-9a-fA-F])|(u)(?![0-9a-fA-F]{4}|\{[0-9a-fA-F])|(U)(?![0-9a-fA-F]{8})|.)", re.DOTALL)
_SURROGATE = re.compile(r"(\\(?:u|U0000)[dD][89a-fA-F][0-9a-fA-F]{2})|\\.", re.DOTALL)
#: GCC's machine modes, those of other processors too
_MODE = re.compile("(?:V[0-9]+)?(?:B|C)?(?:BI|QI|HI|SI|DI|TI|OI|XI|HF|BF|SF|DF|XF|TF|IF|KF|HC|BC|SC|DC|XC|TC|KC|IC|SD|DD|TD|QC|CC)|CQI|CHI|CSI|CDI|CTI|"
                   "byte|word|pointer|unwind_word|libgcc_cmp_return|libgcc_shift_count|P[A-Z0-9]*I|U?[QHSDT][QA]|[A-Z0-9]*x[0-9]+[A-Z]+[0-9]*")
#: GCC's functions (after `__`) without one of the library behind them, whose address is an error
_CALLED = frozenset(f"builtin_{n}" for n in (
    "FILE FUNCTION LINE apply assume_aligned bswap128 bswap16 bswap32 bswap64 cexpi clrsb clrsbimax clrsbl clrsbll clz clzimax clzl clzll cpu_init "
    "cpu_is cpu_supports ctz ctzimax ctzl ctzll dwarf_cfa dwarf_sp_column dynamic_object_size eh_return eh_return_data_regno expect "
    "expect_with_probability extend_pointer extract_return_addr fpclassify frame_address frob_return_addr huge_val iceil ifloor inf "
    "init_dwarf_reg_size_table irint iround lceil lfloor llceil llfloor longjmp nans object_size parity parityimax parityl parityll popcount "
    "popcountimax popcountl popcountll powi prefetch return return_address sadd_overflow saddl_overflow saddll_overflow setjmp smul_overflow "
    "smull_overflow smulll_overflow ssub_overflow ssubl_overflow ssubll_overflow thread_pointer trap uadd_overflow uaddl_overflow uaddll_overflow "
    "umul_overflow umull_overflow umulll_overflow unreachable unwind_init update_setjmp_buf usub_overflow usubl_overflow usubll_overflow "
    "va_arg_pack va_arg_pack_len va_copy va_end va_start").split()) | {"atomic_always_lock_free", "atomic_clear", "atomic_is_lock_free", "atomic_signal_fence",
                                                                     "atomic_test_and_set", "atomic_thread_fence", "sync_synchronize"}
_COMMON_SUFFIXES = frozenset(("u", "l", "ul", "ull"))
_INT_SUFFIX = re.compile("[uU]?(?:l|L|ll|LL|wb|WB)?|(?:l|L|ll|LL|wb|WB)[uU]")
_FLOAT_SUFFIX = re.compile("f|l|w|q|d|bf16|[fd](?:16|32|64|128)x?|d[fdl]")
_INT = re.compile(r"(0x[0-9a-f]+|0b[01]+|0o[0-7]+|[0-9]+)([a-z]*)\Z")
_LITERAL = re.compile(r"""(u8|u|U|L)?(R?)(["'])(.*)["']\Z""", re.DOTALL)
_PACK = re.compile(r"#\s*pragma\s+pack\s*\(\s*(push|pop)?\s*,?\s*(?:[A-Za-z_]\w*\s*,?\s*)?(\d*)\s*\)")


def _units(body: str, size: int, raw: bool) -> list[int]:
    """The code units of the text in quotes of a literal, of size bytes each."""
    out: list[int] = []

    def add(code: int) -> None:
        if size == 1:
            out.extend(chr(code).encode("utf-8", "surrogatepass") if code < 0x110000 else b"?")
        elif size == 2 and code > 0xFFFF:
            out.extend((0xD800 + (code - 0x10000 >> 10), 0xDC00 + (code - 0x10000 & 0x3FF)))
        else:
            out.append(code)

    at = 0
    for m in _ESCAPE.finditer(body) if not raw else ():
        for ch in body[at:m.start()]:
            add(ord(ch))
        at = m.end()
        if m[1] is not None:
            out.append(int(m[1][-2 * size:], 16))
        elif m[2] is not None:
            out.append(int(m[2], 8) & (1 << 8 * size) - 1)
        elif m[3] is not None or m[4] is not None:
            add(int(m[3] or m[4], 16))
        elif m[5] is not None:  # `\x{20}`
            digits = m[5][2:-1]
            if m[5][0] == "N":
                try:
                    add(ord(unicodedata.lookup(digits)))
                except (KeyError, TypeError):
                    add(0xFFFD)
            elif m[5][0] == "u":
                add(min(int(digits, 16), 0x10FFFF))
            else:
                out.append(int(digits, 16 if m[5][0] == "x" else 8) & (1 << 8 * size) - 1)
        else:
            out.append(_SIMPLE_ESCAPES.get(m[6], ord(m[6]) & 0xFF))
    for ch in body[at:]:
        add(ord(ch))
    return out


def _wrap(ty: Type, n: int) -> int:
    """n converted to an integer type."""
    ty = _int_of(ty)
    if not isinstance(ty, Integer):
        return n
    if ty.name == "_Bool":
        return int(n != 0)
    n &= (1 << ty.bits) - 1
    return n - (1 << ty.bits) if ty.signed and n >> ty.bits - 1 else n


def _rounded(ty: Type, x: float) -> float | None:
    """A number as a float or double. None: not a finite one, or another type."""
    if ty == FLOAT:
        try:
            x = struct.unpack("f", struct.pack("f", x))[0]
        except OverflowError:
            return None
    return x if ty in (DOUBLE, FLOAT) and math.isfinite(x) else None


def converted(value: int, ty: Type) -> int:
    """An integer converted to an integer type (or an enum, or _Bool)."""
    return _wrap(ty, value)


def _void_ptr(ty: Type) -> bool:
    return isinstance(ty, Pointer) and isinstance(ty.to, Void)


class _Function:
    """The function whose body is read."""

    __slots__ = ("gotos", "labels", "returns", "undeclared", "variadic")

    def __init__(self, returns: Type, variadic: bool) -> None:
        self.returns = returns
        self.variadic = variadic
        self.undeclared: set[str] = set()
        self.labels: dict[str, list[_VM | None]] = {}  # what is in scope at each
        self.gotos: list[tuple[c.Loc, str, _VM | None]] = []


class _Switch:
    """The switch statement whose body is read."""

    __slots__ = ("bits", "firsts", "lasts", "ty", "vm")

    def __init__(self, ty: Type, bits: bool, vm: _VM | None) -> None:
        self.ty = unqualified(ty)
        self.bits = bits  # on a bit-field
        self.vm = vm
        self.firsts: list[int] = []  # of its labels, in order; they do not overlap
        self.lasts: list[int] = []


_OP = {
    "Mul": "*", "Div": "/", "Mod": "%", "Add": "+", "Sub": "-", "Shl": "<<", "Shr": ">>", "Lt": "<", "Gt": ">", "Le": "<=", "Ge": ">=",
    "Eq": "==", "Ne": "!=", "BitAnd": "&", "BitXor": "^", "BitOr": "|", "LogAnd": "&&", "LogOr": "||",
}


class _Checker:
    def __init__(self, unit: c.TranslationUnit, noting: bool, table: _Table) -> None:
        self.unit = unit
        self.t = table
        self.target = table.target
        self.noting = noting  # of conversions: values know their expression
        self.reports: list[Report] = []
        self.types: dict[int, Type] = {}
        self.c89 = unit.dialect.std is c.Edition.C89
        self.c23 = unit.dialect.std is c.Edition.C23
        self.gnu = unit.dialect.gnu
        self.values: dict[int, int] = {}
        self.conversions: dict[int, list[tuple[str, Type]]] = {}
        self.computed: dict[int, Type] = {}
        self.selected: dict[int, c.Expr] = {}
        self.symbols: dict[int, Symbol] = {}
        self.parameters: dict[int, tuple[Symbol | None, ...]] = {}
        self.places: dict[int, tuple[Step, ...]] = {}
        self.globals: _Names = {n: Symbol("typedef", ty, name=n) for n, ty in self.t.predefined.items()}
        self.names: list[_Names] = [self.globals]
        self.externals: _Names = {}  # the last declaration of each name with linkage, in any scope
        self.tags: list[_Tags] = [{}]
        self.fn: _Function | None = None
        self.params: tuple[_Names, _Tags, list[str | None]] | None = None
        self.pack: list[int] = [0]
        self.vms: list[_VM | None] = [None]  # beside names: the last variably modified declaration in scope
        self.switch: _Switch | None = None
        self.tentative: list[tuple[str, Symbol, c.Loc]] = []
        self.undeclared: set[str] = set()  # reported at file scope
        self.prototypes = 0  # the parameters around the declarator that is read
        self.naming = 0  # the type names around the declarator that is read
        self.unsure = 0  # reads of const variables whose initializers are no constants
        self.called: c.Expr | None = None  # the function of the last call
        self.fixed = True  # whether the initializers that were read may be constant
        self.arrays = 0  # the arrays around the initializer that is read
        self.excused: list[tuple[str, c.Loc]] = []  # reports of the grammar that are wrong in C23 (the code, and the struct or enum they are in)
        self.same_enums: dict[str, list[EnumDecl]] = {}
        self.same: dict[str, list[RecordDecl]] = {}  # the structs and unions with each tag, for C23
        self.reads = 0  # of variables, by expressions whose value is not known
        self.listed = 0  # the initializer lists around the one that is read
        self.checked: set[int] = set()  # the attributes whose arguments attribute() has checked
        self.attr_values: dict[int, _V] = {}
        self.bracketed: dict[int, c.AttrItem] = {}  # those in brackets, with expressions for arguments
        # Those of _OF_FUNCTIONS that wait for the type: name, arguments, their values, location
        self.waiting: list[tuple[str, t.Sequence[c.Expr], list[_V], c.Loc]] = []
        self.exprs: dict[type, t.Callable[[t.Any], _V]] = {
            getattr(c, n[2:]): getattr(self, n) for n in dir(self) if n.startswith("e_")}
        self.stmts: dict[type, t.Callable[[t.Any], None]] = {
            getattr(c, n[2:]): getattr(self, n) for n in dir(self) if n.startswith("s_")}

    def error(self, code: str, loc: c.Loc, message: str) -> None:
        self.reports.append(Report("error", code, message, loc))

    def warn(self, code: str, loc: c.Loc, message: str) -> None:
        self.reports.append(Report("warning", code, message, loc))

    def sizeof(self, ty: Type) -> int | None:
        return _size(ty, self.target.pointer)

    def bit_int_size(self, bits: int) -> int:
        """The size of a _BitInt of more than 32 bits."""
        unit = self.target.bit_int_aligned if bits > 64 else 8
        return -(-bits // (8 * unit)) * unit

    def alignof(self, ty: Type) -> int | None:
        return _align(ty, self.target.pointer, self.target.bit_int_aligned)

    # ------------------------------------------------ Scopes

    def enter(self) -> None:
        self.vms.append(self.vms[-1])
        self.names.append({})
        self.tags.append({})

    def leave(self) -> None:
        self.vms.pop()
        self.names.pop()
        self.tags.pop()

    def lookup(self, name: str) -> Symbol | None:
        for scope in reversed(self.names):
            s = scope.get(name)
            if s is not None:
                return s
        return None

    def run(self) -> None:
        for d in self.unit.decls:
            match d:
                case c.TopDecl(decl):
                    self.declaration(decl)
                case c.FuncDef(f):
                    self.function(f)
                case c.TopDirective(x):
                    self.directive(x)
                case _:
                    pass
        for name, s, loc in self.tentative:
            ty = s.ty
            if isinstance(ty, Array) and ty.length is None and not ty.vla:
                ty = ty.of
            if not is_complete(ty):
                self.error("PC1003", loc, f"storage size of '{name}' isn't known")

    def directive(self, d: c.Directive) -> None:
        if isinstance(d, c.Hash) and (m := _PACK.match(d.text)):
            n = int(m[2]) if m[2] else 0
            if m[1] == "push":
                self.pack.append(n or self.pack[-1])
            elif m[1] == "pop":
                if len(self.pack) > 1:
                    self.pack.pop()
                if n:
                    self.pack[-1] = n
            else:
                self.pack[-1] = n

    # ------------------------------------------------ Specifiers

    def attributes(self, attrs: t.Iterable[c.Attribute], of_pointer: bool = False) -> dict[str, list[t.Any]]:
        """Those that matter here: the arguments by name. of_pointer: they are after the `*` of a declarator."""
        out: dict[str, list[t.Any]] = {}
        for a in attrs:
            for item in t.cast("c.GnuAttribute | c.StdAttribute", a).items:
                if item.prefix is not None and isinstance(item.args, c.AttrTokens) and item.prefix.strip("_") == "gnu":
                    item = self.in_brackets(item, item.args)  # noqa: PLW2901
                name = item.name.strip("_")
                if name == "align" and self.target.microsoft:
                    name = "aligned"
                if (item.args is not None or name in _BARE) and id(item) not in self.checked:
                    self.checked.add(id(item))
                    if of_pointer and name == "visibility":
                        continue  # (GCC ignores it)
                    self.attribute(name, item, a.loc)
                if name in _USED:
                    out[name] = [] if item.args is None else list(item.args.args if isinstance(item.args, c.AttrExprs) else t.cast(c.AttrTokens, item.args).tokens)
        return out

    def in_brackets(self, item: c.AttrItem, args: c.AttrTokens) -> c.AttrItem:
        """An attribute as `[[gnu::aligned(8)]]` with its arguments as expressions, if each is a name, a number or a string."""
        known = self.bracketed.get(id(item))
        if known is not None:
            return known
        out: list[c.Expr] = []
        comma = True
        for x in args.tokens:
            if isinstance(x, c.ATok) and x.text == "," and not comma:
                comma = True
                continue
            if not isinstance(x, c.ATok) or not comma:
                return item
            if x.text.isidentifier():
                out.append(c.Ident(x.text, loc=x.loc))
            elif x.text.isalnum() and x.text[0].isdigit():
                out.append(c.IntConst(x.text, loc=x.loc))
            elif x.text[0] == '"':
                out.append(c.StringLit(c.FrozenList((x.text,)), loc=x.loc))
            else:
                return item
            comma = False
        if comma:
            return item
        made = self.bracketed[id(item)] = c.AttrItem(item.prefix, item.name, c.AttrExprs(c.FrozenList(out), loc=args.loc))
        return made

    def alignment(self, args: list[t.Any]) -> int:
        if not args:
            return self.target.most_aligned
        if isinstance(args[0], (c.ATok, c.AGroup)):
            return int(args[0].text) if len(args) == 1 and isinstance(args[0], c.ATok) and args[0].text.isdigit() else 0
        v = self.attr_value(args[0]).val
        return v if v is not None and v > 0 and not v & v - 1 else 0

    def attr_value(self, e: c.Expr) -> _V:
        """The value of an argument of an attribute, which is looked at only once."""
        v = self.attr_values.get(id(e))
        if v is None:
            v = self.attr_values[id(e)] = self.value(e)
        return v

    def attribute(self, name: str, item: c.AttrItem, loc: c.Loc) -> None:
        """Check the arguments of an attribute, as far as they can be without what it is of."""
        if isinstance(item.args, c.AttrTokens) or name not in _ATTRIBUTES:
            return
        args = item.args.args if isinstance(item.args, c.AttrExprs) else ()
        if args:
            loc = args[0].loc
        least, most = _ATTRIBUTES[name]
        if len(args) < least or most is not None and len(args) > most:
            self.error("PC1023", loc, f"wrong number of arguments specified for '{name}' attribute")
            return
        first = args[0] if args else None
        if name == "cleanup":
            sym = self.lookup(first.name) if isinstance(first, c.Ident) else None
            if self.fn is not None and (sym is None or not isinstance(sym.ty, (Function, Unknown))):
                self.error("PC1023", loc, "cleanup argument not a function" if isinstance(first, c.Ident) else "cleanup argument not an identifier")
            return
        if name in ("mode", "counted_by"):
            return
        if name in ("access", "format"):
            if isinstance(first, c.Ident):
                kind = first.name[2:-2] if first.name.startswith("__") and first.name.endswith("__") else first.name
                if name == "access" and not kind.startswith(_ACCESS):
                    self.error("PC1023", loc, f"attribute 'access' invalid mode '{first.name}'; expected one of 'read_only', 'read_write', 'write_only', or 'none'")
                    return
                if name == "format" and kind.removeprefix("gnu_") not in ("printf", "scanf", "strftime", "strfmon"):
                    return
            elif name == "access":
                if not isinstance(first, c.Call):
                    self.error("PC1023", loc, "attribute 'access' mode is not an identifier; expected one of 'read_only', 'read_write', 'write_only', or 'none'")
                return
            self.waiting.append((name, args, [_BAD, *(self.attr_value(x) for x in args[1:])], loc))
            return
        vs = [self.attr_value(x) for x in args]
        if name in _OF_FUNCTIONS:
            self.waiting.append((name, args, vs, loc))
        if first is None:
            return
        v = vs[0]
        text = first if isinstance(first, c.StringLit) else None
        if name in ("aligned", "warn_if_not_aligned"):
            self.check_alignment(v, loc, "PC1023")
            if v.val == 0:
                self.warn("PC1061", loc, "requested alignment '0' is not a positive power of 2")
        elif name in ("constructor", "destructor"):
            if not isinstance(v.ty, Unknown) and (not _integral(v.ty) or v.nc or v.val is not None and not 0 <= v.val <= 65535):
                self.error("PC1023", loc, f"{name} priorities must be integers from 0 to 65535 inclusive")
        elif name in _STRINGS or name in _CHOICES:
            if text is None and name in _STRINGS:
                if not isinstance(v.ty, Unknown):
                    self.error("PC1023", loc, _STRINGS[name])
            elif name in _CHOICES:
                what, choices = _CHOICES[name]
                if text is None or self.text(text.parts) not in choices:
                    self.error("PC1023", loc, f"{what} argument must be one of {', '.join(f'{chr(39)}{x}{chr(39)}' for x in choices[:-1])}"
                                              f"{',' if len(choices) > 2 else ''} or '{choices[-1]}'")

    def check_alignment(self, v: _V, loc: c.Loc, code: str) -> None:
        if isinstance(v.ty, Unknown):
            return
        if not _integral(v.ty) or v.val is None:
            if not _integral(v.ty) or v.nc:
                self.error(code, loc, "requested alignment is not an integer constant")
        elif v.val < 0 or v.val & v.val - 1:
            self.error(code, loc, f"requested alignment '{v.val}' is not a positive power of 2")
        elif v.val > _MOST_ALIGNMENT:
            self.error(code, loc, f"requested alignment '{v.val}' exceeds maximum {_MOST_ALIGNMENT}")

    def of_function(self, ty: Type) -> None:
        """Check the attributes that waited for the type of what they are of."""
        waiting, self.waiting = self.waiting, []
        if not waiting:
            return
        f = ty.to if isinstance(ty, Pointer) else ty
        if not isinstance(f, Function):
            return
        n = len(f.params or ())
        for name, args, vs, loc in waiting:
            def ignored(what: str) -> None:
                self.warn("PC1061", loc, what)  # noqa: B023

            if name in ("alloc_size", "alloc_align", "assume_aligned") and not isinstance(f.returns, (Pointer, Unknown)):
                ignored(f"'{name}' attribute ignored on a function returning '{f.returns}'")
            elif name == "returns_nonnull":
                if not isinstance(f.returns, (Pointer, Unknown)):
                    self.error("PC1023", loc, "'returns_nonnull' attribute on a function not returning a pointer")
            elif name == "sentinel":
                if f.params is None:
                    ignored("'sentinel' attribute requires prototypes with named arguments")
                elif not f.variadic:
                    ignored("'sentinel' attribute only applies to variadic functions")
                elif vs and (vs[0].nc or not isinstance(vs[0].ty, Unknown) and not _integral(vs[0].ty)):
                    ignored("requested position is not an integer constant")
                elif vs and vs[0].val is not None and vs[0].val < 0:
                    ignored("requested position is less than zero")
            elif name == "assume_aligned":
                self.assume_aligned(vs, ignored)
            elif name == "access":
                self.access(f, args, vs)
            elif name == "format":
                self.format(f, vs, loc)
            elif not vs:
                if name == "nonnull" and f.params is None:
                    self.error("PC1023", loc, "'nonnull' attribute without arguments on a non-prototype")
            elif name == "format_arg" and not self.is_text(f.returns):
                self.error("PC1023", loc, "function does not return string type")
            else:
                for i, v in enumerate(vs):
                    if not self.position(f, n, name, v, i + 1 if len(vs) > 1 else 0, loc):
                        break

    def assume_aligned(self, vs: list[_V], ignored: t.Callable[[str], None]) -> None:
        align = 0
        for i, v in enumerate(vs):
            if v.val is None:
                if v.nc or not isinstance(v.ty, Unknown) and not _integral(v.ty):
                    ignored(f"'assume_aligned' attribute argument {i + 1} is not an integer constant")
                return
            if v.val < 0:
                ignored(f"'assume_aligned' attribute argument {v.val} is not positive")
            elif i == 0:
                if v.val & v.val - 1 or not v.val:
                    ignored(f"'assume_aligned' attribute argument {v.val} is not a power of 2")
                    return
                align = v.val
                continue
            elif v.val >= align:
                ignored(f"'assume_aligned' attribute argument {v.val} is not in the range [0, {align - 1}]")
            return

    def is_text(self, ty: Type) -> bool:
        """Whether it is a pointer to characters (or may be one)."""
        to = _int_of(unqualified(ty.to)) if isinstance(ty, Pointer) else VOID
        return isinstance(ty, Unknown) or isinstance(to, Unknown) or isinstance(to, Integer) and to.name in ("char", "signed char", "unsigned char")

    def position(self, f: Function, n: int, name: str, v: _V, i: int, loc: c.Loc) -> bool:
        """Whether an argument is the number of a parameter that fits (positional_argument of GCC)."""
        what = f"'{name}' attribute argument{f' {i}' if i else ''}"
        ty = v.ty
        if isinstance(ty, Unknown):
            return False
        if not _integral(ty):
            self.warn("PC1061", loc, f"{what} has type '{ty}'")
            return False
        if v.val is None:
            if v.nc:
                self.warn("PC1061", loc, f"{what} is not an integer constant")
            return False
        if v.val == 0:
            self.warn("PC1061", loc, f"{what} value '0' does not refer to a function parameter")
            return False
        if f.params is None:
            return True
        if not 1 <= v.val <= n:
            self.warn("PC1061", loc, f"{what} value '{v.val}' exceeds the number of function parameters {n}")
            return False
        p = f.params[v.val - 1]
        if isinstance(p, Unknown):
            return True
        if name in ("format", "format_arg"):
            if not self.is_text(p):
                self.error("PC1023", loc, f"{what} value '{v.val}' refers to parameter type '{p}'")
                return False
        elif not isinstance(p, Pointer) if name == "nonnull" else not _integral(p) or p == BOOL:
            self.warn("PC1061", loc, f"{what} value '{v.val}' refers to parameter type '{p}'")
            return False
        return True

    def format(self, f: Function, vs: list[_V], loc: c.Loc) -> None:
        if f.params is None or not self.position(f, len(f.params), "format", vs[1], 2, loc):
            return
        first = vs[2].val
        if first and not (f.variadic and first == len(f.params) + 1):
            if first > len(f.params) + (not f.variadic):
                self.error("PC1023", loc, "argument to be formatted is not '...'")
            else:
                self.error("PC1023", loc, f"'format' attribute argument 3 value '{first}' does not refer to a variable argument list")

    def access(self, f: Function, args: t.Sequence[c.Expr], vs: list[_V]) -> None:
        if f.params is None:
            return
        name = t.cast(c.Ident, args[0]).name
        mode = name.strip("_")
        shown = f"attribute 'access({', '.join([mode, *(str(v.val) for v in vs[1:])])})'"
        for i, v in enumerate(vs[1:], 1):
            loc = args[i].loc
            if v.val is None:
                if v.nc or not isinstance(v.ty, Unknown) and not _integral(v.ty):
                    self.error("PC1023", loc, f"attribute 'access' invalid positional argument {i}")
                return
            if v.val < 1:
                self.error("PC1023", loc, f"{shown} invalid positional argument {i}")
                return
            if v.val > len(f.params):
                self.error("PC1023", loc, f"{shown} positional argument {i} value {v.val} exceeds number of function arguments {len(f.params)}")
                return
            p = f.params[v.val - 1]
            if isinstance(p, Unknown):
                return
            if i == 1 and not isinstance(p, Pointer):
                self.error("PC1023", loc, f"{shown} positional argument 1 references non-pointer argument type '{p}'")
                return
            if i == 2 and not _integral(p):
                self.error("PC1023", loc, f"{shown} positional argument 2 references non-integer argument type '{p}'")
                return
            if i == 1 and mode in ("write_only", "read_write") and isinstance(p, Pointer) and p.to.quals & CONST:
                self.error("PC1023", loc, f"{shown} positional argument 1 references 'const'-qualified argument type '{p}'")
                return

    def with_attributes(self, ty: Type, attrs: dict[str, list[t.Any]]) -> Type:
        if "ptr32" in attrs and self.target.microsoft and isinstance(ty, Pointer) and self.target.pointer != 4:
            ty = dataclasses.replace(ty, size=4)
        if isinstance(ty, Function) and (convention := _convention(attrs)):
            ty = dataclasses.replace(ty, convention=convention)
        if "transparent_union" in attrs and isinstance(ty, Record):
            ty.decl.transparent = True
        if attrs.get("mode"):
            arg = attrs["mode"][0]
            name = (arg.name if isinstance(arg, c.Ident) else arg.text if isinstance(arg, c.ATok) else "").strip("_")
            base = _int_of(unqualified(ty))
            if isinstance(base, Record) and (name in self.t.modes or name in self.t.float_modes or name in self.t.complex_modes):
                self.error("PC1023", self.loc_of(arg), f"mode '{name}' applied to inappropriate type")
                ty = UNKNOWN
            elif name in self.t.modes and isinstance(base, Integer):
                ty = qualified(self.t.modes[name][not base.signed], ty.quals)
            elif name in self.t.float_modes and not isinstance(base, Integer):
                ty = qualified(self.t.float_modes[name], ty.quals)
            elif name in self.t.complex_modes:
                ty = qualified(Complex(self.t.complex_modes[name]), ty.quals)
            else:
                if name and not _MODE.fullmatch(name):
                    self.warn("PC1061", self.loc_of(arg), f"unknown machine mode '{name}'")
                elif name in self.t.modes and isinstance(base, (Floating, Complex)) or name in self.t.float_modes:
                    self.warn("PC1061", self.loc_of(arg), f"mode '{name}' applied to inappropriate type")
                ty = UNKNOWN
        if attrs.get("vector_size"):
            arg = attrs["vector_size"][0]
            if isinstance(arg, (c.ATok, c.AGroup)):
                ty = self.vector(ty, _V(INT, val=int(arg.text) if isinstance(arg, c.ATok) and arg.text.isdigit() else None), arg.loc)
            else:
                ty = self.vector(ty, self.attr_value(arg), arg.loc)
        return ty

    def vector(self, ty: Type, v: _V, loc: c.Loc) -> Type:
        """The vector with the size of a value in bytes for the innermost element of ty."""
        if isinstance(ty, Pointer):
            return dataclasses.replace(ty, to=self.vector(ty.to, v, loc))
        if isinstance(ty, Array):
            return dataclasses.replace(ty, of=self.vector(ty.of, v, loc))
        if isinstance(ty, Function):
            return dataclasses.replace(ty, returns=self.vector(ty.returns, v, loc))
        size, n = self.sizeof(ty), v.val
        wrong = ""
        if isinstance(ty, (Unknown, Enum)) or isinstance(v.ty, Unknown):
            return UNKNOWN
        if not isinstance(ty, (Integer, Floating)) or unqualified(ty) == BOOL or "_BitInt" in ty.name or not size:
            wrong = "invalid vector type for attribute 'vector_size'"
        elif not _integral(v.ty) or n is None:
            if _integral(v.ty) and not v.nc:
                return UNKNOWN
            wrong = "'vector_size' attribute argument value is not an integer constant"
        elif n < 0:
            wrong = f"'vector_size' attribute argument value '{n}' is negative"
        elif n >= 1 << 63:
            wrong = f"'vector_size' attribute argument value '{n}' exceeds 9223372036854775807"
        elif n % size:
            wrong = "vector size not an integral multiple of component size"
        elif n == 0:
            wrong = "zero vector size"
        elif n // size & n // size - 1:
            wrong = f"number of vector components {n // size} not a power of two"
        if wrong:
            self.error("PC1023", loc, wrong)
            return UNKNOWN
        return qualified(Vector(unqualified(ty), t.cast(int, n) // t.cast(int, size)), ty.quals)

    def specifiers(self, specs: t.Iterable[c.Spec], declares: bool = False, leading: t.Iterable[c.Attribute] = ()) -> tuple[Type, set[str], int]:
        """The type of declaration specifiers, their storage classes, and the alignment asked for. declares: there are no
        declarators, so that `struct s;` declares a new s. leading: the attributes before them."""
        words: list[str] = []
        ty: Type | None = None
        quals, align, type_align = 0, 0, 0
        storage: set[str] = set()
        attrs: dict[str, list[t.Any]] = {}
        self.type_align = 0
        self.convention = ""
        specs = tuple(specs)
        for i, s in enumerate(specs):
            match s:
                case c.SType(x):
                    match x:
                        case c.TypedefName(name):
                            sym = self.lookup(name)
                            if sym is not None:
                                self.symbols[id(x)] = sym
                            ty = sym.ty if sym is not None and sym.kind == "typedef" else UNKNOWN
                            type_align = sym.align if sym is not None else 0
                            if type_align and isinstance(ty, Array):
                                ty = dataclasses.replace(ty, align=type_align)
                        case c.StructSpec():
                            waiting, self.waiting = self.waiting, []
                            after = self.attributes(_following(specs, i))
                            if self.target.microsoft and x.fields is not None:
                                # __declspec(align(16)) before a struct is of the struct
                                before = [*leading, *(y.attr for y in specs[:i] if isinstance(y, c.SAttr))]
                                after = self.attributes(_aligning(before)) | after
                            ty = self.record(x, declares, after)
                            self.waiting = waiting
                        case c.EnumSpec():
                            after = self.attributes(_following(specs, i))
                            ty = self.enum(x, declares, after)
                            if "mode" in after:
                                ty = self.with_attributes(ty, after)
                        case c.Typeof(unqual, arg):
                            if isinstance(arg, c.TypeofExpr):
                                v = self.expr(arg.arg)
                                if v.bits is not None:
                                    self.error("PC1015", arg.arg.loc, "'typeof' applied to a bit-field")
                                ty = _limited(v.ty)
                            elif isinstance(arg, c.TypeofType):
                                ty = self.type_name(arg.ty)
                            if unqual and ty is not None:
                                # (An array of atomic elements keeps that)
                                ty = qualified(unqualified(ty), _quals_of(ty) & ATOMIC) if isinstance(ty, Array) else unqualified(ty)
                        case c.AtomicType(of):
                            ty = self.type_name(of)
                            if _quals_of(ty) and not isinstance(ty, Array):
                                self.error("PC1015", s.loc, "'_Atomic' applied to a qualified type")
                            else:
                                self.check_quals(ty, ATOMIC, s.loc)
                                ty = qualified(ty, ATOMIC)
                        case c.ExtFloat(name):
                            ty = self.t.ext_floats.get(name, UNKNOWN)
                        case c.BitInt(e):
                            n = self.expr(e).val
                            words.append("BitInt")
                            ty = UNKNOWN if n is None or not 1 <= n <= 65535 else Integer(
                                f"_BitInt({n})", n, 1 if n <= 8 else 2 if n <= 16 else 4 if n <= 32 else self.bit_int_size(n), True, 3)
                        case c.Void():
                            ty = VOID
                        case c.AutoType():
                            storage.add("AutoType")
                        case _:
                            words.append(type(x).__name__)
                case c.SQual(q):
                    match q:
                        case c.Const():
                            quals |= CONST
                        case c.Volatile():
                            quals |= VOLATILE
                        case c.Restrict():
                            quals |= RESTRICT
                        case c.Atomic():
                            quals |= ATOMIC
                        case c.QAttr(a):
                            attrs.update(self.attributes((a,)))
                case c.SStorage(x):
                    storage.add(_name(x))
                case c.SAlignType(of):
                    align = max(align, self.alignof(self.type_name(of)) or 0)
                case c.SAlignExpr(e):
                    v = self.value(e)
                    self.check_alignment(v, e.loc, "PC1015")
                    align = max(align, v.val or 0)
                case _:
                    pass
        if ty is None and "AutoType" not in storage:
            is_complex = "Complex" in words
            words = sorted(w for w in words if w not in ("Complex", "Imaginary"))
            if "Double" in words or "Float" in words:
                ty = {("Float",): FLOAT, ("Double",): DOUBLE, ("Double", "Long"): self.t.ldouble}.get(tuple(words), UNKNOWN)
            elif is_complex and not words:
                ty = DOUBLE
            else:
                ty = self.t.int_specs.get(tuple(words), UNKNOWN)
            if is_complex and isinstance(ty, (Floating, Integer)):
                ty = Complex(ty)
        elif isinstance(ty, Integer) and "BitInt" in words and "Unsigned" in words:
            ty = Integer("unsigned " + ty.name, ty.bits, ty.size, False, ty.rank)
        elif isinstance(ty, Floating) and "Complex" in words:
            ty = Complex(ty)
        ty = ty or UNKNOWN
        attrs.update(self.attributes(_own(specs)))
        if attrs:
            ty = self.with_attributes(ty, attrs)
            if "aligned" in attrs:
                align = max(align, self.alignment(attrs["aligned"]))
        self.type_align = type_align
        self.convention = _convention(attrs)
        if quals & (ATOMIC | RESTRICT):
            self.check_quals(ty, quals, specs[0].loc)
        return Unknown(quals=quals) if isinstance(ty, Unknown) else qualified(ty, quals), storage, align

    def tag(self, tag: str | None, kind: str, new: bool) -> RecordDecl | EnumDecl:
        """The declaration of a tag; a new one if there is none (new: in this scope)."""
        if tag is not None:
            for scope in (self.tags[-1:] if new else reversed(self.tags)):
                d = scope.get(tag)
                if d is not None and (kind == "enum") == isinstance(d, EnumDecl) and (isinstance(d, EnumDecl) or d.kind == kind):
                    return d
        r: RecordDecl | EnumDecl = EnumDecl(tag) if kind == "enum" else RecordDecl(kind, tag, pointer=self.target.pointer)
        if tag is not None:
            self.tags[-1][tag] = r
        return r

    def record(self, x: c.StructSpec, declares: bool, after: dict[str, list[t.Any]]) -> Type:
        d = t.cast(RecordDecl, self.tag(x.tag, "struct" if x.kind is c.StructKind.Struct else "union",
                                        declares or x.fields is not None))
        if x.fields is None:
            return Record(d)
        attrs = {**self.attributes(x.attrs), **after}
        before = d if d.members is not None else None
        if before is not None:
            # A redefinition, which the checks of the grammar report
            d = RecordDecl(d.kind, d.tag, pointer=d.pointer)
            if d.tag is not None:
                self.tags[-1][d.tag] = d
        d.transparent = "transparent_union" in attrs
        members: list[Member] = []
        counted: list[tuple[str | None, c.Loc, str]] = []
        unnamed: list[tuple[Member, c.Loc]] = []  # those with a named type (Microsoft's extension)
        copied = "copy" in attrs or "ms_struct" in attrs  # its layout is not known then
        n = len(x.fields)
        for i, f in enumerate(x.fields):
            if isinstance(f, c.FieldAssert):
                self.static_assert(f.assertion)
                continue
            if isinstance(f, c.FieldDirective):
                self.directive(f.directive)
                continue
            f = t.cast(c.Field, f)
            base, _, align = self.specifiers(f.specs, leading=f.attrs)
            fattrs = self.attributes(f.attrs)
            type_align, convention = self.type_align, _convention(fattrs) or self.convention
            base = self.with_attributes(base, fattrs)
            if not f.declarators:
                if isinstance(base, Record) and (base.decl.tag is None or self.target.microsoft and base.decl.members is not None):
                    members.append(Member(None, base, align=align, packed="packed" in fattrs))
                    if self.target.microsoft and not any(isinstance(s, c.SType) and isinstance(s.spec, c.StructSpec) and s.spec.fields is not None for s in f.specs):
                        unnamed.append((members[-1], f.loc))
                continue
            for k, fd in enumerate(f.declarators):
                self.type_align, self.convention = type_align, convention
                name, ty = self.declarator(fd.decl, base) if fd.decl is not None else (None, base)
                own = {**self.attributes(_own(f.specs)), **fattrs, **self.attributes(fd.attrs),
                       **self.attributes(_outer(fd.decl))}
                ty = self.with_attributes(ty, self.attributes(fd.attrs))
                self.of_function(ty)
                m = Member(name, ty, align=max(align, self.alignment(own["aligned"]) if "aligned" in own else 0), packed="packed" in own)
                m.type_align = type_align if _element(ty) is base else 0
                loc = self.loc_of(fd.decl) if fd.decl is not None else f.loc
                if fd.width is not None:
                    m.bits = self.width(name, ty, fd.width)
                elif isinstance(ty, Function):
                    self.error("PC1015", loc, f"field '{name}' declared as a function")
                    m.type = UNKNOWN
                elif not is_complete(ty):
                    last = i == n - 1 and k == len(f.declarators) - 1 or d.kind == "union" or all(
                        isinstance(z, (c.FieldAssert, c.FieldDirective)) for z in x.fields[i + 1:])
                    if isinstance(ty, Array) and ty.length is None and is_complete(ty.of) and last:
                        d.flexible = True
                    elif not isinstance(ty, Array) or not is_complete(ty.of):
                        if isinstance(ty, Void):
                            self.error("PC1015", loc, f"variable or field '{name}' declared void")
                        else:
                            self.error("PC1003", loc, f"field '{name}' has incomplete type")
                        m.type = UNKNOWN
                copied = copied or "copy" in own
                if own.get("counted_by") and isinstance(own["counted_by"][0], c.Ident):
                    counted.append((name, loc, own["counted_by"][0].name))
                members.append(m)
        for m, loc in unnamed:  # (The checks of the grammar know the members of the others)
            others = {n for z in members if z is not m for n in ((z.name,) if z.name else z.type.decl.names if isinstance(z.type, Record) else ())}
            for name in t.cast(Record, m.type).decl.names:
                if name in others:
                    self.error("PC1015", loc, f"duplicate member '{name}'")
        for name, loc, arg in counted:
            if x.tag is not None and arg not in {y for z in members for y in ((z.name,) if z.name else z.type.decl.names if isinstance(z.type, Record) else ())}:
                self.error("PC1023", loc, f"argument '{arg}' to the 'counted_by' attribute is not a field declaration in the same structure as '{name}'")
        self.layout(d, members, attrs, not copied and not any(isinstance(m.type, Unknown) for m in members))
        if d.depth > _MAX_ANONYMOUS:
            return UNKNOWN
        if self.c23 and d.tag is not None:
            # The same members make the same type
            known = self.same.setdefault(d.tag, [])
            if before is not None and _alike(d, before):
                self.excused.append(("PC0712", x.loc))
                self.tags[-1][d.tag] = before
                return Record(before)
            d.same = next((z.same or z for z in known if z is not d and _alike(d, z)), None)
            known.append(d)
        return Record(d)

    def width(self, name: str | None, ty: Type, e: c.Expr) -> int | None:
        reads = self.reads
        v = self.expr(e)
        base = _int_of(unqualified(ty))
        shown = name or "<anonymous>"
        if isinstance(base, Unknown):
            return 0 if v.val is None else v.val
        if not isinstance(base, Integer):
            self.error("PC1015", e.loc, f"bit-field '{shown}' has invalid type")
            return 0
        if v.val is None:
            if self.varies(v, reads) or v.nc or not isinstance(v.ty, Unknown) and not _integral(v.ty):
                self.error("PC1014", e.loc, f"bit-field '{shown}' width not an integer constant")
            return 0
        if v.val > base.bits:
            self.error("PC1015", e.loc, f"width of '{shown}' exceeds its type")
        return max(v.val, 0)

    def layout(self, d: RecordDecl, members: list[Member], attrs: dict[str, list[t.Any]], known: bool) -> None:
        """Place the members as GCC does (place_field in its stor-layout.cc). Counts in bits."""
        if self.target.bit_fields == "ms":
            self.layout_ms(d, members, attrs, known)
            return
        packed, pack = "packed" in attrs, self.pack[-1] * 8
        at, end, align = 0, 0, 8  # end: of the largest member of a union
        for m in members:
            size, natural, user = self.sizeof(m.type), 8 * (m.type_align or self.alignof(m.type) or 1), 8 * m.align
            if isinstance(m.type, Array) and m.type.length is None:
                size = 0 if not m.type.vla else None
            if size is None:
                known, size = False, 0
            tight = m.packed or packed and (m.bits is not None or natural > 8)
            if d.kind == "union":
                at = 0
            whole = False  # a bit-field that is placed as an integer of its width
            if m.bits is None:
                al = user if tight and user else max(user, natural)
            elif m.bits == 0:
                al, tight = max(user, natural), False
            else:
                al = user or 1
                if m.bits in (8, 16, 32, 64, 128) and (m.bits == 8 or not tight) and at % m.bits == 0:
                    al, whole = max(al, m.bits), True
            if tight and not user:
                al = min(al, 8)
            if pack and m.bits != 0:
                al = min(al, pack)
            if m.bits is None:
                align = max(align, al)
            elif m.name is not None or self.target.bit_fields == "aapcs":
                align = max(align, al, natural if m.bits == 0 else min(natural, pack) if pack else 8 if tight else natural)
            at = -(-at // al) * al
            if m.bits and not whole and not tight and not pack and (at % natural + m.bits + natural - 1) // natural > 8 * size // natural:
                at = -(-at // natural) * natural
            m.offset, m.bit_offset = at // 8, at % 8
            at += 8 * size if m.bits is None else m.bits
            end = max(end, at)
        if "aligned" in attrs:
            align = max(align, 8 * self.alignment(attrs["aligned"]))
        self.name_members(d, members)
        d.align = align // 8
        d.size = -(-end // align) * align // 8 if known else None

    def layout_ms(self, d: RecordDecl, members: list[Member], attrs: dict[str, list[t.Any]], known: bool) -> None:
        """Place the members as Microsoft's compiler does, and Clang for its ABI (MicrosoftRecordLayoutBuilder). Counts in bytes."""
        most = 1 if "packed" in attrs else self.pack[-1]
        at, align, required = 0, 1, 1
        unit, room = 0, 0  # the size of the integer that the last bit-field is in, and the bits left there
        for m in members:
            of = m.type
            while isinstance(of, Array):
                of = of.of
            size, al = self.sizeof(m.type), self.alignof(of) or 1
            if isinstance(m.type, Array) and m.type.length is None:
                size = 0 if not m.type.vla else None
            if size is None:
                known, size = False, 0
            user = max(m.align, m.type_align, 1)
            if m.type_align and isinstance(m.type, Array):
                al = m.type_align
            if isinstance(of, Record):
                user = max(user, of.decl.required)
            al = max(1 if m.packed else min(al, most) if most else al, user)
            m.offset = m.bit_offset = 0
            if m.bits == 0 and not unit:
                m.offset = 0 if d.kind == "union" else at  # (ignored but after another bit-field)
                continue
            if m.bits is None:
                required = max(required, user)
            if d.kind == "union":
                at = max(at, size)
                if m.bits is None:
                    align = max(align, al)
                unit = size if m.bits else 0
                continue
            if m.bits and unit == size and m.bits <= room:
                bit = 8 * size - room
                m.offset, m.bit_offset = at - size + bit // 8, bit % 8
                room -= m.bits
                continue
            align = max(align, al)
            m.offset = at = -(-at // al) * al
            unit = size if m.bits else 0
            room = 8 * size - (m.bits or 0)
            if m.bits != 0:
                at += size
        if "aligned" in attrs:
            required = max(required, self.alignment(attrs["aligned"]))
        align = max(align, required)
        if "aligned" in attrs:
            required = align
        at = -(-at // align) * align
        self.name_members(d, members)
        d.align, d.required = align, required
        d.size = None if not known else at or (align if required >= 4 else 4)

    def name_members(self, d: RecordDecl, members: list[Member]) -> None:
        d.members, d.names = members, {}
        for m in members:
            if m.name is not None:
                d.names.setdefault(m.name, m)
            elif isinstance(m.type, Record) and m.bits is None:
                d.depth = max(d.depth, m.type.decl.depth + 1)
                for k in m.type.decl.names:
                    d.names.setdefault(k, m)

    def enum(self, x: c.EnumSpec, declares: bool, after: dict[str, list[t.Any]]) -> Type:
        d = t.cast(EnumDecl, self.tag(x.tag, "enum", declares or x.items is not None))
        if x.underlying is not None:
            under = _int_of(unqualified(self.specifiers(x.underlying)[0]))
            d.underlying, d.fixed = under if isinstance(under, Integer) else INT, True
        if x.items is None:
            return Enum(d)
        before = d if d.values else None
        if before is not None:
            # A redefinition, which the checks of the grammar report
            d = EnumDecl(d.tag, d.underlying if d.fixed else None, d.fixed)
            if d.tag is not None:
                self.tags[-1][d.tag] = d
        value: int | None = -1
        ty: Type = INT
        low = high = 0
        syms = []
        for item in x.items:
            if item.value is not None:
                reads = self.reads
                v = self.expr(item.value)
                if not isinstance(v.ty, Unknown) and not _integral(v.ty) or v.nc or self.varies(v, reads):
                    self.error("PC1014", item.value.loc, f"enumerator value for '{item.name}' is not an integer constant")
                value, ty = v.val, unqualified(_int_of(v.ty)) if _integral(v.ty) else INT
            elif value is not None:
                value += 1
            if value is not None:
                low, high = min(low, value), max(high, value)
                if -(1 << 31) <= value < 1 << 31:
                    ty = INT
                elif item.value is None or not isinstance(ty, Integer):
                    ty = self.t.fitting(value)
            s = Symbol("enumerator", d.underlying if d.fixed and d.underlying else ty, value, item.name, item, self.loc_of(item))
            self.symbols[id(item)] = s
            d.values[item.name] = value
            syms.append(s)
            self.names[-1][item.name] = s
        mode = after.get("mode") or self.attributes(x.attrs).get("mode")
        if mode and isinstance(mode[0], c.Ident):
            of = self.t.modes.get(mode[0].name.strip("_"))
            if of is not None and not any(_wrap(k, low) == low and _wrap(k, high) == high for k in of):
                self.error("PC1023", mode[0].loc, "specified mode too small for enumerated values")
        if not d.fixed and self.target.int_enums:
            d.underlying = INT
            for s in syms:
                s.ty, s.val = INT, None if s.val is None else _wrap(INT, s.val)
                d.values[s.name] = s.val
        elif not d.fixed:
            packed = "packed" in after or "packed" in self.attributes(x.attrs)
            choices = ((UCHAR, SCHAR, USHORT, SHORT) if packed else ()) + (UINT, INT, self.t.ulong, self.t.long, ULLONG, LLONG)
            d.underlying = next((k for k in choices if _wrap(k, low) == low and _wrap(k, high) == high), INT128)
            if d.underlying.bits > 32:
                for s in syms:
                    s.ty = d.underlying
        if self.c23 and (d.fixed or not self.target.int_enums and any(v is not None and _wrap(INT, v) != v for v in d.values.values())):
            for s in syms:
                s.ty = Enum(d)
        if self.c23 and d.tag is not None:
            alike = [z for z in self.same_enums.setdefault(d.tag, []) if z.values == d.values and z.underlying == d.underlying and z.fixed == d.fixed]
            if alike:
                d.same = alike[0].same or alike[0]
            if before is not None and before in alike:
                self.excused.append(("PC0713", x.loc))
                self.excused.append(("PC0702", x.loc))
            self.same_enums[d.tag].append(d)
        return Enum(d)

    # ------------------------------------------------ Declarators

    def quals(self, qs: t.Iterable[c.Qual]) -> int:
        r = 0
        for q in qs:
            name = type(q).__name__ if not isinstance(q, c.QAttr) else ""
            r |= {"Const": CONST, "Volatile": VOLATILE, "Restrict": RESTRICT, "Atomic": ATOMIC}.get(name, 0)
        return r

    def check_quals(self, ty: Type, quals: int, loc: c.Loc) -> None:
        """Whether a type can have these qualifiers."""
        if quals & ATOMIC and isinstance(ty, (Array, Function)):
            self.error("PC1015", loc, f"'_Atomic'-qualified {'array' if isinstance(ty, Array) else 'function'} type")
        if quals & RESTRICT:
            while isinstance(ty, Array):
                ty = ty.of
            if not isinstance(ty, (Pointer, Unknown)) or isinstance(ty, Pointer) and isinstance(ty.to, Function):
                self.error("PC1015", loc, "invalid use of 'restrict'")

    def type_name(self, n: c.TypeName) -> Type:
        waiting, self.waiting = self.waiting, []
        self.naming += 1
        ty = self.specifiers(n.specs)[0]
        if n.decl is not None:
            ty = self.declarator(n.decl, ty)[1]
        self.naming -= 1
        self.waiting = waiting
        self.types[id(n)] = ty
        return ty

    def declarator(self, d: c.Declarator, ty: Type, parameter: bool = False) -> tuple[str | None, Type]:
        """The name and type of a declarator for specifiers with type ty, whose alignment is type_align if that is not 0."""
        base, type_align = ty, self.type_align
        convention = self.convention  # of the next function: in `int *__stdcall f(int)`, it comes after the type returned
        while True:
            for qs in d.pointers:
                q = self.quals(qs)
                ty = _limited(Pointer(ty, quals=q))
                if q & RESTRICT:
                    self.check_quals(ty, RESTRICT, self.loc_of(d))
                attrs = self.attributes((a.attr for a in qs if isinstance(a, c.QAttr)), True)
                if attrs:
                    ty = self.with_attributes(ty, attrs)
                    convention = _convention(attrs) or convention
            x = d.direct
            while True:
                match x:
                    case c.DName(name):
                        return name, ty
                    case c.DAbstract():
                        return None, ty
                    case c.DParen(inner, attrs_):
                        found = self.attributes(attrs_)
                        if found:
                            convention = ("" if isinstance(ty, Function) else _convention(found)) or convention
                            ty = self.with_attributes(ty, found)
                        d = inner
                        break
                    case c.DArray(inner_, bound):
                        if (bound.static or bound.quals) and not (parameter and _is_name(inner_)):
                            self.error("PC1015", self.loc_of(x), "static or type qualifiers in non-parameter array declarator")
                        if _is_star(bound) and not self.prototypes:
                            self.error("PC1015", self.loc_of(x), "'[*]' not allowed in other than function prototype scope")
                        of, ty = ty, _limited(self.array(ty, bound, x))
                        if type_align and of is base and isinstance(ty, Array):
                            ty.align = type_align
                        x = inner_
                    case c.DFunc(inner_, params):
                        ty = self.prototype(ty, params, x)
                        if convention and isinstance(ty, Function):
                            ty.convention = convention
                        convention = ""
                        x = inner_
                    case c.DOldFunc(inner_, names):
                        self.returnable(ty, x)
                        ty = _limited(Function(ty, None if not self.c23 or names else (), convention=convention))
                        convention = ""
                        self.params = ({}, {}, list(names))
                        x = inner_
                    case c.DAttrs(inner_, attrs_):
                        found = self.attributes(attrs_)
                        if found:
                            convention = _convention(found) or convention
                            ty = self.with_attributes(ty, found)
                        x = inner_
                    case _:
                        return None, UNKNOWN

    def loc_of(self, x: t.Any) -> c.Loc:
        """The location of a part of the tree: of a declarator, that of the name."""
        while isinstance(x, (c.Declarator, c.DParen, c.DArray, c.DFunc, c.DOldFunc, c.DAttrs)):
            x = x.direct if isinstance(x, c.Declarator) else x.decl if isinstance(x, c.DParen) else x.inner
        if isinstance(x, c.Init):
            x = x.designators[0] if x.designators else x.value
        return getattr(x, "loc", c.NO_LOC)

    def returnable(self, ty: Type, x: t.Any) -> None:
        if isinstance(ty, Function):
            self.error("PC1015", self.loc_of(x), "function returning a function")
        elif isinstance(ty, Array):
            self.error("PC1015", self.loc_of(x), "function returning an array")

    def array(self, of: Type, bound: c.ArrayBound, x: t.Any) -> Type:
        loc = self.loc_of(x)
        if isinstance(of, (Void, Function)):
            self.error("PC1015", loc, f"declaration of an array of {'voids' if isinstance(of, Void) else 'functions'}")
            of = UNKNOWN
        elif not is_complete(of):
            self.error("PC1003", loc, f"array type has incomplete element type '{of}'")
            of = UNKNOWN
        s = bound.size
        if isinstance(s, c.Size):
            reads = self.reads
            v = self.expr(s.value)
            ty = _int_of(v.ty)
            if not isinstance(ty, (Unknown, Integer)):
                self.error("PC1018", s.value.loc, "size of array has non-integer type")
                return Array(of, None, True)
            if v.val is not None:
                if v.val < 0:
                    self.error("PC1015", s.value.loc, "size of array is negative")
                return Array(of, max(v.val, 0), varies=v.folded and not self.target.microsoft)
            # (GCC knows the value of `({ 1; })`)
            varies = (v.nc or v.var or self.varies(v, reads)) and (v.nc or not isinstance(s.value, c.StmtExpr))
            if len(self.names) == 1 and not self.naming:
                if varies:
                    self.error("PC1015", s.value.loc, "variably modified type at file scope")
                return Array(UNKNOWN, None, True)
            return Array(of, None, True, varies=varies)
        return Array(of, None, _is_star(bound))

    def adjusted(self, ty: Type) -> Type:
        """The type of a parameter (6.7.6.3)."""
        if isinstance(ty, Array):
            return Pointer(ty.of)
        if isinstance(ty, Function):
            return Pointer(ty)
        return ty

    def prototype(self, returns: Type, ps: c.Params, x: t.Any) -> Type:
        self.returnable(returns, x)
        self.enter()
        waiting, self.waiting = self.waiting, []
        types: list[Type] = []
        names: list[str | None] = []
        for i, p in enumerate(ps.params):
            base, storage, _ = self.specifiers(p.specs)
            self.prototypes += 1
            name, ty = self.declarator(p.decl, base, True) if p.decl is not None else (None, base)
            self.prototypes -= 1
            attrs = self.attributes(p.attrs)
            if attrs:
                ty = self.with_attributes(ty, attrs)
            self.of_function(ty)
            if isinstance(ty, Void) and name is None:
                loc = p.specs[0].loc if p.decl is None else self.loc_of(p.decl)
                if len(ps.params) > 1 or ps.variadic:
                    self.error("PC1015", loc, "'void' must be the only parameter")
                    ty = UNKNOWN
                else:
                    if ty.quals:
                        self.error("PC1015", loc, "'void' as only parameter may not be qualified")
                    break
            if isinstance(ty, Void) and name is not None:
                self.error("PC1015", self.loc_of(p.decl), f"parameter {i + 1} ('{name}') has void type")
                ty = UNKNOWN
            ty = self.adjusted(ty)
            types.append(ty)
            names.append(name)
            if name is not None:
                s = Symbol("parameter", ty, name=name, node=p, loc=self.loc_of(p.decl))
                s.auto = s.defined = True
                s.reg = "Register" in storage
                self.symbols[id(p)] = s
                self.names[-1][name] = s
        self.waiting = waiting
        self.params = (self.names.pop(), self.tags.pop(), names)
        self.vms.pop()
        return _limited(Function(returns, tuple(unqualified(p) for p in types), ps.variadic))

    # ------------------------------------------------ Declarations

    def static_assert(self, a: c.StaticAssert) -> None:
        reads = self.reads
        v = self.expr(a.cond)
        if not isinstance(v.ty, Unknown) and not _integral(v.ty):
            self.error("PC1018", a.cond.loc, "expression in static assertion is not an integer")
        elif v.val == 0:
            self.warn("PC1058", a.cond.loc, "static assertion failed")
        elif v.val is None and (v.nc or self.varies(v, reads)):
            self.error("PC1014", a.cond.loc, "expression in static assertion is not constant")

    def declaration(self, d: c.Decl) -> None:
        if isinstance(d, c.StaticAssertDecl):
            self.static_assert(d.assertion)
            return
        if not isinstance(d, c.Declaration):
            return
        base, storage, align = self.specifiers(d.specs, not d.inits, d.attrs)
        attrs = self.attributes(d.attrs)
        type_align, convention = self.type_align, _convention(attrs) or self.convention
        if attrs:
            base = self.with_attributes(base, attrs)
        self.types[id(d)] = base
        at_file = len(self.names) == 1
        if not d.inits:
            self.waiting.clear()
        for x in d.inits:
            self.type_align, self.convention = type_align, convention
            name, ty = self.declarator(x.decl, base, self.old_params)
            own = self.attributes(x.attrs)
            if own:
                ty = self.with_attributes(ty, own)
            own.update(self.attributes(_outer(x.decl)))
            self.of_function(ty)
            if name is None:
                continue
            loc = self.loc_of(x.decl)
            if loc is c.NO_LOC:
                loc = d.loc
            if "Typedef" in storage:
                old = self.names[-1].get(name)
                if old is None or old.kind != "typedef" or not isinstance(ty, Unknown):
                    if old is not None and old.kind == "typedef" and not compatible(old.ty, ty):
                        self.error("PC1011", loc, f"conflicting types for '{name}'; have '{ty}'")
                    if isinstance(ty, Array) and ty.vla or old is None or not isinstance(old.ty, Array) or old.ty.length is None:
                        s = self.names[-1][name] = Symbol("typedef", ty, name=name, node=x, loc=loc)
                        aligned = [self.alignment(a["aligned"]) for a in (attrs, own) if "aligned" in a]
                        s.align = max([align, *aligned]) or (type_align if _element(ty) is base else 0)
                        if old is not None:
                            s.align = max(s.align, old.align)
                        self.modified(name, ty)
                    self.symbols[id(x)] = self.names[-1][name]
                continue
            if "AutoType" in storage or self.c23 and "Auto" in storage and not self.has_type(d.specs):
                v = self.expr(x.init.value) if isinstance(x.init, c.IExpr) else _BAD
                ty = qualified(unqualified(self.rvalue(v).ty), base.quals | (CONST if "Constexpr" in storage else 0))
                self.declare(name, ty, storage, loc, True, x)
                self.modified(name, ty)
                continue
            s = self.variable(name, ty, storage, x, loc, at_file)
            s.align = max([s.align, align, *(self.alignment(a["aligned"]) for a in (attrs, own) if "aligned" in a)]) or (
                type_align if _element(ty) is base else 0)

    def has_type(self, specs: t.Iterable[c.Spec]) -> bool:
        return any(isinstance(s, c.SType) for s in specs)

    def declare(self, name: str, ty: Type, storage: set[str], loc: c.Loc, defines: bool, node: t.Any, nested: bool = False,
                implicit: bool = False) -> Symbol:
        """Enter a variable or function, which must fit its other declarations. nested: a function defined in a function;
        implicit: a function without a type."""
        scope = self.names[-1]
        old = scope.get(name)
        linked = not nested and (len(self.names) == 1 or "Extern" in storage or isinstance(ty, Function) and "Auto" not in storage)
        if old is None and linked and len(self.names) > 1:
            old = self.lookup(name)
            if old is not None and not old.linked:
                old = None
        visible = old is not None
        if linked:
            old = old or self.externals.get(name)
        if old is not None and old.kind == "variable" and linked:
            if isinstance(ty, Function) and isinstance(old.ty, Function) and not ty.convention and old.ty.convention:
                ty = dataclasses.replace(ty, convention=old.ty.convention)
            implicit = implicit or old.implicit
            if implicit and isinstance(old.ty, Function) and isinstance(ty, Function) and (
                    isinstance(old.ty.returns, Void) or isinstance(ty.returns, Void)):
                # (GCC only warns, if either was declared without a type)
                s = Symbol("variable", ty, name=name)
            elif not compatible(old.ty, ty) or not self.old_style_fits(old.ty, ty):
                self.error("PC1011", loc, f"conflicting types for '{name}'; have '{ty}'")
                s = Symbol("variable", ty, name=name)
            else:
                s = Symbol("variable", ty, name=name) if len(self.names) > 1 else old
                s.ty = composite(ty, old.ty) if visible else ty
            s.linkage, s.align, s.thread = old.linkage, old.align, old.thread
            s.defined = old.defined or defines
        else:
            s = Symbol("variable", ty, name=name)
            s.defined = defines
        if s.node is None or defines:
            s.node, s.loc = node, loc
        self.symbols[id(node)] = s
        s.thread = s.thread or "ThreadLocal" in storage or "GnuThread" in storage
        s.linked = linked
        if linked:
            s.linkage = s.linkage or ("internal" if "Static" in storage or "Constexpr" in storage else "external")
            self.externals[name] = s
        s.auto = not linked and "Static" not in storage and "Constexpr" not in storage
        s.reg = "Register" in storage
        scope[name] = s
        return s

    def old_style_fits(self, a: Type, b: Type) -> bool:
        """Whether `f()` and a prototype fit: its parameters have the types that arguments are promoted to."""
        if not isinstance(a, Function) or not isinstance(b, Function) or (a.params is None) == (b.params is None):
            return True
        if self.defined_old:
            return True
        ps = a if a.params is not None else b
        return not ps.variadic and all(
            not isinstance(p, (Integer, Floating)) or p.name != "float" and (not isinstance(p, Integer) or p.rank >= 3) for p in ps.params or ())

    #: Whether the declarations are those of the parameters of such a definition
    old_params = False
    #: Whether there was a definition in the style of K&R, whose parameters are not known here
    defined_old = False

    def variable(self, name: str, ty: Type, storage: set[str], node: c.InitDeclarator, loc: c.Loc, at_file: bool) -> Symbol:
        init = node.init
        if node.asm_name is not None and isinstance(node.decl.direct, c.DAttrs):
            self.warn("PC1063", loc, "attributes before an 'asm' label (GCC takes them only after it)")
        if "Constexpr" in storage:
            if _restless(ty):
                self.error("PC1015", loc, f"invalid qualifiers for {'field of ' if isinstance(_element(ty), Record) and not _quals_of(ty) & ~CONST else ''}'constexpr' object")
            ty = qualified(ty, CONST)
        if isinstance(ty, Function):
            if init is not None:
                self.error("PC1013", loc, f"function '{name}' is initialized like a variable")
            return self.declare(name, ty, storage, loc, False, node)
        if isinstance(ty, Void):
            if init is not None or "Extern" not in storage and (not at_file or "Static" in storage):  # (GCC accepts `void x;` in a file)
                self.error("PC1015", loc, f"variable or field '{name}' declared void")
                ty = UNKNOWN
            return self.declare(name, ty, storage, loc, False, node)
        if self.old_params:
            ty = self.adjusted(ty)
        external = "Extern" in storage
        if at_file or external or "Static" in storage:
            of, direct = ty, True
            while isinstance(of, (Array, Pointer)):
                if isinstance(of, Array) and of.varies and of.length is not None:
                    if direct:
                        self.warn("PC1062", loc, f"variably modified '{name}' at file scope" if at_file else f"storage size of '{name}' isn't constant")
                        break
                elif isinstance(of, Array) and of.varies and (at_file or external or direct):
                    self.error("PC1015", loc, f"variably modified '{name}' at file scope" if at_file else f"storage size of '{name}' isn't constant" if direct else
                               "object with variably modified type must have no linkage")
                    break
                direct = direct and isinstance(of, Array)
                of = of.of if isinstance(of, Array) else of.to
        s = self.declare(name, ty, storage, loc, init is not None or not at_file and not external, node)
        ty = s.ty
        self.modified(name, ty)
        static = at_file or "Static" in storage or "Constexpr" in storage or external
        outer, self.fixed = self.fixed, True
        if init is not None:
            if _is_vla(ty) and not (isinstance(init, c.IList) and not init.items):
                self.error("PC1013", loc, "variable-sized object may not be initialized")
                self.visit_init(init)
            elif isinstance(ty, Array) and ty.length is None and is_complete(ty.of):
                n = self.initialize(ty, init, static)
                if n is not None:
                    s.ty = Array(ty.of, n)
                else:
                    s.ty = UNKNOWN
            elif not is_complete(ty):
                if not isinstance(ty, Unknown):
                    self.error("PC1003", loc, f"variable '{name}' has initializer but incomplete type")
                    s.ty = UNKNOWN
                self.visit_init(init)
            else:
                self.initialize(ty, init, static)
        elif at_file and not external:
            if not is_complete(ty):
                self.tentative.append((name, s, loc))
        elif not external and not is_complete(ty):
            what = f"array size missing in '{name}'" if isinstance(ty, Array) and is_complete(ty.of) else f"storage size of '{name}' isn't known"
            self.error("PC1003", loc, what)
            s.ty = UNKNOWN
        s.unsure = not static and not self.fixed and _quals_of(ty) & (CONST | VOLATILE) == CONST
        self.fixed = outer
        # (To Microsoft's compiler, a const variable is a constant too)
        if ("Constexpr" in storage or self.target.microsoft and ty.quals & (CONST | VOLATILE) == CONST) and isinstance(init, c.IExpr) and _integral(ty):
            v = self.values.get(id(init.value))
            s.val = None if v is None else _wrap(ty, v)
        return s

    def modified(self, name: str, ty: Type) -> None:
        """Note a declaration in a block that a jump must not pass, if its type is variably modified."""
        while isinstance(ty, (Array, Pointer, Function)):
            if isinstance(ty, Array) and ty.vla:
                self.vms[-1] = (self.vms[-1], name)
                return
            ty = ty.of if isinstance(ty, Array) else ty.to if isinstance(ty, Pointer) else ty.returns

    def redefine(self, name: str, own: Symbol, old: Symbol | None, inline: str, loc: c.Loc) -> None:
        """A definition of a function at file scope, after the declaration old. inline: as in Symbol."""
        if old is not None and old.defined and (old.inline or inline) and (old.inline != "extern" or inline == "extern"):
            # (The checks of the grammar report the others)
            self.error("PC1020", loc, f"redefinition of '{name}'")
        own.inline = inline

    def no_stars(self, d: c.Declarator) -> None:
        """Report the `[*]` of the parameters of a function that is defined."""
        x: c.Direct = d.direct
        ps: c.Params | None = None
        while not isinstance(x, (c.DName, c.DAbstract)):
            if isinstance(x, c.DParen):
                ps = None if x.decl.pointers else ps
                x = x.decl.direct
            elif isinstance(x, (c.DArray, c.DFunc, c.DOldFunc, c.DAttrs)):
                ps = x.params if isinstance(x, c.DFunc) else ps
                x = x.inner
            else:
                return
        for p in ps.params if ps is not None else ():
            y: c.Direct | None = p.decl.direct if p.decl is not None else None
            while isinstance(y, (c.DParen, c.DArray, c.DFunc, c.DOldFunc, c.DAttrs)):
                if isinstance(y, c.DArray) and _is_star(y.bound):
                    self.error("PC1015", self.loc_of(p.decl), "'[*]' not allowed in other than function prototype scope")
                    break
                y = y.decl.direct if isinstance(y, c.DParen) else y.inner

    def function(self, f: c.FunctionDef) -> None:
        base, storage, _ = self.specifiers(f.specs)
        self.params = None
        own: Symbol | None = None
        name, ty = self.declarator(f.decl, base)
        if isinstance(f.decl.direct, c.DAttrs) and any(isinstance(x, c.GnuAttribute) for x in f.decl.direct.attrs):
            self.warn("PC1063", f.loc, "attributes should be specified before the declarator in a function definition")
        self.no_stars(f.decl)
        # The parameters are those of the declarator next to the name, which is read last
        params = self.params_of(f.decl)
        attrs = self.attributes(f.attrs)
        if attrs:
            ty = self.with_attributes(ty, attrs)
        self.of_function(ty)
        if name is None or not isinstance(ty, Function):
            if name is not None:
                self.declare(name, UNKNOWN, storage, f.loc, True, f)
            returns: Type = UNKNOWN
        else:
            returns = ty.returns
            if not is_complete(returns) and not isinstance(returns, Void):
                self.error("PC1003", f.loc, "return type is an incomplete type")
                returns = UNKNOWN
            if ty.params is None or f.old_params:
                self.defined_old = True
            old = self.globals.get(name)
            before = None if old is None else Symbol(old.kind, old.ty)
            if old is not None and before is not None:
                before.defined, before.inline = old.defined, old.inline
            own = self.declare(name, ty, storage | {"Static"} if len(self.names) > 1 else storage, f.loc, True, f, len(self.names) > 1, not self.has_type(f.specs))
            if len(self.names) == 1:
                gnu = "gnu_inline" in attrs or "gnu_inline" in self.attributes(_own(f.specs))
                inline = "inline" if gnu or any(isinstance(x, c.SFunc) and _name(x.spec) == "Inline" for x in f.specs) else ""
                if inline and "Extern" in storage and (self.c89 or gnu):
                    inline = "extern"
                self.redefine(name, own, before, inline, f.loc)
        self.enter()
        if params is not None:
            names, tags, order = params
            self.names[-1].update(names)
            self.tags[-1].update(tags)
            self.old_params = True
            for d in f.old_params:
                self.declaration(d)
            self.old_params = False
            given: list[Type] = []
            for n in order:
                s = self.names[-1].get(n) if n is not None else None
                if n is not None and s is None:
                    s = self.names[-1][n] = Symbol("parameter", INT, name=n)
                if s is not None:
                    given.append(s.ty)
                    s.ty = self.adjusted(s.ty)
                    s.auto = s.defined = True
                    s.kind, s.linkage, s.linked = "parameter", "", False
                    if not is_complete(s.ty):
                        self.error("PC1003", f.loc, f"parameter '{n}' has incomplete type")
                        s.ty = UNKNOWN
                        if own is not None and isinstance(own.ty, Function):
                            own.ty = dataclasses.replace(own.ty, params=None)
            if isinstance(ty, Function) and ty.params is None and own is not None and isinstance(own.ty, Function) and own.ty.params is not None:
                # In the style of K&R, after a prototype
                ps = own.ty.params
                if len(ps) != len(given):
                    if not own.ty.variadic:
                        self.error("PC1011", f.loc, "number of arguments doesn't match prototype")
                else:
                    for n, a, b in zip(order, ps, given):
                        if not compatible(unqualified(a), unqualified(b)) and not compatible(unqualified(a), promoted(b) if _integral(b) else b):
                            self.error("PC1011", f.loc, f"argument '{n}' doesn't match prototype")
            self.parameters[id(f)] = tuple(self.names[-1].get(n) if n is not None else None for n in order)
        (outer, switch), fn = (self.fn, self.switch), _Function(returns, not isinstance(ty, Function) or ty.variadic)
        self.fn, self.switch = fn, None
        self.items(f.body)
        self.jumps(fn)
        self.fn, self.switch = outer, switch
        self.leave()

    def jumps(self, fn: _Function) -> None:
        """What the function's gotos jump into."""
        for loc, name, vm in fn.gotos:
            to = fn.labels.get(name)
            # (With __label__, a name can have more than one label)
            if to is not None and len(to) == 1 and not _within(vm, to[0]):
                self.error("PC1019", loc, "jump into scope of identifier with variably modified type")

    def params_of(self, d: c.Declarator) -> tuple[_Names, _Tags, list[str | None]] | None:
        """The scope of the parameters of the function that a declarator defines: self.params, unless what is next to
        its name is no function."""
        x = d.direct
        while True:
            match x:
                case c.DParen(inner):
                    x = inner.direct
                case c.DAttrs(inner_, _):
                    x = inner_
                case c.DFunc() | c.DOldFunc() | c.DArray():
                    return self.params
                case _:
                    return None

    # ------------------------------------------------ Initializers

    def visit_init(self, x: c.Initializer) -> None:
        """Only look at the expressions."""
        if isinstance(x, c.IExpr):
            self.expr(x.value)
            return
        for i in t.cast(c.IList, x).items:
            for d in i.designators:
                self.designator_exprs(d)
            self.visit_init(i.value)

    def designator_exprs(self, d: c.Designator) -> tuple[int | None, int | None]:
        if isinstance(d, c.DIndex):
            v = self.expr(d.index)
            return v.val, v.val
        if isinstance(d, c.DRange):
            return self.expr(d.first).val, self.expr(d.last).val
        return None, None

    def string_for(self, ty: Type, v: _V, e: c.Expr) -> bool:
        """Whether e is a string literal that initializes an array of type ty."""
        if not isinstance(e, c.StringLit) or not isinstance(ty, Array) or not isinstance(v.ty, Array):
            return False
        a, b = unqualified(ty.of), unqualified(v.ty.of)
        if not isinstance(a, Integer) or not isinstance(b, Integer):
            return isinstance(a, Unknown)
        return not ty.of.quals & ATOMIC and (a.size == b.size == 1 and a.name != "_Bool" or a.name == b.name)

    def varies(self, v: _V, reads: int) -> bool:
        """Whether an expression is no integer constant expression, for it reads a variable, a const one too. reads: self.reads before it."""
        if v.val is not None or isinstance(v.ty, (Unknown, Array, Function)):
            return False
        # (C23 has variables that are constants, and members of these)
        return v.nc or v.lv and v.var or not self.c23 and not self.target.microsoft and (v.lv or self.reads != reads)

    def not_static(self, v: _V, e: c.Expr, ty: Type) -> bool:
        """Whether an expression, not converted yet, is certainly no initializer of a static object. (GCC knows the values of const ones)"""
        if self.fn is not None and isinstance(e, c.CompoundLit) and isinstance(v.ty, Array) and isinstance(ty, Pointer):
            return True  # the address of an automatic object
        return v.nc or v.lv and v.var and not isinstance(v.ty, (Unknown, Array, Function))

    def initialize(self, ty: Type, x: c.Initializer, static: bool) -> int | None:
        """Check an initializer of an object. Of an array: gives its length."""
        if isinstance(x, c.IExpr):
            unsure, self.unsure = self.unsure, 0
            v = self.expr(x.value)
            fixed = not self.not_static(v, x.value, ty) or isinstance(ty, Unknown)
            if static and not fixed:
                self.error("PC1014", x.value.loc, "initializer element is not constant")
            elif static and self.unsure and v.val is None:
                self.warn("PC1062", x.value.loc, "initializer element is not constant")
            self.fixed = self.fixed and fixed and not self.unsure
            self.unsure = unsure
            return self.init_with(ty, v, x.value)
        if isinstance(ty, Unknown):
            self.visit_init(x)
            return None
        items = t.cast(c.IList, x).items
        if not isinstance(ty, (Array, Record, Vector)):
            if not items:
                return None
            if items[0].designators:
                self.error("PC1013", self.loc_of(items[0]), "designator in initializer for scalar type")
                self.visit_init(x)
                return None
            self.places[id(items[0])] = ()
            self.initialize(ty, items[0].value, static)
            if len(items) > 1:
                self.warn("PC1057", self.init_loc(items[1]), "excess elements in scalar initializer")
                for i in items[1:]:
                    self.visit_init(i.value)
            return None
        if len(items) == 1 and isinstance(ty, Array) and not items[0].designators and isinstance(items[0].value, c.IExpr) and isinstance(
                items[0].value.value, c.StringLit):
            e = items[0].value.value
            v = self.expr(e)
            if self.string_for(ty, v, e):
                self.places[id(items[0])] = ()
                return t.cast(Array, v.ty).length
            if isinstance(ty.of, Integer) and isinstance(v.ty, Array):
                self.error("PC1013", e.loc, f"cannot initialize array of '{ty.of}' from a string literal with type array of '{unqualified(v.ty.of)}'")
                return None
        self.listed += 1
        self.arrays += isinstance(ty, Array)
        n = self.init_list(ty, items, static)
        self.arrays -= isinstance(ty, Array)
        self.listed -= 1
        return n

    def init_flexible(self, stack: list[list[t.Any]], target: Type, x: c.Initializer, static: bool) -> None:
        """Check that a flexible array member may be initialized."""
        if isinstance(target, Array) and target.length is None and isinstance(stack[-1][0], Record) and (
                stack[-1][0].decl.flexible and not (isinstance(x, c.IList) and not x.items)):
            while isinstance(x, c.IList) and x.items:
                x = x.items[0].value
            loc = x.value.loc if isinstance(x, c.IExpr) else x.loc
            text = isinstance(x, c.IExpr) and isinstance(x.value, c.StringLit) and not self.arrays and not any(isinstance(z[0], Array) for z in stack)
            if not static:
                self.error("PC1013", loc, "non-static initialization of a flexible array member")
            elif (self.listed > 1 or len(stack) > 1) and not text:  # (GCC takes a string)
                self.error("PC1013", loc, "initialization of flexible array member in a nested context")

    def init_loc(self, i: c.Init) -> c.Loc:
        x = i.value
        while isinstance(x, c.IList) and x.items:
            x = x.items[0].value
        return x.value.loc if isinstance(x, c.IExpr) else self.loc_of(i)

    def init_with(self, ty: Type, v: _V, e: c.Expr) -> int | None:
        if isinstance(ty, Array):
            if self.string_for(ty, v, e):
                n = t.cast(Array, v.ty).length
                if n is not None and ty.length is not None and n - 1 > ty.length:
                    self.warn("PC1057", e.loc, "initializer-string for array is too long")
                return n
            if isinstance(e, c.CompoundLit) and isinstance(v.ty, Array) and compatible(ty, v.ty):
                return v.ty.length
            if not isinstance(v.ty, Unknown) and not isinstance(ty.of, Unknown):
                self.error("PC1013", e.loc, "invalid initializer")
            return None
        self.assign(ty, v, e.loc, "initialization of '{0}' from '{1}'", "initializing")
        return None

    def children(self, ty: Type) -> int | None:
        """How many parts an initializer list gives to ty; None: any number."""
        if isinstance(ty, Array):
            return ty.length
        if isinstance(ty, Vector):
            return ty.length
        if isinstance(ty, Record):
            ms = ty.decl.members or ()
            n = sum(1 for m in ms if m.name is not None or m.bits is None)
            return min(n, 1) if ty.decl.kind == "union" else n
        return 0

    def child(self, ty: Type, i: int) -> Type:
        if isinstance(ty, (Array, Vector)):
            return ty.of
        m = self.member_at(t.cast(Record, ty), i)
        return m.type if m is not None else UNKNOWN

    def member_at(self, ty: Record, i: int) -> Member | None:
        """The member that the part number i of an initializer list is for."""
        ms = [m for m in ty.decl.members or () if m.name is not None or m.bits is None]
        return ms[i] if i < len(ms) else None

    def way(self, stack: list[list[t.Any]]) -> tuple[Step, ...]:
        """The way to the part that is next."""
        steps: list[Step] = []
        for ty, i, more in stack:
            if isinstance(ty, Record):
                m = self.member_at(ty, i)
                if m is not None:
                    steps.append(m)
            else:
                steps.append((i - more, i))
        return tuple(steps)

    def init_list(self, ty: Type, items: t.Sequence[c.Init], static: bool) -> int | None:
        # Where the next initializer goes: the objects around it, each with the number of its next part, and how many
        # before it a range of a designator has too
        stack: list[list[t.Any]] = [[ty, 0, 0]]
        longest = 0
        excess = False
        for item in items:
            value = item.value
            if item.designators:
                stack = [[ty, 0, 0]]
                excess = False
                ok = True
                for k, d in enumerate(item.designators):
                    lo, hi = self.designator_exprs(d)
                    if not ok:
                        continue
                    if k:
                        inner = self.child(stack[-1][0], stack[-1][1])
                        stack.append([inner, 0, 0])
                    ok = self.designate(stack, d, lo, hi, item)
                if not ok:
                    self.visit_init(value)
                    stack = [[ty, 0, 0]]
                    excess = True
                    longest = -1
                    continue
            v: _V | None = None
            e: c.Expr | None = None
            if isinstance(value, c.IExpr):
                e = value.value
                v = self.expr(e)
            while len(stack) > 1 and (n := self.children(stack[-1][0])) is not None and stack[-1][1] >= n:
                stack.pop()
                stack[-1][1:] = stack[-1][1] + 1, 0
            n = self.children(stack[0][0])
            if len(stack) == 1 and n is not None and stack[0][1] >= n or isinstance(stack[-1][0], Unknown):
                if v is None:
                    self.visit_init(value)
                if not excess and not isinstance(stack[-1][0], Unknown):
                    excess = True
                    kind = "array" if isinstance(ty, Array) else "vector" if isinstance(ty, Vector) else t.cast(Record, ty).decl.kind
                    self.warn("PC1057", self.init_loc(item), f"excess elements in {kind} initializer")
                continue
            target = self.child(stack[-1][0], stack[-1][1])
            self.init_flexible(stack, target, value, static)
            if v is None or e is None:
                self.places[id(item)] = self.way(stack)
                self.initialize(target, value, static)
            else:
                # Without braces of its own, a value goes to the first scalar in the object, or to the whole of it if it fits
                while isinstance(target, (Array, Record, Vector)) and not isinstance(v.ty, Unknown):
                    if self.string_for(target, v, e) or isinstance(target, (Record, Vector)) and compatible(unqualified(target), unqualified(v.ty)):
                        break
                    if self.children(target) == 0:
                        self.warn("PC1057", self.init_loc(item), f"excess elements in {'array' if isinstance(target, Array) else self.kind(target)} initializer")
                        v = _BAD
                        target = UNKNOWN
                        break
                    if isinstance(target, Vector) and isinstance(unqualified(v.ty), Vector):
                        break
                    stack.append([target, 0, 0])
                    target = self.child(target, 0)
                if v is not _BAD:
                    self.places[id(item)] = self.way(stack)
                if static and self.not_static(v, e, target):
                    self.error("PC1014", e.loc, "initializer element is not constant")
                self.init_with(target, v, e)
            if longest >= 0:
                longest = max(longest, stack[0][1] + 1)
            stack[-1][1:] = stack[-1][1] + 1, 0
        return longest if longest >= 0 else None

    def designate(self, stack: list[list[t.Any]], d: c.Designator, lo: int | None, hi: int | None, item: c.Init) -> bool:
        ty = stack[-1][0]
        loc = self.loc_of(d)
        if isinstance(ty, Unknown):
            return False
        if isinstance(d, c.DField):
            if not isinstance(ty, Record):
                self.error("PC1013", loc, "field name not in record or union initializer")
                return False
            way = ty.decl.find(d.name)
            if way is None:
                if ty.decl.members is not None:
                    self.error("PC1002", loc, f"'{ty}' has no member named '{d.name}'")
                return False
            for k, m in enumerate(way):
                if k:
                    stack.append([way[k - 1].type, 0, 0])
                ms = [z for z in t.cast(Record, stack[-1][0]).decl.members or () if z.name is not None or z.bits is None]
                if stack[-1][0].decl.kind == "union":
                    # (As if it were the only member)
                    stack[-1][0] = _only(stack[-1][0], m)
                    stack[-1][1] = 0
                else:
                    stack[-1][1] = ms.index(m)
            return True
        if not isinstance(ty, (Array, Vector)):
            self.error("PC1013", loc, "array index in non-array initializer")
            return False
        if lo is None or hi is None:
            return False
        if ty.length is not None and (hi >= ty.length or lo < 0):
            self.error("PC1013", loc, "array index in initializer exceeds array bounds")
            return False
        stack[-1][1:] = hi, hi - lo
        return True

    # ------------------------------------------------ Conversions

    def rvalue(self, v: _V) -> _V:
        """The value of an lvalue: arrays and functions become pointers, and qualifiers go (6.3.2.1)."""
        ty = v.ty
        if isinstance(ty, Array):
            r = _V(Pointer(ty.of), nc=v.nc)
        elif isinstance(ty, Function):
            r = _V(Pointer(ty), nc=v.nc)
        elif v.lv or ty.quals:
            if v.lv and v.expr is not None and not isinstance(ty, Void) and not is_complete(ty):
                self.undefined(v.expr, ty)
                return _BAD
            r = _V(_bit_field(unqualified(ty), v.bits, self.target.wide_bit_fields), val=v.val, nc=v.nc or v.var)
            self.reads += v.lv
            r.null_ptr = v.null_ptr
            r.folded = v.folded
        else:
            return v
        e = v.expr
        if e is not None and not isinstance(ty, Unknown):
            self.note(e, v.at, ("decay" if isinstance(ty, (Array, Function)) else "load", r.ty))
            r.expr, r.at = e, v.at + 1
        return r

    def value(self, e: c.Expr) -> _V:
        return self.rvalue(self.expr(e))

    def quiet(self, v: _V) -> bool:
        return isinstance(v.ty, Unknown)

    def not_void(self, v: _V, loc: c.Loc) -> bool:
        if isinstance(v.ty, Void):
            self.error("PC1008", loc, "void value not ignored as it ought to be")
            return False
        return not isinstance(v.ty, Unknown)

    def condition(self, e: c.Expr) -> _V:
        v = self.value(e)
        if self.not_void(v, e.loc) and not _scalar(v.ty):
            self.error("PC1004", e.loc, f"used {self.kind(v.ty)} type value where scalar is required")
        return v

    def kind(self, ty: Type) -> str:
        return ty.decl.kind if isinstance(ty, Record) else "vector" if isinstance(ty, Vector) else "void"

    def assign(self, ty: Type, v: _V, loc: c.Loc, what: str, doing: str, to: str = "") -> None:
        """Check the conversion of a value to ty as if by assignment (6.5.16.1). what: of the warnings, with both types;
        doing: of the errors; to: before the types of these, for an argument."""
        v = self.rvalue(v)
        a, b = unqualified(ty), v.ty
        if isinstance(a, Unknown) or not self.not_void(v, loc):
            return
        self.convert(v, a, "assign")
        if isinstance(a, (Integer, Enum, Floating, Complex)):
            if isinstance(b, (Integer, Enum, Floating, Complex)):
                return
            if isinstance(b, (Pointer, NullptrT)) and _int_of(a) == BOOL:
                return
            if isinstance(b, Pointer) and isinstance(a, (Integer, Enum)):
                if not isinstance(b.to, Unknown):
                    self.warn("PC1052", loc, f"{what.format(ty, b)} makes integer from pointer without a cast")
                return
        elif isinstance(a, Pointer):
            if isinstance(b, NullptrT) or v.null:
                return
            if isinstance(b, (Integer, Enum)):
                self.warn("PC1052", loc, f"{what.format(ty, b)} makes pointer from integer without a cast")
                return
            if isinstance(b, Pointer):
                self.assign_pointer(a, b, loc, ty, what)
                return
        elif isinstance(a, Record):
            if isinstance(b, Record) and compatible(a, b):
                return
            if a.decl.transparent and any(self.fits(m.type, v) for m in a.decl.members or ()):
                return
            if a.decl.size is None and a.decl.members is None:
                return
        elif isinstance(a, Vector):
            if isinstance(b, Vector) and compatible(a, b) or not _known(b):
                return
        elif isinstance(a, NullptrT):
            if isinstance(b, NullptrT) or v.null:
                return
        elif isinstance(a, (Array, Function)):
            return
        if to:
            self.error("PC1007", loc, f"{to}; have '{b}', expected '{ty}'")
        elif doing == "initializing" and not isinstance(b, (Record, Vector)) and isinstance(a, Record):
            self.error("PC1013", loc, "invalid initializer")
        else:
            self.error("PC1007", loc, f"incompatible types when {doing} type '{ty}' {'using' if doing == 'initializing' else 'from'} type '{b}'")

    def fits(self, ty: Type, v: _V) -> bool:
        """Whether a value goes to a member of a transparent union."""
        a, b = unqualified(ty), v.ty
        if isinstance(a, Pointer):
            return v.null or isinstance(b, Pointer) and (_void_ptr(a) or _void_ptr(b) or compatible(unqualified(a.to), unqualified(b.to)))
        return compatible(a, b)

    def assign_pointer(self, a: Pointer, b: Pointer, loc: c.Loc, ty: Type, what: str) -> None:
        x, y = a.to, b.to
        if isinstance(x, Unknown) or isinstance(y, Unknown):
            return
        if not isinstance(x, Void) and not isinstance(y, Void):
            p, q = unqualified(x), unqualified(y)
            if not compatible(p, q) and not self.similar(p, q):
                self.warn("PC1053", loc, f"{what.format(ty, b)} from incompatible pointer type")
                return
        if isinstance(y, Function):
            return
        missing = _quals_of(y) & ~_quals_of(x) & (CONST | VOLATILE)
        if missing and not isinstance(x, Function) and not (isinstance(y, Array) and not self.c23 and not isinstance(x, Void)):
            names = " and ".join(n for q, n in _QUAL_NAMES if missing & q)
            self.warn("PC1054", loc, f"{what.format(ty, b)} discards '{names}' qualifier from pointer target type")

    def similar(self, a: Type, b: Type) -> bool:
        """Whether two types that pointers point to differ only in their sign, which GCC warns of only when asked (-Wpointer-sign)."""
        x, y = _int_of(a), _int_of(b)
        if isinstance(x, Integer) and isinstance(y, Integer):
            return x.bits == y.bits and x.rank == y.rank and x.name != "_Bool" and y.name != "_Bool"
        if isinstance(x, Vector) and isinstance(y, Vector):
            return x.length == y.length and self.similar(x.of, y.of)
        return False

    # ------------------------------------------------ Expressions

    def expr(self, e: c.Expr) -> _V:
        reads = self.reads
        v = self.exprs[type(e)](e)
        k = id(e)
        self.types[k] = v.ty
        if v.val is not None:
            self.values[k] = v.val
            self.reads = reads
        if self.noting and v is not _BAD:  # (which there is only one of)
            v.expr, v.at = e, 0
        return v

    def convert(self, v: _V, ty: Type, kind: str = "arithmetic") -> None:
        """Note an implicit conversion of a value, if it is one."""
        e = v.expr
        if e is None or v.ty is ty or v.ty == ty or isinstance(ty, Unknown) or isinstance(v.ty, Unknown):
            return
        self.note(e, v.at, (kind, ty))

    def note(self, e: c.Expr, at: int, new: tuple[str, Type]) -> None:
        old = self.conversions.get(id(e))
        if old is None:
            self.conversions[id(e)] = [new]
        # (A value can be looked at again, or be an operand more than once)
        elif len(old) <= at or old[at] != new:
            old[at:] = [new]

    def e_Missing(self, e: c.Missing) -> _V:
        return _BAD

    def e_Ident(self, e: c.Ident) -> _V:
        name = e.name
        s = self.lookup(name)
        if s is None:
            if name.startswith(("__builtin_", "__sync_", "__atomic_")) or name in ("__FUNCTION__", "__PRETTY_FUNCTION__"):
                return self.builtin(name, e)
            if name == "__noop" and self.target.microsoft:
                return _V(INT, val=0)
            if name in self.undeclared:
                pass  # (GCC says it only once)
            elif self.fn is None:
                if len(self.names) == 1:
                    self.undeclared.add(name)
                self.error("PC1001", e.loc, f"'{name}' undeclared here (not in a function)")
            elif name not in self.fn.undeclared:
                self.fn.undeclared.add(name)
                self.error("PC1001", e.loc, f"'{name}' undeclared (first use in this function)")
            return _BAD
        self.symbols[id(e)] = s
        if s.kind == "enumerator":
            return _V(s.ty, val=s.val)
        if s.kind == "typedef":
            return _BAD
        if isinstance(s.ty, Function):
            v = _V(s.ty)
            return v
        v = _V(s.ty, lv=True, val=s.val)
        v.folded = s.val is not None and self.target.microsoft
        v.reg = s.reg
        # (GCC knows the value of a const variable by its initializer)
        known = _quals_of(s.ty) & (CONST | VOLATILE) == CONST and isinstance(s.node, c.InitDeclarator) and s.node.init is not None
        v.var = s.val is None and not isinstance(s.ty, Unknown) and not known
        self.unsure += s.unsure
        # (The address of an automatic variable is no constant either)
        v.nc = (s.auto or s.thread) and isinstance(s.ty, Array)
        return v

    def builtin(self, name: str, e: c.Ident) -> _V:
        f = self.t.builtin(name[10:]) if name.startswith("__builtin_") else None
        if name in ("__FUNCTION__", "__PRETTY_FUNCTION__"):
            return _V(Array(qualified(self.t.char, CONST), None, True), lv=True)
        if name[2:] in _CALLED and self.called is not e:
            self.error("PC1021", e.loc, f"built-in function '{name}' must be directly called")
        return _V(f if f is not None else Function(UNKNOWN, None))

    def e_IntConst(self, e: c.IntConst) -> _V:
        text = e.text.replace("'", "")
        m = _INT.match(text.lower())
        if m is None:
            return _BAD
        digits, suffix = m[1], m[2]
        if suffix and suffix not in _COMMON_SUFFIXES and _INT_SUFFIX.fullmatch(re.sub("[iIjJ]", "", text[len(digits):], count=1)) is None:
            self.error("PC1024", e.loc, f"invalid suffix '{text[len(digits):]}' on integer constant")
            return _BAD
        imaginary = "i" in suffix or "j" in suffix
        octal = digits[0] == "0" and digits[1:].isdigit()
        try:
            n = int(digits, 8 if octal else 0)
        except ValueError:
            if octal:
                self.error("PC1024", e.loc, f"invalid digit '{next(x for x in digits if x in '89')}' in octal constant")
            return _BAD
        unsigned = "u" in suffix
        if "wb" in suffix:
            bits = max(n.bit_length() + (not unsigned), 1 if unsigned else 2)
            size = 1 if bits <= 8 else 2 if bits <= 16 else 4 if bits <= 32 else self.bit_int_size(bits)
            return _V(Integer(f"{'unsigned ' if unsigned else ''}_BitInt({bits})", bits, size, not unsigned, 3), val=n)
        longs = suffix.count("l")
        types = ((INT, UINT), (self.t.long, self.t.ulong), (LLONG, ULLONG), (INT128, UINT128))[longs:]
        decimal = digits[0] != "0" or len(digits) == 1
        for s, u in types:
            if not unsigned and n < 1 << s.bits - 1:
                ty = s
                break
            if (unsigned or not decimal) and n < 1 << u.bits:
                ty = u
                break
        else:
            ty = UINT128
        if imaginary:
            return _V(Complex(ty))
        return _V(ty, val=n)

    def e_FloatConst(self, e: c.FloatConst) -> _V:
        text = e.text.lower()
        hexa = text.startswith("0x")
        m = re.search(r"(?:p[+-]?[0-9']+|[0-9.'])((?:bf|dd|df|dl|f|l|w|q|i|j)*(?:[fd][0-9]+x?)?[ij]?)$" if not hexa else r"p[+-]?[0-9']+([a-z0-9]*)$", text)
        suffix = m[1] if m else ""
        imaginary = "i" in suffix or "j" in suffix
        suffix = suffix.replace("i", "").replace("j", "")
        if not hexa and (mixed := re.search("dF|Df|dD|Dd|dL|Dl|bF|Bf", e.text)):
            self.error("PC1024", e.loc, f"invalid suffix '{e.text[mixed.start():]}' on floating constant")
            return _BAD
        ty = {"": DOUBLE, "f": FLOAT, "l": self.t.ldouble, "w": self.t.ldouble, "q": self.t.ext_floats["_Float128"], "d": DOUBLE,
              "df": self.t.ext_floats["_Decimal32"], "dd": self.t.ext_floats["_Decimal64"], "dl": self.t.ext_floats["_Decimal128"]}.get(suffix)
        if ty is None and re.fullmatch(r"f[0-9]+x?", suffix):
            ty = self.t.ext_floats.get("_Float" + suffix[1:])
        if m is None and not hexa and re.search("e[+-]?$", text):
            self.error("PC1024", e.loc, "exponent has no digits")
            return _BAD
        if ty is None or m is None:
            number = re.match(r"0x[0-9a-f'.]*p[+-]?[0-9']+|[0-9'.]+(?:e[+-]?[0-9']+)?", text)
            rest = text[number.end():] if number is not None else ""
            if rest and _FLOAT_SUFFIX.fullmatch(re.sub("[ij]", "", rest, count=1)) is None:
                self.error("PC1024", e.loc, f"invalid suffix '{e.text[len(text) - len(rest):]}' on floating constant")
            if ty is None or rest:
                return _BAD
        v = _V(Complex(ty) if imaginary else ty)
        if ty in (DOUBLE, FLOAT) and not imaginary and "p" not in text:
            v.num = _rounded(ty, float(re.match(r"[0-9.e]+(?:(?<=e)[+-][0-9]+)?", text.replace("'", ""))[0]))  # type: ignore[index]
        return v

    def literal(self, text: str) -> tuple[Integer, list[int]]:
        m = _LITERAL.match(text)
        if m is None:
            return self.t.char, []
        ty = {"L": self.t.wchar, "u": USHORT, "U": UINT, "u8": UCHAR if self.c23 else self.t.char}.get(m[1], self.t.char)
        body = m[4]
        if m[2]:
            body = body[body.index("(") + 1:body.rindex(")")] if "(" in body else body
        return ty, _units(body, ty.size, bool(m[2]))

    def text(self, parts: t.Iterable[str]) -> str:
        return "".join(chr(n) for p in parts for n in self.literal(p)[1])

    def check_escapes(self, text: str, loc: c.Loc) -> None:
        """Check the escape sequences with hexadecimal digits in a literal."""
        m = _LITERAL.match(text)
        if m is None or m[2]:
            return
        for x in _ESCAPED.finditer(m[4]):
            if x[1]:
                self.error("PC1024", loc, "'\\x' used with no following hex digits")
            elif (x[2] or x[3]) and not self.c89:
                self.error("PC1024", loc, f"incomplete universal character name {x[0]}")
        for x in () if self.c89 else _SURROGATE.finditer(m[4]):
            if x[1]:
                self.error("PC1024", loc, f"{x[1]} is not a valid universal character")

    def e_CharConst(self, e: c.CharConst) -> _V:
        if "\\" in e.text:
            self.check_escapes(e.text, e.loc)
        ty, units = self.literal(e.text)
        if ty is self.t.char:
            n = 0
            for u in units:
                n = n << 8 | u
            return _V(INT, val=_wrap(INT, n) if len(units) != 1 else _wrap(self.t.char, n))
        return _V(ty, val=_wrap(ty, units[-1]) if units else None)

    def e_StringLit(self, e: c.StringLit) -> _V:
        if any(s.endswith("__") for s in e.parts):  # Microsoft's __FUNCTION__
            return _V(Array(self.t.wchar if any(s[0] == "L" for s in e.parts) else self.t.char, None, True), lv=True)
        ty = self.t.char
        n = 0
        for s in e.parts:
            if "\\" in s:
                self.check_escapes(s, e.loc)
            k = self.literal(s)[0]
            if k is not self.t.char:
                ty = k
        for s in e.parts:
            m = _LITERAL.match(s)
            if m is not None:
                body = m[4]
                if m[2] and "(" in body:
                    body = body[body.index("(") + 1:body.rindex(")")]
                n += len(_units(body, ty.size, bool(m[2])))
        return _V(Array(ty, n + 1), lv=True)

    def e_BoolConst(self, e: c.BoolConst) -> _V:
        return _V(BOOL, val=int(e.value))

    def e_Nullptr(self, e: c.Nullptr) -> _V:
        return _V(NULLPTR_T)

    def e_FuncName(self, e: c.FuncName) -> _V:
        return _V(Array(qualified(self.t.char, CONST), None, True), lv=True)

    def e_Generic(self, e: c.Generic) -> _V:
        control = self.expr(e.control)
        ty = unqualified(self.rvalue(control).ty)
        chosen: _V | None = None
        default: _V | None = None
        selected: c.Expr | None = None
        unsure = isinstance(ty, Unknown)
        seen: list[Type] = []
        for a in e.assocs:
            if isinstance(a, c.AssocDefault):
                default = self.expr(a.value)
                if chosen is None:
                    selected = a.value
                continue
            a = t.cast(c.AssocType, a)
            k = self.type_name(a.ty)
            loc = self.loc_of(a)
            if isinstance(k, Unknown):
                unsure = True
            elif not is_complete(k) and not isinstance(k, Void):
                self.error("PC1016", loc, f"'_Generic' association has {'function' if isinstance(k, Function) else 'incomplete'} type")
            elif any(not isinstance(s, Unknown) and compatible(s, k) for s in seen):
                self.error("PC1016", loc, "'_Generic' specifies two compatible types")
            seen.append(k)
            v = self.expr(a.value)
            if chosen is None and not isinstance(k, Unknown) and compatible(k, ty):
                chosen, selected = v, a.value
        if unsure:
            return _BAD
        if selected is not None:
            self.selected[id(e)] = selected
        if chosen is None and default is None:
            self.error("PC1016", e.control.loc, f"'_Generic' selector of type '{ty}' is not compatible with any association")
        return chosen or default or _BAD

    def e_StmtExpr(self, e: c.StmtExpr) -> _V:
        if self.fn is None:
            self.error("PC1014", e.loc, "braced-group within expression allowed only inside a function")
        self.enter()
        last = self.items(e.body)
        self.leave()
        if last is None:
            return _V(VOID, nc=True)
        v = self.rvalue(last)
        # (GCC knows the value of one with only an expression)
        nc = v.nc or len(e.body) != 1 or isinstance(last.ty, Record)
        self.reads += 1
        return _V(v.ty if not isinstance(last.ty, Record) else unqualified(last.ty), nc=nc)

    def e_LabelAddr(self, e: c.LabelAddr) -> _V:
        return _V(Pointer(VOID))

    def e_VaArg(self, e: c.VaArg) -> _V:
        a = self.expr(e.arg).ty
        ty = self.type_name(e.ty)
        if _known(a) and not self.t.is_va_list(a):
            self.error("PC1021", e.loc, "first argument to 'va_arg' not of type 'va_list'")
            return _BAD
        if not is_complete(ty) and not isinstance(ty, Array):
            self.error("PC1003", e.loc, f"second argument to 'va_arg' is of incomplete type '{ty}'")
            return _BAD
        return _V(ty if isinstance(ty, Array) else unqualified(ty), nc=True)

    def e_Offsetof(self, e: c.Offsetof) -> _V:
        ty = self.type_name(e.ty)
        at: int | None = 0
        for part in e.path:
            if isinstance(ty, Unknown):
                at = None
            if isinstance(part, c.OArrow) and not isinstance(ty, Unknown):
                if isinstance(ty, Array):
                    ty = ty.of
                else:
                    self.error("PC1004", e.loc, f"invalid type argument of '->' (have '{ty}')")
                    ty, at = UNKNOWN, None
            if isinstance(part, (c.OField, c.OArrow)):
                if isinstance(ty, Unknown):
                    continue
                way = ty.decl.find(part.name) if isinstance(ty, Record) else None
                if way is None:
                    if isinstance(ty, Record) and ty.decl.members is None:
                        self.error("PC1003", e.loc, f"invalid use of undefined type '{ty}'")
                    else:
                        self.error("PC1002", e.loc, f"'{ty}' has no member named '{part.name}'" if isinstance(ty, Record) else
                                   f"request for member '{part.name}' in something not a structure or union")
                    ty, at = UNKNOWN, None
                    continue
                if way[-1].bits is not None:
                    self.error("PC1017", e.loc, f"attempt to take address of bit-field '{part.name}'")
                if at is not None:
                    at = at + sum(m.offset for m in way) if t.cast(Record, ty).decl.size is not None else None
                ty = way[-1].type
            else:
                v = self.expr(t.cast(c.OIndex, part).index)
                of = ty.of if isinstance(ty, Array) else ty.to if isinstance(ty, Pointer) else UNKNOWN
                size = self.sizeof(of)
                at = None if at is None or v.val is None or size is None else at + v.val * size
                ty = of
        return _V(self.t.size, val=at)

    def e_TypesCompatible(self, e: c.TypesCompatible) -> _V:
        a, b = self.type_name(e.left), self.type_name(e.right)
        if not _known(a) or not _known(b):
            return _V(INT)
        a, b = unqualified(a), unqualified(b)
        if isinstance(a, Enum) != isinstance(b, Enum) or isinstance(a, Enum) and a != b:
            return _V(INT, val=int(compatible(a, b)))
        return _V(INT, val=int(compatible(a, b)))

    def e_ConvertVector(self, e: c.ConvertVector) -> _V:
        a, ty = self.value(e.arg).ty, unqualified(self.type_name(e.ty))
        if isinstance(a, Unknown) or isinstance(ty, Unknown):
            return _V(ty, nc=True)
        for x, what in ((a, "first argument must be an integer or floating vector"), (ty, "second argument must be an integer or floating vector type")):
            if not isinstance(x, Vector):
                self.error("PC1021", e.loc, f"'__builtin_convertvector' {what}")
                return _BAD
        if t.cast(Vector, a).length != t.cast(Vector, ty).length:
            self.error("PC1021", e.loc, "'__builtin_convertvector' number of elements of the first argument vector and the second argument vector type should be the same")
            return _BAD
        return _V(ty, nc=True)

    def e_Index(self, e: c.Index) -> _V:
        base, index = self.expr(e.base), self.expr(e.index)
        a, b = self.rvalue(base), self.rvalue(index)
        if isinstance(a.ty, Unknown) or isinstance(b.ty, Unknown):
            return _BAD
        if isinstance(a.ty, Vector):
            if not _integral(b.ty):
                self.error("PC1018", e.index.loc, "array subscript is not an integer")
            v = _V(qualified(a.ty.of, base.ty.quals), lv=base.lv)
            v.var = base.var
            return v
        if not isinstance(a.ty, Pointer):
            a, b, base, index = b, a, index, base
        if not isinstance(a.ty, Pointer):
            self.error("PC1004", e.loc, "subscripted value is neither array nor pointer nor vector")
            return _BAD
        if not _integral(b.ty):
            self.error("PC1018", e.index.loc, "array subscript is not an integer")
        to = a.ty.to
        if isinstance(to, Function):
            self.error("PC1004", e.loc, "subscripted value is pointer to function")
            return _BAD
        if not isinstance(to, Void) and not is_complete(to):
            self.error("PC1003", e.loc, f"invalid use of undefined type '{to}'" if isinstance(to, Record) else "invalid use of array with unspecified bounds")
            return _BAD
        v = _V(to, lv=True)
        v.nc = a.nc or b.nc
        v.var = base.var or not isinstance(base.ty, Array)
        v.reg = base.reg and isinstance(base.ty, Array)
        return v

    def deref(self, e: c.Unary, v: _V) -> _V:
        a = self.rvalue(v)
        if isinstance(a.ty, Unknown):
            return _BAD
        if not isinstance(a.ty, Pointer):
            self.error("PC1004", e.loc, f"invalid type argument of unary '*' (have '{a.ty}')")
            return _BAD
        r = _V(a.ty.to, lv=not isinstance(a.ty.to, Function))
        r.nc = a.nc
        r.var = v.of_var is not False and (not self.target.microsoft or v.var or not isinstance(v.ty, Array))  # (GCC knows the value of `*&x` if it knows that of x, but not of `*a`)
        return r

    def member(self, record: Type, name: str, loc: c.Loc) -> Member | None:
        way = record.decl.find(name) if isinstance(record, Record) else None
        if way is not None:
            return way[-1]
        if not isinstance(record, Record):
            self.error("PC1002", loc, f"request for member '{name}' in something not a structure or union")
        elif record.decl.members is None:
            self.error("PC1003", loc, f"invalid use of undefined type '{unqualified(record)}'")
        else:
            self.error("PC1002", loc, f"'{unqualified(record)}' has no member named '{name}'")
        return None

    def e_Member(self, e: c.Member) -> _V:
        a = self.expr(e.base)
        if isinstance(a.ty, Unknown):
            return _BAD
        m = self.member(a.ty, e.field, e.loc)
        if m is None:
            return _BAD
        v = _V(qualified(m.type, a.ty.quals & ~RESTRICT), lv=a.lv, nc=a.nc)
        v.var, v.reg, v.bits = a.var, a.reg, m.bits
        return v

    def e_PtrMember(self, e: c.PtrMember) -> _V:
        a = self.value(e.base)
        if isinstance(a.ty, Unknown):
            return _BAD
        if not isinstance(a.ty, Pointer):
            self.error("PC1004", e.loc, f"invalid type argument of '->' (have '{a.ty}')")
            return _BAD
        if isinstance(a.ty.to, Unknown):
            return _BAD
        m = self.member(a.ty.to, e.field, e.loc)
        if m is None:
            return _BAD
        v = _V(qualified(m.type, a.ty.to.quals & ~RESTRICT), lv=True, nc=a.nc)
        v.var, v.bits = True, m.bits
        return v

    def e_Call(self, e: c.Call) -> _V:
        f = e.callee
        name = f.name if isinstance(f, c.Ident) else None
        if name is not None and self.lookup(name) is None:
            reads = self.reads
            special = self.call_builtin(name, e)
            if special is not None:
                self.reads = reads  # (GCC may know its value: __builtin_constant_p)
            if special is not None:
                self.types[id(f)] = Function(special.ty, None)
                return special
            if not name.startswith(("__builtin_", "__sync_", "__atomic_")):
                before = self.externals.get(name)
                if before is None and not self.c89 and name not in ("alloca",):
                    if name.endswith("_chk") and self.t.builtin(name) is not None:
                        pass  # (GCC says nothing)
                    elif self.c23:
                        self.error("PC1001", f.loc, f"implicit declaration of function '{name}'")
                    else:
                        self.warn("PC1051", f.loc, f"implicit declaration of function '{name}'")
                known = self.t.builtin(name, True)
                s = before or Symbol("variable", known if known is not None and not (compatible(known, _IMPLICIT) and self.old_style_fits(known, _IMPLICIT)) else _IMPLICIT, name=name)
                s.implicit, s.linked, s.linkage = before is None or before.implicit, True, s.linkage or "external"
                self.externals[name] = self.names[-1][name] = s
        self.called = f
        callee = self.value(f)
        args = [self.expr(a) for a in e.args]
        if isinstance(callee.ty, Unknown):
            return _BAD
        fn = callee.ty.to if isinstance(callee.ty, Pointer) else None
        if isinstance(fn, Unknown):
            return _BAD
        if not isinstance(fn, Function):
            self.error("PC1009", e.loc, f"called object{f' {chr(39)}{name}{chr(39)}' if name else ''} is not a function or function pointer")
            return _BAD
        shown = f"function '{name}'" if name is not None else "function"
        self.pass_arguments(e, name, fn, args)
        r = unqualified(fn.returns)
        if isinstance(r, Record) and r.decl.members is None:
            self.error("PC1003", e.loc, f"calling {shown} with incomplete return type '{r}'" if name else f"invalid use of undefined type '{r}'")
            return _BAD
        # (GCC folds calls of builtin functions)
        folded = name is not None and (name.startswith("__") or self.t.builtin(name, True) is not None and not any(v.nc for v in args))
        return _V(r, nc=not folded and not isinstance(r, Unknown))

    def arguments(self, e: c.Call, name: str, f: Function) -> list[_V]:
        """The arguments of a call, checked."""
        args = [self.expr(a) for a in e.args]
        self.pass_arguments(e, name, f, args)
        return [self.rvalue(v) for v in args]

    def pass_arguments(self, e: c.Call, name: str | None, fn: Function, args: list[_V]) -> None:
        shown = f"function '{name}'" if name is not None else "function"
        if fn.params is not None:
            if len(args) < len(fn.params):
                self.error("PC1010", e.loc, f"too few arguments to {shown}")
            elif len(args) > len(fn.params) and not fn.variadic:
                self.error("PC1010", e.args[len(fn.params)].loc, f"too many arguments to {shown}")
        for i, (v, a) in enumerate(zip(args, e.args)):
            if fn.params is not None and i < len(fn.params):
                p = fn.params[i]
                if not is_complete(p):
                    self.error("PC1003", a.loc, f"type of formal parameter {i + 1} is incomplete")
                    continue
                of = f"argument {i + 1} of '{name}'" if name is not None else f"argument {i + 1}"
                self.assign(p, v, a.loc, f"passing {of}", "", f"incompatible type for {of}")
            else:
                v = self.rvalue(v)
                if self.not_void(v, a.loc):
                    self.convert(v, DOUBLE if v.ty == FLOAT else promoted(v.ty), "argument")

    def call_builtin(self, name: str, e: c.Call) -> _V | None:
        """The call of a builtin whose type is not that of a function (as in check_builtin_function_arguments of GCC)."""
        if name.startswith(("__sync_", "__atomic_")):
            return self.atomic(name, e)
        if name.startswith("__c11_atomic_"):
            return self.c11_atomic(name, e)
        if not name.startswith("__builtin_"):
            return None
        short = name[10:]
        if short in ("expect", "expect_with_probability") and e.args:
            f = self.t.builtin(short)
            v = self.arguments(e, name, t.cast(Function, f))[0]
            return _V(self.t.long, val=v.val if _integral(v.ty) else None, nc=v.nc)
        if short == "has_attribute" and e.args:
            self.expr(e.args[0])
            return _V(BOOL)
        if short in ("shuffle", "shufflevector"):
            return self.shuffle(short, e)
        if short == "alloca_with_align" and len(e.args) == 2:
            f = self.t.builtin(short)
            v = self.arguments(e, name, t.cast(Function, f))[1]
            if v.val is not None and (v.val & v.val - 1 or not 8 <= v.val <= 1 << 31) or v.val is None and (v.nc or isinstance(v.ty, Floating)):
                self.error("PC1021", e.args[1].loc, f"second argument to function '{name}' must be a constant integer power of 2 between '8' and '2147483648' bits")
            return _V(Pointer(VOID))
        if short == "va_start":
            f = self.t.builtin(short)
            self.arguments(e, name, t.cast(Function, f))
            if self.fn is not None and not self.fn.variadic:
                self.error("PC1021", e.loc, "'va_start' used in function with fixed arguments")
            elif len(e.args) < 2 and not self.c23:
                self.error("PC1010", e.loc, "too few arguments to function 'va_start'")
            return _V(VOID, nc=True)
        generic = _GENERIC.get(short)
        if generic is None:
            return None
        least, most, returns = generic
        xs = [self.expr(x) for x in e.args]
        vs = [self.rvalue(x) for x in xs]
        if short in ("choose_expr", "complex"):
            if len(vs) != least:
                self.error("PC1010", e.loc, f"wrong number of arguments to '{name}'")
                return _BAD
        elif len(vs) < least:
            self.error("PC1010", e.loc, f"too few arguments to function '{name}'")
            return _V(returns)
        elif len(vs) > most:
            self.error("PC1010", e.args[most].loc, f"too many arguments to function '{name}'")
            return _V(returns)
        if short == "choose_expr":
            k = vs[0]
            if k.val is None:
                if k.nc or not isinstance(k.ty, Unknown) and not _integral(k.ty):
                    self.error("PC1021", e.args[0].loc, f"first argument to '{name}' not a constant")
                return _BAD
            self.selected[id(e)] = e.args[1 if k.val else 2]
            return xs[1] if k.val else xs[2]
        if short == "constant_p":
            return _V(INT, val=1 if vs[0].val is not None else None)
        if any(isinstance(v.ty, Unknown) for v in vs):
            return _V(returns)
        if short == "complex":
            a, b = vs[0].ty, vs[1].ty
            if not all(isinstance(x, Floating) and not x.name.startswith("_Decimal") for x in (a, b)):
                self.error("PC1021", e.loc, f"'{name}' operand not of real binary floating-point type")
                return _BAD
            if a != b:
                self.error("PC1021", e.loc, f"'{name}' operands of different types")
                return _BAD
            return _V(Complex(t.cast(Floating, a)))
        self.generic(name, short, vs, e)
        return _V(returns)

    def generic(self, name: str, short: str, vs: list[_V], e: c.Call) -> None:
        """Check the types of the arguments of one of _GENERIC."""
        tys = [v.ty for v in vs]
        to = f"in call to function '{name}'"

        def wrong(i: int, what: str) -> None:
            self.error("PC1021", e.args[i].loc, f"argument {i + 1} {to} {what}")

        if "overflow" in short:
            p = short.endswith("_p")
            for i in range(3 if p else 2):
                if not _integral(tys[i]):
                    return wrong(i, "does not have integral type")
            if p:
                if isinstance(tys[2], Enum):
                    return wrong(2, "has enumerated type")
                if tys[2] == BOOL:
                    return wrong(2, "has boolean type")
                return
            of = tys[2].to if isinstance(tys[2], Pointer) else VOID
            if isinstance(of, Unknown):
                return
            if not _integral(of):
                wrong(2, "does not have pointer to integral type")
            elif isinstance(of, Enum):
                wrong(2, "has pointer to enumerated type")
            elif unqualified(of) == BOOL:
                wrong(2, "has pointer to boolean type")
            elif of.quals & (CONST | ATOMIC):
                wrong(2, f"has pointer to '{'const' if of.quals & CONST else '_Atomic'}' type ('{tys[2]}')")
        elif short == "clear_padding":
            of = tys[0].to if isinstance(tys[0], Pointer) else UNKNOWN
            if not isinstance(tys[0], Pointer):
                wrong(0, "does not have pointer type")
            elif not is_complete(of):
                wrong(0, "points to incomplete type")
            elif of.quals & (CONST | ATOMIC):
                wrong(0, f"has pointer to '{'const' if of.quals & CONST else '_Atomic'}' type ('{tys[0]}')")
        elif short == "assume_aligned":
            if len(tys) == 3 and not _integral(tys[2]):
                self.error("PC1021", e.args[2].loc, f"non-integer argument 3 {to}")
            f = self.t.builtin(short)
            for i, param in enumerate(t.cast("tuple[Type, ...]", t.cast(Function, f).params)):
                self.assign(param, vs[i], e.args[i].loc, f"passing argument {i + 1} of '{name}'", "", f"incompatible type for argument {i + 1} of '{name}'")
        elif len(tys) == 6:
            for i in range(5):
                if vs[i].val is None and (vs[i].nc or not _integral(tys[i])):
                    self.error("PC1021", e.args[i].loc, f"non-const integer argument {i + 1} {to}")
                    return
            if not isinstance(tys[5], Floating):
                self.error("PC1021", e.args[5].loc, f"non-floating-point argument {to}")
        elif short.endswith("g") and short not in ("iseqsig", "issignaling"):
            if len(tys) == 2:
                if not _integral(tys[1]):
                    return wrong(1, "does not have integral type")
                k = _int_of(tys[1])
                if isinstance(k, Integer) and (k.bits > 32 or k.bits == 32 and not k.signed):
                    return wrong(1, "does not have 'int' type")
            if not _integral(tys[0]):
                wrong(0, "does not have integral type")
            elif isinstance(tys[0], Enum):
                wrong(0, "has enumerated type")
            elif tys[0] == BOOL:
                wrong(0, "has boolean type")
            elif t.cast(Integer, tys[0]).signed != (short in ("ffsg", "clrsbg")):
                wrong(0, f"has {'signed' if t.cast(Integer, tys[0]).signed else 'unsigned'} type")
        elif len(tys) == 2:
            if not any(isinstance(x, Floating) for x in tys) or not all(isinstance(x, Floating) or _integral(x) for x in tys):
                self.error("PC1021", e.loc, f"non-floating-point arguments {to}")
        elif not isinstance(tys[0], Floating):
            self.error("PC1021", e.args[0].loc, f"non-floating-point argument {to}")

    def shuffle(self, short: str, e: c.Call) -> _V:
        name = f"__builtin_{short}"
        vs = [self.value(x) for x in e.args]
        tys = [v.ty for v in vs]
        if short == "shuffle" and len(vs) not in (2, 3) or len(vs) < 2:
            self.error("PC1010", e.loc, f"wrong number of arguments to '{name}'")
            return _BAD
        if any(isinstance(x, Unknown) for x in tys):
            return _BAD

        def wrong(what: str) -> _V:
            self.error("PC1021", e.loc, what)
            return _BAD

        a, b = tys[0], tys[1]
        if short == "shuffle":
            mask = tys[-1]
            if not isinstance(mask, Vector) or not _integral(mask.of):
                return wrong(f"'{name}' last argument must be an integer vector")
            if len(tys) == 2:
                b = a
            if not isinstance(a, Vector) or not isinstance(b, Vector):
                return wrong(f"'{name}' arguments must be vectors")
            if not compatible(a, b):
                return wrong(f"'{name}' argument vectors must be of the same type")
            if a.length != mask.length:
                return wrong(f"'{name}' number of elements of the argument vector(s) and the mask vector should be the same")
            if self.sizeof(a.of) != self.sizeof(mask.of):
                return wrong(f"'{name}' argument vector(s) inner type must have the same size as inner type of the mask")
            return _V(a)
        if not isinstance(a, Vector) or not isinstance(b, Vector):
            return wrong(f"'{name}' arguments must be vectors")
        if not compatible(a.of, b.of):
            return wrong(f"'{name}' argument vectors must have the same element type")
        n = len(vs) - 2
        if n & n - 1 or not n:
            return wrong(f"'{name}' must specify a result with a power of two number of elements")
        for v, x in zip(vs[2:], e.args[2:]):
            if v.val is None and v.nc or v.val is not None and not -1 <= v.val < a.length + b.length:
                self.error("PC1021", x.loc, f"invalid element index to '{name}'")
                return _BAD
        return _V(Vector(a.of, n))

    def c11_atomic(self, name: str, e: c.Call) -> _V:
        """A call of one of Clang's and Microsoft's __c11_atomic_*, which their <stdatomic.h> is made of."""
        op = name[len("__c11_atomic_"):]
        fixed = {"thread_fence": "__atomic_thread_fence", "signal_fence": "__atomic_signal_fence"}.get(op)
        if fixed is not None:
            f = t.cast(Function, self.t.builtin(fixed))
            self.arguments(e, name, f)
            return _V(f.returns, nc=True)
        vs = [self.value(x) for x in e.args]
        ok = all([self.not_void(v, x.loc) for v, x in zip(vs, e.args)])
        if op == "is_lock_free":
            return _V(BOOL)
        n = {"init": 2, "load": 2, "store": 3, "exchange": 3, "compare_exchange_strong": 5, "compare_exchange_weak": 5}.get(op, 3)
        if op not in _C11_ATOMICS:
            self.error("PC1001", e.callee.loc, f"implicit declaration of function '{name}'")
            return _BAD
        if len(vs) != n:
            self.error("PC1010", e.loc, f"too {'few' if len(vs) < n else 'many'} arguments to function '{name}'")
            return _BAD
        ty = vs[0].ty
        if not ok or isinstance(ty, Pointer) and isinstance(ty.to, Unknown):
            return _BAD
        if not isinstance(ty, Pointer) or not is_complete(ty.to) or op.startswith("fetch") and not (_scalar(ty.to) and unqualified(ty.to) != BOOL):
            self.error("PC1021", e.args[0].loc, f"operand type '{ty}' is incompatible with argument 1 of '{name}'")
            return _BAD
        of = unqualified(ty.to)
        exchange = op.startswith("compare")
        if op != "load":
            k = 2 if exchange else 1
            to = self.t.ptrdiff if op.startswith("fetch") and isinstance(of, Pointer) else of
            self.assign(to, vs[k], e.args[k].loc, f"passing argument {k + 1} of '{name}'", "", f"incompatible type for argument {k + 1} of '{name}'")
        return _V(BOOL if exchange else VOID if op in ("init", "store") else of, nc=True)

    def atomic(self, name: str, e: c.Call) -> _V:
        """A call of one of the generic __sync_* and __atomic_* (sync_resolve_size, get_atomic_generic_size of GCC)."""
        f = self.t.builtin(name)
        if f is not None:
            self.arguments(e, name, f)
            return _V(f.returns, nc=isinstance(f.returns, Void))
        vs = [self.value(x) for x in e.args]
        for v, x in zip(vs, e.args):
            self.not_void(v, x.loc)
        n = _ATOMICS.get(name)
        if n is None:
            return _BAD
        whole = name in ("__atomic_load", "__atomic_store", "__atomic_exchange", "__atomic_compare_exchange")
        none = whole or name in ("__atomic_store_n", "__sync_lock_release")
        returns: Type = BOOL if "compare_exchange" in name or "bool_compare" in name else VOID if none else UNKNOWN
        if whole and len(vs) != n:
            self.error("PC1010", e.loc, f"incorrect number of arguments to function '{name}'")
            return _V(returns)
        if not vs:
            self.error("PC1010", e.loc, f"too few arguments to function '{name}'")
            return _V(returns)
        ty = vs[0].ty
        of = ty.to if isinstance(ty, Pointer) else None
        if isinstance(ty, Unknown) or isinstance(of, Unknown):
            return _V(returns)
        if whole:
            self.atomic_objects(name, vs, e)
            return _V(returns)
        fetch = not any(k in name for k in ("exchange", "load", "store", "bool_compare", "lock_"))
        if of is None or not (_integral(of) or isinstance(of, Pointer)) or not is_complete(of) or fetch and unqualified(of) == BOOL or (
                self.sizeof(of) not in (1, 2, 4, 8, 16) and not (isinstance(of, Integer) and "_BitInt" in of.name)):
            self.error("PC1021", e.args[0].loc, f"operand type '{ty}' is incompatible with argument 1 of '{name}'")
            return _V(returns)
        if len(vs) < n:
            self.error("PC1010", e.loc, f"too few arguments to function '{name}'")
        elif len(vs) > n and name.startswith("__atomic_"):
            self.error("PC1010", e.args[n].loc, f"too many arguments to function '{name}'")
        return _V(unqualified(of) if isinstance(returns, Unknown) else returns)

    def atomic_objects(self, name: str, vs: list[_V], e: c.Call) -> None:
        def wrong(i: int, what: str) -> None:
            self.error("PC1021", e.args[i].loc, f"argument {i + 1} of '{name}' must {what}")

        first = vs[0].ty
        if not isinstance(first, Pointer) or isinstance(first.to, Void):
            return wrong(0, "be a non-void pointer type")
        if not is_complete(first.to):
            return wrong(0, "be a pointer to a complete type")
        size = self.sizeof(first.to)
        if size is None:
            return
        if size == 0:
            return wrong(0, "be a pointer to a nonzero size object")
        for i in range(1, {"__atomic_exchange": 3, "__atomic_compare_exchange": 3}.get(name, 2)):
            ty = vs[i].ty
            if isinstance(ty, Unknown) or isinstance(ty, Pointer) and not _known(ty.to):
                return
            if not isinstance(ty, Pointer):
                return wrong(i, "be a pointer type")
            if isinstance(ty.to, Function):
                return wrong(i, "not be a pointer to a function")
            other = self.sizeof(ty.to) if is_complete(ty.to) and not isinstance(ty.to, Void) else 0
            if other is not None and other != size:
                self.error("PC1021", e.args[i].loc, f"size mismatch in argument {i + 1} of '{name}'")
                return

    def modifiable(self, v: _V, e: c.Expr, doing: str, wanted: str) -> bool:
        """Whether an lvalue can be changed; wanted: the operand, for the error if it is no lvalue."""
        if isinstance(v.ty, Unknown):
            return False
        if not v.lv:
            self.error("PC1005", e.loc, f"lvalue required as {wanted}")
            return False
        if isinstance(v.ty, Array):
            self.error("PC1007", e.loc, "assignment to expression with array type")
            return False
        if not is_complete(v.ty):
            if isinstance(v.ty, Record):
                self.error("PC1003", e.loc, f"invalid use of undefined type '{unqualified(v.ty)}'")
            else:
                self.error("PC1008", e.loc, "invalid use of void expression")
            return False
        if v.ty.quals & CONST or self.has_const(v.ty):
            what = f"variable '{e.name}'" if isinstance(e, c.Ident) else f"member '{e.field}'" if isinstance(e, (c.Member, c.PtrMember)) else "location"
            self.error("PC1006", e.loc, f"{doing} of read-only {what}")
            return False
        return True

    def has_const(self, ty: Type) -> bool:
        while isinstance(ty, Array):
            ty = ty.of
        return isinstance(ty, Record) and any(_quals_of(m.type) & CONST or self.has_const(m.type) for m in ty.decl.members or ())

    def step(self, e: c.Expr, doing: str) -> _V:
        v = self.expr(t.cast(c.PreInc, e).arg)
        if not self.modifiable(v, t.cast(c.PreInc, e).arg, doing, f"{doing} operand"):
            return _BAD
        ty = unqualified(v.ty)
        if isinstance(ty, Pointer):
            if not isinstance(ty.to, (Void, Function)) and not is_complete(ty.to):
                self.error("PC1003", e.loc, f"{doing} of pointer to an incomplete type '{ty.to}'")
        elif not isinstance(ty, (Integer, Floating, Enum, Complex, Vector)):
            self.error("PC1004", e.loc, f"wrong type argument to {doing}")
            return _BAD
        return _V(ty, nc=True)

    def e_PostInc(self, e: c.PostInc) -> _V:
        return self.step(e, "increment")

    def e_PreInc(self, e: c.PreInc) -> _V:
        return self.step(e, "increment")

    def e_PostDec(self, e: c.PostDec) -> _V:
        return self.step(e, "decrement")

    def e_PreDec(self, e: c.PreDec) -> _V:
        return self.step(e, "decrement")

    def e_CompoundLit(self, e: c.CompoundLit) -> _V:
        ty = self.type_name(e.ty)
        if isinstance(ty, Function) or not is_complete(ty) and not (isinstance(ty, Array) and is_complete(ty.of)):
            self.error("PC1003", e.loc, f"invalid use of incomplete type '{ty}'")
            self.visit_init(c.IList(e.inits, loc=e.loc))
            return _BAD
        if any(x is c.Storage.Constexpr for x in e.storage):
            ty = qualified(ty, CONST)
        static = self.fn is None and not self.prototypes
        if _is_vla(ty):
            if e.inits:
                self.error("PC1013", e.loc, "compound literal has variable size")
            self.visit_init(c.IList(e.inits, loc=e.loc))
        else:
            listed, self.listed = self.listed, 0
            n = self.initialize(ty, c.IList(e.inits, loc=e.loc), static)
            self.listed = listed
            if isinstance(ty, Array) and ty.length is None:
                ty = Array(ty.of, n) if n is not None else UNKNOWN
        v = _V(ty, lv=True)
        return v

    def e_Unary(self, e: c.Unary) -> _V:
        op = _name(e.op)
        x = self.expr(e.arg)
        if op == "Deref":
            return self.deref(e, x)
        if op == "Addr":
            return self.address(e, x)
        if op in ("Real", "Imag"):
            if isinstance(x.ty, Unknown):
                return _BAD
            ty = unqualified(x.ty)
            if not _arith(ty):
                self.error("PC1004", e.loc, f"wrong type argument to __{op.lower()}__")
                return _BAD
            if not isinstance(ty, Complex) and op == "Imag":
                return _V(promoted(_bit_field(ty, x.bits, self.target.wide_bit_fields)) if x.bits is not None else ty, nc=x.nc)
            v = _V(qualified(ty.of if isinstance(ty, Complex) else ty, x.ty.quals), lv=x.lv, nc=x.nc)
            v.var, v.bits = x.var, x.bits
            return v
        a = self.rvalue(x)
        if not self.not_void(a, e.arg.loc):
            return _BAD
        if op == "LogNot":
            if not _scalar(a.ty) and not isinstance(a.ty, Vector):
                self.error("PC1004", e.loc, "wrong type argument to unary exclamation mark")
                return _BAD
            if isinstance(a.ty, Vector):
                return _BAD
            v = _V(INT, val=int(not a.num) if a.num is not None else None if a.val is None else int(not a.val), nc=a.nc)
            v.folded = a.folded or a.num is not None
            return v
        if isinstance(a.ty, Vector):
            return _V(a.ty, nc=a.nc)
        if op == "BitNot":
            if not _integral(a.ty) and not isinstance(a.ty, Complex):
                self.error("PC1004", e.loc, "wrong type argument to bit-complement")
                return _BAD
        elif not _arith(a.ty):
            self.error("PC1004", e.loc, f"wrong type argument to unary {'minus' if op == 'Neg' else 'plus'}")
            return _BAD
        ty = promoted(a.ty)
        self.convert(a, ty)
        n = a.val
        if n is not None:
            n = _wrap(ty, -n if op == "Neg" else ~n if op == "BitNot" else n)
        r = _V(ty, val=n, nc=a.nc)
        r.folded = a.folded
        if a.num is not None:
            r.num = -a.num if op == "Neg" else a.num
        return r

    def address(self, e: c.Unary, x: _V) -> _V:
        o = e.arg
        if isinstance(x.ty, Unknown):
            return _BAD
        if not x.lv and not isinstance(x.ty, Function):
            if isinstance(x.ty, Void) and isinstance(o, c.Unary):
                return _V(Pointer(x.ty))
            self.error("PC1005", e.loc, "lvalue required as unary '&' operand")
            return _BAD
        if x.bits is not None:
            self.error("PC1017", e.loc, f"cannot take address of bit-field '{getattr(o, 'field', '')}'")
            return _BAD
        if x.reg:
            self.error("PC1017", e.loc, f"address of register variable '{o.name}' requested" if isinstance(o, c.Ident) else "address of register variable requested")
        size = 0  # (`&*p` has the size of p)
        if isinstance(o, c.Unary) and _name(o.op) == "Deref" and isinstance(p := self.types.get(id(o.arg)), Pointer):
            size = p.size
        s = o
        while isinstance(s, (c.Member, c.Index)) and not isinstance(s, c.PtrMember):
            s = s.base
        sym = self.lookup(s.name) if isinstance(s, c.Ident) else None
        part = isinstance(o, c.Unary) and _name(o.op) in ("Real", "Imag")
        r = _V(Pointer(x.ty, size), nc=x.nc or part or sym is not None and (sym.auto or sym.thread) and sym.kind == "variable" and not isinstance(sym.ty, (Pointer, Function)))
        r.of_var = x.var
        return r

    def measure(self, ty: Type, loc: c.Loc, what: str) -> bool:
        if isinstance(ty, Unknown):
            return False
        if not is_complete(ty) and not isinstance(ty, (Void, Function)):
            self.error("PC1003", loc, f"invalid application of '{what}' to incomplete type '{ty}'")
            return False
        return True

    def e_SizeofExpr(self, e: c.SizeofExpr) -> _V:
        unsure = self.unsure
        v = self.expr(e.arg)
        self.unsure = unsure
        if v.bits is not None:
            self.error("PC1017", e.loc, "'sizeof' applied to a bit-field")
        elif self.measure(v.ty, e.loc, "sizeof"):
            return _V(self.t.size, val=self.sizeof(v.ty), nc=_varies(v.ty))
        return _V(self.t.size)

    def e_SizeofType(self, e: c.SizeofType) -> _V:
        ty = self.type_name(e.ty)
        if self.measure(ty, e.loc, "sizeof"):
            return _V(self.t.size, val=self.sizeof(ty), nc=_varies(ty))
        return _V(self.t.size)

    def e_AlignofType(self, e: c.AlignofType) -> _V:
        ty = self.type_name(e.ty)
        if self.type_align and e.ty.decl is None:
            return _V(self.t.size, val=self.type_align)
        of = ty
        while isinstance(of, Array):
            of = of.of
        return _V(self.t.size, val=self.alignof(ty) if self.measure(of, e.loc, "__alignof__") else None)

    def e_AlignofExpr(self, e: c.AlignofExpr) -> _V:
        v = self.expr(e.arg)
        if v.bits is not None:
            self.error("PC1017", e.loc, "'__alignof__' applied to a bit-field")
        # (A variable or member can be aligned more than its type)
        return _V(self.t.size)

    def is_address(self, e: c.Expr) -> bool:
        """Whether a constant expression, casts apart, is the address of an object or function (and no number made a pointer)."""
        while isinstance(e, c.Cast):
            e = e.arg
        if isinstance(e, c.Unary) and _name(e.op) == "Addr":
            e = e.arg
            while isinstance(e, (c.Member, c.PtrMember, c.Index)):
                e = e.base
            if isinstance(e, c.Unary) and _name(e.op) == "Deref":
                return self.is_address(e.arg)
            return isinstance(e, (c.Ident, c.StringLit, c.CompoundLit)) or self.is_address(e)
        return isinstance(e, (c.Ident, c.StringLit)) and isinstance(self.types.get(id(e)), (Pointer, Array, Function)) or isinstance(e, c.LabelAddr)

    def e_Cast(self, e: c.Cast) -> _V:
        ty = self.type_name(e.ty)
        x = self.expr(e.arg)
        v = self.rvalue(x)
        to, a = unqualified(ty), v.ty
        loc = e.loc
        if isinstance(to, Void):
            return _V(VOID, nc=v.nc)
        if isinstance(to, Unknown) or isinstance(a, Unknown):
            return _V(to)
        if isinstance(to, Array):
            self.error("PC1012", loc, "cast specifies array type")
            return _BAD
        if isinstance(to, Function):
            self.error("PC1012", loc, "cast specifies function type")
            return _BAD
        if not self.not_void(v, e.arg.loc):
            return _BAD
        if isinstance(to, Record):
            if isinstance(a, Record) and a.decl is to.decl:
                return _V(to, nc=v.nc)
            if to.decl.members is None:
                self.error("PC1012", loc, "conversion to incomplete type")
            elif to.decl.kind == "union":
                if any(compatible(unqualified(m.type), a) for m in to.decl.members):
                    return _V(to, nc=v.nc)
                self.error("PC1012", loc, "cast to union type from type not present in union")
            else:
                self.error("PC1012", loc, "conversion to non-scalar type requested")
            return _BAD
        if isinstance(to, Vector) or isinstance(a, Vector):
            size = self.sizeof(to)
            if size is not None and size != self.sizeof(a) or isinstance(a, (Record, Floating)) or isinstance(to, Floating):
                self.error("PC1012", loc, f"cannot convert a value of type '{a}' to vector type '{to}'" if isinstance(to, Vector) else
                           f"cannot convert a vector of type '{a}' to type '{to}'")
                return _BAD
            return _V(to, nc=v.nc)
        if isinstance(a, Record):
            what = "a pointer type was expected" if isinstance(to, Pointer) else "an integer was expected" if _integral(to) else "a floating-point was expected"
            self.error("PC1012", loc, "cannot convert to a pointer type" if isinstance(to, Pointer) else f"aggregate value used where {what}")
            return _BAD
        if isinstance(to, Pointer) and isinstance(a, (Floating, Complex)):
            self.error("PC1012", loc, "cannot convert to a pointer type")
            return _BAD
        if isinstance(a, Pointer) and isinstance(to, (Floating, Complex)):
            self.error("PC1012", loc, "pointer value used where a floating-point was expected")
            return _BAD
        if isinstance(a, NullptrT) and not isinstance(to, (Pointer, NullptrT)) and to != BOOL:
            self.error("PC1012", loc, f"conversion from 'nullptr_t' to '{to}'")
            return _BAD
        r = _V(to, nc=v.nc)
        if _integral(to) and v.val is not None and _integral(a):
            r.val = _wrap(to, v.val)
            r.folded = v.folded
        elif _integral(to) and v.num is not None and not isinstance(e.arg, c.FloatConst):
            n = int(v.num)
            if _int_of(to) == BOOL or _wrap(to, n) == n:  # (else it is undefined, and GCC does not know it)
                r.val, r.folded = int(v.num != 0) if _int_of(to) == BOOL else n, True
        elif isinstance(to, Floating):
            r.num = self.number(v, to)
        elif _integral(to) and isinstance(e.arg, c.FloatConst):
            try:
                number = float(e.arg.text.rstrip("fFlLdDqQwW"))
                r.val = int(number != 0) if _int_of(to) is BOOL else _wrap(to, int(number))
            except (ValueError, OverflowError):
                pass
        elif isinstance(to, Pointer) and isinstance(to.to, Void) and not to.to.quals and v.null and not v.null_ptr:
            r.null_ptr = True
        if _integral(to) and to != BOOL and v.val is None and not v.nc and not self.target.microsoft:
            # A part of the address of an object is no constant (but Microsoft's compiler takes it for one)
            size = self.sizeof(to)
            if size is not None and size < self.target.pointer and self.is_address(e.arg):
                r.nc = True
        return r

    def e_Binary(self, e: c.Binary) -> _V:
        a, b = self.value(e.left), self.value(e.right)
        return self.binary(_name(e.op), a, b, e.left, e.right, e.loc)

    def binary(self, op: str, a: _V, b: _V, x: c.Expr, y: c.Expr, loc: c.Loc) -> _V:
        nc = a.nc or b.nc
        if op in ("LogAnd", "LogOr"):
            for v, k in ((a, x), (b, y)):
                if self.not_void(v, k.loc) and not _scalar(v.ty) and not isinstance(v.ty, Vector):
                    self.error("PC1004", k.loc, f"used {self.kind(v.ty)} type value where scalar is required")
            if a.val is not None and bool(a.val) == (op == "LogOr"):
                return _V(INT, val=int(op == "LogOr"))
            return _V(INT, val=None if a.val is None or b.val is None else int(b.val != 0), nc=nc)
        ok = self.not_void(a, x.loc)
        if not self.not_void(b, y.loc) or not ok:
            return _BAD if op not in ("Eq", "Ne", "Lt", "Gt", "Le", "Ge") or isinstance(a.ty, Unknown) or isinstance(b.ty, Unknown) else _V(INT)
        p, q = a.ty, b.ty
        if isinstance(p, Vector) or isinstance(q, Vector):
            return self.vectors(op, a, b, loc)
        if op in ("Eq", "Ne", "Lt", "Gt", "Le", "Ge"):
            return self.compare(op, a, b, loc)
        if _arith(p) and _arith(q):
            if op in ("Mod", "BitAnd", "BitOr", "BitXor", "Shl", "Shr") and not (_integral(p) and _integral(q)):
                return self.invalid(op, p, q, loc)
            if not self.floats_fit(p, q):
                self.error("PC1004", loc, "cannot mix operands of decimal floating and other floating types")
                return _BAD
            ty = promoted(p) if op in ("Shl", "Shr") else _common(p, q)
            self.convert(a, ty)
            self.convert(b, promoted(q) if op in ("Shl", "Shr") else ty)
            r = _V(ty, val=self.fold(op, ty, a.val, b.val), nc=nc or op in ("Div", "Mod") and b.val == 0 and _integral(ty))
            r.folded = r.val is not None and (a.folded or b.folded)
            if isinstance(ty, Floating):
                r.num = self.calculate(op, ty, a, b)
            return r
        if op in ("Add", "Sub") and (isinstance(p, Pointer) and _integral(q) or op == "Add" and isinstance(q, Pointer) and _integral(p)):
            ptr = t.cast(Pointer, p if isinstance(p, Pointer) else q)
            if isinstance(ptr.to, Unknown):
                return _BAD
            if not isinstance(ptr.to, (Void, Function)) and not is_complete(ptr.to):
                self.error("PC1003", loc, f"invalid use of undefined type '{unqualified(ptr.to)}'" if isinstance(ptr.to, Record) else
                           "arithmetic on pointer to an incomplete type")
                return _BAD
            return _V(ptr, nc=nc)
        if op == "Sub" and isinstance(p, Pointer) and isinstance(q, Pointer):
            if isinstance(p.to, Unknown) or isinstance(q.to, Unknown):
                return _V(self.t.ptrdiff)
            if not compatible(unqualified(p.to), unqualified(q.to)):
                return self.invalid(op, p, q, loc)
            if not isinstance(p.to, (Void, Function)) and not is_complete(p.to):
                self.error("PC1003", loc, "arithmetic on pointer to an incomplete type")
            elif self.sizeof(p.to) == 0 and isinstance(p.to, Record):
                self.error("PC1004", loc, "arithmetic on pointer to an empty aggregate")
            return _V(self.t.ptrdiff)  # (GCC folds the difference of two pointers into one variable)
        return self.invalid(op, p, q, loc)

    def number(self, v: _V, ty: Type) -> float | None:
        """The value of a constant as a floating type."""
        if v.num is None and (v.val is None or abs(v.val) > 1 << 53):
            return None
        return _rounded(unqualified(ty), v.num if v.num is not None else float(t.cast(int, v.val)))

    def calculate(self, op: str, ty: Type, a: _V, b: _V) -> float | None:
        x, y = self.number(a, ty), self.number(b, ty)
        if x is None or y is None or op == "Div" and y == 0:
            return None
        try:
            return _rounded(ty, x + y if op == "Add" else x - y if op == "Sub" else x * y if op == "Mul" else x / y)
        except OverflowError:
            return None

    def floats_fit(self, p: Type, q: Type) -> bool:
        def decimal(x: Type) -> bool:
            return isinstance(x, Floating) and x.name.startswith("_Decimal")
        return decimal(p) == decimal(q) or _integral(p) or _integral(q)

    def invalid(self, op: str, p: Type, q: Type, loc: c.Loc) -> _V:
        self.error("PC1004", loc, f"invalid operands to binary {_OP[op]} (have '{p}' and '{q}')")
        return _BAD

    def fold(self, op: str, ty: Type, a: int | None, b: int | None) -> int | None:
        if a is None or b is None or not isinstance(ty, Integer):
            return None
        if op not in ("Shl", "Shr"):
            a, b = _wrap(ty, a), _wrap(ty, b)
        if op in ("Add", "Sub", "Mul"):
            n = a + b if op == "Add" else a - b if op == "Sub" else a * b
            if ty.signed and _wrap(ty, n) != n:
                return None
        elif op in ("Div", "Mod"):
            if b == 0:
                return None
            d = abs(a) // abs(b)
            d = d if (a < 0) == (b < 0) else -d
            n = d if op == "Div" else a - b * d
        elif op in ("Shl", "Shr"):
            if not 0 <= b < ty.bits:
                return None
            a = _wrap(ty, a)
            n = a << b if op == "Shl" else a >> b
        else:
            n = a & b if op == "BitAnd" else a | b if op == "BitOr" else a ^ b
        return _wrap(ty, n)

    def widens(self, v: _V, to: Vector, loc: c.Loc) -> bool:
        """Whether a scalar may become a vector, for its type or its value fits the elements."""
        a, b = _int_of(v.ty), _int_of(to.of)
        fits = True
        if isinstance(b, Integer):
            if isinstance(a, Floating):
                self.error("PC1012", loc, "cannot convert value to a vector")
                return False
            if isinstance(a, Integer):
                fits = a.bits <= b.bits if v.val is None else _wrap(b, v.val) == v.val or a.signed != b.signed and (v.val < 0 or a.signed is False)
        elif isinstance(b, Floating) and b in (FLOAT, DOUBLE):
            digits = 24 if b == FLOAT else 53
            if isinstance(a, Integer):
                fits = a.bits - a.signed <= digits if v.val is None else abs(v.val) <= 1 << digits
            elif isinstance(a, Floating) and a in (FLOAT, DOUBLE, LDOUBLE):
                fits = a.rank <= b.rank or v.num is not None and _rounded(b, v.num) == v.num
        if not fits:
            self.error("PC1012", loc, f"conversion of scalar '{v.ty}' to vector '{to}' involves truncation")
        return fits

    def vectors(self, op: str, a: _V, b: _V, loc: c.Loc) -> _V:
        p, q = a.ty, b.ty
        if isinstance(p, Vector) and isinstance(q, Vector):
            if p.length != q.length or self.sizeof(p) != self.sizeof(q):
                return self.invalid(op, p, q, loc)
        elif not _arith(q if isinstance(p, Vector) else p):
            return self.invalid(op, p, q, loc)
        if not isinstance(q, Vector):
            if op not in ("Shl", "Shr") and not self.widens(b, t.cast(Vector, p), loc):
                return _BAD
            self.convert(b, p)
        elif not isinstance(p, Vector):
            if not self.widens(a, t.cast(Vector, q), loc):
                return _BAD
            self.convert(a, q)
        if op in ("Eq", "Ne", "Lt", "Gt", "Le", "Ge"):
            return _BAD
        floats = [isinstance(v.of if isinstance(v, Vector) else v, Floating) for v in (p, q)]
        if floats[0] != floats[1] and isinstance(p, Vector) and isinstance(q, Vector) or any(floats) and op in (
                "Mod", "BitAnd", "BitOr", "BitXor", "Shl", "Shr"):
            return self.invalid(op, p, q, loc)
        return _V(p if isinstance(p, Vector) else q)

    def compare(self, op: str, a: _V, b: _V, loc: c.Loc) -> _V:
        p, q = a.ty, b.ty
        nc = a.nc or b.nc
        if _arith(p) and _arith(q):
            if op not in ("Eq", "Ne") and (isinstance(p, Complex) or isinstance(q, Complex)):
                return self.invalid(op, p, q, loc)
            val = None
            ty = _common(p, q)
            self.convert(a, ty)
            self.convert(b, ty)
            if a.val is not None and b.val is not None and _integral(p) and _integral(q):
                m, n = _wrap(ty, a.val), _wrap(ty, b.val)
                val = int({"Eq": m == n, "Ne": m != n, "Lt": m < n, "Gt": m > n, "Le": m <= n, "Ge": m >= n}[op])
            r = _V(INT, val=val, nc=nc)
            r.folded = val is not None and (a.folded or b.folded)
            if isinstance(ty, Floating) and (k := self.number(a, ty)) is not None and (z := self.number(b, ty)) is not None:
                r.val = int({"Eq": k == z, "Ne": k != z, "Lt": k < z, "Gt": k > z, "Le": k <= z, "Ge": k >= z}[op])
                r.folded = True
            return r
        if isinstance(p, Pointer) and isinstance(q, Pointer):
            x, y = p.to, q.to
            if not (isinstance(x, (Void, Unknown)) or isinstance(y, (Void, Unknown)) or a.null or b.null):
                if not compatible(unqualified(x), unqualified(y)):
                    self.warn("PC1055", loc, "comparison of distinct pointer types lacks a cast")
            if _void_ptr(p) != _void_ptr(q):
                # (A null pointer constant becomes the other type, and what is compared with another void * becomes that)
                self.convert(*((a, q) if (a.null if a.null or b.null else _void_ptr(q)) else (b, p)))
            return _V(INT, nc=nc)
        if isinstance(p, NullptrT) or isinstance(q, NullptrT):
            other, v = (q, b) if isinstance(p, NullptrT) else (p, a)
            if op in ("Eq", "Ne") and (isinstance(other, (NullptrT, Pointer)) or v.null):
                self.convert(*((a, q) if isinstance(p, NullptrT) else (b, p)))
                return _V(INT, nc=nc)
            return self.invalid(op, p, q, loc)
        if isinstance(p, Pointer) and _integral(q) or isinstance(q, Pointer) and _integral(p):
            if not (a.null or b.null):
                self.warn("PC1055", loc, "comparison between pointer and integer")
            self.convert(*((b, p) if isinstance(p, Pointer) else (a, q)))
            return _V(INT, nc=nc)
        return self.invalid(op, p, q, loc)

    def is_lvalue(self, e: c.Expr) -> bool:
        while isinstance(e, c.Member):
            e = e.base
        return not isinstance(e, (c.Call, c.Cond, c.Comma, c.AssignExpr))

    def e_Cond(self, e: c.Cond) -> _V:
        k = self.condition(e.cond)
        a, b = self.value(e.if_true), self.value(e.if_false)
        r = self.choice(a, b, e.loc)
        if k.val is not None:
            v = a if k.val else b
            r.val = None if v.val is None or not _integral(r.ty) else _wrap(r.ty, v.val)
            r.nc = v.nc
            # (In C90, a comma is not in a constant expression even if it is not evaluated)
            r.folded = v.folded or self.c89 and isinstance(e.if_false if k.val else e.if_true, c.Comma)
        else:
            r.nc = k.nc or a.nc and b.nc
        return r

    def e_Elvis(self, e: c.Elvis) -> _V:
        a, b = self.condition(e.cond), self.value(e.if_false)
        r = self.choice(a, b, e.loc)
        if a.val is not None and _integral(r.ty):
            v = a if a.val else b
            r.val = None if v.val is None else _wrap(r.ty, v.val)
        r.nc = a.nc
        return r

    def choice(self, a: _V, b: _V, loc: c.Loc) -> _V:
        """The type of a conditional expression (6.5.15), to which both values are converted."""
        r = self.choice_type(a, b, loc)
        if not isinstance(r.ty, Void):
            self.convert(a, r.ty)
            self.convert(b, r.ty)
        return r

    def choice_type(self, a: _V, b: _V, loc: c.Loc) -> _V:
        p, q = a.ty, b.ty
        if isinstance(p, Unknown) or isinstance(q, Unknown):
            return _V(UNKNOWN)
        if _arith(p) and _arith(q):
            return _V(p if p == q and isinstance(p, Integer) and p.rank >= 3 else _common(p, q))
        if isinstance(p, Void) or isinstance(q, Void):
            return _V(VOID)
        if isinstance(p, (Record, NullptrT)) and compatible(p, q):
            return _V(p)
        if isinstance(p, Vector) and isinstance(q, Vector) and compatible(p, q):
            return _V(p)
        if isinstance(p, Vector) or isinstance(q, Vector):
            return _V(UNKNOWN)
        if isinstance(p, Pointer) and isinstance(q, Pointer):
            x, y = p.to, q.to
            if isinstance(x, Unknown) or isinstance(y, Unknown):
                return _V(UNKNOWN)
            if a.null and _void_ptr(p):
                return _V(q)
            if b.null and _void_ptr(q):
                return _V(p)
            quals = _quals_of(x) | _quals_of(y)
            u, v = unqualified(x), unqualified(y)
            if compatible(u, v):
                return _V(Pointer(qualified(composite(u, v), quals), p.size if p.size == q.size else 0))
            if isinstance(x, Void) or isinstance(y, Void):
                return _V(Pointer(qualified(VOID, quals), p.size if p.size == q.size else 0))
            self.warn("PC1053", loc, "pointer type mismatch in conditional expression")
            return _V(Pointer(VOID))
        for m, n, other in ((p, q, b), (q, p, a)):
            if isinstance(m, Pointer):
                if other.null or isinstance(n, NullptrT):
                    return _V(m)
                if _integral(n):
                    self.warn("PC1052", loc, "pointer/integer type mismatch in conditional expression")
                    return _V(m)
        self.error("PC1007", loc, "type mismatch in conditional expression")
        return _V(UNKNOWN)

    def e_AssignExpr(self, e: c.AssignExpr) -> _V:
        a, b = self.expr(e.target), self.expr(e.value)
        op = _name(e.op)
        if not self.modifiable(a, e.target, "assignment", "left operand of assignment"):
            self.not_void(self.rvalue(b), e.value.loc)
            return _BAD
        ty = unqualified(a.ty)
        if op != "Assign":
            b = self.binary(op.removesuffix("Assign") if op not in ("AndAssign", "XorAssign", "OrAssign") else "Bit" + op.removesuffix("Assign"),
                            self.rvalue(a), self.rvalue(b), e.target, e.value, e.loc)
            self.computed[id(e)] = b.ty
        self.assign(a.ty, b, e.loc, "assignment to '{0}' from '{1}'", "assigning to")
        return _V(ty, nc=True)

    def e_Comma(self, e: c.Comma) -> _V:
        self.expr(e.left)
        v = self.value(e.right)
        if self.c89 and isinstance((array := self.types.get(id(e.right), UNKNOWN)), Array) and isinstance(e.right, (c.Member, c.Comma)) and not self.is_lvalue(e.right):
            return _V(array, nc=True)  # (In C90, an array that is no lvalue stays one)
        return _V(v.ty, nc=v.nc or not self.target.microsoft)  # (To GCC, not even `(0, 1)` is a constant)

    # ------------------------------------------------ Statements

    def items(self, items: t.Iterable[c.BlockItem]) -> _V | None:
        """The items of a block. Gives the value of the last one if it is an expression, for a statement expression."""
        last: _V | None = None
        for x in items:
            last = None
            match x:
                case c.BStmt(s):
                    while isinstance(s, (c.Labeled, c.Attributed, c.Directed)):
                        if isinstance(s, c.Labeled):
                            self.label(s.label)
                        s = s.body
                    if isinstance(s, c.ExprStmt):
                        last = self.statement(s.expr) if s.expr is not None else None
                    else:
                        self.stmt(s)
                case c.BDecl(d):
                    self.declaration(d)
                case c.BFunc(f):
                    self.function(f)
                case c.BLabel():
                    self.label(x.label)
                case c.BDirective(d):
                    self.directive(d)
                case _:
                    pass
        return last

    def stmt(self, s: c.Stmt) -> None:
        f = self.stmts.get(type(s))
        if f is not None:
            f(s)

    def label(self, x: c.Label) -> None:
        if isinstance(x, c.LName):
            if self.fn is not None:
                self.fn.labels.setdefault(x.name, []).append(self.vms[-1])
            return
        if self.switch is not None and not _within(self.switch.vm, self.vms[-1]):
            self.error("PC1019", x.loc, "switch jumps into scope of identifier with variably modified type")
        values: list[int | None] = []
        for e in ((x.value,) if isinstance(x, c.LCase) else (x.first, x.last) if isinstance(x, c.LCaseRange) else ()):
            reads = self.reads
            v = self.rvalue(self.expr(e))
            if isinstance(v.ty, Unknown):
                continue
            if not _integral(v.ty) or v.nc or self.varies(v, reads):
                self.error("PC1014", e.loc, "case label does not reduce to an integer constant")
            else:
                values.append(v.val)
                if self.switch is not None and _integral(self.switch.ty):
                    self.convert(v, promoted(self.switch.ty))
        if values and self.switch is not None:
            self.case(self.switch, values[0], values[-1], x.loc)

    def case(self, switch: _Switch, first: int | None, last: int | None, loc: c.Loc) -> None:
        """A label for the values from first to last, None if they are not known."""
        ty = _int_of(switch.ty)
        if first is None or last is None or not isinstance(ty, Integer):
            return
        to = promoted(ty)
        first, last = _wrap(to, first), _wrap(to, last)
        if first > last:
            return
        low, high = (-(1 << ty.bits - 1), (1 << ty.bits - 1) - 1) if ty.signed else (0, 1 if ty.name == "_Bool" else (1 << ty.bits) - 1)
        if not switch.bits and (first < low or last > high):
            self.warn("PC1060", loc, "case label value is less than minimum value for type" if first < low else
                      "case label value exceeds maximum value for type")
            first, last = max(first, low), min(last, high)
            if first > last:
                return
        i = bisect.bisect_left(switch.lasts, first)  # the first label that ends at `first` or later
        if i < len(switch.lasts) and switch.firsts[i] <= last:
            self.warn("PC1059", loc, "duplicate case value" if first == last else "duplicate (or overlapping) case value")
            return
        switch.firsts.insert(i, first)
        switch.lasts.insert(i, last)

    def s_Labeled(self, s: c.Labeled) -> None:
        self.label(s.label)
        self.stmt(s.body)

    def s_Attributed(self, s: c.Attributed) -> None:
        self.stmt(s.body)

    def s_Directed(self, s: c.Directed) -> None:
        self.directive(s.directive)
        self.stmt(s.body)

    def s_Compound(self, s: c.Compound) -> None:
        self.block(s.body)

    def block(self, items: t.Iterable[c.BlockItem]) -> None:
        self.enter()
        self.items(items)
        self.leave()

    def s_ExprStmt(self, s: c.ExprStmt) -> None:
        if s.expr is not None:
            self.statement(s.expr)

    def statement(self, e: c.Expr) -> _V:
        v = self.expr(e)
        if v.lv and not isinstance(v.ty, (Array, Void)) and not is_complete(v.ty):
            self.undefined(e, v.ty)
            return _BAD
        return v

    def undefined(self, e: c.Expr, ty: Type) -> None:
        self.error("PC1003", e.loc, f"'{e.name}' has an incomplete type '{ty}'" if isinstance(e, c.Ident) else f"invalid use of undefined type '{ty}'")

    def s_If(self, s: c.If) -> None:
        self.condition(s.cond)
        self.inner(s.if_true)
        if s.if_false is not None:
            self.inner(s.if_false)

    def inner(self, s: c.Stmt) -> None:
        if self.c89:
            self.stmt(s)
            return
        self.enter()
        self.stmt(s)
        self.leave()

    def s_Switch(self, s: c.Switch) -> None:
        v = self.value(s.cond)
        if self.not_void(v, s.cond.loc) and not _integral(v.ty):
            self.error("PC1018", s.cond.loc, "switch quantity not an integer")
        elif not isinstance(v.ty, Unknown):
            self.convert(v, promoted(v.ty))
        outer, self.switch = self.switch, _Switch(v.ty, v.bits is not None, self.vms[-1])
        self.inner(s.body)
        self.switch = outer

    def s_Goto(self, s: c.Goto) -> None:
        if self.fn is not None:
            self.fn.gotos.append((s.loc, s.label, self.vms[-1]))

    def s_While(self, s: c.While) -> None:
        self.condition(s.cond)
        self.inner(s.body)

    def s_DoWhile(self, s: c.DoWhile) -> None:
        self.inner(s.body)
        self.condition(s.cond)

    def s_For(self, s: c.For) -> None:
        self.enter()
        if isinstance(s.init, c.ForDecl):
            self.declaration(s.init.decl)
        elif (e := t.cast(c.ForExpr, s.init).expr) is not None:
            self.expr(e)
        if s.cond is not None:
            self.condition(s.cond)
        if s.step is not None:
            self.expr(s.step)
        self.inner(s.body)
        self.leave()

    def s_TryExcept(self, s: c.TryExcept) -> None:
        self.block(s.body)
        v = self.value(s.filter)
        if self.not_void(v, s.filter.loc):
            if not _integral(v.ty) and not isinstance(v.ty, Unknown):
                self.error("PC1018", s.filter.loc, f"filter expression has non-integral type '{v.ty}'")
            elif not isinstance(v.ty, Unknown):
                self.convert(v, INT)
        self.block(s.handler)

    def s_TryFinally(self, s: c.TryFinally) -> None:
        self.block(s.body)
        self.block(s.finalizer)

    def s_GotoPtr(self, s: c.GotoPtr) -> None:
        self.assign(Pointer(qualified(VOID, CONST)), self.expr(s.target), s.target.loc, "computed goto to '{0}' from '{1}'", "going to")

    def s_Return(self, s: c.Return) -> None:
        returns = self.fn.returns if self.fn is not None else UNKNOWN
        if s.value is None:
            if not isinstance(returns, (Void, Unknown)) and not self.c89:
                self.warn("PC1056", self.loc_of(s), "'return' with no value, in function returning non-void")
            return
        v = self.expr(s.value)
        if isinstance(returns, Void):
            if not isinstance(v.ty, (Void, Unknown)):
                self.warn("PC1056", s.value.loc, "'return' with a value, in function returning void")
            return
        self.assign(returns, v, s.value.loc, "returning '{1}' from a function with return type '{0}'", "returning")

    def s_AsmStmt(self, s: c.AsmStmt) -> None:
        sections = s.code.sections
        outputs, inputs = [[x for x in section if isinstance(x, c.AsmOperand)] for section in (*sections[:2], (), ())[:2]]
        names: list[str] = [x.name for x in (*outputs, *inputs) if x.name is not None]
        names += [x.name for section in sections[3:] for x in section if isinstance(x, c.AsmLabel)]
        for i, name in enumerate(names):
            if name in names[:i]:
                self.error("PC1022", self.loc_of(s), f"duplicate 'asm' operand name '{name}'")
        if sections:
            for name in _ASM_NAME.findall("".join(m[4] for p in s.code.template if (m := _LITERAL.match(p)) is not None).replace("%%", "")):
                if name not in names:
                    self.error("PC1022", self.loc_of(s), f"undefined named operand '{name}'")
        given = [self.constraint(x) for x in outputs]
        last = len(outputs) + len(inputs) - 1
        for i, (x, text) in enumerate(zip(outputs, given)):
            self.output(x, text, i == last)
        for i, x in enumerate(inputs):
            self.input(x, self.constraint(x), names, given, len(outputs) + i == last, i + 1 == len(inputs))

    def constraint(self, x: c.AsmOperand) -> str:
        return self.text(x.constraint)

    def stripped(self, e: c.Expr) -> tuple[c.Expr, _V]:
        """An operand of asm without the casts that change nothing in the machine, which GCC lets pass."""
        v = self.expr(e)
        while not v.lv and isinstance(e, c.Cast):
            inner = e.arg
            ty = self.types.get(id(inner))
            if ty is None or isinstance(ty, Unknown) or self.sizeof(ty) != self.sizeof(v.ty) or isinstance(ty, Floating) != isinstance(v.ty, Floating):
                break
            before = len(self.reports)
            v, e = self.expr(inner), inner
            del self.reports[before:]
        return e, v

    def output(self, x: c.AsmOperand, text: str, last: bool) -> None:
        """Check an output of asm (build_asm_expr, parse_output_constraint of GCC)."""
        e, v = self.stripped(x.value)
        loc = x.value.loc
        if isinstance(v.ty, Unknown):
            pass
        elif not v.lv:
            self.error("PC1005", loc, "lvalue required in 'asm' statement")
        elif v.ty.quals & CONST or self.has_const(v.ty):
            what = f"variable '{e.name}'" if isinstance(e, c.Ident) else f"member '{e.field}'" if isinstance(e, (c.Member, c.PtrMember)) else "location"
            self.error("PC1006", loc, f"read-only {what} used as 'asm' output")
        at = text.find("=")
        if at < 0:
            at = text.find("+")
        if at < 0:
            self.error("PC1022", x.loc, "output operand constraint lacks '='")
            return
        rest = _HARD_REG.sub("r", text[:at] + text[at + 1:])
        for ch in rest:
            if ch in "+=":
                self.error("PC1022", x.loc, "operand constraint contains incorrectly positioned '+' or '='")
            elif ch == "%" and last:
                self.error("PC1022", x.loc, "'%' constraint used with last operand")
            elif ch in "0123456789[" and "@" not in rest:
                self.error("PC1022", x.loc, "matching constraint not valid in output operand")
            else:
                continue
            return
        if v.lv and not _ASM_REGISTER.search(rest):
            self.in_memory(e, v, loc)

    def input(self, x: c.AsmOperand, text: str, names: list[str], outputs: list[str], last: bool, last_input: bool) -> None:
        """Check an input of asm (build_asm_expr, parse_input_constraint of GCC)."""
        e, v = self.stripped(x.value)
        text = _HARD_REG.sub("r", text)
        for name in _ASM_MATCH.findall(text):
            if name not in names:
                self.error("PC1022", x.loc, f"undefined named operand '{name}'")
                return
        text = _ASM_MATCH.sub("0" if outputs else "r", text)
        for ch in text:
            if ch in "+=&":
                self.error("PC1022", x.loc, f"input operand constraint contains '{ch}'")
            elif ch == "%" and last_input:
                self.error("PC1022", x.loc, "'%' constraint used with last operand")
            elif not (ch.isalnum() or ch in "%<>?!*#$^-:,"):
                self.error("PC1022", x.loc, f"invalid punctuation '{ch}' in constraint")
            else:
                continue
            return
        for n in re.findall(r"[0-9]+", text) if not re.search(r"[A-Za-z][0-9]", text) else ():
            if int(n) >= len(outputs):
                self.error("PC1022", x.loc, "matching constraint references invalid operand number")
                return
        if text.isdigit():
            text = outputs[int(text)]
        if not _ASM_REGISTER.search(text) and re.search("[moV]", text):
            if v.lv:
                self.in_memory(e, v, x.value.loc)
        elif isinstance(self.rvalue(v).ty, Void):
            self.error("PC1008", x.value.loc, "invalid use of void expression")

    def in_memory(self, e: c.Expr, v: _V, loc: c.Loc) -> None:
        """An operand of asm that must have an address."""
        if v.bits is not None:
            self.error("PC1017", loc, f"cannot take address of bit-field '{getattr(e, 'field', '')}'")
        elif v.reg:
            self.error("PC1017", loc, f"address of register variable '{e.name}' requested" if isinstance(e, c.Ident) else "address of register variable requested")


#: %[name] in the template of asm, with or without a letter before the bracket
_ASM_NAME = re.compile(r"%[A-Za-z]?\[([^\]]*)\]")
_ASM_MATCH = re.compile(r"\[([^\]]*)\]")
#: "{name}" in a constraint: a register by its name
_HARD_REG = re.compile(r"\{[^}]*\}")
#: What in a constraint can be something else than memory: all letters but those of memory and constants
_ASM_REGISTER = re.compile(r"[^moV<>=+&%?!*#$^,EFGHsinIJKLMNOP\s-]")


def _name(x: object) -> str:
    """The name of a constructor without fields (a member of an enumeration)."""
    return t.cast(str, getattr(x, "name", None)) or type(x).__name__


def _outer(d: c.Declarator | None) -> t.Iterator[c.Attribute]:
    """The attributes of what a declarator declares, which are after it."""
    x = d.direct if d is not None else None
    while isinstance(x, c.DAttrs):
        yield from x.attrs
        x = x.inner


def _own(specs: t.Sequence[c.Spec]) -> t.Iterator[c.Attribute]:
    """The attributes among specifiers but those of _following."""
    defined = False
    for s in specs:
        if isinstance(s, c.SAttr):
            if not defined:
                yield s.attr
        else:
            defined = isinstance(s, c.SType) and (
                isinstance(s.spec, c.StructSpec) and s.spec.fields is not None or isinstance(s.spec, c.EnumSpec) and s.spec.items is not None)


def _convention(attrs: dict[str, list[t.Any]]) -> str:
    """The calling convention among attributes, the last one; "" if there is none."""
    return next((n for n in reversed(attrs) if n in _CONVENTIONS), "")


def _aligning(attrs: t.Iterable[c.Attribute]) -> t.Iterator[c.Attribute]:
    """Those of these attributes that are a __declspec(align(N))."""
    return (a for a in attrs if any(x.name == "align" for x in t.cast("c.GnuAttribute | c.StdAttribute", a).items))


def _following(specs: t.Sequence[c.Spec], i: int) -> t.Iterator[c.Attribute]:
    """The attributes right after a specifier: after `struct s { ... }`, they are of the struct."""
    for s in specs[i + 1:]:
        if not isinstance(s, c.SAttr):
            return
        yield s.attr


def _within(vm: _VM | None, other: _VM | None) -> bool:
    """Whether all that is in scope at `other` is so at `vm`."""
    while vm is not other:
        if vm is None:
            return False
        vm = vm[0]
    return True


def _restless(ty: Type) -> bool:
    """Whether a type or a member is volatile, restrict or _Atomic."""
    of = ty
    while isinstance(of, Array):
        of = of.of
    return bool(of.quals & ~CONST) or isinstance(of, Record) and any(_restless(m.type) for m in of.decl.members or ())


def _varies(ty: Type) -> bool:
    """Whether an array's size is known to be no constant."""
    while isinstance(ty, Array):
        if ty.varies and ty.length is None:
            return True
        ty = ty.of
    return False


def _is_star(bound: c.ArrayBound) -> bool:
    return isinstance(bound.size, c.VarSize) or bound.size is getattr(c.ArraySize, "VarSize", None)


def _is_name(x: c.Direct) -> bool:
    """Whether no type is derived in a declarator."""
    while isinstance(x, (c.DParen, c.DAttrs)):
        if isinstance(x, c.DParen) and x.decl.pointers:
            return False
        x = x.decl.direct if isinstance(x, c.DParen) else x.inner
    return isinstance(x, (c.DName, c.DAbstract))


def _is_vla(ty: Type) -> bool:
    vla = False
    while isinstance(ty, Array):
        vla = vla or ty.vla
        ty = ty.of
    return vla and not isinstance(ty, Unknown)


def _only(ty: Record, m: Member) -> Record:
    """A union that has only the member m, for the initializers after a designator."""
    d = RecordDecl("union", ty.decl.tag, [m], ty.decl.size, ty.decl.align)
    d.names = {m.name: m} if m.name is not None else {}
    return Record(d, quals=ty.quals)
