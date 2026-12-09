import json
import io
import sys
import tempfile
import unittest
from unittest.mock import patch
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import symbol_retrieval
from symbol_retrieval import find_symbol
from tools import Workspace, run_tool


class AstInspectionTests(unittest.TestCase):
    def test_inspect_ast_lists_source_ranges_and_error_nodes_with_paging(self):
        with tempfile.TemporaryDirectory() as temp:
            source = Path(temp, "sample.py")
            source.write_text("# 🖤\ndef run():\n    return 1\ndef broken(:\n", encoding="utf-8")
            Path(temp, "same.py").write_bytes(source.read_bytes())
            workspace = Workspace(temp)
            first = json.loads(symbol_retrieval.inspect_ast(workspace, "sample.py", limit=7))
            second = json.loads(symbol_retrieval.inspect_ast(
                workspace, "sample.py", offset=first["next_offset"], limit=7,
                snapshot=first["snapshot"],
            ))
            all_nodes = first["nodes"] + second["nodes"]
            page = second
            while page["more"]:
                page = json.loads(symbol_retrieval.inspect_ast(
                    workspace, "sample.py", offset=page["next_offset"], limit=7,
                    snapshot=first["snapshot"],
                ))
                all_nodes.extend(page["nodes"])

            self.assertTrue(first["success"], first)
            self.assertGreater(first["nodes_total"], first["returned"])
            self.assertTrue(first["more"])
            self.assertTrue(second["success"], second)
            self.assertTrue(first["parse_errors"])
            self.assertTrue(any(node["type"] == "ERROR" or node["missing"] for node in all_nodes))
            root = first["nodes"][0]
            self.assertEqual(root["type"], "module")
            self.assertIsNone(root["parent_index"])
            declaration = next(node for node in all_nodes if node["type"] == "function_definition")
            self.assertEqual(declaration["start_line"], 2)
            self.assertGreater(declaration["end_byte"], declaration["start_byte"])
            self.assertEqual(first["column_encoding"], "utf8_bytes")
            wrong_file = json.loads(symbol_retrieval.inspect_ast(
                workspace, "same.py", offset=7, limit=7, snapshot=first["snapshot"],
            ))

            source.write_text("def changed(): pass\n", encoding="utf-8")
            stale = json.loads(symbol_retrieval.inspect_ast(
                workspace, "sample.py", offset=second["next_offset"], limit=7,
                snapshot=first["snapshot"],
            ))

        self.assertFalse(stale["success"])
        self.assertEqual(stale["error_code"], "snapshot_changed")
        self.assertFalse(wrong_file["success"])
        self.assertEqual(wrong_file["error_code"], "snapshot_changed")

    def test_inspect_ast_reports_limits_and_unsupported_paths_explicitly(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "large.py").write_text("def run(): pass\n", encoding="utf-8")
            (root / "data.bin").write_bytes(b"not source")
            with patch.object(symbol_retrieval, "_MAX_FILE_BYTES", 1):
                large = json.loads(symbol_retrieval.inspect_ast(Workspace(temp), "large.py"))
            unsupported = json.loads(symbol_retrieval.inspect_ast(Workspace(temp), "data.bin"))
            directory = json.loads(symbol_retrieval.inspect_ast(Workspace(temp), "."))

        self.assertEqual(large["error_code"], "file_too_large")
        self.assertEqual(unsupported["error_code"], "unsupported_extension")
        self.assertEqual(directory["error_code"], "not_a_file")

    def test_inspect_ast_reports_node_cap_as_incomplete_without_false_total(self):
        with tempfile.TemporaryDirectory() as temp:
            Path(temp, "many.py").write_text("x = [1, 2, 3]\n", encoding="utf-8")
            with patch.object(symbol_retrieval, "_MAX_AST_NODES", 3):
                result = json.loads(symbol_retrieval.inspect_ast(Workspace(temp), "many.py"))

        self.assertTrue(result["success"], result)
        self.assertFalse(result["scan_complete"])
        self.assertIsNone(result["nodes_total"])
        self.assertIn("node_limit", result["incomplete_reasons"])

    def test_inspect_ast_is_registered_and_dispatched_as_read_only(self):
        from tools import TOOL_REGISTRY

        with tempfile.TemporaryDirectory() as temp:
            Path(temp, "sample.py").write_text("def run(): pass\n", encoding="utf-8")
            success, output = run_tool(
                Workspace(temp), "inspect_ast", {"path": "sample.py"},
            )
        registration = TOOL_REGISTRY.get("inspect_ast")
        self.assertTrue(success, output)
        self.assertTrue(json.loads(output)["success"])
        self.assertIn("read_only", registration.capabilities)


