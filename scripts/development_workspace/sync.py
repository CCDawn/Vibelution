"""Synchronize editable documents using a private Git checkout."""

from __future__ import annotations

import errno
import hashlib
import json
import os
import re
import stat
import subprocess
import tempfile
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath
from uuid import uuid4

from core.infrastructure.no_console_git import (
    apply_no_console_git_env,
    no_console_subprocess_kwargs,
    resolve_git_executable,
)

AREAS = ("项目", "记忆", "进度")
SUFFIXES = {".html", ".md", ".json", ".png", ".jpg", ".jpeg", ".webp", ".svg", ".css", ".js"}
DENIED_NAMES = {
    "vault", "config-vault", "session", "sessions", "credential", "credentials",
    "secret", "secrets", "token", "tokens", "auth", "private_key", "id_rsa", "id_ed25519",
    "凭据", "密码", "密钥", "私钥",
}
WINDOWS_NAMES = {"con", "prn", "aux", "nul", "conin$", "conout$"} | {
    f"{prefix}{number}" for prefix in ("com", "lpt") for number in "123456789¹²³"
}
MAX_FILES = 300
MAX_BYTES = 16 * 1024 * 1024
MAX_TOTAL_BYTES = 256 * 1024 * 1024
ATTRIBUTES = b"* -text -merge -filter -ident -working-tree-encoding\n"
MIN_GIT = (2, 38)


class SyncError(Exception):
    """Carry an enumerated reason, without raw Git output or user paths."""


def run_git(
    repo: Path, *args: str, check: bool = True, input: bytes | None = None
) -> subprocess.CompletedProcess[bytes]:
    env = {name: value for name, value in os.environ.items() if not name.upper().startswith("GIT_")}
    env.update(
        GIT_ALLOW_PROTOCOL="file:ssh",
        GIT_SSH_COMMAND="ssh -o BatchMode=yes -o ConnectTimeout=10 -o ServerAliveInterval=5 -o ServerAliveCountMax=3",
    )
    executable = resolve_git_executable()
    env = apply_no_console_git_env(env, git_exe=executable)
    options = no_console_subprocess_kwargs()
    try:
        result = subprocess.run(
            [
                executable,
                "-c", f"core.hooksPath={os.devnull}", "-c", f"core.attributesFile={os.devnull}",
                "-c", "core.autocrlf=false", "-c", "core.fileMode=false", "-c", "core.fsmonitor=false",
                "-c", "core.symlinks=false", "-c", "core.quotePath=false",
                "-c", "rerere.enabled=false", "-c", "commit.gpgSign=false",
                "-c", "merge.renames=false", "-c", "merge.ff=true",
                "-c", "maintenance.auto=false", "-c", "gc.auto=0", "-c", "push.gpgSign=false",
                "-c", "user.useConfigOnly=true", "-c", "credential.helper=",
                *args,
            ],
            cwd=repo, env=env, input=input, stdin=subprocess.DEVNULL if input is None else None,
            capture_output=True, check=False, timeout=90, **options,
        )
    except subprocess.TimeoutExpired as error:
        if check:
            raise SyncError("GIT_TIMEOUT") from error
        return subprocess.CompletedProcess(["git"], 124, b"", b"")
    except FileNotFoundError as error:
        raise SyncError("GIT_UNAVAILABLE") from error
    except OSError as error:
        raise SyncError("GIT_START_FAILED") from error
    if check and result.returncode:
        raise SyncError("GIT_FAILED")
    return result


def atomic_write(path: Path, data: bytes) -> None:
    with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".workspace-", delete=False) as handle:
        temporary = Path(handle.name)
        try:
            handle.write(data)
        except BaseException:
            handle.close()
            temporary.unlink(missing_ok=True)
            raise
    try:
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def write_json(path: Path, data: dict) -> None:
    atomic_write(path, (json.dumps(data, ensure_ascii=False, sort_keys=True, indent=2) + "\n").encode())


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def _info(path: Path):
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400:
        raise SyncError("UNSAFE_LINK")
    return info


