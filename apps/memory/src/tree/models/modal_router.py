"""Choose the **Serving path** of a **Modal catalog** model at deploy time.

Modal has no API that says whether it can serve a model. The answer is only
in the refusal text of ``modal endpoint create``, so the router tries the
create and reads the text.
"""

import logging
import os
import re
from pathlib import Path
from typing import Literal

import httpx

from tree.config.app_config import ModalModelConfig, ModelKind
from tree.models.exceptions import ModelError
from tree.models.modal_catalog import (
    HF_TOKEN_HINT,
    app_script,
    hf_token_args,
    looks_gated,
    modal_cli_command,
    redact_argv,
    redact_text,
)
from tree.models.modal_cli import (
    ExistingKind,
    ModalResult,
    assert_owned_name,
    guard_deploy,
    is_dry_run,
    read_existing_kind,
    run_modal,
)

logger = logging.getLogger(__name__)

EndpointVerdict = Literal["not_in_catalog", "not_servable", "other"]

ServingOverride = Literal["", "endpoint", "app"]

_OVERRIDES: tuple[str, ...] = ("endpoint", "app")

_NOT_IN_CATALOG_MARKER = "is not available for dedicated Endpoints"
_NOT_SERVABLE_MARKER = "is not a servable checkpoint of base model"

_CATALOG_HEADER = "Models available for dedicated Endpoints:"

_BORDER_CHARS = "│┃|╭╮╰╯─━┌┐└┘┏┓┗┛"
_BORDER_RE = re.compile(f"[{re.escape(_BORDER_CHARS)}]")
_MARKUP_RE = re.compile(r"\[/?[a-zA-Z][^\]]*\]")
_BULLETS = ("-", "*", "•", "–", "—")

_REPO_ID_RE = re.compile(r"^[\w.-]+/[\w.-]+$")

_HF_API = "https://huggingface.co/api/models/{repo_id}"

_HF_TIMEOUT_S = 10.0

_HF_MAX_HOPS = 2

_SKIPPED_RELATIONS = frozenset({"adapter", "merge", "quantized"})

_APP_LABELS: dict[ModelKind, str] = {"embedding": "vLLM App", "llm": "SGLang App"}

_VERDICT_PHRASES: dict[EndpointVerdict, str] = {
    "not_servable": "not a servable checkpoint",
    "not_in_catalog": "not in the catalog either",
    "other": "refused",
}

_MODEL_ENV = "MODAL_MODEL"

_DRY_RUN_SKIPPED_CHECK = (
    "DRY RUN — skipped the Modal existence check (no modal process is started)."
)

_PROVISIONING_NOTICE = (
    "Endpoint %s is provisioning — Modal returns before it is live (minutes). "
    "make memory-deploy-model-test MODEL=%s waits for it."
)

_DRY_RUN_UNDECIDED = (
    'DRY RUN — routing is undecided without Modal: on "not available for '
    'dedicated Endpoints" the next command would be: %s'
)


def classify_endpoint_refusal(output: str) -> EndpointVerdict:
    """Classify the output of a failed ``modal endpoint create``.

    ``other`` covers every unknown text, such as an auth, quota or network
    failure. It aborts the deploy, because it does not prove that Modal cannot
    serve the model.
    """

    flattened = _flatten(output)
    if _NOT_IN_CATALOG_MARKER in flattened:
        return "not_in_catalog"
    if _NOT_SERVABLE_MARKER in flattened:
        return "not_servable"
    return "other"


def parse_endpoint_catalog(output: str) -> list[str]:
    """Return the repo ids that Modal lists as available for dedicated endpoints.

    An output that does not parse gives ``[]``. The router then skips the
    custom-weights attempt and deploys the App.
    """

    ids: list[str] = []
    seen_header = False
    for raw in output.splitlines():
        line = _strip_decoration(raw)
        if not seen_header:
            seen_header = _CATALOG_HEADER in line
            continue
        if not line.startswith(_BULLETS):
            continue
        candidate = line[1:].strip()
        if _REPO_ID_RE.match(candidate):
            ids.append(candidate)
    return ids


