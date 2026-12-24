---
version: 1
slug: "frontend-src-pages-approvals-tsx"
primary_target: "frontend/src/pages/Approvals.tsx"
related_targets: ["frontend/src/App.tsx"]
---

# Approvals page

Scope: frontend/src/pages/Approvals.tsx (route /approvals). Mode: Operate. Inherits the Evening Ledger world (DESIGN.md); no system change.

Audience and job: the owner, called over by a number in the sidebar, deciding on one real-money bet: is this stake on these matches right, and by when must I answer. Usually the page is empty and only says when a bet would come here.

Content: GET /api/approvals (backend/approvals.py), at Stake's price now with the helper's own checks; the clicks are the existing /api/stake/orders/{id}/approve and /reject.

## Direction contract

THESIS: one bet, one decision: the amount is on the button that sends it. It refuses a modal that interrupts whatever page is open, and a table of orders where the waiting one has to be found.
OWN-WORLD: the Evening Ledger as it stands: a panel per bet, a joined figure strip, amber for waiting, indigo only on the approve button.
STORY: the owner sees what is staked, what it pays, how likely and how long is left, reads the legs, then approves or rejects; anything that would stop the bet is said before the click.
FIRST VIEWPORT: header; the waiting bet's panel: name of strategy and flow with the time left, the figure strip, the legs, then the two buttons. Empty: one panel saying nothing waits and what sends a bet here.
FORM: a stack of decision panels, soonest deadline first. seed: none (pinned) "Make another tab for it. With a notification number on its side"
