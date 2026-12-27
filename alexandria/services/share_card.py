"""Metrics and PNG share card (1200x630) for a single book."""

import hashlib
import io
import json
import math
import random
import threading
from datetime import UTC, datetime
from pathlib import Path

import requests
from flask_babel import gettext, ngettext
from loguru import logger
from PIL import Image, ImageChops, ImageDraw, ImageFont, ImageOps

from alexandria.constants import BookStatus
from alexandria.i18n import current_lang, dec, num, short_month, stamp_date
from alexandria.models import Book
from alexandria.services import cover_store
from alexandria.services.covers import is_real_cover

FONT_DIR = Path(__file__).resolve().parent.parent.parent / 'static' / 'fonts'
CARD_VERSION = '3'
WIDTH, HEIGHT = 1200, 630

# The Circulation Record palette (docs/DESIGN.md): one stock colour per status, one ink per event.
PAPER = '#f4f1ea'
SLIP = '#fffdf8'
TYPE = '#141414'
RULE_SOFT = '#cfc9bd'
STOCK = {
    'reading': '#f2d13a',
    'finished': '#7fc4a0',
    'tbr': '#8fc1e6',
    'paused': '#f29a85',
    'dnf': '#fbfaf6',
    'past': '#d6c4a0',
}
INK_STARTED = '#5236a8'
INK_FINISHED = '#d8232a'
INK_RETURNED = '#141414'

COVER_TIMEOUT = (2, 4)
COVER_MAX_BYTES = 5 * 1024 * 1024
COVER_MAX_PIXELS = 25_000_000
COVER_MIN_SIDE = 100


