# SPDX-License-Identifier: AGPL-3.0-or-later
"""Landingpage `index.html`: nächste Termine, Abo-Knöpfe je Feed, Drucklayout.

Umsetzung von design/landing.html mit den echten Terminen aus `agenda`. Eine Datei ohne externe
Ressourcen (CSS, JS und QR-Codes inline), mobil zuerst, nur hell. Alle Texte aus Events laufen
durch `html.escape`; Links aus Events nur mit http(s). Ohne JavaScript ist alles sichtbar, das
Inline-Skript ergänzt nur Filter, Kopierknöpfe und den Druckknopf.

Die Seite hängt nur vom Datum ab (nicht von der Uhrzeit), damit der Feed-Fingerabdruck innerhalb
eines Tages stabil bleibt.
"""

from __future__ import annotations

import html
import re
from datetime import date, datetime, timedelta
from importlib import resources
from urllib.parse import quote

import segno
from icalendar import Calendar

from gi_kalender import config
from gi_kalender.agenda import (
    Channel,
    Occurrence,
    category_letters,
    channels,
    clean,
    day_label,
    hhmm,
    page_url,
    safe_url,
    short_date,
    time_text,
)
from gi_kalender.config import SourcesFile, slugify

esc = html.escape

# Kategorie-Farben aus dem Entwurf; weitere Kategorien bekommen die übrigen Farben reihum.
_KNOWN_COLORS = {
    "politik": "p",
    "klima-umwelt": "u",
    "umwelt": "u",
    "klima": "u",
    "kultur": "k",
    "soziales": "s",
}
_PALETTE = ("p", "u", "k", "s", "lahn")

_WAVE = """  <svg class="welle" viewBox="0 0 400 60" preserveAspectRatio="none" aria-hidden="true" \
focusable="false">
    <path stroke="var(--lahn)" d="M-10 16C30 2 62 34 104 20S176 4 220 22s78 18 112 2 56-8 78 4"/>
    <path stroke="var(--s)" d="M-10 27C34 12 60 44 106 31s72-17 114 2 80 16 112 1 54-6 78 5"/>
    <path stroke="var(--p)" d="M-10 38C30 24 64 55 108 42s70-16 112 2 78 17 114 2 52-8 76 4"/>
    <path stroke="var(--k)" d="M-10 49C36 36 62 62 110 53s68-15 110 1 82 14 114 1 54-6 76 3"/>
  </svg>"""


def _asset(name: str) -> str:
    text = resources.files("gi_kalender.web").joinpath(name).read_text(encoding="utf-8")
    return text.split("\n", 1)[1]  # ohne SPDX-Zeile


def category_colors(settings: SourcesFile) -> dict[str, str]:
    """Slug -> Name der CSS-Farbvariable (ohne `--`)."""
    slugs = list(settings.categories())
    taken = {_KNOWN_COLORS.get(s) for s in slugs}
    free = [c for c in _PALETTE if c not in taken] or list(_PALETTE)
    result: dict[str, str] = {}
    for slug in slugs:
        result[slug] = _KNOWN_COLORS.get(slug) or free[len(result) % len(free)]
    return result


def _css(settings: SourcesFile) -> str:
    rules = "\n".join(
        f'[data-kat="{slug}"]{{--farbe:var(--{color})}}'
        for slug, color in category_colors(settings).items()
    )
    return _asset("landing.css") + "/* Kategorie-Farben */\n" + rules + "\n"


# --- Links -------------------------------------------------------------------------


def feed_links(filename: str, settings: SourcesFile) -> tuple[str, str | None]:
    """(https-Adresse, webcal-Adresse) eines Feeds; ohne `feed_url` relativ und ohne webcal."""
    base = page_url(settings)
    if base is None:
        return filename, None
    https = base + filename
    return https, "webcal://" + https.split("://", 1)[1]


def google_subscribe_url(webcal: str) -> str:
    return "https://calendar.google.com/calendar/render?cid=" + quote(webcal, safe="")


