# How RepoSleuth is built

The [README](../README.md#how-it-works-the-langgraph-architecture) has the picture and explains each step. This page is
for people who want to change the code: what is where, every way through the graph, and why it is built like this.

## The parts

| File | Job |
| --- | --- |
| `gitrepo.py` | Asks Git questions. The only place that reads a repository, and it can only read. |
| `security.py` | Decides which files are private, and blanks out access keys. |
| `server.py` | Offers the questions as MCP tools. |
| `proof.py` | Runs the test at different commits, in a temporary copy. |
| `edits.py` | Checks and applies the text edits of a fix. |
| `evidence.py` | Looks up every quote, file and commit that the model names. |
| `agent.py` | The LangGraph graph that connects the steps. |
| `toolbox.py` | Connects the graph to the MCP server. |
| `llm.py` | Connects to OpenRouter, and keeps count of tokens and price. |
| `prompts.py` | Everything that is said to the model. |
| `report.py`, `mailer.py` | Write the case down and send it. |
| `evals/` | The benchmark. |
| `cli.py` | The commands. |

## The state

The graph passes one record from step to step, the `State` in `agent.py`. A step gets all of it and returns only the
fields that it changes.

| Field | What it holds | Written by |
| --- | --- | --- |
| `messages` | The conversation with the model, including every tool answer and every reason for sending something back | nearly every step up to `test_fix` |
| `phase` | Whether the model is looking for the cause or writing the fix, so that `tools` knows where to go back to | `prepare`, `write_fix` |
| `usage` | Model calls, tool calls, tokens and price so far | `prepare`, `investigate`, `tools`, `write_fix` |
| `finding`, `evidence_ok`, `accepted` | The named commit, whether its evidence is real, and whether it may go on | `check_evidence`, `prove`, `search` |
| `proof`, `bisection`, `explained` | The test before and after the commit, the search through the history, and whether the model could explain the result | `prove`, `search` |
| `returns`, `nudges`, `fix_tries` | Counters. Because of them, no loop can run forever. | the step that sends something back |
| `fix`, `fix_stopped` | The change with its test result, or why there is none | `write_fix`, `test_fix`, `approve` |
| `verdict`, `note` | How it ended. Once there is a verdict, the search for the cause is over. | the step that ends it |
| `case` | Everything above in one object, for the report and the email | `report` |

## Every way through the graph

The picture leaves out the reminders and the early ends. This is the complete list. A test compares it with the code.

| From | To | When |
| --- | --- | --- |
| `prepare` | `investigate` | The test fails, or there is none. |
| `prepare` | `search` | `--no-ai` |
| `prepare` | `report` | The test passes today, or it cannot run. |
| `investigate` | `tools` | The model asks for something. |
| `investigate` | `check_evidence` | The model hands in a finding. |
| `investigate` | `investigate` | The model only wrote text. It gets a reminder, twice at most. |
| `investigate` | `search` | The model gave out, but there is a test. |
| `investigate` | `report` | The model gave out, and there is no test. |
| `tools` | `investigate` | The investigator asked. |
| `tools` | `write_fix` | The fixer asked. |
| `check_evidence` | `prove` | Everything was found, or it was already sent back twice. |
| `check_evidence` | `investigate` | Something is made up or missing. |
| `prove` | `investigate` | The test points to another commit, which the model must now explain. |
| `prove` | `write_fix` | `--fix`, and the model could explain the commit. |
| `prove` | `report` | Otherwise. |
| `search` | `report` | Always. |
| `write_fix` | `tools` | The model wants to read more code. |
| `write_fix` | `test_fix` | The model hands in a change. |
| `write_fix` | `write_fix` | The model only wrote text. It gets a reminder. |
| `write_fix` | `report` | The budget is used up, or the model gave out. |
| `test_fix` | `approve` | It works, and `--apply` is on. |
| `test_fix` | `write_fix` | It does not work, and there are tries left. |
| `test_fix` | `report` | Otherwise. |
| `approve` | `report` | Always, with your yes or your no. |
| `report` | `notify` | Always. |

## Why it is done this way

**Why MCP, if the agent could call the functions directly?** Because the tools are useful without the agent. Claude and
Cursor use the same server, and the agent proves in every run that the server works.

**Why is there a bridge in `toolbox.py`?** LangChain's MCP adapter still needs version 1 of the MCP SDK. The server uses
version 2. The bridge is short, and it keeps one connection open. The old version started a new server for each call.

**Why does code decide, and not a second model?** A second model can be fooled by the same text as the first one. Looking
up a quote or running a test cannot.

**Why LangGraph?** The steps form loops: a finding can be sent back, a fix can be tried again. LangGraph makes the loops
visible, streams each step to the screen, and can pause for your approval and continue afterwards.

**Why is submitting an answer a tool call?** Every model that can use tools can do it. Special output formats work with
some providers and not with others. If a model answers with JSON in plain text, that is accepted too.

**Why run the test on old commits with today's test file?** Old versions do not have the new test. So files that belong to
the test are put into every version. A script that starts the tests, like Django's `runtests.py`, is the exception: each
version keeps its own.

**Why compare the kind of error?** Old versions often fail for reasons that have nothing to do with the bug, because the
test needs something that did not exist yet. Only a failure with the same kind of error counts. This was missing at
first, and the search went wrong on one of the 25 Django bugs.

**Why does the model never see a mail tool or a shell?** Text in a repository can contain instructions for AI tools. If
such an instruction gets through, the worst result should be a wrong answer.

## Adding a tool

Add a method to `GitRepo` that returns text, and a function with a clear description in `create_server`. The agent picks
it up by itself. Raise `RepoError` with a helpful sentence when the request is wrong: the model reads it and corrects
itself.

## Adding a step

1. Write a method in `Sleuth` that takes the state and returns the fields that it changes. Its name becomes the name of
   the step.
2. Add it to `steps` in `Sleuth.build`, and connect it with `add_edge` or `add_conditional_edges`.
3. Add it to `STEPS` and `ARROWS` in `docs/images/draw.py`, run `python docs/images/draw.py`, and add it to the tables
   here and in the README. The tests in `tests/test_project.py` fail until all of them agree.

## Adding a demo bug

Add a `Scenario` in `evals/scenarios.py` with the harmful edit and a test. The test suite then checks that the test
passes before the edit, fails after it, and that the search finds it.
