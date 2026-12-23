"""Opik observability for cost tracking and retrieval threads.

Every call site goes through this module instead of ``opik``. The helpers log
telemetry errors and never raise. Without an ``OPIK_API_KEY`` they do nothing.

Prefect runs each flow in a subprocess, and Opik's context does not cross
processes. So the helpers configure Opik on first use in each process, and a
flow passes :func:`get_distributed_trace_headers` to its tasks and deployment
runs to keep one trace.
"""

import contextlib
import functools
import logging
import os
from collections.abc import Awaitable, Callable, Iterator
from typing import Any, TypeVar

import opik
from opik import opik_context

from tree.config.settings import settings

logger = logging.getLogger(__name__)


def _tracking_disabled() -> bool:
    """Return whether ``OPIK_TRACK_DISABLE`` is set.

    ``opik.track`` honours the variable but ``opik.start_as_current_span`` does
    not, so the helpers of this module check it themselves.
    """

    return os.environ.get("OPIK_TRACK_DISABLE", "").strip().lower() in (
        "1",
        "true",
        "yes",
        "on",
    )


def pipeline_metadata(pipeline: str, **extra: Any) -> dict[str, Any]:
    """Build the span metadata that names the exact pipeline.

    The pipeline tags are coarser. For example, extraction and indexing share the
    ``memory-pipeline`` tag.
    """

    return {"pipeline": pipeline, **extra}


_CONFIGURED: bool = False

track = opik.track

_R = TypeVar("_R")

__all__ = [
    "configure_opik",
    "flush_opik",
    "get_distributed_trace_headers",
    "is_opik_configured",
    "pipeline_metadata",
    "record_embedding_usage",
    "span",
    "track",
    "tracked_span",
    "track_genai_client",
    "update_current_span",
    "update_current_trace",
    "opik_context",
]


def configure_opik() -> None:
    """Configure the Opik SDK once per process.

    A flow calls it at entry, before any model factory, so that the model clients
    are wrapped.
    """

    global _CONFIGURED
    if _CONFIGURED:
        return

    if _tracking_disabled():
        logger.info(
            "OPIK_TRACK_DISABLE is set — Opik observability disabled (no traces)."
        )
        _CONFIGURED = True
        return

    api_key = settings.opik_api_key.get_secret_value()
    if not api_key:
        logger.debug(
            "OPIK_API_KEY is not set — Opik observability disabled. "
            "Set OPIK_API_KEY to enable cost tracking and retrieval threads."
        )
        _CONFIGURED = True
        return

    try:
        opik.configure(
            api_key=api_key,
            workspace=settings.opik_workspace or None,
            use_local=False,
            force=True,
            automatic_approvals=True,
            project_name=settings.opik_project_name,
        )
        logger.info(
            "Opik configured successfully (project=%s).", settings.opik_project_name
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning(
            "Couldn't configure Opik (check OPIK_API_KEY / OPIK_* env vars): %s", exc
        )
    finally:
        _CONFIGURED = True


def _ensure_configured() -> None:
    if not _CONFIGURED:
        configure_opik()


def is_opik_configured() -> bool:
    if _tracking_disabled():
        return False
    return bool(settings.opik_api_key.get_secret_value())


if not is_opik_configured():
    opik.set_tracing_active(False)


def track_genai_client(client: Any) -> Any:
    """Wrap a google-genai ``Client`` so that Opik records its token usage and cost."""

    _ensure_configured()
    if not is_opik_configured():
        return client

    try:
        from opik.integrations.genai import track_genai

        return track_genai(client)
    except Exception as exc:  # noqa: BLE001
        logger.warning("Couldn't wrap genai client with Opik tracking: %s", exc)
        return client


def get_distributed_trace_headers() -> dict[str, str] | None:
    """Return the headers of the current trace, or ``None`` without one.

    The dict is JSON-serializable, so it can be a Prefect parameter.
    """

    _ensure_configured()
    if not is_opik_configured():
        return None
    try:
        headers = opik_context.get_distributed_trace_headers()
    except Exception as exc:  # noqa: BLE001
        logger.debug("Opik get_distributed_trace_headers no-op: %s", exc)
        return None
    return dict(headers) if headers else None


@contextlib.contextmanager
def span(
    name: str,
    *,
    type: str = "general",
    tags: list[str] | None = None,
    trace_headers: dict[str, str] | None = None,
    **kwargs: Any,
) -> Iterator[None]:
    """Open an Opik span, attached to the trace of ``trace_headers`` when given.

    ``create_duplicate_root_span=False`` stops the SDK from adding a copy of the
    root span as its child.
    """

    _ensure_configured()
    if not is_opik_configured():
        yield
        return

    span_kwargs: dict[str, Any] = {
        "type": type,
        "create_duplicate_root_span": False,
        **kwargs,
    }
    if tags is not None:
        span_kwargs["tags"] = tags
    if trace_headers is not None:
        span_kwargs["opik_distributed_trace_headers"] = trace_headers

    try:
        cm = opik.start_as_current_span(name, **span_kwargs)
    except Exception as exc:  # noqa: BLE001
        logger.debug("Opik start_as_current_span no-op: %s", exc)
        yield
        return

    try:
        with cm:
            yield
    except Exception:
        raise


def tracked_span(
    name: str,
    *,
    type: str = "general",
    tags: list[str] | None = None,
) -> Callable[[Callable[..., Awaitable[_R]]], Callable[..., Awaitable[_R]]]:
    """Decorate an async function so that its body runs inside a :func:`span`.

    The decorated function must accept an ``opik_trace_headers`` keyword argument.
    The span joins that trace.
    """

    def decorator(
        func: Callable[..., Awaitable[_R]],
    ) -> Callable[..., Awaitable[_R]]:
        @functools.wraps(func)
        async def wrapper(*args: Any, **kwargs: Any) -> _R:
            headers = kwargs.get("opik_trace_headers")
            with span(name, type=type, tags=tags, trace_headers=headers):
                return await func(*args, **kwargs)

        return wrapper

    return decorator


def update_current_span(**kwargs: Any) -> None:
    try:
        opik_context.update_current_span(**kwargs)
    except Exception as exc:  # noqa: BLE001
        logger.debug("Opik update_current_span no-op: %s", exc)


def update_current_trace(**kwargs: Any) -> None:
    try:
        opik_context.update_current_trace(**kwargs)
    except Exception as exc:  # noqa: BLE001
        logger.debug("Opik update_current_trace no-op: %s", exc)


def record_embedding_usage(
    *,
    provider: str,
    model: str,
    total_tokens: int | None,
    total_cost: float,
) -> None:
    """Record the usage and cost of an embedding call on the current Opik span.

    ``total_cost`` is in USD. It is 0 for self-hosted providers.
    """

    _ensure_configured()
    span_kwargs: dict[str, Any] = {
        "provider": provider,
        "model": model,
        "total_cost": total_cost,
    }
    if total_tokens is not None:
        span_kwargs["usage"] = {
            "prompt_tokens": total_tokens,
            "completion_tokens": 0,
            "total_tokens": total_tokens,
        }
    update_current_span(**span_kwargs)


def flush_opik() -> None:
    """Send the batched Opik traces.

    Call it on shutdown and at the end of each flow. Otherwise the last batch is
    lost.
    """

    if not is_opik_configured():
        return

    try:
        opik.flush_tracker()
    except Exception as exc:  # noqa: BLE001
        logger.warning("Opik flush failed: %s", exc)
