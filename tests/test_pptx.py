"""liv import of a .pptx: a synthetic presentation, written here with zipfile, read with the standard library and
mapped onto the templates (order, hidden slides, notes word for word, levels, crops, pictures in the figure cache with
nothing linked, sections, the template each slide gets); foreign files are refused and never executed; the written
deck loads, lints, takes an op and round-trips through Deck.save()."""
import io
import json
import zipfile
from pathlib import Path

import pytest
from PIL import Image

from liv import cache, cli, figs, importer, ops, pptx, yamlio
from liv.model import Deck

EMU = 12700
NS = ('xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" '
      'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships" '
      'xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main"')
REL = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
K = 960 / 720                                   # the page is 720 x 405 pt: everything scales by 4/3


def import_mapped(source, out, figures_dir=None):
    """The template-mapping import (``liv import --map``): these tests check how slides land on the templates."""
    return importer.import_file(source, out, figures_dir, mapping=True)


def emu(v: float) -> int:
    return int(round(v * EMU))


def xfrm(box) -> str:
    if box is None:
        return ""
    x, y, w, h = box
    return f'<a:xfrm><a:off x="{emu(x)}" y="{emu(y)}"/><a:ext cx="{emu(w)}" cy="{emu(h)}"/></a:xfrm>'


def para(text: str, lvl: int = 0, sz: float | None = None, bold: bool = False, extra: str = "", spacing: str = "") -> str:
    rpr = f'<a:rPr lang="en"{f" sz={chr(34)}{int(sz * 100)}{chr(34)}" if sz else ""}{" b=" + chr(34) + "1" + chr(34) if bold else ""}/>'
    runs = "".join(f"<a:r>{rpr}<a:t>{part}</a:t></a:r>" + ("<a:br/>" if k < len(text.split("|")) - 1 else "")
                   for k, part in enumerate(text.split("|")))
    ppr = f'<a:pPr lvl="{lvl}"><a:lnSpc>{spacing}</a:lnSpc></a:pPr>' if spacing else f'<a:pPr lvl="{lvl}"/>'
    return f'<a:p>{ppr}{runs}{extra}</a:p>'


def sp(name: str, paras: str, box=None, ph: str | None = None, zero: bool = False) -> str:
    nv = f"<p:nvPr>{ph or ''}</p:nvPr>"
    body_pr = '<a:bodyPr lIns="0" tIns="0" rIns="0" bIns="0"/>' if zero else "<a:bodyPr/>"
    return (f'<p:sp><p:nvSpPr><p:cNvPr id="2" name="{name}"/><p:cNvSpPr/>{nv}</p:nvSpPr>'
            f'<p:spPr>{xfrm(box)}</p:spPr><p:txBody>{body_pr}<a:lstStyle/>{paras}</p:txBody></p:sp>')


def pic(name: str, rid: str, box, crop: str = "", descr: str = "", decorative: bool = False, link: bool = False) -> str:
    deco = ('<a:extLst><a:ext uri="{C183D7F6-B498-43B3-948B-1728B52AA6E4}"><adec:decorative '
            'xmlns:adec="http://schemas.microsoft.com/office/drawing/2017/decorative" val="1"/></a:ext></a:extLst>') if decorative else ""
    blip = f'<a:blip r:link="{rid}"/>' if link else f'<a:blip r:embed="{rid}"/>'
    return (f'<p:pic><p:nvPicPr><p:cNvPr id="3" name="{name}" descr="{descr}">{deco}</p:cNvPr><p:cNvPicPr/><p:nvPr/></p:nvPicPr>'
            f'<p:blipFill>{blip}{crop}<a:stretch><a:fillRect/></a:stretch></p:blipFill>'
            f'<p:spPr>{xfrm(box)}<a:prstGeom prst="rect"/></p:spPr></p:pic>')


def slide_xml(body: str, hidden: bool = False) -> str:
    return (f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?><p:sld {NS}{" show=" + chr(34) + "0" + chr(34) if hidden else ""}>'
            f'<p:cSld><p:spTree><p:nvGrpSpPr><p:cNvPr id="1" name=""/><p:cNvGrpSpPr/><p:nvPr/></p:nvGrpSpPr><p:grpSpPr/>'
            f'{body}</p:spTree></p:cSld></p:sld>')


def rels(items: list[tuple[str, str, str]], external: tuple = ()) -> str:
    rows = "".join(f'<Relationship Id="{i}" Type="{REL}/{t}" Target="{target}"{" TargetMode=" + chr(34) + "External" + chr(34) if i in external else ""}/>'
                   for i, t, target in items)
    return f'<?xml version="1.0" encoding="UTF-8"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">{rows}</Relationships>'


def png(color, size=(400, 300)) -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", size, color).save(buffer, "PNG")
    return buffer.getvalue()


def tiff() -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", (200, 150), "green").save(buffer, "TIFF")
    return buffer.getvalue()


NOTES = "  Indented first line\n\nDouble  spaces\tand a tab_x000B_after a vertical tab_x0001_"
NOTES_READ = "  Indented first line\n\nDouble  spaces\tand a tab\nafter a vertical tab"

MASTER = (f'<?xml version="1.0" encoding="UTF-8"?><p:sldMaster {NS}><p:cSld><p:spTree>'
          + sp("Title", "", (36, 20, 648, 60), '<p:ph type="title"/>')
          + sp("Body", "", (36, 100, 648, 270), '<p:ph type="body" idx="1"/>')
          + '</p:spTree></p:cSld><p:txStyles>'
          '<p:titleStyle><a:lvl1pPr><a:defRPr sz="4400"/></a:lvl1pPr></p:titleStyle>'
          '<p:bodyStyle><a:lvl1pPr><a:defRPr sz="2400"/></a:lvl1pPr><a:lvl2pPr><a:defRPr sz="2000"/></a:lvl2pPr></p:bodyStyle>'
          '<p:otherStyle><a:lvl1pPr><a:defRPr sz="1800"/></a:lvl1pPr></p:otherStyle></p:txStyles></p:sldMaster>')
LAYOUT = (f'<?xml version="1.0" encoding="UTF-8"?><p:sldLayout {NS}><p:cSld name="Title and Content"><p:spTree>'
          + sp("Title", "", None, '<p:ph type="title"/>')
          + sp("Content", "", (40, 110, 640, 260), '<p:ph idx="1"/>')
          + sp("Sub", "", (60, 220, 600, 60), '<p:ph type="subTitle" idx="2"/>')
          + '</p:spTree></p:cSld></p:sldLayout>')

TABLE = ('<p:graphicFrame><p:nvGraphicFramePr><p:cNvPr id="9" name="Table"/><p:cNvGraphicFramePr/><p:nvPr/></p:nvGraphicFramePr>'
         f'<p:xfrm><a:off x="{emu(360)}" y="{emu(250)}"/><a:ext cx="{emu(300)}" cy="{emu(60)}"/></p:xfrm>'
         '<a:graphic><a:graphicData uri="http://schemas.openxmlformats.org/drawingml/2006/table"><a:tbl>'
         f'<a:tblGrid><a:gridCol w="{emu(100)}"/><a:gridCol w="{emu(200)}"/></a:tblGrid>'
         f'<a:tr h="{emu(30)}"><a:tc><a:txBody><a:bodyPr/>{para("Session", sz=12, bold=True)}</a:txBody></a:tc>'
         f'<a:tc><a:txBody><a:bodyPr/>{para("Units", sz=12, bold=True)}</a:txBody></a:tc></a:tr>'
         f'<a:tr h="{emu(30)}"><a:tc><a:txBody><a:bodyPr/>{para("08_26", sz=12)}</a:txBody></a:tc>'
         f'<a:tc><a:txBody><a:bodyPr/>{para("182 / 393", sz=12)}</a:txBody></a:tc></a:tr>'
         '</a:tbl></a:graphicData></a:graphic></p:graphicFrame>')
