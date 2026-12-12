# Contributing

Bug reports and corrections are the most useful thing you can send. Most of
what this provider knows about Plex's API was learned from failures against a
live server, so if you hit behaviour the docs get wrong, I'd rather know.

## Before opening an issue

```bash
curl -s http://your-server:8080/health | python3 -m json.tool
curl -s http://your-server:8080/scenes/selftest | python3 -m json.tool
```

Neither contains your token — `/health` reports only whether `TPDB_API_KEY`
is *set* — so both are safe to paste.

Include those, your Plex version, the library type and the agent it uses. For
a matching problem, set `TPDB_LOG_LEVEL=DEBUG` and include the line showing
the hints Plex actually sent; they are rarely what you'd expect from the
filename.

## Development setup

```bash
git clone https://github.com/o51r15/ThePornDB-Provider.git
cd ThePornDB-Provider
pip install -r requirements.txt
cp .env.example .env            # add your TPDB_API_KEY
TPDB_API_KEY=... python3 wsgi.py
```

## Tests

```bash
python3 tests/test_provider.py
python3 tests/test_tv.py
python3 tests/test_rematch.py
```

Upstream is stubbed, so no API token is needed.

**Every test here was written against a bug that actually happened.** That is
the bar for new ones: if you're fixing something, add the test that would have
caught it, and confirm it fails before your fix. Plain `unittest` — please
don't add a framework.

## Things worth knowing before you change behaviour

These are the constraints that shaped the design. Changing them is fine, but
know what you're trading.

**Never turn an upstream failure into an empty success.** Plex reads an empty
container as authoritative — this file matches nothing — and writes a
`local://` stub. Those are permanent: a refresh re-fetches metadata for
already-matched items and never re-runs matching. `tpdb.get_json` returns
`None` for a 404 and raises `UpstreamUnavailable` for everything else.

**A 400 or 422 is our bug, not an answer.** It is not evidence that the file
is unmatchable. Treating all 4xx as "answered" is how the oshash regression
destroyed 4,222 of 4,223 lookups, each one becoming a confident "no match".

**The retry loop runs on a miss, never on an outage.** `search_scenes` trims
trailing words and retries. If an unanswered call were flattened into an empty
list again, that loop would fire three more queries at a failing service —
twelve upstream requests per file, measured.

**Cache entries are charged to a tier.** A scene library's parse queries are
one key per file with no reuse; `/sites` records are a few dozen and shared by
every scene in that site. In one flat pool the first evicts the second
continuously. Put new lookups in the tier that matches their reuse, not
whichever is convenient.

**One gunicorn worker, many threads.** The cache and the single-flight lock
are in-process; a second worker is a second cache.

**Your token never reaches a log line or a response** at any level.

## Style

Plain Python, standard library where it will do, no new runtime dependency
without a reason worth stating in the PR.

Docstrings explain *why* a thing is the way it is, especially when it looks
wrong. Most of the non-obvious code here exists because Plex does something
undocumented, and the comment saying so is the point.

Keep commits focused, and write the subject in the imperative.

## Scope

This provider serves ThePornDB metadata to Plex. Out of scope: other metadata
sources, anything that writes to your media files, and provider-side
authentication until Plex's API supports it.

`tools/rename_for_plex.py` and `tools/rematch_unmatched.py` both change
things, so both are dry-run by default. Keep it that way.

## License

Contributions are accepted under the [MIT License](LICENSE).
