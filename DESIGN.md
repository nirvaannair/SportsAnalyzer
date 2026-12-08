---
name: SportsAnalyzer
description: A private, always-dark analytics desk for football value betting on Stake.
colors:
  ground: "#0b0b0d"
  panel: "#121215"
  hairline: "#222228"
  rail: "#34343c"
  muted-ink: "#55555f"
  quiet-ink: "#8a8a95"
  secondary-ink: "#a6a6b0"
  soft-ink: "#c8c8cf"
  primary-ink: "#ececf0"
  bright-ink: "#f6f6f8"
  accent: "#7c83ff"
  accent-strong: "#959bff"
  accent-soft: "rgb(124 131 255 / 0.14)"
  accent-ink: "#0b0b0d"
  win: "oklch(76.5% 0.177 163.223)"
  loss: "oklch(71.2% 0.194 13.428)"
  error: "oklch(64.5% 0.246 16.439)"
  caution: "oklch(82.8% 0.189 84.429)"
typography:
  headline:
    fontFamily: "Inter, ui-sans-serif, system-ui, -apple-system, Segoe UI, sans-serif"
    fontSize: "22px"
    fontWeight: 600
    lineHeight: 1.25
    letterSpacing: "-0.015em"
  figure:
    fontFamily: "Inter, ui-sans-serif, system-ui, -apple-system, Segoe UI, sans-serif"
    fontSize: "22px"
    fontWeight: 600
    lineHeight: 1.25
    letterSpacing: "-0.02em"
    fontFeature: "\"tnum\""
  title:
    fontFamily: "Inter, ui-sans-serif, system-ui, -apple-system, Segoe UI, sans-serif"
    fontSize: "14px"
    fontWeight: 600
    lineHeight: 1.43
  body:
    fontFamily: "Inter, ui-sans-serif, system-ui, -apple-system, Segoe UI, sans-serif"
    fontSize: "14px"
    fontWeight: 400
    lineHeight: 1.43
  body-small:
    fontFamily: "Inter, ui-sans-serif, system-ui, -apple-system, Segoe UI, sans-serif"
    fontSize: "13px"
    fontWeight: 400
    lineHeight: 1.625
  label:
    fontFamily: "Inter, ui-sans-serif, system-ui, -apple-system, Segoe UI, sans-serif"
    fontSize: "12px"
    fontWeight: 500
    lineHeight: 1.33
  micro:
    fontFamily: "Inter, ui-sans-serif, system-ui, -apple-system, Segoe UI, sans-serif"
    fontSize: "11px"
    fontWeight: 500
    lineHeight: 1.33
rounded:
  md: "6px"
  lg: "8px"
  2xl: "10px"
  full: "9999px"
spacing:
  hairline: "1px"
  xs: "4px"
  sm: "8px"
  md: "12px"
  lg: "20px"
  xl: "24px"
  page-x: "40px"
  sidebar: "232px"
components:
  button-primary:
    backgroundColor: "{colors.accent}"
    textColor: "{colors.accent-ink}"
    typography: "{typography.body}"
    rounded: "{rounded.md}"
    padding: "6px 12px"
  button-primary-hover:
    backgroundColor: "{colors.accent-strong}"
  button-secondary:
    backgroundColor: "transparent"
    textColor: "{colors.soft-ink}"
    typography: "{typography.body-small}"
    rounded: "{rounded.md}"
    padding: "6px 10px"
  button-secondary-pressed:
    backgroundColor: "{colors.accent-soft}"
    textColor: "{colors.bright-ink}"
  card:
    backgroundColor: "{colors.panel}"
    rounded: "{rounded.lg}"
  card-header:
    textColor: "{colors.primary-ink}"
    typography: "{typography.title}"
    padding: "12px 20px"
    height: "48px"
  stat-cell:
    backgroundColor: "{colors.panel}"
    textColor: "{colors.bright-ink}"
    typography: "{typography.figure}"
    padding: "16px 20px"
  nav-item:
    textColor: "{colors.secondary-ink}"
    rounded: "{rounded.md}"
    padding: "5px 8px"
  nav-item-active:
    backgroundColor: "{colors.hairline}"
    textColor: "{colors.bright-ink}"
  badge-neutral:
    backgroundColor: "{colors.hairline}"
    textColor: "{colors.soft-ink}"
    typography: "{typography.label}"
    rounded: "{rounded.md}"
    padding: "2px 8px"
  switch-on:
    backgroundColor: "{colors.accent}"
    rounded: "{rounded.full}"
    height: "20px"
    width: "36px"
  switch-off:
    backgroundColor: "{colors.rail}"
  input:
    backgroundColor: "{colors.panel}"
    textColor: "{colors.primary-ink}"
    typography: "{typography.body}"
    rounded: "{rounded.md}"
    padding: "4px 8px"
