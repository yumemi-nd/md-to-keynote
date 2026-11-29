import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "mcp-server"))

import slides_parser as p  # noqa: E402

DOC = """---
# コメント行は無視する
mode: verbatim
theme: ベーシックホワイト
output:
request: 新人向けの説明
  2行目も request の続き
---

# 表紙のタイトル
## サブタイトル
<!-- 表紙のノート -->

---
<!-- layout: section -->
<!-- mode: generate -->
# 章

---
# 箇条書き
- 一つ目
  - 入れ子
* 二つ目
1. 三つ目
ふつうの文

---
# 表
| A | B |
|---|---|
| 1 | x \\| y |
| 2 |

---
# コード
```python
a = 1
---
b = 2
```

<!--
複数行の
ノート
-->

---
# 画像
![ロゴ](img/logo.png)
- 説明
"""


def parse(text=DOC, path="/tmp/deck/slides.md", **kw):
    return p.parse_text(text, path, **kw)


def test_settings_and_multiline_request():
    data = parse()
    assert data["settings"]["mode"] == "verbatim"
    assert data["settings"]["theme"] == "ベーシックホワイト"
    assert data["settings"]["request"] == "新人向けの説明\n2行目も request の続き"
    assert data["warnings"] == []


def test_blank_output_uses_cover_title_next_to_slides_md():
    assert parse()["output"] == "/tmp/deck/表紙のタイトル.key"


def test_relative_output_and_extension():
    text = DOC.replace("output:", "output: out/deck")
    assert parse(text)["output"] == "/tmp/deck/out/deck.key"


def test_code_fence_hides_separator_and_slide_count():
    data = parse()
    assert data["slide_count"] == 6
    code = data["slides"][4]
    assert code["code"] == "a = 1\n---\nb = 2"
    assert code["code_lang"] == "python"
    assert code["role"] == "code"
    assert code["notes"] == "複数行の\nノート"


def test_cover_subtitle_and_notes():
    cover = parse()["slides"][0]
    assert (cover["title"], cover["subtitle"], cover["notes"], cover["role"]) == ("表紙のタイトル", "サブタイトル", "表紙のノート", "cover")


def test_directives_override_mode_and_layout():
    s = parse()["slides"][1]
    assert (s["mode"], s["layout"], s["role"]) == ("generate", "section", "section")
    assert parse()["generate_slides"] == [2]


def test_chat_mode_overrides_settings_but_not_slide_directive():
    data = parse(chat_mode="generate")
    assert data["slides"][0]["mode"] == "generate"
    assert data["slides"][1]["mode"] == "generate"


def test_bullets_flattened_with_warning():
    s = parse()["slides"][2]
    assert s["body"] == ["一つ目", "入れ子", "二つ目", "三つ目", "ふつうの文"]
    assert any("flattened" in w for w in s["warnings"])
    assert s["role"] == "body"


def test_table_rows_padded_and_escaped_pipe():
    s = parse()["slides"][3]
    assert s["table"] == [["A", "B"], ["1", "x | y"], ["2", ""]]
    assert s["role"] == "table"


def test_image_path_resolved_and_missing_warned():
    s = parse()["slides"][5]
    assert s["images"] == ["/tmp/deck/img/logo.png"]
    assert s["role"] == "body+image"
    assert any("image not found" in w for w in s["warnings"])


def test_no_slides_only_settings():
    data = parse("---\ntheme: Basic White\nrequest: 何か\n---\n")
    assert data["slide_count"] == 0 and data["output"] == "/tmp/deck/slides.key"


def test_layout_spec_kinds():
    assert p.resolve_layout_spec("#5") == {"kind": "index", "value": 5}
    assert p.resolve_layout_spec("Body+Image") == {"kind": "role", "value": "body+image"}
    assert p.resolve_layout_spec("タイトルと本文") == {"kind": "name", "value": "タイトルと本文"}


def test_role_inference():
    base = {"number": 2, "body": [], "images": [], "table": [], "code": ""}
    assert p.infer_role(base) == "section"
    assert p.infer_role(dict(base, number=1)) == "cover"
    assert p.infer_role(dict(base, images=["a.png"])) == "image"
    assert p.infer_role(dict(base, images=["/c/d2-0123456789ab.svg"])) == "title-only"
    assert p.infer_role(dict(base, body=["x"])) == "body"


def test_unknown_mode_and_settings_warn():
    data = parse("---\nmode: fancy\nfoo: 1\ntheme: X\n---\n# A\n")
    assert data["mode"] == "generate"
    assert any("unknown mode" in w for w in data["warnings"])
    assert any("foo" in w for w in data["warnings"])


D2_DOC = "---\ntheme: X\n---\n# 図\n- 説明\n\n```d2\nA -> B: 呼ぶ\n```\n"


def test_d2_block_becomes_image(tmp_path, monkeypatch):
    if not p.find_d2():
        import pytest
        pytest.skip("d2 is not installed")
    monkeypatch.setattr(p, "D2_CACHE_DIR", str(tmp_path))
    s = parse(D2_DOC)["slides"][0]
    assert s["code"] == "" and len(s["images"]) == 1
    assert s["images"][0].startswith(str(tmp_path)) and s["images"][0].endswith(".svg")
    assert os.path.exists(s["images"][0])
    assert s["role"] == "body+image" and not s["warnings"]
    # 同じ図は同じファイル（update で二重に置かれない）
    assert parse(D2_DOC)["slides"][0]["images"] == s["images"]


def test_d2_missing_falls_back_to_code(monkeypatch):
    monkeypatch.setattr(p, "find_d2", lambda: None)
    s = parse(D2_DOC)["slides"][0]
    assert s["images"] == [] and s["code"] == "A -> B: 呼ぶ" and s["code_lang"] == "d2"
    assert s["role"] == "code"
    assert any("d2 is not installed" in w for w in s["warnings"])


def test_d2_syntax_error_falls_back_to_code(tmp_path, monkeypatch):
    if not p.find_d2():
        import pytest
        pytest.skip("d2 is not installed")
    monkeypatch.setattr(p, "D2_CACHE_DIR", str(tmp_path))
    s = parse("# 図\n```d2\nA -> {\n```\n")["slides"][0]
    assert s["images"] == [] and s["code"] == "A -> {"
    assert any("d2 failed" in w for w in s["warnings"])
