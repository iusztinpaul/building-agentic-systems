"""Bi-temporal supersession of preferences and facts.

A new row that contradicts a current row closes the old row and links to
it. This runs before dedup.
"""

from __future__ import annotations

import logging
import re
import unicodedata
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from beanie import PydanticObjectId

from tree.config.app_config import load_app_config
from tree.entities.memory import (
    EdgeType,
    MEMORY_COLLECTION,
    NodeType,
    to_stored_vector,
    build_edge_id,
    build_node_id,
)
from tree.memory.graph.judge import judge_contradiction
from tree.memory.graph.resolution.types import _normalize
from tree.memory.rag.cleaning import strip_invalid_chars
from tree.memory.graph.types import ExtractedNode, RawExtraction
from tree.models.base import BaseEmbeddingModel, BaseLLM

logger = logging.getLogger(__name__)


_SLUG_MAX_LEN = 80


def slugify(text: str, *, max_len: int = _SLUG_MAX_LEN) -> str:
    """Return a deterministic kebab-case slug for ``text``.

    The slug becomes part of the row's ``_id``. Non-ASCII letters, digits and
    symbols are kept, because dropping them would let "любит dark mode" and
    "ненавидит dark mode" overwrite each other. The result is empty when no
    usable character is left. The default ``max_len`` equals the maximum
    length of ``PreferenceProperties.statement``.

    Examples:
        >>> slugify("I really love café !!")
        'i-really-love-cafe'
        >>> slugify("Любит dark mode")
        'любит-dark-mode'
    """

    if not text:
        return ""
    decomposed = unicodedata.normalize("NFKD", text.lower())
    unaccented = re.sub(r"([\x00-\x7f])[\u0300-\u036f]+", r"\1", decomposed)
    kept = "".join(
        char
        for char in unicodedata.normalize("NFC", unaccented)
        if char.isascii() or unicodedata.category(char)[0] in "LMNS"
    ).lower()
    slug = re.sub(r"[\x00-\x2f\x3a-\x60\x7b-\x7f]+", "-", kept).strip("-")
    if not slug:
        return ""
    if len(slug) <= max_len:
        return slug
    trimmed = slug[:max_len].rstrip("-")
    last_dash = trimmed.rfind("-")
    if last_dash >= max_len // 2:
        return trimmed[:last_dash]
    return trimmed


def canonicalize_preference_names(raws: Iterable[RawExtraction]) -> None:
    """Set the name of every preference to the slug of its statement, in place.

    The LLM words the name differently between runs, and the ``_id`` is built
    from the name. Call this before ``resolve_supersessions`` so that the same
    statement always gets the same ``_id``. A preference without a statement
    keeps its name.
    """

    for raw in raws:
        for node in raw.extracted.nodes:
            if node.type != NodeType.PREFERENCE:
                continue
            statement = _preference_statement(node)
            if not statement:
                continue
            slug = slugify(statement)
            if not slug:
                continue
            node.name = slug


@dataclass
class SupersessionDecision:
    """Outcome of the contradiction judge for one incoming row.

    The optional fields are ``None`` when nothing was superseded. For a fact,
    ``old_statement`` is the object of the old fact.
    """

    node: ExtractedNode
    old_node_id: str | None = None
    old_statement: str | None = None
    new_node_id: str | None = None
    valid_from: datetime | None = None
    valid_until: datetime | None = None
    judge_confidence: float | None = None
    candidates_judged: int = 0

    @property
    def superseded(self) -> bool:
        return self.old_node_id is not None


def _preference_statement(node: ExtractedNode) -> str | None:
    if not node.properties:
        return None
    statement = node.properties.get("statement")
    if isinstance(statement, str) and statement.strip():
        return statement.strip()
    return None


def _preference_category(node: ExtractedNode) -> str | None:
    if not node.properties:
        return None
    category = node.properties.get("category")
    if isinstance(category, str) and category.strip():
        return category.strip()
    return None


