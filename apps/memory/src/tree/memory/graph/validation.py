"""Validation of the rows that the LLM emits.

The envelope check is strict, because a wrong type or name gives a malformed
``_id``. The property check is lenient, because one bad field must not cost the
whole row.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from pydantic import BaseModel, ValidationError

from tree.entities.ontology import (
    EDGE_REGISTRY,
    NODE_REGISTRY,
    RELATION_SEMANTICS,
    SUBTYPE_EXTRAS,
)


@dataclass(frozen=True)
class FieldDrop:
    """One property dropped by :func:`validate_properties`."""

    field: str

    value: Any

    reason: str


def _validate_field(model: type[BaseModel], python_name: str, value: Any) -> Any:
    """Validate one property on its own, through the validator of its model.

    Assigning the value on an empty instance runs the type, the ``Field``
    constraints and the ``@field_validator``s of that field, and leaves the
    other fields unset. A ``@model_validator(mode="after")`` would run on that
    one-field instance, so a property model must not declare one.

    Raises:
        ValidationError: The value is not valid for the field. The first
            ``loc`` entry of each error is ``python_name``.
    """

    instance = model.model_construct()
    model.__pydantic_validator__.validate_assignment(instance, python_name, value)
    return getattr(instance, python_name)


def validate_properties(
    raw: dict[str, Any],
    schema: type[BaseModel] | None,
    extras: type[BaseModel] | None = None,
) -> tuple[dict[str, Any], list[FieldDrop]]:
    """Keep the valid properties and drop the invalid ones, without raising.

    ``extras`` holds the fields of a subtype and wins over ``schema`` on a
    shared key. A key can be the Python name or the alias of a field. It is
    returned under the alias, so ``FactProperties.object_`` is stored as
    ``object``.
    """

    validated: dict[str, Any] = {}
    drops: list[FieldDrop] = []

    combined_fields: dict[str, Any] = {}
    field_owners: dict[str, type[BaseModel]] = {}
    for model in (schema, extras):
        if model is not None:
            combined_fields.update(model.model_fields)
            field_owners.update(dict.fromkeys(model.model_fields, model))

    if not combined_fields:
        for key, value in raw.items():
            drops.append(FieldDrop(field=key, value=value, reason="unknown_field"))
        return validated, drops

    key_to_python_name: dict[str, str] = {}
    python_name_to_wire_key: dict[str, str] = {}
    for python_name, field_info in combined_fields.items():
        alias = field_info.alias
        wire_key = alias if alias is not None else python_name
        python_name_to_wire_key[python_name] = wire_key
        key_to_python_name[python_name] = python_name
        if alias is not None:
            key_to_python_name[alias] = python_name

    for key, value in raw.items():
        python_name = key_to_python_name.get(key)
        if python_name is None:
            drops.append(FieldDrop(field=key, value=value, reason="unknown_field"))
            continue
        wire_key = python_name_to_wire_key[python_name]
        try:
            validated[wire_key] = _validate_field(
                field_owners[python_name], python_name, value
            )
        except ValidationError as e:
            reason = "; ".join(
                f"{'.'.join(str(p) for p in err['loc'][1:]) or '<root>'}: {err['msg']}"
                for err in e.errors()
            )
            drops.append(FieldDrop(field=key, value=value, reason=reason))
        except Exception as e:  # noqa: BLE001
            drops.append(FieldDrop(field=key, value=value, reason=str(e)))

    return validated, drops


_FORBIDDEN_EDGE_ENDPOINT_TYPES: frozenset[str] = frozenset({"fact"})


@dataclass(frozen=True)
class EnvelopeResult:
    """Outcome of :func:`validate_envelope`.

    ``reason`` becomes the ``rejection_reason`` of the audit row.
    """

    ok: bool
    reason: str | None = None


def validate_envelope(
    *,
    kind: str,
    type: str,
    subtype: str | None = None,
    name: str | None = None,
    source_type: str | None = None,
    target_type: str | None = None,
    semantic_type: str | None = None,
) -> EnvelopeResult:
    """Check the type, name, subtype, and endpoints of one row.

    A row that fails must be dropped whole.
    """

    if kind == "node":
        return _validate_node_envelope(type=type, name=name, subtype=subtype)
    if kind == "edge":
        return _validate_edge_envelope(
            type=type,
            source_type=source_type,
            target_type=target_type,
            semantic_type=semantic_type,
        )
    return EnvelopeResult(ok=False, reason="unknown_kind")


def _validate_node_envelope(
    *, type: str, name: str | None, subtype: str | None
) -> EnvelopeResult:
    """Check a node.

    Structural nodes skip the name and subtype rules, because the pipeline
    builds them and not the LLM.
    """

    spec = NODE_REGISTRY.get(type)
    if spec is None:
        return EnvelopeResult(ok=False, reason="unknown_type")

    if spec.llm_extractable:
        if not name or not str(name).strip():
            return EnvelopeResult(ok=False, reason="missing_name")
        if spec.subtypes is not None and subtype is None:
            return EnvelopeResult(ok=False, reason="missing_subtype")
        if (
            spec.subtypes is not None
            and subtype is not None
            and subtype not in spec.subtypes
        ):
            return EnvelopeResult(ok=False, reason="unknown_subtype")

    return EnvelopeResult(ok=True)


def _validate_edge_envelope(
    *,
    type: str,
    source_type: str | None,
    target_type: str | None,
    semantic_type: str | None,
) -> EnvelopeResult:
    """Check an edge.

    Facts are islands, so no edge may start or end at one.
    """

    spec = EDGE_REGISTRY.get(type)
    if spec is None:
        return EnvelopeResult(ok=False, reason="unknown_type")

    if source_type in _FORBIDDEN_EDGE_ENDPOINT_TYPES or (
        target_type in _FORBIDDEN_EDGE_ENDPOINT_TYPES
    ):
        return EnvelopeResult(ok=False, reason="fact_endpoint_disallowed")

    if source_type is None or target_type is None:
        return EnvelopeResult(ok=False, reason="missing_endpoint_type")

    if type == "related_to":
        if semantic_type is None:
            return EnvelopeResult(ok=False, reason="missing_semantic_type")
        rel_spec = RELATION_SEMANTICS.get(semantic_type)
        if rel_spec is None:
            return EnvelopeResult(ok=False, reason="unknown_semantic")
        if (source_type, target_type) not in rel_spec.allowed_pairs:
            return EnvelopeResult(ok=False, reason="disallowed_pair")
        return EnvelopeResult(ok=True)

    if semantic_type is not None:
        return EnvelopeResult(ok=False, reason="semantic_on_non_related_to")

    if (source_type, target_type) not in spec.allowed_pairs:
        return EnvelopeResult(ok=False, reason="disallowed_pair")

    return EnvelopeResult(ok=True)


def get_node_property_schemas(
    *, type: str, subtype: str | None
) -> tuple[type[BaseModel] | None, type[BaseModel] | None]:
    """Return ``(parent_schema, extras_schema)`` for a node row."""

    parent = NODE_REGISTRY.get(type)
    parent_schema = parent.properties_schema if parent is not None else None
    extras_schema: type[BaseModel] | None = None
    if subtype is not None:
        extras_schema = SUBTYPE_EXTRAS.get((type, subtype))
    return parent_schema, extras_schema


def get_edge_property_schema(
    *, type: str, semantic_type: str | None
) -> type[BaseModel] | None:
    if type == "related_to":
        if semantic_type is None:
            return None
        rel_spec = RELATION_SEMANTICS.get(semantic_type)
        if rel_spec is None:
            return None
        return rel_spec.properties_schema

    spec = EDGE_REGISTRY.get(type)
    if spec is None:
        return None
    return spec.properties_schema
