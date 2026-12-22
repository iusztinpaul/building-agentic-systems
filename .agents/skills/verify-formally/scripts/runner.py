"""What every subskill shares: running, breaking and comparing a check."""

import argparse
import logging
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from types import ModuleType
from typing import Any

from bson import ObjectId
from explore import Property, Scenario, canonical, explore
from memory_store import Call, Row, execute
from pydantic import BaseModel, ConfigDict
from pymongo import MongoClient

logger = logging.getLogger(__name__)


class BrokenVariant(BaseModel):
    """A source edit that must make one property fail."""

    breaks: str
    old: str
    new: str


class Check(BaseModel):
    """The scenarios and properties of one area, and how to break its code."""

    model_config = ConfigDict(arbitrary_types_allowed=True)

    scenarios: Callable[[], list[Scenario]]
    always: dict[str, Property]
    at_rest: dict[str, Property]
    broken_module: ModuleType
    broken_variants: dict[str, BrokenVariant]


def check_scenarios(check: Check, names: list[str]) -> bool:
    """Run the scenarios and report any difference from the known findings."""
    clean = True
    for item in check.scenarios():
        if names and item.name not in names:
            continue
        result = explore(item, check.always, check.at_rest)
        logger.info("\n%s: %s", item.name, item.story)
        logger.info("  %d states, %d endings", result.states, result.endings)
        for name, trace in result.violations.items():
            finding = item.known_findings.get(name)
            clean = clean and finding is not None
            logger.info("  %s: %s breaks", finding or "NEW BREAK", name)
            if finding is None or names:
                logger.info("    %s", "\n    ".join(trace))
        for name in item.known_findings.keys() - result.violations.keys():
            clean = False
            logger.info("  %s no longer breaks: remove the known finding", name)
        if not result.violations:
            logger.info("  every property holds")
    logger.info("\n%s", "OK: only known findings" if clean else "FAILED")
    return clean


def check_broken_variants(check: Check) -> bool:
    """Confirm that each property fails on a broken copy of the code it guards."""
    source = Path(str(check.broken_module.__file__)).read_text()
    caught_all = True
    for label, variant in check.broken_variants.items():
        if source.count(variant.old) != 1:
            raise RuntimeError(f"cannot build the variant {label!r}: update its text")
        _load(check.broken_module, source.replace(variant.old, variant.new))
        breaks = {
            f"{item.name}/{name}"
            for item in check.scenarios()
            if not item.known_findings
            for name in explore(item, check.always, check.at_rest).violations
        }
        _load(check.broken_module, source)
        caught = any(entry.endswith(variant.breaks) for entry in breaks)
        caught_all = caught_all and caught
        logger.info(
            "%s: %s by %s", "caught" if caught else "MISSED", label, sorted(breaks)
        )
    return caught_all


def _load(module: ModuleType, source: str) -> None:
    exec(compile(source, str(module.__file__), "exec"), module.__dict__)  # noqa: S102


def check_against_mongo(check: Check, uri: str) -> bool:
    """Confirm that a real MongoDB applies every write as the in-memory store does."""
    writes: dict[str, tuple[Row | None, Call]] = {}

    def observe(before: Row | None, call: Call, after: Row | None) -> None:
        key = canonical([before, call.method, call.filter, call.update])
        writes.setdefault(key, (before, call))

    for item in check.scenarios():
        explore(item, {}, {}, observe)
    client: MongoClient[Row] = MongoClient(uri, tz_aware=True)
    name = f"verify_formally_{ObjectId()}"
    different = 0
    try:
        rows = client[name]["memory"]
        for before, call in writes.values():
            rows.delete_many({})
            local = {before["_id"]: before} if before else {}
            if before:
                rows.insert_one(dict(before))
            if call.method == "delete":
                rows.delete_one(call.filter)
            else:
                rows.update_one(call.filter, call.update, upsert=call.upsert)
            execute(local, call)
            if _comparable(list(rows.find())) != _comparable(list(local.values())):
                different += 1
                logger.info("different: %s", call)
    finally:
        client.drop_database(name)
        client.close()
    logger.info("%d distinct writes, %d different", len(writes), different)
    return bool(writes) and different == 0


def _comparable(value: Any) -> Any:
    if isinstance(value, dict):
        return {key: _comparable(item) for key, item in value.items()}
    if isinstance(value, list):
        return sorted((_comparable(item) for item in value), key=repr)
    if isinstance(value, datetime):
        return value.replace(microsecond=value.microsecond // 1000 * 1000)
    return value


def run(check: Check, arguments: list[str]) -> int:
    """Run what the arguments ask for and return the exit code."""
    parser = argparse.ArgumentParser()
    parser.add_argument("scenarios", nargs="*", help="show these with their steps")
    parser.add_argument("--broken", action="store_true", help="check the checker")
    parser.add_argument("--mongo", metavar="URI", help="compare with a real MongoDB")
    args = parser.parse_args(arguments)
    logging.getLogger("tree").setLevel(logging.ERROR)
    if args.broken:
        return 0 if check_broken_variants(check) else 1
    if args.mongo:
        return 0 if check_against_mongo(check, args.mongo) else 1
    unknown = set(args.scenarios) - {item.name for item in check.scenarios()}
    if unknown:
        parser.error(f"unknown scenarios: {', '.join(sorted(unknown))}")
    return 0 if check_scenarios(check, args.scenarios) else 1
