"""
On-demand Bing web search via Bright Data's SERP API.

Sanity-check companion to the ``search_web`` MCP tool. Calls the same
``tree.data.web.web_serp.search`` client directly — no MongoDB, no extraction.
With ``--ingest`` it also submits ONE data-only ``offline-pipeline`` run that
stores the selected pages for the current-session user (override with
``--user-id`` / ``--user-identifier``). That needs Mongo and the served workflows
(``make memory-serve-workflows``).

Usage:
    uv run python scripts/search_web.py --query "knowledge graphs"
    uv run python scripts/search_web.py --query "Prefect 3" --num-results 5
    uv run python scripts/search_web.py --query "datenschutz" --country de --language de-DE
    uv run python scripts/search_web.py --query "agent tool use" --ingest --ingest-top-k 3
    uv run python scripts/search_web.py --query "x" --ingest --ingest-urls "https://a,https://b"
"""

from __future__ import annotations

import asyncio
import json
import logging

import click
import httpx
from beanie import PydanticObjectId

from tree.cli import connect_and_resolve_user, user_options
from tree.data.web.web_serp import search as web_search
from tree.data.web.web_unlocker import (
    BrightDataConfigurationError,
    BrightDataRequestError,
)
from tree.logging import init_logger
from tree.offline import trigger_url_batch_ingest

init_logger()
logger = logging.getLogger(__name__)


def _parse_ingest_urls(raw: str | None) -> list[str] | None:
    """Parse the ``--ingest-urls`` comma-separated value. Returns None if unset."""

    if raw is None:
        return None
    return [item.strip() for item in raw.split(",") if item.strip()]


async def _run(
    query: str,
    num_results: int,
    country: str | None,
    language: str | None,
    ingest: bool,
    ingest_top_k: int | None,
    ingest_urls: list[str] | None,
    user_id: str | None,
    user_identifier: str | None,
) -> int:
    """Run the SERP query and (optionally) submit the ingest run.

    Returns the desired CLI exit code.
    """

    # Validate ingest flag combinations BEFORE making the SERP call.
    if not ingest and (ingest_top_k is not None or ingest_urls is not None):
        logger.error("Invalid input: --ingest-urls/--ingest-top-k requires --ingest")
        return 1

    if ingest and ingest_urls is not None and len(ingest_urls) == 0:
        logger.error("Invalid input: --ingest-urls is empty")
        return 1

    if ingest_top_k is not None and ingest_top_k < 1:
        logger.error(
            "Invalid input: --ingest-top-k must be >= 1 (got %d); omit it to ingest "
            "all SERP results",
            ingest_top_k,
        )
        return 1

    resolved_user_id: PydanticObjectId | None = None
    if ingest:
        try:
            resolved_user_id = await connect_and_resolve_user(user_id, user_identifier)
        except ValueError as exc:
            logger.error("Could not resolve the target user: %s", exc)
            return 1

    try:
        results = await web_search(
            query,
            num_results=num_results,
            country=country,
            language=language,
        )
    except ValueError as exc:
        logger.error("Invalid input: %s", exc)
        return 1
    except BrightDataConfigurationError as exc:
        logger.error("Configuration error: %s", exc)
        return 1
    except BrightDataRequestError as exc:
        logger.error("SERP request failed: %s", exc)
        return 1
    except httpx.TimeoutException as exc:
        logger.error("SERP request timed out: %s", str(exc) or type(exc).__name__)
        return 1
    except httpx.ConnectError as exc:
        logger.error("SERP request could not connect: %s", exc)
        return 1

    if not results:
        logger.info("No results for query=%r", query)
    else:
        logger.info("Got %d result(s) for query=%r:", len(results), query)
        for r in results:
            logger.info("[%d] %s — %s", r.rank, r.title, r.url)

    payload: dict[str, object] = {
        "query": query,
        "results": [r.model_dump() for r in results],
    }

    if resolved_user_id is not None:
        payload["ingest"] = await _maybe_ingest(
            results, ingest_top_k, ingest_urls, resolved_user_id
        )

    logger.info("%s", json.dumps(payload, indent=2))
    return 0


async def _maybe_ingest(
    results: list,
    ingest_top_k: int | None,
    ingest_urls: list[str] | None,
    user_id: PydanticObjectId,
) -> dict[str, object]:
    """Pick URLs and fire-and-forget the batch ingest run.

    Search succeeded by the time we get here — never let an ingestion failure
    flip the CLI's exit code.
    """

    if ingest_urls is not None:
        selected: list[str] = list(ingest_urls)
    elif ingest_top_k is not None:
        selected = [r.url for r in results[:ingest_top_k]]
    else:
        selected = [r.url for r in results]

    if not selected:
        logger.info("No URLs to ingest.")
        return {
            "triggered": False,
            "urls": [],
            "detail": "no urls to ingest",
        }

    try:
        trigger = await trigger_url_batch_ingest(selected, user_id)
    except Exception as exc:  # noqa: BLE001 — best-effort.
        logger.error("Failed to submit the web ingest run: %r", exc)
        return {
            "triggered": False,
            "urls": selected,
            "error": str(exc) or type(exc).__name__,
        }

    logger.info(
        "Submitted the web ingest run: flow_run_id=%s urls=%d",
        trigger["flow_run_id"],
        len(selected),
    )
    return {
        "triggered": True,
        "urls": selected,
        "flow_run_id": trigger["flow_run_id"],
        "tracking_url": trigger["tracking_url"],
    }


@click.command()
@user_options
@click.option(
    "--query",
    "-q",
    required=True,
    help="Search query.",
)
@click.option(
    "--num-results",
    "-n",
    type=int,
    default=10,
    show_default=True,
    help="Maximum number of organic results to return.",
)
@click.option(
    "--country",
    "-c",
    default=None,
    help="Optional 2-letter ISO country code for geo-targeting (e.g. 'us').",
)
@click.option(
    "--language",
    "-l",
    default=None,
    help="Optional language, mapped to Bing's setLang (e.g. 'en' or 'en-US').",
)
@click.option(
    "--ingest",
    is_flag=True,
    default=False,
    help="Submit one offline-pipeline run that stores the selected pages (fire-and-forget).",
)
@click.option(
    "--ingest-top-k",
    type=int,
    default=None,
    help="When --ingest is set, ingest only the first K SERP URLs.",
)
@click.option(
    "--ingest-urls",
    default=None,
    help=(
        "When --ingest is set, ingest exactly these URLs (comma-separated). "
        "Overrides --ingest-top-k."
    ),
)
def main(
    query: str,
    num_results: int,
    country: str | None,
    language: str | None,
    ingest: bool,
    ingest_top_k: int | None,
    ingest_urls: str | None,
    user_id: str | None,
    user_identifier: str | None,
) -> None:
    """Run a Bing search via Bright Data's SERP API and print results."""

    parsed_ingest_urls = _parse_ingest_urls(ingest_urls)

    exit_code = asyncio.run(
        _run(
            query,
            num_results,
            country,
            language,
            ingest,
            ingest_top_k,
            parsed_ingest_urls,
            user_id,
            user_identifier,
        )
    )
    if exit_code != 0:
        raise SystemExit(exit_code)


if __name__ == "__main__":
    main()
