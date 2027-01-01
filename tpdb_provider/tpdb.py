"""Thin client for the ThePornDB API."""
import logging
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from urllib.parse import quote

import requests

from . import cache_core, mapping, pacing
from .config import config

log = logging.getLogger(__name__)


class UpstreamUnavailable(Exception):
    """ThePornDB did not answer, or answered something we cannot act on.

    Deliberately distinct from "no such record", which is a legitimate and
    very common answer for a scene library: plenty of filenames genuinely
    parse to nothing.

    The distinction matters because Plex treats an empty 200 as
    authoritative - this file matches nothing - and writes a `local://`
    stub for it. Those stubs are permanent: a refresh re-fetches metadata
    for items already matched and never re-runs matching. So an outage
    answered with an empty container silently destroys a library, while an
    outage answered with a 503 is retried later and costs nothing.

    Raised rather than returned so that a caller which forgets to check
    still fails safe: the app-level handler turns it into a 503, where a
    sentinel nobody looked at would become an empty container again.
    """


class UpstreamBusy(UpstreamUnavailable):
    """Not asked: ThePornDB's rate limit leaves no room soon enough. Also a
    503, with a short Retry-After, since the wait is known to be short."""


_local = threading.local()

# After ThePornDB couldn't be reached, nothing is asked for this long. Every
# lookup used to sit out its own timeouts, three of 30 seconds and the pauses
# between, past the 90 seconds Plex waits; now the rest are told at once.
DOWN_SECONDS = 30
_health = {'down_until': 0.0, 'answered': 0.0}


def down_for():
    """Seconds until ThePornDB is tried again, or 0 when it isn't paused."""
    left = _health['down_until'] - time.monotonic()
    return int(left) + 1 if left > 0 else 0


def _refuse_if_down(url):
    if down_for():
        _cache.upstream_unavailable += 1
        log.info('ThePornDB is not answering; not asking for %s', url)
        raise UpstreamUnavailable('paused after an outage')


_pacer = pacing.Pacer(config.rate_requests, config.rate_seconds)
# How long to hold off after a 429 that does not say.
HOLD_SECONDS = 10
HOLD_MAX = 60


def start_request():
    """A new incoming request: its waiting starts from nothing."""
    _local.waited = 0.0


def retry_after():
    """Seconds after which a refused lookup is worth sending again."""
    return max(1, int(_pacer.next_in()) + 1)


def _wait_turn(url):
    waited = getattr(_local, 'waited', 0.0)
    took = _pacer.take(config.rate_wait - waited)
    if took is None:
        _cache.upstream_unavailable += 1
        log.info('no room under the rate limit for %s; asked to come back', url)
        raise UpstreamBusy('rate limit')
    _local.waited = waited + took


def _held_for(resp):
    try:
        seconds = int(resp.headers.get('Retry-After') or HOLD_SECONDS)
    except (TypeError, ValueError, AttributeError):
        seconds = HOLD_SECONDS
    return max(1, min(seconds, HOLD_MAX))

# Tiered cache. See cache_core for why a scene library cannot use one flat
# pool: parse queries are one key per file and would otherwise evict the
# handful of /sites records that every scene's collections depend on.
_cache = cache_core.Cache(
    max_entries=config.cache_max_entries,
    budgets={
        cache_core.SEARCH: config.cache_search_entries,
        cache_core.RECORD: config.cache_record_entries,
        cache_core.SITE: config.cache_site_entries,
        cache_core.NEGATIVE_TIER: config.cache_negative_entries,
    })

_TIER_TTL = {
    cache_core.SEARCH: 'search_cache_ttl',
    cache_core.RECORD: 'cache_ttl',
    cache_core.SITE: 'site_cache_ttl',
}


def _ttl_for(tier):
    """TTL for a tier, or 0 when caching is off entirely.

    TPDB_CACHE_TTL=0 remains the single kill switch it has always been,
    so setting it still disables every tier rather than leaving the long
    site TTL quietly running.
    """
    if config.cache_ttl <= 0:
        return 0
    return getattr(config, _TIER_TTL.get(tier, 'cache_ttl'), config.cache_ttl)


def _unavailable(message):
    """Log and raise. Counted so /health shows whether 503s are firing."""
    _cache.upstream_unavailable += 1
    log.error('upstream unavailable: %s', message)
    raise UpstreamUnavailable(message)


def cache_stats():
    stats = _cache.stats()
    stats['ttl'] = config.cache_ttl
    stats['searchTtl'] = config.search_cache_ttl
    stats['siteTtl'] = config.site_cache_ttl
    stats['negativeTtl'] = config.negative_cache_ttl
    stats['pacing'] = _pacer.stats()
    stats['pausedFor'] = down_for()
    return stats


