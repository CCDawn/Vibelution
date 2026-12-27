"""Exercise the candidate backend before replacing a serving workbench."""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
from pathlib import Path


class WorkbenchPreflightError(RuntimeError):
    """The candidate cannot serve requests. Leave the serving instance alone."""


def _check_requests() -> None:
    # No lifespan: don't run migrations, recovery, workers or background jobs.
    # Use the real HTTP middleware stack, including Starlette's AnyIO streams.
    import asyncio

    import httpx

    from core.web.app import app
    from core.web.control import CONTROL_TOKEN_HEADER, get_control_token
    from core.web.routes.config import router

    app.include_router(router, prefix="/api")
    app.state.web_bootstrap_routes_registered = True

    async def check() -> None:
        transport = httpx.ASGITransport(app=app, client=("127.0.0.1", 1))
        async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1", trust_env=False) as client:
            for path, key in (("/api/health", "status"), ("/api/config/bootstrap", "language")):
                response = await client.get(path, headers={CONTROL_TOKEN_HEADER: get_control_token()})
                response.raise_for_status()
                value = response.json().get(key)
                if not value or (key == "status" and value != "ok"):
                    raise RuntimeError(f"Invalid response from {path}")

    asyncio.run(check())
    print("workbench-http-ok")


def preflight_workbench(root: Path, python: str = sys.executable) -> None:
    """Use the actual backend interpreter and import path, with disposable state."""
    from scripts.windowless_subprocess import no_window_subprocess_kwargs

    with tempfile.TemporaryDirectory(prefix="vibelution-probe-") as temp:
        base = Path(temp)
        config = base / "config"
        config.mkdir()
        (config / "config.toml").touch()
        env = {k: v for k, v in os.environ.items() if not k.startswith("VIBELUTION_")}
        env.update(
            HOME=temp, USERPROFILE=temp, LOCALAPPDATA=temp, APPDATA=temp,
            XDG_DATA_HOME=temp, XDG_CONFIG_HOME=temp, XDG_CACHE_HOME=temp,
            VIBELUTION_WORKSPACE_ROOT=str(root.resolve()),
            VIBELUTION_DATA_HOME=str(base / "data"),
            VIBELUTION_PROJECTS_HOME=str(base / "projects"),
            VIBELUTION_CONFIG_HOME=str(config),
            VIBELUTION_CONFIG_PATH=str(config / "config.toml"),
        )
        try:
            result = subprocess.run(
                [python, "-B", "-c", "from core.launcher.workbench_preflight import _check_requests; _check_requests()"],
                cwd=root, env=env, timeout=30, check=False,
                stdin=subprocess.DEVNULL, capture_output=True, **no_window_subprocess_kwargs(),
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise WorkbenchPreflightError("工作台启动预检超时或无法运行，请检查目标 Python 环境。") from exc
        if result.returncode or b"workbench-http-ok" not in result.stdout.splitlines():
            raise WorkbenchPreflightError("工作台请求预检失败，请检查目标 Python 环境中的 FastAPI、Starlette 和 AnyIO 依赖。")


if __name__ == "__main__":
    try:
        preflight_workbench(Path.cwd())
    except WorkbenchPreflightError as exc:
        sys.exit(str(exc))
    print("Workbench preflight passed: /api/health, /api/config/bootstrap")
