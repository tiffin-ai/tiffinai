# Accessibility

## Checked automatically

`npm run screens -- <workspace> <user-data-dir> <output>` starts a VS Code test build (1.151.1) with the extension and the real `tiffinai` engine. It saves a line that breaks a rule, then shows the rules view, the agent session view and the Problems panel, in each of VS Code's Default Dark Modern, Default Light Modern and Default High Contrast themes. For each theme it takes a screenshot, and runs [axe-core](https://github.com/dequelabs/axe-core) 4.14.1 inside the session view's real webview, through Chromium's debugging port, against WCAG 2.0, 2.1 and 2.2 level A and AA. The page itself is not changed to run it.

Result on 2026-12-19, Windows 11 ([test/results](test/results)):

| Theme | Violations | Rules passed | Undecided |
| --- | ---: | ---: | ---: |
| dark | 0 | 21 | 0 |
| light | 0 | 21 | 0 |
| high-contrast | 0 | 21 | 0 |

The first run found a missing page title (all themes), and text and a button below 4.5:1 contrast in the dark theme: the description grey at 0.92em, and VS Code's secondary button colours. The page now has a title, uses the theme's main foreground at full size, draws secondary buttons as outlined in that foreground, and sets the sidebar's background explicitly. Without that background, contrast was measured against white. Looking at the screenshots also showed that buttons had no edge in high contrast, which axe doesn't flag. They now take the theme's button border.

## How it is built

- Native VS Code views for the rules (a tree view), findings (diagnostics in the editor and the Problems panel) and the status bar, so screen readers, keyboard navigation, zoom and themes work as in the rest of VS Code.
- The session view uses only native controls: a labelled text area, buttons and a checkbox. It has `role="log"` and `aria-live="polite"` for the conversation, visible focus outlines in the theme's focus colour, and no motion when reduced motion is asked for. Ctrl+Enter sends. Every colour comes from the theme, so custom themes and high contrast apply.

## Not checked

- A screen reader by hand (NVDA, VoiceOver). axe checks names, roles and structure, not how it sounds.
- Keyboard navigation by hand, beyond native controls in source order.
- macOS and Linux.

## Screenshots

![Dark theme](media/screenshots/vscode-dark.png)
![Light theme](media/screenshots/vscode-light.png)
![High contrast theme](media/screenshots/vscode-high-contrast.png)
