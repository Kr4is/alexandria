"""Each book shown in the language of the page, with the edition that was read as the fallback."""
import io
from datetime import UTC, datetime, timedelta

import pytest
import sqlalchemy as sa
from flask_migrate import downgrade, upgrade
from PIL import Image

from alexandria import create_app
from alexandria.extensions import db
from alexandria.integrations import open_library
from alexandria.integrations.google_books import SearchOutcome
from alexandria.integrations.open_library import LookupFailed
from alexandria.models import Book, BookEdition
from alexandria.services import books as book_service
from alexandria.services import cover_store, editions, share_card
from alexandria.services.edition_picker import Pick, has_title, pick_edition, title_key


def ed(title, lang='spa', subtitle=None, isbn=None, cover=None, langs=None, **kw):
    return {'title': title, 'subtitle': subtitle, 'isbn_13': [isbn] if isbn else [],
            'covers': [cover] if cover else [],
            'languages': [{'key': f'/languages/{x}'} for x in (langs or [lang])], **kw}


def image(color='teal'):
    buf = io.BytesIO()
    Image.new('RGB', (300, 450), color).save(buf, 'PNG')
    return buf.getvalue()


# --- the picker, on what Open Library really returns ---

SAPIENS = [
    ed('Sapiens', 'eng', 'A Brief History of Humankind'),
    ed('Sapiens. una Historia Gráfica', subtitle='Los Amos de la Historia / Sapiens', isbn='9788419951182'),
    ed('Sapiens. una Historia Gráfica. Vol. 2', subtitle='Los Pilares de la Civilización', cover=5),
    ed('Sapiens, Una historia gráfica', subtitle='El nacimiento de la humanidad', cover=6),
    ed('De animales a dioses', subtitle='Breve historia de la humanidad'),
    ed('Sapiens', subtitle='De animales a dioses', isbn='9788499926223', cover=7387235),
]


def test_picker_never_takes_the_graphic_novel():
    pick = pick_edition(SAPIENS, 'es', 'Sapiens: A Brief History of Humankind')
    assert pick == Pick('Sapiens', '9788499926223', [7387235])


def test_picker_skips_bilingual_and_annotated_titles_and_fixes_the_spelling():
    found = pick_edition([
        ed('Hábitos atómicos. Edición Especial / Atomic Habits'), ed('HABITOS ATOMICOS'),
        ed('Hábitos atómicos (Atomic Habits)'), ed('Hábitos atómicos'),
        ed('Proyecto Hail Mary [Paperback] Weir, Andy'),
    ], 'es', 'Atomic Habits')
    assert found.title == 'Hábitos atómicos'


def test_picker_ignores_records_tagged_with_two_languages():
    both = ed('Patria (Edición de la Serie de TV) / Homeland', langs=['eng', 'spa'])
    assert pick_edition([both], 'en', 'Patria') is None
    assert pick_edition([both, ed('Homeland', 'eng')], 'en', 'Patria').title == 'Homeland'


def test_picker_gives_up_on_a_tie():
    tie = [ed('El limpiador de código'), ed('Código Limpio')]
    assert pick_edition(tie, 'es', 'Clean Code') is None
    assert pick_edition([], 'gl', 'Clean Code') is None


def test_picker_puts_back_the_article_catalogues_drop():
    prince = [ed('Prince', 'eng')] * 50 + [ed('The Prince', 'eng')] * 3
    assert pick_edition(prince, 'en', 'El príncipe').title == 'The Prince'
    assert pick_edition([ed('NOMBRE DEL VIENTO, EL'), ed('El nombre del viento')], 'es', 'x').title \
        == 'El nombre del viento'


@pytest.mark.parametrize(('read', 'translated'), [
    ("The Hitchhiker's Guide to the Galaxy", 'Guía del autoestopista galáctico'),
    ('Lessons in Chemistry', 'Lecciones de química'),
    ('The Illustrated Man', 'El hombre ilustrado'),
    ('The English Patient', 'El paciente inglés'),
])
def test_picker_keeps_titles_that_only_look_derivative(read, translated):
    assert pick_edition([ed(translated)], 'es', read).title == translated


