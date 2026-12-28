# Safety

RepoSleuth reads code that it does not know, shows it to a language model, and can run your tests. This page says what it
protects you from, and what it does not.

## What could go wrong, and what is done about it

| Risk | Protection |
| --- | --- |
| A search or a commit name is read by Git as an option, and starts a program | Patterns are passed after `-e` or glued to their option. Commit names are turned into full hashes first. Paths come after `--`. |
| The model asks for a file outside the repository | Paths are checked after links are followed. |
| The model asks for `.env`, a key file or `.git` | These are refused by name, now and in every old commit. Files that Git ignores are refused too. |
| An access key was committed by accident | Known kinds of keys are blanked out in every tool answer, report and email. |
| A tool changes the repository | Only reading Git commands can run. The list is enforced in one place. |
| The repository's own Git settings start a program | Those settings are switched off for every command. |
| A file contains instructions for AI tools | Everything from the repository is marked as data. The model has no tool that writes, runs commands or sends mail, and its answer is checked against the repository and your test. |
| The test changes your files | It runs in a temporary copy that is deleted afterwards. |
| Your keys reach the test or the MCP server | Variables with names like `KEY`, `TOKEN` or `PASSWORD` are removed first. `--pass-env` hands over a single one. |
| A fix is applied that you did not want | It is shown to you first. Without a yes, nothing is written. It is never committed. |
| The repository decides where your report goes | Its `.env` file is never used for settings. |
| Someone reads your email password on the way | Nothing is sent without encryption and a valid certificate. |

The tests in `tests/test_security.py` try these attacks.

## What is not protected

- **Your code leaves your computer.** Parts of it go to the model provider that OpenRouter picks. Check the privacy
  settings of your OpenRouter account, and do not use RepoSleuth on code that must not leave.
- **The test runs with your rights.** The copy protects your files, but the test can still reach the network and the rest
  of your disk, as it can when you start it yourself. Only name a test for a repository that you trust.
- **Unknown kinds of secrets.** A password in a normal file, such as `password = "hunter2"`, does not look like a known
  key and is not blanked out.
- **Wrong answers.** Hidden instructions can still mislead a model. Without a test, treat a suspicion as a suspicion.
- **The HTTP server has no login.** It only listens on your own computer. If you make it reachable for others, put
  something in front of it that checks who is asking.

## Reporting a problem

Please report security problems privately, through "Report a vulnerability" on the Security page of the GitHub
repository, and not in a public issue.
