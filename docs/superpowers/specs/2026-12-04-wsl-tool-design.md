# WSL Tool Design

## Intent

Add first-class Windows Subsystem for Linux support so Infliction can discover installed distributions, inspect their basic environment, translate Windows/Linux paths, and run project commands in a chosen Linux shell.

## Goals

- Discover only distributions already registered with the local `wsl.exe`; do not install or unregister distributions.
- Use `wslpath` inside the selected distribution for both path directions, so custom mount configuration remains authoritative.
- Run `bash` or `sh` commands from a workspace directory through argv-based `wsl.exe --exec`, with bounded output, timeout, cancellation, and a visible owner-approval popup before command execution.
- Expose the feature in the tool schema, registry, context routing, policy, UI approval labels, and packaged backend.

## Non-goals

- Provisioning WSL, downloading distributions, changing WSL settings, or managing disks.
- A persistent WSL PTY in this pass; the existing interactive terminal remains Windows ConPTY.
- Claiming live WSL success when no distribution is installed on the build host.

## Approaches

1. Extend `shell_tool` with WSL flags. This minimizes tools but mixes Windows and Linux path/shell contracts and makes distribution selection ambiguous.
2. Add a dedicated `wsl_tool` backed by the existing bounded process capture. This keeps distro selection, `wslpath`, shell choice, and approval visible in one contract; it adds one tool but preserves the existing Windows shell behavior. **Selected** because the checklist names WSL as a distinct capability and the backend already routes platform tools independently.

## Behavior

- `list` runs `wsl.exe --list --quiet`; its UTF-16LE output is decoded explicitly.
- `inspect` runs fixed read-only identity commands in a selected installed distribution.
- `path_to_linux` and `path_to_windows` invoke `wslpath` with argv, never shell interpolation.
- `run` validates the distribution and a workspace-contained working directory, asks for owner approval showing the exact distro/shell/command/cwd/timeout, converts the cwd with `wslpath`, and runs the selected `bash`, `sh`, `zsh`, or `fish` with the command as one argv element.
- The run result preserves exit status, bounded stdout/stderr, artifact paths, timeout, and cancellation. Missing WSL is an actionable capability result, not an attempted install.

## Constraints and evidence

- No WSL distribution is currently installed on the Windows host. Unit and mocked integration tests can verify routing, argv construction, output decoding, approvals, and failure handling; live WSL execution remains unverified until a distribution is available.
- Microsoft documents `wsl --list --quiet`, `wsl --distribution ... --exec`, and `wslpath` for these operations. Linux-heavy builds on `/mnt/c` can be slower than builds on the distribution's Linux filesystem, so the tool reports the actual translated path and does not imply equal filesystem performance.

## Builder decisions

- Reuse `platform_tools._run_shell_capture` for output artifacts, bounds, timeout, and cancellation; add an optional decoder so WSL's UTF-16LE listing is handled without affecting existing UTF-8 callers.
- Use no extra package dependency and do not silently install/enable host components.
- Mark WSL partially implemented in the masterplan until a real installed distribution passes an end-to-end command and path conversion.
