# mgiaudit-rune-desktop

Native desktop shell for mgiaudit built on the [Rune](https://github.com/anomalyco/rune)
GPU UI framework (Rust).

- Rune dependency is pinned to `d1bc8097ac0fc9231a1e20c6ba032f9107046232` (matching OpenCode Rune)
  with the Rune crate patches (`wgpu-hal`, `winit`, `sctk-adwaita`, `parley_engine`, `naga`) required
  by that revision. `rustls` is enabled with the `ring` provider for `opencode-kit`/`net-trust`.
- Route B embeds OpenCode Rune (`anomalyco/opencode-rune` rev
  `015fd9139798e77a7f8a1de9cf5e7d4be256acb8`) crates `session-view`, `opencode-kit`, `opencode-ui`,
  `opencode-runtime` and Rune `rune-kit`/`rune-knobs`. Session messages are converted into an
  `opencode_kit::model::Transcript` and rendered with `session_view::read_only` (virtualized OpenCode
  timeline: Markdown, tables, code blocks, attachment chips, copy/fold controls, overlays, theme support);
  `session_view::overlays` are mounted from the root view. Python remains the session/agent backend.
- UI keeps the original mgiaudit Everforest dark theme (`#21282d` sidebar, `#2d353b`
  main panel, `#a7c080` green accent, uppercase `MGIAUDIT` wordmark, centered composer),
  with animated page transitions and a smoothly collapsible sidebar.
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
  `/files`, `/policy`, `/audit`, `/model`, `/workspace`, `/prefs`, `/clear`, `/help`), with
  keyboard Up/Down/Enter/Tab/Esc handling.
- The pipeline pill and model status pill in the composer are clickable: the first opens
  the mask-first workflow explanation, the second opens Settings -> LLM API connection.
- Long-running work (workbook/document inspect, masking, restore, upload, analysis) shows
  an in-page progress card with an animated progress ring, elapsed time, and Pause/Resume
  + Cancel controls. The backend `/api/job/control` endpoint cooperatively pauses (including
  SIGSTOP/SIGCONT for the OCR worker), resumes, or cancels the active job.
- The sidebar status footer was removed (the UI no longer shows “本地后端已连接”).
- Restore supports both one-click local run restore and “还原其他文件” (browse any processed
  `.xlsx`): `/api/restore/processed/inspect` matches historical masked runs and
  `/api/restore/processed/apply` restores tokens/numbers/dates using the selected run's vault.
  Completed restore cards show only filename/path and statistics, not sample data rows.
- The new-session `MGIAUDIT` wordmark is an uppercase 78×14 3D pin board (498 cube pins:
  first four letters gray-green, last four cream, with recessed counter pins) ported from
  OpenCode Rune's `features/egg` pin board: pointer tilt / near-pin sink, click knock
  (`r=24`, `power=560`), drag trail knocks (`r=16`, `power=260`), gravity `2400` with
  wall / composer / panel-floor collisions, pile stacking on the composer edge and panel
  floor, and column-wave reassembly after 2 s idle (max 6 s). Hovering shows the eyes
  peeking from the `D` counter; `Enter`/Space knocks too. The titlebar uses matching flat
  uppercase `MGIAUDIT` blocks.
