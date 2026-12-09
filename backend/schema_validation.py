from __future__ import annotations

import copy
import math
import re
from datetime import datetime, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import ecma_regex
from ecma_regex import EcmaRegexError
from jsonschema import (
    Draft4Validator, Draft6Validator, Draft7Validator,
    Draft201909Validator, Draft202012Validator, FormatChecker,
    ValidationError, validators,
)
from jsonschema.exceptions import SchemaError
from jsonschema._legacy_keywords import lookup_recursive_ref
from referencing import Registry
from referencing.exceptions import Unresolvable
from referencing import Resource
from referencing.jsonschema import DRAFT201909, DRAFT202012, DRAFT4, DRAFT6, DRAFT7
from jsonschema_specifications import REGISTRY as _BUILTIN_REGISTRY


_FORMAT_CHECKER = FormatChecker()
_LOCAL_REGISTRY = _BUILTIN_REGISTRY
_VALIDATION_VOCABULARIES = {
    "https://json-schema.org/draft/2019-09/vocab/validation",
    "https://json-schema.org/draft/2020-12/vocab/validation",
}
_VALIDATION_KEYWORDS = {
    "type", "const", "enum", "multipleOf", "maximum", "exclusiveMaximum",
    "minimum", "exclusiveMinimum", "maxLength", "minLength", "pattern",
    "maxItems", "minItems", "uniqueItems", "maxContains", "minContains",
    "maxProperties", "minProperties", "required", "dependentRequired",
}


def _check_ecma_regex(value: str) -> bool:
    try:
        ecma_regex.compile(value, backend="regex")
        return True
    except EcmaRegexError:
        return False


_FORMAT_CHECKER.checks("regex")(_check_ecma_regex)


_LEAP_SECOND_DATES = {
    "1972-06-30", "1972-12-31", "1973-12-31", "1974-12-31",
    "1975-12-31", "1976-12-31", "1977-12-31", "1978-12-31",
    "1979-12-31", "1981-06-30", "1982-06-30", "1983-06-30",
    "1985-06-30", "1987-12-31", "1989-12-31", "1990-12-31",
    "1992-06-30", "1993-06-30", "1994-06-30", "1995-12-31",
    "1997-06-30", "1998-12-31", "2005-12-31", "2008-12-31",
    "2012-06-30", "2015-06-30", "2016-12-31",
}


def _check_rfc3339_datetime(value: str) -> bool:
    match = re.fullmatch(
        r"([0-9]{4}-[0-9]{2}-[0-9]{2})[Tt]([0-9]{2}):([0-9]{2}):([0-9]{2})"
        r"(?:\.([0-9]+))?([Zz]|[+-][0-9]{2}:[0-9]{2})(.*)",
        value,
    )
    if match is None:
        return False
    date_text, hour_text, minute_text, second_text, fraction, offset_text, suffix = match.groups()
    if offset_text.lower() == "z":
        offset = timezone.utc
        offset_seconds = 0
    else:
        offset_hour, offset_minute = int(offset_text[1:3]), int(offset_text[4:6])
        if offset_hour > 23 or offset_minute > 59:
            return False
        offset_seconds = (offset_hour * 3600 + offset_minute * 60)
        if offset_text[0] == "-":
            offset_seconds = -offset_seconds
        offset = timezone(timedelta(seconds=offset_seconds))
    second = int(second_text)
    try:
        local = datetime(
            *(int(part) for part in date_text.split("-")),
            int(hour_text), int(minute_text), min(second, 59),
            tzinfo=offset,
        )
    except ValueError:
        return False
    if second > 60:
        return False
    if second == 60:
        utc = local.astimezone(timezone.utc)
        if (utc.strftime("%Y-%m-%d") not in _LEAP_SECOND_DATES
                or (utc.hour, utc.minute, utc.second) != (23, 59, 59)):
            return False
    if not suffix:
        return True
    cursor = 0
    zone_seen = False
    keys_seen = set()
    while cursor < len(suffix):
        annotation = re.match(r"\[(!?)([^\[\]]+)\]", suffix[cursor:])
        if annotation is None:
            return False
        content = annotation.group(2)
        cursor += annotation.end()
        key_value = re.fullmatch(r"([a-z0-9-]+)=([a-z0-9._+/-]+)", content)
        if key_value:
            key = key_value.group(1)
            if key in keys_seen:
                return False
            keys_seen.add(key)
            continue
        if zone_seen or keys_seen:
            return False
        if re.fullmatch(r"[+-]\d{2}:\d{2}", content):
            zone_hour, zone_minute = int(content[1:3]), int(content[4:6])
            if zone_hour > 23 or zone_minute > 59:
                return False
        else:
            try:
                ZoneInfo(content)
            except (ZoneInfoNotFoundError, ValueError):
                return False
        zone_seen = True
    return True


