"""Read helpers over the **Modal catalog**.

This module does not import ``modal``, so it works without the ``modal``
extra.
"""

import base64
import copy
import math
from typing import Any, Literal

from pydantic import BaseModel, Field

from tree.config.app_config import (
    ModalEmbeddingModelConfig,
    ModalLLMModelConfig,
    ModalModelConfig,
    ModelKind,
    app_config,
)
from tree.config.settings import settings
from tree.models.base import EmbeddingRole
from tree.models.exceptions import ModelError

MODAL_SERVER_NAME = "Server"

CHAT_RESPONSE_FORMAT: dict[str, str] = {"type": "json_object"}

EMBEDDING_DEPLOY_SPEC_ENV = "EMBEDDING_DEPLOY_SPEC"
LLM_DEPLOY_SPEC_ENV = "LLM_DEPLOY_SPEC"

_LLM_TUNING_DEFAULTS = {"--trust-remote-code": "", "--mem-fraction-static": "0.85"}

MODAL_ROUTING_REGION = "eu-west"

_HF_TOKEN_FLAG = "--custom-hf-token"

HF_TOKEN_HINT = (
    "If {repo_id} is a private or gated Hugging Face repo, set HF_TOKEN in "
    ".env (read-scope token: https://huggingface.co/settings/tokens) and "
    "deploy again."
)

_GATED_MARKERS = (
    "401",
    "403",
    "gated",
    "gatedrepoerror",
    "repositorynotfounderror",
    "access to model",
)

_APP_SCRIPTS: dict[ModelKind, str] = {
    "embedding": "deploy/modal_vllm_embedding.py",
    "llm": "deploy/modal_sglang_llm.py",
}


class DeploySpec(BaseModel):
    """The spec that crosses into an App's container.

    It must never hold a credential, because it is baked into a cached image
    layer that can be inspected.
    """

    repo_id: str = Field(description="Hugging Face repo id of the weights to serve.")
    revision: str = Field(description="Commit sha or branch of those weights.")
    app_name: str = Field(description="Modal app name — the same on every path.")
    server_name: str = Field(description="Server class name inside that app.")
    gpu: str = Field(description="Modal GPU string, e.g. A10.")
    cpu: float
    memory_mb: int
    engine_version: str = Field(
        description="Pinned engine version: a PyPI version for vLLM, a docker "
        "tag of lmsysorg/sglang for SGLang."
    )
    autoinference_utils_version: str
    server_args: dict[str, str] = Field(
        description="Full engine argv: the catalog's extras + the builder-owned keys."
    )


class EmbeddingDeploySpec(DeploySpec):
    """The spec of a vLLM App deploy."""

    native_dimensions: int = Field(
        description="Vector width the server returns untruncated."
    )


class LLMDeploySpec(DeploySpec):
    """The spec of an SGLang App deploy."""

    n_gpus: int = Field(description="GPUs of `gpu` this App runs on = SGLang's tp.")


def get_catalog_entry(model: str) -> ModalModelConfig:
    """Return the catalog entry whose ``repo_id`` is exactly ``model``.

    A ``repo_id`` is unique across both catalog lists.
    """

    for entry in [*app_config.modal.embedding_models, *app_config.modal.llm_models]:
        if entry.repo_id == model:
            return entry

    embeddings = ", ".join(sorted(e.repo_id for e in app_config.modal.embedding_models))
    llms = ", ".join(sorted(e.repo_id for e in app_config.modal.llm_models))
    raise ModelError(
        f"Unknown Modal model {model!r}. "
        f"Modal catalog ids — embeddings: {embeddings}; llms: {llms}. "
        "Add an entry under modal.embedding_models or modal.llm_models in "
        "default.yaml."
    )


def get_embedding_entry(model: str) -> ModalEmbeddingModelConfig:
    entry = get_catalog_entry(model)
    if not isinstance(entry, ModalEmbeddingModelConfig):
        raise ModelError(
            f"{model} is an LLM entry (modal.llm_models), not an embedding model."
        )
    return entry


def get_llm_entry(model: str) -> ModalLLMModelConfig:
    entry = get_catalog_entry(model)
    if not isinstance(entry, ModalLLMModelConfig):
        raise ModelError(
            f"{model} is an embedding entry (modal.embedding_models), not an LLM."
        )
    return entry


def chat_request_knobs(entry: ModalLLMModelConfig) -> dict[str, Any]:
    """Return the entry's optional chat-request fields.

    ``ModalLLM`` and the chat smoke test both build their request from this
    function, so the smoke test proves the request that the memory sends.
    ``chat_template_kwargs`` is a top-level body field in SGLang.

    The values are deep copies. Callers mutate the result, and the entry
    belongs to the process-wide ``app_config``.
    """

    knobs: dict[str, Any] = {}
    if entry.max_tokens is not None:
        knobs["max_tokens"] = entry.max_tokens
    if entry.chat_template_kwargs:
        knobs["chat_template_kwargs"] = copy.deepcopy(entry.chat_template_kwargs)
    return knobs


