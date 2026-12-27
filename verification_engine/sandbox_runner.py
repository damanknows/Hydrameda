"""Secure isolated sandbox execution runner."""
import json
import logging
import re
import subprocess
import time
import uuid

logger = logging.getLogger(__name__)
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from verification_engine.models import CheckName, CheckResult, CheckStatus, InfraErrorCategory

try:
    from hydra_router.exceptions import redact_credentials
except ImportError:
    def redact_credentials(text: str) -> str:
        """Fallback secret redactor when hydra_router is not on sys.path."""
        redacted = str(text or "")
        for pat, repl in (
            (r"sk-[a-zA-Z0-9_\-]{16,}", "[REDACTED_API_KEY]"),
            (r"gsk_[a-zA-Z0-9_\-]{16,}", "[REDACTED_API_KEY]"),
            (r"csk-[a-zA-Z0-9_\-]{16,}", "[REDACTED_API_KEY]"),
            (r"AIza[0-9A-Za-z\-_]{20,}", "[REDACTED_API_KEY]"),
            (r"(Bearer\s+)[a-zA-Z0-9_\-\.]{12,}", r"\1[REDACTED_BEARER_TOKEN]"),
        ):
            redacted = re.sub(pat, repl, redacted, flags=re.IGNORECASE)
        return redacted


def _bound_and_redact(text: str, max_lines: int = 40, max_chars: int = 8192) -> str:
    """Bounds output length and redacts credentials before retaining diagnostics."""
    if not text:
        return ""
    redacted = redact_credentials(text)
    lines = redacted.splitlines()[-max_lines:]
    bounded = "\n".join(lines)
    if len(bounded) > max_chars:
        bounded = bounded[-max_chars:]
    return bounded


@dataclass
class SandboxConfig:
    """Configuration and security limits for Docker sandbox execution.
    
    Security Architecture Notes:
    1. Container UID:GID: Executing as non-root (UID 10001, GID 10001) prevents in-container
       privilege escalation.
    2. Host Daemon Distinction: Non-root container execution does NOT by itself prove or establish
       that the host Docker daemon is rootless. If dockerd runs as host root, defense-in-depth relies
       on dropped capabilities (--cap-drop ALL), no-new-privileges, network isolation, and read-only rootfs.
       For strict multi-tenant isolation, rootless dockerd or gVisor (runsc) is required.
    3. Executable tmpfs: /tmp is mounted with 'exec' because the container rootfs is read-only (/app:ro),
       and Python bytecode execution (.pyc) and test execution require an isolated writable scratchpad.
    """
    image: str = "hydrameda-verifier:latest"
    user: str = "10001:10001"
    network: str = "none"
    memory_limit: str = "512m"
    cpu_limit: str = "1.0"
    pids_limit: int = 100
    read_only_root: bool = True
    tmpfs_mount: str = "/tmp:size=256m,mode=1777,exec"
    timeout_seconds: float = 60.0
    seccomp_profile: str | None = None
    allowed_mounts: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        """Serializes sandbox configuration for audit logs and verification records."""
        return {
            "image": self.image,
            "user": self.user,
            "network": self.network,
            "memory_limit": self.memory_limit,
            "cpu_limit": self.cpu_limit,
            "pids_limit": self.pids_limit,
            "read_only_root": self.read_only_root,
            "tmpfs_mount": self.tmpfs_mount,
            "timeout_seconds": self.timeout_seconds,
            "seccomp_profile": self.seccomp_profile,
            "security_options": ["no-new-privileges", "cap-drop:ALL"]
        }

    def validate_mounts(self, target_mount: Path) -> None:
        """Enforces mount safety: rejects docker socket, critical host trees, and sensitive credentials."""
        mount_str = str(target_mount.resolve()).lower()
        if "docker.sock" in mount_str:
            raise SecurityError("Forbidden mount: host Docker socket access is strictly prohibited.")
        if mount_str in ("/", "/etc", "/var", "/usr", "/bin", "/root", "/proc", "/sys", "/run", "/dev"):
            raise SecurityError(f"Forbidden mount: root or critical host directory '{mount_str}' cannot be mounted.")
        
        # Requirement A6.5: Prevent host credential exposure (.env, .git/credentials, .ssh, .aws, .netrc)
        cred_names = [".env", ".git/credentials", ".ssh", ".aws", ".netrc", "id_rsa", "id_ed25519"]
        for cred in cred_names:
            cred_path = target_mount / cred
            if cred_path.exists():
                raise SecurityError(f"Forbidden mount: worktree exposes sensitive credential path '{cred}'.")



