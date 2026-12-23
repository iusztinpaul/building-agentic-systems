"""Shared glue for the entry-point scripts in ``apps/memory/scripts/``."""

import asyncio
import logging
import os
import re
import sys
from collections.abc import Callable
from typing import TYPE_CHECKING, Any
from urllib.parse import urlparse

import click
from beanie import PydanticObjectId
from prefect.client.orchestration import get_client
from prefect.client.schemas.filters import LogFilter, LogFilterFlowRunId
from prefect.utilities.urls import url_for

from tree.config.settings import settings
from tree.config.sources import resolve_source_path
from tree.data.file.file import read_file
from tree.data.online_pipeline import FileSource, OnlineSource, UrlSource
from tree.db import init_mongodb
from tree.entities.sessions import resolve_user_id

if TYPE_CHECKING:
    from tree.online import IngestReceipt

logger = logging.getLogger(__name__)

POLL_INTERVAL_SECONDS = 2

MODE_OFFLINE = "offline"
MODE_ONLINE = "online"


def mode_option(fn: Callable[..., Any]) -> Callable[..., Any]:
    return click.option(
        "--mode",
        type=click.Choice([MODE_OFFLINE, MODE_ONLINE]),
        default=MODE_OFFLINE,
        show_default=True,
        help="offline = config-driven batch; online = ONE realtime source/document.",
    )(fn)


def user_options(fn: Callable[..., Any]) -> Callable[..., Any]:
    fn = click.option(
        "--user-identifier",
        default=None,
        help=(
            "Override the target tenant by stable handle (e.g. email). Defaults to "
            "the current-session user; also reads the ``USER_IDENTIFIER`` env var."
        ),
    )(fn)
    return click.option(
        "--user-id",
        default=None,
        help=(
            "Override the target tenant by Mongo ObjectId. Defaults to the "
            "current-session user; also reads the ``USER_ID`` env var."
        ),
    )(fn)


def warn_ignored_config_overrides(*prefixes: str) -> None:
    """Warn that the ``TREE_...`` overrides set in this shell do not reach the flow.

    The flow reads its config in the process that runs it, so an override set here
    would otherwise be ignored without a hint. The run is still dispatched.

    End every prefix with the double underscore of ``TREE_<SECTION>__<KEY>``.
    Otherwise ``TREE_MODAL_DRY_RUN``, a flag of the deploy CLI, matches too.
    """

    names = sorted(name for name in os.environ if name.startswith(prefixes))
    if not names:
        return
    logger.warning(
        "%s set in THIS shell, but the flow reads its config where it RUNS — "
        "the shell running `make memory-serve-workflows` locally, the "
        "deployment's environment on Prefect Managed. Dispatch forwards no "
        "environment, so the override is IGNORED for this run.",
        ", ".join(names),
    )


async def connect_and_resolve_user(
    user_id: str | None, user_identifier: str | None
) -> PydanticObjectId:
    await init_mongodb(
        settings.mongo.mongo_uri.get_secret_value(),
        settings.mongo.mongo_initdb_database,
    )
    return await resolve_user_id(user_id, user_identifier)


def build_online_source(source: str, title: str | None) -> OnlineSource:
    """Build a ``UrlSource`` from an http(s) URL and a ``FileSource`` from a path.

    The file is read here because the worker that runs the flow may not have it.
    Its path is made absolute so that the dedup key does not depend on the working
    directory. ``title`` applies only to files, because the title of a URL comes
    from the fetched page.
    """

    scheme = urlparse(source).scheme.lower()
    if scheme in {"http", "https"}:
        return UrlSource(uri=source)
    path = str(resolve_source_path(source).resolve())
    return FileSource(path=path, content=read_file(path), title=title)


_ENGINE_FINAL_STATE_PREFIX = "Finished in state "
_EXCEPTION_PREFIX = re.compile(r"^(?:Flow run encountered an exception: )?(?:\w+: )?")


def _failure_detail(state_message: str | None, streamed: list[str]) -> str:
    """Return the error of a run, or a pointer to it when it was already streamed.

    The state message holds ``PartialIngestError: <text>`` and the engine logs
    ``PartialIngestError('<text>')``, so only the head of ``<text>`` is compared.
    """

    if not state_message:
        return "no message"
    head = _EXCEPTION_PREFIX.sub("", state_message)[:80]
    if head and any(head in message for message in streamed):
        return "see the error above"
    return state_message


async def wait_for_flow_run(flow_run_id: str) -> None:
    """Stream a flow run's logs until it is final, and exit 1 on failure.

    The engine's "Finished in state" line is skipped, because it repeats the error
    that the last line reports.
    """

    async with get_client() as client:
        logger.info("Track at: %s", url_for("flow-run", obj_id=flow_run_id))

        log_filter = LogFilter(flow_run_id=LogFilterFlowRunId(any_=[flow_run_id]))
        log_offset = 0
        streamed: list[str] = []

        while True:
            logs = await client.read_logs(
                log_filter=log_filter, offset=log_offset, limit=100
            )
            for log in logs:
                log_offset += 1
                if log.message.startswith(_ENGINE_FINAL_STATE_PREFIX):
                    continue
                streamed.append(log.message)
                logger.info(
                    "%s | %s | %s",
                    f"{log.timestamp:%Y-%m-%d %H:%M:%S}",
                    f"{logging.getLevelName(log.level):7s}",
                    log.message,
                )

            run = await client.read_flow_run(flow_run_id)
            if run.state and run.state.is_final():
                if run.state.is_completed():
                    logger.info("Done. Flow completed successfully.")
                else:
                    logger.error(
                        "Flow finished with state: %s — %s",
                        run.state.name,
                        _failure_detail(run.state.message, streamed),
                    )
                    sys.exit(1)
                break
            await asyncio.sleep(POLL_INTERVAL_SECONDS)


async def wait_for_dispatch(result: "dict[str, Any] | IngestReceipt") -> None:
    """Block until a dispatched run is final.

    A result without a ``flow_run_id`` is a duplicate, so there is no run to wait
    for.
    """

    payload = result if isinstance(result, dict) else result.model_dump()

    if payload.get("flow_run_id") is None:
        logger.info(
            "Already ingested: %s (document %s)",
            payload["source_uri"],
            payload["document_id"],
        )
        return

    logger.info(
        "Submitted flow run %s (%s); waiting for it...",
        payload["flow_run_id"],
        payload["status"],
    )
    await wait_for_flow_run(payload["flow_run_id"])
