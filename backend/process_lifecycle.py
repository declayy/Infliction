"""Lifecycle helpers for subprocess trees owned by Infliction."""
from __future__ import annotations

import os
import subprocess
from typing import Any


def terminate_process_tree(process: Any, *, timeout: float = 2.0) -> bool:
    """Stop a launched child and its descendants, waiting before force-kill."""
    pid = getattr(process, "pid", None)
    if not isinstance(pid, int) or pid <= 0:
        return True
    try:
        if process.poll() is not None:
            return True
    except Exception:
        pass

    try:
        import psutil

        root = psutil.Process(pid)
        children = root.children(recursive=True)
        for child in reversed(children):
            try:
                child.terminate()
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                pass
        try:
            root.terminate()
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            pass
        _, alive = psutil.wait_procs([*children, root], timeout=timeout)
        for survivor in alive:
            try:
                survivor.kill()
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                pass
        _, alive = psutil.wait_procs(alive, timeout=timeout)
        if not alive:
            try:
                process.wait(timeout=timeout)
            except subprocess.TimeoutExpired:
                pass
            return True
    except Exception:
        pass

    if os.name == "nt":
        try:
            subprocess.run(
                ["taskkill", "/PID", str(pid), "/T", "/F"],
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL, timeout=timeout, check=False,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        except (OSError, subprocess.TimeoutExpired):
            pass
    else:
        try:
            process.kill()
        except Exception:
            pass
    try:
        process.wait(timeout=timeout)
        return True
    except (OSError, subprocess.TimeoutExpired):
        return False
