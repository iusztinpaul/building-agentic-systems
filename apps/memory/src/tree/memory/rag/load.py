"""The RAG load stage, which writes the rows of a split document in both modes.

The rows form a tree through ``parent_id``::

    document  <--  chunk/parent  <--  chunk/child

Only children carry a vector. The rows carry no ``name``, because the **Text
search index** covers ``name`` and a URI there would let a query match a document
by its URL.
"""

from __future__ import annotations

import asyncio
import logging
import re
from datetime import UTC, datetime
from typing import Any

from beanie import PydanticObjectId
from pymongo import DeleteMany, UpdateOne
from pymongo.errors import AutoReconnect, NetworkTimeout

from tree.entities.memory import (
    MEMORY_COLLECTION,
    RAG_NODE_TYPES,
    build_rag_row_id,
    to_stored_vector,
)
from tree.memory.rag.embedding import child_embedding_text
from tree.memory.rag.types import ParentChunk

logger = logging.getLogger(__name__)

type RagRowOp = UpdateOne | DeleteMany

LOAD_BATCH_OPS = 500

LOAD_RETRIES = 3
LOAD_RETRY_BASE_DELAY_S = 2.0


def parent_chunk_name(source_uri: str, parent_index: int) -> str:
    """Return the extractor's edge-endpoint key of a **Parent chunk**, never stored."""

    return f"{source_uri}#parent-{parent_index}"


def child_chunk_name(source_uri: str, parent_index: int, child_index: int) -> str:
    """Return the extractor's edge-endpoint key of a **Child chunk**, never stored."""

    return f"{parent_chunk_name(source_uri, parent_index)}#child-{child_index}"


def document_row_id(user_id: PydanticObjectId, source_uri: str) -> str:
    return build_rag_row_id(user_id, "document", source_uri)


def parent_row_id(user_id: PydanticObjectId, source_uri: str, parent_index: int) -> str:
    """Return the ``_id`` of a parent-chunk row.

    It is also the ``chunk_id`` of everything the LLM extracts from that parent.
    """

    return build_rag_row_id(user_id, "chunk", source_uri, parent_index)


def child_row_id(
    user_id: PydanticObjectId, source_uri: str, parent_index: int, child_index: int
) -> str:
    return build_rag_row_id(user_id, "chunk", source_uri, parent_index, child_index)


def build_rag_row_ops(
    *,
    user_id: PydanticObjectId,
    document_id: str,
    source_uri: str,
    source_type: str,
    title: str | None,
    date: str | None,
    parents: list[ParentChunk],
    child_vectors: dict[str, list[float]],
) -> list[RagRowOp]:
    """Build the upserts of one document, then the deletes of the chunks it lost.

    ``child_vectors`` is keyed by the **Contextual header** text. A child without
    a vector is written without ``embedding``, and the indexing backfill fills
    it. A document without chunks still gets its row, because the coordinator
    would otherwise treat it as pending on every run.
    """

    now = datetime.now(tz=UTC)
    doc_id = document_row_id(user_id, source_uri)
    chunk_ids: list[str] = []
    ops: list[RagRowOp] = [
        _build_node_op(
            user_id=user_id,
            node_id=doc_id,
            node_type="document",
            subtype=None,
            parent_id=None,
            chunk_index=None,
            properties={
                "source_type": source_type,
                "source_uri": source_uri,
                "title": title,
                "date": date,
            },
            embedding=None,
            source_document_id=document_id,
            now=now,
        )
    ]

    for parent in parents:
        pid = parent_row_id(user_id, source_uri, parent.index)
        chunk_ids.append(pid)
        ops.append(
            _build_node_op(
                user_id=user_id,
                node_id=pid,
                node_type="chunk",
                subtype="parent",
                parent_id=doc_id,
                chunk_index=parent.index,
                properties=_chunk_properties(
                    source_type=source_type,
                    source_uri=source_uri,
                    date=date,
                    title=title,
                    heading_path=parent.heading_path,
                    content=parent.content,
                ),
                embedding=None,
                source_document_id=document_id,
                now=now,
            )
        )
        for child in parent.children:
            text = child_embedding_text(
                title=title,
                heading_path=parent.heading_path,
                content=child.content,
            )
            cid = child_row_id(user_id, source_uri, parent.index, child.index)
            chunk_ids.append(cid)
            ops.append(
                _build_node_op(
                    user_id=user_id,
                    node_id=cid,
                    node_type="chunk",
                    subtype="child",
                    parent_id=pid,
                    chunk_index=child.index,
                    properties=_chunk_properties(
                        source_type=source_type,
                        source_uri=source_uri,
                        date=date,
                        title=title,
                        heading_path=parent.heading_path,
                        content=child.content,
                    ),
                    embedding=child_vectors.get(text),
                    source_document_id=document_id,
                    now=now,
                )
            )

    return ops + _stale_chunk_ops(user_id, source_uri, chunk_ids)


