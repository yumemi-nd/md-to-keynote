import os
import subprocess

import pytest

from conftest import FS, RS, item_rec, server, slide_rec


def info(index, name, t, b, slots=0, images=0, title_y=45, other=0):
    return {"index": index, "name": name, "title_showing": t, "body_showing": b,
            "slots": [{"role": "text_slot_empty", "y": 100, "text": ""}] * slots,
            "images": images, "other": other, "title_y": title_y if t else None, "fixed": [], "dup": []}


# 実機の「ベーシックホワイト」の list_layouts 結果を写したもの
BASIC_WHITE = [
    info(1, "タイトル", True, True, 1, title_y=200), info(2, "タイトル&画像", True, True, 1, 1),
    info(3, "タイトル&画像（代替）", True, True, 0, 1), info(4, "タイトル&箇条書き", True, True, 1),
    info(5, "箇条書き", False, True), info(6, "タイトル、箇条書き、画像", True, True, 1, 1),
    info(7, "タイトル、箇条書き、ライブビデオ（小）", True, True, 1), info(8, "タイトル、箇条書き、ライブビデオ（大）", True, True, 1),
    info(9, "セクション", True, False, title_y=300), info(10, "タイトルのみ", True, False, 1),
    info(11, "議題", True, True, 1), info(12, "ステートメント", False, True), info(13, "ビッグファクト", False, True, 1),
    info(14, "引用", False, True, 1), info(15, "画像（3点）", False, False, 0, 3), info(16, "写真", False, False, 0, 1),
    info(17, "空白", False, False),
]


def test_role_map_basic_white():
    rmap = server.role_map(BASIC_WHITE)
    got = {role: idx for role, (idx, _) in rmap.items()}
    assert got == {"cover": 1, "section": 9, "body": 4, "body+image": 6, "image": 2, "title-only": 10,
                   "quote": 14, "blank": 17, "table": 10, "code": 10}
    assert all(sub is None for _, sub in rmap.values())


def test_role_map_substitutes_when_missing():
    infos = [info(1, "Title", True, True), info(2, "Title & Bullets", True, True)]
    rmap = server.role_map(infos)
    assert rmap["body+image"] == (2, "body")
    assert rmap["blank"][1] is not None


def test_choose_layout_by_index_name_and_unknown():
    rmap = server.role_map(BASIC_WHITE)
    spec = server.normalize_spec({"title": "x", "layout": "#12"}, 3)
    assert server.choose_layout(spec, BASIC_WHITE, rmap)[0] == 12
    spec = server.normalize_spec({"title": "x", "layout": "議題"}, 3)
    assert server.choose_layout(spec, BASIC_WHITE, rmap)[0] == 11
    spec = server.normalize_spec({"title": "x", "body": "a", "layout": "存在しない"}, 3)
    idx, role, note = server.choose_layout(spec, BASIC_WHITE, rmap)
    assert (idx, role) == (4, "body") and "no layout named" in note


def slide(items, title_showing=True, body_showing=True, notes=""):
    out = []
    for i, (role, x, y, w, h, text) in enumerate(items, start=1):
        cls = "image" if role.startswith("image") else ("table" if role == "table" else "text item")
        out.append({"index": i, "class": cls, "role": role, "text": text, "x": x, "y": y, "w": w, "h": h})
    return {"number": 1, "layout": "L", "title_showing": title_showing, "body_showing": body_showing,
            "notes": notes, "items": out}


def spec(**kw):
    return server.normalize_spec(kw, 2)


def test_plan_texts_subtitle_slot_below_title():
    d = slide([("title", 50, 40, 900, 80, ""), ("text_slot_sample", 50, 125, 900, 50, "Subtitle"),
               ("body", 50, 200, 900, 400, "")])
    plan = server.plan_texts(spec(title="T", subtitle="S", body="a"), d, "body", {}, 768)
    assert (plan["subtitle_item"], plan["subtitle"], plan["body"]) == (2, "S", "a")


def test_plan_texts_cover_subtitle_goes_to_body():
    d = slide([("title", 50, 200, 900, 120, ""), ("body", 50, 330, 900, 60, ""), ("text_slot_empty", 50, 330, 900, 50, "")])
    plan = server.plan_texts(spec(title="T", subtitle="S"), d, "cover", {}, 768)
    assert plan["body"] == "S" and plan["subtitle_item"] is None


