# Share the benchmark

## Short post

Which eight files should a coding agent open first?

I ran Tiffin AI's repository map against 300 historical changes across Flask, Express and Chi.

- Tiffin AI found a relevant file in the first eight suggestions in 260/300 cases
- The frequency baseline did it in 159/300
- Tiffin AI's own code search, without the history, did it in 88/300

This is a file-discovery result, not a claim about cost or task completion. The misses and full methodology are public. I am looking for maintainers who will submit a real issue linked to a merged PR for the next test.

https://github.com/tiffin-ai/tiffinai/blob/master/benchmarks/BOARD.md

## Maintainer invitation

Send a public repository and one issue linked to its merged pull request. I will run the comparison against the files that PR actually changed, publish the aggregate result and include the misses.
