"""Runs all the tests with the polycparser that Python finds, each with and without the extension modules.

    PYTHONPATH=src python3 tests/run.py [--require-extensions] [--plain]
"""

import concurrent.futures
import glob
import os
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))


def run(test: str, plain: bool) -> tuple[str, bool, str]:
    env = {**os.environ, "PYTHONUTF8": "1"}
    if plain:
        env["POLYPACT_NO_SPEEDUPS"] = "1"
    r = subprocess.run([sys.executable, test], env=env, capture_output=True, encoding="utf-8", errors="replace")
    return f"{os.path.basename(test)} ({'plain' if plain else 'extensions'})", r.returncode == 0, f"{r.stdout}{r.stderr}(exit status {r.returncode})"


def main() -> int:
    from polycparser import c, c_pp, preprocessor

    compiled = c._SPEEDUPS is not None and c_pp._SPEEDUPS is not None and preprocessor.__name__.endswith("_c")
    if not compiled and "--require-extensions" in sys.argv:
        print("the extension modules are missing")
        return 1
    modes = [False, True] if compiled and "--plain" not in sys.argv else [True]
    failed = 0
    with concurrent.futures.ThreadPoolExecutor(os.cpu_count()) as pool:
        jobs = [pool.submit(run, t, plain) for plain in modes for t in sorted(glob.glob(os.path.join(HERE, "test_*.py")))]
        for job in jobs:
            name, ok, output = job.result()
            print(f"{name}: {'ok' if ok else 'FAILED'}")
            if not ok:
                failed += 1
                print(output)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
