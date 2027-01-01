"""Translate ThePornDB scene payloads into Plex provider Metadata objects."""
import logging
import re
import unicodedata

from .config import config
from . import tpdb

log = logging.getLogger(__name__)

# Plex metadata type ids
TYPE_MOVIE = 1

# An id is letters, numbers, dashes and underscores (tpdb.ID_RE). Anything
# else in the brackets is not an id, and the name is searched as a name.
ID_REGEXES = [
    re.compile(r'\[(?:theporndbid|TPDBID)=(?P<id>[A-Za-z0-9_-]{1,200})\]', re.IGNORECASE),
    re.compile(r'^https?://(?:api\.)?theporndb\.net/(?:scenes|movies|jav)/(?P<id>[A-Za-z0-9_-]{1,200})(?=[/?#]|$)', re.IGNORECASE),
]

_RATING_KEY_SAFE = re.compile(r'[^A-Za-z0-9_-]')

# Only tokens no real title would contain. Ordinary words that happen to
# break a query - 'Hi', 'Full' - are deliberately absent; the retry in
# tpdb.search_scenes handles those without mangling legitimate titles.
RELEASE_JUNK_RE = re.compile(
    r'\b('
    r'\d{3,4}[pi]|\d{3,4}hd|4k|uhd|hdr'                          # resolution
    r'|x26[45]|h\.?26[45]|hevc|avc|xvid|divx|vp9'                # codec
    r'|web-?dl|web-?rip|bd-?rip|dvd-?rip|hd-?tv|blu-?ray|hdrip'  # source
    r'|mp4|mkv|avi|wmv|m4v|mov|flv'                              # container
    r'|aac|ac3|dts|mp3'                                          # audio
    r')\b', re.IGNORECASE)


def strip_release_junk(text):
    '''Drop release tokens that would otherwise be read as part of a title.'''
    if not config.strip_release_junk or not text:
        return text
    cleaned = ' '.join(RELEASE_JUNK_RE.sub(' ', text).split())
    # never hand back an empty query just because the name was all junk
    return cleaned or text


# A JAV release's code: label, dash, number (MEKO-422, 300MIUM-1100).
JAV_CODE_RE = re.compile(r'(?<![A-Za-z0-9])(\d{0,3}[A-Za-z]{2,6})[-_](\d{2,5})(?![0-9pP])')
JAV_ID_RE = re.compile(r'^(\d*[a-z]+)-(\d+)(-\d+)?$')
NOT_JAV_LABELS = {'part', 'pt', 'vol', 'volume', 'scene', 'ep', 'episode', 'season', 'cd', 'disc',
                  'dvd', 'web', 'mp', 'xxx', 'no', 'top', 'age', 'covid'}


def jav_code(text):
    """The first release code in a name, as (label, number), or None. What
    surrounds it (-C, -U, -AI, a translated title) is not part of it."""
    for m in JAV_CODE_RE.finditer(text_of(text)):
        if m.group(1).lower() not in NOT_JAV_LABELS:
            return m.group(1).lower(), int(m.group(2))
    return None


def jav_rows(rows, code):
    """The rows that are the release with this code, the plain id first.
    A search for a code also returns every near one, ranked as if it fit."""
    out = []
    for row in rows:
        m = JAV_ID_RE.match(text_of(row.get('external_id')).lower()) if isinstance(row, dict) else None
        if m and (m.group(1), int(m.group(2))) == code:
            out.append((bool(m.group(3)), row))
    return [row for _, row in sorted(out, key=lambda x: x[0])]


def text_of(value):
    """Coerce an upstream or hint value to a string.

    Nothing guarantees the type of a TPDB field or of a Plex hint - both
    have arrived as ints. `value or ''` only guards None, so a numeric
    field reached a slice or a regex and raised, and because mapping runs
    inside a comprehension over every search result, one bad record threw
    away the whole response instead of one candidate.
    """
    if isinstance(value, str):
        return value
    if value is None:
        return ''
    return '%s' % value


def date_of(scene):
    """A scene's date as a string, or '' - see text_of."""
    value = scene.get('date') if hasattr(scene, 'get') else None
    return value if isinstance(value, str) else ''


