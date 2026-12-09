"""Validated runtime registry for locally implemented agent tools."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable, Iterable

@dataclass(frozen=True)
class ToolRegistration:
    name: str
    schema: dict[str, Any]
    handler: Callable[..., Any]
    contract_version: int
    capabilities: frozenset[str]
    source: str = "builtin"
    provider_version: str | None = None
    provider_name: str | None = None
    tool_manifest_sha256: str | None = None
    trust_state: str = "local"
    rich_handler: Callable[..., Any] | None = None


class ToolRegistry:
    def __init__(
        self,
        schemas: Iterable[dict[str, Any]],
        handlers: dict[str, Callable[..., Any]],
        *,
        mutating: Iterable[str] = (),
        read_only: Iterable[str] = (),
        parallel_read: Iterable[str] = (),
        agent_context: Iterable[str] = (),
        contract_version: int = 1,
        validate_schemas: bool = True,
    ) -> None:
        schema_by_name: dict[str, dict[str, Any]] = {}
        for schema in schemas:
            name = self._validate_schema(schema, validate_definition=validate_schemas)
            if name in schema_by_name:
                raise ValueError(f"Doppeltes Tool-Schema: {name}")
            schema_by_name[name] = schema

        missing = schema_by_name.keys() - handlers.keys()
        orphaned = handlers.keys() - schema_by_name.keys()
        if missing or orphaned:
            details = []
            if missing:
                details.append("ohne Handler: " + ", ".join(sorted(missing)))
            if orphaned:
                details.append("ohne Schema: " + ", ".join(sorted(orphaned)))
            raise ValueError("Tool-Registry inkonsistent (" + "; ".join(details) + ")")

        mutating_names = set(mutating)
        readonly_names = set(read_only)
        parallel_names = set(parallel_read)
        context_names = set(agent_context)
        self._registrations = {
            name: ToolRegistration(
                name=name,
                schema=schema,
                handler=handlers[name],
                contract_version=max(1, int(contract_version)),
                capabilities=frozenset(
                    capability for capability, members in (
                        ("mutating", mutating_names),
                        ("read_only", readonly_names),
                        ("parallel_read", parallel_names),
                        ("agent_context", context_names),
                    ) if name in members
                ),
            )
            for name, schema in schema_by_name.items()
        }

    @classmethod
    def from_registrations(
        cls, registrations: Iterable[ToolRegistration],
    ) -> "ToolRegistry":
        registry = cls.__new__(cls)
        registry._registrations = {}
        for registration in registrations:
            if not isinstance(registration, ToolRegistration):
                raise TypeError("Tool-Registry-Eintrag hat einen ungueltigen Typ")
            if not registration.name or registration.name in registry._registrations:
                raise ValueError(f"Leerer oder doppelter Toolname: {registration.name!r}")
            schema_name = cls._validate_schema(registration.schema, validate_definition=True)
            if schema_name != registration.name:
                raise ValueError(f"Tool-Schema passt nicht zum Namen: {registration.name}")
            if not callable(registration.handler):
                raise ValueError(f"Tool-Handler ist nicht aufrufbar: {registration.name}")
            if registration.rich_handler is not None and not callable(registration.rich_handler):
                raise ValueError(f"Rich-Content-Handler ist nicht aufrufbar: {registration.name}")
            registry._registrations[registration.name] = registration
        return registry

    @staticmethod
    def _validate_schema(schema: Any, *, validate_definition: bool = True) -> str:
        function = schema.get("function") if isinstance(schema, dict) else None
        name = str(function.get("name") or "") if isinstance(function, dict) else ""
        if not name:
            raise ValueError("Tool-Schema ohne function.name")
        parameters = function.get("parameters")
        if not isinstance(parameters, dict):
            raise ValueError(f"Tool-Schema fuer {name} benoetigt function.parameters als JSON-Schema-Objekt")
        if validate_definition:
            from schema_validation import validate_schema_definition

            schema_error = validate_schema_definition(parameters, f"{name}.parameters")
            if schema_error:
                raise ValueError(f"Tool-Schema fuer {name} enthaelt ein ungueltiges JSON-Schema: {schema_error}")
        return name

    def get(self, name: str) -> ToolRegistration | None:
        return self._registrations.get(name)

    def all(self) -> tuple[ToolRegistration, ...]:
        return tuple(self._registrations.values())

    def names(self) -> tuple[str, ...]:
        return tuple(self._registrations)

    def validate_arguments(self, name: str, arguments: Any) -> str:
        registration = self.get(name)
        if registration is None:
            return f"Unbekanntes Tool: {name}"
        if not isinstance(arguments, dict):
            return f"arguments: erwartet object, erhalten {type(arguments).__name__}"
        parameters = registration.schema["function"]["parameters"]
        from schema_validation import validate_json_schema

        return validate_json_schema(arguments, parameters, "arguments")
