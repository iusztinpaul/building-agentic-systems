import subprocess
import sys
from collections.abc import Callable

import pytest
from pydantic import SecretStr
from pytest_mock import MockerFixture

from tests.unit.models.modal_fixtures import EMBEDDING, LLM, install_catalog
from tree.config.app_config import EmbeddingConfig, LLMConfig, app_config
from tree.config.settings import settings
from tree.models.exceptions import ModelError
from tree.models.fake_model import MockEmbeddingModel
from tree.models.gemini import GeminiEmbeddingModel, GeminiLLM
from tree.models.get_model import (
    get_embedding_model,
    get_llm,
    get_resolution_embedding_model,
    get_search_embedding_model,
    llm_identity,
    search_embedding_identity,
)
from tree.models.modal_embedding import ModalEmbeddingModel
from tree.models.modal_llm import ModalLLM
from tree.models.openrouter import OpenRouterEmbeddingModel, OpenRouterLLM
from tree.models.voyage_embedding import VoyageTextEmbeddingModel
from tree.models.voyage_multimodal_embedding import VoyageMultimodalEmbeddingModel


@pytest.fixture(autouse=True)
def _fake_credentials_and_catalog(mocker: MockerFixture) -> None:
    install_catalog(mocker)
    for name in (
        "google_api_key",
        "voyage_api_key",
        "openrouter_api_key",
        "modal_proxy_token_id",
        "modal_proxy_token_secret",
    ):
        mocker.patch.object(settings, name, SecretStr(f"fake-{name}"))


@pytest.fixture
def use_llm(monkeypatch: pytest.MonkeyPatch) -> Callable[[str, str], None]:
    """Point ``models.llm`` at a provider and model."""

    def _use(provider: str, model: str) -> None:
        monkeypatch.setattr(
            app_config.models, "llm", LLMConfig(provider=provider, model=model)
        )

    return _use


@pytest.fixture
def use_embedding(monkeypatch: pytest.MonkeyPatch) -> Callable[..., None]:
    """Point one embedding block at a provider, model and width."""

    def _use(
        provider: str, model: str, dimensions: int, block: str = "search_embedding"
    ) -> None:
        monkeypatch.setattr(
            app_config.models,
            block,
            EmbeddingConfig(provider=provider, model=model, dimensions=dimensions),
        )

    return _use


class TestGetLLM:
    @pytest.mark.parametrize(
        ("provider", "model", "expected"),
        [
            ("gemini", "gemini-x", GeminiLLM),
            ("openrouter", "vendor/model", OpenRouterLLM),
            ("modal", LLM.repo_id, ModalLLM),
        ],
    )
    def test_the_configured_provider_picks_the_client(
        self, use_llm: Callable, provider: str, model: str, expected: type
    ) -> None:
        use_llm(provider, model)

        assert isinstance(get_llm(), expected)

    def test_an_unknown_provider_raises(self) -> None:
        with pytest.raises(ValueError, match="Unknown LLM provider"):
            get_llm(provider="unknown")

    def test_a_non_catalog_model_on_modal_fails_at_construction(
        self, use_llm: Callable
    ) -> None:
        use_llm("modal", "gemini-x")

        with pytest.raises(ModelError, match="Unknown Modal model"):
            get_llm()


class TestGetEmbeddingModel:
    @pytest.mark.parametrize(
        ("provider", "model", "expected"),
        [
            ("mock", "any", MockEmbeddingModel),
            ("gemini", "gemini-embedding-x", GeminiEmbeddingModel),
            ("openrouter", "vendor/model", OpenRouterEmbeddingModel),
            ("voyage", "voyage-4", VoyageTextEmbeddingModel),
            ("voyage", "voyage-code-3", VoyageTextEmbeddingModel),
            ("voyage", "voyage-multimodal-3", VoyageMultimodalEmbeddingModel),
            ("voyage", "voyage-multimodal-3.5", VoyageMultimodalEmbeddingModel),
        ],
    )
    def test_provider_and_model_pick_the_client_at_the_configured_width(
        self, use_embedding: Callable, provider: str, model: str, expected: type
    ) -> None:
        """A Voyage text id sent to the multimodal endpoint answers 400."""

        use_embedding(provider, model, 256)

        result = get_search_embedding_model()

        assert isinstance(result, expected)
        assert result.dimensions == 256

    def test_modal_gets_the_configured_width(self, use_embedding: Callable) -> None:
        use_embedding("modal", EMBEDDING.repo_id, 2)

        result = get_search_embedding_model()

        assert isinstance(result, ModalEmbeddingModel)
        assert result.dimensions == 2

    def test_an_unknown_provider_raises(self) -> None:
        with pytest.raises(ValueError, match="Unknown embedding provider"):
            get_embedding_model(provider="unknown")

    def test_each_getter_reads_its_own_block(self, use_embedding: Callable) -> None:
        use_embedding("mock", "a", 128, block="resolution_embedding")
        use_embedding("mock", "b", 512, block="search_embedding")

        assert get_resolution_embedding_model().dimensions == 128
        assert get_search_embedding_model().dimensions == 512
        assert get_embedding_model().dimensions == 512


def test_a_half_proxy_token_fails_before_a_modal_client_exists(
    mocker: MockerFixture, use_llm: Callable, use_embedding: Callable
) -> None:
    mocker.patch.object(settings, "modal_proxy_token_secret", SecretStr(""))
    use_llm("modal", LLM.repo_id)
    use_embedding("modal", EMBEDDING.repo_id, EMBEDDING.native_dimensions)

    for factory in (get_llm, get_search_embedding_model):
        with pytest.raises(ModelError, match="Modal proxy token is required"):
            factory()


class TestCacheIdentity:
    """The identity is part of the Prefect cache keys, so any model change made
    after import must move it: a stale one replays the old model's output."""

    def test_every_embedding_field_moves_the_identity(
        self, use_embedding: Callable
    ) -> None:
        identities = []
        for block in [
            ("voyage", "voyage-4", 1024),
            ("gemini", "voyage-4", 1024),
            ("voyage", "voyage-3.5", 1024),
            ("voyage", "voyage-4", 512),
        ]:
            use_embedding(*block)
            identities.append(search_embedding_identity())
            assert search_embedding_identity() == identities[-1]

        assert len(set(identities)) == len(identities)

    def test_every_llm_field_moves_the_identity(self, use_llm: Callable) -> None:
        identities = []
        for block in [
            ("gemini", "gemini-x"),
            ("openrouter", "gemini-x"),
            ("gemini", "gemini-y"),
        ]:
            use_llm(*block)
            identities.append(llm_identity())
            assert llm_identity() == identities[-1]

        assert len(set(identities)) == len(identities)


def test_the_factory_works_without_the_modal_extra() -> None:
    """The slim cloud install ships no ``modal`` package. A fresh interpreter,
    because this one has already imported it."""

    probe = "import sys; sys.modules['modal'] = None; import tree.models.get_model"

    result = subprocess.run(
        [sys.executable, "-c", probe], capture_output=True, text=True
    )

    assert result.returncode == 0, result.stderr