def test_picker_leaves_reprint_mills_for_last():
    pick = pick_edition([
        ed('Don Quijote', isbn='1', cover=1, publishers=['Franklin Classics'], publish_date='2018'),
        ed('Don Quijote', isbn='2', cover=2, publishers=['Alfaguara'], publish_date='2004'),
    ], 'es', 'Don Quixote')
    assert (pick.isbn, pick.covers) == ('2', [2, 1])


def test_picker_prefers_the_volume_to_the_series():
    towers = [ed('Señor de los anillos', subtitle='Las dos torres')] * 2 + [
        ed('El Señor de los Anillos', subtitle='II: Las dos torres'), ed('Las dos torres'), ed('Las dos torres')]
    assert pick_edition(towers, 'es', 'The Two Towers').title == 'Las dos torres'


def test_without_an_isbn_a_volume_does_not_match_its_series():
    other = [ed('Mistborn', 'eng', 'The Well of Ascension')]
    assert has_title(other, 'Mistborn: The Final Empire')
    assert not has_title(other, 'Mistborn: The Final Empire', strict=True)
    trilogy = [ed('The Lord of the Rings', 'eng')] * 9 + [ed('The Lord of the Rings', 'eng', 'The Two Towers')]
    assert not has_title(trilogy, 'The Lord of the Rings: The Two Towers', strict=True)
    assert has_title([ed('Mistborn', 'eng', 'The Final Empire')], 'Mistborn: The Final Empire', strict=True)


def test_bilingual_titles_only_break_ties():
    messiah = [ed('El messies de Dune'), ed('El mesías de Dune'), ed('Mesías de Dune / Dune Messiah')]
    assert pick_edition(messiah, 'es', 'Dune Messiah').title == 'El mesías de Dune'
    assert pick_edition(messiah[2:], 'es', 'Dune Messiah') is None


def test_an_isbn_filed_under_another_work_is_noticed():
    assert not has_title([ed('El laberinto de los espíritus')], 'La sombra del viento')
    assert has_title(SAPIENS, 'Sapiens: A Brief History of Humankind')
    assert title_key('El Príncipe') == title_key('Principe, El') == 'principe'


# --- looking up ---

@pytest.fixture
def library(monkeypatch):
    """A fake Open Library: ``works`` maps work key -> editions; ``isbn`` and ``docs`` lead to them."""
    state = {'isbn': '/works/A', 'docs': [], 'works': {'/works/A': [
        ed('Atomic Habits', 'eng'), ed('Hábitos atómicos', isbn='9788418118036', cover=9)]}, 'asked': []}

    def works(isbn):
        state['asked'].append(isbn)
        return state['isbn']

    monkeypatch.setattr(open_library, 'work_for_isbn', works)
    monkeypatch.setattr(open_library, 'search_works', lambda title, author='', **kw: state['docs'])
    monkeypatch.setattr(open_library, 'work_editions', lambda key: state['works'][key])
    monkeypatch.setattr(editions, 'fetch_valid', lambda url, **kw: image())
    monkeypatch.setattr(editions, 'search_books', lambda q: SearchOutcome([{
        'title': 'Hábitos atómicos', 'language': 'es', 'description': 'Pequeños cambios.'}]))
    monkeypatch.setattr(editions, 'PAUSE_SECONDS', 0)
    return state


def habits(make_book, **kw):
    return make_book(**{'title': 'Atomic Habits', 'authors': 'James Clear', 'language': 'en',
                        'isbn': '9780735211292', 'page_count': 320, 'description': 'Tiny changes.', **kw})


def rows(book_id):
    return {e.lang: e for e in BookEdition.query.filter_by(book_id=book_id)}


def test_lookup_stores_what_it_finds_and_what_it_does_not(app, make_book, library):
    book_id = habits(make_book)
    with app.app_context():
        assert editions.look_up_all() == {'found': 1, 'failed': 0}
        found = rows(book_id)
        assert set(found) == {'es', 'gl'}  # never the language it was read in
        assert (found['es'].title, found['es'].isbn) == ('Hábitos atómicos', '9788418118036')
        assert found['es'].description == 'Pequeños cambios.'
        assert found['gl'].title is None
        assert cover_store.path_for(book_id, 'es').is_file()
        assert not cover_store.path_for(book_id).exists()

        library['asked'].clear()
        editions.look_up_all()  # nothing pending: nobody is asked again
        assert library['asked'] == []


