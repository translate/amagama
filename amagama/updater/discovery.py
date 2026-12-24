#
# Copyright (C) amaGama contributors.
#
# This file is part of amaGama. It is distributed under the GPL3 or
# later license. See the LICENSE file for a copy of the license and
# the AUTHORS.md file for copyright and authorship information.


"""Repositories with committed translations, found by the localisation
configuration they commit, for review.

GitHub's code search finds the configuration files. It needs a token, allows
10 requests a minute (a workflow's token about one) and gives at most 1,000
results a query, so a query is split by file size until each part is under
that. The repositories' stats then select which are kept, and a signal's
resolver turns each into blocks.
"""

import base64
import datetime
import http.client
import json
import re
import ssl
import time
import urllib.error
import urllib.parse
import urllib.request

import spdx_license_list

from amagama.licences import UNREAD, Inferred, infer_licence
from amagama.updater import (crowdin, generate, inlang, l10ntoml, lingui, linguas, localazy,
                              phrase, transifex, wlc)
from amagama.updater.fetchers import (TIMEOUT, TRANSIENT_STATUSES, USER_AGENT, FetchError,
                                      rate_limit_wait, retrying, urlopen)
from amagama.updater.generate import normal_url

SEARCH = "https://api.github.com/search/code"
ISSUES = "https://api.github.com/search/issues"
GRAPHQL = "https://api.github.com/graphql"
REPOS = "https://api.github.com/repos"
# GitHub's licence of a licence file it couldn't classify.
UNCLASSIFIED = "NOASSERTION"
# Code search's most results a query, and per page.
CAP = 1000
PAGE = 100
# Code search indexes files under 384 KB.
MAX_SIZE = 384 * 1024
# Where code search's size parts start: configuration files are small, and
# halving 384 KB down to them costs a request each time.
SIZES = (0, 64, 128, 256, 512, 1024, 2048)

# Each signal: its code search query and the resolver writing its blocks.
SIGNALS = {
    "linguas": {"queries": ["filename:LINGUAS path:po"], "blocks": linguas.blocks},
    "crowdin": {"queries": ["filename:crowdin.yml -path:.github", "filename:crowdin.yaml -path:.github",
                            "filename:.crowdin.yml -path:.github"],
                # Opened by the account that set up Crowdin's GitHub integration.
                "bot_prs": ['"New Crowdin updates" in:title'],
                "blocks": crowdin.blocks},
    "l10n-toml": {"queries": ["filename:l10n.toml paths"], "blocks": l10ntoml.blocks},
    "lingui": {"queries": ["filename:lingui.config.js", "filename:lingui.config.ts",
                           "filename:.linguirc"],
               "blocks": lingui.blocks},
    "inlang": {"queries": ["filename:settings.json path:project.inlang"], "blocks": inlang.blocks},
    "transifex": {"queries": ["filename:config path:.tx"], "blocks": transifex.blocks},
    "weblate": {"queries": ["filename:.weblate translation"], "blocks": wlc.blocks},
    "localazy": {"queries": ["filename:localazy.json"], "blocks": localazy.blocks},
    "phrase": {"queries": ["filename:.phrase.yml", "filename:.phrase.yaml",
                           "filename:.phraseapp.yml", "filename:.phraseapp.yaml"],
               "blocks": phrase.blocks},
}

# The configuration file of each signal, by which a gone block's repository
# tells where its translations went (gone_notes()).
CONFIGS = {"linguas": linguas.LINGUAS, "crowdin": crowdin.CONFIG, "l10n-toml": l10ntoml.CONFIG,
           "lingui": lingui.CONFIG, "inlang": inlang.CONFIG, "transifex": transifex.CONFIG,
           "weblate": wlc.CONFIG, "localazy": localazy.CONFIG, "phrase": phrase.CONFIG}

FIELDS = ("url stargazerCount pushedAt isArchived isFork licenseInfo { spdxId } description "
          "homepageUrl hasIssuesEnabled isMirror mirrorUrl")

# Hosts of repositories, not of websites: a homepage there that is a
# repository of the same name is the one a mirror copies.
FORGES = ("gitlab.com", "codeberg.org", "bitbucket.org", "framagit.org", "salsa.debian.org",
          "invent.kde.org")
