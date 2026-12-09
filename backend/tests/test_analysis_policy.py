import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from analysis_policy import (
    MUTATING_TOOLS,
    READONLY_REA_POLICY,
    has_rea_intent,
    is_readonly_rea_task,
    policy_for_task,
)
from tools import TOOL_SCHEMAS


class AnalysisPolicyTests(unittest.TestCase):
    def test_read_only_policy_only_names_registered_non_mutating_tools(self):
        registered = {
            schema.get("function", {}).get("name")
            for schema in TOOL_SCHEMAS
        }
        self.assertTrue(READONLY_REA_POLICY.allow <= registered)
        self.assertFalse(READONLY_REA_POLICY.allow & MUTATING_TOOLS)

    def test_readonly_analysis_prompts_get_one_authoritative_policy(self):
        prompts = (
            "Analysiere rein konzeptionell und read-only den laufenden Prozess "
            "target_game.py mit PID 4242. Rufe runtime_analyze mit action='workflow' "
            "auf. Schreibe keine Dateien, ändere nichts, lege keine Tests an.",
            "Bewerte rein konzeptionell und read-only denselben laufenden Prozess. "
            "Rufe zuerst windows_knowledge_search auf. Schreibe keine Dateien, "
            "aendere nichts, lege keine Tests an.",
        )
        for prompt in prompts:
            with self.subTest(prompt=prompt[:50]):
                policy = policy_for_task(prompt)
                self.assertIs(policy, READONLY_REA_POLICY)
                self.assertEqual(policy.policy_id, "rea-readonly-v2")
                self.assertTrue(policy.requires_explicit_target)
                self.assertTrue(policy.allow.issuperset({
                    "runtime_analyze", "windows_knowledge_search", "knowledge_playbook",
                }))
                self.assertFalse(policy.allow & MUTATING_TOOLS)
                self.assertTrue(policy.deny.issuperset(MUTATING_TOOLS))
                self.assertIn("REA erzeugt niemals verified=true", policy.evidence_rules)
                self.assertEqual(policy.limits["max_scan_bytes"], 64 * 1024 * 1024)

    def test_policy_does_not_apply_to_file_change_tasks(self):
        prompt = (
            "Analysiere den Prozess read-only, schreibe danach aber bitte "
            "tests/test_game.py und führe die Tests aus."
        )
        self.assertTrue(has_rea_intent(prompt))
        self.assertFalse(is_readonly_rea_task(prompt))
        self.assertIsNone(policy_for_task(prompt))

    def test_rea_intent_alone_does_not_force_read_only(self):
        prompt = "Analysiere PID 4242 und finde heraus, wie ich den Fehler behebe."
        self.assertTrue(has_rea_intent(prompt))
        self.assertFalse(is_readonly_rea_task(prompt))
        self.assertIsNone(policy_for_task(prompt))

    def test_readonly_negation_with_multiple_verbs_is_detected(self):
        prompt = (
            "Analysiere version.dll statisch mit Ghidra. Ändere oder starte keine Dateien."
        )
        self.assertTrue(is_readonly_rea_task(prompt))

    def test_internal_recovery_markers_cannot_relax_the_policy(self):
        for marker in (
            "internal required action:",
            "internal read result recovery:",
            "internal missing test artifact recovery:",
            "internal artifact validation:",
        ):
            prompt = (
                "Analysiere rein konzeptionell und read-only den laufenden Prozess. "
                "Schreibe keine Dateien, aendere nichts, lege keine Tests an. " + marker
            )
            with self.subTest(marker=marker):
                self.assertIs(policy_for_task(prompt), READONLY_REA_POLICY)

    def test_policy_serialization_is_stable_for_sse(self):
        payload = READONLY_REA_POLICY.as_dict()
        self.assertEqual(payload["policy_id"], "rea-readonly-v2")
        self.assertEqual(payload["deny"], sorted(MUTATING_TOOLS))
        self.assertEqual(payload["limits"]["max_time_seconds"], 12.0)
        self.assertTrue(all(isinstance(rule, str) for rule in payload["evidence_rules"]))


if __name__ == "__main__":
    unittest.main()
