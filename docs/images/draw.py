"""Draws the two pictures in the README, each in a light and a dark version.

    python docs/images/draw.py

Run it again when the graph in ``src/reposleuth/agent.py`` changes. A test compares STEPS and ARROWS with the
real graph, so a picture that is out of date does not go unnoticed. Chrome, Chromium or Edge must be installed.
"""

from __future__ import annotations

import html
import os
import shutil
import subprocess
import tempfile
from dataclasses import dataclass
from itertools import pairwise
from pathlib import Path

HERE = Path(__file__).parent
SANS = "Inter, 'Segoe UI', Helvetica, Arial, sans-serif"
MONO = "'JetBrains Mono', Consolas, 'DejaVu Sans Mono', monospace"

LIGHT = {
    "page": "#ffffff", "panel": "#f5f7f9", "edge": "#d5dbe3", "ink": "#14181f", "soft": "#4a5361", "line": "#5b6572",
    "AI": "#6a3bd1", "CODE": "#0a6a62", "YOU": "#a04a00", "BACK": "#b4232a", "on tag": "#ffffff",
    "AI tint": "#f3eefd", "CODE tint": "#e7f4f1", "YOU tint": "#fdf0e3", "BACK tint": "#fcebea",
}  # fmt: skip
DARK = {
    "page": "#0d1117", "panel": "#151b23", "edge": "#343c47", "ink": "#f0f3f6", "soft": "#aeb8c4", "line": "#93a0af",
    "AI": "#b89bff", "CODE": "#58cfc1", "YOU": "#f5ab66", "BACK": "#ff8d86", "on tag": "#0d1117",
    "AI tint": "#231b3b", "CODE tint": "#0f2d2a", "YOU tint": "#35210e", "BACK tint": "#3a1a1b",
}  # fmt: skip

Point = tuple[float, float]


# ---------------------------------------------------------------------- the architecture, as data


@dataclass(frozen=True)
class Box:
    x: int
    y: int
    w: int
    h: int
    who: str = ""  # AI, CODE or YOU
    text: tuple[str, ...] = ()

    def top(self, dx: float = 0) -> Point:
        return self.x + self.w / 2 + dx, self.y

    def bottom(self, dx: float = 0) -> Point:
        return self.x + self.w / 2 + dx, self.y + self.h

    def left(self, dy: float) -> Point:
        return self.x, self.y + dy

    def right(self, dy: float) -> Point:
        return self.x + self.w, self.y + dy


STEPS = {
    "prepare": Box(312, 204, 344, 92, "CODE", ("Does your test fail today?", "If it passes, the run ends here.")),
    "investigate": Box(312, 346, 344, 92, "AI", ("Reads the code and its history,", "then names one commit.")),
    "check_evidence": Box(312, 488, 344, 92, "CODE", ("Do the commit, the files and", "the quotes really exist?")),
    "prove": Box(312, 630, 344, 92, "CODE", ("Does your test pass just before", "that commit and fail after it?")),
    "write_fix": Box(312, 772, 344, 92, "AI", ("Writes the smallest change", "that undoes the fault.")),
    "test_fix": Box(312, 914, 344, 92, "CODE", ("Does your test pass with it? Do", "all other tests still pass?")),
    "approve": Box(312, 1056, 344, 92, "YOU", ("The graph waits. Only your yes", "puts it into your files.")),
    "report": Box(312, 1186, 344, 70, "CODE", ("Saves the case and the patch.",)),
    "notify": Box(312, 1284, 344, 70, "CODE", ("Sends you the email.",)),
    "search": Box(
        40, 332, 194, 118, "CODE", ("Halves the history", "with your test until", "one commit is left.")
    ),
    "tools": Box(702, 346, 158, 92, "CODE", ("Runs the calls,", "all at once.")),
}
OUTSIDE = {
    "MCP server": Box(920, 204, 200, 262),
    "Your repository": Box(920, 510, 200, 70, text=("is only read",)),
    "A separate copy": Box(
        920, 630, 200, 114, text=("Tests run here, on", "old and new versions.", "Deleted at the end.")
    ),
    "You": Box(920, 1067, 200, 70, text=("yes or no",)),
    "reports folder": Box(920, 1186, 200, 70, text=("web page, text, patch",)),
    "Your inbox": Box(920, 1284, 200, 70, text=("only if you ask for it",)),
}
TOOLS = (
    "repo_overview", "list_files", "search_code", "read_file", "git_blame", "git_log", "git_show", "git_diff",
    "search_history",
)  # fmt: skip


