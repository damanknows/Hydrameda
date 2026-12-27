"""
Hydrameda Code Engine: Patch and Path Validator.

Security & Integrity Rules:
1. Path traversal protection: Rejects any path with '..', leading slashes, absolute paths, or escaping base.
2. Allowed-path enforcement: All modifications must reside strictly within the designated target worktree.
3. Protected file restrictions: Rejects modification of .git, .env, secrets, and protected infra files.
4. Symlink escape protection: Detects and rejects any symlink pointing outside the worktree boundary.
5. Destruction authorization: DELETE operations require explicit authorized=True flag; otherwise rejected.
6. Operation consistency:
   - CREATE requires file to NOT already exist (or overwrite authorization).
   - MODIFY requires file to ALREADY exist.
   - DELETE requires file to ALREADY exist.
7. Hash validation: Ensures original content matches disk hash before modification (prevents clobbering).
8. TOCTOU defense: Resolves and validates all paths before reading, modifying, or deleting.
"""
from __future__ import annotations

import hashlib
import re
from pathlib import Path

from .change_manifest import ChangeManifest, FileChange, FileOperation
from .import_shadowing import ShadowChecker

PROTECTED_PATHS = {
    ".git", ".env", ".env.local", "docker-compose.yml", "Dockerfile.verifier",
    ".ssh", ".bashrc", ".profile", ".gitconfig"
}

# Files that control the verification harness or interpreter start-up. Agent-generated changes
# must never create or modify these: doing so lets generated code influence how it is verified
# (e.g. a conftest.py hook forcing tests to pass, a sitecustomize.py patching the interpreter,
# or a forged verification record).
HARNESS_CONTROL_FILES = {
    "conftest.py", "sitecustomize.py", "usercustomize.py",
    "pytest.ini", "tox.ini", "setup.cfg", "pyproject.toml", ".coveragerc",
    "mypy.ini", ".mypy.ini", "ruff.toml", ".ruff.toml", ".bandit",
    ".hydrameda_verification.json",
}
HARNESS_CONTROL_SUFFIXES = (".pth",)

# Conservative allowlist for agent-supplied relative paths. Paths are later interpolated into
# verification commands, so shell metacharacters and whitespace are rejected outright.
SAFE_PATH_COMPONENT = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_.\-]*$")

# External framework packages that must never be shadowed or created as local stubs
PROTECTED_SHADOW_PACKAGES = {
    "litellm", "langgraph", "tree_sitter_language_pack", "pytest", "ruff",
    "mypy", "bandit", "pydantic", "fastapi", "uvicorn", "cryptography",
    "jwt", "requests", "httpx", "dotenv", "langsmith", "anthropic",
    "openai", "google", "numpy", "torch", "pandas", "scipy"
}


class ValidationError(Exception):
    """Raised when a patch or file change violates safety constraints."""


