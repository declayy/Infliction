import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from windows_knowledge import (
    CATEGORY_LABELS,
    ENTRIES,
    SCOPE_NOTE,
    knowledge_base_summary,
    search_windows_knowledge,
)
from tools import TOOL_SCHEMAS, Workspace, run_tool
from knowledge_playbooks import get_knowledge_playbook, list_knowledge_playbooks


class WindowsKnowledgeTests(unittest.TestCase):
    def test_search_returns_sourced_ram_and_cache_guidance(self):
        result = search_windows_knowledge("RAM cache memory counters")
        self.assertIn("Working Set", result)
        self.assertIn("https://learn.microsoft.com/", result)
        self.assertIn("Cache", result)

    def test_reverse_engineering_query_finds_ghidra_and_volatility_sources(self):
        result = search_windows_knowledge("reverse engineering Ghidra disassembly")
        self.assertIn("Ghidra", result)
        self.assertIn("https://github.com/NationalSecurityAgency/ghidra", result)

    def test_reverse_engineering_query_returns_capa_capability_analysis_guidance(self):
        result = search_windows_knowledge("capa static binary capability analysis packed file")
        self.assertIn("capa", result)
        self.assertIn("gepackte", result.lower())
        self.assertIn("https://github.com/mandiant/capa", result)
        self.assertIn("Hypothese", result)
    def test_knowledge_search_is_registered_as_an_agent_tool(self):
        with tempfile.TemporaryDirectory() as temp:
            ok, result = run_tool(Workspace(temp), "windows_knowledge_search", {"query": "Windows event logs"})
        names = {schema["function"]["name"] for schema in TOOL_SCHEMAS}
        self.assertIn("windows_knowledge_search", names)
        self.assertTrue(ok)
        self.assertIn("Sysmon", result)

    def test_unknown_query_requests_current_web_research(self):
        self.assertIn("web_search", search_windows_knowledge("xqzv"))

    def test_process_memory_entry_distinguishes_counters_from_reading_contents(self):
        result = search_windows_knowledge(
            "ReadProcessMemory PROCESS_VM_READ GetProcessMemoryInfo private bytes"
        )
        self.assertIn("PROCESS_VM_READ", result)
        self.assertIn("GetProcessMemoryInfo", result)
        self.assertIn("https://learn.microsoft.com/en-us/windows/win32/api/memoryapi/nf-memoryapi-readprocessmemory", result)
        self.assertIn("autorisiert", result)

    def test_event_log_entry_explains_event_xml_fields_and_limits(self):
        result = search_windows_knowledge(
            "EVTX EventRecordID Provider TimeCreated Channel XML EventID"
        )
        self.assertIn("EventRecordID", result)
        self.assertIn("Provider", result)
        self.assertIn("EventID", result)
        self.assertIn("https://learn.microsoft.com/en-us/windows/win32/wes/eventschema-schema", result)

    def test_event_log_retrieval_and_export_tools_are_documented(self):
        result = search_windows_knowledge(
            "Windows Event Viewer list log channels Get-WinEvent filter XPath wevtutil export EVTX"
        )
        self.assertIn("Get-WinEvent", result)
        self.assertIn("wevtutil", result)
        self.assertIn("export", result.lower())
        self.assertIn("learn.microsoft.com", result)

    def test_sysmon_primary_reference_uses_the_current_microsoft_learn_url(self):
        result = search_windows_knowledge("Sysmon process create event ID configuration")
        self.assertIn(
            "https://learn.microsoft.com/en-us/sysinternals/downloads/sysmon", result,
        )