FORGE_PREFIXES = ("gitlab.", "git.", "code.")
# A forge's pages that aren't repositories: /groups/<name>, /-/..., and a
# repository's own pages (Gitea's and Bitbucket's /<owner>/<name>/wiki).
FORGE_PAGES = ("groups", "projects", "users", "explore", "-", "wiki", "wikis", "issues", "pulls",
               "src", "tree", "blob", "raw", "releases", "commits")


class RateLimited(FetchError):
    """A GitHub request still rate limited after its retries: unavailable for
    now, not broken."""

    def __init__(self, message, status=None):
        super(RateLimited, self).__init__(message, status, transient=True)


def _message(error):
    """An HTTP error's body, lowercased, or "" if it can't be read."""
    try:
        return error.read().decode("utf-8", "replace").lower()
    except (OSError, ValueError, http.client.HTTPException):
        return ""


# The rate limits GitHub's last responses gave, by API path: (requests
# remaining, its reset in seconds since 1970). A token's limit is shared by
# every process using it, so searches pace by it (#4162).
LIMITS = {}
# The longest a search waits for its limit's reset: a search's resets every
# minute.
LIMIT_WAIT = 120


def _note_limit(url, headers):
    """Record the rate limit a response to url gave in its headers."""
    remaining, reset = headers.get("X-RateLimit-Remaining", ""), headers.get("X-RateLimit-Reset", "")
    if remaining.isdigit() and reset.isdigit():
        LIMITS[urllib.parse.urlsplit(url).path] = (int(remaining), int(reset))


def limit_wait(url, reserve=0):
    """Seconds to wait before a request to url so its rate limit keeps
    reserve requests for the token's other users: until the reset once no
    more than reserve remain, by the last response's headers; else 0."""
    found = LIMITS.get(urllib.parse.urlsplit(url).path)
    if found is None or found[0] > reserve:
        return 0
    return min(max(found[1] - time.time(), 0) + 1, LIMIT_WAIT)


def github(url, token, data=None, retries=6, wait=60):
    """A GitHub API request's JSON, POSTing data if given; waits out rate
    limits, and retries server errors and timeouts."""
    headers = {"User-Agent": USER_AGENT, "Authorization": "Bearer " + token,
               "Accept": "application/vnd.github+json"}
    body = None if data is None else json.dumps(data).encode("utf-8")
    for attempt in range(retries + 1):
        request = urllib.request.Request(url, data=body, headers=headers)
        try:
            with urlopen(request, timeout=TIMEOUT) as response:
                _note_limit(url, getattr(response, "headers", None) or {})
                return json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            _note_limit(url, e.headers or {})
            # A secondary rate limit can say so only in its message.
            limited = e.code == 429 or (e.code == 403 and (
                "Retry-After" in e.headers or e.headers.get("X-RateLimit-Remaining") == "0"
                or "secondary rate limit" in _message(e)))
            if (limited or e.code >= 500) and attempt < retries:
                time.sleep(rate_limit_wait(e.headers, wait))
                continue
            raise (RateLimited if limited else FetchError)("%s: %s" % (url, e), e.code)
        except (urllib.error.URLError, OSError) as e:
            if attempt < retries:
                time.sleep(wait)
                continue
            raise FetchError("%s: %s" % (url, e))
        except ValueError as e:
            raise FetchError("%s: %s" % (url, e))


