"""The verifier's own processes: a private Prefect server, the serve worker, MCP.

Why a PRIVATE Prefect server: the Docker ``prefect-worker`` serves the same
deployment names from the ``main`` checkout baked into its image, and Prefect's
runners race to claim a run. On a server only the verifier
knows about, the serve process started here — from the working tree — is the only
runner, so a verify run always tests the code you changed.

Each child gets an EXPLICIT env (the isolation variables + the private
``PREFECT_API_URL``), never ``make``'s, and writes its log to the run directory.
Every child shares the run's own ``PREFECT_HOME`` and result storage too:
Prefect persists cached task results (``embed-children``) there, and the shared
``~/.prefect/storage`` would let a rerun skip embedding — no Voyage call, no
cost, the embedding path never exercised.

The run and each child are recorded in the run directory (``tree.verify.leftovers``),
so a run that is killed leaves a list of exactly what to stop. ``stop`` removes
that record and the private ``PREFECT_HOME``; the logs stay.
"""

import asyncio
import logging
import os
import socket
import subprocess
import sys
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import IO

import httpx

from tree.verify.leftovers import (
    SCRATCH_DIR,
    VERIFIER,
    record_child,
    remove_scratch,
)

logger = logging.getLogger(__name__)

APP_DIR = Path(__file__).resolve().parents[3]
"""``apps/memory`` — the cwd every child runs from (``make memory-*`` does the same)."""

OFFLINE_DEPLOYMENT = "offline-pipeline/offline-pipeline"

_PREFECT_BOOT_TIMEOUT_S = 120
_SERVE_BOOT_TIMEOUT_S = 240
_MCP_BOOT_TIMEOUT_S = 180
_STOP_TIMEOUT_S = 20


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


class _Child:
    def __init__(self, name: str, popen: subprocess.Popen[bytes], log: IO[bytes]):
        self.name = name
        self.popen = popen
        self.log = log

    def alive(self) -> bool:
        return self.popen.poll() is None


class Stack:
    """Start / stop the verifier's processes; every child logs to ``run_dir``."""

    def __init__(self, run_dir: Path, env: dict[str, str]) -> None:
        self.run_dir = run_dir
        home = run_dir / SCRATCH_DIR
        home.mkdir(parents=True, exist_ok=True)
        record_child(run_dir, VERIFIER, os.getpid())
        self.env = {
            **env,
            "PREFECT_HOME": str(home),
            "PREFECT_RESULTS_LOCAL_STORAGE_PATH": str(home / "storage"),
        }
        self.prefect_api_url: str | None = None
        self.mcp_url: str | None = None
        self._children: list[_Child] = []

    def _spawn(self, name: str, cmd: list[str], env: dict[str, str]) -> _Child:
        log = (self.run_dir / f"{name}.log").open("wb")
        popen = subprocess.Popen(  # noqa: S603
            cmd, cwd=APP_DIR, env=env, stdout=log, stderr=subprocess.STDOUT
        )
        child = _Child(name, popen, log)
        self._children.append(child)
        record_child(self.run_dir, name, popen.pid)
        logger.info("Started %s (pid %d), log: %s", name, popen.pid, log.name)
        return child

    def log_text(self, name: str) -> str:
        path = self.run_dir / f"{name}.log"
        return path.read_text(errors="replace") if path.exists() else ""

    def stop(self) -> None:
        """Terminate every child, newest first; kill what ignores SIGTERM.

        Then drop the run's scratch state; its logs and report stay.
        """

        for child in reversed(self._children):
            if child.alive():
                child.popen.terminate()
                try:
                    child.popen.wait(timeout=_STOP_TIMEOUT_S)
                except subprocess.TimeoutExpired:
                    child.popen.kill()
                    child.popen.wait()
            child.log.close()
            logger.info("Stopped %s", child.name)
        self._children.clear()
        remove_scratch(self.run_dir)

    async def _wait(
        self,
        child: _Child,
        ready: Callable[[], Awaitable[bool]],
        timeout_s: int,
        what: str,
    ) -> None:
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout_s
        while loop.time() < deadline:
            if not child.alive():
                raise RuntimeError(
                    f"{child.name} exited with code {child.popen.returncode} before "
                    f"{what}; see {self.run_dir / (child.name + '.log')}"
                )
            if await ready():
                return
            await asyncio.sleep(2)
        raise TimeoutError(
            f"{child.name} did not become ready ({what}) within {timeout_s}s; see "
            f"{self.run_dir / (child.name + '.log')}"
        )

    async def start_prefect(self) -> str:
        """A throwaway Prefect server: free port, its own ``PREFECT_HOME``."""

        port = free_port()
        env = {
            **self.env,
            "PREFECT_SERVER_ANALYTICS_ENABLED": "false",
            "PREFECT_UI_ENABLED": "false",
        }
        env.pop("PREFECT_API_URL", None)
        env.pop("PREFECT_API_KEY", None)
        prefect_bin = str(Path(sys.executable).parent / "prefect")
        child = self._spawn(
            "prefect-server",
            [
                prefect_bin,
                "server",
                "start",
                "--host",
                "127.0.0.1",
                "--port",
                str(port),
            ],
            env,
        )
        url = f"http://127.0.0.1:{port}/api"

        async def ready() -> bool:
            try:
                async with httpx.AsyncClient(timeout=3) as http:
                    return (await http.get(f"{url}/health")).status_code == 200
            except httpx.HTTPError:
                return False

        await self._wait(child, ready, _PREFECT_BOOT_TIMEOUT_S, "health 200")
        self.prefect_api_url = url
        self.env["PREFECT_API_URL"] = url
        self.env.pop("PREFECT_API_KEY", None)
        return url

    async def start_serve(self, extra_env: dict[str, str] | None = None) -> None:
        """``python -m tree.orchestrator`` from the working tree, on the private server."""

        assert self.prefect_api_url, "start_prefect() first"
        child = self._spawn(
            "serve",
            [sys.executable, "-m", "tree.orchestrator"],
            {**self.env, **(extra_env or {})},
        )

        async def ready() -> bool:
            from prefect.client.orchestration import get_client

            try:
                async with get_client() as client:
                    await client.read_deployment_by_name(OFFLINE_DEPLOYMENT)
                return True
            except Exception:  # noqa: BLE001
                return False

        await self._wait(child, ready, _SERVE_BOOT_TIMEOUT_S, "deployments registered")

    async def start_mcp(self) -> str:
        """The FastMCP server over streamable HTTP on a free port."""

        port = free_port()
        child = self._spawn(
            "mcp",
            [sys.executable, "scripts/serve_mcp.py", "--transport", "streamable-http"],
            {**self.env, "FASTMCP_HOST": "127.0.0.1", "FASTMCP_PORT": str(port)},
        )
        url = f"http://127.0.0.1:{port}/mcp"

        async def ready() -> bool:
            try:
                async with httpx.AsyncClient(timeout=3) as http:
                    await http.get(url)
                return True
            except httpx.HTTPError:
                return False

        await self._wait(child, ready, _MCP_BOOT_TIMEOUT_S, "HTTP port open")
        self.mcp_url = url
        return url


def child_env(isolation: dict[str, str]) -> dict[str, str]:
    """This process's env (keys from ``.env``) with the isolation variables on top."""

    return {**os.environ, **isolation}
