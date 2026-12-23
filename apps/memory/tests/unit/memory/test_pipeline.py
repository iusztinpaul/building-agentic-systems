"""The memory flows, run whole against the test database with only the models faked."""

from __future__ import annotations

import asyncio
import hashlib
import logging
from collections.abc import AsyncIterator, Awaitable, Callable
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from beanie import PydanticObjectId
from hypothesis import given
from hypothesis import strategies as st
from prefect import Task
from prefect.serializers import JSONSerializer
from pytest_mock import MockerFixture

from tests.unit.conftest import TEST_DATABASE
from tree.config.app_config import ChunkingConfig, app_config
from tree.config.settings import settings
from tree.db import init_mongodb
from tree.entities.documents import Document, SourceType
from tree.entities.memory import (
    MEMORY_COLLECTION,
    NodeType,
    build_edge_id,
    build_node_id,
    from_stored_vector,
)
from tree.entities.users import User
from tree.memory import pipeline
from tree.memory.clustering.store import ChildEmbeddingRow, ClusterWriteCounts
from tree.memory.clustering.types import ClusteringResult
from tree.memory.graph import extraction
from tree.memory.graph.dedup import DeduplicationConfig, DeduplicationResult
from tree.memory.graph.resolution.types import ResolvedEntity
from tree.memory.graph.types import (
    ChunkedDocument,
    EmbeddingMap,
    ExtractedNode,
    ExtractionResult,
    RawExtraction,
    ResolutionOutput,
    WriteSummary,
)
from tree.memory.pipeline import (
    _build_cluster_infos,
    _clean_and_chunk,
    _dedupe_entities,
    _embed_children,
    _embed_entities,
    _resolve_entities,
    _run_extraction_worker_body,
    _split_documents,
    _stack_embeddings,
    child_embedding_texts,
    memory_clustering,
    memory_extract_etl_worker,
)
from tree.memory.rag.embedding import child_embedding_text
from tree.memory.rag.load import child_row_id, document_row_id, parent_row_id
from tree.memory.rag.types import ChildChunk, ParentChunk
from tree.models.base import BaseEmbeddingModel, BaseLLM, EmbeddingRole
from tree.models.exceptions import ModelError

_USER_ID = PydanticObjectId("507f1f77bcf86cd799439011")
_OTHER_USER_ID = PydanticObjectId("507f1f77bcf86cd799439022")
_AUDIT_COLLECTIONS = ("extraction_rejections", "extraction_dropped_fields")
_BOB = {"name": "Bob", "type": "person", "subtype": "individual", "properties": {}}
_KNOWS = {
    "type": "related_to",
    "semantic_type": "knows",
    "source_type": "person",
    "source_node_id": "Alice",
    "target_type": "person",
    "target_node_id": "Bob",
    "properties": {},
}


def _vector(text: str) -> list[float]:
    """A vector that names the text it was embedded from."""

    return [float(byte) for byte in hashlib.sha256(text.encode()).digest()[:4]]


class _RecordingEmbeddingModel(BaseEmbeddingModel):
    def __init__(self) -> None:
        self.texts: list[str] = []

    @property
    def dimensions(self) -> int:
        return 4

    async def embed(
        self, texts: list[str], input_type: EmbeddingRole | None = None
    ) -> list[list[float]]:
        self.texts.extend(texts)
        return [_vector(text) for text in texts]


class _RecordingLLM(BaseLLM):
    def __init__(self) -> None:
        self.prompts: list[str] = []
        self.alice = {
            "name": "Alice",
            "type": "person",
            "subtype": "individual",
            "properties": {"email": f"{PydanticObjectId()}@example.com"},
        }
        self.response: dict[str, Any] = {
            "nodes": [self.alice, _BOB],
            "edges": [_KNOWS],
        }

    async def generate_json(
        self, prompt: str, *, system: str | None = None
    ) -> dict[str, Any]:
        self.prompts.append(prompt)
        return self.response


@pytest.fixture(autouse=True)
def vector_index_check(mocker: MockerFixture) -> AsyncMock:
    """The live vector-index check; unit tests have no search index."""

    return mocker.patch.object(
        pipeline, "assert_settings_match_live_vector_index", new_callable=AsyncMock
    )


@pytest.fixture
async def database() -> AsyncIterator[Any]:
    client = await init_mongodb(
        settings.mongo.mongo_uri.get_secret_value(), TEST_DATABASE
    )
    yield client[TEST_DATABASE]
    for name in (MEMORY_COLLECTION, *_AUDIT_COLLECTIONS):
        await client[TEST_DATABASE][name].delete_many({})


