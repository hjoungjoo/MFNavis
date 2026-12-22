"""Build the offline Korean and English manuals and their diagram assets.

Run: python3 docs/manual/build_manual.py
Dependencies: Pillow, Markdown. PDF printing uses Chromium separately.
"""

import base64
import html
from pathlib import Path

import markdown
from PIL import Image, ImageDraw, ImageFont

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
ASSETS = HERE / "assets"
FONT = ROOT / "fonts/sarasa-mono-sc-light-nerd-font+patched.ttf"
RED = "#a53240"
INK = "#243345"
MUTED = "#596a7b"
LINE = "#ced8e1"
PAPER = "#ffffff"


class Diagram:
    """Keep PNG and editable SVG drawings in the same coordinate system."""

    def __init__(self, width, height, title):
        self.image = Image.new("RGB", (width, height), PAPER)
        self.draw = ImageDraw.Draw(self.image)
        self.svg = [
            f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" '
            f'height="{height}" viewBox="0 0 {width} {height}" role="img">',
            f"<title>{html.escape(title)}</title>",
            f'<rect width="{width}" height="{height}" fill="white"/>',
        ]

    def rect(self, x, y, w, h, fill=PAPER, outline=LINE, radius=12):
        self.draw.rounded_rectangle(
            (x, y, x + w, y + h), radius=radius, fill=fill, outline=outline, width=2
        )
        self.svg.append(
            f'<rect x="{x}" y="{y}" width="{w}" height="{h}" '
            f'rx="{radius}" fill="{fill}" stroke="{outline}" stroke-width="2"/>'
        )

    def text(self, x, y, value, size=22, color=INK):
        font = ImageFont.truetype(str(FONT), size)
        self.draw.text((x, y), value, font=font, fill=color)
        self.svg.append(
            f'<text x="{x}" y="{y + size}" fill="{color}" '
            f'font-family="DejaVu Sans,Arial,sans-serif" font-size="{size}">'
            f"{html.escape(value)}</text>"
        )

    def line(self, points, color=LINE, width=3):
        self.draw.line(points, fill=color, width=width)
        coords = " ".join(f"{x},{y}" for x, y in points)
        self.svg.append(
            f'<polyline points="{coords}" fill="none" stroke="{color}" '
            f'stroke-width="{width}"/>'
        )

    def save(self, name):
        self.image.save(ASSETS / f"{name}.png")
        (ASSETS / f"{name}.svg").write_text(
            "\n".join(self.svg + ["</svg>"]), encoding="utf-8"
        )


def branches(name, title, rows, footnote=""):
    step = 86
    height = 94 + len(rows) * step + (38 if footnote else 0)
    d = Diagram(1380, height, f"{title} menu structure")
    d.text(
        32,
        20,
        "MFNavis / Menu overview" if title == "MFNavis" else f"MFNavis / {title}",
        28,
        RED,
    )
    center = 82 + (len(rows) - 1) * step / 2 + 26
    d.rect(32, center - 27, 230, 56, RED, RED)
    d.text(49, center - 17, title, 25, PAPER)
    d.line([(262, center), (295, center)])
    d.line([(295, 108), (295, 108 + (len(rows) - 1) * step)])
    for i, (label, descriptions) in enumerate(rows):
        y = 82 + i * step
        d.line([(295, y + 26), (330, y + 26)])
        d.rect(330, y, 285, 56, "#f6f8fa")
        d.text(347, y + 13, label, 23)
        d.line([(615, y + 26), (647, y + 26)])
        for j, description in enumerate(descriptions):
            d.text(663, y + 3 + j * 29, description, 21, MUTED)
    if footnote:
        d.text(32, height - 40, footnote, 19, RED)
    d.save(name)