---

# Design System: SportsAnalyzer

## Overview

**Creative North Star: "The Evening Ledger"**

SportsAnalyzer is a private trading desk read by one person in a dim room. It holds the category standard of a first-class dark analytics product, at the level of Stripe Dashboard and FotMob / Sofascore. Money, chances and states read first, with statement-level precision. Everything else steps back. The ground is a neutral near-black. Panels sit one step up and are separated by hairlines, never by shadows. A single indigo accent marks what you can act on or where you are. Green, red and amber carry meaning, and nothing else is allowed to borrow them.

The layout is dense, with no ornament. A 232 px sidebar holds three sections and a system footer. Each page starts with a ruled header and, where headline figures exist, a joined strip of figures, followed by working tables and panels. The plain-English guide stays on every page behind a quiet toggle in the header. It opens as a right-hand rail on wide screens and as an inline panel elsewhere, and it stays open across pages once opened.

The system rejects the older template it replaced, where every block was a same-size rounded card with emerald highlights and every headline figure got its own hero tile.

**Key Characteristics:**
- Always dark (`html.dark`, `color-scheme: dark`). There is no light theme.
- One neutral grey scale draws the whole app. One indigo accent, rationed.
- Green, red and amber are semantic only: win or value, loss or error, waiting or caution.
- Flat panels joined by 1 px hairlines. Shadows belong only to floating layers.
- Inter, self-hosted. Tabular figures are scoped to places where numbers are compared.
- Motion means a state change (150 ms ease-out), with one exception: the step-by-step replay.

## Colors

The palette is a cool, faintly violet neutral scale with one indigo accent and three semantic signal hues.

### Primary
- **Signal Indigo** (accent): the active nav icon, selected items, focus rings, the caret, primary buttons and switches that are on. It never marks a value judgement.
- **Lifted Indigo** (accent-strong): the hover state of a primary button.
- **Indigo Wash** (accent-soft): the fill behind a selected tab, slip or step, the pressed guide toggle and text selection. It pairs with a 40 to 60 percent accent border.
- **Ground Ink** (accent-ink): text and icons placed on an indigo fill.

### Tertiary (semantic signals)
- **Win Green** (win, Tailwind emerald-400): positive rupees, value edges, healthy status dots and positive verdicts. Badge fills use it at 10 percent with a 20 percent inset ring and emerald-300 text.
- **Loss Rose** (loss, rose-400): negative rupees, printed with a true minus sign.
- **Error Rose** (error, rose-500): offline or failed status dots, the "needs work" marker, and bad badges at 10 percent fill.
- **Caution Amber** (caution, amber-400): waiting, caution, the identity-review count, real-money execution ON, and the Approve and Auto strategy modes. Fills are 10 percent with a 25 to 30 percent border or ring and amber-300 text.

### Neutral
The zinc scale is re-tuned in `@theme`. These values replace Tailwind's defaults.
- **Ground** (zinc-950): the page and sidebar background.
- **Panel** (zinc-900): cards, stat cells, inputs and the inline guide panel.
- **Hairline** (zinc-800): every border and divider, the gaps between stat cells, the neutral badge fill and the active nav fill (at 80 percent).
- **Rail** (zinc-700): switch tracks when off, scrollbar thumbs and hover borders.
- **Muted Ink** (zinc-600): the off status dot and the faintest metadata.
- **Quiet Ink** (zinc-500): table headers, nav section labels, stat hints and empty-state icons.
- **Secondary Ink** (zinc-400): descriptions, card asides and idle nav items.
- **Soft Ink** (zinc-300): neutral badge text and idle button text.
- **Primary Ink** (zinc-100): body text and card titles.
- **Bright Ink** (zinc-50): page titles, headline figures and the active nav item.

### Named Rules
**The Rationed Indigo Rule.** Indigo means "you are here", "this is selected" or "press this". If it marks a result, a status or a number's sign, it is wrong.

**The Semantic Triad Rule.** Green, red and amber mean win/value, loss/error and waiting/caution, and nothing else. Decorative use of these hues is banned, because the owner reads them as money signals.

## Typography

**Display Font:** none. The system has no display face.
**Body Font:** Inter (with ui-sans-serif, system-ui, -apple-system, Segoe UI), self-hosted as two variable woff2 subsets (latin, latin-ext for ₹).
**Label/Mono Font:** JetBrains Mono (with ui-monospace, Cascadia Code, Consolas) for log lines and code only.

