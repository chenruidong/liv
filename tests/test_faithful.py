"""The faithful import (`liv import`, the default; pptx_faithful.py): a synthetic presentation written with zipfile whose
master, layout and theme carry what real decks inherit (a background, a decoration, bullets, colours, typefaces), and
slides with shapes, gradients, shadows, rotation, arrows, style references and an embedded typeface.  What is asserted is
what lands in deck.yaml and theme.yaml, that the deck loads and resolves, and what the renderer draws in Chromium."""
import json
import struct
import time
import zipfile
from pathlib import Path

import pytest
from PIL import Image

from liv import cli, importer, yamlio
from liv.model import Deck

EMU = 12700
NS = ('xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" '
      'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships" '
      'xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main"')
REL = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
CARLITO = Path(__file__).resolve().parents[1] / "src" / "liv" / "web" / "fonts" / "Carlito-Regular.ttf"


def e(v: float) -> int:
    return int(round(v * EMU))


def rels(items) -> str:
    body = "".join(f'<Relationship Id="{i}" Type="{REL}/{t}" Target="{target}"/>' for i, t, target in items)
    return '<?xml version="1.0"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">' + body + "</Relationships>"


def xfrm(box, rot: int = 0, flip: str = "") -> str:
    x, y, w, h = box
    return f'<a:xfrm{f" rot={chr(34)}{rot}{chr(34)}" if rot else ""}{flip}><a:off x="{e(x)}" y="{e(y)}"/><a:ext cx="{e(w)}" cy="{e(h)}"/></a:xfrm>'


def run(text: str, sz: float = 20, color: str = "", face: str = "", bold: bool = False) -> str:
    fill = f'<a:solidFill><a:srgbClr val="{color}"/></a:solidFill>' if color else ""
    latin = f'<a:latin typeface="{face}"/>' if face else ""
    return f'<a:r><a:rPr lang="en" sz="{int(sz * 100)}"{" b=" + chr(34) + "1" + chr(34) if bold else ""}>{fill}{latin}</a:rPr><a:t>{text}</a:t></a:r>'


def sp(name: str, box, geom: str = "rect", fill: str = "", line: str = "", text: str = "", ph: str = "", anchor: str = "",
       extra_sppr: str = "", style: str = "", rot: int = 0, insets: str = "", bodypr_extra: str = "") -> str:
    ph_xml = f'<p:nvPr><p:ph type="{ph}"/></p:nvPr>' if ph else "<p:nvPr/>"
    body = f'<p:txBody><a:bodyPr {insets} {f"anchor={chr(34)}{anchor}{chr(34)}" if anchor else ""}{bodypr_extra}/><a:lstStyle/>{text}</p:txBody>' if text else ""
    return (f'<p:sp><p:nvSpPr><p:cNvPr id="2" name="{name}"/><p:cNvSpPr/>{ph_xml}</p:nvSpPr>'
            f'<p:spPr>{xfrm(box, rot)}<a:prstGeom prst="{geom}"><a:avLst/></a:prstGeom>{fill}{line}{extra_sppr}</p:spPr>{style}{body}</p:sp>')


def solid(rgb: str) -> str:
    return f'<a:solidFill><a:srgbClr val="{rgb}"/></a:solidFill>'


THEME = f"""<?xml version="1.0"?><a:theme {NS} name="T"><a:themeElements><a:clrScheme name="c">
<a:dk1><a:srgbClr val="111111"/></a:dk1><a:lt1><a:srgbClr val="FFFFFF"/></a:lt1><a:dk2><a:srgbClr val="1F3A5F"/></a:dk2><a:lt2><a:srgbClr val="EEEEEE"/></a:lt2>
<a:accent1><a:srgbClr val="2E75B6"/></a:accent1><a:accent2><a:srgbClr val="C55A11"/></a:accent2><a:accent3><a:srgbClr val="548235"/></a:accent3>
<a:accent4><a:srgbClr val="BF9000"/></a:accent4><a:accent5><a:srgbClr val="7030A0"/></a:accent5><a:accent6><a:srgbClr val="7F7F7F"/></a:accent6>
<a:hlink><a:srgbClr val="0563C1"/></a:hlink><a:folHlink><a:srgbClr val="954F72"/></a:folHlink></a:clrScheme>
<a:fontScheme name="f"><a:majorFont><a:latin typeface="Georgia"/></a:majorFont><a:minorFont><a:latin typeface="Calibri"/></a:minorFont></a:fontScheme>
<a:fmtScheme name="x"><a:lnStyleLst><a:ln w="6350"/><a:ln w="12700"/><a:ln w="19050"/></a:lnStyleLst>
<a:effectStyleLst><a:effectStyle><a:effectLst/></a:effectStyle><a:effectStyle><a:effectLst><a:outerShdw blurRad="50800" dist="38100" dir="2700000"><a:srgbClr val="000000"><a:alpha val="40000"/></a:srgbClr></a:outerShdw></a:effectLst></a:effectStyle></a:effectStyleLst>
</a:fmtScheme></a:themeElements></a:theme>"""

