---
name: md-to-keynote
description: This skill should be used when the user asks to "build a Keynote deck", "create Keynote slides", "make a .key presentation", "update my Keynote deck", "Keynoteにして", "Keynoteのスライドを作って", "slides.mdからKeynoteを作って", or wants a Keynote deck generated from a Marp-like slides.md file (including tables, code blocks, D2 diagrams, and speaker notes), without manually tuning font sizes or text-box positions. Requires macOS with Keynote.app and the bundled Keynote MCP server (md-to-keynote-mcp).
metadata:
  version: "2"
---

# Markdown to Keynote

Build Keynote decks with the bundled MCP server (`md-to-keynote-mcp`). It writes
text into the theme's REAL title/body placeholders, so slides inherit the
theme's fonts, colors, and bullet styles. Never set font sizes. macOS +
Keynote.app only.

The server does the mechanical work (parsing slides.md, choosing layouts,
subtitles, sample text, image placeholders, placing images/tables/code,
saving). Your job: write the text for `generate` slides, ask the user where
a decision is theirs, and fix what the checks report. A whole deck takes
about 4 tool calls.

## 0. Load the tools

`ToolSearch` with
`select:mcp__plugin_md-to-keynote_md-to-keynote-mcp__parse_slides,mcp__plugin_md-to-keynote_md-to-keynote-mcp__build_slides,mcp__plugin_md-to-keynote_md-to-keynote-mcp__plan_update,mcp__plugin_md-to-keynote_md-to-keynote-mcp__lint_deck,mcp__plugin_md-to-keynote_md-to-keynote-mcp__export_slide_images`.
If nothing matches (the prefix depends on how the server was installed),
search `md-to-keynote` and use whatever prefix wraps `md-to-keynote-mcp__*`.
Load the fix tools (`list_slide_items`, `set_title`, `set_body`,
`set_text_item`, `set_item_geometry`, `delete_item`, `set_slide_layout`,
`delete_slide`, `save_presentation`) only when a check reports a problem.

If the tools aren't available, tell the user the `md-to-keynote-mcp` server
isn't running (macOS + Keynote.app + uv required; see `/mcp`) and stop.

## 1. Parse

Find `slides.md` in the folder the user names (ask if unclear) and call
`parse_slides(path)` — pass `mode` only if the user asked for one in chat.
Don't read or interpret slides.md yourself. The result gives the theme, the
resolved `output` path and `output_exists`, `generate_slides`, and every
slide's role, text, images, table, code, and notes.

- ```` ```d2 ```` blocks are already rendered: the diagram's SVG is in
  `images`. A warning that d2 is missing or failed means it was kept as code
  — pass the reason on (missing → `brew install d2`; error → fix the D2).
- No slides.md: point the user to the template `slides.md` in this skill's
  folder (syntax: `slides-guide.md`), or ask for the theme and topic.
- `theme` blank: ask which Keynote theme to use.
- `output_exists` true: **ask every time** (AskUserQuestion when available)
  whether to **Update** it (keeps their Keynote edits) or **Rebuild** it
  (their edits are lost). Never overwrite without asking.

## 2. Write the text (generate slides only)

For each slide in `generate_slides`, treat what's written as notes and
write the final title, subtitle, and body, following `request`,
`layout_policy`, and `text_rules` strictly:

- One output slide per input slide: no adding, splitting, dropping, or reordering.
- Never invent facts (numbers, names, examples). Put `[TODO: …]` where
  something is missing and list those slides in the final report.
- Title only: leave the body empty for cover/section/title-only roles;
  otherwise write a body from the title, `request`, and neighboring slides.
- Don't change layout, images, table, code, or notes.

`verbatim` slides need nothing from you — the server uses them as written.
If there are no slides at all, plan the whole deck from `request` (title,
subtitle, body, and a role per slide) and pass it as `slides` without `source`.

## 3a. Build (new deck or Rebuild)

`build_slides(source=<slides.md>, slides=[{"number": N, "title": …, "subtitle": …, "body": [...]}, …], overwrite=<true only for Rebuild>)`

Pass only the slides you wrote in step 2 (and any `assets` from
`assets_unplaced` added to a fitting slide's `images`). Everything else
comes from slides.md. The result lists each slide's layout and any
warnings (layout substitutions, hidden placeholders turned on, failures).

## 3b. Update an existing deck

1. `plan_update(source=<slides.md>, slides=[…same as 3a…])` — reports per
   slide: unchanged, fields to update, fields **EDITED IN KEYNOTE** (both
   versions), new slides, and deck slides the source no longer has.
2. For every EDITED/UNKNOWN field, ask the user whether to **keep** the
   Keynote text or **overwrite** it (one question per slide, or one
   "keep all / overwrite all" when there are many). For `NO RECORD` or
   slides added/reordered in Keynote, agree on the mapping first.
3. `build_slides(mode="update", source=…, slides=[…], keep=["4.body", "7"])`
   — it changes only text and adds missing images and new slides; layouts
   and items the user moved stay put. A changed D2 diagram replaces the old one at
   the same position and width. Ask before `delete_slide` for extra
   deck slides (highest number first).
4. For kept verbatim text, mention that slides.md still has the old text
   (a rebuild would bring it back) and offer to copy it into slides.md.

## 4. Check

1. `lint_deck(max_title_chars=…, max_bullets=…, max_line_chars=…)` with the
   numbers from `text_rules` (0 when there's no limit). It finds overlaps,
   items off the slide, leftover sample text, unfilled image placeholders,
   likely overflow, and text_rules overruns — no images needed.
2. `export_slide_images(slides=<the list lint_deck printed>)` and read back
   only those images. Confirm nothing overlaps or overflows and each
   slide's text landed where intended.
3. Fix only the affected slides with the fix tools (`set_item_geometry`
   for overlaps, `delete_item` for leftovers, `set_slide_layout` for a wrong
   layout, `set_title`/`set_body`/`set_text_item` for text), then
   `save_presentation()` and re-check just those slides. Never rebuild the
   deck to fix one slide. For `verbatim` text over `text_rules`, report it
   instead of rewriting.

## 5. Report

The `.key` path in one or two sentences, plus layout substitutions,
text_rules overruns, and slides with `[TODO: …]`. Don't re-describe the
slides.

Known quirk: Keynote may show a "keep this new document?" prompt if the user
closes the window by hand. The file on disk is current after the last save.
