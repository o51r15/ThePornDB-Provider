<!--
Thanks for sending this. Delete any section that doesn't apply —
a three-line fix doesn't need a filled-in form.
-->

## What this changes

<!-- One or two sentences. What was wrong, or what's new. -->

## The symptom it fixes

<!--
For a bug fix: what you actually saw. The Plex-side behaviour, a log line,
a wrong response — whatever sent you looking. Skip for a new feature.
-->

## How you reproduced it

<!--
Enough that I can see it too: the filename, the provider path, the
endpoint, the Plex version. `/health` and `/scenes/selftest` output are
safe to paste — neither contains your token.
-->

## Checklist

- [ ] `python3 tests/test_provider.py`, `tests/test_tv.py` and
      `tests/test_rematch.py` pass
- [ ] A test was added that fails without this change, if it's a bug fix
- [ ] No new runtime dependency, or the PR says why one is needed
- [ ] `TPDB_API_KEY` still never reaches a log line or a response
- [ ] An upstream failure still returns 503, never an empty 200
- [ ] A 400/422 is still treated as "our request is wrong", not as
      "this file matches nothing"
- [ ] Cache entries are charged to a sensible tier — one-shot keys must
      not be able to evict `/sites` records

## Anything else

<!--
Trade-offs you made, things you weren't sure about. "I don't love this
but it works" is a useful thing to say.
-->
