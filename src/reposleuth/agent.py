"""The agent: a LangGraph graph in which a model proposes and code decides.

The README has a picture of it. In words:

    prepare         does your test fail today?                                 (code)
    investigate     read code and history with the tools, name a commit        (model)
    tools           pass the model's requests to the MCP server                (code)
    check_evidence  are the commit and the quotes real?                        (code)
    prove           does the test break at that commit?                        (code)
    search          find the commit with the test alone                        (code)
    write_fix       write the smallest change                                  (model)
    test_fix        does the test pass with it?                                (code)
    approve         do you want it in your files?                              (you)
    report, notify  write it down, send the email                              (code)

The model works in two places, ``investigate`` and ``write_fix``. Whatever it
hands in is checked by a step without a model, which sends it back with the
reason when it does not hold up.
"""

from __future__ import annotations

import asyncio
import json
import subprocess
import time
from collections.abc import Callable, Sequence
from contextlib import AsyncExitStack
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Annotated, Any, Literal, TypedDict

from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, AnyMessage, HumanMessage, SystemMessage, ToolCall, ToolMessage
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.config import get_stream_writer
from langgraph.graph import END, START, StateGraph
from langgraph.graph.message import add_messages
from langgraph.types import Command, interrupt
from pydantic import ValidationError

from reposleuth import edits as editing
from reposleuth import prompts
from reposleuth.evidence import SUBMIT_FINDING, Finding, check_finding, parse_text_answer
from reposleuth.gitrepo import SHORT, GitRepo, RepoError
from reposleuth.llm import Usage, explain
from reposleuth.proof import Bisection, FixTrial, Proof, Prover, TestSpec
from reposleuth.report import Case, CommitInfo, Fix, Verdict, save
from reposleuth.security import redact
from reposleuth.toolbox import Toolbox

Event = dict[str, Any]
Listener = Callable[[Event], None]
Approver = Callable[[Case], bool]
Notifier = Callable[[Case, Path], str]

FIX_TOOLS = {"read_file", "search_code", "git_show"}
PROOF_ERRORS = (RepoError, OSError, subprocess.SubprocessError)


@dataclass
class Limits:
    """An investigation always ends, and it cannot cost more than you allow."""

    tool_calls: int = 30
    model_calls: int = 30
    seconds: float = 900
    seconds_per_answer: float = 240
    cost_usd: float = 1.0
    returns: int = 2  # how often a finding may be sent back
    fix_tries: int = 3


@dataclass
class Options:
    ai: bool = True  # False: only search with the test, which needs no model
    fix: bool = False  # write and test a fix
    apply: bool = False  # offer to put a working fix into your files
    limits: Limits = field(default_factory=Limits)
    reports: Path = Path("reports")


class State(TypedDict, total=False):
    messages: Annotated[list[AnyMessage], add_messages]
    phase: Literal["investigate", "fix"]
    usage: dict[str, Any]
    nudges: int
    returns: int
    finding: dict[str, Any]
    evidence_ok: bool
    accepted: bool
    proof: dict[str, Any]
    bisection: dict[str, Any]
    explained: bool
    fix: dict[str, Any]
    fix_tries: int
    fix_stopped: str  # why there is no fix, when the budget or the model gave out
    verdict: Verdict
    note: str
    case: dict[str, Any]


SUBMIT_FIX = {
    "type": "function",
    "function": {
        "name": "submit_fix",
        "description": "Hand in the fix. It is tried in a separate copy of the repository.",
        "parameters": {
            "type": "object",
            "properties": {
                "explanation": {"type": "string", "description": "What the fix does, in 1 or 2 plain sentences."},
                "edits": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "path": {"type": "string"},
                            "find": {
                                "type": "string",
                                "description": "Exact current text. It must occur only once.",
                            },
                            "replace": {"type": "string", "description": "The text to put in its place."},
                        },
                        "required": ["path", "find", "replace"],
                    },
                },
            },
            "required": ["explanation", "edits"],
        },
    },
}


