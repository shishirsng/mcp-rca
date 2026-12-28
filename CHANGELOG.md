# Changelog

## 0.2.0

RepoSleuth is now an MCP server that works with any Git repository, and a LangGraph agent that proves its answer
with your own test.

### Fixed

- **Security: a search could start any program.** Git read a search pattern such as `--open-files-in-pager=...` as an
  option. Patterns, commit names and paths can no longer be read as options.
- **Security: secrets could be read.** `.env`, key files and everything in `.git` are now off limits, also in old
  commits. Known kinds of access keys are blanked out in every answer.
- **Security: the list of allowed Git commands was never used.** It is now enforced.
- **Search found nothing for patterns like `login|token`.** Agents search like that all the time, so their first step
  usually failed.
- **Files could only be read up to line 200.** Files, diffs and blame can now be read to the end, page by page.
- **Every tool call started a new server process.** One connection now stays open, so a typical call takes about 0.04
  seconds instead of 0.5.
- **The benchmark was unfair.** Three bugs were active at the same time, and one of them could not cause the symptom in
  the question. Each demo repository now has exactly one bug, and the test suite proves it.
- **Wrong answers were counted as right** when they contained enough keywords. Only the exact commit counts now.
- **`pip install .` failed**, and the listed versions did not match the code.
- **The README called `openrouter/auto` free.** It costs what the chosen model costs. `openrouter/free` is free.
- Output from Git is always read as UTF-8. On Windows, characters such as `→` could break a tool call.

### Added

- **Proof.** Your failing test runs just before and right after the suspected commit, in a separate copy. If the model
  is wrong, a search through the history finds the right commit.
- **A mode without AI.** With `--no-ai`, your test alone finds the commit, without a key and at no cost. The same search
  takes over when the model gives out.
- **Tested fixes.** With `--fix` the agent writes a small fix and tries it in the separate copy. With `--apply` it asks
  before it changes your files. It never commits.
- **Checked evidence.** Every quote, file and commit in an answer is looked up in the repository. Made-up evidence is
  sent back.
- **Email.** Send one case, all fixes so far, or this changelog. A preview shows the email without sending it.
- **New tools:** `repo_overview`, `git_blame`, `git_diff`, `search_history`, `prove_commit` and `find_breaking_commit`,
  plus resources and a ready-made prompt.
- **Limits** for cost, time and steps, and a price for each investigation.
- **A benchmark with 25 real bugs from Django**, next to 8 small demos and a baseline without AI. With `--search` it
  measures the search with a failing test, without AI and at no cost.
- `reposleuth demo --offline` shows everything without a key, and `reposleuth doctor` checks the setup.
- Automatic tests on Windows and Linux with GitHub Actions.

### Changed

- The server uses version 2 of the MCP Python SDK and speaks the protocol of July 2026. Older clients still work.
- The agent is a LangGraph graph. `langchain-mcp-adapters` is gone, because it only works with version 1 of the SDK.
- Gemini and Ollama packages are no longer installed.
- The README starts with the problem and shows the LangGraph architecture as a picture. Tests compare both pictures with
  the code.
- The code moved to `src/reposleuth`. `python agent.py`, `run_eval.py`, `server.py` and `make_fixture.py` still work.

## 0.1.0

- First version: five read-only tools, a LangChain agent and five scenarios.
