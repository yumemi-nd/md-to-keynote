"""
slides.md（Marp 風の Markdown）を、Keynote を使わずに決まった通りに解析するモジュール。
Claude が文章のルールを読んで毎回解釈していた処理（設定、スライドの区切り、指定コメント、
保存先、レイアウトの推定）をここに集め、pytest で確かめられるようにする。
"""
import hashlib
import os
import re
import shutil
import subprocess

ROLES = ("cover", "section", "body", "body+image", "image", "title-only", "quote", "blank", "table", "code")
SETTING_KEYS = ("mode", "theme", "output", "layout_policy", "text_rules", "assets", "color", "request")
MODES = ("generate", "verbatim")

_KEY_LINE = re.compile(r"^([A-Za-z_][A-Za-z0-9_]*)\s*:\s?(.*)$")
_DIRECTIVE = re.compile(r"^\s*(layout|mode)\s*:\s*(.*?)\s*$", re.IGNORECASE)
_BULLET = re.compile(r"^(\s*)(?:[-*+]|\d+[.)])\s+(.*)$")
_IMAGE = re.compile(r"^\s*!\[([^\]]*)\]\(\s*(<[^>]+>|[^)\s]+)(?:\s+\"[^\"]*\")?\s*\)\s*$")
_FENCE = re.compile(r"^\s*(```+|~~~+)\s*([^\s`]*)")
_TABLE_SEP = re.compile(r"^\s*\|?\s*:?-{1,}:?\s*(\|\s*:?-{1,}:?\s*)*\|?\s*$")
_INVALID_FILENAME = re.compile(r'[/:\\*?"<>|\x00-\x1f]')
D2_CACHE_DIR = os.path.expanduser(os.environ.get("MD_TO_KEYNOTE_D2_CACHE", "~/Library/Caches/md-to-keynote/d2"))
# MCP サーバーは Homebrew の PATH を持たずに起動されることがあるので、よくある場所も探す
_D2_FALLBACKS = ("/opt/homebrew/bin/d2", "/usr/local/bin/d2", os.path.expanduser("~/.local/bin/d2"))


def find_d2() -> str | None:
    found = shutil.which("d2")
    if found:
        return found
    return next((p for p in _D2_FALLBACKS if os.access(p, os.X_OK)), None)


def is_d2_image(path: str) -> bool:
    return re.fullmatch(r"d2-[0-9a-f]{12}\.svg", os.path.basename(path)) is not None


def render_d2(source: str) -> tuple[str | None, str | None]:
    """D2 のソースを SVG にして (パス, None) を返す。できなければ (None, 理由)。
    ファイル名は中身のハッシュなので、同じ図は描き直さず、update でも同じ図として扱われる。"""
    d2 = find_d2()
    if not d2:
        return None, "d2 is not installed (brew install d2); the diagram is shown as code"
    digest = hashlib.sha1(source.encode("utf-8")).hexdigest()[:12]
    out = os.path.join(D2_CACHE_DIR, f"d2-{digest}.svg")
    if os.path.exists(out):
        return out, None
    os.makedirs(D2_CACHE_DIR, exist_ok=True)
    try:
        r = subprocess.run([d2, "--pad", "20", "-", out], input=source, capture_output=True, text=True, timeout=60)
    except subprocess.TimeoutExpired:
        return None, "d2 timed out; the diagram is shown as code"
    if r.returncode != 0 or not os.path.exists(out):
        err = next((l.strip() for l in (r.stderr or "").splitlines() if "err" in l.lower()), (r.stderr or "").strip()[:200])
        return None, f"d2 failed ({err}); the diagram is shown as code"
    return out, None


def parse_settings(lines: list[str]) -> dict:
    """frontmatter の `key: value` 行を辞書にする。`#` で始まる行はコメント。
    キーのない行は、直前のキーの値の続き（複数行の request など）として扱う。"""
    settings: dict = {}
    last = None
    for line in lines:
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        m = _KEY_LINE.match(stripped)
        if m and not line[:1].isspace():
            last = m.group(1)
            settings[last] = m.group(2).strip()
        elif last:
            settings[last] = (settings[last] + "\n" + stripped).strip()
    return settings


def split_document(text: str) -> tuple[list[str], list[list[str]]]:
    """ファイル全体を (frontmatter の行, スライドごとの行) に分ける。
    コードブロックの中の `---` は区切りとみなさない。"""
    lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    front: list[str] = []
    start = 0
    first = next((i for i, l in enumerate(lines) if l.strip()), None)
    if first is not None and lines[first].strip() == "---":
        end = next((i for i in range(first + 1, len(lines)) if lines[i].strip() == "---"), None)
        if end is not None:
            front = lines[first + 1:end]
            start = end + 1
    slides: list[list[str]] = [[]]
    fence = None
    for line in lines[start:]:
        m = _FENCE.match(line)
        if fence:
            if m and m.group(1)[0] == fence[0] and len(m.group(1)) >= len(fence) and not m.group(2):
                fence = None
        elif m:
            fence = m.group(1)
        if fence is None and line.strip() == "---" and not _FENCE.match(line):
            slides.append([])
            continue
        slides[-1].append(line)
    # 空白やコメントしかないスライドは、区切りの書き方の揺れなので捨てる
    return front, [s for s in slides if _has_content(s)]


