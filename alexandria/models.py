from datetime import UTC, datetime

from flask_login import UserMixin
from werkzeug.security import check_password_hash, generate_password_hash

from alexandria.constants import BookStatus
from alexandria.extensions import db
from alexandria.i18n import current_lang
from alexandria.services import cover_store
from alexandria.utils.covers import resolve_cover_fallback_url, resolve_cover_url


class User(UserMixin, db.Model):
    id = db.Column(db.Integer, primary_key=True)
    username = db.Column(db.String(80), unique=True, nullable=False)
    password_hash = db.Column(db.String(128))

    def set_password(self, password):
        self.password_hash = generate_password_hash(password)

    def check_password(self, password):
        return check_password_hash(self.password_hash, password)


class Book(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    google_books_id = db.Column(db.String(50), unique=True, nullable=True)
    title = db.Column(db.String(200), nullable=False)
    authors = db.Column(db.String(200))
    thumbnail = db.Column(db.String(500))
    isbn = db.Column(db.String(20), nullable=True)
    description = db.Column(db.Text)
    page_count = db.Column(db.Integer)
    categories = db.Column(db.String(200))
    published_year = db.Column(db.String(4))
    language = db.Column(db.String(10))
    average_rating = db.Column(db.Float)
    status = db.Column(db.String(20), default=BookStatus.READING)
    date_added = db.Column(db.DateTime, default=lambda: datetime.now(UTC))
    date_finished = db.Column(db.DateTime, nullable=True)
    personal_rating = db.Column(db.Float, nullable=True)
    personal_notes = db.Column(db.Text, nullable=True)  # private: only the librarian sees it
    public_review = db.Column(db.Text, nullable=True)  # shown to everyone
    current_page = db.Column(db.Integer, nullable=True)
    date_started = db.Column(db.DateTime, nullable=True)
    format = db.Column(db.String(20), nullable=True)  # paper | ebook | audiobook
    shelves = db.Column(db.String(200), nullable=True)  # comma-separated, like categories

    # selectin: lists show the edition of every book, one query for all of them
    editions = db.relationship('BookEdition', back_populates='book', lazy='selectin',
                               cascade='all, delete-orphan')

    # --- as shown to a visitor: the edition in the language of the page, if there is one ---
    # Everything else (API, exports, pages, progress, stats) is about the edition that was read.

    @property
    def base_language(self):
        """'pt' for 'pt-BR'; None if unknown."""
        return (self.language or '').lower().split('-')[0] or None

    @property
    def shown_edition(self):
        lang = current_lang()
        if lang == self.base_language:
            return None
        return next((e for e in self.editions if e.lang == lang and e.title), None)

    @property
    def display_title(self):
        edition = self.shown_edition
        return edition.title if edition else self.title

    @property
    def display_description(self):
        edition = self.shown_edition
        return (edition.description if edition else None) or self.description

    @property
    def display_cover_url(self):
        edition = self.shown_edition
        return (edition.cover_url if edition else None) or self.cover_url

    @property
    def display_cover_fallback_url(self):
        edition = self.shown_edition
        return self.cover_url if edition and edition.cover_url else self.cover_fallback_url

    @property
    def cover_url(self):
        """What templates show: the local copy if there is one, else the provider URL."""
        local = cover_store.local_url(self.id) if self.id else None
        return local or self.remote_cover_url

    @property
    def remote_cover_url(self):
        """Always an absolute provider URL: for the API, exports and server-side fetches."""
        return resolve_cover_url(
            thumbnail=self.thumbnail,
            google_books_id=self.google_books_id,
            isbn=self.isbn,
        )

    @property
    def cover_fallback_url(self):
        return resolve_cover_fallback_url(
            thumbnail=self.thumbnail,
            google_books_id=self.google_books_id,
            isbn=self.isbn,
        )

    def to_dict(self):
        return {
            'id': self.id,
            'title': self.title,
            'authors': self.authors,
            'thumbnail': self.remote_cover_url,
            'description': self.description,
            'page_count': self.page_count,
            'categories': self.categories,
            'published_year': self.published_year,
            'language': self.language,
            'average_rating': self.average_rating,
            'status': self.status,
            'date_added': self.date_added.strftime('%Y-%m-%d') if self.date_added else None,
            'date_finished': self.date_finished.strftime('%Y-%m-%d') if self.date_finished else None,
            'personal_rating': self.personal_rating,
            'personal_notes': self.personal_notes,
            'public_review': self.public_review,
            'current_page': self.current_page,
            'date_started': self.date_started.strftime('%Y-%m-%d') if self.date_started else None,
            'format': self.format,
            'shelves': self.shelves,
        }


class BookEdition(db.Model):
    """The same book in another language of the interface. Without a title: looked for, none to show."""

    __table_args__ = (db.UniqueConstraint('book_id', 'lang', name='uq_book_edition_book_lang'),)

    id = db.Column(db.Integer, primary_key=True)
    book_id = db.Column(db.Integer, db.ForeignKey('book.id', ondelete='CASCADE'), nullable=False)
    lang = db.Column(db.String(5), nullable=False)
    title = db.Column(db.String(200), nullable=True)
    isbn = db.Column(db.String(20), nullable=True)
    thumbnail = db.Column(db.String(500), nullable=True)
    description = db.Column(db.Text, nullable=True)
    manual = db.Column(db.Boolean, nullable=False, default=False)  # set by the librarian: never overwritten
    checked_at = db.Column(db.DateTime, nullable=False, default=lambda: datetime.now(UTC))

    book = db.relationship('Book', back_populates='editions')

    @property
    def cover_url(self):
        return cover_store.local_url(self.book_id, self.lang) or self.thumbnail
