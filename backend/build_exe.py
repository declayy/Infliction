"""Infliction-Backend als eigenstaendige .exe bauen (PyInstaller)."""
from __future__ import annotations

import importlib.util
import hashlib
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

BACKEND = Path(__file__).resolve().parent
FRONTEND = BACKEND.parent / "frontend"
DIST = BACKEND / "dist"
BUILD = BACKEND / "build"
PYINSTALLER_HOOKS = BACKEND / "pyinstaller_hooks"

# Uvicorn laedt viele Module dynamisch -> explizit nennen
HIDDEN = [
    "uvicorn", "uvicorn.logging", "uvicorn.loops", "uvicorn.loops.auto",
    "uvicorn.protocols", "uvicorn.protocols.http",
    "uvicorn.protocols.http.auto", "uvicorn.protocols.websockets",
    "uvicorn.protocols.websockets.auto", "uvicorn.lifespan",
    "uvicorn.lifespan.on", "uvicorn.lifespan.off",
    "fastapi", "starlette", "starlette.routing", "starlette.responses",
    "pydantic", "pydantic.deprecated", "anyio",
    "cryptography", "cryptography.hazmat.primitives.ciphers.aead",
    "cryptography.hazmat.primitives.kdf.pbkdf2",
    "httpx", "ddgs", "bs4", "bs4.builder", "pdfplumber", "pdfminer",
    "docx", "openpyxl", "pptx", "lxml", "PIL",
    "certifi", "charset_normalizer", "idna", "h11", "sniffio",
    "scipy", "scipy.sparse", "scipy.sparse.linalg", "numpy", "pefile", "lief", "angr", "z3", "tree_sitter", "reverse_toolkit", "gguf_inspector", "llama_cpp_runtime",
    "capstone", "keystone",
    "pythonnet", "clr_loader", "clr", "lupa",
    "jsonschema", "jsonschema.validators", "jsonschema._format",
    "jsonschema_specifications", "referencing", "rpds",
    "jsonpointer", "rfc3339_validator", "rfc3986_validator",
    "ecma_regex", "regex",
    "tzdata",
    "vision", "binary_analysis", "windows_knowledge", "knowledge_playbooks",
    "schema_validation", "package_registry", "repository_search", "version_compatibility", "dependency_resolution", "dependency_installation",
    "packaging", "packaging.markers", "packaging.requirements", "packaging.utils", "packaging.version",
    "lab_approval", "ssh_tools", "remote_workspace", "wsl_tools", "container_tools", "compiler_detection",
      "mcp_elicitation", "language_server", "process_lifecycle", "control_flow", "data_flow", "cross_language_analysis", "complexity_analysis",
    "debug_adapter", "mcp_notifications",
    "rea_target_scope",
    "runtime_analysis", "analysis_policy", "evidence_envelope", "lab_mode", "symbol_retrieval",
    "pyan", "pyan.analyzer", "lizard",
    "defensive_research", "self_review", "browser_control",
    "subagents", "hooks", "checkpoints", "project_memory", "architecture_decisions",
    "knowledge_graph", "error_history", "solution_history", "mcp_client",
    "headless", "plan_mode", "commands", "project_instructions",
    "websockets", "websockets.sync", "websockets.sync.client",
    "websockets.exceptions", "websockets.protocol",
    "click",
    "unittest.mock",
    "winpty",
    "psutil",
]

