"""Check that trainers can still be found and downloaded from FLiNG (run daily by CI).

Usage: python tools/check_fling.py [folder with another fling.py]   (the Decky plugin's py_modules)

FLiNG has no API, so a change to its pages can stop every download. This does what the app does for
a few well-known games, but only reads the first bytes of each trainer. It fails when a step works
for none of them (one game's page being different is not an outage).
"""

import os
import sys
import time

if len(sys.argv) > 1:
    sys.path.insert(0, sys.argv[1])
    import fling
else:
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    from autocheatdeck import fling

GAMES = ("Cyberpunk 2077", "Hogwarts Legacy", "Stellar Blade")
ATTEMPTS = 3
RETRY_DELAY = 60  # seconds; a short outage of the site shouldn't send an alarm


def check(name: str) -> str:
    """"" if the game's newest trainer can be downloaded, else what went wrong."""
    try:
        page = next((r for r in fling.search(name) if r["title"].lower() == name.lower() + " trainer"), None)
        if not page:
            return "search didn't find it"
        versions = fling.list_versions(page["url"])["versions"]
        if not versions:
            return "no downloads found on {}".format(page["url"])
        with fling._get(versions[0]["url"], referer=page["url"]) as response:
            start = response.read(2)
        return "" if start in (b"MZ", b"PK") else "the download is not an exe or zip: {!r}".format(start)
    except Exception as e:  # any failure is what this looks for
        return "{}: {}".format(type(e).__name__, e)


def main() -> None:
    for attempt in range(ATTEMPTS):
        if attempt:
            time.sleep(RETRY_DELAY)
        problems = {name: check(name) for name in GAMES}
        for name, problem in problems.items():
            print("{}: {}".format(name, problem or "ok"), flush=True)
        if not all(problems.values()):
            return
    sys.exit("No trainer could be downloaded from FLiNG. Its pages may have changed: see fling.py.")


if __name__ == "__main__":
    main()
