# Liquid Glass Migration Guide (Web)

Step-by-step guide for migrating an existing website or web app to the Liquid Glass design system.

## Table of Contents

1. [Phase 1: Establish the Foundation](#phase-1-establish-the-foundation)
2. [Phase 2: Remove Conflicting Customizations](#phase-2-remove-conflicting-customizations)
3. [Phase 3: Enhance with Glass Patterns](#phase-3-enhance-with-glass-patterns)
4. [Phase 4: Browser-Specific Refinements](#phase-4-browser-specific-refinements)
5. [Phase 5: Accessibility and Testing](#phase-5-accessibility-and-testing)
6. [Backward Compatibility](#backward-compatibility)

---

## Phase 1: Establish the Foundation

**Do this first.** Unlike native platforms, nothing on the web adopts glass automatically - the foundation is a token layer plus base classes that everything else builds on.

### Steps:

1. **Audit the navigation layer.** List every element that floats above content: header/nav bar, tab bar, floating action buttons, search bar, dropdowns/menus, dialogs/sheets, toasts, side panels. These are glass candidates. Everything else (cards, lists, tables, article bodies) is content - it stays solid.
2. **Add the token layer** to your global stylesheet (see [api-reference.md](api-reference.md#the-glass-surface)): `--glass-blur`, `--glass-fill`, `--glass-rim`, `--glass-highlight`, `--glass-shadow`, `--glass-radius`, `--glass-tint`, with dark-mode overrides under `prefers-color-scheme`.
3. **Add the base classes**: `.glass`, `.glass-clear`, `.glass-identity`, `.glass-interactive`, `.glass-group` - wrapped in the `@supports` ladder so unsupported browsers get a solid fallback.
4. **Verify sampling works.** Temporarily add `.glass` to the header. If you see no effect, the header's backdrop is a flat page background - glass needs content behind it (see Phase 3a).
5. Document which elements need manual work in the next phases.

---

## Phase 2: Remove Conflicting Customizations

Existing chrome styling fights the glass material. Remove or conditionally disable it.

### Opaque header/nav backgrounds

```css
/* REMOVE or replace: */
.site-header { background: #fff; border-bottom: 1px solid #ddd; box-shadow: 0 1px 3px rgb(0 0 0 / 10%); }

/* AFTER: bar is transparent, controls carry the glass */
.site-header { background: none; }
```

### Legacy frosted-glass hacks

Old implementations faked glass. Remove them all:

```css
/* REMOVE: the pre-backdrop-filter blur hack (blurred duplicate background image) */
.header-blur-bg { background: url(hero.jpg); filter: blur(20px); position: absolute; ... }

/* REMOVE: high-opacity "milky" fills that hide the backdrop */
.navbar { background: rgb(255 255 255 / 92%); }

/* REMOVE: background-attachment: fixed tricks used to simulate sampling */
.fake-glass { background-attachment: fixed; }
```

### Body offsets that block full-bleed

```css
/* REMOVE padding that pushes content below the header: */
body { padding-top: 64px; }
main { margin-top: var(--header-height); }

/* Content must start at y=0 so it extends behind the glass header.
   Re-add spacing only on pages with no hero, via a spacer inside main. */
```

### Modal/sheet overlays

```css
/* REMOVE opaque dialog backgrounds: */
dialog, .modal { background: #fff; }

/* REMOVE heavy overlay dims that hide the backdrop the sheet should sample: */
.modal-overlay { background: rgb(0 0 0 / 70%); }  /* → 15–25% */
```

### Filter/opacity wrappers around navigation (breaks sampling)

Any ancestor of a glass element with `filter`, `opacity < 1`, `mask`, `clip-path`, `mix-blend-mode`, or `will-change` of those becomes a backdrop root and cuts the glass off from the page. Common offenders: fade-in wrappers (`opacity` animations that end at `0.99`), grayscale site-wide filters, `contain: paint` on layout shells.

```css
/* BAD - glass children can't sample the page anymore */
.page-shell { opacity: 0.98; }
.header-wrap { filter: drop-shadow(0 1px 2px rgb(0 0 0 / 20%)); }
```

---

## Phase 3: Enhance with Glass Patterns

After removing conflicts, apply Liquid Glass deliberately.

### 3a. Make hero content full-bleed behind navigation

```html
<!-- Before: header pushes content down -->
<header class="site-header">…</header>
<main style="padding-top: 64px;">
  <img class="hero" src="landmark.jpg" alt="…" />
</main>

<!-- After: fixed glass header, hero starts at y=0 -->
<header class="site-header">…</header>
<main>
  <figure class="hero"><img src="landmark.jpg" alt="…" /></figure>
</main>
```

```css
.site-header { position: fixed; inset-inline: 0; top: 0; z-index: 10; background: none; }
.hero { height: 55svh; margin: 0; }
.hero img { width: 100%; height: 100%; object-fit: cover; display: block; }
```

For sidebars/inspectors, add the mirror-and-blur extension (see [api-reference.md](api-reference.md#background-extension-effect)).

### 3b. Convert floating buttons to glass

```css
/* Before: */
.fab { background: rgb(255 255 255 / 80%); box-shadow: 0 2px 8px rgb(0 0 0 / 20%); border-radius: 50%; }
```

```html
<!-- After: -->
<button class="glass glass-circle glass-interactive fab" aria-label="Add">+</button>
```

### 3c. Group neighboring glass controls onto shared surfaces

Find clusters of adjacent glass elements and merge them:

```html
<!-- Before: independent glass per button -->
<button class="glass">♥</button>
<button class="glass">☰</button>

<!-- After: one surface, transparent children -->
<div class="glass glass-group" role="group">
  <button aria-label="Favorite">♥</button>
  <button aria-label="Collections">☰</button>
</div>
```

### 3d. Rebuild the toolbar layout with spacers and groups

```html
<!-- Before: everything crammed in a right-aligned div -->
<nav class="toolbar">
  <div class="right">
    <button>Share</button><button>Favorite</button><button>Info</button>
  </div>
</nav>

<!-- After: flexible/fixed spacers, grouped actions -->
<nav class="toolbar">
  <div class="toolbar-spacer-flexible"></div>
  <button class="glass toolbar-item">Share</button>
  <div class="toolbar-spacer-fixed"></div>
  <div class="glass glass-group" role="group">
    <button aria-label="Favorite">♥</button>
    <button aria-label="More">⋯</button>
  </div>
  <div class="toolbar-spacer-fixed"></div>
  <button class="glass toolbar-item" aria-label="Info">i</button>
</nav>
```

Drop redundant page titles from the bar (`h1` belongs in content) for the clean glass look.

### 3e. Add morphing with View Transitions

For glass elements that appear/disappear or change shape:

```css
.badge { view-transition-name: var(--vt-name); }
.badge-toggle { view-transition-name: badge-toggle; }
```

```js
const toggle = () => badgeStack.classList.toggle('expanded');
document.startViewTransition ? document.startViewTransition(toggle) : toggle();
```

### 3f. Enable tab bar minimization

```js
let lastY = 0;
addEventListener('scroll', () => {
  tabBar.classList.toggle('minimized', scrollY > lastY && scrollY > 120);
  lastY = scrollY;
}, { passive: true });
```

### 3g. Convert modals to glass sheets

```html
<!-- Before: -->
<div class="modal-overlay"><div class="modal">…</div></div>

<!-- After: native dialog with glass, medium/large detents -->
<dialog class="glass sheet" id="infoSheet">…</dialog>
```

```js
// Replace show/hide class juggling:
infoSheet.showModal();  // focus trap, Esc, top layer for free
```

Add the zoom-from-source morph with shared `view-transition-name` (see [api-reference.md](api-reference.md#sheet-and-dialog-glass-patterns)).

---

## Phase 4: Browser-Specific Refinements

### Safari (macOS + iOS)

```css
/* Always ship the prefixed declaration first - Safari < 18 needs it */
.glass {
  -webkit-backdrop-filter: blur(var(--glass-blur)) saturate(var(--glass-saturate));
  backdrop-filter: blur(var(--glass-blur)) saturate(var(--glass-saturate));
}
```

```html
<!-- iOS: let content extend into the safe areas so glass floats over it -->
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover" />
```

```css
.toolbar { padding-top: max(8px, env(safe-area-inset-top)); }
.tab-bar { bottom: max(12px, env(safe-area-inset-bottom)); }
```

If glass corners glow or blur bleeds outside rounded corners in Safari, add `overflow: hidden` and `isolation: isolate` to the glass element.

### Firefox

No SVG filters in `backdrop-filter` and `prefers-reduced-transparency` behind a flag. Verify the frosted (non-refraction) rendering path looks complete, and rely on the manual glass toggle for transparency reduction.

### Chromium

Enable the refraction layer (`backdrop-filter: url(#…)`) and test it doesn't tank scrolling FPS on low-end Android hardware. Keep refraction off large surfaces (sheets, full-width bars).

### Mobile (all engines)

- Reduce `--glass-blur` to 8–10px and shrink glass areas on small screens
- Keep touch targets ≥ 44×44px
- Test with the on-screen keyboard open (`interactive-widget=resizes-content` in the viewport meta if needed); `position: fixed` bars and iOS keyboards are a classic conflict

---

## Phase 5: Accessibility and Testing

### Wire up the four media queries

None of this is automatic on the web - see [api-reference.md](api-reference.md#accessibility-apis) for the full CSS:

- `prefers-reduced-transparency: reduce` → near-opaque fills, no blur (Chromium-only; also offer an in-app toggle)
- `prefers-contrast: more` → strong borders, higher-opacity fills
- `prefers-reduced-motion: reduce` → kill morphs, bounces, and shimmer
- `forced-colors: active` → system colors, no backdrop-filter

### Manual testing checklist

1. **Reduced transparency emulation ON** (DevTools → Rendering): glass panels legible, near-opaque
2. **Increased contrast ON**: rims and labels clearly visible
3. **Reduced motion ON**: no morphing, no bounce; state changes still visible
4. **Dark mode**: every glass element over light AND dark content
5. **Contrast measurement**: text over glass meets WCAG AA (4.5:1) over the *worst-case* backdrop - scroll bright content under the bar and re-check; add tint/scrim where it fails
6. **Keyboard**: `:focus-visible` rings visible on glass over busy backgrounds
7. **Screen reader**: groups have `role="group"` + labels; icon buttons have `aria-label`; decorative mirror copies are `aria-hidden`
8. **Zoom 200%** and long text: glass containers grow, nothing clips
9. **Performance**: DevTools Performance panel with 4–6x CPU throttle while scrolling; if filter time is heavy, cut glass count/area

---

## Backward Compatibility

### The @supports ladder

```css
/* 1. Solid fallback: every browser, including no-backdrop-filter */
.glass { background: rgb(245 245 247 / 96%); border: 1px solid rgb(0 0 0 / 10%); }

/* 2. Real glass where supported */
@supports ((backdrop-filter: blur(1px)) or (-webkit-backdrop-filter: blur(1px))) {
  .glass {
    background: linear-gradient(var(--glass-tint), var(--glass-tint)), var(--glass-fill);
    -webkit-backdrop-filter: blur(var(--glass-blur)) saturate(var(--glass-saturate));
    backdrop-filter: blur(var(--glass-blur)) saturate(var(--glass-saturate));
    border: 1px solid var(--glass-rim);
  }
}

/* 3. Refraction where supported (Chromium) */
@supports (backdrop-filter: url(#liquid-lens)) {
  .glass-refract { backdrop-filter: url(#liquid-lens) blur(4px) saturate(var(--glass-saturate)); }
}
```

### JS feature gates

```js
if (document.startViewTransition) { /* morphing path */ } else { /* instant path */ }

const glassOK = CSS.supports('backdrop-filter', 'blur(1px)')
             || CSS.supports('-webkit-backdrop-filter', 'blur(1px)');
document.documentElement.dataset.glass = glassOK ? 'on' : 'off';
```

### No-JS behavior

Everything visual must work from CSS alone: glass renders, sticky bars stick, `<dialog open>` and popovers still function. JS only adds minimize-on-scroll, pointer illumination, and morphing.

### Icon state changes

Swap icon fill states with CSS instead of JS string manipulation, and animate with reduced-motion respected:

```css
.favorite-icon .fill { opacity: 0; transition: opacity 0.2s; }
.favorite[aria-pressed="true"] .fill { opacity: 1; }
```

### Supporting old browsers cleanly

Keep one shared component; the ladder handles the rest:

```html
<button class="glass btn-glass glass-interactive">Save</button>
<!-- Evergreen: frosted glass. Old browser: solid bordered button. Same markup. -->
```
