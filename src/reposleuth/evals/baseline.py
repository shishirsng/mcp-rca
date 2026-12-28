"""A baseline without AI: search the commits for the words of the question.

It answers "is the agent better than a plain text search?" and costs nothing.
Commits are ranked with BM25, the formula behind most search engines.
"""

from __future__ import annotations

import math
import re
from collections import Counter

from reposleuth.gitrepo import SAFE_DIFF, GitRepo

NEWEST = 3000  # how many commits to look at


def _words(text: str) -> list[str]:
    """Split code and prose alike: 'getUserName' and 'get_user_name' both give get, user, name."""
    text = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", text)
    return [word for word in re.findall(r"[a-z]+", text.lower()) if len(word) > 2]


def rank_commits(repo: GitRepo, question: str, top: int = 5) -> list[str]:
    """The commits whose message and changed lines fit the question best."""
    log = repo.git("log", "--no-merges", f"--max-count={NEWEST}", "-p", "--unified=0", *SAFE_DIFF,
                   "--format=%x01%H%n%B", "HEAD", "--", ".", ":(exclude)docs", timeout=300)  # fmt: skip
    commits: list[str] = []
    counts: list[Counter[str]] = []
    for block in log.split("\x01")[1:]:
        sha, _, text = block.partition("\n")
        kept = [line for line in text.split("\n") if not line.startswith(("diff ", "index ", "@@", "+++", "---"))]
        commits.append(sha)
        counts.append(Counter(_words("\n".join(kept)[:200_000])))
    if not commits:
        return []

    total = len(commits)
    lengths = [sum(count.values()) or 1 for count in counts]
    average = sum(lengths) / total
    scores = [0.0] * total
    for word in set(_words(question)):
        having = sum(1 for count in counts if word in count)
        if not having:
            continue
        weight = math.log(1 + (total - having + 0.5) / (having + 0.5))
        for i, count in enumerate(counts):
            if n := count[word]:
                scores[i] += weight * n * 2.5 / (n + 1.5 * (0.25 + 0.75 * lengths[i] / average))
    best = sorted(range(total), key=lambda i: -scores[i])[:top]
    return [commits[i] for i in best if scores[i] > 0]
