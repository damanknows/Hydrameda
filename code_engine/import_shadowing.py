"""
Hydrameda Code Engine: import-shadowing detection.

A generated file "shadows" a module when it would be imported in place of a real one, e.g.
`flask/__init__.py` or `flask.py` making `import flask` load agent-written code. A past
benchmark task did exactly this and its tests ran against a 108-line fake Flask
(docs/BENCHMARK_VALIDITY.md §2).

A NEW top-level module name is rejected when it matches any of:
  1. the standard library            (sys.stdlib_module_names)
  2. an installed distribution       (importlib.metadata.packages_distributions())
  3. a declared dependency           (requirements*.txt, pyproject.toml, setup.cfg)
  4. a well-known PyPI import name   (KNOWN_THIRD_PARTY_IMPORT_NAMES; covers packages that are
                                      neither installed nor declared, like the flask case)

It is allowed when the name already exists in the target repo's baseline (git HEAD tree when
available, else the filesystem), or belongs to the project itself (pyproject [project].name,
or an editable install whose source is the repo).

Import roots considered for each new file:
  - every configured root: repo root, `src/`, pytest `pythonpath` entries,
    setuptools `package_dir` / `packages.find.where`
  - the nearest ancestor directory that is not a package (no __init__.py). pytest's default
    "prepend" import mode and plain script execution put that directory on sys.path, so
    `tests/json.py` shadows `json` for everything under tests/.
"""
from __future__ import annotations

import configparser
import importlib.metadata as md
import json
import re
import subprocess
import sys
import tomllib
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath

MODULE_SUFFIXES = (".py", ".pyi", ".pyc", ".so", ".pyd")

# Offline list of widely used PyPI import names. Deliberately conservative: only names whose
# shadowing would change behaviour of real third-party code. Extend, never shrink, without review.
KNOWN_THIRD_PARTY_IMPORT_NAMES = frozenset({
    # web / http
    "flask", "werkzeug", "jinja2", "markupsafe", "itsdangerous", "click", "django", "fastapi",
    "starlette", "uvicorn", "gunicorn", "aiohttp", "requests", "urllib3", "httpx", "httpcore",
    "h11", "h2", "certifi", "idna", "charset_normalizer", "chardet", "tornado", "bottle",
    "pyramid", "falcon", "sanic", "websockets", "websocket", "socketio", "grpc",
    # data / science
    "numpy", "pandas", "scipy", "sklearn", "matplotlib", "seaborn", "plotly", "torch",
    "tensorflow", "keras", "jax", "xgboost", "lightgbm", "transformers", "datasets", "PIL",
    "cv2", "sympy", "networkx", "polars", "pyarrow",
    # validation / serialization / config
    "pydantic", "pydantic_core", "attr", "attrs", "marshmallow", "yaml", "toml", "tomli",
    "orjson", "ujson", "simplejson", "msgpack", "dotenv", "jsonschema", "dateutil", "pytz",
    "arrow", "pendulum",
    # security / crypto
    "cryptography", "jwt", "jose", "nacl", "bcrypt", "passlib", "OpenSSL", "Crypto",
    "Cryptodome", "paramiko", "defusedxml", "lxml", "bs4",
    # db
    "sqlalchemy", "alembic", "psycopg2", "psycopg", "pymysql", "MySQLdb", "pymongo",
    "redis", "motor", "peewee", "tortoise",
    # cloud / infra
    "boto3", "botocore", "google", "azure", "docker", "kubernetes",
    # testing / tooling
    "pytest", "_pytest", "pluggy", "hypothesis", "mock", "responses", "freezegun",
    "ruff", "mypy", "bandit", "black", "isort", "flake8", "pylint", "coverage", "tox",
    "setuptools", "pkg_resources", "pip", "wheel", "packaging", "typing_extensions",
    # async / misc
    "anyio", "trio", "gevent", "eventlet", "celery", "kombu", "tqdm", "rich", "colorama",
    "six", "regex", "tenacity", "loguru", "structlog",
    # LLM / this project's own runtime deps
    "openai", "anthropic", "litellm", "langchain", "langgraph", "langsmith", "tiktoken",
    "lancedb", "fastembed", "tree_sitter", "tree_sitter_language_pack", "mcp", "fastmcp",
    "edge_tts",
})