def _utc(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    return dt.replace(tzinfo=UTC) if dt.tzinfo is None else dt.astimezone(UTC)


def _status_label(status: str) -> str:
    """How the card names a status: seen from outside, so not the words of the drawers."""
    labels = {
        'reading': lambda: gettext('Reading now'),
        'finished': lambda: gettext('Finished'),
        'tbr': lambda: gettext('On the list'),
        'paused': lambda: gettext('Paused'),
        'dnf': lambda: gettext('Set aside'),
        'past': lambda: gettext('Read before'),
    }
    return labels[status]() if status in labels else gettext('On the shelf')


def build_metrics(book, now: datetime | None = None) -> dict:
    """Concrete, shareable numbers for a book. Missing values are None."""
    now = now or datetime.now(UTC)
    pages = book.page_count or None
    finished = _utc(book.date_finished) if book.status == 'finished' else None
    days = None
    if book.status == 'reading' or finished:
        start = _utc(getattr(book, 'date_started', None) or book.date_added)
        end = finished or now
        # A book backfilled after the fact (finished before it was added) has no honest duration.
        if start and end >= start:
            days = max(1, (end - start).days)
    per_day = round(pages / days, 1) if pages and days else None
    started = _utc(getattr(book, 'date_started', None) or book.date_added) if book.status == 'reading' else None

    items = []
    if pages:
        items.append((num(pages), gettext('Pages')))
    if days:
        items.append((str(days), ngettext('Day reading', 'Days reading', days)))
    if per_day:
        items.append((dec(per_day), gettext('Pages / day')))
    if finished:
        day = f'{finished.day} {short_month(finished).capitalize()}'
        items.append((day, gettext('Finished %(year)s', year=finished.year)))
    if len(items) < 3 and book.published_year:
        items.append((str(book.published_year), gettext('Published')))

    return {
        'status': book.status,
        'status_label': _status_label(book.status),
        'my_rating': book.personal_rating,
        'public_rating': round(book.average_rating, 1) if book.average_rating else None,
        'pages': pages,
        'days': days,
        'pages_per_day': per_day,
        'finished': finished,
        'started': started,
        'items': items,
    }


def describe(book, metrics: dict) -> str:
    """One-line summary used for og:description and alt text."""
    bits = [metrics['status_label']]
    if metrics['my_rating']:
        bits.append(gettext('rated %(rating)s/5', rating=dec(metrics['my_rating'])))
    if metrics['pages']:
        bits.append(gettext('%(n)s pages', n=num(metrics['pages'])))
    if metrics['days']:
        bits.append(ngettext('%(num)s day', '%(num)s days', metrics['days']))
    if metrics['pages_per_day']:
        bits.append(gettext('%(n)s pages/day', n=dec(metrics['pages_per_day'])))
    lead = gettext('by %(author)s', author=book.authors) + '. ' if book.authors else ''
    return lead + ' · '.join(bits) + '.'


def card_etag(book, metrics: dict) -> str:
    """Hash of every input that changes the rendered card."""
    payload = json.dumps(
        [
            CARD_VERSION, current_lang(), book.display_title, book.authors, metrics['status'],
            metrics['my_rating'], metrics['public_rating'], metrics['items'],
            book.display_cover_url, book.display_cover_fallback_url, book.id,
            metrics['started'].isoformat() if metrics['started'] else None,
        ],
        ensure_ascii=False,
    )
    return hashlib.sha256(payload.encode()).hexdigest()[:32]


# --- cover -------------------------------------------------------------

def _download(url: str) -> bytes | None:
    """GET with a hard size cap enforced while streaming."""
    with requests.get(url, timeout=COVER_TIMEOUT, stream=True, headers={'User-Agent': 'Alexandria/1.0'}) as resp:
        resp.raise_for_status()
        data = b''
        for chunk in resp.iter_content(65536):
            data += chunk
            if len(data) > COVER_MAX_BYTES:
                return None
    return data


def _usable(data: bytes | None, url: str = '') -> Image.Image | None:
    """A decodable cover that is not a provider placeholder (1x1 GIF, Google's "image not available")."""
    if not data or not is_real_cover(data, url):
        return None
    img = Image.open(io.BytesIO(data))
    if img.width * img.height > COVER_MAX_PIXELS or min(img.size) < COVER_MIN_SIDE:
        return None
    return img.convert('RGB')


def fetch_cover(book) -> Image.Image | None:
    """The stored cover if there is one, else download it; None on any failure.

    The edition in the language of the card goes first, then the one that was read.
    """
    edition = getattr(book, 'shown_edition', None)
    if edition:
        img = _first_cover(book.id, edition.lang, (edition.thumbnail,))
        if img:
            return img
    return _first_cover(book.id, None, (book.remote_cover_url, book.cover_fallback_url))


def _first_cover(book_id, lang, urls) -> Image.Image | None:
    try:
        img = _usable(cover_store.read(book_id, lang))
        if img:
            return img
    except Exception as exc:  # noqa: BLE001
        logger.debug('stored cover unreadable for book {}: {}', book_id, exc)
    for url in urls:
        if not url:
            continue
        try:
            img = _usable(_download(url), url)
            if img:
                return img
        except Exception as exc:  # noqa: BLE001 - a bad cover must never break the card
            logger.debug('share card cover fetch failed for {}: {}', url, exc)
    return None


# --- drawing -----------------------------------------------------------

_local = threading.local()  # FreeType faces are not thread-safe: one cache per thread


def _font(family: str, size: int, weight: int) -> ImageFont.FreeTypeFont:
    """dater = Big Shoulders Display, ui = Archivo (80% width), mono = IBM Plex Mono."""
    cache = _local.__dict__.setdefault('fonts', {})
    key = (family, size, weight)
    if key not in cache:
        if family == 'dater':
            font = ImageFont.truetype(str(FONT_DIR / 'BigShouldersDisplay-700-900.woff2'), size)
            font.set_variation_by_axes([weight])
        elif family == 'ui':
            font = ImageFont.truetype(str(FONT_DIR / 'Archivo-400-800.woff2'), size)
            font.set_variation_by_axes([weight, 80])  # wght, wdth
        else:
            font = ImageFont.truetype(str(FONT_DIR / f'IBMPlexMono-{weight}.woff2'), size)
        cache[key] = font
    return cache[key]


def _chunks(draw, word, font, max_width):
    """Split a single over-wide token (long URL, CJK run) into pieces that fit."""
    out, cur = [], ''
    for ch in word:
        if cur and draw.textlength(cur + ch, font=font) > max_width:
            out.append(cur)
            cur = ch
        else:
            cur += ch
    return out + [cur]


def _wrap(draw, text, font, max_width):
    lines, line = [], ''
    words = []
    for word in text.split():
        words += _chunks(draw, word, font, max_width) if draw.textlength(word, font=font) > max_width else [word]
    for word in words:
        trial = f'{line} {word}'.strip()
        if line and draw.textlength(trial, font=font) > max_width:
            lines.append(line)
            line = word
        else:
            line = trial
    lines.append(line)
    return lines


def _frame(stock, tag, corner):
    """Paper, the ruled card and its header band: what this is, its tag, its call number."""
    card = Image.new('RGB', (WIDTH, HEIGHT), PAPER)
    draw = ImageDraw.Draw(card)
    x0, y0, x1, y1 = 20, 20, WIDTH - 20, HEIGHT - 20
    draw.rounded_rectangle((x0, y0, x1, y1), radius=18, fill=stock, outline=TYPE, width=6)
    band_bottom = 96
    draw.line((x0 + 3, band_bottom, x1 - 3, band_bottom), fill=TYPE, width=5)
    end = _spaced(draw, (56, 47), gettext('Circulation record').upper(), _font('mono', 22, 700), TYPE, 4)
    tag_font = _font('mono', 20, 700)
    tag_w = sum(draw.textlength(c, font=tag_font) + 3 for c in tag)
    draw.rectangle((end + 22, 40, end + 22 + tag_w + 24, 76), fill=SLIP, outline=TYPE, width=3)
    _spaced(draw, (end + 34, 47), tag, tag_font, TYPE, 3)
    draw.text((x1 - 36, 60), corner, font=_font('dater', 50, 900), fill=TYPE, anchor='rm')
    return card, draw


def _figures(draw, items, left, right, top, bottom):
    """Numbers sharing one row, split by rules, however many there are."""
    if not items:
        return
    col_w = (right - left) / len(items)
    size = 62
    while size > 40 and any(draw.textlength(v, font=_font('dater', size, 900)) > col_w - 40 for v, _ in items):
        size -= 2
    for i, (value, label) in enumerate(items):
        cx = left + i * col_w + (24 if i == 0 else 22)
        if i:
            draw.line((left + i * col_w, top, left + i * col_w, bottom - 16), fill=TYPE, width=2)
        draw.text((cx, bottom - 52), value, font=_font('dater', size, 900), fill=TYPE, anchor='ls')
        small = 16
        while small > 11 and draw.textlength(label.upper(), font=_font('mono', small, 600)) > col_w - 30:
            small -= 1
        draw.text((cx, bottom - 22), label.upper(), font=_font('mono', small, 600), fill=TYPE, anchor='ls')


def _spaced(draw, xy, text, font, fill, spacing=3):
    x, y = xy
    for ch in text:
        draw.text((x, y), ch, font=font, fill=fill)
        x += draw.textlength(ch, font=font) + spacing
    return x


def _fit_title(draw, title, max_width, max_height, max_lines=3, clear=None):
    """Largest Archivo size whose wrapped lines fit the box; ellipsis only as a last resort.

    ``clear`` = (depth, width): lines reaching below ``depth`` must be narrower than ``width``,
    which keeps the title out from under the stamp.
    """
    for size in range(84, 43, -2):
        font = _font('ui', size, 800)
        lines = _wrap(draw, title, font, max_width)
        height = len(lines) * round(size * 1.02)
        if len(lines) <= max_lines and height <= max_height and all(
            draw.textlength(ln, font=font) <= max_width for ln in lines
        ) and (clear is None or all(
            (i + 1) * round(size * 1.02) <= clear[0] or draw.textlength(ln, font=font) <= clear[1]
            for i, ln in enumerate(lines)
        )):
            return font, lines
    font = _font('ui', 44, 800)
    lines = _wrap(draw, title, font, max_width)[:max_lines]
    last = lines[-1]
    while last and draw.textlength(last + '…', font=font) > max_width:
        last = last[:-1]
    lines[-1] = last.rstrip() + '…'
    return font, lines


STAMP_SCALE = 2  # drawn at 2x and reduced, so the edges stay smooth
STAMP_ANGLE = -4


def _stamp_size(event, date_text):
    """(width, height, width of the event line) of a stamp, at drawing scale."""
    scale = STAMP_SCALE
    probe = ImageDraw.Draw(Image.new('L', (1, 1)))
    if date_text:
        ev_w = sum(probe.textlength(c, font=_font('mono', 22 * scale, 700)) + 4 * scale for c in event)
        dt_w = probe.textlength(date_text, font=_font('dater', 54 * scale, 900))
    else:  # event only: it is set large, in the date face
        ev_w, dt_w = 0, probe.textlength(event, font=_font('dater', 52 * scale, 900))
    return round(max(ev_w, dt_w) + 48 * scale), (142 if date_text else 86) * scale, ev_w


def _stamp_reach(event, date_text):
    """Half the box the rotated stamp takes on the card, with a little air."""
    w, h, _ = _stamp_size(event, date_text)
    sin, cos = math.sin(math.radians(-STAMP_ANGLE)), math.cos(math.radians(STAMP_ANGLE))
    return tuple(math.ceil(side / 2 / STAMP_SCALE) + 4 for side in (w * cos + h * sin, h * cos + w * sin))


def _stamp(card, center, event, date_text, ink, seed):
    """A rubber stamp: double rule, event over date, uneven ink, slightly rotated."""
    scale = STAMP_SCALE
    ev_font = _font('mono', 22 * scale, 700)
    dt_font = _font('dater', 54 * scale, 900)
    w, h, ev_w = _stamp_size(event, date_text)
    layer = Image.new('RGBA', (w, h), (0, 0, 0, 0))
    d = ImageDraw.Draw(layer)
    d.rounded_rectangle((0, 0, w - 1, h - 1), radius=14 * scale, outline=ink, width=6 * scale)
    inner = (11 * scale, 11 * scale, w - 12 * scale, h - 12 * scale)
    d.rounded_rectangle(inner, radius=8 * scale, outline=ink, width=2 * scale)
    if date_text:
        _spaced(d, ((w - ev_w) / 2, 22 * scale), event, ev_font, ink, 4 * scale)
        d.text((w / 2, h - 32 * scale), date_text, font=dt_font, fill=ink, anchor='ms')
    else:
        d.text((w / 2, h / 2), event, font=_font('dater', 52 * scale, 900), fill=ink, anchor='mm')
    # uneven ink: erase a few hundred tiny specks, the same ones every time for the same book
    rng = random.Random(seed)
    specks = Image.new('L', (w, h), 255)
    sd = ImageDraw.Draw(specks)
    for _ in range(260):
        x, y, r = rng.randrange(w), rng.randrange(h), rng.choice((1, 1, 2, 3)) * scale
        sd.ellipse((x - r, y - r, x + r, y + r), fill=rng.choice((0, 0, 90)))
    layer.putalpha(ImageChops.multiply(layer.getchannel('A'), specks).point(lambda v: round(v * 0.93)))
    layer = layer.rotate(STAMP_ANGLE, resample=Image.BICUBIC, expand=True)
    layer = layer.resize((layer.width // scale, layer.height // scale), Image.LANCZOS)
    card.paste(layer, (round(center[0] - layer.width / 2), round(center[1] - layer.height / 2)), layer)


def _typed_cover(draw, box, book):
    """No cover: a typed index card, like the placeholder on the web."""
    x, y, w, h = box
    draw.rectangle((x, y, x + w, y + h), fill=SLIP, outline=TYPE, width=4)
    for ly in range(y + 56, y + h - 8, 28):
        draw.line((x + 4, ly, x + w - 4, ly), fill=RULE_SOFT, width=2)
    title_font, author_font = _font('mono', 22, 600), _font('mono', 20, 400)
    lines = [(line, title_font) for line in _wrap(draw, book.display_title, title_font, w - 40)[:6]]
    if book.authors:
        lines.append(('', author_font))
        lines += [(line, author_font) for line in _wrap(draw, f'— {book.authors}', author_font, w - 40)[:2]]
    ty = y + 26
    for line, font in lines:
        draw.text((x + 20, ty), line, font=font, fill=TYPE)
        ty += 28


def _stamp_for(book, metrics):
    """Ink = event: started violet, finished red, returned black. None for to-read and paused."""
    status = metrics['status']
    if status == 'finished' and metrics['finished']:
        return gettext('Finished').upper(), stamp_date(metrics['finished']), INK_FINISHED
    if status == 'reading' and metrics['started']:
        return gettext('Started').upper(), stamp_date(metrics['started']), INK_STARTED
    if status == 'dnf':
        return gettext('Returned unread').upper(), None, INK_RETURNED
    return None


def render_card(book, metrics: dict | None = None, cover: Image.Image | None = None) -> tuple[bytes, bool]:
    """Render the 1200x630 PNG; returns (png, cover_used). Pass ``cover`` to skip the network fetch."""
    metrics = metrics or build_metrics(book)
    if cover is None:
        cover = fetch_cover(book)
    status = metrics['status']
    stock = STOCK.get(status, SLIP)
    call_no = f'MS-{book.id}' if book.id else 'MS'

    card, draw = _frame(stock, metrics['status_label'].upper(), call_no)
    x1 = WIDTH - 20

    # the book, lifted off the card with a hard offset shadow
    box_w, box_h = 270, 405
    bx, by = 64, 124
    if cover:
        scale = min(box_w / cover.width, box_h / cover.height)
        cover = cover.resize((round(cover.width * scale), round(cover.height * scale)), Image.LANCZOS)
        box_w, box_h = cover.size
    draw.rectangle((bx + 12, by + 12, bx + box_w + 12, by + box_h + 12), fill=TYPE)
    if cover:
        card.paste(cover, (bx, by))
        draw.rectangle((bx - 2, by - 2, bx + box_w + 1, by + box_h + 1), outline=TYPE, width=4)
    else:
        _typed_cover(draw, (bx, by, box_w, box_h), book)

    left, right = 400, x1 - 40
    width = right - left
    slip_top = 384

    # title and author, as large as the space above the slip allows
    has_rating = bool(metrics['my_rating'] or metrics['public_rating'])
    budget = slip_top - 124 - (40 if book.authors else 0) - (62 if has_rating else 0) - 18
    stamp = _stamp_for(book, metrics)
    # Half the stamp's box once rotated: its width follows the words, which differ per language.
    stamp_hw, stamp_hh = _stamp_reach(*stamp[:2]) if stamp else (0, 0)
    stamp_x, stamp_y = right + 5 - stamp_hw, slip_top - 36
    clear = (stamp_y - stamp_hh - 118, stamp_x - stamp_hw - left) if stamp else None
    title_font, lines = _fit_title(draw, book.display_title, width, budget, clear=clear)
    line_h = round(title_font.size * 1.02)
    y = 118
    for line in lines:
        draw.text((left, y), line, font=title_font, fill=TYPE)
        y += line_h
    if book.authors:
        author_font = _font('ui', 32, 500)
        author = book.authors
        author_width = clear[1] if clear and y + 44 - 118 > clear[0] else width
        while draw.textlength(author, font=author_font) > author_width and len(author) > 4:
            author = author[:-2].rstrip() + '…'
        draw.text((left, y + 6), author, font=author_font, fill=TYPE)
        y += 44

    # rating as figures, never as stars
    mine, public = metrics['my_rating'], metrics['public_rating']
    if mine or public:
        ry = y + 10
        if mine:
            my_label = f"/ 5   {gettext('My rating').upper()}"
            draw.text((left, ry + 46), dec(mine), font=_font('dater', 62, 900), fill=TYPE, anchor='ls')
            vx = left + draw.textlength(dec(mine), font=_font('dater', 62, 900)) + 8
            draw.text((vx, ry + 44), my_label, font=_font('mono', 20, 600), fill=TYPE, anchor='ls')
            if public:
                vx += draw.textlength(my_label, font=_font('mono', 20, 600)) + 28
                label, label_font = f"{gettext('Public').upper()} {dec(public)}", _font('mono', 20, 400)
                under_stamp = clear and ry + 46 - 118 > clear[0] \
                    and vx + draw.textlength(label, font=label_font) > left + clear[1]
                if not under_stamp:  # the owner's rating matters more than the public one
                    draw.text((vx, ry + 44), label, font=label_font, fill=TYPE, anchor='ls')
        else:
            draw.text((left, ry + 44), f"{gettext('Public rating').upper()} {dec(public)} / 5",
                      font=_font('mono', 22, 600), fill=TYPE, anchor='ls')

    # the date slip: the numbers of this book
    slip_bottom = 548
    draw.rectangle((left, slip_top, right, slip_bottom), fill=SLIP, outline=TYPE, width=5)
    heading = f"{gettext('Date slip').upper()} · {call_no}"
    draw.text((left + 24, slip_top + 22), heading, font=_font('mono', 18, 600), fill=TYPE, anchor='lm')
    for dx in range(left + 20, right - 20, 14):
        draw.line((dx, slip_top + 42, dx + 7, slip_top + 42), fill=TYPE, width=2)
    _figures(draw, metrics['items'][:4], left, right, slip_top + 54, slip_bottom)

    # the stamp lands on the slip's top-right corner
    if stamp:
        event, date_text, ink = stamp
        _stamp(card, (stamp_x, stamp_y), event, date_text, ink, seed=book.id or len(book.title))

    # footer
    draw.text((56, 582), 'ALEXANDRIA', font=_font('dater', 30, 900), fill=TYPE, anchor='ls')
    motto = gettext('A personal library').upper()
    draw.text((x1 - 36, 582), motto, font=_font('mono', 18, 600), fill=TYPE, anchor='rs')

    buf = io.BytesIO()
    card.save(buf, 'PNG', optimize=True)
    return buf.getvalue(), cover is not None


# --- the whole library --------------------------------------------------

LIBRARY_COVERS = 6


def _stored_cover(book) -> tuple[int, str | None] | None:
    """(book id, language) of the stored cover to show, preferring the language of the card."""
    edition = book.shown_edition
    if edition and cover_store.path_for(book.id, edition.lang).is_file():
        return book.id, edition.lang
    return (book.id, None) if cover_store.path_for(book.id).is_file() else None


def library_metrics(now: datetime | None = None) -> dict:
    """What the library's own preview card shows: a few totals and the latest books with a stored cover."""
    year = (now or datetime.now(UTC)).year
    books = Book.query.all()
    done = [b for b in books if b.status == BookStatus.FINISHED and b.date_finished]
    this_year = [b for b in done if b.date_finished.year == year]
    reading = [b for b in books if b.status == BookStatus.READING]
    latest = sorted(reading, key=lambda b: b.id, reverse=True) + \
        sorted(done, key=lambda b: b.date_finished, reverse=True)
    return {
        'items': [
            (num(len(books)), gettext('Books on file')),
            (num(len(reading)), gettext('Out now')),
            (num(len(this_year)), gettext('Finished in %(year)s', year=year)),
            (num(sum(b.page_count or 0 for b in this_year)), gettext('Pages in %(year)s', year=year)),
        ],
        'covers': [c for c in map(_stored_cover, latest) if c][:LIBRARY_COVERS],
        'year': year,
    }


def library_etag(metrics: dict, name: str) -> str:
    versions = [cover_store.local_url(*c) for c in metrics['covers']]
    payload = json.dumps([CARD_VERSION, current_lang(), name, metrics['items'], versions], ensure_ascii=False)
    return hashlib.sha256(payload.encode()).hexdigest()[:32]


def render_library_card(metrics: dict, name: str) -> bytes:
    """The 1200x630 preview of the collection, stats, calendar and shelf pages."""
    card, draw = _frame(SLIP, gettext('A personal library').upper(), str(metrics['year']))
    left, right = 56, WIDTH - 56

    size = 150
    while size > 50 and draw.textlength(name.upper(), font=_font('dater', size, 900)) > right - left:
        size -= 4
    draw.text((left, 236), name.upper(), font=_font('dater', size, 900), fill=TYPE, anchor='ls')

    w, h, gap, y = 114, 171, 20, 266
    x = left
    for book_id, lang in metrics['covers']:
        try:
            cover = _usable(cover_store.read(book_id, lang))
        except Exception as exc:  # noqa: BLE001 - a bad cover must never break the card
            logger.debug('library card skipped the cover of book {}: {}', book_id, exc)
            cover = None
        if not cover:
            continue
        draw.rectangle((x + 8, y + 8, x + w + 8, y + h + 8), fill=TYPE)
        card.paste(ImageOps.fit(cover, (w, h), Image.LANCZOS), (x, y))
        draw.rectangle((x - 2, y - 2, x + w + 1, y + h + 1), outline=TYPE, width=4)
        x += w + gap
    # the six status stocks fill what the covers leave free
    if x < right - 60:
        band = (right - x) / len(STOCK)
        for i, stock in enumerate(STOCK.values()):
            draw.rectangle((x + i * band, y, x + (i + 1) * band, y + h), fill=stock, outline=TYPE, width=4)

    draw.rectangle((left, 468, right, 588), fill=SLIP, outline=TYPE, width=5)
    _figures(draw, metrics['items'], left, right, 484, 588)

    buf = io.BytesIO()
    card.save(buf, 'PNG', optimize=True)
    return buf.getvalue()