def cache_clear():
    _cache.clear()
    _health.update(down_until=0.0, answered=0.0)


def _get_session():
    session = getattr(_local, 'session', None)
    if session is None:
        session = requests.Session()
        _local.session = session
    return session


def _headers():
    headers = {
        'User-Agent': 'tpdb-provider/%s' % config.version,
        'Accept': 'application/json',
    }
    if config.api_key:
        headers['Authorization'] = 'Bearer %s' % config.api_key
    return headers


def get_json(path, params=None, tier=cache_core.RECORD):
    """GET an API path, returning the decoded body or None.

    None means 404 and nothing else. Anything that is not an answer -
    a transport failure, a 5xx after retries, an unreadable body, any
    other 4xx - raises UpstreamUnavailable.

    `tier` charges the cache entry to a budget; see cache_core.

    Retries transient failures with a real backoff (the old bundle's
    `sleep_time * x` multiplied by zero on the first pass).
    """
    url = config.api_base.rstrip('/') + path
    cache_key = (url, tuple(sorted((params or {}).items())))
    ttl = _ttl_for(tier)

    cached = _cache.get(cache_key, ttl)
    if cached is cache_core.NEGATIVE:
        return None
    if cached is not cache_core.MISSING:
        return cached

    # Single-flight: Plex fires concurrent requests, and without this the
    # same uncached site record is fetched once per waiting thread. Buys
    # nothing for one-shot parse keys and a lot for /sites/{id} during a
    # scan of one site's files.
    lock = _cache.key_lock(cache_key)
    with lock:
        cached = _cache.get(cache_key, ttl)
        if cached is cache_core.NEGATIVE:
            _cache.coalesced += 1
            return None
        if cached is not cache_core.MISSING:
            _cache.coalesced += 1
            return cached
        return _fetch_json(url, params, cache_key, ttl, tier)


def _fetch_json(url, params, cache_key, ttl, tier):
    """The uncached fetch. Caller holds this key's single-flight lock."""
    _cache.upstream_calls += 1
    delay = 1.0
    last_error = None
    began = time.monotonic()
    for attempt in range(1, config.retries + 1):
        _refuse_if_down(url)
        _wait_turn(url)
        try:
            resp = _get_session().get(url, params=params,
                                      headers=_headers(),
                                      timeout=config.timeout)
        except requests.RequestException as exc:
            last_error = exc
            _cache.upstream_errors += 1
            log.warning('request failed (attempt %d/%d) %s: %s',
                        attempt, config.retries, url, exc)
            if isinstance(exc, requests.Timeout):
                # It had its full time already; two more of those is past
                # what Plex waits for an answer.
                break
        else:
            if resp.status_code < 500:
                _health['answered'] = time.monotonic()
                _health['down_until'] = 0.0
            if resp.status_code == 404:
                # The one status that genuinely means "no such record".
                # Remembered, in its own budget, so Plex's repeat lookups
                # for the same missing item cost nothing.
                if ttl > 0:
                    _cache.put(cache_key, cache_core.NEGATIVE)
                return None
            if resp.ok:
                try:
                    body = resp.json()
                except ValueError as exc:
                    # A 200 we cannot read is not an answer.
                    _unavailable('non-JSON response from %s: %s' % (url, exc))
                if ttl > 0:
                    _cache.put(cache_key, body, tier)
                return body
            if resp.status_code == 429 and config.rate_requests > 0:
                # Refused for asking too fast, by someone else on this
                # address perhaps. Hold every request back, then ask again
                # if this lookup still has the time; _wait_turn says if not.
                hold = _held_for(resp)
                _pacer.hold(hold)
                last_error = 'HTTP 429'
                _cache.upstream_errors += 1
                log.warning('upstream 429 (attempt %d/%d) %s; holding %ds',
                            attempt, config.retries, url, hold)
                continue
            # Every other 4xx is a problem with OUR request - a bad
            # parameter, a rejected key - and is not evidence
            # that this file matches nothing. Answering it with an empty
            # container is how the oshash bug destroyed 4222 of 4223
            # lookups: TPDB replied 422 "The hash must be valid hash." to
            # every one, and every one became a confident "no match".
            # 4xx will not improve on retry, so fail immediately.
            if 400 <= resp.status_code < 500:
                _unavailable(
                    'upstream %s for %s params=%s body=%s'
                    % (resp.status_code, url, params, (resp.text or '')[:200]))
            last_error = 'HTTP %s' % resp.status_code
            _cache.upstream_errors += 1
            log.warning('upstream %s (attempt %d/%d) %s',
                        resp.status_code, attempt, config.retries, url)

        if attempt < config.retries:
            time.sleep(delay)
            delay *= 2

    # One request that failed while others were answered is not an outage.
    if last_error != 'HTTP 429' and _health['answered'] < began:
        _health['down_until'] = time.monotonic() + DOWN_SECONDS
    _unavailable('giving up on %s: %s' % (url, last_error))


