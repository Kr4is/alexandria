"""Choose the edition that stands for a work in a language, out of what Open Library lists.

Its records are noisy: bilingual titles, wrong language tags, graphic novels and study guides filed
under the original work, even ISBNs attached to another book. A wrong book on the page is worse than
the edition that was read, so anything doubtful returns None.
"""
import re
import unicodedata
from collections import Counter
from dataclasses import dataclass

OL_LANGUAGES = {'en': 'eng', 'es': 'spa', 'gl': 'glg'}
_ARTICLES = {
    'en': ('the', 'a', 'an'),
    'es': ('el', 'la', 'los', 'las', 'un', 'una'),
    'gl': ('o', 'a', 'os', 'as', 'un', 'unha'),
}
_ALL_ARTICLES = tuple(dict.fromkeys(a for group in _ARTICLES.values() for a in group))

# All matched against accent-free lowercase text.
# Another book altogether, wherever the words appear.
_DERIVATIVE = re.compile(
    r'\b(graphic (novel|history|edition|adaptation)|(novela|historia|adaptacion|edicion) grafica|comics?|manga|'
    r'adaptation|adaptacion|adapted|adaptado|abridged|abreviad[ao]|resumen|resumo|summary|study guide|'
    r'guia de (lectura|estudio)|workbook|volumes?|vol|tomo|box(ed)? set|estuche|slipcased|little hands)\b'
)
# Special editions, unless the book itself is called something like this ("The Illustrated Man").
_SPECIAL = re.compile(
    r'\b(illustrated|ilustrad[ao]|illustrada|annotated|anotad[ao]|edition|edicion|version|translated)\b')
# Only telling in a subtitle: "Lecciones de química" is a novel, "Steve Jobs: lecciones de liderazgo" is not his life.
_DERIVATIVE_SUBTITLE = re.compile(
    r'\b(lecciones|lessons from|companion|analysis|analisis|guide to|cuaderno|journal|calendar|part|parte|'
    r'selections?|seleccion|excerpts?)\b')
# Print on demand and facsimile mills: their covers are generic, so they go last.
_SELF_PUBLISHED = re.compile(
    r'independently published|createspace|lulu|blurb|kindle|amazon|scholar select|franklin classics|wentworth|'
    r'palala|sagwan|arkose|nabu press|forgotten books|kessinger|bibliobazaar|bibliolife|creative media partners',
    re.I)


@dataclass
class Pick:
    title: str
    isbn: str | None
    covers: list[int]  # Open Library cover ids, best first


def _fold(text: str) -> str:
    text = unicodedata.normalize('NFKD', text or '').casefold()
    return ''.join(c for c in text if not unicodedata.combining(c))


def _main_title(title: str) -> str:
    """Without subtitle, brackets or trailing stop; 'Príncipe, El' the right way round."""
    title = re.sub(r'\s+', ' ', unicodedata.normalize('NFC', title or '')).strip()
    title = re.sub(r'\s*[(\[][^)\]]*[)\]]', '', title)
    title = re.split(r'\s*[:—]\s*|\s+[-–/]\s+', title, maxsplit=1)[0].strip(' .,;')
    match = re.fullmatch(r'(.+), (\w+)', title)
    if match and _fold(match[2]) in _ALL_ARTICLES:
        article = match[2] if match[1].isupper() else match[2].capitalize()
        title = f'{article} {match[1]}'
    return title


def title_key(title: str) -> str:
    """What makes two titles the same: no accents, case, punctuation, subtitle or leading article."""
    words = re.sub(r'[^\w]+', ' ', _fold(_main_title(title))).split()
    if len(words) > 1 and words[0] in _ALL_ARTICLES:
        words = words[1:]
    return ' '.join(words)


def edition_languages(edition: dict) -> list[str]:
    return [(entry.get('key') or '')[-3:] for entry in edition.get('languages') or []]


def _isbn(edition: dict) -> str | None:
    for field in ('isbn_13', 'isbn_10'):
        if edition.get(field):
            return edition[field][0]
    return None


def _year(edition: dict) -> int:
    match = re.search(r'\b(1[5-9]|20)\d\d\b', edition.get('publish_date') or '')
    return int(match[0]) if match else 0


def _is_clean(edition: dict, read_title: str) -> bool:
    title, subtitle = edition.get('title') or '', edition.get('subtitle') or ''
    if re.search(r'[(\[/|]', title) or not title_key(title):
        return False
    text = _fold(f'{title} {subtitle}')
    if _DERIVATIVE.search(text) or _DERIVATIVE_SUBTITLE.search(_fold(subtitle)):
        return False
    return bool(_SPECIAL.search(_fold(read_title))) or not _SPECIAL.search(text)


def is_derivative(title: str) -> bool:
    return bool(_DERIVATIVE.search(_fold(title)))


def _full_key(title: str) -> str:
    """Like ``title_key`` but with the subtitle: 'the lord of the rings the two towers'."""
    return title_key(re.sub(r'\s*[:—/]\s*|\s+[-–]\s+', ' ', re.sub(r'[(\[].*', '', title)))


