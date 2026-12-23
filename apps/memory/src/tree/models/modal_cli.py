"""The one place that runs the ``modal`` CLI, with the checks around it.

The checks stop a deploy from overwriting an endpoint that this project did
not create. Some Modal plans have no rollback.
"""

import json
import logging
import os
import subprocess
import time
from collections.abc import Callable
from typing import Literal

from tree.config.app_config import MODAL_NAME_PREFIX, ModalModelConfig
from tree.models import modal_warmup
from tree.models.exceptions import ModelError
from tree.models.modal_catalog import redact_argv

logger = logging.getLogger(__name__)

ExistingKind = Literal["none", "endpoint", "app"]

DeployTarget = Literal["endpoint", "app"]

ModalAction = Literal["deploy", "stop"]

ModalResult = subprocess.CompletedProcess[str]

DRY_RUN_ENV = "TREE_MODAL_DRY_RUN"

_ENDPOINT_NAME_PREFIX = f"{MODAL_NAME_PREFIX}-"
_APP_NAME_PREFIX = f"ep-{MODAL_NAME_PREFIX}-"

_DEAD_APP_STATES = frozenset({"stopped", "stopping..."})

_KIND_LABELS: dict[ExistingKind, str] = {
    "endpoint": "Dedicated endpoint",
    "app": "app",
}
_KIND_ARTICLES: dict[ExistingKind, str] = {"endpoint": "a", "app": "an"}

PROVISIONING_DEADLINE_S = 1800.0

_MODAL_NOT_INSTALLED = (
    "The `modal` CLI is not installed. Install the modal extra: "
    "uv --directory apps/memory sync --extra modal"
)


class ModalGuardError(ModelError):
    """A deploy that the existence guard refused.

    The driver exits with code 3 for it. ``FORCE=yes`` overrides this error
    and no other ``ModelError``. ``reason`` is the short cause that a forced
    deploy logs as a warning.
    """

    def __init__(self, message: str, *, reason: str = "") -> None:
        super().__init__(message)
        self.reason = reason


def is_dry_run(flag: bool = False) -> bool:
    """Return whether the flag or the env var asks for a dry run.

    A fake ``modal`` on ``PATH`` is not a safe substitute. ``make`` runs
    ``uv run``, which puts the real CLI in ``.venv/bin`` first.
    """

    return flag or os.environ.get(DRY_RUN_ENV, "") not in ("", "0")


def run_modal(
    argv: list[str],
    *,
    dry_run: bool = False,
    capture_output: bool = False,
    env: dict[str, str] | None = None,
) -> ModalResult | None:
    """Run one ``modal`` command, or log it and return ``None`` in a dry run.

    ``check=False`` and the ``ModelError`` for a missing CLI keep the argv out
    of tracebacks, because the argv can hold the Hugging Face token.
    """

    redacted = " ".join(redact_argv(argv))
    if is_dry_run(dry_run):
        logger.info("DRY RUN — would run: %s", redacted)
        return None

    logger.info("Running: %s", redacted)
    try:
        return subprocess.run(  # noqa: S603
            argv,
            check=False,
            capture_output=capture_output,
            text=True,
            env=env,
        )
    except FileNotFoundError as exc:
        raise ModelError(_MODAL_NOT_INSTALLED) from exc


def assert_owned_name(name: str, action: ModalAction) -> None:
    """Refuse to touch a Modal name that this project did not create.

    The name prefix is the ownership mark. Modal names a Dedicated endpoint
    that an operator creates by hand ``ep-<model slug>``, so without the prefix
    a deploy could overwrite one. ``FORCE`` does not override this check.
    """

    if name.startswith(_ENDPOINT_NAME_PREFIX) or name.startswith(_APP_NAME_PREFIX):
        return

    raise ModelError(
        f"Refusing to {action} {name!r}: it lacks the "
        f"{_ENDPOINT_NAME_PREFIX!r} prefix, so this project did not create it."
    )


def existing_kind(entry: ModalModelConfig) -> ExistingKind:
    """Return what is live on Modal under ``entry``'s names.

    ``modal app list`` hides the app behind a **Dedicated endpoint**, so the
    endpoint list is read too. ``modal endpoint list`` hides stopped
    endpoints, which a deploy can replace safely. A ``provisioning`` endpoint
    counts as live, and so does an app in any state that is not stopped. The
    app name is in the ``description`` key.

    Raises:
        ModalGuardError: A list could not be read, so an overwrite cannot be
            ruled out.
    """

    endpoints = _list_rows(entry, ["modal", "endpoint", "list", "--json"], "endpoints")
    if any(row.get("name") == entry.endpoint_name for row in endpoints):
        return "endpoint"

    apps = _list_rows(entry, ["modal", "app", "list", "--json"], "apps")
    for row in apps:
        if row.get("description") == entry.app_name:
            if row.get("state") not in _DEAD_APP_STATES:
                return "app"
    return "none"