# Distribution name -> import name, for common dists whose names differ.
_DIST_IMPORT_ALIASES = {
    "pyyaml": "yaml", "beautifulsoup4": "bs4", "pillow": "PIL", "scikit_learn": "sklearn",
    "python_dotenv": "dotenv", "pyjwt": "jwt", "opencv_python": "cv2",
    "opencv_python_headless": "cv2", "python_dateutil": "dateutil", "pycryptodome": "Crypto",
    "pycryptodomex": "Cryptodome", "pyopenssl": "OpenSSL", "pynacl": "nacl",
    "psycopg2_binary": "psycopg2", "mysqlclient": "MySQLdb", "protobuf": "google",
    "grpcio": "grpc", "attrs": "attr", "python_jose": "jose", "websocket_client": "websocket",
    "python_socketio": "socketio", "msgpack_python": "msgpack", "setuptools": "pkg_resources",
}

_REQ_NAME = re.compile(r"^\s*([A-Za-z0-9][A-Za-z0-9._\-]*)")


def _norm(name: str) -> str:
    return re.sub(r"[-_.]+", "_", name).lower()


def _import_names_for_dist(dist: str) -> set[str]:
    n = _norm(dist)
    names = {n}
    if n in _DIST_IMPORT_ALIASES:
        names.add(_DIST_IMPORT_ALIASES[n])
    return names


@dataclass
class ShadowViolation:
    path: str
    module: str
    reason: str
    import_root: str

    def __str__(self) -> str:
        return (f"'{self.path}' would shadow {self.reason} module '{self.module}' "
                f"(import root '{self.import_root or '.'}')")


@dataclass
class ShadowChecker:
    """Per-repository shadowing policy. Build once per worktree, then call check_new_file()."""

    repo_root: Path
    stdlib: frozenset[str] = field(default_factory=lambda: frozenset(sys.stdlib_module_names))
    installed: frozenset[str] = field(default_factory=frozenset)
    declared: frozenset[str] = field(default_factory=frozenset)
    known: frozenset[str] = KNOWN_THIRD_PARTY_IMPORT_NAMES
    own_project: frozenset[str] = field(default_factory=frozenset)
    import_roots: tuple[str, ...] = ("",)
    baseline_paths: frozenset[str] | None = None   # repo-relative POSIX paths present at baseline

    # ------------------------------------------------------------------ construction
    @classmethod
    def for_repo(cls, repo_root: Path | str, baseline: str = "auto") -> ShadowChecker:
        """baseline: 'auto' = git HEAD tree if repo_root is a git work tree, else filesystem;
        'filesystem' = current files on disk."""
        root = Path(repo_root).resolve()
        installed, editable_own = _installed_top_level(root)
        declared, project_names = _declared_and_project(root)
        baseline_paths = _git_head_paths(root) if baseline == "auto" else None
        return cls(
            repo_root=root,
            installed=frozenset(installed),
            declared=frozenset(declared),
            own_project=frozenset(project_names | editable_own),
            import_roots=tuple(_import_roots(root)),
            baseline_paths=baseline_paths,
        )

    # ------------------------------------------------------------------ queries
    def exists_at_baseline(self, rel: str) -> bool:
        rel = rel.strip("/")
        if self.baseline_paths is not None:
            return rel in self.baseline_paths or any(p.startswith(rel + "/") for p in self.baseline_paths)
        return (self.repo_root / rel).exists()

    def _is_package_dir(self, rel_dir: str, pending: set[str]) -> bool:
        init = f"{rel_dir}/__init__.py" if rel_dir else "__init__.py"
        return self.exists_at_baseline(init) or (self.repo_root / init).is_file() or init in pending

    def _classify(self, name: str) -> str | None:
        if name in self.own_project:
            return None
        if name in self.stdlib:
            return "standard-library"
        if name in self.installed:
            return "installed"
        if name in self.declared:
            return "declared-dependency"
        if name in self.known:
            return "known third-party"
        return None

    def candidate_modules(self, rel_path: str, pending: set[str] | None = None) -> list[tuple[str, str]]:
        """Returns (import_root, top_level_module) pairs under which rel_path is importable."""
        pending = pending or set()
        p = PurePosixPath(rel_path)
        if p.suffix not in MODULE_SUFFIXES:
            return []
        parts = p.parts
        out: list[tuple[str, str]] = []

        def top_for(root: str) -> str | None:
            rparts = PurePosixPath(root).parts if root else ()
            if parts[: len(rparts)] != rparts or len(parts) <= len(rparts):
                return None
            rest = parts[len(rparts):]
            if len(rest) == 1:
                return PurePosixPath(rest[0]).stem.split(".")[0]
            return rest[0]

        for root in self.import_roots:
            top = top_for(root)
            if top:
                out.append((root, top))

        # nearest non-package ancestor (pytest prepend / script dir)
        d = list(parts[:-1])
        while d and self._is_package_dir("/".join(d), pending):
            d.pop()
        root = "/".join(d)
        top = top_for(root)
        if top and (root, top) not in out:
            out.append((root, top))
        return out

    def check_new_file(self, rel_path: str, pending: set[str] | None = None) -> ShadowViolation | None:
        """Checks a file that does not exist at baseline. Returns a violation or None."""
        rel = PurePosixPath(rel_path).as_posix()
        for root, top in self.candidate_modules(rel, pending):
            module_rel = f"{root}/{top}" if root else top
            if (self.exists_at_baseline(module_rel)
                    or any(self.exists_at_baseline(module_rel + s) for s in MODULE_SUFFIXES)):
                continue  # the repo already owns this name at this root
            reason = self._classify(top)
            if reason:
                return ShadowViolation(path=rel, module=top, reason=reason, import_root=root)
        return None

    def check_paths(self, rel_paths: list[str]) -> list[ShadowViolation]:
        """Checks every path that is new relative to baseline; existing files are not re-judged."""
        pending = {PurePosixPath(p).as_posix() for p in rel_paths}
        violations = []
        for rel in sorted(pending):
            if self.exists_at_baseline(rel):
                continue
            v = self.check_new_file(rel, pending)
            if v:
                violations.append(v)
        return violations