_FORMAT_CHECKER.checks("date-time")(_check_rfc3339_datetime)


def _check_rfc3339_time(value: str) -> bool:
    match = re.fullmatch(
        r"(?:[01][0-9]|2[0-3]):[0-5][0-9]:[0-5][0-9](?:\.[0-9]+)?"
        r"(?:[Zz]|[+-](?:[01][0-9]|2[0-3]):[0-5][0-9])",
        value,
    )
    return match is not None


_FORMAT_CHECKER.checks("time")(_check_rfc3339_time)


def _ecma_pattern(validator, pattern, instance, schema):
    if not validator.is_type(instance, "string"):
        return
    try:
        matched = ecma_regex.compile(pattern, backend="regex").search(instance)
    except EcmaRegexError as error:
        yield ValidationError(f"pattern is not a valid ECMA-262 expression: {error}")
        return
    if not matched:
        yield ValidationError(f"{instance!r} does not match {pattern!r}")


def _ecma_pattern_properties(validator, pattern_properties, instance, schema):
    if not validator.is_type(instance, "object"):
        return
    for pattern, subschema in pattern_properties.items():
        try:
            compiled = ecma_regex.compile(pattern, backend="regex")
        except EcmaRegexError as error:
            yield ValidationError(f"patternProperties key is not a valid ECMA-262 expression: {error}")
            continue
        for name, value in instance.items():
            if compiled.search(name):
                yield from validator.descend(value, subschema, path=name, schema_path=pattern)


def _ecma_additional_properties(validator, additional_schema, instance, schema):
    if not validator.is_type(instance, "object"):
        return
    known = set(schema.get("properties", {}))
    patterns = [
        ecma_regex.compile(pattern, backend="regex")
        for pattern in schema.get("patternProperties", {})
    ]
    for name, value in instance.items():
        if name in known or any(pattern.search(name) for pattern in patterns):
            continue
        if additional_schema is False:
            yield ValidationError(
                f"Additional properties are not allowed ({name!r})",
                validator="additionalProperties",
                validator_value=additional_schema,
                instance=instance,
                schema=schema,
                path=[name],
                schema_path=["additionalProperties", name],
            )
            continue
        yield from validator.descend(
            value, additional_schema, path=name, schema_path=name,
        )


def _unevaluated_properties(validator, unevaluated_schema, instance, schema):
    if not validator.is_type(instance, "object"):
        return
    evaluated = _find_evaluated_properties(
        validator.evolve(schema=schema), instance, schema,
    )
    errors = []
    for name, value in instance.items():
        if name in evaluated:
            continue
        child_validator = validator.evolve(schema=schema)
        errors.extend(child_validator.descend(
            value, unevaluated_schema, path=name, schema_path=name,
        ))
    if not errors:
        return
    if unevaluated_schema is False:
        names = ", ".join(repr(name) for name in sorted(
            {error.path[-1] for error in errors if error.path}, key=str,
        ))
        yield ValidationError(f"Unevaluated properties are not allowed ({names} unexpected)")
    else:
        yield ValidationError(
            "Unevaluated properties are not valid under the given schema",
            context=errors,
        )