def reasoning_length(reasoning: Any) -> int | None:
    """Return the number of characters in ``reasoning_content``.

    The field is a server-specific extra that nothing validates, so a server
    may send a number, a list or an object. The length is unknown for those.
    """

    return len(reasoning) if isinstance(reasoning, str) else None


def empty_answer_details(finish_reason: str | None, reasoning_chars: int | None) -> str:
    """Explain an empty completion as a suffix for an error message.

    A suffix starts with a space. It reports only the length of the
    reasoning, because the text is user content and the message reaches the
    logs.
    """

    parts = []
    if finish_reason:
        parts.append(f"finish_reason={finish_reason}")
    if reasoning_chars:
        parts.append(f"reasoning_content: {reasoning_chars} chars")
    return f" ({', '.join(parts)})" if parts else ""


def app_script(kind: ModelKind) -> str:
    """Return the App deploy script for ``kind``, relative to ``apps/memory``."""

    return _APP_SCRIPTS[kind]


def build_server_args(entry: ModalEmbeddingModelConfig) -> dict[str, str]:
    """Return the vLLM arguments for an embedding ``entry``."""

    args = dict(entry.extra_server_args)
    args["--revision"] = entry.revision
    args["--served-model-name"] = entry.repo_id
    args["--runner"] = "pooling"
    if entry.max_model_len is not None:
        args["--max-model-len"] = str(entry.max_model_len)
    return args


def build_llm_server_args(entry: ModalLLMModelConfig) -> dict[str, str]:
    """Return the SGLang arguments for an LLM ``entry``.

    ``--mem-fraction-static`` defaults to 0.85 because SGLang's own default
    leaves too little room for the CUDA graphs on a small GPU. An entry can
    override it, and sets its model-specific flags, in ``extra_server_args``.

    ``--tp`` is absent because ``autoinference-utils`` renders it from
    ``SGLangEndpoint(tp=...)``.
    """

    args = _merge_by_flag(_LLM_TUNING_DEFAULTS, entry.extra_server_args)
    args["--revision"] = entry.revision
    args["--served-model-name"] = entry.repo_id
    if entry.max_model_len is not None:
        args["--context-length"] = str(entry.max_model_len)
    return args


def build_deploy_spec(model: str) -> EmbeddingDeploySpec:
    entry = get_embedding_entry(model)

    return EmbeddingDeploySpec(
        repo_id=entry.repo_id,
        revision=entry.revision,
        app_name=entry.app_name,
        server_name=MODAL_SERVER_NAME,
        gpu=entry.gpu,
        cpu=entry.cpu,
        memory_mb=entry.memory_mb,
        native_dimensions=entry.native_dimensions,
        engine_version=_engine_version("vllm"),
        autoinference_utils_version=app_config.modal.autoinference_utils_version,
        server_args=build_server_args(entry),
    )


def build_llm_deploy_spec(model: str) -> LLMDeploySpec:
    entry = get_llm_entry(model)

    return LLMDeploySpec(
        repo_id=entry.repo_id,
        revision=entry.revision,
        app_name=entry.app_name,
        server_name=MODAL_SERVER_NAME,
        gpu=entry.gpu,
        n_gpus=entry.n_gpus,
        cpu=entry.cpu,
        memory_mb=entry.memory_mb,
        engine_version=_engine_version("sglang"),
        autoinference_utils_version=app_config.modal.autoinference_utils_version,
        server_args=build_llm_server_args(entry),
    )


def encode_deploy_spec(spec: DeploySpec) -> str:
    """Encode ``spec`` as the base64 of its JSON for an App's env var.

    ``tree`` is not installed in the Modal container, so the resolved spec
    crosses as one string. Modal's image build unescapes backslashes in env
    values, which corrupts raw JSON that holds nested JSON such as
    ``--hf-overrides``. Read a deployed value back with ``base64 -d``.
    """

    return base64.b64encode(spec.model_dump_json().encode("utf-8")).decode("ascii")


def _engine_version(engine: str) -> str:
    engine_config = app_config.modal.engines.get(engine)  # type: ignore[arg-type]
    if engine_config is None:
        known = ", ".join(sorted(app_config.modal.engines))
        raise ModelError(
            f"No pinned version for engine {engine!r}. "
            f"Engines in modal.engines: {known}."
        )
    return engine_config.version


def _merge_by_flag(
    defaults: dict[str, str], overrides: dict[str, str]
) -> dict[str, str]:
    """Overlay ``overrides`` on ``defaults`` by flag name.

    ``autoinference-utils`` accepts both ``--flag=value`` and
    ``--flag value``. A merge by dict key would pass the flag twice.
    """

    merged = {key.partition("=")[0]: (key, value) for key, value in defaults.items()}
    merged.update(
        (key.partition("=")[0], (key, value)) for key, value in overrides.items()
    )
    return dict(merged.values())


