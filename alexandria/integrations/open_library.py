"""Open Library: lookup by ISBN (when Google Books has no match) and the editions of a work."""
import re

import requests
from loguru import logger

BASE_URL = 'https://openlibrary.org'
BOOKS_URL = f'{BASE_URL}/api/books'


def _year(publish_date) -> str | None:
    match = re.search(r'\b(\d{4})\b', publish_date or '')
    return match.group(1) if match else None


def _volume_to_result(isbn: str, data: dict) -> dict:
    cover = data.get('cover') or {}
    return {
        'google_books_id': None,
        'title': data.get('title'),
        'authors': ', '.join(a.get('name', '') for a in data.get('authors') or [] if a.get('name')),
        'isbn': isbn,
        'thumbnail': cover.get('large') or cover.get('medium'),
        'description': None,
        'page_count': data.get('number_of_pages'),
        'categories': ', '.join(s.get('name', '') for s in (data.get('subjects') or [])[:5] if s.get('name')),
        'published_year': _year(data.get('publish_date')),
        'language': None,
        'average_rating': None,
    }


def lookup_isbn(isbn: str) -> dict | None:
    """Return a book dict shaped like the Google Books results, or None."""
    try:
        response = requests.get(
            BOOKS_URL,
            params={'bibkeys': f'ISBN:{isbn}', 'jscmd': 'data', 'format': 'json'},
            timeout=15,
        )
        response.raise_for_status()
        data = (response.json() or {}).get(f'ISBN:{isbn}')
    except (requests.RequestException, ValueError) as e:
        logger.warning('Open Library lookup failed: {}', e)
        return None
    if not data or not data.get('title'):
        return None
    return _volume_to_result(isbn, data)


# --- works and their editions -------------------------------------------

class LookupFailed(Exception):
    """Open Library did not answer properly, which is not the same as having no match."""


def _get_json(path: str, **params) -> dict | None:
    """None when Open Library says it does not exist; LookupFailed when it could not tell."""
    for attempt in (1, 2):
        try:
            response = requests.get(f'{BASE_URL}{path}', params=params, timeout=(5, 20),
                                    headers={'User-Agent': 'Alexandria/1.0'})
            if response.status_code == 404:
                return None
            response.raise_for_status()
            data = response.json()
            return data if isinstance(data, dict) else None
        except (requests.RequestException, ValueError) as e:
            logger.debug('Open Library request failed for {} (attempt {}): {}', path, attempt, e)
            error = e
    raise LookupFailed(f'{path}: {error}')


def work_for_isbn(isbn: str) -> str | None:
    """'/works/OL…W', the work this edition belongs to."""
    works = (_get_json(f'/isbn/{isbn}.json') or {}).get('works') or []
    return works[0].get('key') if works else None


def search_works(title: str, author: str = '', limit: int = 5) -> list[dict]:
    """Works that may be this book: dicts with ``key`` and ``author_name``.

    A general query, not ``title=``: only that one looks at the titles of translations.
    """
    words = re.sub(r'[^\w]+', ' ', f'{title} {author}').strip()
    data = _get_json('/search.json', q=words, fields='key,title,author_name', limit=limit)
    return (data or {}).get('docs') or []


def work_editions(work_key: str) -> list[dict]:
    # ponytail: the first 1000 only; a handful of classics have more, and those are plenty.
    return (_get_json(f'{work_key}/editions.json', limit=1000) or {}).get('entries') or []