**Character:** A single neo-grotesque carries everything. Hierarchy comes from weight, tight negative tracking at 22 px, and the ink ladder, not from a second family.

### Hierarchy
- **Headline** (600, 22px, 1.25, -0.015em): the page title in the page header. There is one per page.
- **Figure** (600, 22px, 1.25, -0.02em, tabular): headline values in a stat strip.
- **Title** (600, 14px): card headers and guide panel titles.
- **Body** (400, 14px, 20px line): table cells (`text-sm` tables), descriptions (max 70ch) and form controls.
- **Body small** (400, 13px, relaxed): stat labels, guide copy and the guide toggle. Sidebar nav sits at 13.5px.
- **Label** (500 for table headers, otherwise 400, 12px): table headers, badges, card asides, stat hints and nav section labels. Headers use sentence case, not uppercase.
- **Micro** (500, 11px): verdict badges, counts and secondary lines inside dense lists.

### Named Rules
**The Scoped Tabular Rule.** Tabular figures apply to right-aligned cells (`.text-right`, `td.text-center`) and to anything with `.tabular` (stat figures, signed rupees, counts). They are deliberately not global, because Inter's tabular setting widens hyphens in running text.

**The Statement Sign Rule.** Signed money prints the way a bank statement does: "+₹1.10" or "−₹15.94". It uses a true minus (U+2212), Indian digit grouping, and green or red ink.

## Layout

The shell is a fixed 232 px sidebar (sticky, full height, right hairline) beside a main column with 40 px horizontal padding and 28 px top padding, capped at 1280 px (`max-w-7xl`). At 2xl widths a 320 px guide rail sits beside the content with a 32 px gap. It is sticky and only appears while the guide is open. The target is laptop widths, 1280 to 1920 px.

Each page follows the same order: a page header (title, a description up to 70ch, actions and the guide toggle, ruled off with a hairline and 20 px of padding), then a 24 px gap, then content. Headline figures come first as a joined strip of 2 to 4 columns (or 5 when the strip sits inside a card). Working areas split two-thirds / one-third. Inside cards the rhythm is 20 px horizontal padding, 12 px header rows (minimum 48 px tall), and table cells at 10 px vertical by 12 to 20 px horizontal. Rows are separated by hairlines and lift faintly on hover (white at 2.5 percent).

### Named Rules
**The Joined Strip Rule.** Headline figures are cells in one strip: a `gap-px` grid over the hairline colour, so the 1 px gaps read as dividers inside a single rounded frame. They are never separate cards or hero tiles.

## Elevation & Depth

Depth is tonal and flat. Ground (zinc-950) sits under panels (zinc-900), and panels are outlined by hairlines (zinc-800). Panels, cards, strips and the guide carry no shadow. Shadows are allowed only on layers that float above the page: chart tooltips (`shadow-sm`), the match-analysis dialog (`shadow-2xl`) and the switch thumb.

### Shadow Vocabulary
- **Tooltip lift** (`box-shadow: 0 1px 3px 0 rgb(0 0 0 / 0.1), 0 1px 2px -1px rgb(0 0 0 / 0.1)`): chart hover tooltips.
- **Dialog lift** (`box-shadow: 0 25px 50px -12px rgb(0 0 0 / 0.25)`): the match-analysis modal.

### Named Rules
**The Hairline Not Shadow Rule.** Anything that sits on the page is separated by a 1 px zinc-800 line. Only something that floats over the page may cast a shadow.

## Shapes

Corners are small and consistent. Controls, badges, nav items and buttons use 6 px. Cards, stat strips, the inline guide panel and slip tiles use 8 px (both `rounded-lg` and `rounded-xl` are re-tuned to 8 px). Only the dialog uses 10 px. Status dots (8 px), switches and the scrollbar thumb are fully round. Borders are always 1 px. Tinted badges use an inset 1 px ring instead of a border.

## Components

### Buttons
Precise and quiet. There is one filled style.
- **Shape:** gently squared (6px).
- **Primary:** indigo fill, ground-ink text, 500 weight, 6px 12px padding (`text-sm`), or 4px 10px at `text-xs` for compact actions. The icon is 14 px with a 6 px gap.
- **Hover / Focus:** hover lifts to accent-strong. Focus is the global 2 px indigo outline at a 2 px offset. Disabled drops to 40 to 50 percent opacity.
- **Secondary:** transparent with a hairline border and soft-ink text. Hover gives a zinc-700 border and a zinc-800 fill at 60 percent. Pressed or toggled gives an indigo wash with a 40 percent indigo border.
- **Icon button:** 4 px padding, quiet-ink icon, zinc-800 fill on hover.