def prompt_for(
    entry: ModalEmbeddingModelConfig, input_type: EmbeddingRole | None
) -> str:
    """Return the text prefix for an **Embedding role**.

    The OpenAI-compatible ``/v1/embeddings`` API has no role field, so the
    role becomes a client-side prefix.
    """

    if input_type == "query":
        return entry.query_prompt
    if input_type == "document":
        return entry.document_prompt
    return ""


def modal_proxy_bearer() -> str:
    """Return the **Proxy token** as a bearer value.

    Modal joins the two halves with a ``.``. The same value works as the
    ``api_key`` of an OpenAI client.
    """

    token_id = settings.modal_proxy_token_id.get_secret_value()
    token_secret = settings.modal_proxy_token_secret.get_secret_value()
    if not token_id or not token_secret:
        raise ModelError(
            "Modal proxy token is required. Set MODAL_PROXY_TOKEN_ID and "
            "MODAL_PROXY_TOKEN_SECRET."
        )
    return f"{token_id}.{token_secret}"


def modal_cli_command(
    action: Literal["deploy", "stop"],
    entry: ModalModelConfig,
    target: Literal["endpoint", "app"],
    base_model: str | None = None,
) -> list[str]:
    """Return the ``modal`` argv that deploys or stops ``entry``.

    The argv never holds the Hugging Face token, so it is safe to log. The
    caller appends :func:`hf_token_args` when it runs the command.

    ``--routing-region`` sets where requests enter Modal. The compute region
    stays Modal's choice because ``--compute-region`` raises the price.

    Args:
        base_model: The model in Modal's endpoint catalog whose recipe serves
            the entry's custom weights. ``None`` serves ``repo_id`` directly.
    """

    if target == "endpoint":
        if action == "stop":
            return ["modal", "endpoint", "stop", "-y", entry.endpoint_name]

        argv = [
            "modal",
            "endpoint",
            "create",
            "--name",
            entry.endpoint_name,
            "--model",
            base_model or entry.repo_id,
        ]
        if base_model and base_model != entry.repo_id:
            argv += [
                "--custom-hf-repo",
                entry.repo_id,
                "--custom-hf-revision",
                entry.revision,
            ]
        return argv + ["--routing-region", MODAL_ROUTING_REGION]

    if action == "stop":
        return ["modal", "app", "stop", "-y", entry.app_name]
    return ["modal", "deploy", app_script(entry.kind)]


def hf_token_args(base_model: str | None, token: str) -> list[str]:
    """Return the Hugging Face token flag for a custom-weights create.

    Modal accepts the flag only together with ``--custom-hf-repo``. The CLI
    reads the token from no env var, so it travels in the argv. Pass every
    logged copy through :func:`redact_argv`.
    """

    if not token or not base_model:
        return []
    return [_HF_TOKEN_FLAG, token]


def hf_token_env() -> dict[str, str]:
    """Return the env vars for an App's ephemeral ``modal.Secret``.

    ``huggingface_hub``, vLLM and SGLang read ``HF_TOKEN`` natively, and the
    engine subprocess inherits the container env.
    """

    token = settings.hf_token.get_secret_value()
    return {"HF_TOKEN": token} if token else {}


def redact_argv(argv: list[str]) -> list[str]:
    """Return a copy of ``argv`` with the token values masked."""

    redacted = list(argv)
    for index, item in enumerate(argv[:-1]):
        if item == _HF_TOKEN_FLAG:
            redacted[index + 1] = "***"
    return redacted


def redact_text(text: str, token: str) -> str:
    """Mask ``token`` in ``text``.

    An empty token is a no-op, because ``str.replace`` would insert ``***``
    between every character.
    """

    return text.replace(token, "***") if token else text


def looks_gated(text: str) -> bool:
    """Return whether ``text`` reads like a denied Hugging Face repo.

    The match is on substrings. A false positive costs one extra hint in the
    log.
    """

    lowered = text.lower()
    return any(marker in lowered for marker in _GATED_MARKERS)


def truncate_embedding(vector: list[float], dimensions: int) -> list[float]:
    """Truncate ``vector`` to ``dimensions`` and L2-renormalise it.

    Matryoshka truncation happens on the client because vLLM answers 400 to
    an OpenAI ``dimensions`` parameter unless the model's HF config is flagged
    Matryoshka. A zero vector is returned without renormalisation.
    """

    if dimensions <= 0:
        raise ModelError(f"cannot truncate to {dimensions}-d: a width must be positive")
    if dimensions > len(vector):
        raise ModelError(f"cannot truncate a {len(vector)}-d vector to {dimensions}-d")

    head = vector[:dimensions]
    norm = math.sqrt(sum(value * value for value in head))
    if norm == 0.0:
        return head
    return [value / norm for value in head]
