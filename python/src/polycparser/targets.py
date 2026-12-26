"""What C types and predefined macros are on a machine and its system.

    unit = polycparser.parse(source, target=polycparser.targets.WASM32, types=info)

A Target is a plain value: dataclasses.replace(WASM32, name="mine", ...) makes one for another system. All have 8, 16, 32 and 64
bits for char, short, int and long long, IEEE 754's formats for float and double, and are little-endian.
"""

from __future__ import annotations

import dataclasses
import typing as t

__all__ = ["AARCH64_LINUX", "AARCH64_MACOS", "TARGETS", "Target", "WASM32", "X86_64_LINUX", "X86_64_WINDOWS"]

#: The types that the names of Target stand for, as C writes them, their size (0: that of long) and suffix
_TYPES = {
    "ushort": ("short unsigned int", 2, ""), "int": ("int", 4, ""), "uint": ("unsigned int", 4, "U"), "long": ("long int", 0, "L"),
    "ulong": ("long unsigned int", 0, "UL"), "llong": ("long long int", 8, "LL"), "ullong": ("long long unsigned int", 8, "ULL"),
}
IntName = t.Literal["ushort", "int", "uint", "long", "ulong", "llong", "ullong"]


@dataclasses.dataclass(frozen=True, slots=True)
class Target:
    """The sizes of types (in bytes) and the rules for structs of a system.

    long_double: its format. bit_fields: where they go: as GCC does ("gcc"), so but unnamed ones align the struct
    too ("aapcs"), or as Microsoft's compiler ("ms"). int_enums: every enum without a type of its own is an int.
    va_list: __builtin_va_list, a pointer or the struct of a calling convention. defines: `#define` lines that do
    not follow from the rest; gnu_defines: only in the GNU dialects."""

    name: str
    long: t.Literal[4, 8] = 8
    pointer: t.Literal[4, 8] = 8
    long_double: t.Literal["double", "x87", "ieee128"] = "x87"
    char_signed: bool = True
    size_t: IntName = "ulong"
    ptrdiff_t: IntName = "long"
    wchar_t: IntName = "int"
    wint_t: IntName = "uint"
    int64_t: IntName = "long"
    intmax_t: IntName = "long"
    int_enums: bool = False
    bit_fields: t.Literal["gcc", "aapcs", "ms"] = "gcc"
    #: The value of a bit-field wider than an int has the declared type, as with Clang; with GCC, a type with its width
    wide_bit_fields: bool = False
    #: Microsoft's extensions, which the headers of Windows are written in: macros that turn its keywords into those of GNU C
    #: (__declspec, __int64, __forceinline, __cdecl, __pragma, ...), the suffixes of 1i64 and 1ui64, and struct members that
    #: are a struct with a name
    microsoft: bool = False
    #: The alignment that `__attribute__((aligned))` gives, and __BIGGEST_ALIGNMENT__ (0: the same)
    most_aligned: int = 16
    biggest_alignment: int = 0
    #: The most that a _BitInt is aligned (as the parts of a wide one)
    bit_int_aligned: int = 8
    va_list: t.Literal["void *", "char *", "x86-64", "aapcs64"] = "void *"
    defines: str = ""
    gnu_defines: str = ""

    def size_of(self, name: IntName) -> int:
        """The size of an integer type by its name here ("ulong")."""
        return _TYPES[name][1] or self.long

    def macros(self, gnu: bool = True) -> str:
        """The predefined macros, as `#define` lines: those that tell of the machine, the system and the types. There are none for
        a compiler (__GNUC__, _MSC_VER): give those that the headers should take it for with the option `defines`."""
        d: dict[str, object] = {
            "__CHAR_BIT__": 8, "__ORDER_LITTLE_ENDIAN__": 1234, "__ORDER_BIG_ENDIAN__": 4321, "__ORDER_PDP_ENDIAN__": 3412,
            "__BYTE_ORDER__": "__ORDER_LITTLE_ENDIAN__", "__FLOAT_WORD_ORDER__": "__ORDER_LITTLE_ENDIAN__",
            "__BIGGEST_ALIGNMENT__": self.biggest_alignment or self.most_aligned, "__SIZEOF_SHORT__": 2, "__SIZEOF_INT__": 4, "__SIZEOF_LONG__": self.long,
            "__SIZEOF_LONG_LONG__": 8, "__SIZEOF_INT128__": 16, "__SIZEOF_FLOAT__": 4, "__SIZEOF_DOUBLE__": 8,
            "__SIZEOF_LONG_DOUBLE__": 8 if self.long_double == "double" else 16, "__SIZEOF_POINTER__": self.pointer,
            "__SCHAR_MAX__": 127, "__SHRT_MAX__": 32767, "__INT_MAX__": 2147483647,
            "__LONG_MAX__": f"{(1 << 8 * self.long - 1) - 1}L", "__LONG_LONG_MAX__": f"{(1 << 63) - 1}LL",
            "__SCHAR_WIDTH__": 8, "__SHRT_WIDTH__": 16, "__INT_WIDTH__": 32, "__LONG_WIDTH__": 8 * self.long, "__LONG_LONG_WIDTH__": 64,
            "__CHAR16_TYPE__": "short unsigned int", "__CHAR32_TYPE__": "unsigned int", "__SIG_ATOMIC_TYPE__": "int",
            "__SIG_ATOMIC_MAX__": 2147483647, "__SIG_ATOMIC_MIN__": "(-__SIG_ATOMIC_MAX__ - 1)", "__SIG_ATOMIC_WIDTH__": 32,
        }
        d |= {f"__ATOMIC_{x}": k for k, x in enumerate(("RELAXED", "CONSUME", "ACQUIRE", "RELEASE", "ACQ_REL", "SEQ_CST"))}
        if not self.char_signed:
            d["__CHAR_UNSIGNED__"] = 1
        if self.long == self.pointer == 8:
            d["_LP64"] = d["__LP64__"] = 1
        elif self.long == self.pointer == 4:
            d["_ILP32"] = d["__ILP32__"] = 1
        unsigned: dict[IntName, IntName] = {"int": "uint", "long": "ulong", "llong": "ullong"}
        intptr: IntName = self.ptrdiff_t
        for name, ty in (("SIZE", self.size_t), ("PTRDIFF", self.ptrdiff_t), ("WCHAR", self.wchar_t), ("WINT", self.wint_t),
                         ("INTMAX", self.intmax_t), ("UINTMAX", unsigned[self.intmax_t]), ("INTPTR", intptr), ("UINTPTR", unsigned[intptr])):
            self._integer(d, name, ty)
            if name in ("SIZE", "PTRDIFF", "WCHAR", "WINT"):
                d[f"__SIZEOF_{name}_T__"] = self.size_of(ty)
            if name in ("WCHAR", "WINT"):
                d[f"__{name}_MIN__"] = f"(-__{name}_MAX__ - 1)" if ty in unsigned else f"0{_TYPES[ty][2]}"
        for name, suffix in (("INTMAX", _TYPES[self.intmax_t][2]), ("UINTMAX", _TYPES[unsigned[self.intmax_t]][2])):
            d[f"__{name}_C(c)"] = f"c ## {suffix}"
        for bits, signed, plain in ((8, "signed char", "unsigned char"), (16, "short int", "short unsigned int"), (32, "int", "unsigned int"),
                                    (64, _TYPES[self.int64_t][0], _TYPES[unsigned[self.int64_t]][0])):
            ends = (_TYPES[self.int64_t][2], _TYPES[unsigned[self.int64_t]][2]) if bits == 64 else ("", "U" if bits == 32 else "")
            for prefix, ty_, most, end in (("INT", signed, (1 << bits - 1) - 1, ends[0]), ("UINT", plain, (1 << bits) - 1, ends[1])):
                d[f"__{prefix}{bits}_TYPE__"] = d[f"__{prefix}_LEAST{bits}_TYPE__"] = d[f"__{prefix}_FAST{bits}_TYPE__"] = ty_
                d[f"__{prefix}{bits}_MAX__"] = d[f"__{prefix}_LEAST{bits}_MAX__"] = d[f"__{prefix}_FAST{bits}_MAX__"] = f"{most}{end}"
                d[f"__{prefix}{bits}_C(c)"] = f"c ## {end}" if end else "c"
            d[f"__INT_LEAST{bits}_WIDTH__"] = d[f"__INT_FAST{bits}_WIDTH__"] = bits
        d |= {"__FLT_RADIX__": 2, "__FLT_EVAL_METHOD__": 0, "__DECIMAL_DIG__": "__LDBL_DECIMAL_DIG__", "__FINITE_MATH_ONLY__": 0}
        for prefix, end, values in (("FLT", "F", _FLOATS["float"]), ("DBL", "", _FLOATS["double"]), ("LDBL", "L", _FLOATS[self.long_double])):
            for i, (name, value) in enumerate(zip(_FLOAT_NAMES, values.split())):
                d[f"__{prefix}_{name}__"] = value + end if i < 4 else value
            for name in ("DENORM", "INFINITY", "QUIET_NAN"):
                d[f"__{prefix}_HAS_{name}__"] = 1
        return "".join(f"#define {n} {v}\n" for n, v in d.items()) + (_MICROSOFT if self.microsoft else "") + self.defines + (
            self.gnu_defines if gnu else "")

    def _integer(self, d: dict[str, object], name: str, ty: IntName) -> None:
        text, size, suffix = _TYPES[ty]
        bits = 8 * (size or self.long)
        d[f"__{name}_TYPE__"] = text
        d[f"__{name}_WIDTH__"] = bits
        d[f"__{name}_MAX__"] = f"{(1 << bits - (ty in ('int', 'long', 'llong'))) - 1}{suffix}"