### Chips / Badges
- **Style:** 6 px radius, 2px 8px padding, 12px/500 type. Neutral badges are a zinc-800 fill with zinc-300 text. Semantic badges are a 10 percent tint with an inset 20 to 25 percent ring and -300 text.
- **Verdict badges:** the guide's Good / Medium / Needs work / Info, at 11 px with 6 px horizontal padding.

### Cards / Containers
- **Corner Style:** 8px.
- **Background:** panel (zinc-900) on ground.
- **Shadow Strategy:** none (see Elevation & Depth).
- **Border:** 1 px hairline.
- **Internal Padding:** a header row at 12px 20px with a bottom hairline, a 14/600 title and an optional 12 px aside on the right. Body padding is 20 px, or edge-to-edge for tables.

### Stat strip
The signature figure row. Each cell is a panel fill with 16px 20px padding: a 13 px secondary-ink label, a 22/600 tabular bright-ink figure, and an optional 12 px quiet-ink hint, which may hold signed rupees. The `bare` variant drops the frame when the strip sits inside a card.

### Inputs / Fields
- **Style:** panel fill, hairline border, 6 px radius, 4px 8px padding, 14 px text. Number inputs are tabular.
- **Focus:** the global indigo outline. Caret and native accent colour are indigo.

### Switches and mode selectors
- **Switch:** a 36 by 20 px track (44 by 24 px on the Stake page), indigo when on and zinc-700 when off. A 16 px white thumb slides with a colour and position transition.
- **Strategy mode segmented control:** a hairline frame with 2 px padding and 6 px segments. Paper selected is a zinc-700 fill at 80 percent. Approve or Auto selected is an amber fill with ground text, because real money is a caution state.

### Navigation
The sidebar is on the ground colour with a right hairline. A 24 px mark and the 15/600 wordmark sit at the top. Three groups follow (Betting, Analysis, System), each under a 12/500 quiet-ink label. Items are 13.5 px with a 16 px icon, a 10 px gap and 5px 8px padding at a 6 px radius. Idle items are secondary ink, with a zinc-900 fill and primary ink on hover. Active items get a zinc-800 fill at 80 percent, bright ink, 500 weight and an indigo icon. The footer, set above a hairline, holds status dots with 12 px labels and the execution button (amber-tinted when ON, hairline-outlined when off).

### Guide
The toggle lives in the page header and reads "What am I looking at?". It uses the secondary button style plus a 6 px rose or amber dot when something on the page needs attention. When open it is indigo-washed. The panel lists items (13/500 title, a verdict badge, 13 px relaxed secondary-ink body, 20 px between items). It sits in the 2xl rail behind a left hairline, or inline as a panel card on narrower screens.

### Status dot
An 8 px round dot: green for ok, amber for warn, zinc-600 for off and rose-500 for bad. It always sits beside a text label and never stands alone.

### Step-by-step replay (Live analysis, Bet slips)
This is the owner's feature and the one exception to state-only motion. When a step is reached, bars sweep in (0.5 to 0.7 s ease-out), figures count up (0.9 s ease-out), and the current step card gets a 1 px indigo ring at 50 percent. Play and pause use the primary icon button.

## Do's and Don'ts

### Do:
- **Do** draw every surface from the re-tuned zinc scale: ground #0b0b0d, panel #121215, hairline #222228.
- **Do** reserve indigo (#7c83ff) for the active nav, selection, focus, primary buttons and switches that are on.
- **Do** use green, red and amber only for win/value, loss/error and waiting/caution.
- **Do** put headline figures in one joined strip (`<Stats>` / `<Stat>`) with 1 px hairline gaps.
- **Do** apply tabular figures to right-aligned cells and `.tabular` elements only.
- **Do** print signed money as "+₹1.10" or "−₹15.94", with a true minus sign.
- **Do** animate only state changes, using 150 ms ease-out (`cubic-bezier(0.16, 1, 0.3, 1)`) on colour, background and border.
- **Do** keep the guide behind its header toggle, and keep its open state across pages.

### Don't:
- **Don't** draw headline figures as separate cards or hero-metric tiles.
- **Don't** put a shadow on a panel, card or strip. Shadows are for floating layers only.
- **Don't** use indigo to mean good, or green to mean selected.
- **Don't** make tabular figures global. They widen Inter's hyphens in running text.
- **Don't** add a light theme or light-mode-only colours. The app is always dark.
- **Don't** add looping pulses, or tilted or bouncing entrances. Outside the replay, motion only answers a state change. The one loop allowed is a progress cue while work is actually running (the "waiting" dot, a run spinner).
- **Don't** uppercase table headers or section labels. They are 12 px sentence case in quiet ink.