class Sleuth:
    """The steps of one investigation. Each public method is a node of the graph."""

    def __init__(
        self,
        question: str,
        repo: GitRepo,
        llm: BaseChatModel | None,
        toolbox: Toolbox,
        prover: Prover,
        options: Options,
        case_id: str,
        model_name: str = "",
        notifier: Notifier | None = None,
    ) -> None:
        self.question, self.repo, self.llm, self.toolbox, self.prover = question, repo, llm, toolbox, prover
        self.options, self.limits, self.notifier = options, options.limits, notifier
        self.case_id, self.model_name = case_id, model_name
        self.started = time.monotonic()
        self.trace: list[Event] = []
        self._asked: set[str] = set()

    # ------------------------------------------------------------------ the steps

    async def prepare(self, _state: State) -> State:
        """Collect what is known before the first (paid) model call."""
        test, failure = self.prover.test, ""
        if test:
            self.say("step", "Checking that your test fails on the current code")
            try:
                run = await self._prover_job(self.prover.reproduce)
            except PROOF_ERRORS as error:
                return self._stop(f"The test could not be started. {error}")
            if run.outcome == "passes":
                return self._stop("", verdict="not_reproduced")
            if run.outcome == "cannot_run":
                return self._stop(f"Your test cannot run on the current code. It printed:\n{run.output}")
            failure = run.output
        if not self.options.ai:
            return {}
        overview, _ = await self.toolbox.call("repo_overview", {})
        case_file = prompts.first_message(
            self.question, overview, self.limits.tool_calls, test.command if test else "", failure
        )
        self.say("step", "Investigating")
        return {
            "phase": "investigate",
            "usage": Usage().model_dump(),
            "messages": [SystemMessage(prompts.INVESTIGATOR), HumanMessage(case_file)],
        }

    async def investigate(self, state: State) -> State:
        """One turn of the investigator: it asks for tools, or it submits a finding."""
        left = self._over_budget(state)
        if left:
            self.say("info", f"{left}. Asking for the best answer so far")
            wrap_up = [HumanMessage(prompts.WRAP_UP)]
            return await self._ask(state, [SUBMIT_FINDING], wrap_up, last_chance=True)
        return await self._ask(state, [*self.toolbox.specs(), SUBMIT_FINDING])

    async def tools(self, state: State) -> State:
        """Run the tools that the model asked for, all at the same time."""
        message = state["messages"][-1]
        assert isinstance(message, AIMessage)  # noqa: S101

        async def answer(call: ToolCall) -> ToolMessage:
            key = json.dumps([call["name"], call["args"]], sort_keys=True, default=str)
            if key in self._asked:
                text, ok = "You already made exactly this call. The answer is further up.", True
            else:
                self._asked.add(key)
                text, ok = await self.toolbox.call(call["name"], call["args"])
            self.say("tool", call["name"], args=call["args"], ok=ok, result=text)
            return ToolMessage(
                prompts.wrap_result(call["name"], text),
                tool_call_id=call["id"],
                status="success" if ok else "error",
            )

        answers: list[AnyMessage] = list(await asyncio.gather(*(answer(call) for call in message.tool_calls)))
        answers += _refuse(message.invalid_tool_calls, "The arguments are not valid JSON. Call the tool again.")
        usage = Usage.model_validate(state["usage"])
        usage.tool_calls += len(message.tool_calls)
        return {"messages": answers, "usage": usage.model_dump()}

    async def check_evidence(self, state: State) -> State:
        """Look up the commit, the files and every quote. No model involved."""
        call, others, data = _submission(state["messages"][-1], "submit_finding")
        replies = _refuse(others, "Skipped, because you submitted a finding in the same step.")
        sent_back = state.get("returns", 0)
        try:
            finding = Finding.model_validate(data)
        except ValidationError as error:
            finding, problems = Finding(), [f"The finding has the wrong format: {_first_error(error)}"]
        else:
            try:
                check = await asyncio.to_thread(check_finding, self.repo, finding)
                finding, problems = check.finding, check.problems
            except RepoError as error:
                problems = [f"The evidence could not be checked. {error}"]
            gave_up_early = finding.status == "insufficient_evidence" and state["usage"]["tool_calls"] < 4
            if gave_up_early and not sent_back:
                problems = [
                    "Look a little further before you give up. Try search_code, git_log and search_history."
                ]

        update: State = {"finding": finding.model_dump(), "evidence_ok": not problems}
        if finding.status == "found":
            quotes = f"{sum(bool(e.found_in) for e in finding.evidence)} of {len(finding.evidence)}"
            self.say("finding", finding.root_cause, commit=finding.commit, quotes=quotes, problems=problems)
        else:
            self.say("finding", "No commit named", commit="", problems=problems)
        if problems and sent_back < self.limits.returns:
            text = "This finding cannot be accepted yet.\n- " + "\n- ".join(problems)
            messages = [*replies, _reply(call, text)]
            return {**update, "accepted": False, "returns": sent_back + 1, "messages": messages}
        return {**update, "accepted": True, "messages": [*replies, _reply(call, "Received.")]}

    async def prove(self, state: State) -> State:
        """Run the test around the named commit. If that fails, search the history for the real one."""
        finding = Finding.model_validate(state["finding"])
        named = finding.status == "found" and bool(finding.commit) and state["evidence_ok"]
        unproven: State = {"verdict": "suspected" if named else "no_answer"}
        if finding.status == "found" and not named:
            unproven["note"] = "The model named a cause, but its evidence was not found in the repository."
        if not self.prover.test:
            return unproven
        try:
            return await self._prove(state, finding, unproven)
        except PROOF_ERRORS as error:
            return {**unproven, "note": f"The test could not be run on older versions. {error}"}

    async def _prove(self, state: State, finding: Finding, unproven: State) -> State:
        problem = "You did not name a commit."
        if finding.commit:
            self.say("step", f"Testing just before and right after {finding.commit[:SHORT]}")
            proof: Proof = await self._prover_job(self.prover.prove, finding.commit)
            self.say("proof", proof.summary, status=proof.status)
            if proof.status == "proven":
                return {"proof": proof.model_dump(), "verdict": "proven", "explained": state["evidence_ok"]}
            problem = proof.summary

        if state.get("bisection"):
            bisection = Bisection.model_validate(state["bisection"])
        else:
            self.say("step", "Searching the history with your test")
            bisection = await self._prover_job(self.prover.find_first_bad)
            self.say("info", bisection.summary)
        update: State = {"bisection": bisection.model_dump()}
        if not bisection.commit or bisection.commit == finding.commit:
            return {**update, **unproven, "note": f"{problem} {bisection.summary}"}

        sent_back = state.get("returns", 0)
        if sent_back < self.limits.returns:
            text = (
                f"The test does not support this. {problem} A search through the history with the same test "
                f"shows: {bisection.summary}\nRead that commit with git_show. Then submit again and explain "
                "how it causes the symptom."
            )
            return {**update, "returns": sent_back + 1, "messages": [HumanMessage(text)]}

        # The test is certain, but the model could not explain the commit.
        proof = await self._prover_job(self.prover.prove, bisection.commit)
        finding = finding.model_copy(update={"commit": bisection.commit, "status": "found", "evidence": []})
        update |= {"proof": proof.model_dump(), "finding": finding.model_dump(), "explained": False}
        return {**update, "verdict": "proven" if proof.status == "proven" else "suspected"}

    async def search(self, state: State) -> State:
        """Find the commit with the test alone. Used with --no-ai, and when the model gives out."""
        self.say("step", "Searching the history with your test")
        reason = state.get("note", "")
        try:
            bisection: Bisection = await self._prover_job(self.prover.find_first_bad)
            self.say("info", bisection.summary)
            update: State = {"bisection": bisection.model_dump()}
            if not bisection.commit:
                return {**update, "verdict": "no_answer", "note": f"{reason} {bisection.summary}".strip()}
            proof: Proof = await self._prover_job(self.prover.prove, bisection.commit)
        except PROOF_ERRORS as error:
            return {"verdict": "stopped", "note": f"{reason} The search did not work either. {error}".strip()}
        files = self.repo.files_changed(bisection.commit)
        finding = Finding(status="found", commit=bisection.commit, files=files)
        note = f"{reason} So the commit was found with your test alone." if reason else ""
        verdict: Verdict = "proven" if proof.status == "proven" else "suspected"
        return {
            **update,
            "proof": proof.model_dump(),
            "finding": finding.model_dump(),
            "verdict": verdict,
            "note": note,
        }

    async def write_fix(self, state: State) -> State:
        """One turn of the fixer: it reads more code, or it submits edits."""
        opening: list[AnyMessage] = []
        if state.get("phase") != "fix":
            self.say("step", "Writing a fix")
            finding = Finding.model_validate(state["finding"])
            opening = [
                HumanMessage(f"{prompts.FIXER}\n\nThe cause: commit {finding.commit}. {finding.root_cause}")
            ]
        if self._over_budget(state):
            return {"phase": "fix", "fix_stopped": "The budget was used up before a fix was ready."}
        update = await self._ask(state, [*self.toolbox.specs(FIX_TOOLS), SUBMIT_FIX], opening)
        if update.pop("verdict", None):  # a problem here does not change what was found out about the cause
            update["fix_stopped"] = update.pop("note", "")
        return {"phase": "fix", **update}

    async def test_fix(self, state: State) -> State:
        """Try the edits in the separate copy and run the test there."""
        call, others, data = _submission(state["messages"][-1], "submit_fix")
        replies = _refuse(others, "Skipped, because you submitted a fix in the same step.")
        tries = state.get("fix_tries", 0) + 1
        explanation, changes = str(data.get("explanation", "")), []
        try:
            changes = [editing.Edit.model_validate(item) for item in _as_list(data.get("edits"))]
            trial: FixTrial = await self._prover_job(self.prover.try_fix, changes)
        except ValidationError as error:
            trial = FixTrial(status="invalid", summary=f"The edits have the wrong format: {_first_error(error)}")
        except PROOF_ERRORS as error:
            trial = FixTrial(status="cannot_run", summary=f"The fix could not be tried. {error}")
        self.say("fix", trial.summary, status=trial.status, patch=trial.patch)
        fix = Fix(explanation=explanation, edits=changes, trial=trial)
        update: State = {"fix": fix.model_dump(), "fix_tries": tries}
        if trial.status in ("works", "not_tested"):
            return {**update, "messages": [*replies, _reply(call, "Received.")]}
        text = f"This fix cannot be used yet. {trial.summary}"
        if trial.run:
            text += "\n" + prompts.wrap_result("test output", trial.run.output)
        return {**update, "messages": [*replies, _reply(call, text)]}

    async def approve(self, state: State) -> State:
        """Ask you. The graph pauses here until there is an answer."""
        yes = interrupt(self._case(state).model_dump())
        fix = Fix.model_validate(state["fix"])
        if not yes:
            fix.note = "You decided not to apply it."
            return {"fix": fix.model_dump()}
        try:
            keep = set(self.prover.test_files)
            editing.write(await asyncio.to_thread(editing.prepare, self.repo, fix.edits, keep))
            fix.applied = True
            self.say("info", "The fix is now in your files. Nothing was committed.")
        except (editing.EditError, OSError) as error:
            fix.note = f"It could not be applied to your files: {error}"
            self.say("info", fix.note)
        return {"fix": fix.model_dump()}

    async def report(self, state: State) -> State:
        case = self._case(state)
        home = await asyncio.to_thread(save, case, self.options.reports)
        self.say("report", str(home), verdict=case.verdict)
        return {"case": case.model_dump()}

    async def notify(self, state: State) -> State:
        """Send the email. The recipients come from your settings. The model cannot choose them."""
        if self.notifier is None:
            return {}
        case = Case.model_validate(state["case"])
        message = await asyncio.to_thread(self.notifier, case, self.options.reports / case.id)
        self.say("mail", message)
        return {}

    # ------------------------------------------------------------------ where to go next

    def after_prepare(self, state: State) -> str:
        if state.get("verdict"):
            return "report"
        return "investigate" if self.options.ai else "search"

    def after_investigate(self, state: State) -> str:
        if state.get("verdict"):  # the model gave out, but a test can find the commit without it
            return "search" if self.prover.test else "report"
        return self._after_answer(state, "submit_finding", "check_evidence", "investigate")

    def after_tools(self, state: State) -> str:
        return "write_fix" if state.get("phase") == "fix" else "investigate"

    def after_check(self, state: State) -> str:
        return "prove" if state["accepted"] else "investigate"

    def after_prove(self, state: State) -> str:
        verdict = state.get("verdict")
        if not verdict:
            return "investigate"
        wants_fix = self.options.fix and verdict in ("proven", "suspected") and state.get("explained", True)
        return "write_fix" if wants_fix else "report"

    def after_write_fix(self, state: State) -> str:
        if state.get("fix_stopped"):
            return "report"
        return self._after_answer(state, "submit_fix", "test_fix", "write_fix")

    def after_test_fix(self, state: State) -> str:
        status = state["fix"]["trial"]["status"]
        if status == "works":
            return "approve" if self.options.apply else "report"
        retry = status != "not_tested" and state["fix_tries"] < self.limits.fix_tries
        return "write_fix" if retry else "report"

    def _after_answer(self, state: State, submit: str, submitted: str, again: str) -> str:
        """After a model turn: was something submitted, are there tools to run, or must it try again?"""
        message = state["messages"][-1]
        if not isinstance(message, AIMessage):
            return again
        if any(call["name"] == submit for call in message.tool_calls) or _text_submission(message, submit):
            return submitted
        return "tools" if message.tool_calls or message.invalid_tool_calls else again

    def build(self) -> Any:
        """Connect the steps."""
        graph = StateGraph(State)
        steps = (self.prepare, self.investigate, self.tools, self.check_evidence, self.prove, self.search,
                 self.write_fix, self.test_fix, self.approve, self.report, self.notify)  # fmt: skip
        for step in steps:
            graph.add_node(step.__name__, step)  # type: ignore[arg-type]
        graph.add_edge(START, "prepare")
        graph.add_conditional_edges("prepare", self.after_prepare, ["investigate", "search", "report"])
        graph.add_conditional_edges(
            "investigate", self.after_investigate, ["tools", "check_evidence", "investigate", "search", "report"]
        )
        graph.add_conditional_edges("tools", self.after_tools, ["investigate", "write_fix"])
        graph.add_conditional_edges("check_evidence", self.after_check, ["investigate", "prove"])
        graph.add_conditional_edges("prove", self.after_prove, ["investigate", "write_fix", "report"])
        graph.add_conditional_edges(
            "write_fix", self.after_write_fix, ["tools", "test_fix", "write_fix", "report"]
        )
        graph.add_conditional_edges("test_fix", self.after_test_fix, ["write_fix", "approve", "report"])
        graph.add_edge("search", "report")
        graph.add_edge("approve", "report")
        graph.add_edge("report", "notify")
        graph.add_edge("notify", END)
        return graph.compile(checkpointer=InMemorySaver())

    # ------------------------------------------------------------------ helpers

    def say(self, kind: str, text: str, **details: Any) -> None:
        """Tell the listener what is going on, and keep it for the trace file."""
        event = {"kind": kind, "text": text, "at": round(time.monotonic() - self.started, 2), **details}
        self.trace.append(event)
        get_stream_writer()(event)

    async def _prover_job(self, work: Callable[..., Any], *args: Any) -> Any:
        """Test runs take time, so they run in a thread. Each one is reported as it finishes."""
        writer = get_stream_writer()

        def progress(message: str) -> None:
            event = {"kind": "test", "text": message, "at": round(time.monotonic() - self.started, 2)}
            self.trace.append(event)
            writer(event)

        self.prover.progress = progress
        return await asyncio.to_thread(work, *args)

    def _over_budget(self, state: State) -> str:
        usage = Usage.model_validate(state["usage"])
        if usage.cost_usd is not None and usage.cost_usd >= self.limits.cost_usd:
            return f"The cost limit of ${self.limits.cost_usd:.2f} is reached"
        if usage.tool_calls >= self.limits.tool_calls or usage.model_calls >= self.limits.model_calls - 1:
            return "The step limit is reached"
        if time.monotonic() - self.started >= self.limits.seconds:
            return "The time limit is reached"
        return ""

    async def _ask(
        self,
        state: State,
        specs: list[dict[str, Any]],
        extra: Sequence[AnyMessage] = (),
        last_chance: bool = False,
    ) -> State:
        """One model call, with a time limit. Returns the new messages and the updated usage."""
        usage = Usage.model_validate(state["usage"])
        assert self.llm is not None  # noqa: S101
        self.say("thinking", "Waiting for the model")
        try:
            message = await asyncio.wait_for(
                self.llm.bind_tools(specs).ainvoke([*state["messages"], *extra]), self.limits.seconds_per_answer
            )
        except Exception as error:  # whatever the provider throws, the case is still written down
            return self._stop(explain(error))
        usage = usage.add(message)
        if message.text.strip():
            self.say("thought", redact(message.text.strip())[:600])
        update: State = {"messages": [*extra, message], "usage": usage.model_dump()}

        submit = specs[-1]["function"]["name"]
        if message.tool_calls or message.invalid_tool_calls or _text_submission(message, submit):
            only_other_tools = message.tool_calls and submit not in {call["name"] for call in message.tool_calls}
            if last_chance and only_other_tools:
                return {**update, **self._stop("The budget was used up before the model gave an answer.")}
            return update
        nudges = state.get("nudges", 0) + 1
        if last_chance or nudges > 2:
            return {
                **update,
                **self._stop("The model did not give a usable answer. Try another one with --model."),
            }
        update["messages"].append(HumanMessage(prompts.CALL_THE_TOOL.format(tool=submit)))
        return {**update, "nudges": nudges}

    def _stop(self, reason: str, verdict: Verdict = "stopped") -> State:
        if reason:
            self.say("info", reason)
        return {"verdict": verdict, "note": reason}

    def _case(self, state: State) -> Case:
        finding = Finding.model_validate(state["finding"]) if state.get("finding") else None
        commit = None
        if finding and finding.commit:
            try:
                about = self.repo.commit(finding.commit)
                commit = CommitInfo(sha=about.sha, date=about.date, author=about.author, subject=about.subject)
            except RepoError:
                finding.commit = ""
        verdict = state.get("verdict", "stopped")
        return Case(
            id=self.case_id,
            created=datetime.now().astimezone().isoformat(timespec="seconds"),
            question=self.question,
            repo=self.repo.name,
            head=self.repo.resolve("HEAD"),
            model=self.model_name,
            verdict=verdict,
            finding=finding,
            commit=commit if verdict in ("proven", "suspected") else None,
            explained=state.get("explained", True),
            proof=Proof.model_validate(state["proof"]) if state.get("proof") else None,
            bisection=Bisection.model_validate(state["bisection"]) if state.get("bisection") else None,
            test=self.prover.test.command if self.prover.test else "",
            fix=Fix.model_validate(state["fix"]) if state.get("fix") else None,
            usage=Usage.model_validate(state["usage"]) if state.get("usage") else Usage(),
            seconds=round(time.monotonic() - self.started, 1),
            note=" ".join(filter(None, (state.get("note"), state.get("fix_stopped")))),
        )


