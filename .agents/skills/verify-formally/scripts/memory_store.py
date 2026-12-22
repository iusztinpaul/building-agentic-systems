"""An in-memory ``memory`` collection whose every database call is one schedulable step."""

import copy
from collections.abc import AsyncIterator, Generator
from typing import Any

from pydantic import BaseModel

Row = dict[str, Any]
MISSING = object()


class Call(BaseModel):
    """One database round-trip. Awaiting it hands control to the scheduler."""

    method: str
    filter: Row
    update: Any = None
    upsert: bool = False

    def __await__(self) -> Generator["Call", Any, Any]:
        """Yield this call and return the result the scheduler sends back."""
        return (yield self)


class Cursor:
    """A ``find`` cursor that reads its rows in one step, on first iteration."""

    def __init__(self, call: Call) -> None:
        self._call = call

    async def __aiter__(self) -> AsyncIterator[Row]:
        for row in await self._call:
            yield row


class Collection:
    """The part of ``AsyncCollection`` that the verified functions use."""

    async def find_one(self, filter: Row, projection: Row | None = None) -> Row | None:
        """Read one row."""
        rows = await Call(method="find", filter=filter)
        return rows[0] if rows else None

    def find(self, filter: Row, projection: Row | None = None) -> Cursor:
        """Read every matching row."""
        return Cursor(Call(method="find", filter=filter))

    async def update_one(self, filter: Row, update: Any, upsert: bool = False) -> None:
        """Write one row."""
        await Call(method="update", filter=filter, update=update, upsert=upsert)

    async def delete_one(self, filter: Row) -> None:
        """Delete one row."""
        await Call(method="delete", filter=filter)

    async def bulk_write(self, operations: list[Any], ordered: bool = True) -> None:
        """Apply each upsert as its own step, as MongoDB gives no atomicity here."""
        for op in operations:
            await self.update_one(op._filter, op._doc, upsert=bool(op._upsert))


class Database:
    """A database that serves the one collection."""

    def __getitem__(self, name: str) -> Collection:
        return Collection()


def lookup(row: Row, path: str) -> Any:
    """Return the value at a dotted path, or ``MISSING``."""
    value: Any = row
    for part in path.split("."):
        if not isinstance(value, dict) or part not in value:
            return MISSING
        value = value[part]
    return value


def matches(row: Row, filter: Row) -> bool:
    """Evaluate a query filter, refusing any operator that is not implemented."""
    for key, wanted in filter.items():
        if key in ("$or", "$and"):
            combine = any if key == "$or" else all
            if not combine(matches(row, branch) for branch in wanted):
                return False
            continue
        if key.startswith("$"):
            raise NotImplementedError(f"filter operator {key}")
        value = lookup(row, key)
        conditions = wanted if _is_operator(wanted) else {"$eq": wanted}
        if not all(_holds(value, op, arg) for op, arg in conditions.items()):
            return False
    return True


def _is_operator(value: Any) -> bool:
    return isinstance(value, dict) and any(str(k).startswith("$") for k in value)


def _holds(value: Any, op: str, arg: Any) -> bool:
    plain = None if value is MISSING else value
    if isinstance(plain, list):
        raise NotImplementedError("filter on an array field")
    if op == "$eq":
        return plain == arg
    if op == "$ne":
        return plain != arg
    if op == "$in":
        return plain in arg
    if op == "$exists":
        return (value is not MISSING) == arg
    raise NotImplementedError(f"filter operator {op}")


def evaluate(row: Row, expression: Any) -> Any:
    """Evaluate an aggregation expression, refusing what is not implemented."""
    if isinstance(expression, str) and expression.startswith("$"):
        return lookup(row, expression[1:])
    if isinstance(expression, list):
        return [evaluate(row, item) for item in expression]
    if not _is_operator(expression):
        if isinstance(expression, dict):
            return {k: evaluate(row, v) for k, v in expression.items()}
        return expression
    [(op, arg)] = expression.items()
    if op == "$literal":
        return arg
    values = evaluate(row, arg)
    if op == "$ifNull":
        return next((v for v in values if v is not MISSING and v is not None), None)
    if op == "$setUnion":
        union: list[Any] = []
        for value in values:
            union.extend(item for item in value if item not in union)
        return sorted(union, key=str)
    if op == "$mergeObjects":
        merged: Row = {}
        for value in values:
            merged.update({} if value in (None, MISSING) else value)
        return merged
    if op == "$slice":
        return values[0][: values[1]]
    if op == "$max":
        return max(v for v in values if v is not None and v is not MISSING)
    raise NotImplementedError(f"expression operator {op}")


def _assign(row: Row, path: str, value: Any) -> None:
    *parents, leaf = path.split(".")
    for part in parents:
        row = row.setdefault(part, {})
    row[leaf] = copy.deepcopy(value)


def updated(row: Row | None, call: Call) -> Row:
    """Return the row an update writes; ``row`` is ``None`` when it inserts."""
    result = (
        copy.deepcopy(row)
        if row is not None
        else {k: v for k, v in call.filter.items() if not k.startswith("$")}
    )
    if isinstance(call.update, list):
        for stage in call.update:
            [(name, fields)] = stage.items()
            if name != "$set":
                raise NotImplementedError(f"update stage {name}")
            before = copy.deepcopy(result)
            for path, expression in fields.items():
                value = evaluate(before, expression)
                if value is not MISSING:
                    _assign(result, path, value)
        return result
    for name, fields in call.update.items():
        if name not in ("$set", "$setOnInsert"):
            raise NotImplementedError(f"update operator {name}")
        if name == "$set" or row is None:
            for path, value in fields.items():
                _assign(result, path, value)
    return result


def execute(rows: dict[str, Row], call: Call) -> list[Row] | None:
    """Apply one call to ``rows`` in place and return what the server answers."""
    found = [row for _, row in sorted(rows.items()) if matches(row, call.filter)]
    if call.method == "find":
        return copy.deepcopy(found)
    if call.method == "delete":
        if found:
            del rows[found[0]["_id"]]
        return None
    if found or call.upsert:
        row = updated(found[0] if found else None, call)
        rows[row["_id"]] = row
    return None
