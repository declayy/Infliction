from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from knowledge_graph import (
    invalidate_source, read_graph, search_graph, traverse_graph, upsert_entity, upsert_relation,
)


class KnowledgeGraphTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)

    def tearDown(self):
        self.temp.cleanup()

    def _source(self, ref="src/core.py:12"):
        return [{"kind": "file", "ref": ref, "label": "source evidence"}]

    def test_entities_and_typed_relations_persist_with_provenance(self):
        upsert_entity(self.root, entity_id="module-core", entity_type="module",
                      name="Core", description="Main component", sources=self._source())
        upsert_entity(self.root, entity_id="service-api", entity_type="service",
                      name="API", description="HTTP entry point", sources=self._source("README.md#api"))
        upsert_relation(self.root, relation_id="core-owns-api", source_id="module-core",
                        relation_type="owns", target_id="service-api",
                        description="Core registers the API service", sources=self._source("src/core.py:44"))

        graph = read_graph(self.root)
        self.assertEqual(graph["schema_version"], 1)
        self.assertEqual(len(graph["entities"]), 2)
        self.assertEqual(graph["relations"][0]["relation_type"], "owns")
        self.assertEqual(graph["relations"][0]["sources"][0]["ref"], "src/core.py:44")
        self.assertTrue((self.root / ".infliction" / "knowledge-graph.json").is_file())

    def test_upsert_merges_new_provenance_without_duplicate_source(self):
        upsert_entity(self.root, entity_id="api", entity_type="service", name="API",
                      description="initial", sources=self._source())
        upsert_entity(self.root, entity_id="api", entity_type="service", name="API",
                      description="updated", sources=self._source("docs/api.md"))
        upsert_entity(self.root, entity_id="api", entity_type="service", name="API",
                      description="updated", sources=self._source())

        entity = read_graph(self.root)["entities"][0]
        self.assertEqual(entity["description"], "updated")
        self.assertEqual({item["ref"] for item in entity["sources"]}, {"src/core.py:12", "docs/api.md"})

    def test_sources_preserve_version_locator_hash_and_recorded_time(self):
        digest = "a" * 64
        upsert_entity(
            self.root, entity_id="api", entity_type="service", name="API",
            sources=[{
                "kind": "file", "ref": "src/api.py", "version": "git:abc123",
                "locator": "lines 12-20", "content_sha256": digest,
            }],
        )

        source = read_graph(self.root)["entities"][0]["sources"][0]

        self.assertEqual(source["version"], "git:abc123")
        self.assertEqual(source["locator"], "lines 12-20")
        self.assertEqual(source["content_sha256"], digest)
        self.assertGreater(source["recorded_at"], 0)

    def test_source_versions_and_locations_remain_distinct(self):
        upsert_entity(
            self.root, entity_id="api", entity_type="service", name="API",
            sources=[{"kind": "file", "ref": "src/api.py", "version": "v1", "locator": "line 4"}],
        )
        upsert_entity(
            self.root, entity_id="api", entity_type="service", name="API",
            sources=[{"kind": "file", "ref": "src/api.py", "version": "v2", "locator": "line 9"}],
        )

        sources = read_graph(self.root)["entities"][0]["sources"]

        self.assertEqual({(item["version"], item["locator"]) for item in sources}, {("v1", "line 4"), ("v2", "line 9")})

    def test_source_content_hash_must_be_sha256(self):
        with self.assertRaisesRegex(ValueError, "SHA-256"):
            upsert_entity(
                self.root, entity_id="api", entity_type="service", name="API",
                sources=[{"kind": "file", "ref": "src/api.py", "content_sha256": "not-a-digest"}],
            )
        self.assertEqual(read_graph(self.root)["entities"], [])

    def test_source_recorded_time_is_created_by_the_store(self):
        upsert_entity(
            self.root, entity_id="api", entity_type="service", name="API",
            sources=[{"kind": "file", "ref": "src/api.py", "recorded_at": 1}],
        )

        source = read_graph(self.root)["entities"][0]["sources"][0]

        self.assertGreater(source["recorded_at"], 1_000_000_000)

    def test_invalidated_only_evidence_is_retained_but_removed_from_search(self):
        upsert_entity(self.root, entity_id="api", entity_type="service", name="API",
                      sources=self._source())

        invalidate_source(
            self.root, entity_id="api", source_ref="src/core.py:12",
            reason="The cited code was removed.",
        )

        source = read_graph(self.root)["entities"][0]["sources"][0]
        self.assertEqual(source["status"], "invalidated")
        self.assertIn("The cited code was removed", source["invalidation_reason"])
        self.assertEqual(search_graph(self.root, "API")["entities"], [])

    def test_invalidating_one_source_keeps_claim_searchable_with_other_evidence(self):
        upsert_entity(
            self.root, entity_id="api", entity_type="service", name="API",
            sources=self._source() + self._source("docs/api.md#overview"),
        )

        invalidate_source(
            self.root, entity_id="api", source_ref="src/core.py:12",
            reason="The source changed.",
        )

        rows = search_graph(self.root, "API")["entities"]
        self.assertEqual(len(rows), 1)
        self.assertEqual([row["ref"] for row in rows[0]["sources"]], ["docs/api.md#overview"])

    def test_invalidation_requires_disambiguating_source_versions(self):
        upsert_entity(
            self.root, entity_id="api", entity_type="service", name="API",
            sources=[
                {"kind": "file", "ref": "src/api.py", "version": "v1"},
                {"kind": "file", "ref": "src/api.py", "version": "v2"},
            ],
        )

        with self.assertRaisesRegex(ValueError, "mehrdeutig"):
            invalidate_source(self.root, entity_id="api", source_ref="src/api.py",
                              reason="Old evidence")
        self.assertEqual(
            {row["status"] for row in read_graph(self.root)["entities"][0]["sources"]},
            {"active"},
        )

    def test_invalidation_can_select_one_exact_locator(self):
        upsert_entity(
            self.root, entity_id="api", entity_type="service", name="API",
            sources=[
                {"kind": "file", "ref": "src/api.py", "version": "v1", "locator": "line 4"},
                {"kind": "file", "ref": "src/api.py", "version": "v1", "locator": "line 9"},
            ],
        )

        invalidate_source(
            self.root, entity_id="api", source_ref="src/api.py",
            source_version="v1", source_locator="line 9", reason="Line moved.",
        )

        sources = read_graph(self.root)["entities"][0]["sources"]
        self.assertEqual(
            {row["locator"]: row["status"] for row in sources},
            {"line 4": "active", "line 9": "invalidated"},
        )

    def test_relation_requires_existing_endpoints_and_sources(self):
        with self.assertRaisesRegex(ValueError, "endpoint"):
            upsert_relation(self.root, relation_id="broken", source_id="missing",
                            relation_type="calls", target_id="also-missing",
                            sources=self._source())
        upsert_entity(self.root, entity_id="a", entity_type="function", name="A",
                      sources=self._source())
        with self.assertRaisesRegex(ValueError, "Source"):
            upsert_entity(self.root, entity_id="b", entity_type="function", name="B", sources=[])
        self.assertEqual(read_graph(self.root)["relations"], [])

    def test_search_matches_names_types_descriptions_and_sources(self):
        upsert_entity(self.root, entity_id="cache", entity_type="component", name="Cache Layer",
                      description="Keeps recent API results", sources=self._source("docs/cache.md"))
        upsert_entity(self.root, entity_id="db", entity_type="database", name="Store",
                      description="Persistent records", sources=self._source("docs/storage.md"))

        rows = search_graph(self.root, "recent API", limit=10)
        self.assertEqual([row["id"] for row in rows["entities"]], ["cache"])
        by_source = search_graph(self.root, "docs/cache.md", limit=10)
        self.assertEqual([row["id"] for row in by_source["entities"]], ["cache"])

    def test_traverse_returns_related_entities_and_evidence_in_depth_order(self):
        for entity_id, name in (("core", "Core"), ("api", "API"), ("route", "Route"),
                                ("other", "Unrelated")):
            upsert_entity(self.root, entity_id=entity_id, entity_type="component",
                          name=name, sources=self._source(f"src/{entity_id}.py"))
        upsert_relation(self.root, relation_id="core-api", source_id="core",
                        relation_type="owns", target_id="api",
                        sources=self._source("src/core.py"))
        upsert_relation(self.root, relation_id="api-route", source_id="api",
                        relation_type="routes", target_id="route",
                        sources=self._source("src/api.py"))

        result = traverse_graph(self.root, entity_id="core", depth=2, direction="out")

        self.assertEqual([row["id"] for row in result["entities"]], ["core", "api", "route"])
        self.assertEqual([row["distance"] for row in result["entities"]], [0, 1, 2])
        self.assertEqual([row["id"] for row in result["relations"]], ["core-api", "api-route"])
        self.assertEqual(result["entities"][2]["via_relation_ids"], ["core-api", "api-route"])
        self.assertFalse(result["truncated"])

    def test_traverse_supports_incoming_edges_and_omits_invalidated_relations(self):
        upsert_entity(self.root, entity_id="api", entity_type="service", name="API",
                      sources=self._source("src/api.py"))
        upsert_entity(self.root, entity_id="client", entity_type="service", name="Client",
                      sources=self._source("src/client.py"))
        upsert_relation(self.root, relation_id="client-calls-api", source_id="client",
                        relation_type="calls", target_id="api",
                        sources=self._source("src/client.py:20"))
        upsert_relation(self.root, relation_id="stale", source_id="api",
                        relation_type="calls", target_id="client",
                        sources=self._source("src/old.py"))
        invalidate_source(self.root, relation_id="stale", source_ref="src/old.py",
                          reason="The relation is obsolete.")

        result = traverse_graph(self.root, entity_id="api", depth=1, direction="in")

        self.assertEqual([row["id"] for row in result["entities"]], ["api", "client"])
        self.assertEqual([row["id"] for row in result["relations"]], ["client-calls-api"])
        self.assertEqual(result["relations"][0]["traversal_direction"], "incoming")

    def test_traverse_query_seeds_by_entity_and_relation_text_and_validates_bounds(self):
        upsert_entity(self.root, entity_id="cache", entity_type="component", name="Cache Layer",
                      description="Stores responses", sources=self._source("src/cache.py"))
        upsert_entity(self.root, entity_id="database", entity_type="service", name="Database",
                      sources=self._source("src/db.py"))
        upsert_relation(self.root, relation_id="cache-uses-db", source_id="cache",
                        relation_type="uses", target_id="database",
                        description="Cache persists through database",
                        sources=self._source("src/cache.py:4"))

        result = traverse_graph(self.root, query="Cache Layer", depth=1)

        self.assertEqual(result["seed_ids"], ["cache"])
        self.assertEqual([row["id"] for row in result["entities"]], ["cache", "database"])
        relation_seed = traverse_graph(self.root, query="persists through", depth=1)
        self.assertEqual(relation_seed["seed_ids"], ["cache", "database"])
        self.assertEqual(traverse_graph(self.root, query="not present")["entities"], [])
        with self.assertRaisesRegex(ValueError, "depth"):
            traverse_graph(self.root, entity_id="cache", depth=0)
        with self.assertRaisesRegex(ValueError, "direction"):
            traverse_graph(self.root, entity_id="cache", direction="sideways")
        with self.assertRaisesRegex(ValueError, "(?i)genau eine"):
            traverse_graph(self.root, entity_id="cache", query="Cache")
        with self.assertRaisesRegex(ValueError, "Suchanfrage"):
            traverse_graph(self.root, query="   ")

    def test_traverse_applies_entity_and_relation_result_limits(self):
        upsert_entity(self.root, entity_id="root", entity_type="module", name="Root",
                      sources=self._source("src/root.py"))
        for index in range(3):
            child = f"child-{index}"
            upsert_entity(self.root, entity_id=child, entity_type="module", name=child,
                          sources=self._source(f"src/{child}.py"))
            upsert_relation(self.root, relation_id=f"edge-{index}", source_id="root",
                            relation_type="contains", target_id=child,
                            sources=self._source("src/root.py"))

        result = traverse_graph(self.root, entity_id="root", depth=1, limit=2)

        self.assertEqual(len(result["entities"]), 2)
        self.assertLessEqual(len(result["relations"]), 2)
        self.assertTrue(result["truncated"])
        seed_page = traverse_graph(self.root, query="child", limit=2)
        self.assertEqual(len(seed_page["seed_ids"]), 2)
        self.assertTrue(seed_page["truncated"])

    def test_graph_isolated_by_workspace(self):
        other = self.root / "other"
        other.mkdir()
        upsert_entity(self.root, entity_id="private", entity_type="note", name="Private",
                      sources=self._source())
        self.assertEqual(read_graph(other)["entities"], [])

    def test_invalid_ids_types_and_corrupt_file_fail_without_overwrite(self):
        with self.assertRaisesRegex(ValueError, "ID"):
            upsert_entity(self.root, entity_id="../escape", entity_type="module", name="x",
                          sources=self._source())
        upsert_entity(self.root, entity_id="valid", entity_type="module", name="Valid",
                      sources=self._source())
        path = self.root / ".infliction" / "knowledge-graph.json"
        path.write_text("{broken", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "JSON"):
            read_graph(self.root)
        self.assertEqual(path.read_text(encoding="utf-8"), "{broken")

    def test_invalid_source_and_entity_type_are_rejected_without_silent_truncation(self):
        with self.assertRaisesRegex(ValueError, "Entity-Typ"):
            upsert_entity(self.root, entity_id="bad-type", entity_type="Upper Type",
                          name="Bad", sources=self._source())
        with self.assertRaisesRegex(ValueError, "Quellenreferenz"):
            upsert_entity(self.root, entity_id="long-ref", entity_type="module",
                          name="Long", sources=[{"kind": "file", "ref": "x" * 2001}])
        self.assertEqual(read_graph(self.root)["entities"], [])

    def test_reader_rejects_dangling_or_malformed_persisted_relations(self):
        path = self.root / ".infliction" / "knowledge-graph.json"
        path.parent.mkdir(parents=True)
        path.write_text(
            '{"schema_version":1,"entities":[],"relations":[{"id":"r",'
            '"source_id":"missing","relation_type":"calls","target_id":"missing",'
            '"sources":[{"kind":"file","ref":"src/a.py"}]}]}',
            encoding="utf-8",
        )
        with self.assertRaisesRegex(ValueError, "Endpoint"):
            read_graph(self.root)

    def test_reader_rejects_oversized_graph_before_loading_it(self):
        from knowledge_graph import _MAX_FILE_BYTES

        path = self.root / ".infliction" / "knowledge-graph.json"
        path.parent.mkdir(parents=True)
        with path.open("wb") as handle:
            handle.truncate(_MAX_FILE_BYTES + 1)
        with self.assertRaisesRegex(ValueError, "Bytes"):
            read_graph(self.root)


if __name__ == "__main__":
    unittest.main()