class _Worker:
    """One stored user and document, and the ingestion body to run over them."""

    def __init__(
        self,
        mocker: MockerFixture,
        monkeypatch: pytest.MonkeyPatch,
        database: Any,
        user: User,
        document: Document,
    ) -> None:
        self._mocker = mocker
        self._monkeypatch = monkeypatch
        self._database = database
        self.user = user
        self.document = document
        self.memory = database[MEMORY_COLLECTION]
        self.llm = _RecordingLLM()
        self.search_model = _RecordingEmbeddingModel()
        self.resolution_model = _RecordingEmbeddingModel()
        self.supersession = mocker.patch.object(
            pipeline, "resolve_supersessions", new_callable=AsyncMock
        )
        mocker.patch.object(
            pipeline, "write_self_has_preference_edges", new_callable=AsyncMock
        )
        client = MagicMock()
        client.__getitem__.return_value = database
        mocker.patch.object(
            pipeline, "init_mongodb", new=AsyncMock(return_value=client)
        )
        for factory, model in (
            ("get_llm", self.llm),
            ("get_search_embedding_model", self.search_model),
            ("get_resolution_embedding_model", self.resolution_model),
        ):
            mocker.patch.object(pipeline, factory, return_value=model)
        monkeypatch.setenv("TREE_EXTRACTION__DEDUP__ENABLED", "false")

    async def run(
        self, mode: str, *, user_id: PydanticObjectId | None = None
    ) -> WriteSummary:
        self._monkeypatch.setenv("TREE_MEMORY__MODE", mode)
        self._mocker.patch.object(app_config.memory, "mode", mode)
        return await _run_extraction_worker_body(
            user_id=user_id or self.user.id,
            document_ids=[str(self.document.id)],
            log=logging.getLogger("test.worker"),
        )

    async def rows(self, **query: Any) -> list[dict[str, Any]]:
        return await self.memory.find(query).to_list()

    async def audit(self, name: str) -> list[dict[str, Any]]:
        return await self._database[name].find({}).to_list()


@pytest.fixture
async def worker(
    mocker: MockerFixture, monkeypatch: pytest.MonkeyPatch, database: Any
) -> AsyncIterator[_Worker]:
    """A 48-token document, split into 2 parents of 3 children each.

    The title and Alice's email are unique per test because they are part of the
    embedded texts, and the task cache outlives a test.
    """

    monkeypatch.setenv("TREE_MEMORY__CHUNKING__STRATEGY", "fixed_tokens")
    for level, size in (("PARENT", "24"), ("CHILD", "8")):
        monkeypatch.setenv(f"TREE_MEMORY__CHUNKING__{level}__SIZE", size)
        monkeypatch.setenv(f"TREE_MEMORY__CHUNKING__{level}__OVERLAP", "0")
    user = User(identifier=f"pipeline-test-{PydanticObjectId()}")
    await user.insert()
    document = Document(
        source_type=SourceType.WEB,
        source_uri="https://example.com/Mixed-Case",
        user_id=user.id,
        title=f"Memory for AI Agents {PydanticObjectId()}",
        content=" ".join(f"word{i}" for i in range(24)),
    )
    await document.insert()
    await database[MEMORY_COLLECTION].delete_many({})

    yield _Worker(mocker, monkeypatch, database, user, document)

    await document.delete()
    await user.delete()


