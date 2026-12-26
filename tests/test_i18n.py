"""The interface in English, Spanish and Galician."""
import re
from datetime import UTC, datetime
from html import unescape
from io import BytesIO
from pathlib import Path

import pytest
from babel.messages.extract import extract_from_dir
from babel.messages.frontend import parse_mapping_cfg
from babel.messages.mofile import read_mo, write_mo
from babel.messages.pofile import read_po

from alexandria.constants import BookStatus
from alexandria.i18n import dec, js_strings, month_label, num, safe_next, stamp_date, status_label

ROOT = Path(__file__).resolve().parent.parent
KEYWORDS = {
    '_': None, 'gettext': None, 'ngettext': (1, 2), 'pgettext': ((1, 'c'), 2), 'N_': None, 't': None,
}


def catalog(lang, kind='po'):
    path = ROOT / 'alexandria' / 'translations' / lang / 'LC_MESSAGES' / f'messages.{kind}'
    with path.open('rb') as f:
        return read_po(f, locale=lang) if kind == 'po' else read_mo(f)


@pytest.fixture(scope='module')
def source_messages():
    with (ROOT / 'babel.cfg').open() as f:
        method_map, options = parse_mapping_cfg(f)
    return {
        (context, message)
        for folder in ('alexandria', 'templates', 'static/js')
        for _file, _line, message, _comments, context in extract_from_dir(
            ROOT / folder, [(p.removeprefix(f'{folder}/'), m) for p, m in method_map], options, KEYWORDS)
    }


@pytest.fixture
def library(make_book):
    now = datetime.now(UTC)
    ids = {
        s: make_book(title=f'Title {s}', status=s, page_count=1200, current_page=100, language='es',
                     categories='Fiction', personal_rating=4.5, average_rating=4.0, format='paper',
                     published_year='1999', date_finished=now if s == 'finished' else None)
        for s in BookStatus.ALL
    }
    make_book(title='Another one', status='finished', date_finished=now, page_count=90)
    return ids


# --- catalogs ---

@pytest.mark.parametrize('lang', ['es', 'gl'])
def test_every_string_is_translated(lang, source_messages):
    cat = catalog(lang)
    assert len(source_messages) > 400
    missing = []
    for context, message in source_messages:
        entry = cat.get(message[0] if isinstance(message, tuple) else message, context)
        strings = entry.string if entry and isinstance(entry.string, tuple) else [entry and entry.string]
        if not all(strings) or entry.fuzzy:
            missing.append(message)
    assert missing == [], 'run `make i18n` and translate these'


@pytest.mark.parametrize('lang', ['es', 'gl'])
def test_translations_keep_the_placeholders_and_are_safe_in_attributes(lang):
    names = re.compile(r'%\(\w+\)s')
    for entry in catalog(lang):
        if not entry.id:
            continue
        source = ' '.join(entry.id) if isinstance(entry.id, tuple) else entry.id
        for text in entry.string if isinstance(entry.string, tuple) else [entry.string]:
            assert set(names.findall(text)) == set(names.findall(source)), entry.id
            assert not set('"<>') & set(text), entry.id


@pytest.mark.parametrize('lang', ['es', 'gl'])
def test_compiled_catalog_is_up_to_date(lang):
    fresh = BytesIO()
    write_mo(fresh, catalog(lang))
    fresh.seek(0)
    compiled = {(m.context, str(m.id)): m.string for m in catalog(lang, 'mo') if m.id}
    assert compiled == {(m.context, str(m.id)): m.string for m in read_mo(fresh) if m.id}, 'run `make i18n`'


# --- which language ---

def lang_of(resp):
    return re.search(r'<html lang="(\w+)"', resp.get_data(as_text=True))[1]


@pytest.mark.parametrize(('header', 'lang'), [
    ('es-ES,es;q=0.9,en;q=0.8', 'es'), ('gl', 'gl'), ('fr,gl;q=0.5', 'gl'), ('fr', 'en'), ('', 'en'),
])
def test_follows_the_browser(client, header, lang):
    resp = client.get('/', headers={'Accept-Language': header})
    assert lang_of(resp) == lang
    assert {'Accept-Language', 'Cookie'} <= set(resp.vary)


def test_default_locale_is_the_fallback(app):
    app.config['DEFAULT_LOCALE'] = 'gl'
    assert lang_of(app.test_client().get('/', headers={'Accept-Language': 'fr'})) == 'gl'


def test_switcher_beats_the_browser_and_the_url_beats_both(client):
    resp = client.get('/language/gl?next=/stats?year=2026%26lang=es')
    assert resp.status_code == 302
    assert resp.location == '/stats?year=2026'
    es = {'Accept-Language': 'es'}
    assert lang_of(client.get('/', headers=es)) == 'gl'
    assert lang_of(client.get('/?lang=es', headers=es)) == 'es'
    assert lang_of(client.get('/?lang=xx', headers=es)) == 'gl'


def test_unknown_language_is_not_found(client):
    assert client.get('/language/fr').status_code == 404


def test_a_forged_cookie_is_ignored(client):
    client.set_cookie('lang', '../../etc')
    assert lang_of(client.get('/')) == 'en'


@pytest.mark.parametrize('target', [
    '//evil.com', '/\\evil.com', 'https://evil.com', '/\t/evil.com', '////evil.com', 'evil.com',
    'javascript:alert(1)', '', None,
])
def test_switcher_never_leaves_the_site(target):
    assert safe_next(target) == '/'


