"""Run real coroutines through every order of their database calls."""

from collections import deque
from collections.abc import Awaitable, Callable, Coroutine
from datetime import datetime
from typing import Any

from bson import ObjectId
from memory_store import Call, Database, Row, execute
from pydantic import BaseModel, ConfigDict

Operation = Callable[[Database], Awaitable[Any]]


class Step(BaseModel):
    """One scheduling choice: a client's next database call, or its crash."""

    model_config = ConfigDict(frozen=True)

    client: int
    crash: bool = False


class Client(BaseModel):
    """A caller that runs its operations in order."""

    name: str
    operations: list[tuple[str, Operation]]
    retries_after_crash: bool = False


class Scenario(BaseModel):
    """A starting graph, the clients that act on it, and what must hold."""

    name: str
    story: str
    rows: dict[str, Row]
    clients: list[Client]
    crashes: int = 0
    expected_sources: dict[str, set[ObjectId]]
    known_findings: dict[str, str] = {}

    model_config = ConfigDict(arbitrary_types_allowed=True)


class Result(BaseModel):
    """What the search over one scenario found."""

    states: int
    endings: int
    violations: dict[str, list[str]]


Property = Callable[[dict[str, Row], Scenario], str | None]
Observer = Callable[[Row | None, Call, Row | None], None]


class World:
    """The database and the clients after one schedule."""

    def __init__(self, scenario: Scenario, observer: Observer | None = None) -> None:
        self.scenario = scenario
        self.rows = {key: _copy(row) for key, row in scenario.rows.items()}
        self.crashes_left = scenario.crashes
        self.trace: list[str] = []
        self._observer = observer
        self._position = [0] * len(scenario.clients)
        self._history: list[list[str]] = [[] for _ in scenario.clients]
        self._running: list[Coroutine[Any, Any, Any] | None] = [None] * len(
            scenario.clients
        )
        self._pending: list[Call | None] = [None] * len(scenario.clients)
        for index in range(len(scenario.clients)):
            self._start(index)

    def choices(self) -> list[Step]:
        """Return every step that can happen next."""
        alive = [i for i, call in enumerate(self._pending) if call is not None]
        steps = [Step(client=i) for i in alive]
        if self.crashes_left:
            steps += [Step(client=i, crash=True) for i in alive if self._history[i]]
        return steps

    def take(self, step: Step) -> None:
        """Perform one step."""
        index = step.client
        call = self._pending[index]
        client = self.scenario.clients[index]
        label = f"{client.name}, {client.operations[self._position[index]][0]}"
        if call is None:
            raise RuntimeError("step taken by a client that has finished")
        if step.crash:
            self.trace.append(f"{label}: CRASH before {describe(call)}")
            self.crashes_left -= 1
            self._finish(index, repeat=client.retries_after_crash)
            return
        before = {key: _copy(row) for key, row in self.rows.items()}
        answer = execute(self.rows, call)
        self.trace.append(f"{label}: {describe(call)}")
        if self._observer and call.method != "find":
            changed = {
                key
                for key in before.keys() | self.rows.keys()
                if before.get(key) != self.rows.get(key)
            }
            for key in changed:
                self._observer(before.get(key), call, self.rows.get(key))
        self._history[index].append(canonical([describe(call), answer]))
        self._advance(index, answer)

    def key(self) -> str:
        """Identify the state: equal keys have the same futures."""
        return canonical(
            [self.rows, self._position, self._history, str(self.crashes_left)]
        )

    def close(self) -> None:
        """Discard the coroutines still running."""
        for running in self._running:
            if running is not None:
                running.close()

    def _start(self, index: int) -> None:
        operations = self.scenario.clients[index].operations
        self._history[index] = []
        self._pending[index] = None
        self._running[index] = None
        if self._position[index] < len(operations):
            operation = operations[self._position[index]][1]

            async def run() -> None:
                await operation(Database())

            self._running[index] = run()
            self._advance(index, None)

    def _advance(self, index: int, answer: Any) -> None:
        running = self._running[index]
        if running is None:
            raise RuntimeError("client is not running")
        try:
            self._pending[index] = running.send(answer)
        except StopIteration:
            self._finish(index, repeat=False)
        except ValueError as refusal:
            self.trace.append(f"  refused: {refusal}")
            self._finish(index, repeat=False)

    def _finish(self, index: int, *, repeat: bool) -> None:
        running = self._running[index]
        if running is not None:
            running.close()
        if not repeat:
            self._position[index] += 1
        self._start(index)


def _copy(value: Any) -> Any:
    if isinstance(value, dict):
        return {key: _copy(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_copy(item) for item in value]
    return value


def canonical(value: Any) -> str:
    """Render a value with the wall clock removed, so equal states compare equal."""
    if isinstance(value, dict):
        return (
            "{"
            + ",".join(f"{k}:{canonical(v)}" for k, v in sorted(value.items()))
            + "}"
        )
    if isinstance(value, (list, tuple)):
        return "[" + ",".join(canonical(item) for item in value) + "]"
    if isinstance(value, datetime) and value.year > 2001:
        return "now"
    return repr(value)


def describe(call: Call) -> str:
    """Say in one line what a call does, with the tenant prefix removed."""
    target = call.filter.get("_id")
    where = short(target) if isinstance(target, str) else "matching edges"
    if call.method != "update":
        return f"{call.method} {where}"
    stages = call.update if isinstance(call.update, list) else [call.update]
    fields = stages[0].get("$set", {})
    notable = {
        key: short(str(fields[key]))
        for key in ("merged_into", "properties.status")
        if key in fields
    }
    return f"{'upsert' if call.upsert else 'update'} {where} {notable or ''}".rstrip()


def short(row_id: str) -> str:
    """Drop the tenant and type prefixes from a row id."""
    return "|".join(part.split(":")[-1] for part in row_id.split("|"))


def replay(
    scenario: Scenario, schedule: tuple[Step, ...], observer: Observer | None = None
) -> World:
    """Run one schedule from the start."""
    world = World(scenario, observer)
    for step in schedule:
        world.take(step)
    return world


def explore(
    scenario: Scenario,
    always: dict[str, Property],
    at_rest: dict[str, Property],
    observer: Observer | None = None,
) -> Result:
    """Visit every reachable state, shortest schedules first.

    ``always`` properties are checked in every state, ``at_rest`` ones once every
    client has finished. The first violation of each is its shortest one.
    """
    queue: deque[tuple[Step, ...]] = deque([()])
    seen: set[str] = set()
    violations: dict[str, list[str]] = {}
    endings = 0
    while queue:
        schedule = queue.popleft()
        world = replay(scenario, schedule, observer)
        key = world.key()
        if key in seen:
            world.close()
            continue
        seen.add(key)
        choices = world.choices()
        endings += not choices
        checks = always if choices else always | at_rest
        for name, check in checks.items():
            problem = check(world.rows, scenario)
            if problem and name not in violations:
                violations[name] = [*world.trace, f"=> {problem}"]
        queue.extend((*schedule, step) for step in choices)
        world.close()
    return Result(states=len(seen), endings=endings, violations=violations)
