"""The Docker sandbox: one image per repository, one locked-down container per run."""

from __future__ import annotations

import hashlib
import json
import re
import shutil
import subprocess
import tempfile
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import ClassVar

from mcp import StdioServerParameters

from ..mcp_servers.import_check import MARK as IMPORT_CHECK_MARK
from ..mcp_servers.testrunner import TestRunResult, split_command

PACKAGE_DIR = Path(__file__).resolve().parents[1]
DOCKERFILE = Path(__file__).with_name("Dockerfile")
INSTANCE_DOCKERFILE = Path(__file__).with_name("Dockerfile.instance")
MCP_PYTHON = "/opt/mcp/python/bin/python3"
MCP_LIB = "/opt/mcp/lib"
WORKDIR = "/workspace"


class SandboxError(RuntimeError):
    pass


def python_of(test_cmd: str) -> str:
    """The interpreter the repository's tests run with: the test command's first word if it is a Python, else `python`."""
    try:
        first = split_command(test_cmd)[0]
    except (ValueError, IndexError):
        return "python"
    return first if re.search(r"python[\d.]*(\.exe)?$", first.replace("\\", "/").rsplit("/", 1)[-1]) else "python"


def import_report(stdout: str, stderr: str) -> dict:
    """The import check's report from its output, or {"error": ...} if it did not report."""
    lines = [line for line in stdout.splitlines() if line.startswith(IMPORT_CHECK_MARK)]
    if not lines:
        return {"error": "the import check did not report: " + (stderr.strip()[-500:] or "no output")}
    try:
        return json.loads(lines[-1][len(IMPORT_CHECK_MARK):])
    except json.JSONDecodeError as exc:
        return {"error": f"the import check's report could not be read ({exc})"}


class DependencyInstallError(SandboxError):
    """The image could not be built, usually because dependencies failed to install."""

    def __init__(self, log_tail: str):
        super().__init__("building the sandbox image failed")
        self.log_tail = log_tail


@dataclass(frozen=True)
class Limits:
    cpus: float = 2.0
    memory: str = "2g"
    pids: int = 512
    tmp_size: str = "512m"


def _docker(*args: str, timeout: float = 600, check: bool = True, input: str | None = None) -> subprocess.CompletedProcess:
    # Bytes in, bytes out: in text mode Windows would turn every "\n" sent to
    # stdin into "\r\n", which corrupts patches on their way into the container.
    raw = subprocess.run(
        ["docker", *args],
        capture_output=True,
        timeout=timeout,
        input=input.encode("utf-8") if input is not None else None,
    )
    done = subprocess.CompletedProcess(
        raw.args,
        raw.returncode,
        raw.stdout.decode("utf-8", errors="replace"),
        raw.stderr.decode("utf-8", errors="replace"),
    )
    if check and done.returncode != 0:
        raise SandboxError(f"docker {args[0]} failed: {done.stderr.strip()[-2000:]}")
    return done


def docker_available() -> bool:
    return docker_status()[0]


def docker_status() -> tuple[bool, str]:
    """Whether the Docker daemon answers, and a short phrase saying which version, or why not."""
    try:
        done = _docker("info", "--format", "{{.ServerVersion}}", timeout=20, check=False)
    except FileNotFoundError:
        return False, "the docker command is not installed here"
    except subprocess.TimeoutExpired:
        return False, "the Docker daemon did not answer within 20 seconds"
    if done.returncode == 0 and done.stdout.strip():
        return True, f"Docker Engine {done.stdout.strip()}"
    lines = [ln.strip() for ln in done.stderr.splitlines() if ln.strip()]
    text = lines[-1] if lines else "docker info failed"
    low = text.lower()
    if "permission denied" in low:
        return False, "permission denied on the Docker socket"
    if "cannot connect" in low or "is the docker daemon running" in low or "no such file" in low:
        return False, "no Docker daemon is reachable"
    return False, text[:200]