def _search(url, token, parts, text, split, pause, get, deadline=None, log=None, reserve=0):
    """(items, whether any part gave only some of its results, or wasn't
    searched) of a GitHub search over parts, in order: text(part) is a part's
    query, and split(part) its halves when it has more than 1,000 results, or
    None if it can't split. It stops before a request once deadline (a
    time.monotonic()) has passed, and when one is still rate limited after
    its retries; log, if given, is told of each request. Requests are pause
    seconds apart at least, and once the token's limit has no more than
    reserve left, wait for its reset (limit_wait()), so other processes
    searching with the token aren't refused."""
    items, incomplete, requests, stopped = [], False, 0, None

    def page(query, number):
        """A page's results, or None once the search has stopped."""
        nonlocal requests, stopped
        if deadline is not None and time.monotonic() >= deadline:
            stopped = "Out of time"
            return None
        limited = limit_wait(url, reserve)
        if deadline is not None and time.monotonic() + max(
                limited, pause if requests else 0) >= deadline:
            # The wait would end past the deadline: stop now, not after it.
            stopped = "Out of time"
            return None
        if limited > (pause if requests else 0):
            if log:
                log("%d searches left of the token's limit: waiting %.0f s for its reset" % (
                    LIMITS[urllib.parse.urlsplit(url).path][0], limited))
            time.sleep(limited)
        elif requests:
            time.sleep(pause)
        requests += 1
        started = time.monotonic()
        try:
            data = get("%s?%s" % (url, urllib.parse.urlencode(
                {"q": query, "per_page": PAGE, "page": number})), token)
        except RateLimited:
            stopped = "Still rate limited"
            return None
        if log:
            log("%s, page %d: %d results (%.0f s)" % (
                query, number, data.get("total_count", 0), time.monotonic() - started))
        return data

    parts = list(parts)
    while parts and not stopped:
        part = parts.pop(0)
        query = text(part)
        data = page(query, 1)
        if data is None:
            parts.insert(0, part)
            break
        first = total = data.get("total_count", 0)
        halves = split(part) if total > CAP else None
        if halves:
            parts[:0] = halves
            continue
        partial = bool(data.get("incomplete_results"))
        found, number = list(data.get("items", [])), 1
        # A part's count can grow as its pages come in, so read on by the
        # latest; a count that moved means GitHub left results out, which
        # narrower parts give (#4070).
        while data.get("items") and number * PAGE < min(total, CAP):
            number += 1
            data = page(query, number)
            if data is None:
                break
            total = max(total, data.get("total_count", 0))
            partial = partial or bool(data.get("incomplete_results"))
            found += data.get("items", [])
        if data is None:
            # Stopped: keep what was read, and leave the part to search.
            items += found
            parts.insert(0, part)
            break
        halves = split(part) if total != first or total > CAP else None
        if halves:
            parts[:0] = halves
            continue
        # A count that moved in a part that can't be split: some missing.
        incomplete = incomplete or partial or total > CAP or total != first
        items += found
    if parts:
        incomplete = True
        if log:
            log("%s: %d parts left, from %s." % (stopped, len(parts), text(parts[0])))
    return items, incomplete


def search(query, token, pause=6, get=github, deadline=None, log=None, reserve=0):
    """(sorted "owner/name" of the repositories with a file query matches,
    whether any part gave only some of its results, or wasn't searched).
    Largest files first: the projects with the most languages, should the
    search run out of time."""
    def split(part):
        low, high = part
        if high <= low:
            return None
        middle = (low + high) // 2
        return [(middle + 1, high), (low, middle)]
    parts = list(zip(SIZES, [size - 1 for size in SIZES[1:]] + [MAX_SIZE]))[::-1]
    items, incomplete = _search(SEARCH, token, parts,
                                lambda part: "%s size:%d..%d" % ((query,) + part), split, pause, get,
                                deadline, log, reserve)
    return sorted({item["repository"]["full_name"] for item in items}), incomplete


def search_prs(query, token, since, until=None, pause=2, get=github, deadline=None, log=None,
               reserve=0):
    """(sorted "owner/name" of the repositories with a pull request matching
    query merged from since to until (default today), whether any part gave
    only some of its results, or wasn't searched). A merge pushes, so the
    stats' last push is at least as recent as the merge."""
    def split(part):
        low, high = part
        if high <= low:
            return None
        middle = low + (high - low) // 2
        return [(low, middle), (middle + datetime.timedelta(days=1), high)]
    items, incomplete = _search(
        ISSUES, token, [(since, until or datetime.date.today())],
        lambda part: "%s is:pr is:merged merged:%s..%s" % (query, part[0].isoformat(),
                                                         part[1].isoformat()),
        split, pause, get, deadline, log, reserve)
    return sorted({item["repository_url"].split("/repos/", 1)[-1] for item in items}), incomplete


def github_name(url):
    """A GitHub repository's "owner/name", from its URL, or None."""
    parts = urllib.parse.urlsplit(url or "")
    path = parts.path.strip("/").removesuffix(".git").split("/")
    return "/".join(path) if parts.hostname == "github.com" and len(path) == 2 and all(path) \
        else None


