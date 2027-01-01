# tpdb-provider

A Plex metadata provider for ThePornDB: scenes, movies and JAV, matched from your filenames.

It replaces [ThePornDB.bundle](https://github.com/ThePornDatabase/ThePornDB.bundle) on Plex Media Server 1.43.0 and later, where metadata agents run as HTTP services instead of plug-ins. The bundle's matching, preferences and field mapping carry over, so libraries behave the way they did. It just runs next to Plex instead of inside it.

[![Build](https://img.shields.io/github/actions/workflow/status/o51r15/ThePornDB-Provider/build.yml?label=build)](https://github.com/o51r15/ThePornDB-Provider/actions)
[![GHCR](https://img.shields.io/badge/ghcr.io-tpdb--provider-blue?logo=docker&logoColor=white)](https://github.com/o51r15/ThePornDB-Provider/pkgs/container/tpdb-provider)
[![License: MIT](https://img.shields.io/badge/license-MIT-green.svg)](LICENSE)

## Why

Plex removed plug-ins from the server years ago but kept legacy agents like the bundle running until it had a replacement. PMS 1.43.0 is that replacement: custom metadata providers, using [the same API as Plex's own agents](https://forums.plex.tv/t/announcement-custom-metadata-providers/934384). The same release hides legacy agents when you create a library, and Plex has said it plans to remove them from new server releases in 2026. This is the bundle moved to the new API before that happens.

## What it does

Plex sends a match request with whatever it knows about a file: filename, title, year, sometimes a hash. The provider cleans that up, passes it to ThePornDB's `parse` endpoint, and returns the scene or movie with its real title, studio, release date, runtime, cast with headshots, genres, poster and background, trailer, and site, parent and network collections.

One container serves four providers on separate paths, so one deployment covers a scene library, a movie library and, if you want it, JAV. Nothing leaves your network except the calls to ThePornDB.

## Features

- `/scenes` and `/movies` work like the bundle's Scenes and Movies agents: movie-type libraries, matched on filename, no renaming
- The raw filename goes to ThePornDB's `parse` endpoint, as it did in the bundle. `Site - YYYY-MM-DD - Title`, release-style `Site.YY.MM.DD.stuff` and messier names all work
- An automatic match is answered only when the result fits the filename on site, date, performers or title. Anything less stays unmatched, and Fix Match still lists it
- `/jav` matches on the release code in the name, and never answers with a near one
- Every bundle preference is an environment variable: cleanup regex, score method, custom title format, collection prefixes, oshash matching and collected tagging
- Site, parent and network collections, with optional prefixes, so a movie library still browses by studio
- An optional `/tv` provider that makes each site a show, each release year a season and each scene an episode
- Plex names its match hints differently by library type (`name` and `file` for movies, `title` and `filename` for scenes). The provider reads every spelling it has seen
- A site's scene list is fetched in parallel, 100 per page. For a 4,000-scene site that's 41 requests instead of 201
- The cache is split into four tiers, so a library scan's one-off searches can't push out the site records every scene's collections need. Misses are cached too, duplicate requests are merged, and `/health` shows the counters
- Requests to ThePornDB are paced to stay under its rate limit
- When ThePornDB is down, Plex gets a 503 rather than an empty answer. Plex treats an empty answer as final and writes permanent `local://` stubs
- `/scenes/selftest` makes a real API call and reports which fields came back, and which were missing or empty
- `tools/rename_for_plex.py` renames a library to the form Plex's TV scanner can number, looking each file up on ThePornDB for its real title. Dry run by default
- `tools/rematch_unmatched.py` re-matches items Plex left as `local://` stubs, which no refresh will fix. It's in the image, and dry run by default
- Docker images on GHCR for amd64 and arm64, non-root, with a healthcheck

## Quick start

### Docker Compose

```bash
# 1. Get the compose file
mkdir -p ~/tpdb-provider
curl -o ~/tpdb-provider/docker-compose.yml \
  https://raw.githubusercontent.com/o51r15/ThePornDB-Provider/main/docker-compose.yml

# 2. Add your ThePornDB token
cd ~/tpdb-provider
echo 'TPDB_API_KEY=your-token-here' > .env
echo 'TZ=America/New_York' >> .env

# 3. Start it
docker compose up -d
```

Check it: **http://your-server:8080/scenes** should return a `MediaProvider` document.

To update: `docker compose pull && docker compose up -d`. See [Upgrading to 2.1.0](#upgrading-to-210) first if you're on an older version.

> **Keep it on your LAN.** Plex sends custom providers unauthenticated requests. Plex itself says that's fine for local hosting and advises against a public provider for now.

### Compose file

```yaml
services:
  tpdb-provider:
    image: ghcr.io/o51r15/tpdb-provider:latest   # or pin a version, e.g. :2.1.1
    container_name: tpdb-provider
    restart: unless-stopped
    ports:
      - "8080:8080"
    environment:
      - TZ=America/New_York
    env_file:
      - .env
```

### From source

```bash
git clone https://github.com/o51r15/ThePornDB-Provider.git && cd ThePornDB-Provider
pip install -r requirements.txt
cp .env.example .env                        # add your TPDB_API_KEY
TPDB_API_KEY=... python3 wsgi.py            # dev
gunicorn --bind 0.0.0.0:8080 wsgi:app
```

## Providers

One container, four paths. Register the ones you need as separate providers in Plex.

| Path | Plex library | Model | Filenames | Default |
|---|---|---|---|---|
| `/scenes` | Movie | One scene per item, grouped by site, parent and network collections | Anything, matched on filename | On |
| `/movies` | Movie | One release per item, for full-length titles rather than site scenes | Anything, matched on filename | On |
| `/jav` | Movie | The same, against ThePornDB's JAV collection | The release code (`MEKO-422`); without one, the name as text | Off. Set `TPDB_JAV_ENABLE=true` |
| `/tv` | TV Shows | Site is the show, release year the season, scene the episode | Must carry `S<year>E<MMDD>` | On, but needs a rename pass |

## Plex setup

1. **Settings → Metadata Agents → Add Provider**, and enter `http://your-server:8080/scenes`
2. **Add Agent**, give it a name, and set the provider you just added as **Primary**
3. Create a **Movie** library and pick that agent under **Advanced**

Do the same with `http://your-server:8080/movies` for a library of full-length movies. Each path is its own provider with its own identifier, so the agents don't interfere with each other.

A few things worth knowing:

- **A refresh doesn't re-match.** Items that failed to match are stored as `local://` stubs and stay that way. Only a scan of a file Plex hasn't seen, or a manual **Fix Match**, matches again. After changing provider settings, Fix Match one item to check, then recreate the library.
- **An automatic match gets only sure results.** Plex applies the top result however low its score, so a scene is offered only when its site, date, performers or title are in the file name, and enough of them agree. Anything less leaves the item unmatched. **Fix Match** still lists everything ThePornDB returned.
- **If the new agent isn't in the dropdown,** hard-refresh Plex Web (`Ctrl+Shift+R`). The list is cached in the browser; `GET /system/agents?mediaType=1` on the server shows what's really registered.

## Configuration

Everything is an environment variable. Plex has no settings page for providers, so the bundle's `DefaultPrefs.json` became `.env`.

| Variable | Bundle preference | Default | What it does |
|---|---|---|---|
| `TPDB_API_KEY` | `personal_api_key` | | **Required.** The token from your theporndb.net account settings |
| `TPDB_MOVIES_ENABLE` | | `true` | Serve `/movies` |
| `TPDB_JAV_ENABLE` | | `false` | Serve `/jav` |
| `TPDB_JAV_CODES_ONLY` | | `false` | On `/jav`, answer nothing for a name with no release code, without asking ThePornDB |
| `TPDB_MATCH_BY_FILENAME` | `match_by_filepath_enable` | `true` | Search by the filename rather than Plex's cleaned-up title |
| `TPDB_SURE_MATCHES_ONLY` | | `true` | On an automatic match, answer only with results that fit the file name. `false` goes back to offering whatever ThePornDB returned |
| `TPDB_CLEANUP_ENABLE` | `filepath_cleanup_enable` | `false` | Apply the cleanup regexes before searching |
| `TPDB_OSHASH_ENABLE` | `oshash_matching_enable` | `false` | Leave it off. Plex's own hash makes ThePornDB reject the whole call with a 422 |
| `TPDB_CUSTOM_TITLE_ENABLE` | `custom_title_enable` | `false` | Rewrite item titles |
| `TPDB_COLLECTIONS_FROM_SITE` | `collections_from_site` | `true` | A collection per site. `TPDB_COLLECTIONS_FROM_PARENTS` and `_NETWORKS` (both `true`) and `_TAGS` (`false`) do the same for the others |
| `TPDB_CACHE_TTL` | | `3600` | How long records are cached, in seconds. `0` turns off every tier |
| `TPDB_RATE_REQUESTS` | | `18` | Most requests to ThePornDB in `TPDB_RATE_SECONDS`. It refuses more than about 20 in 10 seconds. `0` turns the limit off |
| `TPDB_RATE_SECONDS` | | `10` | The length of that window |
| `TPDB_RATE_WAIT` | | `12` | The longest one lookup waits for its turn, in seconds. Past that it gets a 503 with a short `Retry-After` |
| `TPDB_SEARCH_CACHE_TTL` | | `600` | Search results. One per file and rarely reused, so kept short |
| `TPDB_SITE_CACHE_TTL` | | `604800` | Site, parent and network records, which every scene reuses |
| `TPDB_NEGATIVE_CACHE_TTL` | | `300` | How long a record ThePornDB doesn't have is remembered |
| `TPDB_MIN_QUERY_LENGTH` | | `2` | Shortest query worth sending |
| `TPDB_LOG_LEVEL` | `logging_level` | `INFO` | `DEBUG` logs the hints Plex sends |

The **[Configuration](https://github.com/o51r15/ThePornDB-Provider/wiki/Configuration)** wiki page has every one, each with the bundle preference it replaces.

## The TV provider

Register `/tv` with a **TV Shows** library and each site becomes a show, each release year a season, and each scene an episode: `2019-01-25` is **S2019E0125**.

It needs your library renamed first. Plex's TV scanner won't give a season or episode to typical scene filenames, so they land in `[Unknown Season]` and never match. That's on Plex's side: the old plug-ins could hook the scanner, and Plex has said there's no plan to allow that in the new API. `tools/rename_for_plex.py` renames a library to the one form the scanner understands, looking each file up on ThePornDB for its real title. It's a dry run unless you tell it otherwise.

If you don't want to rename anything, use `/scenes`. It matches on filename alone, which is why it's the replacement for the bundle's Scenes agent.

[TV Provider and Renaming](https://github.com/o51r15/ThePornDB-Provider/wiki/TV-Provider-and-Renaming) on the wiki has the details.

## Upgrading to 2.1.0

Nothing to change. No identifiers changed, so existing libraries keep working.

Automatic matches are stricter. Before, whatever ThePornDB listed first went on the file, right or not. Now a file with nothing that clearly fits stays unmatched for you to settle with Fix Match. `TPDB_SURE_MATCHES_ONLY=false` brings the old behaviour back.

Upgrading doesn't touch what's already matched, wrong matches included. For one of those, choose Unmatch and then Match in Plex. Items left unmatched can be done in bulk, see [Recovering unmatched items](#recovering-unmatched-items).

If Plex runs on Windows, try that even if you've done it before. Plex sends Windows paths with backslashes, which earlier versions read as part of the name, so most of those files found nothing.

### From before 2.0.0

When ThePornDB can't be reached or rejects a request, the provider now answers **503** instead of an empty container. That's the point of the release: Plex reads an empty container as "this file matches nothing" and records it for good, so an outage used to cost you part of your library. A 503 gets retried.

A filename ThePornDB genuinely can't parse still gets an empty `200`.

If you ran an earlier version, some items may already be stuck as unmatched placeholders. Upgrading stops new ones but doesn't clear old ones. See the next section.

## Recovering unmatched items

A metadata refresh never re-matches, so items Plex stored as `local://` stubs stay that way until something runs matching again. `tools/rematch_unmatched.py` does that in bulk, and it's in the image:

```bash
docker exec tpdb-provider python3 tools/rematch_unmatched.py \
    --plex http://your-plex:32400 --token <your-token>
```

That lists what it would change and changes nothing. Add `--apply` once the list looks right.

It only applies a match when the best candidate clearly beats the runner-up, and lists the rest for you to settle with Fix Match. A file bound to the wrong scene looks finished and never gets looked at again; a stub at least stands out.

[Repairing Unmatched Items](https://github.com/o51r15/ThePornDB-Provider/wiki/Repairing-Unmatched-Items) on the wiki has the full guide.

## Endpoints

Each provider path (`/scenes`, `/movies`, `/jav`, `/tv`) has the same shape: a manifest at the root, `POST /library/metadata/matches`, and `GET /library/metadata/{ratingKey}` with `/children`, `/grandchildren`, `/images` and `/extras`. Each has a `/selftest`, and there's a `/health` at the top level.

GUIDs look like `<identifier>://<type>/<ratingKey>`.

More on the **[Endpoints](https://github.com/o51r15/ThePornDB-Provider/wiki/Endpoints)** page.

## Notes on Plex's provider API

Some of how Plex talks to providers isn't documented, and I found most of it by having things break: paging that arrives as query parameters, nested containers that have to be objects and not arrays, hint names that change with the library type, and a scanner no provider can influence. Those are written up in **[Plex Provider API Notes](https://github.com/o51r15/ThePornDB-Provider/wiki/Plex-Provider-API-Notes)**.

## Docker images

| Tag | Built | Changes? |
|---|---|---|
| `ghcr.io/o51r15/tpdb-provider:dev` | On every push to `main` | Yes, follows the latest commit |
| `ghcr.io/o51r15/tpdb-provider:latest` | On tagged releases | Yes, follows the newest release |
| `ghcr.io/o51r15/tpdb-provider:2.1` | On tagged releases | Yes, follows the newest 2.1.x |
| `ghcr.io/o51r15/tpdb-provider:2.1.1` | For that release | No. Pin to this |

Every tag is built for `linux/amd64` and `linux/arm64`. Image tags have no `v` in front, even though git tags do: `git tag v2.1.1` builds `:2.1.1`. `:dev` is where changes land first and can break.

## Tests

```bash
python3 tests/test_provider.py
python3 tests/test_tv.py
python3 tests/test_rematch.py
python3 tests/test_pacing.py
python3 tests/test_jav.py
python3 tests/test_matching.py
```

ThePornDB is stubbed, so no token is needed. They cover the manifest, every match path, what counts as a sure match, paging by query parameter and by header, the nested container shapes, episode numbering, hint names, hash handling, how upstream failures are classified, and keeping the cache tiers apart. Every one was written for a bug that actually happened against a live Plex server; [CONTRIBUTING.md](CONTRIBUTING.md) has the bar for new ones.

## Documentation

- **[Configuration](https://github.com/o51r15/ThePornDB-Provider/wiki/Configuration)**: every environment variable, with the bundle preference it replaces
- **[Endpoints](https://github.com/o51r15/ThePornDB-Provider/wiki/Endpoints)**: the HTTP side of each provider path
- **[TV Provider and Renaming](https://github.com/o51r15/ThePornDB-Provider/wiki/TV-Provider-and-Renaming)**: why `/tv` needs renamed files, and the renamer
- **[Repairing Unmatched Items](https://github.com/o51r15/ThePornDB-Provider/wiki/Repairing-Unmatched-Items)**: the bulk re-match tool, for libraries left full of placeholders
- **[Plex Provider API Notes](https://github.com/o51r15/ThePornDB-Provider/wiki/Plex-Provider-API-Notes)**: undocumented behaviour, found the hard way
- **[Troubleshooting](https://github.com/o51r15/ThePornDB-Provider/wiki/Troubleshooting)**: start here when nothing matches

Outside this repo: Plex's [metadata providers API](https://developer.plex.tv/pms/), the spec this follows, and [ThePornDB](https://theporndb.net/), where the data comes from.

## Requirements

- **Plex Media Server 1.43.0 or later.** Custom metadata providers don't exist before that
- **A ThePornDB API token** from your account settings at [theporndb.net](https://theporndb.net/)
- **Docker**, or **Python 3.9+** to run from source
- Plex has to be able to reach the service over the network

## Related projects

More tools for Plex, Sonarr, Radarr and home servers are on [projects.sickbot.org](https://projects.sickbot.org/).

## Contributing

Bug reports are the most useful thing you can send, and so are corrections to the API notes. [CONTRIBUTING.md](CONTRIBUTING.md) covers what to put in an issue, how to run the tests, and the rules worth knowing before changing behaviour, mainly that an upstream failure must never become an empty `200`. [CODE_OF_CONDUCT.md](CODE_OF_CONDUCT.md) applies here.

## License

The code written for this project is [MIT](LICENSE). The matching logic, preferences and field mapping were ported from [ThePornDB.bundle](https://github.com/ThePornDatabase/ThePornDB.bundle), which has no license of its own, so the MIT grant doesn't extend to anything its authors hold. [NOTICE](NOTICE) has the details. This is an independent project, not affiliated with Plex or ThePornDB.