def hf_base_models(repo_id: str, token: str = "") -> list[str]:
    """Return the fine-tune ancestors of ``repo_id`` on the Hub, nearest first.

    Any failure gives ``[]`` and a warning, because the custom-weights attempt
    is optional.
    """

    headers = {"Authorization": f"Bearer {token}"} if token else {}
    bases: list[str] = []
    repo = repo_id
    with httpx.Client(timeout=_HF_TIMEOUT_S, headers=headers) as client:
        for _ in range(_HF_MAX_HOPS):
            try:
                response = client.get(_HF_API.format(repo_id=repo))
                response.raise_for_status()
                base = _card_base_model(response.json())
            except Exception as exc:  # noqa: BLE001
                logger.warning(
                    "Could not read the Hugging Face lineage of %s (%s) — "
                    "skipping the custom-weights attempt.",
                    repo,
                    _failure_reason(exc),
                )
                return []
            if base is None:
                break
            bases.append(base)
            repo = base
    return bases


def run_deploy(
    entry: ModalModelConfig,
    *,
    serving: str = "",
    force: bool = False,
    dry_run: bool = False,
    token: str = "",
) -> int:
    """Deploy ``entry`` and return the exit code for the driver.

    The router tries a **Dedicated endpoint** first. If Modal does not list the
    model, it tries the model as custom weights on a listed fine-tune ancestor.
    If Modal finds the model ineligible, it deploys the App. Any other failure
    aborts.

    A model that is live as an App is redeployed as an App. Stop it first to
    route it again. ``serving="endpoint"`` never falls back to the App.

    Args:
        serving: ``"endpoint"`` or ``"app"`` pins the path for this command.
            ``""`` lets the router choose.

    Raises:
        ModelError: ``serving`` is unknown, a name lacks the project prefix, or
            the App script is missing.
        ModalGuardError: The existence guard refused the deploy.
    """

    route = _validate_override(serving)

    assert_owned_name(entry.endpoint_name, "deploy")
    assert_owned_name(entry.app_name, "deploy")

    if is_dry_run(dry_run):
        return _dry_run_deploy(entry, route)

    kind = read_existing_kind(entry, force)

    if route == "app":
        return _deploy_app(
            entry,
            reason="SERVING=app",
            target=f"{_APP_LABELS[entry.kind]} (no endpoint attempt)",
            force=force,
            kind=kind,
        )
    if kind == "app" and route == "":
        return _deploy_app(
            entry,
            reason=f"{entry.app_name!r} is already live as an App",
            target=f"redeploying the {_APP_LABELS[entry.kind]} "
            "(stop it first to re-route)",
            force=force,
            kind=kind,
        )

    if route == "endpoint":
        _log_route(
            entry, "SERVING=endpoint", "Dedicated endpoint only (no App fallback)"
        )

    guard_deploy(entry, "endpoint", force, path="endpoint", kind=kind)

    argv = modal_cli_command("deploy", entry, "endpoint")
    result = run_modal(argv, capture_output=True, env=_deploy_env(entry))
    output = _log_modal_output(result, token)

    if result.returncode == 0:
        if not route:
            _log_route(
                entry, "Modal accepted it", f"Dedicated endpoint {entry.endpoint_name}"
            )
        logger.info(_PROVISIONING_NOTICE, entry.endpoint_name, entry.repo_id)
        return 0

    verdict = classify_endpoint_refusal(output)
    reason = "Modal refused the weights (not a servable checkpoint)"

    if verdict == "not_in_catalog":
        reason = "not in Modal's endpoint catalog, no catalog base"
        base = _catalog_base(entry, output, token)
        if base is not None:
            argv = modal_cli_command(
                "deploy", entry, "endpoint", base_model=base
            ) + hf_token_args(base, token)
            result = run_modal(argv, capture_output=True, env=_deploy_env(entry))
            output = _log_modal_output(result, token)

            if result.returncode == 0:
                if not route:
                    _log_route(
                        entry,
                        f"not in Modal's endpoint catalog, fine-tune of {base}",
                        f"Dedicated endpoint {entry.endpoint_name} (custom weights)",
                    )
                logger.info(_PROVISIONING_NOTICE, entry.endpoint_name, entry.repo_id)
                return 0

            verdict = classify_endpoint_refusal(output)
            reason = (
                f"not in Modal's endpoint catalog, {base} refused the weights "
                f"({_VERDICT_PHRASES[verdict]})"
            )

    if verdict == "other" or route == "endpoint":
        return _abort(entry, argv, result, token, output)

    return _deploy_app(
        entry,
        reason=reason,
        target=_APP_LABELS[entry.kind],
        force=force,
        kind=kind,
    )