def safe_rating_key(value):
    """Plex allows only ASCII letters, numbers, dashes and underscores.

    str(value or '') destroyed a legitimate id of 0 and turned a missing
    id into '', which produced guid '...://movie/' and key
    '/library/metadata/' - a malformed item Plex either rejects or binds
    to a key that can never be fetched.
    """
    if value is None:
        return ''
    return _RATING_KEY_SAFE.sub('-', '%s' % value)


def guid_for(rating_key, identifier=None):
    return '%s://movie/%s' % (identifier or config.identifier, rating_key)


def key_for(rating_key):
    return '/library/metadata/%s' % rating_key


def levenshtein(a, b):
    if a == b:
        return 0
    if not a:
        return len(b)
    if not b:
        return len(a)
    previous = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        current = [i]
        for j, cb in enumerate(b, 1):
            current.append(min(previous[j] + 1,
                               current[j - 1] + 1,
                               previous[j - 1] + (ca != cb)))
        previous = current
    return previous[-1]


def cleanup_title(text):
    """Apply the user's filename cleanup regexes (old filepath_cleanup pref)."""
    if not text:
        return ''
    if config.cleanup_enable and config.cleanup_regex:
        for pattern in config.cleanup_regex.split(','):
            if not pattern:
                continue
            try:
                text = re.sub(pattern, config.cleanup_replace, text,
                              flags=re.IGNORECASE)
            except re.error as exc:
                log.warning('bad cleanup regex %r: %s', pattern, exc)
        text = ' '.join(text.split())
    return text


def extract_id(text):
    for regex in ID_REGEXES:
        found = regex.search(text_of(text))
        if found:
            return found.group('id')
    return None


TITLE_KEYS = ('title', 'name', 'originalTitle', 'original_title',
              'searchTitle', 'search_title', 'query', 'q')
FILE_KEYS = ('filename', 'file', 'fileName', 'path', 'filePath', 'file_path')
YEAR_KEYS = ('year', 'releaseYear', 'release_year')
HASH_KEYS = ('hash', 'openSubtitlesHash', 'openSubtitleHash',
             'opensubtitlesHash', 'osHash')
GUID_KEYS = ('guid', 'guids', 'Guid')


def guid_values(hints):
    """Every GUID string in a match request, whatever shape it arrived in.

    The old code read `hints['guid']` and nothing else, so a GUID that
    arrived in the `Guid` list - which is how Plex sends them on several
    request shapes - was invisible and the lookup fell back to a filename
    search. A GUID is exact and a filename search is not, so on a Fix
    Match that was the difference between the correction sticking and
    Plex re-deciding for itself.

    Handles a bare string, a list of strings, and a list of
    {"id": "..."} objects, which are all forms seen in the wild.
    """
    out = []

    def add(value):
        if isinstance(value, str):
            value = value.strip()
            if value:
                out.append(value)
        elif isinstance(value, dict):
            add(value.get('id') or value.get('guid'))
        elif isinstance(value, (list, tuple)):
            for item in value:
                add(item)

    for key in GUID_KEYS:
        if key in hints:
            add(hints.get(key))
    return out


def own_guid_id(hints, identifier):
    """Our own rating key out of any GUID in the request, or ''.

    Ours look like `<identifier>://movie/<uuid>`.
    """
    prefix = '%s://' % identifier
    for value in guid_values(hints):
        if value.startswith(prefix):
            rest = value[len(prefix):].split('?', 1)[0]
            # Ours are `<identifier>://<type>/<id>`. Require the separator
            # and a non-empty tail: rstrip()ing the slash off `://movie/`
            # and taking the last segment returns "movie", which is a type
            # name happily used as a scene id.
            if '/' not in rest:
                continue
            tail = rest.rsplit('/', 1)[-1]
            if tail:
                return tail
    return ''


def hint(hints, keys):
    """First non-empty value among `keys`.

    Plex does not use one spelling for these. A movie match request has
    arrived as 'name' where a scene one used 'title', and reading only
    'title' made build_query return '' - so every movie lookup answered
    with an empty container and PMS logged "failed to return a result".
    """
    for key in keys:
        value = hints.get(key)
        if value not in (None, ''):
            return value
    return ''