def stats(names, token, batch=50, pause=1, get=github):
    """{"owner/name": stats} of GitHub repositories, a GraphQL query per
    batch; one that isn't there is left out."""
    names = sorted(names)
    found = {}
    for start in range(0, len(names), batch):
        if start:
            time.sleep(pause)
        part = names[start:start + batch]
        query = "{%s}" % " ".join(
            "r%d: repository(owner: %s, name: %s) {%s}" % (
                number, json.dumps(name.split("/", 1)[0]), json.dumps(name.split("/", 1)[-1]), FIELDS)
            for number, name in enumerate(part))
        data = get(GRAPHQL, token, {"query": query})
        if not data.get("data"):
            raise FetchError("%s: %s" % (GRAPHQL, data.get("errors") or "no data"))
        for number, name in enumerate(part):
            if data["data"].get("r%d" % number):
                found[name] = data["data"]["r%d" % number]
    return found


def licence(repository):
    """A repository's SPDX licence, or None if GitHub detected none.

    GitHub gives the deprecated GPL-3.0 and its like, which SPDX defines as
    GPL-3.0-only: a licence file doesn't say "or later". The project's own
    files may: repositories.blocks() reads them (#3937). A licence file
    GitHub couldn't classify (NOASSERTION: a GPL with an exception, several
    licences) gives the licences.Inferred one infer_licence() reads in its
    text (read_licences()), if any (#4053); licences.UNREAD if the file
    couldn't be read.
    """
    spdx = (repository.get("licenseInfo") or {}).get("spdxId")
    if spdx == UNCLASSIFIED:
        if repository.get("licenceUnread"):
            return UNREAD
        if "inferredLicence" in repository:
            # As read before, kept rather than the text (gitlab.py).
            inferred = repository["inferredLicence"]
            return Inferred(inferred) if inferred else None
        return infer_licence(repository.get("licenceText"))
    if not spdx:
        return None
    listed = spdx_license_list.LICENSES.get(spdx)
    if listed and listed.deprecated_id and spdx + "-only" in spdx_license_list.LICENSES:
        return spdx + "-only"
    return spdx


def unclassified(repository):
    """Whether the forge found a repository's licence file but couldn't
    classify its licence."""
    return (repository.get("licenseInfo") or {}).get("spdxId") == UNCLASSIFIED


def read_licences(repositories, token, pause=1, get=github, log=None):
    """Give each GitHub repository whose licence GitHub couldn't classify the
    text of the licence file it read, as "licenceText", for licence(): a
    request each, pause seconds apart. One whose file can't be read is
    marked "licenceUnread", and log, if given, is told; once one is still
    rate limited after its retries, the rest aren't asked for, and are
    marked so too."""
    requests, limited = 0, None
    for repository in repositories:
        name = github_name(repository["url"])
        if not unclassified(repository) or not name:
            continue
        if limited:
            repository["licenceUnread"] = True
            continue
        if requests:
            time.sleep(pause)
        requests += 1
        try:
            data = get("%s/%s/license" % (REPOS, name), token)
            text = base64.b64decode(data.get("content") or "").decode("utf-8", "replace")
        except RateLimited as e:
            limited = e
            repository["licenceUnread"] = True
            if log:
                left = sum(1 for other in repositories if unclassified(other)) - requests
                log("Still rate limited on %s, so %d more licence files aren't read: %s"
                    % (name, left, e))
            continue
        except (FetchError, ValueError) as e:
            if log:
                log("Licence file of %s not read: %s" % (name, e))
            repository["licenceUnread"] = True
            continue
        repository["licenceText"] = text


def upstream(repository):
    """The repository a GitHub mirror copies, or None.

    GitHub's isMirror and mirrorUrl, where it pulls the mirror, say so,
    whatever its name. Otherwise a project's mirror (GNOME's, Xfce's) says "mirror" or has its
    issues off, and links the repository of the same name elsewhere in its
    description or as its homepage. A homepage, often a website, counts if
    the repository says "mirror" or the homepage is on a forge.
    """
    if repository.get("isMirror") and repository.get("mirrorUrl"):
        parts = urllib.parse.urlsplit(repository["mirrorUrl"].rstrip("/"))
        if parts.scheme in ("http", "https", "git") and parts.hostname not in (None, "github.com"):
            return parts.geturl()
    links = []
    description = repository.get("description") or ""
    mirror = "mirror" in description.lower()
    if mirror or not repository.get("hasIssuesEnabled", True):
        # Not git:// ones: unauthenticated, and often blocked or retired
        # (git.linphone.org, #4173); the GitHub repository is kept instead.
        links += re.findall(r"https?://[^\s,;()<>\[\]]+", description)
        homepage = repository.get("homepageUrl")
        if homepage and (mirror or _forge(urllib.parse.urlsplit(homepage).hostname)):
            links.append(homepage)
    name = repository["url"].rstrip("/").rsplit("/", 1)[-1].lower()
    for link in links:
        parts = urllib.parse.urlsplit(link.rstrip(".").rstrip("/"))
        path = parts.path.strip("/")
        if parts.scheme in ("http", "https") and parts.hostname not in (None, "github.com") \
                and path.removesuffix(".git").rsplit("/", 1)[-1].lower() == name \
                and _repository_link(parts.scheme, parts.hostname, path):
            return "%s://%s/%s" % (parts.scheme, parts.netloc, path)
    return None


