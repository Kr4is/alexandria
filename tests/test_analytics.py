import pytest

from alexandria import create_app

SCRIPT = 'https://umami.example.com/script.js'
WEBSITE_ID = '11111111-2222-4333-8444-555555555555'


@pytest.fixture
def umami(app):
    app.config.update(UMAMI_SCRIPT_URL=SCRIPT, UMAMI_WEBSITE_ID=WEBSITE_ID, UMAMI_DOMAINS='books.example.com')


def test_no_tracking_by_default(client):
    assert 'data-website-id' not in client.get('/').text


@pytest.mark.parametrize('missing', ['UMAMI_SCRIPT_URL', 'UMAMI_WEBSITE_ID'])
def test_no_tracking_when_half_configured(app, client, umami, missing):
    app.config[missing] = ''
    assert 'data-website-id' not in client.get('/').text


@pytest.mark.parametrize('path', ['/', '/stats', '/calendar', '/login'])
def test_visitors_are_counted_once_per_page(client, umami, path):
    html = client.get(path).text
    tag = f'<script defer src="{SCRIPT}" data-website-id="{WEBSITE_ID}" data-domains="books.example.com"></script>'
    assert html.count(tag) == 1


def test_book_pages_are_counted(client, umami, make_book):
    book_id = make_book()
    assert 'data-website-id' in client.get(f'/book/{book_id}').text


def test_domains_are_optional(app, client, umami):
    app.config['UMAMI_DOMAINS'] = ''
    html = client.get('/').text
    assert 'data-website-id' in html
    assert 'data-domains' not in html


def test_librarian_is_not_counted(auth_client, umami):
    html = auth_client.get('/').text
    assert '/logout' in html
    assert 'data-website-id' not in html


def test_settings_come_from_the_environment(app, monkeypatch):
    monkeypatch.setenv('UMAMI_SCRIPT_URL', f' {SCRIPT} ')
    monkeypatch.setenv('UMAMI_WEBSITE_ID', WEBSITE_ID)
    monkeypatch.setenv('UMAMI_DOMAINS', 'books.example.com')
    config = create_app().config
    assert config['UMAMI_SCRIPT_URL'] == SCRIPT
    assert config['UMAMI_WEBSITE_ID'] == WEBSITE_ID
    assert config['UMAMI_DOMAINS'] == 'books.example.com'
