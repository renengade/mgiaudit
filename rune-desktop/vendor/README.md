# Vendored OpenCode Rune crates

These crates are copied from [anomalyco/opencode-rune](https://github.com/anomalyco/opencode-rune) at
commit `015fd9139798e77a7f8a1de9cf5e7d4be256acb8` (MIT license, see `OPENCODE_RUNE_LICENSE`):

- `opencode-ui`
- `session-view`

They are vendored so the desktop app can apply its own `ui.font_size` preference to the
embedded OpenCode timeline. `opencode-ui::type_scale` exposes a thread-local typography scale;
`session-view::set_type_scale` pushes it, and `session-view` / `opencode-ui` apply it wherever
text styles are laid out, measured or painted. `opencode_ui::readability::stamp` includes the
scale so timeline memoization invalidates when the setting changes. The `opencode-ui` theme JSON
assets from `apps/desktop/assets/` are copied under `opencode-ui/assets/`.

Everything else is unchanged; upstream bug fixes should be re-vendored from the pinned commit.
