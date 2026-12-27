"""Find each book's edition in the other languages of the interface.

Open Library groups the editions of a work; ``edition_picker`` chooses one per language. It runs in
the background (once per process for the whole library, and after adding a book), never while a page
is being rendered. The librarian can correct any of them in the edit form.
"""
import re
import threading
import time
from datetime import UTC, datetime, timedelta

from flask import current_app
from flask_babel import gettext
from loguru import logger

from alexandria.extensions import db
from alexandria.i18n import LANGUAGES
from alexandria.integrations import open_library
from alexandria.integrations.google_books import search_books
from alexandria.models import Book, BookEdition
from alexandria.services import cover_store
from alexandria.services.covers import OPEN_LIBRARY_COVER_ID, _surnames, fetch_valid
from alexandria.services.edition_picker import (
    Pick,
    has_title,
    is_derivative,
    language_of,
    pick_edition,
    title_key,
)
from alexandria.services.isbn_lookup import lookup_by_isbn
from alexandria.utils.isbn import normalize_isbn

PAUSE_SECONDS = 1  # between books: be polite to Open Library
RETRY_AFTER = timedelta(days=90)  # translations appear: look again for the ones not found, or without a blurb
MAX_COVERS = 4
_start_lock = threading.Lock()
_work_lock = threading.Lock()  # one lookup at a time in this process


# --- looking up ---------------------------------------------------------

def _works(book):
    """(editions, sure) of each work that may be this book: the one of its ISBN, then a search."""
    seen = set()
    isbn = normalize_isbn(book.isbn)
    key = open_library.work_for_isbn(isbn) if isbn else None
    if key:
        seen.add(key)
        yield open_library.work_editions(key), True
    surnames = _surnames(book.authors)
    title = re.sub(r'[(\[].*', '', book.title)
    for doc in open_library.search_works(title, (book.authors or '').split(',')[0]) if surnames else ():
        names = doc.get('author_name')
        found = _surnames(', '.join(names or []))
        # an author only written in another alphabet (刘慈欣) leaves nothing to compare; the title still must match
        same_author = surnames & found if found else bool(names)
        if doc.get('key') and doc['key'] not in seen and same_author:
            seen.add(doc['key'])
            yield open_library.work_editions(doc['key']), False


def find_editions(book, langs) -> dict[str, Pick | None]:
    """The edition for each language, None where there is no clear one.

    If Open Library fails half way, only the languages already found are returned, so the others
    stay pending; with nothing found, raises LookupFailed.
    """
    picks: dict[str, Pick | None] = dict.fromkeys(langs)
    if is_derivative(book.title):
        return picks
    read_in = book.base_language
    try:
        for editions, sure in _works(book):
            if not has_title(editions, book.title, strict=not sure):
                continue
            read_in = read_in or language_of(editions, book.title)
            for lang in langs:
                if lang != read_in and not picks[lang]:
                    picks[lang] = pick_edition(editions, lang, book.title)
            if all(picks[lang] for lang in langs if lang != read_in):
                break
    except open_library.LookupFailed:
        found = {lang: pick for lang, pick in picks.items() if pick}
        if not found:
            raise
        return found
    return picks


def due_languages(book, refresh: bool = False) -> list[str]:
    """Languages still to look up: never tried, or incomplete since long ago."""
    known = {e.lang: e for e in book.editions}
    limit = datetime.now(UTC).replace(tzinfo=None) - RETRY_AFTER

    def due(lang):
        edition = known.get(lang)
        if edition is None:
            return True
        if edition.manual:
            return False
        return refresh or (not (edition.title and edition.description) and edition.checked_at < limit)

    return [lang for lang in LANGUAGES if lang != book.base_language and due(lang)]


def _description(pick: Pick, lang: str) -> str | None:
    """Google Books' blurb for that very edition; optional, it only adds to the page."""
    if not pick.isbn:
        return None
    for result in search_books(f'isbn:{pick.isbn}').results:
        same = title_key(result.get('title') or '') == title_key(pick.title)
        if same and (result.get('language') or '').split('-')[0] == lang:
            return result.get('description')
    return None


def _identity(book) -> tuple:
    return book.title, book.isbn, book.date_added


def save_picks(book, picks: dict[str, Pick | None]) -> int:
    """Store what was found (and what was not, so it is not asked for again). Returns how many found.

    A later check only improves a row: finding nothing, or a provider being down, erases nothing.
    """
    book_id, identity = book.id, _identity(book)
    ready = {}
    for lang, pick in picks.items():  # all the network first, then a short transaction
        cover = (None, None)
        for cover_id in pick.covers[:MAX_COVERS] if pick else ():
            url = OPEN_LIBRARY_COVER_ID.format(cover_id=cover_id)
            data = fetch_valid(url)
            if data:
                cover = (url, data)
                break
        ready[lang] = (pick, _description(pick, lang) if pick else None, *cover)

    db.session.expire_all()
    book = db.session.get(Book, book_id)
    if book is None or _identity(book) != identity:  # deleted meanwhile, its id perhaps reused
        return 0
    known = {e.lang: e for e in book.editions}
    found = 0
    for lang, (pick, description, url, data) in ready.items():
        edition = known.get(lang)
        if edition is None:
            edition = BookEdition(lang=lang)
            book.editions.append(edition)
        elif edition.manual:  # corrected while we were looking
            continue
        edition.checked_at = datetime.now(UTC)
        if not pick:
            continue
        found += 1
        if edition.title and title_key(edition.title) != title_key(pick.title):  # another book: start over
            edition.thumbnail = edition.description = None
            cover_store.delete(book_id, lang)
        edition.title = pick.title[:200]
        edition.isbn = pick.isbn[:20] if pick.isbn else edition.isbn
        edition.description = description or edition.description
        if data:
            edition.thumbnail = url
            cover_store.save(book_id, data, lang)
    db.session.commit()
    return found