# Zusaetzlich noetige Unterpakete, die PyInstaller oft uebersieht
COLLECT_EXCLUDE = [
    "tkinter", "test", "tests", "pydoc_data",
]
COLLECT_DATA = ["aider", "grep_ast"]
BUNDLED_DATA_DIRS = {"vendor": BACKEND / "vendor"}
COLLECT_ALL = [
    "tree_sitter_language_pack", "lief", "z3", "pyvex", "bitstring", "bitarray", "unicorn",
    "pdfplumber", "pdfminer", "docx", "openpyxl", "pptx", "lxml", "PIL",
    "pythonnet", "clr_loader", "capstone", "keystone",
    "jsonschema", "jsonschema_specifications", "referencing", "rpds", "winpty",
    "pyan", "jinja2", "markupsafe",
    "lizard_ext", "lizard_languages", "lizard_core", "pygments", "pathspec",
    "ecma_regex", "regex",
    "fqdn", "isoduration", "rfc3987_syntax", "uri_template", "webcolors", "tzdata",
    "lupa",
]
REQUIRED_ANALYSIS_MODULES = {
    "angr": "angr",
    "bitstring": "bitstring",
    "bitarray": "bitarray",
    "lief": "lief",
    "pefile": "pefile",
    "pyvex": "pyvex",
    "pythonnet": "pythonnet",
    "clr_loader": "clr_loader",
    "unicorn": "unicorn",
    "z3-solver": "z3",
    "capstone": "capstone",
    "keystone-engine": "keystone",
    "psutil": "psutil",
}
REQUIRED_PROJECT_ANALYSIS_MODULES = (
    "pyan", "jinja2", "markupsafe", "lizard", "aider", "grep_ast",
    "diskcache", "networkx", "pathspec", "tree_sitter",
    "tree_sitter_language_pack", "scipy", "numpy",
)
REQUIRED_LUA_MODULES = ("lupa",)
REQUIRED_DAP_MODULES = ("debugpy",)
REQUIRED_ANALYSIS_TOOLS = (
    BACKEND / "vendor" / "re_tools" / "floss" / "floss.exe",
    BACKEND / "vendor" / "re_tools" / "capa" / "capa.exe",
    BACKEND / "vendor" / "re_tools" / "ilspycmd" / "ilspycmd.exe",
)
ANALYSIS_TOOL_SHA256 = {
    BACKEND / "vendor" / "re_tools" / "floss" / "floss.exe":
        "944d876e3ce4b4190a58cce6a0c96a5cdc47db40b75d86d717ffe612bde88ca3",
    BACKEND / "vendor" / "re_tools" / "capa" / "capa.exe":
        "edda89c65a445ce45b35959459932880d78b9f886065336eb3d1e38152b6c01f",
    BACKEND / "vendor" / "re_tools" / "ilspycmd" / "ilspycmd.exe":
        "a3596974949cac05cab79fe42ad4fc7a2fe1b40a996e7656295a922f1440b3f4",
}
BUNDLED_TOOL_SHA256 = {
    BACKEND / "vendor" / "re_tools" / "ripgrep" / "rg.exe":
        "a140ac0ec5346e6aa59e13bdb09f001237632bafcede54c13b885e08efcecf64",
}

# Eigener Quellcode fuer die Selbstreflektion (`own_source_root`). Nur echte
# Quelldateien - keine Templates, Caches oder Tests.
OWN_SOURCE_SUFFIXES = {".py", ".js", ".mjs", ".html", ".css", ".json"}
OWN_SOURCE_EXCLUDED_PARTS = {
    ".git", ".infliction", ".pytest_cache", "__pycache__", "build", "data",
    "dist", "node_modules", "qa", "test", "tests", "vendor", "work",
}


def verify_analysis_tool_binaries(
    expected: dict[Path, str] | None = None,
) -> list[str]:
    """Verify bundled analysis and search binaries against their release hashes."""
    expected = (
        {**ANALYSIS_TOOL_SHA256, **BUNDLED_TOOL_SHA256}
        if expected is None else expected
    )
    errors: list[str] = []
    for path, expected_digest in expected.items():
        if not path.is_file():
            errors.append(f"Gebündeltes Werkzeug fehlt: {path}")
            continue
        digest = hashlib.sha256()
        try:
            with path.open("rb") as source:
                for block in iter(lambda: source.read(1024 * 1024), b""):
                    digest.update(block)
        except OSError as error:
            errors.append(f"Gebündeltes Werkzeug nicht lesbar: {path}: {error}")
            continue
        if digest.hexdigest().casefold() != str(expected_digest).strip().casefold():
            errors.append(
                f"SHA-256 stimmt nicht: {path} "
                f"(erwartet {expected_digest}, erhalten {digest.hexdigest()})"
            )
    return errors


