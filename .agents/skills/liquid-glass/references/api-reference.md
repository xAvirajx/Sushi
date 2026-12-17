# Liquid Glass API Reference (Web)

Complete reference for building Liquid Glass on the web with CSS, HTML, and JavaScript. Always verify against MDN and caniuse - support for the newest pieces changes quickly.

## Table of Contents

1. [The Glass Surface](#the-glass-surface)
2. [backdrop-filter Property](#backdrop-filter-property)
3. [Glass Variants and Modifiers](#glass-variants-and-modifiers)
4. [Shared Glass Surfaces](#shared-glass-surfaces)
5. [Morphing with the View Transition API](#morphing-with-the-view-transition-api)
6. [Glass Union](#glass-union)
7. [Background Extension Effect](#background-extension-effect)
8. [Button Styles](#button-styles)
9. [Toolbar Glass Patterns](#toolbar-glass-patterns)
10. [Tab Bar Glass Patterns](#tab-bar-glass-patterns)
11. [Sheet and Dialog Glass Patterns](#sheet-and-dialog-glass-patterns)
12. [Accessibility APIs](#accessibility-apis)
13. [SVG Refraction Filters](#svg-refraction-filters)
14. [Feature Detection and Fallbacks](#feature-detection-and-fallbacks)

---

## The Glass Surface

The core material. Tokens control every parameter so variants, tints, and accessibility overrides are one-line changes.

```css
:root {
  --glass-blur: 12px;               /* backdrop blur radius */
  --glass-saturate: 180%;           /* backdrop color boost */
  --glass-fill: rgb(255 255 255 / 10%);
  --glass-rim: rgb(255 255 255 / 25%);
  --glass-highlight: rgb(255 255 255 / 40%);
  --glass-shadow: rgb(0 0 0 / 15%);
  --glass-radius: 999px;            /* capsule by default */
  --glass-tint: transparent;
}

.glass {
  background:
    linear-gradient(var(--glass-tint), var(--glass-tint)),  /* tint layer */
    var(--glass-fill);                                      /* base fill */
  -webkit-backdrop-filter: blur(var(--glass-blur)) saturate(var(--glass-saturate));
  backdrop-filter: blur(var(--glass-blur)) saturate(var(--glass-saturate));
  border: 1px solid var(--glass-rim);
  border-radius: var(--glass-radius);
  box-shadow:
    inset 0 1px 0 var(--glass-highlight),
    inset 0 -1px 0 rgb(255 255 255 / 8%),
    0 8px 24px var(--glass-shadow);
}

@media (prefers-color-scheme: dark) {
  :root {
    --glass-fill: rgb(40 40 46 / 25%);
    --glass-rim: rgb(255 255 255 / 15%);
    --glass-highlight: rgb(255 255 255 / 20%);
    --glass-shadow: rgb(0 0 0 / 40%);
  }
}
```

**Shape control** (all via `--glass-radius` and standard CSS):

```css
.glass { --glass-radius: 999px; }                    /* capsule (default) */
.glass-circle { --glass-radius: 50%; aspect-ratio: 1; } /* circle */
.glass-rect { --glass-radius: 16px; }                /* rounded rectangle */
/* Concentric corners: inner radius = outer radius - gap */
.glass-nested { --glass-radius: calc(var(--parent-radius) - var(--gap)); }
/* Arbitrary shapes */
.glass-shaped { clip-path: ...; }  /* WARNING: clip-path makes this element a backdrop root for its children */
```

**Conditional enable/disable**: toggle the `glass-identity` class, or drive it with a data attribute:

```css
[data-glass="off"] .glass {
  background: Canvas; -webkit-backdrop-filter: none; backdrop-filter: none;
}
```

---

## backdrop-filter Property

The engine of the material. Filters the pixels painted **behind** the element, up to the nearest *backdrop root*.

```css
backdrop-filter: blur(12px) saturate(180%) brightness(1.05);
```

**Useful filter functions** (chain them; they apply in order):

| Function | Role in glass |
|----------|---------------|
| `blur(px)` | Frosting. 6–20px typical; higher = heavier |
| `saturate(%)` | Makes sampled colors glow through; 150–200% typical |
| `brightness()` | Lighten (light mode) or darken (dark mode) the sample |
| `contrast()` | Rarely; punch up flat backdrops |
| `url(#filter)` | SVG filter reference - refraction/displacement (**Chromium only**) |

**Support:** Chrome 76+, Edge 79+, Firefox 103+, Safari 18+ unprefixed, Safari 9–17 with `-webkit-backdrop-filter`. Baseline since September 2024. Always ship the `-webkit-` prefixed declaration first.

**Behavioral rules (critical):**

1. The element's own background must be (semi-)transparent or you'll never see the effect.
2. **Backdrop root boundaries:** the filter samples up to the nearest ancestor that is a backdrop root. An ancestor with any of the following stops sampling of the true page background: `filter`, `opacity < 1`, `mask`/`mask-image`, `clip-path`, `mix-blend-mode` ≠ normal, its own `backdrop-filter`, or `will-change` naming any of these.
3. A non-`none` value creates a **stacking context** and acts as a **containing block** for `position: fixed`/`absolute` descendants.
4. Filtering is clipped to the element's border box (including `border-radius`) - glass can't refract content beyond its own bounds.

---

## Glass Variants and Modifiers

The glass style system: variants are classes, modifiers are custom properties.

### Variants

| Class | Description |
|-------|-------------|
| `.glass` | Standard: medium transparency, full adaptation. Toolbars, buttons, nav bars |
| `.glass-clear` | High transparency, light blur. Media-rich backdrops with bold/bright overlay content |
| `.glass-identity` | No glass. For conditionally disabling (accessibility, low-power, fallback) |

```css
.glass-clear {
  --glass-blur: 6px;
  --glass-fill: rgb(255 255 255 / 4%);
  --glass-rim: rgb(255 255 255 / 15%);
}
.glass-identity {
  background: none;
  -webkit-backdrop-filter: none;
  backdrop-filter: none;
  border-color: transparent;
  box-shadow: none;
}
```

### Tint modifier

```css
/* Fixed tint */
.glass-tint-blue { --glass-tint: rgb(0 122 255 / 25%); }

/* Derived from an accent, works with any theme */
.glass-tint-accent { --glass-tint: color-mix(in srgb, var(--accent) 30%, transparent); }
```

```html
<button class="glass" style="--glass-tint: rgb(175 82 222 / 25%);">Tinted</button>
```

### Interactive modifier

Scale, bounce, shimmer, and pointer illumination. Composable with any variant - order-independent, like all class composition.

```css
.glass-interactive {
  transition: transform 0.35s cubic-bezier(0.34, 1.56, 0.64, 1),  /* overshoot = bounce */
              box-shadow 0.35s ease;
  will-change: transform;
}
.glass-interactive:active { transform: scale(0.96); }
@media (hover: hover) {
  .glass-interactive:hover { box-shadow:
    inset 0 1px 0 var(--glass-highlight),
    inset 0 -1px 0 rgb(255 255 255 / 8%),
    0 10px 32px var(--glass-shadow); }
}
```

**Pointer illumination** (touch-point highlight radiating across the surface):

```css
.glass-interactive {
  position: relative;
  overflow: hidden;             /* keep the highlight inside the shape */
}
.glass-interactive::after {
  content: "";
  position: absolute; inset: 0;
  border-radius: inherit;
  background: radial-gradient(120px circle at var(--mx, 50%) var(--my, 50%),
              rgb(255 255 255 / 25%), transparent 60%);
  opacity: 0;
  transition: opacity 0.3s ease;
  pointer-events: none;
}
.glass-interactive:is(:hover, :active)::after { opacity: 1; }
```

```js
document.querySelectorAll('.glass-interactive').forEach((el) => {
  el.addEventListener('pointermove', (e) => {
    const r = el.getBoundingClientRect();
    el.style.setProperty('--mx', `${e.clientX - r.left}px`);
    el.style.setProperty('--my', `${e.clientY - r.top}px`);
  });
});
```

To make illumination radiate to *nearby* glass elements, set `--mx`/`--my` on the shared parent surface instead of each control.

---

## Shared Glass Surfaces

The web has no automatic glass grouping - you create it with structure. Two reasons it's required:

1. **Consistency:** overlapping/adjacent independent glass elements sample different regions (and each other), producing mismatched brightness and double blur.
2. **Performance:** every `backdrop-filter` element forces its own backdrop snapshot and offscreen filter pass. Ten glass buttons = ten filter passes per frame while scrolling.

```html
<!-- One backdrop-filter for the whole cluster -->
<div class="glass glass-group">
  <button>A</button>
  <button>B</button>
  <button>C</button>
</div>
```

```css
.glass-group { display: flex; gap: 4px; padding: 4px; }
.glass-group > * {
  background: none; border: none; border-radius: inherit;
  padding: 8px 14px; font: inherit; color: inherit;
}
/* Selected/hover states use fills, not new glass */
.glass-group > :hover { background: rgb(255 255 255 / 10%); }
.glass-group > [aria-pressed="true"] { background: rgb(255 255 255 / 18%); }
```

**Spacing-based blending:** when separate glass blobs need to visually merge as they approach (the "spacing" morph), either animate them onto one shared surface with a View Transition, or use an SVG gooey filter on a decorative shape layer - see [pitfalls-and-solutions.md](pitfalls-and-solutions.md#gooey-filters-and-backdrop-roots) for the constraint that makes gooey + backdrop-filter mutually exclusive on the same subtree.

---

## Morphing with the View Transition API

`view-transition-name` + `document.startViewTransition()` is the web equivalent of glass morphing IDs: elements with the same name in the old and new DOM states morph between geometry and cross-fade.

```css
.badge { view-transition-name: var(--vt-name); }  /* unique per element */
.badge-toggle { view-transition-name: badge-toggle; }

/* Tune the morph */
::view-transition-group(badge-toggle) {
  animation-duration: 0.45s;
  animation-timing-function: cubic-bezier(0.34, 1.3, 0.64, 1);
}
```

```js
function toggleBadges() {
  const update = () => container.classList.toggle('expanded');
  if (document.startViewTransition) {
    document.startViewTransition(update);
  } else {
    update();                       // graceful: state changes without morph
  }
}
```

**Requirements for morphing:**
1. Each participating element needs a `view-transition-name` that is **unique within the page at any moment**
2. The DOM change happens inside the `startViewTransition()` callback
3. Elements conditionally rendered (added/removed or `display` toggled) get enter/exit morphs; persistent elements get geometry morphs
4. Respect `prefers-reduced-motion` (see [Accessibility APIs](#accessibility-apis))

**Support:** Chrome 111+, Edge 111+, Safari 18+, Firefox 144+. Baseline (newly available) since October 2025 - always keep the non-animated fallback path.

**Naming dynamic collections:**

```js
items.forEach((item, i) => {
  item.style.viewTransitionName = `badge-${i}`;
});
```

---

## Glass Union

Multiple separate controls appearing as one continuous glass surface: give the *wrapper* the glass and the shape; children stay transparent.

```html
<div class="glass" style="--glass-radius: 999px; display: flex;">
  <button class="segment" aria-pressed="true">Day</button>
  <button class="segment">Week</button>
  <button class="segment">Month</button>
</div>
```

```css
.segment { background: none; border: none; padding: 8px 16px; border-radius: inherit; }
.segment[aria-pressed="true"] { background: rgb(255 255 255 / 20%); }
```

If the unioned pieces must remain separate boxes in different layout positions, overlay a single absolutely-positioned glass plate behind them (`position: absolute; z-index: -1` within a shared `position: relative` parent) and move/resize it with `transform` transitions - the "magic ink" pattern.

---

## Background Extension Effect

Extends and blurs visual content beyond its bounds, creating continuous backgrounds behind navigation elements.

### Pattern A: Full-bleed under the top navigation layer

```css
/* Header floats; page content starts at y=0 */
.site-header { position: fixed; inset-inline: 0; top: 0; z-index: 10; background: none; }
.hero { height: 55svh; }
.hero img { width: 100%; height: 100%; object-fit: cover; display: block; }
```

No body padding-top - the hero itself extends behind the glass toolbar.

### Pattern B: Mirror-and-blur behind a sidebar/inspector

The signature effect: content appears to continue behind an adjacent panel. Duplicate the edge of the image, mirror it, blur it:

```html
<section class="detail" style="position: relative;">
  <img class="detail-hero" src="landmark.jpg" alt="Mount Fuji at dawn" />
  <div class="extension" aria-hidden="true">
    <img src="landmark.jpg" alt="" />
  </div>
  <aside class="inspector glass-panel">…</aside>
</section>
```

```css
.extension {
  position: absolute; inset-block: 0; right: 0;
  width: var(--inspector-width, 320px);
  overflow: hidden;
  z-index: 0;
}
.extension img {
  height: 100%; width: auto;
  position: absolute; left: 0;
  transform: scaleX(-1);            /* mirror the edge */
  filter: blur(24px) brightness(0.98);
  transform-origin: left;
}
.inspector { position: absolute; inset-block: 0; right: 0; width: var(--inspector-width, 320px); z-index: 1; }
```

**Best practices:**
- Test legibility across images and themes; layer a gradient scrim under overlay text
- Mark the mirrored copy `aria-hidden="true"` and use an empty `alt`
- Use `loading="lazy"` only for the visible copy; the extension should share the cached resource (same URL)
- Pairs well with `overflow: clip` and rounded corners on the parent

---

## Button Styles

### Standard glass button

```css
.btn-glass {
  padding: 10px 20px;
  font: inherit; color: inherit;
  cursor: pointer;
}
```

```html
<button class="glass btn-glass glass-interactive">Action</button>
```

### Prominent glass button

Full tint surface for primary actions:

```css
.btn-glass-prominent {
  --glass-tint: color-mix(in srgb, var(--accent, #0a84ff) 80%, transparent);
  color: white;
}
```

```html
<button class="glass btn-glass btn-glass-prominent glass-interactive">Save</button>
```

**Hit target rule:** padding lives on the `<button>` itself so the whole glass area is clickable, and targets stay ≥ 44×44px on touch devices. Never put the padding on an inner span.

**Focus visibility:** default outlines can vanish against busy backdrops:

```css
.btn-glass:focus-visible {
  outline: 2px solid var(--accent, #0a84ff);
  outline-offset: 2px;
}
```

---

## Toolbar Glass Patterns

The navigation bar region is transparent; individual items and groups carry the glass.

```html
<header class="site-header">
  <nav class="toolbar" aria-label="Primary">
    <a class="glass toolbar-item" href="/">‹ Back</a>
    <div class="toolbar-spacer-flexible"></div>
    <button class="glass toolbar-item">Share</button>
    <div class="toolbar-spacer-fixed"></div>
    <div class="glass glass-group" role="group" aria-label="Landmark actions">
      <button aria-label="Favorite">♥</button>
      <button aria-label="Collections">☰</button>
    </div>
    <div class="toolbar-spacer-fixed"></div>
    <button class="glass toolbar-item" aria-label="Info">i</button>
  </nav>
</header>
```

```css
.site-header {
  position: fixed; inset-inline: 0; top: 0; z-index: 10;
  pointer-events: none;               /* clicks pass through the empty bar */
}
.site-header :is(a, button, .glass-group) { pointer-events: auto; }

.toolbar {
  display: flex; align-items: center; gap: 8px;
  padding: 8px max(12px, env(safe-area-inset-right))
           8px max(12px, env(safe-area-inset-left));
  padding-top: max(8px, env(safe-area-inset-top));
}
.toolbar-spacer-flexible { flex: 1; }      /* expands to fill available space */
.toolbar-spacer-fixed { width: 16px; }     /* fixed gap between clusters */
.toolbar-item { padding: 8px 14px; }
```

**Placement conventions:**

| Intent | Web pattern |
|--------|-------------|
| Confirmation action | `.btn-glass-prominent`, last in reading order |
| Cancellation action | Standard `.glass`, before the confirmation |
| Primary actions | Grouped in one `.glass-group` capsule |
| Leading/trailing nav | First/last flex children with a flexible spacer between |
| Overflow | `<button popovertarget="more-menu">` + glass popover |

**Scrolled-state emphasis** - optionally solidify the toolbar once content scrolls under it:

```js
const sentinel = document.querySelector('.scroll-sentinel'); /* 1px div at top of main */
new IntersectionObserver(([e]) =>
  header.classList.toggle('scrolled', !e.isIntersecting)
).observe(sentinel);
```

```css
.site-header.scrolled .glass { --glass-fill: rgb(255 255 255 / 18%); }
```

---

## Tab Bar Glass Patterns

### Floating glass tab bar

```html
<nav class="glass tab-bar" aria-label="Main">
  <a href="/" aria-current="page">Home</a>
  <a href="/collections">Collections</a>
  <a href="/search" class="tab-search" aria-label="Search">⌕</a>
</nav>
```

```css
.tab-bar {
  position: fixed; inset-inline: 0;
  bottom: max(12px, env(safe-area-inset-bottom));
  margin-inline: auto; width: fit-content;
  display: flex; gap: 4px; padding: 6px;
  transition: transform 0.35s ease;
}
.tab-bar a { padding: 10px 18px; border-radius: 999px; text-decoration: none; color: inherit; }
.tab-bar a[aria-current="page"] { background: rgb(255 255 255 / 20%); }
```

### Minimize on scroll down

```js
let lastY = 0;
addEventListener('scroll', () => {
  const down = scrollY > lastY && scrollY > 120;
  tabBar.classList.toggle('minimized', down);
  lastY = scrollY;
}, { passive: true });
```

```css
.tab-bar.minimized { transform: translateY(calc(100% + 24px)); }
```

Pure-CSS alternative with scroll-driven animations (Chrome 115+, Safari 26+; guard it):

```css
@supports (animation-timeline: scroll()) {
  /* fade/scale the bar as the page scrolls; JS still handles direction */
}
```

### Bottom accessory

A quick-action pill floating above the tab bar:

```html
<button class="glass glass-interactive bottom-accessory">▶ Now Playing</button>
```

```css
.bottom-accessory {
  position: fixed; inset-inline: 0; margin-inline: auto; width: fit-content;
  bottom: calc(max(12px, env(safe-area-inset-bottom)) + 64px);
}
```

---

## Sheet and Dialog Glass Patterns

Native `<dialog>` gives you the top layer, focus trapping, and `Esc` handling for free.

### Bottom sheet with detents

```html
<dialog class="glass sheet" id="infoSheet" aria-label="Landmark info">
  <div class="sheet-grabber" aria-hidden="true"></div>
  …content…
</dialog>
<button onclick="infoSheet.showModal()">Info</button>
```

```css
.sheet {
  position: fixed; inset: auto 0 0 0; margin-inline: auto;
  width: min(640px, 100%);
  max-height: 50dvh;                     /* medium detent */
  border: none; padding: 20px;
  --glass-radius: 24px 24px 0 0;
  --glass-blur: 20px;
}
.sheet[data-detent="large"] { max-height: 92dvh; }
.sheet::backdrop { background: rgb(0 0 0 / 15%); }
```

Do NOT paint the sheet with an opaque background - the translucent glass sampling the page is the point. The dimmed `::backdrop` supplies contrast.

### Entry/exit animation

```css
.sheet {
  translate: 0 100%;
  transition: translate 0.4s cubic-bezier(0.32, 0.72, 0, 1),
              display 0.4s allow-discrete, overlay 0.4s allow-discrete;
}
.sheet[open] {
  translate: 0 0;
  @starting-style { translate: 0 100%; }
}
```

(`@starting-style` + `allow-discrete`: Chrome 117+, Safari 17.5+, Firefox 129+. Older browsers simply show/hide without animation.)

### Morphing open transition (zoom from source)

```css
.info-button { view-transition-name: info; }
.sheet[open] { view-transition-name: info; }
```

```js
infoButton.addEventListener('click', () => {
  const open = () => infoSheet.showModal();
  document.startViewTransition ? document.startViewTransition(open) : open();
});
```

### Menus and popovers

The Popover API gives glass menus with light-dismiss for free:

```html
<button popovertarget="more">More</button>
<div class="glass menu" id="more" popover> … </div>
```

---

## Accessibility APIs

Nothing adapts automatically on the web - wire these up yourself. All four are cheap.

### Reduced transparency

```css
@media (prefers-reduced-transparency: reduce) {
  .glass, .glass-clear {
    --glass-fill: rgb(255 255 255 / 88%);
    --glass-blur: 0px;
  }
  @media (prefers-color-scheme: dark) {
    .glass, .glass-clear { --glass-fill: rgb(30 30 34 / 92%); }
  }
}
```

**Support caveat:** Chromium 118+ only (not Safari/Firefox yet). Because coverage is partial, also offer an in-app toggle that sets `data-glass="off"` on `<html>` - and treat the media query as enhancement.

### Increased contrast

```css
@media (prefers-contrast: more) {
  .glass { --glass-rim: currentColor; --glass-fill: rgb(255 255 255 / 75%); }
}
```

### Reduced motion

```css
@media (prefers-reduced-motion: reduce) {
  .glass-interactive, .tab-bar, .sheet { transition: none; }
  ::view-transition-group(*),
  ::view-transition-old(*),
  ::view-transition-new(*) { animation: none !important; }
}
```

### Forced colors (Windows High Contrast)

```css
@media (forced-colors: active) {
  .glass {
    background: Canvas; color: CanvasText;
    border: 1px solid CanvasText;
    -webkit-backdrop-filter: none; backdrop-filter: none;
  }
}
```

### JS mirror (for the manual toggle)

```js
const prefersReducedTransparency =
  matchMedia('(prefers-reduced-transparency: reduce)').matches;
document.documentElement.dataset.glass =
  prefersReducedTransparency ? 'off' : 'on';
```

---

## SVG Refraction Filters

The escape hatch for effects plain CSS can't do - real light-bending at glass edges. This is the web's low-level glass primitive.

### Procedural ripple (self-contained)

```html
<svg width="0" height="0" aria-hidden="true">
  <filter id="liquid-lens" color-interpolation-filters="sRGB">
    <feTurbulence type="fractalNoise" baseFrequency="0.008 0.008"
                  numOctaves="2" seed="7" result="noise"/>
    <feGaussianBlur in="noise" stdDeviation="2" result="soft"/>
    <feDisplacementMap in="SourceGraphic" in2="soft" scale="48"
                       xChannelSelector="R" yChannelSelector="G"/>
  </filter>
</svg>
```

```css
@supports (backdrop-filter: url(#liquid-lens)) {
  .glass-refract {
    backdrop-filter: url(#liquid-lens) blur(4px) saturate(var(--glass-saturate));
  }
}
```

The noise's red channel shifts sampled pixels horizontally, green vertically; `scale` is the maximum shift in px.

### Lens-edge refraction (precise)

For the "thick pane with rounded bullnose edge" look, replace `feTurbulence` with an `feImage` pointing at a displacement map - a radial gradient PNG (or canvas-generated data URI) that is neutral gray in the center (no shift) and ramps R/G at the edges (max shift):

```html
<filter id="lens-edge" color-interpolation-filters="sRGB">
  <feImage href="displacement-map.png" result="map"
           x="0" y="0" width="100%" height="100%" preserveAspectRatio="none"/>
  <feDisplacementMap in="SourceGraphic" in2="map" scale="60"
                     xChannelSelector="R" yChannelSelector="G"/>
</filter>
```

The map must match the element's aspect ratio; regenerate per size for pixel-accurate edges.

### Support (critical)

`backdrop-filter: url(#…)` renders **only in Chromium** (Chrome, Edge, Android Chrome, Opera). Safari (WebKit bug 245510) and Firefox ignore it. Rules:

1. Always chain a plain fallback declared *before* the enhanced rule, or gate with `@supports`
2. `@supports`/`CSS.supports()` may report a false positive in engines that parse but don't render `url()` values - belt-and-braces is a one-time engine check in JS that adds a `refract-ok` class
3. Never let refraction carry meaning; it is decoration on top of working frosted glass

### WebGL bridge (last resort)

For refraction on arbitrary shapes across all browsers, the only path is rendering the backdrop into a WebGL texture and displacing it in a shader. This requires you to own the backdrop (e.g., a canvas scene) - the DOM cannot be sampled as a texture for security reasons. Reach for it only in canvas-first experiences (games, maps, 3D viewers).

---

## Feature Detection and Fallbacks

The full degradation ladder, worst-to-best:

```css
/* 1. Base: solid, always works (no backdrop-filter support) */
.glass { background: rgb(245 245 247 / 96%); }

/* 2. Blur + saturate: evergreen browsers */
@supports ((backdrop-filter: blur(1px)) or (-webkit-backdrop-filter: blur(1px))) {
  .glass {
    background:
      linear-gradient(var(--glass-tint), var(--glass-tint)),
      var(--glass-fill);
    -webkit-backdrop-filter: blur(var(--glass-blur)) saturate(var(--glass-saturate));
    backdrop-filter: blur(var(--glass-blur)) saturate(var(--glass-saturate));
  }
}

/* 3. Refraction: Chromium */
@supports (backdrop-filter: url(#liquid-lens)) {
  .glass-refract { backdrop-filter: url(#liquid-lens) blur(4px) saturate(var(--glass-saturate)); }
}
```

```js
// JS feature checks
const hasBackdrop = CSS.supports('backdrop-filter', 'blur(1px)')
                 || CSS.supports('-webkit-backdrop-filter', 'blur(1px)');
const hasViewTransitions = 'startViewTransition' in document;
const hasScrollTimeline = CSS.supports('animation-timeline', 'scroll()');
```
