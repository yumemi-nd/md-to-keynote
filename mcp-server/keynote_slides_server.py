# /// script
# requires-python = ">=3.10"
# dependencies = ["mcp>=1.10.0,<2.0.0"]
# ///
"""
Keynote MCP (md-to-keynote-mcp): a minimal Keynote MCP server that drives the theme's REAL
title/body placeholders (default title item / default body item) instead of
freeform text boxes, so slides inherit the theme's registered font sizes,
colors, and bullet styles automatically.

macOS + Keynote.app only (drives Keynote via AppleScript/osascript).
"""
import json
import math
import os
import re
import subprocess
import tempfile
from typing import Optional

from mcp.server.fastmcp import FastMCP
from mcp.types import ToolAnnotations

import slides_parser

mcp = FastMCP("md-to-keynote-mcp")


def hints(*, read_only: bool, destructive: bool, idempotent: bool) -> ToolAnnotations:
    """Tool annotations with all four hints set explicitly. Every tool only drives the
    local Keynote.app and local files, never an external service, so openWorldHint is False.
    destructive=True means the tool can overwrite or remove existing content (slide text,
    slides, items, or files on disk); idempotent=True means repeating the same call has no
    further effect."""
    return ToolAnnotations(readOnlyHint=read_only, destructiveHint=destructive,
                           idempotentHint=idempotent, openWorldHint=False)

RS = "\x1e"
FS = "\x1f"
SLIDE_NUMBER_CHAR = "\ufffc"

# AppleScript handlers shared by every tool that inspects a slide's items.
# describeSlide emits one header record and one record per iWork item, using
# ASCII 30/31 as record/field separators because object text can contain tabs
# and newlines. An item counts as "sample" when the slide's layout has a text
# item with the same position and the same text, i.e. the layout's own
# example text (e.g. "Subtitle" / "サブタイトル") copied onto the slide and still visible.
DESCRIBE_HANDLERS = r'''
on fmtNum(v)
    return ((round v) as integer) as string
end fmtNum

on describeSlide(s)
    set RS to character id 30
    set FS to character id 31
    tell application "Keynote"
        set sampleKeys to {}
        try
            set mts to text items of base layout of s
            repeat with k from 1 to count of mts
                set mt to item k of mts
                set p to position of mt
                set end of sampleKeys to (my fmtNum(item 1 of p)) & "," & (my fmtNum(item 2 of p)) & "|" & (object text of mt as string)
            end repeat
        end try
        -- レイアウトの見本画像（未入力の画像プレースホルダ）はファイル名で見分ける
        -- （レイアウト側の画像の position は AppleScript で取れない）
        try
            set mis to images of base layout of s
            repeat with k from 1 to count of mis
                try
                    set end of sampleKeys to "IMG|" & (file name of (item k of mis) as string)
                end try
            end repeat
        end try
        set nts to ""
        try
            set nts to presenter notes of s as string
        end try
        set out to "slide" & FS & (slide number of s) & FS & (name of base layout of s) & FS & (title showing of s) & FS & (body showing of s) & FS & nts & RS
        set n to count of iWork items of s
        repeat with i from 1 to n
            set t to iWork item i of s
            set cl to class of t as string
            set txt to ""
            if cl is "table" then
                -- 表はセルの表示値をタブ区切り・改行区切りのテキストにする
                try
                    set rowTexts to {}
                    repeat with r in rows of t
                        set cellTexts to {}
                        repeat with c in cells of r
                            set v to ""
                            try
                                set v to formatted value of c as string
                            end try
                            if v is "missing value" then set v to ""
                            set end of cellTexts to v
                        end repeat
                        set AppleScript's text item delimiters to tab
                        set end of rowTexts to cellTexts as string
                    end repeat
                    set AppleScript's text item delimiters to linefeed
                    set txt to rowTexts as string
                    set AppleScript's text item delimiters to ""
                end try
            else if cl is "image" then
                try
                    set txt to file name of t as string
                end try
            else
                try
                    set txt to object text of t as string
                end try
            end if
            set isTitle to false
            set isBody to false
            try
                if t is equal to default title item of s then set isTitle to true
            end try
            try
                if t is equal to default body item of s then set isBody to true
            end try
            set p to position of t
            if cl is "image" then
                set k to "IMG|" & txt
            else
                set k to (my fmtNum(item 1 of p)) & "," & (my fmtNum(item 2 of p)) & "|" & txt
            end if
            set isSample to (txt is not "") and (sampleKeys contains {k})
            set out to out & "item" & FS & i & FS & cl & FS & isTitle & FS & isBody & FS & (my fmtNum(item 1 of p)) & FS & (my fmtNum(item 2 of p)) & FS & (my fmtNum(width of t)) & FS & (my fmtNum(height of t)) & FS & isSample & FS & txt & RS
        end repeat
    end tell
    return out
end describeSlide
'''


# Text this server last wrote into the front document, per slide:
# {"<slide number>": {"title": str, "body": str, "items": {"<item index>": str}}}.
# Saved next to the .key as a hidden JSON file whenever the deck is saved, so a
# later update can tell text the user edited in Keynote apart from text we wrote.
_doc_path: Optional[str] = None
_record: dict = {}


def record_file(key_path: str) -> str:
    folder, name = os.path.split(os.path.realpath(key_path))
    return os.path.join(folder, f".{name}.md-to-keynote.json")


def load_record(key_path: str) -> None:
    global _doc_path, _record
    _doc_path = os.path.realpath(key_path)
    try:
        with open(record_file(key_path), encoding="utf-8") as f:
            _record = json.load(f).get("slides", {})
    except (OSError, ValueError):
        _record = {}


def save_record() -> None:
    if not _doc_path:
        return
    with open(record_file(_doc_path), "w", encoding="utf-8") as f:
        json.dump({"slides": _record}, f, ensure_ascii=False, indent=1)


def remember(slide_number: int, field: str, text: str) -> None:
    entry = _record.setdefault(str(slide_number), {"items": {}})
    if field in ("title", "body", "notes"):
        entry[field] = text
    else:
        entry.setdefault("items", {})[field] = text


def shift_item_keys(mapping: dict, item_index: int) -> None:
    """item_index の項目を消したあと、それより後ろの項目番号を1つずつ詰める。"""
    for k in sorted(int(k) for k in mapping):
        if k == item_index:
            del mapping[str(k)]
        elif k > item_index:
            mapping[str(k - 1)] = mapping.pop(str(k))


def normalize(text: str) -> str:
    return text.replace("\r\n", "\n").replace("\r", "\n").rstrip()


def split_readback(result: str) -> tuple[str, str]:
    """Split a '<STATUS><FS><text><RS>' AppleScript result into (status, text)."""
    status, _, rest = result.partition(FS)
    return status, rest[:rest.rfind(RS)] if RS in rest else rest


APPLESCRIPT_TIMEOUT = 60


