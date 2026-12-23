"""CLI that deploys, tests and stops one **Modal catalog** model.

Only an ``ExtractionError`` can mean a gated download. A plain ``ModelError``
is a configuration error, such as a wrong **Proxy token**, whose 401 would
look like a gated download.
"""

import asyncio
import logging
from collections.abc import Callable

import click

from tree.config.app_config import ModalModelConfig
from tree.config.settings import settings
from tree.logging import init_logger
from tree.models.exceptions import ExtractionError, ModelError
from tree.models.modal_catalog import get_catalog_entry
from tree.models.modal_cli import ModalGuardError, wait_until_live
from tree.models.modal_router import hint_if_gated, run_deploy, run_stop
from tree.models.modal_server import chat_smoke_test, smoke_test

init_logger()
logger = logging.getLogger(__name__)

model_option = click.option(
    "--model",
    required=True,
    help="Modal catalog repo_id, e.g. Qwen/Qwen3-Embedding-0.6B.",
)
serving_option = click.option(
    "--serving",
    default="",
    help="Escape hatch: pin the Serving path for THIS command — endpoint|app. "
    "Unset (the default) lets the router ask Modal.",
)
dry_run_option = click.option(
    "--dry-run",
    is_flag=True,
    default=False,
    help="Log the modal command(s) and exit 0 — no modal process is started.",
)


@click.group()
def main() -> None:
    """Deploy, test or stop one Modal catalog model.

    Exit codes: 0 for success or a dry run, 1 for a failed smoke test, 2 for a
    usage or configuration error, 3 for a guard refusal. Any other code comes
    from the modal CLI.
    """


@main.command()
@model_option
@serving_option
@click.option(
    "--force",
    is_flag=True,
    default=False,
    help="Deploy even when the name is already live on Modal (the tree- "
    "ownership check is never overridden).",
)
@dry_run_option
def deploy(model: str, serving: str, force: bool, dry_run: bool) -> None:
    """Serve MODEL on Modal, letting the router pick the Serving path."""

    _exit_with(
        lambda: run_deploy(
            get_catalog_entry(model),
            serving=serving,
            force=force,
            dry_run=dry_run,
            token=settings.hf_token.get_secret_value(),
        )
    )


@main.command()
@model_option
@serving_option
@dry_run_option
def stop(model: str, serving: str, dry_run: bool) -> None:
    """Stop MODEL on Modal, whether it runs as a Dedicated endpoint or an App."""

    _exit_with(
        lambda: run_stop(
            get_catalog_entry(model),
            serving=serving,
            dry_run=dry_run,
            token=settings.hf_token.get_secret_value(),
        )
    )


@main.command("test")
@model_option
def test_command(model: str) -> None:
    """Smoke-test the served MODEL with proxy-token auth.

    An embedding model must return vectors and a ranking. An LLM must return one
    JSON completion. The command first waits for a Dedicated endpoint that is
    still provisioning.
    """

    entry = _entry_or_exit(model)
    test = smoke_test if entry.kind == "embedding" else chat_smoke_test

    try:
        wait_until_live(entry)
        asyncio.run(test(model))
    except ExtractionError as exc:
        logger.error("%s", exc)
        hint_if_gated(model, settings.hf_token.get_secret_value(), str(exc))
        raise SystemExit(1) from exc
    except ModelError as exc:
        logger.error("%s", exc)
        raise SystemExit(1) from exc


def _exit_with(command: Callable[[], int]) -> None:
    try:
        code = command()
    except ModalGuardError as exc:
        logger.error("%s", exc)
        raise SystemExit(3) from exc
    except ModelError as exc:
        logger.error("%s", exc)
        raise SystemExit(2) from exc

    if code:
        raise SystemExit(code)


def _entry_or_exit(model: str) -> ModalModelConfig:
    try:
        return get_catalog_entry(model)
    except ModelError as exc:
        logger.error("%s", exc)
        raise SystemExit(2) from exc


if __name__ == "__main__":
    main()