def stage_own_source() -> Path:
    """Kopiert Inflictions Quellcode in ein staging-Verzeichnis fuer _MEIPASS."""
    target = BUILD / "own_source"
    if target.exists():
        shutil.rmtree(target)
    (target / "backend").mkdir(parents=True, exist_ok=True)
    (target / "frontend" / "renderer").mkdir(parents=True, exist_ok=True)
    for folder, sub in (
        (BACKEND, target / "backend"),
        (FRONTEND / "renderer", target / "frontend" / "renderer"),
    ):
        for path in folder.rglob("*"):
            if not path.is_file() or path.suffix.casefold() not in OWN_SOURCE_SUFFIXES:
                continue
            relative = path.relative_to(folder)
            if any(part.casefold() in OWN_SOURCE_EXCLUDED_PARTS for part in relative.parts):
                continue
            out = sub / relative
            out.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(path, out)
    return target


def build_python_dap_adapter() -> int:
    script = BACKEND / "dap_python_adapter.py"
    if not script.is_file():
        print(f"FEHLER: {script} fehlt")
        return 1
    cmd = [
        sys.executable, "-m", "PyInstaller", "--noconfirm", "--clean", "--onefile",
        "--name", "Infliction-DAP-Python",
        "--distpath", str(DIST),
        "--workpath", str(BUILD / "dap_work"),
        "--specpath", str(BUILD / "dap_spec"),
        "--log-level", "WARN",
        "--hidden-import", "debugpy.adapter.__main__",
        "--collect-all", "debugpy",
        str(script),
    ]
    result = subprocess.run(cmd, cwd=str(BACKEND))
    if result.returncode:
        print(f"FEHLER: Python-DAP-Adapter-Build exit {result.returncode}")
        return result.returncode
    executable = DIST / "Infliction-DAP-Python.exe"
    if not executable.is_file() or executable.stat().st_size <= 1_000_000:
        print(f"FEHLER: Python-DAP-Adapter wurde nicht vollstaendig gebaut: {executable}")
        return 1
    print(f"Python-DAP-Adapter erstellt: {executable} ({executable.stat().st_size} Byte)")
    return 0


def verify_python_dap_adapter() -> int:
    executable = DIST / "Infliction-DAP-Python.exe"
    if not executable.is_file():
        print(f"FEHLER: Python-DAP-Adapter fehlt: {executable}")
        return 1
    backend_executable = DIST / "Infliction-Backend.exe"
    if not backend_executable.is_file():
        print(f"FEHLER: Backend-Executable fuer den DAP-Smoke fehlt: {backend_executable}")
        return 1
    try:
        from debug_adapter import DebugAdapterManager
        from tools import Workspace

        with tempfile.TemporaryDirectory(prefix="infliction-dap-smoke-") as temporary:
            root = Path(temporary)
            (root / "smoke.py").write_text("answer = 40 + 2\nprint(answer)\n", encoding="utf-8")
            previous_executable = sys.executable
            had_frozen_flag = hasattr(sys, "frozen")
            previous_frozen_flag = getattr(sys, "frozen", None)
            sys.executable = str(backend_executable)
            sys.frozen = True
            manager = DebugAdapterManager(request_timeout=30)
            session_id = ""
            try:
                started = manager.query(
                    Workspace(temporary), action="start", program="smoke.py", stop_on_entry=True,
                )
                if not started.get("success"):
                    print("FEHLER: Python-DAP-Start-Smoke fehlgeschlagen: " + str(started))
                    return 1
                session_id = str(started.get("session_id") or "")
                frames = manager.query(
                    Workspace(temporary), action="stack_trace", session_id=session_id,
                )
                if not frames.get("success") or not frames.get("stack_frames"):
                    print("FEHLER: Python-DAP-Stack-Smoke fehlgeschlagen: " + str(frames))
                    return 1
                evaluation = manager.query(
                    Workspace(temporary), action="evaluate", session_id=session_id,
                    frame_id=frames["stack_frames"][0]["id"], expression="40 + 2",
                    stop_generation=frames["stop_generation"],
                )
                if not evaluation.get("success") or evaluation.get("result") != "42":
                    print("FEHLER: Python-DAP-Evaluate-Smoke fehlgeschlagen: " + str(evaluation))
                    return 1
                print("Python-DAP-Smoke bestanden: Launch, StackTrace und Evaluate.")
                return 0
            finally:
                if session_id:
                    manager.query(Workspace(temporary), action="stop", session_id=session_id)
                manager.close_all()
                sys.executable = previous_executable
                if had_frozen_flag:
                    sys.frozen = previous_frozen_flag
                else:
                    del sys.frozen
    except Exception as exc:
        print(f"FEHLER: Python-DAP-Smoke: {type(exc).__name__}: {exc}")
        return 1