def _directory(path: Path, *, create: bool = False) -> bool:
    info = _info(path)
    if info is None:
        if not create:
            return False
        path.mkdir(mode=0o700, exist_ok=True)
        info = _info(path)
    if info is None or not stat.S_ISDIR(info.st_mode):
        raise SyncError("UNSAFE_DIRECTORY")
    return True


def _root(root: Path, *, create: bool = False) -> Path:
    root = Path(os.path.abspath(root))
    for parent in (*reversed(root.parents), root):
        if not _directory(parent, create=create):
            raise SyncError("NOT_INITIALIZED")
    return root


def _read(path: Path, limit: int = MAX_BYTES) -> bytes | None:
    info = _info(path)
    if info is None:
        return None
    if not stat.S_ISREG(info.st_mode):
        raise SyncError("UNSAFE_FILE")
    if info.st_size > limit:
        raise SyncError("FILE_TOO_LARGE")
    flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)
    try:
        descriptor = os.open(path, flags)
    except FileNotFoundError as error:
        raise SyncError("FILE_CHANGED") from error
    with os.fdopen(descriptor, "rb") as handle:
        initial = os.fstat(handle.fileno())
        if not stat.S_ISREG(initial.st_mode) or not os.path.samestat(info, initial):
            raise SyncError("FILE_CHANGED")
        data = handle.read(limit + 1)
        final = os.fstat(handle.fileno())
    if len(data) > limit:
        raise SyncError("FILE_TOO_LARGE")
    if (initial.st_size, initial.st_mtime_ns) != (final.st_size, final.st_mtime_ns):
        raise SyncError("FILE_CHANGED")
    return data


def _load(path: Path) -> dict | None:
    data = _read(path)
    if data is None:
        return None
    content = json.loads(data)
    if not isinstance(content, dict):
        raise SyncError("INVALID_METADATA")
    return content


@contextmanager
def _lock(meta: Path):
    lock = meta / "lock"
    _info(lock)
    flags = os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0)
    with os.fdopen(os.open(lock, flags, 0o600), "r+b") as handle:
        if not stat.S_ISREG(os.fstat(handle.fileno()).st_mode):
            raise SyncError("UNSAFE_FILE")
        try:
            if os.name == "nt":
                import msvcrt

                if not os.fstat(handle.fileno()).st_size:
                    handle.write(b"\0")
                    handle.flush()
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as error:
            if error.errno in {errno.EACCES, errno.EAGAIN, errno.EDEADLK}:
                raise SyncError("BUSY") from error
            raise
        yield


def _name_allowed(name: str) -> bool:
    stem = name.split(".", 1)[0].casefold()
    return (
        0 < len(name.encode()) <= 180
        and not name.startswith(".")
        and not name.endswith((" ", "."))
        and not any(character in '/\\:<>|?*"\0' or ord(character) < 32 for character in name)
        and stem not in DENIED_NAMES
        and stem.rstrip(" ") not in WINDOWS_NAMES
    )


def _parts(path: str, *, file: bool = True) -> tuple[str, ...]:
    parts = tuple(path.split("/"))
    if (
        not 1 <= len(parts) <= 12
        or parts[0] not in AREAS
        or not all(_name_allowed(name) for name in parts)
        or (file and (len(parts) < 2 or PurePosixPath(path).suffix.lower() not in SUFFIXES))
    ):
        raise SyncError("UNSUPPORTED_PATH")
    return parts


def _register(path: str, paths: dict[str, str]) -> None:
    parts = path.split("/")
    for length in range(1, len(parts) + 1):
        spelling = "/".join(parts[:length])
        if paths.setdefault(spelling.casefold(), spelling) != spelling:
            raise SyncError("PATH_CASE_COLLISION")


def _document(root: Path, path: str, *, parents: bool = False) -> Path:
    parts = _parts(path)
    directory = root
    for part in parts[:-1]:
        directory /= part
        _directory(directory, create=parents)
    return directory / parts[-1]