class SecurityError(Exception):
    """Raised when a sandbox security constraint is violated."""


class SandboxRunner:
    """Executes commands in a hardened, network-isolated Docker container.

    The container runs as a non-root user (10001) with --cap-drop ALL, --read-only,
    no-new-privileges and resource limits. The host Docker daemon is NOT assumed to be rootless
    (on the reference host it runs as root); see get_host_isolation_metadata().
    """

    def __init__(self, config: SandboxConfig | None = None):
        self.config = config or SandboxConfig()
        self._mock_executor: Callable[..., tuple[int, str, str]] | None = None

    def set_mock_executor(self, executor: Callable[..., Any] | None) -> None:
        """Sets a mock executor hook for isolated testing."""
        self._mock_executor = executor

    def run_tool_check(
        self,
        worktree_path: Path,
        command: str,
        check_name: CheckName | str,
        custom_timeout: float | None = None
    ) -> CheckResult:
        """Runs a tool command (Ruff, Mypy, Bandit, Pytest) inside the secure sandbox."""
        name_str = check_name.value if isinstance(check_name, CheckName) else str(check_name)
        wt = worktree_path.resolve()

        if not wt.exists():
            return CheckResult(
                name=name_str,
                status=CheckStatus.FAILED,
                exit_code=1,
                stderr=f"Worktree path does not exist: {wt}",
                diagnostic=f"Worktree path not found: {wt}"
            )

        # Enforce mount security validation
        try:
            self.config.validate_mounts(wt)
        except SecurityError as sec_err:
            return CheckResult(
                name=name_str,
                status=CheckStatus.FAILED,
                exit_code=126,
                stderr=str(sec_err),
                diagnostic=f"Sandbox security violation: {sec_err}"
            )

        timeout = custom_timeout or self.config.timeout_seconds
        start_t = time.perf_counter()

        # Handle mock executor hook if active
        if self._mock_executor is not None:
            try:
                exit_code, stdout, stderr = self._mock_executor(wt, command, name_str)
                duration_ms = (time.perf_counter() - start_t) * 1000.0
                status = CheckStatus.PASSED if exit_code == 0 else CheckStatus.FAILED
                diag = None if exit_code == 0 else (stderr or stdout)
                return CheckResult(
                    name=name_str,
                    status=status,
                    exit_code=exit_code,
                    stdout=stdout,
                    stderr=stderr,
                    duration_ms=duration_ms,
                    diagnostic=diag
                )
            except Exception as e:  # noqa: BLE001 - Host fallback runner catches arbitrary execution exceptions
                duration_ms = (time.perf_counter() - start_t) * 1000.0
                return CheckResult(
                    name=name_str,
                    status=CheckStatus.FAILED,
                    exit_code=1,
                    stderr=str(e),
                    duration_ms=duration_ms,
                    diagnostic=f"Mock execution error: {e}"
                )

        # Construct ephemeral container script
        # Copies worktree to isolated tmpfs /tmp/work and executes with cache dirs in tmpfs
        full_script = (
            "cp -r /app /tmp/work && "
            "export PYTHONPATH=/tmp/work && "
            "cd /tmp/work && "
            f"{command}"
        )

        container_name = f"hydrameda-verify-{uuid.uuid4().hex[:12]}"
        cmd = [
            "docker", "run",
            "--name", container_name,
            "--network", self.config.network,
            "--cap-drop", "ALL",
            "--read-only" if self.config.read_only_root else "--read-only=false",
            "--security-opt", "no-new-privileges",
            "--pids-limit", str(self.config.pids_limit),
            "--user", self.config.user,
            "--memory", self.config.memory_limit,
            "--cpus", self.config.cpu_limit,
            "--tmpfs", self.config.tmpfs_mount,
        ]

        if self.config.seccomp_profile:
            cmd.extend(["--security-opt", f"seccomp={self.config.seccomp_profile}"])

        cmd.extend([
            "-v", f"{wt}:/app:ro",
            self.config.image,
            full_script
        ])

        container_state: dict[str, Any] | None = None
        cleanup_info: dict[str, Any] = {"cleanup_status": "pending", "cleanup_error": None}
        result: CheckResult

        try:
            proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, check=False)
            duration_ms = (time.perf_counter() - start_t) * 1000.0
            stdout_redacted = redact_credentials(proc.stdout or "")
            stderr_redacted = redact_credentials(proc.stderr or "")
            status = CheckStatus.PASSED if proc.returncode == 0 else CheckStatus.FAILED

            infra_cause: InfraErrorCategory | None = None
            if proc.returncode != 0:
                container_state = self._inspect_container_state(container_name)
                infra_cause = self._classify_infra_failure(
                    returncode=proc.returncode,
                    stdout=stdout_redacted,
                    stderr=stderr_redacted,
                    container_state=container_state,
                    host_timed_out=False,
                )

            infra_diag: str | None = None
            if proc.returncode != 0:
                combined = (stdout_redacted + "\n" + stderr_redacted).strip()
                infra_diag = _bound_and_redact(combined) if combined else f"Exit code {proc.returncode}"

            metadata: dict[str, Any] = {"container_name": container_name}
            if container_state is not None:
                metadata["container_state"] = container_state
            if infra_cause is not None:
                metadata["infra_cause"] = infra_cause.value

            result = CheckResult(
                name=name_str,
                status=status,
                exit_code=proc.returncode,
                stdout=_bound_and_redact(stdout_redacted, max_lines=200, max_chars=32768),
                stderr=_bound_and_redact(stderr_redacted, max_lines=100, max_chars=16384),
                duration_ms=duration_ms,
                diagnostic=infra_diag,
                metadata=metadata,
            )

        except subprocess.TimeoutExpired as exc:
            duration_ms = (time.perf_counter() - start_t) * 1000.0
            try:
                subprocess.run(["docker", "kill", container_name], capture_output=True, text=True, timeout=5, check=False)
            except (subprocess.SubprocessError, OSError) as kill_exc:
                logger.debug("docker kill failed: %s", kill_exc)
            raw_out = exc.stdout.decode("utf-8", errors="replace") if isinstance(exc.stdout, bytes) else (exc.stdout if isinstance(exc.stdout, str) else "")
            raw_err = exc.stderr.decode("utf-8", errors="replace") if isinstance(exc.stderr, bytes) else (exc.stderr if isinstance(exc.stderr, str) else "")
            metadata = {
                "container_name": container_name,
                "infra_cause": InfraErrorCategory.VERIFICATION_TIMEOUT.value,
            }
            result = CheckResult(
                name=name_str,
                status=CheckStatus.FAILED,
                exit_code=124,
                stdout=_bound_and_redact(raw_out, max_lines=100, max_chars=16384),
                stderr=_bound_and_redact(f"Execution timed out after {timeout} seconds\n{raw_err}".strip()),
                duration_ms=duration_ms,
                diagnostic=f"Sandbox execution timed out ({timeout}s limit exceeded)",
                metadata=metadata,
            )
        except Exception as e:  # noqa: BLE001 - Sandbox runner catches arbitrary execution exceptions
            duration_ms = (time.perf_counter() - start_t) * 1000.0
            container_state = self._inspect_container_state(container_name)
            err_redacted = _bound_and_redact(str(e))
            infra_cause = self._classify_exception_cause(err_redacted)
            metadata = {
                "container_name": container_name,
                "infra_cause": infra_cause.value,
            }
            if container_state is not None:
                metadata["container_state"] = container_state
            result = CheckResult(
                name=name_str,
                status=CheckStatus.FAILED,
                exit_code=1,
                stderr=err_redacted,
                duration_ms=duration_ms,
                diagnostic=f"Sandbox execution error: {err_redacted}",
                metadata=metadata,
            )
        finally:
            cleanup_info = self._cleanup_container(container_name)

        result.metadata.update(cleanup_info)
        return result

    def _inspect_container_state(self, container_name: str) -> dict[str, Any] | None:
        """Inspects container .State JSON before cleanup without raising."""
        try:
            proc = subprocess.run(
                ["docker", "inspect", "--format", "{{json .State}}", container_name],
                capture_output=True, text=True, timeout=5, check=False
            )
            if proc.returncode == 0:
                raw_stdout = proc.stdout.decode("utf-8", errors="replace") if isinstance(proc.stdout, bytes) else proc.stdout
                if isinstance(raw_stdout, str) and raw_stdout.strip():
                    parsed = json.loads(raw_stdout.strip())
                    if isinstance(parsed, dict):
                        return {
                            "Status": parsed.get("Status"),
                            "ExitCode": parsed.get("ExitCode"),
                            "OOMKilled": parsed.get("OOMKilled"),
                            "Error": redact_credentials(str(parsed.get("Error") or "")),
                        }
        except (subprocess.SubprocessError, OSError, json.JSONDecodeError, TypeError, ValueError) as exc:
            logger.debug("docker inspect failed for %s: %s", container_name, exc)
        return None

    def _cleanup_container(self, container_name: str) -> dict[str, Any]:
        """Removes ephemeral container in finally and reports cleanup errors separately."""
        try:
            proc = subprocess.run(
                ["docker", "rm", "-f", container_name],
                capture_output=True, text=True, timeout=10, check=False
            )
            if proc.returncode == 0:
                return {"cleanup_status": "removed", "cleanup_error": None}
            raw_err = proc.stderr.decode("utf-8", errors="replace") if isinstance(proc.stderr, bytes) else proc.stderr
            raw_out = proc.stdout.decode("utf-8", errors="replace") if isinstance(proc.stdout, bytes) else proc.stdout
            msg = (
                (raw_err if isinstance(raw_err, str) and raw_err else "")
                or (raw_out if isinstance(raw_out, str) and raw_out else "")
                or f"docker rm exited {proc.returncode}"
            )
            err = _bound_and_redact(msg)
            if "no such container" in err.lower():
                return {"cleanup_status": "not_created", "cleanup_error": None}
            return {"cleanup_status": "failed", "cleanup_error": err}
        except Exception as exc:  # noqa: BLE001 - Cleanup failures must never mask primary result
            return {"cleanup_status": "failed", "cleanup_error": _bound_and_redact(str(exc))}

    def _classify_exception_cause(self, err_text: str) -> InfraErrorCategory:
        """Classifies host-level subprocess exceptions without misreporting as code failures."""
        low = err_text.lower()
        if "no such file or directory" in low or "docker" in low and "not found" in low:
            return InfraErrorCategory.DOCKER_DAEMON_UNAVAILABLE
        if "permission denied" in low:
            return InfraErrorCategory.CONTAINER_PERMISSION_OR_RUNTIME_ERROR
        return InfraErrorCategory.UNKNOWN_INFRASTRUCTURE_CAUSE

    def _classify_infra_failure(
        self,
        returncode: int,
        stdout: str,
        stderr: str,
        container_state: dict[str, Any] | None,
        host_timed_out: bool,
    ) -> InfraErrorCategory | None:
        """Classifies Docker infrastructure failures using exit code, container state, and daemon probes."""
        if host_timed_out:
            return InfraErrorCategory.VERIFICATION_TIMEOUT

        combined = f"{stdout}\n{stderr}".lower()

        if returncode == 137:
            if isinstance(container_state, dict) and container_state.get("OOMKilled") is True:
                return InfraErrorCategory.RESOURCE_EXHAUSTION
            return InfraErrorCategory.UNKNOWN_INFRASTRUCTURE_CAUSE

        if returncode == 124:
            return InfraErrorCategory.UNKNOWN_INFRASTRUCTURE_CAUSE

        if returncode == 125:
            daemon_markers = (
                "cannot connect to the docker daemon",
                "is the docker daemon running",
                "error during connect",
                "docker daemon socket",
                "api version",
                "docker api",
            )
            if any(m in combined for m in daemon_markers):
                return InfraErrorCategory.DOCKER_DAEMON_UNAVAILABLE

            image_markers = (
                "unable to find image",
                "pull access denied",
                "manifest unknown",
                "no such image",
                "repository does not exist",
            )
            if any(m in combined for m in image_markers):
                return InfraErrorCategory.VERIFIER_IMAGE_MISSING

            perm_markers = (
                "permission denied",
                "operation not permitted",
                "oci runtime",
                "seccomp",
                "apparmor",
            )
            if any(m in combined for m in perm_markers):
                return InfraErrorCategory.CONTAINER_PERMISSION_OR_RUNTIME_ERROR

            # Probe daemon and image when exit 125 stderr is ambiguous
            if not self._probe_docker_daemon():
                return InfraErrorCategory.DOCKER_DAEMON_UNAVAILABLE
            if not self._probe_verifier_image():
                return InfraErrorCategory.VERIFIER_IMAGE_MISSING
            if container_state is None or (isinstance(container_state, dict) and container_state.get("Error")):
                return InfraErrorCategory.CONTAINER_STARTUP_FAILED
            return InfraErrorCategory.UNKNOWN_INFRASTRUCTURE_CAUSE

        if returncode in (126, 127):
            exec_perm_markers = ("permission denied", "operation not permitted", "oci runtime", "exec format error")
            if any(m in combined for m in exec_perm_markers):
                return InfraErrorCategory.CONTAINER_PERMISSION_OR_RUNTIME_ERROR
            if container_state is None or "starting container process" in combined:
                return InfraErrorCategory.CONTAINER_STARTUP_FAILED
            return InfraErrorCategory.CONTAINER_PERMISSION_OR_RUNTIME_ERROR

        return None

    def _probe_docker_daemon(self) -> bool:
        """Returns True if docker info succeeds."""
        try:
            proc = subprocess.run(["docker", "info"], capture_output=True, text=True, timeout=5, check=False)
            return proc.returncode == 0
        except (subprocess.SubprocessError, OSError):
            return False

    def _probe_verifier_image(self) -> bool:
        """Returns True if the configured verifier image exists locally."""
        try:
            proc = subprocess.run(
                ["docker", "image", "inspect", self.config.image],
                capture_output=True, text=True, timeout=5, check=False
            )
            return proc.returncode == 0
        except (subprocess.SubprocessError, OSError):
            return False

    def get_host_isolation_metadata(self) -> dict[str, Any]:
        """Clearly distinguishes container non-root execution from rootless Docker host execution.
        
        Requirement A6.9:
        - Container non-root: execution inside container is mapped to non-root UID 10001:10001.
        - Host rootless: whether the host Docker daemon itself is rootless or standard dockerd.
        """
        is_rootless_daemon = False
        daemon_security = []
        try:
            info_proc = subprocess.run(
                ["docker", "info", "--format", "{{json .SecurityOptions}}"],
                capture_output=True, text=True, timeout=5, check=False
            )
            if info_proc.returncode == 0 and info_proc.stdout.strip():
                daemon_security = json.loads(info_proc.stdout.strip())
                is_rootless_daemon = any("rootless" in s.lower() for s in daemon_security)
        except (subprocess.SubprocessError, OSError, json.JSONDecodeError) as exc:
            logger.debug("docker info security probe failed: %s", exc)

        return {
            "container_user": self.config.user,
            "container_non_root": self.config.user != "0:0" and "0:" not in self.config.user,
            "host_daemon_rootless": is_rootless_daemon,
            "daemon_security_options": daemon_security,
            "capabilities_dropped": "ALL",
            "network_isolation": self.config.network == "none",
            "read_only_rootfs": self.config.read_only_root
        }

