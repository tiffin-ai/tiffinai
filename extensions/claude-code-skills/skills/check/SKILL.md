---
name: check
description: Check the current changes against the project's own rules with Tiffin AI. Use before finishing work, committing or opening a pull request in a project with a .context/ folder, or when someone asks whether a change follows the project's rules.
---

# Check the changes against the project's rules

Run `tiffinai check`. It looks at the lines that are new since the main branch, or since the last commit when you are on it, and changes nothing. If there is no such command or no `.context/` folder, say so and offer the `setup` skill.

Then act on what it says:

- **Problems in lines you wrote in this session:** fix the code and run it again, until none are left.
- **Problems in any other lines:** they are the person's work. Say what is wrong and where, and ask before you change it.
- **Never change a rule in `.context/`** to get rid of a finding, unless the person asks for that.
- **"Nothing was checked", or a rule that could not run:** this is not a pass. Say what was not checked and why.
- **A command that isn't allowed yet:** only the person can allow it, by running `tiffinai approve` in their own terminal. Don't run it for them.

For what a pull request will be checked with, use `tiffinai check --rules-from base`.
