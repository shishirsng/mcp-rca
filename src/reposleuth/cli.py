"""The command line: ``investigate``, ``demo``, ``mail``, ``apply``, ``serve``, ``eval`` and ``doctor``."""

from __future__ import annotations

import argparse
import asyncio
import shutil
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from langchain_core.language_models import BaseChatModel

from reposleuth import __version__, edits, mailer, report
from reposleuth.agent import Limits, Options, investigate
from reposleuth.gitrepo import SHORT, GitRepo, RepoError
from reposleuth.llm import connect
from reposleuth.proof import TestSpec
from reposleuth.report import Case
from reposleuth.server import add_test_options, test_spec
from reposleuth.server import main as serve
from reposleuth.settings import Settings, SettingsError, full_model_name, load_settings

HOME = Path.home() / ".reposleuth"
KNOWN_ERRORS = (RepoError, SettingsError, mailer.MailError, edits.EditError)


def main(argv: Sequence[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):  # older Windows consoles cannot print every character
            stream.reconfigure(encoding="utf-8", errors="replace")
    words = list(sys.argv[1:] if argv is None else argv)
    if words[:1] == ["serve"]:
        return serve(words[1:])
    args = _parser().parse_args(words)
    try:
        return args.run(args)
    except KNOWN_ERRORS as error:
        print(f"\n{error}", file=sys.stderr)
        return 2
    except OSError as error:  # such as a folder that another program has open
        print(f"\nThe computer said no: {error}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        print("\nStopped.", file=sys.stderr)
        return 130


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="reposleuth", description="Finds the commit that broke your code, proves it, and fixes it."
    )
    parser.add_argument("--version", action="version", version=f"reposleuth {__version__}")
    commands = parser.add_subparsers(required=True, metavar="COMMAND")

    look = commands.add_parser("investigate", help="find the commit behind a bug")
    look.add_argument("question", help="what is wrong, in your own words")
    look.add_argument("--repo", default=".", help="the Git repository (default: this folder)")
    add_test_options(look)
    look.add_argument(
        "--suite", metavar="COMMAND", default="", help="your whole test suite, to check a fix against"
    )
    look.add_argument(
        "--no-ai", action="store_true", help="only search with your test: no key, no cost, no explanation"
    )
    look.add_argument("--fix", action="store_true", help="also write a fix and test it in a separate copy")
    look.add_argument(
        "--apply", action="store_true", help="offer to put a working fix into your files (asks first)"
    )
    _model_options(look)
    _mail_options(look)
    look.set_defaults(run=_investigate)

    demo = commands.add_parser("demo", help="try it on a small web shop with one hidden bug")
    demo.add_argument("scenario", nargs="?", default="secret-rename", help="which bug (default: secret-rename)")
    demo.add_argument("--list", action="store_true", help="show the bugs to choose from")
    demo.add_argument("--offline", action="store_true", help="play back prepared answers: no AI, no key, no cost")
    demo.add_argument("--no-test", action="store_true", help="let the agent work without a failing test")
    demo.add_argument("--question", default="", help="ask something else about the demo repository")
    _model_options(demo)
    _mail_options(demo)
    demo.set_defaults(run=_demo)

    mail = commands.add_parser("mail", help="email a case, all fixes so far, or a changelog")
    what = mail.add_mutually_exclusive_group()
    what.add_argument("--case", default="", help="which case (default: the newest one)")
    what.add_argument("--all-fixes", action="store_true", help="every tested fix so far, in one email")
    what.add_argument(
        "--changelog", nargs="?", const="CHANGELOG.md", metavar="FILE", help="the newest section of a changelog"
    )
    mail.add_argument("--to", action="append", default=[], help="recipient (default: MAIL_TO)")
    mail.add_argument("--preview", action="store_true", help="save the email as a web page and do not send it")
    mail.add_argument("--yes", action="store_true", help="send without asking")
    mail.add_argument("--reports", type=Path, default=Path("reports"))
    mail.set_defaults(run=_mail)

    apply = commands.add_parser("apply", help="put a tested fix from an earlier case into your files")
    apply.add_argument("case", help="the case number, which is also the folder name in reports")
    apply.add_argument("--repo", default=".")
    apply.add_argument("--reports", type=Path, default=Path("reports"))
    apply.set_defaults(run=_apply)

    commands.add_parser("serve", help="start the MCP server for Claude, Cursor and others", add_help=False)

    evaluate = commands.add_parser("eval", help="measure accuracy, cost and time on bugs with known causes")
    evaluate.add_argument(
        "--suite", choices=("demo", "django"), default="demo", help="8 small demos or real Django bugs"
    )
    evaluate.add_argument("--runs", type=int, default=1, help="how often to repeat each bug")
    evaluate.add_argument(
        "--only", action="append", default=[], metavar="ID", help="only this bug (can be repeated)"
    )
    evaluate.add_argument("--limit", type=int, default=0, help="only the first N bugs")
    evaluate.add_argument("--baseline", action="store_true", help="only the keyword baseline: no AI, no cost")
    tests = evaluate.add_mutually_exclusive_group()
    tests.add_argument("--no-test", action="store_true", help="do not give the agent a failing test")
    tests.add_argument(
        "--search", action="store_true", help="the search with a failing test instead of the agent: no AI, no cost"
    )
    evaluate.add_argument(
        "--total-cost", type=float, default=5.0, metavar="USD", help="stop when all runs together cost this much"
    )
    evaluate.add_argument("--results", type=Path, default=Path("results"))
    evaluate.add_argument("--yes", action="store_true", help="start without asking")
    _model_options(evaluate)
    evaluate.set_defaults(run=_eval)

    doctor = commands.add_parser("doctor", help="check that everything is set up")
    doctor.set_defaults(run=_doctor)
    return parser


def _model_options(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--model", default="", help="OpenRouter model, or 'free' (default: OPENROUTER_MODEL)")
    parser.add_argument(
        "--max-cost", type=float, default=0, metavar="USD", help="stop one investigation at this price"
    )
    parser.add_argument("--reports", type=Path, default=Path("reports"), help="where reports are saved")


def _mail_options(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--email", action="store_true", help="email the result to MAIL_TO when it is done")
    parser.add_argument("--no-email", action="store_true", help="do not email it, even if MAIL_AUTO is on")


# ---------------------------------------------------------------------- investigate and demo


def _investigate(args: argparse.Namespace) -> int:
    repo = GitRepo(args.repo)
    settings = load_settings(repo.root)
    suite = TestSpec(args.suite, timeout=args.test_timeout) if args.suite else None
    options = _options(args, settings, fix=args.fix or args.apply, apply=args.apply)
    options.ai = not args.no_ai
    llm, name = _model(args, settings) if options.ai else (None, "none, only your test")
    return _run(args, args.question, repo, llm, name, test_spec(args), suite, options, settings)


def _demo(args: argparse.Namespace) -> int:
    from reposleuth.evals.playback import PlaybackModel, demo_turns
    from reposleuth.evals.scenarios import BY_ID, SCENARIOS, build

    if args.list:
        for item in SCENARIOS:
            print(f"{item.id:18}{item.checks}")
        return 0
    if args.scenario not in BY_ID:
        raise RepoError(f"There is no demo '{args.scenario}'. Choose from: {', '.join(BY_ID)}")
    if args.offline and args.scenario != "secret-rename":
        raise RepoError("Prepared answers exist only for the demo 'secret-rename'.")
    built = build(BY_ID[args.scenario], HOME / "demo")
    settings = load_settings()
    options = _options(args, settings, fix=True, apply=True)
    test = None
    if built.test_file and not args.no_test:
        test = TestSpec(built.test_command, (built.test_file,))
    if args.offline:
        print("Offline demo: the model's answers are prepared. Git, the tests, the fix and the report are real.\n")
        llm: BaseChatModel = PlaybackModel(demo_turns(built.culprit))
        name = "playback (no AI)"
    else:
        llm, name = _model(args, settings)
    print(f"Demo repository: {built.repo}")
    suite = TestSpec("python -m unittest -q")
    code = _run(
        args,
        args.question or built.scenario.question,
        GitRepo(built.repo),
        llm,
        name,
        test,
        suite,
        options,
        settings,
    )
    if built.culprit:
        print(f"\nFor comparison, the bug was put into commit {built.culprit[:SHORT]}.")
    return code


def _run(
    args: argparse.Namespace,
    question: str,
    repo: GitRepo,
    llm: BaseChatModel | None,
    name: str,
    test: TestSpec | None,
    suite: TestSpec | None,
    options: Options,
    settings: Settings,
) -> int:
    notifier = None
    if (args.email or settings.flag("MAIL_AUTO")) and not args.no_email:
        mail = mailer.mail_settings(settings)  # complain now, not after a long investigation

        def notifier(case: Case, home: Path) -> str:
            try:
                return mailer.send(mailer.case_message(case, home, mail), mail)
            except mailer.MailError as error:
                return f"The report is saved, but the email was not sent. {error}"

    print(f"Question: {question}\nRepository: {repo.root}\nModel: {name}")
    case = asyncio.run(
        investigate(
            question,
            repo,
            llm,
            test=test,
            suite=suite,
            options=options,
            model_name=name,
            listener=_print_event,
            approver=_approve,
            notifier=notifier,
        )
    )
    _print_case(case, options.reports)
    return 0 if case.verdict in ("proven", "suspected") else 1


def _options(args: argparse.Namespace, settings: Settings, fix: bool, apply: bool) -> Options:
    limits = Limits(cost_usd=args.max_cost or settings.max_cost)
    return Options(fix=fix, apply=apply, limits=limits, reports=args.reports)


def _model(args: argparse.Namespace, settings: Settings) -> tuple[BaseChatModel, str]:
    name = full_model_name(args.model) if args.model else settings.model
    return connect(settings, name, session=f"reposleuth-{id(args):x}"), name


def _print_event(event: dict[str, Any]) -> None:
    """Show each step as it happens, one line each."""
    kind, text = event["kind"], event["text"]
    if kind == "step":
        print(f"\n== {text}", flush=True)
    elif kind == "thought":
        print(f"   model: {_one_line(text, 300)}", flush=True)
    elif kind == "tool":
        given = ", ".join(f"{key}={value!r}" for key, value in event["args"].items())
        size = "" if event["ok"] else "  -> refused: " + _one_line(event["result"], 120)
        print(f"   {text}({_one_line(given, 110)}){size}", flush=True)
    elif kind == "finding":
        where = f"names {event['commit'][:SHORT]}, {event['quotes']} quotes found" if event["commit"] else text
        print(f"   finding: {where}", flush=True)
        for problem in event["problems"]:
            print(f"   sent back: {_one_line(problem, 200)}", flush=True)
    elif kind in ("test", "proof", "fix", "info", "mail"):
        print(f"   {text}", flush=True)


def _approve(case: Case) -> bool:
    """Show the tested fix and ask. Without a person at the keyboard the answer is no."""
    assert case.fix  # noqa: S101
    print(f"\n== A tested fix is ready\n   {case.fix.explanation}\n   {case.fix.trial.summary}\n")
    print(_indent(case.fix.trial.patch))
    return _ask("Put this fix into your files? Nothing is committed.")


def _ask(question: str) -> bool:
    if not sys.stdin or not sys.stdin.isatty():
        print(f"{question} No one is here to answer, so: no.")
        return False
    return input(f"{question} [y/N] ").strip().lower() in ("y", "yes")


def _print_case(case: Case, reports: Path) -> None:
    print("\n" + "=" * 72)
    print(f"{case.headline}\n{case.verdict_text}")
    if case.note and case.verdict != "stopped":
        print(case.note)
    if case.finding and case.finding.root_cause:
        label = "" if case.explained else "The model's explanation does not match this commit: "
        print(f"\n{label}{case.finding.root_cause}")
        if case.verdict == "no_answer" and case.finding.missing:
            print(f"Missing: {case.finding.missing}")
    if case.commit:
        c = case.commit
        print(f"\nCommit   {c.sha[:SHORT]}  {c.date}  {c.author}\n         {c.subject}")
    if case.finding and case.commit and case.finding.evidence:
        found = sum(bool(e.found_in) for e in case.finding.evidence)
        print(f"Evidence {found} of {len(case.finding.evidence)} quotes found in the repository")
    if case.fix:
        print(f"Fix      {case.fix_text}")
    print(f"\n{report.footer(case)}")
    print(f"Report: {(reports / case.id / 'report.html').resolve()}")


def _indent(text: str) -> str:
    return "\n".join(f"   {line}" for line in text.rstrip().split("\n"))


def _one_line(text: str, limit: int) -> str:
    line = " ".join(text.split())
    return line if len(line) <= limit else line[: limit - 3] + "..."


# ---------------------------------------------------------------------- mail and apply


def _mail(args: argparse.Namespace) -> int:
    settings = load_settings()
    mail = mailer.mail_settings(settings, args.to, sending=not args.preview)
    if args.changelog:
        file = Path(args.changelog)
        if not file.is_file():
            raise mailer.MailError(f"There is no file {file}.")
        message, stem = mailer.changelog_message(file.read_text(encoding="utf-8"), mail), "changelog-email"
    else:
        cases = report.load_all(args.reports)
        if not cases:
            raise mailer.MailError(f"There are no cases in {args.reports.resolve()} yet.")
        if args.all_fixes:
            message, stem = mailer.digest_message(cases, mail), "all-fixes-email"
        else:
            case = next((c for c in cases if c.id == args.case), None) if args.case else cases[-1]
            if case is None:
                raise mailer.MailError(f"There is no case '{args.case}' in {args.reports.resolve()}.")
            message, stem = mailer.case_message(case, args.reports / case.id, mail), f"{case.id}/email"
    print(f"To:      {message['To']}\nSubject: {message['Subject']}")
    if args.preview:
        print(f"Not sent. Preview: {mailer.write_preview(message, args.reports / stem).resolve()}")
        return 0
    if not args.yes and not _ask("Send it?"):
        print("Not sent.")
        return 1
    print(mailer.send(message, mail))
    return 0


def _apply(args: argparse.Namespace) -> int:
    repo = GitRepo(args.repo)
    try:
        case = report.load(args.reports, args.case)
    except (OSError, ValueError):
        raise RepoError(f"There is no case '{args.case}' in {args.reports.resolve()}.") from None
    if not case.fix or not case.fixed:
        raise RepoError("This case has no tested fix.")
    if case.repo != repo.name:
        raise RepoError(f"This case is about '{case.repo}', not '{repo.name}'. Use --repo.")
    print(f"{case.fix.explanation}\n\n{_indent(case.fix.trial.patch)}\n")
    if not _ask("Put this fix into your files? Nothing is committed."):
        return 1
    edits.write(edits.prepare(repo, case.fix.edits))
    case.fix.applied = True
    report.save(case, args.reports)
    print("Done. Look at the change with: git diff")
    return 0


# ---------------------------------------------------------------------- eval and doctor


def _eval(args: argparse.Namespace) -> int:
    from reposleuth.evals.harness import run_eval

    settings = load_settings()
    llm, name = (None, "") if args.baseline or args.search else _model(args, settings)
    ask = (lambda _question: True) if args.yes else _ask
    return run_eval(args, llm, name, args.max_cost or settings.max_cost, HOME, ask)


def _doctor(_args: argparse.Namespace) -> int:
    from reposleuth.toolbox import Toolbox

    settings = load_settings()
    good = True

    def line(ok: bool, name: str, text: str, needed: bool = True) -> None:
        nonlocal good
        good = good and (ok or not needed)
        print(f"{'ok  ' if ok else 'TODO' if needed else '-   '}  {name:12}{text}")

    line(sys.version_info >= (3, 11), "Python", sys.version.split()[0])
    git = shutil.which("git")
    line(bool(git), "Git", git or "not found. Install it from https://git-scm.com")
    key = bool(settings.get("OPENROUTER_API_KEY"))
    line(
        key,
        "API key",
        f"found in {settings.source or 'the environment'}" if key else "add OPENROUTER_API_KEY to .env",
    )
    line(True, "Model", settings.model + ("  (costs money)" if "free" not in settings.model else "  (free)"))
    try:
        mail = mailer.mail_settings(settings)
        line(True, "Email", f"{mail.user} to {', '.join(mail.recipients)} through {mail.host}", needed=False)
    except mailer.MailError as error:
        line(False, "Email", f"optional. {error}", needed=False)

    if git:
        from reposleuth.evals.scenarios import BY_ID, build

        async def count_tools() -> int:
            async with Toolbox.open(build(BY_ID["secret-rename"], HOME / "demo").repo) as toolbox:
                _, ok = await toolbox.call("repo_overview", {})
                return len(toolbox.names) if ok else 0

        try:
            tools = asyncio.run(count_tools())
            line(tools > 0, "MCP server", f"started and answered, {tools} tools")
        except Exception as error:  # the point of this command is to show any problem
            line(False, "MCP server", f"did not start: {error}")
    print("\nEverything needed is there." if good else "\nFix the lines marked TODO first.")
    return 0 if good else 1