CHART = ('<p:graphicFrame><p:nvGraphicFramePr><p:cNvPr id="10" name="Chart"/><p:cNvGraphicFramePr/><p:nvPr/></p:nvGraphicFramePr>'
         '<p:xfrm><a:off x="0" y="0"/><a:ext cx="100" cy="100"/></p:xfrm><a:graphic>'
         '<a:graphicData uri="http://schemas.openxmlformats.org/drawingml/2006/chart"/></a:graphic></p:graphicFrame>')
GROUP = ('<p:grpSp><p:nvGrpSpPr><p:cNvPr id="11" name="Group"/><p:cNvGrpSpPr/><p:nvPr/></p:nvGrpSpPr><p:grpSpPr><a:xfrm>'
         f'<a:off x="{emu(400)}" y="{emu(100)}"/><a:ext cx="{emu(200)}" cy="{emu(100)}"/>'
         f'<a:chOff x="0" y="0"/><a:chExt cx="{emu(400)}" cy="{emu(200)}"/></a:xfrm></p:grpSpPr>'
         + pic("Grouped", "rId4", (0, 0, 200, 100)) + '</p:grpSp>')


def build_pptx(path: Path, page=(720, 405), dtd: bool = False) -> Path:
    slides = {
        # 1 a cover: ctrTitle + subTitle with an empty spPr (box from the layout), notes with odd whitespace
        1: (sp("T", para("A small deck"), None, '<p:ph type="ctrTitle"/>')
            + sp("S", para("Ruidong, Cheng, Tara"), None, '<p:ph type="subTitle" idx="2"/>'), False, []),
        # 2 bullets: levels, a line break, a slide number field and a footer (both skipped)
        2: (sp("T", para("Roadmap"), None, '<p:ph type="title"/>')
            + sp("B", para("Point one") + para("Sub point", lvl=1) + para("Point two|second line"), None, '<p:ph idx="1"/>')
            + sp("N", '<a:p><a:fld id="{1}" type="slidenum"><a:t>2</a:t></a:fld></a:p>', (600, 380, 60, 20), '<p:ph type="sldNum" idx="12"/>')
            + sp("F", para("Lab meeting"), (40, 380, 300, 20), '<p:ph type="ftr" idx="11"/>'), False, []),
        # 3 two pictures side by side, a caption and a Source line: the figure template
        3: (sp("T", para("Learning curves differ"), None, '<p:ph type="title"/>')
            + pic("Left", "rId2", (40, 100, 300, 200), '<a:srcRect l="10000" r="20000"/>', descr="Learning curve, monkey R")
            + pic("Right", "rId3", (380, 100, 300, 200))
            + sp("Cap", para("Both learn within ten sessions"), (40, 310, 640, 30))
            + sp("Src", para("Source: tables/curves.csv"), (40, 370, 640, 20)), False, []),
        # 4 anything else: free, with boxes in pt
        4: (sp("T", para("Everything else"), None, '<p:ph type="title"/>')
            + pic("Again", "rId2", (40, 100, 200, 120))
            + sp("Small", para("a 12 pt note", sz=12), (40, 240, 200, 40))
            + TABLE
            + pic("Line", "rId3", (250, 100, 100, 4))
            + pic("Logo", "rId3", (650, 20, 40, 40), decorative=True)
            + GROUP + CHART
            + '<p:sp><p:nvSpPr><p:cNvPr id="12" name="Frame"/><p:cNvSpPr/><p:nvPr/></p:nvSpPr><p:spPr/></p:sp>', False, []),
        # 5 hidden
        5: (sp("T", para("Backup"), None, '<p:ph type="title"/>')
            + sp("B", para("Only if asked"), None, '<p:ph idx="1"/>'), True, []),
        # 6 a TIFF (converted), an EMF (not shown by browsers) and a linked picture (never followed)
        6: (pic("Tiff", "rId2", (40, 40, 200, 150)) + pic("Emf", "rId3", (300, 40, 200, 150))
            + pic("Linked", "rId4", (40, 220, 200, 150), link=True), False, []),
    }
    media = {"rId2": ("image1.png", png("red")), "rId3": ("image2.png", png("blue")), "rId4": ("image3.png", png("gray", (200, 100)))}
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("[Content_Types].xml", '<?xml version="1.0"?><Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"/>')
        z.writestr("_rels/.rels", rels([("rId1", "officeDocument", "ppt/presentation.xml")]))
        ids = "".join(f'<p:sldId id="{255 + n}" r:id="rId{n + 10}"/>' for n in slides)
        sections = ('<p:extLst><p:ext uri="{521415D9-36F7-43E2-AB2F-B90AF26B5E84}">'
                    '<p14:sectionLst xmlns:p14="http://schemas.microsoft.com/office/powerpoint/2010/main">'
                    '<p14:section name="Intro" id="{A}"><p14:sldIdLst><p14:sldId id="256"/><p14:sldId id="257"/></p14:sldIdLst></p14:section>'
                    '<p14:section name="Results" id="{B}"><p14:sldIdLst><p14:sldId id="258"/><p14:sldId id="259"/>'
                    '<p14:sldId id="260"/><p14:sldId id="261"/></p14:sldIdLst></p14:section></p14:sectionLst></p:ext></p:extLst>')
        doctype = '<!DOCTYPE p [<!ENTITY x "boom">]>' if dtd else ""
        z.writestr("ppt/presentation.xml",
                   f'<?xml version="1.0" encoding="UTF-8"?>{doctype}<p:presentation {NS}><p:sldIdLst>{ids}</p:sldIdLst>'
                   f'<p:sldSz cx="{emu(page[0])}" cy="{emu(page[1])}"/><p:defaultTextStyle><a:lvl1pPr><a:defRPr sz="1800"/>'
                   f'</a:lvl1pPr></p:defaultTextStyle>{sections}</p:presentation>')
        z.writestr("ppt/_rels/presentation.xml.rels", rels([(f"rId{n + 10}", "slide", f"slides/slide{n}.xml") for n in slides]))
        z.writestr("ppt/slideMasters/slideMaster1.xml", MASTER)
        z.writestr("ppt/slideLayouts/slideLayout1.xml", LAYOUT)
        z.writestr("ppt/slideLayouts/_rels/slideLayout1.xml.rels", rels([("rId1", "slideMaster", "../slideMasters/slideMaster1.xml")]))
        for n, (body, hidden, _) in slides.items():
            z.writestr(f"ppt/slides/slide{n}.xml", slide_xml(body, hidden))
            items = [("rId1", "slideLayout", "../slideLayouts/slideLayout1.xml")]
            external = ()
            if n == 6:
                z.writestr("ppt/media/image6.tiff", tiff())
                z.writestr("ppt/media/image7.emf", b"\x01\x00\x00\x00 not really an emf")
                items += [("rId2", "image", "../media/image6.tiff"), ("rId3", "image", "../media/image7.emf"),
                          ("rId4", "image", "file:///Users/someone/secret.png")]
                external = ("rId4",)
            else:
                items += [(rid, "image", f"../media/{name}") for rid, (name, _) in media.items()]
            if n == 1:
                items.append(("rId9", "notesSlide", "../notesSlides/notesSlide1.xml"))
            z.writestr(f"ppt/slides/_rels/slide{n}.xml.rels", rels(items, external))
        for name, data in media.values():
            z.writestr(f"ppt/media/{name}", data)
        z.writestr("ppt/notesSlides/notesSlide1.xml", slide_xml(
            sp("Img", "", None, '<p:ph type="sldImg"/>')
            + sp("Notes", "".join(f"<a:p><a:r><a:t xml:space=\"preserve\">{line}</a:t></a:r></a:p>" for line in NOTES.split("\n")),
                 None, '<p:ph type="body" idx="1"/>')).replace("<p:sld ", "<p:notes ").replace("</p:sld>", "</p:notes>"))
    return path