def outlook_subscribe_url(https: str, name: str) -> str:
    return (
        "https://outlook.live.com/calendar/0/addfromweb?url="
        + quote(https, safe="")
        + "&name="
        + quote(name, safe="")
    )


def _shorten(text: str, limit: int = config.LINK_DESCRIPTION_MAX_CHARS) -> str:
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def _link_details(occ: Occurrence) -> str:
    parts = []
    if occ.event.description:
        parts.append(_shorten(clean(occ.event.description)))
    parts.append("Original-Post: " + " ".join(occ.event.permalinks))
    return "\n\n".join(parts)


def _google_dates(occ: Occurrence) -> str:
    start = occ.start()
    if isinstance(start, datetime):
        end = occ.end() or start + timedelta(hours=2)  # Google verlangt ein Ende
        return f"{start:%Y%m%dT%H%M%S}/{end:%Y%m%dT%H%M%S}"
    return f"{occ.start_date:%Y%m%d}/{occ.end_date + timedelta(days=1):%Y%m%d}"


def google_event_url(occ: Occurrence) -> str:
    """Einzeltermin in Google Kalender eintragen (action=TEMPLATE)."""
    params = [
        ("action", "TEMPLATE"),
        ("text", clean(occ.event.title)),
        ("dates", _google_dates(occ)),
    ]
    if occ.start_time is not None:
        params.append(("ctz", str(config.TIMEZONE)))
    params.append(("details", _link_details(occ)))
    if clean(occ.event.location):
        params.append(("location", clean(occ.event.location)))
    query = "&".join(f"{k}={quote(v, safe='')}" for k, v in params)
    return "https://calendar.google.com/calendar/render?" + query


def single_ics(occ: Occurrence) -> str:
    """Einzeltermin als ICS (ein Vorkommen, ohne RRULE)."""
    from gi_kalender import ics  # ics importiert dieses Modul

    event = occ.event
    update = {
        "start_date": occ.start_date,
        "end_date": occ.end_date if occ.multi_day else None,
        "rrule": None,
        "description": _shorten(clean(event.description)) or None,
    }
    if occ.recurring:
        # Eigene UID, damit der Import nicht mit der Serie im abonnierten Feed kollidiert.
        update["uid"] = f"{occ.anchor}@{config.UID_DOMAIN}"
    cal = Calendar()
    cal.add("prodid", ics.PRODID)
    cal.add("version", "2.0")
    cal.add("method", "PUBLISH")
    cal.add_component(ics._berlin_timezone())
    cal.add_component(ics.to_vevent(event.model_copy(update=update)))
    return cal.to_ical().decode("utf-8")


def ics_data_url(occ: Occurrence) -> str:
    return "data:text/calendar;charset=utf-8," + quote(single_ics(occ), safe="")


def _maps_url(location: str) -> str:
    query = location if "gießen" in location.casefold() else f"{location}, Gießen"
    return "https://www.google.com/maps/search/?api=1&query=" + quote(query, safe="")


def _contact_href(contact: str) -> str | None:
    contact = clean(contact)
    if safe_url(contact):
        return contact
    if "@" in contact and " " not in contact:
        return "mailto:" + contact
    return None


# --- QR ------------------------------------------------------------------------------


def qr_svg(text: str, *, svg_id: str | None = None, label: str | None = None) -> str:
    """QR-Code als Inline-SVG (segno), skaliert per CSS."""
    svg = segno.make(text, error="m").svg_inline(
        dark="#000", light="#fff", omitsize=True, border=2, svgclass="qr", lineclass=None
    )
    attrs = f' id="{esc(svg_id)}"' if svg_id else ""
    attrs += f' role="img" aria-label="{esc(label)}"' if label else ' aria-hidden="true"'
    return svg.replace("<svg ", f"<svg{attrs} ", 1)


# --- Bausteine -----------------------------------------------------------------------


def _badge(chan: Channel) -> str:
    return f'<span class="lb" aria-hidden="true">{esc(chan.badge)}</span>'


def _kat_attr(slug: str | None) -> str:
    return f' data-kat="{esc(slug)}"' if slug else ""