def run_stop(
    entry: ModalModelConfig,
    *,
    serving: str = "",
    dry_run: bool = False,
    token: str = "",
) -> int:
    """Stop ``entry`` and return the exit code for the driver.

    Nothing records the **Serving path**, so the endpoint stop runs first and
    its failure leads to the App stop.
    """

    route = _validate_override(serving)

    assert_owned_name(entry.endpoint_name, "stop")
    assert_owned_name(entry.app_name, "stop")

    endpoint_argv = modal_cli_command("stop", entry, "endpoint")
    app_argv = modal_cli_command("stop", entry, "app")

    if is_dry_run(dry_run):
        if route != "app":
            run_modal(endpoint_argv, dry_run=True)
        if route != "endpoint":
            run_modal(app_argv, dry_run=True)
        return 0

    if route == "app":
        return _stop_with(app_argv, entry)

    result = run_modal(endpoint_argv, capture_output=True, env=_deploy_env(entry))
    output = _log_modal_output(result, token)
    if result.returncode == 0:
        return 0
    if route == "endpoint":
        return _report_failure(endpoint_argv, result)

    logger.info(
        "Not a Dedicated endpoint (%s) — stopping the App instead.",
        _first_line(output),
    )
    return _stop_with(app_argv, entry)


def hint_if_gated(repo_id: str, token: str, text: str) -> None:
    if not token and looks_gated(text):
        logger.warning(HF_TOKEN_HINT.format(repo_id=repo_id))


def _validate_override(serving: str) -> ServingOverride:
    if not serving:
        return ""
    if serving not in _OVERRIDES:
        raise ModelError(
            f"Unknown Serving path {serving!r}. Use one of: {', '.join(_OVERRIDES)}."
        )
    return serving  # type: ignore[return-value]


def _dry_run_deploy(entry: ModalModelConfig, route: ServingOverride) -> int:
    """Log the commands that a deploy could run.

    A dry run cannot ask Modal, so it does not know the route.
    """

    if route == "app":
        run_modal(modal_cli_command("deploy", entry, "app"), dry_run=True)
    else:
        run_modal(modal_cli_command("deploy", entry, "endpoint"), dry_run=True)
        if route == "":
            logger.info(
                _DRY_RUN_UNDECIDED, " ".join(modal_cli_command("deploy", entry, "app"))
            )
    logger.info(_DRY_RUN_SKIPPED_CHECK)
    return 0


def _catalog_base(entry: ModalModelConfig, output: str, token: str) -> str | None:
    """Return the nearest Hub ancestor of ``entry`` that Modal lists in ``output``."""

    catalog = parse_endpoint_catalog(output)
    if not catalog:
        return None
    return next((b for b in hf_base_models(entry.repo_id, token) if b in catalog), None)