def test_not_found_is_retried_after_a_while(app, make_book, library):
    book_id = habits(make_book)
    with app.app_context():
        editions.look_up_all()
        book = db.session.get(Book, book_id)
        assert editions.due_languages(book) == []
        rows(book_id)['gl'].checked_at = datetime.now(UTC) - timedelta(days=100)
        db.session.commit()
        assert editions.due_languages(book) == ['gl']


def test_a_network_failure_leaves_the_book_pending(app, make_book, library, monkeypatch):
    book_id = habits(make_book)

    def down(isbn):
        raise LookupFailed('timeout')

    monkeypatch.setattr(open_library, 'work_for_isbn', down)
    with app.app_context():
        assert editions.look_up_all() == {'found': 0, 'failed': 1}
        assert rows(book_id) == {}


def test_wrong_work_falls_back_to_a_title_search_with_the_same_author(app, make_book, library):
    library['works'] = {'/works/A': [ed('Otro libro')],
                        '/works/B': [ed('Atomic Habits', 'eng'), ed('Impostor')],
                        '/works/C': [ed('Atomic Habits', 'eng'), ed('Hábitos atómicos')]}
    library['docs'] = [{'key': '/works/B', 'author_name': ['Someone Else']},
                       {'key': '/works/C', 'author_name': ['James Clear']}]
    book_id = habits(make_book)
    with app.app_context():
        picks = editions.find_editions(db.session.get(Book, book_id), ['es', 'gl'])
        assert picks['es'].title == 'Hábitos atómicos'


def test_language_is_worked_out_when_the_book_has_none(app, make_book, library):
    book_id = habits(make_book, language=None)
    with app.app_context():
        picks = editions.find_editions(db.session.get(Book, book_id), ['en', 'es', 'gl'])
        assert picks['en'] is None and picks['es'].title == 'Hábitos atómicos'


@pytest.mark.parametrize('reused', [False, True])
def test_a_book_deleted_during_the_lookup_leaves_nothing_behind(app, make_book, library, monkeypatch, reused):
    book_id = habits(make_book)

    def undone_meanwhile(url, **kw):
        with db.engine.begin() as other:
            other.execute(sa.text('DELETE FROM book'))
            if reused:
                other.execute(sa.text("INSERT INTO book (id, title) VALUES (:id, 'Another book')"), {'id': book_id})
        return image()

    monkeypatch.setattr(editions, 'fetch_valid', undone_meanwhile)
    with app.app_context():
        picks = {'es': Pick('Hábitos atómicos', None, [9])}
        assert editions.save_picks(db.session.get(Book, book_id), picks) == 0
        assert BookEdition.query.count() == 0


def test_a_later_check_never_loses_what_was_found(app, make_book, library, monkeypatch):
    book_id = habits(make_book)
    with app.app_context():
        editions.look_up_all()
        monkeypatch.setattr(editions, 'fetch_valid', lambda url, **kw: None)
        monkeypatch.setattr(editions, 'search_books', lambda q: SearchOutcome([], 'quota'))
        found = library['works']['/works/A']
        for answer in (found, []):  # providers down, then no match at all
            library['works']['/works/A'] = answer
            editions.look_up(db.session.get(Book, book_id), refresh=True)
            row = rows(book_id)['es']
            assert (row.title, row.description) == ('Hábitos atómicos', 'Pequeños cambios.')
            assert row.thumbnail and cover_store.path_for(book_id, 'es').is_file()


def test_a_failure_half_way_keeps_what_was_found(app, make_book, library, monkeypatch):
    book_id = habits(make_book)

    def down(*a, **kw):
        raise LookupFailed('timeout')

    monkeypatch.setattr(open_library, 'search_works', down)
    with app.app_context():
        editions.look_up_all()
        assert set(rows(book_id)) == {'es'}  # Galician stays pending


def test_command_only_saves_with_apply(app, make_book, library):
    book_id = habits(make_book)
    runner = app.test_cli_runner()
    out = runner.invoke(args=['editions', 'find']).output
    assert 'es -> Hábitos atómicos' in out and 'Dry run' in out
    with app.app_context():
        assert rows(book_id) == {}
    runner.invoke(args=['editions', 'find', '--apply'])
    with app.app_context():
        assert rows(book_id)['es'].title == 'Hábitos atómicos'


