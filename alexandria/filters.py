import re

from alexandria.i18n import language_name
from alexandria.services.book_metrics import book_metrics, library_average_pages
from alexandria.utils.covers import resolve_cover_fallback_url, resolve_cover_url
from alexandria.utils.external_links import external_links
from alexandria.utils.languages import LANGUAGE_NAMES
from alexandria.utils.text import strip_book_description_html


def register_template_filters(app):
    @app.template_filter('book_plaintext')
    def book_plaintext_filter(value):
        return strip_book_description_html(value)

    @app.template_filter('book_paragraphs')
    def book_paragraphs_filter(value):
        text = strip_book_description_html(value)
        if not text:
            return []
        return [p.strip() for p in re.split(r'\n\n+', text) if p.strip()]

    @app.template_filter('categories_list')
    def categories_list_filter(value):
        if not value:
            return []
        return [c.strip() for c in str(value).split(',') if c.strip()]

    @app.template_filter('language_display')
    def language_display_filter(code):
        if not code:
            return ''
        return language_name(str(code), LANGUAGE_NAMES)

    @app.template_filter('cover_for')
    def cover_for_filter(book):
        if hasattr(book, 'cover_url'):
            return getattr(book, 'display_cover_url', None) or book.cover_url
        return resolve_cover_url(
            thumbnail=book.get('thumbnail'),
            google_books_id=book.get('google_books_id'),
            isbn=book.get('isbn'),
        )

    @app.template_filter('external_links')
    def external_links_filter(book):
        return external_links(book)

    @app.template_filter('book_metrics')
    def book_metrics_filter(book):
        return book_metrics(book, library_average_pages())

    @app.template_filter('cover_fallback_for')
    def cover_fallback_for_filter(book):
        if hasattr(book, 'cover_fallback_url'):
            return getattr(book, 'display_cover_fallback_url', None) or book.cover_fallback_url
        return resolve_cover_fallback_url(
            thumbnail=book.get('thumbnail'),
            google_books_id=book.get('google_books_id'),
            isbn=book.get('isbn'),
        )