class FunctionRetrievalTests(unittest.TestCase):
    def test_code_index_fuzzy_query_ranks_similar_symbol_names(self):
        with tempfile.TemporaryDirectory() as temp:
            Path(temp, "service.py").write_text(
                "def calculateTotal(): pass\n"
                "def calculateTax(): pass\n"
                "def renderPage(): pass\n",
                encoding="utf-8",
            )
            result = json.loads(symbol_retrieval.code_index(
                Workspace(temp), fuzzy_query="calculteTotal", limit=5,
            ))

        self.assertTrue(result["success"], result)
        self.assertEqual(result["symbols"][0]["name"], "calculateTotal")
        self.assertIn("similarity", result["symbols"][0])
        self.assertGreater(result["symbols"][0]["similarity"], 0.8)
        self.assertGreaterEqual(
            result["symbols"][0]["similarity"],
            result["symbols"][1]["similarity"],
        )

    def test_code_index_fuzzy_pagination_is_bound_to_query_snapshot(self):
        with tempfile.TemporaryDirectory() as temp:
            Path(temp, "service.py").write_text(
                "def calculateTotal(): pass\n"
                "def calculateTax(): pass\n"
                "def calculateDiscount(): pass\n",
                encoding="utf-8",
            )
            workspace = Workspace(temp)
            first = json.loads(symbol_retrieval.code_index(
                workspace, fuzzy_query="calculate", fuzzy_min_score=0.4, limit=1,
            ))
            next_page = json.loads(symbol_retrieval.code_index(
                workspace, fuzzy_query="calculate", fuzzy_min_score=0.4,
                offset=1, limit=1, snapshot=first["snapshot"],
            ))
            changed_query = json.loads(symbol_retrieval.code_index(
                workspace, fuzzy_query="discount", fuzzy_min_score=0.4,
                offset=1, limit=1, snapshot=first["snapshot"],
            ))
            changed_threshold = json.loads(symbol_retrieval.code_index(
                workspace, fuzzy_query="calculate", fuzzy_min_score=0.4000001,
                offset=1, limit=1, snapshot=first["snapshot"],
            ))

        self.assertTrue(first["success"])
        self.assertTrue(next_page["success"], next_page)
        self.assertNotEqual(first["symbols"][0]["name"], next_page["symbols"][0]["name"])
        self.assertFalse(changed_query["success"])
        self.assertEqual(changed_query["error_code"], "snapshot_changed")
        self.assertFalse(changed_threshold["success"])
        self.assertEqual(changed_threshold["error_code"], "snapshot_changed")

    def test_code_index_rejects_unbounded_or_invalid_fuzzy_options(self):
        with tempfile.TemporaryDirectory() as temp:
            workspace = Workspace(temp)
            invalid_score = json.loads(symbol_retrieval.code_index(
                workspace, fuzzy_query="target", fuzzy_min_score=0,
            ))
            oversized_query = json.loads(symbol_retrieval.code_index(
                workspace, fuzzy_query="x" * 257,
            ))

        self.assertEqual(invalid_score["error_code"], "invalid_fuzzy_query")
        self.assertEqual(oversized_query["error_code"], "invalid_fuzzy_query")

    def test_code_index_marks_module_interfaces_with_language_specific_evidence(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "api.py").write_text(
                "__all__ = ['PublicApi']\n"
                "def PublicApi(): pass\n"
                "def private_helper(): pass\n"
                "def _hidden(): pass\n",
                encoding="utf-8",
            )
            (root / "dynamic_api.py").write_text(
                "__all__ = discover_exports()\n"
                "def maybe_public(): pass\n",
                encoding="utf-8",
            )
            (root / "service.py").write_text(
                "class PublicService:\n"
                "    def execute(self): pass\n"
                "    def _helper(self): pass\n",
                encoding="utf-8",
            )
            (root / "web.js").write_text(
                "export function start() {}\nfunction internal() {}\n"
                "export class Api { call() {} #hidden() {} }\n",
                encoding="utf-8",
            )
            (root / "web.ts").write_text(
                "export class TypedApi { public run() {} private helper() {} }\n",
                encoding="utf-8",
            )
            (root / "api.rs").write_text(
                "pub fn exposed() {}\nfn hidden() {}\n", encoding="utf-8",
            )
            (root / "service.go").write_text(
                "package service\nfunc Start() {}\nfunc helper() {}\n",
                encoding="utf-8",
            )
            (root / "Api.cs").write_text(
                "public class Api { public void RunCSharp() {} private void HiddenCSharp() {} }\n",
                encoding="utf-8",
            )
            (root / "Api.java").write_text(
                "public class Api { public void RunJava() {} private void HiddenJava() {} }\n",
                encoding="utf-8",
            )

            workspace = Workspace(temp)
            result = json.loads(symbol_retrieval.code_index(workspace))
            results = []
            symbols = []
            while True:
                results.append(result)
                symbols.extend(result.get("symbols", []))
                if not result.get("more"):
                    break
                result = json.loads(symbol_retrieval.code_index(
                    workspace, offset=result["next_offset"],
                    snapshot=result["snapshot"],
                ))

        self.assertTrue(all(result["success"] and result["scan_complete"] for result in results))
        self.assertIn("import edges", results[0]["module_mapping_scope"])
        by_name = {item["name"]: item for item in symbols}
        self.assertEqual(by_name["PublicApi"]["module_path"], "api.py")
        self.assertEqual(by_name["PublicApi"]["visibility"], "public")
        self.assertEqual(by_name["PublicApi"]["visibility_basis"], "python___all__")
        self.assertEqual(by_name["maybe_public"]["visibility"], "unknown")
        self.assertEqual(by_name["maybe_public"]["visibility_basis"], "dynamic_python___all__")
        self.assertEqual(by_name["private_helper"]["visibility"], "internal")
        self.assertEqual(by_name["_hidden"]["visibility_basis"], "python___all__")
        self.assertEqual(by_name["execute"]["visibility"], "public")
        self.assertEqual(by_name["execute"]["visibility_basis"], "python_member_convention")
        self.assertEqual(by_name["_helper"]["visibility"], "internal")
        self.assertEqual(by_name["start"]["visibility"], "public")
        self.assertEqual(by_name["start"]["visibility_basis"], "explicit_export")
        self.assertEqual(by_name["internal"]["visibility"], "unknown")
        self.assertEqual(by_name["call"]["visibility"], "public")
        self.assertEqual(by_name["#hidden"]["visibility"], "internal")
        self.assertEqual(by_name["run"]["visibility"], "public")
        self.assertEqual(by_name["helper"]["visibility"], "internal")
        self.assertEqual(by_name["exposed"]["visibility"], "public")
        self.assertEqual(by_name["exposed"]["visibility_basis"], "rust_pub_modifier")
        self.assertEqual(by_name["hidden"]["visibility"], "internal")
        self.assertEqual(by_name["Start"]["visibility"], "public")
        self.assertEqual(by_name["Start"]["visibility_basis"], "go_exported_name")
        self.assertEqual(by_name["helper"]["visibility"], "internal")
        self.assertEqual(by_name["RunCSharp"]["visibility"], "public")
        self.assertEqual(by_name["HiddenCSharp"]["visibility"], "internal")
        self.assertEqual(by_name["RunJava"]["visibility"], "public")
        self.assertEqual(by_name["HiddenJava"]["visibility"], "internal")

    def test_code_index_lists_paged_tree_sitter_definitions_and_detects_stale_snapshot(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "zeta.py").write_text(
                "class Zed:\n    def finish(self): pass\n", encoding="utf-8",
            )
            (root / "alpha.py").write_text(
                "def start(): pass\nclass Alpha: pass\n", encoding="utf-8",
            )

            first = json.loads(symbol_retrieval.code_index(
                Workspace(temp), limit=2,
            ))
            second = json.loads(symbol_retrieval.code_index(
                Workspace(temp), offset=first["next_offset"], limit=2,
                snapshot=first["snapshot"],
            ))

            self.assertTrue(first["success"])
            self.assertTrue(first["scan_complete"])
            self.assertEqual(first["symbols_total"], 4)
            self.assertIn(".py", first["supported_extensions"])
            self.assertEqual(
                [(row["path"], row["qualified_name"]) for row in first["symbols"]],
                [("alpha.py", "start"), ("alpha.py", "Alpha")],
            )
            self.assertEqual(
                [(row["path"], row["qualified_name"]) for row in second["symbols"]],
                [("zeta.py", "Zed"), ("zeta.py", "Zed.finish")],
            )
            self.assertFalse(second["more"])

            (root / "alpha.py").write_text(
                "def changed(): pass\nclass Alpha: pass\n", encoding="utf-8",
            )
            stale = json.loads(symbol_retrieval.code_index(
                Workspace(temp), offset=second["next_offset"], limit=2,
                snapshot=first["snapshot"],
            ))

        self.assertFalse(stale["success"])
        self.assertEqual(stale["error_code"], "snapshot_changed")

    def test_code_index_reuses_symbol_inventory_for_followup_pages(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "symbols.py").write_text(
                "def first(): pass\ndef second(): pass\ndef third(): pass\n",
                encoding="utf-8",
            )
            workspace = Workspace(temp)
            first = json.loads(symbol_retrieval.code_index(workspace, limit=1))

            with patch.object(symbol_retrieval, "_cached_parse", side_effect=AssertionError("reparsed source")):
                second = json.loads(symbol_retrieval.code_index(
                    workspace, offset=first["next_offset"], limit=1,
                    snapshot=first["snapshot"],
                ))

        self.assertTrue(second["success"])
        self.assertEqual(second["index_cache"], "hit")
        self.assertEqual(second["symbols"][0]["name"], "second")

    def test_code_index_reindexes_only_changed_source_files(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "stable.py").write_text("def stable(): pass\n", encoding="utf-8")
            changed = root / "changed.py"
            changed.write_text("def before(): pass\n", encoding="utf-8")
            workspace = Workspace(temp)

            first = json.loads(symbol_retrieval.code_index(workspace, limit=20))
            unchanged = json.loads(symbol_retrieval.code_index(workspace, limit=20))
            changed.write_text("def after(): pass\n", encoding="utf-8")
            updated = json.loads(symbol_retrieval.code_index(workspace, limit=20))
            (root / "stable.py").unlink()
            deleted = json.loads(symbol_retrieval.code_index(workspace, limit=20))

        self.assertTrue(first["success"])
        self.assertEqual(first["files_reindexed"], 2)
        self.assertEqual(first["files_reused"], 0)
        self.assertEqual(unchanged["files_reindexed"], 0)
        self.assertEqual(unchanged["files_reused"], 2)
        self.assertEqual(updated["files_reindexed"], 1)
        self.assertEqual(updated["files_reused"], 1)
        self.assertEqual(
            [row["qualified_name"] for row in updated["symbols"]],
            ["after", "stable"],
        )
        self.assertEqual(deleted["files_reindexed"], 0)
        self.assertEqual(deleted["files_reused"], 1)
        self.assertEqual(
            [row["qualified_name"] for row in deleted["symbols"]], ["after"],
        )

    def test_changed_source_is_parsed_incrementally_from_cached_tree(self):
        from tree_sitter_language_pack import get_parser

        with tempfile.TemporaryDirectory() as temp:
            source = Path(temp, "changed.py")
            source.write_text("# gothic 🖤\ndef before(): return 1\n", encoding="utf-8")
            workspace = Workspace(temp)
            real_parser = get_parser("python")
            old_trees = []

            class RecordingParser:
                def parse(self, content, old_tree=None):
                    old_trees.append(old_tree)
                    return (real_parser.parse(content) if old_tree is None
                            else real_parser.parse(content, old_tree))

            with patch.object(symbol_retrieval, "_parser", return_value=RecordingParser()):
                first = symbol_retrieval._cached_parse(
                    source, "python", source.read_bytes(), source.stat(),
                )
                source.write_text("# gothic 🖤\n\ndef after(): return 2\n", encoding="utf-8")
                second = symbol_retrieval._cached_parse(
                    source, "python", source.read_bytes(), source.stat(),
                )
                updated_source = source.read_bytes()

        self.assertFalse(first.root_node.has_error)
        self.assertFalse(second.root_node.has_error)
        self.assertIsNone(old_trees[0])
        self.assertIsNotNone(old_trees[1], old_trees)
        self.assertIn("after", second.root_node.text.decode("utf-8"))
        self.assertEqual(
            str(second.root_node),
            str(real_parser.parse(updated_source).root_node),
        )

    def test_code_index_compact_mode_fits_more_inventory_rows_per_page(self):
        with tempfile.TemporaryDirectory() as temp:
            Path(temp, "many.py").write_text(
                "".join(f"def function_{index:03d}(): return {index}\n" for index in range(150)),
                encoding="utf-8",
            )
            workspace = Workspace(temp)
            full = json.loads(symbol_retrieval.code_index(workspace, limit=100))
            compact = json.loads(symbol_retrieval.code_index(
                workspace, limit=100, detail="compact",
            ))
            compact_next = json.loads(symbol_retrieval.code_index(
                workspace, offset=compact["next_offset"], limit=100,
                snapshot=compact["snapshot"], detail="compact",
            ))

        self.assertTrue(compact["success"])
        self.assertGreater(compact["returned"], full["returned"])
        self.assertEqual(compact["detail_mode"], "compact")
        self.assertTrue(compact["more"])
        self.assertTrue(compact_next["success"])
        self.assertEqual(compact_next["index_cache"], "hit")
        self.assertEqual(compact["returned"] + compact_next["returned"], 150)
        self.assertEqual(compact["columns"], [
            "qualified_name", "kind", "path", "visibility", "visibility_basis", "start_line",
        ])
        self.assertEqual(len(compact["symbols"][0]), len(compact["columns"]))
        self.assertNotIn("signature", compact["columns"])

    def test_code_index_reports_incomplete_file_coverage_without_false_total(self):
        with tempfile.TemporaryDirectory() as temp:
            Path(temp, "a.py").write_text("def first(): pass\n", encoding="utf-8")
            Path(temp, "b.py").write_text("def second(): pass\n", encoding="utf-8")
            with patch.object(symbol_retrieval, "_MAX_FILES_SCANNED", 1):
                result = json.loads(symbol_retrieval.code_index(Workspace(temp)))

        self.assertTrue(result["success"])
        self.assertFalse(result["scan_complete"])
        self.assertIsNone(result["symbols_total"])
        self.assertIn("file_limit", result["incomplete_reasons"])
        self.assertEqual(result["file_issues"][0]["path"], "b.py")
        self.assertEqual(result["symbols"][0]["name"], "first")

    def test_code_index_names_oversized_source_as_incomplete(self):
        with tempfile.TemporaryDirectory() as temp:
            Path(temp, "large.py").write_text("def omitted(): pass\n", encoding="utf-8")
            with patch.object(symbol_retrieval, "_MAX_FILE_BYTES", 1):
                result = json.loads(symbol_retrieval.code_index(Workspace(temp)))

        self.assertFalse(result["scan_complete"])
        self.assertIsNone(result["symbols_total"])
        self.assertEqual(result["file_issues"], [{"path": "large.py", "reason": "large_file"}])

    def test_code_index_never_returns_an_empty_advancing_page_when_output_is_too_small(self):
        with tempfile.TemporaryDirectory() as temp:
            Path(temp, "app.py").write_text(
                "def " + ("very_long_function_name_" * 8) + "(): pass\n",
                encoding="utf-8",
            )
            with patch.object(symbol_retrieval, "_TOTAL_TOOL_CHARS", 900):
                result = json.loads(symbol_retrieval.code_index(
                    Workspace(temp), limit=1,
                ))

        self.assertFalse(result["success"])
        self.assertEqual(result["error_code"], "result_exceeds_output_budget")

    def test_code_index_rejects_offset_beyond_complete_inventory(self):
        with tempfile.TemporaryDirectory() as temp:
            Path(temp, "app.py").write_text("def run(): pass\n", encoding="utf-8")
            first = json.loads(symbol_retrieval.code_index(Workspace(temp), limit=1))
            result = json.loads(symbol_retrieval.code_index(
                Workspace(temp), offset=2, limit=1, snapshot=first["snapshot"],
            ))

        self.assertFalse(result["success"])
        self.assertEqual(result["error_code"], "offset_out_of_range")

    def test_code_index_is_readonly_registered_and_offered_for_symbol_inventory(self):
        from agent import Agent
        from analysis_policy import READONLY_ANALYSIS_TOOLS
        from tools import (
            READONLY_PARALLEL_TOOLS, TOOL_FUNCS, TOOL_REGISTRY, TOOL_SCHEMAS,
            tool_catalog_entries,
        )

        schemas = {item["function"]["name"]: item for item in TOOL_SCHEMAS}
        offered = {
            item["function"]["name"]
            for item in Agent(None, None, "test")._tools_for_task(
                "List every function and class in this project.",
            )
        }

        self.assertIn("code_index", schemas)
        self.assertIn("code_index", TOOL_FUNCS)
        self.assertIn("code_index", READONLY_ANALYSIS_TOOLS)
        self.assertIn("code_index", READONLY_PARALLEL_TOOLS)
        self.assertIn("code_index", offered)
        capabilities = TOOL_REGISTRY.get("code_index").capabilities
        self.assertIn("read_only", capabilities)
        self.assertIn("parallel_read", capabilities)
        self.assertEqual(
            next(row["group"] for row in tool_catalog_entries() if row["name"] == "code_index"),
            "datei",
        )
        description = schemas["code_index"]["function"]["description"]
        self.assertIn("snapshot", description)
        self.assertIn("scan_complete=false", description)
        self.assertIn("fuzzy_query", description)
        self.assertIn("similarity", description)
        fuzzy_properties = schemas["code_index"]["function"]["parameters"]["properties"]
        self.assertEqual(fuzzy_properties["fuzzy_min_score"]["default"], 0.45)

        with tempfile.TemporaryDirectory() as temp:
            (Path(temp) / "entry.py").write_text(
                "def run(): pass\ndef buildUser(): pass\n", encoding="utf-8",
            )
            ok, raw = run_tool(Workspace(temp), "code_index", {
                "fuzzy_query": "buidUser", "limit": 1,
            })
        self.assertTrue(ok)
        dispatched = json.loads(raw)
        self.assertEqual(dispatched["symbols"][0]["name"], "buildUser")
        self.assertIn("similarity", dispatched["symbols"][0])

    def test_arrow_function_declaration_is_not_its_own_reference(self):
        with tempfile.TemporaryDirectory() as temp:
            Path(temp, "app.js").write_text(
                "const work = () => 1;\nwork();\n", encoding="utf-8",
            )
            result = json.loads(find_symbol(
                Workspace(temp), "work", include_references=True,
            ))
        self.assertEqual(result["matches"][0]["name"], "work")
        self.assertEqual([item["line"] for item in result["references"]], [2])

    def test_type_declaration_is_not_returned_as_its_own_reference(self):
        with tempfile.TemporaryDirectory() as temp:
            Path(temp, "models.py").write_text(
                "class Widget:\n    pass\n\ninstance = Widget()\n", encoding="utf-8",
            )
            result = json.loads(find_symbol(
                Workspace(temp), "Widget", include_types=True, include_references=True,
            ))
        self.assertEqual(result["matches"][0]["kind"], "class")
        self.assertEqual([item["line"] for item in result["references"]], [4])

    def test_type_declaration_is_not_reference_without_type_results(self):
        with tempfile.TemporaryDirectory() as temp:
            Path(temp, "models.py").write_text(
                "class Widget:\n    pass\n\ninstance = Widget()\n", encoding="utf-8",
            )
            result = json.loads(find_symbol(
                Workspace(temp), "Widget", include_references=True,
            ))
        self.assertEqual(result["matches"], [])
        self.assertEqual([item["line"] for item in result["references"]], [4])

    def test_optional_type_definitions_are_searchable_and_paged(self):
        with tempfile.TemporaryDirectory() as temp:
            Path(temp, "models.py").write_text(
                "class Widget:\n    pass\n\n"
                "class Gadget:\n    pass\n\n"
                "def Widget():\n    return 1\n",
                encoding="utf-8",
            )
            default = json.loads(find_symbol(Workspace(temp), "Widget"))
            types_page = json.loads(find_symbol(
                Workspace(temp), "Widget", include_types=True, limit=1,
            ))
            next_page = json.loads(find_symbol(
                Workspace(temp), "*", match_mode="contains", include_types=True,
                offset=1, limit=1,
            ))

        self.assertEqual([row["kind"] for row in default["matches"]], ["function"])
        self.assertEqual(types_page["matches"][0]["kind"], "class")
        self.assertEqual(types_page["matches"][0]["path"], "models.py")
        self.assertEqual(types_page["matches_total"], 2)
        self.assertTrue(types_page["more"])
        self.assertEqual(next_page["matches"][0]["kind"], "class")
        self.assertEqual(next_page["matches"][0]["name"], "Gadget")

    def test_reuses_parse_tree_for_unchanged_files(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp, "app.py")
            path.write_text(
                "def alpha(): return 1\ndef beta(): return 2\n", encoding="utf-8",
            )
            parser = symbol_retrieval._parser("python")

            class CountingParser:
                calls = 0

                def parse(self, source):
                    self.calls += 1
                    return parser.parse(source)

            counting = CountingParser()
            with patch.object(symbol_retrieval, "_parser", return_value=counting):
                first = json.loads(find_symbol(Workspace(temp), "alpha"))
                stat = path.stat()
                import os
                os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns + 1_000_000_000))
                second = json.loads(find_symbol(Workspace(temp), "beta"))

        self.assertEqual(first["matches"][0]["name"], "alpha")
        self.assertEqual(second["matches"][0]["name"], "beta")
        self.assertEqual(counting.calls, 1)

    def test_changed_same_size_file_with_restored_mtime_reparses(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp, "app.py")
            path.write_text("def oldname(): pass\n", encoding="utf-8")
            old_stat = path.stat()
            self.assertEqual(
                json.loads(find_symbol(Workspace(temp), "oldname"))["matches_total"], 1,
            )
            path.write_text("def newname(): pass\n", encoding="utf-8")
            import os
            os.utime(path, ns=(old_stat.st_atime_ns, old_stat.st_mtime_ns))

            old_result = json.loads(find_symbol(Workspace(temp), "oldname"))
            new_result = json.loads(find_symbol(Workspace(temp), "newname"))

        self.assertEqual(old_result["matches_total"], 0)
        self.assertEqual(new_result["matches_total"], 1)

    def test_workspace_traversal_is_sorted_for_stable_cursors(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "zeta").mkdir()
            (root / "alpha").mkdir()
            (root / "zeta" / "z.py").write_text("def z(): pass", encoding="utf-8")
            (root / "alpha" / "a.py").write_text("def a(): pass", encoding="utf-8")

            paths = [Workspace(temp).rel(path) for path in Workspace(temp).rglob("*")]

        self.assertEqual(paths, ["alpha", "zeta", "alpha/a.py", "zeta/z.py"])

    def test_retrieves_python_signature_body_and_qualified_location(self):
        with tempfile.TemporaryDirectory() as temp:
            Path(temp, "widget.py").write_text(
                "class Widget:\n"
                "    def paint(self, color: str) -> str:\n"
                "        return color.upper()\n",
                encoding="utf-8",
            )

            result = json.loads(find_symbol(Workspace(temp), "Widget.paint"))

        self.assertTrue(result["success"])
        match = result["matches"][0]
        self.assertEqual(match["qualified_name"], "Widget.paint")
        self.assertEqual(match["path"], "widget.py")
        self.assertEqual(match["start_line"], 2)
        self.assertIn("def paint(self, color: str) -> str:", match["signature"])
        self.assertIn("return color.upper()", match["source"])
        self.assertFalse(match["source_truncated"])

    def test_exact_lookup_preserves_case_sensitive_language_names(self):
        with tempfile.TemporaryDirectory() as temp:
            Path(temp, "app.py").write_text(
                "def Build(): return 1\ndef build(): return 2\n", encoding="utf-8",
            )

            result = json.loads(find_symbol(Workspace(temp), "Build"))

        self.assertEqual([row["name"] for row in result["matches"]], ["Build"])

    def test_structural_references_exclude_comments_strings_and_definition(self):
        with tempfile.TemporaryDirectory() as temp:
            Path(temp, "app.py").write_text(
                "def helper(): return 1\n"
                "def caller(): return helper()\n"
                "text = 'helper()'\n"
                "# helper() is documented here\n",
                encoding="utf-8",
            )

            result = json.loads(find_symbol(
                Workspace(temp), "helper", include_references=True,
            ))

        self.assertEqual(len(result["references"]), 1)
        reference = result["references"][0]
        self.assertEqual(reference["kind"], "call")
        self.assertEqual(reference["enclosing_function"], "caller")
        self.assertEqual(reference["line"], 2)
        self.assertEqual(result["references_total"], 1)
        self.assertTrue(result["references_complete"])

    def test_structural_references_are_paged(self):
        with tempfile.TemporaryDirectory() as temp:
            Path(temp, "a.py").write_text(
                "def caller_a(): return helper()\n", encoding="utf-8",
            )
            Path(temp, "b.py").write_text(
                "def caller_b(): return helper()\n", encoding="utf-8",
            )

            first = json.loads(find_symbol(
                Workspace(temp), "helper", include_references=True,
                reference_limit=1,
            ))
            second = json.loads(find_symbol(
                Workspace(temp), "helper", include_references=True,
                reference_offset=first["next_reference_offset"], reference_limit=1,
            ))

        self.assertTrue(first["references_more"])
        self.assertEqual(first["references"][0]["path"], "a.py")
        self.assertEqual(second["references"][0]["path"], "b.py")
        self.assertFalse(second["references_more"])

    def test_retrieves_c_and_csharp_declarations(self):
        with tempfile.TemporaryDirectory() as temp:
            Path(temp, "native.cpp").write_text(
                "int calculate(int value) { return value + 1; }\n", encoding="utf-8",
            )
            Path(temp, "Widget.cs").write_text(
                "class Widget { public int Paint(int color) { return color; } }\n",
                encoding="utf-8",
            )

            cpp = json.loads(find_symbol(Workspace(temp), "calculate", path="native.cpp"))
            csharp = json.loads(find_symbol(Workspace(temp), "Paint", path="Widget.cs"))

        self.assertIn("calculate(int value)", cpp["matches"][0]["signature"])
        self.assertIn("Paint(int color)", csharp["matches"][0]["signature"])

    def test_qualifies_rust_methods_with_module_and_impl_type(self):
        with tempfile.TemporaryDirectory() as temp:
            Path(temp, "lib.rs").write_text(
                "mod engine { pub struct Core; impl Core { "
                "pub fn launch(&self) {} "
                "pub fn caller(&self) { self.launch(); } } }",
                encoding="utf-8",
            )

            result = json.loads(find_symbol(
                Workspace(temp), "engine.Core.launch", path="lib.rs",
                include_references=True,
            ))

        self.assertEqual(result["matches_total"], 1)
        self.assertEqual(result["matches"][0]["qualified_name"], "engine.Core.launch")
        self.assertEqual(result["references_total"], 1)
        self.assertEqual(result["references"][0]["kind"], "call")
        self.assertEqual(result["references"][0]["enclosing_function"], "engine.Core.caller")

    def test_exact_lookup_accepts_native_cpp_scope_separator(self):
        with tempfile.TemporaryDirectory() as temp:
            Path(temp, "main.cpp").write_text(
                "namespace engine { class Core { public: void launch() {} }; }",
                encoding="utf-8",
            )

            result = json.loads(find_symbol(
                Workspace(temp), "engine::Core::launch", path="main.cpp",
            ))

        self.assertEqual(result["matches_total"], 1)
        self.assertEqual(result["matches"][0]["qualified_name"], "engine.Core.launch")

    def test_cpp_reference_reports_call_and_enclosing_scope(self):
        with tempfile.TemporaryDirectory() as temp:
            Path(temp, "main.cpp").write_text(
                "namespace engine { class Core { public: "
                "void launch() {} void run() { launch(); } }; }",
                encoding="utf-8",
            )

            result = json.loads(find_symbol(
                Workspace(temp), "launch", path="main.cpp", include_references=True,
            ))

        self.assertEqual(result["references_total"], 1)
        self.assertEqual(result["references"][0]["kind"], "call")
        self.assertEqual(result["references"][0]["enclosing_function"], "engine.Core.run")
        self.assertEqual(result["references"][0]["lexical_scope"], "engine.Core")

    def test_retrieves_javascript_typescript_go_rust_and_java_functions(self):
        examples = {
            "app.js": "function render(item) { return item; } function caller() { return render(1); }",
            "app.ts": "function render(item: string): string { return item; } function caller() { return render('x'); }",
            "app.go": "func render(item string) string { return item }\nfunc caller() string { return render(\"x\") }",
            "app.rs": "fn render(item: &str) -> &str { item } fn caller() -> &'static str { render(\"x\") }",
            "app.java": "class App { String render(String item) { return item; } String caller() { return render(\"x\"); } }",
        }
        with tempfile.TemporaryDirectory() as temp:
            for filename, source in examples.items():
                Path(temp, filename).write_text(source, encoding="utf-8")
            results = {
                filename: json.loads(find_symbol(
                    Workspace(temp), "render", path=filename,
                    include_references=True,
                ))
                for filename in examples
            }

        for filename, result in results.items():
            with self.subTest(filename=filename):
                self.assertTrue(result["success"])
                self.assertTrue(result["matches"], result)
                self.assertIn("render", result["matches"][0]["signature"])
                self.assertEqual(result["references"][0]["kind"], "call")

    def test_paginates_duplicate_names_in_stable_path_order(self):
        with tempfile.TemporaryDirectory() as temp:
            Path(temp, "z.py").write_text("def process(): return 'z'\n", encoding="utf-8")
            Path(temp, "a.py").write_text("def process(): return 'a'\n", encoding="utf-8")

            first = json.loads(find_symbol(Workspace(temp), "process", limit=1))
            second = json.loads(find_symbol(Workspace(temp), "process", offset=1, limit=1))

        self.assertEqual(first["matches"][0]["path"], "a.py")
        self.assertTrue(first["more"])
        self.assertEqual(second["matches"][0]["path"], "z.py")
        self.assertFalse(second["more"])

    def test_marks_large_function_excerpt_as_truncated(self):
        with tempfile.TemporaryDirectory() as temp:
            Path(temp, "large.py").write_text(
                "def render():\n    return '" + ("x" * 200) + "'\n", encoding="utf-8",
            )

            result = json.loads(find_symbol(Workspace(temp), "render", body_chars=40))

        match = result["matches"][0]
        self.assertTrue(match["source_truncated"])
        self.assertIn("truncated", match["source"])
        self.assertGreater(match["next_char_offset"], 0)

    def test_function_body_excerpt_can_resume_at_next_character_offset(self):
        with tempfile.TemporaryDirectory() as temp:
            Path(temp, "large.py").write_text(
                "def render():\n    return 'ä" + ("x" * 400) + "'\n",
                encoding="utf-8",
            )
            workspace = Workspace(temp)
            first = json.loads(find_symbol(
                workspace, "render", body_chars=128,
            ))["matches"][0]
            pages = [first]
            while pages[-1]["next_body_offset"] is not None:
                pages.append(json.loads(find_symbol(
                    workspace, "render", body_chars=128,
                    body_offset=pages[-1]["next_body_offset"],
                ))["matches"][0])

        self.assertTrue(first["source_truncated"])
        self.assertEqual(first["body_offset"], 0)
        self.assertEqual(pages[1]["body_offset"], first["next_body_offset"])
        self.assertEqual(
            first["next_char_offset"],
            first["function_char_offset"] + first["next_body_offset"],
        )
        self.assertIsNone(pages[-1]["next_body_offset"])
        recovered = "".join(
            page["source"].replace("\n... source truncated ...", "")
            for page in pages
        ).replace("\r\n", "\n")
        self.assertEqual(recovered, "def render():\n    return 'ä" + ("x" * 400) + "'")

    def test_unreadable_source_file_makes_scan_explicitly_incomplete(self):
        with tempfile.TemporaryDirectory() as temp:
            Path(temp, "locked.py").write_text("def build(): pass\n", encoding="utf-8")
            with patch.object(Path, "open", side_effect=PermissionError("denied")):
                result = json.loads(find_symbol(Workspace(temp), "build"))

        self.assertTrue(result["success"])
        self.assertFalse(result["scan_complete"])
        self.assertIsNone(result["matches_total"])
        self.assertEqual(result["unreadable_files"], 1)

    def test_skipped_large_file_reports_path_and_limit(self):
        with tempfile.TemporaryDirectory() as temp:
            Path(temp, "oversized.py").write_text(
                "def target(): return 1\n", encoding="utf-8",
            )
            with patch.object(symbol_retrieval, "_MAX_FILE_BYTES", 1):
                result = json.loads(find_symbol(Workspace(temp), "target"))

        self.assertFalse(result["scan_complete"])
        self.assertEqual(result["files_skipped_large"], 1)
        self.assertEqual(result["skipped_large_files"][0], {
            "path": "oversized.py", "size_bytes": 24, "max_bytes": 1,
        })

    def test_file_growth_after_stat_cannot_bypass_per_file_read_limit(self):
        with tempfile.TemporaryDirectory() as temp:
            target = Path(temp, "racing.py")
            target.write_text("def target(): pass\n", encoding="utf-8")
            original_open = Path.open

            def open_grown_source(path, mode="r", *args, **kwargs):
                if path == target and mode == "rb":
                    return io.BytesIO(b"def target(): pass\n" + b" " * 100)
                return original_open(path, mode, *args, **kwargs)

            with (
                patch.object(symbol_retrieval, "_MAX_FILE_BYTES", 32),
                patch.object(Path, "open", autospec=True, side_effect=open_grown_source),
            ):
                result = json.loads(find_symbol(Workspace(temp), "target"))

        self.assertFalse(result["scan_complete"])
        self.assertEqual(result["files_scanned"], 0)
        self.assertEqual(result["files_skipped_large"], 1)
        self.assertEqual(result["skipped_large_files"][0]["max_bytes"], 32)

    def test_finds_function_in_multi_megabyte_source_file(self):
        with tempfile.TemporaryDirectory() as temp:
            source = "#" + ("x" * 2_100_000) + "\ndef target(): return 42\n"
            Path(temp, "large.py").write_text(source, encoding="utf-8")

            result = json.loads(find_symbol(Workspace(temp), "target"))

        self.assertTrue(result["scan_complete"])
        self.assertEqual(result["files_skipped_large"], 0)
        self.assertEqual(result["matches_total"], 1)
        self.assertEqual(result["matches"][0]["path"], "large.py")

    def test_total_source_byte_budget_reports_skipped_files(self):
        import symbol_retrieval

        with tempfile.TemporaryDirectory() as temp:
            Path(temp, "a.py").write_text("def build_a(): pass\n", encoding="utf-8")
            Path(temp, "b.py").write_text("def build_b(): pass\n", encoding="utf-8")
            with patch.object(symbol_retrieval, "_MAX_TOTAL_SOURCE_BYTES", 32):
                result = json.loads(find_symbol(Workspace(temp), "*"))

        self.assertFalse(result["scan_complete"])
        self.assertEqual(result["files_skipped_byte_budget"], 1)
        self.assertEqual(result["source_bytes_scanned"], 21)

    def test_incomplete_scan_without_matches_does_not_offer_same_page_again(self):
        with tempfile.TemporaryDirectory() as temp:
            Path(temp, "a.py").write_text("def unrelated(): pass\n", encoding="utf-8")
            Path(temp, "b.py").write_text("def target(): pass\n", encoding="utf-8")
            with patch.object(symbol_retrieval, "_MAX_FILES_SCANNED", 1):
                result = json.loads(find_symbol(Workspace(temp), "target"))

        self.assertFalse(result["scan_complete"])
        self.assertFalse(result["more"])
        self.assertEqual(result["next_offset"], result["offset"])
        self.assertIsNone(result["matches_total"])

    def test_oversized_reference_page_does_not_claim_more_function_matches(self):
        with tempfile.TemporaryDirectory() as temp:
            Path(temp, "app.py").write_text(
                "def caller():\n" + "    missing()\n" * 30,
                encoding="utf-8",
            )
            with patch.object(symbol_retrieval, "_TOTAL_TOOL_CHARS", 900):
                result = json.loads(find_symbol(
                    Workspace(temp), "missing", include_references=True,
                    reference_limit=10,
                ))

        self.assertLessEqual(len(json.dumps(result, ensure_ascii=False)), 900)
        self.assertEqual(result["matches"], [])
        self.assertFalse(result["more"])
        self.assertEqual(result["next_offset"], result["offset"])
        self.assertTrue(result["references_more"])
        self.assertEqual(result["next_reference_offset"], len(result["references"]))

    def test_oversized_function_excerpt_keeps_true_match_pagination(self):
        with tempfile.TemporaryDirectory() as temp:
            Path(temp, "app.py").write_text(
                "def target():\n    return '" + ("x" * 4000) + "'\n",
                encoding="utf-8",
            )
            with patch.object(symbol_retrieval, "_TOTAL_TOOL_CHARS", 1000):
                result = json.loads(find_symbol(
                    Workspace(temp), "target", body_chars=6000,
                ))

        self.assertLessEqual(len(json.dumps(result, ensure_ascii=False)), 1000)
        self.assertTrue(result["result_truncated"])
        self.assertTrue(result["matches"][0]["source_truncated"])
        self.assertEqual(result["matches_total"], 1)
        self.assertEqual(result["next_offset"], 1)
        self.assertFalse(result["more"])

    def test_reports_unsupported_source_extension_without_claiming_no_matches(self):
        with tempfile.TemporaryDirectory() as temp:
            Path(temp, "readme.txt").write_text("def thing(): pass", encoding="utf-8")
            result = json.loads(find_symbol(Workspace(temp), "thing", path="readme.txt"))

        self.assertFalse(result["success"])
        self.assertIn("unsupported", result["error_code"])

    def test_function_tasks_offer_read_only_symbol_tool(self):
        from agent import Agent
        from analysis_policy import READONLY_ANALYSIS_TOOLS
        from tools import READONLY_PARALLEL_TOOLS, TOOL_FUNCS, TOOL_SCHEMAS

        schema_names = {item["function"]["name"] for item in TOOL_SCHEMAS}
        offered = {
            item["function"]["name"]
            for item in Agent(None, None, "test")._tools_for_task(
                "Find who calls Widget.paint in the workspace.",
            )
        }

        self.assertIn("find_symbol", schema_names)
        self.assertIn("find_symbol", offered)
        self.assertIn("find_symbol", TOOL_FUNCS)
        self.assertIn("find_symbol", READONLY_ANALYSIS_TOOLS)
        self.assertIn("find_symbol", READONLY_PARALLEL_TOOLS)
        description = next(
            item["function"]["description"] for item in TOOL_SCHEMAS
            if item["function"]["name"] == "find_symbol"
        )
        self.assertIn("result_truncated=true", description)
        self.assertIn("result_exceeds_output_budget", description)
        self.assertIn("body_offset=next_body_offset", description)
        self.assertIn("bis 16 MB", description)
        self.assertIn("skipped_large_files", description)
        schema = next(
            item["function"]["parameters"]["properties"] for item in TOOL_SCHEMAS
            if item["function"]["name"] == "find_symbol"
        )
        self.assertIn("body_offset", schema)

    def test_read_only_tool_dispatch_returns_function_evidence(self):
        with tempfile.TemporaryDirectory() as temp:
            (Path(temp, "app.py")).write_text(
                "def build():\n    return 'ok'\n"
                "def caller():\n    return build()\n",
                encoding="utf-8",
            )
            ok, output = run_tool(Workspace(temp), "find_symbol", {
                "name": "build", "include_references": True,
            })

        self.assertTrue(ok)
        result = json.loads(output)
        self.assertIn("return 'ok'", result["matches"][0]["source"])
        self.assertEqual(result["references"][0]["kind"], "call")

    def test_tool_dispatch_accepts_function_body_continuation_cursor(self):
        with tempfile.TemporaryDirectory() as temp:
            source_text = "def render():\n    return '" + ("x" * 400) + "'\n"
            Path(temp, "large.py").write_text(source_text, encoding="utf-8")
            workspace = Workspace(temp)
            ok, first_output = run_tool(workspace, "find_symbol", {
                "name": "render", "body_chars": 128,
            })
            first = json.loads(first_output)["matches"][0]
            ok_next, next_output = run_tool(workspace, "find_symbol", {
                "name": "render", "body_chars": 128,
                "body_offset": first["next_body_offset"],
            })

        self.assertTrue(ok)
        self.assertTrue(ok_next)
        next_match = json.loads(next_output)["matches"][0]
        self.assertEqual(next_match["body_offset"], first["next_body_offset"])


if __name__ == "__main__":
    unittest.main()