class TestWorkerWrites:
    async def test_rag_mode_stores_only_the_chunk_hierarchy(
        self, worker: _Worker
    ) -> None:
        summary = await worker.run("rag")

        rows = await worker.rows()
        assert sorted(row.get("subtype") or row["type"] for row in rows) == [
            *["child"] * 6,
            "document",
            *["parent"] * 2,
        ]
        assert {row["kind"] for row in rows} == {"node"}
        assert summary == WriteSummary(documents_processed=1, nodes_written=9)
        assert worker.llm.prompts == []

    @pytest.mark.parametrize("mode", ["rag", "graphrag"])
    async def test_only_children_are_embedded_with_their_contextual_header(
        self, worker: _Worker, mode: str
    ) -> None:
        await worker.run(mode)

        for row in await worker.rows(subtype="child"):
            text = child_embedding_text(
                title=worker.document.title,
                heading_path=row["properties"]["heading_path"],
                content=row["properties"]["content"],
            )
            assert from_stored_vector(row["embedding"]) == _vector(text)
        for row in await worker.rows(type="document") + await worker.rows(
            subtype="parent"
        ):
            assert "embedding" not in row

    async def test_graphrag_mode_adds_a_connected_graph(self, worker: _Worker) -> None:
        summary = await worker.run("graphrag")

        uri, user_id = worker.document.source_uri, worker.user.id
        alice = build_node_id(user_id, NodeType.PERSON, "alice")
        bob = build_node_id(user_id, NodeType.PERSON, "bob")
        document = document_row_id(user_id, uri)
        parents = [parent_row_id(user_id, uri, i) for i in range(2)]
        children = [
            [child_row_id(user_id, uri, i, j) for j in range(3)] for i in (0, 1)
        ]
        edges = await worker.rows(kind="edge")
        assert {edge["_id"] for edge in edges} == {
            *(build_edge_id(parent, "part_of", document) for parent in parents),
            *(
                build_edge_id(child, "part_of", parent)
                for parent, siblings in zip(parents, children, strict=True)
                for child in siblings
            ),
            build_edge_id(parents[0], "next", parents[1]),
            *(
                build_edge_id(first, "next", second)
                for siblings in children
                for first, second in zip(siblings, siblings[1:])
            ),
            build_edge_id(document, "mentions", alice),
            build_edge_id(document, "mentions", bob),
            build_edge_id(alice, "related_to", bob),
        }
        assert {
            row["_id"] for row in await worker.rows(kind="node", type="person")
        } == {alice, bob, build_node_id(user_id, NodeType.PERSON, "self")}
        assert len(await worker.rows(type={"$in": ["document", "chunk"]})) == 9
        assert {edge["type"] for edge in edges if edge.get("extractor")} == {
            "related_to"
        }
        assert all(edge["sources"] == [worker.document.id] for edge in edges)
        assert summary.edges_written == len(edges)

    async def test_graphrag_mode_extracts_once_from_each_parent(
        self, worker: _Worker
    ) -> None:
        await worker.run("graphrag")

        parents = await worker.rows(subtype="parent")
        assert len(worker.llm.prompts) == len(parents)
        for row in parents:
            assert any(row["properties"]["content"] in p for p in worker.llm.prompts)

    async def test_an_entity_is_stored_with_the_one_vector_computed_for_it(
        self, mocker: MockerFixture, monkeypatch: pytest.MonkeyPatch, worker: _Worker
    ) -> None:
        """Names go to the resolution model, never into the stored space."""

        monkeypatch.setenv("TREE_EXTRACTION__DEDUP__ENABLED", "true")
        for module in ("tree.memory.pipeline", "tree.memory.graph.add_entity"):
            mocker.patch(
                f"{module}.dedupe_entity",
                return_value=DeduplicationResult(action="none"),
            )

        await worker.run("graphrag")

        [alice] = await worker.rows(name="alice")
        [text] = [t for t in worker.search_model.texts if t.startswith("person: alice")]
        assert from_stored_vector(alice["embedding"]) == _vector(text)
        assert alice["sources"] == [worker.document.id]
        assert set(worker.resolution_model.texts) >= {"alice", "bob"}
        assert set(worker.search_model.texts).isdisjoint({"alice", "bob"})
        assert (
            worker.supersession.await_args.kwargs["embedding_model"]
            is worker.search_model
        )

    async def test_invalid_extractions_are_audited_instead_of_stored(
        self, worker: _Worker
    ) -> None:
        """A bad envelope loses the row; a bad field loses only the field."""

        extracted = worker.llm.alice
        worker.llm.response = {
            "nodes": [
                {**extracted, "properties": {**extracted["properties"], "bogus": 5}},
                {**_BOB, "name": ""},
                {"name": "x", "type": "weird"},
            ],
            "edges": [
                {**_KNOWS, "semantic_type": "made_up"},
                {**_KNOWS, "properties": {"bogus": 5}},
            ],
        }

        await worker.run("graphrag")

        [alice] = await worker.rows(name="alice")
        assert alice["properties"]["email"] == extracted["properties"]["email"]
        assert "bogus" not in alice["properties"]
        [knows] = await worker.rows(type="related_to")
        assert (knows["semantic_type"], knows["properties"]) == ("knows", {})
        rejected = await worker.audit("extraction_rejections")
        dropped = await worker.audit("extraction_dropped_fields")
        parents = {row["_id"] for row in await worker.rows(subtype="parent")}
        assert len(rejected) == 3 * len(parents)
        assert "unknown_type" in {row["rejection_reason"] for row in rejected}
        assert sorted((row["row_type"], row["dropped_field"]) for row in dropped) == [
            *[("person", "bogus")] * 2,
            *[("related_to", "bogus")] * 2,
        ]
        for rows in (rejected, dropped):
            assert {row["chunk_id"] for row in rows} == parents
            assert {row["user_id"] for row in rows} == {worker.user.id}
            assert {row["document_id"] for row in rows} == {worker.document.id}

    @pytest.mark.parametrize("mode", ["rag", "graphrag"])
    async def test_a_document_without_text_stores_only_its_own_row(
        self, worker: _Worker, mode: str
    ) -> None:
        await worker.document.set({"content": " "})

        summary = await worker.run(mode)

        assert [
            row["type"] for row in await worker.rows() if row.get("name") != "self"
        ] == ["document"]
        assert (summary.nodes_written, summary.edges_written) == (1, 0)
        assert worker.search_model.texts == worker.llm.prompts == []


