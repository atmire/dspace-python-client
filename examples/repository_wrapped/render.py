"""
Render a wrapped report as a self-contained HTML page, then print it to PDF with headless
Chromium (Playwright). Fonts (Fira Sans, SIL OFL 1.1) and the Atmire logo are embedded as
data URIs, so the HTML also opens on its own in any browser.
"""

from __future__ import annotations

import base64
from datetime import UTC, datetime
from html import escape
from pathlib import Path
from typing import Self

from dspace_client import promo

from .insights import (
    Hint,
    competition_ranks,
    deposits_story,
    fmt,
    full_text_share,
    growth_lead,
    growth_pct,
    hints_lead,
    plural,
    repo_all_good,
    repo_highlights,
    repo_hints,
    repo_lead,
    repo_persona,
    thanks_text,
    tied,
    usage_drop,
    usage_facts,
    usage_hook,
    usage_story,
    user_all_good,
    user_highlights,
    user_hints,
    user_lead,
    user_persona,
    word,
)
from .model import ItemRef, RepositoryYear, Usage, UserYear

ASSETS = Path(__file__).parent / "assets"
MONTH_ABBR = ["J", "F", "M", "A", "M", "J", "J", "A", "S", "O", "N", "D"]


def _data_uri(path: Path, mime: str) -> str:
    return f"data:{mime};base64,{base64.b64encode(path.read_bytes()).decode()}"


def _font_faces() -> str:
    faces = []
    for weight, name in ((300, "Light"), (400, "Regular"), (600, "SemiBold"), (700, "Bold")):
        uri = _data_uri(ASSETS / "fonts" / f"FiraSans-{name}.otf", "font/otf")
        faces.append(
            f"@font-face{{font-family:'Fira Sans';font-weight:{weight};font-style:normal;"
            f"src:url('{uri}') format('opentype');}}"
        )
    return "\n".join(faces)


