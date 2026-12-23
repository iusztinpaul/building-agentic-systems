"""Typed application config, loaded from YAML.

Credentials live in :mod:`tree.config.settings`.
"""

import json
import logging
import os
import re
from pathlib import Path
from typing import Any, ClassVar, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

logger = logging.getLogger(__name__)

_DEFAULT_CONFIG_PATH = Path(__file__).resolve().with_name("default.yaml")


class LLMConfig(BaseModel):
    """The LLM behind every ``generate_json`` call.

    ``provider`` is ``gemini``, ``openrouter`` or ``modal``. With ``modal``,
    ``model`` must be the ``repo_id`` of an entry in ``modal.llm_models``.
    """

    provider: str = "gemini"
    model: str = "gemini-helium"


class EmbeddingConfig(BaseModel):
    """An embedding model and its output size.

    The ``dimensions`` of the search embedding must match the live ``vector_index``.
    :func:`tree.memory.rag.indexing.assert_settings_match_live_vector_index` stops
    the boot on a mismatch.
    """

    provider: str = Field(default="voyage")
    model: str = Field(default="voyage-4")
    dimensions: int = Field(default=1024)


class EmbeddingBatchConfig(BaseModel):
    """Caps of one synchronous embed request.

    ``max_input_tokens`` only limits how much one text counts toward the total.
    Voyage truncates a longer text. A Modal server rejects it and the batcher skips
    it. A cap of 0 would make the batcher send an empty first request.

    Voyage's async Batch API does not fit, because it has a 12-hour completion
    window and the dedup inside a flow needs the vectors at once.
    """

    max_inputs: int = Field(default=1000, ge=1)
    max_total_tokens: int = Field(default=10_000, ge=1)
    max_input_tokens: int = Field(default=32_000, ge=1)


class ModelsConfig(BaseModel):
    """The models of the memory app.

    ``resolution_embedding`` embeds entity names during resolution and is never
    stored. ``search_embedding`` is stored on the node and used for dedup and
    search.
    """

    llm: LLMConfig = LLMConfig()
    resolution_embedding: EmbeddingConfig = EmbeddingConfig()
    search_embedding: EmbeddingConfig = EmbeddingConfig()
    embedding_batch: EmbeddingBatchConfig = EmbeddingBatchConfig()


class ResolutionConfig(BaseModel):
    """Tuning of the resolver chain, which tries alias, exact, fuzzy and semantic matches."""

    fuzzy_threshold: float = 0.85
    semantic_threshold: float = 0.80
    type_strict: bool = True
    max_candidates_per_type: int = 1000
    embedding_cache_max_size: int = 10_000


class DedupConfig(BaseModel):
    """Tuning of the dedup decision.

    ``supersession_candidate_cap`` limits the candidates that the contradiction
    judge gets per ``(user_id, category)``. The other fields mirror
    :class:`tree.memory.graph.dedup.DeduplicationConfig`.
    """

    enabled: bool = True
    auto_merge_threshold: float = 0.95
    flag_threshold: float = 0.85
    use_fuzzy_matching: bool = True
    fuzzy_threshold: float = 0.90
    max_candidates: int = 10
    match_same_type_only: bool = True
    merge_strategy: Literal["keep_primary", "merge_properties", "keep_aliases"] = (
        "keep_primary"
    )
    supersession_candidate_cap: int = 8


class ExtractionConfig(BaseModel):
    llm_concurrency: int = 5
    num_shards: int = Field(default=1, ge=1)
    doc_concurrency: int = 1
    dedup_concurrency: int = 8
    resolution: ResolutionConfig = ResolutionConfig()
    dedup: DedupConfig = DedupConfig()

    @model_validator(mode="after")
    def _check_type_alignment(self) -> "ExtractionConfig":
        """Require resolution and dedup to agree on type strictness.

        Otherwise one would match names across types while the other stays within one
        type.
        """

        if self.resolution.type_strict != self.dedup.match_same_type_only:
            raise ValueError(
                "Misconfigured extraction: "
                "extraction.resolution.type_strict and "
                "extraction.dedup.match_same_type_only must agree "
                "(both True or both False). Found "
                f"resolution.type_strict={self.resolution.type_strict}, "
                f"dedup.match_same_type_only={self.dedup.match_same_type_only}."
            )
        return self