def _repository_link(scheme, hostname, path):
    """Whether a link is a repository's, not a web page's: git's, ending in
    .git, or an owner/name path on a forge."""
    if scheme == "git" or path.endswith(".git"):
        return True
    segments = path.split("/")
    return _forge(hostname) and len(segments) >= 2 and not set(segments) & set(FORGE_PAGES)


def _forge(hostname):
    hostname = (hostname or "").lower()
    return hostname in FORGES or hostname.startswith(FORGE_PREFIXES)


def default_pushed_since(today=None):
    """1 January of last year."""
    return datetime.date((today or datetime.date.today()).year - 1, 1, 1)


def renamed(found):
    """{normal_url(): normal_url()s it was asked by} of stats() whose
    repository was asked for by another name or URL: a renamed one answers
    its old name, so its blocks keep their names (#4199)."""
    renames = {}
    for key, repository in found.items():
        asked = normal_url(key if "://" in key else "https://github.com/" + key)
        url = normal_url(repository["url"])
        if asked != url:
            renames.setdefault(url, set()).add(asked)
    return renames


def select(found, min_stars=100, pushed_since=None, licensed=True, existing=(), held=None):
    """(repositories kept, skipped) of stats(): kept are the stats of those
    not archived or forks, with at least min_stars, pushed since the date
    and (if licensed) a licence or a licence file the forge couldn't
    classify (its licence read later, by read_licences()), most stars first; skipped counts the rest,
    {("repositories", reason): count}. A repository found under two names
    is kept once. One of existing (URLs of repositories that already have a
    block) is kept whatever its stats, as a quiet or archived project's
    translations are still of use (#4153); held, a dict if given, gets
    {URL: reason} of those it would have skipped."""
    kept, skipped, seen = [], {}, set()
    existing = {normal_url(url) for url in existing}
    # Every name or URL each repository was asked by (a renamed one answers
    # its old name too), gathered before one is skipped as seen.
    aliases = {}
    for key, repository in found.items():
        aliases.setdefault(normal_url(repository["url"]), set()).update(
            {normal_url(key), normal_url("https://github.com/" + key)})

    def skip(reason):
        skipped["repositories", reason] = skipped.get(("repositories", reason), 0) + 1

    for repository in found.values():
        url = normal_url(repository["url"])
        if url in seen:
            continue
        seen.add(url)
        pushed = repository.get("pushedAt")
        pushed = datetime.date.fromisoformat(pushed[:10]) if pushed else None
        if repository.get("isArchived"):
            reason = "archived"
        elif repository.get("isFork"):
            reason = "fork"
        elif repository.get("stargazerCount", 0) < min_stars:
            reason = "fewer than %d stars" % min_stars
        elif pushed_since and (pushed is None or pushed < pushed_since):
            reason = "not pushed since %s" % pushed_since.isoformat()
        elif licensed and not unclassified(repository) and not licence(repository):
            reason = "no licence file"
        else:
            reason = None
        if reason is None:
            kept.append(repository)
        elif ({url} | aliases[url]) & existing:
            kept.append(repository)
            if held is not None:
                held[repository["url"]] = reason
        else:
            skip(reason)
    kept.sort(key=lambda repository: (-repository.get("stargazerCount", 0), repository["url"].lower()))
    return kept, skipped


# Codeberg's (Gitea's) API, for a repository's stats.
CODEBERG = "codeberg.org"
CODEBERG_API = "https://codeberg.org/api/v1/repos/"


def codeberg_repository(data):
    """A Codeberg repository's stats in the shape select() reads. Gitea gives
    no push date: updated_at, which a change of its settings moves too."""
    licences = data.get("licenses") or []
    return {"url": data.get("html_url"), "stargazerCount": data.get("stars_count", 0),
            "isArchived": bool(data.get("archived")), "isFork": bool(data.get("fork")),
            "pushedAt": data.get("updated_at"), "description": data.get("description"),
            "licenseInfo": {"spdxId": licences[0] if len(licences) == 1 else None}}


