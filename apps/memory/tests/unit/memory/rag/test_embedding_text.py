"""Unit tests for the embedding texts and the request batcher."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator, Awaitable, Callable
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from hypothesis import given
from hypothesis import strategies as st
from openai import AsyncOpenAI
from pytest_mock import MockerFixture

from tests.unit.models.modal_fixtures import patch_server
from tree.config.app_config import app_config
from tree.entities.memory import NodeType
from tree.memory.graph.resolution.semantic import SemanticMatchResolver
from tree.memory.pipeline import _embed_children, _embed_entities
from tree.memory.rag.embedding_text import (
    _chunk_indices_by_caps,
    embed_in_batches,
    entity_embedding_text,
    estimate_tokens,
    node_to_embedding_text,
    prospective_entity_embedding_text,
)
from tree.models import modal_embedding
from tree.models.base import BaseEmbeddingModel, EmbeddingRole
from tree.models.exceptions import ExtractionError
from tree.models.modal_catalog import get_embedding_entry, prompt_for
from tree.models.modal_embedding import ModalEmbeddingModel


def _vector(text: str) -> list[float]:
    """A vector that names the text it was embedded from."""

    return [float(ord(char)) for char in text]


class _Model(BaseEmbeddingModel):
    """Embeds with ``_vector``; answers HTTP 400 when a request holds poison."""

    def __init__(self, *poison: str) -> None:
        self._poison = set(poison)
        self.calls: list[list[str]] = []
        self.roles: list[EmbeddingRole | None] = []

    @property
    def dimensions(self) -> int:
        return 1

    async def embed(
        self, texts: list[str], input_type: EmbeddingRole | None = None
    ) -> list[list[float]]:
        self.calls.append(list(texts))
        self.roles.append(input_type)
        if self._poison & set(texts):
            raise ExtractionError("inputs contain invalid elements", status_code=400)
        return [_vector(text) for text in texts]


class TestNodeToEmbeddingText:
    @pytest.mark.parametrize(
        ("node", "expected"),
        [
            (
                {
                    "type": "person",
                    "name": "Bob",
                    "properties": {"content": "Bio", "role": "engineer", "team": None},
                },
                "person: Bob\nrole: engineer\nBio",
            ),
            (
                {"_id": "u:person:carol", "type": "person", "canonical_name": "Carol"},
                "person: Carol",
            ),
            ({"_id": "u:person:dave", "type": "person"}, "person: u:person:dave"),
            (
                {
                    "type": "person",
                    "name": "Bo\x00b",
                    "properties": {"content": "café\x07 \U0001f600\ud800\nkept"},
                },
                "person: Bob\ncafé \U0001f600\nkept",
            ),
        ],
        ids=["content-last", "canonical-name", "id", "invalid-characters"],
    )
    def test_text(self, node: dict[str, Any], expected: str) -> None:
        assert node_to_embedding_text(node) == expected


class TestEntityEmbeddingText:
    @pytest.mark.parametrize(
        ("node_type", "key"),
        [(NodeType.PREFERENCE, "statement"), (NodeType.FACT, "object")],
    )
    @pytest.mark.parametrize(
        ("value", "expected"),
        [
            (" dark\x00 mode ", "dark mode"),
            (None, None),
            ("  ", None),
            ("\x00 \ud800", None),
            (0, None),
        ],
        ids=["usable", "missing", "blank", "only-invalid-characters", "non-string"],
    )
    def test_statements_embed_alone_or_fall_back_to_the_node_text(
        self, node_type: NodeType, key: str, value: Any, expected: str | None
    ) -> None:
        row = {
            "type": node_type.value,
            "name": "a name",
            "properties": {"subject": "paul", key: value},
        }

        assert entity_embedding_text(row) == (expected or node_to_embedding_text(row))

    @pytest.mark.parametrize(
        ("entity_type", "properties"),
        [
            (NodeType.PERSON, {"role": "researcher"}),
            (NodeType.PREFERENCE, {"statement": "prefers dark mode"}),
        ],
    )
    def test_an_unsaved_entity_embeds_like_its_stored_row(
        self, entity_type: NodeType, properties: dict[str, Any]
    ) -> None:
        """Aliases and confidence are top-level columns on the stored row."""

        text = prospective_entity_embedding_text(
            entity_type=entity_type,
            name="incoming name",
            canonical_name="canonical name",
            properties={**properties, "aliases": ["AK"], "confidence": 0.9},
        )

        assert text == entity_embedding_text(
            {
                "type": entity_type.value,
                "name": "incoming name",
                "canonical_name": "canonical name",
                "properties": properties,
            }
        )


class TestRequestPlanning:
    @given(
        texts=st.lists(
            st.integers(0, 60).map(lambda length: "x" * length), max_size=15
        ),
        max_inputs=st.integers(1, 5),
        max_total_tokens=st.integers(1, 40),
        max_input_tokens=st.integers(1, 15),
    )
    def test_requests_fit_the_caps_and_are_as_few_as_possible(
        self,
        texts: list[str],
        max_inputs: int,
        max_total_tokens: int,
        max_input_tokens: int,
    ) -> None:
        """A text over the total cap still goes out, as a request of its own."""

        def cost(start: int, end: int) -> int:
            return sum(
                min(estimate_tokens(text), max_input_tokens)
                for text in texts[start:end]
            )

        requests = _chunk_indices_by_caps(
            texts,
            max_inputs=max_inputs,
            max_total_tokens=max_total_tokens,
            max_input_tokens=max_input_tokens,
        )

        assert [i for start, end in requests for i in range(start, end)] == list(
            range(len(texts))
        )
        for start, end in requests:
            assert 1 <= end - start <= max_inputs
            assert cost(start, end) <= max_total_tokens or end - start == 1
        for start, end in requests[:-1]:
            assert end - start == max_inputs or cost(start, end + 1) > max_total_tokens

    @given(text=st.text(alphabet="abc é.", max_size=60))
    def test_the_estimate_over_counts_prose(self, text: str) -> None:
        assert estimate_tokens(text) >= len(text) / 4
        assert (estimate_tokens(text) == 0) == (text == "")


class TestEmbedInBatches:
    async def test_no_texts_send_no_request(self) -> None:
        model = _Model()

        assert await embed_in_batches([], model) == []
        assert model.calls == []

    async def test_splits_on_tokens_and_keeps_the_input_order(self) -> None:
        model = _Model()
        texts = [str(i) + "x" * 3000 for i in range(5)]

        vectors = await embed_in_batches(
            texts, model, max_inputs=1000, max_total_tokens=2500
        )

        assert [len(call) for call in model.calls] == [2, 2, 1]
        assert vectors == [_vector(text) for text in texts]

    @pytest.mark.parametrize(
        "cap", ["max_inputs", "max_total_tokens", "max_input_tokens"]
    )
    async def test_a_cap_below_one_is_refused(self, cap: str) -> None:
        with pytest.raises(ValueError, match=cap):
            await embed_in_batches(["a", "b"], _Model(), **{cap: 0})


async def _embed_children_with(model: BaseEmbeddingModel, texts: list[str]) -> None:
    await _embed_children(texts, embedding_identity="voyage:voyage-4:1024")


async def _embed_entities_with(model: BaseEmbeddingModel, texts: list[str]) -> None:
    await _embed_entities(texts, embedding_identity="voyage:voyage-4:1024")


async def _prewarm_with(model: BaseEmbeddingModel, texts: list[str]) -> None:
    await SemanticMatchResolver(model).prewarm_cache(texts)


@pytest.mark.parametrize(
    ("embed_with", "role"),
    [
        (_embed_children_with, "document"),
        (_embed_entities_with, "document"),
        (_prewarm_with, None),
    ],
    ids=["children", "entities", "semantic-prewarm"],
)
async def test_ingestion_embeds_split_by_the_configured_cap_under_one_role(
    mocker: MockerFixture,
    monkeypatch: pytest.MonkeyPatch,
    embed_with: Callable[[BaseEmbeddingModel, list[str]], Awaitable[None]],
    role: EmbeddingRole | None,
) -> None:
    """One request for a whole run would exceed the provider's token window."""

    model = _Model()
    mocker.patch("tree.memory.pipeline.get_search_embedding_model", return_value=model)
    monkeypatch.setattr(app_config.models.embedding_batch, "max_inputs", 2)
    texts = [f"text-{i}" for i in range(5)]

    await embed_with(model, texts)

    assert model.calls == [texts[0:2], texts[2:4], texts[4:5]]
    assert model.roles == [role] * 3


