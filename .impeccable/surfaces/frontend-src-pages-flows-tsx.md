---
version: 1
slug: "frontend-src-pages-flows-tsx"
primary_target: "frontend/src/pages/Flows.tsx"
related_targets: ["frontend/src/App.tsx"]
---

# Flows page

Scope: frontend/src/pages/Flows.tsx (route /flows). Mode: Operate. Inherits the Evening Ledger world (DESIGN.md); no system change.

Audience and job: the owner, checking each real-money compounding flow on Stake: where its money went slip by slip, what is in play, what is kept, what waits, and whether every figure matches Stake. Toggle between ongoing, lost and cashed-in flows.

Content: GET /api/flows (backend/flows.py). Stake's own amounts, odds and payouts; checks per slip and per roll (ok / waiting / note / problem).

## Direction contract

THESIS: a flow is money travelling from slip to slip, so the page draws that path: each slip a node, each link the roll sum that moved the money on (stake + reinvest % of profit = next stake, the rest kept). It refuses the category default of a flat bet table where the link between bets has to be worked out in your head.

OWN-WORLD: the Evening Ledger as it stands: ground #0b0b0d, panel #121215 nodes outlined by #222228 hairlines, indigo only for the selected tab and selected node, green/red/amber only for won/lost/waiting. Statement-signed rupees, tabular figures in nodes and links. Links are 1 px hairline paths carrying their own figures.

STORY: the owner sees the wallet effect of all flows and what is in play, picks Ongoing / Lost / Cashed in, reads each flow left to right, opens any slip to see its legs and Stake's record, and trusts every check mark because each one names the Stake figure it compared.

FIRST VIEWPORT: page header; one joined strip (wallet change from flows, in play with its payout, ready to roll, checked against Stake); the segmented tab control with counts; then the first flow card: header (flow number, strategy, started, slip x of max, state badge, wallet figure), its chain of slip nodes joined by roll links, ending in a ghost node (next slip / if it wins) or an end cap (lost / cashed in).

FORM: chain of nodes inside flow cards, list position 1 of 1 (the owner pinned the form: "like a chain with each node being the previous bet"). seed: none (pinned) "make it very clear like a chain with each node being the previous bet and a calculation of how the flow is going". Signature motion: the replay grammar the owner already has (Bet slips): when a flow comes into view its links draw left to right and each rolled amount counts up from the slip before; tab changes cross-fade; a selected node's detail opens below the chain. Reduced motion: no drawing or counting, figures final.

FINISH: unreviewed and undocumented is unfinished; this build ends with the finish review, the verdict, DESIGN.md, and every shipping raster carrying its provenance
