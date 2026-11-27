"""Errors in words: one sentence for a person, and the technical line kept beside it."""

from __future__ import annotations

import subprocess

from .llm import LLMError, ScriptExhausted
from .sandbox.docker import SandboxError


def root_cause(exc: BaseException) -> BaseException:
    """The first real error inside the exception groups the MCP client's task groups raise."""
    while isinstance(exc, BaseExceptionGroup) and exc.exceptions:
        exc = exc.exceptions[0]
    return exc


def friendly_error(exc: BaseException) -> str:
    """One sentence for a person, instead of a traceback."""
    exc = root_cause(exc)
    text = str(exc).strip().splitlines()[0] if str(exc).strip() else ""
    if isinstance(exc, ScriptExhausted):
        return "The scripted stand-in ran out of steps. It only knows the demo issue's fix, so it could not go on."
    if isinstance(exc, SandboxError):
        return f"The sandbox failed: {text[:300]}"
    if isinstance(exc, LLMError):
        return f"The model provider returned an error: {text[:300]}"
    if isinstance(exc, subprocess.CalledProcessError | FileNotFoundError):
        return f"A command needed to prepare the repository failed: {text[:300]}"
    name = type(exc).__name__
    if "auth" in name.lower() or "permission" in name.lower():
        return "The model provider rejected the key. Check the key in the environment and restart the server."
    if "notfound" in name.lower():
        return f"The model provider did not recognise the request, often a model id it does not offer: {text[:200]}"
    return f"The run stopped on an unexpected error ({name}). The trajectory has the steps up to that point."


def technical(exc: BaseException) -> str:
    """The root cause as "Type: message", for the run's stored detail."""
    cause = root_cause(exc)
    return f"{type(cause).__name__}: {cause}"[:2000]