def main() -> int:
    if not (FRONTEND / "renderer" / "index.html").exists():
        print("FEHLER: frontend/renderer/index.html fehlt")
        return 1
    if not (FRONTEND / "node_modules" / "monaco-editor" / "min" / "vs" / "loader.js").exists():
        print("FEHLER: monaco fehlt - erst 'npm install' im frontend")
        return 1

    if sys.platform == "win32" and importlib.util.find_spec("winpty") is None:
        print("FEHLER: Interaktive Terminal-Laufzeit fehlt (pywinpty).")
        print("Installiere: python -m pip install -r requirements-terminal.txt")
        return 1

    missing_lua = [module for module in REQUIRED_LUA_MODULES
                   if importlib.util.find_spec(module) is None]
    if missing_lua:
        print("FEHLER: Lua-Laufzeit fehlt: " + ", ".join(missing_lua))
        print("Installiere: python -m pip install -r requirements-lua.txt")
        return 1

    missing_dap = [module for module in REQUIRED_DAP_MODULES
                   if importlib.util.find_spec(module) is None]
    if missing_dap:
        print("FEHLER: Debug-Adapter-Laufzeit fehlt: " + ", ".join(missing_dap))
        print("Installiere: python -m pip install -r requirements-debug-adapter.txt")
        return 1

    missing_project_analysis = [module for module in REQUIRED_PROJECT_ANALYSIS_MODULES
                          if importlib.util.find_spec(module) is None]
    if missing_project_analysis:
        print("FEHLER: Projektanalyse-Laufzeit fehlt: " + ", ".join(missing_project_analysis))
        print("Installiere: python -m pip install --no-deps -r requirements-repo-map.txt")
        return 1

    missing = [distribution for distribution, module in REQUIRED_ANALYSIS_MODULES.items()
               if importlib.util.find_spec(module) is None]
    if missing:
        print("FEHLER: Analyse-Runtime fehlt: " + ", ".join(missing))
        print("Installiere: python -m pip install -r requirements-reverse-analysis.txt")
        return 1
    if importlib.util.find_spec("pdfplumber") is None:
        print("FEHLER: PDF-Laufzeit fehlt (pdfplumber/pdfminer.six).")
        print("Installiere: python -m pip install -r requirements-document-processing.txt")
        return 1
    document_modules = ("docx", "openpyxl", "pptx", "lxml", "PIL")
    missing_documents = [module for module in document_modules
                         if importlib.util.find_spec(module) is None]
    if missing_documents:
        print("FEHLER: Dokument-Laufzeit fehlt: " + ", ".join(missing_documents))
        print("Installiere: python -m pip install -r requirements-document-processing.txt")
        return 1
    schema_modules = (
        "jsonschema", "jsonschema_specifications", "referencing", "rpds",
        "fqdn", "idna", "isoduration", "jsonpointer",
        "rfc3339_validator", "rfc3986_validator", "rfc3987_syntax",
        "uri_template", "webcolors", "lark", "ecma_regex", "regex", "tzdata",
    )
    missing_schema = [module for module in schema_modules
                      if importlib.util.find_spec(module) is None]
    if missing_schema:
        print("FEHLER: JSON-Schema-Laufzeit fehlt: " + ", ".join(missing_schema))
        print("Installiere: python -m pip install -r requirements-json-schema.txt")
        return 1
    analysis_tool_errors = verify_analysis_tool_binaries()
    if analysis_tool_errors:
        print("FEHLER: Gebündelte Analyse-/Suchwerkzeuge nicht verifiziert:")
        for error in analysis_tool_errors:
            print("- " + error)
        print("Pruefe die offiziellen FLOSS-, capa-, ILSpyCmd- und Ripgrep-Builds unter backend/vendor/re_tools.")
        return 1

    cmd = [
        sys.executable, "-m", "PyInstaller",
        "--noconfirm",
        "--clean",
        "--onefile",
        "--name", "Infliction-Backend",
        # Daten so legen, dass server.py sie unter _MEIPASS/frontend findet
        "--add-data", f"{FRONTEND / 'renderer'}{os_sep()}frontend/renderer",
        "--add-data",
        f"{FRONTEND / 'node_modules' / 'monaco-editor' / 'min' / 'vs'}"
        f"{os_sep()}frontend/node_modules/monaco-editor/min/vs",
        "--add-data",
        f"{BACKEND / 'builtin_skills' / 'superpowers'}"
        f"{os_sep()}builtin_skills/superpowers",
        "--add-data", f"{stage_own_source()}{os_sep()}own_source",
        "--add-data", f"{BACKEND / 'companion_tts.ps1'}{os_sep()}.",
        "--add-data", f"{BACKEND / 'companion_visemes.cs'}{os_sep()}.",
        "--distpath", str(DIST),
        "--workpath", str(BUILD / "work"),
        "--specpath", str(BUILD),
        "--additional-hooks-dir", str(PYINSTALLER_HOOKS),
        "--log-level", "WARN",
    ]
    for target, source in BUNDLED_DATA_DIRS.items():
        if source.exists():
            cmd += ["--add-data", f"{source}{os_sep()}{target}"]
    for h in HIDDEN:
        cmd += ["--hidden-import", h]
    for package in COLLECT_DATA:
        cmd += ["--collect-data", package]
    for package in COLLECT_ALL:
        cmd += ["--collect-all", package]
    cmd += ["--copy-metadata", "pyan3"]
    cmd += ["--copy-metadata", "lizard"]
    for ex in COLLECT_EXCLUDE:
        cmd += ["--exclude-module", ex]
    cmd += [str(BACKEND / "server.py")]

    print("Starte PyInstaller ...")
    print("  " + " ".join(cmd[:12]) + " ...")
    r = subprocess.run(cmd, cwd=str(BACKEND))
    if r.returncode != 0:
        print(f"FEHLER: PyInstaller exit {r.returncode}")
        return r.returncode

    dap_result = build_python_dap_adapter()
    if dap_result != 0:
        return dap_result
    dap_smoke = verify_python_dap_adapter()
    if dap_smoke != 0:
        return dap_smoke

    exe = DIST / "Infliction-Backend.exe"
    if not exe.exists():
        print(f"FEHLER: {exe} nicht gefunden")
        return 1
    size = exe.stat().st_size / 1024 / 1024
    notice = BACKEND / "THIRD_PARTY_NOTICES.md"
    if notice.is_file():
        shutil.copy2(notice, DIST / "THIRD_PARTY_NOTICES.txt")
    licenses = BACKEND / "third_party_licenses"
    if licenses.is_dir():
        target_licenses = DIST / "third_party_licenses"
        if target_licenses.exists():
            shutil.rmtree(target_licenses)
        shutil.copytree(licenses, target_licenses)
    license_file = BACKEND / "third_party_licenses" / "AIDER_APACHE-2.0.txt"
    if license_file.is_file():
        shutil.copy2(license_file, DIST / "AIDER_APACHE-2.0.txt")
    print(f"\nOK: {exe}")
    print(f"    Groesse: {size:.1f} MB")
    return 0


def os_sep() -> str:
    return ";" if sys.platform == "win32" else ":"


if __name__ == "__main__":
    raise SystemExit(main())