class DreamConfig(BaseModel):
    """Tuning of the dream consolidation, which dedups the graph incrementally.

    It uses the thresholds of :class:`DedupConfig`, so that it cannot drift apart
    from the dedup at write time.
    """

    enabled: bool = True
    cron: str = "0 4 * * *"
    dry_run: bool = True
    max_pairs: int = 10_000
    enable_supersession_judge: bool = False


class ConcurrencyConfig(BaseModel):
    """Limits on parallel flow runs and embedding requests.

    ``embedding_rpm`` sets the ``embedding-requests`` concurrency limit in Prefect,
    which every run shares. A call proceeds when the limiter is unreachable or does
    not answer within ``embedding_slot_acquire_timeout_seconds``. Prefect itself
    would retry for 6 to 8 minutes.
    """

    embedding_rpm: int = 2000
    runner_global_limit: int = 4
    embedding_slot_acquire_timeout_seconds: float = 120.0


class DataConfig(BaseModel):
    """Batching of every platform's ETL.

    A batch is the unit of memory, retry and Prefect task run.
    """

    batch_size: int = Field(default=500, ge=1)
    concurrency: int = Field(default=50, ge=1)


class PrefectConfig(BaseModel):
    """The nightly schedule of ``offline-pipeline``.

    Every deploy sends the schedule again, so a pause made in the Prefect UI lasts
    until the next deploy. A pause through ``offline_cron_active`` stays.
    """

    offline_cron: str = "0 3 * * *"
    offline_cron_active: bool = True


class YouTubeConfig(BaseModel):
    """Timing of one Bright Data transcript collection.

    One video takes about 173 seconds. After the timeout the whole batch falls back
    to Gemini.
    """

    brightdata_timeout_seconds: float = 600.0
    brightdata_poll_interval_seconds: float = 10.0


class QueryConfig(BaseModel):
    """Retrieval knobs shared by both **Memory mode**s.

    ``min_vector_score`` filters the vector results before fusion. With
    ``voyage-4`` a nonsense query peaks at 0.649 and an on-topic one at 0.735, and
    0.70 separates them. ``text_min_match_ratio`` is the **Minimum match ratio** of
    the text results. 0.5 is the lowest step of 0.1 that drops every text match of
    the off-topic test queries. Both values, and the embedding timeout, are
    provisional until the evals of Chapter 8 tune them.

    ``embedding_timeout_seconds`` limits how long a query waits for its embedding
    before it falls back to text search. The client's own backoff waits up to 240
    seconds, and FastMCP Gateway cuts a request after 170 seconds.

    ``full_graph_max_docs`` is low because FastMCP Gateway fails to serve an 11 MB
    embedding map. ``cli_max_docs`` can be higher, because
    ``make memory-visualize-structure`` writes a local file that only the browser
    limits.
    """

    top_k: int = 10
    max_hops: int = 1
    rrf_k: int = 60
    min_vector_score: float = Field(0.70, ge=0.0, le=1.0)
    text_min_match_ratio: float = Field(0.5, ge=0.0, le=1.0, allow_inf_nan=False)
    embedding_timeout_seconds: float = Field(10.0, gt=0, allow_inf_nan=False)
    full_graph_max_docs: int = Field(250, ge=1)
    cli_max_docs: int = Field(1000, ge=1)
    full_graph_shown_docs: int = Field(100, ge=1)


class LLMPrice(BaseModel):
    """USD per 1,000,000 tokens of one LLM. Thinking tokens bill as output."""

    input: float = Field(ge=0)
    output: float = Field(ge=0)