def endpoint_status(entry: ModalModelConfig) -> str | None:
    """Return the status of ``entry``'s endpoint.

    ``None`` means that there is nothing to wait for. An unreadable list also
    returns ``None``, with a warning, because the smoke test that follows gives
    the verdict.
    """

    rows, detail = _read_rows(["modal", "endpoint", "list", "--json"])
    if detail:
        logger.warning(
            "could not read the endpoint list (%s) — not waiting for provisioning",
            detail,
        )
        return None

    for row in rows:
        if row.get("name") == entry.endpoint_name:
            status = row.get("status")
            return status if isinstance(status, str) else None
    return None


def wait_until_live(
    entry: ModalModelConfig,
    *,
    deadline_s: float = PROVISIONING_DEADLINE_S,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
) -> None:
    """Wait until the endpoint is no longer ``provisioning``.

    ``modal endpoint create`` returns in seconds, but the endpoint takes
    minutes to go live. The default deadline is about three times the slowest
    create measured, which took 565 s.

    The function blocks, so call it outside an event loop.

    Raises:
        ModelError: The endpoint is still ``provisioning`` at the deadline.
    """

    start = clock()
    interval = modal_warmup.INITIAL_INTERVAL_S
    waited = False

    while (status := endpoint_status(entry)) == "provisioning":
        elapsed = clock() - start
        if elapsed >= deadline_s:
            raise ModelError(
                f"{entry.endpoint_name} is still provisioning after "
                f"{deadline_s:.0f}s — check `modal endpoint list` and the "
                "Modal dashboard"
            )
        logger.info(
            "Provisioning: %s is not live yet — %.0fs/%.0fs",
            entry.endpoint_name,
            elapsed,
            deadline_s,
        )
        sleep(interval)
        interval = min(
            interval * modal_warmup.BACKOFF_FACTOR, modal_warmup.MAX_INTERVAL_S
        )
        waited = True

    if status is not None and status != "live":
        logger.warning("%s has status %r — not waiting", entry.endpoint_name, status)
    elif waited and status == "live":
        logger.info("Live: %s after %.0fs", entry.endpoint_name, clock() - start)


def guard_deploy(
    entry: ModalModelConfig,
    target: DeployTarget,
    force: bool,
    *,
    path: str,
    kind: ExistingKind | None = None,
) -> None:
    """Refuse a deploy that would overwrite something live.

    The only live thing a deploy may write over is an app, and only with
    another app deploy. That is a normal update.

    Args:
        path: The route name to quote in the error message.
        kind: The result of :func:`read_existing_kind`, if the caller has it.
            ``None`` reads it from Modal.

    Raises:
        ModalGuardError: The deploy was refused, or a list could not be read.
            ``force`` turns both into a warning.
    """

    if kind is None:
        kind = read_existing_kind(entry, force)

    if kind == "none" or (target == "app" and kind == "app"):
        return

    name = entry.endpoint_name if kind == "endpoint" else entry.app_name
    if force:
        logger.warning(
            "FORCE=yes: deploying over the existing %s %r.", _KIND_LABELS[kind], name
        )
        return

    raise ModalGuardError(
        f"Refusing to deploy {entry.repo_id} via {path}: {name!r} already "
        f"exists on Modal as {_KIND_ARTICLES[kind]} {_KIND_LABELS[kind]}. Stop "
        f"it first (make memory-deploy-model-stop MODEL={entry.repo_id}) or "
        "pass FORCE=yes to deploy over it."
    )


def read_existing_kind(entry: ModalModelConfig, force: bool) -> ExistingKind:
    """Return :func:`existing_kind`.

    A failed read gives ``"none"`` if ``force`` is set.
    """

    try:
        return existing_kind(entry)
    except ModalGuardError as exc:
        if not force:
            raise
        logger.warning("FORCE=yes: %s — deploying anyway.", exc.reason)
        return "none"


def _read_rows(argv: list[str]) -> tuple[list[dict], str]:
    """Return the rows of a ``modal ... list --json`` call, or why there are none.

    The reason is empty on success.
    """

    result = run_modal(argv, capture_output=True)
    if result is None:
        return [], "dry run"
    if result.returncode != 0:
        return [], f"exit {result.returncode}"

    try:
        rows = json.loads(result.stdout or "")
    except ValueError:
        return [], "invalid JSON"
    if isinstance(rows, list) and all(isinstance(row, dict) for row in rows):
        return rows, ""
    return [], "invalid JSON"


def _list_rows(entry: ModalModelConfig, argv: list[str], noun: str) -> list[dict]:
    rows, detail = _read_rows(argv)
    if not detail:
        return rows

    reason = f"could not list Modal {noun} ({detail})"
    raise ModalGuardError(
        f"Refusing to deploy {entry.repo_id}: {reason}, so an overwrite cannot "
        "be ruled out. Pass FORCE=yes to skip the check.",
        reason=reason,
    )