_FLOAT_NAMES = ("MAX", "MIN", "EPSILON", "DENORM_MIN", "MANT_DIG", "DIG", "DECIMAL_DIG", "MIN_EXP", "MIN_10_EXP", "MAX_EXP", "MAX_10_EXP")
_FLOATS = {
    "float": "3.40282347e+38 1.17549435e-38 1.19209290e-7 1.40129846e-45 24 6 9 (-125) (-37) 128 38",
    "double": "1.7976931348623157e+308 2.2250738585072014e-308 2.2204460492503131e-16 4.9406564584124654e-324 53 15 17 (-1021) (-307) 1024 308",
    "x87": ("1.18973149535723176502e+4932 3.36210314311209350626e-4932 1.08420217248550443401e-19 3.64519953188247460253e-4951"
            " 64 18 21 (-16381) (-4931) 16384 4932"),
    "ieee128": ("1.18973149535723176508575932662800702e+4932 3.36210314311209350626267781732175260e-4932"
                " 1.92592994438723585305597794258492732e-34 6.47517511943802511092443895822764655e-4966 113 33 36 (-16381) (-4931) 16384 4932"),
}


def _ones(names: str) -> str:
    return "".join(f"#define {n} 1\n" for n in names.split())


#: Microsoft's keywords in GNU C, much as MinGW's headers have them. Those that may mean nothing, such as the calling
#: conventions on 64-bit machines, are attributes too: what they mean is for the users of the tree to say
_MICROSOFT = """\
#define __declspec(...) __attribute__((__VA_ARGS__))
#define __cdecl __attribute__((__cdecl__))
#define __stdcall __attribute__((__stdcall__))
#define __fastcall __attribute__((__fastcall__))
#define __thiscall __attribute__((__thiscall__))
#define __vectorcall __attribute__((__vectorcall__))
#define __regcall __attribute__((__regcall__))
#define __unaligned __attribute__((__unaligned__))
#define __ptr32 __attribute__((__ptr32__))
#define __ptr64 __attribute__((__ptr64__))
#define __sptr __attribute__((__sptr__))
#define __uptr __attribute__((__uptr__))
#define __w64 __attribute__((__w64__))
#define __int8 char
#define __int16 short
#define __int32 int
#define __int64 long long
#define __wchar_t unsigned short
#define __forceinline inline __attribute__((__always_inline__))
#define static_assert _Static_assert
#define __pragma(...) __polycparser_pragma(__VA_ARGS__)
#define __polycparser_pragma(...) _Pragma(#__VA_ARGS__)
#define __assume(x) ((x) ? (void)0 : __builtin_unreachable())
#define __noop(...) ((void)0)
#define __debugbreak __builtin_trap
#define __try __seh_try
#define __except __seh_except
#define __finally __seh_finally
#define __leave __seh_leave
#define __FUNCTION__ __ms_FUNCTION__
#define __FUNCTIONW__ __ms_FUNCTIONW__
#define __FUNCSIG__ __ms_FUNCSIG__
#define __FUNCDNAME__ __ms_FUNCDNAME__
#define L__FUNCTION__ __ms_FUNCTIONW__
#define L__ms_FUNCTION__ __ms_FUNCTIONW__
#define _declspec __declspec
#define _cdecl __cdecl
#define _stdcall __stdcall
#define _fastcall __fastcall
#define _vectorcall __vectorcall
#define _int8 __int8
#define _int16 __int16
#define _int32 __int32
#define _int64 __int64
#define _forceinline __forceinline
#define _inline __inline
#define _restrict __restrict
#define _alignof __alignof
#define _unaligned __unaligned
#define _ptr32 __ptr32
#define _ptr64 __ptr64
#define _sptr __sptr
#define _uptr __uptr
#define _w64 __w64
#define _try __try
#define _except __except
#define _finally __finally
#define _leave __leave
"""

