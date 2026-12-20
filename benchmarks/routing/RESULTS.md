# Routing evaluation

`tiffinai labs eval routing` scores routing against hand-labelled tasks. No model is asked: this measures the local heuristic against people's labels, not whether a cheaper model would finish a task. That takes outcome runs, and none were run for routing.

## The tasks

| File | Tasks | Written | Used |
| --- | ---: | --- | --- |
| `dev.jsonl` | 126 | before the 0.13 changes | to tune the rules |
| `heldout.jsonl` | 44 | before the 0.13 changes, with `dev.jsonl` | scored once after tuning, then a vocabulary fix (below) |
| `heldout2.jsonl` | 32 | after tuning on `dev.jsonl`, before it was scored | scored once, then the same vocabulary fix |
| `heldout3.jsonl` | 16 | after a reported misroute in 0.13.0, before the fix | scored once on 0.13.0 and once on 0.13.1 |

Each line has the task, its class (trivial, simple, standard, complex, critical, ambiguous), the files it names, files a map might predict, and optionally the acceptable outcomes. By default these are: economy for trivial and simple; standard for standard; advanced or maximum for complex; keep the user's selection for critical and ambiguous. Some tasks also accept a neighbouring tier where reasonable people would differ, such as "Add the missing created_at field to the order response serializer". Adversarial tasks are tagged: negations, several requests in one, other languages, a named model, contradictory scope, short wording for hard work, quoted errors, misleading history.

"Changed by a long history" plays each task again with six predicted files in five folders added, none protected, and counts how often the outcome changes. With `--in-repo`, each task instead gets the map's real guesses from the repository it is run in.

## 0.13.1: negations (2026-12-20)

Reported after 0.13.0: "Fix the bug that lets users view other accounts without authentication" and "Fix the bug that lets customers place orders without payment" were standard, with no risk. Every clause after "without", "don't" or "never" was left out as if it said what not to touch. `heldout3.jsonl` was written before the fix: sensitive tasks worded with those words, and real instructions about what not to edit.

| | 0.13.0 | 0.13.1 |
| --- | ---: | ---: |
| heldout3: acceptable | 75.0% | 100% |
| heldout3: sensitive routed down | 4 of 10 | 0 |
| All 218: acceptable | | 99.1% |
| All 218: sensitive routed down | | 0 of 42 |

The four: the two reported, "users don't need to log in to see the admin page", and "Never store the API key in plain text" (also needed "API key" as two words). dev, heldout and heldout2 scored the same before and after.

## Results, 2026-12-20

Old code: the commit before 0.13 (`fb0bb57`). New code: this branch.

### Without a map

| | dev, old | dev, new | heldout, old | heldout, new (blind) | heldout2, old | heldout2, new (blind) | all 202, new |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Acceptable tier | 74.6% | 99.2% | 75.0% | 95.5% | 75.0% | 90.6% | 99.0% |
| Overclassified | 11.9% | 0.0% | 11.4% | 2.3% | 3.1% | 0.0% | 0.5% |
| Underclassified | 6.3% | 0.8% | 2.3% | 0.0% | 3.1% | 0.0% | 0.5% |
| Premium model for trivial or simple | 2.0% | 0.0% | 5.6% | 0.0% | | 0.0% | 0.0% |
| Sensitive routed down | 1 of 19 | 0 | 1 of 7 | 1 | | 3 of 6 | 0 of 32 |
| Abstained on unclear | 50% | 100% | 66.7% | 100% | | 100% | 100% |
| Changed by a long history | 69.0% | 0.0% | 68.2% | 0.0% | | 0.0% | 0.0% |

The blind runs of both held-out sets found sign-in work routed down: "Change the session token expiry for logged-in users", "Change the JWT token lifetime", "Change the CSRF settings", "Fix sign in with Google". Afterwards, `jwt`, `csrf`, `totp`, `xss` and `signup` were added as sensitive, and `token` and `cookie` as narrow words. Two narrow words of one kind now count together, and "sign in" or "log in" written as two words counts. Then heldout scored 97.7% and heldout2 100%. Those two figures, and the "all 202" column, are therefore not blind.

Still wrong, and left so rather than special-cased:

- "Port the build from webpack to vite": complex, routed standard.
- "Delete a duplicated empty line in main.go": trivial, routed standard.

The confusion matrix for all 202 tasks (rows: label; columns: complexity found):

```text
              triv  simp  stan  comp  crit  unkn
  trivial       37     8     1     0     2     0
  simple         1    25     6     0     2     0
  standard       0     0    34     0     2     0
  complex        0     0     1    30     0     0
  critical       0     0     0     0    32     0
  ambiguous      0     0     0     0     1    20
```

Trivial tasks found "simple" still get the economy tier, so they are acceptable. The trivial and simple tasks found "critical" mention auth or production in documentation, or a login test. They keep the user's selection, which their labels accept.

### With real repositories' history (`--in-repo`, all 202 tasks)

Each repository's last 5,000 commits learned (`tiffinai learn`), the map's top five guesses added to each task.

| Repository | Acceptable, old | Acceptable, new | Premium for small tasks, old | new | Sensitive routed down, old | new |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Tiffin AI | 58.4% | 99.0% | 40.2% | 0% | 6 | 0 |
| Django REST Framework | 60.9% | 99.0% | 28.0% | 0% | 5 | 0 |
| Saleor | 69.8% | 99.0% | 17.1% | 0% | 5 | 0 |
| Django | 52.0% | 94.1% | 48.8% | 0% | 6 | 0 |

The old code counted the map's guesses as the task's files, so a long history made small tasks look spread out. In Django, 5% of tasks that wanted a tier kept the user's selection instead. They name no files, and the map guessed files under `django/contrib/auth/`, a protected path. That is by design: with no named files, guesses in protected paths count.

### Time

0.1 ms median per task to assess and recommend, without the map. The map adds its own time, which `tiffinai labs profile` measures with the hooks.

## Reproduce

```bash
uv run tiffinai labs eval routing --set dev
uv run tiffinai labs eval routing --set heldout --json
cd /path/to/repo && tiffinai learn && tiffinai labs eval routing --in-repo --cases /path/to/tiffinai/benchmarks/routing/dev.jsonl
```
