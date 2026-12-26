#!/usr/bin/env python3
"""Follow local main through a trusted refresh driver; state is atomic JSON in --state."""

import argparse, fcntl, json, os, signal, subprocess, sys, tempfile  # noqa: I001
from pathlib import Path

SCHEMA = 1
GIT_TIMEOUT = 15.0
TIMEOUTS = {
    "current": 15.0,
    "stage": 900.0,
    "idle": 30.0,
    "activate": 120.0,
    "health": 30.0,
    "rollback": 120.0,
}


class RefreshError(Exception):
    def __init__(self, code, detail):
        super().__init__(detail)
        self.code, self.detail = code, detail


def _stop(_signum, _frame):
    raise KeyboardInterrupt


def _run(argv, timeout, capture=False, env=None):
    try:
        proc = subprocess.Popen(
            argv,
            stdout=subprocess.PIPE if capture else subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            text=True,
            encoding="utf-8",
            errors="replace",
            shell=False,
            start_new_session=True,
            env=env,
        )
    except OSError:
        return "disconnected", None, ""
    try:
        out, _ = proc.communicate(timeout=timeout)
        return ("ok" if proc.returncode == 0 else "nonzero"), proc.returncode, out or ""
    except subprocess.TimeoutExpired:
        kind = "timeout"
    except KeyboardInterrupt:
        kind = "interrupted"
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except OSError:
        proc.kill()
    try:
        proc.communicate(timeout=5)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait()
    return kind, None, ""


def _main_sha(repo):
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    argv = [
        "git",
        "--no-optional-locks",
        "-C",
        str(repo),
        "rev-parse",
        "--verify",
        "refs/heads/main^{commit}",
    ]
    kind, _, out = _run(argv, GIT_TIMEOUT, True, env)
    lines = out.splitlines()
    if kind != "ok" or len(lines) != 1 or not lines[0].strip():
        raise RefreshError(
            "main_unavailable", "committed local refs/heads/main is unavailable"
        )
    return lines[0].strip()


def _current(driver):
    kind, _, out = _run([str(driver), "current"], TIMEOUTS["current"], True)
    lines = out.splitlines()
    value = lines[0].strip() if len(lines) == 1 else ""
    if kind != "ok" or not value or len(value) > 256:
        raise RefreshError("current_failed", f"driver current failed: {kind}")
    return value


def _call(driver, verb, *args):
    return _run([str(driver), verb, *args], TIMEOUTS[verb])[:2]


def _load(path):
    empty = {"schemaVersion": SCHEMA, "staged": [], "blocked": {}, "pending": None}
    if not path.exists():
        return empty
    try:
        state = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise RefreshError("state_invalid", str(exc)) from exc
    pending = state.get("pending") if isinstance(state, dict) else None
    pending_ok = pending is None or (
        isinstance(pending, dict)
        and pending.get("action") in {"stage", "activate", "rollback"}
        and isinstance(pending.get("target"), str)
        and pending["target"]
        and isinstance(pending.get("old"), str)
        and pending["old"]
    )
    if not (
        isinstance(state, dict)
        and state.get("schemaVersion") == SCHEMA
        and isinstance(state.get("staged"), list)
        and isinstance(state.get("blocked"), dict)
        and pending_ok
    ):
        raise RefreshError("state_invalid", "state schema is invalid")
    return state


def _save(path, state):
    tmp = None
    try:
        fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".state.", text=True)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(
                state,
                handle,
                ensure_ascii=False,
                sort_keys=True,
                separators=(",", ":"),
                allow_nan=False,
            )
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
    except Exception as exc:
        if tmp:
            try:
                os.unlink(tmp)
            except OSError:
                pass
        raise RefreshError("state_write_failed", str(exc)) from exc


def _out(path, state, status, ok=True, **extra):
    _save(path, state)
    return {
        "schemaVersion": SCHEMA,
        "ok": ok,
        "status": status,
        "state": str(path),
        **extra,
    }


