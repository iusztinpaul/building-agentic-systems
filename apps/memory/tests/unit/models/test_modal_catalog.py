"""Unit tests for :mod:`tree.models.modal_catalog`.

Helpers run against test entries; only ``test_every_shipped_entry_is_deployable``
reads the shipped catalog, and it asserts properties, never values.
"""

import base64
import json
import re
from typing import Any

import pytest
from hypothesis import given, strategies as st
from pydantic import SecretStr
from pytest_mock import MockerFixture

from tests.unit.models.modal_fixtures import (
    EMBEDDING,
    LLM,
    PLAIN_EMBEDDING,
    THINKING_LLM,
    install_catalog,
)
from tree.config.app_config import (
    ModalEmbeddingModelConfig,
    ModalLLMModelConfig,
    app_config,
)
from tree.models import modal_catalog
from tree.models.exceptions import ModelError
from tree.models.modal_catalog import (
    MODAL_ROUTING_REGION,
    EmbeddingDeploySpec,
    build_deploy_spec,
    build_llm_deploy_spec,
    build_llm_server_args,
    build_server_args,
    chat_request_knobs,
    encode_deploy_spec,
    get_catalog_entry,
    get_embedding_entry,
    get_llm_entry,
    hf_token_args,
    hf_token_env,
    looks_gated,
    modal_cli_command,
    modal_proxy_bearer,
    reasoning_length,
    redact_argv,
    redact_text,
    truncate_embedding,
)


@pytest.fixture
def catalog(mocker: MockerFixture) -> None:
    install_catalog(mocker)


def test_every_shipped_entry_is_deployable() -> None:
    embeddings = app_config.modal.embedding_models
    llms = app_config.modal.llm_models
    specs = [
        *(build_deploy_spec(entry.repo_id) for entry in embeddings),
        *(build_llm_deploy_spec(entry.repo_id) for entry in llms),
    ]

    assert len({spec.app_name for spec in specs}) == len(specs)
    assert all(spec.engine_version for spec in specs)
    for entry in embeddings:
        assert all(
            0 < width <= entry.native_dimensions
            for width in entry.matryoshka_dimensions
        )


@pytest.mark.usefixtures("catalog")
class TestLookup:
    def test_one_lookup_covers_both_lists(self) -> None:
        assert get_catalog_entry(EMBEDDING.repo_id) == EMBEDDING
        assert get_catalog_entry(LLM.repo_id) == LLM

    @pytest.mark.parametrize("model", ["other/model", "acme/embe", "ACME/embed"])
    @pytest.mark.parametrize(
        "getter", [get_catalog_entry, get_embedding_entry, get_llm_entry]
    )
    def test_a_near_miss_fails_and_lists_every_known_id(self, getter, model) -> None:
        with pytest.raises(ModelError) as exc_info:
            getter(model)

        message = str(exc_info.value)
        assert "Unknown Modal model" in message
        for entry in (EMBEDDING, PLAIN_EMBEDDING, LLM, THINKING_LLM):
            assert entry.repo_id in message

    @pytest.mark.parametrize(
        ("getter", "model", "message"),
        [
            (get_embedding_entry, LLM.repo_id, "is an LLM entry"),
            (build_deploy_spec, LLM.repo_id, "is an LLM entry"),
            (get_llm_entry, EMBEDDING.repo_id, "is an embedding entry"),
            (build_llm_deploy_spec, EMBEDDING.repo_id, "is an embedding entry"),
        ],
    )
    def test_an_id_of_the_wrong_kind_is_refused(self, getter, model, message) -> None:
        with pytest.raises(ModelError, match=message):
            getter(model)


class TestServerArgs:
    def test_vllm_gets_the_extras_plus_the_builder_owned_keys(self) -> None:
        entry = ModalEmbeddingModelConfig(
            repo_id="acme/embed",
            revision="abc123",
            native_dimensions=4,
            max_model_len=8192,
            extra_server_args={"--dtype": "bfloat16"},
        )

        assert build_server_args(entry) == {
            "--dtype": "bfloat16",
            "--runner": "pooling",
            "--revision": "abc123",
            "--served-model-name": "acme/embed",
            "--max-model-len": "8192",
        }
        assert entry.extra_server_args == {"--dtype": "bfloat16"}

    def test_sglang_gets_the_model_the_revision_and_the_context_window(self) -> None:
        entry = ModalLLMModelConfig(
            repo_id="acme/llm", revision="abc123", max_model_len=8192
        )

        args = build_llm_server_args(entry)

        assert args["--served-model-name"] == "acme/llm"
        assert args["--revision"] == "abc123"
        assert args["--context-length"] == "8192"

    def test_an_unset_context_window_leaves_the_engine_default(self) -> None:
        assert "--max-model-len" not in build_server_args(EMBEDDING)
        assert "--context-length" not in build_llm_server_args(LLM)

    @pytest.mark.parametrize(
        "override",
        [{"--mem-fraction-static": "0.5"}, {"--mem-fraction-static=0.5": ""}],
        ids=["separate", "attached"],
    )
    def test_an_entry_overrides_a_tuning_default_in_either_spelling(
        self, override: dict[str, str]
    ) -> None:
        entry = ModalLLMModelConfig(repo_id="acme/llm", extra_server_args=override)

        args = build_llm_server_args(entry)

        assert args.items() >= override.items()
        flags = [key.partition("=")[0] for key in args]
        assert len(set(flags)) == len(flags)
        assert set(flags) == set(build_llm_server_args(LLM))


