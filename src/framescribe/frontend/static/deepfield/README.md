# Deep Field

Unchanged copy of the [Deep Field](https://github.com/t11z/deepfield) design system, version
`1.1.0` (see `version.json`). Do not edit these files. To update, copy the same paths from a newer
tag and adjust `version.json`.

| File | From |
|---|---|
| `tokens.css`, `bundle.css`, `version.json`, `fonts/` | `dist/` |
| `scene.js` | `source/standalone/scene.js` |

`scene.js` draws the pulsar on the sign-in pages and needs three.js r158, which sits in
`../vendor/three.min.js` (MIT, see `three.LICENSE`). The fonts are licensed under the SIL Open Font
License 1.1 (`fonts/OFL.txt`).

framescribe's own styles are in `../app.css` and use tokens only. The project tint is B, set with
`data-tint="b"` in `templates/base.html`.