class TestWorkerReruns:
    @pytest.mark.parametrize("mode", ["rag", "graphrag"])
    async def test_a_rerun_keeps_the_rows_and_embeds_nothing_again(
        self, worker: _Worker, mode: str
    ) -> None:
        await worker.run(mode)
        first = {row["_id"]: row["created_at"] for row in await worker.rows()}
        embedded = list(worker.search_model.texts)

        await worker.run(mode)

        assert {row["_id"]: row["created_at"] for row in await worker.rows()} == first
        assert worker.search_model.texts == embedded

    async def test_new_chunk_sizes_split_the_document_again(
        self, monkeypatch: pytest.MonkeyPatch, worker: _Worker
    ) -> None:
        await worker.run("rag")
        await worker.memory.delete_many({})
        monkeypatch.setenv("TREE_MEMORY__CHUNKING__CHILD__SIZE", "12")

        await worker.run("rag")

        assert len(await worker.rows(subtype="child")) == 4

    async def test_a_new_embedding_model_embeds_everything_again(
        self, mocker: MockerFixture, worker: _Worker
    ) -> None:
        await worker.run("graphrag")
        embedded = list(worker.search_model.texts)
        mocker.patch.object(app_config.models.search_embedding, "model", "voyage-next")

        await worker.run("graphrag")

        assert worker.search_model.texts == embedded * 2

    async def test_a_new_llm_changes_the_extraction_cache_input(
        self, mocker: MockerFixture, worker: _Worker
    ) -> None:
        extract = mocker.patch.object(
            pipeline,
            "llm_extract_entities_task",
            new=AsyncMock(side_effect=pipeline._llm_extract_entities),
        )
        for model in ("gemini-old", "gemini-next"):
            mocker.patch.object(app_config.models.llm, "model", model)
            await worker.run("graphrag")

        old, new = (call.kwargs["llm_identity"] for call in extract.await_args_list)
        assert old != new

    async def test_a_new_prompt_changes_the_extraction_cache_input(
        self, mocker: MockerFixture, worker: _Worker
    ) -> None:
        extract = mocker.patch.object(
            pipeline,
            "llm_extract_entities_task",
            new=AsyncMock(side_effect=pipeline._llm_extract_entities),
        )
        await worker.run("graphrag")
        await worker.run("graphrag")
        mocker.patch.object(extraction, "_SYSTEM_PROMPT", "Extract less. {ontology}")
        await worker.run("graphrag")

        first, same, changed = (
            call.kwargs["prompt_identity"] for call in extract.await_args_list
        )
        assert first == same != changed

    @pytest.mark.parametrize(
        "name",
        [
            "clean_and_chunk",
            "embed_children",
            "llm_extract_entities",
            "embed_entities",
        ],
    )
    async def test_every_cached_input_has_a_json_form(
        self, mocker: MockerFixture, worker: _Worker, name: str
    ) -> None:
        """Without one Prefect hashes a pickle, whose bytes differ per process."""

        cached = mocker.patch.object(
            pipeline,
            f"{name}_task",
            new=AsyncMock(side_effect=getattr(pipeline, f"_{name}")),
        )

        await worker.run("graphrag")

        call = cached.await_args
        assert JSONSerializer().dumps((call.args, call.kwargs))

    @pytest.mark.parametrize(
        ("cached_task", "changed_input"),
        [
            (pipeline.clean_and_chunk_task, "chunking"),
            (pipeline.embed_children_task, "embedding_identity"),
            (pipeline.embed_entities_task, "embedding_identity"),
            (pipeline.llm_extract_entities_task, "llm_identity"),
            (pipeline.llm_extract_entities_task, "prompt_identity"),
        ],
        ids=[
            "chunk",
            "embed-children",
            "embed-entities",
            "extract-llm",
            "extract-prompt",
        ],
    )
    def test_the_cache_ignores_trace_headers_but_not_what_shapes_the_output(
        self, cached_task: Task[..., Any], changed_input: str
    ) -> None:
        def key(**inputs: str) -> str | None:
            return _cache_key(cached_task, {changed_input: "old", **inputs})

        assert key(opik_trace_headers="run-1") == key(opik_trace_headers="run-2")
        assert key() != key(**{changed_input: "new"})

    @pytest.mark.parametrize(
        "write_task",
        [
            pipeline.load_rag_rows_task,
            pipeline.validate_raws_task,
            pipeline.apply_writes_task,
            pipeline.embed_nodes_task,
            pipeline.ensure_indexes_task,
            pipeline.write_clustering_run_task,
        ],
        ids=lambda task: task.name,
    )
    def test_a_write_is_never_answered_from_the_cache(
        self, write_task: Task[..., Any]
    ) -> None:
        """A cached write would leave a half-applied run half-applied."""

        assert _cache_key(write_task, {"rows": "same"}) is None

    def test_changed_splitting_code_misses_the_chunk_cache(self) -> None:
        old, new = (
            _cache_key(
                pipeline.clean_and_chunk_task, {"document": "d"}, source_code=code
            )
            for code in ("old", "new")
        )

        assert old != new


def _cache_key(
    cached_task: Task[..., Any], inputs: dict[str, str], *, source_code: str = "same"
) -> str | None:
    return cached_task.cache_policy.compute_key(
        task_ctx=SimpleNamespace(task=SimpleNamespace(source_code=source_code)),
        inputs=inputs,
        flow_parameters={},
    )


class TestWorkerRefusesToStart:
    @pytest.mark.parametrize(
        ("override", "message"),
        [
            (
                {
                    "TREE_EXTRACTION__RESOLUTION__TYPE_STRICT": "true",
                    "TREE_EXTRACTION__DEDUP__MATCH_SAME_TYPE_ONLY": "false",
                },
                "type_strict.*match_same_type_only",
            ),
            (
                {
                    "TREE_EXTRACTION__DEDUP__AUTO_MERGE_THRESHOLD": "0.5",
                    "TREE_EXTRACTION__DEDUP__FLAG_THRESHOLD": "0.8",
                },
                "auto_merge_threshold.*flag_threshold",
            ),
        ],
        ids=["type-strictness", "dedup-thresholds"],
    )
    async def test_on_conflicting_settings(
        self,
        mocker: MockerFixture,
        monkeypatch: pytest.MonkeyPatch,
        override: dict[str, str],
        message: str,
    ) -> None:
        connect = mocker.patch.object(pipeline, "init_mongodb", new_callable=AsyncMock)
        for name, value in override.items():
            monkeypatch.setenv(name, value)

        with pytest.raises(ValueError, match=message):
            await memory_extract_etl_worker.fn(user_id=_USER_ID)

        connect.assert_not_awaited()

    async def test_on_a_vector_index_of_another_dimension(
        self, vector_index_check: AsyncMock, worker: _Worker
    ) -> None:
        vector_index_check.side_effect = RuntimeError("Embedding dimension mismatch")

        with pytest.raises(RuntimeError, match="dimension mismatch"):
            await worker.run("rag")

        assert await worker.rows() == []

    async def test_but_not_on_a_missing_vector_index(
        self, vector_index_check: AsyncMock, worker: _Worker
    ) -> None:
        """The indexing phase, which runs later, creates it."""

        vector_index_check.side_effect = RuntimeError("vector_index not found on x")

        assert (await worker.run("rag")).documents_processed == 1


