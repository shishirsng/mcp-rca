# Releasing a version

None of this has been done yet. The name `reposleuth` was free on PyPI in December 2026.

## Before the first release

1. Choose a licence and add it as `LICENSE`. Without one, others may not use the code.
2. Run the benchmark with a fixed model and commit the results:
   `reposleuth eval --runs 3 --model <name>` and `reposleuth eval --suite django --model <name>`.
3. Create an account on [pypi.org](https://pypi.org).
4. PyPI does not show the pictures in the README, because their links only work on GitHub. Give them full addresses, such
   as `https://raw.githubusercontent.com/shishirsng/mcp-rca/main/docs/images/architecture.png`.

## Each release

1. Write the version in `pyproject.toml`, `src/reposleuth/__init__.py` and twice in `server.json`. A test checks that
   they agree.
2. Add a section to `CHANGELOG.md`.
3. Build and upload:

   ```powershell
   pip install build twine
   python -m build
   twine upload dist/*
   ```

4. Publish to the [MCP registry](https://registry.modelcontextprotocol.io) with its `mcp-publisher` tool:

   ```powershell
   mcp-publisher login github
   mcp-publisher publish
   ```

   The registry checks that the README on PyPI contains the line `mcp-name: io.github.shishirsng/reposleuth`. It is
   already there, as a comment.