MASTER = f"""<?xml version="1.0"?><p:sldMaster {NS}><p:cSld><p:bg><p:bgPr>{solid("F5F5F0")}</p:bgPr></p:bg><p:spTree>
{sp("Master bar", (0, 500, 960, 40), fill='<a:solidFill><a:schemeClr val="accent2"/></a:solidFill>')}
{sp("Title", (64, 40, 832, 70), ph="title", text='<a:p><a:r><a:t>Click to edit</a:t></a:r></a:p>')}
{sp("Num", (860, 505, 60, 24), ph="sldNum", text='<a:p><a:r><a:t>#</a:t></a:r></a:p>')}
</p:spTree></p:cSld>
<p:txStyles><p:titleStyle><a:lvl1pPr algn="ctr"><a:defRPr sz="4000" b="1"><a:solidFill><a:schemeClr val="tx2"/></a:solidFill><a:latin typeface="+mj-lt"/></a:defRPr></a:lvl1pPr></p:titleStyle>
<p:bodyStyle><a:lvl1pPr marL="342900" indent="-342900"><a:lnSpc><a:spcPct val="90000"/></a:lnSpc><a:spcBef><a:spcPts val="1000"/></a:spcBef><a:buChar char="&#8226;"/><a:defRPr sz="2400"><a:solidFill><a:schemeClr val="tx1"/></a:solidFill><a:latin typeface="+mn-lt"/></a:defRPr></a:lvl1pPr>
<a:lvl2pPr marL="742950" indent="-285750"><a:spcBef><a:spcPts val="600"/></a:spcBef><a:buChar char="&#8211;"/><a:defRPr sz="2000"/></a:lvl2pPr></p:bodyStyle><p:otherStyle><a:lvl1pPr><a:defRPr sz="1800"/></a:lvl1pPr></p:otherStyle></p:txStyles></p:sldMaster>"""

LAYOUT = f"""<?xml version="1.0"?><p:sldLayout {NS}><p:cSld name="Content"><p:spTree>
{sp("Logo", (880, 20, 50, 30), geom="ellipse", fill='<a:solidFill><a:schemeClr val="accent1"/></a:solidFill>')}
{sp("Body", (64, 130, 832, 330), ph="body", text='<a:p><a:r><a:t>Click</a:t></a:r></a:p>')}
</p:spTree></p:cSld></p:sldLayout>"""


def slide_xml(body: str, bg: str = "") -> str:
    return (f'<?xml version="1.0"?><p:sld {NS}><p:cSld>{bg}<p:spTree><p:nvGrpSpPr><p:cNvPr id="1" name=""/><p:cNvGrpSpPr/><p:nvPr/></p:nvGrpSpPr>'
            f'<p:grpSpPr/>{body}</p:spTree></p:cSld></p:sld>')


def eot(ttf: bytes) -> bytes:
    """An uncompressed Embedded OpenType file around a TrueType font (what PowerPoint stores in ppt/fonts/*.fntdata)."""
    header = struct.pack("<IIII", 82 + len(ttf), len(ttf), 0x20002, 0) + bytes(66)
    return header + ttf