def _time_cell(occ: Occurrence) -> str:
    if occ.start_time is not None:
        dt = datetime.combine(occ.start_date, occ.start_time)
        cell = f'<time datetime="{dt:%Y-%m-%dT%H:%M}">{hhmm(occ.start_time)}</time>'
        if occ.end_time is not None and not occ.multi_day:
            cell += f'<span class="zeit-wort">bis {hhmm(occ.end_time)}</span>'
        elif occ.multi_day:
            cell += f'<span class="zeit-wort">bis {esc(short_date(occ.end_date))}</span>'
        return cell
    if occ.multi_day:
        word = "ganz&shy;tägig"
        until = f'<span class="zeit-wort">bis {esc(short_date(occ.end_date))}</span>'
        return f'<span class="zeit-wort">{word}</span>{until}'
    return '<span class="zeit-wort">Zeit offen</span>'


def _cancel_note(occ: Occurrence) -> str:
    cancelled = occ.event.cancelled
    if cancelled is None:
        return ""
    head = "Fällt aus." if cancelled.kind == "abgesagt" else "Verschoben."
    what = "Abgesagt" if cancelled.kind == "abgesagt" else "Verschoben"
    when = cancelled.at.astimezone(config.TIMEZONE).date()
    link = safe_url(cancelled.permalink)
    source = f'<a href="{esc(link)}">laut Kanal</a>' if link else "laut Kanal"
    return (
        f'<p class="absage"><strong>{head}</strong> {what} {source} ({when.day}.{when.month}.)</p>'
    )


def share_message(occ: Occurrence, base: str | None) -> str:
    """Text für „Jemanden mitnehmen“: Zeit, Titel, Ort und Link (Anker auf der Seite, sonst
    der Quellpost)."""
    text = f"Kommst du mit? {time_text(occ)}: {clean(occ.event.title)}"
    if clean(occ.event.location):
        text += f" – {clean(occ.event.location)}"
    link = f"{base}#{occ.anchor}" if base else safe_url(occ.event.permalink)
    return f"{text}. {link}" if link else f"{text}."


def _occurrence_html(occ: Occurrence, print_last: date, base: str | None) -> str:
    event = occ.event
    title = esc(clean(event.title))
    kats = " ".join(dict.fromkeys(c.kategorie_slug for c in occ.channels if c.kategorie_slug))
    first_kat = next((c.kategorie_slug for c in occ.channels if c.kategorie_slug), None)
    classes = ["termin"]
    if occ.cancelled:
        classes.append("abgesagt")
    if occ.day > print_last:
        classes.append("spaeter")
    location = clean(event.location)
    if location:
        place = (
            f'<p class="ort">{esc(location)} <a class="karte" href="{esc(_maps_url(location))}" '
            f'aria-label="Karte: {esc(location)}">Karte</a></p>'
        )
    else:
        place = (
            '<p class="ort ort-fehlt">Ort steht nicht im Post – bitte im Original nachsehen.</p>'
        )
    chans = ", ".join(
        f"<span{_kat_attr(c.kategorie_slug)}>{_badge(c)} {esc(c.name)}</span>" for c in occ.channels
    )
    links = [link for link in event.permalinks if safe_url(link)]
    post_links = " ".join(
        f'<a class="original" href="{esc(link)}">'
        f"{'Original-Post' if i == 0 else f'Quelle {i + 1}'}</a>"
        for i, link in enumerate(links)
    )
    meta = f'<p class="meta">{chans} <span class="punkt" aria-hidden="true">·</span> {post_links}'
    if occ.recurring:
        meta += ' <span class="punkt" aria-hidden="true">·</span> wiederkehrend'
    meta += "</p>"
    actions = ""
    if not occ.cancelled:
        share_text = share_message(occ, base)
        share_mail = (
            f"mailto:?subject={quote(clean(event.title), safe='')}"
            f"&body={quote(share_text, safe='')}"
        )
        filename = f"termin-{occ.start_date:%Y%m%d}-{slugify(clean(event.title))[:40] or 'x'}.ics"
        actions = f"""
          <details class="aktionen">
            <summary>Eintragen &amp; mitnehmen</summary>
            <p class="knopfzeile">
              <a class="knopf klein" href="{esc(google_event_url(occ))}" rel="noopener">\
In Google eintragen</a>
              <a class="knopf klein" href="{esc(ics_data_url(occ))}" \
download="{esc(filename)}">.ics</a>
              <a class="knopf klein" href="{esc(share_mail)}" data-teilen="{esc(share_text)}">\
Jemanden mitnehmen</a>
            </p>
          </details>"""
    chan_ids = " ".join(c.id for c in occ.channels)
    return f"""        <li class="{" ".join(classes)}" id="{esc(occ.anchor)}" \
{_kat_attr(first_kat)} data-kats="{esc(kats)}" data-kanal="{esc(chan_ids)}">
          <div class="zeit">{_time_cell(occ)}</div>
          <span class="halt" aria-hidden="true"></span>
          <div class="inhalt">
            <h4 class="titel"><a href="#{esc(occ.anchor)}">{title}</a></h4>{_cancel_note(occ)}
            {place}
            {meta}{actions}
          </div>
        </li>"""