class TestWorkerPrewarm:
    @pytest.mark.parametrize(
        ("mode", "providers", "warmed"),
        [
            (
                "graphrag",
                {"llm": "modal", "resolution": "modal", "search": "modal"},
                ("LLM", "RESOLUTION-EMBEDDING", "SEARCH-EMBEDDING"),
            ),
            (
                "graphrag",
                {"llm": "modal", "resolution": "voyage", "search": "modal"},
                ("LLM", "SEARCH-EMBEDDING"),
            ),
            (
                "rag",
                {"llm": "modal", "resolution": "modal", "search": "modal"},
                ("SEARCH-EMBEDDING",),
            ),
            (
                "graphrag",
                {"llm": "gemini", "resolution": "openrouter", "search": "openrouter"},
                (),
            ),
        ],
        ids=["all-modal", "mixed", "rag-skips-graph-models", "no-modal"],
    )
    async def test_wakes_only_the_modal_servers_the_mode_uses(
        self,
        mocker: MockerFixture,
        worker: _Worker,
        modal_seam: SimpleNamespace,
        mode: str,
        providers: dict[str, str],
        warmed: tuple[str, ...],
    ) -> None:
        modal_seam.providers(**providers)
        prewarm = mocker.patch.object(
            pipeline, "prewarm_models", new_callable=AsyncMock
        )

        await worker.run(mode)

        prewarm.assert_awaited_once_with(*warmed)
        assert modal_seam.llm.call_count + modal_seam.embedding.call_count == len(
            warmed
        )

    async def test_a_dead_server_stops_the_run_before_any_document(
        self, mocker: MockerFixture, worker: _Worker
    ) -> None:
        split = mocker.spy(pipeline, "split_document")
        mocker.patch.object(
            pipeline, "prewarm_models", side_effect=ModelError("server is down")
        )

        with pytest.raises(ModelError, match="server is down"):
            await worker.run("graphrag")

        assert split.call_count == 0
        assert await worker.rows() == []

    async def test_another_tenants_document_is_not_read_and_wakes_nothing(
        self, mocker: MockerFixture, worker: _Worker
    ) -> None:
        prewarm = mocker.patch.object(
            pipeline, "prewarm_models", new_callable=AsyncMock
        )

        summary = await worker.run("graphrag", user_id=_OTHER_USER_ID)

        assert summary == WriteSummary(documents_processed=0)
        assert await worker.rows() == []
        prewarm.assert_not_awaited()


class TestCleanAndChunk:
    @pytest.mark.parametrize(
        ("content", "summary", "expected"),
        [
            ("Intro\nAccept all cookies\nBody", "Teaser", "Intro\nBody"),
            ("", "We study memory for agents.", "We study memory for agents."),
            (None, None, ""),
        ],
        ids=["content", "summary-only", "neither"],
    )
    async def test_chunks_the_cleaned_content_or_else_the_summary(
        self, content: str | None, summary: str | None, expected: str
    ) -> None:
        document = Document(
            source_type=SourceType.WEB,
            source_uri="https://example.com/a",
            user_id=_USER_ID,
            content=content,
            summary=summary,
        )

        chunked = await _clean_and_chunk(document, ChunkingConfig())

        assert "".join(parent.content for parent in chunked.parents) == expected


class _InFlight:
    """Counts overlapping calls; later calls finish first."""

    def __init__(self) -> None:
        self.current = 0
        self.peak = 0
        self.calls = 0

    async def __aenter__(self) -> None:
        self.current += 1
        self.calls += 1
        self.peak = max(self.peak, self.current)
        await asyncio.sleep(0.02 / self.calls)

    async def __aexit__(self, *_exc: object) -> None:
        self.current -= 1