def build(path: Path, slides: dict[int, str], media: dict[str, bytes] | None = None, backgrounds: dict[int, str] | None = None,
          embed: dict[str, bytes] | None = None, master: str = MASTER) -> Path:
    media = media or {}
    names = list(media)
    embed = embed or {}
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("[Content_Types].xml", '<?xml version="1.0"?><Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"/>')
        z.writestr("_rels/.rels", rels([("rId1", "officeDocument", "ppt/presentation.xml")]))
        ids = "".join(f'<p:sldId id="{255 + n}" r:id="rId{n + 10}"/>' for n in slides)
        fonts = "".join(f'<p:embeddedFont><p:font typeface="{face}"/><p:regular r:id="rIdF{k}"/></p:embeddedFont>' for k, face in enumerate(embed))
        z.writestr("ppt/presentation.xml", f'<?xml version="1.0"?><p:presentation {NS}><p:sldIdLst>{ids}</p:sldIdLst><p:sldSz cx="{e(960)}" cy="{e(540)}"/>'
                                           f'{"<p:embeddedFontLst>" + fonts + "</p:embeddedFontLst>" if fonts else ""}</p:presentation>')
        z.writestr("ppt/_rels/presentation.xml.rels", rels([(f"rId{n + 10}", "slide", f"slides/slide{n}.xml") for n in slides]
                                                           + [(f"rIdF{k}", "font", f"fonts/font{k}.fntdata") for k, _ in enumerate(embed)]))
        for k, data in enumerate(embed.values()):
            z.writestr(f"ppt/fonts/font{k}.fntdata", eot(data))
        z.writestr("ppt/theme/theme1.xml", THEME)
        z.writestr("ppt/slideMasters/slideMaster1.xml", master)
        z.writestr("ppt/slideLayouts/slideLayout1.xml", LAYOUT)
        z.writestr("ppt/slideLayouts/_rels/slideLayout1.xml.rels", rels([("rId1", "slideMaster", "../slideMasters/slideMaster1.xml")]))
        for n, body in slides.items():
            z.writestr(f"ppt/slides/slide{n}.xml", slide_xml(body, (backgrounds or {}).get(n, "")))
            z.writestr(f"ppt/slides/_rels/slide{n}.xml.rels", rels([("rId1", "slideLayout", "../slideLayouts/slideLayout1.xml")]
                                                                   + [(f"rId{k + 2}", "image", f"../media/{name}") for k, name in enumerate(names)]))
        for name, data in media.items():
            z.writestr(f"ppt/media/{name}", data)
    return path


def png(path: Path, size=(200, 100), color="#3366aa") -> bytes:
    Image.new("RGB", size, color).save(path)
    return path.read_bytes()


# ----------------------------------------------------------------------------------------------------- the deck ---
SLIDE_ONE = "".join([
    sp("Title", (64, 40, 832, 70), ph="title", text='<a:p><a:r><a:rPr lang="en"/><a:t>Hello</a:t></a:r></a:p>'),
    '<p:sp><p:nvSpPr><p:cNvPr id="20" name="N"/><p:cNvSpPr/><p:nvPr><p:ph type="sldNum" idx="12"/></p:nvPr></p:nvSpPr><p:spPr/>'
    '<p:txBody><a:bodyPr/><a:lstStyle/><a:p><a:fld id="{1}" type="slidenum"><a:t>1</a:t></a:fld></a:p></p:txBody></p:sp>',
    sp("Body", (64, 130, 600, 300), ph="body", text=(
        '<a:p>' + run("First point", 24).replace('sz="2400"', 'sz="2400"') + '</a:p>'
        '<a:p><a:pPr lvl="1"/>' + run("A detail", 20) + '</a:p>')),
    sp("Pill", (700, 140, 200, 50), geom="roundRect", fill=solid("1F5FA8"), line='<a:ln w="38100">' + solid("103060") + '<a:prstDash val="dash"/></a:ln>',
       anchor="ctr", insets='lIns="0" tIns="0" rIns="0" bIns="0"', text='<a:p><a:pPr algn="ctr"/>' + run("A pill", 16, "FFFFFF", "Mystery Sans", True) + "</a:p>"),
    sp("Gradient", (700, 220, 200, 60), fill='<a:gradFill><a:gsLst><a:gs pos="0"><a:srgbClr val="FF0000"/></a:gs><a:gs pos="100000"><a:srgbClr val="0000FF"/></a:gs></a:gsLst><a:lin ang="5400000"/></a:gradFill>'),
    sp("Triangle", (700, 300, 80, 80), geom="triangle", fill=solid("00AA00")),
    sp("Tilted", (800, 300, 80, 40), fill=solid("AA00AA"), rot=1800000),
    sp("Shadowed", (700, 400, 80, 40), fill=solid("DDDD00"), extra_sppr='<a:effectLst><a:outerShdw blurRad="63500" dist="50800" dir="2700000"><a:srgbClr val="000000"><a:alpha val="50000"/></a:srgbClr></a:outerShdw></a:effectLst>'),
    sp("Styled", (800, 400, 80, 40), style='<p:style><a:lnRef idx="2"><a:schemeClr val="accent3"/></a:lnRef><a:fillRef idx="1"><a:schemeClr val="accent1"/></a:fillRef><a:effectRef idx="2"><a:schemeClr val="accent1"/></a:effectRef><a:fontRef idx="minor"><a:schemeClr val="lt1"/></a:fontRef></p:style>'),
    f'<p:cxnSp><p:nvCxnSpPr><p:cNvPr id="9" name="Arrow"/><p:cNvCxnSpPr/><p:nvPr/></p:nvCxnSpPr><p:spPr>{xfrm((100, 470, 300, 0))}<a:prstGeom prst="line"/>'
    f'<a:ln w="25400">{solid("333333")}<a:tailEnd type="triangle"/></a:ln></p:spPr></p:cxnSp>',
])