CSS = """
:root{--blue:#006AA4;--blue-light:#63B3DE;--navy:#03466D;--ink:#5B5754;--green:#578726;
      --fill:#F1F6FA;--rule:#DFDFDF}
@page{size:A4;margin:16mm 15mm 16mm 15mm}
@page :first{margin:0}
*{box-sizing:border-box}
html,body{margin:0;padding:0}
body{font-family:'Fira Sans',Helvetica,Arial,sans-serif;font-weight:400;color:var(--ink);
     font-size:10.5pt;line-height:1.45;-webkit-print-color-adjust:exact;print-color-adjust:exact}
a{color:var(--blue);text-decoration:none}
h2{font-weight:700;color:var(--blue);font-size:26pt;line-height:1.1;margin:0 0 2mm}
h3{font-weight:600;color:var(--navy);font-size:13pt;margin:7mm 0 2.5mm}
.lead{font-weight:300;font-size:13pt;margin:0 0 7mm}
.page{break-before:page;position:relative}
.cover{height:297mm;width:210mm;position:relative;overflow:hidden;background:#fff}
.cover .logo{position:absolute;top:18mm;left:18mm;height:15mm}
.cover .art{position:absolute;right:-30mm;bottom:-6mm;width:190mm}
.cover .title{position:absolute;left:18mm;top:62mm;right:18mm}
.cover .year{font-weight:700;font-size:118pt;line-height:.9;color:var(--blue);letter-spacing:-2pt}
.cover .wrapped{font-weight:300;font-size:40pt;color:var(--navy);margin-top:2mm}
.cover .who{font-weight:600;font-size:17pt;color:var(--ink);margin-top:12mm}
.cover .where{font-weight:300;font-size:13pt;color:var(--ink)}
.cover .by{font-size:9pt;color:var(--blue);font-weight:600;margin-top:10mm;
           letter-spacing:.8pt;text-transform:uppercase}
.strip{display:flex;justify-content:space-between;align-items:center;border-bottom:1px solid var(--rule);
       padding-bottom:2.5mm;margin-bottom:8mm;font-size:8.5pt;color:#8a8682}
.strip img{height:7mm}
.stats{display:grid;grid-template-columns:repeat(3,1fr);gap:5mm;margin:0 0 6mm}
.stat{background:var(--fill);border-radius:4mm;padding:4mm 5mm 3.5mm;break-inside:avoid}
.stat .n{font-weight:700;font-size:26pt;color:var(--blue);line-height:1}
.stat .l{font-weight:600;color:var(--navy);margin-top:2mm}
.stat .s{font-size:8.5pt;color:#8a8682;margin-top:1mm}
.persona{background:linear-gradient(120deg,var(--blue),var(--navy));color:#fff;border-radius:5mm;
         padding:8mm 9mm;margin:0 0 7mm;position:relative;overflow:hidden;break-inside:avoid}
.persona .k{text-transform:uppercase;letter-spacing:1pt;font-size:8.5pt;opacity:.85}
.persona .t{font-weight:700;font-size:24pt;margin:1mm 0}
.persona .b{font-weight:300;font-size:12pt;max-width:120mm}
.persona svg{position:absolute;right:-6mm;bottom:-8mm;width:62mm;opacity:.9}
ul.facts{list-style:none;padding:0;margin:0}
ul.facts li{padding:2.2mm 0 2.2mm 8mm;position:relative;border-bottom:1px solid #eee;font-size:11pt}
ul.facts li:before{content:'';position:absolute;left:0;top:3.6mm;border-left:2.4mm solid transparent;
     border-right:2.4mm solid transparent;border-bottom:4mm solid var(--blue-light)}
.chart{break-inside:avoid;margin:0 0 4mm}
.caption{font-size:8.5pt;color:#8a8682;margin:-1.5mm 0 1.5mm}
.chart .legend{font-size:8.5pt;color:#8a8682}
.legend i{display:inline-block;width:3mm;height:3mm;border-radius:.6mm;margin:0 1.2mm 0 3mm;vertical-align:-.3mm}
.hero{display:grid;grid-template-columns:1fr 1fr;gap:5mm;margin-bottom:5mm}
.card{border:1px solid var(--rule);border-radius:4mm;padding:5mm;break-inside:avoid}
.card .k{text-transform:uppercase;letter-spacing:.8pt;font-size:8pt;color:var(--blue);font-weight:600}
.card .t{font-weight:600;font-size:12.5pt;color:var(--navy);margin:2mm 0 1mm;line-height:1.25}
.card .m{font-size:9pt;color:#8a8682}
.card .big{font-weight:700;font-size:22pt;color:var(--blue);margin-top:2mm}
ol.top{list-style:none;counter-reset:r;padding:0;margin:0}
ol.top li{counter-increment:r;display:flex;gap:4mm;align-items:baseline;padding:2mm 0;
          border-bottom:1px solid #eee;break-inside:avoid}
ol.top li:before{content:counter(r);font-weight:700;color:var(--blue);width:6mm;flex:none;font-size:12pt}
ol.top li[data-rank]:before{content:attr(data-rank)}
ol.top .t{flex:1}
ol.top .t small{display:block;color:#8a8682;font-size:8.5pt}
ol.top .c{font-weight:600;color:var(--navy);white-space:nowrap}
.cols{display:grid;grid-template-columns:1fr 1fr;gap:8mm}
.hint{border-left:2mm solid var(--blue-light);background:var(--fill);border-radius:0 4mm 4mm 0;
      padding:4.5mm 6mm;margin:0 0 5mm;break-inside:avoid}
.hint .t{font-weight:700;color:var(--navy);font-size:13pt}
.hint p{margin:1.5mm 0 2mm}
.hint ul{margin:0;padding-left:5mm;font-size:9.5pt}
.hint li{margin:.8mm 0}
.hint li small{color:#8a8682}
.allgood{background:var(--fill);border-radius:4mm;padding:8mm;font-size:13pt;font-weight:300}
table.users{width:100%;border-collapse:collapse;font-size:9.5pt}
table.users th{text-align:left;font-weight:600;color:var(--blue);border-bottom:2px solid var(--blue);
               padding:2mm 1.5mm;font-size:8.5pt;text-transform:uppercase;letter-spacing:.4pt}
table.users td{border-bottom:1px solid #eee;padding:2.2mm 1.5mm;vertical-align:top}
table.users td.n{text-align:right;font-weight:600;color:var(--navy);white-space:nowrap}
table.users th.n{text-align:right}
table.users tr{break-inside:avoid}
table.users small{color:#8a8682;display:block}
.thanks{background:linear-gradient(135deg,var(--blue),var(--navy));color:#fff;border-radius:6mm;
        padding:12mm 12mm 10mm;position:relative;overflow:hidden}
.thanks h2{color:#fff;font-size:30pt}
.thanks p{font-weight:300;font-size:12.5pt;text-align:justify;hyphens:auto}
.thanks h4{font-weight:600;font-size:11pt;text-transform:uppercase;letter-spacing:1pt;margin:8mm 0 2mm}
.thanks .dyk{background:rgba(255,255,255,.12);border-radius:3mm;padding:4mm 5mm;margin:3mm 0;
             font-size:10.5pt;text-align:justify;hyphens:auto}
.thanks a{color:#fff}
.thanks .url{font-weight:700;font-size:15pt;margin-top:6mm}
.hook{margin-top:6mm;background:linear-gradient(135deg,var(--blue),var(--navy));color:#fff;
       border-radius:6mm;padding:10mm 11mm}
.hook .k{text-transform:uppercase;letter-spacing:1pt;font-size:8.5pt;opacity:.85}
.hook h3{color:#fff;font-size:21pt;margin:1.5mm 0 3.5mm}
.hook p{font-weight:300;font-size:12pt;line-height:1.5;text-align:justify;hyphens:auto;margin:0 0 5mm}
.hook a{color:#fff;font-weight:700;font-size:13pt}
.slots{display:grid;grid-template-columns:repeat(3,1fr);gap:5mm;margin-top:8mm}
.slot{box-sizing:border-box;border:1.2pt dashed #b9c6cf;border-radius:4mm;padding:5mm;color:#6b7780}
.slot .k{text-transform:uppercase;letter-spacing:.8pt;font-size:8pt;color:var(--blue)}
.slot .q{font-size:30pt;font-weight:700;color:#c9d3da;margin:2mm 0}
.slot p{font-size:9.5pt;margin:0}
.audience h3{margin:5mm 0 2mm}
.audience .lead{margin-bottom:5mm}
.audience .card{padding:4mm 5mm}
.audience .card .t{font-size:11pt}
.audience .card .big{font-size:18pt}
.powered{font-size:8.5pt;color:#006AA4;font-weight:600;margin-top:5mm}
.method{font-size:8pt;color:#8a8682;margin-top:8mm;line-height:1.4}
.method b{color:var(--ink)}
"""