def file_stem(path):
    '''The file's name without its folders and extension. Plex on Windows
    sends `Site\\file.mkv`: splitting on '/' alone searched for the folder too.'''
    base = path.replace('\\', '/').rsplit('/', 1)[-1]
    return re.sub(r'\.(?=\d*[A-Za-z])[A-Za-z0-9]{2,4}$', '', base)


def build_query(hints):
    """Work out what to search for, from a match request's hints."""
    title = ('%s' % hint(hints, TITLE_KEYS)).strip()
    filename = text_of(hint(hints, FILE_KEYS))

    if filename and (config.match_by_filename or not title):
        candidate = filename
        if config.strip_path:
            candidate = file_stem(candidate)
        candidate = cleanup_title(candidate)
        candidate = strip_release_junk(candidate)
        if candidate:
            title = candidate

    title = strip_release_junk(title)
    if not title:
        return ''

    year = hint(hints, YEAR_KEYS)
    if year and str(year) not in title:
        return '%s %s' % (title, year)
    return title


def _ascii(value):
    if value is None:
        return ''
    return unicodedata.normalize('NFKD', u'%s' % value).encode('ascii', 'ignore').decode('ascii')


def _site_of(scene):
    site = scene.get('site')
    return site if isinstance(site, dict) else {}


def _performer_entries(scene):
    roles = []
    # order is assigned after the filters, not by enumerate over the raw
    # list - a skipped entry used to consume its number, so a single
    # surviving performer could come back as order 2 with no order 1.
    for performer in scene.get('performers') or []:
        if not isinstance(performer, dict):
            continue
        parent = performer.get('parent') if isinstance(performer.get('parent'), dict) else None
        name = (parent or {}).get('name') or performer.get('name')
        thumb = (parent or {}).get('face') or performer.get('face')
        if not name:
            continue
        entry = {'tag': name, 'role': performer.get('name') or name,
                 'order': len(roles) + 1}
        if thumb:
            entry['thumb'] = thumb
        roles.append(entry)
    return roles


def _image_url(scene, group, *sizes):
    block = scene.get(group)
    if isinstance(block, dict):
        for size in sizes:
            if block.get(size):
                return block[size]
    elif isinstance(block, str):
        return block
    return None


def collections_for(scene):
    """Site / parent / network / tag collections, as the old agent built them."""
    site = _site_of(scene)
    names = []
    site_name = site.get('name')
    site_id = site.get('id')

    if site_name and config.collections_from_site:
        names.append(config.collection_site_prefix + site_name)

    def resolve(block_key, other_id, prefix, enabled):
        if not enabled or not other_id or other_id == site_id:
            return
        block = site.get(block_key)
        name = block.get('name') if isinstance(block, dict) else None
        if not name:
            fetched = tpdb.get_site(other_id)
            name = (fetched or {}).get('name')
        if name and name != site_name:
            names.append(prefix + name)

    # No network_id fallback here: with distinct prefixes it emitted the
    # network as both 'Parent: X' and 'Network: X', and cost a second
    # get_site on every metadata request.
    resolve('parent', site.get('parent_id'),
            config.collection_parent_prefix, config.collections_from_parents)
    resolve('network', site.get('network_id'),
            config.collection_network_prefix, config.collections_from_networks)

    if config.collections_from_tags:
        names.extend(genres_for(scene))

    # de-duplicate, preserve order
    seen = set()
    result = []
    for name in names:
        if name not in seen:
            seen.add(name)
            result.append(name)
    return result


def genres_for(scene):
    genres = []
    seen = set()
    for tag in scene.get('tags') or []:
        name = tag.get('name') if isinstance(tag, dict) else tag
        if name and name not in seen:
            seen.add(name)
            genres.append(name)
    return genres


def apply_custom_title(title, roles, studio, collections):
    if not config.custom_title_enable:
        return title
    data = {
        'title': title or '',
        'actors': ', '.join(_ascii(r['tag']) for r in roles),
        'studio': _ascii(studio),
        # 'c not in studio' was a substring test, so a collection whose
        # name appeared inside the studio name silently vanished.
        'series': ', '.join(sorted({_ascii(c) for c in collections
                                    if _ascii(c) != _ascii(studio)})),
    }
    try:
        return config.custom_title.format(**data)
    except Exception as exc:  # a bad format string must not take the request
        log.warning('custom title format failed: %s', exc)
        return title


