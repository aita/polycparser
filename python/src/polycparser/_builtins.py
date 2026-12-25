"""The types of GCC's built-in functions, as GCC has them for x86-64 Linux.

A line has a type and the names of the functions that have it (after ``__builtin_``, but for ``__sync_`` and ``__atomic_``). T is a floating type: `sin` is also
`sinf` and `sinl`, and `sinf64` and so on."""

#: Those of the library, which are known without a declaration
LIBRARY_T = """\
T(T): acos acosh asin asinh atan atanh cbrt ceil cos cosh erf erfc exp exp10 exp2 expm1 fabs floor gamma j0 j1 lgamma log log10
    log1p log2 logb nearbyint pow10 rint round roundeven significand sin sinh sqrt tan tanh tgamma trunc y0 y1
_Complex T(_Complex T): cacos cacosh casin casinh catan catanh ccos ccosh cexp clog clog10 conj cproj csin csinh csqrt ctan ctanh
T(T, T): atan2 copysign drem fdim fmax fmin fmod hypot nextafter pow remainder scalb
int(T): finite ilogb
T(_Complex T): cabs carg cimag creal
llong(T): llrint llround
long(T): lrint lround
T(T, int): ldexp scalbn
T(const char *): nan
T(int, T): jn yn
T(T, T *): modf
T(T, T, T): fma
T(T, T, int *): remquo
T(T, int *): frexp
T(T, ldouble): nexttoward
T(T, long): scalbln
_Complex T(_Complex T, _Complex T): cpow
void(T, T *, T *): sincos
"""
LIBRARY = """\
int(int): abs feclearexcept feraiseexcept fesetround fetestexcept ffs isalnum isalpha isascii isblank iscntrl isdigit isgraph
    islower isprint ispunct isspace isupper isxdigit putchar putchar_unlocked toascii tolower toupper
int(uint): iswalnum iswalpha iswblank iswcntrl iswdigit iswgraph iswlower iswprint iswpunct iswspace iswupper iswxdigit
void(void *): free
char *(char *, const char *, ulong): __stpcpy_chk __strcat_chk __strcpy_chk stpncpy strncat strncpy
void(int): _Exit _exit exit
int(): fegetround fork
int(const void *, const void *, ulong): bcmp memcmp
void(): abort
char *(const char *, int): index rindex strchr strrchr
int(const char *, const char *, ...): execl execle execlp sscanf
int(int, void *): fputc fputc_unlocked putc putc_unlocked
int(long): ffsimax ffsl
char *(char *, const char *): stpcpy strcat strcpy
char *(char *, const char *, ulong, ulong): __stpncpy_chk __strncat_chk __strncpy_chk
char *(const char *, const char *): dgettext strpbrk strstr
int(?): isinf isnan signbit
int(_Decimal128): isinfd128 isnand128
int(_Decimal32): isinfd32 isnand32
int(_Decimal64): isinfd64 isnand64
int(const char *, ...): printf printf_unlocked scanf
int(float): isinff isnanf signbitf
int(ldouble): isinfl isnanl signbitl
int(void *): fegetenv feholdexcept
int(void *, const char *, ...): fprintf fprintf_unlocked fscanf
uint(uint): towlower towupper
void *(ulong, ulong): aligned_alloc calloc
void *(void *, const void *, ulong): memcpy memmove mempcpy
void *(void *, const void *, ulong, ulong): __memcpy_chk __memmove_chk __mempcpy_chk
char *(const char *): gettext strdup
double(double, int *): gamma_r lgamma_r
float(float, int *): gammaf_r lgammaf_r
int(const char *): puts puts_unlocked
int(const char *, char *const *): execv execvp
int(const char *, const char *): strcasecmp strcmp
int(const char *, const char *, ulong): strncasecmp strncmp
int(const char *, va_list): vprintf vscanf
int(const char *, void *): fputs fputs_unlocked
int(const void *): fesetenv feupdateenv
int(llong): ffsll
int(void *, const char *, va_list): vfprintf vfscanf
ldouble(ldouble, int *): gammal_r lgammal_r
long(long): imaxabs labs
ulong(const char *, const char *): strcspn strspn
ulong(const void *, ulong, ulong, void *): fwrite fwrite_unlocked
void *(ulong): alloca malloc
char *(const char *, const char *, int): dcgettext
char *(const char *, ulong): strndup
int(char *, const char *, ...): sprintf
int(char *, const char *, va_list): vsprintf
int(char *, int, ulong, const char *, ...): __sprintf_chk
int(char *, int, ulong, const char *, va_list): __vsprintf_chk
int(char *, ulong, const char *, ...): snprintf
int(char *, ulong, const char *, va_list): vsnprintf
int(char *, ulong, int, ulong, const char *, ...): __snprintf_chk
int(char *, ulong, int, ulong, const char *, va_list): __vsnprintf_chk
int(const char *, char *const *, char *const *): execve
int(const char *, const char *, va_list): vsscanf
int(const void *, int): fesetexceptflag
int(int, const char *, ...): __printf_chk
int(int, const char *, va_list): __vprintf_chk
int(void **, ulong, ulong): posix_memalign
int(void *, int): fegetexceptflag
int(void *, int, const char *, ...): __fprintf_chk
int(void *, int, const char *, va_list): __vfprintf_chk
llong(llong): llabs
long(char *, ulong, const char *, ...): strfmon
ulong(char *, ulong, const char *, const void *): strftime
ulong(const char *): strlen
ulong(const char *, ulong): strnlen
void *(const void *, int, ulong): memchr
void *(void *, int, ulong): memset
void *(void *, int, ulong, ulong): __memset_chk
void *(void *, ulong): realloc
void(const void *, void *, ulong): bcopy
void(void *, ulong): bzero
"""