@pytest.fixture
def imported(tmp_path: Path):
    pic = png(tmp_path / "pic.png")
    src = build(tmp_path / "talk.pptx", {
        1: SLIDE_ONE,
        2: sp("Card", (100, 150, 300, 200), fill=solid("FFFFFF"), line='<a:ln w="12700">' + solid("999999") + "</a:ln>")
        + '<p:pic><p:nvPicPr><p:cNvPr id="3" name="Plot" descr="a plot"/><p:cNvPicPr/><p:nvPr/></p:nvPicPr><p:blipFill><a:blip r:embed="rId2"/><a:stretch><a:fillRect/></a:stretch></p:blipFill>'
        f'<p:spPr>{xfrm((120, 170, 260, 160))}<a:prstGeom prst="rect"/></p:spPr></p:pic>',
    }, media={"plot.png": pic}, backgrounds={2: f'<p:bg><p:bgPr><a:gradFill><a:gsLst><a:gs pos="0"><a:srgbClr val="FFFFFF"/></a:gs><a:gs pos="100000"><a:srgbClr val="DDDDFF"/></a:gs></a:gsLst><a:lin ang="5400000"/></a:gradFill></p:bgPr></p:bg>'},
        embed={"Quasar": CARLITO.read_bytes()})
    out = tmp_path / "deck"
    report = importer.import_file(src, out)
    doc = yamlio.plain(yamlio.load(out / "deck.yaml"))
    theme = yamlio.plain(yamlio.load(out / "theme.yaml"))
    return out, doc, theme, report


def extras(slide: dict) -> dict:
    return {x["id"]: x for x in slide.get("extras", [])}


def test_every_slide_is_free_and_the_deck_loads_clean(imported):
    out, doc, theme, report = imported
    assert [s["template"] for s in doc["slides"]] == ["free", "free"]
    deck = Deck.load(out)
    assert [f for f in deck.findings if f.level == "error"] == []
    assert report["faithful"] is True and report["counts"]["free"] == 2


def test_the_theme_carries_typefaces_palette_title_band_and_numbers(imported):
    out, doc, theme, report = imported
    assert theme["fonts"] == {"serif": "Liberation Serif", "sans": "Carlito"}           # Georgia and Calibri are not embedded
    assert theme["colors"]["ink"] == "#111111" and theme["colors"]["accent2"] == "#c55a11" and theme["colors"]["paper"] == "#f5f5f0"
    assert theme["roles"]["title"]["align"] == "center" and theme["roles"]["title"]["size"] == 40 and theme["roles"]["title"]["weight"] == "bold"
    assert theme["boxes"]["title"] == [71.2, 43.6, 817.6, 70] and theme["boxes"]["number"] == [860, 505, 60, 24]     # right edge of the master's number box
    assert theme["page_numbers"] is True                                               # a slide carries the number placeholder
    assert theme["floor"] == 16                                                         # the original's smallest text (the pill's)
    assert doc["theme"] == "theme.yaml"


def test_the_title_pins_nothing_when_it_is_the_themes(imported):
    out, doc, theme, report = imported
    first = doc["slides"][0]
    assert first["title"] == "Hello" and "boxes" not in first                          # the box and the look are the theme's


def test_a_shape_with_text_is_one_text_element(imported):
    out, doc, theme, report = imported
    pill = next(x for x in extras(doc["slides"][0]).values() if x.get("text") == "A pill")
    assert pill["type"] == "text" and pill["fill"] == "#1f5fa8" and pill["stroke"] == "#103060" and pill["dash"] == "dashed"
    assert pill["box"] == [698.5, 138.5, 203, 53] and pill["inset"] == [1.5, 1.5, 1.5, 1.5]      # the 3 pt outline is centred on the edge
    assert pill["radius"] and pill["style"]["valign"] == "middle" and pill["style"]["align"] == "center"
    assert pill["style"]["weight"] == "bold" and pill["style"]["color"] == "#ffffff"
    resolved = Deck.load(out).resolved()["slides"][0]["elements"]
    el = next(x for x in resolved if x["id"] == pill["id"])
    assert el["kind"] == "text" and el["fill"] == "#1f5fa8" and el["inset"] == [1.5, 1.5, 1.5, 1.5]


def test_no_typeface_is_written_without_a_face(imported):
    out, doc, theme, report = imported
    pill = next(x for x in extras(doc["slides"][0]).values() if x.get("text") == "A pill")
    assert pill["style"]["family"] == "Liberation Sans"                                  # Mystery Sans: neither embedded nor vendored
    assert report["substituted"]["Mystery Sans"] == "Liberation Sans" and report["substituted"]["Georgia"] == "Liberation Serif"
    assert [f["family"] for f in theme["font_faces"]] == ["Quasar"] and (out / "fonts" / "Quasar-Regular.ttf").read_bytes() == CARLITO.read_bytes()
    assert report["fonts"] == ["Quasar"]


