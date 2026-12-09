import json
import sys
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


class WebResearchTests(unittest.TestCase):
    def test_research_evidence_requires_successful_relevant_source(self):
        from agent import _research_evidence_gaps

        task = "Recherchiere die offizielle Doku zu pathlib.Path.resolve im Projektordner"
        self.assertTrue(_research_evidence_gaps(task, "resolve macht Pfade absolut.", [
            {"role": "user", "content": task},
        ]))

    def test_official_language_documentation_research_requires_its_primary_domain(self):
        from agent import _required_research_domain

        self.assertEqual(
            _required_research_domain(
                "Recherchiere in der offiziellen aktuellen Python-Dokumentation Path.resolve"
            ),
            "docs.python.org",
        )

    def test_named_framework_api_requires_reading_its_documentation(self):
        from agent import _research_api_gaps

        task = "Build a Discord bot with discord.py app_commands slash commands"
        answer = "```python\n@bot.tree.command(name='ping')\nasync def ping(interaction): pass\nawait bot.tree.sync()\n```"
        messages = [{
            "role": "tool", "name": "web_fetch",
            "content": "--- https://discordpy.readthedocs.io/en/stable/interactions/api.html (120 Zeichen) ---\n"
                       "The app_commands.CommandTree.command decorator registers a command.",
        }]

        self.assertTrue(_research_api_gaps(task, answer, messages))
        messages[0]["content"] = messages[0]["content"].replace(
            "The app_commands.CommandTree.command decorator registers a command.",
            "The CommandTree.command method registers application commands. "
            "CommandTree.sync publishes the application commands.",
        )
        self.assertEqual(_research_api_gaps(task, answer, messages), [])
        from agent import _required_research_domain
        self.assertEqual(_required_research_domain(task), "discordpy.readthedocs.io")

    def test_framework_research_requires_the_requested_documentation_version(self):
        from agent import _research_api_gaps

        task = "Recherchiere die FastAPI 0.95.0 Dokumentation zu Depends"
        messages = [{
            "role": "tool", "name": "web_fetch",
            "content": (
                "--- https://fastapi.tiangolo.com/tutorial/ (120 Zeichen) ---\n"
                "Title: FastAPI documentation\nDepends is used to declare dependencies."
            ),
        }]

        gaps = _research_api_gaps(task, "Depends declares a dependency.", messages)

        self.assertTrue(any("0.95.0" in gap and "version" in gap.casefold() for gap in gaps))

    def test_framework_research_accepts_a_matching_versioned_docs_url(self):
        from agent import _research_api_gaps

        task = "Recherchiere die FastAPI 0.95.0 Dokumentation zu Depends"
        messages = [{
            "role": "tool", "name": "web_fetch",
            "content": (
                "--- https://fastapi.tiangolo.com/release-0.95.0/tutorial/ "
                "(120 Zeichen) ---\nTitle: FastAPI 0.95.0\n"
                "Depends is used to declare dependencies."
            ),
        }]

        self.assertFalse(any("Version" in gap for gap in _research_api_gaps(
            task, "Depends declares a dependency.", messages,
        )))

    def test_version_mismatch_recovery_searches_for_matching_docs(self):
        from agent import _research_api_recovery_prompt

        task = "Recherchiere FastAPI 0.95.0 Dokumentation zu Depends"
        messages = [{
            "role": "user", "content": task,
        }, {
            "role": "tool", "name": "web_search",
            "content": "Suchergebnisse fuer: FastAPI 0.95.0 official docs\n"
                       "https://fastapi.tiangolo.com/",
        }, {
            "role": "tool", "name": "web_fetch",
            "content": "--- https://fastapi.tiangolo.com/ (20 Zeichen) ---\nTitle: FastAPI",
        }]

        prompt = _research_api_recovery_prompt(
            task, messages,
            ["Dokumentationsversion 0.95.0 wurde durch die gelesenen offiziellen Quellen nicht belegt."],
        )

        self.assertIn("web_search", prompt)
        self.assertIn("0.95.0", prompt)
        self.assertNotIn("Suche nicht erneut im Web", prompt)
        self.assertIn("fastapi.tiangolo.com", prompt)

    def test_written_source_is_checked_for_unverified_framework_api(self):
        from agent import _research_api_gaps

        task = "Build a Discord bot with discord.py app_commands slash commands"
        messages = [
            {
                "role": "assistant",
                "tool_calls": [{
                    "function": {
                        "name": "write_file",
                        "arguments": json.dumps({
                            "path": "bot.py",
                            "content": "@bot.slash_command(name='ping')\nasync def ping(ctx): pass",
                        }),
                    },
                }],
            },
            {
                "role": "tool", "name": "web_fetch",
                "content": "--- https://discordpy.readthedocs.io/en/stable/interactions/api.html ---\n"
                           "The app_commands.CommandTree.command decorator registers a command.",
            },
        ]

        gaps = _research_api_gaps(task, "Done.", messages)
        self.assertTrue(gaps)
        self.assertIn("slash_command", gaps[0])

    def test_framework_research_ignores_test_framework_and_standard_library_calls(self):
        from agent import _research_api_gaps

        task = "Build a Discord bot with discord.py app_commands slash commands"
        messages = [
            {
                "role": "assistant",
                "tool_calls": [{
                    "function": {
                        "name": "write_file",
                        "arguments": json.dumps({
                            "path": "bot.py",
                            "content": "@bot.tree.command(name='ping')\n"
                                       "async def ping(interaction): pass\n",
                        }),
                    },
                }],
            },
            {
                "role": "assistant",
                "tool_calls": [{
                    "function": {
                        "name": "write_file",
                        "arguments": json.dumps({
                            "path": "tests/test_bot.py",
                            "content": "self.assertEqual(bot.run, expected)\n"
                                       "self.assertTrue(result)\n",
                        }),
                    },
                }],
            },
            {
                "role": "tool", "name": "web_fetch",
                "content": "--- https://discordpy.readthedocs.io/en/stable/interactions/api.html ---\n"
                           "The app_commands.CommandTree.command decorator registers a command.",
            },
        ]

        self.assertEqual(_research_api_gaps(task, "Done.", messages), [])

    def test_fetch_allows_new_api_section_from_same_page_but_blocks_same_api_repeat(self):
        from agent import _research_fetch_block_reason, _research_fetch_source_block_reason

        task = "Recherchiere in der offiziellen Python-Dokumentation Path.resolve und Path.is_relative_to"
        url = "https://docs.python.org/3/library/pathlib.html"
        messages = [
            {"role": "user", "content": task},
            {"role": "tool", "name": "web_search", "content": (
                "Suchergebnisse\nURL: " + url
            )},
            {"role": "tool", "name": "web_fetch", "content": (
                f"--- {url} (160 Zeichen) ---\nTitle: pathlib docs\n"
                "Relevant passages selected for: Path.resolve\n"
                "Path.resolve(strict=False) makes a path absolute."
            )},
        ]

        self.assertEqual(_research_fetch_block_reason(
            messages, task, url, "Path.is_relative_to",
        ), "")
        self.assertEqual(_research_fetch_source_block_reason(
            messages, task, url, "Path.is_relative_to",
        ), "")
        self.assertTrue(_research_fetch_block_reason(
            messages, task, url, "Path.resolve",
        ))

    def test_path_code_api_must_be_present_in_fetched_source(self):
        from agent import _research_api_gaps

        task = "Recherchiere eine sichere Prüfung, dass ein Dateipfad innerhalb des Projektordners bleibt"
        answer = "```python\nreturn path.resolve().is_relative_to(root.resolve())\n```"
        source = "--- https://docs.python.org/3/library/pathlib.html (160 Zeichen) ---\nPath.resolve() makes a path absolute."
        messages = [
            {"role": "user", "content": task},
            {"role": "tool", "name": "web_fetch", "content": source},
        ]

        self.assertTrue(_research_api_gaps(task, answer, messages))
        messages[-1]["content"] += "\nPath.is_relative_to(other) returns whether this path is relative to other."
        self.assertEqual(_research_api_gaps(task, answer, messages), [])

    def test_api_name_in_fetch_query_header_does_not_count_as_read_evidence(self):
        from agent import _research_api_gaps

        task = "Recherchiere eine sichere Prüfung, dass ein Dateipfad innerhalb des Projektordners bleibt"
        answer = "```python\nreturn candidate.is_relative_to(root)\n```"
        messages = [{
            "role": "tool", "name": "web_fetch",
            "content": (
                "--- https://docs.python.org/3/library/pathlib.html (100 Zeichen) ---\n"
                "Title: pathlib docs\n"
                "Relevant passages selected for: Path.is_relative_to\n"
                "Path.resolve() makes a path absolute."
            ),
        }]

        self.assertTrue(_research_api_gaps(task, answer, messages))

    def test_research_answer_must_contain_an_answer_not_only_a_url(self):
        from agent import _research_answer_gaps

        task = "Recherchiere die offizielle Python-Dokumentation zu pathlib"

        self.assertTrue(_research_answer_gaps(
            task, "ACTION: https://docs.python.org/3/library/pathlib.html", 
        ))
        self.assertEqual(_research_answer_gaps(
            task, "Path.resolve macht Pfade absolut, begrenzt sie aber nicht auf ein Projektverzeichnis.",
        ), [])

    def test_pure_research_recovery_does_not_tell_agent_to_implement(self):
        from agent import _required_research_recovery_prompt

        task = "Recherchiere die offizielle Doku zu pathlib.Path.resolve"
        prompt = _required_research_recovery_prompt(task, [
            {"role": "user", "content": task},
        ])

        self.assertIn("beantworte den ursprünglichen Rechercheauftrag", prompt)
        self.assertNotIn("implementiere den ursprünglichen Auftrag", prompt)

    def test_api_coverage_recovery_reuses_known_page_without_new_search(self):
        from agent import _research_api_recovery_prompt

        task = "Recherchiere in der offiziellen Python-Dokumentation Path.resolve"
        url = "https://docs.python.org/3/library/pathlib.html"
        messages = [{
            "role": "tool", "name": "web_fetch",
            "content": (
                f"--- {url} (200 Zeichen) ---\nTitle: pathlib docs\n"
                "Path.resolve() makes a path absolute."
            ),
        }]

        prompt = _research_api_recovery_prompt(
            task, messages, ["Path.is_relative_to() API-Abschnitt fehlt"],
        )

        self.assertIn(url, prompt)
        self.assertIn('query="is_relative_to"', prompt)
        self.assertIn("Suche nicht erneut", prompt)

    def test_api_coverage_recovery_offers_only_web_lookup_tools(self):
        from agent import TOOL_SCHEMAS, _research_api_recovery_tool_schemas

        self.assertEqual(
            [item["function"]["name"] for item in
             _research_api_recovery_tool_schemas(TOOL_SCHEMAS)],
            ["web_fetch"],
        )
        self.assertEqual(
            [item["function"]["name"] for item in
             _research_api_recovery_tool_schemas([])],
            ["web_fetch"],
        )

    def test_duplicate_fetch_recovery_answers_from_sufficient_sources_without_tools(self):
        from agent import _research_duplicate_fetch_recovery_prompt

        task = "Recherchiere in der offiziellen Python-Dokumentation Path.resolve"
        url = "https://docs.python.org/3/library/pathlib.html"
        messages = [
            {"role": "user", "content": task},
            {"role": "tool", "name": "web_search", "content": url},
            {"role": "tool", "name": "web_fetch", "content": (
                f"--- {url} (200 Zeichen) ---\nTitle: pathlib docs\n"
                "Path.resolve() makes a path absolute and resolves symlinks."
            )},
        ]

        prompt = _research_duplicate_fetch_recovery_prompt(
            task, messages, [{"name": "web_fetch", "arguments": {
                "url": url, "query": "Path.resolve",
            }}],
        )

        self.assertIn("INTERNAL RESEARCH ANSWER REPAIR", prompt)
        self.assertIn("Rufe keine Werkzeuge auf", prompt)
        self.assertIn(url, prompt)

    def test_duplicate_fetch_recovery_keeps_search_open_when_source_coverage_is_short(self):
        from agent import _research_duplicate_fetch_recovery_prompt

        task = "Recherchiere tiefgehend drei offizielle Quellen zu pathlib Path.resolve"
        url = "https://docs.python.org/3/library/pathlib.html"
        messages = [
            {"role": "user", "content": task},
            {"role": "tool", "name": "web_search", "content": url},
            {"role": "tool", "name": "web_fetch", "content": (
                f"--- {url} (200 Zeichen) ---\nTitle: pathlib docs\n"
                "Path.resolve() makes a path absolute and resolves symlinks."
            )},
        ]

        self.assertEqual(_research_duplicate_fetch_recovery_prompt(
            task, messages, [{"name": "web_fetch", "arguments": {
                "url": url, "query": "Path.resolve",
            }}],
        ), "")

    def test_answer_recovery_disables_tools_to_prevent_new_research_loops(self):
        from agent import _research_answer_recovery_tool_schemas

        self.assertEqual(_research_answer_recovery_tool_schemas([
            {"function": {"name": "web_search"}},
            {"function": {"name": "grep"}},
        ]), [])

    def test_research_evidence_counts_relevant_read_source_before_finalization(self):
        from agent import _research_evidence_gaps

        task = "Recherchiere die offizielle Doku zu pathlib.Path.resolve im Projektordner"
        url = "https://docs.python.org/3/library/pathlib.html"
        messages = [
            {"role": "user", "content": task},
            {"role": "tool", "name": "web_search", "content": (
                "Suchergebnisse fuer pathlib.Path.resolve\n" + url
            )},
            {"role": "tool", "name": "web_fetch", "content": (
                f"--- {url} (160 Zeichen) ---\n"
                "pathlib.Path.resolve makes a path absolute and resolves symlinks."
            )},
        ]

        self.assertEqual(_research_evidence_gaps(
            task, "resolve macht Pfade absolut.", messages,
        ), [])

    def test_research_finalizer_appends_missing_relevant_source_links(self):
        from agent import _append_research_source_links, _research_source_id

        task = "Recherchiere die offizielle Doku zu pathlib.Path.resolve"
        url = "https://docs.python.org/3/library/pathlib.html"
        messages = [
            {"role": "user", "content": task},
            {"role": "tool", "name": "web_search", "content": url},
            {"role": "tool", "name": "web_fetch", "content": (
                f"--- {url} (160 Zeichen) ---\n"
                "pathlib.Path.resolve makes a path absolute and resolves symlinks."
            )},
        ]

        result = _append_research_source_links(task, "Antwort.", messages)

        self.assertIn(url, result)
        self.assertEqual(_append_research_source_links(task, result, messages), result)

    def test_research_finalizer_includes_relevant_saved_source_links(self):
        from agent import _append_research_source_links, _research_source_id

        task = "Recherchiere die offizielle Doku zu pathlib.Path.resolve"
        url = "https://docs.python.org/3/library/pathlib.html"
        saved_sources = [{
            "title": "pathlib documentation", "url": url,
            "content": "Path.resolve makes a path absolute and resolves symlinks.",
            "fetched_at": 1795778100,
            "semantic_match": True,
        }]

        result = _append_research_source_links(
            task, f"Path.resolve makes a path absolute. [src:{_research_source_id(url)}]",
            [], saved_sources,
        )

        self.assertIn(url, result)
        self.assertIn("Fundstelle:", result)
        self.assertIn("Path.resolve makes a path absolute", result)
        self.assertIn(f"[src:{_research_source_id(url)}]", result)

    def test_research_citation_includes_retrieval_date_and_exact_excerpt(self):
        from agent import _append_research_source_links, _research_source_id

        task = "Recherchiere die offizielle Doku zu pathlib.Path.resolve"
        url = "https://docs.python.org/3/library/pathlib.html"
        excerpt = "pathlib.Path.resolve() makes the path absolute and resolves symlinks."
        messages = [
            {"role": "user", "content": task},
            {"role": "assistant", "content": ""},
            {"role": "tool", "name": "web_fetch", "content": (
                f"--- {url} (160 Zeichen) ---\nTitle: pathlib documentation\n"
                f"Source-ID: {_research_source_id(url)}\n"
                "Retrieved-At: 2026-11-27T11:15:00Z\n"
                f"{excerpt}"
            )},
        ]

        result = _append_research_source_links(task, "Path.resolve resolves paths.", messages)

        self.assertIn(url, result)
        self.assertIn("Abrufdatum: 2026-11-27 UTC", result)
        self.assertIn("Fundstelle:", result)
        self.assertIn(excerpt, result)
        self.assertIn(f"[src:{_research_source_id(url)}]", result)
        self.assertIn(f"Fundstelle: „{excerpt}“", result)

    def test_research_claim_citations_resolve_to_read_sources(self):
        from agent import _research_citation_gaps, _research_source_id

        task = "Recherchiere die offizielle Doku zu pathlib resolve"
        url = "https://docs.python.org/3/library/pathlib.html"
        source_id = _research_source_id(url)
        messages = [
            {"role": "user", "content": task},
            {"role": "assistant", "content": ""},
            {"role": "tool", "name": "web_fetch", "content": (
                f"--- {url} (90 Zeichen) ---\nTitle: pathlib documentation\n"
                f"Source-ID: {source_id}\nPath.resolve() makes a path absolute."
            )},
        ]

        self.assertEqual(_research_citation_gaps(
            task, f"Path.resolve makes the path absolute. [src:{source_id}]", messages,
        ), [])
        self.assertTrue(_research_citation_gaps(
            task, "Path.resolve makes the path absolute.", messages,
        ))
        gaps = _research_citation_gaps(
            task,
            f"Path.resolve makes the path absolute. [src:{source_id}] It also resolves symlinks.",
            messages,
        )
        self.assertTrue(any("1 Rechercheaussage" in gap for gap in gaps))

    def test_research_claim_citations_reject_unknown_source_ids(self):
        from agent import _research_citation_gaps

        task = "Recherchiere die offizielle Doku zu pathlib resolve"
        url = "https://docs.python.org/3/library/pathlib.html"
        messages = [
            {"role": "user", "content": task},
            {"role": "assistant", "content": ""},
            {"role": "tool", "name": "web_fetch", "content": (
                f"--- {url} (90 Zeichen) ---\nTitle: pathlib documentation\n"
                "Path.resolve() makes a path absolute."
            )},
        ]

        gaps = _research_citation_gaps(
            task, "Path.resolve makes the path absolute. [src:deadbeef0000]", messages,
        )
        self.assertTrue(any("unbekannte Quellen-ID" in gap for gap in gaps))

    def test_research_claim_citations_accept_verified_saved_source_context(self):
        from agent import _research_citation_gaps, _research_source_id

        task = "Recherchiere die offizielle Doku zu pathlib resolve"
        url = "https://docs.python.org/3/library/pathlib.html"
        source_id = _research_source_id(url)
        messages = [{
            "role": "system",
            "content": (
                "RELEVANTES GESPEICHERTES WISSEN\nQuelle: pathlib docs\n"
                f"URL: {url}\nSource-ID: {source_id}\n"
                "Path.resolve makes the path absolute."
            ),
        }]

        self.assertEqual(_research_citation_gaps(
            task, f"Path.resolve makes the path absolute. [src:{source_id}]", messages,
        ), [])
        self.assertTrue(_research_citation_gaps(
            task, "Path.resolve makes the path absolute.", messages,
        ))

    def test_research_claim_citations_accept_sources_injected_from_project_memory(self):
        from agent import _research_citation_gaps, _research_source_id

        task = "Recherchiere die offizielle Doku zu pathlib resolve"
        url = "https://docs.python.org/3/library/pathlib.html"
        saved_sources = [{
            "title": "pathlib docs", "url": url,
            "content": "Path.resolve makes a path absolute and resolves symlinks.",
        }]
        source_id = _research_source_id(url)

        self.assertEqual(_research_citation_gaps(
            task, f"Path.resolve makes the path absolute. [src:{source_id}]", [],
            saved_sources=saved_sources,
        ), [])

    def test_saved_research_citation_uses_fetch_time_and_stored_excerpt(self):
        from agent import _format_saved_research_citation

        result = _format_saved_research_citation({
            "title": "Python pathlib",
            "url": "https://docs.python.org/3/library/pathlib.html",
            "content": "Path.resolve() makes the path absolute and resolves symlinks.",
            "fetched_at": 1795778100,
        })

        self.assertIn("Abrufdatum: 2026-11-27 UTC", result)
        self.assertIn("Fundstelle:", result)
        self.assertIn("Path.resolve() makes the path absolute", result)

    def test_path_containment_validator_rejects_unresolved_root_and_string_prefix(self):
        from agent import _research_answer_gaps

        task = "Recherchiere eine sichere Prüfung, dass ein Dateipfad innerhalb des Projektordners bleibt"
        answer = '''```python
resolved = path.resolve()
if resolved.is_relative_to(root):
    return True
return str(resolved).startswith(str(root))
```'''

        gaps = _research_answer_gaps(task, answer)

        self.assertEqual(len(gaps), 2)
        self.assertTrue(any("Root" in gap for gap in gaps))
        self.assertTrue(any("startswith" in gap for gap in gaps))

    def test_path_containment_validator_accepts_resolved_component_check(self):
        from agent import _research_answer_gaps

        task = "Recherchiere eine sichere Prüfung, dass ein Dateipfad innerhalb des Projektordners bleibt"
        answer = '''```python
resolved = path.resolve()
root = project_root.resolve()
return resolved.is_relative_to(root)
```'''

        self.assertEqual(_research_answer_gaps(task, answer), [])

    def test_path_containment_validator_accepts_resolved_root_variable_assignment(self):
        from agent import _research_answer_gaps

        task = "Recherchiere eine sichere Prüfung, dass ein Dateipfad innerhalb des Projektordners bleibt"
        answer = '''```python
PROJECT_ROOT = Path(__file__).resolve().parent
resolved = path.resolve()
return resolved.is_relative_to(PROJECT_ROOT)
```'''

        self.assertEqual(_research_answer_gaps(task, answer), [])

    def test_path_containment_validator_requires_resolved_candidate_and_exception_handling(self):
        from agent import _research_answer_gaps

        task = "Recherchiere eine sichere Prüfung, dass ein Dateipfad innerhalb des Projektordners bleibt"
        candidate_missing = "```python\nreturn path.is_relative_to(project_root.resolve())\n```"
        relative_to_unsafe = (
            "```python\nresolved = path.resolve()\n"
            "return resolved.relative_to(project_root.resolve())\n```"
        )
        relative_to_guarded = (
            "```python\nresolved = path.resolve()\n"
            "root = project_root.resolve()\n"
            "if resolved.is_relative_to(root):\n"
            "    return resolved.relative_to(root)\n"
            "return None\n```"
        )

        self.assertTrue(any("Kandidatenpfad" in gap for gap in
                            _research_answer_gaps(task, candidate_missing)))
        self.assertTrue(any("ValueError" in gap for gap in
                            _research_answer_gaps(task, relative_to_unsafe)))
        self.assertEqual(_research_answer_gaps(task, relative_to_guarded), [])

    def test_path_containment_validator_rejects_reversed_containment_direction(self):
        from agent import _research_answer_gaps

        task = "Recherchiere eine sichere Prüfung, dass ein Dateipfad innerhalb des Projektordners bleibt"
        answer = '''```python
root = project_root.resolve()
resolved = path.resolve()
return root.is_relative_to(resolved)
```'''

        self.assertTrue(any("umgekehrt" in gap for gap in
                            _research_answer_gaps(task, answer)))

    def test_explicit_research_direct_answer_still_requires_reflection(self):
        from agent import _should_reflect

        self.assertTrue(_should_reflect(
            "Recherchiere in der offiziellen Dokumentation Path.resolve",
            tool_rounds=0,
            answer="Path.resolve() macht Pfade absolut.",
            reflection_repair_attempted=False,
        ))
        self.assertFalse(_should_reflect(
            "Was macht Path.resolve?",
            tool_rounds=0,
            answer="Path.resolve() macht Pfade absolut.",
            reflection_repair_attempted=False,
        ))

    def test_research_reflection_checks_code_example_semantics_and_exception_claims(self):
        from agent import REFLECTION_PROMPT

        self.assertIn("Ausnahmebehandlung", REFLECTION_PROMPT)
        self.assertIn("strict=False", REFLECTION_PROMPT)
        self.assertIn("Codebeispiel", REFLECTION_PROMPT)
        self.assertIn("sowohl der Zielpfad als auch", REFLECTION_PROMPT)
        self.assertIn("project_root.resolve()", REFLECTION_PROMPT)

    def test_web_fetch_extracts_definition_blocks_for_requested_path_apis(self):
        from tools import _html_query_sections

        html = """
        <dl>
          <dt id="pathlib.Path.replace">Path.replace(target)</dt>
          <dd>Rename this file to target; an existing target is replaced.</dd>
        </dl>
        """

        result = _html_query_sections(
            html,
            "Recherchiere pathlib.Path.replace() und erkläre die Funktion",
            12000,
        )

        self.assertIn("Path.replace(target)", result)
        self.assertIn("Rename this file to target", result)

    def test_web_fetch_extracts_snake_case_path_api_from_bare_query(self):
        from tools import _html_query_sections

        html = """
        <dl>
          <dt id="pathlib.PurePath.is_relative_to">PurePath.is_relative_to(other)</dt>
          <dd>Return whether this path is relative to the other path.</dd>
        </dl>
        """

        result = _html_query_sections(html, "is_relative_to", 12000)

        self.assertIn("PurePath.is_relative_to(other)", result)
        self.assertIn("Return whether this path", result)

    def test_web_fetch_query_retrieves_relevant_text_beyond_page_prefix(self):
        from tools import web_fetch

        page_text = "Introductory material.\n" * 900
        page_text += (
            "Path.resolve()\nResolves symbolic links and removes dot-dot components.\n"
            "Path.read_text()\nReads and returns text from this file.\n"
            "Path.replace(target)\n"
            "Rename this path to target, replacing it if it already exists.\n"
        )
        page = {
            "url": "https://docs.example.test/pathlib.html",
            "title": "Pathlib reference",
            "text": page_text,
        }
        with patch("tools._fetch_web_page", return_value=page):
            result = web_fetch(
                "https://docs.example.test/pathlib.html",
                query="Path.resolve Path.read_text Path.replace behavior",
            )

        self.assertIn("Path.resolve()", result)
        self.assertIn("Path.read_text()", result)
        self.assertIn("Path.replace(target)", result)
        self.assertIn("Rename this path", result)
        self.assertLess(result.count("Introductory material."), 5)

    def test_web_fetch_exposes_http_cache_metadata_for_source_versioning(self):
        from tools import web_fetch, web_source_id

        page = {
            "url": "https://docs.example.test/api",
            "title": "API docs",
            "text": "API reference content",
            "etag": '"v7"',
            "last_modified": "Mon, 01 Jan 2024 00:00:00 GMT",
            "cache_control": "max-age=600",
            "expires": "Mon, 01 Jan 2024 00:10:00 GMT",
            "http_date": "Mon, 01 Jan 2024 00:00:00 GMT",
            "age": "12",
        }
        with patch("tools._fetch_web_page", return_value=page):
            result = web_fetch("https://docs.example.test/api")

        self.assertIn('ETag: "v7"', result)
        self.assertIn("Last-Modified: Mon, 01 Jan 2024 00:00:00 GMT", result)
        self.assertIn("Cache-Control: max-age=600", result)
        self.assertIn("Age: 12", result)
        self.assertIn("Source-ID: " + web_source_id(page["url"]), result)

    def test_web_fetch_reports_not_modified_without_fabricating_a_body(self):
        from tools import web_fetch

        with patch("tools._fetch_web_page", return_value={
            "url": "https://docs.example.org/api", "not_modified": True,
            "etag": '"v2"', "cache_control": "max-age=1200",
        }):
            result = web_fetch("https://docs.example.org/api", if_none_match='"v1"')

        self.assertIn("HTTP-Cache-Status: 304 Not Modified", result)
        self.assertIn('ETag: "v2"', result)
        self.assertNotIn("The API uses", result)

    def test_web_fetch_records_retrieval_timestamp_separately_from_server_date(self):
        from tools import web_fetch

        with patch("tools._fetch_web_page", return_value={
            "url": "https://docs.example.org/api", "title": "API docs",
            "text": "API behavior documented in a sufficiently long source excerpt.",
            "http_date": "Mon, 26 Nov 2026 12:00:00 GMT",
            "retrieved_at": 1795778100,
        }):
            result = web_fetch("https://docs.example.org/api")

        self.assertIn("Date: Mon, 26 Nov 2026 12:00:00 GMT", result)
        self.assertIn("Retrieved-At: 2026-11-27T11:15:00Z", result)

    def test_page_fetch_extracts_http_validators_and_freshness_headers(self):
        from contextlib import nullcontext
        from tools import _fetch_web_page

        response = MagicMock()
        response.status_code = 200
        response.url = "https://docs.python.org/3/library/pathlib.html"
        response.headers = {
            "content-type": "text/html; charset=utf-8",
            "etag": '"docs-v2"',
            "last-modified": "Mon, 01 Jan 2024 00:00:00 GMT",
            "cache-control": "max-age=900",
            "expires": "Mon, 01 Jan 2024 00:15:00 GMT",
            "date": "Mon, 01 Jan 2024 00:00:00 GMT",
            "age": "30",
        }
        response.text = "<html><head><title>Pathlib</title></head><body>Reference</body></html>"
        response.encoding = "utf-8"
        response.iter_bytes.return_value = iter([response.text.encode("utf-8")])
        with patch("tools._validate_public_web_url"), patch(
            "httpx.stream", return_value=nullcontext(response),
        ):
            page = _fetch_web_page(response.url)

        self.assertEqual(page["etag"], '"docs-v2"')
        self.assertEqual(page["last_modified"], "Mon, 01 Jan 2024 00:00:00 GMT")
        self.assertEqual(page["cache_control"], "max-age=900")
        self.assertEqual(page["age"], "30")

    def test_page_fetch_caps_downloaded_body_and_reports_truncation(self):
        from contextlib import nullcontext
        from tools import MAX_WEB_RESPONSE_BYTES, _fetch_web_page

        response = MagicMock()
        response.status_code = 200
        response.url = "https://docs.python.org/3/library/pathlib.html"
        response.headers = {"content-type": "text/html; charset=utf-8"}
        response.encoding = "utf-8"
        response.iter_bytes.return_value = iter([
            b"<html><head><title>Docs</title></head><body>Path.resolve works. "
            + b"x" * (MAX_WEB_RESPONSE_BYTES + 100)
        ])
        with patch("tools._validate_public_web_url"), patch(
            "httpx.stream", return_value=nullcontext(response),
        ):
            page = _fetch_web_page(response.url, max_chars=1000)

        self.assertTrue(page["truncated"])
        self.assertLessEqual(page["downloaded_bytes"], MAX_WEB_RESPONSE_BYTES)
        self.assertIn("Path.resolve works.", page["text"])

        exact_body = b"<html><body>" + b"x" * (MAX_WEB_RESPONSE_BYTES - len(b"<html><body>"))
        response.iter_bytes.return_value = iter([exact_body])
        with patch("tools._validate_public_web_url"), patch(
            "httpx.stream", return_value=nullcontext(response),
        ):
            page = _fetch_web_page(response.url, max_chars=1000)
        self.assertFalse(page["truncated"])
        self.assertEqual(page["downloaded_bytes"], MAX_WEB_RESPONSE_BYTES)

    def test_page_fetch_preserves_json_api_schemas_as_structured_text(self):
        from contextlib import nullcontext
        from tools import _fetch_web_page

        response = MagicMock()
        response.status_code = 200
        response.url = "https://api.example.org/openapi.json"
        response.headers = {"content-type": "application/json; charset=utf-8"}
        response.encoding = "utf-8"
        response.iter_bytes.return_value = iter([b'{"openapi":"3.1.0","paths":{"/health":{"get":{"summary":"Health check"}}}}'])
        with patch("tools._validate_public_web_url"), patch(
            "httpx.stream", return_value=nullcontext(response),
        ):
            page = _fetch_web_page(response.url, query="GET /health summary")

        self.assertIn('"openapi": "3.1.0"', page["text"])
        self.assertIn('"/health"', page["text"])
        self.assertIn("Health check", page["text"])
        self.assertEqual(page["content_type"], "application/json; charset=utf-8")

    def test_page_fetch_uses_conditional_validators_and_returns_304_metadata(self):
        from contextlib import nullcontext
        from tools import _fetch_web_page

        response = MagicMock()
        response.status_code = 304
        response.url = "https://docs.python.org/3/library/pathlib.html"
        response.headers = {
            "etag": '"docs-v2"',
            "cache-control": "max-age=1200",
            "date": "Tue, 27 Nov 2026 12:00:00 GMT",
        }
        response.text = ""
        with patch("tools._validate_public_web_url"), patch(
            "httpx.stream", return_value=nullcontext(response),
        ) as stream:
            page = _fetch_web_page(
                response.url, if_none_match='"docs-v1"',
                if_modified_since="Mon, 26 Nov 2026 12:00:00 GMT",
            )

        sent_headers = stream.call_args.kwargs["headers"]
        self.assertEqual(sent_headers["If-None-Match"], '"docs-v1"')
        self.assertEqual(
            sent_headers["If-Modified-Since"], "Mon, 26 Nov 2026 12:00:00 GMT",
        )
        self.assertTrue(page["not_modified"])
        self.assertEqual(page["cache_control"], "max-age=1200")

    def test_conditional_cache_requires_exact_url_and_query_and_restores_304_body(self):
        from agent import _knowledge_for_exact_web_fetch, _restore_web_fetch_cache

        cached = {
            "url": "https://docs.example.org/api",
            "query": "API authentication",
            "source": "web_fetch",
            "title": "API docs",
            "content": "The API uses bearer tokens.",
            "etag": '"v1"',
            "last_modified": "Mon, 26 Nov 2026 12:00:00 GMT",
            "cache_control": "max-age=60",
            "http_date": "Mon, 26 Nov 2026 12:00:00 GMT",
            "age": 30,
        }

        class Store:
            def get_knowledge_by_url(self, _pid, url):
                return cached if url == cached["url"] else None

        class StoreWithItem:
            def __init__(self, item):
                self.item = item

            def get_knowledge_by_url(self, _pid, _url):
                return self.item

        store = Store()
        self.assertEqual(
            _knowledge_for_exact_web_fetch(
                store, "p1", cached["url"], "API authentication",
            ), cached,
        )
        self.assertIsNone(_knowledge_for_exact_web_fetch(
            store, "p1", cached["url"], "API authorization",
        ))
        self.assertIsNone(_knowledge_for_exact_web_fetch(
            store, "p1", "https://docs.example.org/other", "API authentication",
        ))
        manual_note = {**cached, "source": "manuell"}
        self.assertIsNone(_knowledge_for_exact_web_fetch(
            StoreWithItem(manual_note), "p1", cached["url"], "API authentication",
        ))

        restored = _restore_web_fetch_cache(
            "--- https://docs.example.org/api (0 Zeichen) ---\n"
            "HTTP-Cache-Status: 304 Not Modified\nETag: \"v2\"\n"
            "Cache-Control: max-age=1200\nDate: Tue, 27 Nov 2026 12:00:00 GMT\n",
            cached,
        )
        self.assertIn("HTTP-Cache-Status: 304 Not Modified", restored)
        self.assertIn('ETag: "v2"', restored)
        self.assertIn("Cache-Control: max-age=1200", restored)
        self.assertIn("Age: 0", restored)
        self.assertIn("The API uses bearer tokens.", restored)

    def test_page_fetch_does_not_forward_cache_validators_after_redirect(self):
        from contextlib import nullcontext
        from tools import _fetch_web_page

        redirect = MagicMock()
        redirect.status_code = 302
        redirect.url = "https://docs.example.org/old"
        redirect.headers = {"location": "/new"}
        response = MagicMock()
        response.status_code = 200
        response.url = "https://docs.example.org/new"
        response.headers = {"content-type": "text/html"}
        response.text = "<html><body>New page body</body></html>"
        response.encoding = "utf-8"
        response.iter_bytes.return_value = iter([response.text.encode("utf-8")])
        seen_headers = []

        def fake_stream(*_args, **kwargs):
            seen_headers.append(dict(kwargs["headers"]))
            item = [redirect, response][len(seen_headers) - 1]
            return nullcontext(item)

        with patch("tools._validate_public_web_url"), patch(
            "httpx.stream", side_effect=fake_stream,
        ):
            _fetch_web_page(
                "https://docs.example.org/old", if_none_match='"old-resource"',
            )

        self.assertIn("If-None-Match", seen_headers[0])
        self.assertNotIn("If-None-Match", seen_headers[1])

    def test_agent_injects_exact_cache_validators_and_persists_304_reuse(self):
        import asyncio
        import tempfile
        from agent import Agent
        from tools import Workspace

        url = "https://docs.example.org/api"
        query = "API authentication"

        class Store:
            def __init__(self):
                self.saved = []

            def get_knowledge_by_url(self, _pid, requested_url):
                if requested_url != url:
                    return None
                return {
                    "url": url, "query": query, "source": "web_fetch",
                    "title": "API docs",
                    "content": "The API uses bearer tokens.", "etag": '"v1"',
                    "last_modified": "Mon, 26 Nov 2026 12:00:00 GMT",
                    "cache_control": "max-age=60", "http_date": "Mon, 26 Nov 2026 12:00:00 GMT",
                    "age": 30,
                }

            def add_knowledge(self, _pid, **entry):
                self.saved.append(entry)
                return True

        store = Store()
        calls = []

        def fake_tool(_workspace, name, arguments):
            calls.append((name, dict(arguments)))
            return True, (
                f"--- {url} (0 Zeichen) ---\n"
                "HTTP-Cache-Status: 304 Not Modified\n"
                'ETag: "v2"\nCache-Control: max-age=1200\n'
                "Date: Tue, 27 Nov 2026 12:00:00 GMT\n"
            )

        with tempfile.TemporaryDirectory() as temp, patch(
            "agent.run_tool", side_effect=fake_tool,
        ):
            agent = Agent(
                object(), Workspace(temp), "test", project_store=store,
                project_id="p1", no_knowledge=False,
            )
            agent.current_task = "Lies die API-Authentifizierungsdokumentation"
            async def collect_events():
                return [event async for event in agent._exec_tools(
                    [{"role": "user", "content": "Lies die API-Authentifizierungsdokumentation"}],
                    [{"id": "fetch", "name": "web_fetch", "arguments": {
                        "url": url, "query": query,
                    }}],
                )]

            events = asyncio.run(collect_events())

        self.assertEqual(calls[0][1]["if_none_match"], '"v1"')
        self.assertEqual(
            calls[0][1]["if_modified_since"], "Mon, 26 Nov 2026 12:00:00 GMT",
        )
        tool_result = next(event for event in events if event.get("type") == "tool_result")
        self.assertTrue(tool_result["ok"])
        self.assertIn("The API uses bearer tokens.", tool_result["preview"])
        self.assertEqual(len(store.saved), 1)
        self.assertEqual(store.saved[0]["content"], "The API uses bearer tokens.")
        self.assertEqual(store.saved[0]["etag"], '"v2"')
        self.assertEqual(store.saved[0]["age"], "0")

    def test_saved_knowledge_context_marks_expired_document_as_stale(self):
        from agent import _saved_knowledge_context

        context = _saved_knowledge_context([{
            "title": "API docs", "url": "https://docs.example.test/api",
            "content": "API reference", "freshness": "stale",
        }])

        self.assertIn("HTTP-Frischefrist abgelaufen", context)
        self.assertIn("Quelle erneut abrufen", context)

    def test_saved_knowledge_context_marks_legacy_hashless_content_unverified(self):
        from agent import _saved_knowledge_context

        context = _saved_knowledge_context([{
            "title": "API docs", "url": "https://docs.example.test/api",
            "content": "Legacy API note", "freshness": "fresh",
            "content_hash_valid": None,
        }])

        self.assertIn("Integrität des gespeicherten Inhalts nicht prüfbar", context)
        self.assertIn("Legacy API note", context)

    def test_research_sources_are_included_in_reflection_evidence(self):
        from agent import _reflection_evidence

        task = "Recherchiere die offizielle Python-Doku zu Path.replace"
        messages = [{
            "role": "tool",
            "name": "web_fetch",
            "content": (
                "--- https://docs.python.org/3/library/pathlib.html (160 Zeichen) ---\n"
                "Title: pathlib docs\nETag: \"v1\"\nCache-Control: max-age=300\n"
                "Path.replace(target) renames this file or directory to target and "
                "is implemented in terms of os.replace."
            ),
        }]

        evidence = _reflection_evidence(
            task, messages, None, set(), run_messages=messages,
            candidate_answer="Path.replace replaces the target.",
        )

        self.assertIn("Path.replace(target)", evidence)
        self.assertIn("Path.replace replaces the target", evidence)
        self.assertNotIn('ETag: "v1"', evidence)
        self.assertNotIn("Cache-Control: max-age=300", evidence)


