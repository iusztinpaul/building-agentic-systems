import asyncio
import logging
from collections.abc import Awaitable, Callable
from typing import Literal

from tree.config.app_config import EmbeddingConfig, app_config
from tree.config.settings import settings
from tree.models.base import BaseLLM, BaseEmbeddingModel
from tree.models.fake_model import MockEmbeddingModel
from tree.models.gemini import GeminiEmbeddingModel, GeminiLLM
from tree.models.openrouter import OpenRouterEmbeddingModel, OpenRouterLLM
from tree.models.voyage_embedding import VoyageTextEmbeddingModel
from tree.models.voyage_multimodal_embedding import VoyageMultimodalEmbeddingModel


logger = logging.getLogger(__name__)


def get_llm(provider: str | None = None) -> BaseLLM:
    """Build the LLM that ``models.llm`` configures.

    The Modal clients are imported only when they are used. The cloud MCP
    server must bind its port within 60 seconds, so it must not load the Modal
    SDK at boot.
    """

    provider = provider or app_config.models.llm.provider

    if provider == "gemini":
        return GeminiLLM(
            api_key=settings.google_api_key.get_secret_value(),
            model=app_config.models.llm.model,
        )
    if provider == "openrouter":
        return OpenRouterLLM(
            api_key=settings.openrouter_api_key.get_secret_value(),
            model=app_config.models.llm.model,
        )
    if provider == "modal":
        from tree.models.modal_catalog import modal_proxy_bearer
        from tree.models.modal_llm import ModalLLM

        return ModalLLM(
            proxy_token=modal_proxy_bearer(),
            model=app_config.models.llm.model,
        )
    raise ValueError(f"Unknown LLM provider: {provider}")


def _build_embedding_model(
    cfg: EmbeddingConfig, provider: str | None = None
) -> BaseEmbeddingModel:
    """Build the embedding model that ``cfg`` describes.

    The Modal client is imported here for the reason given in :func:`get_llm`.
    Voyage serves its text and multimodal models on two endpoints, and each
    endpoint rejects the models of the other with HTTP 400.
    """

    provider = provider or cfg.provider

    if provider == "mock":
        logger.warning("Using mock embedding model (random vectors)")
        return MockEmbeddingModel(
            dimensions=cfg.dimensions,
        )
    if provider == "gemini":
        return GeminiEmbeddingModel(
            api_key=settings.google_api_key.get_secret_value(),
            model=cfg.model,
            dimensions=cfg.dimensions,
        )
    if provider == "openrouter":
        return OpenRouterEmbeddingModel(
            api_key=settings.openrouter_api_key.get_secret_value(),
            model=cfg.model,
            dimensions=cfg.dimensions,
        )
    if provider == "modal":
        from tree.models.modal_catalog import modal_proxy_bearer
        from tree.models.modal_embedding import ModalEmbeddingModel

        return ModalEmbeddingModel(
            proxy_token=modal_proxy_bearer(),
            model=cfg.model,
            dimensions=cfg.dimensions,
        )
    if provider == "voyage":
        if cfg.model.startswith("voyage-multimodal"):
            return VoyageMultimodalEmbeddingModel(
                api_key=settings.voyage_api_key.get_secret_value(),
                model=cfg.model,
                output_dimension=cfg.dimensions,
            )
        return VoyageTextEmbeddingModel(
            api_key=settings.voyage_api_key.get_secret_value(),
            model=cfg.model,
            output_dimension=cfg.dimensions,
        )
    raise ValueError(f"Unknown embedding provider: {provider}")


def get_resolution_embedding_model() -> BaseEmbeddingModel:
    """Build the model that compares entity names during resolution.

    Its vectors are never persisted, so you can switch to a lighter model
    without an **Embedding reset**.
    """

    return _build_embedding_model(app_config.models.resolution_embedding)


def get_search_embedding_model() -> BaseEmbeddingModel:
    """Build the model behind the persisted ``embedding`` field.

    Its dimensions must match the ``vector_index``.
    """

    return _build_embedding_model(app_config.models.search_embedding)


def search_embedding_identity() -> str:
    """Identify the persisted embedding space as ``provider:model:dims:role``.

    The cached embedding tasks take this string as an input, so a model change
    misses the Prefect cache. Otherwise the cache would return vectors from the
    old space. The role is always ``document`` because only persisted vectors
    are cached.

    The config is read on every call, so that a ``TREE_MODELS__...`` override in
    a flow-run process changes the identity.
    """

    cfg = app_config.models.search_embedding
    return f"{cfg.provider}:{cfg.model}:{cfg.dimensions}:document"


def llm_identity() -> str:
    """Identify the LLM as ``provider:model`` for the cached LLM tasks.

    It serves the same purpose as :func:`search_embedding_identity`.
    """

    cfg = app_config.models.llm
    return f"{cfg.provider}:{cfg.model}"


def get_embedding_model(provider: str | None = None) -> BaseEmbeddingModel:
    """Build the search embedding model, optionally with another ``provider``."""

    return _build_embedding_model(app_config.models.search_embedding, provider=provider)


def modal_backed_models(
    *blocks: Literal["llm", "resolution_embedding", "search_embedding"],
) -> list[object]:
    """Build the models of ``blocks`` that Modal serves, for the **Pre-warm**.

    The provider is checked first, so a model with nothing to warm is never
    built. The instances are throwaway, because later tasks reuse the warm
    server and not the object.
    """

    factories: dict[str, Callable[[], object]] = {
        "llm": get_llm,
        "resolution_embedding": get_resolution_embedding_model,
        "search_embedding": get_search_embedding_model,
    }

    return [
        factories[block]()
        for block in blocks
        if getattr(app_config.models, block).provider == "modal"
    ]


async def prewarm_models(*models: object) -> None:
    """Warm each distinct Modal server behind ``models`` at the same time.

    This is the **Pre-warm**. A run calls it before its first document, so that
    it pays for each cold start once.

    The first failure cancels the other polls and propagates, which fails the
    run before it attempts a document. ``asyncio.gather`` alone would leave the
    other polls running until their deadline. The tasks are created inside the
    ``try`` so that a failed ``create_task`` also cancels the earlier ones.

    This is not a Prefect task. A cached result would not prove that the server
    is still warm, and task retries would multiply the poll deadline.
    """

    warms: dict[object, Callable[[], Awaitable[None]]] = {}
    for model in models:
        warm = getattr(model, "ensure_warm", None)
        if warm is None:
            continue
        warms.setdefault(getattr(model, "warm_key", id(model)), warm)

    if not warms:
        return

    logger.info(
        "Pre-warming %d Modal server(s): %s",
        len(warms),
        ", ".join(str(key) for key in warms),
    )

    tasks: list[asyncio.Task[None]] = []
    try:
        for warm in warms.values():
            tasks.append(asyncio.create_task(warm()))
        await asyncio.gather(*tasks)
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