def _has_content(lines: list[str]) -> bool:
    text = re.sub(r"<!--.*?-->", "", "\n".join(lines), flags=re.S)
    if text.strip():
        return True
    # コメントだけでも layout 指定やノートがあればスライドとして扱う
    return "<!--" in "\n".join(lines)


def split_table_row(line: str) -> list[str]:
    s = line.strip()
    if s.startswith("|"):
        s = s[1:]
    if s.endswith("|") and not s.endswith("\\|"):
        s = s[:-1]
    cells = re.split(r"(?<!\\)\|", s)
    return [c.strip().replace("\\|", "|") for c in cells]


def parse_slide(lines: list[str], number: int, deck_mode: str, base_dir: str) -> dict:
    slide = {
        "number": number, "mode": deck_mode, "layout": "", "role": "",
        "title": "", "subtitle": "", "body": [], "images": [],
        "table": [], "code": "", "code_lang": "", "notes": "", "warnings": [],
    }
    notes: list[str] = []
    code_blocks: list[tuple[str, list[str]]] = []
    i = 0
    n = len(lines)
    while i < n:
        line = lines[i]
        stripped = line.strip()
        # コードブロック
        m = _FENCE.match(line)
        if m:
            fence, lang = m.group(1), m.group(2)
            body: list[str] = []
            i += 1
            while i < n:
                mm = _FENCE.match(lines[i])
                if mm and mm.group(1)[0] == fence[0] and len(mm.group(1)) >= len(fence) and not mm.group(2):
                    break
                body.append(lines[i].expandtabs(4))
                i += 1
            i += 1
            # ```d2 は図にして画像として置く。描けなければふつうのコードとして残す
            if lang.lower() == "d2":
                path, warn = render_d2("\n".join(body) + "\n")
                if path:
                    slide["images"].append(path)
                    continue
                slide["warnings"].append(warn)
            code_blocks.append((lang, body))
            continue
        # HTML コメント（指定 or スピーカーノート）。複数行にまたがってもよい
        if stripped.startswith("<!--"):
            chunk = [line]
            while "-->" not in chunk[-1] and i + 1 < n:
                i += 1
                chunk.append(lines[i])
            joined = "\n".join(chunk)
            inner = joined.split("<!--", 1)[1].rsplit("-->", 1)[0]
            d = _DIRECTIVE.match(inner) if "\n" not in inner.strip() else None
            if d:
                key, value = d.group(1).lower(), d.group(2)
                if key == "mode":
                    if value.lower() in MODES:
                        slide["mode"] = value.lower()
                    else:
                        slide["warnings"].append(f"unknown mode '{value}' (use generate or verbatim); kept {slide['mode']}")
                else:
                    slide["layout"] = value
            else:
                note = "\n".join(l.strip() for l in inner.strip("\n").split("\n")).strip()
                if note:
                    notes.append(note)
            i += 1
            continue
        if not stripped:
            i += 1
            continue
        # 表（| で始まる行が続くまとまり）
        if stripped.startswith("|"):
            rows = []
            while i < n and lines[i].strip().startswith("|"):
                if not _TABLE_SEP.match(lines[i]):
                    rows.append(split_table_row(lines[i]))
                i += 1
            if slide["table"]:
                slide["warnings"].append("only one table per slide is supported; extra table ignored")
            else:
                width = max(len(r) for r in rows)
                slide["table"] = [r + [""] * (width - len(r)) for r in rows]
            continue
        if stripped.startswith("# ") or stripped == "#":
            if not slide["title"]:
                slide["title"] = stripped[1:].strip()
            else:
                slide["body"].append(stripped[1:].strip())
            i += 1
            continue
        if stripped.startswith("## "):
            if not slide["subtitle"]:
                slide["subtitle"] = stripped[2:].strip()
            else:
                slide["body"].append(stripped[2:].strip())
            i += 1
            continue
        if stripped.startswith("#"):
            slide["body"].append(stripped.lstrip("#").strip())
            i += 1
            continue
        img = _IMAGE.match(line)
        if img:
            path = img.group(2).strip("<>")
            path = os.path.expanduser(path)
            if not os.path.isabs(path):
                path = os.path.normpath(os.path.join(base_dir, path))
            slide["images"].append(path)
            i += 1
            continue
        b = _BULLET.match(line)
        if b:
            if b.group(1).expandtabs(4) and "nested bullets are flattened" not in " ".join(slide["warnings"]):
                slide["warnings"].append("nested bullets are flattened (Keynote's AppleScript can't set bullet levels)")
            slide["body"].append(b.group(2).strip())
            i += 1
            continue
        slide["body"].append(stripped)
        i += 1
    if code_blocks:
        slide["code_lang"] = code_blocks[0][0]
        slide["code"] = "\n\n".join("\n".join(body) for _, body in code_blocks)
        if len(code_blocks) > 1:
            slide["warnings"].append(f"{len(code_blocks)} code blocks were joined into one")
    slide["notes"] = "\n\n".join(notes)
    return slide