class TestChatRequestKnobs:
    def test_only_the_knobs_an_entry_sets_are_sent(self) -> None:
        assert chat_request_knobs(LLM) == {}
        assert chat_request_knobs(THINKING_LLM) == {
            "max_tokens": 64,
            "chat_template_kwargs": {"enable_thinking": False},
        }

    def test_a_caller_cannot_rewrite_the_catalog(self) -> None:
        entry = ModalLLMModelConfig(
            repo_id="acme/llm", chat_template_kwargs={"thinking": {"enabled": True}}
        )

        knobs = chat_request_knobs(entry)
        knobs["chat_template_kwargs"]["thinking"]["enabled"] = False

        assert entry.chat_template_kwargs == {"thinking": {"enabled": True}}


@pytest.mark.parametrize(
    ("value", "expected"),
    [("thinking…", 9), (None, None), (5, None), (["a", "b"], None)],
)
def test_only_a_string_has_a_reasoning_length(
    value: object, expected: int | None
) -> None:
    """A server may answer any JSON value; measuring it must never crash."""

    assert reasoning_length(value) == expected


class TestDeploySpec:
    @pytest.mark.usefixtures("catalog")
    def test_a_missing_engine_pin_fails_before_any_image_is_built(
        self, mocker: MockerFixture
    ) -> None:
        mocker.patch.object(app_config.modal, "engines", {})

        with pytest.raises(ModelError, match="No pinned version for engine 'vllm'"):
            build_deploy_spec(EMBEDDING.repo_id)
        with pytest.raises(ModelError, match="No pinned version for engine 'sglang'"):
            build_llm_deploy_spec(LLM.repo_id)

    @given(
        server_args=st.dictionaries(
            st.text(max_size=10), st.text(max_size=20), max_size=3
        )
    )
    def test_the_encoded_spec_survives_every_quoting_layer(
        self, server_args: dict[str, str]
    ) -> None:
        """Modal's image build unescapes backslashes, which once corrupted raw
        JSON: only an alphabet with nothing to quote crosses intact. The
        container decodes with the stdlib alone."""

        spec = EmbeddingDeploySpec(
            repo_id="acme/embed",
            revision="main",
            app_name="ep-tree-embed",
            server_name="Server",
            gpu="A10",
            cpu=4,
            memory_mb=1024,
            engine_version="1",
            autoinference_utils_version="1",
            server_args=server_args,
            native_dimensions=4,
        )

        encoded = encode_deploy_spec(spec)

        assert re.fullmatch(r"[A-Za-z0-9+/=]+", encoded)
        assert json.loads(base64.b64decode(encoded)) == spec.model_dump()

    @pytest.mark.usefixtures("catalog")
    def test_no_credential_is_baked_into_the_image(self, mocker: MockerFixture) -> None:
        mocker.patch.object(modal_catalog.settings, "hf_token", SecretStr("hf_fake"))

        for spec in (
            build_deploy_spec(EMBEDDING.repo_id),
            build_llm_deploy_spec(LLM.repo_id),
        ):
            assert "hf_fake" not in spec.model_dump_json()


class TestProxyBearer:
    def _set(self, mocker: MockerFixture, token_id: str, secret: str) -> None:
        settings = modal_catalog.settings
        mocker.patch.object(settings, "modal_proxy_token_id", SecretStr(token_id))
        mocker.patch.object(settings, "modal_proxy_token_secret", SecretStr(secret))

    def test_joins_the_two_halves_with_a_dot(self, mocker: MockerFixture) -> None:
        self._set(mocker, "wk-1", "ws-2")

        assert modal_proxy_bearer() == "wk-1.ws-2"

    @pytest.mark.parametrize(("token_id", "secret"), [("", "ws-2"), ("wk-1", "")])
    def test_a_half_token_is_no_token(
        self, mocker: MockerFixture, token_id: str, secret: str
    ) -> None:
        self._set(mocker, token_id, secret)

        with pytest.raises(ModelError, match="MODAL_PROXY_TOKEN_ID"):
            modal_proxy_bearer()