@pytest.fixture
def deck(tmp_path: Path) -> tuple[Path, dict]:
    source = build_pptx(tmp_path / "talk.pptx")
    report = import_mapped(source, tmp_path / "deck")
    return tmp_path / "deck", report


def plain(folder: Path) -> dict:
    return Deck.load(folder).plain()


def test_reader_reads_order_size_sections_and_inherited_boxes(tmp_path: Path):
    pres = pptx.read(build_pptx(tmp_path / "talk.pptx"))
    assert pres.page == (720, 405) and [s.order for s in pres.slides] == [1, 2, 3, 4, 5, 6]
    assert [s.hidden for s in pres.slides] == [False, False, False, False, True, False]
    assert pres.sections == [("Intro", ["256", "257"]), ("Results", ["258", "259", "260", "261"])]
    cover = pres.slides[0].shapes
    assert cover[1].ph == "subTitle" and cover[1].box == pytest.approx([60, 220, 600, 60])    # from the layout, by idx
    assert cover[0].box == pytest.approx([36, 20, 648, 60])                                  # title: layout has none -> master
    body = pres.slides[1].shapes[1]
    assert [(p.text, p.level, p.size) for p in body.paras] == [("Point one", 0, 24), ("Sub point", 1, 20),
                                                              ("Point two\nsecond line", 0, 24)]
    assert pres.slides[0].notes == NOTES_READ
    group = [s for s in pres.slides[3].shapes if s.name == "Grouped"][0]
    assert group.box == pytest.approx([400, 100, 100, 50])                                   # the group's half scale


def test_import_maps_slides_onto_the_templates(deck):
    folder, report = deck
    doc = plain(folder)
    slides = doc["slides"]
    assert [s["id"] for s in slides] == ["a-small-deck", "roadmap", "learning-curves-differ", "everything-else", "backup", "slide6"]
    assert [s["template"] for s in slides] == ["title", "text", "figure", "free", "text", "free"]
    cover, roadmap, curves, free, backup, pictures = slides
    assert cover["title"] == "A small deck" and cover["subtitle"] == "Ruidong, Cheng, Tara"
    assert cover["notes"] == NOTES_READ                                                     # word for word
    assert roadmap["body"] == ["Point one", {"text": "Sub point", "level": 2}, "Point two\nsecond line"]
    assert "Lab meeting" not in json.dumps(roadmap)                                         # footer and number: the layout's
    assert backup["hidden"] is True and "hidden" not in roadmap
    assert doc["agenda"] == [{"id": "intro", "text": "Intro"}, {"id": "results", "text": "Results"}]
    assert [s.get("section") for s in slides] == ["intro", "intro", "results", "results", "results", "results"]
    assert curves["takeaway"] == "Both learn within ten sessions" and curves["cite"] == "Source: tables/curves.csv"
    left, right = curves["figures"]
    assert left == {"id": "image1", "src": "figures/image1/figure.png", "crop": [0.1, 0.0, 0.8, 1.0]}
    assert right == {"id": "image2", "src": "figures/image2/figure.png"} and "boxes" not in curves
    assert report["counts"]["title"] == 1 and report["counts"]["free"] == 2 and report["hidden"] == 1


def test_free_slides_keep_boxes_sizes_tables_and_decorations(deck):
    folder, report = deck
    free = plain(folder)["slides"][3]
    assert [f["id"] for f in free["figures"]] == ["image1", "image3"]                      # the same picture again: one cache
    assert free["boxes"]["image1"] == [pytest.approx(40 * K, abs=0.1), pytest.approx(100 * K, abs=0.1), pytest.approx(200 * K, abs=0.1),
                                       pytest.approx(120 * K, abs=0.1)]
    extras = {e["id"]: e for e in free["extras"]}
    note = extras["text1"]
    assert note["text"] == "a 12 pt note" and note["style"] == {"size": 16}               # 12 pt x 4/3, never shrunk
    assert note["box"][0] == pytest.approx((40 + 7.2) * K, abs=0.1)                         # inside the text inset
    cells = [e for e in free["extras"] if e["id"].startswith("table1-")]
    assert [c["text"] for c in cells] == ["Session", "Units", "08_26", "182 / 393"]
    assert cells[0]["style"] == {"size": 16, "weight": "bold"}
    assert cells[1]["box"][0] == pytest.approx((360 + 100 + 7.2) * K, abs=0.1)
    images = [e for e in free["extras"] if e["type"] == "image"]
    assert [e["src"] for e in images] == ["figures/image2.png", "figures/image2.png"]       # a 4 pt line and a decorative logo
    assert report["dropped"] == {"a chart": 1, "a shape without text (a frame, fill or line)": 1,
                                 "a linked picture (its file is outside the .pptx; liv follows no link)": 1}


def test_pictures_are_figure_caches_with_nothing_linked(deck):
    folder, report = deck
    assert sorted(p.name for p in cache.folders(folder)) == ["image1", "image2", "image3", "image6"]
    card = cache.read_card(folder / "figures" / "image1")
    assert card["code"] is None and card["data"] is None and "leads" not in card and "python" not in card
    source = card["source"]
    assert "path" not in source and source["presentation"].endswith("talk.pptx") and source["part"] == "ppt/media/image1.png"
    assert source["size"] == [400, 300] and source["alt"] == "Learning curve, monkey R" and len(source["sha256"]) == 64
    assert "draw.py is not filled in yet" in (folder / "figures" / "image1" / "draw.py").read_text()
    resolved = Deck.load(folder).resolved()
    fig = next(e for e in resolved["slides"][2]["elements"] if e["id"] == "image1")
    assert fig["cache"]["stale"] is None and fig["cache"]["built"] is False                # never stale, not built
    assert figs.resolve(resolved, "image1", want="cache", deck_dir=folder).folder.name == "image1"
    with pytest.raises(figs.FigError):                                                    # shown on two slides: say which
        figs.resolve(resolved, "image1", want="figure", deck_dir=folder)
    assert figs.resolve(resolved, "3/image1", want="figure").el["id"] == "image1"
    tiff = cache.read_card(folder / "figures" / "image6")
    assert (folder / "figures" / "image6" / "figure.png").is_file() and tiff["source"]["part"] == "ppt/media/image6.tiff"
    messages = " ".join(m for _, m in report["messages"])
    assert "image7.emf" in messages and "not imported" in messages
    assert "linked picture" in json.dumps(report["dropped"])
    assert not any("secret" in str(p) for p in folder.rglob("*"))


def test_the_imported_deck_lints_takes_an_op_and_round_trips(deck):
    folder, _ = deck
    loaded = Deck.load(folder)
    assert [f for f in loaded.findings if f.level == "error"] == []
    text = (folder / "deck.yaml").read_text()
    assert yamlio.dumps(yamlio.loads(text)) == text
    from liv import lint
    assert isinstance(lint.lint(loaded.resolved()), list)
    ops.commit(loaded, [{"op": "set_text", "at": "roadmap/title", "text": "The plan", "expect": "Roadmap"}])
    again = Deck.load(folder)
    assert again.plain()["slides"][1]["title"] == "The plan"
    assert again.plain()["slides"][0]["notes"] == NOTES_READ                              # Deck.save kept the notes as they were
    with pytest.raises(importer.ImportFailed, match="holds a deck already"):
        import_mapped(folder.parent / "talk.pptx", folder)