# --- what each visitor sees ---

@pytest.fixture
def translated(app, make_book):
    book_id = habits(make_book, status='finished', date_finished=datetime.now(UTC), shelves='Favourites')
    with app.app_context():
        db.session.add_all([
            BookEdition(book_id=book_id, lang='es', title='Hábitos atómicos', description='Pequeños cambios.'),
            BookEdition(book_id=book_id, lang='gl'),
        ])
        db.session.commit()
        cover_store.save(book_id, image('teal'))
        cover_store.save(book_id, image('red'), 'es')
    return book_id


@pytest.mark.parametrize('path', [
    '/', '/?q=atomic', '/book/{id}', '/book/{id}/share', '/stats', '/calendar', '/shelf/Favourites'])
def test_pages_show_the_edition_of_their_language(client, translated, path):
    url = path.format(id=translated)
    sep = '&' if '?' in url else '?'
    spanish = client.get(f'{url}{sep}lang=es').get_data(as_text=True)
    assert 'Hábitos atómicos' in spanish
    for lang in ('en', 'gl'):  # the one that was read; in Galician because there is no edition
        page = client.get(f'{url}{sep}lang={lang}').get_data(as_text=True)
        assert 'Atomic Habits' in page and 'Hábitos atómicos' not in page


def test_book_page_shows_cover_blurb_and_which_copy_was_read(client, translated):
    page = client.get(f'/book/{translated}?lang=es').get_data(as_text=True)
    assert f'/cover/{translated}/es?v=' in page
    assert 'Pequeños cambios.' in page and 'Tiny changes.' not in page
    assert 'Mi ejemplar: Atomic Habits' in page
    page = client.get(f'/book/{translated}?lang=en').get_data(as_text=True)
    assert f'/cover/{translated}?v=' in page and 'My copy' not in page


def test_an_edition_without_cover_or_blurb_keeps_those_of_the_copy_read(app, client, translated):
    with app.app_context():
        cover_store.delete(translated, 'es')
        rows(translated)['es'].description = None
        db.session.commit()
    page = client.get(f'/book/{translated}?lang=es').get_data(as_text=True)
    assert f'/cover/{translated}?v=' in page and 'Tiny changes.' in page


def test_cover_route_only_knows_the_languages_of_the_site(client, translated):
    assert client.get(f'/cover/{translated}/es').status_code == 200
    assert client.get(f'/cover/{translated}/gl').status_code == 404
    assert client.get(f'/cover/{translated}/xx').status_code == 404


def test_api_and_exports_stay_about_the_copy_read(client, translated):
    client.set_cookie('lang', 'es')
    assert client.get(f'/api/books/{translated}?lang=es').get_json()['title'] == 'Atomic Habits'
    exported = client.get('/export.json?lang=es').get_json()[0]
    assert (exported['title'], exported['description']) == ('Atomic Habits', 'Tiny changes.')
    assert 'editions' not in exported


def test_showing_an_edition_never_changes_the_book(app, client, translated):
    client.get(f'/book/{translated}?lang=es')
    with app.app_context():
        assert db.session.get(Book, translated).title == 'Atomic Habits'


def test_search_finds_either_title_and_sorting_uses_the_one_shown(app, make_book, translated):
    make_book(title='Bravo', language='es')
    for query in ('Atomic', 'Hábitos'):
        with app.test_request_context('/?lang=en'):
            assert [b.id for b in book_service.filter_books(q=query).items] == [translated]

    def order(lang):
        with app.test_request_context(f'/?lang={lang}'):
            return [b.display_title for b in book_service.filter_books(sort='title_asc').items]

    assert order('en') == ['Atomic Habits', 'Bravo']
    assert order('es') == ['Bravo', 'Hábitos atómicos']


def test_share_card_is_drawn_in_its_language(app, client, translated):
    def corner(lang):
        with app.test_request_context(f'/?lang={lang}'):
            book = db.session.get(Book, translated)
            return share_card.fetch_cover(book).getpixel((5, 5)), share_card.library_metrics()['covers']

    (red, *_), stored = corner('es')
    assert red > 200 and stored == [(translated, 'es')]
    (red, *_), stored = corner('en')
    assert red < 50 and stored == [(translated, None)]
    tags = {client.get(f'/book/{translated}/card.png?lang={x}').headers['ETag'] for x in ('es', 'en')}
    assert len(tags) == 2