def document_path(root: Path, relative: str, *, parents: bool = False) -> Path:
    """Return a validated public document destination."""
    target = _document(_root(root), relative, parents=parents)
    info = _info(target)
    if info is not None and not stat.S_ISREG(info.st_mode):
        raise SyncError("UNSAFE_FILE")
    return target


def read_file(path: Path, limit: int = MAX_BYTES) -> bytes | None:
    """Read a regular file after validating its containing directories."""
    path = Path(os.path.abspath(path))
    try:
        _root(path.parent)
    except SyncError as error:
        if str(error) == "NOT_INITIALIZED":
            return None
        raise
    return _read(path, limit)


def _digest(data: bytes | None) -> str | None:
    return hashlib.sha256(data).hexdigest() if data is not None else None


def _snapshot(root: Path) -> dict[str, bytes]:
    contents: dict[str, bytes] = {}
    paths: dict[str, str] = {}
    total_bytes = 0

    def scan(directory: Path, relative: str) -> None:
        nonlocal total_bytes
        with os.scandir(directory) as entries:
            for entry in entries:
                path = relative + "/" + entry.name
                _parts(path, file=False)
                _register(path, paths)
                info = _info(Path(entry.path))
                if info is None:
                    raise SyncError("FILE_CHANGED")
                if stat.S_ISDIR(info.st_mode):
                    scan(Path(entry.path), path)
                    continue
                _parts(path)
                if len(contents) >= MAX_FILES:
                    raise SyncError("TOO_MANY_FILES")
                data = _read(Path(entry.path))
                if data is None:
                    raise SyncError("FILE_CHANGED")
                total_bytes += len(data)
                if total_bytes > MAX_TOTAL_BYTES:
                    raise SyncError("WORKSPACE_TOO_LARGE")
                contents[path] = data

    for area in AREAS:
        if _directory(root / area):
            scan(root / area, area)
    return contents


def _tree(repo: Path, revision: str) -> dict[str, str]:
    listing = run_git(repo, "ls-tree", "-rlzt", revision).stdout
    contents = {}
    paths: dict[str, str] = {}
    total_bytes = 0
    attributes = False
    for record in listing.split(b"\0"):
        if not record:
            continue
        fields, _, raw_path = record.partition(b"\t")
        mode, kind, oid, size = fields.split()
        path = raw_path.decode()
        if path == ".gitattributes":
            if mode != b"100644" or int(size) != len(ATTRIBUTES):
                raise SyncError("INVALID_ATTRIBUTES")
            if _blob(repo, oid.decode()) != ATTRIBUTES:
                raise SyncError("INVALID_ATTRIBUTES")
            attributes = True
            continue
        directory = mode == b"040000" and kind == b"tree"
        if not directory and (mode not in (b"100644", b"100755") or kind != b"blob"):
            raise SyncError("UNSUPPORTED_GIT_MODE")
        _parts(path, file=not directory)
        _register(path, paths)
        if directory:
            continue
        if len(contents) >= MAX_FILES:
            raise SyncError("TOO_MANY_FILES")
        if int(size) > MAX_BYTES:
            raise SyncError("FILE_TOO_LARGE")
        total_bytes += int(size)
        if total_bytes > MAX_TOTAL_BYTES:
            raise SyncError("WORKSPACE_TOO_LARGE")
        contents[path] = oid.decode()
    if not attributes:
        raise SyncError("INVALID_ATTRIBUTES")
    return contents


def _blob(repo: Path, oid: str | None) -> bytes | None:
    return run_git(repo, "cat-file", "blob", oid).stdout if oid is not None else None


def _rev(repo: Path, revision: str = "HEAD") -> str | None:
    result = run_git(repo, "rev-parse", "--verify", revision, check=False)
    return result.stdout.decode().strip() if not result.returncode else None


def _identity(repo: Path) -> None:
    for variable in ("GIT_AUTHOR_IDENT", "GIT_COMMITTER_IDENT"):
        if run_git(repo, "var", variable, check=False).returncode:
            raise SyncError("GIT_IDENTITY_REQUIRED")