MOUNTAINS = (
    '<svg viewBox="0 0 200 150" xmlns="http://www.w3.org/2000/svg">'
    '<polygon points="0,150 75,0 112,74 75,150" fill="#006AA4"/>'
    '<polygon points="55,150 112,36 150,108 128,150" fill="#63B3DE"/>'
    '<polygon points="118,150 150,96 182,150" fill="#03466D"/></svg>'
)

COVER_ART = (
    '<svg viewBox="0 0 200 160" xmlns="http://www.w3.org/2000/svg">'
    '<polygon points="10,160 90,10 130,88 92,160" fill="#006AA4"/>'
    '<polygon points="70,160 130,46 172,124 150,160" fill="#63B3DE" opacity=".95"/>'
    '<polygon points="140,160 172,108 205,160" fill="#03466D"/>'
    '<polygon points="0,160 30,104 58,160" fill="#63B3DE" opacity=".55"/></svg>'
)


def e(value: object) -> str:
    return escape(str(value), quote=True)


def bar_chart(series: list[tuple[str, list[int], str]], *, height: int = 150) -> str:
    """Monthly grouped bar chart as inline SVG. series: (label, 12 values, colour)."""
    width, left, bottom, top = 640, 36, 22, 12
    peak = max([max(v) for _, v, _ in series] + [1])
    plot_h = height - bottom - top
    slot = (width - left) / 12
    bar_w = (slot * 0.7) / len(series)
    parts = [
        f'<svg viewBox="0 0 {width} {height}" width="100%" xmlns="http://www.w3.org/2000/svg">'
    ]
    for frac in (0.5, 1.0):
        y = top + plot_h * (1 - frac)
        parts.append(f'<line x1="{left}" x2="{width}" y1="{y:.1f}" y2="{y:.1f}" stroke="#e6e6e6"/>')
        parts.append(
            f'<text x="{left - 5}" y="{y + 3:.1f}" font-size="9" text-anchor="end" fill="#8a8682">'
            f"{e(fmt(peak * frac))}</text>"
        )
    for m in range(12):
        x0 = left + m * slot + slot * 0.15
        for i, (_label, values, colour) in enumerate(series):
            h = plot_h * values[m] / peak
            x = x0 + i * bar_w
            parts.append(
                f'<rect x="{x:.1f}" y="{top + plot_h - h:.1f}" width="{bar_w - 1.5:.1f}" '
                f'height="{max(h, 0):.1f}" rx="2" fill="{colour}"/>'
            )
        parts.append(
            f'<text x="{left + m * slot + slot / 2:.1f}" y="{height - 6}" font-size="10" '
            f'text-anchor="middle" fill="#8a8682">{MONTH_ABBR[m]}</text>'
        )
    parts.append("</svg>")
    legend = "".join(f'<i style="background:{c}"></i>{e(label)}' for label, _, c in series)
    return f'<div class="chart">{"".join(parts)}<div class="legend">{legend}</div></div>'


def stat(number: int | str, label: str, sub: str = "") -> str:
    n = fmt(number) if isinstance(number, int) else number
    sub_html = f'<div class="s">{e(sub)}</div>' if sub else ""
    return f'<div class="stat"><div class="n">{e(n)}</div><div class="l">{e(label)}</div>{sub_html}</div>'


