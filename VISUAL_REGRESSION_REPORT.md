# VISUAL REGRESSION REPORT — v19.0.0-beta.1

Method and output of the beta.1 visual sweep. No pixel-diff tool was used; this is a
geometry + rendering sweep with screenshots for human review, and it says so.

## 1. Harness

`tools/visual-matrix.mjs` (Playwright 1.65, production bundle on 8789, real signed-in session,
real owner bootstrap for admin). For every capture it records:

- document horizontal overflow (`scrollWidth − clientWidth`) — any value > 0 fails;
- text clipping: leaf text nodes whose `scrollWidth` exceeds `clientWidth` without ellipsis;
- unreadable text: any rendered text node under 10px.

Screenshots: `qa/beta1/matrix/<screen>-<w>x<h>-<lang>-<theme>.png` (gitignored). The JSON
summary is written next to them.

## 2. Coverage

| Surface set | Viewports | Themes | Languages | Captures |
|---|---|---|---|---|
| Shell: dashboard, users, tasks, chats, settings, apps | 1920×1080, 1440×900, 1280×800, 768×1024, 390×844 | light, dark | English (the template has no Arabic strings) | 60 |
| RFQ register + overview | same five | light, dark | Arabic + English | 40 |
| Seven owner screens | same five | light, dark | Arabic | 70 |
| **Total** | | | | **170** |

## 3. Result

**170 captures, 0 findings** — no document overflow, no clipped text, no sub-10px text, no
page errors. Two earlier runs produced findings that were fixed rather than waived:

- the sticky shell header sat 8px outside the viewport at 390px (`w-[inherit]` plus margins)
  → `width: calc(100% - 16px)`;
- admin rows and nowrap cells pushed the owner screens 10–165px wide at 390px → `min-width: 0`
  on the console's flex/grid children and wrapping table cells;
- the RFQ footer rendered at 9px at 390px → 10px.

## 4. Limits

- No pixel-diff against alpha.3: the toolchain here has no image-comparison library, and
  installing one was out of scope for this phase. The alpha.3 reference captures remain in
  `qa/redesign/`; beta.1 captures are listed above.
- Screenshots were not all reviewed by eye: the image-analysis tool timed out repeatedly in
  this environment. The measured geometry above is the machine-checkable part; a human pass
  over the 170 files is still worthwhile before a stable release.
- Charts (recharts) and the embedded editor are covered by the measurement pass only where
  they render text; visual chart rendering is not diffed.