def _days_html(occurrences: list[Occurrence], today: date, base: str | None) -> str:
    if not occurrences:
        return '    <p class="leer">Gerade stehen keine geprüften Termine an.</p>'
    print_last = today + timedelta(days=config.PRINT_DAYS - 1)
    groups: dict[date, list[Occurrence]] = {}
    for occ in occurrences:
        groups.setdefault(occ.day, []).append(occ)
    parts = ['    <div class="tage">']
    for day, items in groups.items():
        label = day_label(day, today)
        classes = ["tag"]
        if day == today:
            classes.append("heute")
        if day > print_last:
            classes.append("spaeter")
        short = short_date(day)
        date_part = f' <span class="datum">{esc(short)}</span>' if label != short else ""
        parts.append(
            f'      <section class="{" ".join(classes)}" aria-labelledby="tag-{day:%Y%m%d}">\n'
            f'        <h3 id="tag-{day:%Y%m%d}"><span class="tagname">{esc(label)}</span>'
            f"{date_part}</h3>\n"
            f'        <ol class="fahrplan">\n'
            + "\n".join(_occurrence_html(o, print_last, base) for o in items)
            + "\n        </ol>\n      </section>"
        )
    parts.append("    </div>")
    return "\n".join(parts)


def _filter_html(settings: SourcesFile, occurrences: list[Occurrence]) -> str:
    cats = settings.categories() if settings.output.show_categories else {}
    chans = channels(settings)
    chans = {sid: c for sid, c in chans.items() if settings.in_gesamtfeed(sid)}
    if not occurrences or (len(cats) < 2 and len(chans) < 2):
        return ""
    kat_chips = "".join(
        f'<button type="button" class="chip" data-filter="kat" data-wert="{esc(slug)}"'
        f'{_kat_attr(slug)} aria-pressed="false">{esc(name)}</button>'
        for slug, name in cats.items()
    )
    chan_chips = "".join(
        f'<button type="button" class="chip" data-filter="kanal" data-wert="{esc(c.id)}"'
        f'{_kat_attr(c.kategorie_slug)} aria-pressed="false">{_badge(c)} {esc(c.name)}</button>'
        for c in chans.values()
    )
    kat_block = (
        '      <h3 id="f-kat">Kategorie</h3>\n'
        f'      <p class="knopfzeile" role="group" aria-labelledby="f-kat">{kat_chips}</p>\n'
        if cats
        else ""
    )
    return f"""    <div class="filter nur-js" role="group" aria-label="Termine filtern">
{kat_block}      <h3 id="f-kanal">Kanal</h3>
      <p class="knopfzeile" role="group" aria-labelledby="f-kanal">{chan_chips}</p>
      <button type="button" class="zurueck" hidden>Filter zurücksetzen</button>
    </div>
"""


