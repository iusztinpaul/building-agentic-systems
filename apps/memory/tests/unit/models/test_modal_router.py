"""Unit tests for the text readers of :mod:`tree.models.modal_router`.

The routing decision itself is tested through the driver, in
``tests/unit/scripts/test_modal_model_script.py``. ``fixtures/real_*.txt`` are
captured outputs of the live ``modal`` CLI.
"""

import logging
from pathlib import Path
from typing import Any

import httpx
import pytest
from hypothesis import given
from hypothesis import strategies as st

from tree.models.modal_router import (
    classify_endpoint_refusal,
    hf_base_models,
    parse_endpoint_catalog,
)

_FIXTURES = Path(__file__).resolve().parent / "fixtures"
_NOT_IN_CATALOG = (_FIXTURES / "real_not_in_catalog_boxed.txt").read_text("utf-8")
_NOT_SERVABLE = (_FIXTURES / "real_not_servable_boxed.txt").read_text("utf-8")

_NOT_IN_CATALOG_WRAPPED = """
╭────────────────────────── Error ─────────────────────────╮
│ 'acme/model' is not available for dedicated              │
│ Endpoints.                                               │
╰──────────────────────────────────────────────────────────╯
"""
_NOT_SERVABLE_WRAPPED = """
╭────────────────────────── Error ─────────────────────────╮
│ The custom model is not a servable checkpoint of base    │
│ model 'acme/base': hidden_size does not match            │
╰──────────────────────────────────────────────────────────╯
"""

_HEADER = "Models available for dedicated Endpoints:"
_REPO_IDS = st.from_regex(r"[A-Za-z0-9._-]+/[A-Za-z0-9._-]+", fullmatch=True)


@pytest.mark.parametrize(
    ("output", "verdict"),
    [
        (_NOT_IN_CATALOG, "not_in_catalog"),
        (_NOT_IN_CATALOG_WRAPPED, "not_in_catalog"),
        (_NOT_SERVABLE, "not_servable"),
        (_NOT_SERVABLE_WRAPPED, "not_servable"),
        ("Token missing. Could not authenticate client.", "other"),
        ("Error: quota exceeded for GPU A10 in this workspace", "other"),
        ("", "other"),
    ],
    ids=[
        "real-not-in-catalog",
        "wrapped-not-in-catalog",
        "real-not-servable",
        "wrapped-not-servable",
        "auth",
        "quota",
        "empty",
    ],
)
def test_only_the_two_ineligible_refusals_are_verdicts(
    output: str, verdict: str
) -> None:
    """``other`` aborts the deploy, the two verdicts may fall back to an App."""

    assert classify_endpoint_refusal(output) == verdict


class TestParseEndpointCatalog:
    def test_reads_every_bullet_of_the_real_output(self) -> None:
        ids = parse_endpoint_catalog(_NOT_IN_CATALOG)

        assert len(ids) == _NOT_IN_CATALOG.count("│ - ")
        assert "Qwen/Qwen3-Embedding-0.6B" in ids
        assert "Qwen/Qwen3-Embedding-4B" not in ids, "the refused model"

    @given(
        ids=st.lists(_REPO_IDS),
        line=st.sampled_from(["- {}", "  * {}", "│ • {}   │", "- [green]{}[/green]"]),
    )
    def test_lists_the_ids_under_the_header_in_order(
        self, ids: list[str], line: str
    ) -> None:
        output = "\n".join(
            ["- before/header", f"[bold]{_HEADER}[/bold]", *map(line.format, ids)]
        )

        assert parse_endpoint_catalog(output) == ids

    @pytest.mark.parametrize(
        "output",
        [
            "",
            "Models available:\n- acme/model",
            f"{_HEADER}\n- not a repo id\n-\n- a/b/c",
        ],
        ids=["empty", "other-header", "unparsable-lines"],
    )
    def test_an_unreadable_list_is_empty(self, output: str) -> None:
        assert parse_endpoint_catalog(output) == []


def _card(base_model: Any = None, relation: str | None = None) -> dict[str, Any]:
    return {"cardData": {"base_model": base_model, "base_model_relation": relation}}


class TestHfBaseModels:
    """``hub`` answers the Hugging Face API in process."""

    @pytest.mark.parametrize(
        ("card", "bases"),
        [
            (_card("acme/base"), ["acme/base"]),
            (_card(["acme/base", "acme/other"]), ["acme/base"]),
            (_card("acme/base", "finetune"), ["acme/base"]),
            (_card(), []),
            (_card("acme/base", "adapter"), []),
            (_card("acme/base", "merge"), []),
            (_card("acme/base", "quantized"), []),
        ],
        ids=["string", "list", "finetune", "none", "adapter", "merge", "quantized"],
    )
    def test_reads_the_fine_tuned_base_of_a_card(
        self, hub: Any, card: dict[str, Any], bases: list[str]
    ) -> None:
        """Modal serves custom weights of the base's own architecture only."""

        hub.cards = {"acme/model": card, "acme/base": _card()}

        assert hf_base_models("acme/model") == bases

    def test_the_walk_stops_after_two_hops(self, hub: Any) -> None:
        hub.cards = {
            "acme/third": _card("acme/second"),
            "acme/second": _card("acme/first"),
            "acme/first": _card("acme/zeroth"),
        }

        assert hf_base_models("acme/third") == ["acme/second", "acme/first"]
        assert len(hub.requests) == 2

    @pytest.mark.parametrize(
        ("attribute", "value"),
        [
            ("status", {"acme/model": 404}),
            ("error", httpx.ConnectTimeout("timed out")),
            ("body", b"<html>not json</html>"),
        ],
        ids=["http", "timeout", "not-json"],
    )
    def test_an_unreadable_hub_is_no_lineage(
        self, hub: Any, attribute: str, value: Any
    ) -> None:
        """Losing the custom-weights attempt must not fail the deploy."""

        setattr(hub, attribute, value)

        assert hf_base_models("acme/model") == []

    def test_the_token_travels_as_a_bearer_and_is_never_logged(
        self, hub: Any, caplog: pytest.LogCaptureFixture
    ) -> None:
        hub.cards = {"acme/model": _card()}

        with caplog.at_level(logging.DEBUG):
            hf_base_models("acme/model", "hf_secret123")
            hf_base_models("acme/model")

        with_token, without_token = hub.requests
        assert with_token.headers["Authorization"] == "Bearer hf_secret123"
        assert "Authorization" not in without_token.headers
        assert "hf_secret123" not in caplog.text
