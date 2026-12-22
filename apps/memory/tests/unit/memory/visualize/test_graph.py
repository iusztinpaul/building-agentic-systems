"""The Graph renderer: rows to **Graph payload**, payload to a safe page, and
the file the CLI writes."""

import copy
import json
import re
from datetime import UTC, datetime
from pathlib import Path

import pytest
from hypothesis import given
from hypothesis import strategies as st

from tree.config.app_config import app_config
from tree.memory.graph.types import QueryResult
from tree.memory.visualize.graph import (
    _render_graph_file,
    _slugify,
    _truncate,
    densify_document_ranks,
    render_graph_html,
    to_graph_payload,
    visualize_query_result,
)

_UID = "65f1a2b3c4d5e6f7a8b9c0d1"
_ALICE = f"{_UID}:person:alice"
_PAPER = f"{_UID}:document:paper"


def _node(node_id: str, node_type: str, **fields: object) -> dict:
    return {
        "_id": node_id,
        "kind": "node",
        "type": node_type,
        "properties": {},
        **fields,
    }


def _edge(source: str, edge_type: str, target: str, **fields: object) -> dict:
    return {
        "_id": f"{source}|{edge_type}|{target}",
        "kind": "edge",
        "type": edge_type,
        "source_node_id": source,
        "target_node_id": target,
        **fields,
    }


def _result() -> QueryResult:
    return QueryResult(
        nodes=[_node(_ALICE, "person"), _node(_PAPER, "document")],
        edges=[_edge(_ALICE, "mentions", _PAPER)],
    )


def _ranked_result(n_documents: int) -> QueryResult:
    """One document and one entity per rank ``1..n_documents``."""

    ranks = range(1, n_documents + 1)
    return QueryResult(
        nodes=[_node(f"{_UID}:document:d{r}", "document", doc_rank=r) for r in ranks]
        + [_node(f"{_UID}:person:p{r}", "person", doc_rank=r) for r in ranks],
        edges=[],
    )


def _only_node(row: dict) -> dict:
    (node,) = to_graph_payload(QueryResult(nodes=[row], edges=[]))["nodes"]
    return node


def test_the_payload_maps_nodes_and_edges() -> None:
    payload = to_graph_payload(_result())

    assert {n["id"] for n in payload["nodes"]} == {_ALICE, _PAPER}
    assert payload["edges"] == [
        {"source": _ALICE, "target": _PAPER, "type": "mentions", "meta": {}}
    ]


@pytest.mark.parametrize(
    "node_id,properties,name",
    [
        (_ALICE, {}, "alice"),
        (_ALICE, {"canonical_name": "Alice Smith"}, "Alice Smith"),
        (f"{_UID}:person:doc:3:alice", {}, "doc:3:alice"),
        ("alice", {}, "alice"),
    ],
    ids=["prefix-stripped", "canonical-name", "colons-in-name", "no-prefix"],
)
def test_a_node_is_named_after_its_canonical_name_or_its_id(
    node_id: str, properties: dict, name: str
) -> None:
    node = _only_node(_node(node_id, "person", properties=properties))

    assert (node["name"], node["label"]) == (name, name)


def test_a_long_name_is_clipped_only_on_the_canvas() -> None:
    long = "prefers-knowledge-graph-memory-over-file-based-or-vector-based-systems"

    node = _only_node(_node(f"{_UID}:preference:{long}", "preference"))

    assert node["name"] == long
    assert node["label"] != long
    assert long.startswith(node["label"].removesuffix("..."))


def test_metadata_is_flattened_to_json_values_and_empty_fields_are_dropped() -> None:
    created = datetime(2026, 1, 2, 3, 4, 5, tzinfo=UTC)

    node = _only_node(
        _node(
            _ALICE,
            "person",
            subtype="",
            description=None,
            confidence=0.876543,
            aliases=["Ali", "Al"],
            created_at=created,
        )
    )

    assert node["meta"] == {
        "confidence": 0.877,
        "aliases": "Ali, Al",
        "created_at": created.isoformat(),
    }


