# issue-to-pr's web app in a container.
#
#   docker compose up --build            # the safe default: no Docker socket (see compose.yaml)
#
# The image holds the app, git, and the Docker command-line client. The client
# does nothing unless the compose "docker" profile mounts the host's Docker
# socket, which gives this container root on the host: see the README.

# --- build: install the locked dependencies and the app into /app/.venv with uv
FROM python:3.15.2-slim-trixie AS build
COPY --from=ghcr.io/astral-sh/uv:0.13.10 /uv /usr/local/bin/uv
ENV UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never \
    UV_PROJECT_ENVIRONMENT=/app/.venv
WORKDIR /app
# Dependencies first, so a code change does not reinstall them.
COPY pyproject.toml uv.lock .python-version README.md ./
RUN uv sync --frozen --no-dev --no-install-project
COPY src ./src
COPY examples ./examples
RUN uv sync --frozen --no-dev

# --- run: the same Python, git, the Docker CLI, and /app; no uv
FROM python:3.15.2-slim-trixie
# The static Docker CLI only, no daemon.
COPY --from=docker:29.10.1-cli /usr/local/bin/docker /usr/local/bin/docker
# git: the demo becomes a fresh repository per run, and sandboxes start from `git archive`.
# Repositories mounted with --repos belong to another user id on the host, so git is
# told to trust them; they are only ever read, never checked out or changed.
RUN apt-get update \
 && apt-get install -y --no-install-recommends git \
 && rm -rf /var/lib/apt/lists/* \
 && git config --system --add safe.directory '*' \
 && useradd --create-home --uid 10001 app \
 && mkdir /data && chown app:app /data
COPY --from=build /app /app
WORKDIR /app

ENV PATH="/app/.venv/bin:$PATH" \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    ISSUE_TO_PR_IN_CONTAINER=1
USER app
EXPOSE 8080

HEALTHCHECK --interval=30s --timeout=10s --start-period=20s --retries=3 \
  CMD ["python", "-c", "import sys, urllib.request; sys.exit(urllib.request.urlopen('http://127.0.0.1:8080/healthz', timeout=8).status != 200)"]

# Inside the container it listens on every interface; compose publishes it on the host's 127.0.0.1 only.
CMD ["issue-to-pr", "serve", "--host", "0.0.0.0", "--port", "8080", "--db", "/data/runs.sqlite3"]
