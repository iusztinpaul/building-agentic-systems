"""Check the duplicate-entity merge against every order of its database calls."""

import inspect
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from typing import Any

from beanie import PydanticObjectId
from bson import ObjectId

from explore import Client, Operation, Property, Scenario, short
from memory_store import Database, Row
from runner import BrokenVariant, Check
from tree.entities.memory import EdgeType, NodeType, build_edge_id, build_node_id
from tree.memory import pipeline
from tree.memory.graph import add_entity as add_entity_module
from tree.memory.graph.consolidation import dream
from tree.memory.graph.dedup import DeduplicationConfig, DeduplicationResult
from tree.memory.graph.resolution.types import ResolvedEntity
from tree.memory.graph.review import core
from tree.memory.graph.review.types import ReviewDecision
from tree.memory.graph.types import (
    ChunkedDocument,
    DedupMap,
    EmbeddingMap,
    ExtractedNode,
    ExtractionResult,
    RawExtraction,
    ResolutionOutput,
    make_entity_key,
)


USER = PydanticObjectId("0" * 24)
PERSON = NodeType.PERSON
SAME_AS = EdgeType.SAME_AS.value
BIRTHDAYS = {
    "anna": datetime(2000, 1, 1, tzinfo=UTC),
    "bob": datetime(2000, 1, 2, tzinfo=UTC),
    "cleo": datetime(2000, 1, 3, tzinfo=UTC),
}


def person(name: str) -> str:
    """Return a person's row id."""
    return build_node_id(USER, PERSON, name)


def document(number: int) -> ObjectId:
    """Return the id of a source document."""
    return ObjectId(f"{number:024d}")


def document_row(number: int) -> str:
    """Return the graph row id of a source document."""
    return build_node_id(USER, NodeType.DOCUMENT, f"doc{number}")


def person_row(name: str) -> Row:
    """Build a person as extraction stores it."""
    return {
        "_id": person(name),
        "user_id": USER,
        "kind": "node",
        "type": PERSON.value,
        "name": name,
        "aliases": [],
        "properties": {},
        "sources": [],
        "confidence": 1.0,
        "created_at": BIRTHDAYS[name],
    }


def edge_row(source: str, kind: EdgeType, target: str, **fields: Any) -> Row:
    """Build an edge as extraction or dedup stores it."""
    return {
        "_id": build_edge_id(source, kind, target),
        "user_id": USER,
        "kind": "edge",
        "type": kind.value,
        "source_node_id": source,
        "source_type": source.split(":")[1],
        "target_node_id": target,
        "target_type": target.split(":")[1],
        "sources": [],
        "properties": {},
        "created_at": BIRTHDAYS["anna"],
        **fields,
    }


def graph(*names: str, pending: list[tuple[str, str]]) -> dict[str, Row]:
    """Build the starting graph.

    Every person is mentioned by document 0, so those edges collide in a merge,
    and by a document of their own.
    """
    rows = [person_row(name) for name in names]
    for index, name in enumerate(names):
        for number in (0, index + 1):
            rows.append(
                edge_row(
                    document_row(number),
                    EdgeType.MENTIONS,
                    person(name),
                    sources=[document(number * 10 + index)],
                )
            )
    rows += [
        edge_row(
            person(a),
            EdgeType.SAME_AS,
            person(b),
            properties={"status": "pending", "confidence": 0.9},
        )
        for a, b in pending
    ]
    return {row["_id"]: row for row in rows}


def mention_sources(rows: dict[str, Row]) -> dict[str, set[ObjectId]]:
    """Map each document that mentions someone to the provenance on its edges."""
    sources: dict[str, set[ObjectId]] = {}
    for row in rows.values():
        if row["type"] == EdgeType.MENTIONS.value:
            sources.setdefault(row["source_node_id"], set()).update(row["sources"])
    return sources


def review(a: str, b: str, decision: ReviewDecision) -> tuple[str, Operation]:
    """Decide on a pair, as the MCP tools and the review script do."""

    async def run(database: Database) -> None:
        await core.review_duplicate(
            database,
            user_id=USER,
            source_node_id=person(a),
            target_node_id=person(b),
            decision=decision,
            reviewed_by="reviewer",
        )

    return f"{decision.value} {a}={b}", run


def confirm(a: str, b: str) -> tuple[str, Operation]:
    """Confirm that two people are the same."""
    return review(a, b, ReviewDecision.CONFIRM)


def reject(a: str, b: str) -> tuple[str, Operation]:
    """Reject that two people are the same."""
    return review(a, b, ReviewDecision.REJECT)