def infer_role(slide: dict) -> str:
    """layout 指定がないスライドの役割を、中身から決める。"""
    has_body = bool(slide["body"])
    if slide["table"]:
        return "table"
    if slide["code"]:
        return "code"
    if slide["images"]:
        if has_body:
            return "body+image"
        # D2 の図だけなら、写真用の全面レイアウトではなく、表・コードと同じくタイトルの下に置く
        if all(is_d2_image(p) for p in slide["images"]):
            return "title-only"
        return "image"
    if slide["number"] == 1 and not has_body:
        return "cover"
    if not has_body:
        return "section"
    return "body"


def resolve_layout_spec(value: str) -> dict:
    """`<!-- layout: ... -->` の値を {kind, value} にする。kind は index / role / name。"""
    v = value.strip()
    if re.fullmatch(r"#\d+", v):
        return {"kind": "index", "value": int(v[1:])}
    if v.lower() in ROLES:
        return {"kind": "role", "value": v.lower()}
    return {"kind": "name", "value": v}


def safe_filename(name: str) -> str:
    name = _INVALID_FILENAME.sub("-", name).strip().strip(".")
    return name or "presentation"


def resolve_output(output: str, slides_path: str, cover_title: str) -> str:
    base_dir = os.path.dirname(os.path.abspath(slides_path))
    out = os.path.expanduser(output.strip())
    if not out:
        stem = cover_title or os.path.splitext(os.path.basename(slides_path))[0]
        out = safe_filename(stem)
    if not os.path.isabs(out):
        out = os.path.join(base_dir, out)
    if not out.endswith(".key"):
        out += ".key"
    return os.path.normpath(out)


def parse_assets(value: str, base_dir: str) -> list[str]:
    if not value or value.strip().lower() in ("none", "なし", "-"):
        return []
    out = []
    for p in value.split(","):
        p = os.path.expanduser(p.strip())
        if p:
            out.append(p if os.path.isabs(p) else os.path.normpath(os.path.join(base_dir, p)))
    return out


def parse_text(text: str, slides_path: str, chat_mode: str = "") -> dict:
    front, raw_slides = split_document(text)
    settings = parse_settings(front)
    warnings = []
    deck_mode = (chat_mode or settings.get("mode", "") or "generate").strip().lower()
    if deck_mode not in MODES:
        warnings.append(f"unknown mode '{deck_mode}' (use generate or verbatim); using generate")
        deck_mode = "generate"
    base_dir = os.path.dirname(os.path.abspath(slides_path))
    slides = [parse_slide(lines, i, deck_mode, base_dir) for i, lines in enumerate(raw_slides, start=1)]
    for s in slides:
        if s["layout"]:
            spec = resolve_layout_spec(s["layout"])
            s["role"] = spec["value"] if spec["kind"] == "role" else ""
        else:
            s["role"] = infer_role(s)
        for p in s["images"]:
            if not os.path.exists(p):
                s["warnings"].append(f"image not found: {p}")
    cover_title = slides[0]["title"] if slides else ""
    output = resolve_output(settings.get("output", ""), slides_path, cover_title)
    assets = parse_assets(settings.get("assets", ""), base_dir)
    placed = {p for s in slides for p in s["images"]}
    unknown = sorted(set(settings) - set(SETTING_KEYS))
    if unknown:
        warnings.append("unknown settings ignored: " + ", ".join(unknown))
    if not settings.get("theme", "").strip():
        warnings.append("theme is blank: ask the user which Keynote theme to use")
    return {
        "source": os.path.abspath(slides_path),
        "settings": {k: settings.get(k, "") for k in SETTING_KEYS},
        "mode": deck_mode,
        "output": output,
        "output_exists": os.path.exists(output),
        "assets_unplaced": [a for a in assets if a not in placed],
        "slide_count": len(slides),
        "generate_slides": [s["number"] for s in slides if s["mode"] == "generate"],
        "slides": slides,
        "warnings": warnings,
    }


def parse_file(path: str, chat_mode: str = "") -> dict:
    path = os.path.expanduser(path)
    with open(path, encoding="utf-8") as f:
        return parse_text(f.read(), path, chat_mode)