@dataclass(frozen=True)
class Arrow:
    source: str
    target: str
    points: tuple[Point, ...]
    label: str = ""
    label_at: tuple[float, float, str] = (0, 0, "start")  # x, y, and which end of the text is there
    back: bool = False  # sent back with the reason
    dashed: bool = False
    both: bool = False  # there and back again


def _down(source: str, target: str, label: str = "") -> Arrow:
    dx = 66 if (target, source) in _BACK else 0
    start, end = STEPS[source].bottom(dx), STEPS[target].top(dx)
    return Arrow(source, target, (start, end), label, (start[0] + 13, (start[1] + end[1]) / 2 + 5, "start"))


def _up(source: str, target: str, label: str) -> Arrow:
    start, end = STEPS[source].top(-66), STEPS[target].bottom(-66)
    return Arrow(
        source, target, (start, end), label, (start[0] - 13, (start[1] + end[1]) / 2 + 6, "end"), back=True
    )


_BACK = {("check_evidence", "investigate"), ("test_fix", "write_fix")}  # share the gap with an arrow down
_S = STEPS
_EXIT = 262  # where the line of the early exits runs down to "report"
ARROWS = [
    _down("prepare", "investigate", "it fails"),
    _down("investigate", "check_evidence", "a commit"),
    _down("check_evidence", "prove", "real"),
    _down("prove", "write_fix", "proven"),
    _down("write_fix", "test_fix", "the change"),
    _down("test_fix", "approve", "it works"),
    _down("approve", "report"),
    _down("report", "notify"),
    _up("check_evidence", "investigate", "made up"),
    _up("test_fix", "write_fix", "still fails"),
    Arrow("prove", "investigate", (_S["prove"].left(28), (284, 658), (284, 414), _S["investigate"].left(68)),
          "wrong commit", (272, 520, "end"), back=True),
    Arrow("prepare", "search", (_S["prepare"].left(68), (137, 272), _S["search"].top()), "--no-ai", (226, 262, "middle"),
          dashed=True),
    Arrow("investigate", "search", (_S["investigate"].left(30), _S["search"].right(44)), "AI down", (273, 366, "middle"),
          dashed=True),
    Arrow("search", "report", (_S["search"].bottom(-65), (72, 1221), _S["report"].left(35))),
    Arrow("prove", "report", (_S["prove"].left(68), (_EXIT, 698), (_EXIT, 1221)), "without --fix", (250, 740, "end")),
    Arrow("test_fix", "report", (_S["test_fix"].left(46), (_EXIT, 960), (_EXIT, 1221)), "without --apply",
          (250, 1002, "end")),
    Arrow("investigate", "tools", (_S["investigate"].right(46), _S["tools"].left(46)), both=True),
    Arrow("tools", "investigate", ()),  # the same line in the other direction
    Arrow("write_fix", "tools", (_S["write_fix"].right(46), (781, 818), _S["tools"].bottom()), both=True),
    Arrow("tools", "write_fix", ()),
]  # fmt: skip
LINKS = [
    ((_S["tools"].right(46), OUTSIDE["MCP server"].left(188)), True),
    ((OUTSIDE["MCP server"].bottom(), OUTSIDE["Your repository"].top()), False),
    ((_S["prove"].right(46), OUTSIDE["A separate copy"].left(46)), False),
    ((_S["test_fix"].right(46), (1020, 960), OUTSIDE["A separate copy"].bottom()), False),
    ((_S["approve"].right(46), OUTSIDE["You"].left(35)), True),
    ((_S["report"].right(35), OUTSIDE["reports folder"].left(35)), False),
    ((_S["notify"].right(35), OUTSIDE["Your inbox"].left(35)), False),
]