class ObservabilityConfig(BaseModel):
    """Tuning of the Opik observability.

    A missing ``OPIK_API_KEY`` turns tracking off, not ``enabled``. The prices are in
    USD. The embedding ones exist because Opik does not price Voyage embeddings;
    keep them equal to the ones in ``default.yaml``. The LLM ones are a fallback:
    Opik's own price always wins, and a model is listed here only while Opik has
    none. Good: a model released last week. Bad: a model Opik already prices,
    which leaves two prices to keep in step.
    """

    enabled: bool = True
    embedding_price_per_1m_tokens: dict[str, float] = Field(
        default_factory=lambda: {
            "voyage-4-large": 0.12,
            "voyage-4": 0.06,
            "voyage-4-lite": 0.02,
            "voyage-code-4": 0.12,
            "voyage-3.5": 0.06,
            "voyage-3": 0.06,
            "voyage-3.5-lite": 0.02,
            "voyage-3-large": 0.18,
            "voyage-3-lite": 0.02,
            "voyage-code-3": 0.18,
            "voyage-finance-2": 0.12,
            "voyage-law-2": 0.12,
            "voyage-multimodal-3": 0.12,
            "voyage-multimodal-3.5": 0.12,
        }
    )

    llm_price_per_1m_tokens: dict[str, LLMPrice] = Field(default_factory=dict)

    def cost_for(self, model: str, total_tokens: int) -> float:
        """Return the cost in USD, or 0 for a model without a price."""

        price_per_1m = self.embedding_price_per_1m_tokens.get(model)
        if price_per_1m is None:
            return 0.0
        return (total_tokens / 1_000_000) * price_per_1m

    def llm_cost_for(
        self, model: str, input_tokens: int, output_tokens: int
    ) -> float | None:
        """Return the fallback cost in USD, or ``None`` for a model without a price."""

        price = self.llm_price_per_1m_tokens.get(model)
        if price is None:
            return None
        return (input_tokens * price.input + output_tokens * price.output) / 1_000_000


class MCPConfig(BaseModel):
    """Limits of the MCP server.

    ``graph_file_ttl_seconds`` has no bounds on purpose. MongoDB rejects a bad value
    at boot, which logs a warning and keeps the live TTL. A bound here would stop
    the boot.
    """

    max_retries: int = 1
    max_results: int = 10
    graph_file_ttl_seconds: int = 300


class ChunkLevelConfig(BaseModel):
    """Token budget of one chunking level, parent or child.

    With ``overlap >= size`` the splitter would never advance.
    """

    size: int = Field(gt=0, description="Chunk budget in cl100k_base tokens.")
    overlap: int = Field(
        default=0,
        ge=0,
        description=(
            "Tokens of the previous chunk repeated at the head of the next "
            "chunk at the same level. Must be < size."
        ),
    )

    @model_validator(mode="after")
    def _check_overlap_below_size(self) -> "ChunkLevelConfig":
        if self.overlap >= self.size:
            raise ValueError(
                "Misconfigured chunking level: overlap must be smaller than "
                f"size. Found size={self.size}, overlap={self.overlap}."
            )
        return self


class ChunkingConfig(BaseModel):
    """Two-level chunking, with one strategy for both levels.

    Retrieval returns the parent chunks and the LLM extraction reads them. The child
    chunks are embedded and searched. A child as large as its parent would make the
    parent level useless.
    """

    strategy: Literal["fixed_tokens", "recursive"] = "recursive"
    parent: ChunkLevelConfig = ChunkLevelConfig(size=4096, overlap=0)
    child: ChunkLevelConfig = ChunkLevelConfig(size=256, overlap=32)

    @model_validator(mode="after")
    def _check_child_smaller_than_parent(self) -> "ChunkingConfig":
        if self.child.size >= self.parent.size:
            raise ValueError(
                "Misconfigured chunking: memory.chunking.child.size must be "
                "smaller than memory.chunking.parent.size. Found "
                f"child.size={self.child.size}, "
                f"parent.size={self.parent.size}."
            )
        return self


