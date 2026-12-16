"""Run a local llama.cpp readiness and tool-call smoke test."""
import argparse
import base64
import json
import mimetypes
import re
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
    parser.add_argument("--gpu-fit-target", type=int, default=1024, help="Reserved VRAM in MiB.")
    parser.add_argument("--image", help="Optional local PNG, JPEG or WebP to test vision.")
    parser.add_argument("--vision-only", action="store_true", help="Skip the tool-call test.")
    parser.add_argument("--image-question", default="Describe this image in one short English sentence.")
    parser.add_argument("--image-expect", help="Optional case-insensitive regex required in the vision answer.")
    args = parser.parse_args()
    if args.vision_only and not args.image:
        parser.error("--vision-only benötigt --image.")
    runtime = LlamaCppRuntime()
    try:
        started = time.monotonic()
        runtime.start(args.server, args.model, mmproj_path=args.projector,
            mmproj_offload=not args.cpu_projector, context=8192, port=args.port,
            gpu_fit_target_mib=args.gpu_fit_target,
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
        if not args.vision_only:
            verify_tool(args, started)
        if args.image:
            verify_vision(args, started)
    finally:
        runtime.stop()


def verify_tool(args, started):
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

def verify_vision(args, started):
    image = Path(args.image)
    mime = mimetypes.guess_type(image.name)[0]
    if mime not in {"image/png", "image/jpeg", "image/webp"} or image.stat().st_size > 8 * 1024 * 1024:
        raise ValueError("Bild muss PNG, JPEG oder WebP mit höchstens 8 MiB sein.")
    encoded = base64.b64encode(image.read_bytes()).decode("ascii")
    vision = {
        "model": Path(args.model).stem,
        "messages": [{"role": "user", "content": [
            {"type": "text", "text": args.image_question},
            {"type": "image_url", "image_url": {"url": f"data:{mime};base64,{encoded}"}},
        ]}],
        "chat_template_kwargs": {"enable_thinking": False},
        "max_tokens": 96, "temperature": 0,
    }
    request = urllib.request.Request(f"http://127.0.0.1:{args.port}/v1/chat/completions",
        data=json.dumps(vision).encode(), headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(request, timeout=args.response_timeout) as response:
        result = json.load(response)
    answer = str(result["choices"][0]["message"].get("content") or "").strip()
    if not answer or args.image_expect and not re.search(args.image_expect, answer, re.IGNORECASE):
        raise RuntimeError(f"Unerwartete Bildantwort: {answer[:300]}")
    print("VISION_OK", json.dumps(answer[:300], ensure_ascii=True),
          "seconds", round(time.monotonic() - started), flush=True)

if __name__ == "__main__":
    main()