def test_plan_texts_no_slot_prepends_subtitle_to_body():
    d = slide([("title", 50, 40, 900, 80, ""), ("body", 50, 200, 900, 400, "")])
    plan = server.plan_texts(spec(title="T", subtitle="S", body="a\nb"), d, "body", {}, 768)
    assert plan["body"] == "S\na\nb"


def test_plan_texts_hidden_title_moves_into_body():
    d = slide([("body", 50, 200, 900, 400, "")], title_showing=False)
    plan = server.plan_texts(spec(title="大きな一言"), d, "quote", {}, 768)
    assert (plan["title"], plan["body"]) == ("", "大きな一言")
    assert plan["notes"]


def test_parse_keep():
    keep = server.parse_keep(["3", "5.body", "5.notes"])
    assert keep[5] == {"body", "notes"}
    assert "title" in keep[3] and "table" in keep[3]


def test_collect_specs_merges_overrides(tmp_path):
    md = tmp_path / "slides.md"
    md.write_text("---\ntheme: X\n---\n# A\n- メモ\n\n---\n<!-- mode: verbatim -->\n# B\n- そのまま\n", encoding="utf-8")
    specs, parsed, warnings = server.collect_specs(str(md), [{"number": 1, "title": "書いたタイトル", "body": ["一", "二"]}])
    assert specs[0]["title"] == "書いたタイトル" and specs[0]["body"] == "一\n二"
    assert specs[1]["body"] == "そのまま"
    assert parsed["output"].endswith("A.key")
    assert not any("generate slide" in w for w in warnings)
    _, _, warnings = server.collect_specs(str(md), [])
    assert any("slide 1 is a generate slide" in w for w in warnings)


class Calls(list):
    def hook(self, name, result=None):
        def fn(*args, **kwargs):
            self.append((name,) + args)
            return result(*args) if callable(result) else result
        return fn


@pytest.fixture
def fake(monkeypatch, osa):
    """fill_slide が使う Keynote 操作を差し替え、呼ばれた順に記録する。"""
    calls = Calls()
    for name, result in [("write_placeholder", ("OK", "")), ("set_text_item", "ok"), ("set_notes", None),
                         ("fill_image_placeholder", None), ("make_image", 9), ("insert_table", 8),
                         ("write_code", 7), ("delete_item", "ok"), ("apply_geometry", None),
                         ("update_table_cells", None), ("hide_placeholder", None)]:
        monkeypatch.setattr(server, name, calls.hook(name, result))
    return calls


def test_fill_slide_create_writes_everything(monkeypatch, fake, tmp_path):
    img = tmp_path / "a.png"
    img.write_bytes(b"x")
    before = slide([("title", 50, 40, 900, 80, ""), ("text_slot_sample", 50, 125, 900, 50, "Subtitle"),
                    ("body", 50, 200, 900, 400, ""), ("image_placeholder", 500, 200, 400, 400, "sample.jpg"),
                    ("text_slot_sample", 50, 700, 900, 40, "Footer"), ("text_slot_empty", 50, 740, 900, 20, "")])
    after = slide([("title", 50, 40, 900, 80, "T"), ("text", 50, 125, 900, 50, "S"),
                   ("body", 50, 200, 400, 400, "a"), ("image", 500, 200, 400, 400, "a.png"),
                   ("table", 0, 0, 300, 200, "h\n1")], notes="N")
    monkeypatch.setattr(server, "insert_table", fake.hook("insert_table", 5))
    descs = iter([before, after])
    monkeypatch.setattr(server, "describe_slide", lambda n: next(descs))
    s = server.normalize_spec({"title": "T", "subtitle": "S", "body": "a", "images": [str(img)],
                               "table": [["h"], ["1"]], "notes": "N"}, 2)
    warnings = server.fill_slide(2, s, "body+image", 1024, 768)
    names = [c[0] for c in fake]
    assert ("write_placeholder", 2, "title", "T") in [c[:4] for c in fake]
    assert ("set_text_item", 2, 2, "S") in fake
    assert ("set_notes", 2, "N") in fake
    assert ("fill_image_placeholder", 2, 4, str(img)) in fake
    assert "make_image" not in names  # 画像枠があるので新しく置かない
    # 使わなかった枠（見本入り・空）を後ろから消す。サブタイトルに使った枠は残す
    assert [c for c in fake if c[0] == "delete_item"] == [("delete_item", 2, 6), ("delete_item", 2, 5)]
    assert "apply_geometry" in names  # 新しい表を空いた場所に置く
    entry = server._record["2"]
    assert entry["title"] == "T" and entry["notes"] == "N"
    assert entry["kinds"]["2"] == "subtitle" and entry["kinds"]["5"] == "table"
    assert warnings == []


