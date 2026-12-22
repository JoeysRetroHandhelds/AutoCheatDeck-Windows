"""Search and download trainers from flingtrainer.com."""

import hashlib
import html
import os
import re
import shutil
import urllib.error
import urllib.parse
import urllib.request
import zipfile

from . import tls

BASE_URL = "https://flingtrainer.com"
ALLOWED_HOSTS = {"flingtrainer.com", "www.flingtrainer.com"}
USER_AGENT = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AutoCheatDeck-Windows"
MAX_DOWNLOAD_BYTES = 200 * 1024 * 1024
MAX_EXTRACTED_BYTES = 1024 * 1024 * 1024

_LINK = re.compile(r'<a\s((?:[^>"]|"[^"]*")*)>([^<]*)</a>')
_ATTRIBUTE = re.compile(r'([\w-]+)\s*=\s*"([^"]*)"')
_TRAINER_URL = re.compile(r"https://flingtrainer\.com/trainer/[^\"#]+/")
_DOWNLOAD_URL = re.compile(r"https://flingtrainer\.com/downloads/[^\"]+")
_LAST_UPDATED = re.compile(r"Last Updated:\s*([0-9.]+)")


def _check_url(url: str) -> str:
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme != "https" or parsed.hostname not in ALLOWED_HOSTS:
        raise ValueError("URL not allowed: {}".format(url))
    return url


def _get(url: str, referer: str | None = None) -> urllib.request.addinfourl:
    headers = {"User-Agent": USER_AGENT}
    if referer:
        headers["Referer"] = referer
    request = urllib.request.Request(_check_url(url), headers=headers)
    response = tls.open_url(request, ALLOWED_HOSTS)
    try:
        _check_url(response.geturl())
    except ValueError:
        response.close()
        raise
    return response


def _fetch_text(url: str) -> str:
    with _get(url) as response:
        return response.read().decode("utf-8", errors="replace")


def _links(page: str) -> list[tuple[dict[str, str], str]]:
    """Every text link as (attributes, text). Attributes are looked up by name because the site
    changes their order."""
    return [({name.lower(): html.unescape(value) for name, value in _ATTRIBUTE.findall(attributes)},
             html.unescape(text).strip()) for attributes, text in _LINK.findall(page)]


def parse_search(page: str) -> list[dict]:
    results: list[dict] = []
    seen: set[str] = set()
    for attributes, title in _links(page):
        url = attributes.get("href", "")
        # Results are marked rel="bookmark"; the sidebar's popular and recent trainers aren't.
        if "bookmark" not in attributes.get("rel", "").split() or not _TRAINER_URL.fullmatch(url):
            continue
        if url in seen or not title:
            continue
        seen.add(url)
        results.append({"url": url, "title": title})
    return results


def parse_trainer_page(page: str) -> dict:
    versions = [
        {"url": attributes["href"], "title": attributes.get("title", "").strip() or text}
        for attributes, text in _links(page)
        if "attachment-link" in attributes.get("class", "").split()
        and _DOWNLOAD_URL.fullmatch(attributes.get("href", ""))
    ]
    updated = _LAST_UPDATED.search(page)
    return {"versions": versions, "lastUpdated": updated.group(1) if updated else None}


_SYMBOLS = re.compile(r"[\u2122\u00ae\u00a9]")  # (TM) (R) (C)
_BRACKETS = re.compile(r"\s*[(\[][^)\]]*[)\]]")
_EDITION = re.compile(
    r"[\s:\-\u2013\u2014]*\b(?:(?:Digital\s+)?(?:Definitive|Deluxe|Complete|Ultimate|Gold|Premium|Standard|"
    r"Enhanced|Anniversary|Special|Collector'?s|Game\s+of\s+the\s+Year|GOTY)(?:\s+Edition)?|GOTY|Edition)\s*$",
    re.I)
_SUBTITLE = re.compile(r"\s*(?::|\s[\-\u2013\u2014]\s).*$")


def _without_edition(name: str) -> str:
    """The name without symbols, brackets and edition labels."""
    cleaned = _BRACKETS.sub("", _SYMBOLS.sub("", name)).replace("\u2019", "'")
    while True:
        shorter = _EDITION.sub("", cleaned).strip()
        if shorter == cleaned or not shorter:
            break
        cleaned = shorter
    return re.sub(r"\s+", " ", cleaned).strip(" -:\u2013\u2014")


def search_queries(name: str) -> list[str]:
    """What to search FLiNG for, best first: the store's name, then cleaned-up forms of it.

    Store names carry symbols and edition labels FLiNG's titles don't ("DOOM Eternal (TM) -
    Deluxe Edition"), so a search for the exact name often finds nothing. The last try drops a
    subtitle, which can match a related game; the user picks from the results anyway.
    """
    cleaned = _without_edition(name)
    queries = [name.strip(), cleaned, _SUBTITLE.sub("", cleaned).strip()]
    unique: list[str] = []
    for query in queries:
        if query and query.lower() not in (q.lower() for q in unique):
            unique.append(query)
    return unique


def search(name: str) -> list[dict]:
    """Search FLiNG, retrying with cleaned-up names until something is found (at most 4 requests)."""
    for query in search_queries(name):
        results = parse_search(_fetch_text("{}/?{}".format(BASE_URL, urllib.parse.urlencode({"s": query}))))
        if results:
            return results
    return _page_by_name(_without_edition(name))


def _page_by_name(name: str) -> list[dict]:
    """The trainer page at the address FLiNG would give this game. Its search misses some games it
    does have ("The Last of Us Part I")."""
    slug = re.sub(r"[^a-z0-9]+", "-", name.lower().replace("'", "")).strip("-")
    if not slug:
        return []
    url = "{}/trainer/{}-trainer/".format(BASE_URL, slug)
    try:
        found = parse_trainer_page(_fetch_text(url))["versions"]
    except urllib.error.HTTPError as e:
        if e.code != 404:
            raise
        found = []
    return [{"url": url, "title": name + " Trainer"}] if found else []


