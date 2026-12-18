"""
Shared glue for the entry-point scripts (``apps/memory/scripts/``).

The scripts are extremely light CLI shims over the pipeline modules
(:mod:`tree.online` / :mod:`tree.offline` / the always-registered core
deployments); everything they share lives here so each script is just Click
options + one dispatch call:

* the common ``--mode`` / ``--user-id`` / ``--user-identifier`` Click options,
* tenant resolution (Mongo init + :func:`tree.entities.sessions.resolve_user_id`),
* warning about ``TREE_…`` config overrides set in the dispatching shell, which
  the flow (running elsewhere) never sees,
* streaming a flow run's logs while blocking until it is final (runs execute
  on a worker, so their logs live in Prefect — mirroring them here surfaces
  errors in the operator's terminal instead of only the Prefect UI),
* building a typed :data:`OnlineSource` from a CLI ``--source`` token.

CLI-layer semantics apply throughout: failures ``sys.exit(1)`` rather than
raise, because every caller is a terminal entry point.
"""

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

if TYPE_CHECKING:  # Type-only: keeps this CLI glue free of the pipeline imports.
    from tree.online import IngestReceipt

logger = logging.getLogger(__name__)

POLL_INTERVAL_SECONDS = 2

MODE_OFFLINE = "offline"
MODE_ONLINE = "online"


def mode_option(fn: Callable[..., Any]) -> Callable[..., Any]:
    """The shared ``--mode offline|online`` switch (default ``offline``)."""

    return click.option(
        "--mode",
        type=click.Choice([MODE_OFFLINE, MODE_ONLINE]),
        default=MODE_OFFLINE,
        show_default=True,
        help="offline = config-driven batch; online = ONE realtime source/document.",
    )(fn)


def user_options(fn: Callable[..., Any]) -> Callable[..., Any]:
    """The shared tenant-override options (#020); Makefile wires the env vars."""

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
    """Warn that ``prefixes``-matching env overrides set HERE never reach the flow.

    ``dispatch_*_pipeline`` forwards no environment: the flow reads YAML +
    ``TREE_<SECTION>__<KEY>`` overrides through ``_live_app_config()`` inside
    the process that RUNS it (``make memory-serve-workflows`` locally, the
    deployment's environment on Prefect Managed). So
    ``TREE_MEMORY__CLUSTERING__HDBSCAN__MIN_CLUSTER_SIZE=5 make
    memory-run-clustering-pipeline`` is a silent no-op, and the operator's next
    run behaves exactly like the last one with no hint why. A hint, never a
    gate: the run still dispatches.

    Every dispatcher cares about 2-3 sections, so this takes them all at once
    and answers with ONE line naming every matching variable — six repeated
    call pairs collapsed into one call each. Note the prefixes end in the
    DOUBLE underscore of ``TREE_<SECTION>__<KEY>``: ``TREE_MODAL_DRY_RUN``, the
    deploy CLI's own rail, is deliberately not a match.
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
    """Init Mongo and resolve the target tenant — the first step of every script."""

    await init_mongodb(
        settings.mongo.mongo_uri.get_secret_value(),
        settings.mongo.mongo_initdb_database,
    )
    return await resolve_user_id(user_id, user_identifier)


def build_online_source(source: str, title: str | None) -> OnlineSource:
    """URL → ``UrlSource``; anything else → ``FileSource`` (CLI-boundary detect).

    Files are READ HERE, at the edge where they exist — the pipeline only
    carries the text payload (``FileSource.content``); ``path`` is identity.
    A relative path is resolved against the repo root, then the cwd (see
    :func:`resolve_source_path`), because ``make memory-*`` runs this from
    ``apps/memory/``: ``SOURCE="data/notes/x.md"`` typed at the repo root
    still finds the file. The result is absolute, so the dedup key
    (source_uri) is stable regardless of the CLI's working directory.

    ``title`` applies only to files (a URL's title comes from the fetched page).
    """

    scheme = urlparse(source).scheme.lower()
    if scheme in {"http", "https"}:
        return UrlSource(uri=source)
    path = str(resolve_source_path(source).resolve())
    return FileSource(path=path, content=read_file(path), title=title)


_ENGINE_FINAL_STATE_PREFIX = "Finished in state "
_EXCEPTION_PREFIX = re.compile(r"^(?:Flow run encountered an exception: )?(?:\w+: )?")


def _failure_detail(state_message: str | None, streamed: list[str]) -> str:
    """The run's error for the verdict line — once, never a third copy.

    The state message (e.g. the offline pipeline's partial-ingest summary)
    usually already reached the terminal inside the engine's
    ``Encountered exception during execution: …`` line; then point at it
    instead of repeating it. A run that died before logging anything (a crash,
    a cancellation) still gets the full message here.
    """

    if not state_message:
        return "no message"
    # "Flow run encountered an exception: PartialIngestError: <text>" while the
    # engine logs "…: PartialIngestError('<text>')" — compare on <text>'s head.
    head = _EXCEPTION_PREFIX.sub("", state_message)[:80]
    if head and any(head in message for message in streamed):
        return "see the error above"
    return state_message


async def wait_for_flow_run(flow_run_id: str) -> None:
    """Stream a flow run's logs and block until it is final; exit 1 on failure."""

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
                # The engine's own "Finished in state …" line repeats the
                # run's error verbatim; the verdict line below replaces it.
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
    """Block on a ``dispatch_*_pipeline`` result — waiting stays a CLI concern.

    Every dispatcher but the online one answers a plain
    ``{"status", "flow_run_id"}`` dict; ``dispatch_online_pipeline`` answers an
    :class:`~tree.online.IngestReceipt`, whose ``flow_run_id`` is ``None`` when
    the source was ALREADY ingested (a submit-time duplicate dispatches
    nothing). That is the one branch: print which Document already holds it and
    return, since there is no run to poll. Otherwise log the submitted run and
    stream it to completion.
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