class TestRejectedInputs:
    """HTTP 400 on one input skips it; HTTP 400 on every input is configuration."""

    @pytest.mark.parametrize(
        ("texts", "poison"),
        [
            (["a", "P1", "c", "d", "P2", "f"], {"P1", "P2"}),
            (["P1", "P2", "c", "d"], {"P1", "P2"}),
            (["a", "P1", "P2", "P3", "P4"], {"P1", "P2", "P3", "P4"}),
            (["P1"], {"P1"}),
        ],
        ids=["scattered", "leading", "trailing", "alone"],
    )
    async def test_only_the_rejected_inputs_lose_their_vector(
        self, texts: list[str], poison: set[str]
    ) -> None:
        model = _Model(*poison)

        vectors = await embed_in_batches(texts, model, input_type="document")

        assert vectors == [[] if text in poison else _vector(text) for text in texts]
        assert set(model.roles) == {"document"}

    async def test_a_request_rejected_end_to_end_fails(self) -> None:
        """An earlier request that embedded does not excuse this one."""

        with pytest.raises(ExtractionError, match="configuration") as excinfo:
            await embed_in_batches(["a", "b", "x", "y"], _Model("x", "y"), max_inputs=2)

        assert excinfo.value.status_code is None

    async def test_a_rejected_configuration_is_detected_in_a_few_calls(self) -> None:
        texts = [f"t{i}" for i in range(1000)]
        model = _Model(*texts)

        with pytest.raises(ExtractionError):
            await embed_in_batches(
                texts, model, max_inputs=1000, max_total_tokens=1_000_000
            )

        assert len(model.calls) < 20

    @pytest.mark.parametrize("status_code", [429, 503, None])
    async def test_any_other_error_propagates_whatever_its_message_says(
        self, mocker: MockerFixture, status_code: int | None
    ) -> None:
        model = _Model()
        mocker.patch.object(
            model,
            "embed",
            side_effect=ExtractionError("gave up after 400 s", status_code=status_code),
        )

        with pytest.raises(ExtractionError, match="gave up") as excinfo:
            await embed_in_batches(["a", "b"], model)

        assert excinfo.value.status_code == status_code


