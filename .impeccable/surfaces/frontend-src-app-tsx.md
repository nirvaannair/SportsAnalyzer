---
version: 1
slug: "frontend-src-app-tsx"
primary_target: "frontend/src/App.tsx"
related_targets: ["frontend/src/pages/Overview.tsx"]
---

# Surface: SportsAnalyzer dashboard (whole app)

Scope: every page of the React dashboard (`frontend/src`), shell first. Mode: Operate.
Audience and job: the owner alone, on one laptop, evenings in a dim room. They come to understand why each pick, slip and model result exists, and to act on bets (approve, cash out, switch strategy modes). Every current number and table stays.
Constraints: tunables come from `config/settings.toml` via `setting()`. There are no odds-derived model claims. The plain-English guide stays on every page but is quieter. Laptop widths only (1280 to 1920).
Quality bar: Stripe Dashboard and FotMob / Sofascore (owner's choice, 2026-12-06).

## Direction contract

THESIS: SportsAnalyzer as a first-class dark analytics product. Money, chances and states read first, with Stripe-level precision. It refuses the incumbent template, where every block is a same-size rounded card and every headline figure is a hero-metric tile.

OWN-WORLD: A neutral near-black ground (#0b0b0d), with panels one step up (#121215) separated by hairlines (#222228) and no shadows. One indigo accent (#7c83ff) is used only for the active nav, selection, focus and primary actions. Green, red and amber are semantic only: win or value, loss or error, waiting or caution. Inter is self-hosted, figures are tabular everywhere, tables are dense at 13 to 14 px with quiet 12 px headers, and radii are 6 to 8 px.

STORY: The owner opens the app in the evening and sees money and system state in one strip. They read why each pick exists, act with one deliberate click, and open the guide only when they want it. Today that click lives on the Stake page (approvals, cash-out) and in the strategy mode switches on Overview. Open decision for the owner: a picks table with an Approve button on the Overview. It was offered and not built unasked.

FIRST VIEWPORT: Overview. A 232 px sidebar holds the three sections, with a status footer and the execution switch. The header row has the title, the execution badge and a "What am I looking at?" toggle. Below it is a joined four-cell figure strip: wallet, on Stake, sent today, strategies. Under that, the In-play table and the strategy controls take two thirds, and the System list and Data take one third. The guide opens as a right-hand panel from the header toggle and stays open across pages once opened. Signature interaction: the guide panel toggle. Motion is limited to state transitions (row hover, panel open) using a 150 ms ease-out. The one exception is the owner's own feature: the step-by-step replay on Live analysis and Bet slips (bars sweep and figures count up when a step is reached). It has no looping pulses and no tilted or bouncing entrances.

FORM: canon (the category standard, chosen by the owner as the standing exit; not on the ranked list). seed:541eee41ed041e75

FINISH: unreviewed and undocumented is unfinished; this build ends with the finish review, the verdict, DESIGN.md, and every shipping raster carrying its provenance