# ---------------------------------------------------------------------- running it


async def investigate(
    question: str,
    repo: GitRepo,
    llm: BaseChatModel | None,
    *,
    test: TestSpec | None = None,
    suite: TestSpec | None = None,
    options: Options | None = None,
    model_name: str = "",
    listener: Listener | None = None,
    approver: Approver | None = None,
    notifier: Notifier | None = None,
) -> Case:
    """Run one investigation from question to report."""
    options = options or Options()
    if not options.ai and test is None:
        raise RepoError("Without AI, a test is needed: --test COMMAND.")
    listener = listener or (lambda _event: None)
    case_id = datetime.now().strftime("%Y%m%d-%H%M%S-%f")[:-3]
    async with AsyncExitStack() as stack:
        prover = stack.enter_context(Prover(repo, test, suite))
        toolbox = await stack.enter_async_context(Toolbox.open(repo.root))
        sleuth = Sleuth(question, repo, llm, toolbox, prover, options, case_id, model_name, notifier)
        graph = sleuth.build()
        config = {"configurable": {"thread_id": case_id}, "recursion_limit": 250}
        try:
            step: Any = {}
            while True:
                async for event in graph.astream(step, config, stream_mode="custom"):
                    listener(event)
                waiting = (await graph.aget_state(config)).interrupts
                if not waiting:
                    break
                case = Case.model_validate(waiting[0].value)
                step = Command(resume=bool(approver and approver(case)))
            return Case.model_validate((await graph.aget_state(config)).values["case"])
        finally:
            _write_trace(sleuth.trace, options.reports / case_id)