@pytest.mark.parametrize("limit", [1, 3])
class TestBoundedConcurrency:
    async def test_documents_split_in_parallel_and_stay_in_order(
        self, mocker: MockerFixture, monkeypatch: pytest.MonkeyPatch, limit: int
    ) -> None:
        monkeypatch.setenv("TREE_EXTRACTION__DOC_CONCURRENCY", str(limit))
        in_flight = _InFlight()

        async def _chunk(doc: str, **_kwargs: Any) -> str:
            async with in_flight:
                return f"chunked {doc}"

        mocker.patch.object(pipeline, "clean_and_chunk_task", new=_chunk)
        docs = [f"d{i}" for i in range(6)]

        chunked = await _split_documents(docs, ChunkingConfig())

        assert chunked == [f"chunked {doc}" for doc in docs]
        assert in_flight.peak == limit

    async def test_dedup_searches_run_in_parallel_and_match_their_entity(
        self, mocker: MockerFixture, monkeypatch: pytest.MonkeyPatch, limit: int
    ) -> None:
        monkeypatch.setenv("TREE_EXTRACTION__DEDUP_CONCURRENCY", str(limit))
        in_flight = _InFlight()

        async def _dedupe(*, name: str, **_kwargs: Any) -> DeduplicationResult:
            async with in_flight:
                return DeduplicationResult(
                    action="merged", matched_node_id=f"match-{name}"
                )

        mocker.patch.object(pipeline, "dedupe_entity", new=_dedupe)
        resolved, embeddings = _resolved(*(f"n{i}" for i in range(6)))

        out = await _dedupe_entities(
            resolved, embeddings, MagicMock(), DeduplicationConfig(), _USER_ID
        )

        assert {key: d.matched_node_id for key, d in out.decisions.items()} == {
            f"d1|person|n{i}": f"match-n{i}" for i in range(6)
        }
        assert in_flight.peak == limit


@pytest.mark.parametrize("embed", [_embed_children, _embed_entities])
async def test_a_short_vector_list_is_an_error_not_a_missing_vector(
    mocker: MockerFixture, embed: Callable[..., Awaitable[dict[str, list[float]]]]
) -> None:
    mocker.patch.object(pipeline, "get_search_embedding_model")
    mocker.patch.object(pipeline, "embed_in_batches", return_value=[[0.1]])

    with pytest.raises(ValueError, match="zip"):
        await embed(["a", "b"], embedding_identity="any")


def test_repeated_child_texts_are_embedded_once_in_a_stable_order() -> None:
    """The order is part of the cache key, so it must not follow the documents."""

    def chunked(document_id: str, *contents: str) -> ChunkedDocument:
        return ChunkedDocument(
            document_id=document_id,
            source_uri=document_id,
            source_type="web",
            parents=[
                ParentChunk(
                    index=0,
                    content="parent",
                    children=[
                        ChildChunk(index=i, content=content)
                        for i, content in enumerate(contents)
                    ],
                )
            ],
        )

    docs = [chunked("d1", "shared", "b"), chunked("d2", "a", "shared")]

    texts = child_embedding_texts(docs)

    assert len(texts) == 3
    assert texts == child_embedding_texts(docs[::-1])


class TestResolveEntities:
    @pytest.fixture
    def resolver(self) -> MagicMock:
        return MagicMock(
            resolve_with_types=AsyncMock(
                return_value=[
                    ResolvedEntity(
                        original_name="john smith",
                        canonical_name="John Smith",
                        entity_type=NodeType.PERSON,
                        confidence=1.0,
                        match_type="exact",
                    )
                ]
            )
        )

    @staticmethod
    def _mention() -> RawExtraction:
        return RawExtraction(
            document_id="d1",
            source_uri="u1",
            chunked=ChunkedDocument(
                document_id="d1", source_uri="u1", source_type="web"
            ),
            extracted=ExtractionResult(
                nodes=[ExtractedNode(name="john smith", type=NodeType.PERSON)]
            ),
        )

    async def test_candidates_are_the_tenants_unmerged_rows_of_the_same_type(
        self, database: Any, resolver: MagicMock
    ) -> None:
        jean = {
            "_id": "jean",
            "user_id": _USER_ID,
            "kind": "node",
            "type": "person",
            "name": "Jean Smith",
            "canonical_name": "John Smith",
            "aliases": ["JS"],
        }
        await database[MEMORY_COLLECTION].insert_many(
            [
                jean,
                {**jean, "_id": "merged", "name": "Old", "merged_into": "jean"},
                {**jean, "_id": "foreign", "name": "Spy", "user_id": _OTHER_USER_ID},
                {**jean, "_id": "org", "name": "Acme", "type": "organization"},
            ]
        )

        out = await _resolve_entities([self._mention()], database, resolver, _USER_ID)

        candidates = resolver.resolve_with_types.await_args.kwargs
        assert candidates["existing_entities"] == {
            NodeType.PERSON: ["Jean Smith", "John Smith"]
        }
        assert candidates["existing_aliases"] == {"John Smith": ["JS"]}
        assert out.name_to_owner_id == {
            "person|Jean Smith": "jean",
            "person|John Smith": "jean",
        }

    async def test_warns_when_candidates_are_cut_off(
        self,
        monkeypatch: pytest.MonkeyPatch,
        caplog: pytest.LogCaptureFixture,
        database: Any,
        resolver: MagicMock,
    ) -> None:
        monkeypatch.setenv("TREE_EXTRACTION__RESOLUTION__MAX_CANDIDATES_PER_TYPE", "1")
        await database[MEMORY_COLLECTION].insert_many(
            {"user_id": _USER_ID, "kind": "node", "type": "person", "name": name}
            for name in ("a", "b")
        )

        with caplog.at_level(logging.WARNING, logger="tree.memory.pipeline"):
            out = await _resolve_entities(
                [self._mention()], database, resolver, _USER_ID
            )

        assert out.candidates_seen_by_type == {"person": 1}
        assert "PERSON candidate fetch hit cap (1)" in caplog.text