def shorten(text: str, limit: int | None) -> str:
    """Cut a long title at a word boundary with an ellipsis, so it cannot push a page over."""
    text = " ".join(text.split())
    if limit is None or len(text) <= limit:
        return text
    cut = text[: limit - 1].rsplit(" ", 1)[0] if " " in text[: limit - 1] else text[: limit - 1]
    return cut.rstrip(" ,.;:-–—(") + "…"


#: Longest titles shown, in characters: about two lines in a half-width list or a card.
#: The full title is one click away (titles link to the item) and in the tooltip.
LIST_TITLE = 55
CARD_TITLE = 80
FILE_NAME = 60
HINT_TITLE = 100  # one line of a full-width "make next year better" list


def link(ref: ItemRef, limit: int | None = None) -> str:
    title = e(shorten(ref.title, limit))
    full = f' title="{e(ref.title)}"' if limit and len(ref.title) > limit else ""
    return f'<a href="{e(ref.url)}"{full}>{title}</a>' if ref.url else title


def top_list(
    refs: list[ItemRef], unit: str, *, note_as_sub: bool = False, ranks: list[int] | None = None
) -> str:
    """unit is singular ("view"); it is pluralised per row. ranks: the number shown per row
    (default 1, 2, 3, ...)."""
    if not refs:
        return '<p class="m">Nothing to show yet.</p>'
    rows = []
    for n, r in enumerate(refs):
        sub = f"<small>{e(shorten(r.note, FILE_NAME))}</small>" if (note_as_sub and r.note) else ""
        rank = f' data-rank="{ranks[n]}"' if ranks else ""
        rows.append(
            f'<li{rank}><span class="t">{link(r, LIST_TITLE)}{sub}</span><span class="c">{e(plural(r.count, unit))}</span></li>'
        )
    return f'<ol class="top">{"".join(rows)}</ol>'


def facet_list(pairs: list[tuple[str, int]], unit: str) -> str:
    """Plain labels with counts (authors, subjects); unit is singular."""
    rows = [
        f'<li><span class="t">{e(label)}</span><span class="c">{e(plural(n, unit))}</span></li>'
        for label, n in pairs
    ]
    return f'<ol class="top">{"".join(rows)}</ol>'


def columns(blocks: list[str]) -> str:
    """Two blocks side by side; one block on its own; nothing when empty."""
    blocks = [b for b in blocks if b]
    if not blocks:
        return ""
    if len(blocks) == 1:
        return blocks[0]
    return f'<div class="cols">{"".join(f"<div>{b}</div>" for b in blocks)}</div>'


def countries_list(countries: list[tuple[str, int]], limit: int = 5) -> str:
    rows = [
        f'<li><span class="t"><span class="country" data-cc="{e(cc)}">{e(cc)}</span></span>'
        f'<span class="c">{fmt(n)}</span></li>'
        for cc, n in countries[:limit]
    ]
    return f'<ol class="top">{"".join(rows)}</ol>' if rows else ""


def hook_page(label: str, logo: str, heading: str, status: str | None, detail: str | None,
              year: int, *, personal: bool) -> str:  # fmt: skip
    """No usage figures: say plainly what this page would have shown, and how to get it."""
    title, text = usage_hook(status, detail, year, personal=personal)
    who = "your new" if personal else "the repository's"
    tiles = [
        ("Views and downloads", f"How often {who} items were read in {year}, month by month"),
        (
            "Greatest hits",
            f"{'Your' if personal else 'The'} most viewed {'new ' if personal else ''}items and most "
            "downloaded files",
        ),
        ("Readers' countries", "Where in the world the readers came from"),
    ]
    tiles_html = "".join(
        f'<div class="slot"><div class="k">{e(k)}</div><div class="q">?</div><p>{e(t)}</p></div>'
        for k, t in tiles
    )
    slots = f'<div class="slots">{tiles_html}</div>'
    if personal and status == "available":  # nothing is missing: there was no usage to show
        slots = ""
    return (
        f'<section class="page">{strip(label, logo)}<h2>{e(heading)}</h2>'
        '<div class="hook"><div class="k">Atmire Content and Usage Analysis</div>'
        f"<h3>{e(title)}</h3><p>{e(text)}</p>"
        f'<a href="{promo._ATMIRE_URL}">www.atmire.com</a></div>'
        f"{slots}</section>"
    )