class UmapConfig(BaseModel):
    """UMAP knobs shared by both fits of a **Clustering run**.

    One fit feeds HDBSCAN and the other draws the 2-D map. They share the knobs so
    that the map matches the clusters.
    """

    n_neighbors: int = Field(
        default=15,
        ge=2,
        description=(
            "Local neighbourhood size UMAP balances against global structure. "
            "Clamped down to n-1 at fit time on corpora smaller than this."
        ),
    )
    min_dist: float = Field(
        default=0.0,
        ge=0.0,
        le=1.0,
        description=(
            "Minimum distance between points in the embedded space. 0.0 packs "
            "the tightest clumps, which is what a density clusterer wants "
            "(the BERTopic default for the clustering fit)."
        ),
    )
    metric: Literal["cosine", "euclidean"] = Field(
        default="cosine",
        description=(
            "Distance metric on the input embeddings. Voyage embeddings are "
            "cosine-normalised, so 'cosine' is the matching default."
        ),
    )
    n_components: int = Field(
        default=5,
        ge=2,
        description=(
            "Dimensionality of the intermediate space HDBSCAN clusters in. "
            "A handful of dimensions restores the density contrast that 1024-d "
            "cosine space loses; display is always a SEPARATE 2-D fit."
        ),
    )
    random_state: int = Field(
        default=42,
        description=(
            "One seed for both UMAP fits and the sampling RNG, so a re-run on "
            "an unchanged corpus reproduces the same map and the same evidence."
        ),
    )


class HdbscanConfig(BaseModel):
    """HDBSCAN knobs.

    HDBSCAN runs on the UMAP intermediate space, because clusters read off a 2-D
    projection are artefacts of the projection.
    """

    min_cluster_size: int = Field(
        default=15,
        ge=2,
        description=(
            "Fewest **Child chunk**s that may form a **Memory cluster**. "
            "Everything smaller becomes noise (cluster_id -1). Lower it for a "
            "small corpus, e.g. "
            "TREE_MEMORY__CLUSTERING__HDBSCAN__MIN_CLUSTER_SIZE=5."
        ),
    )
    min_samples: int | None = Field(
        default=None,
        ge=1,
        description=(
            "How conservative the density estimate is; higher declares more "
            "points noise. null = min_cluster_size (the scikit-learn default)."
        ),
    )


class ClusteringConfig(BaseModel):
    """Settings of a **Clustering run**.

    ``extra="forbid"`` rejects an ``enabled`` key. The ``run_clustering`` parameter
    of ``offline_pipeline`` is the only switch, and a second one could contradict
    it.
    """

    model_config = ConfigDict(extra="forbid")

    umap: UmapConfig = Field(
        default_factory=UmapConfig,
        description="UMAP knobs, shared by the clustering fit and the 2-D display fit.",
    )
    hdbscan: HdbscanConfig = Field(
        default_factory=HdbscanConfig,
        description="HDBSCAN knobs, applied on the UMAP intermediate space.",
    )


MemoryMode = Literal["rag", "graphrag"]


class MemoryConfig(BaseModel):
    """The **Memory mode** and the knobs that both modes share.

    Both modes write the same ``memory`` collection and there is no migration
    between them, so a switch needs a **Mode reset**.
    """

    mode: MemoryMode = "graphrag"
    chunking: ChunkingConfig = ChunkingConfig()
    clustering: ClusteringConfig = ClusteringConfig()


ModelKind = Literal["embedding", "llm"]

MODAL_NAME_PREFIX = "tree"

MODAL_APP_NAME_MAX_LENGTH = 63

_REPO_ID_PATTERN = r"^[\w.-]+/[\w.-]+$"

_REVISION_PATTERN = r"^[\w.\-/]+$"

_BUILDER_OWNED_SERVER_ARGS = frozenset(
    {
        "--model",
        "--model-path",
        "--host",
        "--port",
        "--revision",
        "--served-model-name",
        "--max-model-len",
        "--context-length",
        "--runner",
        "--is-embedding",
        "--tp",
        "--tp-size",
        "--tensor-parallel-size",
    }
)


class ModalEngineConfig(BaseModel):
    """The pinned version of one serving engine, shared by all the models it serves."""

    model_config = ConfigDict(extra="forbid")

    version: str


