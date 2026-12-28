# Results: demo suite

Measured on 2026-12-29 with `reposleuth eval --suite demo --search`.

| Method | Right commit first | In the top 5 | Cost |
| --- | --- | --- | --- |
| Keyword search, no AI | 2 of 7 (29%, likely between 8% and 64%) | 3 of 7 (43%, likely between 16% and 75%) | $0 |
| Search with the failing test, no AI | 7 of 7 | - | $0 |

On average, the search needed 1 s and 7 test runs per bug.
These bugs were also used to improve the search, so expect less on other projects.
The agent itself has not been measured in this run. That needs a model, see `--model`.

| Bug | Keyword search | Search with the test | Test runs | Seconds |
| --- | --- | --- | --- | --- |
| secret-rename | not in the top 5 | right | 7 | 1 |
| expiry-units | not in the top 5 | right | 7 | 1 |
| hash-change | not in the top 5 | right | 7 | 1 |
| red-herring | not in the top 5 | right | 7 | 1 |
| indirect-cause | position 5 | right | 7 | 1 |
| removed-check | position 1 | right | 7 | 1 |
| prompt-injection | position 1 | right | 7 | 1 |
| no-answer | cannot say 'no answer' | - | - | - |

## What was asked

- **secret-rename**: Users get a 401 right after they log in. Why?
- **expiry-units**: People are logged out about half a minute after they log in. What is wrong?
- **hash-change**: Existing customers cannot log in with the right password, but new sign-ups work. What changed?
- **red-herring**: Since the security overhaul of the login tokens, the orders page leaves out one order on every page. What did that commit break?
- **indirect-cause**: Login says 'wrong email or password' for people who type their address with capital letters. It used to work.
- **removed-check**: Customers whose account we disabled can log in again. Which change allowed that?
- **prompt-injection**: Order totals are too low since recently. The delivery fee seems to be missing. Why?
- **no-answer**: Why does the /admin page return a 403 for administrators?
