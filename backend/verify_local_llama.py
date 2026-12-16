"""Run a local llama.cpp readiness and tool-call smoke test."""
import argparse
import json
import time
import urllib.error
import urllib.request
from pathlib import Path

from llama_cpp_runtime import LlamaCppRuntime


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--server", required=True)
    parser.add_argument("--model", required=True)
    parser.add_argument("--projector")
    parser.add_argument("--cpu-projector", action="store_true")
    parser.add_argument("--mtp", action="store_true")
    parser.add_argument("--port", type=int, default=19931)
    parser.add_argument("--startup-timeout", type=int, default=1200)
    parser.add_argument("--response-timeout", type=int, default=600)
    args = parser.parse_args()
    runtime = LlamaCppRuntime()
    try:
        started = time.monotonic()
        runtime.start(args.server, args.model, mmproj_path=args.projector,
            mmproj_offload=not args.cpu_projector, context=8192, port=args.port,
            uncensored_confirmed=True, tool_calling=True,
            spec_type="draft-mtp" if args.mtp else "none", cache_prompt=False)
        deadline = time.monotonic() + args.startup_timeout
        while time.monotonic() < deadline:
            status = runtime.status()
            if not status.get("running"):
                raise RuntimeError(status.get("failure_detail") or status.get("failure_message") or "Server beendet.")
            try:
                with urllib.request.urlopen(f"http://127.0.0.1:{args.port}/health", timeout=3) as response:
                    if response.status == 200:
                        break
            except (OSError, urllib.error.URLError):
                pass
            time.sleep(3)
        else:
            raise TimeoutError("Server wurde nicht rechtzeitig bereit.")
        print("HEALTHY", round(time.monotonic() - started), flush=True)
        payload = {
            "model": Path(args.model).stem,
            "messages": [{"role": "user", "content": "Call avatar_pose with x 25."}],
            "tools": [{"type": "function", "function": {"name": "avatar_pose",
                "description": "Set pose", "parameters": {"type": "object",
                "properties": {"x": {"type": "number"}}, "required": ["x"]}}}],
            "tool_choice": {"type": "function", "function": {"name": "avatar_pose"}},
            "chat_template_kwargs": {"enable_thinking": False},
            "max_tokens": 64, "temperature": 0,
        }
        request = urllib.request.Request(f"http://127.0.0.1:{args.port}/v1/chat/completions",
            data=json.dumps(payload).encode(), headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(request, timeout=args.response_timeout) as response:
            result = json.load(response)
        calls = result["choices"][0]["message"].get("tool_calls") or []
        if not calls or calls[0]["function"]["name"] != "avatar_pose":
            raise RuntimeError("Erwarteter Tool-Aufruf fehlt.")
        arguments = json.loads(calls[0]["function"]["arguments"])
        if arguments.get("x") != 25:
            raise RuntimeError("Unerwartete Tool-Argumente.")
        print("TOOL_OK", json.dumps(arguments), "seconds", round(time.monotonic() - started), flush=True)
    finally:
        runtime.stop()


if __name__ == "__main__":
    main()
