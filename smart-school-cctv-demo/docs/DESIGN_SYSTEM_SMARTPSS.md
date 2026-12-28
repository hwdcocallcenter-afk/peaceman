# Smart School CCTV design system (SmartPSS-inspired, charcoal + cyan-blue)

Direction (2 Nov 2026): Dahua SmartPSS / SmartPSS Lite is the primary colour reference for the whole application, login included. Reference, not a pixel copy: Smart School CCTV branding,
functionality, accessibility and security stay. No purple, violet or lilac anywhere.

## Tokens (CSS variables on `:root` in `frontend/src/styles.css`; the same values for the mobile app)

| Role | Token | Value |
|---|---|---|
| Page background (charcoal) | `--bg` | `#20252b` |
| Panels and cards | `--card` | `#2b3038` |
| Raised surface, hover, input | `--card2` / `--mut-bg` | `#343b44` |
| Sidebar (dark graphite) | gradient from `#23272c` to `#1d2126` | |
| Borders | `--line` | `#3f4752` |
| Text | `--ink` | `#e5e9ed` |
| Secondary text | `--muted` | `#9aa2ab` |
| Disabled / decorative only | `--faint` | `#858d96` |
| Accent (active navigation, links, icons, focus) | `--accent` | `#00a8e8` |
| Light accent text on dark | `--brand-soft` | `#5cc8f5` |
| Primary button (solid, white text) | `--brand` | `#0a74b5` |
| Online / healthy | `--ok` | `#4ade80` |
| Warning | `--warn` | `#fbbf24` |
| Offline / critical | `--bad` | `#f87171` |

## Contrast (measured, WCAG)
- text on background 12.6:1, text on card 10.9:1
- secondary text `#9aa2ab` on the card 5.1:1 (the suggested `#858d96` is only 3.9:1, so it is used for disabled and decorative text only)
- accent `#00a8e8` on the card 4.9:1, on the background 5.7:1
- white on the primary button `#0a74b5` 5.0:1 (white on the bare accent `#00a8e8` would be only 2.7:1, so the accent is never a button background)
- online green 7.6:1, warning amber 8.0:1, offline red 4.8:1 on the card

## Rules
1. Accent cyan is for what is active or interactive: selected menu item, links, icons, focus ring, progress. Buttons are the solid blue `#0a74b5` with white text.
2. Status never relies on colour alone: every state keeps its word or symbol (LIVE, OFFLINE, Warning...).
3. An unidentified face is neutral grey/blue information. It is never red or amber, and never called suspicious.
4. Surfaces step by lightness only: background, card, raised. No gradients with a second hue.
5. Live pictures stay on pure dark tiles so video is never competing with the interface.

## Mobile application
This repository contains no mobile application (only the web frontend and the server). The tokens above are the mobile design system: use the same values as theme constants
(`bg`, `card`, `card2`, `line`, `ink`, `muted`, `accent`, `primary`, `ok`, `warn`, `bad`). Touch targets 44 px, text at least 14 px, the same word-plus-colour status labels.

## How it was applied
Every colour literal in `styles.css` and in the few components that carry their own was converted in one pass (navy/indigo to charcoal, violet/blue accents to cyan-blue; greens, ambers and reds
unchanged), then the root tokens above were set by hand and accent-coloured button backgrounds were made the solid blue for contrast. Layout, logic and data are untouched.
The previous styles are kept in `frontend-theme-backup/src-before-smartpss-theme` for rollback.