def _resolved(*names: str) -> tuple[ResolutionOutput, EmbeddingMap]:
    """Resolved PERSON entities of document ``d1`` and a vector for each."""

    keys = {name: f"d1|person|{name}" for name in names}
    return (
        ResolutionOutput(
            resolved_by_key={
                key: ResolvedEntity(
                    original_name=name,
                    canonical_name=name,
                    entity_type=NodeType.PERSON,
                    confidence=1.0,
                    match_type="exact",
                )
                for name, key in keys.items()
            },
            embeddable_text_by_key={key: f"text {n}" for n, key in keys.items()},
        ),
        EmbeddingMap(vectors={f"text {name}": _vector(name) for name in names}),
    )


class TestDedupeEntities:
    @staticmethod
    async def _dedupe(*, name: str, incoming_node_id: str, **_: Any) -> Any:
        if name == "new":
            return DeduplicationResult(action="none")
        matched = incoming_node_id if name == "itself" else "other-id"
        return DeduplicationResult(action="merged", matched_node_id=matched)

    async def test_an_entity_merges_into_another_row_but_never_into_itself(
        self, mocker: MockerFixture
    ) -> None:
        mocker.patch.object(pipeline, "dedupe_entity", side_effect=self._dedupe)
        resolved, embeddings = _resolved("itself", "duplicate", "new", "no vector")
        del embeddings.vectors["text no vector"]

        out = await _dedupe_entities(
            resolved, embeddings, MagicMock(), DeduplicationConfig(), _USER_ID
        )

        assert {key: d.action for key, d in out.decisions.items()} == {
            "d1|person|itself": "none",
            "d1|person|duplicate": "merged",
            "d1|person|new": "none",
            "d1|person|no vector": "none",
        }

    async def test_disabled_dedup_merges_nothing(self, mocker: MockerFixture) -> None:
        mocker.patch.object(pipeline, "dedupe_entity", side_effect=self._dedupe)

        out = await _dedupe_entities(
            *_resolved("duplicate"),
            MagicMock(),
            DeduplicationConfig(enabled=False),
            _USER_ID,
        )

        assert [d.action for d in out.decisions.values()] == ["none"]