def _stale_chunk_ops(
    user_id: PydanticObjectId, source_uri: str, chunk_ids: list[str]
) -> list[RagRowOp]:
    """Build the deletes for chunk rows outside ``chunk_ids`` and for their edges.

    Chunk ids are positional, so upserts alone would keep the tail of a document
    that splits into fewer chunks than before. The pattern matches the whole
    position suffix, so that a document whose URI starts with this one keeps its
    rows.
    """

    prefix = re.escape(build_rag_row_id(user_id, "chunk", source_uri))
    stale = {"$regex": rf"^{prefix}:p\d+(:c\d+)?$", "$nin": chunk_ids}
    scope = {"user_id": user_id}
    return [
        DeleteMany({**scope, "kind": "node", "_id": stale}),
        DeleteMany({**scope, "kind": "edge", "source_node_id": stale}),
        DeleteMany({**scope, "kind": "edge", "target_node_id": stale}),
    ]


def _chunk_properties(
    *,
    source_type: str,
    source_uri: str,
    date: str | None,
    title: str | None,
    heading_path: list[str],
    content: str,
) -> dict[str, Any]:
    """Return the properties of a chunk row, the same for parents and children.

    ``title`` and ``heading_path`` are copied onto both levels. A child row alone
    can rebuild its embedding text, and a parent row alone can render a hit.
    """

    return {
        "source_type": source_type,
        "source_uri": source_uri,
        "date": date,
        "title": title,
        "heading_path": list(heading_path),
        "content": content,
    }


def _build_node_op(
    *,
    user_id: PydanticObjectId,
    node_id: str,
    node_type: str,
    subtype: str | None,
    parent_id: str | None,
    chunk_index: int | None,
    properties: dict[str, Any],
    embedding: list[float] | None,
    source_document_id: str,
    now: datetime,
) -> UpdateOne:
    """Build one idempotent upsert that keeps ``created_at`` and adds to ``sources``.

    ``properties`` needs ``$literal``. MongoDB merges a plain dict key by key in a
    pipeline ``$set``, so a key from an older chunking config would survive. A
    row without a vector has no ``embedding`` field, so that the indexing
    backfill finds it.
    """

    if node_type not in RAG_NODE_TYPES:
        raise ValueError(
            f"the RAG loader only writes {sorted(RAG_NODE_TYPES)} rows; "
            f"got type={node_type!r}"
        )
    return UpdateOne(
        {"_id": node_id},
        [
            {
                "$set": {
                    "user_id": user_id,
                    "kind": "node",
                    "type": node_type,
                    "subtype": subtype,
                    "parent_id": parent_id,
                    "chunk_index": chunk_index,
                    "properties": {"$literal": properties},
                    "embedding": (
                        to_stored_vector(embedding) if embedding else "$$REMOVE"
                    ),
                    "sources": {
                        "$setUnion": [
                            {"$ifNull": ["$sources", []]},
                            [PydanticObjectId(source_document_id)],
                        ]
                    },
                    "created_at": {"$ifNull": ["$created_at", now]},
                    "updated_at": now,
                }
            },
        ],
        upsert=True,
    )


def batch_document_ops(
    documents_ops: list[list[RagRowOp]], batch_ops: int = LOAD_BATCH_OPS
) -> list[list[RagRowOp]]:
    """Pack whole documents into batches of about ``batch_ops`` ops.

    A document is never split. It counts as ingested as soon as one of its rows
    lists it in ``sources``, so a half-written document would never be picked up
    again.
    """

    batches: list[list[RagRowOp]] = []
    current: list[RagRowOp] = []
    for ops in documents_ops:
        if current and len(current) + len(ops) > batch_ops:
            batches.append(current)
            current = []
        current.extend(ops)
    if current:
        batches.append(current)
    return batches


async def _write_batch(collection: Any, ops: list[RagRowOp]) -> None:
    """Write one batch, and retry when the connection drops.

    A retry is safe because every op is an upsert on a fixed ``_id`` or a delete
    that excludes the upserted ids.
    """

    for attempt in range(1, LOAD_RETRIES + 1):
        try:
            await collection.bulk_write(ops, ordered=False)
            return
        except AutoReconnect, NetworkTimeout:
            if attempt == LOAD_RETRIES:
                raise
            delay = LOAD_RETRY_BASE_DELAY_S * 2 ** (attempt - 1)
            logger.warning(
                "load_rag_rows: bulk_write of %d ops dropped (attempt %d/%d); "
                "retrying in %.0fs",
                len(ops),
                attempt,
                LOAD_RETRIES,
                delay,
                exc_info=True,
            )
            await asyncio.sleep(delay)


async def load_rag_rows(
    *,
    database: Any,
    documents_ops: list[list[RagRowOp]],
    batch_ops: int = LOAD_BATCH_OPS,
) -> int:
    """Write the ops of a run and return the number of rows written.

    ``documents_ops`` holds one list per document. The batches run in sequence,
    so a failure keeps every earlier batch and leaves the later documents
    pending. One write for a whole run of about 37,000 ops ran for 6 minutes on
    Atlas M0 until the server closed the connection, and nothing was written.
    """

    batches = batch_document_ops(documents_ops, batch_ops)
    collection = database[MEMORY_COLLECTION]
    written = 0
    for index, ops in enumerate(batches, start=1):
        await _write_batch(collection, ops)
        written += sum(isinstance(op, UpdateOne) for op in ops)
        logger.info(
            "load_rag_rows: batch %d/%d written (%d rows so far)",
            index,
            len(batches),
            written,
        )
    return written