- **OpenCode Agent core (route A)**: this is the only real agent backend; all non-mock model
  requests use an isolated `opencode serve` sidecar managed by the Python daemon
  (`src/mgiaudit/desktop/opencode_bridge.py`; separate HOME/XDG dirs, config, SQLite and random
  port/password under `%APPDATA%\mgiaudit-desktop\opencode\` (WSL: `/mnt/c/Users/<user>/AppData/Roaming/...`),
  requires `opencode` v2+ CLI or
  `MGIAUDIT_OPENCODE_BIN`). Startup validates the OpenCode major version (v1 is rejected with an
  upgrade message), and upgrades follow OpenCode releases; MCP catalog changes are part of the
  config fingerprint so the sidecar restarts to pick up new tools. It defines a dedicated primary
  agent `mgiaudit` with permission rules that deny `*` and allow only `mgiaudit_*` MCP tools (no
  native read/edit/shell/web/subagent tools). The local MCP server (`src/mgiaudit/mcp_server.py`,
  `codemode: false`) exposes `list_datasets`, `inspect_dataset`, `run_code`, and the sandbox tools
  `sandbox_list`, `sandbox_read`, `sandbox_write`, `sandbox_bash`; the daemon
  (`src/mgiaudit/agent_datasets.py`) keeps raw files local, returns only masked schema/samples and
  masked/scaled result previews to the model, runs model-written pandas code in the existing
  validator/sandbox on the masked frame, restores results locally via the vault, scrubs
  questions/filenames before sending, and restores tokens in the final answer. All read/write/bash
  operations are limited to a per-OpenCode-session sandbox workspace (`/workspace`): relative paths
  only, no traversal/symlink escape, and `sandbox_bash` runs in bubblewrap (`--unshare-net/pid/ipc/
  uts`, read-only host root with home/config/project/credentials masked, only `/workspace` and a
  private `/tmp` writable, clean environment, timeout and output cap); missing `bwrap` fails closed.
  mgiaudit sessions persist `opencode_session_id`, reuse OpenCode multi-turn context, interrupt
  OpenCode on cancel, and delete the remote session/datasets/sandbox workspace with the local
  session. Harness v2 is sent as a local constraint block in each prompt. Only an explicitly
  offline `mock` fixture (tests/offline demos only, no model call) uses the old deterministic
  Python path. The timeline also shows a compact tool summary (`Tools: mgiaudit_sandbox_bash ×n`).
- Interactive sessions (OpenCode Rune session-view + `src/session_runtime.rs`): each send creates or
  continues a persisted session under the workspace `sessions/` directory (`/api/agent/run` accepts
  `session_id`; `/api/sessions`, `/api/sessions/<id>`, `/api/sessions/delete`). The sidebar lists sessions
  (select, delete, new); the session page renders the OpenCode `session-view` timeline from a converted
  `Transcript` with a fixed bottom composer. Result previews, masked-copy info, provider meta and harness
  labels are converted to Markdown so they render in the OpenCode timeline. The composer auto-grows up to
  the configured line cap (`auto_grow`, default 8, preference 2–16), submits on Enter or Ctrl/⌘+Enter
  (preference), recalls prompt history with ↑/↓ (toggleable, restoring unsent drafts), keeps per-session
  drafts, dedupes attachments, and inserts an optimistic user message plus working/stop row on send.
  Sending while a run is active queues the prompt (visible above the draft, removable/clearable) and dispatches
  it automatically when the current run finishes. Send turns into Stop for an empty draft; `Esc` / `Ctrl+G`,
  the inline Stop button and the progress-card Cancel stop generation and restore the prompt to the composer
  (cancelled backend turns are not persisted; failed sends restore the draft and remove the history entry).
- The LLM page answers from the attached file and the user's question directly; it never writes a
  `*_分析报告_*.xlsx` workbook. Only “先脱敏 · 再分析” additionally saves a masked copy to `downloads/`.
- Settings uses a left “设置项目” navigation column (local workspace / LLM API connection / preferences /
  mask & restore log) and a right detail pane showing only the selected section. **Preferences** holds:
  - **Appearance**: language 中文 / English (switches navigation, sessions, settings, dialogs and picker
    copy), theme Everforest Dark / OpenCode Dark / Light, whole-UI zoom 80%–150% (5% steps via `Cx::zoom`),
    11–20 pt font size (default 13.5, A-/A+) and Inter / IBM Plex Mono family.
  - **Composer & sessions (route B)**: send key Enter or Ctrl/⌘+Enter (the other inserts newlines),
    auto-grow max lines 2–16 (default 8), ↑/↓ history recall on/off, queue-while-running on/off,
    restore draft on stop/failure on/off, result preview rows 2–20 (default 6).
  - **Agent Harness (backend-authoritative, layered)**: presets are bundles (Balanced / Data analyst /
    Audit review / Concise / Custom); editing a bundled field marks it overridden. Fields: reply language,
    answer style, file policy, citations (Off / Recommended / Required), general knowledge (Strict /
    Hybrid / Open), history messages 0–40 (0=none), history char budget 2000–80000, custom instructions
    (max 2000 chars), plus `tool_policy` (read_workspace/local_compute/write_downloads/network/shell
    allow/ask/deny) shown/injected as constraints while actual file/bash operations are always confined
    to the bubblewrap-backed `mgiaudit_sandbox_*` workspace tools. The Python backend resolves global `settings.json.harness` → workspace
    `.mgiaudit/harness.json` → session override → request `harness_override`, loads `.mgiaudit/AGENTS.md`
    or `HARNESS.md`, composes QA and file prompts with fixed precedence, enforces `file_policy=required`
    and validates required citations (`【依据：工作表=…；列=…】`). Workspace skills
    `.mgiaudit/skills/*.md` and built-ins (`reconcile`, `anomaly`, `audit-review`, `summary-report`,
    `field-check`) load on demand via `/skill <id> <question>` or the request `skills` list. Context is
    bounded by both message count and char budget; omitted history yields local user-topic summaries
    only, `/compact` stores a local compaction checkpoint, and `/context` shows the last turn's usage.
    The session header `Harness` pill cycles and persists a session-level override via
    `PUT /api/sessions/<id>/harness`. Every assistant turn stores a reproducible snapshot (version,
    config hash, prompt hash, source layers, model/effort, skills, context stats, custom-instruction
    hash — never the custom text); the timeline shows `Harness` once and then only on effective changes.
    The Preferences Harness card shows effective sources/workspace rules/overridden fields/tool policy
    and a Prompt preview dialog (`GET /api/harness/preview`); schema/export/import endpoints are also
    exposed (`GET /api/harness/schema|export`, `POST /api/harness/import`, `GET /api/skills`).
  Preferences and Harness persist to `settings.json` (0600) under `ui` / `preferences` / `harness` and
  apply immediately after saving; `PUT /api/settings` validates partial updates. The LLM API card exposes
  Base URL, model, API key and thinking effort (Default / Minimal / Low / Medium / High, sent as
  `reasoning_effort` only when set). The log page shows only mask/restore metadata (no separate task
  records/audit split; `/api/audit` returns mask/restore events only). The settings entry is pinned at the
  bottom of the sidebar; the main sidebar keeps only 新建 / 脱敏 / 还原. After navigating from the
  composer with a `/` command (Mask / Restore / Downloads / Settings), use the header “返回” button or
  `Esc` to return to the previous conversation and keep its draft. Sessions are archived first from the
  session list; archived sessions live in a collapsed “已归档” section where they can be restored or
  permanently deleted via a confirmation dialog (`POST /api/sessions/archive`).
- The workspace line under the composer is clickable and opens the folder picker to switch the
  working directory directly (saving via `/api/settings` and refreshing sessions/files).
- The task composer no longer requires a data file: sending a question with no attached/`@` file
  calls `POST /api/agent/run` with empty `paths`, returns `kind: "qa"` with `qa.answer`, and the
  result page shows an answer card with no generated report file.
- The new-session composer defaults to “直接分析” (analyse the current file directly, without
  pre-generating a masked copy, for files that are already masked); the pipeline pill toggles
  between “直接分析” and “先脱敏 · 再分析”, and a help button opens the mode explanation dialog.
  The backend `/api/agent/run` accepts `mask_first` (default `false`): direct mode skips the
  extra masked workbook copy and writes no report file, while `mask_first: true` also generates
  and saves a masked copy under `downloads/`.
- The pinned-pin floor and left/right walls follow the real workspace `main-panel` rect read via
  `Cx::layout` (wordmark, composer and root rects too), so fallen pins pile inside the main
  workspace in both windowed and fullscreen/resized modes.
- The Downloads page has a per-row “...” action menu: open file location, copy path, rename
  (with validation and duplicate checks) and delete (with confirmation). These call the
  restricted `/api/workspace/reveal|rename|delete` endpoints, which only allow files under
  `uploads/` and `downloads/`.
- `./mgiaudit-rune-desktop` prefers `target/release`; first-time builds default to release
  for smoother rendering (`MGIAUDIT_RUNE_DEBUG=1` forces the debug build for development).
- Settings now includes: workspace folder browser, editable OpenAI-compatible Base URL /
  model / API key / thinking effort with presets, a “测试连接” action
  (`POST /api/llm/test`) that must pass before “保存 API 设置” is enabled, the preferences page
  (appearance + composer/session options), and the mask/restore log. The default preset is OpenCode Go
  (`https://opencode.ai/inference/go/openai/v1`, model `deepseek-v4.1-flash`), and requests
  include a stable `x-opencode-session` header. The sidebar file menu is renamed to “下载”.
- The Python daemon (`mgiaudit.desktop`) remains the backend for masking, vault,
  OCR, mask/restore logging and restoration. The Rune app auto-starts it and calls the local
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

Windows native build:
- `.github/workflows/windows-release.yml` builds `mgiaudit-rune-desktop.exe` on
  `windows-latest` for `v*` tags (and workflow_dispatch) and publishes
  `mgiaudit-rune-desktop-windows-x64.zip` on the GitHub Release.
- The native Windows exe uses Windows paths/IME and connects to a running backend via
  `MGIAUDIT_DESKTOP_URL` (for example a WSL daemon) or auto-starts a local Windows Python
  backend (`pyproject.toml` + `.venv\Scripts\python.exe`). See [`../WINDOWS.md`](../WINDOWS.md).

Environment:
- `MGIAUDIT_PROJECT_ROOT`: repository root (auto-detected from cwd/executable).
- `MGIAUDIT_PYTHON`: Python interpreter used to start the daemon.
- `MGIAUDIT_DESKTOP_URL`: connect to an already running daemon URL.
- `MGIAUDIT_PICKER_DIR`: initial directory for the in-app file picker (defaults to
  Windows Downloads under `/mnt/c/Users/*` when present, then `~/Downloads`).
- `MGIAUDIT_RUNE_FOREGROUND=1`: keep the launcher attached to the terminal.
- `MGIAUDIT_RUNE_DEBUG=1`: allow/use the unoptimized debug binary (development only).
