from datetime import datetime
from pathlib import Path

from dotenv import load_dotenv
from flask import Flask
from flask_babel import gettext
from werkzeug.middleware.proxy_fix import ProxyFix

from alexandria import i18n
from alexandria.blueprints import api, auth, books, main, share
from alexandria.bootstrap import refresh_library_metadata, run_startup_bootstrap
from alexandria.cli import register_cli
from alexandria.config import configure_app
from alexandria.extensions import csrf, db, limiter, login_manager, migrate
from alexandria.filters import register_template_filters
from alexandria.services import cover_backfill, editions


def create_app() -> Flask:
    load_dotenv()
    root = Path(__file__).resolve().parent.parent
    app = Flask(
        __name__,
        template_folder=str(root / 'templates'),
        static_folder=str(root / 'static'),
    )
    configure_app(app, root)
    # Behind a TLS proxy, absolute links (shared pages, preview images) must say https. Only the
    # scheme is trusted: host and client address stay as gunicorn sees them.
    app.wsgi_app = ProxyFix(app.wsgi_app, x_for=0, x_proto=1, x_host=0, x_port=0, x_prefix=0)
    db.init_app(app)
    login_manager.init_app(app)
    login_manager.login_view = 'auth.login'
    login_manager.login_message = i18n.N_('Please log in to access this page.')
    login_manager.localize_callback = gettext
    csrf.init_app(app)
    limiter.init_app(app)
    migrate.init_app(app, db)

    register_template_filters(app)
    i18n.init_app(app)

    @app.context_processor
    def inject_now():
        return {'now': datetime.now()}

    app.register_blueprint(main.bp)
    app.register_blueprint(auth.bp)
    app.register_blueprint(books.bp)
    app.register_blueprint(api.bp)
    app.register_blueprint(share.bp)

    @app.errorhandler(404)
    def not_found(e):
        from flask import render_template
        return render_template('404.html'), 404

    @app.errorhandler(500)
    def server_error(e):
        from flask import render_template
        return render_template('500.html'), 500

    @app.cli.command('refresh-metadata')
    def refresh_metadata_cmd():
        """Refresh library book metadata from the Google Books API."""
        refresh_library_metadata()

    register_cli(app)

    if app.config['STORE_COVERS_ON_STARTUP']:
        @app.before_request
        def _start_cover_backfill():
            cover_backfill.start_once(app)

    if app.config['FIND_EDITIONS']:
        @app.before_request
        def _start_edition_lookup():
            editions.start_once(app)

    with app.app_context():
        run_startup_bootstrap(root)

    return app
