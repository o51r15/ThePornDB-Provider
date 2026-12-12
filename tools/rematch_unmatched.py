#!/usr/bin/env python3
"""Re-match scenes and movies Plex stored as unmatched placeholders.

When the provider answered an upstream outage with an empty container
instead of a 503, Plex believed it: this file matches nothing. It wrote a
`local://` stub, and those are permanent. A refresh re-fetches metadata
for items already matched and never re-runs matching, so fixing the
provider stops new stubs appearing but repairs none of the ones already
written - and on a scene library that can be thousands of files.

This finds every item still on a `local://` id in the libraries using the
provider's agent, asks Plex to match it again (which asks the provider,
now answering properly), and applies the result when it is unambiguous.

    python3 rematch_unmatched.py --plex http://192.168.1.10:32400
    python3 rematch_unmatched.py --plex http://192.168.1.10:32400 --apply

The first form only lists what it would change. Your Plex token is read
from the PLEX_TOKEN environment variable or --token, and is never
printed. Standard library only, Python 3.9+.

It applies a match only when the best candidate scores at least
--min-score and beats the runner-up by --margin. Anything closer than
that is listed for you to settle with Fix Match, because binding the
wrong scene to a file is worse than leaving it unmatched: a stub is
obvious, a confident wrong answer is not.
"""
import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

DEFAULT_AGENT = 'tv.plex.agents.custom.theporndb'
PAGE = 200
UNMATCHED_PREFIXES = ('local://', 'com.plexapp.agents.none://')


class Plex(object):
    """Just enough of Plex's API, JSON in and out."""

    def __init__(self, base, token, timeout=60):
        self.base = base.rstrip('/')
        self.token = token
        self.timeout = timeout

    def _request(self, method, path, params=None):
        url = self.base + path
        if params:
            url += ('&' if '?' in url else '?') + urllib.parse.urlencode(params)
        req = urllib.request.Request(url, method=method, headers={
            'X-Plex-Token': self.token,
            'Accept': 'application/json',
        })
        with urllib.request.urlopen(req, timeout=self.timeout) as resp:
            body = resp.read()
        if not body:
            return {}
        try:
            return json.loads(body.decode('utf-8', 'replace'))
        except ValueError:
            return {}

    def get(self, path, params=None):
        return self._request('GET', path, params)

    def put(self, path, params=None):
        return self._request('PUT', path, params)

    def sections(self):
        body = self.get('/library/sections')
        return (body.get('MediaContainer') or {}).get('Directory') or []

    def items(self, section_key):
        """Every item in a section, paged."""
        start = 0
        while True:
            body = self.get('/library/sections/%s/all' % section_key,
                            {'X-Plex-Container-Start': start,
                             'X-Plex-Container-Size': PAGE})
            container = body.get('MediaContainer') or {}
            rows = container.get('Metadata') or []
            if not rows:
                return
            for row in rows:
                yield row
            start += len(rows)
            if start >= int(container.get('totalSize') or 0):
                return

    def matches(self, rating_key):
        body = self.get('/library/metadata/%s/matches' % rating_key)
        return (body.get('MediaContainer') or {}).get('SearchResult') or []

    def apply_match(self, rating_key, guid, name):
        return self.put('/library/metadata/%s/match' % rating_key,
                        {'guid': guid, 'name': name})


# ------------------------------------------------------------------ helpers

def is_unmatched(guid):
    """Is this item a placeholder rather than a real match?"""
    guid = (guid or '').strip()
    if not guid:
        return True
    return guid.startswith(UNMATCHED_PREFIXES)


def uses_agent(section, agent):
    return (section.get('agent') or '').startswith(agent)


def score_of(row):
    try:
        return float(row.get('score') or 0)
    except (TypeError, ValueError):
        return 0.0


def pick(candidates, min_score, margin):
    """-> (row, reason). row is None when nothing should be applied.

    Deliberately conservative. A stub is visible and recoverable; a file
    bound to the wrong scene looks finished and will never be looked at
    again.
    """
    rows = sorted([r for r in candidates if isinstance(r, dict)],
                  key=score_of, reverse=True)
    if not rows:
        return None, 'no candidates'
    best = rows[0]
    if score_of(best) < min_score:
        return None, 'best score %.0f below %.0f' % (score_of(best), min_score)
    if len(rows) > 1 and score_of(best) - score_of(rows[1]) < margin:
        return None, ('too close: %.0f vs %.0f'
                      % (score_of(best), score_of(rows[1])))
    if not best.get('guid'):
        return None, 'candidate has no guid'
    return best, ''


def plural(n, one, many=None):
    return one if n == 1 else (many or one + 's')


# -------------------------------------------------------------------- scan

class Result(object):
    def __init__(self):
        self.sections = []
        self.checked = 0
        self.unmatched = []
        self.applied = []
        self.skipped = []
        self.failed = []