_MODAL_URL = "https://acme--ep-tree-voyage-4-nano-server.modal.run"
_NANO = "voyageai/voyage-4-nano"
_TOO_LONG = "graph memory retrieval " * 12000


def _fingerprint(text: str) -> list[float]:
    """A 2048-d (voyage-4-nano native) vector whose first component names
    the input it was embedded from, so a swapped slot cannot pass."""

    return [float(len(text))] + [1.0] * 2047


class _VllmStub:
    """A vLLM ``/v1/embeddings`` the REAL ``AsyncOpenAI`` talks to: one vector
    per input, and the 400 vLLM answers when ANY input is over
    ``max_model_len`` (the whole request fails, as on the live App)."""

    def __init__(self) -> None:
        self.requests: list[list[str]] = []

    def handle(self, request: httpx.Request) -> httpx.Response:
        inputs = json.loads(request.content)["input"]
        self.requests.append(inputs)
        if any(_TOO_LONG in text for text in inputs):
            return httpx.Response(
                400,
                request=request,
                json={
                    "error": {
                        "message": "This model's maximum context length is "
                        "32768 tokens.",
                        "type": "BadRequestError",
                        "code": 400,
                    }
                },
            )
        return httpx.Response(
            200,
            request=request,
            json={
                "object": "list",
                "model": "served/stub",
                "data": [
                    {"object": "embedding", "index": i, "embedding": _fingerprint(t)}
                    for i, t in enumerate(inputs)
                ],
                "usage": {"prompt_tokens": 3, "total_tokens": 3},
            },
        )


@pytest.fixture
async def vllm(mocker: MockerFixture) -> AsyncIterator[SimpleNamespace]:
    """A real ``ModalEmbeddingModel`` whose SDK talks to ``_VllmStub``."""

    stub = _VllmStub()
    server = patch_server(
        mocker, modal_embedding, url=_MODAL_URL, served_model="served/stub"
    )
    clients: list[AsyncOpenAI] = []

    def build(**kwargs: Any) -> AsyncOpenAI:
        client = AsyncOpenAI(
            **kwargs,
            http_client=httpx.AsyncClient(transport=httpx.MockTransport(stub.handle)),
        )
        clients.append(client)
        return client

    mocker.patch.object(modal_embedding, "AsyncOpenAI", build)
    model = ModalEmbeddingModel(
        proxy_token="wk-1.ws-2", model=_NANO, rate_limit_backoff_seconds=(0.01,)
    )
    yield SimpleNamespace(model=model, stub=stub, server=server)
    for client in clients:
        await client.close()


class TestModalContentRejectionsAreSkipped:
    """One un-embeddable input gets ``[]``; its neighbours keep their vectors."""

    @pytest.mark.parametrize(
        "bad",
        [_TOO_LONG, "bad \ud800 surrogate"],
        ids=["over-max-model-len-400", "lone-surrogate"],
    )
    async def test_only_the_bad_input_is_skipped(
        self, vllm: SimpleNamespace, bad: str
    ) -> None:
        texts = ["ok first", bad, "ok third, longer"]

        vectors = await embed_in_batches(
            texts,
            vllm.model,
            input_type="document",
            max_inputs=3,
            max_total_tokens=100_000,
        )

        prompt = prompt_for(get_embedding_entry(_NANO), "document")
        assert vectors == [
            _fingerprint(prompt + "ok first"),
            [],
            _fingerprint(prompt + "ok third, longer"),
        ]
        assert vllm.server.poll.await_count == 1
