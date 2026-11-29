# Writing slides.md

`slides.md` is the instruction file for building a Keynote deck.
One file holds both the deck-wide settings (theme, text limits, save location, etc.) and each slide's content.

## How to use

1. Copy the template `slides.md` from this folder into your working folder
2. Edit the settings at the top and each slide's content
3. Ask Claude: "Build a Keynote deck from this slides.md"

If a `.key` with the same name already exists at the save location, Claude asks every time whether to update it (keeping your edits made in Keynote) or rebuild it.

## File structure

````markdown
---
mode: generate
theme: Basic White
output: presentation.key
layout_policy: auto-select based on content
text_rules: titles under 30 characters; bullets one line each, max 5
assets: none
color: theme default
request:
---

# Main Title
## Subtitle (a one-liner for the cover)

---
<!-- layout: body -->
<!-- mode: verbatim -->

# What It Does
## Three key points
- Generates a .key directly from a chat request
- Uses the theme's own text sizes

---
<!-- layout: section -->

# Next Section

---

# Benefits
- less work time, consistent design

---
# Slide with an Image
![Logo](/Users/example/Pictures/logo.png)
- Supporting text

---
# Pricing
| Plan | Price |
|---|---|
| Free | $0 |
| Pro | $10 |

<!-- Speaker notes: mention the yearly discount. -->

---
# Code Example
```python
print("Hello, Keynote")
```
````

- The block between the first `---` and the next `---` at the top of the file is the **settings**.
- Below that, a line containing only `---` separates slides. Everything between two separators is one slide.

## Settings

Write one setting per line as `key: value`. Lines starting with `#` are comments and are ignored.
Settings left blank use the "If blank" behavior.

| Key | What to write | If blank |
|---|---|---|
| `mode` | How slide content is handled: `generate` or `verbatim` (see "Modes" below) | `generate` |
| `theme` | The theme name exactly as shown in Keynote's theme chooser (it depends on Keynote's language, e.g. `Basic White` / `ベーシックホワイト`) | Claude asks |
| `output` | Where to save the `.key`: a path starting with `/Users/…`, or a path relative to `slides.md` (e.g. `presentation.key`, `out/presentation.key`) | Saved next to `slides.md`, named after the cover title |
| `layout_policy` | Which layouts to use for which slides | Auto-select based on content |
| `text_rules` | Text length rules (e.g. titles under 30 characters, max 5 bullets) | No limits |
| `assets` | Paths to images or logos on your Mac (starting with `/Users/…`), comma-separated | None |
| `color` | Color names or HEX codes to use (e.g. `#1E88E5`) | Theme colors |
| `request` | What you want when Claude writes text (topic, audience, tone, slide count, etc.) | What you asked in chat |

## Writing slides

| Syntax | Role on the slide |
|---|---|
| `# Heading` | Title (only the first one per slide is used) |
| `## Heading` | Subtitle. If the layout has no subtitle slot, it becomes the first line of the body |
| `- item`, `* item`, or `1. item` | One bullet. Nested bullets become top-level bullets (Keynote can't set levels from a script) |
| `![description](image path)` | Places an image on the slide. The path can be absolute or relative to `slides.md` |
| `\| a \| b \|` table | A Keynote table (the first row becomes the header row). One table per slide |
| ```` ``` ```` code block | Code in a monospaced font (Menlo), at the theme's text size. No syntax colors |
| ```` ```d2 ```` code block | A [D2](https://d2lang.com/) diagram, drawn as an image (SVG) and placed like any other image. Needs `d2` on your Mac (`brew install d2`); without it, or if the D2 has an error, the source is shown as code and Claude tells you why |
| `<!-- any text -->` | Speaker notes (any comment other than `layout:` / `mode:`). Can span several lines |
| `<!-- layout: role -->` | Sets the slide's layout (put it at the top of the slide) |
| `<!-- mode: verbatim -->` | Changes the mode for this slide only (put it at the top of the slide) |

### Specifying layouts

We recommend writing layouts as **roles**, which work with any theme. Claude picks the layout in your theme that fits each role.

| Role | Use for |
|---|---|
| `cover` | The first slide (title + subtitle) |
| `section` | Chapter breaks (a large title only) |
| `body` | Title + bullets |
| `body+image` | Title + bullets + image |
| `image` | Title + image (no bullets) |
| `title-only` | A title, with the rest of the slide free |
| `quote` | A quote or a big statement |
| `blank` | An empty slide |
| `table` | Title + a table |
| `code` | Title + a code block |

To pick a specific layout from the theme, you can also write its name (e.g. `<!-- layout: Title & Bullets -->` / `<!-- layout: タイトルと本文 -->`) or the number Claude showed in its list (e.g. `<!-- layout: #5 -->`). In themes with several layouts of the same name, a number is more reliable.
If omitted, a layout is chosen automatically based on the content:

- First slide with only a title (and subtitle) → `cover`
- A table → `table`; a code block → `code`
- Image (or D2 diagram) + bullets → `body+image`; image only → `image`; D2 diagram only → `title-only` (placed below the title)
- Title only → `section`; otherwise → `body`

If your theme has no layout for a role, the closest one is used and Claude tells you.
Images go into the layout's own photo placeholder when it has one; otherwise they, along with tables and code, are placed in the free area below the title, beside the bullets. The theme's sample photos never stay on the slide.

## Modes

| Mode | Behavior | Best when |
|---|---|---|
| `generate` (default) | Your content is treated as notes, and **Claude writes the text** | You only have key points or keywords |
| `verbatim` | Your text goes onto the slide **as written** | Your text is final |

- **Whole deck**: change `mode` in the settings
- **One slide**: put `<!-- mode: generate -->` or `<!-- mode: verbatim -->` at the top of that slide
- **In chat**: ask, e.g., "Build it in verbatim mode"

When several are given, priority is **per-slide setting → chat instruction → settings `mode`**.

Speaker notes, tables, and code are always used as written, in either mode.

In `generate`, Claude never invents facts (numbers, company names, examples, etc.) that aren't in your notes.
Gaps get a placeholder like `[TODO: add example]`, and Claude tells you at the end which slides still have them.

If a `generate` slide has only a title, the body stays empty for section or title-only slides.
For slides with a body, Claude writes it from the title, `request`, and the surrounding slides.

If you write no slides and only the settings, Claude creates every slide from `request`, regardless of mode.

