---
# Imported from CLAUDE.md, bullet "A change people can see (a command, option, rule kind, hook or output) updates,..." by `tiffinai import`, then reviewed.
# Tiffin import: {"sources": {"CLAUDE.md": "4a016ebea0b21cbab008451de998486e9b7306c60750168b4c51bd5617831f30"}}
# Sent with the code people use. The docs it names are where the change goes, not what it is about.
id: people-see-command-option-rule
description: A change people can see updates the README, docs and changelog
type: rule
scope: path
priority: should
paths: [src/tiffinai/**, action.yml]
---
A change people can see (a command, option, rule kind, hook or output) updates, in the same pull request, the README where people read about it, the matching page in `docs/`, and `CHANGELOG.md` under the next version. Internal changes and tests don't need this.
