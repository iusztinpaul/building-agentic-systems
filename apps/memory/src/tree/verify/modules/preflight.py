"""``preflight`` — refuse to start on a stack the verifier must not (or cannot) touch."""

from typing import Any

from tree.config.app_config import app_config
from tree.config.settings import settings
from tree.config.sources import SourceEntry
from tree.verify.types import Checks


async def run_preflight(
    checks: Checks, client: Any, *, env_target: str, corpus: list[SourceEntry]
) -> None:
    """Local target, isolated DB, Mongo + replica set + mongot up, keys present.

    A failure here aborts the run before anything is started or written.
    """

    cfg = app_config.verify
    checks.expect(
        "local target",
        env_target != "prod" and settings.mongo.mongo_scheme != "mongodb+srv",
        f"env target {env_target!r}, {settings.mongo.redacted_target()} — the "
        "verifier writes, so it never runs against production",
    )
    checks.expect(
        "isolated database",
        settings.mongo.mongo_initdb_database == cfg.database,
        f"settings database {settings.mongo.mongo_initdb_database!r}, "
        f"expected {cfg.database!r}",
    )
    if checks.failed:
        return

    try:
        hello = await client.admin.command("hello")
    except Exception as exc:  # noqa: BLE001 — reported, then the run aborts
        checks.expect("mongodb reachable", False, f"{type(exc).__name__}: {exc}")
        return
    checks.expect("mongodb reachable", True, settings.mongo.redacted_target())
    checks.expect(
        "replica set",
        bool(hello.get("setName")),
        "mongot needs a replica set (make local-start initialises it)",
    )
    db = client[cfg.database]
    try:
        if "memory" not in await db.list_collection_names():
            await db.create_collection("memory")
        await (await db["memory"].list_search_indexes()).to_list()
        checks.expect("mongot reachable", True)
    except Exception as exc:  # noqa: BLE001 — reported, then the run aborts
        checks.expect("mongot reachable", False, f"{type(exc).__name__}: {exc}")

    types = {entry.type for entry in corpus}
    needed = {
        "VOYAGE_API_KEY": settings.voyage_api_key.get_secret_value(),
        "GOOGLE_API_KEY": settings.google_api_key.get_secret_value(),
    }
    if types & {"youtube_video", "youtube_rss", "web"}:
        needed["BRIGHTDATA_API_KEY"] = settings.brightdata_api_key.get_secret_value()
    missing = sorted(name for name, value in needed.items() if not value)
    checks.expect("api keys present", not missing, f"missing: {', '.join(missing)}")
    checks.expect(
        "opik key present",
        bool(settings.opik_api_key.get_secret_value()),
        "OPIK_API_KEY unset — cost is not measured",
        warn=True,
    )
