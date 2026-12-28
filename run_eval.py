"""Kept so that ``python run_eval.py --runs 3`` still works. The code is in src/reposleuth/evals."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent / "src"))

from reposleuth.cli import main

if __name__ == "__main__":
    raise SystemExit(main(["eval", *sys.argv[1:]]))