def _fact_object(node: ExtractedNode) -> str | None:
    """Return the ``object`` property of a fact, or ``None`` when blank.

    ``object`` is the alias of ``FactProperties.object_``. Validation stores
    the alias, so a row never carries ``object_``.
    """

    if not node.properties:
        return None
    value = node.properties.get("object")
    if isinstance(value, str) and value.strip():
        return value.strip()
    return None


def _fact_subject_predicate(node: ExtractedNode) -> tuple[str, str] | None:
    if not node.properties:
        return None
    subject = node.properties.get("subject")
    predicate = node.properties.get("predicate")
    if (
        isinstance(subject, str)
        and subject.strip()
        and isinstance(predicate, str)
        and predicate.strip()
    ):
        return subject.strip(), predicate.strip()
    return None


def _candidate_sort_key(doc: dict[str, Any]) -> tuple[int, datetime]:
    """Sort key that puts the most recent row first when reversed.

    Only a row that superseded another one has ``valid_from``. Rows without
    any timestamp come last.
    """

    ts = doc.get("valid_from") or doc.get("created_at")
    if isinstance(ts, datetime):
        return (1, ts)
    return (0, datetime.min.replace(tzinfo=UTC))


async def _find_preference_candidates(
    *,
    database: Any,
    user_id: PydanticObjectId,
    category: str,
    exclude_id: str | None,
    cap: int,
) -> list[dict[str, Any]]:
    """Fetch up to ``cap`` current preferences of a category, most recent first.

    ``exclude_id`` is the ``_id`` of the incoming row, which may already be
    stored. ``cap`` bounds the number of judge calls.
    """

    cursor = database[MEMORY_COLLECTION].find(
        {
            "user_id": user_id,
            "kind": "node",
            "type": NodeType.PREFERENCE.value,
            "properties.category": category,
            "$or": [
                {"valid_until": {"$exists": False}},
                {"valid_until": None},
            ],
        }
    )
    docs = [doc async for doc in cursor]
    if exclude_id is not None:
        docs = [d for d in docs if d.get("_id") != exclude_id]
    docs.sort(key=_candidate_sort_key, reverse=True)
    return docs[:cap]


async def _find_fact_candidates(
    *,
    database: Any,
    user_id: PydanticObjectId,
    subject: str,
    predicate: str,
    exclude_id: str | None,
    cap: int,
) -> list[dict[str, Any]]:
    """Fetch up to ``cap`` current facts, most recent first."""

    cursor = database[MEMORY_COLLECTION].find(
        {
            "user_id": user_id,
            "kind": "node",
            "type": NodeType.FACT.value,
            "properties.subject": subject,
            "properties.predicate": predicate,
            "$or": [
                {"valid_until": {"$exists": False}},
                {"valid_until": None},
            ],
        }
    )
    docs = [doc async for doc in cursor]
    if exclude_id is not None:
        docs = [d for d in docs if d.get("_id") != exclude_id]
    docs.sort(key=_candidate_sort_key, reverse=True)
    return docs[:cap]


def _candidate_statement(cand: dict[str, Any]) -> str | None:
    """Return the text of a stored row that the judge compares.

    Preferences keep it in ``statement`` and facts in ``object``.
    """

    cand_props = cand.get("properties") or {}
    for key in ("statement", "object"):
        value = cand_props.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return None