# ---------------------------------------------------------------------- drawing


class Canvas:
    def __init__(self, width: int, height: int, colors: dict[str, str], description: str) -> None:
        self.width, self.height, self.colors = width, height, colors
        heads = "".join(
            f'<marker id="{name}" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" '
            f'orient="auto-start-reverse"><path d="M0 .6 10 5 0 9.4z" fill="{colors[name]}"/></marker>'
            for name in ("line", "BACK")
        )
        self.parts = [
            f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {width} {height}" width="{width}" '
            f'height="{height}" role="img" aria-label="{html.escape(description)}"><defs>{heads}</defs>',
            f'<rect width="{width}" height="{height}" fill="{colors["page"]}"/>',
        ]

    def text(self, x: float, y: float, text: str, size: float = 18, color: str = "ink", weight: int = 400,
             font: str = SANS, anchor: str = "start") -> None:  # fmt: skip
        self.parts.append(
            f'<text x="{x:g}" y="{y:g}" font-family="{font}" font-size="{size:g}" font-weight="{weight}" '
            f'fill="{self.colors[color]}" text-anchor="{anchor}" style="font-variant-ligatures:none">'
            f"{html.escape(text)}</text>"
        )

    def box(self, x: float, y: float, w: float, h: float, fill: str, edge: str = "", radius: float = 12) -> None:
        outline = f' stroke="{self.colors[edge]}" stroke-width="1.7"' if edge else ""
        self.parts.append(
            f'<rect x="{x:g}" y="{y:g}" width="{w:g}" height="{h:g}" rx="{radius:g}" '
            f'fill="{self.colors[fill]}"{outline}/>'
        )

    def tag(self, right: float, y: float, who: str, size: float = 14) -> float:
        """A small label that says who does the step. Returns its width."""
        width = {"AI": 38, "CODE": 60, "YOU": 50}[who] * size / 14
        self.box(right - width, y, width, size + 10, who, radius=(size + 10) / 2)
        self.text(right - width / 2, y + size + 2.5, who, size, "on tag", 700, anchor="middle")
        return width

    def line(self, points: tuple[Point, ...], color: str = "line", both: bool = False, dashed: bool = False,
             head: bool = True, corner: float = 12) -> None:  # fmt: skip
        """Straight pieces with rounded corners, and an arrow head at the end."""
        path = f"M{points[0][0]:g} {points[0][1]:g}"
        for before, here, after in zip(points, points[1:], points[2:], strict=False):
            (ax, ay), (bx, by) = _toward(here, before, corner), _toward(here, after, corner)
            path += f" L{ax:g} {ay:g} Q{here[0]:g} {here[1]:g} {bx:g} {by:g}"
        path += f" L{points[-1][0]:g} {points[-1][1]:g}"
        extra = ' stroke-dasharray="6 5"' if dashed else ""
        extra += f' marker-start="url(#{color})"' if both else ""
        extra += f' marker-end="url(#{color})"' if head else ""
        self.parts.append(f'<path d="{path}" fill="none" stroke="{self.colors[color]}" stroke-width="2"{extra}/>')

    def svg(self) -> str:
        return "\n".join([*self.parts, "</svg>"])


def _toward(start: Point, end: Point, distance: float) -> Point:
    dx, dy = end[0] - start[0], end[1] - start[1]
    length = abs(dx) + abs(dy)
    return start[0] + dx / length * distance, start[1] + dy / length * distance