def make_diagrams():
    branches(
        "menu_overview",
        "MFNavis",
        [
            ("Start", ["Focus / Align / Align (Day) / GPS Status", "INDI *"]),
            ("Chart", ["Live sky chart / Zoom / Center object details"]),
            (
                "Objects",
                [
                    "All Filtered / By Catalog / Recent / Obs Lists",
                    "Custom / Name Search / Set Filters",
                ],
            ),
            ("SQM", ["Sky brightness", "Quick Menu: CALIB / SWEEP"]),
            (
                "Settings",
                [
                    "Quick / Display / Chart & View / Camera",
                    "Mount & GoTo / Controls / Connections / Sensors",
                ],
            ),
            (
                "Tools",
                [
                    "Status / Equipment / Place & Time / Polar Align",
                    "Diagnostics / System / Power",
                ],
            ),
        ],
        "* Visible only when Mount Control is On. Child lists are abbreviated.",
    )
    branches(
        "start_menu",
        "Start",
        [
            ("Focus", ["Camera focus / HFD / Exposure"]),
            ("Align", ["Select a star / Match eyepiece center"]),
            ("Align (Day)", ["Select a landmark / Save target point"]),
            ("GPS Status", ["Location fix / Satellites"]),
            (
                "INDI *",
                [
                    "STATUS / INIT / Guide",
                    "INIT: Connect / Set Location / Home / Park ...",
                ],
            ),
        ],
        "* Visible only when Mount Control is On.",
    )
    branches(
        "objects_menu",
        "Objects",
        [
            ("All Filtered", ["Filtered objects from selected catalogs"]),
            ("By Catalog", ["Planets / Comets / NGC / Messier", "DSO... / Stars..."]),
            ("Recent", ["Objects viewed during this session"]),
            ("Obs Lists", ["Saved observing lists"]),
            ("Custom", ["Enter RA / Dec"]),
            ("Name Search", ["Enter name / Open results"]),
            (
                "Set Filters",
                ["Reset All / Catalogs / Type", "Altitude / Magnitude / Observed"],
            ),
        ],
        "Object list -> RIGHT -> Object details -> RIGHT -> LOG",
    )
    branches(
        "settings_menu",
        "Settings",
        [
            ("Quick", ["Review settings in order / Save changes together"]),
            (
                "Display",
                [
                    "Theme / Soft IR Cut / Key Light / OLED Bright",
                    "Dim After / Off After Dim (A0) / Animation / Scroll / Language",
                ],
            ),
            (
                "Chart & View",
                [
                    "Center Object / Object Image / Coordinates / Reticle",
                    "Constellation / DSO / RA-DEC / Az Arrows",
                ],
            ),
            ("Camera", ["Exposure / Gain / Lens / Distortion / Camera Type"]),
            (
                "Mount & GoTo",
                [
                    "Mount Control / Mount Type / GoTo Type * / Track Guide *",
                    "Guide Setup * / Multi Align * / Backlash *",
                ],
            ),
            ("Controls", ["Key Mapping / Gamepad / Search Input"]),
            ("Connections", ["WiFi Mode / Bluetooth / WiFi Recover"]),
            ("Sensors", ["GPS Settings / Time Sync / IMU / Body Type"]),
        ],
        "* Visible only when Mount Control is On.",
    )
    branches(
        "tools_menu",
        "Tools",
        [
            ("Status", ["Overview / Camera / Mount / Position / Network / Power"]),
            ("Equipment", ["Telescope / Eyepiece"]),
            (
                "Place & Time",
                [
                    "GPS Status / Sync Status / Location / Set Time/Date / Reset",
                    "Location -> Load Location / Enter Coords / Save Location",
                ],
            ),
            ("Polar Align", ["Measure / Adjust"]),
            (
                "Diagnostics",
                [
                    "Console / Test Mode / Telemetry",
                    "Telemetry -> Record / Images / Replay",
                ],
            ),
            (
                "System",
                ["Information / Software Upd / Backup / Restore / Factory Reset"],
            ),
            ("Power", ["Sleep / Restart App / Reboot / Shutdown"]),
        ],
    )
    d = Diagram(1380, 290, "Observation quick start")
    labels = [
        ("01", "FOCUS"),
        ("02", "GPS/TIME"),
        ("03", "ALIGN"),
        ("04", "OBJECT"),
        ("05", "LOG"),
        ("06", "SHUTDOWN"),
    ]
    d.text(28, 18, "MFNavis / Observing sequence", 28, RED)
    for i, (number, label) in enumerate(labels):
        x = 25 + i * 225
        d.rect(x, 85, 202, 142, "#f6f8fa")
        d.text(x + 17, 100, number, 24, RED)
        d.text(x + 17, 153, label, 25)
        if i < len(labels) - 1:
            d.line([(x + 202, 157), (x + 223, 157)], RED)
    d.save("quick_start")
    d = Diagram(1380, 395, "MFNavis A0 keypad and joystick controls")
    d.text(28, 18, "MFNavis / A0 keypad", 28, RED)
    for row, values in enumerate(
        [("A7", "<8", ">9"), ("B4", "G5", "+6"), ("C1", "S2", "-3"), ("M", "X0", "□")]
    ):
        for col, label in enumerate(values):
            x, y = 28 + col * 108, 78 + row * 76
            fixed = label in ("M", "□")
            d.rect(x, y, 96, 64, RED if fixed else "#f6f8fa")
            d.text(
                x + (40 if label == "M" else 31),
                y + 10,
                label,
                30,
                PAPER if fixed else INK,
            )
    for i, value in enumerate(
        [
            "M   Function / Number mode    G5   GoTo / 5",
            "L   Hold to move the mount, release to stop",
            "R   Up / Down to choose, Right to open, Left to go back",
            "Hold R Left to return to the main menu",
            "Hold □ for the quick menu",
            "Function mode   □ + Plus / Minus adjusts OLED brightness",
        ]
    ):
        d.text(390, 73 + i * 51, value, 25)
    d.save("common_keys")
    d = Diagram(1380, 390, "INDI Guide numeric direction keys")
    d.text(28, 18, "MFNavis / INDI Guide", 28, RED)
    for row, values in enumerate(
        [("7", "8 N", "9"), ("4 W", "5", "6 E"), ("1", "2 S", "3")]
    ):
        for col, value in enumerate(values):
            x, y = 28 + col * 105, 86 + row * 87
            active = value in ("8 N", "4 W", "6 E", "2 S")
            d.rect(x, y, 94, 70, "#f9e9eb" if active else "#f6f8fa")
            d.text(x + 10, y + 19, value, 25, RED if active else MUTED)
    for i, value in enumerate(
        [
            "8 / 2 / 4 / 6: hold to move N / S / W / E",
            "Release direction key: stop manual motion",
            "Function mode   < slower / > faster",
            "SQUARE: Sync   0: Guide Correction toggle",
            "Function mode   X stops motion and tracking",
        ]
    ):
        d.text(390, 87 + i * 49, value, 24, RED if i == 4 else INK)
    d.save("mount_keys")


