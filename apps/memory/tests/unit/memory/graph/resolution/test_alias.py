import pytest

from tree.entities.memory import NodeType
from tree.memory.graph.resolution import AliasMatchResolver


@pytest.mark.parametrize(
    ("name", "aliases", "expected"),
    [
        ("alice", {"Alice Smith": ["alice", "as"]}, "Alice Smith"),
        (
            "ibm",
            {"Acme": ["ac"], "International Machines": ["  IBM "]},
            "International Machines",
        ),
    ],
)
def test_alias_resolves_to_its_canonical_name(
    name: str, aliases: dict[str, list[str]], expected: str
) -> None:
    result = AliasMatchResolver().resolve(
        name, NodeType.PERSON, candidate_names=[name], existing_aliases=aliases
    )

    assert result.original_name == name
    assert result.canonical_name == expected
    assert result.confidence == 1.0
    assert result.match_type == "alias"


@pytest.mark.parametrize("aliases", [None, {}, {"Alice Smith": ["alice", "as"]}])
def test_unknown_alias_is_a_miss(aliases: dict[str, list[str]] | None) -> None:
    result = AliasMatchResolver().resolve(
        "bob",
        NodeType.PERSON,
        candidate_names=["Alice Smith"],
        existing_aliases=aliases,
    )

    assert result.match_type == "none"
    assert result.confidence == 0.0
    assert result.canonical_name == "bob"