def codeberg_get(url):
    """A Codeberg API request's JSON, or None for 404; transient errors are
    tried again (fetchers.retrying), as GitLab's are."""
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT,
                                                   "Accept": "application/json"})

    def attempt():
        try:
            with urlopen(request, timeout=TIMEOUT) as response:
                return json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            if e.code == 404:
                return None
            raise FetchError("%s: %s" % (url, e), e.code, e.headers or {},
                             e.code in TRANSIENT_STATUSES)
        except (urllib.error.URLError, OSError) as e:
            # A network error, not an unknown URL scheme or a bad
            # certificate, as fetchers' requests tell them.
            # Only URLError wraps one: an SSLError's reason is text.
            reason = e.reason if isinstance(e, urllib.error.URLError) else e
            raise FetchError("%s: %s" % (url, e), transient=isinstance(reason, OSError)
                             and not isinstance(reason, ssl.SSLCertVerificationError))
        except ValueError as e:
            raise FetchError("%s: %s" % (url, e))
    return retrying(CODEBERG, attempt)


def repository_path(url, host):
    """The "owner/name" path of a repository's URL on host, or None."""
    parts = urllib.parse.urlsplit(url or "")
    path = parts.path.strip("/").removesuffix(".git")
    return path if (parts.hostname or "").lower() == host and "/" in path else None


def repository_stats(urls, github_token=None, gitlab=None, get=github, codeberg=codeberg_get,
                     pause=1, log=None):
    """{url: stats} for the repositories of urls on GitHub, GitLab.com and
    Codeberg, in the shape select() reads; one on another host, or not there,
    is left out. GitHub's need github_token; GitLab.com's come from gitlab,
    a function of a project's path giving its stats or None (none: left
    out). Codeberg's requests are pause seconds apart (#3481)."""
    found, names = {}, {}
    for url in urls:
        name = github_name(url)
        if name:
            names.setdefault(name, []).append(url)
    if names:
        if not github_token:
            raise FetchError("GitHub's repository stats need a token: set GITHUB_TOKEN.")
        for name, repository in stats(names, github_token, pause=pause, get=get).items():
            for url in names[name]:
                found[url] = repository
    requests = 0
    for url in urls:
        path = repository_path(url, "gitlab.com")
        if path:
            repository = gitlab(path) if gitlab is not None else None
            if repository:
                found[url] = repository
            continue
        path = repository_path(url, CODEBERG)
        if path:
            if requests:
                time.sleep(pause)
            requests += 1
            data = codeberg(CODEBERG_API + path)
            if data:
                found[url] = codeberg_repository(data)
    if log:
        log("Read the stats of %d of %d repositories." % (len(found), len(set(urls))))
    return found


def forge_licences(urls, github_token=None, gitlab=None, stats=None, get=github,
                   codeberg=codeberg_get, pause=1, log=None):
    """{normal_url(): licence()} of urls' repositories on GitHub, GitLab.com
    and Codeberg that have one (repository_stats(); gitlab should give a
    project's licence, as gitlab.licensed() does). stats are those already
    read, by URL; a GitLab one's that left its licence file unread
    (gitlab.licensed() without infer) is read again (#4197). A licence file
    GitHub couldn't classify is read (read_licences()). Without github_token, GitHub's are left out, and log,
    if given, is told how many (#4110)."""
    urls = sorted({url for url in urls if url})
    def uninferred(url, repository):
        return (repository_path(url, "gitlab.com") is not None
                and (repository.get("licenseInfo") or {}).get("spdxId") == UNCLASSIFIED
                and "inferredLicence" not in repository and not repository.get("licenceUnread"))
    found = {url: (stats or {})[url] for url in urls
             if url in (stats or {}) and not uninferred(url, stats[url])}
    missing = [url for url in urls if url not in found]
    if not github_token:
        on_github = {github_name(url) for url in missing} - {None}
        if on_github and log:
            log("%d repositories on GitHub are left without their licence: set GITHUB_TOKEN."
                % len(on_github))
        missing = [url for url in missing if not github_name(url)]
    if missing:
        found.update(repository_stats(missing, github_token, gitlab, get=get, codeberg=codeberg,
                                      pause=pause, log=log))
    if github_token:
        # A repository under two URLs is read once, and its licence given to
        # both.
        unique = {}
        for url, repository in found.items():
            if github_name(url):
                unique.setdefault(github_name(url).lower(), repository)
        read_licences(list(unique.values()), github_token, pause, get, log)
        for url, repository in found.items():
            if github_name(url):
                read = unique[github_name(url).lower()]
                for key in ("licenceText", "licenceUnread"):
                    if key in read:
                        repository[key] = read[key]
    licences = {}
    for url, repository in found.items():
        detected = licence(repository)
        if detected is not None:
            licences[normal_url(url)] = detected
    return licences


