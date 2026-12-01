"""Engines: what drives the agent.

- `api` (the default): this process calls a model's API with a key (agent/runner.py).
- `claude-cli`, `codex-cli`: the user's own, unmodified official CLI, run headless on their own
  machine or runner, signed in however they signed it in, acting only through issue-to-pr's
  tools (runner.py). The sandbox, the verdict and the record stay with issue-to-pr.
"""

from .billing import Billing
from .billing import decide as decide_billing
from .config import BILLINGS, CLI_ENGINES, ENGINES, EngineConfig
from .errors import EngineError, EngineFailure
from .runner import CliEngine

__all__ = ["BILLINGS", "CLI_ENGINES", "ENGINES", "Billing", "CliEngine", "EngineConfig", "EngineError",
           "EngineFailure", "decide_billing"]
