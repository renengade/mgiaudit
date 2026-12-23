//! The homepage `MGIAUDIT` wordmark as a 3D pin board, ported from OpenCode Rune's
//! `features/egg` pin board (`pins/mod.rs`, `pins/machine.rs`, `pins/physics.rs`,
//! `pins/draw.rs`) onto Rune's vector `Shape` canvas.
//!
//! The board is the same 78x14 pin grid and 8-letter layout as OpenCode's wordmark: each
//! letter is a 4x5 block glyph built from 2x2 pins, with lit face pins and recessed counter
//! pins. The physics, pointer tilt, drag trail, knock impulses, composer pile stacking,
//! reassembly wave and cube shading follow the original algorithms.

use std::f64::consts::{FRAC_PI_2, FRAC_PI_4, PI, SQRT_2};

use rune::{Color, Shape};

pub const WM_COLS: usize = 78;
pub const WM_ROWS: usize = 14;

/// The canvas sits 30 points above the composer (`margin-bottom` in the page layout), so
/// piles settle just above the composer's top edge.
const COMPOSER_GAP: f64 = 30.0;

/// OpenCode Rune's rest tilt: pins extrude up/right even at rest, giving the board its 3D look.
const REST_TILT: [f64; 2] = [0.42, 0.70];
/// The board's light direction (normalized).
const LIGHT: [f64; 2] = [0.552380364401192, -0.8335921862781622];
const SHADES: usize = 16;
/// Counter pins knocked loose read as cubes using the faint colour.
const LOOSE: usize = 4;

const EPS: f64 = 0.000_001;

// 8 uppercase letters, each 4x5 blocks (each block = 2x2 pins), in OpenCode's block style:
// `F` face pins, `C` recessed counter pins (dark lower/inset half), `.` empty.
const GLYPHS: [[&str; 5]; 8] = [
    // M
    ["F..F", "FFFF", "FCCF", "FCCF", "FCCF"],
    // G
    [".FFF", "FCCC", "FCFF", "FCCF", ".FFF"],
    // I
    ["FFFF", ".FF.", ".FF.", ".FF.", "FFFF"],
    // A
    [".FF.", "FCCF", "FFFF", "FCCF", "FCCF"],
    // U
    ["FCCF", "FCCF", "FCCF", "FCCF", ".FF."],
    // D
    ["FFF.", "FCCF", "FCCF", "FCCF", "FFF."],
    // I
    ["FFFF", ".FF.", ".FF.", ".FF.", "FFFF"],
    // T
    ["FFFF", ".FF.", ".FF.", ".FF.", ".FF."],
];

/// The `M` is drawn at cell resolution (8x10 pins) so its inner V is legible at pin scale.
const M_GLYPH: [&str; 10] = [
    "FF....FF",
    "FFF..FFF",
    "FFF..FFF",
    "FF.FF.FF",
    "FF.FF.FF",
    "FF.FF.FF",
    "FF....FF",
    "FF....FF",
    "FF....FF",
    "FF....FF",
];

#[derive(Clone, Copy, Debug, Default, PartialEq)]
pub struct WmColors {
    side: [[Color; SHADES + 1]; 5],
    face: [[Color; SHADES + 1]; 5],
    socket_rim: Color,
    socket_floor: Color,
    shadow: Color,
    highlight: Color,
    lowlight: Color,
    pub eye: Color,
}

impl WmColors {
    pub fn new(
        bg: [f64; 3],
        faint: [f64; 3],
        muted: [f64; 3],
        base: [f64; 3],
        brand: [f64; 3],
    ) -> Self {
        let levels = [bg, mix3(bg, faint, 0.5), muted, base, faint];
        let dark = (bg[0] * 0.2126 + bg[1] * 0.7152 + bg[2] * 0.0722) < 128.0;
        let black = [0.0; 3];
        let mut side = [[Color::TRANSPARENT; SHADES + 1]; 5];
        let mut face = [[Color::TRANSPARENT; SHADES + 1]; 5];
        for lv in 0..5 {
            for i in 0..=SHADES {
                let t = i as f64 / SHADES as f64;
                let s = mix3(black, levels[lv], 0.3 + 0.5 * t);
                side[lv][i] = color(s, 1.0);
                let f = mix3(levels[lv], brand, t * if lv == 1 { 0.4 } else { 0.85 });
                face[lv][i] = color(f, 1.0);
            }
        }
        Self {
            side,
            face,
            socket_rim: color(mix3(bg, black, if dark { 0.6 } else { 0.16 }), 1.0),
            socket_floor: color(mix3(bg, black, if dark { 0.35 } else { 0.08 }), 1.0),
            shadow: color(black, if dark { 0.30 } else { 0.12 }),
            highlight: color([255.0; 3], 0.20),
            lowlight: color(black, 0.20),
            // The eyes peeking from the D counter use the cream text colour.
            eye: Color::srgb(0xd3c6aa),
        }
    }

    pub fn everforest() -> Self {
        Self::new(
            [45.0, 53.0, 59.0],   // main panel background
            [122.0, 129.0, 118.0],
            [150.0, 160.0, 147.0],
            [211.0, 198.0, 170.0],
            [167.0, 192.0, 128.0],
        )
    }
}

fn mix3(a: [f64; 3], b: [f64; 3], t: f64) -> [f64; 3] {
    [
        a[0] + (b[0] - a[0]) * t,
        a[1] + (b[1] - a[1]) * t,
        a[2] + (b[2] - a[2]) * t,
    ]
}

fn js_round(v: f64) -> f64 {
    (v + 0.5).floor()
}

fn color(c: [f64; 3], alpha: f64) -> Color {
    Color::srgba_u8(
        js_round(c[0]).clamp(0.0, 255.0) as u8,
        js_round(c[1]).clamp(0.0, 255.0) as u8,
        js_round(c[2]).clamp(0.0, 255.0) as u8,
        (js_round(alpha * 255.0)).clamp(0.0, 255.0) as u8,
    )
}