# Editions that are often a separate build of the game, with a trainer of their own.
_SEPARATE_BUILD = re.compile(r"\b(Definitive|Enhanced|Anniversary|Special)\b", re.I)


def _plain(title: str) -> str:
    return re.sub(r"[\W_]+", "", title.replace("&", "and").casefold())


def exact_match(name: str, results: list[dict]) -> dict | None:
    """The one search result that is clearly this game's trainer, or None if that isn't certain."""
    names = [name]
    if not _SEPARATE_BUILD.search(name):
        names.append(_without_edition(name))  # but never without a subtitle: that's another game
    for candidate in names:
        wanted = _plain(candidate)
        found = [r for r in results if _plain(re.sub(r"\s+Trainer$", "", r["title"], flags=re.I)) == wanted]
        if wanted and found:
            return found[0] if len(found) == 1 else None
    return None


def list_versions(page_url: str) -> dict:
    return parse_trainer_page(_fetch_text(page_url))


def _find_exe(directory: str) -> str | None:
    for root, _dirs, files in os.walk(directory):
        for name in sorted(files):
            if name.lower().endswith(".exe"):
                return os.path.join(root, name)
    return None


def file_name(url: str) -> str:
    """The last part of the URL's path, decoded. Split after decoding, so an encoded slash or
    backslash (%2F, %5C) can't lead outside the trainer's folder."""
    return re.split(r"[\\/]", urllib.parse.unquote(urllib.parse.urlparse(url).path))[-1]


def older_dir(target_dir: str) -> str:
    """Where the trainer that target_dir's replaced is kept."""
    return target_dir + ".older"


def swap_older(target_dir: str) -> None:
    """Put the kept trainer back in target_dir, and keep the current one in its place."""
    older, current = older_dir(target_dir), target_dir + ".swap"
    shutil.rmtree(current, ignore_errors=True)
    try:
        if os.path.isdir(target_dir):
            os.rename(target_dir, current)
    except OSError:
        raise ValueError("Close the trainer before replacing it.")
    try:
        os.rename(older, target_dir)
    except OSError:
        if os.path.isdir(current):
            os.rename(current, target_dir)
        raise
    if os.path.isdir(current):
        os.rename(current, older)


def download(download_url: str, page_url: str, target_dir: str, keep_older: bool = False) -> dict:
    """Download a trainer into target_dir (replacing its contents) and return the exe path. With
    keep_older the trainer it replaces is kept in older_dir."""
    _check_url(page_url)
    os.makedirs(os.path.dirname(target_dir), exist_ok=True)
    tmp_path = target_dir + ".part"
    try:
        with _get(download_url, referer=page_url) as response:
            final_name = file_name(response.geturl())
            digest = hashlib.sha256()
            size = 0
            with open(tmp_path, "wb") as out:
                while chunk := response.read(64 * 1024):
                    size += len(chunk)
                    if size > MAX_DOWNLOAD_BYTES:
                        raise ValueError("Download too large")
                    digest.update(chunk)
                    out.write(chunk)
    except BaseException:
        if os.path.exists(tmp_path):
            os.remove(tmp_path)
        raise

    # Set the current trainer aside instead of deleting it: on Windows the rename fails while the
    # trainer is running, and it can be put back if the new download turns out to be unusable.
    previous = target_dir + ".previous"
    if os.path.exists(previous):
        shutil.rmtree(previous)
    if os.path.isdir(target_dir):
        try:
            os.rename(target_dir, previous)
        except OSError:
            os.remove(tmp_path)
            raise ValueError("Close the trainer before replacing it.")

    try:
        with open(tmp_path, "rb") as f:
            magic = f.read(4)
        os.makedirs(target_dir)

        if magic.startswith(b"PK"):
            with zipfile.ZipFile(tmp_path) as archive:
                root = os.path.realpath(target_dir)
                for member in archive.namelist():
                    dest = os.path.realpath(os.path.join(target_dir, member))
                    if not dest.startswith(root + os.sep):
                        raise ValueError("Unsafe path in archive: {}".format(member))
                if sum(info.file_size for info in archive.infolist()) > MAX_EXTRACTED_BYTES:
                    raise ValueError("Trainer archive unpacks too large")
                archive.extractall(target_dir)
            exe_path = _find_exe(target_dir)
            if exe_path is None:
                raise ValueError("No .exe found in archive")
        elif magic.startswith(b"MZ"):
            name = final_name if final_name.lower().endswith(".exe") else "trainer.exe"
            exe_path = os.path.join(target_dir, name)
            shutil.move(tmp_path, exe_path)
        else:
            raise ValueError("Downloaded file is not an exe or zip")
    except BaseException:
        shutil.rmtree(target_dir, ignore_errors=True)
        if os.path.isdir(previous):
            os.rename(previous, target_dir)
        raise
    finally:
        if os.path.exists(tmp_path):
            os.remove(tmp_path)
    if keep_older and os.path.isdir(previous):
        shutil.rmtree(older_dir(target_dir), ignore_errors=True)
        try:
            os.rename(previous, older_dir(target_dir))
        except OSError:  # the new trainer is in place; only going back won't be possible
            pass
    shutil.rmtree(previous, ignore_errors=True)

    return {"path": exe_path, "sha256": digest.hexdigest(), "size": size, "exeSha256": file_sha256(exe_path)}


def file_sha256(path: str) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as f:
        while chunk := f.read(1024 * 1024):
            digest.update(chunk)
    return digest.hexdigest()