def _address_html(field_id: str, https: str, label: str) -> str:
    if not https.startswith("https://"):  # ohne feed_url: nur ein relativer Link
        return f'<p class="adresse"><a href="{esc(https)}">{esc(https)}</a></p>'
    return f"""<div class="adresse">
          <label for="{esc(field_id)}">{esc(label)}</label>
          <div class="zeile">
            <input id="{esc(field_id)}" type="text" readonly value="{esc(https)}">
            <button type="button" class="knopf klein nur-js" data-copy="{esc(https)}">\
Kopieren</button>
          </div>
        </div>"""


def _subscribe_buttons(https: str, webcal: str, name: str, *, main: bool) -> str:
    small = "" if main else " klein"
    first = "knopf haupt" if main else "knopf klein"
    return f"""<div class="abo-knoepfe">
          <a class="{first}" href="{esc(webcal)}">Apple / iPhone / Mac / Thunderbird</a>
          <a class="knopf{small}" href="{esc(google_subscribe_url(webcal))}" rel="noopener">\
Google Kalender</a>
          <a class="knopf{small}" href="{esc(outlook_subscribe_url(https, name))}" rel="noopener">\
Outlook</a>
          <a class="knopf{small}" href="{esc(webcal)}">Android ohne Google</a>
          <p class="hinweis">Android ohne Google: vorher die App <a href="{esc(config.ICSX5_URL)}">\
ICSx⁵ (F-Droid)</a> installieren, dann öffnet der Knopf das Abo darin.</p>
        </div>"""


def _qr_block(https: str, use_symbol: bool) -> str:
    label = "QR-Code mit der Kalender-Adresse"
    svg = (
        f'<svg class="qr" role="img" aria-label="{label}"<use href="#qr-haupt"/></svg>'
        if use_symbol
        else qr_svg(https, label=label)
    )
    return f"""<details class="klapp">
          <summary>QR-Code zeigen</summary>
          <div>
            {svg}
            <p class="qr-text">Mit der Handykamera scannen, um den Kalender dort zu abonnieren.</p>
          </div>
        </details>"""


_GUIDES = """<details class="klapp">
          <summary>Kurzanleitungen</summary>
          <div>
            <details class="klapp"><summary>Android ohne Google (ICSx⁵)</summary><div><ol>
              <li>Die App <a href="{icsx5}">ICSx⁵ über F-Droid</a> installieren.</li>
              <li>Hier auf „Android ohne Google“ tippen und mit ICSx⁵ öffnen – oder in ICSx⁵ auf „+“
                tippen und die Adresse oben einfügen.</li>
              <li>Bestätigen – der Kalender erscheint in deiner Kalender-App.</li>
            </ol></div></details>
            <details class="klapp"><summary>Thunderbird</summary><div><ol>
              <li>Auf „Apple / iPhone / Mac / Thunderbird“ klicken: Ist Thunderbird für
                Kalender-Links eingerichtet, öffnet sich das Abo direkt. Sonst so:</li>
              <li>Adresse oben kopieren.</li>
              <li>Im Kalender: „Neuer Kalender“ → „Im Netzwerk“ (Abonnieren per URL).</li>
              <li>Adresse einfügen und bestätigen.</li></ol></div></details>
            <details class="klapp"><summary>Nextcloud</summary><div><ol>
              <li>Adresse oben kopieren.</li>
              <li>In der Kalender-App: „Neuer Kalender“ → „Neues Abonnement über Link“
                (Abonnieren per URL).</li>
              <li>Adresse einfügen und bestätigen.</li></ol></div></details>
            <details class="klapp"><summary>Proton Calendar</summary><div><ol>
              <li>Adresse oben kopieren.</li>
              <li>Im Kalender auf „+“ → „Kalender über Link hinzufügen“ (Abonnieren per URL).</li>
              <li>Adresse einfügen und bestätigen.</li></ol></div></details>
          </div>
        </details>
        <p class="hinweis"><strong>Gut zu wissen:</strong> Google lädt abonnierte Kalender nur alle
          paar Stunden neu. Bei Apple in den Kalender-Einstellungen die Aktualisierung auf
          „stündlich“ stellen.</p>"""


