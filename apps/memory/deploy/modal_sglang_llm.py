"""Serve one **Modal catalog** LLM with SGLang.

Modal imports this file again inside the container, where ``tree`` is not
installed. Import ``tree`` only in the ``modal.is_local()`` branch. The container
must pass ``SPEC_ENV_VALUE`` on unchanged, because a new encoding would change the
image definition. ``logging.basicConfig`` needs ``force=True``, because Modal can
install a log handler first.

Deploy with ``make memory-deploy-model MODEL=LiquidAI/LFM2.5-350M``.
"""

import base64
import json
import logging
import os

import modal

MINUTES = 60

PORT = 8000

STARTUP_TIMEOUT = 20 * MINUTES
HEALTH_TIMEOUT = 18 * MINUTES

HF_CACHE_DIR = "/cache/huggingface"

DEPLOY_SPEC_ENV = "LLM_DEPLOY_SPEC"

SPEC_DECODE_ERROR = (
    "LLM_DEPLOY_SPEC does not hold the base64 of a JSON object "
    "(tree.models.modal_catalog.encode_deploy_spec writes it). Redeploy with "
    "`make memory-deploy-model MODEL=<repo_id>`."
)

if modal.is_local():
    from tree.logging import init_logger
    from tree.models.modal_catalog import (
        build_llm_deploy_spec,
        encode_deploy_spec,
        hf_token_env,
    )

    init_logger()
    RESOLVED_SPEC = build_llm_deploy_spec(os.environ["MODAL_MODEL"])
    SPEC = RESOLVED_SPEC.model_dump()
    SPEC_ENV_VALUE = encode_deploy_spec(RESOLVED_SPEC)
    HF_SECRET = modal.Secret.from_dict(hf_token_env())
else:
    logging.basicConfig(level=logging.INFO, force=True)
    SPEC_ENV_VALUE = os.environ["LLM_DEPLOY_SPEC"]
    try:
        SPEC = json.loads(base64.b64decode(SPEC_ENV_VALUE, validate=True))
    except ValueError as error:
        raise RuntimeError(SPEC_DECODE_ERROR) from error
    if not isinstance(SPEC, dict):
        raise RuntimeError(SPEC_DECODE_ERROR)
    HF_SECRET = modal.Secret.from_dict({})

logger = logging.getLogger(__name__)

WARMUP_PAYLOAD = {
    "model": SPEC["repo_id"],
    "messages": [{"role": "user", "content": "Reply with JSON facts about Tokyo."}],
    "max_tokens": 64,
    "temperature": 0,
    "response_format": {
        "type": "json_schema",
        "json_schema": {
            "name": "city_facts",
            "schema": {
                "type": "object",
                "properties": {
                    "city": {"type": "string"},
                    "population": {"type": "integer"},
                },
                "required": ["city", "population"],
                "additionalProperties": False,
            },
            "strict": True,
        },
    },
}

image = (
    modal.Image.from_registry(f"lmsysorg/sglang:{SPEC['engine_version']}")
    .uv_pip_install(f"autoinference-utils=={SPEC['autoinference_utils_version']}")
    .env(
        {
            "HF_XET_HIGH_PERFORMANCE": "1",
            "HF_HOME": HF_CACHE_DIR,
            "HF_HUB_CACHE": f"{HF_CACHE_DIR}/hub",
            DEPLOY_SPEC_ENV: SPEC_ENV_VALUE,
        }
    )
)

app = modal.App(SPEC["app_name"])


@app.server(
    image=image,
    gpu=f"{SPEC['gpu']}:{SPEC['n_gpus']}",
    cpu=SPEC["cpu"],
    memory=SPEC["memory_mb"],
    min_containers=0,
    scaledown_window=5 * MINUTES,
    port=PORT,
    routing_region="eu-west",
    unauthenticated=False,
    exit_grace_period=25,
    startup_timeout=STARTUP_TIMEOUT,
    target_concurrency=16,
    secrets=[HF_SECRET],
    volumes={
        HF_CACHE_DIR: modal.Volume.from_name(
            "huggingface-cache", create_if_missing=True
        )
    },
)
class Server:
    """The SGLang process of one container.

    ``HEALTH_TIMEOUT`` is shorter than ``STARTUP_TIMEOUT``, so a model that cannot
    load fails with the engine's own message in ``modal app logs``.

    ``HF_CACHE_DIR`` is not the default Hugging Face cache. The SGLang image ships
    files there, and Modal does not mount a Volume on a path with files.
    ``HF_HUB_CACHE`` outranks ``HF_HOME``, so it keeps the weights on the Volume when
    an image sets its own cache variable.
    """

    @modal.enter()
    def start(self) -> None:
        """Start SGLang and check that it answers in strict JSON.

        ``ModalLLM`` relies on JSON mode, so a model that ignores
        ``response_format`` must never serve traffic.

        The first log line says whether the Hugging Face token arrived. ``False``
        next to a 401 or 403 from huggingface.co means that the model is gated.

        ``autoinference_utils`` is installed only in the image, so the import stays
        in this method.
        """

        logger.info("HF_TOKEN set in container: %s", bool(os.environ.get("HF_TOKEN")))

        from autoinference_utils.endpoint import (
            SGLangEndpoint,
            warmup_chat_completions,
        )

        self.endpoint = SGLangEndpoint(
            model_path=SPEC["repo_id"],
            worker_port=PORT,
            tp=SPEC["n_gpus"],
            extra_server_args=SPEC["server_args"],
            health_timeout=float(HEALTH_TIMEOUT),
            health_poll_interval=5.0,
        )
        self.endpoint.start()

        warmup_chat_completions(
            port=PORT,
            payload=WARMUP_PAYLOAD,
            successful_requests=2,
            request_timeout=60.0,
        )
        logger.info(
            "SGLang serving %s (revision %s) on port %d",
            SPEC["repo_id"],
            SPEC["revision"],
            PORT,
        )

    @modal.exit()
    def stop(self) -> None:
        self.endpoint.stop()
