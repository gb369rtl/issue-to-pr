"""GitHub App authentication: a short JWT for the App, then a scoped installation token."""

from __future__ import annotations

import hashlib
import hmac
import os
import time
from dataclasses import dataclass
from pathlib import Path

import jwt

# The least the runner needs: read and push code, open pull requests, comment
# and edit labels on issues. Deliberately no "workflows" permission, so a pull
# request from the agent can never add or change a CI workflow.
RUN_PERMISSIONS = {"contents": "write", "pull_requests": "write", "issues": "write", "metadata": "read"}


def verify_signature(secret: str, body: bytes, header: str | None) -> bool:
    """Check X-Hub-Signature-256 in constant time."""
    if not header or not header.startswith("sha256="):
        return False
    expected = "sha256=" + hmac.new(secret.encode("utf-8"), body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, header)


@dataclass(frozen=True)
class AppCredentials:
    app_id: str
    private_key: str
    webhook_secret: str

    @classmethod
    def from_env(cls) -> AppCredentials:
        """Read the App's id, key and secret from the environment; the key may be a path to a .pem file."""
        missing = [v for v in ("GITHUB_APP_ID", "GITHUB_WEBHOOK_SECRET") if not os.environ.get(v)]
        key = os.environ.get("GITHUB_APP_PRIVATE_KEY") or ""
        key_path = os.environ.get("GITHUB_APP_PRIVATE_KEY_PATH")
        if not key and key_path:
            key = Path(key_path).read_text(encoding="utf-8")
        if not key:
            missing.append("GITHUB_APP_PRIVATE_KEY or GITHUB_APP_PRIVATE_KEY_PATH")
        if missing:
            raise RuntimeError("missing environment variables: " + ", ".join(missing))
        return cls(os.environ["GITHUB_APP_ID"], key, os.environ["GITHUB_WEBHOOK_SECRET"])

    def app_jwt(self, now: float | None = None) -> str:
        now = int(now or time.time())
        # Backdated a minute for clock drift; GitHub allows at most ten minutes.
        return jwt.encode({"iat": now - 60, "exp": now + 540, "iss": self.app_id}, self.private_key, algorithm="RS256")