# ---------------------------------------------------------------------- helpers
def _git_head_paths(root: Path) -> frozenset[str] | None:
    try:
        top = subprocess.run(["git", "-C", str(root), "rev-parse", "--show-toplevel"],
                             capture_output=True, text=True, check=False, timeout=10)
        if top.returncode != 0 or Path(top.stdout.strip()).resolve() != root:
            return None
        res = subprocess.run(["git", "-C", str(root), "ls-tree", "-r", "--name-only", "HEAD"],
                             capture_output=True, text=True, check=False, timeout=30)
        if res.returncode != 0:
            return frozenset()  # repo without commits: nothing exists at baseline
        return frozenset(line for line in res.stdout.splitlines() if line)
    except (OSError, subprocess.SubprocessError):
        return None


def _main_repo_of(root: Path) -> Path | None:
    """For a linked git worktree, returns the main repository directory."""
    gitfile = root / ".git"
    if gitfile.is_file():
        m = re.match(r"gitdir:\s*(.+)", gitfile.read_text(encoding="utf-8", errors="ignore").strip())
        if m:
            gd = Path(m.group(1))
            gd = gd if gd.is_absolute() else (root / gd)
            # <main>/.git/worktrees/<name>
            if gd.parent.name == "worktrees" and gd.parent.parent.name == ".git":
                return gd.parent.parent.parent.resolve()
    return None


def _installed_top_level(root: Path) -> tuple[set[str], set[str]]:
    """Top-level import names of installed dists, and those of editable installs of this repo."""
    names: set[str] = set()
    own: set[str] = set()
    repo_locations = {root}
    main = _main_repo_of(root)
    if main:
        repo_locations.add(main)
    try:
        mapping = md.packages_distributions()
    except Exception:  # noqa: BLE001 - metadata scan must not crash validation; fall back to empty
        mapping = {}
    editable_dists: set[str] = set()
    for dist in md.distributions():
        try:
            raw = dist.read_text("direct_url.json")
            if not raw:
                continue
            info = json.loads(raw)
            if not info.get("dir_info", {}).get("editable"):
                continue
            url = info.get("url", "")
            if url.startswith("file://"):
                src = Path(url[len("file://"):]).resolve()
                if any(src == loc or src.is_relative_to(loc) or loc.is_relative_to(src) for loc in repo_locations):
                    editable_dists.add(_norm(dist.metadata["Name"] or ""))
        except (OSError, ValueError, KeyError, TypeError):
            continue
    for top, dists in mapping.items():
        if not top.isidentifier():
            continue
        if any(_norm(d) in editable_dists for d in dists):
            own.add(top)
        else:
            names.add(top)
    return names, own


