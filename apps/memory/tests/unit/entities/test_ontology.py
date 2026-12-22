"""The ontology registry: registration, the rules between types, the LLM schema."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from dataclasses import replace
from datetime import datetime
from typing import Any

import pytest
from pydantic import BaseModel, Field, ValidationError

from tree.entities.memory import EdgeType, NodeType
from tree.entities.ontology import (
    EDGE_REGISTRY,
    NODE_REGISTRY,
    RELATION_SEMANTICS,
    SUBTYPE_EXTRAS,
    EdgeTypeSpec,
    NodeTypeSpec,
    RelationSemanticSpec,
    SupersededByProperties,
    get_ontology_schema,
    register_edge_type,
    register_node_subtype,
    register_node_type,
    register_relation_semantic,
)


class _Properties(BaseModel):
    """Test-only properties."""

    object_: str = Field(alias="object")
    note: str | None = None


class _OtherExtras(BaseModel):
    """Test-only subtype extras."""


_CLOSED = NodeTypeSpec(
    name="closed",
    properties_schema=_Properties,
    description="Closed subtypes.",
    subtypes=frozenset({"b", "a"}),
    llm_extractable=True,
)
_FREEFORM = replace(_CLOSED, name="freeform", subtypes=None)


@pytest.fixture
def registry_snapshot() -> Iterator[None]:
    """Restore the four registries, so a test may register what it wants."""

    registries: list[dict[Any, Any]] = [
        NODE_REGISTRY,
        EDGE_REGISTRY,
        SUBTYPE_EXTRAS,
        RELATION_SEMANTICS,
    ]
    snapshots = [dict(registry) for registry in registries]
    yield
    for registry, snapshot in zip(registries, snapshots, strict=True):
        registry.clear()
        registry.update(snapshot)


@pytest.mark.usefixtures("registry_snapshot")
class TestRegistration:
    @pytest.mark.parametrize(
        ("register", "registry", "spec"),
        [
            (register_node_type, NODE_REGISTRY, _CLOSED),
            (
                register_edge_type,
                EDGE_REGISTRY,
                EdgeTypeSpec(name="knows", allowed_pairs=[("person", "person")]),
            ),
            (
                register_relation_semantic,
                RELATION_SEMANTICS,
                RelationSemanticSpec(
                    name="advises",
                    allowed_pairs=[("person", "person")],
                    description="Advises.",
                ),
            ),
        ],
        ids=["node", "edge", "relation"],
    )
    def test_the_same_spec_registers_twice_but_a_different_one_conflicts(
        self, register: Callable[[Any], None], registry: dict[str, Any], spec: Any
    ) -> None:
        register(spec)
        register(replace(spec))
        assert registry[spec.name] == spec

        with pytest.raises(ValueError, match="conflicting re-registration"):
            register(replace(spec, description="Something else."))
        assert registry[spec.name] == spec

    def test_a_subtype_is_added_to_a_closed_parent_once(self) -> None:
        register_node_type(_CLOSED)

        register_node_subtype("closed", "c")
        register_node_subtype("closed", "c")

        assert NODE_REGISTRY["closed"] == replace(
            _CLOSED, subtypes=frozenset({"a", "b", "c"})
        )

    def test_the_last_extras_of_a_subtype_win(self) -> None:
        register_node_type(_CLOSED)

        register_node_subtype("closed", "c", extra_properties=_Properties)
        register_node_subtype("closed", "c", extra_properties=_OtherExtras)

        assert SUBTYPE_EXTRAS[("closed", "c")] is _OtherExtras

    @pytest.mark.parametrize(
        ("parent", "message"),
        [("unknown", "is not registered"), ("freeform", "freeform subtypes")],
    )
    def test_a_subtype_needs_a_registered_closed_parent(
        self, parent: str, message: str
    ) -> None:
        register_node_type(_FREEFORM)

        with pytest.raises(ValueError, match=message):
            register_node_subtype(parent, "c")


class TestRulesBetweenTypes:
    def test_every_registered_type_has_its_enum_member(self) -> None:
        """The extraction views skip a type the enum lacks, without an error."""

        assert set(NodeType) == set(NODE_REGISTRY)
        assert set(EdgeType) == set(EDGE_REGISTRY)

    def test_every_pair_joins_two_registered_node_types(self) -> None:
        for spec in [*EDGE_REGISTRY.values(), *RELATION_SEMANTICS.values()]:
            for pair in spec.allowed_pairs:
                assert set(pair) <= set(NODE_REGISTRY), spec.name

    def test_related_to_allows_the_union_of_its_semantics(self) -> None:
        union = {
            pair for spec in RELATION_SEMANTICS.values() for pair in spec.allowed_pairs
        }

        assert set(EDGE_REGISTRY["related_to"].allowed_pairs) == union

    def test_a_fact_is_only_ever_superseded(self) -> None:
        connected = {
            spec.name
            for spec in [*EDGE_REGISTRY.values(), *RELATION_SEMANTICS.values()]
            for pair in spec.allowed_pairs
            if "fact" in pair
        }

        assert connected == {"superseded_by"}

    def test_a_preference_is_never_mentioned(self) -> None:
        targets = {target for _, target in EDGE_REGISTRY["mentions"].allowed_pairs}

        assert "person" in targets
        assert "preference" not in targets

    @pytest.mark.parametrize("edge_type", ["same_as", "superseded_by"])
    def test_an_identity_edge_joins_one_type_to_itself(self, edge_type: str) -> None:
        pairs = EDGE_REGISTRY[edge_type].allowed_pairs

        assert pairs
        assert all(source == target for source, target in pairs)


class TestOntologySchema:
    @pytest.mark.usefixtures("registry_snapshot")
    def test_it_offers_only_the_extractable_types_in_a_stable_order(self) -> None:
        register_node_type(replace(_CLOSED, name="hidden", llm_extractable=False))
        register_node_type(_FREEFORM)
        register_node_type(_CLOSED)

        names = list(get_ontology_schema()["node_types"])

        assert names == sorted(names)
        assert {"closed", "freeform"} <= set(names)
        assert not {"hidden", "document", "chunk"} & set(names)

    @pytest.mark.usefixtures("registry_snapshot")
    def test_only_a_closed_type_lists_its_subtypes(self) -> None:
        register_node_type(_CLOSED)
        register_node_type(_FREEFORM)

        node_types = get_ontology_schema()["node_types"]

        assert node_types["closed"]["subtypes"] == ["a", "b"]
        assert "subtypes" not in node_types["freeform"]

    @pytest.mark.usefixtures("registry_snapshot")
    def test_required_properties_use_the_name_the_llm_must_emit(self) -> None:
        register_node_type(_CLOSED)

        node_type = get_ontology_schema()["node_types"]["closed"]

        assert node_type["required"] == ["object"]
        assert set(node_type["properties"]) == {"object", "note"}

    def test_the_only_edge_it_offers_is_related_to_with_every_semantic(self) -> None:
        edge_types = get_ontology_schema()["edge_types"]

        assert list(edge_types) == ["related_to"]
        assert list(edge_types["related_to"]["semantic_types"]) == sorted(
            RELATION_SEMANTICS
        )


def test_a_naive_supersession_date_is_rejected() -> None:
    with pytest.raises(ValidationError, match="tz-aware"):
        SupersededByProperties(superseded_at=datetime(2026, 1, 1), reason="stale")
