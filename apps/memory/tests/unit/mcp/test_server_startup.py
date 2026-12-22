"""The MCP server boot: entrypoint loading and the index bootstrap."""

import subprocess
import sys
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest

from tree.mcp import server as server_module

_SERVER_PY = Path(server_module.__file__).resolve()


def test_entrypoint_loaded_by_path_registers_all_tools() -> None:
    """Horizon loads ``server.py:mcp`` BY FILE PATH, as a module named ``server``.

    The tool modules register on ``tree.mcp.server.mcp``, so the path-loaded
    object must be that same instance, or the deployed server serves 0 tools.
    A fresh interpreter keeps this process's own import from masking it.
    """

    probe = (
        "import importlib.util, asyncio, sys;"
        f"spec = importlib.util.spec_from_file_location('server', r'{_SERVER_PY}');"
        "mod = importlib.util.module_from_spec(spec);"
        "sys.modules['server'] = mod;"
        "spec.loader.exec_module(mod);"
        "import tree.mcp.server as pkg;"
        "a = len(asyncio.run(mod.mcp.list_tools()));"
        "b = len(asyncio.run(pkg.mcp.list_tools()));"
        "assert a == b and a > 0, f'path-loaded={a} package={b}'"
    )

    result = subprocess.run(
        [sys.executable, "-c", probe], capture_output=True, text=True
    )

    assert result.returncode == 0, (
        f"entrypoint path-load lost its tools: {result.stderr}"
    )


@pytest.mark.parametrize("skip", [True, False])
async def test_the_index_bootstrap_runs_unless_it_is_skipped(
    mocker, skip: bool
) -> None:
    client = MagicMock(close=AsyncMock())
    for name in ("configure_opik", "flush_opik", "get_llm", "get_embedding_model"):
        mocker.patch.object(server_module, name)
    mocker.patch.object(server_module, "init_mongodb", AsyncMock(return_value=client))
    bootstrap = [
        mocker.patch.object(server_module, name, new_callable=AsyncMock)
        for name in ("ensure_indexes", "assert_settings_match_live_vector_index")
    ]
    mocker.patch.object(server_module.settings, "mcp_skip_index_bootstrap", skip)

    async with server_module.app_lifespan(server_module.mcp):
        pass

    assert [step.await_count for step in bootstrap] == ([0, 0] if skip else [1, 1])
    client.close.assert_awaited_once()
