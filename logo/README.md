# Brand assets

Original 600×600 masters live here; they are **not** included in the wheel.

| Master | Intended background | Web assets generated from it |
|---|---|---|
| `forwhitebg.png` (dark artwork) | light backgrounds | `rakedb-wordmark-on-light.png`, `rakedb-icon-on-light.png` |
| `forblackbg.png` (light artwork) | dark backgrounds | `rakedb-wordmark-on-dark.png`, `rakedb-icon-on-dark.png` |

The packaged web assets live in `rakedb/web/static/img/` and are selected by
theme in `rakedb/web/static/rakedb.css` (sidebar wordmark, collapsed sidebar
icon, and favicons in `rakedb/web/static/`).

Only one theme-correct logo is visible per UI state: the wordmark when the
sidebar is expanded, the square icon when collapsed or on narrow screens, and
the matching light/dark variant for the active theme.