async def test_the_coordinator_splits_documents_into_the_configured_shards(
    mocker: MockerFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("TREE_EXTRACTION__NUM_SHARDS", "2")
    mocker.patch.object(pipeline, "init_mongodb", new_callable=AsyncMock)
    fan_out = mocker.patch.object(
        pipeline, "_fan_out_extraction", new_callable=AsyncMock
    )

    await pipeline._coordinate_sharded_extraction(
        user_id=_USER_ID, document_ids=[f"d{i}" for i in range(5)]
    )

    assert fan_out.await_args.kwargs["shards"] == [["d0", "d1", "d2"], ["d3", "d4"]]


async def test_indexing_checks_the_index_it_ensured_and_returns_the_embedded_count(
    mocker: MockerFixture, vector_index_check: AsyncMock
) -> None:
    """Checked first, a brand-new database would fail its own first run."""

    ensured = False

    async def _ensure(*_args: Any, **_kwargs: Any) -> None:
        nonlocal ensured
        ensured = True

    def _check(*_args: Any) -> None:
        if not ensured:
            raise RuntimeError("vector_index not found")

    mocker.patch.object(pipeline, "init_mongodb", new_callable=AsyncMock)
    mocker.patch.object(pipeline, "embed_nodes_task", new=AsyncMock(return_value=42))
    mocker.patch.object(pipeline, "ensure_indexes_task", new=_ensure)
    vector_index_check.side_effect = _check

    assert await pipeline.memory_indexing.fn(user_id=_USER_ID) == 42


class TestBuildClusterInfos:
    @given(sizes=st.dictionaries(st.integers(0, 20), st.integers(1, 5), max_size=8))
    def test_clusters_are_numbered_from_the_largest(
        self, sizes: dict[int, int]
    ) -> None:
        centroids = {i: (float(i), -float(i)) for i in sizes}

        infos = _build_cluster_infos(sizes=sizes, centroids=centroids)

        assert [info.label for info in infos] == [
            f"Cluster {rank}" for rank in range(1, len(sizes) + 1)
        ]
        ranking = [(-info.size, info.cluster_id) for info in infos]
        assert ranking == sorted(ranking)
        assert {info.cluster_id: info.size for info in infos} == sizes
        assert {
            info.cluster_id: (info.centroid_x, info.centroid_y) for info in infos
        } == centroids


@pytest.fixture
def clustering(
    mocker: MockerFixture, monkeypatch: pytest.MonkeyPatch
) -> SimpleNamespace:
    """The clustering flow's stages; ``set_labels`` chooses what the fit returns."""

    monkeypatch.setenv("TREE_MEMORY__CLUSTERING__HDBSCAN__MIN_CLUSTER_SIZE", "3")
    mocker.patch.object(pipeline, "init_mongodb", new_callable=AsyncMock)
    stages = SimpleNamespace(
        current_run=mocker.patch.object(
            pipeline, "unchanged_run_id", return_value=None
        ),
        load=mocker.patch.object(
            pipeline, "load_child_embeddings_task", new_callable=AsyncMock
        ),
        fit=mocker.patch.object(
            pipeline, "reduce_and_cluster_task", new_callable=AsyncMock
        ),
        write=mocker.patch.object(
            pipeline,
            "write_clustering_run_task",
            new_callable=AsyncMock,
            return_value=ClusterWriteCounts(
                clusters_written=0, chunks_updated=0, clusters_deleted=0
            ),
        ),
    )

    def set_labels(*labels: int) -> None:
        stages.load.return_value = [
            ChildEmbeddingRow(chunk_id=f"c{i}", embedding=[float(i), 0.0])
            for i in range(len(labels))
        ]
        stages.fit.return_value = ClusteringResult(
            labels=list(labels),
            coords=[(float(i), i + 0.5) for i in range(len(labels))],
        )

    stages.set_labels = set_labels
    set_labels(0, 0, 0)
    return stages


class TestMemoryClustering:
    async def test_writes_every_chunk_and_one_row_per_cluster(
        self, clustering: SimpleNamespace
    ) -> None:
        clustering.set_labels(0, 0, 1, 1, 1, -1)

        stats = await memory_clustering(user_id=_USER_ID)

        written = clustering.write.await_args.kwargs
        assert written["chunk_ids"] == [f"c{i}" for i in range(6)]
        assert written["labels"] == [0, 0, 1, 1, 1, -1]
        assert written["coords"] == clustering.fit.return_value.coords
        assert [
            (c.cluster_id, c.label, c.size, c.centroid_x, c.centroid_y)
            for c in written["clusters"]
        ] == [(1, "Cluster 1", 3, 3.0, 3.5), (0, "Cluster 2", 2, 0.5, 1.0)]
        assert stats.model_dump() == {
            "run_id": written["run_id"],
            "chunks_total": 6,
            "clustered": 5,
            "noise": 1,
            "clusters": 2,
            "skipped_reason": None,
            "up_to_date": False,
        }

    async def test_an_all_noise_run_is_still_written(
        self, clustering: SimpleNamespace
    ) -> None:
        clustering.set_labels(-1, -1, -1)

        stats = await memory_clustering(user_id=_USER_ID)

        written = clustering.write.await_args.kwargs
        assert (written["clusters"], len(written["coords"])) == ([], 3)
        assert (stats.clusters, stats.clustered, stats.noise) == (0, 0, 3)

    async def test_a_corpus_too_small_to_cluster_keeps_the_previous_run(
        self, clustering: SimpleNamespace
    ) -> None:
        clustering.set_labels(0, 0)

        stats = await memory_clustering(user_id=_USER_ID)

        assert stats.skipped_reason == "2 child embeddings < min_cluster_size 3"
        assert (stats.chunks_total, stats.up_to_date) == (2, False)
        clustering.fit.assert_not_awaited()
        clustering.write.assert_not_awaited()

    async def test_an_up_to_date_run_loads_nothing(
        self, clustering: SimpleNamespace
    ) -> None:
        clustering.current_run.return_value = "run-0"

        stats = await memory_clustering(user_id=_USER_ID)

        assert stats.up_to_date
        assert "run-0" in (stats.skipped_reason or "")
        clustering.load.assert_not_awaited()
        clustering.write.assert_not_awaited()

    @pytest.mark.parametrize("knob", ["UMAP__N_NEIGHBORS", "HDBSCAN__MIN_SAMPLES"])
    async def test_a_changed_setting_makes_the_previous_run_stale(
        self,
        monkeypatch: pytest.MonkeyPatch,
        clustering: SimpleNamespace,
        knob: str,
    ) -> None:
        """The fingerprint checked against the last run is the one stored."""

        fingerprints = []
        for value in ("2", "2", "7"):
            monkeypatch.setenv(f"TREE_MEMORY__CLUSTERING__{knob}", value)
            await memory_clustering(user_id=_USER_ID)
            checked = clustering.current_run.await_args.kwargs["config_fingerprint"]
            assert clustering.write.await_args.kwargs["config_fingerprint"] == checked
            fingerprints.append(checked)

        assert fingerprints[0] == fingerprints[1] != fingerprints[2]


@pytest.mark.parametrize(
    ("bad_row", "message"),
    [
        ([float("nan"), 0.4], "1 of 2 child embeddings contain NaN"),
        ([float("inf"), 0.4], "1 of 2 child embeddings contain NaN or inf"),
        ([0.3, 0.4, 0.5], r"mixed widths \[2, 3\]"),
    ],
)
def test_a_corrupt_embedding_is_named_before_the_fit(
    bad_row: list[float], message: str
) -> None:
    with pytest.raises(ValueError, match=message):
        _stack_embeddings([[0.1, 0.2], bad_row])


def test_embeddings_stack_in_row_order() -> None:
    rows = [[0.5, 0.25], [1.0, 2.0], [-1.0, 0.0]]

    assert _stack_embeddings(rows).tolist() == rows
