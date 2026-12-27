"""Google's small covers are replaced by a larger version of the same picture."""
import io

import pytest
from PIL import Image, ImageDraw

from alexandria.extensions import db
from alexandria.models import Book, BookEdition
from alexandria.services import cover_backfill, cover_store, covers
from alexandria.utils.covers import larger_google_cover_url

GOOGLE = 'https://books.google.com/books/content?id=x&printsec=frontcover&img=1&zoom=1&edge=curl&source=gbs_api'


def picture(width, color='navy'):
    img = Image.new('RGB', (width, width * 3 // 2), color)
    ImageDraw.Draw(img).rectangle((0, 0, width, width // 2), fill='gold')
    buf = io.BytesIO()
    img.save(buf, 'PNG')
    return buf.getvalue()


@pytest.fixture
def google(monkeypatch):
    """``small`` and ``large`` are what Google answers; ``asked`` the URLs requested."""
    state = {'small': picture(128), 'large': picture(600), 'asked': []}

    def get(url, params=None, timeout=None):
        state['asked'].append(url)
        return state['large' if 'fife=' in url else 'small']

    monkeypatch.setattr(covers, '_get', get)
    monkeypatch.setattr(cover_backfill, 'PAUSE_SECONDS', 0)
    return state


def test_larger_url_is_the_same_image_without_the_folded_corner():
    url = larger_google_cover_url(GOOGLE)
    assert 'id=x' in url and url.endswith('&fife=w600') and 'edge=' not in url
    assert larger_google_cover_url('https://covers.openlibrary.org/b/id/1-L.jpg') is None
    assert larger_google_cover_url('https://evil.example/?u=https://books.google.com/books/') is None
    assert larger_google_cover_url(None) is None


def test_small_google_covers_come_enlarged(google):
    assert covers.cover_width(covers.fetch_valid(GOOGLE)) == 600


@pytest.mark.parametrize('large', [None, b'not an image', picture(600, 'white'), picture(100)])
def test_the_small_one_stays_if_the_larger_is_not_the_same_picture(google, large):
    google['large'] = large
    assert covers.fetch_valid(GOOGLE) == google['small']


def test_large_covers_and_other_providers_are_not_asked_twice(google):
    google['small'] = picture(400)
    covers.fetch_valid(GOOGLE)
    google['small'] = picture(128)
    covers.fetch_valid('https://covers.openlibrary.org/b/id/1-L.jpg')
    assert len(google['asked']) == 2


@pytest.fixture
def stored(app, make_book):
    book_id = make_book(language='es', thumbnail=GOOGLE)
    with app.app_context():
        db.session.add(BookEdition(book_id=book_id, lang='en', title='X', thumbnail=GOOGLE))
        db.session.commit()
        for lang in (None, 'en'):
            cover_store.save(book_id, picture(128), lang)
    return book_id


def widths(book_id):
    return [covers.cover_width(cover_store.read(book_id, lang)) for lang in (None, 'en')]


def test_backfill_sharpens_stored_covers_of_books_and_editions(app, stored, google):
    with app.app_context():
        assert cover_backfill.backfill()['sharpened'] == 2
        assert widths(stored) == [600, 600]
        google['asked'].clear()
        assert cover_backfill.backfill()['sharpened'] == 0
        assert google['asked'] == []


def test_backfill_never_replaces_a_cover_by_a_different_picture(app, stored, google):
    with app.app_context():
        cover_store.save(stored, picture(128, 'white'))  # put there by hand
        assert cover_backfill.backfill()['sharpened'] == 1
        assert widths(stored) == [128, 600]


def test_backfill_tries_once_unless_the_request_failed(app, stored, google):
    with app.app_context():
        google['small'] = None
        cover_backfill.backfill()
        google.update(small=picture(128), large=None)
        google['asked'].clear()
        cover_backfill.backfill()
        assert google['asked']  # the failure was not remembered
        google['asked'].clear()
        cover_backfill.backfill()
        assert google['asked'] == [] and widths(stored) == [128, 128]
        assert db.session.get(Book, stored).thumbnail == GOOGLE