def test_an_edge_endpoint_missing_from_the_rows_becomes_an_unknown_node() -> None:
    payload = to_graph_payload(
        QueryResult(
            nodes=[_node(_ALICE, "person")], edges=[_edge(_ALICE, "mentions", _PAPER)]
        )
    )

    types = {n["id"]: n["type"] for n in payload["nodes"]}
    assert types == {_ALICE: "person", _PAPER: "unknown"}


def test_an_edge_without_a_target_is_dropped() -> None:
    edge = _edge(_ALICE, "mentions", _PAPER)
    del edge["target_node_id"]

    payload = to_graph_payload(QueryResult(nodes=[], edges=[edge]))

    assert payload["nodes"] == payload["edges"] == []


def test_changing_one_payloads_controls_leaves_the_next_payload_alone() -> None:
    first = to_graph_payload(_result())
    before = copy.deepcopy(first["controls"])

    first["controls"]["forces"].clear()
    first["controls"]["display"].clear()

    assert to_graph_payload(_result())["controls"] == before


def test_only_a_stamped_row_carries_its_rank_and_hidden_child_count() -> None:
    stamped = _only_node(_node("p1", "chunk", doc_rank=3, child_count=23))
    plain = _only_node(_node("p2", "chunk"))

    assert (stamped["docRank"], stamped["childCount"]) == (3, 23)
    assert not {"docRank", "childCount"} & set(plain)


def test_the_closure_marker_never_reaches_the_payload() -> None:
    marker = {"_closure_added": True}

    payload = to_graph_payload(
        QueryResult(
            nodes=[_node(_PAPER, "document", **marker)],
            edges=[_edge(_ALICE, "part_of", _PAPER, **marker)],
        )
    )

    assert "_closure_added" not in json.dumps(payload)


@pytest.mark.parametrize(
    "order,shown_docs,max_docs,shown",
    [
        ("recency", 5, 250, 5),
        ("recency", 100, 8, 8),
        ("recency", 100, 250, 12),
        ("relevance", 5, 8, 12),
    ],
    ids=["configured", "clamped-to-the-cap", "clamped-to-the-corpus", "query-view"],
)
def test_the_documents_control_shows_a_query_whole_and_caps_the_full_graph(
    mocker, order: str, shown_docs: int, max_docs: int, shown: int
) -> None:
    mocker.patch.object(app_config.query, "full_graph_shown_docs", shown_docs)
    mocker.patch.object(app_config.query, "full_graph_max_docs", max_docs)

    payload = to_graph_payload(_ranked_result(12), document_order=order)

    assert payload["controls"]["documents"] == {
        "shown": shown,
        "total": 12,
        "order": order,
    }


def test_an_unranked_payload_has_no_documents_control() -> None:
    assert "documents" not in to_graph_payload(_result())["controls"]


@given(
    st.lists(
        st.tuples(st.sampled_from(["document", "chunk"]), st.integers(1, 6)),
        max_size=10,
    )
)
def test_densifying_renumbers_the_drawn_documents_in_order_from_one(
    rows: list[tuple[str, int]],
) -> None:
    """Truncated rows leave gaps in the ranks, and rows whose document was cut."""

    payload = to_graph_payload(
        QueryResult(
            nodes=[
                _node(f"n{index}", node_type, doc_rank=rank)
                for index, (node_type, rank) in enumerate(rows)
            ],
            edges=[],
        ),
        document_order="relevance",
    )
    original = copy.deepcopy(payload)

    dense = densify_document_ranks(payload)

    assert payload == original
    assert densify_document_ranks(dense) == dense
    drawn = {rank for node_type, rank in rows if node_type == "document"}
    pairs = {
        (rank, node.get("docRank"))
        for (_, rank), node in zip(rows, dense["nodes"], strict=True)
    }
    assert {rank for rank, new in pairs if new is None} == {
        rank for _, rank in rows
    } - drawn
    assert sorted(pair for pair in pairs if pair[1] is not None) == list(
        zip(sorted(drawn), range(1, len(drawn) + 1), strict=True)
    )
    if drawn:
        assert dense["controls"]["documents"]["total"] == len(drawn)
    else:
        assert "documents" not in dense["controls"]


