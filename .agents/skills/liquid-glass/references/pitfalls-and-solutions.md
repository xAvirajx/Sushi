# Liquid Glass on the Web: Common Pitfalls and Solutions

Known issues, workarounds, and best practices when building Liquid Glass with CSS, HTML, and JavaScript.

## Table of Contents

1. [Visual Issues](#visual-issues)
2. [Animation Issues](#animation-issues)
3. [Performance Issues](#performance-issues)
4. [Interaction Issues](#interaction-issues)
5. [Layout and Stacking Issues](#layout-and-stacking-issues)
6. [Migration Issues](#migration-issues)

---

## Visual Issues

### Glass has no visible effect

**Problem:** The element has `backdrop-filter` but looks like a plain translucent box.

**Causes and fixes, in order of likelihood:**

1. **Nothing behind it to sample.** Glass over a flat white page is invisible. Content must extend behind the element (full-bleed hero, scrolling content under a fixed bar).
2. **Opaque background on the element.** The fill must be semi-transparent.
3. **An ancestor is a backdrop root.** Any ancestor with `filter`, `opacity < 1`, `mask`, `clip-path`, `mix-blend-mode`, another `backdrop-filter`, or `will-change` naming those limits sampling to that ancestor's subtree. Find it with DevTools and remove the property or restructure.
4. **Safari without the `-webkit-` prefix.** Ship both declarations.

### Nearby glass elements look inconsistent

**Problem:** Adjacent glass controls show different brightness/blur; overlapping ones double-blur.

**Cause:** Each `backdrop-filter` element snapshots its own backdrop independently - and one glass element's rendered output becomes part of another's backdrop when they overlap.

**Solution:** One shared surface per cluster; children transparent:

```html
<!-- BAD - inconsistent, three snapshots -->
<button class="glass">A</button>
<button class="glass">B</button>

<!-- GOOD - one snapshot, uniform material -->
<div class="glass glass-group">
  <button>A</button>
  <button>B</button>
</div>
```

### Text illegibility over glass

**Problem:** Text is unreadable when bright/busy content scrolls behind the glass.

**Solutions (combine as needed):**

```css
/* 1. Raise fill opacity or add a tint */
.toolbar-item { --glass-fill: rgb(255 255 255 / 18%); }

/* 2. Gradient scrim behind overlay text on heroes */
.hero-caption {
  background: linear-gradient(transparent, rgb(0 0 0 / 50%));
  color: white;
}

/* 3. Subtle text shadow as a last layer of defense */
.glass { text-shadow: 0 1px 2px rgb(0 0 0 / 25%); }
```

Always test against the worst-case backdrop (scroll bright content underneath), not the average case.

### Blur bleeds past rounded corners (Safari)

**Problem:** Frosting or glow extends outside the `border-radius`.

**Solution:**

```css
.glass { overflow: hidden; isolation: isolate; }
/* stubborn cases (usually animated glass): */
.glass { transform: translateZ(0); }
```

### Sheet/dialog looks opaque instead of glassy

**Problem:** A glass `<dialog>` renders as a solid panel.

**Causes:** UA default `dialog { background-color: Canvas }` not overridden, or the `::backdrop` dim is so dark there's nothing to sample.

```css
dialog.sheet { background: var(--glass-fill); }        /* override UA default */
dialog.sheet::backdrop { background: rgb(0 0 0 / 15%); } /* keep the dim light */
```

### Gooey filters and backdrop roots

**Problem:** Applying an SVG "gooey" filter (`filter: url(#goo)`) to a container to make nearby glass blobs merge kills the children's `backdrop-filter` - they stop sampling the page.

**Cause:** `filter` on the container makes it a backdrop root; descendants can only sample within it.

**Solution:** Pick one per subtree - gooey merging on a *decorative* shape layer without backdrop sampling, or real glass without gooey. For merge-style morphs on real glass, use View Transitions between "separate" and "merged onto one surface" states instead.

---

## Animation Issues

### Animating the blur is janky

**Problem:** Transitioning `backdrop-filter: blur(0) → blur(12px)` stutters, especially on mobile.

**Cause:** Every frame re-filters the backdrop at a new radius; it cannot be done cheaply.

**Solution:** Keep the filter constant and animate cheap properties - fade the glass element in with `opacity`, or reveal it with `transform`/`clip-path`:

```css
/* BAD */
.panel { transition: backdrop-filter 0.3s; }

/* GOOD - constant blur, animated opacity */
.panel { opacity: 0; transition: opacity 0.3s; }
.panel.visible { opacity: 1; }
```

Caveat: while `opacity < 1`, the panel itself is a backdrop root for its children - fine as long as the children aren't also glass.

### Morphing doesn't animate

**Problem:** Elements with `view-transition-name` snap instead of morphing.

**Checklist:**
1. Is the DOM change inside the `startViewTransition()` callback?
2. Is every `view-transition-name` unique in the page at that moment? (Duplicates abort the transition - check the console)
3. Is the browser supported (Chrome 111+, Safari 18+, Firefox 144+) and is `prefers-reduced-motion` off?
4. Are you toggling `display`/DOM presence rather than just `opacity`? Opacity-only changes morph nothing.

```js
// BAD - change happens outside the transition
badge.classList.toggle('expanded');
document.startViewTransition(() => {});

// GOOD
document.startViewTransition(() => badge.classList.toggle('expanded'));
```

### View transition freezes interaction or flickers other content

**Problem:** During a morph the whole page ignores clicks, or unrelated regions cross-fade.

**Cause:** The API snapshots the entire page into `::view-transition` pseudo-elements; the root cross-fades by default and sits above the page.

**Solutions:**

```css
/* Don't animate the root - only named elements */
::view-transition-old(root), ::view-transition-new(root) { animation: none; }
/* Let clicks through during the transition */
::view-transition { pointer-events: none; }
```

Keep transitions short (≤ 450ms).

### Rotating glass distorts the material

**Problem:** `transform: rotate()` on a glass element makes the sampled backdrop swim oddly during animation (the filter region rotates with the element).

**Solution:** Rotate the *content*, not the glass surface:

```html
<div class="glass glass-circle">
  <span class="spinner">↻</span>   <!-- rotate this -->
</div>
```

```css
.spinner { display: inline-block; animation: spin 1s linear infinite; }
```

### Dialog/popover entry animation doesn't run

**Problem:** The sheet just appears despite a transition.

**Cause:** Transitions don't run from `display: none` without discrete-transition support.

**Solution:** Use `@starting-style` + `transition-behavior: allow-discrete` (Chrome 117+, Safari 17.5+, Firefox 129+); older browsers show it instantly - acceptable degradation. For guaranteed animation everywhere, animate with the Web Animations API after `showModal()`.

---

## Performance Issues

### Many glass elements cause frame drops

**Problem:** Scrolling stutters with multiple glass controls on screen.

**Cause:** Each `backdrop-filter` element forces its own backdrop snapshot + filter pass, every frame the backdrop changes (i.e., during all scrolling).

**Solution:** Consolidate onto shared surfaces:

```html
<!-- BAD - 5 separate filter passes -->
<button class="glass">1</button> … <button class="glass">5</button>

<!-- GOOD - 1 filter pass -->
<div class="glass glass-group">
  <button>1</button> … <button>5</button>
</div>
```

Budget: ≤ 3–4 independent glass surfaces visible at once; fewer on mobile.

### Glass on list items

**Problem:** A long scrolling list with glass rows causes memory pressure and jank.

**Solution:** Content never gets glass. Apply glass only to overlays floating above the scroller:

```html
<!-- BAD -->
<ul>{items.map(i => `<li class="glass">…</li>`)}</ul>

<!-- GOOD -->
<ul>{items.map(i => `<li>…</li>`)}</ul>
<button class="glass glass-circle glass-interactive fab">+</button>
```

### Full-viewport glass surfaces

**Problem:** A page-wide glass overlay (e.g., a mega-menu) drops frames while anything animates behind it.

**Solution:** Limit the glass to the panel actually needed; dim the rest with a plain translucent scrim (`background: rgb(0 0 0 / 15%)`, no filter). Reduce blur radius on large panels - visually, 10px on a big surface reads like 20px on a pill.

### will-change abuse

**Problem:** `will-change: backdrop-filter` everywhere "for performance" increases memory and can *disable* sampling of ancestors' content (it makes the element a backdrop root candidate for descendants).

**Solution:** Don't pre-optimize. Add `will-change: transform` only on elements that actually animate transform, and never `will-change` filter properties on glass containers with glass descendants.

---

## Interaction Issues

### Clicks only register on the label, not the whole pill

**Problem:** The glass area around the text/icon isn't clickable.

**Cause:** Padding is on an inner element (or the glass is a sibling overlay), so the `<button>`'s hit box is only the content.

**Solution:** Make the interactive element itself the glass surface and put padding on it:

```html
<!-- BAD -->
<button><span class="glass" style="padding: 10px 20px">Action</span></button>

<!-- GOOD -->
<button class="glass btn-glass">Action</button>
```

If a decorative pseudo-element overlays the surface, add `pointer-events: none` to it.

### Toolbar region blocks the hero behind it

**Problem:** A full-width fixed header intercepts clicks on content visible "through" its empty regions.

**Solution:** Pass events through the bar, catch them only on controls:

```css
.site-header { pointer-events: none; }
.site-header :is(a, button, .glass-group) { pointer-events: auto; }
```

### Interactive feedback not firing on iOS

**Problem:** `:active` scale never shows on iPhone.

**Solution:** Register a (passive, empty) `touchstart` listener once on `document`; iOS then applies `:active` normally. Keep press feedback on `:active`, not `:hover`, and gate hover-only effects behind `@media (hover: hover)`.

### Focus ring invisible on glass

**Problem:** Keyboard users can't see which glass control has focus over busy imagery.

**Solution:**

```css
.glass:focus-visible, .glass :focus-visible {
  outline: 2px solid var(--accent, #0a84ff);
  outline-offset: 2px;
}
```

Never remove outlines on glass controls.

---

## Layout and Stacking Issues

### position: fixed child jumps inside a glass ancestor

**Problem:** A `position: fixed` element inside a glass container positions relative to the container, not the viewport.

**Cause:** `backdrop-filter` (like `filter` and `transform`) turns the element into a containing block for fixed/absolute descendants.

**Solution:** Never nest fixed-position UI inside glass surfaces. Portal it out (append to `<body>`), or use `<dialog>`/popover which render in the top layer and escape containing blocks entirely.

### Unexpected z-index behavior

**Problem:** A glass bar suddenly traps its children's z-index or sits above/below things unexpectedly.

**Cause:** `backdrop-filter` creates a stacking context; children can't escape it, and the whole surface stacks as one unit.

**Solution:** Treat every glass element as `z-index: isolated`. Layer glass surfaces deliberately (`header: 10`, `tab bar: 10`, `sheet top layer`), and portal anything that must stack independently.

### Glass inside glass shows no page background

**Problem:** A glass control inside a glass panel samples only the panel, appearing flat.

**Cause:** The outer `backdrop-filter` makes the panel a backdrop root - by design, glass can't sample through other glass.

**Solution:** Don't nest glass. Inside a glass panel, style controls with translucent fills (`background: rgb(255 255 255 / 12%)`) - they'll read as glass-on-glass without a second filter.

### Sticky glass header shows a hard edge mid-page

**Problem:** `position: sticky` header's glass only covers content within its scroll parent, or clips oddly.

**Cause:** `overflow: hidden/auto` on an intermediate wrapper changes the scroll container, and clipping ancestors limit the visible filter region.

**Solution:** Keep the sticky glass bar a direct child of the page scroller (usually `<body>`); avoid `overflow` wrappers around it, or switch to `position: fixed` plus a spacer.

### The extension mirror misaligns

**Problem:** The mirror-and-blur background extension doesn't line up with the real image edge.

**Solution:** Use the exact same image URL (cached once), align with `position: absolute; left: 0` inside the clipped extension box, mirror around the shared edge (`transform: scaleX(-1); transform-origin: left`), and recompute on container resize (aspect-ratio changes with `object-fit: cover` crops). A `ResizeObserver` re-syncing `--inspector-width` covers responsive layouts.

---

## Migration Issues

### Leftover opaque backgrounds override glass

**Problem:** Glass classes applied but the old `background: #fff` on the same element (or a more specific selector) wins.

**Solution:** Audit with DevTools "computed" panel; remove legacy declarations rather than fighting specificity with `!important`. Watch for CSS-in-JS styles and utility classes (`bg-white`) that reapply opacity.

### Page-level fades break all glass

**Problem:** After adding a route-transition wrapper (`opacity` animation on the page shell), every glass element stops sampling.

**Cause:** During the animation `opacity < 1` makes the shell a backdrop root; some frameworks leave `opacity: 0.999` or `will-change: opacity` permanently.

**Solution:** Remove lingering `opacity`/`will-change` after transitions complete (`animation-fill-mode` hygiene), or move route fades to an overlay scrim instead of the shell.

### Glass looks wrong after adding `contain` or `content-visibility`

**Problem:** Performance containment (`contain: paint`, `content-visibility: auto`) on layout sections clips or blanks glass sampling.

**Solution:** Keep containment on *content* sections, never on ancestors of the navigation layer. If the glass bar and contained content share an ancestor, that's fine - the bar must just not be *inside* the contained subtree.

### SVG refraction renders in dev, breaks in prod

**Problem:** `backdrop-filter: url(#liquid-lens)` works locally, dies deployed.

**Causes and fixes:**
1. The `<svg><filter>` element was tree-shaken or moved - it must exist in the same document as the styled element
2. Cross-file references (`url(sprite.svg#lens)`) are flakier than same-document `url(#lens)` - inline the filter
3. The SVG was hidden with `display: none`, which disables its filters in some engines - hide with `width="0" height="0"` and absolute positioning instead

### Framework hydration breaks morphing

**Problem:** View transitions fire before a JS framework re-renders, so old/new snapshots are identical (or mismatched).

**Solution:** Wrap the *state change that triggers re-render* in `startViewTransition` and await the framework's flush inside the callback (e.g., React `flushSync`, Vue `nextTick`):

```js
document.startViewTransition(() => {
  flushSync(() => setExpanded(v => !v));
});
```

### Reduced transparency ignored on Safari/Firefox

**Problem:** `prefers-reduced-transparency` styles never apply for these users.

**Cause:** The media feature is Chromium-only today.

**Solution:** Ship the in-app toggle (`data-glass="off"` on `<html>`) alongside the media query, and persist it (localStorage). Treat the media query as enhancement, not the accessibility solution.