@pytest.mark.parametrize('url', [
    '/shelf/Lent%20to%20Ana', '/shelf/a%23b%3Fc%26d', '/?q=caf%C3%A9+%26+t%C3%A9&status=tbr',
])
def test_switcher_link_returns_to_the_same_page(client, url):
    link = re.search(r'href="(/language/gl[^"]*)"', client.get(url).get_data(as_text=True))[1]
    assert client.get(unescape(link)).location == url


def test_login_notice_is_translated(client):
    resp = client.get('/search', headers={'Accept-Language': 'es'}, follow_redirects=True)
    assert 'Inicia sesión para acceder a esta página.' in resp.get_data(as_text=True)


def test_header_marks_the_current_language(client):
    html = client.get('/calendar?lang=es').get_data(as_text=True)
    current = re.findall(r'<a [^>]*aria-current="true"[^>]*>', html)
    assert len(current) == 1
    assert 'lang="es"' in current[0]


# --- pages ---

PAGES = ['/', '/?status=finished', '/?q=nothing', '/stats', '/stats?year=1990', '/calendar', '/search', '/scan',
         '/shelf/none', '/nowhere']


@pytest.mark.parametrize(('lang', 'expected'), [
    ('es', ['En préstamo', 'Terminados', 'Leídos antes', '2 libros']),
    ('gl', ['En préstamo', 'Rematados', 'Lidos antes', '2 libros']),
])
def test_pages_render_translated(auth_client, library, lang, expected):
    home = auth_client.get(f'/?lang={lang}').get_data(as_text=True)
    for text in expected:
        assert text in home
    books = [f'/book/{i}{end}' for i in library.values() for end in ('', '/share')] + [f'/edit/{library["reading"]}']
    for url in PAGES + books:
        resp = auth_client.get(f'{url}{"&" if "?" in url else "?"}lang={lang}')
        html = resp.get_data(as_text=True)
        assert resp.status_code == (404 if url == '/nowhere' else 200), url
        assert lang_of(resp) == lang, url
        text = re.sub(r'<script.*?</script>|<[^>]+>', ' ', html, flags=re.S)
        for english in ('Finished', 'Started', 'Reading now', ' books', ' pages', ' days', 'Read before', 'December'):
            assert english not in text, (url, english)


def test_titles_are_escaped_inside_translations(client, make_book):
    book_id = make_book(title='<b>"Quoted"</b>', page_count=10)
    html = client.get(f'/book/{book_id}?lang=es').get_data(as_text=True)
    assert '<b>"Quoted"' not in html
    assert '&lt;b&gt;&#34;Quoted&#34;' in html


def test_flash_messages_are_translated(auth_client, library):
    auth_client.get('/language/es')
    resp = auth_client.post(f'/status/{library["tbr"]}', data={'status': 'paused'}, follow_redirects=True)
    assert 'Lectura en pausa.' in resp.get_data(as_text=True)


def test_scripts_get_their_strings(app, auth_client):
    html = auth_client.get('/scan?lang=gl').get_data(as_text=True)
    assert '<script type="application/json" id="i18n">' in html
    assert 'id="i18n"' not in auth_client.get('/scan?lang=en').get_data(as_text=True)
    with app.test_request_context('/?lang=es'):
        strings = js_strings('app.js', 'scan.js')
        assert strings['Undo'] == 'Deshacer'
        assert len(strings) > 50


# --- what must not depend on the visitor ---

def test_api_and_export_stay_in_english(client, library):
    es = {'Accept-Language': 'es'}
    for url in ('/api/reading-activity', '/export.json', '/export.csv'):
        assert client.get(url, headers=es).data == client.get(url).data


def test_preview_images_only_look_at_the_url(client, library):
    es = {'Accept-Language': 'es'}
    client.set_cookie('lang', 'gl')
    for url in ('/library.png', f'/book/{library["finished"]}/card.png'):
        plain = client.get(url, headers=es)
        assert plain.headers['ETag'] == client.get(f'{url}?lang=en').headers['ETag']
        spanish = client.get(f'{url}?lang=es')
        assert spanish.mimetype == 'image/png'
        assert spanish.headers['ETag'] != plain.headers['ETag']


def test_shared_links_carry_the_language(client, library):
    url = f'/book/{library["finished"]}/share'
    spanish = client.get(url, headers={'Accept-Language': 'es'}).get_data(as_text=True)
    assert re.search(r'card\.png\?[^"]*lang=es', spanish)
    assert 'lang=en' not in re.sub(r'/language/\S+', '', client.get(url).get_data(as_text=True))


# --- helpers ---

@pytest.mark.parametrize(('lang', 'expected'), [
    ('en', ('03 SEP 2026', '12,345', '4.5', '+1.0', 'Jan – Mar 2026', 'Finished')),
    ('es', ('03 SEPT 2026', '12.345', '4,5', '+1,0', 'ene – mar 2026', 'Terminados')),
])
def test_formats(app, lang, expected):
    with app.test_request_context(f'/?lang={lang}'):
        got = (stamp_date(datetime(2026, 9, 3)), num(12345), dec(4.5), dec(1, 1, True),
               month_label('Jan – Mar 2026'), status_label('finished', 2))
    assert got == expected