LINKED_DRAW = '''
import sys
from pathlib import Path
from PIL import Image

Image.new("RGB", (400, 300), "purple").save(Path(sys.argv[1]))      # "the code that draws it"
'''


def test_editing_the_cache_folder_links_a_picture_and_fig_redraws_it(deck):
    """The manifest is the figure's cache folder: fill draw.py (and figure.yaml's code), and the existing redraw draws
    the picture from code; nothing else in liv is involved."""
    folder, _ = deck
    fig_dir = folder / "figures" / "image2"
    before = (fig_dir / "figure.png").read_bytes()
    (fig_dir / "draw.py").write_text(LINKED_DRAW, encoding="utf-8")
    cache.update_card(fig_dir, code={"entry": {"file": "~/analysis/plot_curves.py", "function": "main", "line": 1},
                                     "files": [], "command": "python plot_curves.py"})
    report = figs.redraw(folder, "3/image2", control=False, sheet=False)
    assert report["replaced"] and (fig_dir / "figure.png").read_bytes() != before
    assert Image.open(fig_dir / "figure.png").convert("RGB").getpixel((5, 5)) == (128, 0, 128)
    assert (fig_dir / "original.png").read_bytes() == before                                # the picture as imported
    resolved = Deck.load(folder).resolved()
    assert next(e for e in resolved["slides"][2]["elements"] if e["id"] == "image2")["cache"]["built"] is True


def test_a_4_by_3_page_is_centred(tmp_path: Path):
    import_mapped(build_pptx(tmp_path / "square.pptx", page=(720, 540)), tmp_path / "deck")
    free = plain(tmp_path / "deck")["slides"][3]
    assert free["boxes"]["image1"] == [160, 100, 200, 120]                                   # scale 1, 120 pt in from the left


def test_sel_and_show_say_how_to_link_an_imported_picture(deck, capsys):
    folder, _ = deck
    with pytest.raises(SystemExit):
        cli.main(["fig", str(folder), "3", "--figure", "image2", "--dry"])
    cli.main(["show", str(folder), "3"])
    out = capsys.readouterr().out
    assert "figures/image2/  (not built; " in out and "from None" not in out
    deck = Deck.load(folder)
    fig = cli._figure_details(deck, dict(deck.resolved()["slides"][2]), use_provider=True)[1]
    assert "Linking a picture to its code" in cli._redraw_missing(deck, fig)


def test_cli_import_prints_what_was_kept_and_dropped(tmp_path: Path, capsys):
    cli.main(["import", str(build_pptx(tmp_path / "talk.pptx")), "-o", str(tmp_path / "deck"), "--map"])
    out = capsys.readouterr().out
    assert "6 slides (1 title, 1 figure, 2 text, 2 free), 1 hidden" in out
    assert "4 pictures as figures in the figure cache" in out and "1 table as one text per cell" in out
    assert "1 x a chart" in out and "image7.emf" in out
    assert (tmp_path / "deck" / "CLAUDE.md").is_file()


@pytest.mark.parametrize("name, content, why", [
    ("deck.pdf", b"%PDF-1.4 not slides", "a PDF holds pictures"),
    ("notes.txt", b"SLIDES = []\nopen(MARKER, 'w').write('ran')\n", "not .txt"),
    ("deck.key", b"keynote", "Export To > PowerPoint"),
    ("slides.py", b"open(MARKER, 'w').write('ran')\n", "does not assign SLIDES"),
    ("broken.pptx", b"open(MARKER, 'w').write('ran')\n", "not a .pptx package"),
])
def test_foreign_files_are_refused_and_never_run(tmp_path: Path, monkeypatch, name: str, content: bytes, why: str):
    monkeypatch.setenv("LIV_KEYNOTE_APP", str(tmp_path / "NoKeynote.app"))
    marker = tmp_path / "ran.txt"
    path = tmp_path / name
    path.write_bytes(content.replace(b"MARKER", repr(str(marker)).encode()))
    with pytest.raises(importer.ImportFailed, match=why):
        import_mapped(path, tmp_path / "deck")
    assert not marker.exists() and not (tmp_path / "deck" / "deck.yaml").exists()


def test_a_part_with_a_dtd_is_refused(tmp_path: Path):
    with pytest.raises(importer.ImportFailed, match="DTD"):
        import_mapped(build_pptx(tmp_path / "evil.pptx", dtd=True), tmp_path / "deck")


def test_a_v0_slides_py_still_imports_through_import_file(tmp_path: Path):
    old = tmp_path / "old" / "slides.py"
    old.parent.mkdir()
    old.write_text("SLIDES = [dict(id='t', kind='title', title='Old deck')]\n", encoding="utf-8")
    report = import_mapped(old, tmp_path / "deck")
    assert report["kind"] == "slides.py" and plain(tmp_path / "deck")["slides"][0]["title"] == "Old deck"


def test_clean_text_and_one_row():
    assert pptx.clean_text("a_x000B_b_x0007_  \r\nc d") == "a\nb\nc\nd"
    assert pptx.one_row([[0, 0, 100, 100], [120, 10, 100, 100]])
    assert not pptx.one_row([[0, 0, 100, 100], [0, 110, 100, 30]])                           # a strip under a plot
    assert not pptx.one_row([[0, 0, 100, 100], [50, 0, 100, 100]])                           # overlapping


def test_a_damaged_member_is_refused_and_leaves_nothing(tmp_path: Path):
    good = build_pptx(tmp_path / "good.pptx")
    bad = tmp_path / "bad.pptx"
    with zipfile.ZipFile(good) as src, zipfile.ZipFile(bad, "w", zipfile.ZIP_DEFLATED) as dst:
        for info in src.infolist():
            dst.writestr(info.filename, src.read(info.filename))
    data = bytearray(bad.read_bytes())
    with zipfile.ZipFile(bad) as z:
        info = z.getinfo("ppt/slides/slide3.xml")
    start = info.header_offset + 30 + len(info.filename.encode()) + len(info.extra)
    for k in range(start + 5, start + min(info.compress_size, 60)):
        data[k] ^= 0x5A                                                                     # garble the compressed data
    bad.write_bytes(bytes(data))
    with pytest.raises(importer.ImportFailed, match="could not be read|not well-formed"):
        import_mapped(bad, tmp_path / "deck")
    assert not (tmp_path / "deck").exists()


def test_a_failed_import_takes_back_what_it_wrote(tmp_path: Path, monkeypatch):
    source = build_pptx(tmp_path / "talk.pptx")

    def boom(*args, **kwargs):
        raise RuntimeError("a bug in the mapping")
    monkeypatch.setattr(pptx, "_free_extras", boom)                # slide 4 is free: slide 3's figures are written by then
    with pytest.raises(importer.ImportFailed, match="a bug in the mapping"):
        import_mapped(source, tmp_path / "new")
    assert not (tmp_path / "new").exists()
    mine = tmp_path / "mine"
    (mine / "figures").mkdir(parents=True)
    (mine / "figures" / "keep.png").write_bytes(png("white"))
    with pytest.raises(importer.ImportFailed):
        import_mapped(source, mine)
    assert sorted(p.name for p in (mine / "figures").iterdir()) == ["keep.png"] and not (mine / "deck.yaml").exists()


