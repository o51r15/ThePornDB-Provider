"""Plex custom metadata providers for ThePornDB (Scenes, Movies, JAV).

Implements the provider contract documented at
https://developer.plex.tv/pms/  (API Info -> Metadata Providers).
"""
import logging
import re

from flask import Blueprint, Flask, jsonify, request

from .config import config, truthy
from . import mapping, matching, selftest, tpdb, tv

log = logging.getLogger(__name__)

MOVIE = 1


def container(metadata, offset=0, total=None, identifier=None):
    items = metadata if isinstance(metadata, list) else [metadata]
    return jsonify({'MediaContainer': {
        'identifier': identifier or config.identifier,
        'size': len(items),
        'totalSize': len(items) if total is None else total,
        'offset': offset,
        'Metadata': items,
    }})


def paging():
    """Plex sends X-Plex-Container-Start/Size as QUERY PARAMETERS on GETs,
    not as headers. Reading only headers made every children page return the
    same first slice, so Plex walked 0..580 and got identical bodies back."""
    def _int(name, default):
        raw = request.args.get(name)
        if raw is None:
            raw = request.headers.get(name)
        try:
            return int(raw)
        except (TypeError, ValueError):
            return default

    start = max(0, _int('X-Plex-Container-Start', 0))
    size = _int('X-Plex-Container-Size', config.max_results)
    # max(0, ...): Plex sends Size=0 to read totalSize cheaply, and
    # clamping that to 1 returned a full item it did not ask for.
    return start, max(0, min(size, config.max_page_size))


def make_provider(name, identifier, title, kind):
    """One movie-type provider bound to a TPDB collection.

    The bundle shipped Scenes, Movies and JAV as three copies of the same
    agent differing only in the upstream path, so they are one factory here.
    """
    bp = Blueprint(name, __name__)

    def box(metadata, offset=0, total=None):
        return container(metadata, offset, total, identifier=identifier)

    @bp.route('', methods=['GET'])
    @bp.route('/', methods=['GET'])
    def manifest():
        """Provider root: the MediaProvider document PMS reads on registration."""
        return jsonify({'MediaProvider': {
            'identifier': identifier,
            'title': title,
            'version': config.version,
            'Types': [
                {'type': MOVIE, 'Scheme': [{'scheme': identifier}]},
            ],
            'Feature': [
                {'type': 'metadata', 'key': '/library/metadata'},
                {'type': 'match', 'key': '/library/metadata/matches'},
            ],
        }})

    @bp.route('/library/metadata/matches', methods=['POST'])
    def matches():
        hints = matching.request_hints()

        log.debug('match hints: %s', hints)

        if hints.get('type') and str(hints['type']) != str(MOVIE):
            return box([])
        manual = truthy(hints.get('manual'))

        # An id written in the title or filename was put there on purpose.
        scene_id = (mapping.extract_id(mapping.hint(hints, mapping.TITLE_KEYS))
                    or mapping.extract_id(mapping.hint(hints, mapping.FILE_KEYS)))
        if scene_id:
            scene = tpdb.get_scene(scene_id, kind=kind)
            if not scene:
                return box([])
            return box([dict(mapping.to_match(scene, '', 0, identifier),
                             score=100)])

        # An id in a GUID is only what the item was matched to before. Plex
        # keeps it after Unmatch and sends it with every new match, so a
        # wrong match came straight back at 100.
        held = None
        own = mapping.own_guid_id(hints, identifier)
        if own:
            scene = tpdb.get_scene(own, kind=kind)
            fits = matching.fits(scene, hints) if scene else False
            if fits and not manual:
                return box([dict(mapping.to_match(scene, '', 0, identifier),
                                 score=100)])
            if scene and fits is not False:
                held = dict(mapping.to_match(scene, '', 0, identifier),
                            score=100 if fits else matching.GUESS_TOP)
            elif scene:
                log.info('[%s] %s, the id on the item, does not fit %r; '
                         'not using it', name, own,
                         mapping.hint(hints, mapping.TITLE_KEYS))

        items = find(hints, manual)
        if held:
            rest = [i for i in items if i['ratingKey'] != held['ratingKey']]
            if manual:
                items = rest + [held]
                items.sort(key=lambda i: i['score'], reverse=True)
            elif not matching.for_request(rest, hints):
                # The name doesn't say, and nothing fits better: a scene
                # picked by hand for an oddly named file stays picked.
                items = [dict(held, score=100)]

        items = matching.for_request(items, hints)
        # Cut to the automatic-match cap BEFORE paging, and report the true
        # size of what is on offer; the other way round, every page after
        # the first came back empty.
        start, size = paging()
        return box(items[start:start + size], offset=start, total=len(items))

    def find(hints, manual):
        """Search results as match items, scored, best first."""
        query = mapping.build_query(hints)
        if not query:
            return []
        code = mapping.jav_code(query) if kind == 'jav' else None
        if kind == 'jav':
            results = tpdb.search_jav(query, everything=manual)
        else:
            results = tpdb.search_scenes(
                query, kind=kind,
                oshash=mapping.hint(hints, mapping.HASH_KEYS))
        results = [r for r in results if isinstance(r, dict)]
        if code:
            exact = mapping.jav_rows(results, code)
            judged = [(r, r in exact) for r in results]
        else:
            if config.score_method == 'custom':
                results = mapping.by_custom_score(results, query)
            judged = matching.judge(results, hints)
        items = []
        for (scene, sure), score in zip(judged, matching.scores(judged)):
            item = mapping.to_match(scene, query, 0, identifier)
            item['score'] = score
            if code and sure:
                # The title won't be in a name that is only a code, so say
                # what matched.
                item['matchedTitle'] = '%s-%03d' % (code[0].upper(), code[1])
            # a record with no usable id yields no usable key, guid or link
            if item.get('ratingKey'):
                items.append(item)
        return items

    @bp.route('/library/metadata/<rating_key>', methods=['GET'])
    def metadata(rating_key):
        scene = tpdb.get_scene(rating_key, kind=kind,
                               add_to_collection=config.save_to_collection)
        if not isinstance(scene, dict) or not scene:
            return jsonify({'error': 'not found'}), 404
        return box([mapping.to_metadata(scene, identifier)])

    @bp.route('/library/metadata/<rating_key>/images', methods=['GET'])
    def images(rating_key):
        scene = tpdb.get_scene(rating_key, kind=kind)
        if not isinstance(scene, dict) or not scene:
            return jsonify({'error': 'not found'}), 404
        item = mapping.to_metadata(scene, identifier)
        return jsonify({'MediaContainer': {
            'identifier': identifier,
            'size': len(item.get('Image', [])),
            'Image': item.get('Image', []),
        }})

    @bp.route('/selftest', methods=['GET'])
    def selftest_route():
        """Validate the upstream contract with a real API call."""
        query = request.args.get('q') or 'Brazzers'
        report = selftest.run(query)
        code = 200 if report.get('status') == 'ok' else 503
        return jsonify(report), code

    @bp.route('/library/metadata/<rating_key>/extras', methods=['GET'])
    def extras(rating_key):
        return box([], total=0)

    @bp.route('/library/metadata/<rating_key>/children', methods=['GET'])
    @bp.route('/library/metadata/<rating_key>/grandchildren', methods=['GET'])
    def children(rating_key):
        # Movies have no children; the endpoints exist so PMS gets a clean answer.
        return box([], total=0)

    return bp