def audience_page(label: str, logo: str, heading: str, usage: Usage, year: int, *,
                  personal: bool) -> str:  # fmt: skip
    cards = []
    # A person's usage covers what they deposited in the year (or the newest N of that).
    newest = (
        f"your {fmt(usage.items_covered)} most recent {word(usage.items_covered, 'deposit')}"
        if usage.items_covered
        else ""
    )
    scope = f"in {year}, for {newest or 'what you deposited that year'}"
    if usage.views:
        cards.append(
            stat(
                usage.views,
                word(usage.views, "view") + (" of your new items" if personal else ""),
                scope if personal else "",
            )
        )
    if usage.downloads:
        cards.append(
            stat(
                usage.downloads,
                word(usage.downloads, "download") + (" of your new files" if personal else ""),
                scope if personal else "",
            )
        )
    if usage.countries:
        n = len(usage.countries)
        cards.append(stat(n, word(n, "country", "countries") + " reached"))
    lead = usage_story(usage, year) or f"Who read what in {year}."
    # Downloads are often a tiny fraction of views: bars that small would just be invisible.
    if max(usage.monthly_downloads, default=0) * 20 < max(usage.monthly_views, default=0):
        chart = "<h3>Views per month</h3>" + bar_chart(
            [("views", usage.monthly_views, "#006AA4")], height=115
        )
    else:
        chart = "<h3>Views and downloads per month</h3>" + bar_chart(
            [
                ("views", usage.monthly_views, "#006AA4"),
                ("downloads", usage.monthly_downloads, "#63B3DE"),
            ],
            height=115,
        )
    hero = []
    if usage.top_items:
        top = usage.top_items[0]
        kicker = "Tied for most viewed" if tied(usage.top_items) else "Most viewed item"
        hero.append(
            f'<div class="card"><div class="k">{kicker}</div><div class="t">{link(top, CARD_TITLE)}</div>'
            f'<div class="big">{e(plural(top.count, "view"))}</div></div>'
        )
    if usage.top_files:
        f = usage.top_files[0]
        kicker = "Tied for most downloaded" if tied(usage.top_files) else "Most downloaded file"
        hero.append(
            f'<div class="card"><div class="k">{kicker}</div><div class="t">{link(f, CARD_TITLE)}</div>'
            f'<div class="m">{e(shorten(f.note or "", FILE_NAME))}</div>'
            f'<div class="big">{e(plural(f.count, "download"))}</div></div>'
        )
    # #1 is the card above: the list shows the runners-up, numbered by rank (ties share one).
    ranks = competition_ranks(usage.top_items)
    runners = usage.top_items[1:4]
    runners_heading = "Also among the most viewed" if 1 in ranks[1:4] else "Runners-up"
    lists = columns(
        [
            (f"<h3>{runners_heading}</h3>" + top_list(runners, "view", ranks=ranks[1:4]))
            if runners
            else "",
            (
                "<h3>Most visitors came from</h3>"
                '<p class="caption">Views and downloads by visitor country</p>'
                + countries_list(usage.countries, limit=3)
            )
            if usage.countries
            else "",
        ]
    )
    facts = usage_facts(usage, year)
    # Interest in new items fades by itself: for a person a drop needs no explanation, and
    # no "on average" pace either.
    drop = usage_drop(usage, year)
    if drop:
        # An "on average" pace across a drop like that would mislead.
        facts = [] if personal else [drop]
    pace = "".join(f'<p class="caption">{e(f)}</p>' for f in facts)
    covered = (
        f'<p class="method">These figures cover only {newest or f"the items you deposited in {year}"}.</p>'
        if personal
        else ""
    )
    return (
        f'<section class="page audience">{strip(label, logo)}<h2>{e(heading)}</h2>'
        f'<p class="lead">{e(lead)}</p><div class="stats">{"".join(cards)}</div>'
        f'{chart}{pace}<div class="hero">{"".join(hero)}</div>{lists}{covered}'
        '<p class="powered">Powered by the Atmire Usage Analysis bundle.</p>'
        '<p class="method">Usage figures exclude known robots and crawlers. Today\'s automated '
        "traffic can closely resemble human visitors, so the counts are best read as an "
        "indication of interest rather than an exact number of human readers.</p></section>"
    )


def usage_section(label: str, logo: str, heading: str, usage: Usage | None, status: str | None,
                  detail: str | None, year: int, *, personal: bool) -> str:  # fmt: skip
    if usage is not None and usage.any:
        return audience_page(label, logo, heading, usage, year, personal=personal)
    return hook_page(label, logo, heading, status, detail, year, personal=personal)


def strip(label: str, logo: str) -> str:
    return f'<div class="strip"><span>{e(label)}</span><img src="{logo}" alt="Atmire"></div>'


def persona_box(kicker: str, persona: tuple[str, str]) -> str:
    title, blurb = persona
    return (
        f'<div class="persona"><div class="k">{e(kicker)}</div><div class="t">{e(title)}</div>'
        f'<div class="b">{e(blurb)}</div>{MOUNTAINS}</div>'
    )