class ModalModelConfig(BaseModel):
    """The fields that every entry of the **Modal catalog** has.

    An entry does not say how it is served. The deploy driver asks Modal and picks
    the **Serving path**. The fields for the App scripts have defaults, because they
    matter only when Modal does not offer the model as a **Dedicated endpoint**.
    """

    model_config = ConfigDict(extra="forbid")

    repo_id: str = Field(
        pattern=_REPO_ID_PATTERN,
        description="Hugging Face repo id of the weights, e.g. voyageai/voyage-4-nano.",
    )
    revision: str = Field(
        default="main",
        pattern=_REVISION_PATTERN,
        description=(
            "Commit sha (preferred) or branch of the weights. Pinning a sha is "
            "what makes a re-deploy reproducible. Word characters, `.`, `-` "
            "and `/` only: it travels as ONE argv element."
        ),
    )
    gpu: str = Field(
        default="A10",
        description="App scripts only. A Modal GPU string, e.g. A10, L40S, H100.",
    )
    cpu: float = Field(default=4, gt=0, description="App scripts only.")
    memory_mb: int = Field(default=16384, gt=0, description="App scripts only.")
    max_model_len: int | None = Field(
        default=None,
        gt=0,
        description=(
            "App scripts only. Context window to serve; null leaves the "
            "engine's own default in place."
        ),
    )
    extra_server_args: dict[str, str] = Field(
        default_factory=dict,
        description=(
            "App scripts only: model-specific engine flags, `--flag` -> "
            'value (`""` for a bare flag). A Dedicated endpoint never sees '
            "them. Values may not contain whitespace — autoinference-utils "
            "splits them into argv tokens."
        ),
    )

    kind: ClassVar[ModelKind]

    @property
    def name_slug(self) -> str:
        """The model part of ``repo_id``, for example ``qwen3-embedding-0-6b``."""

        suffix = self.repo_id.split("/")[-1].lower()
        return re.sub(r"[^a-z0-9]+", "-", suffix).strip("-")

    @property
    def endpoint_name(self) -> str:
        """The name of the **Dedicated endpoint**, for example ``tree-voyage-4-nano``."""

        return f"{MODAL_NAME_PREFIX}-{self.name_slug}"

    @property
    def app_name(self) -> str:
        """The Modal app of this model, for example ``ep-tree-voyage-4-nano``.

        ``modal endpoint create --name N`` creates the app ``ep-N``, so both
        **Serving path**s use the same name.
        """

        return f"ep-{self.endpoint_name}"

    @field_validator("extra_server_args")
    @classmethod
    def _check_server_args(cls, value: dict[str, str]) -> dict[str, str]:
        for key, arg in value.items():
            if not key.startswith("--"):
                raise ValueError(
                    f"extra_server_args key {key!r} must start with '--' "
                    f"(e.g. --{key.lstrip('-')})"
                )
            if key in _BUILDER_OWNED_SERVER_ARGS:
                raise ValueError(
                    f"extra_server_args key {key!r} is owned by the deploy "
                    "builder — remove it. Builder-owned keys: "
                    f"{', '.join(sorted(_BUILDER_OWNED_SERVER_ARGS))}."
                )
            if arg != arg.strip() or any(char.isspace() for char in arg):
                raise ValueError(
                    f"value for {key} contains whitespace — use compact JSON, "
                    'e.g. {"pooling_type":"MEAN"}'
                )
        return value

    @model_validator(mode="after")
    def _check_the_derived_names_are_not_empty(self) -> "ModalModelConfig":
        """Reject a ``repo_id`` such as ``a/---``, which is valid but leaves no slug."""

        if not self.name_slug:
            raise ValueError(
                f"repo_id {self.repo_id!r} derives an empty endpoint name: the "
                "part after '/' must contain at least one ASCII letter or digit "
                "(everything else is collapsed away)."
            )
        return self

    @model_validator(mode="after")
    def _check_the_app_name_fits_modal(self) -> "ModalModelConfig":
        """Reject a name that is too long for Modal at load time.

        Modal would reject it only after the image build. Modal allows 64
        characters, but its error text says "shorter than 64". The limit of 63
        satisfies both readings.
        """

        if len(self.app_name) > MODAL_APP_NAME_MAX_LENGTH:
            raise ValueError(
                f"repo_id {self.repo_id!r} derives the Modal app name "
                f"{self.app_name!r} ({len(self.app_name)} characters); Modal "
                f"allows at most {MODAL_APP_NAME_MAX_LENGTH}."
            )
        return self


