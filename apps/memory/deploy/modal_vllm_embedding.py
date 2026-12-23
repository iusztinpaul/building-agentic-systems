"""Serve one **Modal catalog** embedding model with vLLM.

The rules on imports, ``SPEC_ENV_VALUE``, logging, timeouts and the Hugging Face
cache are the same as in ``modal_sglang_llm.py``. Both scripts mount the same Volume
at ``HF_CACHE_DIR``.

Deploy with ``make memory-deploy-model MODEL=voyageai/voyage-4-nano``.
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

DEPLOY_SPEC_ENV = "EMBEDDING_DEPLOY_SPEC"

SPEC_DECODE_ERROR = (
    "EMBEDDING_DEPLOY_SPEC does not hold the base64 of a JSON object "
    "(tree.models.modal_catalog.encode_deploy_spec writes it). Redeploy with "
    "`make memory-deploy-model MODEL=<repo_id>`."
)

PROBES = ["what does this server embed?", "It embeds text into vectors."]

if modal.is_local():
    from tree.logging import init_logger
    from tree.models.modal_catalog import (
        build_deploy_spec,
        encode_deploy_spec,
        hf_token_env,
    )

    init_logger()
    RESOLVED_SPEC = build_deploy_spec(os.environ["MODAL_MODEL"])
    SPEC = RESOLVED_SPEC.model_dump()
    SPEC_ENV_VALUE = encode_deploy_spec(RESOLVED_SPEC)
    HF_SECRET = modal.Secret.from_dict(hf_token_env())
else:
    logging.basicConfig(level=logging.INFO, force=True)
    SPEC_ENV_VALUE = os.environ["EMBEDDING_DEPLOY_SPEC"]
    try:
        SPEC = json.loads(base64.b64decode(SPEC_ENV_VALUE, validate=True))
    except ValueError as error:
        raise RuntimeError(SPEC_DECODE_ERROR) from error
    if not isinstance(SPEC, dict):
        raise RuntimeError(SPEC_DECODE_ERROR)
    HF_SECRET = modal.Secret.from_dict({})

logger = logging.getLogger(__name__)

image = (
    modal.Image.from_registry("nvidia/cuda:13.0.2-devel-ubuntu22.04", add_python="3.12")
    .entrypoint([])
    .uv_pip_install(
        f"vllm=={SPEC['engine_version']}",
        f"autoinference-utils=={SPEC['autoinference_utils_version']}",
        "httpx",
        "huggingface-hub",
    )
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
    gpu=SPEC["gpu"],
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
    @modal.enter()
    def start(self) -> None:
        """Start vLLM and check that it returns embeddings.

        A ``/health`` response alone does not prove that the model can embed.
        """

        logger.info("HF_TOKEN set in container: %s", bool(os.environ.get("HF_TOKEN")))

        from autoinference_utils.endpoint import (
            VLLMEndpoint,
            validate_embeddings_endpoint,
        )

        self.endpoint = VLLMEndpoint(
            model=SPEC["repo_id"],
            worker_port=PORT,
            extra_server_args=SPEC["server_args"],
            health_timeout=float(HEALTH_TIMEOUT),
            health_poll_interval=5.0,
        )
        self.endpoint.start()

        validate_embeddings_endpoint(
            port=PORT,
            payload={
                "model": SPEC["repo_id"],
                "input": PROBES,
                "encoding_format": "float",
            },
            request_timeout=60.0,
        )
        logger.info(
            "vLLM serving %s (revision %s) on port %d",
            SPEC["repo_id"],
            SPEC["revision"],
            PORT,
        )

    @modal.exit()
    def stop(self) -> None:
        self.endpoint.stop()