def _main_card(settings: SourcesFile) -> str:
    https, webcal = feed_links(config.FEED_CHECKED, settings)
    body = [
        '      <div class="karte-abo">',
        "        <h3>Alle Termine</h3>",
        "        <p>Einmal einrichten, dann stehen neue Termine von selbst in deinem Kalender.</p>",
    ]
    if webcal is not None:
        body.append(
            "        " + _subscribe_buttons(https, webcal, config.FEED_NAME_CHECKED, main=True)
        )
    body.append("        " + _address_html("adr", https, "Adresse für jede andere Kalender-App"))
    if webcal is not None:
        body.append("        " + _qr_block(https, use_symbol=True))
    body.append("        " + _GUIDES.format(icsx5=esc(config.ICSX5_URL)))
    body.append("      </div>")
    return "\n".join(body)


def _compact_feed(spec, settings: SourcesFile, badge: str, slug: str | None) -> str:
    https, webcal = feed_links(spec.filename, settings)
    name = esc(spec.name)
    target = webcal or https
    copy = (
        f'<button type="button" class="kopier nur-js" data-copy="{esc(https)}" '
        f'aria-label="Adresse kopieren: {name}">Kopieren</button>'
        if webcal is not None
        else ""
    )
    more = ""
    if webcal is not None:
        field = "adr-" + slugify(spec.filename)
        more = f"""
            <details class="klapp"><summary>Weitere Apps, Adresse und QR-Code</summary><div>
        {_subscribe_buttons(https, webcal, spec.name, main=False)}
        {_address_html(field, https, "Adresse")}
        {_qr_block(https, use_symbol=False)}
            </div></details>"""
    return f"""          <li{_kat_attr(slug)}><div class="feedzeile">\
<span class="lb" aria-hidden="true">{esc(badge)}</span>
            <a class="kalname" href="{esc(target)}">{name}</a>
            {copy}</div>{more}</li>"""


def _single_feeds(settings: SourcesFile) -> str:
    from gi_kalender.ics import feed_specs  # ics importiert dieses Modul

    letters = category_letters(settings)
    chans = channels(settings)
    items = []
    others = []
    specs = feed_specs(settings)
    for spec in specs:
        if spec.kind == "kategorie" and settings.output.show_categories:
            slug = spec.category_slug
            items.append(_compact_feed(spec, settings, letters.get(slug, "?"), slug))
    for spec in specs:
        # kanal-<id>-unsicher.ics entsteht, steht aber nicht auf der Seite (wie bei den
        # Hauptfeeds nur geprüfte Termine zum Abonnieren anbieten).
        if spec.kind != "kanal":
            continue
        chan = chans[spec.source_id]
        item = _compact_feed(spec, settings, chan.badge, chan.kategorie_slug)
        # Quellen mit gesamtfeed: false haben nur ihre eigenen Feeds, ohne Kategorie-Feed.
        (items if settings.in_gesamtfeed(spec.source_id) else others).append(item)
    parts = []
    if items:
        parts.append(
            '      <h3 class="einzel-titel">Nur einzelne Linien</h3>\n'
            '      <p class="einzel-hinweis">Antippen zum Abonnieren – oder Adresse kopieren.</p>\n'
            '      <ul class="einzel">\n' + "\n".join(items) + "\n      </ul>"
        )
    if others:
        parts.append(
            '      <h3 class="einzel-titel">Weitere Kalender</h3>\n'
            '      <p class="einzel-hinweis">Diese Termine stehen nicht im Gesamtkalender und '
            "nicht in der Terminliste, nur in ihrem eigenen Kalender.</p>\n"
            '      <ul class="einzel">\n' + "\n".join(others) + "\n      </ul>"
        )
    return "\n\n".join(parts)


