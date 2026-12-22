import datetime
import os
import re
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest
import yaml
from hypothesis import given
from hypothesis import strategies as st
from pydantic import ValidationError

from tree.config.app_config import (
    AppConfig,
    ChunkingConfig,
    ModalConfig,
    ModalEmbeddingModelConfig,
    ModalLLMModelConfig,
    load_app_config,
)

_EMBEDDING_ENTRY = {"repo_id": "acme/embedder", "native_dimensions": 1024}
_LLM_ENTRY = {"repo_id": "acme/small-llm"}


@pytest.fixture(scope="module")
def empty_config_path(tmp_path_factory: pytest.TempPathFactory) -> Path:
    path = tmp_path_factory.mktemp("config") / "empty.yaml"
    path.write_text("")
    return path


class TestLoadAppConfig:
    def test_an_empty_file_loads_the_code_defaults(
        self, empty_config_path: Path
    ) -> None:
        assert load_app_config(empty_config_path) == AppConfig()

    def test_app_config_path_selects_the_file(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        custom = tmp_path / "custom.yaml"
        custom.write_text("extraction:\n  llm_concurrency: 11\n")
        monkeypatch.setenv("APP_CONFIG_PATH", str(custom))

        assert load_app_config().extraction.llm_concurrency == 11

    def test_a_missing_file_raises_instead_of_using_the_defaults(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("APP_CONFIG_PATH", str(tmp_path / "gone.yaml"))

        with pytest.raises(FileNotFoundError, match="gone.yaml"):
            load_app_config()


class TestEnvOverrides:
    """The ``TREE_<SECTION>__<KEY>`` escape hatch."""

    @given(
        score=st.floats(0, 1),
        cap=st.integers(1, 10**9),
        enabled=st.booleans(),
        model=st.from_regex(r"\A[a-z]{4,12}/[a-z0-9.-]{1,20}\Z"),
    )
    def test_a_value_of_any_type_survives_the_trip_through_the_environment(
        self,
        empty_config_path: Path,
        score: float,
        cap: int,
        enabled: bool,
        model: str,
    ) -> None:
        overrides = {
            "TREE_QUERY__MIN_VECTOR_SCORE": str(score),
            "TREE_QUERY__FULL_GRAPH_MAX_DOCS": str(cap),
            "TREE_DREAM__ENABLED": str(enabled),
            "TREE_MODELS__LLM__MODEL": model,
        }

        with patch.dict(os.environ, overrides):
            config = load_app_config(empty_config_path)

        assert config.query.min_vector_score == score
        assert config.query.full_graph_max_docs == cap
        assert config.dream.enabled is enabled
        assert config.models.llm.model == model

    def test_a_nested_override_beats_the_yaml_and_keeps_its_siblings(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        custom = tmp_path / "chunking.yaml"
        custom.write_text(
            "memory:\n"
            "  chunking:\n"
            "    parent: {size: 900, overlap: 9}\n"
            "    child: {size: 300, overlap: 30}\n"
        )
        monkeypatch.setenv("TREE_MEMORY__CHUNKING__CHILD__SIZE", "128")

        chunking = load_app_config(custom).memory.chunking

        assert (chunking.child.size, chunking.child.overlap) == (128, 30)
        assert (chunking.parent.size, chunking.parent.overlap) == (900, 9)

    def test_a_variable_without_a_key_segment_is_not_an_override(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        custom = tmp_path / "query.yaml"
        custom.write_text("query:\n  top_k: 7\n")
        monkeypatch.setenv("TREE_QUERY", "not a section")

        assert load_app_config(custom).query.top_k == 7

    @pytest.mark.parametrize(
        ("variable", "value"),
        [
            ("TREE_MEMORY__MODE", "hybrid"),
            ("TREE_MEMORY__CLUSTERING__ENABLED", "true"),
            ("TREE_MEMORY__CLUSTERING__UMAP__N_NEIGHBORS", "1"),
            ("TREE_MEMORY__CLUSTERING__HDBSCAN__MIN_CLUSTER_SIZE", "1"),
            ("TREE_EXTRACTION__NUM_SHARDS", "0"),
            ("TREE_DATA__BATCH_SIZE", "0"),
            ("TREE_DATA__CONCURRENCY", "0"),
            ("TREE_MODELS__EMBEDDING_BATCH__MAX_INPUTS", "0"),
            ("TREE_MODELS__EMBEDDING_BATCH__MAX_TOTAL_TOKENS", "0"),
            ("TREE_MODELS__EMBEDDING_BATCH__MAX_INPUT_TOKENS", "0"),
            ("TREE_QUERY__MIN_VECTOR_SCORE", "1.5"),
            ("TREE_QUERY__TEXT_MIN_MATCH_RATIO", "1.5"),
            ("TREE_QUERY__EMBEDDING_TIMEOUT_SECONDS", "0"),
            ("TREE_QUERY__EMBEDDING_TIMEOUT_SECONDS", "inf"),
            ("TREE_QUERY__FULL_GRAPH_MAX_DOCS", "0"),
            ("TREE_QUERY__FULL_GRAPH_SHOWN_DOCS", "0"),
            ("TREE_QUERY__CLI_MAX_DOCS", "0"),
            ("TREE_MODAL__WARMUP_DEADLINE_S", "0"),
            ("TREE_MODAL__REQUEST_TIMEOUT_S", "0"),
        ],
    )
    def test_a_value_that_would_break_a_run_fails_the_load_naming_the_key(
        self,
        empty_config_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        variable: str,
        value: str,
    ) -> None:
        monkeypatch.setenv(variable, value)

        with pytest.raises(ValidationError) as excinfo:
            load_app_config(empty_config_path)

        key = tuple(variable.removeprefix("TREE_").lower().split("__"))
        assert [error["loc"] for error in excinfo.value.errors()] == [key]

    @pytest.mark.parametrize(
        ("variable", "value", "conflicting_key"),
        [
            ("TREE_MEMORY__CHUNKING__CHILD__SIZE", "1000000", "parent.size"),
            (
                "TREE_EXTRACTION__RESOLUTION__TYPE_STRICT",
                "false",
                "dedup.match_same_type_only",
            ),
        ],
    )
    def test_cross_key_checks_see_the_overridden_value(
        self,
        empty_config_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        variable: str,
        value: str,
        conflicting_key: str,
    ) -> None:
        monkeypatch.setenv(variable, value)

        with pytest.raises(ValidationError, match=re.escape(conflicting_key)):
            load_app_config(empty_config_path)


class TestChunkingLimits:
    @pytest.mark.parametrize(
        ("parent", "child"),
        [
            pytest.param(
                {"size": 400}, {"size": 300, "overlap": 300}, id="overlap-equals-size"
            ),
            pytest.param({"size": 256}, {"size": 256}, id="child-equals-parent"),
        ],
    )
    def test_levels_that_could_never_advance_are_refused(
        self, parent: dict[str, int], child: dict[str, int]
    ) -> None:
        with pytest.raises(ValidationError):
            ChunkingConfig(parent=parent, child=child)

    def test_values_just_inside_the_limits_are_accepted(self) -> None:
        chunking = ChunkingConfig(
            parent={"size": 257}, child={"size": 256, "overlap": 255}
        )

        assert chunking.child.size < chunking.parent.size


class TestModalNames:
    @pytest.mark.parametrize(
        ("repo_id", "endpoint_name"),
        [
            ("voyageai/voyage-4-nano", "tree-voyage-4-nano"),
            ("Qwen/Qwen3.5-0.8B", "tree-qwen3-5-0-8b"),
            ("Org/My_Model..v2", "tree-my-model-v2"),
        ],
    )
    def test_both_kinds_derive_the_same_names(
        self, repo_id: str, endpoint_name: str
    ) -> None:
        embedding = ModalEmbeddingModelConfig(repo_id=repo_id, native_dimensions=1024)
        llm = ModalLLMModelConfig(repo_id=repo_id)

        assert embedding.endpoint_name == llm.endpoint_name == endpoint_name
        assert embedding.app_name == llm.app_name == f"ep-{endpoint_name}"

    @given(model=st.text(alphabet="aZ9éß._-", min_size=1, max_size=70))
    def test_every_accepted_repo_id_derives_a_name_modal_takes(
        self, model: str
    ) -> None:
        """No legal character means no name; anything else fits Modal or is refused."""

        try:
            app_name = ModalLLMModelConfig(repo_id=f"acme/{model}").app_name
        except ValidationError:
            assert not re.search("[aZ9]", model) or len(model) > 55
            return

        assert re.fullmatch(r"ep-tree(-[a-z0-9]+)+", app_name)
        assert len(app_name) <= 63

    def test_the_longest_name_modal_takes_is_accepted(self) -> None:
        assert len(ModalLLMModelConfig(repo_id=f"acme/{'a' * 55}").app_name) == 63

        with pytest.raises(ValidationError, match="at most 63"):
            ModalLLMModelConfig(repo_id=f"acme/{'a' * 56}")


class TestModalCatalogEntries:
    @pytest.mark.parametrize(
        ("change", "message"),
        [
            pytest.param({"kind": "llm"}, "kind", id="kind-is-the-lists-not-yamls"),
            pytest.param({"serving": "vllm"}, "serving", id="unknown-field"),
            pytest.param({"max_tokens": 512}, "max_tokens", id="llm-only-knob"),
            pytest.param({"repo_id": "no-slash"}, "repo_id", id="repo-id-without-org"),
            pytest.param(
                {"revision": "main branch"}, "revision", id="revision-with-whitespace"
            ),
            pytest.param(
                {"revision": "main;rm -rf"}, "revision", id="revision-with-shell-syntax"
            ),
            pytest.param(
                {"extra_server_args": {"runner": "pooling"}},
                "must start with '--'",
                id="server-arg-without-dashes",
            ),
            pytest.param(
                {"extra_server_args": {"--pooler-config": '{"type": "MEAN"}'}},
                "contains whitespace",
                id="server-arg-value-with-whitespace",
            ),
        ],
    )
    def test_a_bad_embedding_entry_is_refused_naming_the_mistake(
        self, change: dict[str, Any], message: str
    ) -> None:
        with pytest.raises(ValidationError, match=message):
            ModalEmbeddingModelConfig(**{**_EMBEDDING_ENTRY, **change})

    @pytest.mark.parametrize(
        ("change", "message"),
        [
            ({"native_dimensions": 1024}, "native_dimensions"),
            ({"n_gpus": 0}, "n_gpus"),
            ({"max_tokens": 0}, "max_tokens"),
            ({"chat_template_kwargs": {"": False}}, "chat_template_kwargs"),
        ],
    )
    def test_a_bad_llm_entry_is_refused_naming_the_mistake(
        self, change: dict[str, Any], message: str
    ) -> None:
        with pytest.raises(ValidationError, match=message):
            ModalLLMModelConfig(**{**_LLM_ENTRY, **change})

    @pytest.mark.parametrize(
        "flag",
        ["--port", "--is-embedding", "--tp", "--tp-size", "--tensor-parallel-size"],
    )
    def test_flags_the_deploy_builder_owns_are_refused(self, flag: str) -> None:
        with pytest.raises(ValidationError, match="owned by the deploy builder"):
            ModalLLMModelConfig(**_LLM_ENTRY, extra_server_args={flag: "2"})

    @pytest.mark.parametrize(
        "revision", ["refs/pr/3", "v1.2.0", "97b0c614be4d77ee51c0cef4e5f07c00f9eb65b3"]
    )
    def test_every_shape_of_hub_revision_is_accepted(self, revision: str) -> None:
        entry = ModalLLMModelConfig(**_LLM_ENTRY, revision=revision)

        assert entry.revision == revision

    @pytest.mark.parametrize(
        ("other_repo_id", "message"),
        [
            (_EMBEDDING_ENTRY["repo_id"], "duplicate repo_id"),
            ("other-org/embedder", "both derive the Modal app name"),
        ],
    )
    @pytest.mark.parametrize("same_list", [True, False])
    def test_two_entries_never_share_an_id_or_an_app(
        self, other_repo_id: str, message: str, same_list: bool
    ) -> None:
        other = {"repo_id": other_repo_id}
        catalog = (
            {
                "embedding_models": [
                    _EMBEDDING_ENTRY,
                    {**_EMBEDDING_ENTRY, **other},
                ]
            }
            if same_list
            else {"embedding_models": [_EMBEDDING_ENTRY], "llm_models": [other]}
        )

        with pytest.raises(ValidationError, match=message):
            ModalConfig(**catalog)


class TestChatTemplateKwargs:
    """The knob is POSTed inside a JSON object, so only JSON values may pass."""

    @given(
        kwargs=st.dictionaries(
            st.from_regex(r"\A[a-z_]{1,10}\Z"),
            st.recursive(
                st.none()
                | st.booleans()
                | st.integers()
                | st.floats(allow_nan=False, allow_infinity=False)
                | st.text(max_size=10),
                lambda children: (
                    st.lists(children, max_size=3)
                    | st.dictionaries(st.text(max_size=5), children, max_size=3)
                ),
                max_leaves=6,
            ),
            max_size=4,
        )
    )
    def test_every_json_value_is_stored_unchanged(self, kwargs: dict[str, Any]) -> None:
        entry = ModalLLMModelConfig(**_LLM_ENTRY, chat_template_kwargs=kwargs)

        assert entry.chat_template_kwargs == kwargs

    @pytest.mark.parametrize(
        ("value", "offending_key"),
        [
            pytest.param(
                yaml.safe_load("cutoff: 2026-01-01"), "cutoff", id="unquoted-yaml-date"
            ),
            pytest.param(
                {"limits": {"cutoff": datetime.date(2026, 1, 1)}}, "limits", id="nested"
            ),
            pytest.param({"temperature": float("nan")}, "temperature", id="nan"),
            pytest.param({"temperature": float("inf")}, "temperature", id="infinity"),
        ],
    )
    def test_a_value_that_is_not_json_is_refused_naming_its_top_level_key(
        self, value: dict[str, object], offending_key: str
    ) -> None:
        with pytest.raises(ValidationError, match=f"'{offending_key}' is not JSON"):
            ModalLLMModelConfig(**_LLM_ENTRY, chat_template_kwargs=value)
