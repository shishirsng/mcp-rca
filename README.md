# RepoSleuth

<!-- mcp-name: io.github.shishirsng/reposleuth -->

**Finds the commit that broke your code, proves it with your own test, and writes a tested fix.**

It is two things in one package:

- an **MCP server**, so that Claude, Cursor, VS Code or any other MCP client can investigate a Git repository
- a **LangGraph agent** for the command line, which uses that server, checks its own answers, fixes the bug and emails
  you the result

[The problem](#the-problem-it-solves) ·
[The architecture](#how-it-works-the-langgraph-architecture) ·
[Quick start](#quick-start) ·
[Your own project](#use-it-on-your-own-project) ·
[Claude and Cursor](#use-it-from-claude-cursor-or-another-mcp-client) ·
[Results](#results)

## The problem it solves

Something that worked last week is broken today. The error shows you where it hurts, but not which change caused it.
The history does not tell you either:

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/images/problem-dark.png">
  <img src="docs/images/problem.png" width="860" alt="Nine commits of a small web shop, newest first, with the result of the same test at each one. It passes up to 46624ad and fails from 35ff5e9 on, 'Rename settings to match the deployment guide', so that commit broke the login. The later commit 'SECURITY: overhaul token validation' looks guilty, but is not.">
</picture>

This is the demo shop that comes with RepoSleuth. The commit with the alarming name is innocent, and the one that broke
the login looks like harmless tidying up. In a real project the right commit can also be far away: in the 25 Django
bugs that RepoSleuth was tested on, it was 8 to 1,372 commits back.

Each of the usual ways to find it leaves a gap:

| The usual way | What is missing |
| --- | --- |
| Reading the history | Takes long, and the messages mislead. |
| `git blame` | Shows who changed a line last, not what broke it. Deleted lines have no blame. |
| `git bisect` | Finds the commit, not the reason. Old versions with other errors mislead it. |
| Asking an AI | Sounds sure, even when it names the wrong commit or one that does not exist. |

RepoSleuth puts them together: **an AI reads the code and explains it, and your own failing test has the last word.**
You get:

- **the commit**, with quotes from it that were looked up in the repository
- **the proof**: your test passes just before that commit and fails right after it
- **the reason**, in plain words
- **a fix**, if you want one, tested in a separate copy before you see it
- **a report** as a web page, and by email if you like

It also works without a failing test, but then it calls its answer "suspected", not "proven". And with `--no-ai` it finds
the commit with your test alone, without a key and at no cost.

## How it works: the LangGraph architecture

An AI is good at guessing where a bug comes from, and bad at noticing that it guessed wrong. So RepoSleuth is not one
long chat with a model. It is a graph of 11 small steps, built with [LangGraph](https://github.com/langchain-ai/langgraph),
and one rule holds everywhere: **the AI proposes, code checks, you decide.**

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/images/architecture-dark.png">
  <img src="docs/images/architecture.png" width="860" alt="The LangGraph agent. The steps prepare, investigate, check_evidence, prove, write_fix, test_fix, approve, report and notify follow each other. check_evidence and prove can send a finding back to investigate, and test_fix can send a fix back to write_fix. The AI reads the repository through the tools step and the MCP server. Tests run in a separate copy. The step search finds the commit without AI.">
</picture>

Only the two purple steps call a model. What they hand in goes to a green step, which contains no AI at all. That step
either lets the answer through or sends it back with the reason, which is what the red arrows show.

### The 11 steps

| Step | Who | What it does |
| --- | --- | --- |
| `prepare` | code | Runs your test on today's code. If it passes, there is nothing to find, and the run ends before an AI call is paid for. |
| `investigate` | AI | Asks for code and history through the tools. Then it hands in one commit, the reason, and exact quotes as evidence. |
| `tools` | code | Passes these requests to the MCP server, several at the same time. The answers come back marked as data, so that text in a file is not taken for an instruction. |
| `check_evidence` | code | Looks up the commit, the files and every quote. If something is made up, the finding goes back to the AI. |
| `prove` | code | Runs your test just before and right after the commit. If that does not fit, it searches the history with the test, and the AI has to explain the commit that this search found. |
| `search` | code | The same search without any AI, for `--no-ai` and for when the model gives out. |
| `write_fix` | AI | With `--fix`: writes the smallest change that undoes the fault, as "replace this text with that text". |
| `test_fix` | code | Makes the change in a separate copy and runs your test there, and your whole test suite if you named it. A change that fails goes back to the AI. |
| `approve` | you | With `--apply`: shows you the tested change and waits. Only a yes puts it into your files. Nothing is committed. |
| `report` | code | Saves the case as a web page, as Markdown and as a patch. |
| `notify` | code | Sends the email, if you asked for one. The AI has no mail tool and cannot choose who gets it. |

### What LangGraph does here

| Part of LangGraph | How RepoSleuth uses it |
| --- | --- |
| **State** | One record goes from step to step: the conversation, the finding, the proof, the fix and the cost so far. A step reads it and returns only what it changed. |
| **Conditional edges** | After a step, a small function looks at the state and names the next one. That is how a finding is sent back, and how `--fix` or `--no-ai` change the path. |
| **Loops with limits** | A finding can be sent back twice, and a fix gets three tries. After 30 tool calls, 15 minutes or $1, the AI has to answer with what it has. So every run comes to an end. |
| **Interrupt** | `approve` really stops the graph. A checkpointer keeps the state, and the run goes on with your yes or no. |
| **Streaming** | Every step reports while it works, which is what you see in the terminal. |

An arrow in the picture is not much code. This is what sends made-up evidence back:

```python
def after_check(self, state: State) -> str:
    return "prove" if state["accepted"] else "investigate"


graph.add_conditional_edges("check_evidence", self.after_check, ["investigate", "prove"])
```

The whole graph is put together in `Sleuth.build` in [src/reposleuth/agent.py](src/reposleuth/agent.py).
[docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) lists every way through it and explains why it is built like this.

### One run, from the question to the fix

This is the broken login from the first picture. The output is shortened, with the name of the step on the right:

```
Question: Users get a 401 right after they log in. Why?

== Checking that your test fails on the current code           prepare
   test at 6e2a03251a0a: fails (0.1 s)

== Investigating                                               investigate, tools
   search_code(pattern='JWT_SECRET|SECRET_KEY')
   git_blame(path='app/tokens.py', start_line=19, end_line=32)
   git_show(commit='35ff5e903329')
   finding: names 35ff5e903329, 2 of 2 quotes found            check_evidence

== Testing just before and right after 35ff5e903329            prove
   test at 46624ad5d43d: passes (0.1 s)
   test at 35ff5e903329: fails (0.1 s)

== Writing a fix                                               write_fix, test_fix
   test with the fix: passes (0.1 s)
   whole test suite with the fix: passes

== A tested fix is ready                                       approve
   -    if signature != _sign(payload, config.get("JWT_SECRET")):
   +    if signature != _sign(payload, config.get("SECRET_KEY")):
Put this fix into your files? Nothing is committed. [y/N]

Proven: commit 35ff5e903329 broke it                           report
```

The commit renamed a setting, but only where a token is signed. The code that checks a token still asked for the old
name, so it refused every token. `reposleuth demo --offline` shows you this run on your own computer. It needs no key.

## Quick start

You need Python 3.11 or newer and Git. In PowerShell:

```powershell
git clone https://github.com/shishirsng/mcp-rca.git
cd mcp-rca
python -m venv .venv
.\.venv\Scripts\Activate.ps1      # on Linux and macOS: source .venv/bin/activate
pip install -e ".[dev]"

reposleuth demo --offline      # shows everything with prepared answers: no key, no cost
```

For a real run, copy `.env.example` to `.env` and add a key from [openrouter.ai/keys](https://openrouter.ai/keys):

```powershell
reposleuth doctor              # checks your setup
reposleuth demo                # the same demo, now with a real model
reposleuth demo --list         # seven more bugs to try
```

The default model setting, `openrouter/auto`, **costs money**: you pay the price of the model it picks. One
investigation stops at $1.00 unless you change `REPOSLEUTH_MAX_COST_USD`. To use a free model, add `--model free`. Free
models are weaker at using tools and have daily limits.

## Use it on your own project

```powershell
# Find the commit. Without a test, the answer is a suspicion with checked evidence.
reposleuth investigate "The export button does nothing" --repo C:\code\my-app

# With a test that fails while the bug is there, the answer is proven.
reposleuth investigate "The export button does nothing" --repo C:\code\my-app `
    --test "python -m pytest -q tests/test_export.py"

# The same without AI: no key and no cost. It finds the commit, but does not explain it.
reposleuth investigate "The export button does nothing" --repo C:\code\my-app `
    --test "python -m pytest -q tests/test_export.py" --no-ai

# Also write a fix, test it, ask before changing your files, and send an email.
reposleuth investigate "The export button does nothing" --repo C:\code\my-app `
    --test "python -m pytest -q tests/test_export.py" --suite "python -m pytest -q" --apply --email
```

| Option | What it does |
| --- | --- |
| `--test COMMAND` | A command that fails while the bug is there. It may be in any language. |
| `--with-file FILE` | A test file that older versions do not have. Files named in `--test` are found by themselves. |
| `--good COMMIT` | A commit or tag where it still worked. Makes the search shorter. |
| `--no-ai` | Only search the history with your test. Needs no key and costs nothing. |
| `--fix` | Write a small fix and test it in a separate copy. |
| `--apply` | The same, and offer to put the fix into your files. It asks first and never commits. |
| `--suite COMMAND` | Your whole test suite. A fix that breaks other tests is rejected. |
| `--email` | Send the result to `MAIL_TO` when it is done. |
| `--model NAME` | Another OpenRouter model, or `free`. |

Every case is saved in `reports/`, as a web page, as Markdown and as a patch.

## Email

Add three lines to `.env`. With Gmail, `MAIL_PASSWORD` must be an
[app password](https://myaccount.google.com/apppasswords), not your normal one:

```
MAIL_USER=you@gmail.com
MAIL_PASSWORD=abcd efgh ijkl mnop
MAIL_TO=you@gmail.com
```

```powershell
reposleuth mail --preview             # shows the newest case as an email, sends nothing
reposleuth mail                       # sends it, after asking
reposleuth mail --all-fixes           # every tested fix so far, in one email
reposleuth mail --changelog           # what changed in this version of the project
```

`--email` sends the result of one investigation. `MAIL_AUTO=true` does that every time. The model has no mail tool and
cannot choose a recipient.

## Use it from Claude, Cursor or another MCP client

MCP (Model Context Protocol) is the common way to give AI programs new tools. The agent's `tools` step talks to this same
server, so what the agent can look up, Claude and Cursor can look up too. Add this to the client's MCP settings (for Claude Desktop that is `claude_desktop_config.json`):

```json
{
  "mcpServers": {
    "reposleuth": {
      "command": "C:\\path\\to\\mcp-rca\\.venv\\Scripts\\reposleuth.exe",
      "args": ["serve", "--repo", "C:\\code\\my-app"]
    }
  }
}
```

With Claude Code: `claude mcp add reposleuth -- reposleuth serve --repo .`

| Tool | What it does |
| --- | --- |
| `repo_overview` | Branch, file types, folders and the newest commits |
| `list_files` | Files, by folder or pattern |
| `search_code` | Search the current code with a regular expression |
| `read_file` | Read a file, now or as it was at any commit |
| `git_blame` | Which commit last changed each line |
| `git_log` | Commits, for everything or one file |
| `git_show` | What a commit changed |
| `git_diff` | What changed between two versions |
| `search_history` | Commits that added or removed a piece of text, which finds deleted code |
| `prove_commit` | Run your test before and after a commit (only with `--test`) |
| `find_breaking_commit` | Search the history with your test (only with `--test`) |

There are also two resources, `repo://overview` and `repo://file/{path}`, and a prompt, `investigate_bug`. The server
speaks the MCP version of July 2026 and still works with older clients. `--transport http` serves it on
`http://127.0.0.1:8000/mcp` instead of standard input and output.

## Results

| How | Right commit | Cost |
| --- | --- | --- |
| Search with a failing test, no AI (`find_breaking_commit`) | [25 of 25 real Django bugs](results/django.md), 21 seconds each on average | $0 |
| Keyword search over the commits, no AI and no test | 5 of 25 | $0 |
| The agent with a model, without a test | **not measured yet** | |

The bugs come from fixes in which Django's maintainers named the commit that caused the problem, 8 to 1,372 commits
earlier. Each one was checked by running it: the test passes before that commit, fails after it, and passes with the fix.
They were chosen because the test still runs on the old versions, and they helped to find and fix two mistakes in the
search. So expect less on other projects.

You can repeat the first two rows without a key and at no cost. This needs Python 3.12 or newer, downloads Django's
history (370 MB) once and takes about 10 minutes:

```powershell
pip install -e ".[eval]"
reposleuth eval --suite django --search
```

With a failing test, the search alone finds the commit, which is what `--no-ai` does. The model adds the explanation, the
fix, and an answer when there is no test. That last part is the hard one, and the one worth measuring:

```powershell
reposleuth eval --no-test --model <name>                    # 8 small demos
reposleuth eval --suite django --no-test --model <name>     # the 25 real bugs
```

It asks before it starts and stops at $5 in total. Name a fixed model, because `openrouter/auto` may pick a different one
each time. The tables are written to [results/](results).

## Safety

The tools can only read, and only one repository. `.env` files, keys and `.git` are never shown. The model cannot run
commands: the test command is always yours. Your code goes to the model provider that OpenRouter picks, so do not use it
on code that must not leave your computer. [docs/SECURITY.md](docs/SECURITY.md) lists what is protected and what is not.

## Limits

- "Proven" means that your test shows it. If the test checks the wrong thing, so does the proof.
- A test can only run on old versions if they still work with your installed packages. Where they do not, the search
  skips those versions.
- One repository at a time. Bugs that come from a dependency, a server setting or data are not in the history.
- The separate copy protects your files. It is not a sandbox: the test runs with your rights.

## Development

```powershell
pip install -e ".[dev]"
python -m pytest -q
ruff check .
```

The tests need no key. They use a real MCP server, real Git, real test runs and a real mail server; only the model is
scripted. GitHub Actions runs them on Windows and Linux. [docs/PUBLISHING.md](docs/PUBLISHING.md) explains how to
release a version.
