---
# Imported from CLAUDE.md, bullet "A change people can see (a command, option, rule kind, hook or output) updates,..." by `tiffinai import`, then reviewed.
# Tiffin import: {"sources": {"CLAUDE.md": "deb24cc81b383e045fd2e1871b9d93bbcb45835d41b5b871cc42b3d069c12d0c"}}
# Sent with the code people use. The docs it names are where the change goes, not what it is about.
id: people-see-command-option-rule
description: A change people can see updates the README, docs and changelog
type: rule
scope: path
priority: should
paths: [src/tiffinai/**, action.yml]
---
A change people can see (a command, option, rule kind, hook or output) updates, in the same pull request, the README where people read about it, the matching page in `docs/`, and `CHANGELOG.md` under the next version. Internal changes and tests don't need this.
