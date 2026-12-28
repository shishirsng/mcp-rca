"""Kept so that ``python agent.py "question"`` still works. The code is in src/reposleuth.

Without --repo it asks the question about the demo web shop, as before.
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent / "src"))

from reposleuth.cli import main

if __name__ == "__main__":
    words = sys.argv[1:]
    if "--repo" in words:
        raise SystemExit(main(["investigate", *words]))
    question = next((word for word in words if not word.startswith("-") and " " in word), "")
    others = [word for word in words if word != question]
    raise SystemExit(main(["demo", *(["--question", question] if question else []), *others]))