def _find_evaluated_properties(validator, instance, schema, seen=frozenset()):
    if not isinstance(schema, dict):
        return []
    marker = (id(schema), id(instance), getattr(validator._resolver, "_base_uri", ""))
    if marker in seen:
        return []
    seen = seen | {marker}
    evaluated = []
    ref = schema.get("$ref")
    if isinstance(ref, str):
        resolved = validator._resolver.lookup(ref)
        evaluated.extend(_find_evaluated_properties(
            validator.evolve(schema=resolved.contents, _resolver=resolved.resolver),
            instance, resolved.contents, seen,
        ))
    dynamic_ref = schema.get("$dynamicRef")
    if isinstance(dynamic_ref, str):
        resolved = validator._resolver.lookup(dynamic_ref)
        evaluated.extend(_find_evaluated_properties(
            validator.evolve(schema=resolved.contents, _resolver=resolved.resolver),
            instance, resolved.contents, seen,
        ))
    if "$recursiveRef" in schema:
        resolved = lookup_recursive_ref(validator._resolver)
        evaluated.extend(_find_evaluated_properties(
            validator.evolve(schema=resolved.contents, _resolver=resolved.resolver),
            instance, resolved.contents, seen,
        ))
    if isinstance(schema.get("properties"), dict):
        evaluated.extend(schema["properties"].keys() & instance.keys())
    for keyword in ("additionalProperties", "unevaluatedProperties"):
        subschema = schema.get(keyword)
        if subschema is None:
            continue
        for name, value in instance.items():
            if validator.evolve(schema=subschema).is_valid(value):
                evaluated.append(name)
    patterns = schema.get("patternProperties")
    if isinstance(patterns, dict):
        compiled = [(ecma_regex.compile(pattern, backend="regex"), pattern)
                    for pattern in patterns]
        evaluated.extend(
            name for name in instance
            if any(pattern.search(name) for pattern, _ in compiled)
        )
    for keyword in ("dependentSchemas",):
        dependencies = schema.get(keyword)
        if isinstance(dependencies, dict):
            for name, subschema in dependencies.items():
                if name in instance:
                    evaluated.extend(_find_evaluated_properties(
                        validator.evolve(schema=subschema), instance, subschema, seen,
                    ))
    for keyword in ("allOf", "oneOf", "anyOf"):
        for subschema in schema.get(keyword, []):
            if validator.evolve(schema=subschema).is_valid(instance):
                evaluated.extend(_find_evaluated_properties(
                    validator.evolve(schema=subschema), instance, subschema, seen,
                ))
    condition = schema.get("if")
    if condition is not None:
        if validator.evolve(schema=condition).is_valid(instance):
            evaluated.extend(_find_evaluated_properties(
                validator.evolve(schema=condition), instance, condition, seen,
            ))
            branch = schema.get("then")
        else:
            branch = schema.get("else")
        if branch is not None:
            evaluated.extend(_find_evaluated_properties(
                validator.evolve(schema=branch), instance, branch, seen,
            ))
    return evaluated


_ECMA_VALIDATORS = {
    base: validators.extend(
        base,
        {
            "pattern": _ecma_pattern,
            "patternProperties": _ecma_pattern_properties,
            "additionalProperties": _ecma_additional_properties,
            **({"unevaluatedProperties": _unevaluated_properties}
               if base in {Draft201909Validator, Draft202012Validator} else {}),
        },
    )
    for base in (Draft4Validator, Draft6Validator, Draft7Validator, Draft201909Validator, Draft202012Validator)
}
_REFERENCING_SPECIFICATIONS = {
    Draft4Validator: DRAFT4,
    Draft6Validator: DRAFT6,
    Draft7Validator: DRAFT7,
    Draft201909Validator: DRAFT201909,
    Draft202012Validator: DRAFT202012,
}


def _validator_for(schema: Any, resources: dict[str, Any] | None = None):
    if isinstance(schema, dict) and "$schema" in schema:
        validator = validators.validator_for(schema, default=None)
        if validator is None:
            if schema["$schema"] in (resources or {}):
                validator = Draft202012Validator
            else:
                raise ValueError(f"nicht unterstützter JSON-Schema-Dialekt: {schema['$schema']}")
        return _ECMA_VALIDATORS.get(validator, validator)
    return _ECMA_VALIDATORS[Draft202012Validator]


