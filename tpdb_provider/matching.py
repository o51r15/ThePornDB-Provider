"""Decides whether a search result really is the file Plex asked about.

ThePornDB ranks whatever it finds, and Plex applies the top result of an
automatic match whatever its score. Scoring by position (100, 99, 98)
therefore put an unrelated scene on a file whenever ThePornDB lacked the
right one. TheTVDB-Provider settles this by title and year, which a scene
hasn't got: here a result is compared with the name on everything a scene
is known by, its site, date, performers and title, and is sure when enough
of them are in the name and none disagrees.

Sure results score 100 down to 90, the rest 75 and down. metamirror takes
85 and up, bitmagnet 90 and up.
"""
import datetime
import re
import unicodedata

from flask import request

from . import mapping
from .config import config, truthy

SURE_TOP, SURE_FLOOR, GUESS_TOP = 100, 90, 75

FULL_DATE_RE = re.compile(r'(?<!\d)((?:19|20)\d\d)[-._ ](\d\d)[-._ ](\d\d)(?!\d)')
SHORT_DATE_RE = re.compile(r'(?<!\d)(\d\d)[-._ ](\d\d)[-._ ](\d\d)(?!\d)')
YEAR_RE = re.compile(r'(?<!\d)((?:19|20)\d\d)(?!\d)')
# Innermost pairs only: with the opening bracket allowed inside, a name that
# is nothing but '[[[[...' was read again from every one of them.
BRACKETS_RE = re.compile(r'\[[^\[\]]*\]|\([^()]*\)|\{[^{}]*\}')
# One disc or part of a film ('Title (2016) cd2'), and a copy's '(1)'.
DISC_RE = re.compile(r'(?<![A-Za-z0-9])(?:cd|dvd|disc|disk)[ ._-]?\d{1,2}(?![A-Za-z0-9])', re.I)
# How far a release's date may be from ThePornDB's: sites, networks and
# release groups date the same scene a day or two apart.
DATE_SLACK = 3
SMALL_WORDS = {'a', 'an', 'the', 'and', 'of', 'in', 'on', 'to', 'for', 'with',
               'at', 'is', 'my', 'her', 'his', 'by', 'part', 'vol', 'volume',
               'xxx', 'scene', 'episode'}


def request_hints():
    """The match request's hints. A body that is JSON but not an object
    (a string, a list) carries none; it used to answer 500."""
    hints = request.get_json(silent=True)
    if not isinstance(hints, dict) or not hints:
        hints = request.form.to_dict() or request.args.to_dict()
    return hints


def words(text):
    text = unicodedata.normalize('NFKD', mapping.text_of(text))
    text = ''.join(c for c in text if not unicodedata.combining(c)).lower()
    text = re.sub(r"['\u2019`]", '', text).replace('&', ' and ')
    return re.findall(r'[^\W_]+', text)


def run_end(have, want):
    """Where `want` ends in the words `have`, or 0. Compared run together,
    so 'BrattySis' and 'Bratty Sis' are one name, but only from the start
    of a word to the end of one: 'Bang' is not in 'Gangbang'."""
    target = ''.join(want)
    if not target:
        return 0
    for start in range(len(have)):
        joined = ''
        for end in range(start, len(have)):
            joined += have[end]
            if joined == target:
                return end + 1
            if not target.startswith(joined):
                break
    return 0


def _date(y, m, d):
    try:
        return datetime.date(int(y), int(m), int(d))
    except ValueError:
        return None


def dates_in(text):
    """Every date a name could mean. Release names write YY.MM.DD, and a
    few DD.MM.YY or MM.DD.YY."""
    out = {_date(*m.groups()) for m in FULL_DATE_RE.finditer(text)}
    for m in SHORT_DATE_RE.finditer(FULL_DATE_RE.sub(' ', text)):
        a, b, c = m.groups()
        out |= {_date('20' + a, b, c), _date('20' + c, b, a),
                _date('20' + c, a, b)}
    today = datetime.date.today() + datetime.timedelta(days=31)
    return {d for d in out if d and d <= today}


def before_tags(text):
    """A release name up to its first tag: what follows is more tags and
    the group ('Title.XXX.DVDRip.XviD-GROUP')."""
    found = mapping.RELEASE_JUNK_RE.search(text)
    return text[:found.start()] if found and found.start() > 3 else text


def core(title):
    """Title words without the article, which ThePornDB may write last
    ('Desires of Roxanne Rae, the')."""
    if len(title) > 1 and title[0] in ('the', 'a', 'an'):
        return title[1:]
    if len(title) > 1 and title[-1] in ('the', 'a', 'an'):
        return title[:-1]
    return title


class Name(object):
    """What a match request calls the file."""

    def __init__(self, hints):
        path = mapping.text_of(mapping.hint(hints, mapping.FILE_KEYS))
        path = path.replace('\\', '/')
        title = mapping.text_of(mapping.hint(hints, mapping.TITLE_KEYS))
        stem = mapping.file_stem(path)
        self.texts = [t for t in (stem, title) if t.strip()]
        self.word_lists = [words(t) for t in self.texts]
        # The folder says the site often enough ('Vixen [Scenes]/...').
        self.all_lists = self.word_lists + [words(p) for p in path.split('/')[:-1]]
        self.dates = set()
        for text in self.texts:
            self.dates |= dates_in(text)
        self.years = {int(y) for t in self.texts for y in YEAR_RE.findall(t)}
        try:
            self.years.add(int(mapping.hint(hints, mapping.YEAR_KEYS)))
        except (TypeError, ValueError):
            pass
        # The name with its brackets, year and release tags off: a full-length
        # movie's file is often nothing but its title.
        self.bare = [core(words(YEAR_RE.sub(' ', DISC_RE.sub(
            ' ', BRACKETS_RE.sub(' ', before_tags(t)))))) for t in self.texts]
        # 'Title.XXX.DVDRip': release names add XXX to a title without one.
        self.plain = [[w for w in b if w != 'xxx'] for b in self.bare]


