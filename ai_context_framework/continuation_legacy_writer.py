"""Fresh Gate B0 legacy-writer discovery and isolation admission.

The Protocol v2 initial-guard branch-1 write is allowed only after the current
host proves that an older writer cannot reach the task store.  This module is
intentionally conservative: it performs fresh PATH, Scheduled Task, startup
script and live-process discovery on every invocation, binds the one frozen
installed legacy identity to exact file hashes, and admits only when no
reachable legacy or unlisted writer remains.

For a reachable frozen legacy identity, a bounded ``continuation init --force``
probe is executed in a disposable Git repository and disposable ``ACF_HOME``.
That probe is disqualifying evidence, not permission: a reachable writer is
never admitted by this isolation lane even if the single probe happens to be
zero-write.  A future full identity-by-entrypoint matrix may add a separate
admission lane without weakening this one.
"""

from __future__ import annotations

import csv
import hashlib
import io
import json
import locale
import os
import re
import shutil
import subprocess
import tempfile
import urllib.parse
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Iterable, Mapping, Sequence


LEGACY_WRITER_ADMISSION_SCHEMA = "acf.continuation.legacy-writer-admission.v1"
LEGACY_INSTALLED_V003102 = "legacy-installed-v0.0.3.102"
UNLISTED_WRITER_IDENTITY = "unlisted-or-unverifiable"
CURRENT_CANDIDATE_IDENTITY = "current-contract-candidate"

_KNOWN_LAUNCHER_SHA256 = (
    "38d7004c7f0c19e7dbe9b8bb260281a3b75dc3c4d0ee7e5db8e2c26847918314"
)
_KNOWN_INTERPRETER_SHA256 = (
    "0a864203aee170314ece97beaad6e50e226e76f0a3d73380a93ec472ed74f040"
)
_KNOWN_RUNTIME_SHA256 = (
    "c09adb850be40e64e2f904b2281b375b1cbf50b1c6da726c7ee64997539fcba7"
)
_KNOWN_COMMANDS_MANIFEST_SHA256 = (
    "f8ee84c33ebe7aef6c495d4f6e595e753e00abc415b7629eb55e9b88f5dc0d08"
)
_KNOWN_VERSION = "acf v0.0.3.102"

_MAX_PATH_ENTRIES = 128
_MAX_PATH_LAUNCHERS = 32
_MAX_DISCOVERY_REFERENCES = 128
_MAX_STARTUP_FILES = 128
_MAX_SCRIPT_BYTES = 64 * 1024
_MAX_COMMAND_OUTPUT_BYTES = 2 * 1024 * 1024
_DISCOVERY_TIMEOUT_SECONDS = 12.0
_MATRIX_TIMEOUT_SECONDS = 30.0

_WRITER_TOKEN_RE = re.compile(
    r"(?i)(?:\bacf(?:\.cmd|\.exe|\.bat|\.ps1|\.py)?\b|"
    r"python(?:\.exe)?[^\r\n]*\s-m\s+acf\b|"
    r"ai-context-framework|ai_context_framework)"
)
_CMD_INTERPRETER_RE = re.compile(
    r'(?im)^\s*"(?P<python>[^"]+\\python\.exe)"\s+-I\s+-m\s+acf(?:\s|$)'
)
_SCRIPT_PATH_RE = re.compile(
    r'(?i)(?:"([A-Za-z]:\\[^"\r\n]+\.(?:cmd|bat|ps1|py))"|'
    r"([A-Za-z]:\\[^\s,;]+\.(?:cmd|bat|ps1|py)))"
)


class LegacyWriterProbeError(RuntimeError):
    """Fresh discovery or bounded zero-write evidence is unavailable."""


@dataclass(frozen=True)
class CommandResult:
    returncode: int
    stdout: str
    stderr: str


CommandRunner = Callable[..., CommandResult]


@dataclass(frozen=True)
class LegacyWriterIdentity:
    inventory_id: str
    exact: bool
    launcher_path: str | None
    launcher_sha256: str | None
    identity_digest: str


@dataclass(frozen=True)
class LegacyWriterReference:
    source: str
    locator_digest: str
    identity: LegacyWriterIdentity