def look_up(book, refresh: bool = False) -> int:
    langs = due_languages(book, refresh)
    return save_picks(book, find_editions(book, langs)) if langs else 0


# --- in the background --------------------------------------------------

def look_up_all() -> dict:
    """Needs an app context. A book whose lookup fails stays pending for the next start."""
    counts = {'found': 0, 'failed': 0}
    ids = [book.id for book in Book.query.order_by(Book.id).all() if due_languages(book)]
    for book_id in ids:
        _look_up_one(book_id, counts)
        time.sleep(PAUSE_SECONDS)
    if ids:
        logger.info('editions: {} books looked up, {found} editions found, {failed} failed', len(ids), **counts)
    return counts


def _look_up_one(book_id: int, counts: dict) -> None:
    with _work_lock:
        try:
            book = db.session.get(Book, book_id)
            if book:
                counts['found'] += look_up(book)
        except Exception as exc:  # noqa: BLE001 - one book must not stop the others
            db.session.rollback()
            counts['failed'] += 1
            logger.warning('edition lookup failed for book {}: {}', book_id, exc)
        finally:
            db.session.remove()


def _in_background(app, work, *args) -> None:
    def run():
        try:
            with app.app_context():
                work(*args)
        except Exception as exc:  # noqa: BLE001 - background work must never take the app down
            logger.warning('edition lookup stopped: {}', exc)

    threading.Thread(target=run, name='edition-lookup', daemon=True).start()


def start_once(app) -> bool:
    """Look up the whole library the first time it is called for this app."""
    if app.extensions.get('edition_lookup_started'):  # every request lands here: stay cheap
        return False
    with _start_lock:
        if app.extensions.get('edition_lookup_started'):
            return False
        app.extensions['edition_lookup_started'] = True
    _in_background(app, look_up_all)
    return True


def look_up_soon(book_id: int) -> None:
    """After adding a book: find its other editions without making anyone wait."""
    if current_app.config['FIND_EDITIONS']:
        _in_background(current_app._get_current_object(), _look_up_one, book_id, {'found': 0, 'failed': 0})


# --- by hand ------------------------------------------------------------

def for_form(book) -> list[tuple[str, BookEdition | None]]:
    known = {e.lang: e for e in book.editions}
    return [(lang, known.get(lang)) for lang in LANGUAGES if lang != book.base_language]


def update_from_form(book, form, flashes: list[tuple[str, str]]) -> None:
    """Apply ``edition_title_<lang>`` and ``edition_isbn_<lang>``; the caller commits.

    What the librarian changes is theirs: the background lookup leaves it alone from then on.
    """
    for lang, edition in for_form(book):
        if f'edition_title_{lang}' not in form:
            continue
        title = form[f'edition_title_{lang}'].strip()[:200]
        raw_isbn = form.get(f'edition_isbn_{lang}', '').strip()
        old_isbn = (edition.isbn if edition else None) or ''
        if title == ((edition.title if edition else None) or '') and raw_isbn == old_isbn:
            continue

        isbn, details = (old_isbn, None) if raw_isbn == old_isbn else (normalize_isbn(raw_isbn), None)
        if raw_isbn and not isbn:
            flashes.append((gettext('That ISBN is not valid: %(isbn)s', isbn=raw_isbn[:20]), 'error'))
            continue
        if not title and raw_isbn == old_isbn:  # title cleared: show the copy that was read
            isbn = ''
        elif isbn and isbn != old_isbn:
            _, details = lookup_by_isbn(isbn)
            title = title or ((details or {}).get('title') or '')[:200]
            if not title:
                flashes.append((gettext('Nothing found for that ISBN. Type the title as well.'), 'error'))
                continue

        if edition is None:
            edition = BookEdition(lang=lang)
            book.editions.append(edition)
        if (isbn or '') != old_isbn:
            edition.thumbnail = (details or {}).get('thumbnail')
            edition.description = (details or {}).get('description')
            cover_store.delete(book.id, lang)
            data = fetch_valid(edition.thumbnail, timeout=(1.5, 2.5))
            if data:
                cover_store.save(book.id, data, lang)
            else:
                edition.thumbnail = None  # a cover that does not load: keep the one of the copy read
        edition.title = title or None
        edition.isbn = isbn or None
        edition.manual = True
        edition.checked_at = datetime.now(UTC)