def test_cite_cover_and_caption_rules():
    assert pptx.SOURCE_RE.match("Source: tables/x.csv") and pptx.SOURCE_RE.match("Image credit: NASA")
    assert not pptx.SOURCE_RE.match("Data: the bullets of a slide") and not pptx.SOURCE_RE.match("From: Ruidong")
    title = pptx.Shape("text", ph="title", box=[0, 0, 100, 20], paras=[pptx.Para("Roadmap")])
    bullets = pptx.Shape("text", ph="obj", box=[0, 30, 100, 100], paras=[pptx.Para(t) for t in ("a", "b", "c")])
    lines = pptx.Shape("text", box=[0, 30, 100, 20], paras=[pptx.Para("Lab meeting")])
    c = {"title": title, "subtitle": None, "cite": None, "figs": [], "decor": [], "tables": [], "other": []}
    assert pptx._template(None, 0, dict(c, others=[bullets])) == "text"        # a first slide of bullets is no cover
    assert pptx._template(None, 0, dict(c, others=[lines])) == "title"
    assert pptx._template(None, 1, dict(c, others=[lines])) == "text"


# ---------------------------------------------------------------------------------------------------------------
# the mapping rules a real deck exposed (the PowerPoint export of a Claude Slides talk): line spacing, icons and
# repeated images, a cover with a small picture, a statement slide, and `show` on a picture nothing links to code
def build_custom(path: Path, slides: dict[int, str], media: dict[str, bytes], page=(960, 540)) -> Path:
    """A presentation of ``slides`` (n -> shape XML); every slide can use every media part as rId2, rId3, ... in
    the order of ``media`` (part name -> bytes)."""
    names = list(media)
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("[Content_Types].xml", '<?xml version="1.0"?><Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"/>')
        z.writestr("_rels/.rels", rels([("rId1", "officeDocument", "ppt/presentation.xml")]))
        ids = "".join(f'<p:sldId id="{255 + n}" r:id="rId{n + 10}"/>' for n in slides)
        z.writestr("ppt/presentation.xml",
                   f'<?xml version="1.0" encoding="UTF-8"?><p:presentation {NS}><p:sldIdLst>{ids}</p:sldIdLst>'
                   f'<p:sldSz cx="{emu(page[0])}" cy="{emu(page[1])}"/></p:presentation>')
        z.writestr("ppt/_rels/presentation.xml.rels", rels([(f"rId{n + 10}", "slide", f"slides/slide{n}.xml") for n in slides]))
        z.writestr("ppt/slideMasters/slideMaster1.xml", MASTER)
        z.writestr("ppt/slideLayouts/slideLayout1.xml", LAYOUT)
        z.writestr("ppt/slideLayouts/_rels/slideLayout1.xml.rels", rels([("rId1", "slideMaster", "../slideMasters/slideMaster1.xml")]))
        for n, body in slides.items():
            z.writestr(f"ppt/slides/slide{n}.xml", slide_xml(body))
            z.writestr(f"ppt/slides/_rels/slide{n}.xml.rels", rels(
                [("rId1", "slideLayout", "../slideLayouts/slideLayout1.xml")]
                + [(f"rId{k + 2}", "image", f"../media/{name}") for k, name in enumerate(names)]))
        for name, data in media.items():
            z.writestr(f"ppt/media/{name}", data)
    return path


def title_sp(text: str, box, sz: float) -> str:
    return sp("T", para(text, sz=sz), box, '<p:ph type="title"/>')


FIRST = title_sp("A first slide", (64, 150, 500, 60), 40)        # the cover, so that the slides under test are not one


def test_line_spacing_becomes_the_texts_leading(tmp_path: Path):
    """A text's box was drawn for its own line spacing: exact points are divided by the size, a percentage is a share of
    a single line (1.2 sizes), none says nothing, and lines never overlap or open past three sizes."""
    body = (title_sp("Spacing", (64, 64, 857, 37), 32)
            + sp("A", para("Two lines|of twenty", sz=20, spacing='<a:spcPts val="2300"/>'), (64, 150, 300, 48))
            + sp("B", para("Percent", sz=16, spacing='<a:spcPct val="120000"/>'), (64, 220, 300, 30))
            + sp("C", para("Plain", sz=16), (64, 270, 300, 30))
            + sp("D", para("Tight", sz=20, spacing='<a:spcPts val="1000"/>'), (64, 320, 300, 30))
            + sp("E", para("Loose", sz=20, spacing='<a:spcPts val="9000"/>'), (64, 370, 300, 30))
            + sp("F", para("Big", sz=30, spacing='<a:spcPts val="3600"/>') + para("small", sz=12, spacing='<a:spcPts val="1800"/>'),
                 (64, 420, 300, 60)))
    import_mapped(build_custom(tmp_path / "t.pptx", {1: FIRST, 2: body}, {}), tmp_path / "deck")
    slide = plain(tmp_path / "deck")["slides"][1]
    styles = {e["text"].split("\n")[0]: e["style"] for e in slide["extras"]}
    assert styles["Two lines"]["leading"] == 1.15                       # 23 pt / 20 pt
    assert styles["Percent"]["leading"] == 1.44                         # 120 % of a single line (1.2)
    assert "leading" not in styles["Plain"]
    assert styles["Tight"]["leading"] == 1.0 and styles["Loose"]["leading"] == 3.0
    assert styles["Big"]["leading"] == 1.2                              # the largest paragraph's spacing
    deck = Deck.load(tmp_path / "deck").resolved()
    el = next(e for e in deck["slides"][1]["elements"] if e["id"] == "text1")
    assert el["style"]["leading"] == 1.15                               # the renderer's line height now matches the file's


def test_icons_and_repeated_images_are_image_extras_and_illustrations_stay_figures(tmp_path: Path):
    """A picture under SMALL_PT on both sides is an icon, and an image shown more than once on a slide (under any part
    name) is a tile: image extras, no figure cache folder.  A deck's own illustration (110 x 90 pt) is a figure."""
    same = png("orange", (300, 300))
    media = {"icon.png": png("red", (160, 160)), "tile-a.png": same, "tile-b.png": same,
             "plot.png": png("blue", (440, 360)), "shot.png": png("green", (1920, 882))}
    body = (title_sp("Icons", (64, 64, 857, 37), 32)
            + pic("Icon", "rId2", (90, 200, 40, 40), descr="Check")
            + pic("TileA", "rId3", (200, 200, 150, 150)) + pic("TileB", "rId4", (400, 200, 150, 150))
            + pic("Illustration", "rId5", (600, 200, 110, 90), descr="A person")
            + pic("Screenshot", "rId6", (100, 300, 500, 200)))
    report = import_mapped(build_custom(tmp_path / "t.pptx", {1: FIRST, 2: body}, media), tmp_path / "deck")
    slide = plain(tmp_path / "deck")["slides"][1]
    assert slide["template"] == "free"
    assert [f["id"] for f in slide["figures"]] == ["plot", "shot"]       # the illustration and the screenshot
    images = [e for e in slide["extras"] if e["type"] == "image"]
    assert [e["id"] for e in images] == ["pic1", "pic2", "pic3"]
    assert images[0]["box"] == [90, 200, 40, 40] and images[1]["box"] == [200, 200, 150, 150]
    assert sorted(p.name for p in cache.folders(tmp_path / "deck")) == ["plot", "shot"]
    assert report["counts"]["figures"] == 2 and report["counts"]["decorations"] == 3


