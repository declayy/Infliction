import unittest

from schema_validation import validate_json_schema, validate_schema_definition


class JsonSchemaValidationTests(unittest.TestCase):
    def test_schema_definition_accepts_local_definitions_and_custom_annotations(self):
        schema = {"$defs": {"name": {"type": "string"}},
                  "$ref": "#/$defs/name"}
        self.assertEqual(validate_schema_definition(schema), "")
        self.assertEqual(validate_schema_definition({
            "type": "string", "format": "date-time",
        }), "")
        missing_ref = {"$ref": "#/$defs/missing"}
        self.assertEqual(validate_schema_definition(missing_ref), "")
        self.assertIn("nicht verfügbar", validate_json_schema({}, missing_ref))

    def test_validates_nested_objects_and_array_items(self):
        schema = {
            "type": "object",
            "properties": {
                "procedures": {
                    "type": "array",
                    "items": {"type": "object", "required": ["name"],
                              "properties": {"name": {"type": "string"}}},
                },
            },
            "required": ["procedures"],
        }
        self.assertEqual(validate_json_schema({
            "procedures": [{"name": "FUN_1"}],
        }, schema), "")
        self.assertIn("procedures[0].name", validate_json_schema({
            "procedures": [{}],
        }, schema))

    def test_validates_anyof_and_local_reference(self):
        schema = {
            "$defs": {"positive": {"type": "integer", "minimum": 1}},
            "anyOf": [
                {"type": "string", "minLength": 3},
                {"$ref": "#/$defs/positive"},
            ],
        }
        self.assertEqual(validate_json_schema(4, schema), "")
        self.assertEqual(validate_json_schema("ready", schema), "")
        self.assertNotEqual(validate_json_schema(0, schema), "")

    def test_rejects_invalid_structured_output_without_failing_tool_process(self):
        schema = {"type": "object", "additionalProperties": False,
                  "properties": {"success": {"type": "boolean"}}}
        self.assertIn("zusaetzliche", validate_json_schema({"success": True, "extra": 1}, schema))

    def test_rejects_non_progressing_circular_reference_without_recursing_forever(self):
        error = validate_json_schema({}, {"$ref": "#"})
        self.assertIn("zyklische Referenz", error)

    def test_recursive_reference_validates_finite_nested_instances(self):
        schema = {
            "$defs": {
                "node": {
                    "type": "object",
                    "properties": {
                        "name": {"type": "string"},
                        "next": {"$ref": "#/$defs/node"},
                    },
                },
            },
            "$ref": "#/$defs/node",
        }
        self.assertEqual(validate_json_schema({"name": "first", "next": {
            "name": "last",
        }}, schema), "")

    def test_malformed_pattern_is_reported_as_schema_error(self):
        error = validate_json_schema("value", {"type": "string", "pattern": "["})
        self.assertIn("ungueltiges pattern", error)

    def test_schema_definition_rejects_invalid_constraint_types_before_validation(self):
        invalid_schemas = [
            {"type": "number", "minimum": "ten"},
            {"type": "string", "minLength": True},
            {"type": "array", "maxItems": -1},
            {"type": "object", "required": ["name", "name"]},
            {"type": "number", "multipleOf": 0},
            {"type": "number", "exclusiveMaximum": float("inf")},
        ]
        for schema in invalid_schemas:
            with self.subTest(schema=schema):
                self.assertTrue(validate_schema_definition(schema))

    def test_invalid_numeric_schema_returns_error_instead_of_raising(self):
        error = validate_json_schema(1, {"type": "number", "minimum": "ten"})
        self.assertIn("Schema abgelehnt", error)

    def test_const_and_enum_distinguish_booleans_from_numbers(self):
        self.assertNotEqual(validate_json_schema(True, {"const": 1}), "")
        self.assertNotEqual(validate_json_schema(True, {"enum": [1]}), "")

    def test_unique_items_use_json_value_equality(self):
        self.assertNotEqual(validate_json_schema([1, 1.0], {
            "type": "array", "uniqueItems": True,
        }), "")
        self.assertEqual(validate_json_schema([True, 1], {
            "type": "array", "uniqueItems": True,
        }), "")

    def test_enum_definition_rejects_duplicate_json_values(self):
        error = validate_schema_definition({"enum": [1, 1.0]})
        self.assertIn("eindeutig", error)

    def test_draft_2020_12_dependent_schemas_and_unevaluated_properties(self):
        schema = {
            "$schema": "https://json-schema.org/draft/2020-12/schema",
            "type": "object",
            "properties": {"name": {"type": "string"}},
            "dependentSchemas": {
                "admin": {"required": ["role"]},
            },
            "unevaluatedProperties": False,
        }
        self.assertEqual(validate_json_schema({"name": "Ada"}, schema), "")
        self.assertIn("role", validate_json_schema({"admin": True}, schema))
        self.assertIn("unevaluated", validate_json_schema({"other": 1}, schema))

    def test_draft_2020_12_dynamic_reference_resolves_recursive_nodes(self):
        schema = {
            "$schema": "https://json-schema.org/draft/2020-12/schema",
            "$id": "https://example.invalid/tree",
            "$dynamicAnchor": "node",
            "type": "object",
            "properties": {
                "children": {
                    "type": "array",
                    "items": {"$dynamicRef": "#node"},
                },
            },
        }
        self.assertEqual(validate_json_schema({"children": [{"children": []}]}, schema), "")
        self.assertIn("type", validate_json_schema({"children": [{"children": [3]}]}, schema))

    def test_formats_are_annotations_by_default_and_can_be_asserted(self):
        schema = {"type": "string", "format": "email"}
        self.assertEqual(validate_json_schema("not-an-email", schema), "")
        self.assertIn("format", validate_json_schema(
            "not-an-email", schema, assert_formats=True,
        ))
        time_schema = {"type": "string", "format": "time"}
        self.assertIn("format", validate_json_schema(
            "23:59:60Z", time_schema, assert_formats=True,
        ))
        self.assertEqual(validate_json_schema(
            "08:30:06z", time_schema, assert_formats=True,
        ), "")
        self.assertIn("format", validate_json_schema(
            "08:30:06", time_schema, assert_formats=True,
        ))
        self.assertEqual(validate_json_schema(
            r"(?<=foo|foobar)bar", {"type": "string", "format": "regex"},
            assert_formats=True,
        ), "")

    def test_external_references_never_trigger_network_fetch(self):
        error = validate_json_schema(1, {"$ref": "https://example.invalid/schema"})
        self.assertTrue(error)
        self.assertNotIn("https://", error)

    def test_preloaded_external_resources_resolve_without_network_access(self):
        schema = {"$ref": "https://schemas.example.invalid/common.json#/$defs/name"}
        resources = {
            "https://schemas.example.invalid/common.json": {
                "$schema": "https://json-schema.org/draft/2020-12/schema",
                "$id": "https://schemas.example.invalid/common.json",
                "$defs": {"name": {"type": "string", "minLength": 2}},
            },
        }
        self.assertEqual(validate_json_schema("Ada", schema, resources=resources), "")
        self.assertIn("string", validate_json_schema(5, schema, resources=resources))

    def test_unknown_schema_dialect_is_rejected_instead_of_silently_downgraded(self):
        error = validate_schema_definition({"$schema": "https://schemas.example.invalid/draft"})
        self.assertIn("nicht unterstützter JSON-Schema-Dialekt", error)

    def test_ecma_262_unicode_property_patterns(self):
        schema = {"type": "string", "pattern": r"^\p{Letter}+$"}
        self.assertEqual(validate_json_schema("éclair", schema), "")
        self.assertIn("does not match", validate_json_schema("name7", schema))
        object_schema = {"patternProperties": {r"^\p{Letter}+$": {"type": "integer"}}}
        self.assertEqual(validate_json_schema({"nom": 1}, object_schema), "")
        self.assertIn("integer", validate_json_schema({"nom": "x"}, object_schema))

    def test_ecma_pattern_properties_are_excluded_from_additional_properties(self):
        schema = {
            "$schema": "https://json-schema.org/draft/2020-12/schema",
            "patternProperties": {r"^\p{Letter}+$": {"type": "integer"}},
            "additionalProperties": False,
        }
        self.assertEqual(validate_json_schema({"nom": 1}, schema), "")
        self.assertIn("zusaetzliche", validate_json_schema({"name7": 1}, schema))

    def test_time_format_rejects_leap_seconds(self):
        schema = {"type": "string", "format": "time"}
        for value in ("23:59:60Z", "01:29:60+01:30", "15:59:60-08:00"):
            with self.subTest(value=value):
                self.assertIn("format", validate_json_schema(value, schema, assert_formats=True))

    def test_date_time_format_supports_leap_seconds_and_rfc9557_annotations(self):
        schema = {"type": "string", "format": "date-time"}
        valid = (
            "1998-12-31T23:59:60Z",
            "1998-12-31T15:59:60.123-08:00",
            "2022-07-08T00:14:07Z[Europe/London]",
            "2022-07-08T00:14:07+01:00[Europe/Paris]",
            "2022-07-08T00:14:07Z[u-ca=chinese]",
            "2022-07-08T00:14:07Z[Europe/London][u-ca=chinese][x-foo=bar-baz]",
        )
        for value in valid:
            with self.subTest(value=value):
                self.assertEqual(validate_json_schema(value, schema, assert_formats=True), "")
        invalid = (
            "1998-12-31T23:58:60Z",
            "1985-04-12T23:20:50Z\n",
            "2022-07-08T00:14:07Z[Europe/London",
            "2022-07-08T00:14:07Z[Europe/.]",
            "2022-07-08T00:14:07Z[U-CA=chinese]",
            "2022-07-08T00:14:07Z[Europe/London][Europe/Paris]",
            "1963-06-1৪T00:00:00Z",
            "1963-06-11T0৪:00:00Z",
        )
        for value in invalid:
            with self.subTest(value=value):
                self.assertIn("format", validate_json_schema(value, schema, assert_formats=True))

    def test_custom_2020_12_vocabulary_can_omit_validation_semantics(self):
        meta_uri = "https://schemas.example.invalid/no-validation"
        resources = {
            meta_uri: {
                "$schema": "https://json-schema.org/draft/2020-12/schema",
                "$id": meta_uri,
                "$vocabulary": {
                    "https://json-schema.org/draft/2020-12/vocab/core": True,
                    "https://json-schema.org/draft/2020-12/vocab/applicator": True,
                },
                "$dynamicAnchor": "meta",
                "allOf": [
                    {"$ref": "https://json-schema.org/draft/2020-12/meta/applicator"},
                    {"$ref": "https://json-schema.org/draft/2020-12/meta/core"},
                ],
            },
        }
        schema = {
            "$schema": meta_uri,
            "properties": {"count": {"minimum": 10}},
        }
        self.assertEqual(validate_json_schema({"count": 1}, schema, resources=resources), "")

    def test_draft_2019_unevaluated_properties_respects_additional_properties(self):
        schema = {
            "$schema": "https://json-schema.org/draft/2019-09/schema",
            "type": "object",
            "properties": {"name": {"type": "string"}},
            "additionalProperties": {"type": "string"},
            "unevaluatedProperties": False,
        }
        self.assertEqual(validate_json_schema({"name": "Ada", "note": "ok"}, schema), "")
        self.assertNotEqual(validate_json_schema({"name": "Ada", "note": 1}, schema), "")

    def test_supports_draft_07_and_conditionals(self):
        schema = {
            "$schema": "http://json-schema.org/draft-07/schema#",
            "if": {"properties": {"kind": {"const": "file"}}},
            "then": {"required": ["path"]},
            "else": {"required": ["url"]},
        }
        self.assertEqual(validate_json_schema({"kind": "file", "path": "a"}, schema), "")
        self.assertIn("path", validate_json_schema({"kind": "file"}, schema))


if __name__ == "__main__":
    unittest.main()
