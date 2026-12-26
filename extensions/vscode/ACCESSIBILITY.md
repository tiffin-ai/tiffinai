# Accessibility

## Checked automatically

`npm run screens -- <output folder>` starts VS Code test builds with the extension, the real `tiffinai` engine and a small project with real findings. It opens every page and view, in VS Code's Default Dark Modern, Default Light Modern, Default High Contrast and Default High Contrast Light themes. In each theme it takes screenshots, and runs [axe-core](https://github.com/dequelabs/axe-core) 4.14.1 inside each page's real webview, through Chromium's debugging port, against WCAG 2.0, 2.1 and 2.2 level A and AA. The pages are not changed to run it.

Result on 2026-12-27, VS Code 1.151.1, Windows 11 ([test/results](test/results)):

| Theme | Pages | Violations | Pages wider than their view |
| --- | ---: | ---: | ---: |
| dark | 15 | 0 | 0 |
| light | 15 | 0 | 0 |
| high contrast | 15 | 0 | 0 |
| high contrast light | 15 | 0 | 0 |

The pages: the rule form, the playground, templates, suggestions, the last check, a rule explained, the commands that rules run, project health, insights, the context preview, the routing recommendation, the rules of a file, a rule on past commits, setup, and the agent session.

axe could not decide one thing on each page: the contrast of a heading or a text box, where it can't tell which background is behind it. They use the theme's own text and background colours, the same as the text around them, which it did pass.

## How it is built

- **Native views** for the overview, findings, rules and insights (tree views), for findings (diagnostics in the editor and the Problems panel), and for menus, questions and progress. Screen readers, keyboard navigation, zoom and themes work there as in the rest of VS Code. A row whose icon means something says it in words to a screen reader.
- **Never by colour alone.** A state has an icon and a word: "Blocking", "On trial", "Not checked".
- **Pages** use native controls: labelled fields, buttons, checkboxes and `details`. An error is tied to its field and announced. Results are announced once, not at every key. Drawing a page again keeps the keyboard focus where it was.
- **Keyboard.** Everything can be reached by Tab in reading order. Ctrl/Cmd+Enter runs a test or sends a request, Ctrl/Cmd+S saves a rule, Esc stops a request.
- **The conversation** in the agent session has `role="log"` without live announcements, so a long answer isn't read out as it arrives. A status line says when a request starts, stops and ends.
- **Colours** all come from the theme, so custom and high-contrast themes apply. Nothing moves when reduced motion is asked for.
- **Narrow views.** Pages were looked at from 300 pixels wide, the sidebar from about 160. A finding starts with its file and line, so it can be told apart when the rest is cut off.

## Not checked

- A screen reader by hand (NVDA, VoiceOver). axe checks names, roles and structure, not how it sounds.
- A whole session by keyboard only, by hand. Focus and keys were tested for the form, the playground, templates and the agent session.
- macOS and Linux.

## Screenshots

![Dark theme](media/screenshots/findings-dark.png)
![Light theme](media/screenshots/findings-light.png)
![High contrast theme](media/screenshots/findings-high-contrast.png)
![High contrast light theme](media/screenshots/findings-high-contrast-light.png)
