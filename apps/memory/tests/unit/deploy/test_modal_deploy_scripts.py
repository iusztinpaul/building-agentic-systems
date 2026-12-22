"""The two Modal App scripts serve behind auth and never leak the HF token.

Each script runs for real against a fake Modal SDK, so nothing reaches Modal.
"""

import logging
import runpy
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest
from pydantic import SecretStr

from tree.config.app_config import app_config
from tree.models import modal_catalog

_DEPLOY_DIR = Path(__file__).resolve().parents[3] / "deploy"
_TOKEN = "hf_sentinel_token"


def _unchanged(decorated: Any) -> Any:
    return decorated


@pytest.fixture
def modal_sdk(mocker) -> MagicMock:
    sdk = MagicMock()
    sdk.enter.return_value = sdk.exit.return_value = _unchanged
    sdk.App.return_value.server.return_value = _unchanged
    mocker.patch.dict(sys.modules, {"modal": sdk})
    return sdk


@pytest.fixture
def run_script(mocker, monkeypatch: pytest.MonkeyPatch) -> Callable[[str], dict]:
    """Run a script as ``modal deploy`` does on the operator's machine."""

    mocker.patch("logging.basicConfig")
    mocker.patch.object(modal_catalog.settings, "hf_token", SecretStr(_TOKEN))
    models = {
        "modal_vllm_embedding.py": app_config.modal.embedding_models,
        "modal_sglang_llm.py": app_config.modal.llm_models,
    }

    def _run(script: str) -> dict:
        monkeypatch.setenv("MODAL_MODEL", models[script][0].repo_id)
        return runpy.run_path(str(_DEPLOY_DIR / script))

    return _run


_SCRIPTS = pytest.mark.parametrize(
    "script", ["modal_vllm_embedding.py", "modal_sglang_llm.py"]
)


@_SCRIPTS
def test_the_server_refuses_unauthenticated_requests(
    modal_sdk: MagicMock, run_script: Callable[[str], dict], script: str
) -> None:
    run_script(script)

    server = modal_sdk.App.return_value.server
    server.assert_called_once()
    assert server.call_args.kwargs["unauthenticated"] is False


@pytest.mark.parametrize(
    ("script", "spec_env"),
    [
        ("modal_vllm_embedding.py", modal_catalog.EMBEDDING_DEPLOY_SPEC_ENV),
        ("modal_sglang_llm.py", modal_catalog.LLM_DEPLOY_SPEC_ENV),
    ],
)
@pytest.mark.usefixtures("modal_sdk")
def test_the_container_reads_the_spec_from_where_the_catalog_puts_it(
    run_script: Callable[[str], dict], script: str, spec_env: str
) -> None:
    assert run_script(script)["DEPLOY_SPEC_ENV"] == spec_env


@_SCRIPTS
def test_the_hf_token_travels_only_as_a_secret(
    mocker,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    capfd: pytest.CaptureFixture[str],
    modal_sdk: MagicMock,
    run_script: Callable[[str], dict],
    script: str,
) -> None:
    """Image layers are inspectable and container output lands in the app logs."""

    mocker.patch.dict(
        sys.modules,
        {
            "autoinference_utils": MagicMock(),
            "autoinference_utils.endpoint": MagicMock(),
        },
    )
    namespace = run_script(script)
    monkeypatch.setenv("HF_TOKEN", _TOKEN)
    with caplog.at_level(logging.DEBUG):
        namespace["Server"]().start()

    modal_sdk.Secret.from_dict.assert_called_once_with({"HF_TOKEN": _TOKEN})
    secrets = modal_sdk.App.return_value.server.call_args.kwargs["secrets"]
    assert secrets == [modal_sdk.Secret.from_dict.return_value]
    assert modal_sdk.Image.mock_calls
    assert _TOKEN not in str(modal_sdk.Image.mock_calls)
    assert "HF_TOKEN" in caplog.text
    assert _TOKEN not in caplog.text + "".join(capfd.readouterr())
