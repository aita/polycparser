# The types with which Cython compiles preprocessor.py as the extension module _preprocessor_c (see setup.py).
# preprocessor.py runs without this too, as plain Python, with the same results.

cimport cython

ctypedef long long longlong  # presumed lines: up to 2**32

cdef bint _COMPILED
cdef int IDENT, NUMBER, CHAR, STRING, PUNCT, OTHER, EOF, PLACEMARKER, LINE, BYTES


cdef class _File:
    cdef public str path, name, dir, text, guard
    cdef public list tokens, cuts
    cdef public bint system
    cdef public long long line_delta
    cdef public set cxx_comments


@cython.final
@cython.freelist(256)
cdef class Token:
    cdef public int kind
    cdef public bint space, bol, from_macro
    cdef public Py_ssize_t line, col, off
    cdef public str text, spelling
    cdef public _File file
    cdef public object hideset

    cpdef Token copy(self)


cdef Token _token(int kind, str text, _File file, Py_ssize_t line, Py_ssize_t col, Py_ssize_t off, bint space, bint bol, object hideset,
                  bint from_macro)


cdef class Macro:
    cdef public str name, file
    cdef public list params, body
    cdef public bint variadic
    cdef public dict index
    cdef public object builtin
    cdef public list _slots
    cdef public bint _slots_known
    cdef public Py_ssize_t line

    @cython.locals(tk=Token)
    cpdef list slots(self)


@cython.final
cdef class _Reader:
    cdef public list tokens, pushed
    cdef public Py_ssize_t i
    cdef public _File file

    @cython.locals(tok=Token)
    cpdef Token next(self)
    cpdef Token peek(self)
    @cython.locals(i=Py_ssize_t)
    cpdef push(self, list toks)
    @cython.locals(tok=Token)
    cpdef bint at_directive_line_end(self)


cdef class _Assembly:
    cdef public Token start, opened, closed
    cdef public Py_ssize_t depth
    cdef public list lines
    cdef public bint new_line, comment


cdef class _Cond:
    cdef public Token tok
    cdef public bint taken, else_seen


cdef class _Source:
    cdef public _File file
    cdef public _Reader reader
    cdef public list conds
    cdef public Py_ssize_t dir_index


cdef class Preprocessor:
    cdef public object include_roots, limits, defines, date, files, roots, _re, _re_options
    cdef public str std, predefines, base_file, marker_flag, date_str, time_str
    cdef public bint gnu, cache, cook_raw_strings, line_directives, microsoft, trigraphs, line_comments, elifdef, in_if, _named_ucns
    cdef public dict _lexed, hide, located, macros, _cache, marker_names, pushed_macros, assertions
    cdef public list quote_dirs, include_dirs, system_dirs, embed_dirs, undefines, initial_assertions
    cdef public list diags, sources, includes, out, origins
    cdef public set included, once, cxx_reported, entered, poisoned
    cdef public _Assembly asm
    cdef public Py_ssize_t cache_tokens, cached_tokens, max_tokens, max_text, max_files, max_source, max_embed, max_diags, max_line
    cdef public Py_ssize_t n_tokens, n_text, n_files, n_source, n_embed, nesting, counter, out_col
    cdef public long long cur_line
    cdef public _File cur_file
    cdef public Token prev

    cpdef _charge(self, Py_ssize_t n)
    cpdef _charge_text(self, Py_ssize_t n)
    @cython.locals(src=_Source, r=_Reader, tok=Token)
    cpdef _loop(self)
    @cython.locals(f=_File)
    cpdef bint _cxx_comment(self, _Reader r, Token tok) except -1
    @cython.locals(f=_File, prev=Token, line=longlong, start=longlong, k=longlong, nl=Py_ssize_t, text=str)
    cpdef _emit(self, Token tok)
    cpdef _end_line(self, Py_ssize_t more)
    cpdef bint _would_paste(self, Token a, Token b) except -1
    @cython.locals(m=Macro, x=Token, name=str, body=list, rparen=Token, args=list)
    cpdef bint _expand(self, _Reader r, Token tok) except -1
    @cython.locals(tok=Token, nparams=Py_ssize_t, depth=Py_ssize_t, args=list, last=list)
    cpdef _read_args(self, _Reader r, Macro m, Token name_tok)
    @cython.locals(tok=Token, eof=Token, r=_Reader, out=list)
    cpdef list _expand_list(self, list toks)
    cpdef list _subst(self, Macro m, list args, object hs, Token inv, bint absent)
    @cython.locals(tk=Token, x=Token, y=Token, file=_File, line=Py_ssize_t, col=Py_ssize_t, p=Py_ssize_t, i=Py_ssize_t, first=bint, result=list,
                   e=list, src=list, expanded=dict)
    cpdef list _subst_plain(self, Macro m, list slots, list args, object hs, Token inv)
    @cython.locals(pos=Py_ssize_t, end=Py_ssize_t, n=Py_ssize_t, line_start=Py_ssize_t, ci=Py_ssize_t, ncuts=Py_ssize_t,
                   nl=Py_ssize_t, space=bint, bol=bint, strings=bint, chars=bint, exact=bint, named=bint, tok=Token, toks=list, group=str,
                   spelling=str, quick=bint, kind=int, ch=Py_UCS4, after=Py_UCS4)
    cpdef list _lex(self, str text, _File f, object cuts=*, Py_ssize_t start=*, Py_ssize_t line=*, bint system=*)