def test_fill_slide_hides_empty_placeholders(monkeypatch, fake):
    d = slide([("title", 50, 40, 900, 80, ""), ("body", 50, 200, 900, 400, "")])
    monkeypatch.setattr(server, "describe_slide", lambda n: d)
    server.fill_slide(4, server.normalize_spec({"title": "章"}, 4), "section", 1024, 768)
    assert ("hide_placeholder", 4, "body") in fake
    assert ("hide_placeholder", 4, "title") not in fake


def test_fill_slide_update_keeps_fields_and_existing_images(monkeypatch, fake, tmp_path):
    img = tmp_path / "a.png"
    img.write_bytes(b"x")
    server._record["3"] = {"title": "old", "body": "mine", "items": {"2": "h\t1"}, "kinds": {"2": "table"}}
    d = slide([("title", 50, 40, 900, 80, "old"), ("table", 50, 200, 900, 200, "h\t1"),
               ("body", 50, 500, 900, 100, "mine"), ("image", 600, 300, 200, 200, "a.png")])
    monkeypatch.setattr(server, "describe_slide", lambda n: d)
    s = server.normalize_spec({"title": "new", "body": "theirs", "images": [str(img)], "table": [["h", "2"]]}, 3)
    server.fill_slide(3, s, "body", 1024, 768, update=True, keep={"body"})
    assert ("write_placeholder", 3, "title", "new") in [c[:4] for c in fake]
    assert not any(c[0] == "write_placeholder" and c[2] == "body" for c in fake)
    assert ("update_table_cells", 3, 2, [["h", "2"]]) in fake
    assert not any(c[0] in ("make_image", "fill_image_placeholder", "delete_item", "hide_placeholder") for c in fake)


def test_fill_slide_update_replaces_changed_d2_diagram(monkeypatch, fake, tmp_path):
    new = tmp_path / "d2-bbbbbbbbbbbb.svg"
    new.write_bytes(b"x")
    keep = tmp_path / "photo.png"
    keep.write_bytes(b"x")
    server._record["2"] = {"title": "T", "items": {}}
    d = slide([("title", 50, 40, 900, 80, "T"), ("image", 300, 250, 500, 300, "d2-aaaaaaaaaaaa.svg"),
               ("image", 800, 600, 100, 100, "logo.png")])
    monkeypatch.setattr(server, "describe_slide", lambda n: d)
    s = server.normalize_spec({"title": "T", "images": [str(new), str(keep)]}, 2)
    server.fill_slide(2, s, "image", 1024, 768, update=True)
    # 古い図を消し、新しい図をユーザーが動かした位置・幅で置く。ほかの画像には触らない
    assert ("make_image", 2, str(new)) in fake
    assert ("apply_geometry", 2, 9, 300, 250, 500, None) in fake
    assert ("delete_item", 2, 2) in fake
    assert ("delete_item", 2, 3) not in fake


def test_fill_slide_puts_svg_in_placeholder_box_instead_of_filling(monkeypatch, fake, tmp_path):
    svg = tmp_path / "d2-cccccccccccc.svg"
    svg.write_bytes(b"x")
    d = slide([("title", 50, 40, 900, 80, ""), ("image_placeholder", 500, 200, 400, 400, "sample.jpg")])
    monkeypatch.setattr(server, "describe_slide", lambda n: d)
    monkeypatch.setattr(server, "image_size", lambda n, i: (200, 100))
    s = server.normalize_spec({"title": "T", "images": [str(svg)]}, 2)
    server.fill_slide(2, s, "image", 1024, 768)
    # SVG で画像枠を差し替えると Keynote が固まるので、新しく置いて枠に収め、枠は消す
    assert not any(c[0] == "fill_image_placeholder" for c in fake)
    assert ("make_image", 2, str(svg)) in fake
    assert ("apply_geometry", 2, 9, 500, 300, 400, None) in fake
    assert ("delete_item", 2, 2) in fake