def nightly_dream(*pairs: tuple[str, str]) -> tuple[str, Operation]:
    """Apply the pairs that one dream sweep decided to merge."""

    async def run(database: Database) -> None:
        await _unwrapped(dream._apply_dream_decisions)(
            database=database,
            user_id=USER,
            pairs=[
                dream.DreamPair(
                    driving_id=person(a),
                    matched_id=person(b),
                    id1=person(a),
                    id2=person(b),
                    entity_type=PERSON,
                    action="merged",
                    similarity_score=0.99,
                    match_type="embedding",
                    driving_name=a,
                    matched_name=b,
                )
                for a, b in pairs
            ],
            dry_run=False,
        )

    return "dream merges " + ", ".join(f"{a}={b}" for a, b in pairs), run


def ingest(name: str, *, number: int, looks_like: str) -> tuple[str, Operation]:
    """Write a new document that mentions ``name``.

    The vector search is replaced by one read: it flags ``looks_like`` unless that
    person is merged away.
    """

    async def search(**kwargs: Any) -> DeduplicationResult:
        row = await Database()["memory"].find_one(
            {"_id": person(looks_like), "merged_into": {"$in": [None, ""]}}
        )
        if row is None:
            return DeduplicationResult(action="none")
        return DeduplicationResult(
            action="flagged",
            matched_node_id=row["_id"],
            matched_node_name=row["name"],
            similarity_score=0.9,
            match_type="embedding",
        )

    async def run(database: Database) -> None:
        add_entity_module.dedupe_entity = search
        uri = f"doc{number}"
        key = make_entity_key(str(document(number)), PERSON, name)
        await _unwrapped(pipeline._apply_writes)(
            raws=[
                RawExtraction(
                    document_id=str(document(number)),
                    source_uri=uri,
                    chunked=ChunkedDocument(
                        document_id=str(document(number)),
                        source_uri=uri,
                        source_type="file",
                    ),
                    extracted=ExtractionResult(
                        nodes=[ExtractedNode(name=name, type=PERSON)]
                    ),
                )
            ],
            resolved=ResolutionOutput(embeddable_text_by_key={key: name}),
            embeddings=EmbeddingMap(vectors={name: [1.0]}),
            dedup_results=DedupMap(),
            database=database,
            resolver=_SameNameResolver(),
            dedup_config=DeduplicationConfig(),
            embedding_model=None,
            user_id=USER,
        )

    return f"ingest a document about {name}", run


class _SameNameResolver:
    """A resolver that keeps every name as it is."""

    async def resolve(
        self, name: str, entity_type: NodeType, *candidates: Any
    ) -> ResolvedEntity:
        """Return the name unchanged."""
        return ResolvedEntity(
            original_name=name,
            canonical_name=name,
            entity_type=entity_type,
            confidence=1.0,
            match_type="none",
        )


def _unwrapped(function: Callable[..., Awaitable[Any]]) -> Callable[..., Any]:
    return inspect.unwrap(function)


def nothing_stranded(rows: dict[str, Row], scenario: Scenario) -> str | None:
    """No fact may stay attached to a person who was merged away."""
    for row in rows.values():
        if row["kind"] != "edge" or row["type"] == SAME_AS:
            continue
        for end in (row["source_node_id"], row["target_node_id"]):
            merged_into = rows.get(end, {}).get("merged_into")
            if merged_into:
                return (
                    f"{short(row['_id'])} still points at {short(end)}, "
                    f"which was merged into {short(merged_into)}"
                )
    return None


def review_matches_graph(rows: dict[str, Row], scenario: Scenario) -> str | None:
    """A confirmed pair must be merged, and a rejected pair must not be."""
    for row in rows.values():
        if row["type"] != SAME_AS:
            continue
        a, b = row["source_node_id"], row["target_node_id"]
        status = row["properties"].get("status")
        into = {rows[a].get("merged_into"), rows[b].get("merged_into")}
        if status == "rejected" and into & {a, b}:
            return f"{short(row['_id'])} is rejected, but the two are merged"
        if status == "confirmed" and into == {None}:
            return f"{short(row['_id'])} is confirmed, but neither is merged away"
    return None


def no_fact_lost(rows: dict[str, Row], scenario: Scenario) -> str | None:
    """Every mention and its provenance must survive, wherever it is attached."""
    actual = mention_sources(rows)
    for mention, sources in scenario.expected_sources.items():
        if mention not in actual:
            return f"the mention by {short(mention)} is gone"
        if not sources <= actual[mention]:
            return f"the mention by {short(mention)} lost part of its sources"
    return None


ALWAYS: dict[str, Property] = {"no_fact_lost": no_fact_lost}
AT_REST: dict[str, Property] = {
    "nothing_stranded": nothing_stranded,
    "review_matches_graph": review_matches_graph,
}


