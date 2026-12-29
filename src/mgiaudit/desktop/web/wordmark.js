/* MGI Audit pixel pin-board wordmark.
 * Ported from the Rune desktop wordmark: 78x14 pin grid, 8 block-glyph letters,
 * 3D pin extrusion, pointer tilt / hover sink, knock-and-settle physics,
 * and an idle reassembly wave.
 */
(function () {
  'use strict';

  const COLS = 78;
  const ROWS = 14;
  const SUB = 2;
  const GRID_COLS = COLS * SUB;
  const GRID_ROWS = ROWS * SUB;
  const REST_TILT = [0.42, 0.7];
  const LIGHT = [0.552380364401192, -0.8335921862781622];
  const SHADES = 16;
  const GLYPHS = [
    ['F..F', 'FFFF', 'FCCF', 'FCCF', 'FCCF'], // M (replaced by M_GLYPH)
    ['.FFF', 'FCCC', 'FCFF', 'FCCF', '.FFF'], // G
    ['FFFF', '.FF.', '.FF.', '.FF.', 'FFFF'], // I
    ['.FF.', 'FCCF', 'FFFF', 'FCCF', 'FCCF'], // A
    ['FCCF', 'FCCF', 'FCCF', 'FCCF', '.FF.'], // U
    ['FFF.', 'FCCF', 'FCCF', 'FCCF', 'FFF.'], // D
    ['FFFF', '.FF.', '.FF.', '.FF.', 'FFFF'], // I
    ['FFFF', '.FF.', '.FF.', '.FF.', '.FF.'], // T
  ];
  const M_GLYPH = [
    'FF....FF',
    'FFF..FFF',
    'FFF..FFF',
    'FF.FF.FF',
    'FF.FF.FF',
    'FF.FF.FF',
    'FF....FF',
    'FF....FF',
    'FF....FF',
    'FF....FF',
  ];

  const PALETTES = {
    dark: {
      bg: [11, 13, 16],
      faint: [78, 88, 84],
      muted: [126, 141, 132],
      base: [223, 230, 221],
      brand: [155, 230, 164],
      eye: [238, 242, 232],
    },
    light: {
      bg: [247, 248, 249],
      faint: [190, 197, 200],
      muted: [143, 153, 158],
      base: [53, 62, 57],
      brand: [35, 128, 88],
      eye: [24, 32, 28],
    },
  };

  function clamp(v, lo, hi) {
    return Math.min(hi, Math.max(lo, v));
  }

  function mix(a, b, t) {
    return [a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t, a[2] + (b[2] - a[2]) * t];
  }

  function rgba(c, a) {
    const alpha = a === undefined ? 1 : a;
    return `rgba(${Math.round(c[0])},${Math.round(c[1])},${Math.round(c[2])},${alpha})`;
  }

  function jsRound(v) {
    return Math.floor(v + 0.5);
  }

  function shadeOf(v) {
    return clamp(jsRound(clamp(v, 0, 1) * SHADES), 0, SHADES);
  }

  function wrapQuarter(a) {
    const q = Math.PI / 2;
    const m = (((a + q / 2) % q) + q) % q;
    return m - q / 2;
  }

  function buildColors(themeName) {
    const p = PALETTES[themeName === 'light' ? 'light' : 'dark'];
    const levels = [p.bg, mix(p.bg, p.faint, 0.5), p.muted, p.base, p.faint];
    const dark = p.bg[0] * 0.2126 + p.bg[1] * 0.7152 + p.bg[2] * 0.0722 < 128;
    const black = [0, 0, 0];
    const side = Array.from({ length: 5 }, () => Array(SHADES + 1).fill('rgba(0,0,0,0)'));
    const face = Array.from({ length: 5 }, () => Array(SHADES + 1).fill('rgba(0,0,0,0)'));
    for (let lv = 0; lv < 5; lv += 1) {
      for (let i = 0; i <= SHADES; i += 1) {
        const t = i / SHADES;
        const s = mix(black, levels[lv], dark ? 0.3 + 0.5 * t : 0.22 + 0.42 * t);
        side[lv][i] = rgba(s);
        const f = mix(levels[lv], p.brand, t * (lv === 1 ? 0.4 : 0.85));
        face[lv][i] = rgba(f);
      }
    }
    return {
      side,
      face,
      socketRim: rgba(mix(p.bg, black, dark ? 0.6 : 0.16)),
      socketFloor: rgba(mix(p.bg, black, dark ? 0.35 : 0.08)),
      shadow: rgba(black, dark ? 0.3 : 0.12),
      highlight: 'rgba(255,255,255,0.20)',
      lowlight: 'rgba(0,0,0,0.20)',
      eye: rgba(p.eye),
    };
  }

  function makePins() {
    const pins = [];
    const addPin = (c, r, lv) => {
      for (let dy = 0; dy < SUB; dy += 1) {
        for (let dx = 0; dx < SUB; dx += 1) {
          pins.push({ c: c * SUB + dx, r: r * SUB + dy, lv });
        }
      }
    };
    for (let r = 0; r < M_GLYPH.length; r += 1) {
      for (let c = 0; c < M_GLYPH[r].length; c += 1) {
        const ch = M_GLYPH[r][c];
        if (ch === '.') continue;
        addPin(c, 2 + r, ch === 'C' ? 1 : 2);
      }
    }
    GLYPHS.slice(1).forEach((glyph, index) => {
      const letterIdx = index + 1;
      const letterCol = letterIdx * 10;
      const faceLv = letterIdx < 4 ? 2 : 3;
      glyph.forEach((row, blockRow) => {
        [...row].forEach((ch, blockCol) => {
          if (ch === '.') return;
          const lv = ch === 'C' ? 1 : faceLv;
          for (let dy = 0; dy < 2; dy += 1) {
            for (let dx = 0; dx < 2; dx += 1) {
              addPin(letterCol + blockCol * 2 + dx, 2 + blockRow * 2 + dy, lv);
            }
          }
        });
      });
    });
    return pins.map((p, i) => ({
      ...p,
      i,
      hx: 0,
      hy: 0,
      x: 0,
      y: 0,
      vx: 0,
      vy: 0,
      z: 0,
      zv: 0,
      e: 0,
      rot: 0,
      spin: 0,
      phase: 'home',
      pop: 0,
      popAt: 0,
      bucket: 0,
      level: 0,
      x0: 0,
      y0: 0,
      rot0: 0,
      t0: 0,
      duration: 0.6,
      lift: 60,
      fd: 1,
      bd: 1,
    }));
  }

  function popOf(pin, now) {
    if (pin.pop === 0) return 0;
    const t = now - pin.popAt;
    return pin.pop * (1 - Math.exp(-t * 22)) * Math.exp(-t * 2.6);
  }

  class Board {
    constructor(canvas, options = {}) {
      this.canvas = canvas;
      this.ctx = canvas.getContext('2d');
      this.theme = options.theme || 'dark';
      this.colors = buildColors(this.theme);
      this.reducedMotion = window.matchMedia('(prefers-reduced-motion: reduce)').matches;
      this.anchor = options.anchor || null;
      this.pins = makePins();
      this.piles = [];
      this.tilt = REST_TILT.slice();
      this.pointer = { inside: false, x: 0, y: 0, lx: 0, ly: 0, vx: 0, vy: 0 };
      this.dragging = false;
      this.dragX = 0;
      this.dragY = 0;
      this.knockedAt = -99;
      this.activity = 0;
      this.last = 0;
      this.raf = 0;
      this.destroyed = false;
      this.w = 0;
      this.h = 0;
      this.pitch = 7;
      this.depth = 12;
      this.size = 6;
      this.x0 = 0;
      this.y0 = 0;
      this.gridW = 0;
      this.gridH = 0;
      this.wallLeft = 0;
      this.wallRight = 0;
      this.floorH = 0;
      this.dpr = 1;
      this.onResize = this.resize.bind(this);
      this.onPointerMove = this.handlePointerMove.bind(this);
      this.onPointerDown = this.handlePointerDown.bind(this);
      this.onPointerUp = this.handlePointerUp.bind(this);
      this.onPointerLeave = this.handlePointerLeave.bind(this);
      this.onKeyDown = this.handleKeyDown.bind(this);
      this.frame = this.frame.bind(this);

      this.canvas.addEventListener('pointermove', this.onPointerMove);
      this.canvas.addEventListener('pointerdown', this.onPointerDown);
      window.addEventListener('pointerup', this.onPointerUp);
      this.canvas.addEventListener('pointercancel', this.onPointerUp);
      this.canvas.addEventListener('pointerleave', this.onPointerLeave);
      this.canvas.addEventListener('keydown', this.onKeyDown);
      this.resizeObserver = new ResizeObserver(this.onResize);
      this.resizeObserver.observe(this.canvas);
      if (this.anchor) this.resizeObserver.observe(this.anchor);
      this.resize();
      this.draw(0);
    }

    resize() {
      if (this.destroyed) return;
      const rect = this.canvas.getBoundingClientRect();
      const cssW = Math.max(300, rect.width || this.canvas.clientWidth || 900);
      const cssH = Math.max(220, rect.height || this.canvas.clientHeight || 480);
      this.w = cssW;
      this.h = cssH;
      this.dpr = Math.min(window.devicePixelRatio || 1, 2);
      this.canvas.width = Math.round(cssW * this.dpr);
      this.canvas.height = Math.round(cssH * this.dpr);
      this.ctx.setTransform(this.dpr, 0, 0, this.dpr, 0, 0);

      const anchorRect = this.anchor?.getBoundingClientRect();
      const hasAnchor = anchorRect && anchorRect.width > 0 && anchorRect.height > 0;
      const anchorW = hasAnchor ? anchorRect.width : Math.min(cssW, 800);
      const pitch = clamp(anchorW / GRID_COLS, 2.2, 6.4);
      const depth = pitch * 1.7;
      const gridW = pitch * GRID_COLS;
      const gridH = pitch * GRID_ROWS;
      const centerX = hasAnchor ? anchorRect.left - rect.left + anchorRect.width / 2 : cssW / 2;
      const centerY = hasAnchor
        ? anchorRect.top - rect.top + anchorRect.height / 2
        : Math.max(gridH / 2 + 20, cssH * 0.3);
      const x0 = Math.round(centerX - gridW / 2);
      const y0 = Math.round(centerY - gridH / 2 - depth * 0.22);
      this.pitch = pitch;
      this.depth = depth;
      this.size = pitch * 0.8;
      this.x0 = x0;
      this.y0 = y0;
      this.gridW = gridW;
      this.gridH = gridH;
      this.wallLeft = Math.max(10, pitch * 2);
      this.wallRight = Math.max(this.wallLeft + pitch * 12, cssW - this.wallLeft);
      this.floorH = Math.max(gridH, cssH - Math.max(10, pitch * 1.5));

      const buckets = Math.ceil((this.wallRight - this.wallLeft) / pitch) + 1;
      this.piles = new Array(buckets).fill(0);
      for (const p of this.pins) {
        p.hx = x0 + (p.c + 0.5) * pitch;
        p.hy = y0 + (p.r + 0.5) * pitch;
        if (p.phase === 'home') {
          p.x = p.hx;
          p.y = p.hy;
        } else if (p.phase === 'rest') {
          p.phase = 'air';
          p.vx = 0;
          p.vy = 0;
        }
      }
      this.draw(0);
    }

    setTheme(theme) {
      this.theme = theme === 'light' ? 'light' : 'dark';
      this.colors = buildColors(this.theme);
      this.draw(performance.now() / 1000);
    }

    wake() {
      if (this.destroyed || this.reducedMotion) return;
      if (!this.raf) {
        this.last = 0;
        this.raf = requestAnimationFrame(this.frame);
      }
    }

    frame(ts) {
      this.raf = 0;
      if (this.destroyed) return;
      const now = ts / 1000;
      this.step(now);
      this.draw(now);
      if (this.animating() && !this.destroyed) {
        this.raf = requestAnimationFrame(this.frame);
      }
    }

    animating() {
      if (this.pointer.inside || this.dragging) return true;
      if (this.activity > 0.001) return true;
      if (Math.abs(this.tilt[0] - REST_TILT[0]) > 0.002 || Math.abs(this.tilt[1] - REST_TILT[1]) > 0.002) {
        return true;
      }
      return this.pins.some((p) => p.phase !== 'home' || Math.abs(p.z) > 0.002);
    }

    coordinates(event) {
      const rect = this.canvas.getBoundingClientRect();
      return [event.clientX - rect.left, event.clientY - rect.top];
    }

    insideLogo(x, y, padding = null) {
      if (!this.gridW || !this.gridH) return false;
      const pad = padding === null ? this.pitch * 1.6 : padding;
      return (
        x >= this.x0 - pad &&
        x <= this.x0 + this.gridW + pad &&
        y >= this.y0 - pad &&
        y <= this.y0 + this.gridH + pad
      );
    }

    setCursor(cursor) {
      if (this.canvas.style.cursor !== cursor) this.canvas.style.cursor = cursor;
    }

    handlePointerMove(event) {
      const [x, y] = this.coordinates(event);
      const p = this.pointer;
      if (!this.insideLogo(x, y)) {
        if (p.inside) {
          p.inside = false;
          p.vx = 0;
          p.vy = 0;
          this.wake();
        }
        if (!this.dragging) this.setCursor('default');
        return;
      }
      if (!p.inside) {
        p.inside = true;
        p.x = x;
        p.y = y;
        p.lx = x;
        p.ly = y;
        p.vx = 0;
        p.vy = 0;
      } else {
        p.x = x;
        p.y = y;
      }
      if (this.dragging) {
        const cell = this.pitch * SUB;
        const dist = Math.hypot(x - this.dragX, y - this.dragY);
        if (dist > cell * 1.2) {
          this.dragX = x;
          this.dragY = y;
          this.knock(x, y, Math.max(12, cell * 1.7), 260, [p.vx * 0.25, p.vy * 0.25], performance.now() / 1000);
        }
      } else {
        this.setCursor('grab');
      }
      this.wake();
    }

    handlePointerDown(event) {
      if (this.reducedMotion) return;
      const [x, y] = this.coordinates(event);
      if (!this.insideLogo(x, y)) return;
      const p = this.pointer;
      const now = performance.now() / 1000;
      const hit = this.knock(x, y, Math.max(18, this.pitch * SUB * 2.6), 560, [0, 0], now);
      if (!hit) {
        this.setCursor('default');
        return;
      }
      this.canvas.setPointerCapture?.(event.pointerId);
      this.dragging = true;
      this.dragX = x;
      this.dragY = y;
      p.inside = true;
      p.x = x;
      p.y = y;
      p.lx = x;
      p.ly = y;
      this.setCursor('grabbing');
      this.wake();
    }

    handlePointerUp(event) {
      if (!this.dragging) return;
      this.dragging = false;
      if (event && typeof event.clientX === 'number') {
        const rect = this.canvas.getBoundingClientRect();
        const x = event.clientX - rect.left;
        const y = event.clientY - rect.top;
        const outside =
          event.clientX < rect.left ||
          event.clientX > rect.right ||
          event.clientY < rect.top ||
          event.clientY > rect.bottom;
        if (outside || event.pointerType === 'touch' || !this.insideLogo(x, y)) {
          this.pointer.inside = false;
        }
      }
      this.setCursor(this.pointer.inside ? 'grab' : 'default');
      this.wake();
    }

    handlePointerLeave() {
      if (this.dragging) return;
      this.pointer.inside = false;
      this.setCursor('default');
      this.wake();
    }

    handleKeyDown(event) {
      if (event.key !== 'Enter' && event.key !== ' ') return;
      event.preventDefault();
      this.knockCenter();
    }

    knockCenter() {
      if (this.reducedMotion) return;
      const cell = this.pitch * SUB;
      this.knock(
        this.x0 + 39 * SUB * this.pitch,
        this.y0 + 7 * SUB * this.pitch,
        Math.max(18, cell * 2.6),
        560,
        [0, 0],
        performance.now() / 1000,
      );
      this.wake();
    }

    knock(x, y, radius, power, carry, now) {
      let any = false;
      for (const p of this.pins) {
        if (p.phase === 'return') continue;
        if (Math.hypot(p.x - x, p.y - y) > radius) continue;
        any = true;
        const dx = p.x - x;
        const dy = p.y - y;
        const dist = Math.hypot(dx, dy) || 1;
        const f = 1 - dist / radius;
        const home = p.phase === 'home';
        p.phase = 'air';
        p.e = 1;
        p.vx = (home ? 0 : p.vx * 0.3) + (dx / dist) * power * f + carry[0] + (Math.random() - 0.5) * 60;
        p.vy = (home ? 0 : Math.min(p.vy, 0) * 0.3) + (dy / dist) * power * f + carry[1] - (home ? 220 : 420) - 380 * f;
        p.spin += (Math.random() - 0.5) * 18;
        p.pop = 0.35 + 0.65 * f;
        p.popAt = now;
        p.bucket = clamp(Math.floor((p.x - this.wallLeft) / this.pitch), 0, (this.piles?.length || 1) - 1);
      }
      if (!any) return false;
      this.recomputePiles();
      this.knockedAt = now;
      this.activity = Math.max(this.activity, 0.5);
      return true;
    }

    recomputePiles() {
      if (!this.piles) return;
      this.piles.fill(0);
      for (const p of this.pins) {
        if (p.phase === 'rest' && p.bucket >= 0 && p.bucket < this.piles.length) {
          this.piles[p.bucket] += 1;
        }
      }
    }

    settle(pin, bucket) {
      if (!this.piles.length) return;
      const height = this.piles[bucket] || 0;
      if (height > 24) {
        pin.phase = 'air';
        pin.vy = -120;
        return;
      }
      pin.phase = 'rest';
      pin.bucket = bucket;
      pin.level = height;
      pin.x = this.wallLeft + (bucket + 0.5) * this.pitch;
      pin.y = this.floorH - height * this.pitch - this.pitch / 2;
      pin.vx = 0;
      pin.vy = 0;
      pin.pop = 0;
      this.piles[bucket] = height + 1;
    }

    reassemble(now) {
      if (this.piles) this.piles.fill(0);
      for (const p of this.pins) {
        if (p.phase !== 'air' && p.phase !== 'rest') continue;
        p.phase = 'return';
        p.x0 = p.x;
        p.y0 = p.y;
        p.rot0 = p.rot;
        p.t0 = now + (p.c / GRID_COLS) * 0.55 + Math.random() * 0.1;
        p.duration = 0.5 + Math.random() * 0.25;
        p.lift = 30 + Math.random() * 70;
      }
      this.knockedAt = now;
    }

    step(now) {
      if (!this.w) return;
      const dt = this.last ? clamp(now - this.last, 1 / 240, 1 / 30) : 1 / 60;
      this.last = now;

      const p = this.pointer;
      if (p.inside) {
        const ax = (p.x - p.lx) / dt;
        const ay = (p.y - p.ly) / dt;
        p.vx += (ax - p.vx) * 0.5;
        p.vy += (ay - p.vy) * 0.5;
        p.lx = p.x;
        p.ly = p.y;
      } else {
        p.vx *= 0.5;
        p.vy *= 0.5;
      }

      const cx = this.x0 + (GRID_COLS * this.pitch) / 2;
      const cy = this.y0 + (GRID_ROWS * this.pitch) / 2;
      let tx = REST_TILT[0];
      let ty = REST_TILT[1];
      if (p.inside) {
        const aimX = clamp(((cx - p.x) / (this.w * 0.5)) * 1.4, -1, 1);
        const aimY = clamp(((cy - p.y) / (this.h * 0.5)) * 1.4, -1, 1);
        tx = REST_TILT[0] + (aimX - REST_TILT[0]) * 0.6;
        ty = REST_TILT[1] + (aimY - REST_TILT[1]) * 0.6;
      }
      const ease = 1 - Math.exp(-dt * 4);
      this.tilt[0] += (tx - this.tilt[0]) * ease;
      this.tilt[1] += (ty - this.tilt[1]) * ease;

      let air = 0;
      let loose = 0;
      const cell = this.pitch;
      const sink = Math.max(26, this.pitch * SUB * 5.2);
      const half = this.size / 2;
      let activity = Math.abs(tx - this.tilt[0]) + Math.abs(ty - this.tilt[1]) + (Math.abs(p.vx) + Math.abs(p.vy)) / 1000;

      for (const pin of this.pins) {
        pin.e *= Math.exp(-dt * 1.8);
        if (pin.pop !== 0 && now - pin.popAt > 1.5) pin.pop = 0;
        if (pin.phase === 'home') {
          const dist = p.inside ? Math.hypot(pin.hx - p.x, pin.hy - p.y) : Infinity;
          const f = dist < sink ? 1 - dist / sink : 0;
          const target = f * f * 0.9;
          pin.zv += ((target - pin.z) * 260 - pin.zv * 14) * dt;
          pin.z = clamp(pin.z + pin.zv * dt, -0.8, 1);
          activity = Math.max(activity, Math.abs(pin.zv * 0.1 + (target - pin.z)), pin.e * 0.05);
          continue;
        }
        if (pin.phase === 'rest') {
          loose += 1;
          pin.rot = wrapQuarter(pin.rot) * Math.exp(-dt * 14);
          continue;
        }
        if (pin.phase === 'return') {
          const k = (now - pin.t0) / pin.duration;
          if (k < 0) continue;
          if (k >= 1) {
            pin.phase = 'home';
            pin.x = pin.hx;
            pin.y = pin.hy;
            pin.vx = 0;
            pin.vy = 0;
            pin.rot = 0;
            pin.spin = 0;
            pin.pop = 0;
            pin.e = 0.9;
            pin.z = -0.8;
            pin.zv = 0;
            continue;
          }
          const rem = 1 - k;
          const e = 1 - rem * rem * rem;
          pin.x = pin.x0 + (pin.hx - pin.x0) * e;
          pin.y = pin.y0 + (pin.hy - pin.y0) * e - Math.sin(k * Math.PI) * pin.lift;
          const r0 = wrapQuarter(pin.rot0);
          pin.rot = r0 + (0 - r0) * e;
          continue;
        }
        if (pin.phase !== 'air') continue;
        air += 1;
        loose += 1;
        pin.vy += 2400 * dt;
        pin.x += pin.vx * dt;
        pin.y += pin.vy * dt;
        pin.rot += pin.spin * dt;
        if (pin.x < this.wallLeft) {
          pin.x = this.wallLeft;
          pin.vx = Math.abs(pin.vx) * 0.5;
        }
        if (pin.x > this.wallRight) {
          pin.x = this.wallRight;
          pin.vx = -Math.abs(pin.vx) * 0.5;
        }
        const bucket = clamp(Math.floor((pin.x - this.wallLeft) / cell), 0, this.piles.length - 1);
        const surface = this.floorH - (this.piles[bucket] || 0) * cell;
        if (pin.vy <= 0 || pin.y + cell / 2 < surface) continue;
        if (pin.vy <= 260) {
          this.settle(pin, bucket);
          continue;
        }
        pin.y = surface - cell / 2;
        pin.vy = -pin.vy * 0.34;
        pin.vx *= 0.55;
        pin.spin = -pin.spin * 0.5 + (Math.random() - 0.5) * 4;
      }

      this.activity = activity;
      const idle = now - this.knockedAt;
      if (!this.dragging && loose > 0 && ((air === 0 && idle > 2) || idle > 6)) {
        this.reassemble(now);
      }
    }

    draw(now) {
      const ctx = this.ctx;
      if (!ctx || !this.w) return;
      const v = {};
      v.w = this.w;
      v.h = this.h;
      const colors = this.colors;
      ctx.clearRect(0, 0, this.w, this.h);
      const ox = this.tilt[0] * this.depth;
      const oy = this.tilt[1] * this.depth;
      const half = this.size / 2;
      const sx = this.tilt[0] >= 0 ? 1 : -1;
      const sy = this.tilt[1] >= 0 ? 1 : -1;
      const loose = this.pins.filter((p) => p.phase !== 'home');

      // Shadows under loose cubes.
      for (const pin of loose) {
        const pop = popOf(pin, now);
        const offset = this.depth * (0.35 + pop * 5);
        const scale = 1 + pop * 1.6;
        const size = this.size * scale * (1 + pop * 0.4);
        const x = pin.x + ox - LIGHT[0] * offset - size / 2;
        const y = pin.y + oy - LIGHT[1] * offset - size / 2;
        ctx.globalAlpha = 1 - pop * 0.65;
        ctx.fillStyle = colors.shadow;
        ctx.fillRect(x, y, size, size);
        ctx.globalAlpha = 1;
      }

      const newBatch = () => ({ rects: new Map(), quads: new Map() });
      const addRect = (batch, style, x, y, w, h) => {
        let arr = batch.rects.get(style);
        if (!arr) {
          arr = [];
          batch.rects.set(style, arr);
        }
        arr.push(x, y, w, h);
      };
      const addQuad = (batch, style, x, y, ux, uy, vx, vy) => {
        let arr = batch.quads.get(style);
        if (!arr) {
          arr = [];
          batch.quads.set(style, arr);
        }
        arr.push(x, y, ux, uy, vx, vy);
      };
      const flushBatch = (batch) => {
        for (const [style, arr] of batch.quads) {
          ctx.fillStyle = style;
          ctx.beginPath();
          for (let i = 0; i < arr.length; i += 6) {
            const x = arr[i];
            const y = arr[i + 1];
            const ux = arr[i + 2];
            const uy = arr[i + 3];
            const vx = arr[i + 4];
            const vy = arr[i + 5];
            ctx.moveTo(x, y);
            ctx.lineTo(x + ux, y + uy);
            ctx.lineTo(x + ux + vx, y + uy + vy);
            ctx.lineTo(x + vx, y + vy);
            ctx.closePath();
          }
          ctx.fill();
        }
        for (const [style, arr] of batch.rects) {
          ctx.fillStyle = style;
          ctx.beginPath();
          for (let i = 0; i < arr.length; i += 4) {
            ctx.rect(arr[i], arr[i + 1], arr[i + 2], arr[i + 3]);
          }
          ctx.fill();
        }
      };

      // Sockets.
      const socketBatch = newBatch();
      for (const pin of this.pins) {
        if (pin.phase === 'home') {
          addRect(socketBatch, colors.shadow, pin.hx + ox - LIGHT[0] * 2.5 - half - 1, pin.hy + oy - LIGHT[1] * 2.5 - half - 1, this.size + 2, this.size + 2);
          addRect(socketBatch, colors.socketRim, pin.hx + ox - half, pin.hy + oy - half, this.size, this.size);
        } else {
          const w = this.size - Math.abs(ox * 0.45);
          const h = this.size - Math.abs(oy * 0.45);
          if (w > 0 && h > 0) {
            addRect(socketBatch, colors.socketFloor, pin.hx + ox - half + Math.max(ox * 0.45, 0), pin.hy + oy - half + Math.max(oy * 0.45, 0), w, h);
          }
        }
      }
      flushBatch(socketBatch);

      // Home pins in painter order.
      this.homeOrders = this.homeOrders || new Map();
      const orderKey = `${sx},${sy}`;
      let home = this.homeOrders.get(orderKey);
      if (!home) {
        home = this.pins.slice().sort((a, b) => a.c * sx + a.r * sy - (b.c * sx + b.r * sy) || a.i - b.i);
        this.homeOrders.set(orderKey, home);
      }
      const sideXIndex = sx > 0 ? jsRound(Math.max(0, LIGHT[0]) * SHADES) : 0;
      const sideYIndex = sy < 0 ? jsRound(Math.max(0, -LIGHT[1]) * SHADES) : 0;
      const faceIndex = (pin) => shadeOf(Math.max(pin.e, pin.z));
      const homeBatch = newBatch();

      for (const pin of home) {
        if (pin.phase !== 'home') continue;
        const height = (pin.lv === 1 ? 0.35 : 1) * (1 - Math.max(pin.z, 0)) + Math.max(-pin.z, 0) * 0.6;
        const fd = 1 - height;
        const fx = pin.hx + ox * fd;
        const fy = pin.hy + oy * fd;
        const svx = ox * height;
        const svy = oy * height;
        addQuad(homeBatch, colors.side[pin.lv][sideXIndex], fx + sx * half, fy - half, svx, svy, 0, this.size);
        addQuad(homeBatch, colors.side[pin.lv][sideYIndex], fx - half, fy + sy * half, this.size, 0, svx, svy);
        addRect(homeBatch, colors.face[pin.lv][faceIndex(pin)], fx - half, fy - half, this.size, this.size);
        if (this.size >= 4 && pin.lv > 1) {
          addRect(homeBatch, colors.highlight, fx - half, fy - half, this.size, 1);
          addRect(homeBatch, colors.highlight, fx + half - 1, fy - half + 1, 1, this.size - 1);
          addRect(homeBatch, colors.lowlight, fx - half, fy + half - 1, this.size, 1);
          addRect(homeBatch, colors.lowlight, fx - half, fy - half, 1, this.size - 1);
        }
      }
      flushBatch(homeBatch);

      // Loose cubes: flat first, then popped.
      const flat = loose.filter((p) => popOf(p, now) <= 0.06);
      flat.sort((a, b) => (a.x * this.tilt[0] + a.y * this.tilt[1]) - (b.x * this.tilt[0] + b.y * this.tilt[1]));
      for (const pin of flat) this.drawCube(ctx, pin, 1, now);
      const popped = loose.filter((p) => popOf(p, now) > 0.06).sort((a, b) => popOf(a, now) - popOf(b, now));
      for (const pin of popped) this.drawCube(ctx, pin, 1 + popOf(pin, now) * 1.6, now);

      // Eyes peeking from the D counter when hovered and settled.
      const allHome = this.pins.every((pin) => pin.phase === 'home');
      const pointer = this.pointer;
      if (pointer.inside && this.tilt[0] > 0 && allHome) {
        const eyeUnit = this.pitch * SUB;
        const cx = this.x0 + 54 * SUB * this.pitch;
        const cy = this.y0 + 7 * SUB * this.pitch;
        const lx = clamp((pointer.x - cx) / (this.w * 0.5), -1, 1) * eyeUnit * 0.55;
        const ly = clamp((pointer.y - cy) / (this.h * 0.5), -1, 1) * eyeUnit * 0.35;
        const ew = eyeUnit * 0.58;
        const eh = eyeUnit * 0.72;
        const sep = eyeUnit * 1.45;
        ctx.fillStyle = colors.eye;
        for (const dx of [-sep * 0.5, sep * 0.5]) {
          roundedRect(ctx, cx + dx + lx - ew / 2, cy + ly - eh / 2, ew, eh, eh * 0.42);
        }
      }
    }

    drawCube(ctx, pin, scale, now) {
      const v = this;
      const lv = pin.lv === 1 ? 4 : pin.lv;
      const pop = popOf(pin, now);
      const size = v.size * scale;
      const half = size / 2;
      const ox = v.tilt[0] * v.depth * scale;
      const oy = v.tilt[1] * v.depth * scale;
      ctx.save();
      ctx.translate(pin.x + ox * 0.12, pin.y + oy * 0.12);
      ctx.rotate(pin.rot + Math.PI / 4);
      ctx.fillStyle = v.colors.side[lv][shadeOf(pin.e)];
      ctx.fillRect(-half + ox * 0.22, -half + oy * 0.22, size, size);
      ctx.fillStyle = v.colors.face[lv][shadeOf(pin.e)];
      ctx.fillRect(-half, -half, size, size);
      if (size >= 5 && pin.lv > 1 && pop > 0.1) {
        ctx.fillStyle = v.colors.highlight;
        ctx.fillRect(-half, -half, size, 1);
        ctx.fillRect(-half, -half, 1, size);
      }
      ctx.restore();
    }

    destroy() {
      this.destroyed = true;
      if (this.raf) cancelAnimationFrame(this.raf);
      this.raf = 0;
      this.resizeObserver?.disconnect();
      this.canvas.removeEventListener('pointermove', this.onPointerMove);
      this.canvas.removeEventListener('pointerdown', this.onPointerDown);
      window.removeEventListener('pointerup', this.onPointerUp);
      this.canvas.removeEventListener('pointercancel', this.onPointerUp);
      this.canvas.removeEventListener('pointerleave', this.onPointerLeave);
      this.canvas.removeEventListener('keydown', this.onKeyDown);
    }
  }

  function roundedRect(ctx, x, y, w, h, r) {
    const radius = Math.min(r, w / 2, h / 2);
    ctx.beginPath();
    ctx.moveTo(x + radius, y);
    ctx.lineTo(x + w - radius, y);
    ctx.quadraticCurveTo(x + w, y, x + w, y + radius);
    ctx.lineTo(x + w, y + h - radius);
    ctx.quadraticCurveTo(x + w, y + h, x + w - radius, y + h);
    ctx.lineTo(x + radius, y + h);
    ctx.quadraticCurveTo(x, y + h, x, y + h - radius);
    ctx.lineTo(x, y + radius);
    ctx.quadraticCurveTo(x, y, x + radius, y);
    ctx.closePath();
    ctx.fill();
  }

  window.MGIWordmark = {
    mount(canvas, options) {
      return new Board(canvas, options || {});
    },
  };
})();