def _commit(repo: Path, message: str) -> None:
    _identity(repo)
    run_git(repo, "commit", "--no-gpg-sign", "-m", message)


def _stage(repo: Path, path: str, data: bytes | None) -> None:
    # Write raw blobs directly instead of invoking user-configured clean filters.
    if data is None:
        run_git(repo, "update-index", "--force-remove", "--", path)
        return
    run_git(repo, "update-index", "--add", "--cacheinfo", "100644", _store_blob(repo, data), path)


def _store_blob(repo: Path, data: bytes | None) -> str | None:
    if data is None:
        return None
    return run_git(repo, "hash-object", "-w", "--stdin", input=data).stdout.decode().strip()


def _capture(repo: Path, contents: dict[str, bytes]) -> None:
    previous = _tree(repo, "HEAD")
    run_git(repo, "reset", "--hard", "HEAD")
    for path in sorted(previous.keys() | contents.keys()):
        data = contents.get(path)
        if path not in previous or data != _blob(repo, previous[path]):
            _stage(repo, path, data)
    result = run_git(repo, "diff", "--cached", "--quiet", check=False)
    if result.returncode == 1:
        _commit(repo, "Save development workspace documents")
        run_git(repo, "reset", "--hard", "HEAD")
    elif result.returncode:
        raise SyncError("GIT_FAILED")


def _index_conflicts(repo: Path) -> dict[str, dict[int, str]]:
    conflicts: dict[str, dict[int, str]] = {}
    for entry in run_git(repo, "ls-files", "-uz").stdout.split(b"\0"):
        if not entry:
            continue
        header, path = entry.split(b"\t", 1)
        _, oid, stage = header.split()
        name = path.decode()
        _parts(name)
        conflicts.setdefault(name, {})[int(stage)] = oid.decode()
    return conflicts


def _copy(root: Path, directory: Path, path: str, version: str, data: bytes | None) -> str | None:
    if data is None:
        return None
    destination = directory.joinpath(version, *_parts(path))
    for parent in reversed(destination.parent.relative_to(root).parents):
        _directory(root / parent, create=True)
    _directory(destination.parent, create=True)
    atomic_write(destination, data)
    return destination.relative_to(root).as_posix()


def _conflict_report(
    root: Path, path: str, kind: str, local: bytes | None, remote: bytes | None,
    *, base: bytes | None = None, retained: Path | None = None, local_from_history: bool = False,
) -> dict:
    parent = root / "冲突"
    _directory(parent, create=True)
    folder = parent / uuid4().hex
    _directory(folder, create=True)
    report = {
        "path": path,
        "kind": kind,
        "localCopy": _copy(root, folder, path, "本机", local),
        "remoteCopy": _copy(root, folder, path, "对端", remote),
        "baseCopy": _copy(root, folder, path, "共同版本", base),
        "retainedCopy": retained.relative_to(root).as_posix() if retained is not None else None,
        "localFromHistory": local_from_history,
    }
    write_json(folder / "报告.json", report)
    return report


