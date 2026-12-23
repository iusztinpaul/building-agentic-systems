"""``preflight`` — refuse to start on a stack the verifier must not (or cannot) touch."""

from typing import Any

from memory_verify.config import verify_config
from memory_verify.drive import VERIFY_ROOT
from memory_verify.leftovers import leftover_children
from memory_verify.runlock import live_holder
from memory_verify.types import Checks
from tree.config.settings import settings
from tree.config.sources import SourceEntry


async def run_preflight(
    checks: Checks, client: Any, *, env_target: str, corpus: list[SourceEntry]
) -> None:
    """Local target, isolated DB, Mongo + replica set + mongot up, no other run, keys.

    A failure here aborts the run before anything is started or written. The one
    write is an empty ``memory`` collection in the verifier's own database, which
    the mongot check needs.
    """

    cfg = verify_config
    local = env_target != "prod" and settings.mongo.mongo_scheme != "mongodb+srv"
    checks.expect(
        "local target",
        local,
        f"env target {env_target!r}, {settings.mongo.redacted_target()}"
        + ("" if local else " — the verifier writes, so it never runs on prod"),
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
    except Exception as exc:  # noqa: BLE001
        checks.expect("mongodb reachable", False, f"{type(exc).__name__}: {exc}")
        return
    checks.expect("mongodb reachable", True, settings.mongo.redacted_target())
    replica_set = hello.get("setName")
    checks.expect(
        "replica set",
        bool(replica_set),
        str(replica_set)
        if replica_set
        else "mongot needs a replica set (make local-start-infra initialises it)",
    )
    db = client[cfg.database]
    holder = await live_holder(db)
    checks.expect(
        "no other verify run",
        holder is None,
        f"{holder.describe()} holds {cfg.database}: wait for it, or stop it if "
        f"you started it (kill {holder.pid})"
        if holder
        else f"{cfg.database} is free",
    )
    leftovers = leftover_children(VERIFY_ROOT)
    checks.expect(
        "no leftover processes",
        not leftovers,
        "; ".join(
            f"{item.child.name} pid {item.child.pid} of {item.run_dir.name}"
            for item in leftovers[:5]
        )
        + " — make memory-verify-cleanup stops them"
        if leftovers
        else "",
        warn=True,
    )
    try:
        if "memory" not in await db.list_collection_names():
            await db.create_collection("memory")
        await (await db["memory"].list_search_indexes()).to_list()
        checks.expect("mongot reachable", True)
    except Exception as exc:  # noqa: BLE001
        checks.expect("mongot reachable", False, f"{type(exc).__name__}: {exc}")

    types = {entry.type for entry in corpus}
    needed = {
        "VOYAGE_API_KEY": settings.voyage_api_key.get_secret_value(),
        "GOOGLE_API_KEY": settings.google_api_key.get_secret_value(),
    }
    if types & {"youtube_video", "youtube_rss", "web"}:
        needed["BRIGHTDATA_API_KEY"] = settings.brightdata_api_key.get_secret_value()
    missing = sorted(name for name, value in needed.items() if not value)
    checks.expect(
        "api keys present",
        not missing,
        f"missing: {', '.join(missing)}" if missing else ", ".join(sorted(needed)),
    )
    has_opik_key = bool(settings.opik_api_key.get_secret_value())
    checks.expect(
        "opik key present",
        has_opik_key,
        "" if has_opik_key else "OPIK_API_KEY unset — cost is not measured",
        warn=True,
    )
