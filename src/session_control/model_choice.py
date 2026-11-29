"""Which model a launched session uses: saved per-provider defaults and one-off choices.

Precedence at launch is the model chosen for that launch, then the saved default for the
provider, then whatever the CLI (or the session being resumed) would use on its own.
"""

from __future__ import annotations

import json
import logging
import os
import re
import shlex
import tempfile
from pathlib import Path

from session_control.handoff import HANDOFF_TARGETS
from session_control.models import SessionRecord

logger = logging.getLogger(__name__)

# Providers with a CLI that takes --model. Web chats have nothing to launch.
MODEL_PROVIDERS = tuple(HANDOFF_TARGETS)
# A launch-time choice that skips the saved default.
NATIVE = "native"
# Model ids and display names, e.g. "opus", "claude-opus-5-5[1m]", "owner/package",
# "Gemini 3.8 Flash (High)". A leading dash is refused so a value is never read as a flag.
_MODEL_PATTERN = re.compile(r"[A-Za-z0-9][A-Za-z0-9 ._:/@()\[\]+-]{0,127}")
# Aliases Claude Code accepts for the latest model of each family.
_ALIASES = {"claude": ("fable", "opus", "sonnet", "haiku")}
# The argument a resume command starts its session selection with; --model goes before it.
_RESUME_MARKERS = ("--resume", "--fork", "--conversation")


class ModelError(ValueError):
    """The model name or provider cannot be used."""


def normalize_model(value: str | None) -> str:
    model = (value or "").strip()
    if model and not _MODEL_PATTERN.fullmatch(model):
        raise ModelError(
            "Model names use letters, digits, spaces and . _ : / @ ( ) [ ] + - "
            "(128 characters at most, starting with a letter or digit)."
        )
    return model


class ModelDefaults:
    """Per-provider default models, kept in one owner-only JSON file."""

    def __init__(self, path: Path):
        self.path = path

    def load(self) -> dict[str, str]:
        """Saved defaults; an unreadable file means none, so launching still works."""
        try:
            return self._read()
        except ModelError as exc:
            logger.warning("ignoring model defaults: %s", exc)
            return {}

    def get(self, provider: str) -> str:
        return self.load().get(provider, "")

    def update(self, changes: dict[str, str]) -> dict[str, str]:
        """Set each provider's default, or clear it when the new value is empty."""
        unknown = sorted(set(changes) - set(MODEL_PROVIDERS))
        if unknown:
            raise ModelError(f"No model setting for: {', '.join(unknown)}.")
        cleaned = {provider: normalize_model(value) for provider, value in changes.items()}
        if NATIVE in cleaned.values():
            cleaned = {p: "" if v == NATIVE else v for p, v in cleaned.items()}
        # Read strictly: saving over a file that cannot be parsed would discard it.
        merged = {**self._read(), **cleaned}
        defaults = {provider: model for provider, model in merged.items() if model}
        self._write(defaults)
        logger.info("model defaults saved for %d provider(s)", len(defaults))
        return defaults

    def _read(self) -> dict[str, str]:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return {}
        except (OSError, ValueError) as exc:
            raise ModelError(f"Cannot read {self.path.name}: {type(exc).__name__}.") from exc
        if not isinstance(data, dict):
            raise ModelError(f"{self.path.name} does not hold a JSON object.")
        defaults: dict[str, str] = {}
        for provider, value in data.items():
            if provider in MODEL_PROVIDERS and isinstance(value, str):
                model = normalize_model(value)
                if model:
                    defaults[provider] = model
        return defaults

    def _write(self, defaults: dict[str, str]) -> None:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            # mkstemp creates the file 0600; the rename makes the save atomic.
            fd, temporary = tempfile.mkstemp(dir=self.path.parent, prefix=".model-defaults-")
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump(defaults, handle, indent=2, sort_keys=True)
                handle.write("\n")
            os.replace(temporary, self.path)
        except OSError as exc:
            raise ModelError(f"Cannot save {self.path.name}: {exc}") from exc


def resolve_model(choice: str | None, default: str) -> str:
    """The model to pass for a launch, or "" to pass none."""
    model = normalize_model(choice)
    if model == NATIVE:
        return ""
    return model or default


def resume_model(session: SessionRecord, choice: str | None, defaults: dict[str, str]) -> str:
    """The model override for resuming ``session``, or "" to resume it unchanged."""
    if session.provider not in MODEL_PROVIDERS:
        return ""
    # A session served by a local backend cannot run a provider's cloud default.
    local = bool(session.metadata.get("local_backend"))
    return resolve_model(choice, "" if local else defaults.get(session.provider, ""))


def with_model(command: str, workspace: str, model: str) -> str:
    """Return a scanner-built resume command that runs on ``model``."""
    if not model or not command:
        return command
    prefix = f"cd {shlex.quote(workspace)} && " if workspace else ""
    args = shlex.split(command.removeprefix(prefix))
    if "--model" in args[:-1]:
        args[args.index("--model") + 1] = model
    else:
        if args[0] in ("codex", "codex-profile"):
            position = args.index("resume") + 1
        else:
            position = next(
                (i for i, arg in enumerate(args) if arg.split("=")[0] in _RESUME_MARKERS),
                len(args),
            )
        args[position:position] = ["--model", model]
    return prefix + " ".join(shlex.quote(part) for part in args)


def model_suggestions(
    sessions: tuple[SessionRecord, ...], defaults: dict[str, str]
) -> dict[str, tuple[str, ...]]:
    """Models to offer per provider: the default, aliases and those seen in sessions."""
    found: dict[str, list[str]] = {}
    for provider in MODEL_PROVIDERS:
        found[provider] = [defaults.get(provider, ""), *_ALIASES.get(provider, ())]
    seen: dict[str, set[str]] = {}
    for item in sessions:
        # Continue records a display title rather than the slug its --model flag takes.
        if item.provider not in found or item.provider == "continue":
            continue
        if item.is_subagent or item.metadata.get("local_backend"):
            continue
        model = str(item.metadata.get("model") or "")
        if _MODEL_PATTERN.fullmatch(model):
            seen.setdefault(item.provider, set()).add(model)
    return {
        provider: tuple(dict.fromkeys(m for m in [*values, *sorted(seen.get(provider, ()))] if m))
        for provider, values in found.items()
    }