def test_bullets_margins_and_spacing_are_inherited_from_the_master(imported):
    out, doc, theme, report = imported
    body = next(x for x in extras(doc["slides"][0]).values() if x.get("text", "").startswith("First point"))
    assert body["lines"][0]["bullet"] == "•" and body["lines"][0]["margin"] == 27 and body["lines"][0]["indent"] == -27
    assert body["lines"][1]["bullet"] == "–" and body["lines"][1]["margin"] == 58.5 and body["lines"][1]["size"] == 20
    assert body["style"]["size"] == 24 and body["style"]["leading"] == 1.08                # 90% of a single line (1.2 sizes)
    assert "before" not in body["lines"][0] and body["lines"][1]["before"] == 6


def test_shapes_gradients_shadows_rotation_arrows_and_style_references(imported):
    out, doc, theme, report = imported
    xs = list(extras(doc["slides"][0]).values())
    gradient = next(x for x in xs if x["type"] == "rect" and str(x.get("fill")).startswith("linear-gradient"))
    assert gradient["fill"] == "linear-gradient(180deg, #ff0000 0%, #0000ff 100%)"
    tri = next(x for x in xs if x["type"] == "path" and x["d"].startswith("M40.00 0.00"))
    assert tri["view"] == [80, 80] and tri["fill"] == "#00aa00"
    assert next(x for x in xs if x.get("rotate") == 30)["fill"] == "#aa00aa"
    shadowed = next(x for x in xs if x.get("fill") == "#dddd00")
    assert shadowed["shadow"] == [2.8, 2.8, 5, "rgba(0, 0, 0, 0.500)"]
    styled = next(x for x in xs if x.get("fill") == "accent1" and x["type"] == "rect")          # fillRef accent1: a token of the palette
    assert styled["stroke"] == "accent3" and styled["width"] == 1 and styled["shadow"]       # lnRef 2: the theme's 1 pt line
    arrow = next(x for x in xs if x["type"] == "arrow")
    assert arrow["from"] == [100, 470] and arrow["to"] == [400, 470] and arrow["stroke"] == "#333333"


def test_the_layout_and_master_decorations_are_copied_under_everything(imported):
    out, doc, theme, report = imported
    first, second = doc["slides"]
    decor = first["extras"][:2]
    assert [x["type"] for x in decor] == ["rect", "path"] and all(x["z"] == -1 for x in decor)     # the master's bar, the layout's logo
    assert decor[0]["fill"] == "accent2" and decor[0]["box"] == [0, 500, 960, 40]
    assert all(x.get("z") != -1 for x in first["extras"][2:])                                      # the slide's own shapes sit above
    assert [x["box"] for x in second["extras"][:2]] == [x["box"] for x in decor]                    # every slide of the layout has them


def test_backgrounds_the_slides_own_or_the_masters(imported):
    out, doc, theme, report = imported
    assert "background" not in doc["slides"][0]                                           # the master's, which is the theme's paper
    assert doc["slides"][1]["background"].startswith("linear-gradient(180deg, #ffffff 0%, #ddddff 100%)")
    resolved = Deck.load(out).resolved()["slides"]
    assert resolved[0]["background"] is None and resolved[1]["background"]["color"].startswith("linear-gradient")


def test_a_card_under_a_picture_stays_under_it(imported):
    out, doc, theme, report = imported
    second = doc["slides"][1]
    card = next(x for x in second["extras"] if x["type"] == "rect" and not x["id"].startswith("master"))
    assert card["z"] == -1 and second["figures"] and second["boxes"][second["figures"][0]["id"]] == [120, 170, 260, 160]
    resolved = Deck.load(out).resolved()["slides"][1]["elements"]
    ids = [x["id"] for x in resolved]
    assert ids.index(card["id"]) < ids.index(second["figures"][0]["id"])                  # drawn before the figure


