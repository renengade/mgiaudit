# mgiaudit-rune-desktop

Native desktop shell for mgiaudit built on the [Rune](https://github.com/anomalyco/rune)
GPU UI framework (Rust).

- Rune dependency is pinned to `080b6271e3f0d3e15b2d7c0a718265217a6a8084`.
- UI keeps the original mgiaudit Everforest dark theme (`#21282d` sidebar, `#2d353b`
  main panel, `#a7c080` green accent, pixel `mgiaudit` wordmark, centered composer),
  with animated page transitions and a smoothly collapsible sidebar.
- The new-session `mgiaudit` wordmark is a 5×7 pin grid: hovering reveals a pair of eyes in
  the `d` counter, and clicking pops every pin apart (green scatter, rotation, gravity) before
  they spring back into place with a horizontal shimmer, inspired by OpenCode Rune's
  new-session wordmark Easter egg.
- Windows 11 style custom titlebar: minimize, maximize/restore and close caption
  buttons; `F11` toggles full screen.
- `./mgiaudit-rune-desktop` launches the app detached in its own session (`setsid` +
  `nohup`) and returns immediately, so closing the terminal leaves the window running.
  Logs: `~/.local/state/mgiaudit-desktop/rune-desktop.log`.
- File selection uses an in-app Rune picker modal (works without an XDG desktop portal,
  e.g. WSL2), preferring Windows folders (`Downloads` / `Desktop` / `Documents` under
  `/mnt/<drive>/Users/<user>`) and accepting typed Windows paths like `C:\Users\...`.
- Task composer supports `@` file references (current/recent directory first, Windows
  folders first, then workspace files) and `/` commands (`/mask`, `/restore`, `/analyze`,
  `/files`, `/policy`, `/audit`, `/model`, `/workspace`, `/clear`, `/help`), with
  keyboard Up/Down/Enter/Tab/Esc handling.
- The pipeline pill and model status pill in the composer are clickable: the first opens
  the mask-first workflow explanation, the second opens Settings -> LLM API connection.
- Long-running work (workbook/document inspect, masking, restore, upload, analysis) shows
  an in-page progress card with an animated progress ring, elapsed time, and Pause/Resume
  + Cancel controls. The backend `/api/job/control` endpoint cooperatively pauses (including
  SIGSTOP/SIGCONT for the OCR worker), resumes, or cancels the active job.
- The sidebar status footer was removed (the UI no longer shows “本地后端已连接”).
- `./mgiaudit-rune-desktop` prefers `target/release`; first-time builds default to release
  for smoother rendering (`MGIAUDIT_RUNE_DEBUG=1` forces the debug build for development).
- Settings now includes: workspace folder browser, editable OpenAI-compatible Base URL /
  model / API key / temperature / timeout / mode / Mock with presets, and the Audit log
  (formerly a separate sidebar menu). The sidebar file menu is renamed to “下载”.
- The Python daemon (`mgiaudit.desktop`) remains the backend for masking, vault,
  OCR, audit and restoration. The Rune app auto-starts it and calls the local
  `/api/*` HTTP endpoints.
- Linux/WSL runtime libraries: `libxkbcommon0`, `libwayland-client0` (and a Vulkan/CPU
  software fallback for rendering).

```bash
# from repository root
./mgiaudit-rune-desktop
# or explicitly:
cargo run --manifest-path rune-desktop/Cargo.toml
# production window:
cargo build --release --manifest-path rune-desktop/Cargo.toml
./rune-desktop/target/release/mgiaudit-rune-desktop
# optional headless screenshot (arguments keep the process in the foreground):
./rune-desktop/target/debug/mgiaudit-rune-desktop --snap /tmp/mgiaudit-rune.png
# foreground debugging:
MGIAUDIT_RUNE_FOREGROUND=1 ./mgiaudit-rune-desktop
```

Environment:
- `MGIAUDIT_PROJECT_ROOT`: repository root (auto-detected from cwd/executable).
- `MGIAUDIT_PYTHON`: Python interpreter used to start the daemon.
- `MGIAUDIT_DESKTOP_URL`: connect to an already running daemon URL.
- `MGIAUDIT_PICKER_DIR`: initial directory for the in-app file picker (defaults to
  Windows Downloads under `/mnt/c/Users/*` when present, then `~/Downloads`).
- `MGIAUDIT_RUNE_FOREGROUND=1`: keep the launcher attached to the terminal.
- `MGIAUDIT_RUNE_DEBUG=1`: allow/use the unoptimized debug binary (development only).