def gone_notes(names, written, sources=(), tree=None, pause=1):
    """{name: [note]} of why the blocks names, gone since the last run, may
    have gone, for the report (#4151); written gives their settings as
    written then. Each repository is read once, at the block's ref: whether
    it is there, the configuration files it has of each signal (CONFIGS),
    whether the block's own files are, so it can be kept by hand, and the
    blocks of sources that already import it, or read a mirror of it. A
    repository that can't be read is said so, and the report goes on."""
    tree = tree or generate.tree
    notes, read = {}, {}
    for name in names:
        settings = written.get(name) or {}
        url = settings.get("url")
        if not url:
            continue
        # The upstream, not a mirror: the generator found the block there.
        key = (normal_url(url), settings.get("ref"))
        if key not in read:
            if read:
                time.sleep(pause)
            try:
                read[key] = tree(url, settings.get("ref"))
            except FetchError as e:
                # One repository not read doesn't stop the report.
                read[key] = e
        paths = read[key]
        found = []
        if isinstance(paths, FetchError):
            found.append("repository not read: %s" % paths)
        else:
            if paths is None:
                found.append("repository or ref %s not found" % settings.get("ref", "HEAD"))
            else:
                signals = [signal for signal, config in CONFIGS.items()
                           if any(config.search(path) for path in paths)]
                found.append("configuration: %s" % ", ".join(signals) if signals
                             else "no translation configuration left")
                if generate.matching(settings.get("files") or [], paths, settings.get("template"),
                                     languages=settings.get("languages") or ()):
                    found.append("its files are still there: it can be kept by hand under its name")
                else:
                    found.append("its files are gone")
        others = sorted(block.name for block in sources if block.enabled and block.name != name
                        and normal_url(url) in {normal_url(where) for where in (
                            (getattr(block.fetcher, "settings", None) or {}).get("url"),
                            getattr(block, "mirror", None)) if where})
        if others:
            found.append("also imported by %s" % ", ".join("`%s`" % other for other in others))
        notes[name] = found
    return notes


def cut_blocks(blocks, found, min_stars, pushed_since=None, keep_hosts=(), existing=(), held=None):
    """(blocks kept, skipped) of generated blocks by their repositories:
    one on a host of keep_hosts is kept whatever its stats; one whose stats
    (found, by its URL, as repository_stats() gives them) select() keeps,
    without asking for a licence (the generator gives one), is kept; the
    others are skipped, {("repositories", reason): count}, a repository
    counted once (#3481). One of existing (URLs that already have a block)
    is kept whatever its stats, or with none to read; held, a dict if given,
    gets {URL: reason} of those that would have been skipped (#4153)."""
    keep_hosts = {host.lower() for host in keep_hosts}
    existing = {normal_url(url) for url in existing}
    passed, skipped = select(found, min_stars, pushed_since, licensed=False,
                             existing=existing, held=held)
    passed = {normal_url(repository["url"]) for repository in passed}
    unread, kept = set(), []
    for block in blocks:
        url = block.get("url") or ""
        host = (urllib.parse.urlsplit(url).hostname or "").lower()
        repository = found.get(url)
        if host in keep_hosts or (repository and normal_url(repository["url"]) in passed):
            kept.append(block)
        elif normal_url(url) in existing:
            kept.append(block)
            if held is not None and repository is None:
                held.setdefault(url, "no stars to read on %s" % host if host in (
                    "github.com", "gitlab.com", CODEBERG) else "on %s, not a kept host" % host)
        elif repository is None and normal_url(url) not in unread:
            unread.add(normal_url(url))
            key = ("repositories", "no stars to read on %s" % host if host in (
                "github.com", "gitlab.com", CODEBERG) else "on %s, not a kept host" % host)
            skipped[key] = skipped.get(key, 0) + 1
    return kept, skipped
