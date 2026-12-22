"""The per-row files and the YAML index a deep search leaves on disk."""

from pathlib import Path

import pytest
import yaml

from tree.entities.memory import to_stored_vector
from tree.mcp import deep_search
from tree.mcp.deep_search import write_deep_search_results
from tree.memory.graph.types import QueryResult

_INTERNAL_FIELDS = {
    "embedding": to_stored_vector([0.1, 0.2]),
    "doc_rank": 1,
    "_closure_added": True,
}


def _node(row_id: str, **extra: object) -> dict:
    return {"_id": row_id, "kind": "node", "type": "chunk", **extra}


def _edge(row_id: str, **extra: object) -> dict:
    return {
        "_id": row_id,
        "kind": "edge",
        "type": "part_of",
        "source_node_id": "a",
        "target_node_id": "b",
        **extra,
    }


@pytest.fixture(autouse=True)
def memory_dir(mocker, tmp_path: Path) -> Path:
    mocker.patch.object(deep_search, "MEMORY_DIR", tmp_path)
    return tmp_path


def test_the_index_lists_every_original_row_before_the_closure() -> None:
    result = QueryResult(
        nodes=[_node("n1"), _node("n2", _closure_added=True)],
        edges=[_edge("e1"), _edge("e2", _closure_added=True)],
    )

    directory, index_yaml = write_deep_search_results("q", result, "s1")

    entries = yaml.safe_load(index_yaml)["results"]
    assert [entry["id"] for entry in entries] == ["n1", "e1", "n2", "e2"]
    assert all((directory / entry["file"]).is_file() for entry in entries)


def test_internal_fields_reach_no_file(memory_dir: Path) -> None:
    result = QueryResult(
        nodes=[_node("n1", **_INTERNAL_FIELDS)], edges=[_edge("e1", **_INTERNAL_FIELDS)]
    )

    write_deep_search_results("q", result, "s1")

    written = [path.read_text() for path in (memory_dir / "s1").iterdir()]
    assert len(written) == 3
    for field in _INTERNAL_FIELDS:
        assert all(field not in text for text in written), field


def test_rows_whose_ids_look_alike_get_their_own_files() -> None:
    ids = ["person:a b", "person:a_b", "person:a?b", "person:ab", "person:Ab"]
    result = QueryResult(nodes=[_node(row_id) for row_id in ids], edges=[])

    directory, index_yaml = write_deep_search_results("q", result, "s1")

    files = [entry["file"] for entry in yaml.safe_load(index_yaml)["results"]]
    assert len({file.lower() for file in files}) == len(ids)
    assert all((directory / file).is_file() for file in files)