class ModalEmbeddingModelConfig(ModalModelConfig):
    """An embedding entry of the **Modal catalog**.

    The deploy driver and ``ModalEmbeddingModel`` both read it, so their names and
    dimensions cannot drift apart.
    """

    native_dimensions: int = Field(
        gt=0,
        description="Vector width the server returns when no truncation is asked for.",
    )
    matryoshka_dimensions: list[int] = Field(
        default_factory=list,
        description=(
            "Output widths the model can be truncated to (MRL). Empty means "
            "'this model cannot truncate' — the client then refuses a "
            "`dimensions` that differs from `native_dimensions`."
        ),
    )
    query_prompt: str = Field(
        default="",
        description=(
            "Prefix prepended client-side to a USER-QUESTION text. Its BYTES "
            "are the contract (trailing space or not) — copy the model card."
        ),
    )
    document_prompt: str = Field(
        default="",
        description="Prefix prepended client-side to a PERSISTED text.",
    )

    kind: ClassVar[ModelKind] = "embedding"


class ModalLLMModelConfig(ModalModelConfig):
    """An LLM entry of the **Modal catalog**."""

    n_gpus: int = Field(
        default=1,
        ge=1,
        description=(
            "App scripts only: how many GPUs of `gpu` the App runs on. It "
            "becomes SGLang's `tp` and the `:N` suffix of the GPU string, "
            "which is why `--tp` and its aliases are builder-owned."
        ),
    )
    max_tokens: int | None = Field(
        default=None,
        ge=1,
        description=(
            "Request knob, CLIENT-side: the completion budget sent on every "
            "chat request, on BOTH Serving paths and with no redeploy. Null "
            "sends no `max_tokens` at all, leaving the server's own default."
        ),
    )
    chat_template_kwargs: dict[str, Any] = Field(
        default_factory=dict,
        description=(
            "Request knob, CLIENT-side: a JSON object passed to the served "
            "model's chat template, e.g. {enable_thinking: false} for a "
            "thinking model. Every value must be JSON — quote a YAML date, "
            'e.g. cutoff: "2026-01-01". Empty sends no key at all; identical '
            "on BOTH Serving paths, and changing it needs no redeploy."
        ),
    )

    kind: ClassVar[ModelKind] = "llm"

    @field_validator("chat_template_kwargs")
    @classmethod
    def _check_the_template_kwargs_go_on_the_wire(
        cls, value: dict[str, Any]
    ) -> dict[str, Any]:
        """Reject an empty key and a value that is not JSON.

        The server ignores an empty key without an error. An unquoted YAML date parses
        to a ``datetime.date``, which the smoke test cannot send and the OpenAI client
        turns into a string. JSON has no syntax for ``NaN`` and ``Infinity``. Each value
        is checked on its own, so that the error names its key.
        """

        for key, knob in value.items():
            if not key.strip():
                raise ValueError(
                    "chat_template_kwargs keys must be non-empty names, e.g. "
                    "{enable_thinking: false}"
                )
            try:
                json.dumps(knob, allow_nan=False)
            except (TypeError, ValueError) as exc:
                raise ValueError(
                    f"chat_template_kwargs value for {key!r} is not JSON "
                    f"({exc}) — it is POSTed inside a JSON object, so give it "
                    f'a JSON value or quote it, e.g. {key}: "2026-01-01" for '
                    "an unquoted YAML date"
                ) from exc
        return value


