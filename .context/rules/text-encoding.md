---
id: text-encoding
description: Name the encoding when reading or writing text
type: rule
priority: must
tags: [portability, windows]
paths: ["src/**/*.py"]
why: Without it Windows uses its own encoding, and other people's files come out garbled or crash the command.
enforce:
  kind: grep
  pattern: '\.(read|write)_text\((?!.*encoding)'
  message: Add encoding="utf-8".
---
Pass `encoding="utf-8"` to `read_text` and `write_text`.