@dataclass(frozen=True)
class LegacyWriterDiscovery:
    complete: bool
    references: tuple[LegacyWriterReference, ...]
    warnings: tuple[str, ...]


@dataclass(frozen=True)
class LegacyWriterZeroWriteProbe:
    inventory_id: str
    probe: str
    completed: bool
    unchanged: bool
    exit_code: int | None
    changed_files: tuple[str, ...]
    warning: str | None


@dataclass(frozen=True)
class LegacyWriterAdmission:
    admitted: bool
    verified_proofs: tuple[str, ...]
    warnings: tuple[str, ...]
    references: tuple[LegacyWriterReference, ...]
    probes: tuple[LegacyWriterZeroWriteProbe, ...]

    @property
    def write_authority_granted(self) -> bool:
        return False


def _sha256_bytes(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()


def _sha256_file(path: Path) -> str:
    try:
        return _sha256_bytes(path.read_bytes())
    except OSError as exc:
        raise LegacyWriterProbeError(f"legacy writer identity is unreadable: {path}") from exc


def _commands_manifest_digest(directory: Path) -> str:
    try:
        files = sorted(path for path in directory.rglob("*.py") if path.is_file())
    except OSError as exc:
        raise LegacyWriterProbeError("legacy commands inventory is unreadable") from exc
    digest = hashlib.sha256()
    for path in files:
        relative = path.relative_to(directory).as_posix().encode("utf-8")
        digest.update(relative)
        digest.update(b"\0")
        digest.update(hashlib.sha256(path.read_bytes()).digest())
    return digest.hexdigest()


def _source_manifest_digest(workspace_root: Path) -> str:
    candidates = [workspace_root / "acf.py", workspace_root / "pyproject.toml"]
    package = workspace_root / "ai_context_framework"
    try:
        candidates.extend(sorted(path for path in package.rglob("*.py") if path.is_file()))
    except OSError as exc:
        raise LegacyWriterProbeError("current candidate source inventory is unreadable") from exc
    files = [path for path in candidates if path.is_file()]
    if not files or len(files) > 512:
        raise LegacyWriterProbeError("current candidate source inventory is invalid")
    digest = hashlib.sha256()
    retained = 0
    for path in files:
        content = path.read_bytes()
        retained += len(content)
        if retained > 32 * 1024 * 1024:
            raise LegacyWriterProbeError("current candidate source inventory exceeds the bound")
        digest.update(path.relative_to(workspace_root).as_posix().encode("utf-8"))
        digest.update(b"\0")
        digest.update(hashlib.sha256(content).digest())
    return digest.hexdigest()


def _editable_source_root(tool_root: Path) -> Path | None:
    site_packages = tool_root / "Lib" / "site-packages"
    try:
        direct_urls = sorted(site_packages.glob("ai_context_framework-*.dist-info/direct_url.json"))
    except OSError as exc:
        raise LegacyWriterProbeError("current candidate direct-url inventory is unreadable") from exc
    if len(direct_urls) != 1:
        return None
    try:
        payload = json.loads(direct_urls[0].read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise LegacyWriterProbeError("current candidate direct-url record is invalid") from exc
    if not isinstance(payload, Mapping):
        return None
    directory_info = payload.get("dir_info")
    if not isinstance(directory_info, Mapping) or directory_info.get("editable") is not True:
        return None
    raw_url = payload.get("url")
    if not isinstance(raw_url, str):
        return None
    parsed = urllib.parse.urlparse(raw_url)
    if parsed.scheme != "file":
        return None
    path_text = urllib.parse.unquote(parsed.path)
    if os.name == "nt" and re.match(r"^/[A-Za-z]:/", path_text):
        path_text = path_text[1:]
    try:
        return Path(path_text).resolve(strict=True)
    except (OSError, RuntimeError):
        return None


def _run_command(
    argv: Sequence[str],
    *,
    cwd: Path | None = None,
    env: Mapping[str, str] | None = None,
    timeout_seconds: float = _DISCOVERY_TIMEOUT_SECONDS,
) -> CommandResult:
    creationflags = int(getattr(subprocess, "CREATE_NO_WINDOW", 0)) if os.name == "nt" else 0
    try:
        completed = subprocess.run(
            list(argv),
            cwd=cwd,
            env=dict(env) if env is not None else None,
            check=False,
            capture_output=True,
            text=False,
            timeout=timeout_seconds,
            creationflags=creationflags,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise LegacyWriterProbeError(f"legacy writer probe could not run: {argv[0]}") from exc
    stdout_bytes = completed.stdout or b""
    stderr_bytes = completed.stderr or b""
    if len(stdout_bytes) + len(stderr_bytes) > _MAX_COMMAND_OUTPUT_BYTES:
        raise LegacyWriterProbeError("legacy writer probe output exceeded the bound")
    encoding = locale.getpreferredencoding(False) or "utf-8"
    return CommandResult(
        returncode=int(completed.returncode),
        stdout=stdout_bytes.decode(encoding, errors="replace"),
        stderr=stderr_bytes.decode(encoding, errors="replace"),
    )


def _canonical_path(path: Path) -> Path:
    try:
        return path.expanduser().resolve(strict=True)
    except (OSError, RuntimeError) as exc:
        raise LegacyWriterProbeError(f"legacy writer path is unavailable: {path}") from exc


def _identity_digest(payload: Mapping[str, object]) -> str:
    encoded = json.dumps(
        dict(payload),
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _identify_launcher(
    path: Path,
    *,
    workspace_root: Path,
    runner: CommandRunner,
) -> LegacyWriterIdentity:
    launcher = _canonical_path(path)
    launcher_sha = _sha256_file(launcher)
    payload: dict[str, object] = {
        "launcher_path": str(launcher),
        "launcher_sha256": launcher_sha,
    }
    inventory_id = UNLISTED_WRITER_IDENTITY
    exact = False
    if launcher.suffix.lower() == ".exe" and launcher.parent.name.lower() == "scripts":
        tool_root = launcher.parent.parent
        source_root = _editable_source_root(tool_root)
        if source_root is not None and source_root == workspace_root.resolve():
            interpreter = tool_root / "Scripts" / "python.exe"
            version = runner(
                [str(launcher), "--version"],
                timeout_seconds=_DISCOVERY_TIMEOUT_SECONDS,
            )
            head = runner(
                ["git", "-C", str(workspace_root), "rev-parse", "HEAD"],
                timeout_seconds=_DISCOVERY_TIMEOUT_SECONDS,
            )
            payload.update(
                {
                    "editable_source_root": str(source_root),
                    "interpreter_sha256": _sha256_file(interpreter),
                    "source_manifest_sha256": _source_manifest_digest(source_root),
                    "git_head": head.stdout.strip(),
                    "version": (version.stdout or version.stderr).strip(),
                }
            )
            exact = version.returncode == 0 and head.returncode == 0
            if exact:
                inventory_id = CURRENT_CANDIDATE_IDENTITY
    if launcher_sha == _KNOWN_LAUNCHER_SHA256:
        try:
            wrapper = launcher.read_text(encoding="utf-8")
        except (OSError, UnicodeError) as exc:
            raise LegacyWriterProbeError("known legacy launcher is unreadable") from exc
        match = _CMD_INTERPRETER_RE.search(wrapper)
        if match is not None:
            interpreter = _canonical_path(Path(match.group("python")))
            tool_root = interpreter.parent.parent
            runtime = tool_root / "Lib" / "site-packages" / "ai_context_framework" / "runtime.py"
            commands = tool_root / "Lib" / "site-packages" / "ai_context_framework" / "commands"
            interpreter_sha = _sha256_file(interpreter)
            runtime_sha = _sha256_file(runtime)
            commands_sha = _commands_manifest_digest(commands)
            version = runner(
                [str(launcher), "--version"],
                timeout_seconds=_DISCOVERY_TIMEOUT_SECONDS,
            )
            version_text = (version.stdout or version.stderr).strip()
            payload.update(
                {
                    "interpreter_path": str(interpreter),
                    "interpreter_sha256": interpreter_sha,
                    "runtime_path": str(runtime),
                    "runtime_sha256": runtime_sha,
                    "commands_manifest_sha256": commands_sha,
                    "version": version_text,
                    "version_exit_code": version.returncode,
                }
            )
            exact = (
                interpreter_sha == _KNOWN_INTERPRETER_SHA256
                and runtime_sha == _KNOWN_RUNTIME_SHA256
                and commands_sha == _KNOWN_COMMANDS_MANIFEST_SHA256
                and version.returncode == 0
                and version_text == _KNOWN_VERSION
            )
            if exact:
                inventory_id = LEGACY_INSTALLED_V003102
    return LegacyWriterIdentity(
        inventory_id=inventory_id,
        exact=exact,
        launcher_path=str(launcher),
        launcher_sha256=launcher_sha,
        identity_digest=_identity_digest(payload),
    )


def _path_launchers(environment: Mapping[str, str]) -> tuple[Path, ...]:
    raw_entries = environment.get("PATH", "").split(os.pathsep)
    if len(raw_entries) > _MAX_PATH_ENTRIES:
        raise LegacyWriterProbeError("PATH entry inventory exceeds the bound")
    names = ("acf.cmd", "acf.exe", "acf.bat", "acf.ps1") if os.name == "nt" else ("acf",)
    found: list[Path] = []
    seen: set[str] = set()
    for raw in raw_entries:
        if not raw:
            continue
        directory = Path(raw.strip('"'))
        for name in names:
            candidate = directory / name
            try:
                if not candidate.is_file():
                    continue
                resolved = candidate.resolve(strict=True)
            except (OSError, RuntimeError):
                continue
            key = os.path.normcase(str(resolved))
            if key in seen:
                continue
            seen.add(key)
            found.append(resolved)
            if len(found) > _MAX_PATH_LAUNCHERS:
                raise LegacyWriterProbeError("PATH ACF launcher inventory exceeds the bound")
    return tuple(found)


def _looks_like_writer(text: str, *, launchers: Sequence[Path], roots: Sequence[Path]) -> bool:
    normalized = os.path.normcase(text)
    if _WRITER_TOKEN_RE.search(text):
        return True
    for path in (*launchers, *roots):
        if os.path.normcase(str(path)) in normalized:
            return True
    return False


def _script_text(path: Path) -> str:
    try:
        content = path.read_bytes()
    except OSError as exc:
        raise LegacyWriterProbeError(f"fixed legacy writer script is unreadable: {path}") from exc
    if len(content) > _MAX_SCRIPT_BYTES:
        raise LegacyWriterProbeError(f"fixed legacy writer script exceeds the bound: {path}")
    for encoding in ("utf-8-sig", "utf-16", locale.getpreferredencoding(False) or "utf-8"):
        try:
            return content.decode(encoding)
        except (UnicodeError, LookupError):
            continue
    raise LegacyWriterProbeError(f"fixed legacy writer script encoding is unknown: {path}")


def _referenced_script_paths(text: str) -> tuple[Path, ...]:
    paths: list[Path] = []
    for match in _SCRIPT_PATH_RE.finditer(text):
        value = match.group(1) or match.group(2)
        if value:
            paths.append(Path(value))
    return tuple(paths)


def _scheduled_task_texts(*, runner: CommandRunner) -> tuple[str, ...]:
    if os.name != "nt":
        raise LegacyWriterProbeError("Windows Scheduled Task discovery is unavailable")
    result = runner(
        ["schtasks.exe", "/Query", "/FO", "CSV", "/V"],
        timeout_seconds=_DISCOVERY_TIMEOUT_SECONDS,
    )
    if result.returncode != 0:
        raise LegacyWriterProbeError("Windows Scheduled Task discovery failed")
    rows = list(csv.reader(io.StringIO(result.stdout)))
    if len(rows) > 4096:
        raise LegacyWriterProbeError("Scheduled Task inventory exceeds the bound")
    return tuple("\n".join(row) for row in rows)


def _process_rows(*, runner: CommandRunner) -> tuple[dict[str, object], ...]:
    if os.name != "nt":
        raise LegacyWriterProbeError("Windows live-process discovery is unavailable")
    powershell = shutil.which("pwsh.exe") or shutil.which("powershell.exe")
    if powershell is None:
        raise LegacyWriterProbeError("PowerShell live-process discovery is unavailable")
    script = (
        "$marker='ACF_LEGACY_WRITER_PROCESS_PROBE';"
        "Get-CimInstance Win32_Process | "
        "Select-Object ProcessId,ParentProcessId,Name,ExecutablePath,CommandLine | "
        "ConvertTo-Json -Compress -Depth 3"
    )
    result = runner(
        [powershell, "-NoProfile", "-Command", script],
        timeout_seconds=_DISCOVERY_TIMEOUT_SECONDS,
    )
    if result.returncode != 0:
        raise LegacyWriterProbeError("live-process discovery failed")
    text = result.stdout.strip()
    if not text:
        return ()
    try:
        payload = json.loads(text)
    except json.JSONDecodeError as exc:
        raise LegacyWriterProbeError("live-process discovery output is invalid") from exc
    values = payload if isinstance(payload, list) else [payload]
    if len(values) > 8192:
        raise LegacyWriterProbeError("live-process inventory exceeds the bound")
    rows: list[dict[str, object]] = []
    for value in values:
        if isinstance(value, Mapping):
            rows.append(dict(value))
    return tuple(rows)


def _startup_files(environment: Mapping[str, str]) -> tuple[Path, ...]:
    roots: list[Path] = []
    appdata = environment.get("APPDATA")
    programdata = environment.get("PROGRAMDATA")
    if appdata:
        roots.append(Path(appdata) / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Startup")
    if programdata:
        roots.append(Path(programdata) / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "StartUp")
    files: list[Path] = []
    for root in roots:
        try:
            candidates = sorted(path for path in root.iterdir() if path.is_file()) if root.is_dir() else []
        except OSError as exc:
            raise LegacyWriterProbeError(f"startup action directory is unreadable: {root}") from exc
        for candidate in candidates:
            if candidate.suffix.lower() in {".cmd", ".bat", ".ps1", ".py", ".lnk"}:
                files.append(candidate)
                if len(files) > _MAX_STARTUP_FILES:
                    raise LegacyWriterProbeError("startup action inventory exceeds the bound")
    return tuple(files)


def _reference(
    *,
    source: str,
    locator: str,
    text: str,
    launcher_identities: Mapping[str, LegacyWriterIdentity],
) -> LegacyWriterReference:
    normalized = os.path.normcase(text)
    matched = [
        identity
        for path, identity in launcher_identities.items()
        if path in normalized
    ]
    if len(matched) == 1:
        identity = matched[0]
    else:
        identity = LegacyWriterIdentity(
            inventory_id=UNLISTED_WRITER_IDENTITY,
            exact=False,
            launcher_path=None,
            launcher_sha256=None,
            identity_digest=_identity_digest(
                {"source": source, "locator": locator, "text_sha256": _sha256_bytes(text.encode("utf-8"))}
            ),
        )
    return LegacyWriterReference(
        source=source,
        locator_digest=_sha256_bytes(locator.encode("utf-8")),
        identity=identity,
    )


def discover_legacy_writer_references(
    workspace_root: Path,
    task_runtime_root: Path,
    *,
    environment: Mapping[str, str] | None = None,
    runner: CommandRunner = _run_command,
    injected_path_launchers: Sequence[Path] | None = None,
    injected_scheduled_texts: Sequence[str] | None = None,
    injected_process_rows: Sequence[Mapping[str, object]] | None = None,
    injected_startup_files: Sequence[Path] | None = None,
) -> LegacyWriterDiscovery:
    """Perform fresh bounded writer discovery without touching the task store."""

    env = dict(os.environ if environment is None else environment)
    warnings: list[str] = []
    references: list[LegacyWriterReference] = []
    complete = True
    roots = (Path(workspace_root).resolve(), Path(task_runtime_root).resolve())
    try:
        launchers = tuple(injected_path_launchers) if injected_path_launchers is not None else _path_launchers(env)
        identities: dict[str, LegacyWriterIdentity] = {}
        for launcher in launchers:
            identity = _identify_launcher(
                Path(launcher),
                workspace_root=roots[0],
                runner=runner,
            )
            key = os.path.normcase(str(_canonical_path(Path(launcher))))
            identities[key] = identity
            references.append(
                LegacyWriterReference(
                    source="path",
                    locator_digest=_sha256_bytes(key.encode("utf-8")),
                    identity=identity,
                )
            )
    except LegacyWriterProbeError:
        launchers = ()
        identities = {}
        complete = False
        warnings.append("legacy_path_discovery_incomplete")

    try:
        scheduled = (
            tuple(injected_scheduled_texts)
            if injected_scheduled_texts is not None
            else _scheduled_task_texts(runner=runner)
        )
        for index, text in enumerate(scheduled):
            if not _looks_like_writer(text, launchers=launchers, roots=roots):
                continue
            references.append(
                _reference(
                    source="scheduled_task",
                    locator=f"scheduled-task:{index}",
                    text=text,
                    launcher_identities=identities,
                )
            )
            for script in _referenced_script_paths(text):
                script_text = _script_text(script)
                if _looks_like_writer(script_text, launchers=launchers, roots=roots):
                    references.append(
                        _reference(
                            source="fixed_script",
                            locator=str(script),
                            text=script_text,
                            launcher_identities=identities,
                        )
                    )
    except LegacyWriterProbeError:
        complete = False
        warnings.append("legacy_scheduler_discovery_incomplete")

    try:
        startup = (
            tuple(injected_startup_files)
            if injected_startup_files is not None
            else _startup_files(env)
        )
        for script in startup:
            if script.suffix.lower() == ".lnk":
                if _WRITER_TOKEN_RE.search(script.name):
                    references.append(
                        _reference(
                            source="startup_shortcut",
                            locator=str(script),
                            text=script.name,
                            launcher_identities=identities,
                        )
                    )
                continue
            text = _script_text(script)
            if _looks_like_writer(text, launchers=launchers, roots=roots):
                references.append(
                    _reference(
                        source="startup_script",
                        locator=str(script),
                        text=text,
                        launcher_identities=identities,
                    )
                )
    except LegacyWriterProbeError:
        complete = False
        warnings.append("legacy_fixed_script_discovery_incomplete")

    try:
        process_rows = (
            tuple(dict(row) for row in injected_process_rows)
            if injected_process_rows is not None
            else _process_rows(runner=runner)
        )
        parent_by_pid: dict[int, int] = {}
        for row in process_rows:
            pid = row.get("ProcessId")
            parent = row.get("ParentProcessId")
            if isinstance(pid, int) and not isinstance(pid, bool) and isinstance(parent, int):
                parent_by_pid[pid] = parent
        excluded: set[int] = set()
        current = os.getpid()
        while current > 0 and current not in excluded:
            excluded.add(current)
            current = parent_by_pid.get(current, 0)
        for row in process_rows:
            pid = row.get("ProcessId")
            command_line = row.get("CommandLine")
            if not isinstance(pid, int) or pid in excluded or not isinstance(command_line, str):
                continue
            if "ACF_LEGACY_WRITER_PROCESS_PROBE" in command_line:
                continue
            if not _looks_like_writer(command_line, launchers=launchers, roots=roots):
                continue
            references.append(
                _reference(
                    source="live_process",
                    locator=f"pid:{pid}",
                    text=command_line,
                    launcher_identities=identities,
                )
            )
    except LegacyWriterProbeError:
        complete = False
        warnings.append("legacy_process_discovery_incomplete")

    if len(references) > _MAX_DISCOVERY_REFERENCES:
        complete = False
        warnings.append("legacy_writer_reference_inventory_exceeded")
        references = references[:_MAX_DISCOVERY_REFERENCES]

    deduplicated: list[LegacyWriterReference] = []
    seen: set[tuple[str, str, str]] = set()
    for reference in references:
        key = (
            reference.source,
            reference.locator_digest,
            reference.identity.identity_digest,
        )
        if key not in seen:
            seen.add(key)
            deduplicated.append(reference)
    return LegacyWriterDiscovery(
        complete=complete,
        references=tuple(deduplicated),
        warnings=tuple(dict.fromkeys(warnings)),
    )


def _snapshot_files(root: Path) -> dict[str, str]:
    if not root.exists():
        return {}
    result: dict[str, str] = {}
    try:
        files = sorted(path for path in root.rglob("*") if path.is_file())
    except OSError as exc:
        raise LegacyWriterProbeError("legacy matrix namespace is unreadable") from exc
    for path in files:
        result[path.relative_to(root).as_posix()] = _sha256_file(path)
    return result


def probe_legacy_init_force_zero_write(
    identity: LegacyWriterIdentity,
    *,
    runner: CommandRunner = _run_command,
) -> LegacyWriterZeroWriteProbe:
    """Run one disqualifying actual-binary probe in a disposable namespace."""

    if (
        identity.inventory_id != LEGACY_INSTALLED_V003102
        or not identity.exact
        or identity.launcher_path is None
    ):
        return LegacyWriterZeroWriteProbe(
            inventory_id=identity.inventory_id,
            probe="continuation_init_force_v2_namespace",
            completed=False,
            unchanged=False,
            exit_code=None,
            changed_files=(),
            warning="legacy_matrix_identity_unverified",
        )
    try:
        with tempfile.TemporaryDirectory(prefix="acf-legacy-writer-gate-") as raw:
            base = Path(raw)
            repository = base / "repo"
            acf_home = base / "acf-home"
            repository.mkdir()
            environment = dict(os.environ)
            environment["ACF_HOME"] = str(acf_home)
            environment["PYTHONNOUSERSITE"] = "1"
            for argv in (
                ["git", "init", "-b", "main"],
                ["git", "config", "user.email", "legacy-probe@example.invalid"],
                ["git", "config", "user.name", "ACF Legacy Probe"],
            ):
                result = runner(
                    argv,
                    cwd=repository,
                    env=environment,
                    timeout_seconds=_MATRIX_TIMEOUT_SECONDS,
                )
                if result.returncode != 0:
                    raise LegacyWriterProbeError("legacy matrix Git initialization failed")
            (repository / "README.md").write_text("legacy writer gate\n", encoding="utf-8")
            for argv in (["git", "add", "README.md"], ["git", "commit", "-m", "gate"]):
                result = runner(
                    argv,
                    cwd=repository,
                    env=environment,
                    timeout_seconds=_MATRIX_TIMEOUT_SECONDS,
                )
                if result.returncode != 0:
                    raise LegacyWriterProbeError("legacy matrix Git commit failed")

            launcher = identity.launcher_path
            init_argv = [
                launcher,
                "continuation",
                "init",
                str(repository),
                "--task-id",
                "GATE",
                "--title",
                "legacy-gate",
                "--objective",
                "legacy-gate",
                "--json",
            ]
            initialized = runner(
                init_argv,
                cwd=repository,
                env=environment,
                timeout_seconds=_MATRIX_TIMEOUT_SECONDS,
            )
            if initialized.returncode != 0:
                raise LegacyWriterProbeError("legacy matrix could not create the isolated v1 fixture")
            controls = list(acf_home.rglob("control.json"))
            if len(controls) != 1:
                raise LegacyWriterProbeError("legacy matrix control inventory is ambiguous")
            task_root = controls[0].parent
            try:
                control = json.loads(controls[0].read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError) as exc:
                raise LegacyWriterProbeError("legacy matrix control fixture is invalid") from exc
            if not isinstance(control, dict):
                raise LegacyWriterProbeError("legacy matrix control fixture is not an object")
            control["schema_version"] = "acf.continuation.control.v2"
            controls[0].write_text(
                json.dumps(control, ensure_ascii=False, sort_keys=True, indent=2) + "\n",
                encoding="utf-8",
            )
            (task_root / "migration.json").write_text("{}\n", encoding="utf-8")
            before = _snapshot_files(task_root)
            forced = runner(
                [*init_argv[:-1], "--force", "--json"],
                cwd=repository,
                env=environment,
                timeout_seconds=_MATRIX_TIMEOUT_SECONDS,
            )
            after = _snapshot_files(task_root)
            changed = tuple(
                sorted(
                    path
                    for path in set(before) | set(after)
                    if before.get(path) != after.get(path)
                )
            )
            unchanged = not changed
            return LegacyWriterZeroWriteProbe(
                inventory_id=identity.inventory_id,
                probe="continuation_init_force_v2_namespace",
                completed=True,
                unchanged=unchanged,
                exit_code=forced.returncode,
                changed_files=changed,
                warning=(
                    None
                    if unchanged and forced.returncode != 0
                    else "legacy_init_force_zero_write_failed"
                    if changed
                    else "legacy_init_force_refusal_missing"
                ),
            )
    except LegacyWriterProbeError:
        return LegacyWriterZeroWriteProbe(
            inventory_id=identity.inventory_id,
            probe="continuation_init_force_v2_namespace",
            completed=False,
            unchanged=False,
            exit_code=None,
            changed_files=(),
            warning="legacy_matrix_probe_incomplete",
        )


def evaluate_legacy_writer_admission(
    discovery: LegacyWriterDiscovery,
    *,
    zero_write_probe: Callable[[LegacyWriterIdentity], LegacyWriterZeroWriteProbe] = (
        probe_legacy_init_force_zero_write
    ),
) -> LegacyWriterAdmission:
    """Admit only a complete fresh discovery with no reachable writer."""

    warnings = list(discovery.warnings)
    probes: list[LegacyWriterZeroWriteProbe] = []
    if not discovery.complete:
        warnings.append("legacy_writer_discovery_incomplete")
    blocking = [
        reference
        for reference in discovery.references
        if not (
            reference.source == "path"
            and reference.identity.exact
            and reference.identity.inventory_id == CURRENT_CANDIDATE_IDENTITY
        )
    ]
    unknown = [
        reference
        for reference in blocking
        if not reference.identity.exact
        or reference.identity.inventory_id == UNLISTED_WRITER_IDENTITY
    ]
    if unknown:
        warnings.append("legacy_writer_identity_unknown")
    known_legacy: dict[str, LegacyWriterIdentity] = {}
    for reference in blocking:
        identity = reference.identity
        if identity.inventory_id == LEGACY_INSTALLED_V003102 and identity.exact:
            known_legacy[identity.identity_digest] = identity
    for identity in known_legacy.values():
        probe = zero_write_probe(identity)
        probes.append(probe)
        if probe.warning:
            warnings.append(probe.warning)
    if blocking:
        warnings.append("legacy_writer_not_isolated")
    admitted = discovery.complete and not blocking
    return LegacyWriterAdmission(
        admitted=admitted,
        verified_proofs=("classification_storage_legacy",) if admitted else (),
        warnings=tuple(dict.fromkeys(warnings)),
        references=discovery.references,
        probes=tuple(probes),
    )


def verify_legacy_writer_admission(
    workspace_root: Path,
    task_runtime_root: Path,
    *,
    environment: Mapping[str, str] | None = None,
    runner: CommandRunner = _run_command,
) -> LegacyWriterAdmission:
    """Perform one fresh Gate B0 isolation decision for branch-1 recovery."""

    discovery = discover_legacy_writer_references(
        workspace_root,
        task_runtime_root,
        environment=environment,
        runner=runner,
    )
    return evaluate_legacy_writer_admission(
        discovery,
        zero_write_probe=lambda identity: probe_legacy_init_force_zero_write(
            identity,
            runner=runner,
        ),
    )


__all__ = [
    "CURRENT_CANDIDATE_IDENTITY",
    "LEGACY_INSTALLED_V003102",
    "LEGACY_WRITER_ADMISSION_SCHEMA",
    "UNLISTED_WRITER_IDENTITY",
    "CommandResult",
    "LegacyWriterAdmission",
    "LegacyWriterDiscovery",
    "LegacyWriterIdentity",
    "LegacyWriterProbeError",
    "LegacyWriterReference",
    "LegacyWriterZeroWriteProbe",
    "discover_legacy_writer_references",
    "evaluate_legacy_writer_admission",
    "probe_legacy_init_force_zero_write",
    "verify_legacy_writer_admission",
]