class ResearchWorkflowIntegrationTests(unittest.IsolatedAsyncioTestCase):
    async def test_missing_inline_research_citation_triggers_one_targeted_repair(self):
        import tempfile
        from agent import Agent
        from tools import Workspace, web_source_id

        task = "Recherchiere die offizielle Doku zu pathlib resolve"
        url = "https://docs.python.org/3/library/pathlib.html"
        source_id = web_source_id(url)
        answer = f"Path.resolve makes a path absolute. [src:{source_id}]"
        saved_url = "https://docs.python.org/3/library/os.path.html"
        saved_source_id = web_source_id(saved_url)

        class Model:
            def __init__(self):
                self.repairs = 0
                self.reflections = 0
                self.repair_prompt = ""

            async def stream_chat(self, **kwargs):
                messages = kwargs.get("messages", [])
                last = next((str(item.get("content") or "") for item in reversed(messages)
                             if item.get("role") == "user"), "")
                if last.startswith("REFLEKTIERE JETZT"):
                    self.reflections += 1
                    yield {"kind": "content", "text": "DONE"}
                    yield {"kind": "done", "message": {}, "tool_calls": []}
                    return
                if last.startswith("INTERNAL RESEARCH ANSWER REPAIR:"):
                    self.repairs += 1
                    self.repair_prompt = last
                    yield {"kind": "content", "text": answer}
                    yield {"kind": "done", "message": {}, "tool_calls": []}
                    return
                names = [item.get("name") for item in messages if item.get("role") == "tool"]
                if "web_search" not in names:
                    yield {"kind": "tool", "id": "search", "name": "web_search",
                           "arguments": {"query": "official pathlib resolve docs"}}
                elif "web_fetch" not in names:
                    yield {"kind": "tool", "id": "fetch", "name": "web_fetch",
                           "arguments": {"url": url, "query": "pathlib resolve"}}
                else:
                    yield {"kind": "content", "text": "Path.resolve makes a path absolute."}
                yield {"kind": "done", "message": {}, "tool_calls": []}

        def fake_tool(_workspace, name, _arguments):
            if name == "web_search":
                return True, f"Pathlib docs\n{url}"
            if name == "web_fetch":
                return True, (
                    f"--- {url} (120 Zeichen) ---\nSource-ID: {source_id}\n"
                    "Pathlib Path.resolve makes a path absolute and resolves symlinks."
                )
            return False, "unexpected tool"

        class Store:
            def search_knowledge(self, *_args, **_kwargs):
                return [{
                    "title": "Python os.path documentation", "url": saved_url,
                    "content": "Pathname utilities are documented here.",
                    "semantic_match": True,
                }]

        model = Model()
        with tempfile.TemporaryDirectory() as temp, patch("agent.run_tool", side_effect=fake_tool):
            agent = Agent(
                model, Workspace(temp), "test", project_store=Store(),
                project_id="project-1", no_knowledge=False, call_timeout=3,
            )
            events = [event async for event in agent._run(
                [{"role": "user", "content": task}], task, allow_reflect=True,
            )]

        final = next(event for event in events if event.get("type") == "final")
        self.assertEqual(model.repairs, 1)
        self.assertEqual(model.reflections, 2)
        self.assertEqual(final.get("gaps"), 0, final.get("text"))
        self.assertIn(f"[src:{source_id}]", final.get("text", ""))
        self.assertIn(f"[src:{saved_source_id}] {saved_url}", model.repair_prompt)

    async def test_auto_saved_web_source_preserves_model_query_for_future_retrieval(self):
        import tempfile
        from agent import Agent
        from tools import Workspace

        task = "Recherchiere Path.is_relative_to in der offiziellen Python-Dokumentation"
        url = "https://docs.python.org/3/library/pathlib.html"

        class Store:
            def __init__(self):
                self.saved = []

            def search_knowledge(self, *_args, **_kwargs):
                return []

            def add_knowledge(self, _project_id, **entry):
                self.saved.append(entry)
                return True

        store = Store()
        source = (
            f"--- {url} (220 Zeichen) ---\nTitle: pathlib reference\n"
            'ETag: "pathlib-v1"\n'
            "Last-Modified: Mon, 01 Jan 2024 00:00:00 GMT\n"
            "Cache-Control: max-age=3600\n"
            "Date: Mon, 01 Jan 2024 00:00:00 GMT\n"
            "Relevant passages selected for: Path.is_relative_to\n"
            "Path.is_relative_to(other) returns whether this path is relative to other."
        )
        with tempfile.TemporaryDirectory() as temp, patch(
            "agent.run_tool", return_value=(True, source),
        ):
            agent = Agent(
                object(), Workspace(temp), "test", project_store=store,
                project_id="project-1", no_knowledge=False,
            )
            agent.current_task = task
            events = [event async for event in agent._exec_tools(
                [{"role": "user", "content": task},
                 {"role": "tool", "name": "web_search", "content": f"URL: {url}"}],
                [{"id": "fetch", "name": "web_fetch", "arguments": {
                    "url": url, "query": "Path.is_relative_to",
                }}],
            )]

        self.assertEqual(len(store.saved), 1, events)
        self.assertIn("Path.is_relative_to", store.saved[0]["query"])
        self.assertNotEqual(store.saved[0]["query"], url)
        self.assertEqual(store.saved[0]["etag"], '"pathlib-v1"')
        self.assertEqual(store.saved[0]["cache_control"], "max-age=3600")
        self.assertEqual(
            store.saved[0]["last_modified"], "Mon, 01 Jan 2024 00:00:00 GMT",
        )

    async def test_duplicate_targeted_fetch_finishes_without_repeating_request(self):
        import tempfile
        from agent import Agent
        from tools import Workspace, web_source_id

        task = (
            "Recherchiere in der offiziellen Python-Dokumentation, ob Path.resolve() "
            "allein einen Pfad im Projekt-Root begrenzt, und gib eine sichere Prüfung."
        )
        url = "https://docs.python.org/3/library/pathlib.html"
        source_id = web_source_id(url)
        query = {"url": url, "query": "Path.resolve"}
        answer = (
            f"Nein. `Path.resolve()` löst den Pfad auf, garantiert aber keine Grenze "
            f"zum Projekt-Root. [src:{source_id}] Beide Pfade müssen aufgelöst und komponentenweise "
            f"verglichen werden. [src:{source_id}]\n```python\n"
            "from pathlib import Path\n\n"
            "def is_within_root(path: Path, root: Path) -> bool:\n"
            "    return path.resolve().is_relative_to(root.resolve())\n"
            "```\n"
            f"Quelle: {url}"
        )

        class Model:
            def __init__(self):
                self.reflection_calls = 0
                self.answer_calls = 0

            async def stream_chat(self, **kwargs):
                messages = kwargs.get("messages", [])
                last = next((str(message.get("content") or "")
                             for message in reversed(messages)
                             if message.get("role") == "user"), "")
                if last.startswith("REFLEKTIERE JETZT"):
                    self.reflection_calls += 1
                    text = (
                        "ACTION: Der offizielle API-Abschnitt zu Path.is_relative_to() "
                        "muss gelesen werden, bevor das Codebeispiel bestätigt wird."
                        if self.reflection_calls == 1 else "DONE"
                    )
                elif last.startswith("INTERNAL RESEARCH ANSWER REPAIR:"):
                    self.answer_calls += 1
                    text = answer
                else:
                    names = [
                        message.get("name") for message in messages
                        if message.get("role") == "tool"
                    ]
                    if "web_search" not in names:
                        yield {"kind": "tool", "id": "search", "name": "web_search",
                               "arguments": {"query": "official pathlib documentation"}}
                        yield {"kind": "done", "message": {}, "tool_calls": []}
                        return
                    fetches = names.count("web_fetch")
                    if fetches == 0:
                        yield {"kind": "tool", "id": "fetch-source", "name": "web_fetch",
                               "arguments": query}
                        yield {"kind": "done", "message": {}, "tool_calls": []}
                        return
                    if last.startswith("INTERNAL RESEARCH API COVERAGE:"):
                        api_query = {"url": url, "query": "Path.is_relative_to"}
                        yield {"kind": "tool", "id": f"fetch-api-{fetches}",
                               "name": "web_fetch", "arguments": api_query}
                        yield {"kind": "done", "message": {}, "tool_calls": []}
                        return
                    text = answer
                yield {"kind": "content", "text": text}
                yield {"kind": "done", "message": {}, "tool_calls": []}

        model = Model()
        fetched = 0

        def fake_tool(_workspace, name, _arguments):
            nonlocal fetched
            if name == "web_search":
                return True, f"Suchergebnisse: Python pathlib docs\nURL: {url}"
            if name == "web_fetch":
                fetched += 1
                evidence = "Path.resolve() makes the path absolute and resolves symlinks."
                if "relative_to" in str(_arguments.get("query") or "").casefold():
                    evidence = (
                        "Path.is_relative_to(other) returns whether this path is "
                        "relative to the other path."
                    )
                return True, f"--- {url} (240 Zeichen) ---\nSource-ID: {source_id}\n{evidence}"
            return False, "unexpected tool"

        with tempfile.TemporaryDirectory() as temp, patch("agent.run_tool", side_effect=fake_tool):
            agent = Agent(model, Workspace(temp), "test", call_timeout=3)
            events = [event async for event in agent._run(
                [{"role": "user", "content": task}], task, allow_reflect=True,
            )]

        final = next(event for event in events if event.get("type") == "final")
        tool_starts = [event.get("name") for event in events if event.get("type") == "tool_start"]
        self.assertEqual(fetched, 2)
        self.assertEqual(tool_starts.count("web_fetch"), 2)
        self.assertEqual(model.answer_calls, 1, repr(events))
        self.assertEqual(model.reflection_calls, 2)
        self.assertEqual(final.get("gaps"), 0, final.get("text"))
        self.assertTrue(any("Doppelten Webabruf übersprungen" in str(event.get("text"))
                            for event in events if event.get("type") == "note"))

    async def test_reflection_cannot_mark_unresearched_direct_answer_done(self):
        import tempfile
        from agent import Agent
        from tools import Workspace

        task = (
            "Recherchiere im Internet, ob Path.resolve einen Dateipfad innerhalb "
            "des Projektordners garantiert, und gib eine sichere Python-Prüfung."
        )
        unsafe_answer = (
            "Nein.```python\nresolved = path.resolve()\n"
            "return str(resolved).startswith(str(project_root))\n```"
        )
        corrected_but_unresearched = (
            "Nein.```python\n"
            "return path.resolve().is_relative_to(project_root.resolve())\n```"
        )

        class Model:
            def __init__(self):
                self.normal_calls = 0
                self.reflection_calls = 0

            async def stream_chat(self, **kwargs):
                messages = kwargs.get("messages", [])
                is_reflection = bool(messages) and (
                    messages[-1].get("role") == "user"
                    and str(messages[-1].get("content") or "").startswith("REFLEKTIERE JETZT")
                )
                if is_reflection:
                    self.reflection_calls += 1
                    text = "DONE"
                else:
                    self.normal_calls += 1
                    text = unsafe_answer if self.normal_calls == 1 else corrected_but_unresearched
                yield {"kind": "content", "text": text}
                yield {"kind": "done", "message": {}, "tool_calls": []}

        model = Model()
        with tempfile.TemporaryDirectory() as temp:
            agent = Agent(model, Workspace(temp), "test", call_timeout=3)
            events = [event async for event in agent._run(
                [{"role": "user", "content": task}], task, allow_reflect=True,
            )]

        final = next(event for event in events if event.get("type") == "final")
        self.assertEqual(model.reflection_calls, 3)
        self.assertGreater(final.get("gaps", 0), 0)
        self.assertIn("Webrecherche nicht belegt", final["text"])
        self.assertFalse(any(
            event.get("text") == "Reflection: Arbeit als vollstaendig bestaetigt."
            for event in events
        ))
        self.assertFalse(any(
            event.get("type") == "gap" and event.get("text") == "DONE"
            for event in events
        ))

    async def test_research_recovery_can_finish_after_two_distinct_gaps(self):
        import tempfile
        from agent import Agent
        from tools import Workspace, web_source_id

        task = (
            "Recherchiere im Internet in der offiziellen Python-Dokumentation, "
            "ob Path.resolve Dateipfade innerhalb des Projektordners begrenzt, "
            "und gib eine sichere Prüfung."
        )
        url = "https://docs.python.org/3/library/pathlib.html"
        source_id = web_source_id(url)
        bad_answer = (
            "Nein.```python\n"
            "return str(path.resolve()).startswith(str(project_root))\n```"
        )
        url_only = f"ACTION: {url}"
        complete_answer = (
            "Nein. resolve() normalisiert den Pfad, erzwingt aber keine Grenze "
            f"zum Root. [src:{source_id}] Beide Pfade werden aufgelöst und komponentenweise verglichen. [src:{source_id}]"
            "```python\n"
            "root = project_root.resolve()\n"
            "return path.resolve().is_relative_to(root)\n```\n"
            f"Quelle: {url}"
        )

        class Model:
            def __init__(self):
                self.reflections = 0
                self.answers = 0

            async def stream_chat(self, **kwargs):
                messages = kwargs.get("messages", [])
                is_reflection = bool(messages) and (
                    messages[-1].get("role") == "user"
                    and str(messages[-1].get("content") or "").startswith("REFLEKTIERE JETZT")
                )
                if is_reflection:
                    self.reflections += 1
                    yield {"kind": "content", "text": "DONE"}
                    yield {"kind": "done", "message": {}, "tool_calls": []}
                    return

                names = [
                    str(message.get("name") or "")
                    for message in messages if message.get("role") == "tool"
                ]
                prior_answers = [
                    message for message in messages
                    if message.get("role") == "assistant" and not message.get("tool_calls")
                ]
                if not prior_answers:
                    self.answers += 1
                    text = bad_answer
                    yield {"kind": "content", "text": text}
                    yield {"kind": "done", "message": {}, "tool_calls": []}
                elif "web_search" not in names:
                    yield {"kind": "tool", "id": "search", "name": "web_search",
                           "arguments": {"query": "official pathlib documentation"}}
                    yield {"kind": "done", "message": {}, "tool_calls": []}
                elif "web_fetch" not in names:
                    yield {"kind": "tool", "id": "fetch", "name": "web_fetch",
                           "arguments": {"url": url, "query": "Path.resolve is_relative_to"}}
                    yield {"kind": "done", "message": {}, "tool_calls": []}
                elif len(prior_answers) == 1:
                    yield {"kind": "content", "text": url_only}
                    yield {"kind": "done", "message": {}, "tool_calls": []}
                else:
                    yield {"kind": "content", "text": complete_answer}
                    yield {"kind": "done", "message": {}, "tool_calls": []}

        model = Model()

        def fake_tool(_workspace, name, _arguments):
            if name == "web_search":
                return True, f"Suchergebnisse: pathlib documentation\n{url}"
            if name == "web_fetch":
                return True, (
                    f"--- {url} (200 Zeichen) ---\nSource-ID: {source_id}\n"
                    "Path.resolve() makes the path absolute. Path.is_relative_to(other) "
                    "returns whether this path is relative to other."
                )
            return False, "unexpected tool"

        with tempfile.TemporaryDirectory() as temp, patch("agent.run_tool", side_effect=fake_tool):
            agent = Agent(model, Workspace(temp), "test", call_timeout=3)
            events = [event async for event in agent._run(
                [{"role": "user", "content": task}], task, allow_reflect=True,
            )]

        final = next(event for event in events if event.get("type") == "final")
        self.assertEqual(model.reflections, 3)
        self.assertEqual(final.get("gaps"), 0, final["text"])
        self.assertIn("erzwingt aber keine Grenze", final["text"])
        self.assertIn(url, final["text"])


if __name__ == "__main__":
    unittest.main()