def _site_names(site, *blocks):
    out = [site.get('name'), site.get('short_name')] if not blocks else [
        site[b].get('name') for b in blocks if isinstance(site.get(b), dict)]
    return [w for w in (words(n) for n in out if n) if len(''.join(w)) >= 3]


class Evidence(object):
    """What of one result is in the name."""

    def __init__(self, name, row):
        site = row.get('site') if isinstance(row.get('site'), dict) else {}
        self.site = any(run_end(have, w) for w in _site_names(site)
                        for have in name.all_lists)
        self.network = any(run_end(have, w)
                           for w in _site_names(site, 'parent', 'network')
                           for have in name.all_lists)

        self.person = self.first_name = False
        people = set()
        for who in row.get('performers') or []:
            if not isinstance(who, dict):
                continue
            parent = who.get('parent') if isinstance(who.get('parent'), dict) else {}
            for person in {who.get('name'), parent.get('name')}:
                w = words(person)
                people.add(''.join(w))
                if not w or len(''.join(w)) < 4:
                    continue
                if any(run_end(have, w) for have in name.all_lists):
                    if len(w) > 1:
                        self.person = True
                    else:
                        self.first_name = True

        title = core(words(row.get('title') or row.get('name')))
        self.title = self.partial = self.whole = False
        self.telling = 0
        # A scene titled with its performer's name: a file called only that
        # could be any of theirs.
        if title and ''.join(title) not in people:
            telling = [w for w in title if w not in SMALL_WORDS]
            for have in name.word_lists:
                end = run_end(have, title)
                # 'Strip' is not 'Strip 2': a number right after the title
                # that isn't a year or a date makes it another one.
                if end and not (end < len(have)
                                and re.match(r'^\d{1,2}$', have[end])
                                and not re.match(r'^\d+$', title[-1])
                                and not (end + 1 < len(have)
                                         and have[end + 1].isdigit())):
                    self.title = self.title or bool(
                        telling and len(''.join(title)) >= 6)
                hits = sum(w in have for w in telling)
                numbers = [w for w in telling if w.isdigit()]
                if (len(telling) >= 3 and hits >= 0.75 * len(telling)
                        and all(n in have for n in numbers)):
                    self.partial = True
            self.whole = len(title) > 1 and any(
                ''.join(b) == ''.join(title) for b in name.bare + name.plain)
            self.telling = len(telling)

        found = mapping.date_of(row)[:10].split('-')
        date = _date(*found) if len(found) == 3 and all(
            p.isdigit() for p in found) else None
        self.date = self.off = self.year = False
        if date and name.dates:
            self.date = any(abs((date - d).days) <= DATE_SLACK
                            for d in name.dates)
            self.off = not self.date
        elif date and name.years:
            self.off = all(abs(date.year - y) > 1 for y in name.years)
            self.year = not self.off

    def certain(self):
        """Sure whatever else ThePornDB offers."""
        titled = self.title or self.whole
        who = self.site or self.person
        if self.date:
            return titled or (self.partial and who) or (
                self.site and (self.person or self.first_name))
        if self.off:
            # Re-released under another date, or a wrong date in the name:
            # everything else has to be right.
            return self.title and self.site and (
                self.person or not self.whole)
        return bool(self.whole or (self.title and (who or self.network))
                    or (self.title and self.year and self.telling > 1)
                    or (self.partial and self.site and self.person))

    def likely(self):
        """Sure if it is the only result this can be said of: two scenes of
        one site on one day, or of one performer on one site, can't be told
        apart by these."""
        if self.date:
            return self.site or self.person
        return not self.off and self.site and (self.person or self.first_name)

    def nothing(self):
        return not (self.title or self.whole or self.partial or self.site
                    or self.person or self.date)

    def rank(self):
        return (8 * self.date + 6 * (self.title or self.whole) + 4 * self.site
                + 3 * self.person + 2 * self.partial + self.first_name
                + self.network - 6 * self.off)


def judge(rows, hints):
    """[(row, sure)], the sure ones first and each kind best first; as
    ThePornDB had them where nothing tells them apart."""
    name = Name(hints)
    seen = [(row, Evidence(name, row)) for row in rows if isinstance(row, dict)]
    certain = [ev for _, ev in seen if ev.certain()]
    likely = [ev for _, ev in seen if ev.likely()]
    out = []
    for row, ev in seen:
        sure = ev.certain() or (not certain and likely == [ev])
        out.append((row, sure, ev.rank()))
    out.sort(key=lambda x: (not x[1], -x[2]))
    return [(row, sure) for row, sure, _ in out]


def scores(judged):
    """A score for each (row, sure), never rising down the list."""
    out, sures, guesses = [], 0, 0
    for _, sure in judged:
        if sure:
            out.append(max(SURE_FLOOR, SURE_TOP - sures))
            sures += 1
        else:
            out.append(max(0, GUESS_TOP - guesses))
            guesses += 1
    return out


def for_request(items, hints):
    """The results to answer with: an automatic match gets only sure ones,
    since Plex would apply a guess. Fix Match lists them all."""
    if truthy(hints.get('manual')):
        return items
    if config.sure_only:
        items = [i for i in items if i.get('score', 0) >= SURE_FLOOR]
    return items[:config.max_results]


def fits(row, hints):
    """Whether an id Plex kept on the item still belongs to it.
    True, False, or None when the name doesn't say."""
    ev = Evidence(Name(hints), row)
    if ev.certain() or ev.likely():
        return True
    return False if ev.off and ev.nothing() else None
