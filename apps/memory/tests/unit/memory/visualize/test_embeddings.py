"""The **Embedding map** payloads: which points are drawn, in whose colour, and
what the legend and the warning count."""

from pathlib import Path
from typing import Any

import pytest
from hypothesis import given
from hypothesis import strategies as st

from tree.memory.clustering.types import (
    EmbeddingMap,
    MapPoint,
    MemoryClusterInfo,
    QueryMap,
)
from tree.memory.visualize.embeddings import (
    CLUSTER_PALETTE,
    NOISE_COLOUR,
    cluster_colour,
    missing_2d_warning,
    render_embedding_map_file,
    to_embedding_map_payload,
    to_query_map_payload,
)


def _point(chunk_id: str, cluster_id: int, **fields: Any) -> MapPoint:
    return MapPoint(
        **{
            "chunk_id": chunk_id,
            "x": 1.0,
            "y": 0.5,
            "cluster_id": cluster_id,
            "title": "Paper",
            "heading_path": ["Memory", "Retrieval"],
            "snippet": "A passage.",
            **fields,
        }
    )


def _map(
    *points: MapPoint, sizes: dict[int, int], noise: int = 0, unclustered: int = 0
) -> EmbeddingMap:
    """A map drawing ``points`` of a run with ``sizes`` members per cluster."""

    clustered = sum(sizes.values()) + noise
    return EmbeddingMap(
        run_id="run-1",
        clusters=[
            MemoryClusterInfo(
                cluster_id=cluster_id,
                label=f"Topic {cluster_id}",
                size=size,
                centroid_x=0.0,
                centroid_y=0.0,
            )
            for cluster_id, size in sizes.items()
        ],
        points=list(points),
        total_children=clustered + unclustered,
        unclustered=unclustered,
        clustered=clustered,
        noise=noise,
        plotted_documents=1,
        total_documents=2,
    )


def _only_node(point: MapPoint) -> dict[str, Any]:
    (node,) = to_embedding_map_payload(_map(point, sizes={0: 1}))["nodes"]
    return node


@given(st.integers(min_value=0, max_value=200))
def test_a_cluster_never_looks_like_noise_or_like_its_neighbour(
    cluster_id: int,
) -> None:
    colour = cluster_colour(cluster_id)

    assert colour in CLUSTER_PALETTE
    assert colour != NOISE_COLOUR
    assert colour != cluster_colour(cluster_id + 1)


@given(st.integers(max_value=-1))
def test_every_negative_cluster_id_is_noise_grey(cluster_id: int) -> None:
    assert cluster_colour(cluster_id) == NOISE_COLOUR


def test_the_missing_coordinates_warning_names_both_counts_or_is_absent() -> None:
    assert "2/7" in missing_2d_warning(2, 7)
    assert missing_2d_warning(0, 7) is None


def test_every_drawn_point_finds_its_colour_in_the_legend() -> None:
    payload = to_embedding_map_payload(
        _map(
            _point("a", 0), _point("b", 1), _point("c", -1), sizes={0: 1, 1: 1}, noise=1
        )
    )

    colours = {row["cluster_id"]: row["color"] for row in payload["legend"]}
    assert [n["id"] for n in payload["nodes"]] == ["a", "b", "c"]
    assert payload["layout"] == "fixed"
    assert {n["cluster_id"]: colours[n["cluster_id"]] for n in payload["nodes"]} == {
        cluster_id: cluster_colour(cluster_id) for cluster_id in (0, 1, -1)
    }


def test_a_point_of_a_cluster_without_a_legend_row_ships_its_own_colour() -> None:
    """A partially written run: the points are stamped, the cluster row is not."""

    payload = to_embedding_map_payload(
        _map(_point("a", 0), _point("orphan", 1), sizes={0: 2})
    )

    colours = {n["id"]: n.get("color") for n in payload["nodes"]}
    assert colours == {"a": None, "orphan": cluster_colour(1)}


def test_a_point_keeps_its_stored_coordinates_to_three_decimals() -> None:
    node = _only_node(_point("a", 0, x=1.23456, y=-7.65432))

    assert (node["x"], node["y"]) == (1.235, -7.654)


def test_a_point_describes_its_chunk_and_leaves_out_what_is_missing() -> None:
    full = _only_node(_point("a", 0))
    bare = _only_node(_point("a", 0, title=None, heading_path=[], snippet=""))

    assert full["name"] == "Paper"
    assert full["meta"] == {
        "cluster": "Topic 0",
        "heading_path": "Memory > Retrieval",
        "snippet": "A passage.",
    }
    assert bare["name"]
    assert bare["meta"] == {"cluster": "Topic 0"}


def test_the_legend_counts_the_whole_run_largest_cluster_first() -> None:
    """The document cap cuts points, never the run the legend describes."""

    payload = to_embedding_map_payload(
        _map(_point("a", 0), sizes={0: 4, 1: 40}, noise=5, unclustered=3)
    )

    assert [(row.get("cluster_id"), row["size"]) for row in payload["legend"]] == [
        (1, 40),
        (0, 4),
        (-1, 5),
        (None, 3),
    ]
    assert payload["warning"] == missing_2d_warning(3, 52)


def test_the_legend_has_no_row_for_an_absent_kind_of_chunk() -> None:
    payload = to_embedding_map_payload(_map(_point("a", 0), sizes={0: 1}))

    assert [row["cluster_id"] for row in payload["legend"]] == [0]
    assert payload["warning"] is None


@pytest.mark.parametrize("hulls", [True, False])
def test_the_hull_toggle_starts_as_asked(hulls: bool) -> None:
    payload = to_embedding_map_payload(_map(sizes={}), hulls=hulls)

    assert payload["hulls"] is hulls


def _query_map(*, reference: int = 1, missing: int = 0) -> QueryMap:
    return QueryMap(
        matched=[_point("hit-0", 0), _point("hit-1", 1)],
        reference=[_point(f"other-{index}", 1) for index in range(reference)],
        matched_without_2d=missing,
        plotted_documents=1,
        total_documents=1,
    )


def test_a_query_draws_its_matches_last_and_apart_from_the_cloud() -> None:
    """The renderer draws in order, so a match is never buried under the cloud."""

    payload = to_query_map_payload(_query_map(), "agent memory")

    nodes = payload["nodes"]
    assert [n["id"] for n in nodes] == ["other-0", "hit-0", "hit-1"]
    cloud, first, second = (n["cluster_id"] for n in nodes)
    assert first == second != cloud
    legend = {row["cluster_id"]: row for row in payload["legend"]}
    assert (legend[first]["size"], legend[cloud]["size"]) == (2, 1)
    assert legend[first]["color"] != legend[cloud]["color"]
    assert payload["hulls"] is None


def test_a_query_without_a_reference_cloud_has_only_the_matches_in_its_legend() -> None:
    payload = to_query_map_payload(_query_map(reference=0), "agent memory")

    assert [row["size"] for row in payload["legend"]] == [2]


def test_a_query_warns_over_its_matches_only() -> None:
    payload = to_query_map_payload(_query_map(missing=3), "agent memory")

    assert payload["warning"] == missing_2d_warning(3, 5)


def test_a_label_cannot_close_the_inline_script_of_the_written_file(
    tmp_path: Path,
) -> None:
    embedding_map = _map(_point("a", 0, title="</script>evil"), sizes={0: 1})
    out = tmp_path / "map.html"

    path = render_embedding_map_file(to_embedding_map_payload(embedding_map), str(out))

    html = path.read_text(encoding="utf-8")
    assert path == out
    assert "</script>evil" not in html
    assert "\\u003c/script>evil" in html