def _footer(settings: SourcesFile) -> str:
    contact = clean(settings.output.contact)
    href = _contact_href(contact)
    contact_html = f'<a href="{esc(href)}">{esc(contact)}</a>' if href else esc(contact)
    code_url = safe_url(settings.output.code_url)
    code = f'<a href="{esc(code_url)}">Quellcode</a><br>' if code_url else ""
    return f"""<footer class="fuss">
  <div class="breite">
    <ul>
      <li><strong>Für Gruppen:</strong> Euer Kanal soll nicht (mehr) auftauchen, oder ein Termin \
stimmt nicht? Meldet euch: {contact_html} – wir nehmen euch sofort raus. Einzelne Posts lassen \
sich mit <strong>{esc(config.OPTOUT_HASHTAG)}</strong> ausschließen.</li>
      <li>{code}Maschinell aus öffentlichen Telegram-Kanälen erstellt, ohne Gewähr. \
Ohne Tracking.</li>
      <li>Lizenz: <a href="{esc(config.LICENSE_URL)}">AGPL-3.0-or-later</a></li>
    </ul>
  </div>
</footer>"""


# Markiert die Uhrzeit beim Stand; `ics.feeds_digest` lässt alles dazwischen weg. So schreibt ein
# Lauf ohne neue Posts nicht jede Stunde neu, und der Stand zeigt die letzte echte Erzeugung.
STAND_START = "<!--stand-->"
STAND_END = "<!--/stand-->"


def last_run_api_url(settings: SourcesFile) -> str | None:
    """GitHub-API-Adresse des letzten erfolgreichen Laufs, wenn `code_url` ein GitHub-Repo ist."""
    match = re.match(
        r"^https://github\.com/([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+?)(?:\.git)?/?$",
        clean(settings.output.code_url),
    )
    if not match:
        return None
    owner, repo = match.groups()
    return (
        f"{config.GITHUB_API}/repos/{owner}/{repo}/actions/workflows/"
        f"{config.RUN_WORKFLOW_FILE}/runs?status=success&per_page=1"
    )


def _checked_span(settings: SourcesFile) -> str:
    """Platz für „zuletzt geprüft“; das Inline-Skript füllt ihn aus der GitHub-API.

    Ohne JS oder ohne Antwort bleibt er leer und versteckt; der feste Stand bleibt stehen.
    """
    url = last_run_api_url(settings)
    if url is None:
        return ""
    return f'<span class="nur-js" id="geprueft" data-api="{esc(url)}" hidden></span>'


# --- Seite ---------------------------------------------------------------------------