def _declared_and_project(root: Path) -> tuple[set[str], set[str]]:
    declared: set[str] = set()
    project: set[str] = set()
    for req in sorted(root.glob("requirements*.txt")):
        for line in req.read_text(encoding="utf-8", errors="ignore").splitlines():
            line = line.split("#", 1)[0].strip()
            if not line or line.startswith("-"):
                continue
            m = _REQ_NAME.match(line)
            if m:
                declared |= _import_names_for_dist(m.group(1))
    pyproject = root / "pyproject.toml"
    if pyproject.is_file():
        try:
            data = tomllib.loads(pyproject.read_text(encoding="utf-8"))
        except (tomllib.TOMLDecodeError, OSError):
            data = {}
        proj = data.get("project", {}) or {}
        if proj.get("name"):
            project |= _import_names_for_dist(str(proj["name"]))
        deps = list(proj.get("dependencies", []) or [])
        for extra in (proj.get("optional-dependencies", {}) or {}).values():
            deps.extend(extra or [])
        poetry = (data.get("tool", {}) or {}).get("poetry", {}) or {}
        deps.extend(k for k in (poetry.get("dependencies", {}) or {}) if k.lower() != "python")
        for dep in deps:
            m = _REQ_NAME.match(str(dep))
            if m:
                declared |= _import_names_for_dist(m.group(1))
    setup_cfg = root / "setup.cfg"
    if setup_cfg.is_file():
        cp = configparser.ConfigParser()
        try:
            cp.read(setup_cfg, encoding="utf-8")
            if cp.has_option("metadata", "name"):
                project |= _import_names_for_dist(cp.get("metadata", "name"))
            if cp.has_option("options", "install_requires"):
                for line in cp.get("options", "install_requires").splitlines():
                    m = _REQ_NAME.match(line)
                    if m:
                        declared |= _import_names_for_dist(m.group(1))
        except configparser.Error:
            pass
    return declared, project


def _import_roots(root: Path) -> list[str]:
    roots = [""]
    if (root / "src").is_dir():
        roots.append("src")
    extra: list[str] = []
    for ini_name, section in (("pytest.ini", "pytest"), ("tox.ini", "pytest"), ("setup.cfg", "tool:pytest")):
        ini = root / ini_name
        if ini.is_file():
            cp = configparser.ConfigParser()
            try:
                cp.read(ini, encoding="utf-8")
                if cp.has_option(section, "pythonpath"):
                    extra.extend(cp.get(section, "pythonpath").split())
            except configparser.Error:
                pass
    pyproject = root / "pyproject.toml"
    if pyproject.is_file():
        try:
            data = tomllib.loads(pyproject.read_text(encoding="utf-8"))
            tool = data.get("tool", {}) or {}
            extra.extend((tool.get("pytest", {}).get("ini_options", {}) or {}).get("pythonpath", []) or [])
            st = tool.get("setuptools", {}) or {}
            pkg_dir = st.get("package-dir", {}) or {}
            if "" in pkg_dir:
                extra.append(pkg_dir[""])
            find = ((st.get("packages", {}) or {}) if isinstance(st.get("packages"), dict) else {}).get("find", {}) or {}
            extra.extend(find.get("where", []) or [])
        except (tomllib.TOMLDecodeError, OSError, AttributeError):
            pass
    setup_cfg = root / "setup.cfg"
    if setup_cfg.is_file():
        cp = configparser.ConfigParser()
        try:
            cp.read(setup_cfg, encoding="utf-8")
            if cp.has_option("options", "package_dir"):
                for line in cp.get("options", "package_dir").splitlines():
                    if "=" in line and line.split("=", 1)[0].strip() == "":
                        extra.append(line.split("=", 1)[1].strip())
        except configparser.Error:
            pass
    for e in extra:
        rel = PurePosixPath(str(e).strip()).as_posix().strip("/")
        if rel in (".", ""):
            continue
        if ".." in PurePosixPath(rel).parts:
            continue
        if rel not in roots:
            roots.append(rel)
    return roots
