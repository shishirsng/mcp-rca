"""Builds the demo repositories, one per bug. ``reposleuth demo`` does this by itself."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent / "src"))

from reposleuth.cli import HOME
from reposleuth.evals.scenarios import SCENARIOS, build

if __name__ == "__main__":
    if "--help" in sys.argv:
        print(__doc__)
        raise SystemExit
    for scenario in SCENARIOS:
        built = build(scenario, HOME / "demo")
        print(f"{scenario.id:18}bug in {built.culprit[:12] or 'nothing':14}{built.repo}")
