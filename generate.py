"""Generate the parsers of polycparser (python/src/polycparser/c.py and c_pp.py) from the grammars in grammar/
with polypact, and the source of their optional extension modules (_polypact_c.pyx and
_polypact_c_pp.pyx, built by python/setup.py with Cython).

    python3 generate.py [OUTPUT_DIR]

polypact is the one in $POLYPACT, else the one in build/polypact, else `polypact` on PATH. The parsers are
made and tested with one revision of it, POLYPACT_REV; to install that in build/polypact, with cargo:

    python3 generate.py --install-polypact
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
POLYPACT_REPO = "https://github.com/aita/polypact"
POLYPACT_REV = "760e110cbbf054fb150f2d2f5c890094f82fdbb8"
POLYPACT_ROOT = os.path.join(HERE, "build", "polypact")
GRAMMARS = ("c.polypact", "c_pp.polypact")


def install_polypact() -> None:
    cmd = ["cargo", "install", "--locked", "--git", POLYPACT_REPO, "--rev", POLYPACT_REV, "--root", POLYPACT_ROOT, "polypact"]
    subprocess.run(cmd, check=True)


def polypact_command() -> str:
    installed = os.path.join(POLYPACT_ROOT, "bin", "polypact.exe" if sys.platform == "win32" else "polypact")
    exe = os.environ.get("POLYPACT") or (installed if os.path.exists(installed) else shutil.which("polypact"))
    if not exe:
        raise SystemExit("polypact not found: run `python3 generate.py --install-polypact` (needs cargo), or set POLYPACT")
    return exe


def generate(out_dir: str) -> None:
    exe = polypact_command()
    for g in GRAMMARS:
        spec = os.path.join("grammar", g)
        # From here, so that the paths in the output do not depend on where this directory is
        subprocess.run([exe, "build", spec, "--target", "python", "--cython", "-o", os.path.abspath(out_dir)], check=True, cwd=HERE)


if __name__ == "__main__":
    if sys.argv[1:] == ["--install-polypact"]:
        install_polypact()
    else:
        generate(sys.argv[1] if len(sys.argv) > 1 else os.path.join(HERE, "python", "src", "polycparser"))
