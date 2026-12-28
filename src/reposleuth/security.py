"""What RepoSleuth may read, and what must never reach a model or an email.

There are two separate protections:

1. ``is_private_path`` decides which files are off limits (.git, .env, keys).
2. ``redact`` blanks out well-known credential formats everywhere else, because
   people commit tokens by accident and old commits keep them forever.
"""

from __future__ import annotations

import re
from fnmatch import fnmatchcase

PRIVATE_DIRS = (".git", ".ssh", ".aws", ".gnupg", ".azure", ".kube")

PRIVATE_FILES = (
    ".env",
    ".env.*",
    "*.env",
    "*.pem",
    "*.key",
    "*.p12",
    "*.pfx",
    "*.jks",
    "*.keystore",
    "*.kdbx",
    "*.ppk",
    "id_rsa*",
    "id_dsa*",
    "id_ecdsa*",
    "id_ed25519*",
    ".netrc",
    "_netrc",
    ".npmrc",
    ".pypirc",
    ".git-credentials",
    ".htpasswd",
    "credentials.json",
    "client_secret*.json",
    "service-account*.json",
    "secrets.json",
    "secrets.yml",
    "secrets.yaml",
    "secrets.toml",
    "*.tfstate",
    "*.tfstate.*",
)

# Templates hold variable names, not values, and are useful evidence.
PUBLIC_EXCEPTIONS = (".env.example", ".env.sample", ".env.template", ".env.dist")


def is_private_path(path: str) -> bool:
    """True if a file must not be shown, whatever its content.

    Windows ignores case and trailing dots or spaces in file names, so ``.ENV.``
    opens ``.env`` there. The comparison ignores them on every system.
    """
    parts = [p.strip().rstrip(". ").lower() for p in re.split(r"[\\/]+", path) if p.strip(" .")]
    if not parts:
        return False
    if any(part in PRIVATE_DIRS for part in parts):
        return True
    name = parts[-1]
    if name in PUBLIC_EXCEPTIONS:
        return False
    return any(fnmatchcase(name, pattern) for pattern in PRIVATE_FILES)


def private_pathspecs() -> list[str]:
    """Git pathspecs that keep private files out of diffs."""
    specs = [f":(exclude,top,glob,icase)**/{pattern}" for pattern in PRIVATE_FILES]
    specs += [f":(exclude,top,glob,icase)**/{folder}/**" for folder in PRIVATE_DIRS if folder != ".git"]
    return specs


REDACTED = "[REDACTED]"

_TOKENS = re.compile(
    r"""
    (?<![A-Za-z0-9])(?:
        sk-(?=[A-Za-z0-9_-]*\d)[A-Za-z0-9_-]{20,}      # OpenAI, OpenRouter, Anthropic
      | gh[pousr]_[A-Za-z0-9]{36,}                     # GitHub
      | github_pat_[A-Za-z0-9_]{22,}
      | glpat-[A-Za-z0-9_-]{20,}                       # GitLab
      | xox[abeprs]-[A-Za-z0-9-]{10,}                  # Slack
      | (?:AKIA|ASIA)[0-9A-Z]{16}                      # AWS access key id
      | AIza[0-9A-Za-z_-]{35}                          # Google
      | hf_[A-Za-z0-9]{30,}                            # Hugging Face
      | npm_[A-Za-z0-9]{36}
      | pypi-[A-Za-z0-9_-]{50,}
      | [rs]k_live_[A-Za-z0-9]{20,}                    # Stripe
    )
    """,
    re.VERBOSE,
)
_PRIVATE_KEY = re.compile(
    r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?(?:-----END [A-Z ]*PRIVATE KEY-----|\Z)", re.DOTALL
)
_URL_LOGIN = re.compile(r"(?P<scheme>\b[a-z][a-z0-9+.-]*://)[^\s/:@'\"]+:[^\s/@'\"]+@", re.IGNORECASE)


def redact(text: str) -> str:
    """Replace credentials in well-known formats with ``[REDACTED]``."""
    text = _PRIVATE_KEY.sub(REDACTED, text)
    text = _TOKENS.sub(REDACTED, text)
    return _URL_LOGIN.sub(rf"\g<scheme>{REDACTED}@", text)