OSHASH_RE = re.compile(r'^[0-9a-fA-F]{16}$')


def _search_once(query, oshash, kind):
    """`kind` picks the upstream collection: scenes, movies or jav.

    The old bundle shipped three near-identical agents whose only real
    difference was this path, so one client serves all of them.
    """
    params = {'parse': query}
    # TPDB rejects the whole request with 422 "The hash must be valid hash."
    # if this is anything but a real 16-hex-digit OpenSubtitles hash, and Plex
    # puts its own hash in every match request - which failed every lookup.
    if oshash and config.oshash_enable and OSHASH_RE.match(str(oshash).strip()):
        params['hash'] = str(oshash).strip()
    elif oshash:
        log.debug('ignoring unusable hash %r', oshash)
    body = get_json('/%s' % kind, params, tier=cache_core.SEARCH)
    if not body:
        # 404 only: the collection answered, and there is nothing there.
        return []
    if 'data' not in body:
        # A 200 without `data` is not a result set, so we cannot tell it
        # apart from a miss and must not answer authoritatively.
        #
        # Probed against the live API 2026-12-11 with nine unparseable
        # queries - garbage, punctuation, 600 characters of junk, unicode,
        # release-style names: every one answered 200 with `data` present
        # and zero rows. So an ordinary "no match" never reaches this
        # branch, and a scene library will not start 503ing on filenames
        # TPDB simply cannot parse.
        #
        # The old `body.get('error')` test this replaces was dead code:
        # TPDB does not use an `error` key at all. Its failures carry
        # `message` (404) or `errors` plus `message` (422), and both of
        # those are non-2xx and already handled in get_json. Keying on the
        # absence of `data` means the guard does not depend on guessing
        # which error key a future response might use.
        _unavailable('200 without data; keys=%s' % sorted(body)[:8])
    return body.get('data') or []


def search_scenes(query, oshash=None, kind='scenes'):
    """Search, retrying with trailing words dropped if nothing comes back.

    TPDB's parse endpoint ignores the release tokens it knows and treats
    the rest as title text, so one unrecognised word is the difference
    between three results and none - 'Submissived Constance 1080p' matched
    where 'Submissived Constance 720hd' did not. mapping.strip_release_junk
    removes the unambiguous ones; this handles the rest, which are ordinary
    words ('Full Hi') that cannot safely be stripped from every query.

    Only runs on a miss, never trims below two words, and is bounded by
    TPDB_MATCH_RETRY_DEPTH.

    It must run only on a *miss*, never on an outage. _search_once used to
    flatten an unanswered call into [], so a dead upstream looked like a
    miss and this loop fired three more queries at it - each with its own
    TPDB_RETRIES attempts and backoff, so up to twelve requests per file,
    aimed at a service already failing, and still ending in a confident
    "no match". UpstreamUnavailable now propagates out of the first call
    and the loop never starts.
    """
    if len(('%s' % (query or '')).strip()) < config.min_query_length:
        log.debug('query %r is too short to be meaningful; not searching',
                  query)
        return []

    rows = _search_once(query, oshash, kind)
    if rows:
        return rows

    words = (query or '').split()
    for _ in range(max(0, config.match_retry_depth)):
        if len(words) <= 2:
            break
        words = words[:-1]
        trimmed = ' '.join(words)
        rows = _search_once(trimmed, oshash, kind)
        if rows:
            log.info('no match for %r; matched after trimming to %r',
                     query, trimmed)
            return rows
    return []


def search_jav(query, everything=False):
    """The JAV release a name's code belongs to: one request, for the code
    alone, and only the row that carries it. `everything` (a Fix Match) keeps
    the near ones after it. A name with no code is searched as text, unless
    TPDB_JAV_CODES_ONLY says not to."""
    code = mapping.jav_code(query)
    if code is None:
        return [] if config.jav_codes_only else search_scenes(query, kind='jav')
    rows = _search_once('%s-%03d' % (code[0].upper(), code[1]), None, 'jav')
    exact = mapping.jav_rows(rows, code)
    return exact + [r for r in rows if r not in exact] if everything else exact


# What an id may be made of: ThePornDB's are numbers, UUIDs and slugs, and
# safe_rating_key writes nothing else into a rating key. Ids arrive from
# outside - a rating key in the request path, a [TPDBID=...] in a filename -
# and go into the upstream path, so one holding '?', '/', '..' or '%' could
# turn a lookup into a different request made with the owner's token:
# another path, or add_to_collection=1 with TPDB_SAVE_TO_COLLECTION off.
ID_RE = re.compile(r'[A-Za-z0-9_-]{1,200}')
KINDS = ('scenes', 'movies', 'jav')