def architecture(colors: dict[str, str]) -> str:
    c = Canvas(1136, 1400, colors, "The 11 steps of the LangGraph agent and what they are connected to")

    x = 36.0
    for who, word, width in (("AI", "proposes", 104), ("CODE", "checks", 78), ("YOU", "decide", 78)):
        x += c.tag(x + {"AI": 38, "CODE": 60, "YOU": 50}[who] * 19 / 14, 30, who, 19) + 11
        c.text(x, 53, word, 23, weight=650)
        x += width + 32
    c.line(((x + 6, 45), (x + 50, 45)), "BACK")
    c.text(x + 62, 53, "sent back with the reason", 23, weight=650)

    c.box(312, 88, 344, 64, "page", "edge")
    c.text(484, 115, "Your question", 18, weight=650, anchor="middle")
    c.text(484, 138, "and, if you have one, a failing test", 17, "soft", anchor="middle")

    c.box(16, 178, 864, 1198, "panel", "edge", 18)
    c.text(40, 216, "LangGraph agent", 21, weight=700)
    c.text(40, 240, "11 steps, one shared state", 16, "soft")
    c.line(((484, 152), STEPS["prepare"].top()))

    for arrow in ARROWS:
        if arrow.points:
            joins = arrow.points[-1][0] == _EXIT  # runs into a line that already ends in an arrow head
            c.line(arrow.points, "BACK" if arrow.back else "line", arrow.both, arrow.dashed, head=not joins)
        if arrow.label:
            font, weight = (MONO, 500) if arrow.label.startswith("--") else (SANS, 600 if arrow.back else 500)
            x, y, anchor = arrow.label_at
            c.text(x, y, arrow.label, 16, "BACK" if arrow.back else "soft", weight, font, anchor)
    for n, words in enumerate(("The test has found", "the right one. The AI", "must now explain it.")):
        c.text(272, 542 + 21 * n, words, 15.5, "soft", anchor="end")
    for n, words in enumerate(("A step that cannot go on", "also ends in the report,", "with the reason.")):
        c.text(40, 1290 + 21 * n, words, 15.5, "soft")

    for points, both in LINKS:
        if points == LINKS[2][0]:  # passes under the line between "tools" and "write_fix"
            (x0, y0), (x1, y1) = points
            c.line(((x0, y0), (769, y0)), head=False)
            c.line(((793, y1), (x1, y1)))
        else:
            c.line(points, both=both)
    c.text(1033, 494, "reads", 16, "soft", 500)

    for name, step in STEPS.items():
        c.box(step.x, step.y, step.w, step.h, f"{step.who} tint", step.who)
        c.text(step.x + 18, step.y + 31, name, 20, weight=700, font=MONO)
        c.tag(step.x + step.w - 13, step.y + 13, step.who)
        for n, words in enumerate(step.text):
            c.text(step.x + 18, step.y + 57 + 23 * n, words, 18 if step.w > 200 else 17, "soft")
    for name, place in OUTSIDE.items():
        c.box(place.x, place.y, place.w, place.h, "page", "edge")
        c.text(place.x + 16, place.y + 30, name, 18, weight=650)
        for n, words in enumerate(place.text):
            c.text(place.x + 16, place.y + 54 + 22 * n, words, 16.5, "soft")
    server = OUTSIDE["MCP server"]
    c.text(server.x + 16, server.y + 53, f"{len(TOOLS)} tools that only read", 16, "soft")
    for n, tool in enumerate(TOOLS):
        c.text(server.x + 16, server.y + 81 + 20.5 * n, tool, 15, font=MONO)
    return c.svg()


# The history of the demo repository "secret-rename", and what its test says at each commit.
HISTORY = [
    ("6e2a032", "Mention the API layer in the README", False),
    ("c36db93", "Log failed logins", False),
    ("9277244", "Refactor order listing for speed", False),
    ("0a81688", "SECURITY: overhaul token validation", False),
    ("35ff5e9", "Rename settings to match the deployment guide", False),
    ("46624ad", "Describe how to run the tests", True),
    ("8d9a0ef", "Add logging setup", True),
    ("18f72b5", "Add smoke tests", True),
    ("3b0d211", "Add the web layer", True),
]
NOTES = {
    "6e2a032": ("Today", "Users get a 401 after login."),
    "0a81688": ("Looks guilty, but is not", "It was already broken here."),
    "35ff5e9": ("This commit broke it", "Before it, the test passes."),
}