def _deploy_app(
    entry: ModalModelConfig,
    *,
    reason: str,
    target: str,
    force: bool,
    kind: ExistingKind,
) -> int:
    """Deploy the App for the entry's kind.

    The output is not captured, so the image build streams to the terminal.
    """

    script = app_script(entry.kind)
    if not Path(script).exists():
        raise ModelError(
            f"Deploying {entry.repo_id} needs the App script {script}, which "
            "does not exist."
        )

    guard_deploy(entry, "app", force, path="app", kind=kind)
    _log_route(entry, reason, target)

    argv = modal_cli_command("deploy", entry, "app")
    result = run_modal(argv, env=_deploy_env(entry))
    return 0 if result is None else _report_failure(argv, result)


def _abort(
    entry: ModalModelConfig,
    argv: list[str],
    result: ModalResult,
    token: str,
    output: str,
) -> int:
    code = _report_failure(argv, result)
    hint_if_gated(entry.repo_id, token, output)
    return code


def _report_failure(argv: list[str], result: ModalResult) -> int:
    """Log a failed ``modal`` command and return its exit code.

    ``shlex.join`` would quote the ``***`` that marks a redacted token, so the
    argv is joined with spaces.
    """

    if result.returncode != 0:
        logger.error(
            "modal command failed (exit %d): %s",
            result.returncode,
            " ".join(redact_argv(argv)),
        )
    return result.returncode


def _stop_with(argv: list[str], entry: ModalModelConfig) -> int:
    result = run_modal(argv, env=_deploy_env(entry))
    return 0 if result is None else _report_failure(argv, result)


def _log_route(entry: ModalModelConfig, reason: str, target: str) -> None:
    """Log the routing decision.

    This line is the only record of why a model is on its **Serving path**.
    """

    logger.info("Routing %s: %s → %s", entry.repo_id, reason, target)


def _log_modal_output(result: ModalResult, token: str) -> str:
    """Log the captured ``modal`` output, redacted, and return it.

    The streams are joined with a newline. Without it, the last word of stdout
    could run into stderr and hide the text that the router matches.
    """

    streams = [stream for stream in (result.stdout, result.stderr) if stream]
    text = redact_text("\n".join(streams), token)
    for line in text.splitlines():
        if line.strip():
            logger.info("modal: %s", line)
    return text


def _deploy_env(entry: ModalModelConfig) -> dict[str, str]:
    """Return the environment for a ``modal`` command.

    The App deploy scripts read ``MODAL_MODEL`` to find their catalog entry.
    """

    return {**os.environ, _MODEL_ENV: entry.repo_id}


def _card_base_model(card: object) -> str | None:
    """Return the base model that a Hub card names.

    ``base_model`` is a string on some cards and a list on others. Adapters,
    merges and quantized models are skipped, because Modal's custom weights need
    a checkpoint of the same architecture.
    """

    if not isinstance(card, dict):
        return None
    data = card.get("cardData")
    if not isinstance(data, dict):
        return None
    if str(data.get("base_model_relation") or "").lower() in _SKIPPED_RELATIONS:
        return None

    base = data.get("base_model")
    if isinstance(base, list):
        base = next((item for item in base if isinstance(item, str)), None)
    if isinstance(base, str) and _REPO_ID_RE.match(base.strip()):
        return base.strip()
    return None


def _failure_reason(exc: Exception) -> str:
    """Describe ``exc`` without its message, which could hold a credential."""

    if isinstance(exc, httpx.HTTPStatusError):
        return f"HTTP {exc.response.status_code}"
    return type(exc).__name__


def _flatten(text: str) -> str:
    """Return ``text`` on one line, without Rich borders and markup.

    Modal wraps its refusals in a box, so a line break can split the sentence
    that the router matches.
    """

    return " ".join(_BORDER_RE.sub(" ", _MARKUP_RE.sub(" ", text)).split())


def _strip_decoration(line: str) -> str:
    return _BORDER_RE.sub(" ", _MARKUP_RE.sub(" ", line)).strip()


def _first_line(text: str) -> str:
    for line in text.splitlines():
        stripped = _strip_decoration(line)
        if stripped:
            return stripped
    return "no output"