class PatchValidator:
    """Validates patch operations, target paths, and authorization constraints."""

    def __init__(self, target_worktree: str | Path, allow_delete: bool = False):
        self.target_worktree = Path(target_worktree).resolve()
        if not self.target_worktree.exists():
            raise FileNotFoundError(f"Target worktree not found: {self.target_worktree}")
        self.allow_delete = allow_delete
        self._shadow_checker: ShadowChecker | None = None

    @property
    def shadow_checker(self) -> ShadowChecker:
        if self._shadow_checker is None:
            self._shadow_checker = ShadowChecker.for_repo(self.target_worktree)
        return self._shadow_checker

    def check_import_shadowing(self, rel_path: str, pending: set[str] | None = None) -> None:
        """Rejects a path that is new relative to the repo baseline and would shadow a stdlib,
        installed, declared or well-known third-party module (see code_engine.import_shadowing)."""
        checker = self.shadow_checker
        rel = Path(rel_path.strip()).as_posix()
        if checker.exists_at_baseline(rel):
            return
        violation = checker.check_new_file(rel, pending)
        if violation:
            raise ValidationError(f"Import shadowing is prohibited: {violation}")

    def validate_path_safety(self, rel_path: str) -> Path:
        """Enforces path traversal protection, symlink escape protection, and allowed-path boundaries.
        
        Returns the safe, resolved target Path within target_worktree.
        """
        # 1. Deny empty or pure whitespace
        if not rel_path or not rel_path.strip():
            raise ValidationError("Target path cannot be empty.")

        # 2. Deny null byte injection
        if "\0" in rel_path:
            raise ValidationError("Path traversal detected: null byte in path.")

        clean_path = rel_path.strip()

        # 3. Deny absolute paths (POSIX and Windows drive / UNC)
        if clean_path.startswith(("/", "\\")) or re.match(r"^[a-zA-Z]:", clean_path):
            raise ValidationError(f"Path traversal detected: absolute paths not allowed: '{clean_path}'")

        p = Path(clean_path)
        if p.is_absolute():
            raise ValidationError(f"Path traversal detected: absolute paths not allowed: '{clean_path}'")

        # 4. Deny explicit directory traversal tokens
        parts = p.parts
        if ".." in parts:
            raise ValidationError(f"Path traversal detected: parent directory '..' is forbidden in '{clean_path}'.")

        # 5. Protected file check across all components
        for part in parts:
            part_lower = part.lower()
            if part in PROTECTED_PATHS or part_lower == ".git" or part_lower.startswith(".git/"):
                raise ValidationError(f"Modification of protected path is prohibited: '{clean_path}' (contains '{part}')")

        # 6. Character allowlist per component (rejects shell metacharacters, whitespace,
        #     hidden files/dirs and leading dashes that could be parsed as tool options)
        for part in parts:
            if not SAFE_PATH_COMPONENT.match(part):
                raise ValidationError(
                    f"Unsafe path component '{part}' in '{clean_path}': only [A-Za-z0-9_.-] allowed, "
                    "no leading '.' or '-'."
                )

        # 7. Verification-harness and interpreter start-up files are never agent-writable
        basename = parts[-1].lower() if parts else ""
        if basename in HARNESS_CONTROL_FILES or basename.endswith(HARNESS_CONTROL_SUFFIXES):
            raise ValidationError(
                f"Modification of verification-harness control file is prohibited: '{clean_path}'"
            )

        # 8. Check intermediate components for symlink escapes
        curr = self.target_worktree
        for part in parts:
            curr = curr / part
            if curr.is_symlink():
                resolved_link = curr.resolve()
                try:
                    resolved_link.relative_to(self.target_worktree)
                except ValueError:
                    raise ValidationError(
                        f"Symlink traversal detected: component '{part}' in '{clean_path}' resolves outside worktree: {resolved_link}"
                    )
                for p_comp in resolved_link.parts:
                    if p_comp in PROTECTED_PATHS:
                        raise ValidationError(f"Symlink points to protected path: '{clean_path}' -> '{resolved_link}'")

        # 9. Resolve against target worktree and verify strict boundary containment
        target_file = (self.target_worktree / clean_path).resolve()
        try:
            target_file.relative_to(self.target_worktree)
        except ValueError:
            raise ValidationError(f"Path escapes worktree boundary: '{clean_path}' -> '{target_file}'")

        # 10. Check if target itself is a symlink pointing outside
        if (self.target_worktree / clean_path).is_symlink():
            resolved_link = (self.target_worktree / clean_path).resolve()
            try:
                resolved_link.relative_to(self.target_worktree)
            except ValueError:
                raise ValidationError(
                    f"Symlink traversal detected: target '{clean_path}' resolves outside worktree: {resolved_link}"
                )

        return target_file

    def validate_change(self, change: FileChange, pending: set[str] | None = None) -> Path:
        """Validates a single FileChange against security and consistency rules.
        
        Returns the verified resolved Path.
        """
        target_path = self.validate_path_safety(change.file_path)
        exists = target_path.exists()
        if change.operation in (FileOperation.CREATE, FileOperation.MODIFY):
            self.check_import_shadowing(change.file_path, pending)

        if change.operation == FileOperation.CREATE:
            parts = Path(change.file_path).parts
            top_part = parts[0].replace(".py", "") if parts else ""
            stem = Path(change.file_path).stem
            if (top_part in PROTECTED_SHADOW_PACKAGES or (len(parts) == 1 and stem in PROTECTED_SHADOW_PACKAGES)) and not (
                    self.shadow_checker.exists_at_baseline(parts[0])  # repo already owns this name
                ):
                raise ValidationError(
                    f"Creating fake or shadowing third-party package/module '{change.file_path}' is strictly prohibited."
                )

            if exists:
                raise ValidationError(f"Cannot CREATE existing file '{change.file_path}'. Use MODIFY instead.")
            if change.proposed_content is None:
                raise ValidationError(f"CREATE operation on '{change.file_path}' requires non-null proposed_content.")

        elif change.operation == FileOperation.MODIFY:
            if not exists:
                raise ValidationError(f"Cannot MODIFY non-existent file '{change.file_path}'. Use CREATE instead.")
            if not target_path.is_file():
                raise ValidationError(f"Target path '{change.file_path}' exists but is not a regular file.")
            if change.proposed_content is None:
                raise ValidationError(f"MODIFY operation on '{change.file_path}' requires proposed_content.")
            # Verify original hash if provided
            if change.original_hash:
                disk_content = target_path.read_bytes()
                disk_hash = hashlib.sha256(disk_content).hexdigest()
                if disk_hash != change.original_hash:
                    raise ValidationError(
                        f"Hash mismatch on '{change.file_path}'. Disk has changed since patch creation. "
                        f"Expected {change.original_hash}, got {disk_hash}."
                    )

        elif change.operation == FileOperation.DELETE:
            if not exists:
                raise ValidationError(f"Cannot DELETE non-existent file '{change.file_path}'.")
            if not self.allow_delete and not change.authorized:
                raise ValidationError(
                    f"Destructive operation REJECTED: DELETE on '{change.file_path}' requires explicit authorization."
                )

        return target_path

    def validate_manifest(self, manifest: ChangeManifest) -> list[str]:
        """Validates all changes in a manifest. Returns list of verified target paths or raises ValidationError."""
        verified_paths = []
        for change in manifest.changes:
            self.validate_change(change, pending={Path(c.file_path).as_posix() for c in manifest.changes})
            verified_paths.append(change.file_path)
        return verified_paths