def _publish_file(
    root: Path, path: str, expected: str | None, data: bytes | None, retained: Path | None,
) -> dict | None:
    target = _document(root, path, parents=data is not None)
    current = _read(target)
    moved = _read(retained) if retained is not None else None
    desired = _digest(data)
    if moved is not None:
        if _digest(moved) != expected:
            use_history = current is None or _digest(current) == desired
            return _conflict_report(
                root, path, "concurrent", moved if use_history else current, data,
                retained=retained, local_from_history=use_history,
            )
        if _digest(current) == desired:
            return None
        if current is not None:
            return _conflict_report(root, path, "concurrent", current, data, retained=retained)
    elif _digest(current) == desired:
        return None
    elif _digest(current) != expected:
        return _conflict_report(root, path, "concurrent", current, data)

    try:
        if moved is None and current is not None:
            if retained is None:
                raise SyncError("INVALID_METADATA")
            os.replace(_document(root, path), retained)
            moved = _read(retained)
            if _digest(moved) != expected:
                current = _read(target)
                return _conflict_report(
                    root, path, "concurrent", moved if current is None else current, data,
                    retained=retained, local_from_history=current is None,
                )
        if data is not None:
            # Publish only if the editor has not recreated the destination.
            staging = root / ".workspace"
            _directory(staging)
            with tempfile.NamedTemporaryFile(dir=staging, prefix="publication-", delete=False) as handle:
                prepared = Path(handle.name)
                try:
                    handle.write(data)
                    handle.close()
                    os.link(prepared, _document(root, path))
                finally:
                    prepared.unlink(missing_ok=True)
        elif _info(target) is not None:
            return _conflict_report(root, path, "concurrent", _read(target), data, retained=retained)
        if retained is not None:
            moved = _read(retained)
            if _digest(moved) != expected:
                return _conflict_report(
                    root, path, "concurrent", moved, data, retained=retained, local_from_history=True,
                )
    except (FileExistsError, FileNotFoundError, PermissionError):
        kept = retained if retained is not None and retained.exists() else None
        current = _read(target)
        use_history = kept is not None and current is None
        return _conflict_report(
            root, path, "concurrent", _read(kept) if use_history else current, data,
            retained=kept, local_from_history=use_history,
        )
    return None


def _state(device: str) -> dict:
    return {
        "status": "offline", "device": device, "updatedAt": _now(), "lastSuccessAt": None,
        "localCommit": None, "remoteCommit": None, "contentHash": None, "conflicts": [],
        "message": "AWAITING_SYNC",
    }


def _save(meta: Path, state: dict, status: str, message: str) -> dict:
    state.update(status=status, message=message, updatedAt=_now())
    write_json(meta / "state.json", state)
    return _public_state(state)


def _public_state(state: dict) -> dict:
    return {key: value for key, value in state.items() if not key.startswith("_")}


def _workspace(root: Path) -> tuple[Path, Path, dict]:
    root = _root(root)
    meta = root / ".workspace"
    if not _directory(meta):
        raise SyncError("NOT_INITIALIZED")
    config = _load(meta / "config.json")
    if config is None:
        raise SyncError("NOT_INITIALIZED")
    return root, meta, config


def _repo(meta: Path) -> Path:
    repo = meta / "repository"
    if not _directory(repo) or not _directory(repo / ".git"):
        raise SyncError("NOT_INITIALIZED")
    return repo


def _problem(error: Exception) -> str:
    if isinstance(error, SyncError):
        return str(error)
    if isinstance(error, (UnicodeError, ValueError, KeyError, TypeError)):
        return "INVALID_METADATA"
    return "FILESYSTEM_ERROR"


def get_status(root: Path) -> dict:
    try:
        _, meta, config = _workspace(root)
        return _public_state(_load(meta / "state.json") or _state(config["device"]))
    except (SyncError, OSError, ValueError, KeyError, TypeError) as error:
        return dict(_state(""), status="error", message=_problem(error))


def _hashes(contents: dict[str, bytes]) -> dict[str, str | None]:
    return {path: _digest(data) for path, data in contents.items()}