def scan(plex, agent, names=None, out=sys.stdout):
    """Find unmatched items in the libraries using our agent."""
    result = Result()
    wanted = set(n.lower() for n in (names or []))

    for section in plex.sections():
        title = section.get('title') or ''
        if wanted:
            if title.lower() not in wanted:
                continue
        elif not uses_agent(section, agent):
            continue
        result.sections.append(title)
        out.write('scanning %s\n' % title)
        for row in plex.items(section.get('key')):
            result.checked += 1
            if is_unmatched(row.get('guid')):
                result.unmatched.append({
                    'ratingKey': row.get('ratingKey'),
                    'title': row.get('title') or '',
                    'file': _file_of(row),
                    'section': title,
                })
    return result


def _file_of(row):
    for media in row.get('Media') or []:
        for part in media.get('Part') or []:
            if part.get('file'):
                return part['file']
    return ''


def repair(plex, result, apply=False, min_score=85.0, margin=5.0,
           pause=0.5, limit=0, out=sys.stdout):
    """Ask Plex to match each stub again, and apply the clear ones."""
    todo = result.unmatched[:limit] if limit else result.unmatched
    for item in todo:
        key = item['ratingKey']
        try:
            candidates = plex.matches(key)
        except Exception as exc:                        # noqa: BLE001
            result.failed.append(dict(item, reason='match lookup: %s' % exc))
            continue

        best, reason = pick(candidates, min_score, margin)
        if best is None:
            result.skipped.append(dict(item, reason=reason))
            continue

        chosen = dict(item, guid=best.get('guid'),
                      matched=best.get('name') or best.get('title') or '',
                      score=score_of(best))
        if not apply:
            result.applied.append(dict(chosen, dry_run=True))
            continue

        try:
            plex.apply_match(key, best['guid'], chosen['matched'])
        except Exception as exc:                        # noqa: BLE001
            result.failed.append(dict(item, reason='apply: %s' % exc))
            continue
        result.applied.append(chosen)
        if pause:
            time.sleep(pause)
    return result


# ------------------------------------------------------------------ report

def report(result, apply, out=sys.stdout):
    out.write('\n')
    if not result.sections:
        out.write('No libraries matched. Use --library to name one, or check '
                  '--agent.\n')
        return 1

    out.write('%d %s checked in %d %s\n' % (
        result.checked, plural(result.checked, 'item'),
        len(result.sections), plural(len(result.sections), 'library', 'libraries')))
    out.write('%d unmatched\n' % len(result.unmatched))

    if result.applied:
        verb = 'would re-match' if not apply else 're-matched'
        out.write('\n%s %d:\n' % (verb, len(result.applied)))
        for row in result.applied[:200]:
            out.write('  %-45s -> %s (%.0f)\n' % (
                (row['title'] or row['file'])[:45], row['matched'],
                row['score']))
        if len(result.applied) > 200:
            out.write('  ... and %d more\n' % (len(result.applied) - 200))

    if result.skipped:
        out.write('\nleft alone, settle these with Fix Match (%d):\n'
                  % len(result.skipped))
        for row in result.skipped[:50]:
            out.write('  %-45s %s\n' % (
                (row['title'] or row['file'])[:45], row['reason']))
        if len(result.skipped) > 50:
            out.write('  ... and %d more\n' % (len(result.skipped) - 50))

    if result.failed:
        out.write('\nfailed (%d):\n' % len(result.failed))
        for row in result.failed[:50]:
            out.write('  %-45s %s\n' % (
                (row['title'] or row['file'])[:45], row['reason']))

    if not apply and result.applied:
        out.write('\nNothing was changed. Re-run with --apply to do it.\n')
    return 0


def main(argv=None, plex=None, out=None):
    out = out or sys.stdout
    ap = argparse.ArgumentParser(description=__doc__.split('\n\n')[0])
    ap.add_argument('--plex', default='http://127.0.0.1:32400',
                    help='Plex base URL')
    ap.add_argument('--token', default=os.environ.get('PLEX_TOKEN'),
                    help='Plex token (or set PLEX_TOKEN)')
    ap.add_argument('--agent', default=DEFAULT_AGENT,
                    help='agent prefix identifying our libraries')
    ap.add_argument('--library', action='append',
                    help='library name; repeatable. Default: every library '
                         'on our agent')
    ap.add_argument('--apply', action='store_true',
                    help='actually re-match. Without this nothing changes')
    ap.add_argument('--min-score', type=float, default=85.0,
                    help='lowest score worth applying (default 85)')
    ap.add_argument('--margin', type=float, default=5.0,
                    help='how far the best must beat the runner-up '
                         '(default 5)')
    ap.add_argument('--limit', type=int, default=0,
                    help='stop after this many items; 0 means all')
    ap.add_argument('--pause', type=float, default=0.5,
                    help='seconds between applied matches (default 0.5)')
    args = ap.parse_args(argv)

    if plex is None:
        if not args.token:
            out.write('No Plex token. Set PLEX_TOKEN or pass --token.\n')
            return 2
        plex = Plex(args.plex, args.token)

    result = scan(plex, args.agent, args.library, out=out)
    repair(plex, result, apply=args.apply, min_score=args.min_score,
           margin=args.margin, pause=args.pause, limit=args.limit, out=out)
    return report(result, args.apply, out=out)


if __name__ == '__main__':
    sys.exit(main())
