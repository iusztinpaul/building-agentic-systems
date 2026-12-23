"""An in-memory ``memory`` collection that filters its rows with the pipelines it
receives, and builders for its rows.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

import pytest
from beanie import PydanticObjectId
from bson import ObjectId
from bson.binary import Binary

from tree.entities.memory import to_stored_vector
from tree.memory.rag.search import TOKEN_PATTERN


class FakeCursor:
    def __init__(self, rows: list[dict[str, Any]]) -> None:
        self._rows = list(rows)

    async def __aiter__(self):  # pragma: no cover
        for row in self._rows:
            yield row

    async def to_list(self, length: int | None = None) -> list[dict[str, Any]]:
        return list(self._rows) if length is None else list(self._rows[:length])


def matches(row: dict[str, Any], query: dict[str, Any]) -> bool:
    """Evaluate the query operators that the retrieval pipelines use.

    As in MongoDB, ``$in`` on a list field matches when any element is in the list, and
    an ObjectId never equals its hex string.
    """

    for key, expected in query.items():
        if key == "$nor":
            if any(matches(row, sub) for sub in expected):
                return False
        elif key == "$or":
            if not any(matches(row, sub) for sub in expected):
                return False
        elif expected == {"$type": "binData"}:
            if not isinstance(row.get(key), Binary):
                return False
        elif isinstance(expected, dict):
            if set(expected) != {"$in"}:
                raise NotImplementedError(f"unsupported operator: {expected}")
            value = row.get(key)
            candidates = value if isinstance(value, list) else [value]
            if not any(candidate in expected["$in"] for candidate in candidates):
                return False
        elif row.get(key) != expected:
            return False
    return True


def _search_compound_matches(row: dict[str, Any], compound: dict[str, Any]) -> bool:
    """Evaluate the ``$search`` ``compound`` of the text leg on one row.

    A ``text`` clause matches a whole, case-insensitive ``TOKEN_PATTERN`` token in any
    of its paths.
    """

    def equals(clause: dict[str, Any]) -> bool:
        spec = clause["equals"]
        return row.get(spec["path"]) == spec["value"]

    if not all(equals(clause) for clause in compound.get("filter", [])):
        return False
    for clause in compound.get("mustNot", []):
        if all(equals(sub) for sub in clause["compound"]["must"]):
            return False
    matched = sum(
        _text_clause_matches(row, clause["text"]) for clause in compound["should"]
    )
    return matched >= compound["minimumShouldMatch"]


def _text_clause_matches(row: dict[str, Any], text: dict[str, Any]) -> bool:
    term = text["query"].lower()
    for path in text["path"]:
        value: Any = row
        for part in path.split("."):
            value = (value or {}).get(part) if isinstance(value, dict) else None
        for item in value if isinstance(value, list) else [value]:
            if item is not None and term in TOKEN_PATTERN.findall(str(item).lower()):
                return True
    return False


_QUERYABLE_VECTOR_INDEX: dict[str, Any] = {
    "name": "vector_index",
    "status": "READY",
    "queryable": True,
}
_QUERYABLE_TEXT_INDEX: dict[str, Any] = {
    "name": "text_search_index",
    "status": "READY",
    "queryable": True,
}


_DEFAULT_SEARCH_SCORE = 0.9


class FakeMemoryCollection:
    """Records the pipelines and filters it receives and applies them to ``rows``.

    ``search_indexes`` defaults to two queryable indexes. Without a text index, every
    empty text leg would read as ``vector_only``. ``search_indexes=[]`` stands for a
    collection that was never indexed.

    The ``$search`` emulation does not stem and splits ``google_genai:gemini`` into two
    tokens, unlike ``lucene.english``, so it finds fewer rows than Atlas does.

    A row whose ``sources`` are hex strings is refused, as the ObjectId ``$in`` reads
    would never find it.
    """

    def __init__(
        self,
        rows: list[dict[str, Any]] | None = None,
        search_indexes: list[dict[str, Any]] | None = None,
    ) -> None:
        self.rows = list(rows or [])
        for row in self.rows:
            stray = [s for s in row.get("sources") or [] if not isinstance(s, ObjectId)]
            if stray:
                raise ValueError(
                    f"row {row.get('_id')!r} has non-ObjectId sources: {stray!r}"
                )
        self.pipelines: list[list[dict[str, Any]]] = []
        self.find_filters: list[dict[str, Any]] = []
        self.search_indexes = (
            [_QUERYABLE_VECTOR_INDEX, _QUERYABLE_TEXT_INDEX]
            if search_indexes is None
            else list(search_indexes)
        )

    async def aggregate(self, pipeline: list[dict[str, Any]]) -> FakeCursor:
        self.pipelines.append(pipeline)
        return FakeCursor(self._apply(pipeline))

    async def list_search_indexes(self, name: str | None = None) -> FakeCursor:
        return FakeCursor(
            [
                index
                for index in self.search_indexes
                if name is None or index.get("name") == name
            ]
        )

    def find(
        self, query: dict[str, Any], projection: dict[str, Any] | None = None
    ) -> FakeCursor:
        self.find_filters.append(query)
        rows = [row for row in self.rows if matches(row, query)]
        if projection:
            if set(projection.values()) != {0}:
                raise NotImplementedError(f"unsupported projection: {projection}")
            rows = [
                {k: v for k, v in row.items() if k not in projection} for row in rows
            ]
        return FakeCursor(rows)

    @property
    def vector_pipeline(self) -> list[dict[str, Any]]:
        return self._one("$vectorSearch")

    @property
    def text_pipeline(self) -> list[dict[str, Any]]:
        return self._one("$search")

    def _one(self, first_stage_key: str) -> list[dict[str, Any]]:
        found = [p for p in self.pipelines if first_stage_key in p[0]]
        assert len(found) == 1, f"expected exactly one {first_stage_key} pipeline"
        return found[0]

    def _apply(self, pipeline: list[dict[str, Any]]) -> list[dict[str, Any]]:
        head = pipeline[0]
        if "$vectorSearch" in head:
            stage = head["$vectorSearch"]
            rows = [
                row
                for row in self.rows
                if row.get("embedding") and matches(row, stage["filter"])
            ]
            rows = rows[: stage["limit"]]
        elif "$search" in head:
            compound = head["$search"]["compound"]
            rows = [row for row in self.rows if _search_compound_matches(row, compound)]
            for stage in pipeline[1:]:
                if "$limit" in stage:
                    rows = rows[: stage["$limit"]]
                elif "$addFields" not in stage:
                    raise NotImplementedError(f"unsupported $search stage: {stage}")
        else:
            rows = [row for row in self.rows if matches(row, head["$match"])]
            for stage in pipeline:
                if "$limit" in stage:
                    rows = rows[: stage["$limit"]]
                elif "$graphLookup" in stage:
                    lookup = stage["$graphLookup"]
                    rows = [
                        {**row, lookup["as"]: self._walk(row, lookup)} for row in rows
                    ]
                elif "$project" in stage and _is_set_union(stage["$project"]):
                    rows = [_project_set_union(row, stage["$project"]) for row in rows]
        return [self._score(row) for row in rows]

    def _walk(
        self, start: dict[str, Any], lookup: dict[str, Any]
    ) -> list[dict[str, Any]]:
        """Emulate ``$graphLookup`` and return each row it reaches once."""

        frontier = {start[lookup["startWith"].removeprefix("$")]}
        found: dict[Any, dict[str, Any]] = {}
        for _depth in range(lookup["maxDepth"] + 1):
            hits = [
                row
                for row in self.rows
                if row["_id"] not in found
                and row.get(lookup["connectToField"]) in frontier
                and matches(row, lookup.get("restrictSearchWithMatch", {}))
            ]
            found.update((row["_id"], row) for row in hits)
            frontier = {row.get(lookup["connectFromField"]) for row in hits}
        return list(found.values())

    @staticmethod
    def _score(row: dict[str, Any]) -> dict[str, Any]:
        """Emulate ``$addFields: {_search_score: {$meta: ...}}``.

        A row may declare its own ``_search_score``. The default is well above
        ``query.min_vector_score``, so only a test of that gate has to set one. The row
        is copied so that the score of one leg does not leak into the other.
        """

        return {
            "_search_score": row.get("_search_score", _DEFAULT_SEARCH_SCORE),
            **row,
        }


def _is_set_union(projection: dict[str, Any]) -> bool:
    return all(
        isinstance(spec, dict) and set(spec) == {"$setUnion"}
        for spec in projection.values()
    )


def _project_set_union(
    row: dict[str, Any], projection: dict[str, Any]
) -> dict[str, Any]:
    """Evaluate a ``$setUnion`` projection, deduplicated on ``_id``."""

    projected: dict[str, Any] = {"_id": row["_id"]}
    for key, spec in projection.items():
        union: dict[Any, dict[str, Any]] = {}
        for field in spec["$setUnion"]:
            for item in row.get(field.removeprefix("$"), []):
                union.setdefault(item["_id"], item)
        projected[key] = list(union.values())
    return projected


@pytest.fixture
def make_collection():
    return FakeMemoryCollection


def _node_row(user_id: Any, node_id: str, node_type: str, **overrides: Any) -> dict:
    row = {
        "_id": node_id,
        "user_id": user_id,
        "kind": "node",
        "type": node_type,
        "subtype": None,
        "name": node_id,
        "parent_id": None,
        "chunk_index": None,
        "properties": {},
    }
    row.update(overrides)
    return row


def chunk_star_rows(user_id: Any) -> list[dict]:
    """``doc1`` with parents p1 to p3, p1's children c1a and c1b, and p3's child c3a.

    From the seeds p1 and c1b, one hop reaches p2 and c3a over ``next`` edges, without
    their ``part_of`` edges. The hop gives 6 nodes and 5 edges, and the ``part_of``
    closure adds p3 and 3 edges.
    """

    def edge(source: str, target: str, edge_type: str = "part_of") -> dict:
        return {
            "_id": f"{source}>{target}",
            "user_id": user_id,
            "kind": "edge",
            "type": edge_type,
            "source_node_id": source,
            "target_node_id": target,
            "sources": [],
        }

    def chunk(node_id: str, subtype: str, parent_id: str) -> dict:
        return _node_row(
            user_id, node_id, "chunk", subtype=subtype, parent_id=parent_id
        )

    return [
        _node_row(user_id, "doc1", "document"),
        chunk("p1", "parent", "doc1"),
        chunk("p2", "parent", "doc1"),
        chunk("p3", "parent", "doc1"),
        chunk("c1a", "child", "p1"),
        chunk("c1b", "child", "p1"),
        chunk("c3a", "child", "p3"),
        edge("p1", "doc1"),
        edge("p2", "doc1"),
        edge("p3", "doc1"),
        edge("c1a", "p1"),
        edge("c1b", "p1"),
        edge("c3a", "p3"),
        edge("p1", "p2", "next"),
        edge("c1b", "c3a", "next"),
    ]


@pytest.fixture
def make_document_row():
    """Factory for ``document`` rows.

    ``sources`` defaults to one fresh ObjectId, because the **Full graph** keys on it.
    """

    def _make(
        user_id: Any,
        node_id: str = "doc1",
        *,
        created_at: datetime | None = None,
        sources: list[Any] | None = None,
        **properties: Any,
    ) -> dict:
        extra: dict[str, Any] = {
            "sources": [PydanticObjectId()] if sources is None else sources
        }
        if created_at is not None:
            extra["created_at"] = created_at
        return _node_row(
            user_id,
            node_id,
            "document",
            **extra,
            properties={
                "source_type": "file",
                "source_uri": f"file://{node_id}",
                "title": "Memory for AI Agents",
                "date": "2026-09-05",
                **properties,
            },
        )

    return _make


@pytest.fixture
def make_parent_row():
    """Factory for **Parent chunk** rows, which have no vector."""

    def _make(
        user_id: Any,
        node_id: str = "p1",
        *,
        document_id: str = "doc1",
        content: str = "parent content",
        heading_path: list[str] | None = None,
        chunk_index: int = 0,
        **properties: Any,
    ) -> dict:
        return _node_row(
            user_id,
            node_id,
            "chunk",
            subtype="parent",
            parent_id=document_id,
            chunk_index=chunk_index,
            properties={
                "content": content,
                "heading_path": heading_path or ["Retrieval"],
                "title": "Memory for AI Agents",
                "source_type": "file",
                "source_uri": "file://doc1",
                "date": "2026-09-05",
                **properties,
            },
        )

    return _make


@pytest.fixture
def make_child_row():
    """Factory for **Child chunk** rows, the only chunks with an ``embedding``."""

    def _make(
        user_id: Any,
        node_id: str = "c0",
        *,
        parent_id: str = "p1",
        content: str = "child content",
        chunk_index: int = 0,
    ) -> dict:
        return _node_row(
            user_id,
            node_id,
            "chunk",
            subtype="child",
            parent_id=parent_id,
            chunk_index=chunk_index,
            properties={"content": content},
            embedding=to_stored_vector([0.1, 0.2, 0.3, 0.4]),
        )

    return _make


@pytest.fixture
def make_entity_row():
    """Factory for LLM-extracted entity rows."""

    def _make(
        user_id: Any,
        node_id: str = "e1",
        *,
        node_type: str = "person",
        name: str = "alice",
    ) -> dict:
        return _node_row(
            user_id,
            node_id,
            node_type,
            name=name,
            properties={"content": name},
            embedding=to_stored_vector([0.1, 0.2, 0.3, 0.4]),
        )

    return _make