def _block(state, sha, reason):
    state["blocked"][sha] = reason


def _health(driver, sha):
    return _call(driver, "health", sha) == ("ok", 0)


def _rollback(driver, state, path, target, old, reason):
    state["pending"] = {
        "action": "rollback",
        "target": target,
        "old": old,
        "phase": "rollback",
    }
    _save(path, state)
    rb, _ = _call(driver, "rollback", old)
    hk, hc = _call(driver, "health", old)
    _block(state, target, reason)
    health = "ok" if (hk, hc) == ("ok", 0) else (hk if hk != "ok" else hc)
    if health == "ok":
        state["pending"] = None
        status = "rolled_back"
    else:
        state["pending"]["outcome"] = {"rollback": rb, "health": health}
        status = "rollback_failed"
    return _out(
        path,
        state,
        status,
        False,
        target=target,
        old=old,
        reason=reason,
        rollback=rb,
        health=health,
    )


def _reconcile(driver, state, path, main, running):
    pending = state["pending"]
    action, target, old = pending["action"], pending["target"], pending["old"]
    if action == "stage":
        state["pending"] = None
        _block(state, target, f"stage_{pending.get('outcome', 'interrupted')}")
        return _out(
            path,
            state,
            "blocked",
            False,
            main=main,
            running=running,
            target=target,
            recovered=True,
        )
    reason = "activation_interrupted" if action == "activate" else "activation_failed"
    if running == target:
        if action == "activate" and _health(driver, target):
            if target not in state["staged"]:
                state["staged"].append(target)
            state["pending"] = None
            return _out(
                path,
                state,
                "recovered_active",
                main=main,
                running=target,
                target=target,
                old=old,
            )
        return _rollback(driver, state, path, target, old, "activation_failed")
    if running == old:
        if _health(driver, old):
            state["pending"] = None
            _block(state, target, reason)
            status = "blocked" if action == "activate" else "rolled_back"
            return _out(
                path,
                state,
                status,
                False,
                main=main,
                running=old,
                target=target,
                reason=reason,
                recovered=True,
            )
        return _rollback(driver, state, path, target, old, reason)
    return _out(
        path,
        state,
        "reconcile_required",
        False,
        main=main,
        running=running,
        target=target,
        old=old,
        pending=pending,
    )


