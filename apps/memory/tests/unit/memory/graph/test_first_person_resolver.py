from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest
from beanie import PydanticObjectId

from tree.entities.memory import NodeType
from tree.memory.graph.first_person_resolver import redirect_first_person
from tree.memory.graph.types import ExtractedNode


def _user(identifier: str = "paul@example.com", **attributes: Any) -> SimpleNamespace:
    return SimpleNamespace(
        id=PydanticObjectId(), identifier=identifier, attributes=attributes
    )


def _node(
    name: str, *aliases: str, node_type: NodeType = NodeType.PERSON
) -> ExtractedNode:
    return ExtractedNode(
        name=name, type=node_type, properties={"aliases": list(aliases)}
    )


@pytest.mark.parametrize(
    ("user", "node"),
    [
        (_user(name="Paul"), _node("PAUL")),
        (_user(name="Paul", aliases=["PBI"]), _node("pbi")),
        (_user(name="Paul"), _node("someone", "paul")),
        (_user(), _node("paul@example.com")),
    ],
    ids=["name", "user-alias", "node-alias", "identifier"],
)
def test_person_known_as_the_user_becomes_self(
    user: SimpleNamespace, node: ExtractedNode
) -> None:
    original_name = node.name

    (redirected,) = redirect_first_person([node], user)

    assert redirected.name == "self"
    assert original_name in redirected.properties["aliases"]


@pytest.mark.parametrize(
    ("user", "node"),
    [
        (_user(name="Paul"), _node("alice")),
        (_user(name="Paul"), _node("paul", node_type=NodeType.OBJECT)),
        (_user(name="Paul"), _node("self", "paul")),
        (_user(identifier=""), _node("")),
    ],
    ids=["someone-else", "not-a-person", "already-self", "nameless-user"],
)
def test_other_nodes_are_left_unchanged(
    user: SimpleNamespace, node: ExtractedNode
) -> None:
    before = node.model_copy(deep=True)

    assert redirect_first_person([node], user) == [before]


def test_only_matching_nodes_change_and_a_second_pass_is_a_noop() -> None:
    user = _user(name="Paul")

    once = redirect_first_person([_node("paul"), _node("alice")], user)
    snapshot = [node.model_copy(deep=True) for node in once]

    assert [node.name for node in snapshot] == ["self", "alice"]
    assert redirect_first_person(once, user) == snapshot