class TestModalCliCommand:
    @pytest.mark.parametrize("base_model", [None, EMBEDDING.repo_id])
    def test_an_endpoint_create_serves_the_model_itself(
        self, base_model: str | None
    ) -> None:
        assert modal_cli_command("deploy", EMBEDDING, "endpoint", base_model) == [
            "modal",
            "endpoint",
            "create",
            "--name",
            EMBEDDING.endpoint_name,
            "--model",
            EMBEDDING.repo_id,
            "--routing-region",
            MODAL_ROUTING_REGION,
        ]

    def test_another_base_makes_it_a_custom_weights_create(self) -> None:
        argv = modal_cli_command("deploy", EMBEDDING, "endpoint", "vendor/base")

        assert argv[argv.index("--model") + 1] == "vendor/base"
        assert argv[argv.index("--custom-hf-repo") + 1] == EMBEDDING.repo_id
        assert argv[argv.index("--custom-hf-revision") + 1] == EMBEDDING.revision

    def test_the_app_deploy_runs_the_script_of_the_kind(self) -> None:
        assert modal_cli_command("deploy", EMBEDDING, "app") == [
            "modal",
            "deploy",
            "deploy/modal_vllm_embedding.py",
        ]
        assert modal_cli_command("deploy", LLM, "app") == [
            "modal",
            "deploy",
            "deploy/modal_sglang_llm.py",
        ]

    def test_a_stop_names_our_resource_and_never_prompts(self) -> None:
        assert modal_cli_command("stop", LLM, "endpoint") == [
            "modal",
            "endpoint",
            "stop",
            "-y",
            LLM.endpoint_name,
        ]
        assert modal_cli_command("stop", LLM, "app") == [
            "modal",
            "app",
            "stop",
            "-y",
            LLM.app_name,
        ]


class TestHfToken:
    @pytest.mark.parametrize(
        ("base_model", "token", "expected"),
        [
            ("vendor/base", "hf_fake", ["--custom-hf-token", "hf_fake"]),
            (None, "hf_fake", []),
            ("vendor/base", "", []),
        ],
        ids=["custom-weights", "own-weights", "no-token"],
    )
    def test_only_a_custom_weights_create_takes_the_token(
        self, base_model: str | None, token: str, expected: list[str]
    ) -> None:
        assert hf_token_args(base_model, token) == expected

    @pytest.mark.parametrize(
        ("token", "expected"), [("hf_fake", {"HF_TOKEN": "hf_fake"}), ("", {})]
    )
    def test_the_secret_env_is_empty_without_a_token(
        self, mocker: MockerFixture, token: str, expected: dict[str, str]
    ) -> None:
        mocker.patch.object(modal_catalog.settings, "hf_token", SecretStr(token))

        assert hf_token_env() == expected


class TestRedaction:
    def test_every_token_is_hidden_and_the_argv_to_run_is_untouched(self) -> None:
        argv = ["modal", "--custom-hf-token", "a", "-x", "--custom-hf-token", "b"]

        assert redact_argv(argv) == [
            "modal",
            "--custom-hf-token",
            "***",
            "-x",
            "--custom-hf-token",
            "***",
        ]
        assert argv[2] == "a"

    def test_a_trailing_flag_does_not_crash_the_logging_path(self) -> None:
        assert redact_argv(["modal", "--custom-hf-token"]) == [
            "modal",
            "--custom-hf-token",
        ]

    def test_text_loses_every_occurrence_and_no_token_is_a_no_op(self) -> None:
        assert redact_text("with hf_fake, then hf_fake", "hf_fake") == (
            "with ***, then ***"
        )
        assert redact_text("modal: all good", "") == "modal: all good"


@pytest.mark.parametrize(
    ("text", "gated"),
    [
        ("401 Client Error", True),
        ("403 Forbidden", True),
        ("GatedRepoError: You must accept the licence", True),
        ("RepositoryNotFoundError: repo not found", True),
        ("You do not have access to model acme/private", True),
        ("'acme/embed' is not available for dedicated Endpoints.", False),
        ("Health check on https://x/health answered 503.", False),
        ("", False),
    ],
)
def test_looks_gated_only_for_failures_a_token_would_fix(
    text: str, gated: bool
) -> None:
    assert looks_gated(text) is gated


class TestTruncateEmbedding:
    @given(
        vector=st.lists(st.integers(-1000, 1000).map(float), min_size=1, max_size=16),
        data=st.data(),
    )
    def test_the_result_is_the_unit_vector_along_the_kept_components(
        self, vector: list[float], data: Any
    ) -> None:
        width = data.draw(st.integers(1, len(vector)))
        head = vector[:width]

        result = truncate_embedding(vector, width)

        assert len(result) == width
        if any(head):
            assert sum(x * x for x in result) == pytest.approx(1.0)
            scale = sum(h * r for h, r in zip(head, result, strict=True))
            assert scale > 0
            assert [r * scale for r in result] == pytest.approx(head, abs=1e-6)
        else:
            assert result == head

    @pytest.mark.parametrize("width", [0, -1, 4])
    def test_an_impossible_width_is_refused(self, width: int) -> None:
        with pytest.raises(ModelError, match="cannot truncate"):
            truncate_embedding([1.0, 2.0, 3.0], width)