def test_densifying_keeps_the_same_documents_shown_by_default(mocker) -> None:
    mocker.patch.object(app_config.query, "full_graph_shown_docs", 3)
    rows = [_node(f"d{rank}", "document", doc_rank=rank) for rank in (1, 3, 5, 6)]

    dense = densify_document_ranks(
        to_graph_payload(QueryResult(nodes=rows, edges=[]), document_order="recency")
    )

    assert dense["controls"]["documents"] == {
        "shown": 2,
        "total": 4,
        "order": "recency",
    }


@given(st.text())
def test_a_slug_is_a_safe_bounded_file_stem(text: str) -> None:
    slug = _slugify(text)

    assert re.fullmatch(r"[a-z0-9]+(-[a-z0-9]+)*", slug)
    assert len(slug) <= 48
    assert _slugify(slug) == slug


@pytest.mark.parametrize(
    "text,slug", [("Tree/Memory: graph ", "tree-memory-graph"), ("!!!", "graph")]
)
def test_a_slug_keeps_the_words(text: str, slug: str) -> None:
    assert _slugify(text) == slug


@given(st.text(max_size=30), st.integers(3, 20))
def test_truncated_text_fits_and_short_text_is_unchanged(
    text: str, max_len: int
) -> None:
    result = _truncate(text, max_len)

    assert len(result) <= max_len
    if len(text) <= max_len:
        assert result == text
    else:
        assert text.startswith(result.removesuffix("..."))
        assert result.endswith("...")


@pytest.mark.parametrize("label", ["</script>evil", "<!--<script>evil"])
def test_a_label_cannot_change_the_page_around_it(label: str) -> None:
    row = _node(_ALICE, "person", properties={"canonical_name": label})
    payload = to_graph_payload(QueryResult(nodes=[row], edges=[]))

    html = render_graph_html(payload)

    assert label not in html
    data = html.split("const DATA = ", 1)[1].split(";\n", 1)[0]
    assert "<" not in data
    assert json.loads(data) == payload


def test_the_written_file_is_the_rendered_page(tmp_path: Path) -> None:
    payload = to_graph_payload(_result())

    path = _render_graph_file(payload, output=tmp_path / "new" / "graph.html")

    assert path == tmp_path / "new" / "graph.html"
    assert path.read_text(encoding="utf-8") == render_graph_html(payload)


@pytest.mark.parametrize(
    "query,document_order,order",
    [
        ("agents", None, "relevance"),
        ("", None, "recency"),
        ("structure", "recency", "recency"),
    ],
    ids=["query", "full-graph", "explicit-order-wins"],
)
def test_a_query_view_is_ranked_by_relevance_and_the_full_graph_by_recency(
    tmp_path: Path, query: str, document_order: str | None, order: str
) -> None:
    path = visualize_query_result(
        _ranked_result(3),
        str(tmp_path / "graph.html"),
        open_browser=False,
        query=query,
        document_order=document_order,
    )

    assert path.read_text(encoding="utf-8") == render_graph_html(
        to_graph_payload(_ranked_result(3), document_order=order)
    )


def test_a_render_survives_a_host_without_a_browser(mocker, tmp_path: Path) -> None:
    mocker.patch("tree.memory.visualize.graph.GRAPHS_DIR", tmp_path)
    mocker.patch(
        "tree.memory.visualize.graph.webbrowser.open",
        side_effect=RuntimeError("no browser"),
    )

    path = visualize_query_result(_result(), open_browser=True, query="MLOps talk")

    assert path.is_file()
    assert path.parent == tmp_path
    assert path.name.startswith("mlops-talk-")