IDENTIFIER_RE = re.compile(r'^tv\.plex\.agents\.custom\.[A-Za-z0-9.]+$')


def identifier_problems():
    """What's wrong with the identifiers, as log lines; [] when nothing.

    Plex takes a provider with a malformed identifier without complaint and
    then fails every match, which is hard to trace back to the setting.
    """
    names = [('TPDB_IDENTIFIER', config.identifier)]
    if config.movies_enable:
        names.append(('TPDB_MOVIES_IDENTIFIER', config.movies_identifier))
    if config.jav_enable:
        names.append(('TPDB_JAV_IDENTIFIER', config.jav_identifier))
    names.append(('TPDB_TV_IDENTIFIER', config.tv_identifier))
    out, first = [], {}
    for setting, value in names:
        if not IDENTIFIER_RE.match(value or ''):
            out.append('%s=%r: Plex needs tv.plex.agents.custom. followed by '
                       'letters, numbers and dots only' % (setting, value))
        if value in first:
            out.append('%s and %s are the same; each provider needs its own'
                       % (first[value], setting))
        first.setdefault(value, setting)
    return out


def create_app():
    logging.basicConfig(
        level=getattr(logging, config.log_level.upper(), logging.INFO),
        format='%(asctime)s %(levelname)s %(name)s: %(message)s')

    app = Flask(__name__)
    registered = {}

    app.register_blueprint(
        make_provider('scenes', config.identifier, config.title, 'scenes'),
        url_prefix='/scenes')
    registered['scenes'] = '/scenes'

    if config.movies_enable:
        app.register_blueprint(
            make_provider('movies', config.movies_identifier,
                          config.movies_title, 'movies'),
            url_prefix='/movies')
        registered['movies'] = '/movies'

    if config.jav_enable:
        app.register_blueprint(
            make_provider('jav', config.jav_identifier,
                          config.jav_title, 'jav'),
            url_prefix='/jav')
        registered['jav'] = '/jav'

    app.register_blueprint(tv.bp, url_prefix='/tv')
    registered['tv'] = '/tv'

    @app.route('/health')
    def health():
        return jsonify({
            'status': 'ok',
            'apiKeyConfigured': bool(config.api_key),
            'providers': registered,
            'selftest': '/scenes/selftest?q=<title>',
            'cache': tpdb.cache_stats(),
        })

    @app.before_request
    def start_waiting():
        tpdb.start_request()

    @app.errorhandler(tpdb.UpstreamBusy)
    def upstream_busy(err):
        """Held back by the rate limit: the same 503, worth asking again soon."""
        return jsonify({
            'error': 'busy',
            'detail': "ThePornDB's rate limit is used up; try again shortly",
        }), 503, {'Retry-After': str(tpdb.retry_after())}

    @app.errorhandler(tpdb.UpstreamUnavailable)
    def upstream_down(err):
        """ThePornDB did not answer - say so, loudly.

        Registered on the app rather than per blueprint so that every
        provider, /tv included, is covered, and so that a code path which
        forgets to handle it still fails safe. The alternative Plex sees is
        an empty container, which it believes permanently.
        """
        return jsonify({
            'error': 'upstream unavailable',
            'detail': 'ThePornDB did not answer; try again',
        }), 503, {'Retry-After': str(tpdb.down_for() or 300)}

    @app.errorhandler(400)
    def bad_request(err):
        return jsonify({'error': 'bad request'}), 400

    @app.errorhandler(500)
    def server_error(err):
        log.exception('unhandled error')
        return jsonify({'error': 'internal error'}), 500

    if not config.api_key:
        log.warning('TPDB_API_KEY is not set - upstream requests will fail')
    for problem in identifier_problems():
        log.error(problem)

    return app