def refresh(repo, state_dir, driver):
    state_dir.mkdir(parents=True, exist_ok=True)
    path = state_dir / "state.json"
    fd = os.open(state_dir / "refresh.lock", os.O_CREAT | os.O_RDWR, 0o600)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return {
                "schemaVersion": SCHEMA,
                "ok": True,
                "status": "busy",
                "state": str(path),
            }
        os.ftruncate(fd, 0)
        os.write(fd, f"{os.getpid()}\n".encode())
        state, main, running = _load(path), _main_sha(repo), _current(driver)
        if state["pending"]:
            return _reconcile(driver, state, path, main, running)
        if main in state["blocked"]:
            return _out(
                path,
                state,
                "blocked",
                False,
                main=main,
                running=running,
                target=main,
                reason=state["blocked"][main],
            )
        if running == main:
            return _out(path, state, "up_to_date", main=main, running=running)
        target, old = main, running
        if target not in state["staged"]:
            state["pending"] = {
                "action": "stage",
                "target": target,
                "old": old,
                "phase": "stage",
            }
            _save(path, state)
            kind, _ = _call(driver, "stage", target)
            if kind == "ok":
                state["staged"].append(target)
                state["pending"] = None
                _save(path, state)
            else:
                state["pending"] = None
                _block(
                    state,
                    target,
                    "stage_failed" if kind == "nonzero" else f"stage_{kind}",
                )
                return _out(
                    path,
                    state,
                    "stage_failed" if kind == "nonzero" else "stage_uncertain",
                    False,
                    main=main,
                    running=running,
                    target=target,
                    reason=state["blocked"][target],
                )
        kind, code = _call(driver, "idle")
        if kind == "nonzero":
            return _out(
                path,
                state,
                "idle",
                main=main,
                running=running,
                target=target,
                idleCode=code,
            )
        if kind != "ok":
            return _out(
                path,
                state,
                "idle_error",
                False,
                main=main,
                running=running,
                target=target,
                reason=f"idle_{kind}",
            )
        main_now, running_now = _main_sha(repo), _current(driver)
        if main_now != target:
            return _out(
                path,
                state,
                "main_changed",
                main=main_now,
                running=running_now,
                target=target,
            )
        if running_now != old:
            if running_now == target:
                return _out(
                    path, state, "up_to_date", main=main_now, running=running_now
                )
            return _out(
                path,
                state,
                "running_changed",
                main=main_now,
                running=running_now,
                previousRunning=old,
            )
        state["pending"] = {
            "action": "activate",
            "target": target,
            "old": old,
            "phase": "activate",
        }
        _save(path, state)
        kind, _ = _call(driver, "activate", target)
        if kind == "nonzero":
            return _rollback(driver, state, path, target, old, "activate_failed")
        if kind != "ok":
            state["pending"]["outcome"] = kind
            _save(path, state)
            return _out(
                path,
                state,
                "activation_uncertain",
                False,
                main=main,
                running=old,
                target=target,
                old=old,
                pending=state["pending"],
                reason=f"activate_{kind}",
            )
        state["pending"]["phase"] = "health"
        _save(path, state)
        kind, _ = _call(driver, "health", target)
        if kind == "ok":
            state["pending"] = None
            return _out(
                path,
                state,
                "activated",
                main=main,
                running=target,
                target=target,
                old=old,
            )
        return _rollback(
            driver,
            state,
            path,
            target,
            old,
            "health_failed" if kind == "nonzero" else f"health_{kind}",
        )
    finally:
        fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)


class _Parser(argparse.ArgumentParser):
    def error(self, message):
        raise ValueError(message)


def _emit(payload):
    sys.stdout.write(
        json.dumps(
            payload,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
            allow_nan=False,
        )
        + "\n"
    )
    sys.stdout.flush()


def main(argv=None):
    try:
        signal.signal(signal.SIGTERM, _stop)
        parser = _Parser(
            description="Safely follow committed local main through a trusted Dawn driver."
        )
        parser.add_argument("--repo", required=True)
        parser.add_argument("--state", required=True)
        parser.add_argument("--driver", required=True)
        args = parser.parse_args(argv)
        repo, state_dir, driver = Path(args.repo), Path(args.state), Path(args.driver)
        if not repo.is_absolute() or not repo.is_dir():
            raise RefreshError("invalid_repo", "--repo must be an absolute directory")
        if (
            not driver.is_absolute()
            or not driver.is_file()
            or not os.access(driver, os.X_OK)
        ):
            raise RefreshError(
                "invalid_driver", "--driver must be an absolute executable file"
            )
        result = refresh(repo, state_dir, driver)
        _emit(result)
        return 0 if result.get("ok") is True else 1
    except (ValueError, RefreshError, KeyboardInterrupt) as exc:
        code = (
            "interrupted"
            if isinstance(exc, KeyboardInterrupt)
            else getattr(exc, "code", "invalid_arguments")
        )
        detail = (
            "interrupted"
            if isinstance(exc, KeyboardInterrupt)
            else getattr(exc, "detail", str(exc))
        )
        _emit(
            {
                "schemaVersion": SCHEMA,
                "ok": False,
                "status": "error",
                "error": code,
                "detail": detail,
            }
        )
        return (
            2 if code in {"invalid_arguments", "invalid_repo", "invalid_driver"} else 1
        )
    except Exception as exc:  # noqa: BLE001 - CLI always returns JSON
        _emit(
            {
                "schemaVersion": SCHEMA,
                "ok": False,
                "status": "error",
                "error": "internal_error",
                "detail": f"{type(exc).__name__}: {exc}",
            }
        )
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