def hints_html(hints: list[Hint]) -> str:
    out = []
    for h in hints:
        items = "".join(
            f"<li>{link(r, HINT_TITLE)}{f' <small>· {e(r.note)}</small>' if r.note else ''}</li>"
            for r in h.items
        )
        more = f"<li><small>… and {fmt(h.more)} more</small></li>" if h.more else ""
        lst = f"<ul>{items}{more}</ul>" if (items or more) else ""
        out.append(
            f'<div class="hint"><div class="t">{e(h.title)}</div><p>{e(h.text)}</p>{lst}</div>'
        )
    return "".join(out)


def facts_html(facts: list[str], limit: int = 5) -> str:
    """The first few facts; a page-one overflow would leave a nearly empty page behind."""
    facts = facts[:limit]
    return (
        '<ul class="facts">' + "".join(f"<li>{e(f)}</li>" for f in facts) + "</ul>" if facts else ""
    )


def document(title: str, body: str) -> str:
    return f"""<!doctype html><html lang="en"><head><meta charset="utf-8"><title>{e(title)}</title>
<style>{_font_faces()}{CSS}</style></head><body>{body}
<script>
try {{
  const names = new Intl.DisplayNames(['en'], {{type: 'region'}});
  document.querySelectorAll('.country').forEach(el => {{
    try {{ el.textContent = names.of(el.dataset.cc) || el.dataset.cc; }} catch (err) {{}}
  }});
}} catch (err) {{}}
</script>
</body></html>"""


def cover(year: int, who: str, where: str, logo: str) -> str:
    return (
        f'<section class="cover"><img class="logo" src="{logo}" alt="Atmire">'
        f'<div class="title"><div class="year">{year}</div><div class="wrapped">Wrapped</div>'
        f'<div class="who">{e(who)}</div><div class="where">{e(where)}</div>'
        f'<div class="by">Prepared for you by Atmire</div></div>'
        f'<div class="art">{COVER_ART}</div></section>'
    )


CLIENT_URL = "https://github.com/atmire/dspace-python-client"


def closing(label: str, logo: str, notes: list[str], method: str, thanks: str) -> str:
    facts = "".join(f'<div class="dyk">{e(f)}</div>' for f in promo._ATMIRE_FACTS[:3])
    notes_html = "".join(f"<br>{e(n)}" for n in notes)
    generated = datetime.now(UTC).strftime("%d %B %Y")
    return f"""<section class="page">{strip(label, logo)}
<div class="thanks"><h2>Thank you!</h2>
<p>{e(thanks)}</p>
<h4>Did you know?</h4>{facts}
<div class="url"><a href="{promo._ATMIRE_URL}">www.atmire.com</a></div></div>
<div class="method"><b>About these numbers.</b> {e(method)} Generated on {generated} with the
open-source <a href="{CLIENT_URL}">DSpace Python Client</a> by Atmire
({CLIENT_URL.removeprefix("https://")}).{notes_html}</div></section>"""


def render_user(u: UserYear, *, repo_name: str, notes: list[str]) -> str:
    logo = _data_uri(ASSETS / "atmire-logo.png", "image/png")
    label = f"{u.year} Wrapped · {u.name}"
    cards = []
    if u.deposited:
        cards.append(stat(u.deposited, word(u.deposited, "item deposited", "items deposited")))
    if u.approvals:
        cards.append(
            stat(u.approvals, word(u.approvals, "submission approved", "submissions approved"))
        )
    if u.collections_total:
        cards.append(
            stat(
                u.collections_total,
                word(u.collections_total, "collection") + " enriched",
            )
        )
    if u.items_all_time and u.items_all_time != u.deposited:
        cards.append(
            stat(
                u.items_all_time,
                "your " + word(u.items_all_time, "item") + " in the repository",
                "all years",
            )
        )
    stats = f'<div class="stats">{"".join(cards)}</div>' if cards else ""

    page1 = (
        f'<section class="page">{strip(label, logo)}<h2>Your {u.year} in numbers</h2>'
        f'<p class="lead">{e(user_lead(u, repo_name))}</p>'
        f"{persona_box('Your repository personality', user_persona(u))}"
        f"{stats}{facts_html(user_highlights(u))}</section>"
    )

    page2 = ""
    if u.deposited:
        blocks = [
            (
                "<h3>Where your deposits went</h3>"
                + (
                    f'<p class="caption">Your {fmt(u.items_read)} most recent deposits</p>'
                    if u.items_read
                    else ""
                )
                + top_list(u.collections, "new item")
                if u.collections
                else ""
            ),
            ("<h3>Your topics</h3>" + facet_list(u.topics, "item") if u.topics else ""),
        ]
        chart = ""
        if any(u.monthly_deposited):
            chart = "<h3>Your deposits, month by month</h3>" + bar_chart(
                [("items deposited", u.monthly_deposited, "#03466D")], height=130
            )
        page2 = (
            f'<section class="page">{strip(label, logo)}<h2>Your year in deposits</h2>'
            f'<p class="lead">{e(deposits_lead(u))}</p>'
            f"{chart}{columns(blocks)}</section>"
        )

    hints = user_hints(u)
    body_hints = hints_html(hints) if hints else f'<div class="allgood">{e(user_all_good(u))}</div>'
    hints_intro = (
        hints_lead(len(hints), u.year + 1)
        if hints
        else f"You start {u.year + 1} with a clean slate."
    )
    page3 = (
        f'<section class="page">{strip(label, logo)}<h2>Make {u.year + 1} even better</h2>'
        f'<p class="lead">{e(hints_intro)}</p>{body_hints}</section>'
    )
    method = (
        f"Deposits are items that went live in {u.year} with you as submitter. Approvals are "
        "review steps you accepted, as recorded in the items' provenance. Drafts, tasks and "
        "submissions in review are counted as of today."
    )
    body = (
        cover(u.year, u.name, repo_name, logo)
        + page1
        + page2
        + (
            usage_section(
                label,
                logo,
                "Your readers",
                u.usage,
                u.usage_status,
                u.usage_detail,
                u.year,
                personal=True,
            )
            if u.deposited  # usage covers the year's deposits: without any, nothing to show
            else ""
        )
        + page3
        + closing(
            label,
            logo,
            notes,
            method,
            thanks_text(repo_name, u.year, items=bool(u.deposited), reviews=bool(u.approvals)),
        )
    )
    return document(f"{u.year} Wrapped · {u.name}", body)