def test_a_cover_with_a_small_picture_is_a_title_slide_and_a_long_title_gets_room(tmp_path: Path):
    """A first slide of a title, a line of text and at most a small picture is `title`: the picture stays small at its
    box (no hero), and a title of three lines gets a taller box with the subtitle under it instead of over it."""
    body = (title_sp("Making slides|and presentations|with AI", (64, 150, 500, 170), 56)
            + sp("By", para("Ruidong, MIT", sz=16), (64, 330, 500, 24))
            + pic("Bolt", "rId2", (740, 290, 48, 48), descr="Lightning"))
    media = {"bolt.png": png("red", (192, 192)), "photo.png": png("blue", (800, 600))}
    import_mapped(build_custom(tmp_path / "t.pptx", {1: body}, media), tmp_path / "deck")
    (cover,) = plain(tmp_path / "deck")["slides"]
    assert cover["template"] == "title" and cover["subtitle"] == "Ruidong, MIT" and "hero" not in cover
    assert cover["extras"] == [{"id": "pic1", "type": "image", "src": "figures/bolt.png", "box": [740, 290, 48, 48]}]
    assert cover["boxes"]["title"] == [48, 36, 864, 166]                 # three lines of 48 pt at 1.15
    assert cover["boxes"]["subtitle"] == [48, 202, 864, 40]
    assert (tmp_path / "deck" / "figures" / "bolt.png").is_file() and cache.folders(tmp_path / "deck") == []
    big = (title_sp("A short cover", (64, 150, 500, 90), 56) + sp("By", para("Someone", sz=16), (64, 330, 500, 24))
           + pic("Photo", "rId3", (500, 100, 400, 300)))                 # a picture that is not small is no cover's decoration
    import_mapped(build_custom(tmp_path / "u.pptx", {1: big}, media), tmp_path / "deck2")
    (second,) = plain(tmp_path / "deck2")["slides"]
    assert second["template"] == "figure" and second["takeaway"] == "Someone" and "boxes" not in second


def test_a_statement_keeps_its_box_and_type_instead_of_moving_to_the_top(tmp_path: Path):
    """A title of 40 pt or more that does not fit liv's title band is the slide: on a free slide it stays where it
    was, as large and as spaced, with the rest of the slide around it; an ordinary title still goes to the band."""
    big = (sp("T", para("How well you speak.|How well you write.", sz=56, spacing='<a:spcPts val="5880"/>'),
              (64, 146, 857, 120), '<p:ph type="title"/>', zero=True)
           + sp("S", para("In that order.", sz=16), (64, 290, 857, 24)) + sp("W", para("The source", sz=12), (64, 330, 857, 18)))
    alone = sp("T", para("A sentence", sz=56), (64, 214, 857, 120), '<p:ph type="title"/>', zero=True)
    plain_title = title_sp("An ordinary title", (64, 64, 857, 37), 32) + sp("S", para("Some text", sz=16), (64, 150, 300, 24))
    import_mapped(build_custom(tmp_path / "t.pptx", {1: FIRST, 2: plain_title, 3: big, 4: alone}, {}), tmp_path / "deck")
    _, ordinary, statement, only = plain(tmp_path / "deck")["slides"]
    assert ordinary["template"] == "text" and "boxes" not in ordinary and "styles" not in ordinary
    assert statement["template"] == "free" and statement["boxes"]["title"] == [64, 146, 857, 120]
    assert statement["styles"]["title"] == {"size": 56, "leading": 1.05, "weight": "normal", "align": "left"}
    assert only["template"] == "free" and only["boxes"]["title"] == [64, 214, 857, 120] and "extras" not in only
    resolved = Deck.load(tmp_path / "deck").resolved()
    title = next(e for e in resolved["slides"][2]["elements"] if e["id"] == "title")
    assert title["box"] == [64.0, 146.0, 857.0, 120.0] and title["pinned"] and title["style"]["size"] == 56
    assert title["style"]["align"] == "left"


def test_show_says_a_picture_cannot_be_redrawn_until_it_is_linked(deck, capsys):
    """`show` names no entry point and no redraw command for a picture whose draw.py is only the skeleton (it says what
    `sel` says), and prints the code it draws with and the command once the cache folder is filled in."""
    folder, _ = deck
    cli.main(["show", str(folder), "3"])
    out = capsys.readouterr().out
    assert "    entry " not in out and "liv fig" not in out
    assert "redraw    not possible yet: " in out and "Linking a picture to its code" in out
    fig_dir = folder / "figures" / "image2"
    (fig_dir / "draw.py").write_text(LINKED_DRAW, encoding="utf-8")
    cache.update_card(fig_dir, code={"entry": {"file": "~/analysis/plot_curves.py", "function": "main", "line": 1},
                                     "files": [], "command": "python plot_curves.py"})
    cli.main(["show", str(folder), "3"])
    first, second = capsys.readouterr().out.split("\n  figure image2  ")           # image1 is still the skeleton
    assert "redraw    not possible yet: " in first and "liv fig" not in first
    assert "not possible yet" not in second and "draws     main " in second and "redraw    liv fig" in second


# ================================================================================= regression tests (audit) ===
def _theme_xml(dk2: str, major: str = "Arial", minor: str = "Arial") -> str:
    return (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<a:theme xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" name="T">'
        '<a:themeElements><a:clrScheme name="C">'
        '<a:dk1><a:srgbClr val="000000"/></a:dk1><a:lt1><a:srgbClr val="FFFFFF"/></a:lt1>'
        f'<a:dk2><a:srgbClr val="{dk2}"/></a:dk2><a:lt2><a:srgbClr val="EEEEEE"/></a:lt2>'
        '<a:accent1><a:srgbClr val="0070BA"/></a:accent1><a:accent2><a:srgbClr val="50B432"/></a:accent2>'
        '<a:accent3><a:srgbClr val="ED561B"/></a:accent3><a:accent4><a:srgbClr val="EDEF00"/></a:accent4>'
        '<a:accent5><a:srgbClr val="24CBE5"/></a:accent5><a:accent6><a:srgbClr val="64E572"/></a:accent6>'
        '<a:hlink><a:srgbClr val="0000FF"/></a:hlink><a:folHlink><a:srgbClr val="800080"/></a:folHlink>'
        f'</a:clrScheme><a:fontScheme name="F"><a:majorFont><a:latin typeface="{major}"/></a:majorFont>'
        f'<a:minorFont><a:latin typeface="{minor}"/></a:minorFont></a:fontScheme>'
        '<a:fmtScheme name="S"><a:fillStyleLst/><a:lnStyleLst/><a:effectStyleLst/><a:bgFillStyleLst/></a:fmtScheme>'
        '</a:themeElements></a:theme>'
    )