_LINUX = _ones("__linux__ __linux __gnu_linux__ __unix__ __unix __ELF__") + "#define __USER_LABEL_PREFIX__ \n"
_X86_64 = _ones("__x86_64__ __x86_64 __amd64__ __amd64 __MMX__ __SSE__ __SSE2__ __SSE_MATH__ __SSE2_MATH__ __FXSR__")
_AARCH64 = _ones("__aarch64__ __AARCH64EL__ __ARM_64BIT_STATE __ARM_ARCH_ISA_A64 __ARM_NEON __ARM_PCS_AAPCS64 __ARM_FEATURE_FMA __ARM_FEATURE_CLZ"
                 " __ARM_FEATURE_IDIV __ARM_FEATURE_UNALIGNED __ARM_FEATURE_NUMERIC_MAXMIN") + (
    "#define __ARM_ARCH 8\n#define __ARM_ARCH_PROFILE 'A'\n#define __ARM_ACLE 200\n#define __ARM_FP 0xE\n#define __ARM_NEON_FP 0xE\n"
    "#define __ARM_SIZEOF_WCHAR_T 4\n#define __ARM_SIZEOF_MINIMAL_ENUM 4\n")

#: Linux on x86-64 (the System V ABI), as GCC and Clang have it. The types are those that polycparser has without a target
X86_64_LINUX: t.Final = Target("x86_64-linux", va_list="x86-64", defines=_X86_64 + _LINUX, gnu_defines=_ones("linux unix"))
#: Linux on 64-bit ARM
AARCH64_LINUX: t.Final = Target(
    "aarch64-linux", char_signed=False, long_double="ieee128", wchar_t="uint", bit_fields="aapcs", bit_int_aligned=16, va_list="aapcs64",
    defines=_AARCH64 + _LINUX, gnu_defines=_ones("linux unix"))
