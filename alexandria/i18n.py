"""The interface in English, Spanish and Galician.

The language of a page is, in order: ``?lang=`` (shared links), the ``lang`` cookie (the switcher in
the header), the browser's preference, ``DEFAULT_LOCALE``. Books are never machine-translated: they show
their published edition in that language, if there is one (``services/editions.py``).
"""
import functools
import re
from datetime import date
from pathlib import Path
from urllib.parse import urlsplit

from babel import Locale
from babel.dates import format_date
from babel.numbers import format_decimal, get_decimal_symbol
from flask import current_app, has_app_context, has_request_context, request
from flask_babel import Babel, get_locale, gettext, pgettext

LANGUAGES = {'en': 'English', 'es': 'Español', 'gl': 'Galego'}
COOKIE = 'lang'
COOKIE_MAX_AGE = 365 * 24 * 3600

# Cached publicly for an hour, so what they show may only depend on the URL.
_URL_ONLY_ENDPOINTS = ('share.card_png', 'share.library_png')

_EN = Locale('en')
_MONTHS = {
    **{_EN.months['format']['abbreviated'][m]: (m, True) for m in range(1, 13)},
    **{_EN.months['format']['wide'][m]: (m, False) for m in range(1, 13)},  # 'May' reads as wide
}
_JS_STRING = re.compile(r"""\bt\('((?:[^'\\]|\\.)*)'""")


def N_(text: str) -> str:
    """Mark a string for the catalogs where it is defined; translate it where it is shown."""
    return text


def select_locale() -> str:
    default = current_app.config['DEFAULT_LOCALE']
    if not has_request_context():
        return default
    if request.blueprint == 'api':  # its payload is a contract, not an interface
        return 'en'
    asked = request.args.get('lang')
    if asked in LANGUAGES:
        return asked
    if request.endpoint in _URL_ONLY_ENDPOINTS:
        return default
    chosen = request.cookies.get(COOKIE)
    if chosen in LANGUAGES:
        return chosen
    return request.accept_languages.best_match(list(LANGUAGES), default=default)


def current_lang() -> str:
    return get_locale().language if has_app_context() else 'en'


def link_lang() -> str | None:
    """``lang`` for links that leave the site: None (left out of the URL) in the default language."""
    lang = current_lang()
    return None if lang == current_app.config['DEFAULT_LOCALE'] else lang


def safe_next(target: str | None) -> str:
    """The local path to go back to after switching language, without its ``lang``; '/' if unsafe."""
    target = target or '/'
    if not target.startswith('/') or '\\' in target or any(ord(c) < 33 for c in target):
        return '/'
    parts = urlsplit(target)
    if parts.scheme or parts.netloc or parts.path.startswith('//'):
        return '/'
    query = '&'.join(p for p in parts.query.split('&') if p and p.split('=')[0] != 'lang')
    return parts.path + (f'?{query}' if query else '')


# --- words --------------------------------------------------------------

def status_label(status: str, n: int = 1) -> str:
    """Name of a status; ``n`` picks the plural where a language has one ("Terminados")."""
    many = n != 1
    labels = {
        'reading': lambda: gettext('Reading'),
        'finished': lambda: pgettext('many', 'Finished') if many else gettext('Finished'),
        'tbr': lambda: gettext('To read'),
        'paused': lambda: gettext('Paused'),
        'dnf': lambda: gettext('Did not finish'),
        'past': lambda: pgettext('many', 'Read before') if many else gettext('Read before'),
    }
    return labels[status]() if status in labels else status


def format_label(fmt: str) -> str:
    labels = {
        'paper': lambda: gettext('Paper'),
        'paperback': lambda: gettext('Paperback'),
        'hardcover': lambda: gettext('Hardcover'),
        'ebook': lambda: gettext('Ebook'),
        'audiobook': lambda: gettext('Audiobook'),
    }
    return labels[fmt]() if fmt in labels else str(fmt).capitalize()


