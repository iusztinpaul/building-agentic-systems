"""The envelope is strict (one failure drops the row), properties are lenient."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import pytest
from hypothesis import given
from hypothesis import strategies as st
from pydantic import BaseModel

from tree.entities.ontology import (
    EmployedByProperties,
    FactProperties,
    MentionsProperties,
    PersonProperties,
    PreferenceProperties,
    SupersededByProperties,
)
from tree.entities.ontology_tree_extensions import ProjectExtras
from tree.memory.graph.validation import (
    FieldDrop,
    get_edge_property_schema,
    get_node_property_schemas,
    validate_envelope,
    validate_properties,
)


class _Parent(BaseModel):
    a: str | None = None


class _Extras(BaseModel):
    b: int | None = None


@given(
    raw=st.dictionaries(
        st.sampled_from(["a", "b", "c", "d"]),
        st.one_of(st.none(), st.integers(), st.text(max_size=3), st.lists(st.none())),
    )
)
def test_every_property_is_either_kept_valid_or_reported_as_dropped(
    raw: dict[str, Any],
) -> None:
    validated, drops = validate_properties(raw, _Parent, extras=_Extras)

    dropped = {drop.field for drop in drops}
    assert set(validated) | dropped == set(raw)
    assert not set(validated) & dropped
    assert all(drop.reason and drop.value == raw[drop.field] for drop in drops)
    assert dropped >= set(raw) & {"c", "d"}
    _Parent.model_validate(validated)
    _Extras.model_validate(validated)


@pytest.mark.parametrize(
    ("raw", "schema", "extras", "kept", "dropped"),
    [
        (
            {"email": "a@b.com", "aliases": ["alice"], "favourite_colour": "blue"},
            PersonProperties,
            None,
            {"email": "a@b.com", "aliases": ["alice"]},
            {"favourite_colour"},
        ),
        (
            {"email": 12345, "occupation": "engineer"},
            PersonProperties,
            None,
            {"occupation": "engineer"},
            {"email"},
        ),
        ({"a": "yes", "b": 7}, _Parent, _Extras, {"a": "yes", "b": 7}, set()),
        ({"a": "yes", "b": "x"}, _Parent, _Extras, {"a": "yes"}, {"b"}),
        ({"a": 1}, None, None, {}, {"a"}),
    ],
    ids=["unknown", "wrong-type", "extras", "bad-extra", "no-schema"],
)
def test_only_invalid_properties_are_dropped(
    raw: dict[str, Any],
    schema: type[BaseModel] | None,
    extras: type[BaseModel] | None,
    kept: dict[str, Any],
    dropped: set[str],
) -> None:
    validated, drops = validate_properties(raw, schema, extras)

    assert validated == kept
    assert {drop.field for drop in drops} == dropped


def test_unknown_and_mistyped_properties_are_told_apart() -> None:
    _, drops = validate_properties({"colour": "blue", "email": 1}, PersonProperties)

    assert drops[0] == FieldDrop(field="colour", value="blue", reason="unknown_field")
    assert drops[1].field == "email"
    assert drops[1].reason != "unknown_field"


def test_property_breaking_a_field_constraint_is_dropped() -> None:
    raw = {"statement": "x" * 200, "category": "ui", "strength": "strong"}

    validated, drops = validate_properties(raw, PreferenceProperties)

    assert "statement" not in validated
    assert validated == {"category": "ui", "strength": "strong"}
    assert [drop.field for drop in drops] == ["statement"]
    assert drops[0].value == "x" * 200
    assert "80" in drops[0].reason


def test_property_at_the_constraint_limit_is_kept() -> None:
    validated, drops = validate_properties(
        {"statement": "x" * 80}, PreferenceProperties
    )

    assert validated == {"statement": "x" * 80}
    assert drops == []


def test_property_failing_a_field_validator_is_dropped() -> None:
    naive = datetime(2026, 1, 1)
    raw = {"superseded_at": naive, "reason": "stale"}

    validated, drops = validate_properties(raw, SupersededByProperties)

    assert validated == {"reason": "stale"}
    assert [drop.field for drop in drops] == ["superseded_at"]
    assert drops[0].value == naive
    assert drops[0].reason.startswith("<root>: ")
    assert "tz-aware" in drops[0].reason


def test_property_passing_a_field_validator_is_kept() -> None:
    aware = datetime(2026, 1, 1, tzinfo=UTC)

    validated, drops = validate_properties(
        {"superseded_at": aware}, SupersededByProperties
    )

    assert validated == {"superseded_at": aware}
    assert drops == []


@pytest.mark.parametrize("object_key", ["object", "object_"])
def test_aliased_property_is_stored_under_its_wire_key(object_key: str) -> None:
    raw = {"subject": "earth", "predicate": "orbits", object_key: "sun"}

    validated, drops = validate_properties(raw, FactProperties)

    assert validated == {"subject": "earth", "predicate": "orbits", "object": "sun"}
    assert drops == []


@pytest.mark.parametrize(
    ("node_type", "subtype", "name", "reason"),
    [
        ("person", "individual", "alice", None),
        ("object", "task", "ship demo", None),
        ("preference", None, "coffee", None),
        ("fact", None, "earth-orbits-sun", None),
        ("document", None, None, None),
        ("dragon", None, "smaug", "unknown_type"),
        ("person", "individual", "", "missing_name"),
        ("person", "individual", "   ", "missing_name"),
        ("fact", None, None, "missing_name"),
        ("person", None, "alice", "missing_subtype"),
        ("person", "dragon", "alice", "unknown_subtype"),
    ],
)
def test_node_envelope(
    node_type: str, subtype: str | None, name: str | None, reason: str | None
) -> None:
    result = validate_envelope(kind="node", type=node_type, subtype=subtype, name=name)

    assert (result.ok, result.reason) == (reason is None, reason)


@pytest.mark.parametrize(
    ("edge_type", "source", "target", "semantic", "reason"),
    [
        ("related_to", "person", "organization", "employed_by", None),
        ("has", "person", "preference", None, None),
        ("dragon_breath", "person", "person", None, "unknown_type"),
        ("related_to", "person", "person", None, "missing_semantic_type"),
        ("related_to", "person", "person", "dragon_loves", "unknown_semantic"),
        ("related_to", "organization", "person", "employed_by", "disallowed_pair"),
        ("part_of", "person", "document", None, "disallowed_pair"),
        ("related_to", None, "person", "knows", "missing_endpoint_type"),
        (
            "has",
            "person",
            "preference",
            "employed_by",
            "semantic_on_non_related_to",
        ),
        ("mentions", "chunk", "fact", None, "fact_endpoint_disallowed"),
        ("related_to", "fact", "person", "knows", "fact_endpoint_disallowed"),
    ],
)
def test_edge_envelope(
    edge_type: str,
    source: str | None,
    target: str | None,
    semantic: str | None,
    reason: str | None,
) -> None:
    result = validate_envelope(
        kind="edge",
        type=edge_type,
        source_type=source,
        target_type=target,
        semantic_type=semantic,
    )

    assert (result.ok, result.reason) == (reason is None, reason)


def test_unknown_kind_is_rejected() -> None:
    assert not validate_envelope(kind="banana", type="person", name="alice").ok


@pytest.mark.parametrize(
    ("node_type", "subtype", "has_parent", "extras"),
    [
        ("person", "individual", True, None),
        ("object", "project", True, ProjectExtras),
        ("dragon", None, False, None),
    ],
)
def test_node_schema_lookup_adds_subtype_extras(
    node_type: str,
    subtype: str | None,
    has_parent: bool,
    extras: type[BaseModel] | None,
) -> None:
    parent, found_extras = get_node_property_schemas(type=node_type, subtype=subtype)

    assert (parent is not None) == has_parent
    assert found_extras is extras


@pytest.mark.parametrize(
    ("edge_type", "semantic", "expected"),
    [
        ("related_to", "employed_by", EmployedByProperties),
        ("related_to", "dragon_loves", None),
        ("mentions", None, MentionsProperties),
    ],
)
def test_edge_schema_lookup_follows_the_semantic(
    edge_type: str, semantic: str | None, expected: type[BaseModel] | None
) -> None:
    assert get_edge_property_schema(type=edge_type, semantic_type=semantic) is expected
