"""The types of GCC's built-in functions.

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
char *(char *, const char *, size_t): __stpcpy_chk __strcat_chk __strcpy_chk stpncpy strncat strncpy
void(int): _Exit _exit exit
int(): fegetround fork
int(const void *, const void *, size_t): bcmp memcmp
void(): abort
char *(const char *, int): index rindex strchr strrchr
int(const char *, const char *, ...): execl execle execlp sscanf
int(int, void *): fputc fputc_unlocked putc putc_unlocked
int(long): ffsimax ffsl
char *(char *, const char *): stpcpy strcat strcpy
char *(char *, const char *, size_t, size_t): __stpncpy_chk __strncat_chk __strncpy_chk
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
void *(size_t, size_t): aligned_alloc calloc
void *(void *, const void *, size_t): memcpy memmove mempcpy
void *(void *, const void *, size_t, size_t): __memcpy_chk __memmove_chk __mempcpy_chk
char *(const char *): gettext strdup
double(double, int *): gamma_r lgamma_r
float(float, int *): gammaf_r lgammaf_r
int(const char *): puts puts_unlocked
int(const char *, char *const *): execv execvp
int(const char *, const char *): strcasecmp strcmp
int(const char *, const char *, size_t): strncasecmp strncmp
int(const char *, va_list): vprintf vscanf
int(const char *, void *): fputs fputs_unlocked
int(const void *): fesetenv feupdateenv
int(llong): ffsll
int(void *, const char *, va_list): vfprintf vfscanf
ldouble(ldouble, int *): gammal_r lgammal_r
long(long): imaxabs labs
size_t(const char *, const char *): strcspn strspn
size_t(const void *, size_t, size_t, void *): fwrite fwrite_unlocked
void *(size_t): alloca malloc
char *(const char *, const char *, int): dcgettext
char *(const char *, size_t): strndup
int(char *, const char *, ...): sprintf
int(char *, const char *, va_list): vsprintf
int(char *, int, size_t, const char *, ...): __sprintf_chk
int(char *, int, size_t, const char *, va_list): __vsprintf_chk
int(char *, size_t, const char *, ...): snprintf
int(char *, size_t, const char *, va_list): vsnprintf
int(char *, size_t, int, size_t, const char *, ...): __snprintf_chk
int(char *, size_t, int, size_t, const char *, va_list): __vsnprintf_chk
int(const char *, char *const *, char *const *): execve
int(const char *, const char *, va_list): vsscanf
int(const void *, int): fesetexceptflag
int(int, const char *, ...): __printf_chk
int(int, const char *, va_list): __vprintf_chk
int(void **, size_t, size_t): posix_memalign
int(void *, int): fegetexceptflag
int(void *, int, const char *, ...): __fprintf_chk
int(void *, int, const char *, va_list): __vfprintf_chk
llong(llong): llabs
long(char *, size_t, const char *, ...): strfmon
size_t(char *, size_t, const char *, const void *): strftime
size_t(const char *): strlen
size_t(const char *, size_t): strnlen
void *(const void *, int, size_t): memchr
void *(void *, int, size_t): memset
void *(void *, int, size_t, size_t): __memset_chk
void *(void *, size_t): realloc
void(const void *, void *, size_t): bcopy
void(void *, size_t): bzero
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
_Bool(size_t, const volatile void *): __atomic_always_lock_free __atomic_is_lock_free
_Bool(volatile void *, int): __atomic_test_and_set
void(volatile void *, int): __atomic_clear
void(int): __atomic_signal_fence __atomic_thread_fence
void(): __sync_synchronize
int(int): clrsb eh_return_data_regno
int(uint): clz ctz parity popcount
int(ulong): clzimax clzl ctzimax ctzl parityimax parityl popcountimax popcountl
void(void *): setjmp_receiver stack_restore unwind_resume init_dwarf_reg_size_table return update_setjmp_buf set_thread_pointer
int(): va_arg_pack va_arg_pack_len LINE
int(const void *, const void *, size_t): memcmp_eq strcmp_eq strncmp_eq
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
void *(size_t, size_t): alloca_with_align
void(void *, void *): nonlocal_goto setjmp_setup
void(void *, void *, void *): init_descriptor init_heap_trampoline init_trampoline
const char *(): FILE FUNCTION
int(llong): clrsbll
size_t(const void *, int): object_size dynamic_object_size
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
uint64(uint64): bswap64
ulong(ulong, ...): speculation_safe_value_8
size_t(void *): extend_pointer
ushort(ushort): bswap16
ushort(ushort, ...): speculation_safe_value_2
void *(const void *, size_t, ...): assume_aligned
void *(int): eh_pointer
void *(size_t, size_t, size_t): alloca_with_align_and_max
void *(void (*)(), void *, size_t): apply
void *(void *, ...): speculation_safe_value_ptr
void(const void *, ...): prefetch
void(int, int): eh_copy_values
void(long, void *): eh_return
void(va_list): va_end
void(va_list, ...): va_start
void(va_list, va_list): va_copy
void(void *, int): longjmp
"""
