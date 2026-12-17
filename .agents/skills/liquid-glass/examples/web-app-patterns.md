# Real-World Liquid Glass Patterns: A Complete Web App

Production-quality code patterns for a "Landmarks"-style travel web app built with Liquid Glass - a glass toolbar, full-bleed heroes, a floating badge stack with morphing, a split view with sidebar, an inspector, and a bottom sheet. Plain HTML/CSS/JS; every pattern ports directly to any framework.

## Table of Contents

1. [App Shell Architecture](#app-shell-architecture)
2. [Glass Badge Overlay with Morphing](#glass-badge-overlay-with-morphing)
3. [Background Extension for Hero Images](#background-extension-for-hero-images)
4. [Flexible Header with Parallax Stretch](#flexible-header-with-parallax-stretch)
5. [Glass Toolbar Layout](#glass-toolbar-layout)
6. [Split View with Glass Sidebar](#split-view-with-glass-sidebar)
7. [Design Tokens and Responsive Constants](#design-tokens-and-responsive-constants)
8. [Collection Detail with Editing Mode](#collection-detail-with-editing-mode)
9. [Inspector Panel Pattern](#inspector-panel-pattern)

---

## App Shell Architecture

Semantic landmarks form the skeleton; glass lives only on the navigation layer. One state module drives the UI through data attributes.

```html
<!DOCTYPE html>
<html lang="en" data-glass="on">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover" />
  <meta name="color-scheme" content="light dark" />
  <link rel="stylesheet" href="glass.css" />
</head>
<body>
  <!-- SVG filter definitions (refraction, Chromium enhancement) -->
  <svg width="0" height="0" aria-hidden="true">
    <filter id="liquid-lens" color-interpolation-filters="sRGB">
      <feTurbulence type="fractalNoise" baseFrequency="0.008 0.008" numOctaves="2" seed="7" result="noise"/>
      <feGaussianBlur in="noise" stdDeviation="2" result="soft"/>
      <feDisplacementMap in="SourceGraphic" in2="soft" scale="48" xChannelSelector="R" yChannelSelector="G"/>
    </filter>
  </svg>

  <header class="site-header">…toolbar…</header>

  <div class="app">
    <aside class="sidebar glass-panel">…navigation list…</aside>
    <main id="detail">…routed content…</main>
    <aside class="inspector glass-panel" hidden>…</aside>
  </div>

  <nav class="glass tab-bar" aria-label="Main">…mobile tabs…</nav>
  <div class="badge-stack">…floating glass badges…</div>
  <dialog class="glass sheet" id="infoSheet">…</dialog>

  <script type="module" src="app.js"></script>
</body>
</html>
```

```js
// app.js - one observable state object, DOM updated via render()
const state = {
  path: [],                 // navigation stack
  selectedLandmark: null,
  inspectorOpen: false,
  searchString: '',
  editing: false,
};

function setState(patch, { morph = false } = {}) {
  Object.assign(state, patch);
  if (morph && document.startViewTransition) {
    document.startViewTransition(render);
  } else {
    render();
  }
}
```

Key: window size never needs manual tracking - CSS handles responsive geometry with `svh`/`dvh` units, container queries, and media queries.

---

## Glass Badge Overlay with Morphing

A floating badge stack that expands from a single glass toggle - the most comprehensive glass pattern in the app. One shared surface per badge, morphing coordinated by the View Transition API.

```html
<div class="badge-stack" data-expanded="false">
  <ul class="badge-list" role="list">
    <li class="glass badge" style="view-transition-name: badge-hiker">🥾 Hiker</li>
    <li class="glass badge" style="view-transition-name: badge-peaks">⛰️ 5 Peaks</li>
    <li class="glass badge" style="view-transition-name: badge-coast">🌊 Coastline</li>
  </ul>
  <button class="glass glass-interactive badge-toggle"
          aria-expanded="false" aria-controls="badge-list"
          style="view-transition-name: badge-toggle;">
    <span class="chevron">⌄</span>
    <span class="visually-hidden">Toggle badges</span>
  </button>
</div>
```

```css
.badge-stack {
  position: fixed;
  right: max(16px, env(safe-area-inset-right));
  bottom: max(16px, env(safe-area-inset-bottom));
  display: flex; flex-direction: column; align-items: center; gap: 14px;
  width: 74px;
  z-index: 20;
}
.badge {
  --glass-radius: 24px;             /* rounded-rect glass */
  padding: 12px; width: 100%; text-align: center;
}
.badge-toggle {
  --glass-radius: 999px;
  width: 52px; height: 52px;
}
/* Collapsed: badges removed from layout (required for enter/exit morphs) */
.badge-stack[data-expanded="false"] .badge-list { display: none; }
.badge-stack[data-expanded="true"] .chevron { rotate: 180deg; }
.chevron { transition: rotate 0.3s ease; display: inline-block; }

/* Tune the morph */
::view-transition-group(badge-toggle) {
  animation-duration: 0.4s;
  animation-timing-function: cubic-bezier(0.34, 1.3, 0.64, 1);
}
```

```js
const stack = document.querySelector('.badge-stack');
const toggleBtn = stack.querySelector('.badge-toggle');

toggleBtn.addEventListener('click', () => {
  const expand = () => {
    const expanded = stack.dataset.expanded === 'true';
    stack.dataset.expanded = String(!expanded);
    toggleBtn.setAttribute('aria-expanded', String(!expanded));
  };
  document.startViewTransition ? document.startViewTransition(expand) : expand();
});
```

Why this works:
- Each badge and the toggle have **unique `view-transition-name`s**, so expanding morphs badges out of the toggle's geometry
- `display: none` toggling (not opacity) produces real enter/exit animations
- Badges share the stack's 74px column, mirroring a fixed-width glass cluster
- `prefers-reduced-motion` is honored globally by disabling `::view-transition-*` animations (see [pitfalls-and-solutions.md](../references/pitfalls-and-solutions.md))

---

## Background Extension for Hero Images

Two patterns for extending imagery behind the navigation layer.

### Featured landmark (landing page)

```html
<a class="featured" href="/landmarks/fuji">
  <img class="featured-img" src="/img/fuji.jpg" alt="" />
  <div class="featured-caption">
    <p class="eyebrow">Featured Landmark</p>
    <h2>Mount Fuji</h2>
    <span class="glass btn-glass">Learn More</span>
  </div>
</a>
```

```css
.featured {
  position: relative; display: block;
  height: 55svh;
  overflow: clip;
  color: white; text-decoration: none;
}
.featured-img {
  width: 100%; height: 100%;
  object-fit: cover; display: block;
  /* starts at y=0 - extends behind the fixed glass toolbar */
}
.featured-caption {
  position: absolute; inset-inline: 0; bottom: 0;
  display: grid; justify-items: center; gap: 6px;
  padding: 24px 24px 40px;
  background: linear-gradient(transparent, rgb(0 0 0 / 45%)); /* legibility scrim */
}
```

### Detail view (full bleed + inspector extension)

```html
<section class="landmark-detail">
  <figure class="detail-hero">
    <img src="/img/fuji.jpg" alt="Mount Fuji at dawn" />
  </figure>
  <!-- mirror-and-blur continuation behind the inspector -->
  <div class="extension" aria-hidden="true"><img src="/img/fuji.jpg" alt="" /></div>

  <article class="detail-body">
    <h1>Mount Fuji</h1>
    <p>…description…</p>
  </article>
</section>
```

```css
.detail-hero { height: 50svh; margin: 0; overflow: clip; }
.detail-hero img { width: 100%; height: 100%; object-fit: cover; }

.extension {
  position: absolute; inset-block: 0; right: 0;
  width: var(--inspector-width);
  overflow: hidden; z-index: 0;
  display: none;
}
.extension img {
  position: absolute; left: 0; height: 100%;
  transform: scaleX(-1); transform-origin: left;   /* mirror the shared edge */
  filter: blur(24px) brightness(0.98);
}
[data-inspector="open"] .extension { display: block; }

.detail-body { padding: 14px 52px 40px 26px; }
```

---

## Flexible Header with Parallax Stretch

The hero stretches when over-scrolled at the top and parallaxes as you scroll away. CSS scroll-driven animations where available, small JS fallback elsewhere.

### CSS path (Chrome 115+, Safari 26+)

```css
@supports (animation-timeline: scroll()) {
  .detail-hero img {
    animation: hero-parallax linear both;
    animation-timeline: scroll(root);
    animation-range: 0 55svh;         /* while the hero scrolls out */
  }
  @keyframes hero-parallax {
    to { transform: translateY(28svh) scale(1.06); } /* image lags behind scroll */
  }
}
```

### JS fallback (all browsers) + overscroll stretch

```js
const hero = document.querySelector('.detail-hero img');

function updateHero() {
  const y = window.scrollY;
  if (y < 0) {
    // Overscroll (Safari rubber-band): stretch from the top
    hero.style.transform = `scale(${1 - y / 800})`;
    hero.style.transformOrigin = 'top';
  } else {
    // Parallax: image moves at half scroll speed
    hero.style.transform = `translateY(${y * 0.5}px)`;
  }
}
addEventListener('scroll', () => requestAnimationFrame(updateHero), { passive: true });
```

```css
/* Reduced motion: static hero */
@media (prefers-reduced-motion: reduce) {
  .detail-hero img { animation: none !important; transform: none !important; }
}
```

Usage pattern:
1. Hero `<figure>` clips (`overflow: clip`); the `<img>` inside transforms
2. Only `transform` animates - never height/top (layout) or filters (paint)
3. The fixed glass toolbar floats above throughout

---

## Glass Toolbar Layout

The complete detail-page toolbar: back link leading, share + grouped actions + info trailing, no title (the `h1` lives in content).

```html
<header class="site-header">
  <nav class="toolbar" aria-label="Landmark actions">
    <a class="glass toolbar-item" href="/landmarks">‹ Landmarks</a>

    <div class="toolbar-spacer-flexible"></div>

    <button class="glass toolbar-item" id="shareBtn">Share</button>

    <div class="toolbar-spacer-fixed"></div>

    <div class="glass glass-group" role="group" aria-label="Save actions">
      <button id="favoriteBtn" aria-pressed="false" aria-label="Favorite">♥</button>
      <button popovertarget="collectionsMenu" aria-label="Add to collection">☰</button>
    </div>

    <div class="toolbar-spacer-fixed"></div>

    <button class="glass toolbar-item" id="infoBtn" aria-label="Info"
            style="view-transition-name: info;">i</button>
  </nav>
</header>

<div class="glass menu" id="collectionsMenu" popover>
  <button>Favorites</button>
  <button>Summer Trip</button>
  <button>New Collection…</button>
</div>
```

```css
.site-header {
  position: fixed; inset-inline: 0; top: 0; z-index: 10;
  pointer-events: none;
}
.site-header :is(a, button, .glass-group) { pointer-events: auto; }

.toolbar {
  display: flex; align-items: center; gap: 8px;
  padding: max(8px, env(safe-area-inset-top))
           max(12px, env(safe-area-inset-right))
           8px
           max(12px, env(safe-area-inset-left));
}
.toolbar-spacer-flexible { flex: 1; }
.toolbar-spacer-fixed { width: 16px; }
.toolbar-item { padding: 8px 14px; }

.menu {
  --glass-radius: 16px; --glass-blur: 20px;
  padding: 6px; margin: 0;
  display: none; flex-direction: column; min-width: 200px;
}
.menu:popover-open { display: flex; }
.menu button { background: none; border: none; text-align: start; padding: 10px 14px; border-radius: 10px; }
.menu button:hover { background: rgb(255 255 255 / 12%); }
```

```js
// Share uses the native sheet where available
shareBtn.addEventListener('click', () => {
  if (navigator.share) navigator.share({ title: document.title, url: location.href });
  else navigator.clipboard.writeText(location.href);
});

// Favorite: fill-state swap, no icon string juggling
favoriteBtn.addEventListener('click', () => {
  const on = favoriteBtn.getAttribute('aria-pressed') === 'true';
  favoriteBtn.setAttribute('aria-pressed', String(!on));
});
```

---

## Split View with Glass Sidebar

The root layout: persistent glass sidebar on wide screens, single column + tab bar on phones. Deep navigation happens inside the detail pane.

```html
<div class="app">
  <aside class="sidebar glass-panel" aria-label="Sections">
    <ul role="list">
      <li><a href="/landmarks" aria-current="page">🏔 Landmarks</a></li>
      <li><a href="/collections">🗂 Collections</a></li>
      <li><a href="/badges">🏅 Badges</a></li>
    </ul>
    <input class="glass search" type="search" placeholder="Search" aria-label="Search landmarks" />
  </aside>

  <main id="detail"><!-- routed page content --></main>
</div>
```

```css
.app { min-height: 100svh; }

.glass-panel {
  /* Panel-scale glass: bigger radius + blur than pills */
  --glass-radius: 20px; --glass-blur: 20px;
}

.sidebar { display: none; }

@media (min-width: 1024px) {
  .app { display: grid; grid-template-columns: 280px 1fr; gap: 16px; padding: 16px; }
  .sidebar {
    display: flex; flex-direction: column; gap: 8px;
    position: sticky; top: 16px;
    height: calc(100svh - 32px);
    padding: 12px;
  }
  .tab-bar { display: none; }   /* sidebar replaces the mobile tab bar */
}

.sidebar ul { display: grid; gap: 4px; margin: 0; padding: 0; }
.sidebar a {
  display: block; padding: 10px 14px; border-radius: 12px;
  text-decoration: none; color: inherit;
}
.sidebar a:hover { background: rgb(255 255 255 / 10%); }
.sidebar a[aria-current="page"] { background: rgb(255 255 255 / 18%); }

.search { margin-top: auto; padding: 10px 14px; font: inherit; color: inherit; }
```

Notes:
- The sidebar is ONE glass surface; links use translucent fills for hover/selected states (never nested glass)
- For the sidebar to read as glass, detail content (heroes, colors) must extend under the app padding - keep the page background image-rich or add the mirror extension behind the sidebar
- SPA routing: wrap detail swaps in `startViewTransition` for free page morphs

---

## Design Tokens and Responsive Constants

Centralized constants as custom properties, adjusted with media queries:

```css
:root {
  /* Glass material */
  --glass-blur: 12px;
  --glass-saturate: 180%;
  --glass-fill: rgb(255 255 255 / 10%);
  --glass-rim: rgb(255 255 255 / 25%);
  --glass-highlight: rgb(255 255 255 / 40%);
  --glass-shadow: rgb(0 0 0 / 15%);
  --glass-radius: 999px;
  --glass-tint: transparent;

  /* Badge overlay */
  --badge-spacing: 14px;
  --badge-corner-radius: 24px;
  --badge-size: 52px;
  --badge-frame-width: 74px;

  /* Layout */
  --grid-item-min: 160px;         /* phone */
  --inspector-width: 320px;
  --accent: #0a84ff;
}

/* Tablet and up */
@media (min-width: 768px) { :root { --grid-item-min: 220px; } }
/* Desktop */
@media (min-width: 1024px) { :root { --grid-item-min: 240px; } }
/* Mobile perf: lighter blur */
@media (max-width: 600px) { :root { --glass-blur: 9px; } }

@media (prefers-color-scheme: dark) {
  :root {
    --glass-fill: rgb(40 40 46 / 25%);
    --glass-rim: rgb(255 255 255 / 15%);
    --glass-highlight: rgb(255 255 255 / 20%);
    --glass-shadow: rgb(0 0 0 / 40%);
  }
}
```

```css
/* Responsive grid consumes the token */
.collection-grid {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(var(--grid-item-min), 1fr));
  gap: 16px;
}
```

---

## Collection Detail with Editing Mode

Editing toggles a distinct content background (content, so no glass) and swaps the toolbar button with an animated transition.

```html
<section class="collection" data-editing="false">
  <header class="collection-toolbar">
    <div class="toolbar-spacer-flexible"></div>
    <button class="glass toolbar-item" id="editBtn"
            style="view-transition-name: edit-btn;">Edit</button>
  </header>
  <div class="collection-grid">…items…</div>
</section>
```

```css
.collection { transition: background-color 0.3s ease; }
.collection[data-editing="true"] {
  background: light-dark(#e5e5ea, #2c2c2e);  /* editing surface = content bg, NOT glass */
}
.collection[data-editing="true"] .collection-grid { --grid-item-min: 140px; }

/* Wiggle affordance on editable items, reduced-motion aware */
.collection[data-editing="true"] .item { animation: wiggle 0.3s ease-in-out infinite alternate; }
@keyframes wiggle { from { rotate: -0.6deg; } to { rotate: 0.6deg; } }
@media (prefers-reduced-motion: reduce) {
  .collection[data-editing="true"] .item { animation: none; outline: 2px dashed var(--accent); }
}
```

```js
editBtn.addEventListener('click', () => {
  const flip = () => {
    const editing = section.dataset.editing === 'true';
    section.dataset.editing = String(!editing);
    editBtn.textContent = editing ? 'Edit' : '✓';   /* text→check morphs via view-transition-name */
  };
  document.startViewTransition ? document.startViewTransition(flip) : flip();
});
```

---

## Inspector Panel Pattern

Supplementary detail alongside the main view: a glass side panel on desktop, the same content as a bottom sheet on phones. One source of truth, two presentations.

```html
<!-- Desktop: side panel -->
<aside class="inspector glass-panel" id="inspector" hidden aria-label="Landmark details">
  <header class="inspector-header">
    <h2>Details</h2>
    <button class="glass glass-circle" id="closeInspector" aria-label="Dismiss">✕</button>
  </header>
  <div class="inspector-body">
    <div class="map">…embedded map…</div>
    <dl>…elevation, activities…</dl>
  </div>
</aside>

<!-- Phone: identical body inside the sheet -->
<dialog class="glass sheet" id="inspectorSheet" aria-label="Landmark details"></dialog>
```

```css
.inspector {
  position: fixed; top: 72px; bottom: 16px;
  right: max(16px, env(safe-area-inset-right));
  width: var(--inspector-width);
  padding: 16px; overflow-y: auto;
  z-index: 15;
}
.inspector-header { display: flex; align-items: center; justify-content: space-between; }

.sheet { max-height: 50dvh; }
.sheet[data-detent="large"] { max-height: 92dvh; }
```

```js
const isPhone = matchMedia('(max-width: 600px)');

function openInspector() {
  if (isPhone.matches) {
    inspectorSheet.replaceChildren(...inspectorTemplate.content.cloneNode(true).children);
    inspectorSheet.showModal();
  } else {
    inspector.hidden = false;
    document.documentElement.dataset.inspector = 'open';  /* reveals the .extension mirror */
  }
}

infoBtn.addEventListener('click', () => {
  const open = () => openInspector();
  document.startViewTransition ? document.startViewTransition(open) : open();
});
closeInspector.addEventListener('click', () => {
  inspector.hidden = true;
  document.documentElement.dataset.inspector = 'closed';
});
```

Notes:
- The inspector is one glass panel; the map and lists inside are content (no nested glass)
- The background-extension mirror (`.extension`) activates with the inspector so imagery appears to continue behind it
- On phones the `<dialog>` sheet supplies focus management and `Esc`/backdrop dismissal for free
