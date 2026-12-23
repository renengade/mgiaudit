//! Runtime typography scaling for embedded hosts.
//!
//! OpenCode Rune's typography tokens are fixed constants tuned for its own app. An embedder
//! such as the mgiaudit desktop keeps its own font-size preference, so it can push a scale
//! factor here each frame. Text-style consumers in `opencode-ui` and `session-view` apply it at
//! the point where layouts are measured and painted, keeping wrapping, line heights and memo
//! stamps in sync with the rendered glyphs.

use std::cell::Cell;

use rune::TextStyle;

thread_local! {
    static SCALE: Cell<f32> = const { Cell::new(1.0) };
}

/// Sets the active typography scale for this UI thread. Non-finite or non-positive values
/// fall back to `1.0`; valid values are clamped to `0.5..=2.0`.
pub fn set(scale: f32) {
    let clean = if scale.is_finite() && scale > 0.0 {
        scale.clamp(0.5, 2.0)
    } else {
        1.0
    };
    SCALE.with(|cell| cell.set(clean));
}

/// The active typography scale (default `1.0`).
pub fn get() -> f32 {
    SCALE.with(Cell::get)
}

/// Returns `style` with size, line height and tracking multiplied by the active scale.
/// With the default scale (`1.0`), returns `style` unchanged.
pub fn apply(style: TextStyle) -> TextStyle {
    let scale = get();
    if (scale - 1.0).abs() < 1e-4 {
        return style;
    }
    TextStyle {
        size: style.size * scale,
        line_height: style.line_height * scale,
        tracking: style.tracking * scale,
        ..style
    }
}