#: Those that are only in GCC
ONLY_T = """\
int(T): iceil ifloor irint iround
llong(T): llceil llfloor
long(T): lceil lfloor
T(T, int): powi
T(): huge_val inf
T(const char *): nans
_Complex T(T): cexpi
"""
ONLY = """\
int(const char *): cpu_is cpu_supports
int(): cpu_init
void(void *, void *): __clear_cache
_Bool(ulong, const volatile void *): __atomic_always_lock_free __atomic_is_lock_free
_Bool(volatile void *, int): __atomic_test_and_set
void(volatile void *, int): __atomic_clear
void(int): __atomic_signal_fence __atomic_thread_fence
void(): __sync_synchronize
int(int): clrsb eh_return_data_regno
int(uint): clz ctz parity popcount
int(ulong): clzimax clzl ctzimax ctzl parityimax parityl popcountimax popcountl
void(void *): setjmp_receiver stack_restore unwind_resume init_dwarf_reg_size_table return update_setjmp_buf set_thread_pointer
int(): va_arg_pack va_arg_pack_len LINE
int(const void *, const void *, ulong): memcmp_eq strcmp_eq strncmp_eq
void(): trap unreachable unwind_init
int(long): clrsbimax clrsbl
int(ullong): clzll ctzll parityll popcountll
void *(void *): adjust_descriptor adjust_trampoline extract_return_addr frob_return_addr
_Bool(int, int, int *): sadd_overflow ssub_overflow smul_overflow
_Bool(llong, llong, llong *): saddll_overflow ssubll_overflow smulll_overflow
_Bool(long, long, long *): saddl_overflow ssubl_overflow smull_overflow
_Bool(uint, uint, uint *): uadd_overflow usub_overflow umul_overflow
_Bool(ullong, ullong, ullong *): uaddll_overflow usubll_overflow umulll_overflow
_Bool(ulong, ulong, ulong *): uaddl_overflow usubl_overflow umull_overflow
int(_Decimal128): signbitd128
int(_Decimal32): signbitd32
int(_Decimal64): signbitd64
int(void *): setjmp
uint(uint): bswap32
void *(): stack_save dwarf_cfa thread_pointer
void *(ulong, ulong): alloca_with_align
void(void *, void *): nonlocal_goto setjmp_setup
void(void *, void *, void *): init_descriptor init_heap_trampoline init_trampoline
const char *(): FILE FUNCTION
int(llong): clrsbll
ulong(const void *, int): object_size dynamic_object_size
void *(uint): frame_address return_address
int(int, int, int, int, int, ...): fpclassify
long(int): eh_filter
long(long, long): expect
long(long, long, double): expect_with_probability
u128(u128): bswap128
u128(u128, ...): speculation_safe_value_16
uchar(uchar, ...): speculation_safe_value_1
uint(): dwarf_sp_column
uint(uint, ...): speculation_safe_value_4
ulong(ulong): bswap64
ulong(ulong, ...): speculation_safe_value_8
ulong(void *): extend_pointer
ushort(ushort): bswap16
ushort(ushort, ...): speculation_safe_value_2
void *(const void *, ulong, ...): assume_aligned
void *(int): eh_pointer
void *(ulong, ulong, ulong): alloca_with_align_and_max
void *(void (*)(), void *, ulong): apply
void *(void *, ...): speculation_safe_value_ptr
void(const void *, ...): prefetch
void(int, int): eh_copy_values
void(long, void *): eh_return
void(va_list): va_end
void(va_list, ...): va_start
void(va_list, va_list): va_copy
void(void *, int): longjmp
"""