def test_a_dark_masters_colour_map_is_followed(tmp_path: Path):
    dark = MASTER.replace('<a:solidFill><a:srgbClr val="F5F5F0"/></a:solidFill>', '<a:solidFill><a:schemeClr val="bg1"/></a:solidFill>').replace(
        "<p:txStyles>", '<p:clrMap bg1="dk1" tx1="lt1" bg2="dk2" tx2="lt2" accent1="accent1" accent2="accent2" accent3="accent3" accent4="accent4" accent5="accent5" accent6="accent6" hlink="hlink" folHlink="folHlink"/><p:txStyles>')
    body = (sp("Title", (64, 40, 832, 70), ph="title", text='<a:p><a:r><a:rPr lang="en"/><a:t>Dark</a:t></a:r></a:p>')
            + sp("Note", (64, 200, 400, 40), text='<a:p><a:r><a:rPr lang="en" sz="2000"><a:solidFill><a:schemeClr val="tx2"/></a:solidFill></a:rPr><a:t>soft</a:t></a:r></a:p>')
            + sp("Plain", (64, 260, 400, 40), text='<a:p><a:r><a:rPr lang="en" sz="2000"/><a:t>plain</a:t></a:r></a:p>'))
    out = tmp_path / "deck"
    importer.import_file(build(tmp_path / "dark.pptx", {1: body}, master=dark), out)
    theme = yamlio.plain(yamlio.load(out / "theme.yaml"))
    doc = yamlio.plain(yamlio.load(out / "deck.yaml"))
    assert theme["colors"]["paper"] == "#111111" and theme["colors"]["ink"] == "#ffffff"       # bg1 is dk1, tx1 is lt1
    xs = extras(doc["slides"][0])
    assert xs["text1"]["style"]["color"] == "lt2" or xs["text1"]["style"]["color"] == "#eeeeee"  # tx2 is lt2
    assert "color" not in xs["text2"]["style"]                                                   # the default is the theme's ink
    assert "background" not in doc["slides"][0]


def test_shapes_without_a_position_never_stop_the_import(tmp_path: Path):
    body = ('<p:sp><p:nvSpPr><p:cNvPr id="2" name="T"/><p:cNvSpPr/><p:nvPr><p:ph type="title"/></p:nvPr></p:nvSpPr><p:spPr/>'
            '<p:txBody><a:bodyPr/><a:lstStyle/><a:p><a:r><a:t>No box</a:t></a:r></a:p></p:txBody></p:sp>'
            '<p:sp><p:nvSpPr><p:cNvPr id="3" name="Loose"/><p:cNvSpPr/><p:nvPr/></p:nvSpPr><p:spPr/>'
            '<p:txBody><a:bodyPr/><a:lstStyle/><a:p><a:r><a:t>Loose text</a:t></a:r></a:p></p:txBody></p:sp>')
    out = tmp_path / "deck"
    report = importer.import_file(build(tmp_path / "x.pptx", {1: body}), out)
    assert [f for f in Deck.load(out).findings if f.level == "error"] == []
    assert any("no position" in m for _, m in report["messages"])


def test_the_mapping_tests_decks_also_import_faithfully(tmp_path: Path):
    """Every deck the template-mapping tests build (tables, text with no position, linked pictures, sections, hidden
    slides, notes) imports through the default path and loads without errors."""
    import test_pptx as T
    decks = [T.build_pptx(tmp_path / "talk.pptx"), T.build_pptx(tmp_path / "square.pptx", page=(720, 540))]
    media = {"image1.png": png(tmp_path / "a.png")}
    decks.append(T.build_custom(tmp_path / "custom.pptx", {1: T.FIRST, 2: T.sp("Text", T.para("Some text", sz=18), (50, 50, 300, 40))}, media))
    for k, src in enumerate(decks):
        out = tmp_path / f"deck{k}"
        report = importer.import_file(src, out)
        deck = Deck.load(out)
        assert [f for f in deck.findings if f.level == "error"] == [], src.name
        assert report["faithful"] and deck.resolved()["slides"]


def test_the_map_flag_keeps_the_old_import(tmp_path: Path):
    src = build(tmp_path / "talk.pptx", {1: SLIDE_ONE})
    cli.main(["import", str(src), "-o", str(tmp_path / "mapped"), "--map"])
    doc = yamlio.plain(yamlio.load(tmp_path / "mapped" / "deck.yaml"))
    assert not (tmp_path / "mapped" / "theme.yaml").exists() and doc["slides"][0]["template"] in ("title", "figure", "text", "free")
    assert all(x["type"] != "rect" for x in doc["slides"][0].get("extras", []))


def test_a_path_without_data_is_an_error(tmp_path: Path):
    (tmp_path / "deck.yaml").write_text("liv: 1\nslides:\n  - id: a\n    template: free\n    extras:\n      - {id: p, type: path, box: [0, 0, 10, 10]}\n", encoding="utf-8")
    assert any("path needs" in f.message for f in Deck.load(tmp_path).findings)


def test_text_with_lines_resolves_and_keeps_its_text(tmp_path: Path):
    (tmp_path / "deck.yaml").write_text(
        "liv: 1\nslides:\n  - id: a\n    template: free\n    background: '#112233'\n    extras:\n"
        "      - {id: t, type: text, text: \"one\\ntwo\", box: [10, 10, 300, 100], style: {size: 20}, fill: '#fff', radius: [6, 6, 0, 0], inset: [4, 4, 4, 4],\n"
        "         lines: [{bullet: '•', margin: 20, indent: -20}, {margin: 20}]}\n", encoding="utf-8")
    slide = Deck.load(tmp_path).resolved()["slides"][0]
    t = next(x for x in slide["elements"] if x["id"] == "t")
    assert t["lines"][0]["bullet"] == "•" and t["radius"] == [6, 6, 0, 0] and t["text"] == "one\ntwo" and slide["background"] == {"color": "#112233"}