def run_applescript(script: str, timeout: int = APPLESCRIPT_TIMEOUT) -> str:
    try:
        result = subprocess.run(["osascript", "-e", script], capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        raise RuntimeError(
            f"Keynote did not respond within {timeout} seconds. A dialog may be open in Keynote "
            "(e.g. a save prompt, a missing-font warning, or the macOS permission prompt to control Keynote): "
            "ask the user to close it in Keynote, then retry."
        ) from None
    if result.returncode != 0:
        raise RuntimeError(result.stderr.strip() or "AppleScript failed")
    return result.stdout.rstrip("\n")


def esc(s: str) -> str:
    return s.replace("\\", "\\\\").replace('"', '\\"')


def parse_records(raw: str) -> list[list[str]]:
    return [rec.split(FS) for rec in raw.split(RS) if rec.strip("\n")]


def parse_slide(records: list[list[str]]) -> dict:
    """Turn describeSlide records (one header + its items) into a dict."""
    head = records[0]
    slide = {
        "number": int(head[1]),
        "layout": head[2],
        "title_showing": head[3] == "true",
        "body_showing": head[4] == "true",
        "notes": FS.join(head[5:]),
        "items": [],
    }
    for rec in records[1:]:
        _, idx, cls, is_title, is_body, x, y, w, h, is_sample, *rest = rec
        text = FS.join(rest)
        if is_title == "true":
            role = "title"
        elif is_body == "true":
            role = "body"
        elif text.strip() == SLIDE_NUMBER_CHAR:
            role = "slide_number"
        elif cls == "image":
            role = "image_placeholder" if is_sample == "true" else "image"
        elif cls == "table":
            role = "table"
        elif cls in ("shape", "text item"):
            if is_sample == "true":
                role = "text_slot_sample"
            elif text == "":
                role = "text_slot_empty"
            else:
                role = "text"
        else:
            role = cls
        slide["items"].append({
            "index": int(idx), "class": cls, "role": role, "text": text,
            "x": int(x), "y": int(y), "w": int(w), "h": int(h),
        })
    return slide


def describe_slide(slide_number: int) -> dict:
    raw = run_applescript(DESCRIBE_HANDLERS + f'''
    tell application "Keynote"
        return my describeSlide(slide {slide_number} of front document)
    end tell
    ''')
    return parse_slide(parse_records(raw))


def describe_all_slides() -> list[dict]:
    raw = run_applescript(DESCRIBE_HANDLERS + '''
    tell application "Keynote"
        set out to ""
        repeat with s in slides of front document
            set out to out & my describeSlide(s)
        end repeat
        return out
    end tell
    ''')
    groups: list[list[list[str]]] = []
    for rec in parse_records(raw):
        if rec[0] == "slide":
            groups.append([rec])
        else:
            groups[-1].append(rec)
    return [parse_slide(g) for g in groups]


def current_texts(s: dict) -> dict:
    """The slide's current text in the same shape as a _record entry."""
    out = {"items": {}}
    for it in s["items"]:
        if it["role"] in ("title", "body"):
            out[it["role"]] = it["text"]
        elif it["role"] not in ("image", "image_placeholder", "slide_number"):
            out["items"][str(it["index"])] = it["text"]
    if s.get("notes"):
        out["notes"] = s["notes"]
    return out


def preview(text: str, limit: int = 40) -> str:
    one_line = text.replace("\n", " / ")
    return one_line if len(one_line) <= limit else one_line[:limit] + "…"


def format_item(it: dict) -> str:
    geo = f"x={it['x']} y={it['y']} w={it['w']} h={it['h']}"
    role = it["role"]
    if role == "text_slot_sample":
        note = f'layout sample text "{preview(it["text"])}" (VISIBLE on the slide until replaced with set_text_item or removed with delete_item)'
    elif role == "text_slot_empty":
        note = "empty text slot (e.g. subtitle) — fill with set_text_item"
    elif role == "slide_number":
        note = "slide number (automatic)"
    elif role == "image_placeholder":
        note = "layout's sample photo (VISIBLE until filled by build_slides or removed with delete_item)"
    elif role == "image":
        note = f'file="{it["text"]}"' if it["text"] else ""
    elif role == "table":
        rows = it["text"].split("\n") if it["text"] else []
        note = f"{len(rows)} row(s): " + preview(it["text"].replace("\t", " | "))
    elif role in ("title", "body", "text"):
        note = f'text="{preview(it["text"])}"'
    else:
        note = ""
    return f"[{it['index']}] {role} ({it['class']}) {geo} {note}".rstrip()


def master_names() -> list[str]:
    raw = run_applescript(f'''
    tell application "Keynote"
        set out to ""
        repeat with m in master slides of front document
            set out to out & (name of m) & (character id 30)
        end repeat
        return out
    end tell
    ''')
    return [n for n in raw.split(RS) if n]


def resolve_layout(layout: str, layout_index: int) -> tuple[str, str]:
    """Return (AppleScript master slide reference, human note) for a layout given by name or 1-based index."""
    names = master_names()
    if layout_index:
        if not 1 <= layout_index <= len(names):
            raise ValueError(f"layout_index {layout_index} is out of range (1-{len(names)}). Call list_layouts().")
        return f"master slide {layout_index}", f"#{layout_index} {names[layout_index - 1]}"
    matches = [i + 1 for i, n in enumerate(names) if n == layout]
    if not matches:
        raise ValueError(f"No layout named '{layout}'. Available: " + ", ".join(f"#{i + 1} {n}" for i, n in enumerate(names)))
    note = f"#{matches[0]} {layout}"
    if len(matches) > 1:
        note += f" (note: {len(matches)} layouts share this name: " + ", ".join(f"#{m}" for m in matches) + "; pass layout_index to pick another)"
    return f"master slide {matches[0]}", note


def slides_summary() -> str:
    raw = run_applescript(f'''
    set RS to character id 30
    set FS to character id 31
    tell application "Keynote"
        tell front document
            set out to (name as string) & RS
            repeat with s in slides
                set tt to ""
                try
                    set tt to object text of default title item of s as string
                end try
                set out to out & (slide number of s) & FS & (name of base layout of s) & FS & (skipped of s) & FS & (title showing of s) & FS & tt & RS
            end repeat
            return out
        end tell
    end tell
    ''')
    recs = parse_records(raw)
    lines = [f"Document: {recs[0][0]} — {len(recs) - 1} slide(s)"]
    for num, layout, skipped, title_showing, *title in recs[1:]:
        title_text = preview(FS.join(title)) if title_showing == "true" else "(title hidden)"
        flag = " [skipped]" if skipped == "true" else ""
        lines.append(f"{num}: [{layout}] {title_text}{flag}")
    return "\n".join(lines)


def check_target_path(path: str, overwrite: bool) -> None:
    if not path.endswith(".key"):
        raise ValueError(f"path must end with .key: {path}")
    parent = os.path.dirname(path)
    if parent and not os.path.isdir(parent):
        raise ValueError(f"Folder does not exist: {parent}")
    if os.path.exists(path) and not overwrite:
        raise FileExistsError(
            f"{path} already exists. Ask the user whether to UPDATE it (open_presentation, keeps their manual edits) "
            f"or REBUILD it from scratch (call again with overwrite=true)."
        )


def close_documents_at(path: str) -> None:
    """Close (without saving) any open Keynote document backed by `path`, so it can be replaced."""
    run_applescript(f'''
    tell application "Keynote"
        repeat with d in (documents as list)
            try
                if POSIX path of (file of d as alias) is "{esc(os.path.realpath(path))}" then close d saving no
            end try
        end repeat
    end tell
    ''')


@mcp.tool(annotations=hints(read_only=False, destructive=True, idempotent=False))
def create_presentation(title: str, theme: str = "", path: str = "", overwrite: bool = False) -> str:
    """Create a new Keynote presentation. `theme` should match a theme name exactly as shown in Keynote's theme chooser (e.g. 'Basic White' / 'ベーシックホワイト'). `path` (recommended): an absolute POSIX path ending in .key — if given, the presentation is saved there immediately. If a file already exists at `path` this FAILS unless `overwrite=true`; ask the user first whether to update the existing file with open_presentation instead. NOTE: Keynote creates slide 1 automatically — use it for the first slide instead of calling add_slide."""
    if path:
        check_target_path(path, overwrite)
        if overwrite and os.path.exists(path):
            close_documents_at(path)
    props = f' with properties {{document theme:theme "{esc(theme)}"}}' if theme else ""
    layout = run_applescript(f'''
    tell application "Keynote"
        activate
        set newDoc to make new document{props}
        return name of base layout of slide 1 of newDoc
    end tell
    ''')
    global _doc_path, _record
    _doc_path, _record = None, {"1": {"items": {}}}
    msg = f"Created presentation '{title}'" + (f" with theme '{theme}'" if theme else "")
    if path:
        run_applescript(f'''
        tell application "Keynote"
            save front document in POSIX file "{esc(path)}"
        end tell
        ''')
        _doc_path = os.path.realpath(path)
        save_record()
        msg += f", saved to {path}" + (" (replaced the existing file)" if overwrite else "")
    msg += (f". Slide 1 already exists (layout: {layout}) — fill it with set_title/set_body instead of add_slide, "
            f"and change its layout with set_slide_layout if needed. The next add_slide creates slide 2.")
    return msg


@mcp.tool(annotations=hints(read_only=False, destructive=False, idempotent=True))
def open_presentation(path: str) -> str:
    """Open an existing .key file (absolute POSIX path) and make it the front document, so later tools update it in place instead of rebuilding from the theme. Returns every slide's number, layout, and title. Before changing any text, call find_text_edits to see which text the user rewrote in Keynote."""
    if not os.path.exists(path):
        raise FileNotFoundError(f"No such file: {path}")
    run_applescript(f'''
    tell application "Keynote"
        activate
        open POSIX file "{esc(path)}"
    end tell
    ''')
    load_record(path)
    return "Opened " + path + "\n" + slides_summary()


@mcp.tool(annotations=hints(read_only=True, destructive=False, idempotent=True))
def list_slides() -> str:
    """List every slide in the front document: number, layout name, and title text (or '(title hidden)')."""
    return slides_summary()


@mcp.tool(annotations=hints(read_only=False, destructive=False, idempotent=True))
def list_layouts(detail: bool = True, refresh: bool = False) -> str:
    """List the theme's layouts (master slides) with their 1-based index. With detail=true (default) each layout also reports whether its title and body placeholders are shown or hidden, its extra text slots (e.g. a subtitle — empty, or pre-filled with the layout's sample text such as 'Subtitle' / 'サブタイトル' that stays VISIBLE until replaced), its image placeholders, and any fixed text the layout itself draws (e.g. a footer — often the only difference between same-named layouts). Layouts can share a name; use the index with add_slide/set_slide_layout's `layout_index` to pick an exact one. detail=true briefly adds and removes a temporary slide per layout (about 20 seconds; cached per theme on disk — pass refresh=true after editing a custom theme's layouts) and ends with the role→layout map build_slides uses. You rarely need this: build_slides picks layouts from roles by itself."""
    if not detail:
        return "\n".join(f"#{i + 1} {n}" for i, n in enumerate(master_names()))
    infos = layout_infos(refresh=refresh)
    lines = []
    for info in infos:
        slot_desc = ", ".join(
            f'"{preview(it["text"], 20)}" sample at y={it["y"]}' if it["role"] != "text_slot_empty" else f"empty at y={it['y']}"
            for it in info["slots"]
        )
        parts = [
            f"#{info['index']} {info['name']}",
            f"title: {'shown' if info['title_showing'] else 'HIDDEN'}",
            f"body: {'shown' if info['body_showing'] else 'HIDDEN'}",
            f"extra text slots: {len(info['slots'])}" + (f" ({slot_desc})" if info["slots"] else ""),
            f"image placeholders: {info['images']}",
        ]
        if info["fixed"]:
            parts.append("fixed layout text: " + ", ".join(f'"{preview(t, 30)}"' for t in info["fixed"]))
        if info["dup"]:
            parts.append("same name as " + ", ".join(f"#{j}" for j in info["dup"]))
        lines.append(" | ".join(parts))
    rmap = role_map(infos)
    lines.append("Role map (used by build_slides): " + ", ".join(
        f"{role}=#{idx}" + (f" (substitute for {role})" if sub else "") for role, (idx, sub) in rmap.items()))
    return "\n".join(lines)


# テーマごとのレイアウト情報のキャッシュ。list_layouts の調査は一時スライドを作るので数秒かかる
_layout_cache: dict = {}


def document_theme_key() -> str:
    raw = run_applescript('''
    tell application "Keynote"
        tell front document
            set tn to ""
            try
                set tn to name of document theme
            end try
            return tn & (character id 31) & (count of master slides) & (character id 31) & width & (character id 31) & height
        end tell
    end tell
    ''')
    return raw


LAYOUT_CACHE_FILE = os.path.expanduser("~/Library/Caches/md-to-keynote/layouts.json")


def load_layout_cache() -> dict:
    try:
        with open(LAYOUT_CACHE_FILE, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def store_layout_cache(key: str, infos: list[dict]) -> None:
    try:
        data = load_layout_cache()
        data[key] = infos
        os.makedirs(os.path.dirname(LAYOUT_CACHE_FILE), exist_ok=True)
        with open(LAYOUT_CACHE_FILE, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False)
    except OSError:
        pass  # キャッシュは速さのためだけなので、書けなくても続ける


def layout_infos(refresh: bool = False) -> list[dict]:
    """テーマの全レイアウトについて、プレースホルダの表示状態、追加のテキスト枠、画像枠などを返す。
    調査に20秒ほどかかるので、テーマ名・レイアウト数・スライドサイズをキーにしてメモリとディスクにキャッシュする。"""
    key = document_theme_key()
    if not refresh:
        if key in _layout_cache:
            return _layout_cache[key]
        cached = load_layout_cache().get(key)
        if cached:
            _layout_cache[key] = cached
            return cached
    raw = run_applescript(DESCRIBE_HANDLERS + '''
    tell application "Keynote"
        tell front document
            set startCount to count of slides
            set out to ""
            try
                repeat with i from 1 to count of master slides
                    set m to master slide i
                    set s to make new slide at end with properties {base layout:m}
                    set out to out & my describeSlide(s)
                    delete s
                    set mts to text items of m
                    repeat with k from 1 to count of mts
                        set mt to item k of mts
                        set isPH to false
                        try
                            if mt is equal to default title item of m then set isPH to true
                        end try
                        try
                            if mt is equal to default body item of m then set isPH to true
                        end try
                        set out to out & "mtext" & (character id 31) & isPH & (character id 31) & (object text of mt as string) & (character id 30)
                    end repeat
                end repeat
            on error errMsg
                repeat while (count of slides) > startCount
                    delete last slide
                end repeat
                error errMsg
            end try
            return out
        end tell
    end tell
    ''')
    recs = parse_records(raw)
    groups: list[list[list[str]]] = []
    master_texts: list[list[tuple[bool, str]]] = []
    for rec in recs:
        if rec[0] == "slide":
            groups.append([rec])
            master_texts.append([])
        elif rec[0] == "mtext":
            master_texts[-1].append((rec[1] == "true", FS.join(rec[2:])))
        else:
            groups[-1].append(rec)
    names = [parse_slide(g)["layout"] for g in groups]
    infos = []
    for i, group in enumerate(groups, start=1):
        s = parse_slide(group)
        placeholder_texts = {t for is_ph, t in master_texts[i - 1] if is_ph}
        slide_texts = {it["text"] for it in s["items"]}
        fixed = []
        for is_ph, t in master_texts[i - 1]:
            if is_ph or t in placeholder_texts or t in slide_texts or not t.strip() or t.strip() == SLIDE_NUMBER_CHAR:
                continue
            if t not in fixed:
                fixed.append(t)
        title = next((it for it in s["items"] if it["role"] == "title"), None)
        infos.append({
            "index": i,
            "name": s["layout"],
            "title_showing": s["title_showing"],
            "body_showing": s["body_showing"],
            "slots": [it for it in s["items"] if it["role"] in ("text_slot_sample", "text_slot_empty", "text")],
            "images": sum(1 for it in s["items"] if it["role"] in ("image", "image_placeholder")),
            "other": sum(1 for it in s["items"] if it["role"] not in (
                "title", "body", "text", "text_slot_sample", "text_slot_empty", "image", "image_placeholder", "slide_number")),
            "title_y": title["y"] if title else None,
            "fixed": fixed,
            "dup": [j for j, n in enumerate(names, start=1) if n == s["layout"] and j != i],
        })
    _layout_cache[key] = infos
    store_layout_cache(key, infos)
    return infos


# 役割ごとの、レイアウト名に含まれやすい語（英語と日本語）
ROLE_KEYWORDS = {
    "cover": ["title", "cover", "タイトル", "表紙"],
    "section": ["section", "セクション", "中間の表紙", "chapter"],
    "body": ["bullets", "箇条書き", "本文", "body"],
    "body+image": ["bullets", "箇条書き", "本文"],
    "image": ["photo", "image", "picture", "画像", "写真"],
    "title-only": ["only", "のみ"],
    "quote": ["quote", "statement", "引用", "ステートメント"],
    "blank": ["blank", "空白"],
}
VIDEO_WORDS = ["video", "ビデオ", "動画"]
FALLBACKS = {
    "cover": ["section", "title-only", "body"],
    "section": ["title-only", "cover", "body"],
    "body": ["body+image", "title-only"],
    "body+image": ["body", "image"],
    "image": ["body+image", "body"],
    "title-only": ["section", "body"],
    "quote": ["section", "body"],
    "blank": ["title-only", "section", "body"],
    "table": ["title-only", "section", "body"],
    "code": ["title-only", "section", "body"],
}


def _has(name: str, words: list[str]) -> bool:
    low = name.lower()
    return any(w in low for w in words)


def role_score(role: str, info: dict) -> Optional[float]:
    """そのレイアウトが役割にどれだけ合うか。構造が合わなければ None。"""
    t, b, img, name = info["title_showing"], info["body_showing"], info["images"] > 0, info["name"]
    if _has(name, VIDEO_WORDS) or info["other"]:
        return None
    score = 0.0
    if role == "cover":
        if not t or img:
            return None
        if name.strip().lower() in ("title", "タイトル", "title slide") or _has(name, ["表紙", "cover"]):
            score += 10
        if info["index"] == 1:
            score += 5
        if b:
            score += 2
    elif role == "section":
        if not t or b or img:
            return None
        score += 10 if _has(name, ROLE_KEYWORDS["section"]) else 0
        score -= 5 if _has(name, ROLE_KEYWORDS["title-only"]) else 0
    elif role == "body":
        if not t or not b or img:
            return None
        score += 10 if _has(name, ROLE_KEYWORDS["body"]) else 0
        score -= 3 if _has(name, ["agenda", "議題"]) else 0
        score += 1 if info["slots"] else 0
    elif role == "body+image":
        if not t or not b or not img:
            return None
        score += 5 if _has(name, ROLE_KEYWORDS["body+image"]) else 0
    elif role == "image":
        if not t or not img:
            return None
        score += 5 if _has(name, ROLE_KEYWORDS["image"]) else 0
        score += 3 if not _has(name, ROLE_KEYWORDS["body"]) else 0
        score -= 3 if info["images"] > 1 else 0
    elif role in ("title-only", "table", "code"):
        if not t or b or img:
            return None
        score += 10 if _has(name, ROLE_KEYWORDS["title-only"]) else 0
        score -= 5 if _has(name, ROLE_KEYWORDS["section"]) else 0
        if info["title_y"] is not None:
            score += 2 if info["title_y"] < 200 else 0
    elif role == "quote":
        if not b or img:
            return None
        if not _has(name, ROLE_KEYWORDS["quote"]):
            return None
        score += 10 if _has(name, ["quote", "引用"]) else 8
    elif role == "blank":
        if t or b or img:
            return None
        score += 10 if _has(name, ROLE_KEYWORDS["blank"]) else 0
    return score


def best_layout_for(role: str, infos: list[dict]) -> Optional[int]:
    scored = [(role_score(role, info), -info["index"], info["index"]) for info in infos]
    scored = [s for s in scored if s[0] is not None]
    return max(scored)[2] if scored else None


def role_map(infos: list[dict]) -> dict:
    """役割 → (レイアウト番号, 代わりに使った役割 or None)。合うものがなければ近い役割で代用する。"""
    out = {}
    for role in ("cover", "section", "body", "body+image", "image", "title-only", "quote", "blank", "table", "code"):
        idx = best_layout_for(role, infos)
        sub = None
        if idx is None:
            for alt in FALLBACKS.get(role, []):
                idx = best_layout_for(alt, infos)
                if idx is not None:
                    sub = alt
                    break
        if idx is None:
            idx, sub = 1, "first layout"
        out[role] = (idx, sub)
    return out


@mcp.tool(annotations=hints(read_only=False, destructive=False, idempotent=False))
def add_slide(layout: str = "", layout_index: int = 0) -> str:
    """Add a new slide at the end of the presentation. Pick the layout by `layout_index` (1-based index from list_layouts — exact, even when names repeat) or by `layout` name (the first layout with that name); leave both blank for the theme's default layout."""
    if layout or layout_index:
        ref, note = resolve_layout(layout, layout_index)
        props = f" with properties {{base layout:{ref}}}"
    else:
        props, note = "", "default"
    out = run_applescript(f'''
    tell application "Keynote"
        tell front document
            make new slide at end{props}
            return (count of slides) as string
        end tell
    end tell
    ''')
    _record.setdefault(out, {"items": {}})
    return f"Added slide #{out} (layout: {note})"


def write_placeholder(slide_number: int, which: str, text: str, show: bool) -> tuple[str, str]:
    """タイトル/本文プレースホルダに書き込み、(状態, レイアウト名 or 書いた文字) を返す。
    状態は OK / SAME / HIDDEN。"""
    showing = f"{which} showing"
    item = f"default {which} item"
    result = run_applescript(f'''
    tell application "Keynote"
        tell slide {slide_number} of front document
            if not ({showing}) then
                if {"true" if show else "false"} then
                    set {showing} to true
                else
                    return "HIDDEN" & (character id 31) & (name of base layout)
                end if
            end if
            set newText to "{esc(text)}"
            considering case
                set isSame to ((object text of {item}) as string) is newText
            end considering
            if isSame then return "SAME" & (character id 31) & newText & (character id 30)
            set object text of {item} to newText
            return "OK" & (character id 31) & ((object text of {item}) as string) & (character id 30)
        end tell
    end tell
    ''')
    if result.startswith("HIDDEN"):
        return "HIDDEN", result.split(FS, 1)[1]
    status, written = split_readback(result)
    remember(slide_number, which, written)
    return status, written


def set_placeholder(slide_number: int, which: str, text: str, show: bool) -> str:
    status, detail = write_placeholder(slide_number, which, text, show)
    if status == "HIDDEN":
        return (f"NOT WRITTEN: the {which} placeholder is hidden on slide {slide_number} (layout: {detail}), so the text would not appear. "
                f"Call again with show=true to turn the {which} on, or change the layout with set_slide_layout.")
    if status == "SAME":
        return f"The {which} on slide {slide_number} already has this text; left it untouched (keeps any formatting the user applied)"
    return f"Set {which} on slide {slide_number}" + (" (turned it on)" if show else "")


@mcp.tool(annotations=hints(read_only=False, destructive=True, idempotent=True))
def set_title(slide_number: int, text: str, show: bool = False) -> str:
    """Set the slide's REAL title placeholder text. Inherits the theme's registered title font/size/color automatically — do not set font size manually. If the layout hides the title, nothing is written and the result says so; pass show=true to turn the title on and write it."""
    return set_placeholder(slide_number, "title", text, show)


@mcp.tool(annotations=hints(read_only=False, destructive=True, idempotent=True))
def set_body(slide_number: int, text: str, show: bool = False) -> str:
    """Set the slide's REAL body/bullet placeholder text. Pass items separated by newlines (\\n); Keynote applies the theme's bullet style automatically. Inherits the theme's registered body font/size/color — do not set font size manually. If the layout hides the body, nothing is written and the result says so; pass show=true to turn the body on and write it."""
    return set_placeholder(slide_number, "body", text, show)


@mcp.tool(annotations=hints(read_only=True, destructive=False, idempotent=True))
def list_slide_items(slide_number: int) -> str:
    """List every item on a slide with its 1-based item index, role, position, and size. Roles: title / body (the real placeholders — use set_title/set_body), text_slot_empty (an empty text slot such as a subtitle), text_slot_sample (a slot still holding the layout's sample text like 'Subtitle' / 'サブタイトル', which IS visible on the slide), text, image, slide_number. Also reports whether the layout's title/body are shown or hidden. Use the index with set_text_item, set_item_geometry, and delete_item; re-list after adding or deleting items because indexes shift."""
    s = describe_slide(slide_number)
    head = (f"Slide {s['number']} (layout: {s['layout']}) — title: {'shown' if s['title_showing'] else 'HIDDEN'}, "
            f"body: {'shown' if s['body_showing'] else 'HIDDEN'}")
    return "\n".join([head] + [format_item(it) for it in s["items"]])


@mcp.tool(annotations=hints(read_only=False, destructive=True, idempotent=True))
def set_text_item(slide_number: int, item_index: int, text: str) -> str:
    """Set the text of any text slot on a slide by its item index from list_slide_items — e.g. the subtitle slot (text_slot_empty or text_slot_sample). Refuses the title and body placeholders (use set_title/set_body) so a subtitle can't overwrite the title by accident. Text inherits the slot's theme style."""
    result = run_applescript(f'''
    tell application "Keynote"
        tell slide {slide_number} of front document
            set t to iWork item {item_index}
            try
                if t is equal to default title item then return "TITLE"
            end try
            try
                if t is equal to default body item then return "BODY"
            end try
            set cl to class of t as string
            if cl is not "shape" and cl is not "text item" then return "CLASS" & (character id 31) & cl
            set newText to "{esc(text)}"
            considering case
                set isSame to ((object text of t) as string) is newText
            end considering
            if isSame then return "SAME" & (character id 31) & newText & (character id 30)
            set object text of t to newText
            return "OK" & (character id 31) & ((object text of t) as string) & (character id 30)
        end tell
    end tell
    ''')
    if result == "TITLE":
        return f"NOT WRITTEN: item {item_index} on slide {slide_number} is the title placeholder. Use set_title for the title; call list_slide_items to find the subtitle slot."
    if result == "BODY":
        return f"NOT WRITTEN: item {item_index} on slide {slide_number} is the body placeholder. Use set_body instead."
    if result.startswith("CLASS"):
        return f"NOT WRITTEN: item {item_index} on slide {slide_number} is a {result.split(FS, 1)[1]}, which has no text."
    status, written = split_readback(result)
    remember(slide_number, str(item_index), written)
    if status == "SAME":
        return f"Item {item_index} on slide {slide_number} already has this text; left it untouched (keeps any formatting the user applied)"
    return f"Set text of item {item_index} on slide {slide_number}"


@mcp.tool(annotations=hints(read_only=False, destructive=False, idempotent=False))
def add_image(slide_number: int, image_path: str, x: Optional[float] = None, y: Optional[float] = None,
              width: Optional[float] = None, height: Optional[float] = None) -> str:
    """Place an image file (by absolute POSIX path) onto a slide. Without x/y/width/height it uses Keynote's default placement; pass any of them to position/size it right away (points, origin top-left; setting only width or height keeps the aspect ratio). Returns the image's item index and geometry, and warns if it overlaps the title, body, or other text so you can fix it with set_item_geometry."""
    idx = make_image(slide_number, image_path)
    if any(v is not None for v in (x, y, width, height)):
        apply_geometry(slide_number, idx, x, y, width, height)
    return report_item(slide_number, idx, "Added image")


def make_image(slide_number: int, image_path: str) -> int:
    if not os.path.exists(image_path):
        raise FileNotFoundError(f"No such image: {image_path}")
    idx = run_applescript(f'''
    tell application "Keynote"
        tell slide {slide_number} of front document
            set img to make new image with properties {{file:POSIX file "{esc(image_path)}"}}
            repeat with i from 1 to count of iWork items
                if iWork item i is equal to img then return i as string
            end repeat
            return (count of iWork items) as string
        end tell
    end tell
    ''')
    return int(idx)


def apply_geometry(slide_number: int, item_index: int, x, y, width, height) -> None:
    lines = []
    if width is not None:
        lines.append(f"set width of t to {width}")
    if height is not None:
        lines.append(f"set height of t to {height}")
    if x is not None or y is not None:
        px = "item 1 of p" if x is None else str(x)
        py = "item 2 of p" if y is None else str(y)
        lines.append(f"set p to position of t\nset position of t to {{{px}, {py}}}")
    body = "\n".join(lines)
    run_applescript(f'''
    tell application "Keynote"
        tell slide {slide_number} of front document
            set t to iWork item {item_index}
            {body}
        end tell
    end tell
    ''')


def overlaps(a: dict, b: dict) -> bool:
    return a["x"] < b["x"] + b["w"] and b["x"] < a["x"] + a["w"] and a["y"] < b["y"] + b["h"] and b["y"] < a["y"] + a["h"]


def report_item(slide_number: int, item_index: int, verb: str) -> str:
    s = describe_slide(slide_number)
    target = next(it for it in s["items"] if it["index"] == item_index)
    msg = f"{verb} on slide {slide_number}: " + format_item(target)
    hits = [it for it in s["items"]
            if it["index"] != item_index and it["role"] in ("title", "body", "text", "text_slot_sample")
            and it["text"].strip() and overlaps(target, it)]
    if hits:
        msg += "\nWARNING: overlaps " + "; ".join(format_item(it) for it in hits)
    return msg


@mcp.tool(annotations=hints(read_only=False, destructive=True, idempotent=True))
def set_item_geometry(slide_number: int, item_index: int, x: Optional[float] = None, y: Optional[float] = None,
                      width: Optional[float] = None, height: Optional[float] = None) -> str:
    """Move and/or resize an item (image, text slot, placeholder) by its index from list_slide_items. Only the values you pass change; units are points with the origin at the slide's top-left. Images keep their aspect ratio, so setting width may also change height. Returns the new geometry and warns about overlaps with text."""
    apply_geometry(slide_number, item_index, x, y, width, height)
    return report_item(slide_number, item_index, "Updated item")


@mcp.tool(annotations=hints(read_only=False, destructive=True, idempotent=False))
def delete_item(slide_number: int, item_index: int) -> str:
    """Delete an item from a slide by its index from list_slide_items (e.g. a misplaced image, or a layout sample text such as 'Subtitle' / 'サブタイトル' you don't want). For the title or body placeholder this hides it (title/body showing = off) instead of deleting it. Other items are really deleted, including empty layout text slots (Keynote's editor shows their prompt such as 'Slide Subtitle' / 'スライドのサブタイトル'). If Keynote hides the title or body along with a deleted slot, their text is restored. Indexes of later items shift."""
    result = run_applescript(f'''
    tell application "Keynote"
        tell slide {slide_number} of front document
            -- 注意：iWork item を変数に入れてから delete すると、Keynote は別の項目（タイトル）を消してしまう。
            -- 比較も削除も、毎回 iWork item {item_index} と直接書く
            try
                if iWork item {item_index} is equal to default title item then
                    set title showing to false
                    return "TITLE"
                end if
            end try
            try
                if iWork item {item_index} is equal to default body item then
                    set body showing to false
                    return "BODY"
                end if
            end try
            -- レイアウトの枠を消すと、タイトルや本文まで隠れることがあるので、消す前の状態を覚えて戻す
            set ts to title showing
            set bs to body showing
            set tt to ""
            set bt to ""
            try
                if ts then set tt to object text of default title item
            end try
            try
                if bs then set bt to object text of default body item
            end try
            delete iWork item {item_index}
            set restored to ""
            if ts and tt is not "" and not title showing then
                set title showing to true
                set object text of default title item to tt
                set restored to restored & " title"
            end if
            if bs and bt is not "" and not body showing then
                set body showing to true
                set object text of default body item to bt
                set restored to restored & " body"
            end if
            return "OK" & (character id 31) & restored
        end tell
    end tell
    ''')
    if result == "TITLE":
        return f"Hid the title placeholder on slide {slide_number}"
    if result == "BODY":
        return f"Hid the body placeholder on slide {slide_number}"
    entry = _record.get(str(slide_number), {})
    shift_item_keys(entry.get("items", {}), item_index)
    shift_item_keys(entry.get("kinds", {}), item_index)
    restored = result.partition(FS)[2].split()
    msg = f"Deleted item {item_index} from slide {slide_number}"
    if restored:
        msg += f" (Keynote hid the {' and '.join(restored)} along with it; turned it back on and restored the text)"
    return msg


@mcp.tool(annotations=hints(read_only=False, destructive=True, idempotent=False))
def delete_slide(slide_number: int) -> str:
    """Delete a slide. Later slides move up by one number."""
    out = run_applescript(f'''
    tell application "Keynote"
        tell front document
            delete slide {slide_number}
            return (count of slides) as string
        end tell
    end tell
    ''')
    for k in sorted(int(k) for k in _record):
        if k == slide_number:
            del _record[str(k)]
        elif k > slide_number:
            _record[str(k - 1)] = _record.pop(str(k))
    return f"Deleted slide {slide_number}; the deck now has {out} slide(s)"


@mcp.tool(annotations=hints(read_only=False, destructive=True, idempotent=True))
def set_slide_layout(slide_number: int, layout: str = "", layout_index: int = 0) -> str:
    """Change an existing slide's layout, by `layout_index` (exact, from list_layouts) or `layout` name. Title/body text is kept; check the result with list_slide_items, since the new layout may add sample text slots or hide the body."""
    ref, note = resolve_layout(layout, layout_index)
    run_applescript(f'''
    tell application "Keynote"
        tell front document
            set base layout of slide {slide_number} to {ref}
        end tell
    end tell
    ''')
    if str(slide_number) in _record:
        _record[str(slide_number)]["items"] = {}
        _record[str(slide_number)].pop("kinds", None)
    return f"Slide {slide_number} now uses layout {note}"


def field_label(field: str) -> str:
    return field if field in ("title", "body", "notes") else f"text item {field}"


@mcp.tool(annotations=hints(read_only=True, destructive=False, idempotent=True))
def find_text_edits() -> str:
    """Compare the front document's current text with the text this server last wrote into it (recorded when the deck was built or updated), and report every title, body, and text slot (e.g. subtitle) the user rewrote in Keynote since then, with both versions in full. Call this after open_presentation and BEFORE changing any text in an update, then ask the user, per edited slide, whether to keep their Keynote text or overwrite it with slides.md. Also reports slides that this server never wrote (e.g. added in Keynote) and recorded slides that no longer exist."""
    if not _record:
        return ("NO RECORD: there is no record of the text this plugin wrote into this deck (it was built before edit tracking, "
                "or its record file was removed), so text edited in Keynote can't be told apart from slides.md changes.")
    slides = describe_all_slides()
    edits, unrecorded = [], []
    for s in slides:
        wrote = _record.get(str(s["number"]))
        if wrote is None:
            unrecorded.append(s["number"])
            continue
        now = current_texts(s)
        fields = [f for f in ("title", "body", "notes") if f in wrote] + list(wrote.get("items", {}))
        for f in fields:
            before = wrote[f] if f in ("title", "body", "notes") else wrote["items"][f]
            if f == "notes":
                after = now.get("notes", "")
            else:
                after = now.get(f) if f in ("title", "body") else now["items"].get(f)
            if after is None:
                edits.append(f"Slide {s['number']} {field_label(f)}: REMOVED in Keynote\n  wrote: {before!r}")
            elif normalize(after) != normalize(before):
                edits.append(f"Slide {s['number']} {field_label(f)}: EDITED in Keynote\n  wrote: {before!r}\n  now:   {after!r}")
    missing = sorted(int(k) for k in _record if int(k) > len(slides))
    lines = [f"{len(edits)} text edit(s) made in Keynote since this plugin last wrote the deck." if edits
             else "No text was edited in Keynote since this plugin last wrote the deck."]
    lines += edits
    if unrecorded:
        lines.append("Slides this plugin never wrote (probably added in Keynote): " + ", ".join(map(str, unrecorded)))
    if missing:
        lines.append(f"The record covers slides up to {max(missing)} but the deck has only {len(slides)} (slides deleted in Keynote?)")
    if unrecorded or missing:
        lines.append("Slides may have been added, deleted, or reordered in Keynote, so slides.md slide N may no longer match deck slide N — confirm the mapping with the user before writing.")
    return "\n".join(lines)


@mcp.tool(annotations=hints(read_only=False, destructive=True, idempotent=True))
def accept_text_edits(slide_number: int = 0) -> str:
    """Record the slide's current text (all slides when slide_number=0) as what the plugin last wrote, so text the user chose to KEEP isn't reported by find_text_edits again. Doesn't change the slide. Takes effect on disk at the next save_presentation."""
    slides = describe_all_slides() if slide_number == 0 else [describe_slide(slide_number)]
    for s in slides:
        wrote = _record.get(str(s["number"]))
        if wrote is None:
            continue
        now = current_texts(s)
        for f in ("title", "body"):
            if f in wrote and f in now:
                wrote[f] = now[f]
        if "notes" in wrote:
            wrote["notes"] = now.get("notes", "")
        items = wrote.get("items", {})
        for f in list(items):
            if f in now["items"]:
                items[f] = now["items"][f]
            else:
                del items[f]
    target = "every slide" if slide_number == 0 else f"slide {slide_number}"
    return f"Accepted the current text of {target} as the baseline for find_text_edits"


@mcp.tool(annotations=hints(read_only=True, destructive=False, idempotent=True))
def get_slide_count() -> int:
    """Return the number of slides in the front document."""
    return int(run_applescript('tell application "Keynote" to return (count of slides of front document) as string'))


@mcp.tool(annotations=hints(read_only=False, destructive=True, idempotent=True))
def save_presentation() -> str:
    """Save the front presentation in place, to whatever path it's currently bound to (from create_presentation's `path`, open_presentation, or a prior save_as). Call this after every few slides, not just once at the end, so the file on disk stays current."""
    run_applescript('tell application "Keynote" to save front document')
    save_record()
    return "Saved"


@mcp.tool(annotations=hints(read_only=False, destructive=True, idempotent=True))
def save_as(path: str, overwrite: bool = False) -> str:
    """Save the front presentation as a .key file at the given absolute POSIX path. Fails if a file already exists there unless overwrite=true. Prefer passing `path` to create_presentation instead so the document is file-backed from the start; use this only to change the save location later."""
    check_target_path(path, overwrite)
    run_applescript(f'''
    tell application "Keynote"
        save front document in POSIX file "{esc(path)}"
    end tell
    ''')
    global _doc_path
    _doc_path = os.path.realpath(path)
    save_record()
    return f"Saved to {path}"


@mcp.tool(annotations=hints(read_only=False, destructive=True, idempotent=True))
def export_pdf(path: str) -> str:
    """Export the front presentation as a single PDF to the given absolute POSIX path. Note: PDF export has been unreliable for visual verification in some environments (pages sometimes render blank when read back) — prefer export_slide_images for checking layout."""
    script = f'''
    tell application "Keynote"
        export front document to POSIX file "{esc(path)}" as PDF
    end tell
    '''
    run_applescript(script)
    return f"Exported PDF to {path}"




@mcp.tool(annotations=hints(read_only=False, destructive=True, idempotent=False))
def export_slide_images(folder_path: str = "", slides: Optional[list[int]] = None, max_size: int = 1024) -> str:
    """Export slides as images for visual verification and return the absolute path of each requested file, in slide order. Pass `slides` (e.g. the list lint_deck suggests) to get only those paths; omit it for every slide. Leave `folder_path` blank to export into a fresh folder in the system temp directory (nothing to clean up in the project folder); there, images larger than `max_size` pixels on their long side are scaled down so reading them back costs fewer tokens (0 = keep full size)."""
    folder = folder_path or tempfile.mkdtemp(prefix="keynote-verify-")
    os.makedirs(folder, exist_ok=True)
    before = set(os.listdir(folder))
    run_applescript(f'''
    tell application "Keynote"
        export front document to POSIX file "{esc(folder)}" as slide images
    end tell
    ''', timeout=300)
    files = sorted(f for f in os.listdir(folder) if f not in before and not f.startswith("."))
    wanted = sorted(set(slides)) if slides else list(range(1, len(files) + 1))
    missing = [n for n in wanted if not 1 <= n <= len(files)]
    picked = [(n, os.path.join(folder, files[n - 1])) for n in wanted if 1 <= n <= len(files)]
    if max_size and not folder_path and picked:
        w, h = doc_size()
        if max(w, h) > max_size:
            for _, f in picked:
                subprocess.run(["sips", "-Z", str(max_size), f], capture_output=True, timeout=60)
    lines = [f"Exported {len(files)} image(s) to {folder}" + (f"; returning {len(picked)}" if slides else "")]
    lines += [f"{n}: {f}" for n, f in picked]
    if missing:
        lines.append("No such slide(s): " + ", ".join(map(str, missing)))
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# まとめて実行するツール（parse_slides / build_slides / plan_update / lint_deck）
# 決まった処理はサーバー側で行い、Claude は文章を書くことと判断に集中する。
# ---------------------------------------------------------------------------

CODE_FONT = "Menlo-Regular"
TEXT_ROLES = ("text", "text_slot_empty", "text_slot_sample")


def doc_size() -> tuple[int, int]:
    raw = run_applescript('tell application "Keynote" to return ((width of front document) as string) & "x" & ((height of front document) as string)')
    w, _, h = raw.partition("x")
    return int(float(w)), int(float(h))


def compact(obj):
    """空の値を落として、Claude に返す JSON を短くする。"""
    if isinstance(obj, dict):
        return {k: compact(v) for k, v in obj.items() if v not in ("", [], {}, None)}
    if isinstance(obj, list):
        return [compact(v) for v in obj]
    return obj


@mcp.tool(annotations=hints(read_only=True, destructive=False, idempotent=True))
def parse_slides(path: str, mode: str = "") -> str:
    """Parse a slides.md file (no Keynote needed) and return JSON: the settings, the resolved absolute `output` .key path and whether it already exists, and every slide's mode (generate/verbatim), layout directive, role (inferred when no layout is given), title, subtitle, body lines, images (absolute paths), table rows, code, speaker notes, and parse warnings. `mode` is a deck-wide mode the user gave in chat (overrides the settings; a slide's own <!-- mode --> still wins). Call this first instead of reading and interpreting slides.md yourself."""
    data = slides_parser.parse_file(path, chat_mode=mode)
    return json.dumps(compact(data), ensure_ascii=False)


def spec_role(spec: dict) -> str:
    """スライドの中身から役割を推定する（layout 指定がないとき用）。"""
    return slides_parser.infer_role({
        "number": spec["number"], "table": spec["table"], "code": spec["code"],
        "images": spec["images"], "body": [spec["body"]] if spec["body"].strip() else [],
    })


def normalize_spec(raw: dict, number: int) -> dict:
    body = raw.get("body", "")
    if isinstance(body, list):
        body = "\n".join(str(b) for b in body)
    table = [[str(c) for c in row] for row in (raw.get("table") or [])]
    width = max((len(r) for r in table), default=0)
    table = [r + [""] * (width - len(r)) for r in table]
    images = raw.get("images") or []
    if isinstance(images, str):
        images = [images]
    spec = {
        "number": number,
        "layout": str(raw.get("layout") or ""),
        "role": str(raw.get("role") or "").lower(),
        "title": str(raw.get("title") or ""),
        "subtitle": str(raw.get("subtitle") or ""),
        "body": str(body or ""),
        "images": [os.path.expanduser(str(p)) for p in images],
        "table": table,
        "code": str(raw.get("code") or "").rstrip("\n"),
        "notes": str(raw.get("notes") or ""),
    }
    if not spec["layout"] and not spec["role"]:
        spec["role"] = spec_role(spec)
    return spec


def collect_specs(source: str, slides: Optional[list[dict]]) -> tuple[list[dict], Optional[dict], list[str]]:
    """slides.md の解析結果に、Claude が渡したスライド（generate で書いた文章など）を重ねる。"""
    warnings: list[str] = []
    slides = slides or []
    if not source:
        if not slides:
            raise ValueError("Pass `source` (the slides.md path) and/or `slides`.")
        return [normalize_spec(s, i) for i, s in enumerate(slides, start=1)], None, warnings
    parsed = slides_parser.parse_file(source)
    base = {s["number"]: dict(s) for s in parsed["slides"]}
    given = set()
    for i, o in enumerate(slides, start=1):
        n = int(o.get("number") or i)
        merged = dict(base.get(n, {}))
        merged.update({k: v for k, v in o.items() if k != "number"})
        if "role" in o and "layout" not in o:
            merged["layout"] = ""
        if "layout" in o and "role" not in o:
            merged["role"] = ""
        base[n] = merged
        given.add(n)
    for s in parsed["slides"]:
        if s["mode"] == "generate" and s["number"] not in given:
            warnings.append(f"slide {s['number']} is a generate slide but no written text was passed in `slides`; built from the notes as written")
        warnings += [f"slide {s['number']}: {w}" for w in s.get("warnings", [])]
    warnings += parsed["warnings"]
    return [normalize_spec(base[n], n) for n in sorted(base)], parsed, warnings


def choose_layout(spec: dict, infos: list[dict], rmap: dict) -> tuple[int, str, Optional[str]]:
    """(レイアウト番号, 役割, 代用したときの説明) を返す。"""
    role = spec["role"] or spec_role(spec)
    if spec["layout"]:
        ls = slides_parser.resolve_layout_spec(spec["layout"])
        if ls["kind"] == "index":
            if 1 <= ls["value"] <= len(infos):
                return ls["value"], role, None
            note = f"layout #{ls['value']} doesn't exist; used the {role} layout instead"
        elif ls["kind"] == "name":
            matches = [i["index"] for i in infos if i["name"] == ls["value"]]
            if matches:
                return matches[0], role, None
            note = f"no layout named '{ls['value']}'; used the {role} layout instead"
        else:
            role, note = ls["value"], None
        idx, sub = rmap[role]
        if sub:
            note = (note + "; " if note else "") + f"theme has no {role} layout, used a {sub} layout"
        return idx, role, note
    idx, sub = rmap.get(role, rmap["body"])
    return idx, role, (f"theme has no {role} layout, used a {sub} layout" if sub else None)


def item_by_role(desc: dict, role: str) -> Optional[dict]:
    return next((it for it in desc["items"] if it["role"] == role), None)


def subtitle_slot(desc: dict, kinds: dict, height: int) -> Optional[dict]:
    """タイトルのすぐ近くにある追加のテキスト枠（サブタイトル用）を探す。"""
    for it in desc["items"]:
        if kinds.get(str(it["index"])) == "subtitle":
            return it
    title = item_by_role(desc, "title")
    if not title:
        return None
    best, best_gap = None, None
    for it in desc["items"]:
        if it["role"] not in ("text_slot_empty", "text_slot_sample"):
            continue
        gap = max(0, it["y"] - (title["y"] + title["h"]), title["y"] - (it["y"] + it["h"]))
        if gap <= height * 0.2 and (best_gap is None or gap < best_gap):
            best, best_gap = it, gap
    return best


def plan_texts(spec: dict, desc: dict, role: str, kinds: dict, height: int) -> dict:
    """タイトル・本文・サブタイトルをどこに書くかを決める。"""
    title, body, subtitle = spec["title"], spec["body"], spec["subtitle"]
    out = {"title": title, "body": body, "subtitle_item": None, "subtitle": "", "notes": []}
    # タイトルを隠すレイアウト（ステートメント、引用など）では、本文が空ならタイトルを本文に入れる
    if title and not desc["title_showing"] and desc["body_showing"] and not body:
        out["title"], out["body"] = "", title
        out["notes"].append("title text went into the body (this layout hides the title)")
        body = out["body"]
    if subtitle:
        slot = None if role == "cover" and desc["body_showing"] and not body else subtitle_slot(desc, kinds, height)
        if role == "cover" and desc["body_showing"] and not body:
            out["body"] = subtitle
        elif slot:
            out["subtitle_item"], out["subtitle"] = slot["index"], subtitle
        else:
            out["body"] = subtitle + ("\n" + body if body else "")
    else:
        slot = subtitle_slot(desc, kinds, height)
        if slot and kinds.get(str(slot["index"])) == "subtitle":
            out["subtitle_item"] = slot["index"]
    return out


def table_tsv(rows: list[list[str]]) -> str:
    return "\n".join("\t".join(r) for r in rows)


def insert_table(slide_number: int, rows: list[list[str]]) -> int:
    nrows, ncols = len(rows), max(len(r) for r in rows)
    header = 1 if nrows > 1 else 0
    sets = "\n".join(
        f'set value of cell {c + 1} of row {r + 1} to "{esc(v)}"'
        for r, row in enumerate(rows) for c, v in enumerate(row) if v != "")
    idx = run_applescript(f'''
    tell application "Keynote"
        tell slide {slide_number} of front document
            set tb to make new table with properties {{row count:{nrows}, column count:{ncols}, header row count:{header}, header column count:0, footer row count:0}}
            tell tb
                {sets}
            end tell
            repeat with i from 1 to count of iWork items
                if iWork item i is equal to tb then return i as string
            end repeat
            return (count of iWork items) as string
        end tell
    end tell
    ''')
    return int(idx)


def update_table_cells(slide_number: int, item_index: int, rows: list[list[str]]) -> None:
    sets = "\n".join(
        f'set value of cell {c + 1} of row {r + 1} to "{esc(v)}"'
        for r, row in enumerate(rows) for c, v in enumerate(row))
    run_applescript(f'''
    tell application "Keynote"
        tell iWork item {item_index} of slide {slide_number} of front document
            {sets}
        end tell
    end tell
    ''')


def write_code(slide_number: int, text: str, item_index: int = 0) -> int:
    """コードを等幅フォントのテキストボックスに書く。item_index=0 なら新しく作る。文字サイズはテーマのまま。"""
    target = f"iWork item {item_index}" if item_index else f'(make new text item with properties {{object text:"{esc(text)}"}})'
    idx = run_applescript(f'''
    tell application "Keynote"
        tell slide {slide_number} of front document
            set ti to {target}
            set object text of ti to "{esc(text)}"
            set font of object text of ti to "{CODE_FONT}"
            repeat with i from 1 to count of iWork items
                if iWork item i is equal to ti then return i as string
            end repeat
            return (count of iWork items) as string
        end tell
    end tell
    ''')
    return int(idx)


def fill_image_placeholder(slide_number: int, item_index: int, image_path: str) -> None:
    run_applescript(f'''
    tell application "Keynote"
        tell slide {slide_number} of front document
            set file name of iWork item {item_index} to POSIX file "{esc(image_path)}"
        end tell
    end tell
    ''')


def set_notes(slide_number: int, text: str) -> None:
    run_applescript(f'''
    tell application "Keynote"
        set presenter notes of slide {slide_number} of front document to "{esc(text)}"
    end tell
    ''')


def image_size(slide_number: int, item_index: int) -> tuple[float, float]:
    raw = run_applescript(f'''
    tell application "Keynote"
        tell iWork item {item_index} of slide {slide_number} of front document
            return ((width as string) & "x" & (height as string))
        end tell
    end tell
    ''')
    w, _, h = raw.partition("x")
    return float(w), float(h)


def put_image_in_box(slide_number: int, image_path: str, box: dict) -> int:
    """画像を新しく置き、box（画像枠の位置と大きさ）の中に縦横比を保って中央に収める。
    SVG で画像枠の中身を差し替えると Keynote が固まるため、その代わりに使う。"""
    idx = make_image(slide_number, image_path)
    w, h = image_size(slide_number, idx)
    scale = min(box["w"] / max(w, 1), box["h"] / max(h, 1))
    nw, nh = w * scale, h * scale
    apply_geometry(slide_number, idx, round(box["x"] + (box["w"] - nw) / 2),
                   round(box["y"] + (box["h"] - nh) / 2), round(nw), None)
    return idx


def place_blocks(slide_number: int, blocks: list[tuple[str, dict]], desc: dict, width: int, height: int) -> list[str]:
    """新しく置いた画像・表・コードを、タイトルの下の空いた場所に重ならないように並べる。"""
    notes: list[str] = []
    gap = round(height * 0.03)
    block_ids = {it["index"] for _, it in blocks}
    title = item_by_role(desc, "title")
    left = title["x"] if title and title["x"] < width * 0.3 else round(width * 0.06)
    right = width - left
    top, bottom = round(height * 0.08), height - round(height * 0.08)
    for it in desc["items"]:
        if it["index"] in block_ids:
            continue
        if it["role"] in ("title",) + TEXT_ROLES and it["y"] < height * 0.4:
            top = max(top, it["y"] + it["h"] + gap)
        if it["role"] == "slide_number" and it["y"] > height * 0.8:
            bottom = min(bottom, it["y"] - gap)
    x0, x1 = left, right
    body = item_by_role(desc, "body")
    if body and body["text"].strip():
        cw = right - left
        free_right = right - (body["x"] + body["w"]) - gap
        free_left = body["x"] - left - gap
        if free_right >= cw * 0.35:
            x0 = body["x"] + body["w"] + gap
        elif free_left >= cw * 0.35:
            x1 = body["x"] - gap
        else:
            half = (cw - gap) // 2
            apply_geometry(slide_number, body["index"], left, None, half, None)
            x0 = left + half + gap
            notes.append("narrowed the body to the left half to make room")
    rw = x1 - x0
    avail = bottom - top
    if rw < 50 or avail < 50:
        return notes + ["no free area left for images/tables/code; check this slide"]
    slot_h = (avail - gap * (len(blocks) - 1)) / len(blocks)
    for i, (kind, it) in enumerate(blocks):
        y0 = top + i * (slot_h + gap)
        if kind == "image":
            scale = min(rw / max(it["w"], 1), slot_h / max(it["h"], 1))
            w, h = it["w"] * scale, it["h"] * scale
            apply_geometry(slide_number, it["index"], round(x0 + (rw - w) / 2), round(y0 + (slot_h - h) / 2), round(w), None)
        elif kind == "table":
            nrows = max(1, len(it["text"].split("\n")))
            h = min(slot_h, nrows * height * 0.075)
            apply_geometry(slide_number, it["index"], round(x0), round(y0), round(rw), round(h))
        else:
            apply_geometry(slide_number, it["index"], round(x0), round(y0), round(rw), None)
    return notes


def fill_slide(n: int, spec: dict, role: str, width: int, height: int, update: bool = False,
               keep: Optional[set] = None) -> list[str]:
    """1枚のスライドに、タイトル・サブタイトル・本文・ノート・画像・表・コードを書き込む。"""
    keep = keep or set()
    warnings: list[str] = []
    desc = describe_slide(n)
    entry = _record.setdefault(str(n), {"items": {}})
    kinds = entry.setdefault("kinds", {})
    plan = plan_texts(spec, desc, role, kinds, height)
    warnings += plan["notes"]

    for which in ("title", "body"):
        if which in keep:
            continue
        text = plan[which]
        showing = desc[f"{which}_showing"]
        if not text and not (update and showing):
            continue
        write_placeholder(n, which, text, show=bool(text))
        if text and not showing:
            warnings.append(f"turned on the {which} placeholder, which layout '{desc['layout']}' hides")

    if plan["subtitle_item"] and "subtitle" not in keep and (plan["subtitle"] or update):
        set_text_item(n, plan["subtitle_item"], plan["subtitle"])
        kinds[str(plan["subtitle_item"])] = "subtitle"

    if "notes" not in keep and (spec["notes"] or (update and desc.get("notes"))):
        set_notes(n, spec["notes"])

    to_delete: set[int] = set()
    # 画像：レイアウトの画像枠があれば差し替え、なければ新しく置く
    present = {it["text"] for it in desc["items"] if it["role"] == "image"}
    placeholders = [it for it in desc["items"] if it["role"] == "image_placeholder"]
    # update で D2 の図が書き換わったら、古い図（d2-<ハッシュ>.svg）を新しい図に差し替える。
    # ユーザーが動かした位置と幅は引き継ぐ
    wanted = {os.path.basename(p) for p in spec["images"]}
    stale_d2 = [it for it in desc["items"] if update and it["role"] == "image"
                and slides_parser.is_d2_image(it["text"] or "") and it["text"] not in wanted]
    for path in spec["images"]:
        if not os.path.exists(path):
            warnings.append(f"image not found, skipped: {path}")
            continue
        if update and os.path.basename(path) in present:
            continue
        if stale_d2 and slides_parser.is_d2_image(path):
            old = stale_d2.pop(0)
            idx = make_image(n, path)
            apply_geometry(n, idx, old["x"], old["y"], old["w"], None)
            kinds[str(idx)] = "image"
            to_delete.add(old["index"])
            continue
        if placeholders and path.lower().endswith(".svg"):
            ph = placeholders.pop(0)
            kinds[str(put_image_in_box(n, path, ph))] = "image"
            to_delete.add(ph["index"])
        elif placeholders:
            ph = placeholders.pop(0)
            fill_image_placeholder(n, ph["index"], path)
            kinds[str(ph["index"])] = "image"
        else:
            kinds[str(make_image(n, path))] = "image+new"
    if placeholders and not update:
        to_delete |= {ph["index"] for ph in placeholders}

    ours = {kinds.get(str(it["index"])): it for it in desc["items"] if kinds.get(str(it["index"])) in ("table", "code")}
    if "table" not in keep:
        old = ours.get("table")
        rows = spec["table"]
        if rows and old and old["text"].count("\n") + 1 == len(rows) and old["text"].split("\n")[0].count("\t") + 1 == len(rows[0]):
            if old["text"] != table_tsv(rows):
                update_table_cells(n, old["index"], rows)
        elif rows:
            idx = insert_table(n, rows)
            if old:
                apply_geometry(n, idx, old["x"], old["y"], old["w"], None)
                to_delete.add(old["index"])
                kinds[str(idx)] = "table"
            else:
                kinds[str(idx)] = "table+new"
        elif old:
            to_delete.add(old["index"])
    if "code" not in keep:
        old = ours.get("code")
        if spec["code"] and old:
            if normalize(old["text"]) != normalize(spec["code"]):
                write_code(n, spec["code"], old["index"])
        elif spec["code"]:
            kinds[str(write_code(n, spec["code"]))] = "code+new"
        elif old:
            to_delete.add(old["index"])

    # 使わなかったテキスト枠（見本テキスト入り・空のもの）を消す。サブタイトルに使った枠は残す。
    # 空の枠は書き出しには写らないが、Keynote の編集画面では説明文が見えて邪魔になる
    if not update:
        to_delete |= {it["index"] for it in desc["items"]
                      if it["role"] in ("text_slot_sample", "text_slot_empty") and it["index"] != plan["subtitle_item"]}
    for idx in sorted(to_delete, reverse=True):
        delete_item(n, idx)
    # 中身のないタイトル/本文プレースホルダも隠す（編集画面に説明文が出るため）
    if not update:
        for which in ("title", "body"):
            if desc[f"{which}_showing"] and not plan[which].strip():
                hide_placeholder(n, which)

    final = describe_slide(n)
    new_blocks = [(kinds[str(it["index"])].split("+")[0], it) for it in final["items"]
                  if kinds.get(str(it["index"]), "").endswith("+new")]
    if new_blocks:
        warnings += place_blocks(n, new_blocks, final, width, height)
    for k, v in list(kinds.items()):
        kinds[k] = v.split("+")[0]
    # 記録は「いまスライドにある文字」そのもの。次の更新で Keynote 側の編集を見分けるのに使う
    known = {str(it["index"]) for it in final["items"]}
    entry["kinds"] = {k: v for k, v in kinds.items() if k in known}
    snap = current_texts(final)
    entry["items"] = {k: v for k, v in snap["items"].items() if v or k in entry["kinds"]}
    for f in ("title", "body"):
        if f in snap:
            entry[f] = snap[f]
    entry["notes"] = final.get("notes", "")
    return warnings


def hide_placeholder(slide_number: int, which: str) -> None:
    run_applescript(f'''
    tell application "Keynote"
        set {which} showing of slide {slide_number} of front document to false
    end tell
    ''')


def new_slide(layout_index: int) -> int:
    out = run_applescript(f'''
    tell application "Keynote"
        tell front document
            make new slide at end with properties {{base layout:master slide {layout_index}}}
            return (count of slides) as string
        end tell
    end tell
    ''')
    _record[out] = {"items": {}}
    return int(out)


def parse_keep(keep: Optional[list[str]]) -> dict:
    """["3", "5.body"] → {3: {"*"}, 5: {"body"}}。"*" はスライドの文字を全部残す。"""
    out: dict = {}
    for k in keep or []:
        num, _, field = str(k).partition(".")
        out.setdefault(int(num), set()).add(field or "*")
    for n, fields in out.items():
        if "*" in fields:
            out[n] = {"title", "subtitle", "body", "notes", "table", "code"}
    return out


@mcp.tool(annotations=hints(read_only=False, destructive=True, idempotent=False))
def build_slides(slides: Optional[list[dict]] = None, source: str = "", mode: str = "create", path: str = "",
                 theme: str = "", title: str = "", overwrite: bool = False, keep: Optional[list[str]] = None) -> str:
    """Build or update a whole deck in ONE call. The server picks each slide's layout from its role, writes title/subtitle/body into the theme's real placeholders, fills or removes image placeholders, places images/tables/code without overlaps, removes leftover sample text, sets speaker notes, and saves.

`source`: the slides.md path — every slide is taken from it, and `slides` entries (matched by "number") override fields, e.g. the text you wrote for generate slides. Without `source`, `slides` is the whole deck in order. Slide fields: number, layout (role / exact layout name / "#N"), role, title, subtitle, body (string with \\n or list of lines), images (absolute paths), table (list of rows; first row = header), code, notes. Roles: cover, section, body, body+image, image, title-only, quote, blank, table, code.

mode="create": makes a new deck at `path` (default: slides.md's output) with `theme` (default: slides.md's theme). Fails if the file exists unless overwrite=true — ask the user first (update vs rebuild).
mode="update": opens the deck and rewrites only text (keeps layouts, moved items, and the user's formatting on unchanged text), adds missing images, appends new slides. Run plan_update first; list fields to leave as the user edited them in `keep` ("4" = whole slide, "4.body" = one field: title/subtitle/body/notes/table/code). Never deletes slides."""
    if mode not in ("create", "update"):
        raise ValueError("mode must be 'create' or 'update'")
    specs, parsed, warnings = collect_specs(source, slides)
    target = path or (parsed["output"] if parsed else "")
    lines: list[str] = []
    deck_count = 0
    if mode == "create":
        theme = theme or (parsed["settings"]["theme"] if parsed else "")
        create_presentation(title or specs[0]["title"] or "Presentation", theme, target, overwrite)
    else:
        if target and os.path.realpath(target) != _doc_path:
            open_presentation(target)
        deck_count = get_slide_count()
    width, height = doc_size()
    infos = layout_infos()
    rmap = role_map(infos)
    names = {i["index"]: i["name"] for i in infos}
    keep_map = parse_keep(keep)
    for spec in specs:
        n = spec["number"]
        try:
            if mode == "update" and n <= deck_count:
                role = spec["role"] or spec_role(spec)
                notes = fill_slide(n, spec, role, width, height, update=True, keep=keep_map.get(n))
                lines.append(f"{n}: updated" + (" (kept: " + ", ".join(sorted(keep_map[n])) + ")" if n in keep_map else ""))
            else:
                idx, role, note = choose_layout(spec, infos, rmap)
                if mode == "create" and n == 1:
                    set_slide_layout(1, layout_index=idx)
                    m = 1
                else:
                    m = new_slide(idx)
                if m != n:
                    warnings.append(f"slides.md slide {n} became deck slide {m}")
                notes = fill_slide(m, spec, role, width, height)
                if note:
                    notes.insert(0, note)
                lines.append(f"{m}: #{idx} {names.get(idx, '')} ({role})" + (" — added" if mode == "update" else ""))
            warnings += [f"slide {n}: {w}" for w in notes]
        except Exception as e:  # 1枚の失敗で全体を止めない
            warnings.append(f"slide {n}: FAILED — {e}")
            lines.append(f"{n}: FAILED")
        if n % 4 == 0:
            run_applescript('tell application "Keynote" to save front document')
            save_record()
    save_presentation()
    total = get_slide_count()
    head = f"{'Built' if mode == 'create' else 'Updated'} {target or 'the front document'} — {total} slide(s), saved."
    out = [head] + lines
    if mode == "update" and deck_count > len(specs):
        out.append(f"The deck has slides {len(specs) + 1}-{deck_count} that the source doesn't: ask the user before delete_slide (highest number first).")
    if warnings:
        out.append("Warnings:")
        out += ["- " + w for w in warnings]
    out.append("Next: lint_deck(), then export_slide_images(slides=[...]) for the slides it lists.")
    return "\n".join(out)


def field_values(spec: Optional[dict], desc: dict, entry: Optional[dict], role: str, height: int) -> tuple[dict, dict, dict]:
    """(slides.md の新しい文字, 今の文字, 前回書いた文字) を項目ごとに返す。"""
    kinds = (entry or {}).get("kinds", {})
    items = (entry or {}).get("items", {})
    by_kind = {kinds.get(str(it["index"])): it for it in desc["items"] if str(it["index"]) in kinds}
    plan = plan_texts(spec, desc, role, kinds, height)
    new = {"title": plan["title"], "body": plan["body"], "notes": spec["notes"]}
    title, body = item_by_role(desc, "title"), item_by_role(desc, "body")
    now = {"title": title["text"] if title else "", "body": body["text"] if body else "", "notes": desc.get("notes", "")}
    rec = {} if entry is None else {f: entry[f] for f in ("title", "body", "notes") if f in entry}
    if plan["subtitle_item"]:
        slot = next(it for it in desc["items"] if it["index"] == plan["subtitle_item"])
        new["subtitle"] = plan["subtitle"]
        now["subtitle"] = "" if slot["role"] == "text_slot_sample" else slot["text"]
        if str(slot["index"]) in items:
            rec["subtitle"] = items[str(slot["index"])]
    for kind, value in (("table", table_tsv(spec["table"])), ("code", spec["code"])):
        it = by_kind.get(kind)
        if value or it:
            new[kind] = value
            now[kind] = it["text"] if it else ""
            if it and str(it["index"]) in items:
                rec[kind] = items[str(it["index"])]
            elif entry is not None and not it:
                rec[kind] = ""
    return new, now, rec


@mcp.tool(annotations=hints(read_only=False, destructive=False, idempotent=True))
def plan_update(slides: Optional[list[dict]] = None, source: str = "", path: str = "") -> str:
    """Before updating an existing deck, compare slides.md (plus any `slides` overrides, same format as build_slides) with the deck and with the text this plugin last wrote, and report per slide: unchanged, fields to update, fields EDITED IN KEYNOTE since the last build (with both versions — ask the user whether to keep or overwrite each), slides to add, and deck slides the source no longer has. Opens the deck (`path`, default: slides.md's output) if it isn't the front document. Then call build_slides(mode="update", keep=[...])."""
    specs, parsed, warnings = collect_specs(source, slides)
    target = path or (parsed["output"] if parsed else "")
    if target and os.path.realpath(target) != _doc_path:
        open_presentation(target)
    _, height = doc_size()
    deck = describe_all_slides()
    out: list[str] = []
    if not _record:
        out.append("NO RECORD: this deck has no record of what the plugin wrote, so Keynote edits can't be told apart from "
                   "slides.md changes. Every field that differs is listed as UNKNOWN: ask the user whether to overwrite or stop.")
    unchanged, added = [], []
    for spec in specs:
        n = spec["number"]
        if n > len(deck):
            added.append(n)
            continue
        entry = _record.get(str(n))
        new, now, rec = field_values(spec, deck[n - 1], entry, spec["role"] or spec_role(spec), height)
        updates, conflicts = [], []
        for f, value in new.items():
            if normalize(now.get(f, "")) == normalize(value):
                continue
            before = rec.get(f)
            if before is not None and normalize(now.get(f, "")) == normalize(before):
                updates.append(f)
            elif before is None and not _record:
                conflicts.append((f, "UNKNOWN"))
            elif before is None and not now.get(f, "").strip():
                updates.append(f)
            else:
                conflicts.append((f, "EDITED IN KEYNOTE"))
        if not updates and not conflicts:
            unchanged.append(n)
            continue
        line = f"Slide {n}:"
        if updates:
            line += " update " + ", ".join(updates)
        out.append(line)
        for f, label in conflicts:
            out.append(f"  {f}: {label}\n    keynote:   {now.get(f, '')!r}\n    slides.md: {new[f]!r}")
    if unchanged:
        out.append("Unchanged: " + ", ".join(map(str, unchanged)))
    if added:
        out.append("New slides to add at the end: " + ", ".join(map(str, added)))
    if len(deck) > len(specs):
        out.append(f"Deck slides not in the source: {len(specs) + 1}-{len(deck)} (added in Keynote, or removed from slides.md) — ask before deleting.")
    unrecorded = [s["number"] for s in deck if _record and str(s["number"]) not in _record]
    if unrecorded:
        out.append("Slides this plugin never wrote (added or reordered in Keynote?): " + ", ".join(map(str, unrecorded))
                   + " — confirm which slides.md slide maps to which deck slide before updating.")
    if warnings:
        out += ["Warnings:"] + ["- " + w for w in warnings]
    out.append('Next: ask about every EDITED/UNKNOWN field, then build_slides(mode="update", source=..., keep=["N.field", ...]).')
    return "\n".join(out)


def text_em_width(text: str) -> float:
    # 全角は約0.92em、半角は約0.55em（ヒラギノ角ゴ・Helvetica 系での実測に近い値）
    return sum(0.92 if ord(c) >= 0x2E80 else 0.55 for c in text)


def estimate_height(text: str, size: float, box_w: float) -> tuple[int, float]:
    usable = max(box_w * 0.98, size)
    lines = sum(max(1, math.ceil(text_em_width(p) * size / usable)) for p in text.split("\n"))
    return lines, lines * size * 1.3


def item_font_sizes() -> dict:
    raw = run_applescript('''
    set RS to character id 30
    set FS to character id 31
    tell application "Keynote"
        set out to ""
        repeat with s in slides of front document
            set n to slide number of s
            repeat with i from 1 to count of iWork items of s
                try
                    set sz to size of object text of iWork item i of s
                    set out to out & n & FS & i & FS & sz & RS
                end try
            end repeat
        end repeat
        return out
    end tell
    ''', timeout=120)
    return {(int(r[0]), int(r[1])): float(r[2]) for r in parse_records(raw) if len(r) >= 3}


@mcp.tool(annotations=hints(read_only=True, destructive=False, idempotent=True))
def lint_deck(max_title_chars: int = 0, max_bullets: int = 0, max_line_chars: int = 0) -> str:
    """Check every slide of the front document WITHOUT exporting images: overlapping items, items off the slide, leftover layout sample text, empty text slots (invisible in exports but shown with prompt text in Keynote's editor), unfilled image placeholders (the theme's sample photo shows), text that likely overflows its box, and text_rules limits (pass the numbers from text_rules; 0 = no limit). Ends with the short list of slides worth checking visually (cover, flagged slides, and slides with auto-placed images/tables/code) — pass it to export_slide_images(slides=[...])."""
    width, height = doc_size()
    deck = describe_all_slides()
    sizes = item_font_sizes()
    issues: dict[int, list[str]] = {}
    auto_placed = []
    for s in deck:
        n = s["number"]
        found: list[str] = []
        kinds = _record.get(str(n), {}).get("kinds", {})
        if any(v in ("image", "table", "code") for v in kinds.values()):
            auto_placed.append(n)
        visible = []
        for it in s["items"]:
            r = it["role"]
            if r == "text_slot_sample":
                found.append(f'leftover sample text "{preview(it["text"], 20)}" (item {it["index"]}) → delete_item({n}, {it["index"]})')
            if r in ("title", "body") and not it["text"].strip():
                found.append(f"empty {r} placeholder — Keynote's editor shows its prompt text → delete_item({n}, {it['index']}) hides it")
            if r == "text_slot_empty":
                found.append(f"empty text slot (item {it['index']}) — Keynote's editor shows its prompt text → delete_item({n}, {it['index']})")
            if r == "image_placeholder":
                found.append(f"unfilled image placeholder — the theme's sample photo shows (item {it['index']}) → delete_item({n}, {it['index']}) or fill it")
            if r == "slide_number":
                continue
            has_text = bool(it["text"].strip()) and r in ("title", "body", "text")
            if r in ("image", "image_placeholder", "table", "text_slot_empty") or has_text:
                visible.append(it)
            bleed = r in ("image", "image_placeholder") and it["w"] >= width * 0.9 and it["h"] >= height * 0.9
            if (r in ("image", "table") or has_text) and not bleed:
                if it["x"] < -2 or it["y"] < -2 or it["x"] + it["w"] > width + 2 or it["y"] + it["h"] > height + 2:
                    found.append(f"item {it['index']} ({r}) goes off the slide (x={it['x']} y={it['y']} w={it['w']} h={it['h']})")
            size = sizes.get((n, it["index"]))
            if has_text and size:
                lines, need = estimate_height(it["text"], size, it["w"])
                if need > it["h"] * 1.15 and lines > 1:
                    found.append(f"{r} (item {it['index']}) may overflow or be shrunk: ~{lines} lines at {size:g}pt need ~{need:.0f}pt, box is {it['h']}pt")
        # テーマが置いたテキスト枠どうし（タイトルとサブタイトルなど）の重なりはデザインなので数えない。
        # 画像・表・コードが絡む重なりだけを報告する
        def placed(x):
            return x["role"] in ("image", "image_placeholder", "table") or kinds.get(str(x["index"])) == "code"
        for i, a in enumerate(visible):
            for b in visible[i + 1:]:
                if not overlaps(a, b) or not (placed(a) or placed(b)):
                    continue
                if any(x["role"] in ("image", "image_placeholder") and x["w"] >= width * 0.9 and x["h"] >= height * 0.9 for x in (a, b)):
                    continue
                ox = min(a["x"] + a["w"], b["x"] + b["w"]) - max(a["x"], b["x"])
                oy = min(a["y"] + a["h"], b["y"] + b["h"]) - max(a["y"], b["y"])
                if ox * oy > 0.03 * min(a["w"] * a["h"], b["w"] * b["h"]):
                    found.append(f"item {a['index']} ({a['role']}) overlaps item {b['index']} ({b['role']})")
        title = item_by_role(s, "title")
        body = item_by_role(s, "body")
        if max_title_chars and title and len(title["text"]) > max_title_chars:
            found.append(f"title has {len(title['text'])} characters (limit {max_title_chars})")
        if body and body["text"].strip():
            body_lines = [l for l in body["text"].split("\n") if l.strip()]
            if max_bullets and len(body_lines) > max_bullets:
                found.append(f"body has {len(body_lines)} lines (limit {max_bullets})")
            long = [i for i, l in enumerate(body_lines, 1) if max_line_chars and len(l) > max_line_chars]
            if long:
                found.append(f"body line(s) {', '.join(map(str, long))} exceed {max_line_chars} characters")
        if found:
            issues[n] = found
    count = sum(len(v) for v in issues.values())
    out = [f"{count} issue(s) on {len(issues)} slide(s); {len(deck)} slide(s) checked." if count
           else f"No issues found on {len(deck)} slide(s)."]
    for n, found in issues.items():
        out += [f"Slide {n}: {f}" for f in found]
    check = sorted({1, *issues, *auto_placed} & set(range(1, len(deck) + 1)))[:10]
    out.append(f"Check visually: export_slide_images(slides={check})")
    return "\n".join(out)


if __name__ == "__main__":
    mcp.run()