def scenario(
    name: str,
    story: str,
    rows: dict[str, Row],
    clients: list[Client],
    *,
    crashes: int = 0,
    known_findings: dict[str, str] | None = None,
) -> Scenario:
    """Build a scenario whose starting mentions must all survive."""
    return Scenario(
        name=name,
        story=story,
        rows=rows,
        clients=clients,
        crashes=crashes,
        expected_sources=mention_sources(rows),
        known_findings=known_findings or {},
    )


def scenarios() -> list[Scenario]:
    """Return every scenario, the ones that must hold first."""
    pair = graph("anna", "bob", pending=[("bob", "anna")])
    trio = graph("anna", "bob", "cleo", pending=[("bob", "anna"), ("cleo", "bob")])
    ann_bob, bob_cleo = confirm("anna", "bob"), confirm("bob", "cleo")
    return [
        scenario(
            "confirm_crash_retry",
            "A confirm crashes up to twice, and is retried until it finishes.",
            pair,
            [Client(name="reviewer", operations=[ann_bob], retries_after_crash=True)],
            crashes=2,
        ),
        scenario(
            "confirm_twice_at_once",
            "Two reviewers confirm the same pair at the same time.",
            pair,
            [
                Client(name="reviewer 1", operations=[ann_bob]),
                Client(name="reviewer 2", operations=[ann_bob]),
            ],
        ),
        scenario(
            "confirm_then_reject",
            "A reviewer confirms a pair, then tries to reject it.",
            pair,
            [Client(name="reviewer", operations=[ann_bob, reject("anna", "bob")])],
        ),
        scenario(
            "confirm_chain",
            "A reviewer confirms two overlapping pairs, one after the other.",
            trio,
            [
                Client(
                    name="reviewer",
                    operations=[ann_bob, bob_cleo, confirm("anna", "cleo")],
                )
            ],
        ),
        scenario(
            "dream_chain",
            "One dream merges two overlapping pairs.",
            graph("anna", "bob", "cleo", pending=[]),
            [
                Client(
                    name="dream",
                    operations=[nightly_dream(("anna", "bob"), ("bob", "cleo"))],
                )
            ],
            known_findings={"nothing_stranded": "F1"},
        ),
        scenario(
            "ingest_after_confirm",
            "A document that uses the merged-away name arrives after the merge.",
            pair,
            [
                Client(
                    name="user",
                    operations=[ann_bob, ingest("bob", number=7, looks_like="anna")],
                )
            ],
            known_findings={"nothing_stranded": "F2"},
        ),
        scenario(
            "ingest_during_confirm",
            "A document that uses the merged-away name arrives during the merge.",
            pair,
            [
                Client(name="reviewer", operations=[ann_bob]),
                Client(
                    name="ingest",
                    operations=[ingest("bob", number=7, looks_like="anna")],
                ),
            ],
            known_findings={"nothing_stranded": "F2"},
        ),
        scenario(
            "crash_then_reject",
            "A confirm crashes, and the reviewer rejects the pair instead.",
            pair,
            [Client(name="reviewer", operations=[ann_bob, reject("anna", "bob")])],
            crashes=1,
            known_findings={"review_matches_graph": "F3"},
        ),
        scenario(
            "confirm_and_reject_at_once",
            "One reviewer confirms a pair while another rejects it.",
            pair,
            [
                Client(name="reviewer 1", operations=[ann_bob]),
                Client(name="reviewer 2", operations=[reject("anna", "bob")]),
            ],
            known_findings={"review_matches_graph": "F3"},
        ),
        scenario(
            "overlapping_confirms_at_once",
            "Two reviewers confirm two overlapping pairs at the same time.",
            trio,
            [
                Client(name="reviewer 1", operations=[ann_bob]),
                Client(name="reviewer 2", operations=[bob_cleo]),
            ],
            known_findings={"nothing_stranded": "F4", "no_fact_lost": "F4"},
        ),
    ]


BROKEN_VARIANTS = {
    "transfer skips incoming edges": BrokenVariant(
        breaks="nothing_stranded",
        old='                {"target_node_id": loser_id},\n',
        new="",
    ),
    "reject ignores an earlier confirm": BrokenVariant(
        breaks="review_matches_graph",
        old='    if current_status == "confirmed":\n        raise',
        new="    if False:\n        raise",
    ),
    "old edge deleted before the new one is written": BrokenVariant(
        breaks="no_fact_lost",
        old='        loser_sources = list(edge.get("sources") or [])\n',
        new='        loser_sources = list(edge.get("sources") or [])\n'
        '        await collection.delete_one({"_id": old_id, "user_id": user_id})\n',
    ),
}


CHECK = Check(
    scenarios=scenarios,
    always=ALWAYS,
    at_rest=AT_REST,
    broken_module=core,
    broken_variants=BROKEN_VARIANTS,
)
