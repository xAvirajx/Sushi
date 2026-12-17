# Browser- and Device-Specific Liquid Glass Implementation

Detailed engine and device considerations for implementing Liquid Glass on the web. "Platforms" here means rendering engines (Blink, WebKit, Gecko) and device classes (desktop, mobile, touch).

## Table of Contents

1. [Chromium (Chrome, Edge, Opera, Android)](#chromium-chrome-edge-opera-android)
2. [Safari on macOS](#safari-on-macos)
3. [Safari on iOS and iPadOS](#safari-on-ios-and-ipados)
4. [Firefox](#firefox)
5. [Mobile Web (All Engines)](#mobile-web-all-engines)
6. [Desktop and Pointer-Device Patterns](#desktop-and-pointer-device-patterns)
7. [Cross-Browser Patterns](#cross-browser-patterns)

---

## Chromium (Chrome, Edge, Opera, Android)

The most capable engine for Liquid Glass - the only one with the full effect stack.

### Glass features available
- Full `backdrop-filter` (unprefixed since Chrome 76)
- **SVG reference filters in `backdrop-filter`** (`url(#filter)`) - real refraction/displacement; exclusive to Chromium
- View Transition API (Chrome 111+) for morphing
- Scroll-driven animations (`animation-timeline: scroll()`, Chrome 115+)
- `prefers-reduced-transparency` (Chrome 118+) - currently Chromium-only
- `@starting-style` + `transition-behavior: allow-discrete` for dialog/popover entry animations

### Chromium-specific patterns

```css
/* Refraction layer, Chromium-only by definition */
@supports (backdrop-filter: url(#liquid-lens)) {
  .glass-refract { backdrop-filter: url(#liquid-lens) blur(4px) saturate(180%); }
}
```

### Notes
- DevTools → Rendering panel emulates `prefers-reduced-transparency`, `prefers-reduced-motion`, `prefers-contrast`, and `forced-colors` - the fastest accessibility test loop
- Displacement filters are GPU-heavy; profile on low-end Android before shipping refraction to mobile
- `forced-colors: active` (Windows High Contrast) is primarily hit through Chromium/Edge users - make sure the override path renders

---

## Safari on macOS

### Considerations

**Prefix:** unprefixed `backdrop-filter` only since Safari 18. Ship both declarations, prefixed first:

```css
.glass {
  -webkit-backdrop-filter: blur(12px) saturate(180%);
  backdrop-filter: blur(12px) saturate(180%);
}
```

**No SVG backdrop filters:** `backdrop-filter: url(#…)` is ignored (WebKit bug 245510). Safari users get the frosted-glass path - design it to look complete.

**Rounded-corner rendering:** historic WebKit quirks where blur bleeds past `border-radius` or corners "glow". Standard fixes:

```css
.glass {
  overflow: hidden;        /* clip the filtered region to the radius */
  isolation: isolate;      /* force a clean compositing layer */
}
```

If artifacts persist (usually on animated glass), add `transform: translateZ(0)` to promote the layer.

**Nested filter quirks:** Safari is the strictest engine about `backdrop-filter` inside subtrees that have `filter`, `mask`, or `clip-path` ancestors - the glass silently renders as plain translucent fill. Keep glass elements out of filtered wrappers everywhere (correct per spec), and double-check in Safari.

**Font smoothing on glass:** light text over dark glass can look heavy; `-webkit-font-smoothing: antialiased` on the glass surface is a common polish.

### Scroll-driven animations
Supported from Safari 26. Guard with `@supports (animation-timeline: scroll())` and keep the JS fallback for Safari 18–25.

---

## Safari on iOS and iPadOS

All iOS browsers (including Chrome and Firefox on iOS) use WebKit - Safari behavior applies to every browser on iPhone/iPad.

### Required setup

```html
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover" />
```

```css
/* Content flows under the notch/home indicator; glass floats over it */
.toolbar { padding-top: max(8px, env(safe-area-inset-top)); }
.tab-bar { bottom: max(12px, env(safe-area-inset-bottom)); }
.toolbar { padding-inline: max(12px, env(safe-area-inset-left)) max(12px, env(safe-area-inset-right)); }
```

### iOS-specific patterns

**Viewport units:** use `svh`/`dvh`, never bare `vh` (URL bar collapse changes the viewport):

```css
.hero { height: 55svh; }     /* stable during URL bar animation */
.sheet { max-height: 50dvh; } /* tracks the dynamic viewport */
```

**`:active` states need a touch listener:** iOS only reliably applies `:active` if a touch handler exists:

```js
document.addEventListener('touchstart', () => {}, { passive: true });
```

**Keyboard vs fixed bars:** the on-screen keyboard can push `position: fixed` elements around. For input-heavy views, hide the tab bar while an input is focused (`:has(input:focus-visible)` on a layout ancestor or a JS class).

**Rubber-band overscroll:** full-bleed heroes show the body background when over-scrolled. Set a matching background:

```css
html { background: black; } /* or the hero's dominant color */
```

**Performance:** older iPhones composite large blurs slowly. Cap `--glass-blur` at ~10px on small screens and avoid glass covering more than ~25% of the viewport at once.

### iPadOS
- Hover exists with trackpad/pencil: gate hover effects behind `@media (hover: hover)` and they'll work on iPad pointer input automatically
- Sidebar + detail split view works from ~768px: see the split-view pattern in [examples/web-app-patterns.md](../examples/web-app-patterns.md)
- Larger grid sizes: 220px min column on tablet vs 160px on phones

---

## Firefox

### Supported
- `backdrop-filter` blur/saturate/brightness (unprefixed since Firefox 103)
- View Transition API - same-document transitions since Firefox 144
- `@starting-style` (Firefox 129+), Popover API (125+), `color-mix()` (113+)

### Not supported (design around)
- **No SVG filters in `backdrop-filter`** - frosted path only, same as Safari
- **`prefers-reduced-transparency`** behind `layout.css.prefers-reduced-transparency.enabled` - rely on the manual in-app toggle
- **Scroll-driven animations** behind `layout.css.scroll-driven-animations.enabled` - keep the JS scroll fallback

### Firefox-specific notes
- Firefox's backdrop blur historically samples slightly differently at element edges; verify rim highlights still read as edges
- Test `dialog::backdrop` + glass sheets: layering is correct, but dim the backdrop no more than ~25% so the sheet has something to sample

---

## Mobile Web (All Engines)

### Performance budget

Glass is a per-frame filter cost proportional to area × blur radius:

```css
/* Desktop defaults */
:root { --glass-blur: 12px; }

/* Mobile: smaller radius, fewer/smaller surfaces */
@media (max-width: 600px) {
  :root { --glass-blur: 9px; }
  .glass-refract { backdrop-filter: blur(var(--glass-blur)) saturate(var(--glass-saturate)); } /* drop refraction */
}
```

Rules of thumb:
- ≤ 3 independent glass surfaces visible at once on phones
- Never apply glass to items inside a scrolling list - only to overlays floating above it
- Profile with 4–6x CPU throttling; watch for compositor frames > 8ms

### Touch ergonomics
- Touch targets ≥ 44×44px (padding on the button, not inner spans)
- Grouped glass capsules: keep ≥ 4px gaps between children so mis-taps don't hit neighbors
- Interactive scale feedback (`:active { transform: scale(0.96) }`) reads well on touch; shimmer/hover layers should be `@media (hover: hover)` only

### Small-screen layout
```css
/* Phone: floating bottom tab bar, compact toolbar */
@media (max-width: 600px) {
  .sidebar { display: none; }
  .tab-bar { display: flex; }
  .toolbar-item span.label { display: none; } /* icons only */
}
```

---

## Desktop and Pointer-Device Patterns

- **Hover illumination:** pointer-tracked radial highlight (`--mx`/`--my`) is a desktop-first delight; disable on coarse pointers
- **Persistent sidebar:** ≥ 1024px, show the glass sidebar over an edge-extended backdrop; hide the mobile tab bar

```css
@media (min-width: 1024px) {
  .tab-bar { display: none; }
  .app { display: grid; grid-template-columns: 280px 1fr; }
  .sidebar { display: block; }
}
```

- **Keyboard:** every glass control needs a visible `:focus-visible` ring; test tabbing across a busy hero image
- **Large displays:** don't stretch a glass toolbar across ultra-wide viewports - cap content width and keep controls in clusters

---

## Cross-Browser Patterns

### Support matrix (verify on caniuse before relying on it)

| Feature | Chromium | Safari | Firefox |
|---------|----------|--------|---------|
| `backdrop-filter` blur/saturate | 76+ | 9+ (`-webkit-`), 18+ unprefixed | 103+ |
| SVG `url()` in `backdrop-filter` | ✅ | ❌ | ❌ |
| View Transition API (same-document) | 111+ | 18+ | 144+ |
| Scroll-driven animations | 115+ | 26+ | flag |
| `prefers-reduced-transparency` | 118+ | ❌ | flag |
| `@starting-style` | 117+ | 17.5+ | 129+ |
| Popover API | 114+ | 17+ | 125+ |

### The layered-declaration pattern

Order matters; later supported declarations win, unsupported ones are ignored:

```css
.glass {
  background: rgb(245 245 247 / 96%);                          /* everyone */
  -webkit-backdrop-filter: blur(12px) saturate(180%);          /* old Safari */
  backdrop-filter: blur(12px) saturate(180%);                  /* evergreen */
}
@supports ((backdrop-filter: blur(1px)) or (-webkit-backdrop-filter: blur(1px))) {
  .glass { background: rgb(255 255 255 / 10%); }               /* thin fill only when real glass renders */
}
```

### Feature detection in JS

```js
export const glassSupport = {
  backdrop: CSS.supports('backdrop-filter', 'blur(1px)')
         || CSS.supports('-webkit-backdrop-filter', 'blur(1px)'),
  viewTransitions: 'startViewTransition' in document,
  scrollTimeline: CSS.supports('animation-timeline', 'scroll()'),
  // @supports can false-positive on url() in engines that parse but don't render;
  // treat refraction as Chromium-only regardless of the query result.
  refraction: CSS.supports('backdrop-filter', 'url(#x)')
           && /Chrom(e|ium)|Edg/.test(navigator.userAgent),
};
document.documentElement.dataset.glass = glassSupport.backdrop ? 'on' : 'off';
```

### One markup, every browser

Never fork markup per engine. The same element should degrade through: refraction (Chromium) → frosted glass (Safari/Firefox) → translucent fill (old mobile) → solid (no support). All forks live in CSS `@supports` blocks and small JS gates.