# ------------------------------------------------------------------------------------------------- in a browser ---
# Records when the stage was last rebuilt (as in test_ui.py), so a test can wait for the editor to go quiet before it clicks.
STAGE_WATCH = """
window.__lastRender = 0;
document.addEventListener('DOMContentLoaded', () => {
  const stage = document.getElementById('stage');
  if (stage) new MutationObserver(() => { window.__lastRender = performance.now(); }).observe(stage, {childList: true});
});
"""


def until(fn, what: str, timeout: float = 6.0):
    """Call ``fn`` until it returns something truthy (returned); fail with ``what`` and the last value on timeout."""
    deadline = time.monotonic() + timeout
    while True:
        last = fn()
        if last:
            return last
        if time.monotonic() > deadline:
            raise AssertionError(f"timed out after {timeout:g} s waiting for {what}; last value: {last!r}")
        time.sleep(0.05)


def quiet(page) -> None:
    """After a write the server's deck event rebuilds the stage: wait for it, so the next click is not lost in between."""
    time.sleep(0.2)
    page.wait_for_function("performance.now() - window.__lastRender > 250")


def test_the_renderer_draws_shapes_paragraphs_backgrounds_and_the_shape_is_one_clickable_element(imported, chromium):
    from liv.server import Background
    out, doc, theme, report = imported
    bg = Background(out)
    context = chromium.new_context(viewport={"width": 1600, "height": 1000})
    context.add_init_script(STAGE_WATCH)
    try:
        page = context.new_page()
        problems = []
        page.on("pageerror", lambda err: problems.append(str(err)))
        page.goto(bg.base + "/print")
        page.wait_for_selector(".slide", state="attached")
        slides = page.locator(".slide")
        assert slides.count() == 2
        first = slides.nth(0)
        pill = first.locator('.el-text.shaped:has-text("A pill")')
        assert pill.count() == 1
        css = pill.evaluate("n => { const s = getComputedStyle(n); return {bg: s.backgroundColor, radius: s.borderTopLeftRadius, borderStyle: s.borderTopStyle}; }")
        assert css["bg"] == "rgb(31, 95, 168)" and css["borderStyle"] == "dashed" and css["radius"] != "0px"
        body = first.locator('.el-text:has-text("First point") .para')
        assert body.count() == 2 and body.nth(0).get_attribute("data-bu") == "•"
        assert first.locator("svg.el-path").count() == 2 and first.locator(".el-rect").count() >= 4
        assert slides.nth(1).evaluate("n => getComputedStyle(n).backgroundImage").startswith("linear-gradient")
        assert page.evaluate("[...document.fonts].some(f => f.family.includes('Quasar'))") is True       # the embedded face is declared
        assert problems == []
        # the editor: the pill is one element, selected by a click anywhere on it, and a drag moves shape and text together
        editor = context.new_page()
        editor.goto(bg.base + "/")
        editor.wait_for_selector("#stage .slide")
        editor.wait_for_timeout(800)
        extras = lambda: {x["id"]: x for x in yamlio.plain(yamlio.load(out / "deck.yaml"))["slides"][0]["extras"]}   # noqa: E731
        selected = lambda: editor.locator("#sel-id").inner_text()                                                     # noqa: E731
        pid = next(x["id"] for x in doc["slides"][0]["extras"] if x.get("text") == "A pill")
        box = editor.locator(f'#stage [data-el="{pid}"]').bounding_box()
        editor.mouse.click(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
        until(lambda: selected() == pid, "a click on the pill to select it")
        before = yamlio.plain(yamlio.load(out / "deck.yaml"))
        editor.mouse.move(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
        editor.mouse.down()
        editor.mouse.move(box["x"] + box["width"] / 2 + 40, box["y"] + box["height"] / 2 + 20, steps=4)
        editor.mouse.up()
        old = next(x for x in before["slides"][0]["extras"] if x["id"] == pid)
        until(lambda: extras()[pid]["box"] != old["box"], "the drag of the pill to be written")
        after = yamlio.plain(yamlio.load(out / "deck.yaml"))
        new = next(x for x in after["slides"][0]["extras"] if x["id"] == pid)
        assert new["box"] != old["box"] and new["fill"] == old["fill"] and new["text"] == old["text"]
        quiet(editor)
        # a shape without text (a triangle, a path) is clickable and movable too
        tri = next(x for x in after["slides"][0]["extras"] if x["type"] == "path" and x["d"].startswith("M40.00"))
        tbox = editor.locator(f'#stage [data-el="{tri["id"]}"]').bounding_box()
        cx, cy = tbox["x"] + tbox["width"] / 2, tbox["y"] + tbox["height"] * 0.75
        editor.keyboard.press("Escape")
        editor.mouse.click(cx, cy)
        until(lambda: selected() == tri["id"], "a click on the triangle to select it")
        editor.mouse.move(cx, cy)
        editor.mouse.down()
        editor.mouse.move(cx - 30, cy + 20, steps=4)
        editor.mouse.up()
        until(lambda: extras()[tri["id"]]["box"] != tri["box"], "the drag of the triangle to be written")
        moved = extras()[tri["id"]]
        assert moved["box"] != tri["box"] and moved["d"] == tri["d"]
        quiet(editor)
        # a text with bullets is edited as plain text and written back whole, its `lines` intact
        body = next(x for x in after["slides"][0]["extras"] if str(x.get("text", "")).startswith("First point"))
        editor.keyboard.press("Escape")
        editor.locator(f'#stage [data-el="{body["id"]}"] .txt').dblclick()
        editor.wait_for_selector(f'#stage .el.editing[data-el="{body["id"]}"]', timeout=5000)
        editor.keyboard.press("ControlOrMeta+a")
        editor.keyboard.type("Changed point")
        editor.keyboard.press("Enter")
        editor.keyboard.type("Second line")
        editor.keyboard.press("Escape")
        until(lambda: extras()[body["id"]]["text"] == "Changed point\nSecond line", "the edited text to be written")
        edited = extras()[body["id"]]
        assert edited["text"] == "Changed point\nSecond line" and edited["lines"] == body["lines"] and "\n\n" not in edited["text"]
        quiet(editor)
        # Enter at its end: a third line, with the bullet and indent of the line it was typed from
        editor.locator(f'#stage [data-el="{body["id"]}"] .txt').dblclick()
        editor.wait_for_selector(f'#stage .el.editing[data-el="{body["id"]}"]', timeout=5000)
        editor.keyboard.press("ControlOrMeta+a")
        editor.keyboard.press("ArrowRight")                                                 # the caret at the end
        editor.keyboard.press("Enter")
        editor.keyboard.type("A third line")
        editor.keyboard.press("Escape")
        until(lambda: extras()[body["id"]]["text"] == "Changed point\nSecond line\nA third line", "the third line to be written")
        third = extras()[body["id"]]
        assert third["text"] == "Changed point\nSecond line\nA third line" and third["lines"] == body["lines"] + [body["lines"][1]]
        quiet(editor)
        assert editor.locator(f'#stage [data-el="{body["id"]}"] .para[data-bu]').count() == 3
    finally:
        context.close()
        bg.close()


def test_the_size_stepper_stops_at_the_decks_own_floor(tmp_path: Path, chromium):
    """A deck whose theme says `floor: 12` steps 16 pt text down to 14 and 12, not up to 18; at the floor it stops."""
    from liv.server import Background
    (tmp_path / "deck.yaml").write_text(
        "liv: 1\ntheme: {floor: 12}\nslides:\n  - id: a\n    template: free\n    extras:\n"
        "      - {id: t, type: text, text: small caption, box: [100, 100, 300, 40], style: {size: 16}}\n", encoding="utf-8")
    bg = Background(tmp_path)
    context = chromium.new_context(viewport={"width": 1600, "height": 1000})
    context.add_init_script(STAGE_WATCH)
    try:
        page = context.new_page()
        page.goto(bg.base + "/")
        page.wait_for_selector("#stage .slide")
        page.wait_for_timeout(800)
        box = page.locator('#stage [data-el="t"]').bounding_box()
        page.mouse.click(box["x"] + 5, box["y"] + 5)
        until(lambda: page.locator("#sel-id").inner_text() == "t", "a click on the caption to select it")
        size = lambda: yamlio.plain(yamlio.load(tmp_path / "deck.yaml"))["slides"][0]["extras"][0]["style"]["size"]   # noqa: E731
        sizes = []
        for press in range(3):
            last = sizes[-1] if sizes else 16
            page.keyboard.press("[")
            if press < 2:                                    # a step down is written: wait for it, then for the redraw
                until(lambda: size() != last, f"press {press + 1} of [ to be written")
                quiet(page)
            else:                                            # at the floor nothing is written: give it the time it had
                page.wait_for_timeout(700)
            sizes.append(size())
        assert sizes == [14, 12, 12]
    finally:
        context.close()
        bg.close()
