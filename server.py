"""Kept so that MCP clients configured with ``python server.py`` still work. The code is in src/reposleuth."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent / "src"))

from reposleuth.server import main

if __name__ == "__main__":
    raise SystemExit(main())