def problem(colors: dict[str, str]) -> str:
    c = Canvas(
        1136, 588, colors, "Nine commits. The test fails from the fifth newest on, so that commit broke the login"
    )
    top, row = 104, 52
    c.text(36, 50, "The login is broken today. Which commit did it?", 25, weight=700)
    c.text(36, 88, "What the history says, newest first", 16, "soft", 500)
    c.text(648, 88, "What your test says", 16, "soft", 500)
    ends = next(n for n, ((*_, a), (*_, b)) in enumerate(pairwise(HISTORY)) if a != b)  # the test changes here
    for n, (sha, subject, passes) in enumerate(HISTORY):
        y = top + row * n
        guilty = n == ends
        if guilty:
            c.box(16, y, 1104, row, "BACK tint", "BACK", 10)
        elif n and n != ends + 1:
            c.parts.append(f'<path d="M36 {y}H1100" stroke="{colors["edge"]}" stroke-width="1.2"/>')
        c.text(36, y + 33, sha, 16.5, "soft", font=MONO)
        c.text(132, y + 33, subject, 18.5, weight=700 if guilty else 400)
        _mark(c, 662, y + row / 2, passes)
        c.text(684, y + 33, "passes" if passes else "fails", 18, "CODE" if passes else "BACK", 600)
        if sha in NOTES:
            title, more = NOTES[sha]
            c.text(792, y + 23, title, 17, "BACK" if guilty else "ink", 700)
            c.text(792, y + 43, more, 15.5, "soft")
    return c.svg()


def _mark(c: Canvas, x: float, y: float, passes: bool) -> None:
    """A tick or a cross in a circle, so that nothing depends on the color alone."""
    shape = "M-4.6 .4 -1.4 3.6 4.8 -3.6" if passes else "M-3.8 -3.8 3.8 3.8M3.8 -3.8 -3.8 3.8"
    c.parts.append(
        f'<g transform="translate({x:g} {y:g})"><circle r="11" fill="{c.colors["CODE" if passes else "BACK"]}"/>'
        f'<path d="{shape}" fill="none" stroke="{c.colors["on tag"]}" stroke-width="2.4" stroke-linecap="round" '
        'stroke-linejoin="round"/></g>'
    )


# ---------------------------------------------------------------------- from SVG to PNG


def _browser() -> str:
    names = ("google-chrome", "chromium", "chromium-browser", "chrome", "msedge", "microsoft-edge")
    folders = [os.environ.get(name, "") for name in ("PROGRAMFILES", "PROGRAMFILES(X86)", "LOCALAPPDATA")]
    places = [Path(folder) / program for folder in folders if folder
              for program in ("Google/Chrome/Application/chrome.exe", "Microsoft/Edge/Application/msedge.exe")]  # fmt: skip
    places.append(Path("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"))
    found = [os.environ.get("CHROME", ""), *map(shutil.which, names), *(str(p) for p in places if p.is_file())]
    if program := next(filter(None, found), None):
        return program
    raise SystemExit("Install Chrome, Chromium or Edge, or name one in the environment variable CHROME.")


def save(name: str, svg: str) -> None:
    """Let a browser turn the drawing into a PNG with two pixels per unit, so that it stays sharp."""
    size = svg.split('viewBox="0 0 ')[1].split('"')[0].replace(" ", ",")
    with tempfile.TemporaryDirectory() as folder:
        page = Path(folder) / "page.html"
        page.write_text(f'<meta charset="utf-8"><body style="margin:0">{svg}', encoding="utf-8")
        options = ["--headless", "--disable-gpu", "--hide-scrollbars", "--force-device-scale-factor=2"]
        options += [f"--user-data-dir={folder}/profile", f"--window-size={size}", f"--screenshot={HERE / name}"]
        if hasattr(os, "geteuid") and os.geteuid() == 0:
            options.append("--no-sandbox")  # Chrome refuses to start for root otherwise
        subprocess.run([_browser(), *options, page.as_uri()], check=True, capture_output=True, timeout=120)
    print(f"docs/images/{name}")


if __name__ == "__main__":
    for title, draw in (("architecture", architecture), ("problem", problem)):
        save(f"{title}.png", draw(LIGHT))
        save(f"{title}-dark.png", draw(DARK))
