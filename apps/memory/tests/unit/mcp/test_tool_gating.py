"""The registered MCP tool set IS the **Memory mode**.

``tree.mcp.server`` reads the mode ONCE at import and registers tools as a side
effect, so each mode boots in its own fresh interpreter (cached).
"""

import json
import os
import subprocess
import sys
import textwrap
from functools import lru_cache
from typing import Any

import pytest

_GRAPH_ONLY_TOOLS = {
    "deep_search_memory",
    "query_memory",
    "review_confirm",
    "review_list_pending",
    "review_reject",
}

_HEAVY_MODULES = [
    "umap",
    "sklearn",
    "modal",
    "tree.models.modal_embedding",
    "tree.models.modal_llm",
]

_MARKER = "__PROBE__"

_PROBE = textwrap.dedent(
    f"""
    import asyncio, json, sys
    import tree.mcp.server as server


    async def probe():
        return {{
            "parameters": {{
                t.name: sorted(t.parameters["properties"])
                for t in await server.mcp.list_tools()
            }},
            "instructions": server.mcp.instructions,
            "heavy_modules": [m for m in {_HEAVY_MODULES!r} if m in sys.modules],
        }}

    print("{_MARKER}" + json.dumps(asyncio.run(probe())))
    """
)


@lru_cache(maxsize=2)
def _probe(mode: str) -> dict[str, Any]:
    """Boot a server in ``mode`` in a fresh interpreter and report its surface."""

    result = subprocess.run(
        [sys.executable, "-c", _PROBE],
        capture_output=True,
        text=True,
        env={**os.environ, "TREE_MEMORY__MODE": mode},
    )
    assert result.returncode == 0, (
        f"importing tree.mcp.server in {mode} mode failed: {result.stderr}"
    )
    payload = next(
        line for line in result.stdout.splitlines() if line.startswith(_MARKER)
    )
    return json.loads(payload.removeprefix(_MARKER))


def test_graphrag_adds_exactly_the_graph_tools_to_the_rag_tools() -> None:
    rag, graphrag = (set(_probe(mode)["parameters"]) for mode in ("rag", "graphrag"))

    assert {"search_memory", "ingest_url", "visualize_memory_structure"} <= rag
    assert rag < graphrag
    assert graphrag - rag == _GRAPH_ONLY_TOOLS


@pytest.mark.parametrize("tool", ["search_memory", "visualize_memory_structure"])
def test_only_graphrag_advertises_graph_expansion(tool: str) -> None:
    assert "max_hops" not in _probe("rag")["parameters"][tool]
    assert "max_hops" in _probe("graphrag")["parameters"][tool]


def test_the_rag_instructions_name_no_unregistered_tool() -> None:
    instructions = _probe("rag")["instructions"]

    assert "search_memory" in instructions
    assert not [tool for tool in _GRAPH_ONLY_TOOLS if tool in instructions]


@pytest.mark.parametrize("mode", ["rag", "graphrag"])
def test_booting_imports_no_heavy_module(mode: str) -> None:
    """Each costs seconds to import, against Horizon's 60 s readiness window."""

    assert _probe(mode)["heavy_modules"] == []
