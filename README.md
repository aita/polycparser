# polycparser

A C parser: C89 to C23, with the GNU extensions. It is made with [polypact](https://github.com/aita/polypact) from one grammar, so
that it can be had in several languages. The grammar has the scopes of `typedef` names, and most of the errors that GCC reports
beyond the syntax.

| | |
|---|---|
| [`python/`](python) | The Python package, [polycparser on PyPI](https://pypi.org/project/polycparser/): the parser with a C preprocessor and the types of expressions. **[Read its README](python/README.md)** |
| [`grammar/`](grammar) | The grammars, in Pact: C with its semantic checks, and the preprocessing directives |
| [`SEMANTICS.md`](SEMANTICS.md) | What the checks report, with GCC's messages |
| [`generate.py`](generate.py) | Generates the parsers of the packages from the grammars. They are not in the repository |

There is only the Python package so far.

## Development

```
python3 generate.py --install-polypact     # once: the revision of polypact that generate.py names (needs cargo)
python3 generate.py                        # writes the parsers
```

The rest is in the README of each package.

## License

MIT, see [LICENSE](LICENSE).