class ModalConfig(BaseModel):
    """The **Modal catalog** and the versions that the App scripts install.

    The catalog is empty without a ``modal:`` section, so the other providers work
    without one.
    """

    model_config = ConfigDict(extra="forbid")

    autoinference_utils_version: str = Field(
        default="0.2.6",
        description="App scripts only: the pinned `autoinference-utils` version.",
    )
    engines: dict[Literal["sglang", "vllm"], ModalEngineConfig] = Field(
        default_factory=lambda: {
            "vllm": ModalEngineConfig(version="0.26.0"),
            "sglang": ModalEngineConfig(version="v0.5.18"),
        },
        description=(
            "App scripts only: the pinned version of each engine — a PyPI "
            "version for vllm, a docker tag of lmsysorg/sglang for sglang."
        ),
    )
    embedding_models: list[ModalEmbeddingModelConfig] = Field(
        default_factory=list,
        description="The Modal catalog's embedding half — one entry per model.",
    )
    llm_models: list[ModalLLMModelConfig] = Field(
        default_factory=list,
        description="The Modal catalog's LLM half — one entry per model.",
    )
    warmup_deadline_s: float = Field(
        default=600.0,
        ge=1.0,
        description="Total budget (seconds) polling ONE cold Modal server's "
        "/health before failing; per server.",
    )
    request_timeout_s: float = Field(
        default=300.0,
        ge=1.0,
        description="Bound (seconds) on ONE request to a Modal server — the "
        "`timeout` of both clients' AsyncOpenAI (with `max_retries=0`) and of "
        "the chat smoke test's POST. The twin of warmup_deadline_s: that one "
        "waits for a COLD server, this one waits for ONE answer.",
    )

    @model_validator(mode="after")
    def _check_entries_are_unique(self) -> "ModalConfig":
        """Require unique models and app names across both lists.

        Two entries with the same app name would share one Modal app, so deploying one
        would stop the other.
        """

        seen_repo_ids: set[str] = set()
        seen_app_names: dict[str, str] = {}
        for entry in [*self.embedding_models, *self.llm_models]:
            if entry.repo_id in seen_repo_ids:
                raise ValueError(
                    f"duplicate repo_id {entry.repo_id!r} across "
                    "modal.embedding_models and modal.llm_models — one entry "
                    "per model."
                )
            seen_repo_ids.add(entry.repo_id)

            owner = seen_app_names.get(entry.app_name)
            if owner is not None:
                raise ValueError(
                    f"{owner!r} and {entry.repo_id!r} both derive the Modal "
                    f"app name {entry.app_name!r} across "
                    "modal.embedding_models and modal.llm_models — one app "
                    "per model, so rename one of them."
                )
            seen_app_names[entry.app_name] = entry.repo_id
        return self


class GoldenQuery(BaseModel):
    """One light value check for ``make memory-verify``'s retrieval module.

    ``expect_uri`` is a corpus entry's ``uri`` exactly as written in the corpus
    file (a URL, or a ``local_file`` path), so the check survives the machine-
    specific absolute path a local file is keyed on. Good: ``query: "RDF
    triples versus labeled property graphs"`` → the RDF note's path. Bad: a
    query that only matches by title — local-file titles are the filename.
    """

    query: str = Field(min_length=1)
    expect_uri: str = Field(min_length=1)


class VerifyScopeRule(BaseModel):
    """One path → modules mapping that picks what a labeled-PR E2E run checks.

    ``paths`` are ``fnmatch`` globs on repo-relative paths (``*`` crosses
    ``/``). Rules are tried in order and the FIRST match decides a file's
    modules; ``["*"]`` means every default module, ``[]`` means none. Good:
    ``apps/memory/src/tree/mcp/*`` → ``[mcp]``. Bad: a broad glob listed
    before a narrower one — the narrow rule never matches.
    """

    paths: list[str] = Field(min_length=1)
    modules: list[str]