def build_page(
    occurrences: list[Occurrence],
    settings: SourcesFile,
    today: date,
    now: datetime | None = None,
) -> str:
    """Die komplette Landingpage. `now` ergänzt die Uhrzeit beim Stand (zwischen
    `STAND_START`/`STAND_END`, damit `ics.feeds_digest` sie übergeht)."""
    main_https, main_webcal = feed_links(config.FEED_CHECKED, settings)
    unsure_https, unsure_webcal = feed_links(config.FEED_UNCERTAIN, settings)
    has_qr = main_webcal is not None
    symbol = ""
    print_qr = ""
    if has_qr:
        inner = qr_svg(main_https)
        # Einmal als <symbol>, verwendet in der Abo-Karte und im Druckkopf.
        view_box = inner.split('viewBox="', 1)[1].split('"', 1)[0]
        content = inner.split(">", 1)[1].rsplit("</svg>", 1)[0]
        symbol = (
            '<svg width="0" height="0" style="position:absolute" aria-hidden="true"><defs>'
            f'<symbol id="qr-haupt" viewBox="{view_box}">{content}</symbol></defs></svg>\n'
        )
        print_qr = (
            '    <p class="nurdruck druck-qr"><svg aria-hidden="true">'
            '<use href="#qr-haupt"/></svg><strong>Kalender abonnieren</strong></p>\n'
        )
    print_last = today + timedelta(days=config.PRINT_DAYS - 1)
    stand = esc(f"{short_date(today)}{today.year}")
    if now is not None:
        clock = now.astimezone(config.TIMEZONE)
        stand += f"{STAND_START}, {clock:%H:%M} Uhr{STAND_END}"
    host = main_https.split("://", 1)[1].rstrip("/") if has_qr else ""
    host = host.rsplit("/", 1)[0] if host else ""
    cats = ", ".join(settings.categories().values()) if settings.output.show_categories else ""
    description = "Termine aus öffentlichen Telegram-Kanälen in Gießen"
    description += f": {cats}." if cats else "."
    robots = '<meta name="robots" content="noindex">\n' if settings.output.noindex else ""
    unsure_link = esc(unsure_webcal or unsure_https)
    head_title = f"{config.SITE_TITLE} – Was in Gießen los ist"
    filters = _filter_html(settings, occurrences)
    leer = (
        '    <p class="leer" id="leer" hidden>Für diese Auswahl gibt es gerade keine Termine.</p>\n'
        if occurrences
        else ""
    )
    return f"""<!DOCTYPE html>
<html lang="de">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="color-scheme" content="light">
{robots}<title>{esc(head_title)}</title>
<meta name="description" content="{esc(description)} Zum Ansehen, Abonnieren und Aushängen.">
<link rel="alternate" type="application/atom+xml" title="Neue Termine" \
href="{esc(config.FEED_ATOM)}">
<style>
{_css(settings)}</style>
</head>
<body>
<script>document.documentElement.classList.add("js")</script>
{symbol}<a class="sprung" href="#termine">Zu den Terminen</a>

<header class="kopf">
  <div class="breite">
{print_qr}    <p class="stand">Stand: {stand}{_checked_span(settings)}</p>
    <h1>Gießen-<wbr>Kalender</h1>
    <p class="unterzeile">Was in Gießen los ist – gesammelt aus öffentlichen Telegram-Kanälen. \
Zum Hingehen.</p>
    <p class="nurdruck druck-unter">Termine vom {today.day}.{today.month}. bis \
{print_last.day}.{print_last.month}.{print_last.year} · Stand {stand}<br>Automatisch aus \
öffentlichen Telegram-Kanälen erstellt, ohne Gewähr{" · " + esc(host) if host else ""}</p>
    <p class="knopfzeile">
      <a class="knopf haupt" href="#abo">Kalender abonnieren</a>
      <a class="knopf" href="#termine">Nächste Termine</a>
    </p>
  </div>
{_WAVE}
</header>

<main class="breite">
<div class="raster">

  <section id="termine" aria-labelledby="h-termine">
    <h2 id="h-termine">Nächste Termine</h2>
{filters}    <p class="vh" role="status" aria-live="polite" id="meldung"></p>

{_days_html(occurrences, today, page_url(settings))}

{leer}    <div class="schluss">
      <p>Das war’s fürs Erste. Geh hin.</p>
      <button type="button" class="knopf klein nur-js" id="drucken">Als Aushang drucken</button>
    </div>
  </section>

  <div class="neben">
    <section id="abo" aria-labelledby="h-abo">
      <h2 id="h-abo">Abonnieren</h2>
{_main_card(settings)}

{_single_feeds(settings)}
    </section>

    <section id="wie" class="wie" aria-labelledby="h-wie">
      <h2 id="h-wie">Wie das funktioniert</h2>
      <p>Ein Programm liest öffentliche Telegram-Kanäle aus Gießen und erstellt daraus \
automatisch diesen Kalender. Die Termine werden maschinell geprüft, nicht von Menschen – alle \
Angaben sind ohne Gewähr. Im Zweifel gilt der Original-Post.</p>
      <p>Offene Daten: dieselben Termine als <a href="{esc(config.FEED_JSON)}">JSON</a> und \
als <a href="{esc(config.FEED_ATOM)}">Atom-Feed „Neue Termine“</a> für Feedreader.</p>
      <p>Termine, bei denen sich das Programm nicht sicher ist, erscheinen hier nicht. Sie \
landen in einem eigenen <a href="{unsure_link}">Zusatzkalender „Unsicher“</a> – nur für alle, \
die jeden Termin selbst am Original-Post prüfen wollen.</p>
    </section>
  </div>

</div>
</main>

{_footer(settings)}

<script>
{_asset("landing.js")}</script>
</body>
</html>
"""
