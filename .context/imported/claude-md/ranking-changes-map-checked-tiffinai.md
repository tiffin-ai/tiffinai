---
# Imported from CLAUDE.md, bullet "Ranking changes to the map must be checked with tiffinai labs eval map on a real..." by `tiffinai import`. Check type, priority and paths.
# No paths: sent when the task's words match it. Set scope: global to send it every time.
id: ranking-changes-map-checked-tiffinai
description: Ranking changes to the map must be checked with tiffinai labs eval map on a real...
type: rule
scope: path
priority: must
---
Ranking changes to the map must be checked with `tiffinai labs eval map` on a real repo with history (the 1-5 commit test fixture can't show ranking quality). Keep a change only if the score improves.