def to_match(scene, query, index, identifier=None):
    """A lightweight Metadata object for POST /library/metadata/matches."""
    if not isinstance(scene, dict):
        return {}
    rating_key = safe_rating_key(scene.get('id'))
    site = _site_of(scene)
    site_name = site.get('name') or ''
    title = scene.get('title') or scene.get('name') or ''
    date = date_of(scene)
    year = None
    if date[:4].isdigit():
        year = int(date[:4])

    display = ('%s %s' % (site_name, title)).strip() if site_name else title

    item = {
        'ratingKey': rating_key,
        'key': key_for(rating_key),
        'guid': guid_for(rating_key, identifier),
        'type': 'movie',
        'title': display,
        'score': score_for(scene, query, index, title, site_name, date),
    }
    if year:
        item['year'] = year
    if date:
        item['originallyAvailableAt'] = date[:10]
    if site_name:
        item['studio'] = site_name
    if scene.get('description'):
        item['summary'] = scene['description']

    poster = _image_url(scene, 'posters', 'large', 'medium', 'small')
    if poster:
        item['thumb'] = poster
    art = _image_url(scene, 'background', 'full', 'large')
    if art:
        item['art'] = art

    return item


def score_for(scene, query, index, title, site_name, date):
    if config.score_method == 'custom' and query:
        try:
            formatted = config.custom_score.format(
                title=title, site=site_name, date=date)
        except Exception:  # see apply_custom_title
            formatted = title
        distance = levenshtein(' '.join(query.split()).lower(),
                               ' '.join(formatted.split()).lower())
        return max(0, 100 - distance)
    return max(0, 100 - index)


def by_custom_score(scenes, query):
    """Search results in TPDB_CUSTOM_SCORE's order, best first."""
    return sorted(scenes, key=lambda s: -score_for(
        s, query, 0, text_of(s.get('title') or s.get('name')),
        text_of(_site_of(s).get('name')), date_of(s)))


def to_metadata(scene, identifier=None):
    """The full Metadata object for GET /library/metadata/{ratingKey}."""
    rating_key = safe_rating_key(scene.get('id'))
    site = _site_of(scene)
    studio = site.get('name') or ''
    date = date_of(scene)

    roles = _performer_entries(scene)
    genres = genres_for(scene)
    collections = collections_for(scene)

    title = scene.get('title') or scene.get('name') or ''
    title = apply_custom_title(title, roles, studio, collections)

    item = {
        'ratingKey': rating_key,
        'key': key_for(rating_key),
        'guid': guid_for(rating_key, identifier),
        'type': 'movie',
        'title': title,
        'contentRating': config.content_rating,
    }

    if scene.get('description'):
        item['summary'] = scene['description']
    if studio:
        item['studio'] = studio
    if date:
        item['originallyAvailableAt'] = date[:10]
        if date[:4].isdigit():
            item['year'] = int(date[:4])

    try:
        duration = int(scene.get('duration') or 0)
    except (TypeError, ValueError):
        duration = 0
    if duration > 0:
        item['duration'] = duration * 1000

    images = []
    poster = _image_url(scene, 'posters', 'large', 'medium', 'small')
    if poster:
        item['thumb'] = poster
        images.append({'type': 'coverPoster', 'url': poster, 'alt': title})
    art = _image_url(scene, 'background', 'full', 'large')
    if art:
        item['art'] = art
        images.append({'type': 'background', 'url': art, 'alt': title})
    if images:
        item['Image'] = images

    if genres:
        item['Genre'] = [{'tag': g} for g in genres]
    if roles:
        item['Role'] = roles
    if collections:
        item['Collection'] = [{'tag': c} for c in collections]

    trailer = scene.get('trailer')
    if trailer:
        # Plex wants Extras as a CONTAINER, not a bare array - exactly like
        # Children on the TV side. A list made PMS reject the whole item with
        # "failed to parse JSON response: 'object expected' at 1:100", column
        # 100 being the '[' of "Extras":[ - so no scene metadata ever landed.
        extras = [{
            'type': 'trailer',
            'title': 'Trailer',
            'url': trailer,
            'thumb': art or poster or '',
        }]
        item['Extras'] = {'size': len(extras), 'Metadata': extras}

    return item