def test_deleting_a_book_removes_its_editions_and_covers(app, translated):
    with app.app_context():
        book_service.delete_book(db.session.get(Book, translated))
        assert BookEdition.query.count() == 0
        assert not list(cover_store.covers_dir().glob('*.jpg'))


# --- corrected by hand ---

def post_edit(client, book_id, **fields):
    return client.post(f'/edit/{book_id}?lang=en', data={'status': 'finished', **fields}, follow_redirects=True)


def test_edit_form_offers_the_other_languages(auth_client, translated):
    page = auth_client.get(f'/edit/{translated}?lang=en').get_data(as_text=True)
    assert 'edition_title_es' in page and 'edition_title_gl' in page and 'edition_title_en' not in page


def test_a_title_typed_by_hand_is_never_overwritten(app, auth_client, translated, library):
    post_edit(auth_client, translated, edition_title_gl='Hábitos atómicos (gl)', edition_isbn_gl='',
              edition_title_es='Hábitos atómicos', edition_isbn_es='')
    with app.app_context():
        found = rows(translated)
        assert found['gl'].title == 'Hábitos atómicos (gl)' and found['gl'].manual
        assert not found['es'].manual  # posted unchanged: not an edit
        assert editions.due_languages(db.session.get(Book, translated), refresh=True) == ['es']


def test_an_isbn_alone_brings_title_and_cover(app, auth_client, translated, monkeypatch):
    monkeypatch.setattr(editions, 'lookup_by_isbn', lambda isbn: (isbn, {
        'title': 'O infinito nun xunco', 'thumbnail': 'https://x/y.jpg', 'description': 'Libros.'}))
    monkeypatch.setattr(editions, 'fetch_valid', lambda url, **kw: image())
    post_edit(auth_client, translated, edition_title_gl='', edition_isbn_gl='978-84-9121-843-2')
    with app.app_context():
        edition = rows(translated)['gl']
        assert (edition.title, edition.isbn) == ('O infinito nun xunco', '9788491218432')
        assert cover_store.path_for(translated, 'gl').is_file()


def test_clearing_the_title_goes_back_to_the_copy_read(app, auth_client, translated):
    post_edit(auth_client, translated, edition_title_es='', edition_isbn_es='')
    with app.app_context():
        assert rows(translated)['es'].title is None and rows(translated)['es'].manual
    assert 'Atomic Habits' in auth_client.get(f'/book/{translated}?lang=es').get_data(as_text=True)


def test_a_bad_isbn_is_reported_and_changes_nothing(app, auth_client, translated):
    page = post_edit(auth_client, translated, edition_title_es='Otro', edition_isbn_es='123').get_data(as_text=True)
    assert 'That ISBN is not valid: 123' in page
    with app.app_context():
        assert rows(translated)['es'].title == 'Hábitos atómicos'


# --- background and migration ---

def test_nothing_starts_unless_enabled(app, monkeypatch):
    monkeypatch.setattr(editions, '_in_background', lambda *a: pytest.fail('should not start'))
    with app.app_context():
        editions.look_up_soon(1)


def test_library_lookup_starts_once(app, monkeypatch):
    started = []
    monkeypatch.setattr(editions, '_in_background', lambda app, work, *a: started.append(work))
    assert editions.start_once(app) and not editions.start_once(app)
    assert started == [editions.look_up_all]


@pytest.mark.parametrize('created_at_startup', [True, False])
def test_migration_works_with_and_without_the_table(app, created_at_startup):
    with app.app_context():
        upgrade()
        downgrade(revision='d4e5f6a7b8c9')
        assert not sa.inspect(db.engine).has_table('book_edition')
    if created_at_startup:  # what the container does: create_app() runs create_all() before the upgrade
        app = create_app()
    with app.app_context():
        upgrade()
        columns = {c['name'] for c in sa.inspect(db.engine).get_columns('book_edition')}
        assert columns == {c.name for c in BookEdition.__table__.columns}
