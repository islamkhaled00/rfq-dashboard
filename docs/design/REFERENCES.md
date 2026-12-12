# Design references

These are the approved visual references for the RFQ Desk interface. They are recorded here so
the provenance of the design language is auditable; they are **not** redistributed.

## Line Studio — neumorphic reference

- File: `E:/ux/ui/Neumorphism.html` (outside this repository, owner's machine)
- Title: «Line — فن، أدوات، خطوط، وورش»
- What was taken: the single-surface palette, the two opposing shadow recipes, the radii scale
  (46/30/20/12), the Krona One display face and the one hot accent.
- Licence: not stated by the owner; the file is referenced, not copied. The values extracted
  from it are recorded in `DESIGN_SYSTEM.md` (§1–§3). No Line Studio asset ships in this repo.

## Uiverse — animated login card

- URL: https://uiverse.io/AmIt-DasIT/stale-snail-53
- Author: AmIt-DasIT (AmitDas)
- Licence: **MIT**
- What was taken: the dark inset card, the `rotateY` flip and the input/button shadow recipe.
- Adaptation: `src/components/neumorphic/neumorphic-login-form.{tsx,css}` carries the MIT
  credit in both file headers; the checkbox flip became React state; selectors are scoped
  under `.nm-login`.

## Typography

- **IBM Plex Sans Arabic** — SIL OFL 1.1 (body).
- **Krona One** — SIL OFL 1.1 (display numerals and section titles).
- **Amiri** — SIL OFL 1.1 (Arabic PDF export, embedded font).

## Original Section 11 specification

Not present in this repository. See `SECTION11_COMPLIANCE_MATRIX.md` §1 for what that means and
what the owner needs to supply.