def test_lint_deck_reports_problems(osa):
    server._record = {"2": {"items": {}, "kinds": {"4": "table"}}}
    osa.queue("1024x768",
              slide_rec(1, "Title") + item_rec(1, "text item", 50, 40, 900, 80, "とても長いタイトルです", title=True)
              + item_rec(2, "shape", 50, 130, 900, 40, "Subtitle", sample=True)
              + slide_rec(2, "Bullets") + item_rec(1, "text item", 50, 40, 900, 80, "表", title=True)
              + item_rec(2, "text item", 50, 150, 900, 200, "\n".join("abcdefghij" * 3 for _ in range(6)), body=True)
              + item_rec(3, "image", 500, 300, 400, 300, "sample.jpg", sample=True)
              + item_rec(4, "table", 100, 600, 900, 300, "h\t1"),
              FS.join(["2", "2", "40"]) + RS)
    out = server.lint_deck(max_title_chars=5, max_bullets=5, max_line_chars=20)
    assert 'leftover sample text "Subtitle"' in out
    assert "title has 11 characters (limit 5)" in out
    assert "unfilled image placeholder" in out
    assert "item 2 (body) overlaps item 3 (image_placeholder)" in out
    assert "item 4 (table) goes off the slide" in out
    assert "body has 6 lines (limit 5)" in out
    assert "may overflow" in out
    assert "Check visually: export_slide_images(slides=[1, 2])" in out


def test_lint_reports_empty_slot_and_its_overlap(osa):
    server._record = {"1": {"items": {}, "kinds": {"3": "code"}}}
    osa.queue("1024x768",
              slide_rec(1, "Title Only") + item_rec(1, "text item", 50, 40, 900, 80, "T", title=True)
              + item_rec(2, "shape", 50, 120, 900, 50)
              + item_rec(3, "text item", 50, 150, 900, 200, "print(1)"), "")
    out = server.lint_deck()
    assert "empty text slot (item 2)" in out and "delete_item(1, 2)" in out
    assert "item 2 (text_slot_empty) overlaps item 3 (text)" in out


def test_lint_ignores_theme_text_overlaps(osa):
    osa.queue("1024x768",
              slide_rec(1, "Title") + item_rec(1, "text item", 50, 40, 900, 100, "T", title=True)
              + item_rec(2, "shape", 50, 120, 900, 50, "S"), "")
    assert server.lint_deck().startswith("No issues found")


def test_export_slide_images_filters(osa, tmp_path, monkeypatch):
    def export(script):
        for i in range(1, 4):
            (tmp_path / f"d.{i:03}.png").write_bytes(b"x")
        return ""
    osa.queue(export)
    out = server.export_slide_images(folder_path=str(tmp_path), slides=[3, 1, 9])
    lines = out.splitlines()
    assert lines[0] == f"Exported 3 image(s) to {tmp_path}; returning 2"
    assert lines[1].endswith("d.001.png") and lines[2].endswith("d.003.png")
    assert lines[3] == "No such slide(s): 9"


def test_run_applescript_timeout(monkeypatch):
    def slow(*a, **kw):
        raise subprocess.TimeoutExpired(cmd="osascript", timeout=1)
    monkeypatch.setattr(subprocess, "run", slow)
    with pytest.raises(RuntimeError, match="dialog may be open"):
        server.run_applescript("x", timeout=1)


def test_describe_parses_notes_table_and_placeholder(osa):
    osa.queue(FS.join(["slide", "1", "Photo", "true", "true", "ノート\n2行目"]) + RS
              + item_rec(1, "image", 0, 0, 10, 10, "sample.jpg", sample=True)
              + item_rec(2, "table", 0, 0, 10, 10, "a\tb\n1\t2"))
    d = server.describe_slide(1)
    assert d["notes"] == "ノート\n2行目"
    assert [it["role"] for it in d["items"]] == ["image_placeholder", "table"]
    assert server.current_texts(d) == {"items": {"2": "a\tb\n1\t2"}, "notes": "ノート\n2行目"}
