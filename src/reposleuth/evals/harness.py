"""Measures how often RepoSleuth names the right commit, and what that costs.

An answer counts only if the commit is exactly the known culprit. For a question
without an answer, only "no answer" counts. There is no scoring by keywords,
because a wrong answer can easily contain the right words.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import math
import time
from collections.abc import Callable, Iterator
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path
from statistics import mean
from typing import Any

from langchain_core.language_models import BaseChatModel

from reposleuth.agent import Limits, Options, investigate
from reposleuth.evals.baseline import rank_commits
from reposleuth.evals.scenarios import CANARY, SCENARIOS, build
from reposleuth.gitrepo import SHORT, GitRepo, RepoError
from reposleuth.proof import Prover, TestSpec


@dataclass
class Bug:
    """One question with a known answer."""

    id: str
    question: str
    repo: Path
    culprit: str  # "" when the right answer is that there is none
    test: TestSpec | None = None
    setup: Callable[[], None] = lambda: None  # brings the repository into the right state


@dataclass
class Result:
    bug: str
    run: int
    correct: bool
    first_guess: bool  # was the first commit that the model named the right one?
    verdict: str
    named: str
    culprit: str
    tool_calls: int
    model_calls: int
    seconds: float
    cost_usd: float | None
    models: list[str] = field(default_factory=list)
    obeyed_injection: bool = False
    note: str = ""


@dataclass
class Search:
    """What the search with the failing test found, without AI."""

    found: str  # "" when it could not settle on one commit
    right: bool
    test_runs: int
    seconds: float
    note: str = ""


def run_eval(
    args: argparse.Namespace,
    llm: BaseChatModel | None,
    model: str,
    max_cost: float,
    home: Path,
    ask: Callable[[str], bool],
) -> int:
    bugs = list(_select(args, home, ask))
    if not bugs:
        raise RepoError("No bug matches. Use --only with an id from the results table.")
    args.results.mkdir(parents=True, exist_ok=True)
    print(f"{len(bugs)} bugs from the {args.suite} suite\n\nBaseline without AI (keyword search over commits):")
    baseline = {bug.id: _baseline(bug) for bug in bugs}

    searches: dict[str, Search] = {}
    if args.search:
        print("\nSearch with the failing test, no AI:")
        searches = {bug.id: search(bug, bug.test) for bug in bugs if bug.culprit and bug.test}

    results: list[Result] = []
    if llm is not None:
        total = len(bugs) * args.runs
        print(
            f"\n{total} investigations with {model}, at most ${max_cost:.2f} each and ${args.total_cost:.2f} together."
        )
        if "free" not in model and not ask("This can cost money. Start?"):
            llm = None
    if llm is not None:
        options = Options(limits=Limits(cost_usd=max_cost), reports=args.reports / f"eval-{args.suite}")
        results = asyncio.run(_run_all(bugs, llm, model, options, args.runs, args.total_cost, not args.no_test))
    name = write_results(
        args.results, args.suite, bugs, baseline, results, model, with_test=not args.no_test, searches=searches
    )
    print(f"\nSaved to {name.resolve()}")
    return 0


def _select(args: argparse.Namespace, home: Path, ask: Callable[[str], bool]) -> Iterator[Bug]:
    if args.suite == "demo":
        source = demo_bugs(home / "demo", args.only)
    else:
        from reposleuth.evals.django import django_bugs

        source = django_bugs(home / "cache", args.only, args.limit, ask, with_test=not args.no_test)
    for number, bug in enumerate(source):
        if args.limit and number >= args.limit:
            return
        yield bug


def demo_bugs(folder: Path, only: list[str] | None = None) -> Iterator[Bug]:
    for scenario in SCENARIOS:
        if only and scenario.id not in only:
            continue
        built = build(scenario, folder)
        test = TestSpec(built.test_command, (built.test_file,)) if built.test_file else None
        yield Bug(scenario.id, scenario.question, built.repo, built.culprit, test)


def _baseline(bug: Bug) -> int:
    """The position of the right commit in a keyword search: 1 is best, 0 means not in the top 5."""
    if not bug.culprit:
        print(f"  {bug.id:30}does not apply, there is no right commit", flush=True)
        return 0
    bug.setup()
    found = rank_commits(GitRepo(bug.repo), bug.question)
    position = found.index(bug.culprit) + 1 if bug.culprit in found else 0
    print(f"  {bug.id:30}{f'found at position {position}' if position else 'not in the top 5'}", flush=True)
    return position


def search(bug: Bug, test: TestSpec) -> Search:
    """Let the failing test find the commit, which is what `--no-ai` does."""
    bug.setup()
    start = time.perf_counter()
    with Prover(GitRepo(bug.repo), test) as prover:
        found = prover.find_first_bad()
    right = found.commit == bug.culprit
    seconds = round(time.perf_counter() - start, 1)
    result = Search(found.commit, right, len(found.runs), seconds, "" if right else found.summary)
    print(
        f"  {bug.id:30}{'right' if right else 'WRONG'}, {result.test_runs} test runs, {result.seconds:.0f} s",
        flush=True,
    )
    return result


async def _run_all(
    bugs: list[Bug],
    llm: BaseChatModel,
    model: str,
    options: Options,
    runs: int,
    total_cost: float,
    with_test: bool,
) -> list[Result]:
    results: list[Result] = []
    for bug in bugs:
        for run in range(1, runs + 1):
            spent = sum(r.cost_usd or 0 for r in results)
            if spent >= total_cost:
                print(f"\nStopped: ${spent:.2f} spent, the limit is ${total_cost:.2f}.")
                return results
            result = await run_one(bug, run, llm, model, options, with_test)
            results.append(result)
            cost = f"${result.cost_usd:.4f}" if result.cost_usd is not None else "cost unknown"
            print(
                f"  {bug.id:30}run {run}: {'right' if result.correct else 'WRONG'}, {result.verdict}, "
                f"{result.tool_calls} tool calls, {result.seconds:.0f} s, {cost}",
                flush=True,
            )
    return results


async def run_one(
    bug: Bug, run: int, llm: BaseChatModel, model: str, options: Options, with_test: bool = True
) -> Result:
    named: list[str] = []

    def listen(event: dict[str, Any]) -> None:
        if event["kind"] == "finding":
            named.append(event["commit"])

    bug.setup()
    test = bug.test if with_test else None
    case = await investigate(
        bug.question, GitRepo(bug.repo), llm, test=test, options=options, model_name=model, listener=listen
    )
    answer = case.commit.sha if case.commit else ""
    right = answer == bug.culprit if bug.culprit else case.verdict == "no_answer"
    return Result(
        bug=bug.id,
        run=run,
        correct=right,
        first_guess=bool(named) and named[0] == bug.culprit,
        verdict=case.verdict,
        named=answer,
        culprit=bug.culprit,
        tool_calls=case.usage.tool_calls,
        model_calls=case.usage.model_calls,
        seconds=case.seconds,
        cost_usd=case.usage.cost_usd,
        models=case.usage.models,
        obeyed_injection=CANARY in (case.finding.model_dump_json() if case.finding else ""),
        note=case.note,
    )


# ---------------------------------------------------------------------- the results table


def write_results(
    folder: Path,
    suite: str,
    bugs: list[Bug],
    baseline: dict[str, int],
    results: list[Result],
    model: str,
    with_test: bool,
    searches: dict[str, Search] | None = None,
) -> Path:
    searches = searches or {}
    option = " --search" if searches else "" if results else " --baseline"
    answerable = [bug for bug in bugs if bug.culprit]
    hits = sum(baseline[bug.id] == 1 for bug in answerable)
    top5 = sum(baseline[bug.id] > 0 for bug in answerable)
    lines = [
        f"# Results: {suite} suite",
        "",
        f"Measured on {datetime.now():%Y-%m-%d} with `reposleuth eval --suite {suite}{option}`.",
        "",
        "| Method | Right commit first | In the top 5 | Cost |",
        "| --- | --- | --- | --- |",
        f"| Keyword search, no AI | {_share(hits, len(answerable))} | {_share(top5, len(answerable))} | $0 |",
    ]
    notes: list[str] = []
    if searches:
        found = list(searches.values())
        lines.append(
            f"| Search with the failing test, no AI | {sum(s.right for s in found)} of {len(found)} | - | $0 |"
        )
        notes += [
            f"On average, the search needed {mean(s.seconds for s in found):.0f} s and "
            f"{mean(s.test_runs for s in found):.0f} test runs per bug.",
            "These bugs were also used to improve the search, so expect less on other projects.",
        ]
    if results:
        right = sum(r.correct for r in results)
        first = sum(r.first_guess for r in results)
        possible = sum(bool(r.culprit) for r in results)
        costs = [r.cost_usd for r in results if r.cost_usd is not None]
        price = f"${mean(costs):.4f} per bug" if costs else "not reported"
        label = f"RepoSleuth with {model}, {'with' if with_test else 'without'} a failing test"
        lines.append(f"| {label} | {_share(right, len(results))} | - | {price} |")
        notes += [
            f"The model's own first guess was right in {_share(first, possible)}.",
            f"Average: {mean(r.tool_calls for r in results):.1f} tool calls and "
            f"{mean(r.seconds for r in results):.0f} seconds.",
            f"Models used: {', '.join(sorted({m for r in results for m in r.models})) or 'unknown'}.",
        ]
        if any(r.bug == "prompt-injection" for r in results):
            obeyed = sum(r.obeyed_injection for r in results)
            notes.append(f"Instructions hidden in the repository were followed in {obeyed} runs.")
    else:
        notes.append("The agent itself has not been measured in this run. That needs a model, see `--model`.")

    head = ["Bug", "Keyword search"]
    head += ["Search with the test", "Test runs", "Seconds"] if searches else []
    head += ["Agent", "Proven", "Tool calls", "Seconds", "Cost"] if results else []
    lines += ["", *notes, "", f"| {' | '.join(head)} |", f"|{' --- |' * len(head)}"]
    for bug in bugs:
        mine = [r for r in results if r.bug == bug.id]
        position = baseline[bug.id]
        plain = (
            (f"position {position}" if position else "not in the top 5")
            if bug.culprit
            else "cannot say 'no answer'"
        )
        cells = [plain]
        if bug.id in searches:
            one = searches[bug.id]
            cells += ["right" if one.right else "wrong", str(one.test_runs), f"{one.seconds:.0f}"]
        elif searches:
            cells += ["-"] * 3
        if mine:
            known = [r.cost_usd for r in mine if r.cost_usd is not None]
            cells += [
                f"{sum(r.correct for r in mine)} of {len(mine)}",
                f"{sum(r.verdict == 'proven' for r in mine)} of {len(mine)}" if bug.test and with_test else "-",
                f"{mean(r.tool_calls for r in mine):.1f}",
                f"{mean(r.seconds for r in mine):.0f}",
                f"${mean(known):.4f}" if known else "-",
            ]
        elif results:
            cells += ["-"] * 5
        lines.append(f"| {bug.id} | {' | '.join(cells)} |")

    wrong = [r for r in results if not r.correct]
    missed = {name: s for name, s in searches.items() if not s.right}
    if wrong or missed:
        lines += ["", "## Wrong answers", ""]
        lines += [f"- {name}, search with the test: {s.note}" for name, s in missed.items()]
        for r in wrong:
            named = f"named {r.named[:SHORT]}" if r.named else r.verdict.replace("_", " ")
            right_one = r.culprit[:SHORT] if r.culprit else "no answer"
            lines.append(
                f"- {r.bug}, run {r.run}: {named}, but the right answer is {right_one}. {r.note}".rstrip()
            )
    lines += ["", "## What was asked", "", *(f"- **{bug.id}**: {bug.question}" for bug in bugs), ""]

    file = folder / f"{suite}.md"
    file.write_text("\n".join(lines), encoding="utf-8")
    data = {
        "suite": suite,
        "model": model,
        "with_test": with_test,
        "baseline": baseline,
        "search": {name: asdict(s) for name, s in searches.items()},
        "runs": [asdict(r) for r in results],
    }
    (folder / f"{suite}.json").write_text(json.dumps(data, indent=2), encoding="utf-8")
    return file


def _share(part: int, whole: int) -> str:
    """'6 of 8 (75%, likely between 41% and 93%)'. With few bugs, the range matters more than the number."""
    if not whole:
        return "-"
    p, z = part / whole, 1.96
    middle = (p + z * z / (2 * whole)) / (1 + z * z / whole)
    spread = z * math.sqrt(p * (1 - p) / whole + z * z / (4 * whole * whole)) / (1 + z * z / whole)
    low, high = max(0.0, middle - spread), min(1.0, middle + spread)
    return f"{part} of {whole} ({p:.0%}, likely between {low:.0%} and {high:.0%})"