def clean_id(value):
    """The id as text if it can only be an id, else None."""
    if value is None or isinstance(value, bool):
        return None
    text = '%s' % value
    return text if ID_RE.fullmatch(text) else None


def _record_path(collection, record_id):
    """'/<collection>/<id>', or None for an id that isn't one. Nothing is
    asked upstream for those: no such record, which is what it is."""
    cleaned = clean_id(record_id)
    if cleaned is None:
        log.info('not an id, not looked up: %.80r', record_id)
        return None
    return '/%s/%s' % (collection, quote(cleaned, safe=''))


def get_scene(scene_id, add_to_collection=False, kind='scenes'):
    path = _record_path(kind, scene_id) if kind in KINDS else None
    if path is None:
        return None
    params = {'add_to_collection': 1} if add_to_collection else None
    body = get_json(path, params, tier=cache_core.RECORD)
    if not body:
        return None
    return body.get('data')


def get_site(site_id):
    path = _record_path('sites', site_id)
    if path is None:
        return None
    body = get_json(path, tier=cache_core.SITE)
    if not body:
        return None
    return body.get('data')


def search_sites(query):
    """Site search. Only `q` actually filters - `search`/`parse` are ignored
    upstream and return the whole 103k-row site table."""
    body = get_json('/sites', {'q': query}, tier=cache_core.SITE)
    if not body:
        return []
    return body.get('data') or []


def scenes_for_site(site_id, max_pages=None):
    """Every scene for a site, walking upstream pagination in parallel.

    Upstream accepts per_page up to 100 (200 returns nothing), which cuts a
    4000-scene site from 201 requests to 41. Page 1 is fetched first to learn
    last_page, then the rest go out concurrently - serial fetching measured
    ~36s wall time, almost all of it network wait, which Plex will not sit
    through.
    """
    site_id = clean_id(site_id)
    if site_id is None:
        return []
    if max_pages is None:
        max_pages = config.max_site_pages

    # Serving one show means _seasons_for and _episodes_for both walk the
    # site, once for the show and once per season - four full walks for a
    # three-season show, plus one per children page. The per-page cache
    # below does not help at TPDB_CACHE_TTL=0 and still costs a thread pool
    # and 41 lookups per walk, so memoize the assembled list too.
    memo_key = ('scenes_for_site', site_id, max_pages)
    memo = _cache.get(memo_key, _ttl_for(cache_core.SITE))
    if memo not in (cache_core.MISSING, cache_core.NEGATIVE):
        # a copy, so a caller mutating the result cannot corrupt the cache
        return list(memo)

    per_page = config.site_page_size
    first = get_json('/scenes', {'site_id': site_id, 'page': 1,
                                 'per_page': per_page},
                     tier=cache_core.SITE)
    if not first:
        return []

    scenes = [s for s in (first.get('data') or []) if isinstance(s, dict)]

    meta = first.get('meta') or {}
    try:
        last = int(meta.get('last_page') or 1)
    except (TypeError, ValueError):
        last = 1
    last = min(last, max_pages)
    if last <= 1:
        if _ttl_for(cache_core.SITE) > 0:
            _cache.put(memo_key, scenes, cache_core.SITE)
        return list(scenes)

    pages = list(range(2, last + 1))
    bodies = {}
    workers = max(1, min(config.site_fetch_workers, len(pages)))
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = {
            pool.submit(get_json, '/scenes',
                        {'site_id': site_id, 'page': p,
                         'per_page': per_page},
                        cache_core.SITE): p
            for p in pages
        }
        down = None
        for future in as_completed(futures):
            page = futures[future]
            try:
                bodies[page] = future.result()
            except UpstreamUnavailable as exc:
                # One unanswered page means the walk is incomplete, and a
                # short episode list is as misleading to Plex as an empty
                # one. Remember it and fail the whole walk below rather
                # than quietly serving a truncated season.
                down = down or exc
                bodies[page] = None
            except Exception as exc:
                log.warning('page %d of site %s failed: %s', page, site_id, exc)
                bodies[page] = None
    if down is not None:
        raise down

    # reassemble in page order so date sorting downstream is stable
    for page in pages:
        body = bodies.get(page)
        if not body:
            continue
        scenes.extend(s for s in (body.get('data') or [])
                      if isinstance(s, dict))

    if _ttl_for(cache_core.SITE) > 0:
        _cache.put(memo_key, scenes, cache_core.SITE)
    return list(scenes)