fn shade_of(v: f64) -> usize {
    js_round(v.clamp(0.0, 1.0) * SHADES as f64) as usize
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
enum PinPhase {
    Home,
    Air,
    Rest,
    Return,
    Out,
}

#[derive(Clone, Copy, Debug)]
struct Pin {
    c: u8,
    r: u8,
    /// 1 = recessed counter, 2 = first word half ("MGIA"), 3 = second half ("UDIT").
    lv: u8,
    hx: f64,
    hy: f64,
    x: f64,
    y: f64,
    vx: f64,
    vy: f64,
    z: f64,
    zv: f64,
    e: f64,
    rot: f64,
    spin: f64,
    phase: PinPhase,
    pop: f64,
    pop_at: f64,
    bucket: usize,
    on_composer: bool,
    level: usize,
    x0: f64,
    y0: f64,
    rot0: f64,
    t0: f64,
    duration: f64,
    lift: f64,
    fd: f64,
    bd: f64,
}

impl Pin {
    fn new(c: u8, r: u8, lv: u8) -> Self {
        Self {
            c,
            r,
            lv,
            hx: 0.0,
            hy: 0.0,
            x: 0.0,
            y: 0.0,
            vx: 0.0,
            vy: 0.0,
            z: 0.0,
            zv: 0.0,
            e: 0.0,
            rot: 0.0,
            spin: 0.0,
            phase: PinPhase::Home,
            pop: 0.0,
            pop_at: 0.0,
            bucket: 0,
            on_composer: false,
            level: 0,
            x0: 0.0,
            y0: 0.0,
            rot0: 0.0,
            t0: 0.0,
            duration: 0.0,
            lift: 0.0,
            fd: 1.0,
            bd: 1.0,
        }
    }

    fn resting(&self) -> bool {
        matches!(self.phase, PinPhase::Home | PinPhase::Out)
    }

    fn pop_of(&self, now: f64) -> f64 {
        if self.pop == 0.0 {
            return 0.0;
        }
        let t = now - self.pop_at;
        self.pop * (1.0 - (-t * 22.0).exp()) * (-t * 2.6).exp()
    }
}

#[derive(Clone, Copy, Debug, Default, PartialEq)]
struct WindowRects {
    panel: Option<[f32; 4]>,
    logo: Option<[f32; 4]>,
    root: Option<[f32; 4]>,
    composer: Option<[f32; 4]>,
}

#[derive(Clone, Copy, Debug, PartialEq)]
struct WmView {
    w: f64,
    h: f64,
    x0: f64,
    y0: f64,
    pitch: f64,
    depth: f64,
    size: f64,
    activity: f64,
    /// Bottom of the main panel, in local canvas points (where fallen pins pile up).
    floor_h: f64,
    /// Horizontal pin-centre bounds inside the main panel, in local canvas points.
    wall_left: f64,
    wall_right: f64,
    /// Composer left, right and top edges in local canvas points.
    composer: Option<[f64; 3]>,
}

impl Default for WmView {
    fn default() -> Self {
        Self {
            w: 0.0,
            h: 0.0,
            x0: 0.0,
            y0: 0.0,
            pitch: 7.0,
            depth: 12.0,
            size: 6.0,
            activity: 0.0,
            floor_h: 0.0,
            wall_left: 0.0,
            wall_right: 0.0,
            composer: None,
        }
    }
}

#[derive(Clone, Copy, Debug, PartialEq)]
enum Pointer {
    Outside,
    Entering,
    Inside {
        x: f64,
        y: f64,
        lx: f64,
        ly: f64,
        vx: f64,
        vy: f64,
    },
    Reentering {
        x: f64,
        y: f64,
        vx: f64,
        vy: f64,
    },
}

enum PointerStep {
    Enter,
    Move { x: f64, y: f64 },
    Down { x: f64, y: f64 },
    Leave,
    Step { dt: f64 },
}

impl Default for Pointer {
    fn default() -> Self {
        Self::Outside
    }
}

impl Pointer {
    fn step(&mut self, event: PointerStep) -> Option<(f64, f64, f64, f64)> {
        match event {
            PointerStep::Enter => match *self {
                Pointer::Outside => *self = Pointer::Entering,
                Pointer::Inside { x, y, vx, vy, .. } => {
                    *self = Pointer::Reentering { x, y, vx, vy }
                }
                _ => {}
            },
            PointerStep::Move { x, y } => match *self {
                Pointer::Outside | Pointer::Entering => {
                    *self = Pointer::Inside {
                        x,
                        y,
                        lx: x,
                        ly: y,
                        vx: 0.0,
                        vy: 0.0,
                    }
                }
                Pointer::Inside { lx, ly, vx, vy, .. } => {
                    *self = Pointer::Inside {
                        x,
                        y,
                        lx,
                        ly,
                        vx,
                        vy,
                    }
                }
                Pointer::Reentering { vx, vy, .. } => {
                    *self = Pointer::Inside {
                        x,
                        y,
                        lx: x,
                        ly: y,
                        vx,
                        vy,
                    }
                }
            },
            PointerStep::Down { x, y } => match *self {
                Pointer::Inside { lx, ly, vx, vy, .. } => {
                    *self = Pointer::Inside {
                        x,
                        y,
                        lx,
                        ly,
                        vx,
                        vy,
                    }
                }
                Pointer::Reentering { vx, vy, .. } => {
                    *self = Pointer::Reentering { x, y, vx, vy }
                }
                _ => {
                    *self = Pointer::Inside {
                        x,
                        y,
                        lx: x,
                        ly: y,
                        vx: 0.0,
                        vy: 0.0,
                    }
                }
            },
            PointerStep::Leave => *self = Pointer::Outside,
            PointerStep::Step { dt } => match *self {
                Pointer::Inside {
                    x,
                    y,
                    lx,
                    ly,
                    mut vx,
                    mut vy,
                } => {
                    vx += ((x - lx) / dt - vx) * 0.5;
                    vy += ((y - ly) / dt - vy) * 0.5;
                    *self = Pointer::Inside {
                        x,
                        y,
                        lx: x,
                        ly: y,
                        vx,
                        vy,
                    };
                    return Some((x, y, vx, vy));
                }
                Pointer::Reentering {
                    x,
                    y,
                    mut vx,
                    mut vy,
                } => {
                    vx *= 0.5;
                    vy *= 0.5;
                    *self = Pointer::Reentering { x, y, vx, vy };
                    return Some((x, y, vx, vy));
                }
                _ => {}
            },
        }
        None
    }
}

#[derive(Clone, Copy, Debug, PartialEq)]
struct BoardState {
    dragging: bool,
    drag_x: f64,
    drag_y: f64,
    knocked_at: f64,
}

impl Default for BoardState {
    fn default() -> Self {
        Self {
            dragging: false,
            drag_x: 0.0,
            drag_y: 0.0,
            knocked_at: -99.0,
        }
    }
}

#[derive(Clone, Copy, Debug, Default)]
struct Rng64 {
    state: u64,
}

impl Rng64 {
    fn new() -> Self {
        Self { state: 1 }
    }

    fn next(&mut self) -> f64 {
        if self.state == 0 {
            self.state = 1;
        }
        self.state ^= self.state >> 12;
        self.state ^= self.state << 25;
        self.state ^= self.state >> 27;
        (self
            .state
            .wrapping_mul(0x2545_F491_4F6C_DD1D)
            >> 11) as f64
            / ((1u64 << 53) as f64)
    }
}

pub struct WmBoard {
    pins: Vec<Pin>,
    view: WmView,
    board: BoardState,
    tilt: [f64; 2],
    pointer: Pointer,
    piles_top: Vec<usize>,
    piles_floor: Vec<usize>,
    rng: Rng64,
    clock: f64,
    last_eval: Option<f64>,
    window_rects: WindowRects,
}

impl WmBoard {
    pub fn new() -> Self {
        let mut pins = Vec::with_capacity(560);
        for (row, line) in M_GLYPH.iter().enumerate() {
            for (col, ch) in line.bytes().enumerate() {
                let lv = match ch {
                    b'F' => 2,
                    b'C' => 1,
                    _ => continue,
                };
                pins.push(Pin::new(col as u8, (2 + row) as u8, lv));
            }
        }
        for (letter_idx, glyph) in GLYPHS.iter().enumerate().skip(1) {
            let letter_col = letter_idx * 10;
            let face_lv = if letter_idx < 4 { 2 } else { 3 };
            for (block_row, row) in glyph.iter().enumerate() {
                for (block_col, ch) in row.bytes().enumerate() {
                    let lv = match ch {
                        b'F' => face_lv,
                        b'C' => 1,
                        _ => continue,
                    };
                    for dy in 0..2 {
                        for dx in 0..2 {
                            let c = (letter_col + block_col * 2 + dx) as u8;
                            let r = (2 + block_row * 2 + dy) as u8;
                            pins.push(Pin::new(c, r, lv));
                        }
                    }
                }
            }
        }
        Self {
            pins,
            view: WmView::default(),
            board: BoardState::default(),
            tilt: REST_TILT,
            pointer: Pointer::Outside,
            piles_top: Vec::new(),
            piles_floor: Vec::new(),
            rng: Rng64::new(),
            clock: 0.0,
            last_eval: None,
            window_rects: WindowRects::default(),
        }
    }

    /// Supply window layout rects captured by the view via `Cx::layout`, so the
    /// pin-board floor/walls follow the real main workspace in any window size.
    pub fn set_window_rects(
        &mut self,
        panel: Option<[f32; 4]>,
        logo: Option<[f32; 4]>,
        root: Option<[f32; 4]>,
        composer: Option<[f32; 4]>,
    ) -> bool {
        let next = WindowRects {
            panel,
            logo,
            root,
            composer,
        };
        if self.window_rects == next {
            return false;
        }
        self.window_rects = next;
        true
    }

    /// Lays the 78x14 pin grid out inside the canvas box, as OpenCode Rune's `Pins::layout`.
    /// The pin floor and horizontal walls come from the main workspace panel rect.
    pub fn set_layout(&mut self, w: f32, h: f32) -> bool {
        let w = w as f64;
        let h = h as f64;
        let pitch = (w / WM_COLS as f64).round().max(3.0);
        let depth = pitch * 1.7;
        let x0 = ((w - pitch * WM_COLS as f64) / 2.0).round();
        let y0 = ((h - pitch * WM_ROWS as f64) / 2.0).round();
        let (wall_left, wall_right, floor_h, composer_rect) =
            self.compute_bounds(w, h, pitch, depth);
        if (self.view.w - w).abs() < 0.01
            && (self.view.h - h).abs() < 0.01
            && (self.view.pitch - pitch).abs() < 0.01
            && (self.view.x0 - x0).abs() < 0.01
            && (self.view.y0 - y0).abs() < 0.01
            && (self.view.floor_h - floor_h).abs() < 0.01
            && (self.view.wall_left - wall_left).abs() < 0.01
            && (self.view.wall_right - wall_right).abs() < 0.01
            && self.view.composer == composer_rect
        {
            return false;
        }
        self.view.w = w;
        self.view.h = h;
        self.view.floor_h = floor_h;
        self.view.wall_left = wall_left;
        self.view.wall_right = wall_right;
        self.view.pitch = pitch;
        self.view.depth = depth;
        self.view.size = pitch * 0.8;
        self.view.x0 = x0;
        self.view.y0 = y0;
        self.view.composer = composer_rect;
        for p in &mut self.pins {
            p.hx = x0 + (f64::from(p.c) + 0.5) * pitch;
            p.hy = y0 + (f64::from(p.r) + 0.5) * pitch;
            if p.phase == PinPhase::Home {
                p.x = p.hx;
                p.y = p.hy;
            } else if p.phase == PinPhase::Rest {
                p.phase = PinPhase::Air;
                p.vx = 0.0;
                p.vy = 0.0;
            }
        }
        let span = (wall_right - wall_left).max(pitch);
        let buckets = (span / pitch).ceil() as usize + 1;
        self.piles_top = vec![0; buckets];
        self.piles_floor = vec![0; buckets];
        true
    }

    fn compute_bounds(
        &self,
        w: f64,
        h: f64,
        pitch: f64,
        depth: f64,
    ) -> (f64, f64, f64, Option<[f64; 3]>) {
        let rects = self.window_rects;
        let (mut left, mut right, mut bottom) = (0.0, w, h + COMPOSER_GAP);
        if let Some(logo) = rects.logo {
            let logo_x = f64::from(logo[0]);
            let logo_y = f64::from(logo[1]);
            if let Some(panel) = rects.panel {
                let panel_left = f64::from(panel[0]);
                let panel_right = panel_left + f64::from(panel[2]);
                let panel_bottom = f64::from(panel[1]) + f64::from(panel[3]);
                let root_bottom = rects
                    .root
                    .map(|r| f64::from(r[1]) + f64::from(r[3]))
                    .unwrap_or(panel_bottom);
                let visible_bottom = panel_bottom.min(root_bottom);
                let pad_x = (pitch * 2.0).max(10.0);
                left = panel_left - logo_x + pad_x;
                right = panel_right - logo_x - pad_x;
                // Keep loose cubes' extruded sides inside the workspace above its bottom edge.
                let pad_y = depth * REST_TILT[1] + pitch;
                bottom = visible_bottom - logo_y - pad_y;
            } else if let Some(root) = rects.root {
                let visible_bottom = f64::from(root[1]) + f64::from(root[3]);
                let pad_y = depth * REST_TILT[1] + pitch;
                bottom = visible_bottom - logo_y - pad_y;
            }
        }
        if right - left < pitch * 12.0 {
            left = 0.0;
            right = w;
        }
        let floor = bottom.max(h + pitch * 4.0);
        let composer = rects
            .composer
            .zip(rects.logo)
            .map(|(c, logo)| {
                [
                    f64::from(c[0] - logo[0]),
                    f64::from(c[0] + c[2] - logo[0]),
                    f64::from(c[1] - logo[1]),
                ]
            })
            .or(Some([0.0, w, h + COMPOSER_GAP]));
        (left, right, floor, composer)
    }

    fn composer_surface(&self) -> f64 {
        self.view.composer.map_or(f64::INFINITY, |c| {
            c[2] - self.view.depth * REST_TILT[1]
        })
    }

    fn on_composer(&self, bucket: usize) -> bool {
        let x = self.view.wall_left + (bucket as f64 + 0.5) * self.view.pitch;
        self.view
            .composer
            .is_some_and(|c| x > c[0] + 2.0 && x < c[1] - 2.0)
    }

    /// Whether the frame loop should keep running (any loose pin, return wave, or tilt/sink).
    pub fn animating(&self) -> bool {
        self.view.activity > 1e-3 || self.pins.iter().any(|p| !p.resting())
    }

    pub fn pointer_inside(&self) -> bool {
        matches!(self.pointer, Pointer::Inside { .. } | Pointer::Reentering { .. })
    }

    fn wake_clock(&mut self, now: f64) {
        self.clock = now;
        if self
            .last_eval
            .is_none_or(|last| now - last > 0.25 || now < last)
        {
            self.last_eval = Some(now);
        }
    }

    pub fn pointer_enter(&mut self, now: f64) {
        self.wake_clock(now);
        self.pointer.step(PointerStep::Enter);
        self.view.activity = self.view.activity.max(0.2);
    }

    pub fn pointer_leave(&mut self, now: f64) {
        self.wake_clock(now);
        self.pointer.step(PointerStep::Leave);
        self.view.activity = self.view.activity.max(0.2);
    }

    pub fn pointer_move(&mut self, x: f64, y: f64, now: f64) {
        self.wake_clock(now);
        self.pointer.step(PointerStep::Move { x, y });
        self.view.activity = self.view.activity.max(0.2);
    }

    pub fn pointer_down(&mut self, x: f64, y: f64, now: f64) {
        self.wake_clock(now);
        self.pointer.step(PointerStep::Down { x, y });
        self.board.dragging = true;
        self.board.drag_x = x;
        self.board.drag_y = y;
        self.knock(x, y, 24.0, 560.0, [0.0, 0.0], now);
        self.view.activity = self.view.activity.max(0.5);
    }

    pub fn pointer_drag(&mut self, x: f64, y: f64, now: f64) {
        self.pointer_move(x, y, now);
    }

    /// Keyboard activation: a knock at the logo's centre.
    pub fn knock_center(&mut self, now: f64) {
        self.wake_clock(now);
        let x = self.view.x0 + 39.0 * self.view.pitch;
        let y = self.view.y0 + 7.0 * self.view.pitch;
        self.knock(x, y, 24.0, 560.0, [0.0, 0.0], now);
        self.view.activity = self.view.activity.max(0.5);
    }

    /// Paint-time entry point: lays out for the canvas size and draws at the latest clock.
    pub fn draw_sized(
        &mut self,
        w: f32,
        h: f32,
        shape: Shape,
        colors: &WmColors,
    ) -> Shape {
        self.set_layout(w, h);
        let now = self.clock;
        self.draw_into(shape, now, colors)
    }

    pub fn pointer_up(&mut self, now: f64) {
        self.wake_clock(now);
        self.board.dragging = false;
        self.view.activity = self.view.activity.max(0.2);
    }

    fn knock(
        &mut self,
        x: f64,
        y: f64,
        radius: f64,
        power: f64,
        carry: [f64; 2],
        now: f64,
    ) {
        let mut hits: Vec<usize> = self
            .pins
            .iter()
            .enumerate()
            .filter(|(_, p)| (p.x - x).hypot(p.y - y) <= radius)
            .map(|(i, _)| i)
            .collect();
        for &i in &hits {
            if self.pins[i].phase == PinPhase::Rest {
                self.unstack(i);
            }
        }
        for &i in &hits {
            let (p, rng) = (&mut self.pins[i], &mut self.rng);
            let (dx, dy) = (p.x - x, p.y - y);
            let dist = match dx.hypot(dy) {
                0.0 => 1.0,
                d => d,
            };
            let f = 1.0 - dist / radius;
            let home = p.phase == PinPhase::Home;
            p.phase = PinPhase::Air;
            p.e = 1.0;
            p.vx = (if home { 0.0 } else { p.vx * 0.3 })
                + (dx / dist) * power * f
                + carry[0]
                + (rng.next() - 0.5) * 60.0;
            p.vy = (if home { 0.0 } else { p.vy.min(0.0) * 0.3 })
                + (dy / dist) * power * f
                + carry[1]
                - (if home { 220.0 } else { 420.0 })
                - 380.0 * f;
            p.spin += (rng.next() - 0.5) * 18.0;
            p.pop = 0.35 + 0.65 * f;
            p.pop_at = now;
        }
        hits.clear();
        self.board.knocked_at = now;
        self.view.activity = self.view.activity.max(0.5);
    }

    fn unstack(&mut self, i: usize) {
        let (top, bucket, level) = (
            self.pins[i].on_composer,
            self.pins[i].bucket,
            self.pins[i].level,
        );
        for o in &mut self.pins {
            if o.phase != PinPhase::Rest
                || o.on_composer != top
                || o.bucket != bucket
                || o.level < level
            {
                continue;
            }
            let (r1, r2, r3) = (self.rng.next(), self.rng.next(), self.rng.next());
            o.phase = PinPhase::Air;
            o.vx = (r1 - 0.5) * 120.0;
            o.vy = -80.0 - r2 * 120.0;
            o.spin += (r3 - 0.5) * 6.0;
        }
        let heights = if top {
            &mut self.piles_top
        } else {
            &mut self.piles_floor
        };
        if bucket < heights.len() {
            heights[bucket] = heights[bucket].min(level);
        }
    }

    fn settle(&mut self, i: usize, start: usize, top: bool) {
        let len = self.piles_top.len();
        let mut b = start;
        if b >= len {
            return;
        }
        for _ in 0..14 {
            let hs = if top { &self.piles_top } else { &self.piles_floor };
            let mut options = [0usize; 2];
            let mut n = 0;
            let prev = b.wrapping_sub(1);
            let next = b + 1;
            for o in [prev, next] {
                if o >= len {
                    continue;
                }
                let ok = if top && !self.on_composer(o) {
                    hs.get(b).copied().unwrap_or(0) > 0
                } else {
                    hs.get(o).copied().unwrap_or(0) < hs.get(b).copied().unwrap_or(0)
                };
                if ok {
                    options[n] = o;
                    n += 1;
                }
            }
            if n == 0 {
                continue;
            }
            let r = self.rng.next();
            b = options[(r * n as f64).floor() as usize];
        }
        let pitch = self.view.pitch;
        if top && !self.on_composer(b) {
            let p = &mut self.pins[i];
            p.x = self.view.wall_left + (b as f64 + 0.5) * pitch;
            p.vx = if b < start { -90.0 } else { 90.0 };
            p.vy = 0.0;
            return;
        }
        let surface = if top {
            self.composer_surface()
        } else {
            self.view.floor_h
        };
        let heights = if top {
            &mut self.piles_top
        } else {
            &mut self.piles_floor
        };
        let height = heights.get(b).copied().unwrap_or(0);
        let p = &mut self.pins[i];
        p.phase = PinPhase::Rest;
        p.bucket = b;
        p.on_composer = top;
        p.level = height;
        p.x = self.view.wall_left + (b as f64 + 0.5) * pitch;
        p.y = surface - height as f64 * pitch - pitch / 2.0;
        if let Some(slot) = heights.get_mut(b) {
            *slot += 1;
        }
    }

    fn clear_piles(&mut self) {
        self.piles_top.fill(0);
        self.piles_floor.fill(0);
    }

    fn reassemble(&mut self, now: f64) {
        self.clear_piles();
        let col_span = 0.6;
        let jitter = 0.1;
        let (dur_base, dur_rand) = (0.5, 0.25);
        let (lift_base, lift_rand) = (30.0, 70.0);
        for i in 0..self.pins.len() {
            if !matches!(self.pins[i].phase, PinPhase::Air | PinPhase::Rest) {
                continue;
            }
            let r1 = self.rng.next();
            let r2 = self.rng.next();
            let r3 = self.rng.next();
            let p = &mut self.pins[i];
            p.phase = PinPhase::Return;
            (p.x0, p.y0, p.rot0) = (p.x, p.y, p.rot);
            let jit = r1 * jitter;
            p.t0 = now + (f64::from(p.c) / WM_COLS as f64) * col_span + jit;
            p.duration = dur_base + r2 * dur_rand;
            p.lift = lift_base + r3 * lift_rand;
        }
        self.board.knocked_at = now;
    }

    /// One physics frame (`Pins::step`). Returns true when the scene changed.
    pub fn step(&mut self, now: f64) -> bool {
        if self.view.w <= 0.0 {
            return false;
        }
        let dt = self
            .last_eval
            .map_or(1.0 / 60.0, |last| (now - last).clamp(1.0 / 240.0, 1.0 / 30.0));
        self.last_eval = Some(now);
        self.clock = now;

        let active = self.pointer.step(PointerStep::Step { dt });
        let v = self.view;
        let cx = v.x0 + (WM_COLS as f64 * v.pitch) / 2.0;
        let cy = v.y0 + (WM_ROWS as f64 * v.pitch) / 2.0;
        let lean = 0.6;
        let (tx, ty) = match active {
            Some((px, py, _, _)) => {
                let aim_x = (((cx - px) / (v.w * 0.5)) * 1.4).clamp(-1.0, 1.0);
                let aim_y = (((cy - py) / (v.h * 0.5)) * 1.4).clamp(-1.0, 1.0);
                (
                    REST_TILT[0] + (aim_x - REST_TILT[0]) * lean,
                    REST_TILT[1] + (aim_y - REST_TILT[1]) * lean,
                )
            }
            None => (REST_TILT[0], REST_TILT[1]),
        };
        let ease = 1.0 - (-dt * 4.0).exp();
        self.tilt[0] += (tx - self.tilt[0]) * ease;
        self.tilt[1] += (ty - self.tilt[1]) * ease;

        // A held button keeps knocking along the drag path at 1.2 grid pitches.
        if let Some((px, py, pvx, pvy)) = active
            && self.board.dragging
            && (px - self.board.drag_x).hypot(py - self.board.drag_y) > v.pitch * 1.2
        {
            self.board.drag_x = px;
            self.board.drag_y = py;
            let carry = [pvx * 0.25, pvy * 0.25];
            self.knock(px, py, 16.0, 260.0, carry, now);
        }

        let cell = v.pitch;
        let (mut air, mut loose) = (0usize, 0usize);
        let sink = 55.0;
        let (pvx, pvy) = active.map_or((0.0, 0.0), |(_, _, vx, vy)| (vx, vy));
        let mut activity = (tx - self.tilt[0]).abs()
            + (ty - self.tilt[1]).abs()
            + (pvx.abs() + pvy.abs()) / 1000.0;

        for i in 0..self.pins.len() {
            if self.pins[i].phase == PinPhase::Out {
                continue;
            }
            self.pins[i].e *= (-dt * 1.8).exp();
            if self.pins[i].pop != 0.0 && now - self.pins[i].pop_at > 1.5 {
                self.pins[i].pop = 0.0;
            }
            match self.pins[i].phase {
                PinPhase::Home => {
                    let p = &mut self.pins[i];
                    let dist = active.map_or(f64::INFINITY, |(px, py, _, _)| {
                        (p.hx - px).hypot(p.hy - py)
                    });
                    let f = if dist < sink { 1.0 - dist / sink } else { 0.0 };
                    let target = f * f * 0.9;
                    p.zv += ((target - p.z) * 260.0 - p.zv * 14.0) * dt;
                    p.z = (p.z + p.zv * dt).clamp(-0.8, 1.0);
                    activity = activity.max((p.zv.abs() * 0.1 + (target - p.z).abs()).max(p.e * 0.05));
                    continue;
                }
                PinPhase::Rest => {
                    loose += 1;
                    let p = &mut self.pins[i];
                    p.rot = wrap_quarter(p.rot) * (-dt * 14.0).exp();
                    continue;
                }
                PinPhase::Return => {
                    let p = &self.pins[i];
                    let k = (now - p.t0) / p.duration;
                    if k < 0.0 {
                        continue;
                    }
                    if k >= 1.0 {
                        let p = &mut self.pins[i];
                        p.phase = PinPhase::Home;
                        p.x = p.hx;
                        p.y = p.hy;
                        p.vx = 0.0;
                        p.vy = 0.0;
                        p.rot = 0.0;
                        p.spin = 0.0;
                        p.pop = 0.0;
                        p.e = 0.9;
                        p.z = -0.8;
                        p.zv = 0.0;
                        continue;
                    }
                    let (x0, y0, rot0, t0, lift, duration, hx, hy, c) = (
                        p.x0, p.y0, p.rot0, p.t0, p.lift, p.duration, p.hx, p.hy, p.c,
                    );
                    let _ = t0;
                    let rem = 1.0 - k;
                    let e = 1.0 - rem * rem * rem;
                    let p = &mut self.pins[i];
                    p.x = x0 + (hx - x0) * e;
                    p.y = y0 + (hy - y0) * e - (k * PI).sin() * lift;
                    p.rot = wrap_quarter(rot0) + (0.0 - wrap_quarter(rot0)) * e;
                    let _ = (c, duration);
                    continue;
                }
                PinPhase::Air => {}
                PinPhase::Out => continue,
            }

            air += 1;
            loose += 1;
            {
                let p = &mut self.pins[i];
                p.vy += 2400.0 * dt;
                p.x += p.vx * dt;
                p.y += p.vy * dt;
                p.rot += p.spin * dt;
                if p.x < v.wall_left {
                    p.x = v.wall_left;
                    p.vx = p.vx.abs() * 0.5;
                }
                if p.x > v.wall_right {
                    p.x = v.wall_right;
                    p.vx = -p.vx.abs() * 0.5;
                }
            }
            if self.pins[i].vy <= 0.0 || self.pins[i].pop_of(now) >= 0.1 {
                continue;
            }
            let (px, py, pyv, pvyv) = (
                self.pins[i].x,
                self.pins[i].y,
                self.pins[i].pop_of(now),
                self.pins[i].vy,
            );
            let _ = (py, pyv);
            let bucket = (((px - v.wall_left) / cell).floor().max(0.0) as usize)
                .min(self.piles_top.len().saturating_sub(1));
            let top_surface = self.composer_surface()
                - self.piles_top[bucket] as f64 * cell;
            let top = self.on_composer(bucket)
                && self.pins[i].y - pvyv * dt + cell / 2.0 <= top_surface + 1.0;
            let surface = if top {
                top_surface
            } else {
                v.floor_h - self.piles_floor[bucket] as f64 * cell
            };
            if self.pins[i].y + cell / 2.0 < surface {
                continue;
            }
            if pvyv <= 260.0 {
                self.settle(i, bucket, top);
                continue;
            }
            let rng_roll = self.rng.next();
            let p = &mut self.pins[i];
            p.y = surface - cell / 2.0;
            p.vy = -p.vy * 0.34;
            p.vx *= 0.55;
            p.spin = -p.spin * 0.5 + (rng_roll - 0.5) * 4.0;
        }

        self.view.activity = activity;
        let idle = now - self.board.knocked_at;
        if !self.board.dragging
            && loose > 0
            && ((air == 0 && idle > 2.0) || idle > 6.0)
        {
            self.reassemble(now);
        }
        true
    }

    /// Draws the pin board into `shape` (`Pins::draw`).
    pub fn draw_into(&mut self, mut shape: Shape, now: f64, colors: &WmColors) -> Shape {
        self.clock = now;
        if self.view.w <= 0.0 {
            return shape;
        }
        let v = self.view;
        self.draw_board(&mut shape, colors);
        let loose: Vec<(usize, f64)> = self
            .pins
            .iter()
            .enumerate()
            .filter(|(_, p)| !p.resting())
            .map(|(i, p)| (i, p.pop_of(now)))
            .collect();
        // Shadows under loose pins (the original MAX-blends them; straight alpha is close).
        for &(i, pop) in &loose {
            let p = &self.pins[i];
            let offset = v.depth * (0.35 + pop * 5.0);
            let size = v.size * (1.0 + pop * 1.6) * (1.0 + pop * 0.4);
            let x = p.x + self.tilt[0] * v.depth - LIGHT[0] * offset - size / 2.0;
            let y = p.y + self.tilt[1] * v.depth - LIGHT[1] * offset - size / 2.0;
            let shadow = Color {
                a: colors.shadow.a * (1.0 - pop * 0.65) as f32,
                ..colors.shadow
            };
            shape = shape.rect([x as f32, y as f32, size as f32, size as f32], shadow);
        }
        // Flat cubes first (sorted in the extrusion direction), then popped cubes.
        let (tx, ty) = (self.tilt[0], self.tilt[1]);
        let mut flat: Vec<usize> = loose
            .iter()
            .filter(|(_, pop)| *pop <= 0.06)
            .map(|(i, _)| *i)
            .collect();
        flat.sort_unstable_by(|&a, &b| {
            let pa = &self.pins[a];
            let pb = &self.pins[b];
            (pa.x * tx + pa.y * ty - (pb.x * tx + pb.y * ty))
                .total_cmp(&0.0)
                .then_with(|| a.cmp(&b))
        });
        for i in flat {
            shape = self.draw_cube(shape, i, 1.0, colors);
        }
        let mut popped: Vec<(usize, f64)> = loose
            .iter()
            .filter(|(_, pop)| *pop > 0.06)
            .copied()
            .collect();
        popped.sort_unstable_by(|a, b| a.1.total_cmp(&b.1).then_with(|| a.0.cmp(&b.0)));
        for (i, pop) in popped {
            shape = self.draw_cube(shape, i, 1.0 + pop * 1.6, colors);
        }
        // A pair of eyes peeks out of the dark D counter while hovering the settled board.
        if self.pointer_inside()
            && self.tilt[0] > 0.0
            && self.pins.iter().all(|p| p.phase == PinPhase::Home)
        {
            let (px, py) = match self.pointer {
                Pointer::Inside { x, y, .. } | Pointer::Reentering { x, y, .. } => (x, y),
                _ => (v.x0 + 54.0 * v.pitch, v.y0 + 7.0 * v.pitch),
            };
            let cx = v.x0 + 54.0 * v.pitch;
            let cy = v.y0 + 7.0 * v.pitch;
            let look_x = ((px - cx) / (v.w * 0.5)).clamp(-1.0, 1.0) * v.pitch * 0.55;
            let look_y = ((py - cy) / (v.h * 0.5)).clamp(-1.0, 1.0) * v.pitch * 0.35;
            let ew = v.pitch * 0.68;
            let eh = v.pitch * 0.80;
            let sep = v.pitch * 1.62;
            for dx in [-sep * 0.5, sep * 0.5] {
                shape = shape.rounded_rect(
                    [
                        (cx + dx + look_x - ew * 0.5) as f32,
                        (cy + look_y - eh * 0.5) as f32,
                        ew as f32,
                        eh as f32,
                    ],
                    (eh * 0.42) as f32,
                    colors.eye,
                );
            }
        }
        shape
    }

    fn draw_board(&mut self, shape: &mut Shape, colors: &WmColors) {
        let v = self.view;
        let (sx, sy) = (
            if self.tilt[0] >= 0.0 { 1.0 } else { -1.0 },
            if self.tilt[1] >= 0.0 { 1.0 } else { -1.0 },
        );
        let (ox, oy) = (self.tilt[0] * v.depth, self.tilt[1] * v.depth);
        let (half, size) = (v.size / 2.0, v.size);

        // Shadows under settled pins, then recessed socket rims.
        for p in &self.pins {
            if p.phase != PinPhase::Home {
                continue;
            }
            let x = p.hx + ox - LIGHT[0] * 2.5 - half - 1.0;
            let y = p.hy + oy - LIGHT[1] * 2.5 - half - 1.0;
            push_rect(shape, [x, y, size + 2.0, size + 2.0], colors.shadow);
            push_rect(
                shape,
                [p.hx + ox - half, p.hy + oy - half, size, size],
                colors.socket_rim,
            );
        }
        // Empty sockets show their floor shifted opposite the tilt.
        for p in &self.pins {
            if p.phase == PinPhase::Home {
                continue;
            }
            let w = size - (ox * 0.45).abs();
            let h = size - (oy * 0.45).abs();
            if w > 0.0 && h > 0.0 {
                push_rect(
                    shape,
                    [
                        p.hx + ox - half + (ox * 0.45).max(0.0),
                        p.hy + oy - half + (oy * 0.45).max(0.0),
                        w,
                        h,
                    ],
                    colors.socket_floor,
                );
            }
        }

        // Painter order along each tilt quadrant, grouped by grid diagonals.
        let mut order: Vec<usize> = (0..self.pins.len()).collect();
        order.sort_unstable_by(|&a, &b| {
            let pa = &self.pins[a];
            let pb = &self.pins[b];
            ((f64::from(pa.c) * sx + f64::from(pa.r) * sy)
                - (f64::from(pb.c) * sx + f64::from(pb.r) * sy))
                .total_cmp(&0.0)
                .then_with(|| a.cmp(&b))
        });
        let side_x = if sx > 0.0 {
            js_round(LIGHT[0].max(0.0) * SHADES as f64) as usize
        } else {
            0
        };
        let side_y = if sy < 0.0 {
            js_round((-LIGHT[1]).max(0.0) * SHADES as f64) as usize
        } else {
            0
        };
        let mut band: Vec<usize> = Vec::with_capacity(16);
        let mut current = f64::NAN;
        for &i in &order {
            if self.pins[i].phase != PinPhase::Home {
                continue;
            }
            let k = f64::from(self.pins[i].c) * sx + f64::from(self.pins[i].r) * sy;
            if k != current && !band.is_empty() {
                flush_band(
                    shape, &band, &self.pins, colors, [sx, sy], [ox, oy], [side_x, side_y],
                    size, half,
                );
                band.clear();
            }
            current = k;
            {
                let p = &mut self.pins[i];
                let height = (if p.lv == 1 { 0.35 } else { 1.0 }) * (1.0 - p.z.max(0.0))
                    + (-p.z).max(0.0) * 0.6;
                p.bd = 1.0;
                p.fd = 1.0 - height;
            }
            band.push(i);
        }
        if !band.is_empty() {
            flush_band(
                shape, &band, &self.pins, colors, [sx, sy], [ox, oy], [side_x, side_y], size, half,
            );
        }
    }

    fn draw_cube(&self, mut shape: Shape, i: usize, scale: f64, colors: &WmColors) -> Shape {
        let p = &self.pins[i];
        let v = self.view;
        let lv = if p.lv == 1 {
            LOOSE
        } else {
            usize::from(p.lv)
        };
        let radius = (v.size * scale) / SQRT_2;
        let mut corners = [[0.0f64; 2]; 4];
        for (j, corner) in corners.iter_mut().enumerate() {
            let a = p.rot + FRAC_PI_4 + (j as f64 * PI) / 2.0;
            *corner = [p.x + a.cos() * radius, p.y + a.sin() * radius];
        }
        let (ox, oy) = (self.tilt[0] * v.depth * scale, self.tilt[1] * v.depth * scale);
        for j in 0..4 {
            let [ax, ay] = corners[j];
            let [bx, by] = corners[(j + 1) % 4];
            let (nx, ny) = ((ax + bx) / 2.0 - p.x, (ay + by) / 2.0 - p.y);
            if nx * self.tilt[0] + ny * self.tilt[1] <= 0.0 {
                continue;
            }
            let n = match nx.hypot(ny) {
                0.0 => 1.0,
                n => n,
            };
            let shade = js_round(((nx * LIGHT[0] + ny * LIGHT[1]) / n).max(0.0) * SHADES as f64)
                as usize;
            push_quad(
                &mut shape,
                ax,
                ay,
                [bx - ax, by - ay],
                [ox, oy],
                colors.side[lv][shade.min(SHADES)],
            );
        }
        let [x0, y0] = corners[0];
        push_quad(
            &mut shape,
            x0,
            y0,
            [corners[1][0] - x0, corners[1][1] - y0],
            [corners[3][0] - x0, corners[3][1] - y0],
            colors.face[lv][shade_of(p.e)],
        );
        shape
    }
}

impl Default for WmBoard {
    fn default() -> Self {
        Self::new()
    }
}

fn wrap_quarter(a: f64) -> f64 {
    let q = FRAC_PI_2;
    let m = (((a + q / 2.0) % q) + q) % q;
    m - q / 2.0
}

#[allow(clippy::too_many_arguments)]
fn flush_band(
    shape: &mut Shape,
    band: &[usize],
    pins: &[Pin],
    colors: &WmColors,
    sgn: [f64; 2],
    o: [f64; 2],
    side_idx: [usize; 2],
    size: f64,
    half: f64,
) {
    let [sx, sy] = sgn;
    let [ox, oy] = o;
    for lv in 1..=3u8 {
        for &i in band {
            let p = &pins[i];
            if p.lv != lv {
                continue;
            }
            let fx = p.hx + ox * p.fd + sx * half;
            push_quad(
                shape,
                fx,
                p.hy + oy * p.fd - half,
                [ox * (p.bd - p.fd), oy * (p.bd - p.fd)],
                [0.0, size],
                colors.side[usize::from(lv)][side_idx[0]],
            );
        }
        for &i in band {
            let p = &pins[i];
            if p.lv != lv {
                continue;
            }
            let fy = p.hy + oy * p.fd + sy * half;
            push_quad(
                shape,
                p.hx + ox * p.fd - half,
                fy,
                [size, 0.0],
                [ox * (p.bd - p.fd), oy * (p.bd - p.fd)],
                colors.side[usize::from(lv)][side_idx[1]],
            );
        }
    }
    for &i in band {
        let p = &pins[i];
        let x = p.hx + ox * p.fd - half;
        let y = p.hy + oy * p.fd - half;
        push_rect(
            shape,
            [x, y, size, size],
            colors.face[usize::from(p.lv)][shade_of(p.e.max(p.z))],
        );
    }
    if size < 4.0 {
        return;
    }
    // Lit top/right edges and shaded bottom/left edges, split so corners aren't tinted twice.
    for &i in band {
        let p = &pins[i];
        if p.lv == 1 {
            continue;
        }
        let (x, y) = (p.hx + ox * p.fd - half, p.hy + oy * p.fd - half);
        push_rect(shape, [x, y, size, 1.0], colors.highlight);
        push_rect(shape, [x + size - 1.0, y + 1.0, 1.0, size - 1.0], colors.highlight);
    }
    for &i in band {
        let p = &pins[i];
        if p.lv == 1 {
            continue;
        }
        let (x, y) = (p.hx + ox * p.fd - half, p.hy + oy * p.fd - half);
        push_rect(shape, [x, y + size - 1.0, size, 1.0], colors.lowlight);
        push_rect(shape, [x, y, 1.0, size - 1.0], colors.lowlight);
    }
}

fn push_rect(shape: &mut Shape, rect: [f64; 4], color: Color) {
    if rect[2].abs() <= EPS || rect[3].abs() <= EPS {
        return;
    }
    let s = std::mem::take(shape);
    *shape = s.rect(
        [rect[0] as f32, rect[1] as f32, rect[2] as f32, rect[3] as f32],
        color,
    );
}

fn push_quad(shape: &mut Shape, x: f64, y: f64, u: [f64; 2], v: [f64; 2], color: Color) {
    let p0 = [x as f32, y as f32];
    let p1 = [(x + u[0]) as f32, (y + u[1]) as f32];
    let p2 = [(x + u[0] + v[0]) as f32, (y + u[1] + v[1]) as f32];
    let p3 = [(x + v[0]) as f32, (y + v[1]) as f32];
    let s = std::mem::take(shape);
    *shape = s.fill(vec![p0, p1, p2, p3], color);
}

/// Flat titlebar rendering of the same uppercase `MGIAUDIT` block letters (light face blocks
/// and dim recessed counters), so the small brand mark stays legible without 500 cube pins.
pub fn flat_shape(w: f32, h: f32, face: Color, counter: Color) -> Shape {
    let w = f64::from(w);
    let h = f64::from(h);
    let pitch = (w / WM_COLS as f64).min(h / WM_ROWS as f64).max(0.5);
    let x0 = ((w - pitch * WM_COLS as f64) / 2.0).round();
    let y0 = ((h - pitch * WM_ROWS as f64) / 2.0).round();
    let mut shape = Shape::new();
    for (row, line) in M_GLYPH.iter().enumerate() {
        let mut col = 0usize;
        while col < line.len() {
            let ch = line.as_bytes()[col];
            let color = match ch {
                b'F' => face,
                b'C' => counter,
                _ => {
                    col += 1;
                    continue;
                }
            };
            let start = col;
            while col < line.len() && line.as_bytes()[col] == ch {
                col += 1;
            }
            let x = x0 + start as f64 * pitch;
            let y = y0 + (2 + row) as f64 * pitch;
            let w = (col - start) as f64 * pitch;
            shape = shape.rounded_rect(
                [x as f32, y as f32, w as f32, pitch as f32],
                (pitch * 0.35) as f32,
                color,
            );
        }
    }
    for (letter_idx, glyph) in GLYPHS.iter().enumerate().skip(1) {
        let letter_col = letter_idx * 10;
        for (block_row, row) in glyph.iter().enumerate() {
            for (block_col, ch) in row.bytes().enumerate() {
                let color = match ch {
                    b'F' => face,
                    b'C' => counter,
                    _ => continue,
                };
                let x = x0 + (letter_col + block_col * 2) as f64 * pitch;
                let y = y0 + (2 + block_row * 2) as f64 * pitch;
                shape = shape.rounded_rect(
                    [x as f32, y as f32, (pitch * 2.0) as f32, (pitch * 2.0) as f32],
                    (pitch * 0.45) as f32,
                    color,
                );
            }
        }
    }
    shape
}