def deposits_lead(u: UserYear) -> str:
    story = deposits_story(u.monthly_deposited, u.year)
    if story:
        return story
    return f"Your {plural(u.deposited, 'deposit')} in {u.year}."


def render_repository(r: RepositoryYear, *, notes: list[str]) -> str:
    logo = _data_uri(ASSETS / "atmire-logo.png", "image/png")
    label = f"{r.year} Wrapped · {r.name}"
    growth = growth_pct(r)
    share = full_text_share(r)
    # Zero-valued cards are left out: "0 approvals" tells the reader nothing.
    candidates = [
        (r.new_items, word(r.new_items, "new item"), f"+{growth:.1f}% growth" if growth else ""),
        (r.items_live, word(r.items_live, "item") + " live today", ""),
        (r.active_depositors, word(r.active_depositors, "active depositor"), ""),
        (
            r.approvals,
            word(r.approvals, "submission approved", "submissions approved"),
            f"by {plural(r.approvers, 'reviewer')}" if r.approvers else "",
        ),
        (r.collections_grown, word(r.collections_grown, "collection") + " grew", ""),
    ]
    cards = [stat(n, lab, sub) for n, lab, sub in candidates if n]
    if share is not None and share >= 50:  # a headline card only for a clear majority
        cards.append(stat(f"{share:.0f}%", "of new items have files"))
    page1 = (
        f'<section class="page">{strip(label, logo)}<h2>{r.year} in numbers</h2>'
        f'<p class="lead">{e(repo_lead(r))}</p>'
        f"{persona_box(f'In {r.year}, the repository was', repo_persona(r))}"
        f'<div class="stats">{"".join(cards)}</div>{facts_html(repo_highlights(r))}</section>'
    )

    page2 = ""
    if r.new_items:
        chart = ""
        if any(r.monthly_new):
            chart = "<h3>New items per month</h3>" + bar_chart(
                [("new items", r.monthly_new, "#03466D")], height=130
            )
        collections_block = ""
        if r.top_collections:
            collections_block = (
                "<h3>Busiest collections</h3>"
                '<p class="caption">New items this year</p>'
                + top_list(r.top_collections, "new item")
            )
        topics_block = ""
        if r.topics:
            topics_block = (
                "<h3>Hot topics</h3>"
                '<p class="caption">Most frequent subjects of the new items</p>'
                + facet_list(r.topics, "item")
            )
        authors_block = ""
        if r.authors:
            authors_block = (
                "<h3>Most prolific authors</h3>"
                '<p class="caption">Authors with the most new items</p>'
                + facet_list(r.authors, "item")
            )
        page2 = (
            f'<section class="page">{strip(label, logo)}<h2>Growth</h2>'
            f'<p class="lead">{e(growth_lead(r))}</p>{chart}'
            + columns([collections_block, topics_block])
            + columns([authors_block])
            + "</section>"
        )

    rows = []
    for i, u in enumerate(r.top_users, 1):
        rows.append(
            f"<tr><td class='n'>{i}</td><td><b>{e(u.name)}</b><small>{e(u.email)}</small></td>"
            f"<td class='n'>{fmt(u.deposited)}</td><td class='n'>{fmt(u.approvals or 0)}</td>"
            f"<td class='n'>{fmt(u.drafts_total)}</td><td class='n'>{fmt(u.tasks_total)}</td></tr>"
        )
    page3 = ""
    if rows:
        n = len(rows)
        did_deposit = any(u.deposited for u in r.top_users)
        did_review = any(u.approvals for u in r.top_users)
        what = (
            "deposited and approved the most"
            if did_deposit and did_review
            else "approved the most"
            if did_review
            else "deposited the most"
        )
        who = (
            f"The most active person of {r.year}: the one who {what}. Give them a shout-out!"
            if n == 1
            else f"The {n} most active people of {r.year}: the ones who {what}. "
            "Give them a shout-out!"
        )
        page3 = (
            f'<section class="page">{strip(label, logo)}<h2>Hall of fame</h2>'
            f'<p class="lead">{e(who)}</p>'
            '<table class="users"><thead><tr><th class="n">#</th><th>Person</th>'
            '<th class="n">Deposited</th><th class="n">Approved</th>'
            '<th class="n">Drafts</th><th class="n">Open tasks</th></tr></thead>'
            f"<tbody>{''.join(rows)}</tbody></table>"
            '<p class="method">Deposited: items that went live this year. Approved: review '
            "steps accepted this year, from the items' provenance. Drafts and open tasks: as "
            "of today.</p></section>"
        )

    hints = repo_hints(r)
    body_hints = hints_html(hints) if hints else f'<div class="allgood">{e(repo_all_good(r))}</div>'
    hints_intro = (
        hints_lead(len(hints), r.year + 1)
        if hints
        else f"{r.name} starts {r.year + 1} in great shape."
    )
    page4 = (
        f'<section class="page">{strip(label, logo)}<h2>Make {r.year + 1} even better</h2>'
        f'<p class="lead">{e(hints_intro)}</p>{body_hints}</section>'
    )
    method = (
        f"New items are items that went live in {r.year}. Depositors and approvals come from "
        "the items' provenance. Drafts and the review queue are counted as of today."
    )
    body = (
        cover(r.year, r.name, r.url, logo)
        + page1
        + page2
        + usage_section(
            label,
            logo,
            "Readers and reach",
            r.usage,
            r.usage_status,
            r.usage_detail,
            r.year,
            personal=False,
        )
        + page3
        + page4
        + closing(
            label,
            logo,
            notes,
            method,
            thanks_text(r.name, r.year, items=bool(r.new_items), reviews=bool(r.approvals)),
        )
    )
    return document(f"{r.year} Wrapped · {r.name}", body)