class VerifyConfig(BaseModel):
    """``make memory-verify`` — the end-to-end property verifier.

    * ``corpus`` — the pinned source file it ingests.
    * ``database`` / ``user_identifier`` / ``opik_project`` — its isolation:
      its own MongoDB database, tenant and Opik project, so a run never reads
      or writes the operator's memory or mixes into real cost dashboards.
    * ``cost_ceiling_usd`` — the ONE metric that fails a run (a runaway loop or
      a wrong model is a bug). ``None`` reports cost without gating it.
    * ``latency_budgets_s`` / ``query_p50_budget_ms`` — soft budgets: over
      budget is a ``warn``, never a ``fail``. ``None`` = report only.
    * ``query_repeats`` — runs per golden query; the median is reported.
    * ``top_k_hit`` — a golden query passes when its document is in the top N.
    * ``golden_queries`` — the few value checks; keep them to one per source type.
    * ``nonsense_query`` — must answer ``nothing_found``.
    * ``min_document_chars`` — a document shorter than this did not really ingest.
    * ``mcp_tools`` — the exact tool NAMES each memory mode registers.
    * ``scope`` — the ordered path rules ``make memory-verify-scope`` and the
      labeled-PR E2E workflow use to pick ``MODULES`` from a diff.
    """

    corpus: str = "sources/end_to_end.yaml"
    database: str = "tree_verify"
    user_identifier: str = "verify@tree.local"
    opik_project: str = "tree-memory-verify"
    cost_ceiling_usd: float | None = Field(default=None, gt=0)
    latency_budgets_s: dict[str, float] = Field(default_factory=dict)
    query_p50_budget_ms: float | None = Field(default=None, gt=0)
    query_repeats: int = Field(default=3, ge=1)
    top_k_hit: int = Field(default=3, ge=1)
    golden_queries: list[GoldenQuery] = Field(default_factory=list)
    nonsense_query: str = "zzzq wamble frobnitz"
    min_document_chars: int = Field(default=200, ge=1)
    mcp_tools: dict[str, list[str]] = Field(default_factory=dict)
    scope: list[VerifyScopeRule] = Field(default_factory=list)


class AppConfig(BaseModel):
    memory: MemoryConfig = MemoryConfig()
    models: ModelsConfig = ModelsConfig()
    extraction: ExtractionConfig = ExtractionConfig()
    query: QueryConfig = QueryConfig()
    mcp: MCPConfig = MCPConfig()
    dream: DreamConfig = DreamConfig()
    concurrency: ConcurrencyConfig = ConcurrencyConfig()
    data: DataConfig = DataConfig()
    prefect: PrefectConfig = PrefectConfig()
    observability: ObservabilityConfig = ObservabilityConfig()
    youtube: YouTubeConfig = YouTubeConfig()
    modal: ModalConfig = ModalConfig()
    verify: VerifyConfig = VerifyConfig()


_BOOL_TRUE = {"1", "true", "yes", "on"}
_BOOL_FALSE = {"0", "false", "no", "off"}


def _coerce_env_value(raw: str) -> Any:
    lowered = raw.strip().lower()
    if lowered in _BOOL_TRUE:
        return True
    if lowered in _BOOL_FALSE:
        return False
    try:
        if "." in raw:
            return float(raw)
        return int(raw)
    except ValueError:
        return raw


def _apply_env_overrides(raw: dict[str, Any]) -> dict[str, Any]:
    """Apply the ``TREE_<SECTION>__<KEY>`` env vars on top of the YAML dict.

    A variable without ``__``, such as ``TREE_WORKING_DIR``, is a plain setting and
    is skipped.
    """

    prefix = "TREE_"
    for env_key, env_value in os.environ.items():
        if not env_key.startswith(prefix):
            continue
        path = [seg.lower() for seg in env_key[len(prefix) :].split("__") if seg]
        if len(path) < 2:
            continue
        cursor: dict[str, Any] = raw
        for segment in path[:-1]:
            existing = cursor.get(segment)
            if not isinstance(existing, dict):
                existing = {}
                cursor[segment] = existing
            cursor = existing
        cursor[path[-1]] = _coerce_env_value(env_value)
    return raw


def load_app_config(path: str | Path | None = None) -> AppConfig:
    """Load the config from ``path``, ``APP_CONFIG_PATH`` or ``default.yaml``.

    A missing file raises. The code defaults differ from ``default.yaml``, so
    running on them would start the wrong **Memory mode**.
    """

    config_path = Path(path or os.environ.get("APP_CONFIG_PATH", _DEFAULT_CONFIG_PATH))

    if not config_path.is_file():
        raise FileNotFoundError(f"App config file not found: {config_path}")
    with open(config_path) as f:
        raw = yaml.safe_load(f) or {}

    raw = _apply_env_overrides(raw)
    config = AppConfig.model_validate(raw)
    return config


app_config = load_app_config()
