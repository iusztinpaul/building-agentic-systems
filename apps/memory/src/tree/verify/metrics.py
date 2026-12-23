"""Cost (read back from Opik) and latency gates for a verify run.

Cost sits on the LEAF model spans — Gemini via Opik's genai integration, Voyage as
a manual ``total_cost`` from the YAML price map — not on the flow root span that
carries ``metadata.pipeline``, so it is grouped by ``model`` / ``provider``.
Opik writes asynchronously, so the read-back polls until the span count settles.
"""

import asyncio
import logging
from datetime import datetime
from statistics import median
from typing import Any

from tree.config.app_config import app_config
from tree.config.settings import settings
from tree.verify.types import Checks, CostLine, Metrics, Status

logger = logging.getLogger(__name__)

_SETTLE_POLLS = 3
_SETTLE_INTERVAL_S = 10
_MAX_WAIT_S = 90
_MAX_SPANS = 100_000


def fallback_cost(model: str | None, usage: dict[str, Any]) -> float | None:
    """Price a span Opik left without a cost from the YAML LLM price map.

    Output tokens are the total minus the prompt, so thinking tokens bill as
    output. ``None`` when the model has no YAML price either.
    """

    if model is None:
        return None
    prompt = int(usage.get("prompt_tokens") or 0)
    total = int(usage.get("total_tokens") or 0)
    output = max(total - prompt, int(usage.get("completion_tokens") or 0))
    return app_config.observability.llm_cost_for(model, prompt, output)


def aggregate_costs(spans: list[Any]) -> list[CostLine]:
    """Sum cost and tokens per ``(model, provider)``; costly first.

    Opik's ``total_estimated_cost`` always wins. A span without one falls back
    to the YAML LLM price map, and its line is marked ``yaml_priced``.
    """

    lines: dict[tuple[str, str | None], CostLine] = {}
    for span in spans:
        model = getattr(span, "model", None)
        cost = getattr(span, "total_estimated_cost", None)
        usage = getattr(span, "usage", None) or {}
        if model is None and not cost:
            continue
        key = (model or "(unknown)", getattr(span, "provider", None))
        line = lines.setdefault(key, CostLine(model=key[0], provider=key[1]))
        if not cost:
            cost = fallback_cost(model, usage)
            line.yaml_priced = line.yaml_priced or cost is not None
        line.usd += float(cost or 0.0)
        line.tokens += int(usage.get("total_tokens") or 0)
        line.spans += 1
    return sorted(lines.values(), key=lambda line: (-line.usd, line.model))


def _search_spans(since: datetime) -> list[Any]:
    import opik

    client = opik.Opik(
        project_name=app_config.verify.opik_project,
        workspace=settings.opik_workspace or None,
        api_key=settings.opik_api_key.get_secret_value(),
    )
    stamp = since.strftime("%Y-%m-%dT%H:%M:%SZ")
    return client.search_spans(
        project_name=app_config.verify.opik_project,
        filter_string=f'start_time >= "{stamp}"',
        max_results=_MAX_SPANS,
        truncate=True,
    )


async def read_cost(metrics: Metrics, since: datetime) -> None:
    """Fill ``metrics.cost_*`` from Opik; a missing key or API error is a note, not a crash."""

    if not settings.opik_api_key.get_secret_value():
        metrics.cost_note = "OPIK_API_KEY not set — cost not measured"
        return
    loop = asyncio.get_running_loop()
    deadline = loop.time() + _MAX_WAIT_S
    previous, stable = -1, 0
    spans: list[Any] = []
    try:
        while loop.time() < deadline:
            spans = await asyncio.to_thread(_search_spans, since)
            stable = stable + 1 if len(spans) == previous else 0
            previous = len(spans)
            if stable >= _SETTLE_POLLS - 1:
                break
            await asyncio.sleep(_SETTLE_INTERVAL_S)
        else:
            metrics.cost_note = "span count still growing — cost may be incomplete"
    except Exception as exc:  # noqa: BLE001
        metrics.cost_note = f"Opik read-back failed: {_short_error(exc)}"
        return
    metrics.cost_lines = aggregate_costs(spans)
    metrics.cost_usd = sum(line.usd for line in metrics.cost_lines)
    logger.info("Opik: %d spans since %s, $%.4f", len(spans), since, metrics.cost_usd)


def _short_error(exc: Exception) -> str:
    """An API error as ``<status> <message>``, without its header dump."""

    status = getattr(exc, "status_code", None)
    body = getattr(exc, "body", None)
    if status is None:
        return f"{type(exc).__name__}: {str(exc)[:200]}"
    message = body.get("message") if isinstance(body, dict) else body
    return f"HTTP {status} {str(message)[:200]}"


def gate_metrics(metrics: Metrics, checks: Checks) -> None:
    """Cost ceiling (fail) and soft latency budgets (warn) from ``verify:``."""

    cfg = app_config.verify
    if metrics.cost_usd is None:
        checks.add("cost measured", Status.WARN, metrics.cost_note or "no cost data")
    else:
        checks.expect(
            "cost measured",
            metrics.cost_note is None,
            metrics.cost_note or f"${metrics.cost_usd:.4f}",
            warn=True,
        )
        if cfg.cost_ceiling_usd is not None:
            checks.expect(
                "cost under ceiling",
                metrics.cost_usd <= cfg.cost_ceiling_usd,
                f"${metrics.cost_usd:.4f} vs ceiling ${cfg.cost_ceiling_usd:.4f}",
            )
        unpriced = sorted(line.model for line in metrics.cost_lines if line.unpriced)
        from_yaml = sorted(
            line.model for line in metrics.cost_lines if line.yaml_priced
        )
        checks.expect(
            "every model priced",
            not unpriced,
            f"{', '.join(unpriced)} cost $0, so the total and the ceiling leave "
            "them out. Add an LLM's price to observability.llm_price_per_1m_tokens, "
            "a Voyage model's to observability.embedding_price_per_1m_tokens"
            if unpriced
            else f"{len(metrics.cost_lines)} model(s)"
            + (f"; YAML price for {', '.join(from_yaml)}" if from_yaml else ""),
            warn=True,
        )
    for phase, seconds in metrics.phase_latency_s.items():
        budget = cfg.latency_budgets_s.get(phase)
        if budget is not None:
            checks.expect(
                f"{phase} latency",
                seconds <= budget,
                f"{seconds:.0f}s vs budget {budget:.0f}s",
                warn=True,
            )
    if metrics.online_ingest_s is not None:
        budget = cfg.latency_budgets_s.get("online_ingest")
        if budget is not None:
            checks.expect(
                "online ingest latency",
                metrics.online_ingest_s <= budget,
                f"{metrics.online_ingest_s:.0f}s vs budget {budget:.0f}s",
                warn=True,
            )
    if metrics.query_median_ms and cfg.query_p50_budget_ms is not None:
        worst = max(metrics.query_median_ms.values())
        checks.expect(
            "query latency",
            worst <= cfg.query_p50_budget_ms,
            f"slowest median {worst:.0f}ms vs budget {cfg.query_p50_budget_ms:.0f}ms",
            warn=True,
        )


def median_ms(samples_s: list[float]) -> float:
    return median(samples_s) * 1000