def validate_schema_definition(
    schema: Any, path: str = "$", *, depth: int = 0, root: Any = None,
    resources: dict[str, Any] | None = None,
) -> str:
    if not isinstance(schema, (dict, bool)):
        return f"{path}: Schema muss ein Objekt oder Boolean sein"
    custom_dialect = (
        isinstance(schema, dict)
        and "$schema" in schema
        and validators.validator_for(schema, default=None) is None
        and schema["$schema"] in (resources or {})
    )
    if not custom_dialect or _has_validation_vocabulary(schema, resources):
        for schema_path, current in _walk_schemas(schema):
            if not isinstance(current, dict):
                continue
            enum = current.get("enum")
            if isinstance(enum, list) and any(
                _json_equal(item, previous)
                for index, item in enumerate(enum)
                for previous in enum[:index]
            ):
                return f"{_format_path(path, schema_path)}.enum: Werte müssen eindeutig sein"
    try:
        validator = _validator_for(schema, resources)
        if not custom_dialect:
            meta_schema = validator.META_SCHEMA
            meta_validator = _validator_for(meta_schema, resources)(
                meta_schema,
                registry=_LOCAL_REGISTRY,
                format_checker=_FORMAT_CHECKER,
            )
            meta_error = next(meta_validator.iter_errors(schema), None)
            if meta_error is not None:
                raise SchemaError.create_from(meta_error)
        meta_schema = (resources or {}).get(schema.get("$schema")) if isinstance(schema, dict) else None
        if isinstance(meta_schema, dict):
            registry = _build_registry(resources, _reference_specification(meta_schema, resources))
            meta_validator = _validator_for(meta_schema, resources)(
                meta_schema, registry=registry, format_checker=_FORMAT_CHECKER,
            )
            meta_error = next(meta_validator.iter_errors(schema), None)
            if meta_error is not None:
                return (f"{_format_path(path, meta_error.absolute_path)}: "
                        f"ungültiges JSON-Schema: {meta_error.message}")
    except (SchemaError, TypeError, ValueError) as error:
        message = getattr(error, "message", str(error))
        error_path = _format_path(path, getattr(error, "absolute_path", ()))
        if getattr(error, "validator", None) == "pattern":
            return f"{error_path}: ungueltiges pattern"
        if getattr(error, "validator_value", None) == "regex":
            return f"{error_path}: ungueltiges pattern"
        if getattr(error, "validator", None) == "enum":
            return f"{error_path}: enum-Werte müssen eindeutig sein"
        return f"{error_path}: ungültiges JSON-Schema: {message}"
    schema_nodes = (
        _walk_schemas(schema)
        if not custom_dialect or _has_validation_vocabulary(schema, resources)
        else ()
    )
    for schema_path, current in schema_nodes:
        if not isinstance(current, dict):
            continue
        for keyword in ("minimum", "maximum", "exclusiveMinimum", "exclusiveMaximum", "multipleOf"):
            number = current.get(keyword)
            if isinstance(number, (int, float)) and not isinstance(number, bool):
                if not math.isfinite(number) or (keyword == "multipleOf" and number <= 0):
                    return f"{_format_path(path, schema_path)}.{keyword}: ungültiger Zahlenwert"
        enum = current.get("enum")
        if isinstance(enum, list) and any(
            _json_equal(item, previous)
            for index, item in enumerate(enum)
            for previous in enum[:index]
        ):
            return f"{_format_path(path, schema_path)}.enum: Werte müssen eindeutig sein"
    return ""


def validate_json_schema(
    value: Any, schema: dict[str, Any] | bool, path: str = "$", root=None, *,
    _active_refs: frozenset[tuple[str, str]] | None = None,
    resources: dict[str, Any] | None = None,
    assert_formats: bool = False,
) -> str:
    schema_error = validate_schema_definition(schema, path, resources=resources)
    if schema_error:
        return f"Schema abgelehnt: {schema_error}"
    try:
        validator_type = _validator_for(schema, resources)
        registry = _build_registry(resources, _reference_specification(schema, resources))
        effective_schema = _apply_vocabulary(schema, resources)
        validator = validator_type(
            effective_schema,
            registry=registry,
            format_checker=_FORMAT_CHECKER if assert_formats else None,
        )
        error = next(validator.iter_errors(value), None)
    except RecursionError:
        return f"{path}: zyklische Referenz ohne Fortschritt"
    except Exception as error:
        cause = error.__cause__
        if isinstance(cause, Unresolvable) or type(error).__name__ in {
                "Unresolvable", "NoSuchResource", "Unretrievable",
        }:
            return f"{path}: externe oder unbekannte Schema-Referenz nicht verfügbar"
        message = getattr(error, "message", str(error))
        return f"{path}: Schema konnte nicht ausgewertet werden: {message}"
    if error is None:
        return ""
    error_path = _format_path(path, error.absolute_path)
    if error.validator == "additionalProperties":
        return f"{error_path}: zusaetzliche Eigenschaft nicht erlaubt"
    if error.validator == "unevaluatedProperties":
        return f"{error_path}: unevaluated Eigenschaft nicht erlaubt"
    if error.validator == "required":
        missing = _missing_required(error)
        return f"{error_path}.{missing}: erforderlicher Wert fehlt" if missing else f"{error_path}: {error.message}"
    if error.validator == "format":
        return f"{error_path}: Wert verletzt format {error.validator_value!r}"
    return f"{error_path}: {error.message}"


def _format_path(base: str, parts) -> str:
    result = base
    for part in parts:
        if isinstance(part, int):
            result += f"[{part}]"
        elif isinstance(part, str) and part.isidentifier():
            result += f".{part}"
        else:
            result += f"[{part!r}]"
    return result


def _missing_required(error: ValidationError) -> str:
    required = error.validator_value
    instance = error.instance
    if isinstance(required, list) and isinstance(instance, dict):
        return next((name for name in required if name not in instance), "")
    return ""


