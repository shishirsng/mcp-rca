"""Settings from the environment and from a .env file.

The .env file of the repository under investigation is never used. Otherwise an
unknown repository could decide where your reports are mailed to.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import dotenv_values

PROJECT = Path(__file__).resolve().parents[2]
PREFIXES = ("OPENROUTER_", "MAIL_", "REPOSLEUTH_")

DEFAULT_MODEL = "openrouter/auto"  # paid; "openrouter/free" picks a free model
DEFAULT_MAX_COST = 1.0


class SettingsError(Exception):
    """Something is missing or wrong in the settings. The message says what to do."""


@dataclass
class Settings:
    values: dict[str, str] = field(default_factory=dict)
    source: Path | None = None

    def get(self, name: str, default: str = "") -> str:
        return self.values.get(name, "").strip() or default

    def flag(self, name: str) -> bool:
        return self.get(name).lower() in ("1", "true", "yes", "on")

    @property
    def api_key(self) -> str:
        key = self.get("OPENROUTER_API_KEY")
        if not key:
            raise SettingsError(
                "OPENROUTER_API_KEY is not set. Create a key at https://openrouter.ai/keys and put it in "
                f"{self.source or PROJECT / '.env'} as OPENROUTER_API_KEY=..."
            )
        return key

    @property
    def model(self) -> str:
        return full_model_name(self.get("OPENROUTER_MODEL", DEFAULT_MODEL))

    @property
    def max_cost(self) -> float:
        try:
            return float(self.get("REPOSLEUTH_MAX_COST_USD", str(DEFAULT_MAX_COST)))
        except ValueError:
            raise SettingsError("REPOSLEUTH_MAX_COST_USD must be a number, such as 0.50.") from None


def full_model_name(name: str) -> str:
    """Accept the short names that earlier versions used."""
    return {
        "openrouter": DEFAULT_MODEL,
        "auto": DEFAULT_MODEL,
        "default": DEFAULT_MODEL,
        "free": "openrouter/free",
    }.get(name.strip(), name.strip())


def load_settings(repo: Path | None = None) -> Settings:
    """Read the first .env that is safe to use, then let real environment variables win."""
    candidates = [Path.cwd() / ".env", PROJECT / ".env", Path.home() / ".reposleuth" / ".env"]
    values: dict[str, str] = {}
    source = None
    for path in candidates:
        if not path.is_file() or (repo and path.resolve().is_relative_to(repo) and repo != PROJECT):
            continue
        found = {k: v for k, v in dotenv_values(path).items() if v and k.startswith(PREFIXES)}
        if found:
            values, source = found, path
            break
    values |= {k: v for k, v in os.environ.items() if k.startswith(PREFIXES) and v.strip()}
    return Settings(values, source)