def test_per_master_theme_and_lines_color_tokens_and_spacing(tmp_path: Path):
    """Slide master referencing theme2.xml overrides unused theme1.xml; theme tokens in `lines[].color` resolve to CSS
    hex in Deck.resolved(); `spcBef` is suppressed on paragraph 0; interior empty `<a:p>` becomes `before` spacing."""
    slide1 = (
        '<p:sp><p:nvSpPr><p:cNvPr id="2" name="Box1"/><p:cNvSpPr/><p:nvPr/></p:nvSpPr>'
        f'<p:spPr>{xfrm((40, 40, 600, 300))}</p:spPr><p:txBody><a:bodyPr lIns="0" tIns="0" rIns="0" bIns="0"/><a:lstStyle/>'
        '<a:p><a:pPr><a:spcBef><a:spcPts val="3000"/></a:spcBef></a:pPr>'
        '<a:r><a:rPr lang="en" sz="2400" b="1"><a:solidFill><a:schemeClr val="accent1"/></a:solidFill></a:rPr><a:t>Abstract</a:t></a:r></a:p>'
        '<a:p><a:pPr/><a:endParaRPr lang="en" sz="1800"/></a:p>'
        '<a:p><a:pPr><a:spcBef><a:spcPts val="600"/></a:spcBef></a:pPr>'
        '<a:r><a:rPr lang="en" sz="1400"><a:solidFill><a:schemeClr val="dk2"/></a:solidFill></a:rPr><a:t>Body line</a:t></a:r></a:p>'
        '<a:p><a:pPr/><a:endParaRPr lang="en" sz="1800"/></a:p>'
        '</p:txBody></p:sp>'
    )
    path = tmp_path / "themes.pptx"
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("ppt/presentation.xml",
                   f'<?xml version="1.0" encoding="UTF-8"?><p:presentation {NS}>'
                   f'<p:sldIdLst><p:sldId id="256" r:id="rId1"/></p:sldIdLst>'
                   f'<p:sldSz cx="{emu(720)}" cy="{emu(405)}"/></p:presentation>')
        z.writestr("ppt/_rels/presentation.xml.rels", rels([("rId1", "slide", "slides/slide1.xml")]))
        z.writestr("ppt/theme/theme1.xml", _theme_xml("158158"))
        z.writestr("ppt/theme/theme2.xml", _theme_xml("595959"))
        z.writestr("ppt/slideMasters/slideMaster1.xml", MASTER)
        z.writestr("ppt/slideMasters/_rels/slideMaster1.xml.rels",
                   rels([("rId1", "slideLayout", "../slideLayouts/slideLayout1.xml"),
                         ("rId2", "theme", "../theme/theme2.xml")]))
        z.writestr("ppt/slideLayouts/slideLayout1.xml", LAYOUT)
        z.writestr("ppt/slideLayouts/_rels/slideLayout1.xml.rels",
                   rels([("rId1", "slideMaster", "../slideMasters/slideMaster1.xml")]))
        z.writestr("ppt/slides/slide1.xml", slide_xml(slide1))
        z.writestr("ppt/slides/_rels/slide1.xml.rels", rels([("rId1", "slideLayout", "../slideLayouts/slideLayout1.xml")]))
    report = importer.import_file(path, tmp_path / "deck")
    assert "mixed_sizes" not in report["counts"]
    deck = Deck.load(tmp_path / "deck")
    assert deck.theme["colors"]["dk2"] == "#595959"
    raw_el = deck.plain()["slides"][0]["extras"][0]
    assert "before" not in raw_el["lines"][0]
    assert raw_el["lines"][1]["before"] > 30
    assert raw_el["lines"][1]["color"] == "dk2"
    resolved_el = deck.resolved()["slides"][0]["elements"][0]
    assert resolved_el["lines"][1]["color"] == "#595959"


def test_hairline_table_border_postscript_fonts_and_nofill_connector(tmp_path: Path):
    """Hairline `w="0"` table borders stay visible (not width 0); PostScript font names preserve Carlito/Liberation Mono/
    italic; invisible `noFill` connectors are skipped rather than reported dropped."""
    tbl = (
        '<p:graphicFrame><p:nvGraphicFramePr><p:cNvPr id="9" name="Table"/><p:cNvGraphicFramePr/><p:nvPr/></p:nvGraphicFramePr>'
        f'<p:xfrm><a:off x="{emu(40)}" y="{emu(40)}"/><a:ext cx="{emu(300)}" cy="{emu(60)}"/></p:xfrm>'
        '<a:graphic><a:graphicData uri="http://schemas.openxmlformats.org/drawingml/2006/table"><a:tbl>'
        f'<a:tblGrid><a:gridCol w="{emu(150)}"/><a:gridCol w="{emu(150)}"/></a:tblGrid>'
        f'<a:tr h="{emu(60)}">'
        '<a:tc><a:txBody><a:bodyPr/><a:p><a:r><a:rPr lang="en" sz="1400"><a:latin typeface="Menlo-Regular"/></a:rPr><a:t>code()</a:t></a:r></a:p></a:txBody>'
        '<a:tcPr><a:lnB w="0"><a:solidFill><a:srgbClr val="000000"/></a:solidFill></a:lnB></a:tcPr></a:tc>'
        '<a:tc><a:txBody><a:bodyPr/><a:p><a:r><a:rPr lang="en" sz="1400"><a:latin typeface="Calibri-Italic"/></a:rPr><a:t>note</a:t></a:r></a:p></a:txBody>'
        '<a:tcPr><a:lnB w="720"><a:solidFill><a:srgbClr val="000000"/></a:solidFill></a:lnB></a:tcPr></a:tc>'
        '</a:tr></a:tbl></a:graphicData></a:graphic></p:graphicFrame>'
    )
    nofill_cxn = (
        '<p:cxnSp><p:nvCxnSpPr><p:cNvPr id="21" name="Ghost"/><p:cNvCxnSpPr/><p:nvPr/></p:nvCxnSpPr>'
        f'<p:spPr>{xfrm((10, 10, 100, 0))}<a:prstGeom prst="line"/><a:ln><a:noFill/></a:ln></p:spPr></p:cxnSp>'
    )
    path = build_custom(tmp_path / "t.pptx", {1: tbl + nofill_cxn}, {})
    report = importer.import_file(path, tmp_path / "deck")
    assert not report["dropped"]
    extras = Deck.load(tmp_path / "deck").plain()["slides"][0]["extras"]
    assert all(e["width"] > 0 for e in extras)
    assert extras[0]["style"]["family"] == "Liberation Mono"
    assert extras[1]["style"]["family"] == "Carlito" and extras[1]["style"]["italic"] is True