async def _maybe_supersede(
    *,
    database: Any,
    user_id: PydanticObjectId,
    llm: BaseLLM,
    embedding_model: BaseEmbeddingModel,
    new_node: ExtractedNode,
    new_statement: str,
    candidates: list[dict[str, Any]],
    now: datetime,
) -> SupersessionDecision:
    """Judge the candidates in order and supersede the first contradicted one.

    The vector is stored on the new row, so it uses the ``document``
    **Embedding role**. Its input is cleaned like
    ``embedding_text.entity_embedding_text`` cleans it. Voyage answers 400 on
    control characters and lone surrogates, and an **Embedding reset** must
    rebuild the same vector. The judge and the stored statement keep the raw
    text.

    When the statement is blank after cleaning or the embedding call fails,
    the row is written without a vector and the indexing backfill adds it
    later.
    """

    new_vector: list[float] = []
    embeddable_statement = strip_invalid_chars(new_statement).strip()
    if not embeddable_statement:
        logger.warning(
            "preference_supersession: statement %r sanitizes to blank; "
            "writing supersession without embedding column",
            new_statement,
        )
    else:
        try:
            embedded = await embedding_model.embed(
                [embeddable_statement], input_type="document"
            )
        except Exception:  # noqa: BLE001
            logger.warning(
                "preference_supersession: failed to embed statement %r; "
                "writing supersession without embedding column",
                new_statement,
                exc_info=True,
            )
        else:
            new_vector = embedded[0] if embedded else []

    candidates_judged = 0
    for cand in candidates:
        old_statement = _candidate_statement(cand)
        if not old_statement:
            continue
        candidates_judged += 1
        is_contradiction, judge_confidence = await judge_contradiction(
            llm=llm,
            new_statement=new_statement,
            old_statement=old_statement,
        )
        logger.info(
            "preference_supersession: judge new=%r old=%r -> "
            "is_contradiction=%s confidence=%.2f",
            new_statement,
            old_statement,
            is_contradiction,
            judge_confidence,
        )
        if not is_contradiction:
            continue

        new_node_id = build_node_id(user_id, new_node.type, _normalize(new_node.name))
        old_node_id = str(cand["_id"])

        if new_node_id == old_node_id:
            logger.info(
                "preference_supersession: incoming row id %s == candidate id; "
                "skipping no-op supersession",
                new_node_id,
            )
            continue

        await _write_supersession(
            database=database,
            user_id=user_id,
            new_node=new_node,
            new_node_id=new_node_id,
            new_vector=new_vector,
            old_node_id=old_node_id,
            now=now,
            judge_confidence=judge_confidence,
        )

        return SupersessionDecision(
            node=new_node,
            old_node_id=old_node_id,
            old_statement=old_statement,
            new_node_id=new_node_id,
            valid_from=now,
            valid_until=now,
            judge_confidence=judge_confidence,
            candidates_judged=candidates_judged,
        )

    return SupersessionDecision(node=new_node, candidates_judged=candidates_judged)


async def _write_supersession(
    *,
    database: Any,
    user_id: PydanticObjectId,
    new_node: ExtractedNode,
    new_node_id: str,
    new_vector: list[float],
    old_node_id: str,
    now: datetime,
    judge_confidence: float,
) -> None:
    """Upsert the new row, close the old row and upsert the edge between them.

    The new row gets its full properties and embedding here, so it can be
    queried before the extraction write runs. That later write leaves
    ``valid_from`` and ``valid_until`` untouched.
    """

    collection = database[MEMORY_COLLECTION]
    properties = dict(new_node.properties or {})
    set_payload: dict[str, Any] = {
        "valid_from": now,
        "valid_until": None,
        "updated_at": now,
        "properties": properties,
    }
    if new_vector:
        set_payload["embedding"] = to_stored_vector(new_vector)

    await collection.update_one(
        {"_id": new_node_id},
        {
            "$setOnInsert": {
                "user_id": user_id,
                "kind": "node",
                "type": new_node.type.value,
                "name": new_node.name,
                "subtype": new_node.subtype,
                "created_at": now,
            },
            "$set": set_payload,
        },
        upsert=True,
    )
    await collection.update_one(
        {"_id": old_node_id},
        {"$set": {"valid_until": now, "updated_at": now}},
    )
    edge_id = build_edge_id(new_node_id, EdgeType.SUPERSEDED_BY, old_node_id)
    await collection.update_one(
        {"_id": edge_id},
        {
            "$setOnInsert": {
                "user_id": user_id,
                "kind": "edge",
                "type": EdgeType.SUPERSEDED_BY.value,
                "source_node_id": new_node_id,
                "source_type": new_node.type.value,
                "target_node_id": old_node_id,
                "target_type": new_node.type.value,
                "sources": [],
                "created_at": now,
            },
            "$set": {
                "properties": {
                    "superseded_at": now,
                    "reason": "contradiction",
                    "judge_confidence": judge_confidence,
                },
                "updated_at": now,
            },
        },
        upsert=True,
    )