class ExpandedKnowledgeBaseTests(unittest.TestCase):
    def test_database_has_the_expected_scale_and_categories(self):
        summary = knowledge_base_summary()
        self.assertIn(f"{len(ENTRIES)} Eintraege", summary)
        self.assertEqual(len(ENTRIES), 15)
        self.assertEqual(len(CATEGORY_LABELS), 3)
        for key in ("windows", "reverse-engineering", "memory"):
            self.assertIn(key, CATEGORY_LABELS)
            self.assertIn(f"- {key} (", summary)

    def test_index_query_returns_the_category_inventory(self):
        for query in ("uebersicht", "kategorien", "wissensbasis", "knowledge base summary"):
            result = search_windows_knowledge(query)
            self.assertIn("Wissensbasis:", result)
            self.assertIn("windows", result)
            self.assertIn("reverse-engineering", result)

    def test_entries_are_well_formed_with_unique_titles_and_sources(self):
        titles = [entry.get("title", "") for entry in ENTRIES]
        self.assertEqual(len(titles), len(set(titles)))
        for entry in ENTRIES:
            for field in ("title", "category", "topics", "content", "sources"):
                self.assertTrue(entry.get(field), f"{entry.get('title')}: {field}")
            self.assertTrue(entry["sources"][0].startswith("https://"))
        self.assertIn("read-only", SCOPE_NOTE.lower())

    def test_unsupported_game_cheat_queries_do_not_return_operational_guidance(self):
        for query in ("aimbot", "anti-cheat bypass", "hooking injection"):
            result = search_windows_knowledge(query)
            self.assertIn("Keine lokale Referenz", result, f"query={query}")
            self.assertIn(SCOPE_NOTE, result, f"query={query}")
            self.assertNotIn("Evasion und Bypassing", result)
        result = search_windows_knowledge("memory manipulation")
        self.assertIn(SCOPE_NOTE, result)
        self.assertNotIn("WriteProcessMemory", result)

    def test_game_specific_queries_are_outside_the_local_knowledge_scope(self):
        for query in ("RICOCHET", "BattlEye", "Valorant", "Escape from Tarkov", "FiveM"):
            result = search_windows_knowledge(query)
            self.assertIn("Keine passende lokale Referenz", result, f"query={query}")
            self.assertIn(SCOPE_NOTE, result, f"query={query}")

    def test_research_and_platform_queries(self):
        for query in ("XGuardian", "Hypervisor EPT", "DMA Guard"):
            result = search_windows_knowledge(query)
            self.assertIn("web_search", result, f"query={query}")

    def test_tool_description_matches_the_available_read_only_database(self):
        schema = next(
            s for s in TOOL_SCHEMAS
            if s["function"]["name"] == "windows_knowledge_search"
        )
        description = schema["function"]["description"]
        for needle in ("15 Eintraegen", "read-only", "Ghidra", "Volatility", "uebersicht"):
            self.assertIn(needle, description)

    def test_unrelated_open_source_projects_require_fresh_research(self):
        result = search_windows_knowledge("OpenCheatEngine virtus-tan local bridge")
        self.assertIn("web_search", result)

    def test_playbooks_are_available_as_progressive_disclosure(self):
        index = list_knowledge_playbooks()
        for name in ("rea-triage", "capability-gates", "evidence-levels",
                     "typed-scan", "pointer-two-pass", "resource-lifecycle",
                     "vision-threat-model", "bridge-architecture", "agent-catalog"):
            self.assertIn(name, index)
            self.assertIn(name, get_knowledge_playbook(name))
        self.assertIn("kein Write", get_knowledge_playbook("rea"))
        self.assertIn("Unbekanntes Playbook", get_knowledge_playbook("does-not-exist"))
        self.assertIn("Kein Abschnitt", get_knowledge_playbook("rea-triage", "abschnitt-der-nicht-existiert"))

        names = {schema["function"]["name"] for schema in TOOL_SCHEMAS}
        self.assertIn("knowledge_playbook", names)
        with tempfile.TemporaryDirectory() as temp:
            ok, result = run_tool(Workspace(temp), "knowledge_playbook", {"name": "rea-triage"})
        self.assertTrue(ok)
        self.assertIn("REA Read-only Triage", result)


if __name__ == "__main__":
    unittest.main()