def test_svgblip_flipped_picture_cropped_panels_and_smartart(tmp_path: Path):
    """<asvg:svgBlip> beats PNG fallback; flipH flips raster pixels and reflects crop; distinct crops of one image stay
    in the figure cache; SmartArt diagrams/drawing1.xml imports as editable shapes and text."""
    # 2-color image: left half red, right half blue
    im = Image.new("RGB", (200, 100), "red")
    for x in range(100, 200):
        for y in range(100):
            im.putpixel((x, y), (0, 0, 255))
    buf = io.BytesIO()
    im.save(buf, "PNG")
    half_png = buf.getvalue()
    svg_bytes = b'<svg xmlns="http://www.w3.org/2000/svg" width="100" height="50"><rect width="100" height="50" fill="green"/></svg>'

    pic_svg = (
        '<p:pic><p:nvPicPr><p:cNvPr id="3" name="Vec"/><p:cNvPicPr/><p:nvPr/></p:nvPicPr>'
        '<p:blipFill><a:blip r:embed="rId2"><a:extLst><a:ext uri="{96DAC541-7B7A-43D3-8B79-37D633B846F1}">'
        '<asvg:svgBlip xmlns:asvg="http://schemas.microsoft.com/office/drawing/2016/SVG/main" r:embed="rId3"/>'
        '</a:ext></a:extLst></a:blip><a:stretch><a:fillRect/></a:stretch></p:blipFill>'
        f'<p:spPr>{xfrm((20, 20, 150, 120))}<a:prstGeom prst="rect"/></p:spPr></p:pic>'
    )
    pic_flip = (
        '<p:pic><p:nvPicPr><p:cNvPr id="4" name="Flip"/><p:cNvPicPr/><p:nvPr/></p:nvPicPr>'
        '<p:blipFill><a:blip r:embed="rId2"/><a:srcRect l="10000" r="20000"/><a:stretch><a:fillRect/></a:stretch></p:blipFill>'
        f'<p:spPr><a:xfrm flipH="1"><a:off x="{emu(200)}" y="{emu(20)}"/><a:ext cx="{emu(150)}" cy="{emu(120)}"/></a:xfrm>'
        '<a:prstGeom prst="rect"/></p:spPr></p:pic>'
    )
    pic_crop_a = pic("PanelA", "rId2", (20, 180, 150, 120), '<a:srcRect r="50000"/>')
    pic_crop_b = pic("PanelB", "rId2", (200, 180, 150, 120), '<a:srcRect l="50000"/>')
    smartart = (
        '<p:graphicFrame><p:nvGraphicFramePr><p:cNvPr id="9" name="Diagram"/><p:cNvGraphicFramePr/><p:nvPr/></p:nvGraphicFramePr>'
        f'<p:xfrm><a:off x="{emu(400)}" y="{emu(40)}"/><a:ext cx="{emu(280)}" cy="{emu(200)}"/></p:xfrm>'
        '<a:graphic><a:graphicData uri="http://schemas.openxmlformats.org/drawingml/2006/diagram">'
        '<dgm:relIds xmlns:dgm="http://schemas.openxmlformats.org/drawingml/2006/diagram" r:dm="rId4"/>'
        '</a:graphicData></a:graphic></p:graphicFrame>'
    )
    drawing1 = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<dsp:drawing xmlns:dsp="http://schemas.microsoft.com/office/drawing/2008/diagram" '
        'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main"><dsp:spTree>'
        '<dsp:nvGrpSpPr><dsp:cNvPr id="0" name=""/><dsp:cNvGrpSpPr/></dsp:nvGrpSpPr><dsp:grpSpPr/>'
        '<dsp:sp><dsp:nvSpPr><dsp:cNvPr id="1" name="Step1"/><dsp:cNvSpPr/></dsp:nvSpPr>'
        f'<dsp:spPr>{xfrm((10, 20, 120, 80))}<a:prstGeom prst="roundRect"/><a:solidFill><a:srgbClr val="DDEEFF"/></a:solidFill></dsp:spPr>'
        f'<dsp:txBody><a:bodyPr/>{para("Step One", sz=16)}</dsp:txBody></dsp:sp>'
        '</dsp:spTree></dsp:drawing>'
    )
    data1 = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<dgm:dataModel xmlns:dgm="http://schemas.openxmlformats.org/drawingml/2006/diagram" '
        'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main">'
        '<dgm:extLst><a:ext uri="http://schemas.microsoft.com/office/drawing/2008/diagram">'
        '<dsp:dataModelExt xmlns:dsp="http://schemas.microsoft.com/office/drawing/2008/diagram" relId="rId5"/>'
        '</a:ext></dgm:extLst></dgm:dataModel>'
    )
    path = tmp_path / "p2.pptx"
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("ppt/presentation.xml",
                   f'<?xml version="1.0" encoding="UTF-8"?><p:presentation {NS}>'
                   f'<p:sldIdLst><p:sldId id="256" r:id="rId1"/></p:sldIdLst>'
                   f'<p:sldSz cx="{emu(720)}" cy="{emu(405)}"/></p:presentation>')
        z.writestr("ppt/_rels/presentation.xml.rels", rels([("rId1", "slide", "slides/slide1.xml")]))
        z.writestr("ppt/slideMasters/slideMaster1.xml", MASTER)
        z.writestr("ppt/slideMasters/_rels/slideMaster1.xml.rels", rels([("rId1", "slideLayout", "../slideLayouts/slideLayout1.xml")]))
        z.writestr("ppt/slideLayouts/slideLayout1.xml", LAYOUT)
        z.writestr("ppt/slideLayouts/_rels/slideLayout1.xml.rels", rels([("rId1", "slideMaster", "../slideMasters/slideMaster1.xml")]))
        z.writestr("ppt/slides/slide1.xml", slide_xml(pic_svg + pic_flip + pic_crop_a + pic_crop_b + smartart))
        z.writestr("ppt/slides/_rels/slide1.xml.rels", rels([
            ("rId1", "slideLayout", "../slideLayouts/slideLayout1.xml"),
            ("rId2", "image", "../media/half.png"),
            ("rId3", "image", "../media/vec.svg"),
            ("rId4", "diagramData", "../diagrams/data1.xml"),
            ("rId5", "diagramDrawing", "../diagrams/drawing1.xml"),
        ]))
        z.writestr("ppt/media/half.png", half_png)
        z.writestr("ppt/media/vec.svg", svg_bytes)
        z.writestr("ppt/diagrams/data1.xml", data1)
        z.writestr("ppt/diagrams/drawing1.xml", drawing1)

    report = importer.import_file(path, tmp_path / "deck")
    assert not report["dropped"]
    slide = Deck.load(tmp_path / "deck").plain()["slides"][0]
    srcs = [f["src"] for f in slide["figures"]]
    assert any(s.endswith(".svg") for s in srcs)                       # svgBlip preferred
    assert len(slide["figures"]) == 4                                  # svg + flipped + 2 distinct cropped panels stay figures
    flipped_fig = slide["figures"][1]
    assert flipped_fig["crop"] == [0.2, 0.0, 0.9, 1.0]                 # crop reflected horizontally
    with Image.open(tmp_path / "deck" / flipped_fig["src"]) as fim:
        assert fim.getpixel((5, 50))[:3] == (0, 0, 255)                # blue is now on the left!
    texts = [e for e in slide["extras"] if e["type"] == "text"]
    assert any(t["text"] == "Step One" and t["box"][0] >= 500 for t in texts)


def test_keynote_import_file_and_package_bundle_and_errors(tmp_path: Path, monkeypatch):
    """`.key` single files and package-directory bundles import via Keynote export, record the original `.key` path in
    meta and figure cards, work for `-o out.html`, and report clear errors on permission/timeout/missing app."""
    sample_pptx = build_pptx(tmp_path / "sample.pptx")

    def fake_export(src: Path, out_pptx: Path, timeout=None) -> Path:
        out_pptx.write_bytes(sample_pptx.read_bytes())
        return out_pptx

    monkeypatch.setattr(importer, "export_keynote_to_pptx", fake_export)
    # 1. Single-file .key -> folder
    key_file = tmp_path / "talk.key"
    key_file.write_bytes(b"keynote-archive")
    report = importer.import_file(key_file, tmp_path / "deck_file")
    assert report["kind"] == "pptx"
    doc = Deck.load(tmp_path / "deck_file").plain()
    assert doc["meta"]["imported_from"].endswith("talk.key")
    card = cache.read_card(tmp_path / "deck_file" / "figures" / "image1")
    assert card["source"]["presentation"].endswith("talk.key")
    # 2. Package-directory .key -> standalone .html
    key_pkg = tmp_path / "bundle.key"
    key_pkg.mkdir()
    (key_pkg / "Index").mkdir()
    out_html = tmp_path / "bundle.html"
    report_html = importer.import_file(key_pkg, out_html)
    assert out_html.is_file() and report_html["path"] == out_html.resolve()
    assert Deck.load(out_html).plain()["meta"]["imported_from"].endswith("bundle.key")
    # 3. Missing Keynote app gives manual instructions
    monkeypatch.undo()
    monkeypatch.setenv("LIV_KEYNOTE_APP", str(tmp_path / "MissingKeynote.app"))
    with pytest.raises(importer.ImportFailed, match="Export To > PowerPoint"):
        importer.export_keynote_to_pptx(key_file, tmp_path / "nope.pptx")