async def resolve_supersessions(
    *,
    database: Any,
    user_id: PydanticObjectId,
    llm: BaseLLM,
    embedding_model: BaseEmbeddingModel,
    raws: Iterable[RawExtraction],
    now: datetime | None = None,
) -> list[SupersessionDecision]:
    """Judge every incoming preference and fact against its current rows.

    A preference is compared within its category, and a fact within its
    subject and predicate. Candidates are not filtered by embedding
    similarity, because contradictions can score low. "Prefers dark mode" and
    "prefers light mode" have a cosine similarity of about 0.64 with
    ``all-MiniLM-L6-v2``.

    The config is read on every call, so an override applies without a
    restart.
    """

    now = now or datetime.now(tz=UTC)
    cap = load_app_config().extraction.dedup.supersession_candidate_cap
    decisions: list[SupersessionDecision] = []

    for raw in raws:
        for node in raw.extracted.nodes:
            decision: SupersessionDecision | None = None
            if node.type == NodeType.PREFERENCE:
                statement = _preference_statement(node)
                category = _preference_category(node)
                if not statement or not category:
                    continue
                new_node_id = build_node_id(user_id, node.type, _normalize(node.name))
                candidates = await _find_preference_candidates(
                    database=database,
                    user_id=user_id,
                    category=category,
                    exclude_id=new_node_id,
                    cap=cap,
                )
                if not candidates:
                    continue
                decision = await _maybe_supersede(
                    database=database,
                    user_id=user_id,
                    llm=llm,
                    embedding_model=embedding_model,
                    new_node=node,
                    new_statement=statement,
                    candidates=candidates,
                    now=now,
                )
            elif node.type == NodeType.FACT:
                sp = _fact_subject_predicate(node)
                statement = _fact_object(node)
                if sp is None or not statement:
                    continue
                subject, predicate = sp
                new_node_id = build_node_id(user_id, node.type, _normalize(node.name))
                candidates = await _find_fact_candidates(
                    database=database,
                    user_id=user_id,
                    subject=subject,
                    predicate=predicate,
                    exclude_id=new_node_id,
                    cap=cap,
                )
                if not candidates:
                    continue
                decision = await _maybe_supersede(
                    database=database,
                    user_id=user_id,
                    llm=llm,
                    embedding_model=embedding_model,
                    new_node=node,
                    new_statement=statement,
                    candidates=candidates,
                    now=now,
                )

            if decision is None or not decision.superseded:
                continue

            decisions.append(decision)

    return decisions


async def write_self_has_preference_edges(
    *,
    database: Any,
    user_id: PydanticObjectId,
    raws: Iterable[RawExtraction],
    now: datetime | None = None,
) -> int:
    """Upsert a ``has`` edge from ``person:self`` to each preference.

    The LLM is not allowed to emit ``has`` edges, so the pipeline writes them.
    Returns the number of edges upserted.
    """

    now = now or datetime.now(tz=UTC)
    self_person_id = build_node_id(user_id, NodeType.PERSON, "self")
    collection = database[MEMORY_COLLECTION]
    count = 0
    for raw in raws:
        for node in raw.extracted.nodes:
            if node.type != NodeType.PREFERENCE:
                continue
            if not node.name or not node.name.strip():
                continue
            preference_id = build_node_id(
                user_id, NodeType.PREFERENCE, _normalize(node.name)
            )
            edge_id = build_edge_id(self_person_id, EdgeType.HAS, preference_id)
            await collection.update_one(
                {"_id": edge_id},
                {
                    "$setOnInsert": {
                        "user_id": user_id,
                        "kind": "edge",
                        "type": EdgeType.HAS.value,
                        "source_node_id": self_person_id,
                        "source_type": NodeType.PERSON.value,
                        "target_node_id": preference_id,
                        "target_type": NodeType.PREFERENCE.value,
                        "sources": [],
                        "created_at": now,
                    },
                    "$set": {
                        "updated_at": now,
                    },
                },
                upsert=True,
            )
            count += 1
    return count