#: Printable area of an A4 page with the @page margins above (180 x 265 mm), in CSS pixels.
PRINT_WIDTH_PX = round(180 * 96 / 25.4)
PRINT_HEIGHT_PX = round(265 * 96 / 25.4)

#: A report page whose content is a little too tall (long titles, many rows) is scaled down
#: just enough to stay on its own page, instead of spilling a line or two onto an almost
#: empty extra page. At most to 80%; beyond that the page is left as it is.
FIT_PAGES_JS = """
(limit) => {
  for (const s of document.querySelectorAll('section.page')) {
    let zoom = 1;
    while (s.getBoundingClientRect().height > limit * 0.98 && zoom > 0.8) {
      zoom -= 0.02;
      s.style.zoom = zoom;
    }
  }
}
"""


class PdfPrinter:
    """One headless Chromium for all PDFs of a run."""

    async def __aenter__(self) -> Self:
        try:
            from playwright.async_api import async_playwright
        except ImportError as exc:
            raise RuntimeError(
                "PDF output needs Playwright: pip install -e '.[wrapped]' and then "
                "'playwright install chromium'. Use --no-pdf for HTML only."
            ) from exc
        self._pw = await async_playwright().start()
        self._browser = await self._pw.chromium.launch()
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self._browser.close()
        await self._pw.stop()

    async def print(self, html_path: Path, pdf_path: Path) -> None:
        page = await self._browser.new_page()
        try:
            # Lay the page out at the printed width (A4 minus margins) to measure it.
            await page.set_viewport_size({"width": PRINT_WIDTH_PX, "height": PRINT_HEIGHT_PX})
            await page.emulate_media(media="print")
            await page.goto(html_path.resolve().as_uri(), wait_until="load")
            await page.evaluate("document.fonts.ready")
            await page.evaluate(FIT_PAGES_JS, PRINT_HEIGHT_PX)
            await page.pdf(
                path=str(pdf_path), format="A4", print_background=True, prefer_css_page_size=True
            )
        finally:
            await page.close()