def snapshot(repo: Path, target: Path) -> str:
    """Copy the files git tracks at HEAD (no history, no untracked files). Returns the HEAD commit."""
    head = subprocess.run(["git", "rev-parse", "HEAD"], cwd=repo, capture_output=True, text=True, check=True).stdout.strip()
    # autocrlf off: the snapshot gets the committed bytes (LF), not this machine's checkout form.
    archive = subprocess.run(
        ["git", "-c", "core.autocrlf=false", "archive", "--format=tar", "HEAD"], cwd=repo, capture_output=True, check=True
    ).stdout
    target.mkdir(parents=True)
    subprocess.run(["tar", "-x", "-C", str(target)], input=archive, check=True)
    return head


def _mcp_sources(target: Path) -> None:
    target.mkdir(parents=True)
    shutil.copyfile(PACKAGE_DIR / "__init__.py", target / "__init__.py")
    shutil.copytree(PACKAGE_DIR / "mcp_servers", target / "mcp_servers", ignore=shutil.ignore_patterns("__pycache__"))


@dataclass
class DockerSandbox:
    """Build an image for a repository, then run it with the network off.

    Use as a context manager: the container and its volume are removed on exit.
    """

    repo: Path
    name: str = "repo"
    test_cmd: str = "python -m pytest"
    install_cmd: str = "pip install --no-cache-dir -e ."
    base_image: str = "python:3.15-slim-trixie"
    limits: Limits = field(default_factory=Limits)
    image: str | None = None
    base_commit: str | None = None
    container: str | None = None
    volume: str | None = None
    workdir: str = WORKDIR
    # Set for benchmark tasks: start from the task's prebuilt image (repository
    # and environment already inside) instead of building from `repo`.
    task_image: str | None = None
    # Set by build(): true when an image built earlier for the same content was reused.
    reused: bool = False
    kind: ClassVar[str] = "docker"

    def build(self, timeout: float = 1800) -> str:
        """Build (or reuse) the image for this repository at HEAD. The network is on here only."""
        if self.task_image:
            return self._build_from_task_image(timeout)
        with tempfile.TemporaryDirectory(prefix="itp-build-") as tmp:
            ctx = Path(tmp)
            self.base_commit = snapshot(self.repo, ctx / "repo")
            _mcp_sources(ctx / "mcp")
            shutil.copyfile(DOCKERFILE, ctx / "Dockerfile")
            # Keyed on the content (tree hash), so identical code reuses one image.
            tree = subprocess.run(
                ["git", "rev-parse", "HEAD^{tree}"], cwd=self.repo, capture_output=True, text=True, check=True
            ).stdout.strip()
            servers = "".join(p.read_text(encoding="utf-8") for p in sorted((ctx / "mcp").rglob("*.py")))
            key = hashlib.sha256(
                "|".join([tree, self.install_cmd, self.base_image, DOCKERFILE.read_text(encoding="utf-8"), servers]).encode()
            ).hexdigest()[:12]
            self.image = f"itp-{_slug(self.name)}:{key}"
            if _docker("image", "inspect", self.image, check=False).returncode == 0:
                self.reused = True
                return self.image
            done = _docker(
                "build",
                "--tag",
                self.image,
                "--build-arg",
                f"BASE_IMAGE={self.base_image}",
                "--build-arg",
                f"INSTALL_CMD={self.install_cmd}",
                str(ctx),
                timeout=timeout,
                check=False,
            )
            if done.returncode != 0:
                raise DependencyInstallError((done.stdout + done.stderr)[-4000:])
        return self.image

    def _build_from_task_image(self, timeout: float) -> str:
        """Add the MCP runtime and the agent user to a benchmark task's image, and drop its git history."""
        with tempfile.TemporaryDirectory(prefix="itp-build-") as tmp:
            ctx = Path(tmp)
            _mcp_sources(ctx / "mcp")
            shutil.copyfile(INSTANCE_DOCKERFILE, ctx / "Dockerfile")
            servers = "".join(p.read_text(encoding="utf-8") for p in sorted((ctx / "mcp").rglob("*.py")))
            key = hashlib.sha256(
                "|".join([self.task_image, self.workdir, INSTANCE_DOCKERFILE.read_text(encoding="utf-8"), servers]).encode()
            ).hexdigest()[:12]
            self.image = f"itp-task-{_slug(self.name)}:{key}"
            self.reused = _docker("image", "inspect", self.image, check=False).returncode == 0
            if not self.reused:
                done = _docker(
                    "build", "--tag", self.image,
                    "--build-arg", f"TASK_IMAGE={self.task_image}",
                    "--build-arg", f"WORKDIR={self.workdir}",
                    str(ctx), timeout=timeout, check=False,
                )
                if done.returncode != 0:
                    raise DependencyInstallError((done.stdout + done.stderr)[-4000:])
        self.base_commit = _docker("run", "--rm", "--network", "none", self.image, "git", "-C", self.workdir, "rev-parse", "HEAD").stdout.strip()
        return self.image

    def remove_image(self) -> None:
        """Delete this task's derived image, to keep disk use flat across a benchmark."""
        if self.image:
            _docker("image", "rm", "--force", self.image, check=False)

    def start(self) -> str:
        """Start a container from the image: no network, no privileges, hard limits."""
        if self.image is None:
            self.build()
        run_id = uuid.uuid4().hex[:10]
        self.volume = f"itp-ws-{run_id}"
        self.container = f"itp-run-{run_id}"
        _docker(
            "run",
            "--detach",
            "--name",
            self.container,
            "--network",
            "none",
            "--user",
            "1000:1000",
            "--cap-drop",
            "ALL",
            "--security-opt",
            "no-new-privileges",
            "--read-only",
            "--tmpfs",
            f"/tmp:rw,nosuid,nodev,size={self.limits.tmp_size}",
            "--mount",
            f"type=volume,source={self.volume},target={self.workdir}",
            "--pids-limit",
            str(self.limits.pids),
            "--memory",
            self.limits.memory,
            "--memory-swap",
            self.limits.memory,
            "--cpus",
            str(self.limits.cpus),
            "--env",
            "HOME=/tmp",
            self.image,
        )
        return self.container

    def exec(self, command: str, timeout: float = 120) -> subprocess.CompletedProcess:
        """Run a command in the container as the agent user (used by the runner, not the model)."""
        return _docker("exec", "-w", self.workdir, self.container, "bash", "-lc", command, timeout=timeout, check=False)

    def launcher(self) -> DockerLauncher:
        if self.container is None:
            raise SandboxError("start the sandbox first")
        return DockerLauncher(container=self.container, test_cmd=self.test_cmd, workdir=self.workdir)

    def export_patch(self) -> str:
        """The change the agent made, as a patch. Only this ever leaves the sandbox."""
        self.exec("git ls-files --others --exclude-standard -z | xargs -0 -r git add --intent-to-add --")
        done = self.exec("git -c core.quotepath=off diff --binary --no-color --no-ext-diff HEAD")
        if done.returncode != 0:
            raise SandboxError(f"could not export the patch: {done.stderr.strip()}")
        return done.stdout

    def apply_patch(self, patch: str) -> subprocess.CompletedProcess:
        """Apply a patch in this container (runner use: verification in a fresh container)."""
        if not patch.strip():
            return subprocess.CompletedProcess([], 0, "", "")
        return _docker(
            "exec", "-i", "-w", self.workdir, self.container, "git", "apply", "--whitespace=nowarn", "-",
            input=patch, check=False,
        )

    def run_command(self, command: str, timeout: float = 600) -> tuple[int, str, bool]:
        """Run a shell command in the workspace as the agent user, network off (runner use: the repository's checks).

        `timeout` is enforced inside the container, so a check that hangs is killed there, not left running.
        Returns the exit code, the output and whether it timed out.
        """
        done = _docker(
            "exec", "-w", self.workdir, self.container, "timeout", "--kill-after=10", str(int(timeout)), "bash", "-c", command,
            timeout=timeout + 60, check=False,
        )
        return done.returncode, done.stdout + done.stderr, done.returncode in (124, 137)

    def run_import_check(self, files: list[dict], timeout: float = 180) -> dict:
        """Compile and import changed files with the repository's Python (see mcp_servers/import_check.py)."""
        spec = json.dumps({"root": self.workdir, "files": files})
        script = f"{MCP_LIB}/issue_to_pr/mcp_servers/import_check.py"
        done = _docker(
            "exec", "-i", "-w", self.workdir, "--env", "PYTHONDONTWRITEBYTECODE=1", self.container,
            "timeout", "--kill-after=5", str(int(timeout)), python_of(self.test_cmd), script,
            input=spec, timeout=timeout + 30, check=False,
        )
        if done.returncode in (124, 137):
            return {"error": f"the import check did not finish within {timeout:.0f} s"}
        return import_report(done.stdout, done.stderr)

    def read_text(self, path: str) -> str | None:
        """A file in the workspace as text, or None if it is not there (runner use)."""
        done = _docker("exec", "-w", self.workdir, self.container, "cat", "--", path, check=False)
        return done.stdout if done.returncode == 0 else None

    def restore(self, paths: list[str]) -> None:
        """Put files back as they are in the base commit (runner use: the original tests against the patched code)."""
        if not paths:
            return
        done = _docker("exec", "-w", self.workdir, self.container, "git", "checkout", "HEAD", "--", *paths, check=False)
        if done.returncode != 0:
            raise SandboxError(f"could not restore {', '.join(paths)}: {done.stderr.strip()[-500:]}")

    def run_tests(self, selection: list[str] | None = None, timeout: float = 1200) -> TestRunResult:
        """Run the suite, or a selection, through the tests server's one-shot mode."""
        args = [
            "exec", "-w", self.workdir, "--env", f"PYTHONPATH={MCP_LIB}", self.container, MCP_PYTHON,
            "-m", "issue_to_pr.mcp_servers.testrunner", "--root", self.workdir, "--test-cmd", self.test_cmd,
            "--once", "--timeout", str(timeout),
        ]
        for item in selection or []:
            args += ["--select", item]
        done = _docker(*args, timeout=timeout + 60, check=False)
        if done.returncode != 0 or not done.stdout.strip():
            raise SandboxError(f"test run failed to report: {done.stderr.strip()[-2000:]}")
        return TestRunResult.model_validate_json(done.stdout.strip().splitlines()[-1])

    def fresh(self) -> DockerSandbox:
        """Another, untouched container from the same clean image."""
        return DockerSandbox(
            repo=self.repo, name=self.name, test_cmd=self.test_cmd, install_cmd=self.install_cmd,
            base_image=self.base_image, limits=self.limits, image=self.image, base_commit=self.base_commit,
            workdir=self.workdir, task_image=self.task_image,
        )

    def inspect(self) -> dict:
        return json.loads(_docker("inspect", self.container).stdout)[0]

    def stop(self) -> None:
        if self.container:
            _docker("rm", "--force", self.container, check=False)
            self.container = None
        if self.volume:
            _docker("volume", "rm", "--force", self.volume, check=False)
            self.volume = None

    def __enter__(self) -> DockerSandbox:
        self.start()
        return self

    def __exit__(self, *exc: object) -> None:
        self.stop()


@dataclass(frozen=True)
class DockerLauncher:
    """Starts each MCP server inside the sandbox with `docker exec -i`, speaking MCP over stdio."""

    container: str
    test_cmd: str = "python -m pytest"
    workdir: str = WORKDIR

    def params(self, server: str) -> StdioServerParameters:
        args = [
            "exec",
            "-i",
            "-w",
            self.workdir,
            "--env",
            f"PYTHONPATH={MCP_LIB}",
            self.container,
            MCP_PYTHON,
            "-m",
            f"issue_to_pr.mcp_servers.{server}",
            "--root",
            self.workdir,
        ]
        if server == "testrunner":
            args += ["--test-cmd", self.test_cmd]
        return StdioServerParameters(command="docker", args=args)


def _slug(text: str) -> str:
    return "".join(c if c.isalnum() else "-" for c in text.lower()).strip("-")[:40] or "repo"