def make_html(language):
    labels = {
        "ko": {
            "title": "MFNavis 사용자 매뉴얼 LCD와 웹",
            "contents": "목차",
            "print": "인쇄 또는 PDF 저장",
            "download": "PDF 내려받기",
            "home": "웹 화면으로 돌아가기",
            "language": "Language / 언어",
            "korean": "한국어",
            "footer": "MFNavis · 사용자 매뉴얼 초안 · 2026년 12월 22일",
        },
        "en": {
            "title": "MFNavis User Manual LCD and Web",
            "contents": "Contents",
            "print": "Print or save as PDF",
            "download": "Download PDF",
            "home": "Back to web interface",
            "language": "Language",
            "korean": "Korean",
            "footer": "MFNavis · Draft user manual · December 22, 2026",
        },
    }[language]
    source = (HERE / f"user_manual_{language}.md").read_text(encoding="utf-8")
    content = markdown.markdown(source, extensions=["tables", "toc", "fenced_code"])
    import re

    if language == "en" and re.search(
        r"[\u1100-\u11ff\u3130-\u318f\uac00-\ud7a3]", source
    ):
        raise ValueError("The English manual must use English labels and prose")

    # Keep short instructions together so a heading does not land on a page
    # with only the start of its procedure or table.
    def keep_topic(match):
        topic = match.group(0)
        plain = html.unescape(re.sub(r"<[^>]+>", "", topic))
        return (
            '<section class="keep">' + topic + "</section>"
            if len(plain) < 300
            else topic
        )

    content = re.sub(r"<h3\b.*?(?=<h[23]\b|\Z)", keep_topic, content, flags=re.S)
    # Stable chapter anchors preserve the reading position across languages.
    content = re.sub(
        r'<h2 id="[^"]+">(\d+) ',
        lambda match: f'<h2 id="chapter-{match[1]}">{match[1]} ',
        content,
    )

    # Keep native pixels intact; arrange LCD and web captures with captions.
    def capture_gallery(match):
        pictures = re.findall(r"<img\b[^>]*>", match[0])
        lcd = all('src="assets/lcd/' in picture for picture in pictures)
        web = all('src="assets/web/' in picture for picture in pictures)
        if not (lcd or web):
            return match[0]
        figures = []
        for picture in pictures:
            caption = re.search(r'alt="([^"]*)"', picture)[1]
            figures.append(
                f"<figure>{picture}<figcaption>{caption}</figcaption></figure>"
            )
        classes = (
            ("lcd-gallery lcd-four" if len(figures) == 4 else "lcd-gallery")
            if lcd
            else "web-gallery"
        )
        return f'<div class="{classes}">' + "".join(figures) + "</div>"

    content = re.sub(
        r"<p>\s*(?:<img\b[^>]*>\s*)+</p>", capture_gallery, content, flags=re.S
    )
    content = content.replace(
        'src="assets/menu_overview.png"',
        'class="menu-overview" src="assets/menu_overview.png"',
    )
    # Keep the keypad and Chart control tables compact on A4.
    for chapter in (3, 5):
        start = content.index(f'<h2 id="chapter-{chapter}">')
        end = content.index(f'<h2 id="chapter-{chapter + 1}">')
        content = (
            content[:start]
            + '<section class="controls">'
            + content[start:end]
            + "</section>"
            + content[end:]
        )
    web_start = content.index('<h2 id="chapter-14">')
    web_content = re.sub(
        r"<h3\b[^>]*>[^<]*</h3>\s*<p>(?:(?!</p>).)*</p>\s*"
        r'<div class="web-gallery">.*?</div>',
        lambda match: '<section class="screen-intro">' + match[0] + "</section>",
        content[web_start:],
        flags=re.S,
    )
    content = (
        content[:web_start]
        + '<section class="web-manual">'
        + web_content
        + "</section>"
    )
    # All assets are embedded: the HTML can be read offline as a single file.
    for path in ASSETS.rglob("*.png"):
        uri = "data:image/png;base64," + base64.b64encode(path.read_bytes()).decode()
        content = content.replace(f"assets/{path.relative_to(ASSETS).as_posix()}", uri)
    font = base64.b64encode(
        (ROOT / "python/views/css/mfnavis-korean.woff2").read_bytes()
    ).decode()
    css = """
@font-face { font-family: MFKo; src: url(data:font/woff2;base64,FONT_DATA) format('woff2'); unicode-range: U+1100-11FF,U+3130-318F,U+AC00-D7AF; }
* { box-sizing: border-box; }
html { scroll-behavior: smooth; }
body { margin: 0; background: #e9edf1; color: #223042; font-family: MFKo,Arial,sans-serif; line-height: 1.8; }
main { max-width: 960px; margin: 32px auto; background: white; padding: 60px 68px; box-shadow: 0 8px 32px #20304015; }
h1 { font-size: 34px; line-height: 1.4; color: #982d3b; margin: 0 0 16px; }
h2 { font-size: 25px; color: #982d3b; line-height: 1.5; margin: 54px 0 22px; padding-top: 16px; border-top: 2px solid #982d3b; }
h3 { font-size: 19px; margin: 30px 0 12px; color: #223042; }
h1,h2,h3 { word-break: keep-all; overflow-wrap: break-word; }
h2 { scroll-margin-top: 120px; }
p { margin: 12px 0; }
strong { font-weight: 700; }
code { font-family: MFKo,Arial,sans-serif; background: #f2f4f7; color: #344459; padding: 2px 4px; border-radius: 3px; overflow-wrap: anywhere; }
img { display: block; width: 100%; height: auto; margin: 22px auto; }
.lcd-gallery { display: flex; flex-wrap: wrap; justify-content: center; gap: 20px; margin: 22px 0; }
.lcd-gallery figure { flex: 0 1 224px; margin: 0; break-inside: avoid; }
.lcd-gallery img { width: 100%; aspect-ratio: 1; margin: 0; border: 1px solid #223042; background: black; image-rendering: pixelated; }
.lcd-gallery figcaption { margin-top: 8px; font-size: 12px; line-height: 1.6; text-align: center; overflow-wrap: anywhere; }
.lcd-four { max-width: 530px; margin-left: auto; margin-right: auto; }
.web-gallery { margin: 22px 0; }
.web-gallery figure { margin: 0; break-inside: avoid; }
.web-gallery img { margin: 0; border: 1px solid #d8e0e7; }
.web-gallery figcaption { margin-top: 8px; font-size: 12px; line-height: 1.6; text-align: center; }
table { width: 100%; border-collapse: collapse; font-size: 13px; line-height: 1.7; margin: 18px 0 26px; }
th { text-align: left; background: #f0f3f6; color: #223042; font-weight: 700; }
th,td { border: 1px solid #d8e0e7; padding: 9px 11px; vertical-align: top; overflow-wrap: anywhere; }
td:first-child { width: 24%; }
.web-manual td:first-child { width: 38%; }
ol,ul { padding-left: 25px; }
li { padding-left: 3px; margin: 9px 0; }
nav { background: #f6f8fa; border-left: 4px solid #982d3b; margin: 26px 0 38px; padding: 20px 24px; }
nav a { color: #344459; text-decoration: none; display: block; font-size: 14px; line-height: 2.1; }
nav p { font-size: 17px; margin: 0 0 8px; color: #982d3b; font-weight: 400; }
.tools { position: sticky; top: 0; z-index: 10; background: #e9edf1; padding: 12px; max-width: 960px; margin: 24px auto 0; display: flex; flex-wrap: wrap; align-items: center; gap: 12px 18px; }
.tools a { color: #982d3b; }
.languages { display: flex; gap: 16px; }
.languages a[aria-current="page"] { font-weight: bold; text-decoration: none; }
button { border: 0; border-radius: 5px; background: #982d3b; color: white; padding: 12px 20px; font-family: inherit; cursor: pointer; }
.footer { margin-top: 38px; color: #617285; font-size: 12px; }
@media(max-width:700px) { main { padding: 28px 20px; margin: 0; } h1 { font-size: 27px; } table { font-size: 11px; } th,td { padding: 6px; } .tools { padding: 10px; margin: 0; } }
@page { size: A4; margin: 17mm 16mm 19mm;
 @bottom-left { content: 'MFNavis User Manual'; font-family: Arial,sans-serif; font-size: 8pt; color: #617285; }
 @bottom-right { content: counter(page); font-family: Arial,sans-serif; font-size: 8pt; color: #617285; }
}
@media print {
 body { background: white; font-size: 10pt; line-height: 1.75; -webkit-print-color-adjust: exact; print-color-adjust: exact; }
 html[lang="en"] body { font-size: 9.5pt; line-height: 1.65; }
 main { width: auto; max-width: none; margin: 0; padding: 0; box-shadow: none; }
 h1 { font-size: 27pt; } h2 { font-size: 19pt; break-before: page; margin: 0 0 16pt; padding-top: 10pt; }
 h3 { font-size: 13pt; margin: 18pt 0 8pt; break-after: avoid; }
 p { orphans: 3; widows: 3; }
 table { font-size: 8.5pt; line-height: 1.65; } th,td { padding: 5.5pt; }
 html[lang="en"] table { line-height: 1.5; }
 html[lang="en"] p { margin: 10px 0; }
 html[lang="en"] li { margin: 7px 0; }
 html[lang="en"] table { margin: 14px 0 20px; }
 thead { display: table-header-group; } tr { break-inside: avoid; }
 img { max-height: 195mm; object-fit: contain; break-inside: avoid; margin: 14pt auto; }
 #chapter-2 + p + .lcd-gallery { float: left; width: 24%; margin: 8pt 0; }
 .menu-overview { width: 74%; margin: 8pt 0 8pt auto; }
 .controls p:has(+ table) { break-after: avoid; }
 .controls table { margin: 9pt 0; line-height: 1.5; }
 .controls th, .controls td { padding: 4pt; }
 .controls .lcd-gallery { margin: 6pt 0; }
 .controls .lcd-gallery figure { flex-basis: 35mm; }
 .controls h3 { margin: 12pt 0 6pt; }
 .lcd-gallery { gap: 6mm; margin: 12pt 0; }
 .lcd-gallery figure { flex-basis: 43mm; }
 .lcd-gallery img { margin: 0; max-height: none; }
 .lcd-gallery figcaption { font-size: 8pt; line-height: 1.5; margin-top: 5pt; }
 .lcd-four { max-width: 120mm; }
 .web-gallery { margin: 12pt 0; }
 .web-gallery img { max-height: 125mm; }
 .web-gallery figcaption { font-size: 8pt; line-height: 1.5; margin-top: 5pt; }
 li { break-inside: avoid; } nav { padding: 14pt 20pt; margin: 18pt 0; }
 .keep { break-inside: avoid; }
 .screen-intro { break-inside: avoid; }
 .tools,.footer { display: none; }
}
""".replace("FONT_DATA", font)
    headings = re.findall(r'<h2 id="([^"]+)">(.*?)</h2>', content)
    nav = (
        f'<nav aria-label="{labels["contents"]}"><p>{labels["contents"]}</p>'
        + "".join(
            f'<a href="#{identifier}">{label}</a>' for identifier, label in headings
        )
        + "</nav>"
    )
    first = content.index("<h2 ")
    content = content[:first] + nav + content[first:]
    language_links = "".join(
        f'<a href="user_manual_{code}.html" lang="{code if language == "ko" else "en"}" hreflang="{code}"'
        + (' aria-current="page"' if code == language else "")
        + f">{name}</a>"
        for code, name in (("ko", labels["korean"]), ("en", "English"))
    )
    output = (
        f'<!doctype html><html lang="{language}"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width,initial-scale=1">'
        f'<title>{labels["title"]}</title><style>' + css + "</style></head><body>"
        f'<div class="tools"><div class="languages" role="navigation" aria-label="{labels["language"]}">'
        + language_links
        + f'</div><a href="user_manual_{language}.pdf" download>{labels["download"]}</a>'
        + f'<button onclick="window.print()">{labels["print"]}</button>'
        + f'<a class="web-home" href="/" hidden>{labels["home"]}</a></div>'
        "<main>"
        + content
        + f'<p class="footer">{labels["footer"]}</p>'
        + """</main><script>
if (location.protocol === 'http:' || location.protocol === 'https:') {
  document.querySelector('.web-home').hidden = false;
}
document.querySelectorAll('.languages a').forEach(function(link) {
  link.addEventListener('click', function() {
    var chapters = Array.from(document.querySelectorAll('h2[id]'));
    var anchorOffset = parseFloat(getComputedStyle(chapters[0]).scrollMarginTop);
    var current = chapters.filter(function(chapter) {
      return chapter.getBoundingClientRect().top <= anchorOffset + 2;
    }).pop();
    if (current) link.hash = current.id;
  });
});
</script></body></html>"""
    )
    (HERE / f"user_manual_{language}.html").write_text(output, encoding="utf-8")
    print(
        f"Built {language}: {len(headings)} chapters, {len(list(ASSETS.glob('*.png')))} diagrams, offline HTML"
    )


if __name__ == "__main__":
    ASSETS.mkdir(exist_ok=True)
    make_diagrams()
    for language in ("ko", "en"):
        make_html(language)