def _build_registry(resources: dict[str, Any] | None, default_specification=DRAFT202012) -> Registry:
    registry = _LOCAL_REGISTRY
    for uri, schema in (resources or {}).items():
        if not isinstance(uri, str) or not uri:
            raise ValueError("Referenzressourcen benötigen eine nicht-leere URI")
        if not isinstance(schema, (dict, bool)):
            raise ValueError(f"Referenzressource {uri!r} ist kein JSON-Schema")
        registry = registry.with_resource(
            uri,
            Resource.from_contents(
                _apply_vocabulary(schema, resources),
                    default_specification=default_specification,
            ),
        )
    return registry


def _reference_specification(schema: Any, resources: dict[str, Any] | None):
    try:
        validator_type = validators.validator_for(schema, default=None)
    except TypeError:
        validator_type = None
    if validator_type is None:
        return DRAFT202012
    return _REFERENCING_SPECIFICATIONS.get(validator_type, DRAFT202012)


def _apply_vocabulary(schema: Any, resources: dict[str, Any] | None):
    if not isinstance(schema, dict):
        return schema
    meta = (resources or {}).get(schema.get("$schema"))
    vocabulary = meta.get("$vocabulary") if isinstance(meta, dict) else None
    if not isinstance(vocabulary, dict) or _VALIDATION_VOCABULARIES & vocabulary.keys():
        return schema
    return _strip_validation_vocabulary(schema)


def _has_validation_vocabulary(schema: Any, resources: dict[str, Any] | None) -> bool:
    if not isinstance(schema, dict):
        return True
    meta = (resources or {}).get(schema.get("$schema"))
    vocabulary = meta.get("$vocabulary") if isinstance(meta, dict) else None
    return not isinstance(vocabulary, dict) or bool(_VALIDATION_VOCABULARIES & vocabulary.keys())


def _strip_validation_vocabulary(schema: Any):
    if isinstance(schema, bool) or not isinstance(schema, dict):
        return schema
    result = {}
    for keyword, value in schema.items():
        if keyword in _VALIDATION_KEYWORDS:
            continue
        if keyword in {"properties", "patternProperties", "$defs", "definitions", "dependentSchemas"} and isinstance(value, dict):
            result[keyword] = {
                name: _strip_validation_vocabulary(child)
                for name, child in value.items()
            }
        elif keyword in {"allOf", "anyOf", "oneOf", "prefixItems"} and isinstance(value, list):
            result[keyword] = [_strip_validation_vocabulary(child) for child in value]
        elif keyword in {
            "items", "additionalItems", "additionalProperties", "unevaluatedItems",
            "unevaluatedProperties", "not", "if", "then", "else", "contains",
            "propertyNames", "contentSchema",
        }:
            result[keyword] = _strip_validation_vocabulary(value)
        elif keyword == "dependencies" and isinstance(value, dict):
            result[keyword] = {
                name: _strip_validation_vocabulary(child)
                if isinstance(child, (dict, bool)) else child
                for name, child in value.items()
            }
        else:
            result[keyword] = copy.deepcopy(value)
    return result


def _walk_schemas(schema: Any, path: tuple[Any, ...] = ()):
    yield path, schema
    if isinstance(schema, dict):
        for key, value in schema.items():
            if key in {"properties", "patternProperties", "$defs", "definitions", "dependentSchemas"} and isinstance(value, dict):
                for name, child in value.items():
                    yield from _walk_schemas(child, (*path, key, name))
            elif key in {"allOf", "anyOf", "oneOf", "prefixItems"} and isinstance(value, list):
                for index, child in enumerate(value):
                    yield from _walk_schemas(child, (*path, key, index))
            elif key in {
                "items", "additionalProperties", "unevaluatedItems",
                "unevaluatedProperties", "not", "if", "then", "else",
                "contains", "propertyNames", "contentSchema",
            }:
                yield from _walk_schemas(value, (*path, key))


def _json_equal(left: Any, right: Any) -> bool:
    if isinstance(left, bool) != isinstance(right, bool):
        return False
    if isinstance(left, (int, float)) and not isinstance(left, bool) and isinstance(right, (int, float)) and not isinstance(right, bool):
        return left == right
    if type(left) is not type(right):
        return False
    if isinstance(left, list):
        return len(left) == len(right) and all(_json_equal(a, b) for a, b in zip(left, right))
    if isinstance(left, dict):
        return left.keys() == right.keys() and all(_json_equal(left[key], right[key]) for key in left)
    return left == right