def _write_trace(events: list[Event], home: Path) -> None:
    if home.is_dir():
        lines = [json.dumps(event, ensure_ascii=False, default=str) for event in events]
        (home / "trace.jsonl").write_text("\n".join(lines) + "\n", encoding="utf-8")


def _submission(message: AnyMessage, name: str) -> tuple[ToolCall | None, list[Any], dict[str, Any]]:
    """Split a model turn into the submission, the other calls, and the submitted data."""
    assert isinstance(message, AIMessage)  # noqa: S101
    mine = next((call for call in message.tool_calls if call["name"] == name), None)
    others = [call for call in message.tool_calls if call is not mine] + list(message.invalid_tool_calls)
    return mine, others, dict(mine["args"]) if mine else (_text_submission(message, name) or {})


def _text_submission(message: AIMessage, submit: str) -> dict[str, Any] | None:
    """Some models write their answer as JSON text instead of calling the tool. Accept that too."""
    return parse_text_answer(message.text, {"root_cause", "commit"} if submit == "submit_finding" else {"edits"})


def _reply(call: ToolCall | None, text: str) -> AnyMessage:
    """Answer a submission. One that came as plain text gets a normal message."""
    return ToolMessage(text, tool_call_id=call["id"]) if call else HumanMessage(text)


def _refuse(calls: list[Any], reason: str) -> list[AnyMessage]:
    """Every call needs an answer, or the next request to the model is rejected."""
    return [ToolMessage(reason, tool_call_id=call["id"] or "", status="error") for call in calls]


def _as_list(value: Any) -> list[Any]:
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError:
            return []
    return value if isinstance(value, list) else [value] if value else []


def _first_error(error: ValidationError) -> str:
    first = error.errors()[0]
    return f"{'.'.join(map(str, first['loc']))}: {first['msg']}"