#: macOS on 64-bit ARM
AARCH64_MACOS: t.Final = Target(
    "aarch64-macos", long_double="double", wint_t="int", int64_t="llong", wide_bit_fields=True, biggest_alignment=8,
    va_list="char *", defines=_AARCH64 + _ones("__APPLE__ __MACH__ __arm64__ __arm64 __ARM_NEON__ __DYNAMIC__ __STDC_NO_THREADS__")
    + "#define __APPLE_CC__ 6000\n#define __USER_LABEL_PREFIX__ _\n")
#: WebAssembly with 32-bit addresses, without a system (add __wasi__ to the macros for WASI)
WASM32: t.Final = Target(
    "wasm32", long=4, pointer=4, long_double="ieee128", wint_t="int", int64_t="llong", intmax_t="llong", wide_bit_fields=True,
    defines=_ones("__wasm__ __wasm __wasm32__ __wasm32") + "#define __USER_LABEL_PREFIX__ \n")
#: Windows on x86-64, with the ABI of Microsoft's compiler (MinGW's long double is another)
X86_64_WINDOWS: t.Final = Target(
    "x86_64-windows", long=4, long_double="double", size_t="ullong", ptrdiff_t="llong", wchar_t="ushort", wint_t="ushort", int64_t="llong",
    intmax_t="llong", int_enums=True, bit_fields="ms", wide_bit_fields=True, microsoft=True, va_list="char *",
    # (Microsoft's compiler has no __STDC__ unless asked to follow the standard alone)
    defines="#undef __STDC__\n" + _ones("_WIN32 _WIN64 __STDC_NO_THREADS__")
    + "#define _M_X64 100\n#define _M_AMD64 100\n#define _INTEGRAL_MAX_BITS 64\n#define __USER_LABEL_PREFIX__ \n")

#: The targets by name
TARGETS: t.Final = {x.name: x for x in (X86_64_LINUX, AARCH64_LINUX, AARCH64_MACOS, WASM32, X86_64_WINDOWS)}