def has_title(editions: list[dict], title: str, strict: bool = False) -> bool:
    """Whether the work really is the book called ``title``: ISBNs are sometimes filed elsewhere.

    ``strict`` compares subtitles too. Without an ISBN, "Mistborn: The Final Empire" must not match
    another volume that is also filed as "Mistborn".
    """
    wanted = title_key(title)
    if strict and _full_key(title) != wanted:
        alike = [e for e in editions if title_key(e.get('title') or '') == wanted]
        full = sum(_full_key(f"{e['title']} {e.get('subtitle') or ''}") == _full_key(title) for e in alike)
        # one stray volume filed under the whole trilogy does not make it that volume
        return full > 0 and full >= len(alike) * 0.2
    return bool(wanted) and any(title_key(e.get('title') or '') == wanted for e in editions)


def language_of(editions: list[dict], title: str) -> str | None:
    """The language in which the work goes by ``title``, for books catalogued without one."""
    wanted, counts = title_key(title), Counter()
    for edition in editions:
        languages = edition_languages(edition)
        if len(languages) == 1 and title_key(edition.get('title') or '') == wanted:
            counts[languages[0]] += 1
    if not counts:
        return None
    code = counts.most_common(1)[0][0]
    return next((lang for lang, ol in OL_LANGUAGES.items() if ol == code), code)


def _best_spelling(editions: list[dict], lang: str) -> str:
    """The best written of the titles in a group: with its article, its accents and in sentence case."""
    counts = Counter(_main_title(e['title']) for e in editions)

    def with_article(title):
        return _fold(title).split()[0] in _ARTICLES[lang]

    # Catalogues drop leading articles ("Stranger"): put them back if enough editions carry one.
    articled = sum(n for title, n in counts.items() if with_article(title))
    wants_article = articled >= max(1 if len(editions) <= 4 else 2, len(editions) * 0.03)

    def score(title):
        shouting = title.isupper() or bool(re.search(r'[a-zà-ÿ][A-ZÀ-Þ]', title))
        accents = sum(1 for c in unicodedata.normalize('NFD', title) if unicodedata.combining(c))
        return (with_article(title) == wants_article, not shouting, accents, counts[title])

    best = max(counts, key=score)
    return best.capitalize() if best.isupper() else best


def _split_series(groups: dict[str, list[dict]], read_key: str) -> None:
    """Move "El señor de los anillos: Las dos torres" to "Las dos torres" when that title exists.

    Otherwise the name of the series could win over the name of the volume.
    """
    for key in [k for k in groups if k != read_key]:
        for edition in list(groups[key]):
            subtitle = _fold(edition.get('subtitle') or '')
            words = f" {' '.join(re.sub(r'[^a-z0-9]+', ' ', subtitle).split())}"
            volume = next((k for k in groups if k != key and words.endswith(f' {k}')), None)
            if volume and groups[volume]:
                groups[key].remove(edition)
                groups[volume].append({**edition, 'title': groups[volume][0]['title'], 'subtitle': None})
    for key in [k for k in groups if not groups[k]]:
        del groups[key]


def pick_edition(editions: list[dict], lang: str, read_title: str) -> Pick | None:
    """The usual edition of the work in ``lang``, or None if there is none or it is not clear."""
    code = OL_LANGUAGES[lang]
    read_key = title_key(read_title)
    groups: dict[str, list[dict]] = {}
    votes: Counter = Counter()
    in_language = [e for e in editions if edition_languages(e) == [code]]
    for edition in in_language:
        if _is_clean(edition, read_title):
            groups.setdefault(title_key(edition['title']), []).append(edition)
    if not groups:
        return None
    _split_series(groups, read_key)
    votes.update({key: len(group) for key, group in groups.items()})
    for edition in in_language:  # "Mesías de Dune / Dune Messiah" backs a clean title, never starts one
        key = title_key(edition.get('title') or '')
        if '/' in (edition.get('title') or '') and key in groups:
            votes[key] += 1

    ranked = [key for key, _ in votes.most_common()]
    if len(ranked) > 1 and votes[ranked[0]] == votes[ranked[1]]:
        # A tie: only the title it was read under can settle it ("Sapiens", "Steve Jobs").
        key = read_key
        if votes[key] != votes[ranked[0]]:
            return None
    else:
        key = ranked[0]
    group = groups[key]

    def rank(edition):
        publishers = ' '.join(edition.get('publishers') or [])
        return (not _SELF_PUBLISHED.search(publishers), bool(edition.get('covers')),
                bool(_isbn(edition)), _year(edition))

    group.sort(key=rank, reverse=True)
    covers = [c for e in group for c in (e.get('covers') or [])[:1] if isinstance(c, int) and c > 0]
    return Pick(_best_spelling(group, lang), _isbn(group[0]), list(dict.fromkeys(covers)))
