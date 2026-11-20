# One image per repository and commit. Built with the network on; every run
# then starts a container from it with the network off.
#
# Build context (prepared by issue_to_pr.sandbox.docker):
#   mcp/   the issue_to_pr package's __init__.py and mcp_servers/ only
#   repo/  a snapshot of the repository's files, without .git

ARG BASE_IMAGE=python:3.12-slim-bookworm

# The MCP servers get their own self-contained Python under /opt/mcp, so they
# work whatever Python version the repository under test needs.
FROM python:3.12-slim-bookworm AS mcp-runtime
COPY --from=ghcr.io/astral-sh/uv:0.11.6 /uv /usr/local/bin/uv
# Generous timeouts and retries, so a build survives a slow network.
ENV UV_HTTP_TIMEOUT=300 UV_HTTP_RETRIES=8
RUN uv python install 3.12 --install-dir /opt/mcp/install \
 && mv /opt/mcp/install/cpython-3.12.*-linux-* /opt/mcp/python \
 && rm -rf /opt/mcp/install \
 && uv pip install --python /opt/mcp/python/bin/python3 --break-system-packages --no-cache "mcp==2.3.0" "pydantic>=2.14"
COPY mcp/ /opt/mcp/lib/issue_to_pr/

FROM ${BASE_IMAGE}
ARG INSTALL_CMD="pip install --no-cache-dir -e ."
ENV PIP_DEFAULT_TIMEOUT=120 PIP_RETRIES=10
RUN apt-get update \
 && apt-get install -y --no-install-recommends git \
 && rm -rf /var/lib/apt/lists/* \
 && useradd --create-home --uid 1000 agent \
 && pip install --no-cache-dir pytest
COPY --from=mcp-runtime /opt/mcp /opt/mcp
COPY --chown=1000:1000 repo/ /workspace/
WORKDIR /workspace

# A fresh repository with a single commit: the agent sees the code as it is
# now and nothing of its history, so it cannot look up a later fix.
USER agent
RUN git init -q -b main \
 && git add -A \
 && git -c user.name=runner -c user.email=runner@localhost -c commit.gpgsign=false commit -q -m "base" \
 && printf '%s\n' '*.egg-info/' '__pycache__/' '*.pyc' '.pytest_cache/' '.eggs/' >> .git/info/exclude
USER root
RUN sh -c "${INSTALL_CMD}"
USER agent
CMD ["sleep", "infinity"]
