"""Paths that do not cluster must not pay for ``import umap`` (~40 s when cold).

Each probe runs in a fresh interpreter, as this one may have loaded the stack.
"""

import json
import os
import subprocess
import sys
import textwrap

import pytest

_CLUSTERING_STACK = {"umap", "sklearn", "numba", "pynndescent"}


def _run_probe(source: str, **env: str) -> dict:
    """Run ``source``, which prints JSON last, in a fresh interpreter."""

    result = subprocess.run(
        [sys.executable, "-c", textwrap.dedent(source)],
        capture_output=True,
        text=True,
        env={**os.environ, **env},
    )
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout.splitlines()[-1])


@pytest.mark.parametrize("mode", ["rag", "graphrag"])
def test_no_entry_point_imports_the_clustering_stack(mode: str) -> None:
    probe = _run_probe(
        """
        import json, sys
        import tree.mcp.server, tree.orchestrator
        print(json.dumps({"loaded": list(sys.modules)}))
        """,
        TREE_MEMORY__MODE=mode,
    )

    assert "tree.memory.clustering.core" in probe["loaded"]
    assert _CLUSTERING_STACK.isdisjoint(probe["loaded"])


def test_a_corpus_too_small_to_cluster_is_skipped_before_the_import() -> None:
    probe = _run_probe(
        """
        import asyncio, json, sys
        from unittest.mock import AsyncMock, MagicMock

        from beanie import PydanticObjectId

        import tree.memory.pipeline as pipeline
        from tree.memory.clustering.store import ChildEmbeddingRow

        rows = [
            ChildEmbeddingRow(chunk_id=f"c{i}", embedding=[0.1, 0.2, 0.3, 0.4])
            for i in range(10)
        ]
        pipeline.init_mongodb = AsyncMock(return_value=MagicMock())
        pipeline.unchanged_run_id = AsyncMock(return_value=None)
        pipeline.load_child_embeddings_task = AsyncMock(return_value=rows)

        stats = asyncio.run(pipeline.memory_clustering.fn(user_id=PydanticObjectId()))
        print(json.dumps({
            "skipped_reason": stats.skipped_reason, "loaded": list(sys.modules)
        }))
        """,
        TREE_MEMORY__CLUSTERING__HDBSCAN__MIN_CLUSTER_SIZE="15",
    )

    assert "10 child embeddings" in probe["skipped_reason"]
    assert _CLUSTERING_STACK.isdisjoint(probe["loaded"])