def _target_hash(tree: dict[str, str]) -> str:
    return hashlib.sha256(json.dumps(tree, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def _prepare_publication(meta: Path, state: dict, path: str, expected: str | None, oid: str | None) -> None:
    retained = f"历史/{uuid4().hex}/{_parts(path)[-1]}" if expected is not None else None
    state["_pending"]["publication"] = {"path": path, "expected": expected, "oid": oid, "retained": retained}
    _save(meta, state, "offline", "APPLY_PENDING")


def _continue_publication(root: Path, meta: Path, repo: Path, state: dict) -> dict | None:
    pending = state["_pending"]
    publication = pending["publication"]
    path = publication["path"]
    retained = (
        _history_path(root, publication["retained"], path, create=True) if publication["retained"] else None
    )
    report = _publish_file(root, path, publication["expected"], _blob(repo, publication["oid"]), retained)
    pending.pop("publication")
    if report is not None:
        state["conflicts"] = [report]
        return _save(meta, state, "conflict", "PUBLICATION_CONFLICT")
    pending.setdefault("finished", []).append(path)
    _save(meta, state, "offline", "APPLY_PENDING")
    return None


def _pending_apply(root: Path, meta: Path, repo: Path, state: dict) -> dict | None:
    pending = state["_pending"]
    if state["conflicts"]:
        return _save(meta, state, "conflict", "PUBLICATION_CONFLICT")
    if "publication" in pending:
        result = _continue_publication(root, meta, repo, state)
        if result is not None:
            return result
    target = _tree(repo, pending["target"])
    expected = pending["expected"]
    finished = set(pending.get("finished", ()))
    for path in sorted(expected.keys() | target.keys()):
        if path in finished:
            continue
        oid = target.get(path)
        data = _blob(repo, oid)
        if expected.get(path) == _digest(data):
            continue
        _prepare_publication(meta, state, path, expected.get(path), oid)
        result = _continue_publication(root, meta, repo, state)
        if result is not None:
            return result
    state.pop("_pending")
    return None


def _begin_apply(meta: Path, state: dict, expected: dict, target: str) -> None:
    state["_pending"] = {"expected": expected, "target": target}
    state["localCommit"] = target
    state.pop("_mergeExpected", None)
    state.pop("_mergeStart", None)
    _save(meta, state, "offline", "APPLY_PENDING")


def _begin_merge_apply(meta: Path, repo: Path, state: dict, revision: str) -> None:
    # Keep the merge checkpoint until every read needed to start publication succeeds.
    state["contentHash"] = _target_hash(_tree(repo, revision))
    _begin_apply(meta, state, state["_mergeExpected"], revision)


def _initial_state(root: Path, meta: Path, repo: Path, device: str) -> dict:
    state = _state(device)
    target = _tree(repo, "HEAD")
    _validate_combined_paths(_snapshot(root), target)
    for area in AREAS:
        _directory(root / area, create=True)
    revision = _rev(repo)
    state.update(localCommit=revision, remoteCommit=revision, contentHash=_target_hash(target))
    # Treat the shared baseline as incoming. Existing local-only files remain available.
    _begin_apply(meta, state, {}, revision)
    return state


def _merge_reports(root: Path, repo: Path, state: dict) -> list[dict]:
    existing = {report["path"]: report for report in state["conflicts"]}
    return [
        existing[path] if path in existing else _conflict_report(
            root, path, "git", _blob(repo, stages.get(2)), _blob(repo, stages.get(3)),
            base=_blob(repo, stages.get(1)),
        )
        for path, stages in _index_conflicts(repo).items()
    ]


def _sync(root: Path, meta: Path, repo: Path, state: dict) -> dict:
    if "_pending" in state:
        result = _pending_apply(root, meta, repo, state)
        if result is not None:
            return result
        _save(meta, state, "offline", "APPLY_COMPLETE")

    merge_head = _rev(repo, "MERGE_HEAD")
    if merge_head:
        state["conflicts"] = _merge_reports(root, repo, state)
        if state["conflicts"]:
            return _save(meta, state, "conflict", "GIT_CONFLICT")
        _commit(repo, "Merge development workspace documents")
        _begin_merge_apply(meta, repo, state, _rev(repo))
        return _sync(root, meta, repo, state)
    if "_mergeExpected" in state:
        # The merge may have completed before its publication state was saved.
        revision = _rev(repo)
        if revision != state["_mergeStart"]:
            _begin_merge_apply(meta, repo, state, revision)
            return _sync(root, meta, repo, state)
        state.pop("_mergeExpected")
        state.pop("_mergeStart")

    contents = _snapshot(root)
    _capture(repo, contents)
    local = _rev(repo)
    state["localCommit"] = local
    state["contentHash"] = _target_hash(_tree(repo, "HEAD"))
    fetched = run_git(repo, "fetch", "--no-tags", "origin", "refs/heads/main", check=False)
    if fetched.returncode:
        return _save(meta, state, "offline", "FETCH_FAILED")
    remote = _rev(repo, "FETCH_HEAD")
    state["remoteCommit"] = remote
    incoming = _tree(repo, remote)
    _validate_combined_paths(contents, incoming)
    if local != remote:
        state["_mergeExpected"] = _hashes(contents)
        state["_mergeStart"] = local
        _save(meta, state, "offline", "MERGE_PENDING")
        merge = run_git(repo, "merge", "--no-edit", "--no-gpg-sign", "--no-verify-signatures", remote, check=False)
        if merge.returncode:
            if not _rev(repo, "MERGE_HEAD"):
                _identity(repo)
                raise SyncError("MERGE_FAILED")
            state["conflicts"] = _merge_reports(root, repo, state)
            if not state["conflicts"]:
                raise SyncError("MERGE_FAILED")
            return _save(meta, state, "conflict", "GIT_CONFLICT")
        local = _rev(repo)
        _begin_merge_apply(meta, repo, state, local)
        result = _pending_apply(root, meta, repo, state)
        if result is not None:
            return result
        _save(meta, state, "offline", "APPLY_COMPLETE")

    if local != remote:
        pushed = run_git(repo, "push", "--no-verify", "origin", "HEAD:refs/heads/main", check=False)
        if pushed.returncode:
            return _save(meta, state, "offline", "PUSH_FAILED")
    state.update(
        conflicts=[], localCommit=local, remoteCommit=local, lastSuccessAt=_now(),
        contentHash=_target_hash(_tree(repo, "HEAD")),
    )
    return _save(meta, state, "synced", "SYNCED")


def _validate_combined_paths(local: dict, remote: dict) -> None:
    paths: dict[str, str] = {}
    files = local.keys() | remote.keys()
    for path in files:
        _register(path, paths)
        if any(parent.as_posix() in files for parent in PurePosixPath(path).parents):
            raise SyncError("PATH_TYPE_COLLISION")


def sync_once(root: Path) -> dict:
    try:
        root, meta, config = _workspace(root)
        with _lock(meta):
            state = _load(meta / "state.json") or _state(config["device"])
            try:
                repo = _repo(meta)
                if state["localCommit"] is None:
                    state = _initial_state(root, meta, repo, config["device"])
                return _sync(root, meta, repo, state)
            except (SyncError, OSError, ValueError, KeyError, TypeError) as error:
                return _save(meta, state, "error", _problem(error))
    except (SyncError, OSError, ValueError, KeyError, TypeError) as error:
        return dict(get_status(root), status="error", message=_problem(error))


def initialize(root: Path, remote: str, device: str) -> dict:
    try:
        if not isinstance(device, str) or not 1 <= len(device) <= 80 or not device.isprintable():
            raise SyncError("INVALID_DEVICE")
        if not isinstance(remote, str) or not remote or remote.startswith("-") or not remote.isprintable():
            raise SyncError("INVALID_REMOTE")
        if "://" in remote and not remote.startswith("ssh://"):
            raise SyncError("INVALID_REMOTE")
        if not re.match(r"^(?:ssh://|[^/\\]+@[^/\\]+:|[^/\\:]{2,}:)", remote):
            remote = str(Path(remote).absolute())
        root = _root(root, create=True)
        meta = root / ".workspace"
        _directory(meta, create=True)
        with _lock(meta):
            desired = {"device": device, "remote": remote}
            config = _load(meta / "config.json")
            if config is not None and config != desired:
                raise SyncError("ALREADY_INITIALIZED")
            repo = meta / "repository"
            if config is not None and _info(repo) is not None:
                repo = _repo(meta)
                state = _load(meta / "state.json") or _state(device)
                if state["localCommit"] is None:
                    state = _initial_state(root, meta, repo, device)
                return _sync(root, meta, repo, state)
            version = run_git(meta, "--version").stdout.decode()
            match = re.search(r"\b(\d+)\.(\d+)", version)
            if match is None or tuple(map(int, match.groups())) < MIN_GIT:
                raise SyncError("GIT_VERSION_REQUIRED")
            original = _snapshot(root)
            if _info(repo) is not None:
                raise SyncError("REPOSITORY_EXISTS")
            with tempfile.TemporaryDirectory(dir=meta, prefix="clone-") as directory:
                temporary = Path(directory) / "repository"
                result = run_git(
                    meta, "clone", "--no-local", "--no-checkout", "--single-branch", "--branch", "main",
                    "--no-tags", "--", remote, str(temporary), check=False,
                )
                if result.returncode:
                    raise SyncError("CLONE_FAILED")
                target = _tree(temporary, "HEAD")
                _validate_combined_paths(original, target)
                run_git(temporary, "reset", "--hard", "HEAD")
                write_json(meta / "config.json", desired)
                os.rename(temporary, repo)
            return _sync(root, meta, repo, _initial_state(root, meta, repo, device))
    except (SyncError, OSError, ValueError, KeyError, TypeError) as error:
        return dict(get_status(root), status="error", device=device, message=_problem(error))


def resolve(root: Path, path: str, choice: str) -> dict:
    try:
        _parts(path)
        if choice not in {"local", "remote", "edited"}:
            raise SyncError("INVALID_CHOICE")
        root, meta, config = _workspace(root)
        with _lock(meta):
            repo = _repo(meta)
            state = _load(meta / "state.json") or _state(config["device"])
            report = next((entry for entry in state["conflicts"] if entry["path"] == path), None)
            if report is None:
                raise SyncError("NO_SUCH_CONFLICT")
            current = _read(_document(root, path))
            if choice == "edited" and current is None:
                raise SyncError("EDITED_FILE_REQUIRED")
            if report["kind"] == "git":
                stages = _index_conflicts(repo).get(path)
                if stages is None:
                    raise SyncError("NO_SUCH_CONFLICT")
                data = _blob(repo, stages.get(3 if choice == "remote" else 2))
                if choice == "edited":
                    data = current
                _stage(repo, path, data)
                state["_mergeExpected"][path] = _digest(current)
            else:
                pending = state["_pending"]
                if choice == "remote" or report.get("localFromHistory") and choice == "local":
                    tree = _tree(repo, pending["target"])
                    oid = tree.get(path)
                    if choice == "local":
                        data = current
                        if current is None or current == _blob(repo, oid):
                            data = _history_draft(root, report["retainedCopy"], path)
                        oid = _store_blob(repo, data)
                    state["conflicts"].remove(report)
                    _prepare_publication(meta, state, path, _digest(current), oid)
                    return _sync(root, meta, repo, state)
                pending.setdefault("finished", []).append(path)
            state["conflicts"].remove(report)
            _save(meta, state, "conflict", "RESOLUTION_SAVED")
            return _sync(root, meta, repo, state)
    except (SyncError, OSError, ValueError, KeyError, TypeError) as error:
        return dict(get_status(root), status="error", message=_problem(error))


def _history_path(root: Path, relative: str, document: str, *, create: bool = False) -> Path:
    parts = tuple(relative.split("/"))
    if (
        len(parts) != 3 or parts[0] != "历史" or not re.fullmatch(r"[0-9a-f]{32}", parts[1])
        or parts[2] != _parts(document)[-1]
    ):
        raise SyncError("INVALID_METADATA")
    parent = root / parts[0]
    child = parent / parts[1]
    if not _directory(parent, create=create) or not _directory(child, create=create):
        raise SyncError("HISTORY_DRAFT_MISSING")
    return child / parts[2]


def _history_draft(root: Path, relative: str, document: str) -> bytes:
    data = _read(_history_path(root, relative, document))
    if data is None:
        raise SyncError("HISTORY_DRAFT_MISSING")
    return data