def language_name(code: str, english: dict[str, str]) -> str:
    """'es' -> 'Spanish' / 'español'. ``english`` holds the names used in English."""
    short = code.lower().split('-')[0]
    if current_lang() != 'en':
        name = get_locale().languages.get(short)
        if name:
            return upfirst(name)
    return english.get(short, code.upper())


def upfirst(text) -> str:
    text = str(text)
    return text[:1].upper() + text[1:]


# --- dates and numbers --------------------------------------------------

def _date(value: date, pattern: str) -> str:
    return format_date(value, pattern, locale=current_lang()).replace('.', '')


def stamp_date(value: date) -> str:
    """26 DEC 2026, the way a date stamp prints it."""
    return _date(value, 'dd MMM yyyy').upper()


def short_month(value: date) -> str:
    return _date(value, 'LLL').upper()


def long_date(value: date) -> str:
    return format_date(value, 'd MMMM y' if current_lang() == 'en' else 'long', locale=current_lang())


def month_year(year: int, month: int) -> str:
    """December 2026 / diciembre de 2026."""
    value = date(year, month, 1)
    return f'{value:%B} {year}' if current_lang() == 'en' else \
        format_date(value, "MMMM 'de' y", locale=current_lang())


def month_name(name: str, short: bool = False) -> str:
    """An English month name in the page's language, capitalised."""
    return upfirst(_date(date(2001, _MONTHS[name][0], 1), 'LLL' if short else 'LLLL'))


def month_label(label: str) -> str:
    """'Jan – Mar 2026' with its month names translated."""
    return re.sub(r'[A-Z][a-z]+', lambda m: _date(date(2001, _MONTHS[m[0]][0], 1), 'LLL')
                  if m[0] in _MONTHS else m[0], label) if current_lang() != 'en' else label


def localize_months(rows: list[tuple[str, int]]) -> list[tuple[str, int]]:
    return [(month_label(label), n) for label, n in rows]


def weekday(value: date, short: bool = False) -> str:
    return upfirst(_date(value, 'ccc' if short else 'cccc'))


def num(value: float) -> str:
    """Thousands grouped the way the language does it: 1,234 / 1.234."""
    return format_decimal(value, format='#,##0', locale=current_lang())


def dec(value: float, digits: int | None = None, signed: bool = False) -> str:
    """4.5 / 4,5. ``digits`` fixes the decimals; without it trailing zeros go."""
    sign = '+' if signed else ''
    text = f'{value:{sign}g}' if digits is None else f'{value:{sign}.{digits}f}'
    return text.replace('.', get_decimal_symbol(current_lang()))


# --- JavaScript ---------------------------------------------------------

@functools.cache
def _js_messages(path: str) -> tuple[str, ...]:
    source = Path(path).read_text(encoding='utf-8')
    return tuple(dict.fromkeys(m.replace("\\'", "'") for m in _JS_STRING.findall(source)))


def js_strings(*files: str) -> dict[str, str]:
    """Translations of every ``t('…')`` in these scripts, for the page to hand to them."""
    return {m: gettext(m) for name in files
            for m in _js_messages(str(Path(current_app.static_folder) / 'js' / name))}


def init_app(app) -> None:
    app.config.setdefault('BABEL_DEFAULT_LOCALE', app.config['DEFAULT_LOCALE'])
    Babel(app, locale_selector=select_locale)
    app.jinja_env.globals.update(
        LANGUAGES=LANGUAGES, current_lang=current_lang, link_lang=link_lang,
        status_label=status_label, format_label=format_label, js_strings=js_strings,
    )
    app.jinja_env.filters.update(
        stampdate=stamp_date, shortmonth=short_month, longdate=long_date, weekday=weekday,
        month_name=month_name, month_label=month_label, localize_months=localize_months,
        num=num, dec=dec, upfirst=upfirst,
    )

    @app.after_request
    def _vary(response):
        if response.mimetype == 'text/html':
            response.vary.update(('Accept-Language', 'Cookie'))
        return response
