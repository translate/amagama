#
# Copyright (C) amaGama contributors.
#
# This file is part of amaGama. It is distributed under the GPL3 or
# later license. See the LICENSE file for a copy of the license and
# the AUTHORS.md file for copyright and authorship information.


import base64
import datetime
import email.message
import http.client
import io
import json
import re
import ssl
import time
import types
import urllib.error
import urllib.parse

import pytest
from click.testing import CliRunner

from amagama import commands
from amagama.cli import manage
from amagama.licences import UNREAD, Inferred
from amagama.tests.test_crowdin import crowdin_repository  # noqa: F401 (fixture)
from amagama.tests.test_linguas import repository  # noqa: F401 (fixture)
from amagama.tests.test_updater import block
from amagama.updater import discovery, generate
from amagama.updater.fetchers import FetchError
from amagama.updater.sources import load_sources


@pytest.fixture(autouse=True)
def default_cut_off(monkeypatch):
    """The default cut-off as on 26 October 2026: the repositories below
    have fixed push dates."""
    real = discovery.default_pushed_since
    monkeypatch.setattr(discovery, "default_pushed_since",
                        lambda today=None: real(today or datetime.date(2026, 10, 26)))


def searcher(counts, pages=None):
    """A get() for search(): counts maps a size range to its total; each
    page gives repositories named by range and page."""
    asked = []

    def get(url, token):
        assert token == "t"
        query = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)
        text, page = query["q"][0], int(query["page"][0])
        asked.append((text.rsplit("size:", 1)[1], page))
        size = text.rsplit("size:", 1)[1]
        total = counts.get(size, 0)
        shown = min(total - (page - 1) * discovery.PAGE, discovery.PAGE)
        return {"total_count": total, "incomplete_results": False,
                "items": [{"repository": {"full_name": "o/%s-%d-%d" % (size, page, n)}}
                          for n in range(max(shown, 0))]}
    return get, asked


class Clock(object):
    """discovery's time: sleeping moves monotonic(), as does each request."""

    def __init__(self, request=0):
        self.now, self.request, self.slept = 0.0, request, []

    def sleep(self, seconds):
        self.slept.append(seconds)
        self.now += seconds

    def monotonic(self):
        return self.now


def test_search_splits_by_size(monkeypatch):
    clock = Clock()
    monkeypatch.setattr(discovery, "time", clock)
    get, asked = searcher({"0..63": 1500, "0..31": 150, "32..63": 3, "64..127": 1})
    names, incomplete = discovery.search("filename:LINGUAS", "t", pause=6, get=get)
    # Largest files first, from where configuration files' sizes are.
    assert asked == [("2048..%d" % discovery.MAX_SIZE, 1), ("1024..2047", 1), ("512..1023", 1),
                     ("256..511", 1), ("128..255", 1), ("64..127", 1), ("0..63", 1),
                     ("32..63", 1), ("0..31", 1), ("0..31", 2)]
    assert len(names) == 154 and names == sorted(names)
    assert not incomplete
    assert clock.slept == [6] * 9


def drifting(counts):
    """A get() for search() whose counts map a size range to its total on
    each page in turn (the last for later pages), as GitHub's grow while
    its pages come in; each page gives repositories named by range and
    page."""
    asked = []

    def get(url, token):
        query = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)
        size, page = query["q"][0].rsplit("size:", 1)[1], int(query["page"][0])
        asked.append((size, page))
        totals = counts.get(size, [0])
        total = totals[min(page, len(totals)) - 1]
        shown = min(total - (page - 1) * discovery.PAGE, discovery.PAGE)
        return {"total_count": total, "incomplete_results": False,
                "items": [{"repository": {"full_name": "o/%s-%d-%d" % (size, page, n)}}
                          for n in range(max(shown, 0))]}
    return get, asked


def test_search_count_grows(monkeypatch):
    """A count that grows as the pages come in is read on by the latest,
    then searched again in halves, whose results are kept (#4070)."""
    monkeypatch.setattr(discovery, "time", Clock())
    monkeypatch.setattr(discovery, "SIZES", (512,))
    monkeypatch.setattr(discovery, "MAX_SIZE", 1023)
    get, asked = drifting({"512..1023": [235, 235, 343, 371], "768..1023": [150], "512..767": [90]})
    names, incomplete = discovery.search("q", "t", get=get)
    assert asked == [("512..1023", 1), ("512..1023", 2), ("512..1023", 3), ("512..1023", 4),
                     ("768..1023", 1), ("768..1023", 2), ("512..767", 1)]
    assert len(names) == 240 and not any("512..1023" in name for name in names)
    assert not incomplete


def test_search_count_grows_one_size(monkeypatch):
    """One size can't be split: every page its latest count gives is kept,
    and the search is incomplete."""
    monkeypatch.setattr(discovery, "time", Clock())
    monkeypatch.setattr(discovery, "SIZES", (714,))
    monkeypatch.setattr(discovery, "MAX_SIZE", 714)
    get, asked = drifting({"714..714": [150, 250]})
    names, incomplete = discovery.search("q", "t", get=get)
    assert asked == [("714..714", 1), ("714..714", 2), ("714..714", 3)]
    assert len(names) == 250 and incomplete


def test_search_incomplete(monkeypatch):
    monkeypatch.setattr(discovery, "time", Clock())
    monkeypatch.setattr(discovery, "SIZES", (0,))
    monkeypatch.setattr(discovery, "MAX_SIZE", 0)
    # One size with more than the cap can't be split: its first 1,000.
    get, asked = searcher({"0..0": 1200})
    names, incomplete = discovery.search("q", "t", get=get)
    assert len(names) == 1000 and incomplete
    assert len(asked) == 10


def test_search_deadline(monkeypatch):
    # Each request takes 50 seconds, and each pause 10.
    clock = Clock()

    def get(url, token):
        clock.now += 50
        return inner(url, token)
    inner, asked = searcher({"128..255": 250, "64..127": 5})
    monkeypatch.setattr(discovery, "time", clock)
    logged = []
    names, incomplete = discovery.search("q", "t", pause=10, get=get, deadline=340,
                                         log=logged.append)
    # Past the deadline, 128..255's last page and the smaller parts wait.
    assert asked == [("2048..%d" % discovery.MAX_SIZE, 1), ("1024..2047", 1), ("512..1023", 1),
                     ("256..511", 1), ("128..255", 1), ("128..255", 2)]
    assert len(names) == 200 and incomplete
    assert logged[0] == "q size:2048..%d, page 1: 0 results (50 s)" % discovery.MAX_SIZE
    assert logged[-1] == "Out of time: 3 parts left, from q size:128..255."


def test_search_rate_limited(monkeypatch):
    monkeypatch.setattr(discovery, "time", Clock())
    inner, asked = searcher({"128..255": 250, "64..127": 5})

    def get(url, token):
        if len(asked) == 6:
            raise discovery.RateLimited("https://api.github.com/search/code: HTTP Error 429", 429)
        return inner(url, token)
    logged = []
    names, incomplete = discovery.search("q", "t", get=get, log=logged.append)
    # What was found is kept: 128..255's last page and the smaller parts are left.
    assert len(names) == 200 and incomplete
    assert logged[-1] == "Still rate limited: 3 parts left, from q size:128..255."


def test_search_rate_limited_first_page(monkeypatch):
    monkeypatch.setattr(discovery, "time", Clock())
    inner, asked = searcher({"1024..2047": 3})

    def get(url, token):
        if len(asked) == 2:
            raise discovery.RateLimited("https://api.github.com/search/code: HTTP Error 429", 429)
        return inner(url, token)
    logged = []
    names, incomplete = discovery.search("q", "t", get=get, log=logged.append)
    assert len(names) == 3 and incomplete
    assert logged[-1] == "Still rate limited: 5 parts left, from q size:512..1023."


def test_search_other_errors_fail(monkeypatch):
    monkeypatch.setattr(discovery, "time", Clock())

    def get(url, token):
        raise FetchError("https://api.github.com/search/code: HTTP Error 401", 401)
    with pytest.raises(FetchError):
        discovery.search("q", "t", get=get)


def test_search_no_deadline(monkeypatch):
    monkeypatch.setattr(discovery, "time", Clock())
    get, asked = searcher({})
    assert discovery.search("q", "t", get=get, deadline=None) == ([], False)
    assert len(asked) == len(discovery.SIZES)


def test_search_prs_splits_by_date(monkeypatch):
    clock = Clock()
    slept = clock.slept
    monkeypatch.setattr(discovery, "time", clock)
    asked = []

    def get(url, token):
        assert url.startswith(discovery.ISSUES)
        text = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)["q"][0]
        dates = text.rsplit("merged:", 1)[1]
        asked.append(dates)
        total = {"2026-10-01..2026-10-11": 1200}.get(dates, 2)
        return {"total_count": total, "items": [
            {"repository_url": "https://api.github.com/repos/o/%s-%d" % (dates[:10], n)}
            for n in range(min(total, 2))]}
    names, incomplete = discovery.search_prs('"New Crowdin updates" in:title', "t",
                                             datetime.date(2026, 10, 1),
                                             datetime.date(2026, 10, 11), pause=2, get=get)
    assert asked == ["2026-10-01..2026-10-11", "2026-10-01..2026-10-06", "2026-10-07..2026-10-11"]
    assert names == ["o/2026-10-01-0", "o/2026-10-01-1", "o/2026-10-07-0", "o/2026-10-07-1"]
    assert not incomplete and slept == [2, 2]


def test_search_prs_one_day_over_the_cap(monkeypatch):
    monkeypatch.setattr(discovery, "time", Clock())
    day = datetime.date(2026, 10, 1)
    names, incomplete = discovery.search_prs("q", "t", day, day, get=lambda url, token: {
        "total_count": 1500, "items": []})
    assert (names, incomplete) == ([], True)


def stats_get(repositories):
    queries = []

    def get(url, token, data):
        assert url == discovery.GRAPHQL
        queries.append(data["query"])
        return {"data": {"r%d" % n: repositories.get(n)
                         for n in range(data["query"].count("repository("))}}
    return get, queries


def test_stats(monkeypatch):
    monkeypatch.setattr(discovery, "time", types.SimpleNamespace(sleep=lambda s: None))
    get, queries = stats_get({0: {"url": "https://github.com/a/x"}})
    found = discovery.stats(["b/y", "a/x", "c/z"], "t", batch=2, get=get)
    # Each batch's first repository is there; the others aren't.
    assert found == {"a/x": {"url": "https://github.com/a/x"}, "c/z": {"url": "https://github.com/a/x"}}
    assert len(queries) == 2
    assert 'r0: repository(owner: "a", name: "x")' in queries[0]
    assert 'r1: repository(owner: "b", name: "y")' in queries[0]


def test_stats_error():
    with pytest.raises(FetchError, match="Bad credentials"):
        discovery.stats(["a/x"], "t", get=lambda url, token, data: {"errors": ["Bad credentials"]})


def repo(name, stars=500, pushed="2025-06-01T00:00:00Z", archived=False, fork=False, spdx="MIT"):
    return {"url": "https://github.com/" + name, "stargazerCount": stars, "pushedAt": pushed,
            "isArchived": archived, "isFork": fork,
            "licenseInfo": {"spdxId": spdx} if spdx else None}


def test_select():
    found = {"a": repo("o/a", stars=200), "b": repo("o/b", stars=900), "c": repo("o/c", archived=True),
             "d": repo("o/d", fork=True), "e": repo("o/e", stars=99),
             "f": repo("o/f", pushed="2024-12-31T23:00:00Z"), "g": repo("o/g", pushed=None),
             "h": repo("o/h", spdx="NOASSERTION"), "i": repo("o/i", spdx=None)}
    kept, skipped = discovery.select(found, 100, datetime.date(2025, 1, 1))
    # A licence file GitHub couldn't classify is kept, for its licence to be
    # read (#4053); none at all isn't.
    assert [r["url"] for r in kept] == ["https://github.com/o/b", "https://github.com/o/h",
                                        "https://github.com/o/a"]
    assert skipped == {("repositories", "archived"): 1, ("repositories", "fork"): 1,
                       ("repositories", "fewer than 100 stars"): 1,
                       ("repositories", "not pushed since 2025-01-01"): 2,
                       ("repositories", "no licence file"): 1}
    kept, _ = discovery.select(found, 0, None, licensed=False)
    assert len(kept) == 7


def test_select_renamed():
    # GitHub answers an old name or other case with the repository's stats.
    found = {"Owner/Proj": repo("Owner/Proj"), "owner/proj": repo("Owner/Proj"),
             "old/proj": repo("Owner/Proj")}
    kept, skipped = discovery.select(found, 100, None)
    assert [r["url"] for r in kept] == ["https://github.com/Owner/Proj"]
    assert skipped == {}


@pytest.mark.parametrize("spdx, expected", [
    ("MIT", "MIT"), ("GPL-3.0", "GPL-3.0-only"), ("LGPL-2.1", "LGPL-2.1-only"),
    ("GPL-2.0-or-later", "GPL-2.0-or-later"), ("NOASSERTION", None), (None, None)])
def test_licence(spdx, expected):
    assert discovery.licence(repo("o/a", spdx=spdx)) == expected


GPL3 = "GNU GENERAL PUBLIC LICENSE\n   Version 3, 29 June 2007\n"


@pytest.mark.parametrize("text, expected", [
    (GPL3, "GPL-3.0-only"),
    # The project's own notice says "or later".
    ("GPLv3+ with an OpenSSL exception.\n\n" + GPL3, "GPL-3.0-or-later"),
    ("See COPYING.GPLv2 and COPYING.GPLv3.", None), (None, None)])
def test_licence_inferred(text, expected):
    """The licence of a file GitHub couldn't classify, read from its text (#4053)."""
    found = discovery.licence(dict(repo("o/a", spdx="NOASSERTION"), licenceText=text))
    assert found == expected
    assert isinstance(found, Inferred) or found is None
    # GitHub's own isn't marked.
    assert not isinstance(discovery.licence(repo("o/a", spdx="GPL-3.0")), Inferred)


def test_read_licences():
    repositories = [repo("o/gpl", spdx="NOASSERTION"), repo("o/mit"),
                    repo("o/gone", spdx="NOASSERTION"), repo("o/bad", spdx="NOASSERTION"),
                    dict(repo("o/far", spdx="NOASSERTION"), url="https://git.example/o/far")]
    asked, logged = [], []

    def get(url, token):
        assert token == "t"
        asked.append(url)
        if url.endswith("/o/gone/license"):
            raise FetchError(url + ": 404", 404)
        if url.endswith("/o/bad/license"):
            return {"content": "not base64!"}
        return {"content": base64.b64encode(GPL3.encode("utf-8")).decode("ascii"),
                "encoding": "base64"}

    discovery.read_licences(repositories, "t", pause=0, get=get, log=logged.append)
    # Only those GitHub couldn't classify, on GitHub.
    assert asked == ["https://api.github.com/repos/o/gpl/license",
                     "https://api.github.com/repos/o/gone/license",
                     "https://api.github.com/repos/o/bad/license"]
    assert [found.get("licenceText") for found in repositories] == [
        GPL3, None, None, None, None]
    # Those not read are marked so, and give licences.UNREAD.
    assert [found.get("licenceUnread") for found in repositories] == [
        None, None, True, True, None]
    assert [discovery.licence(found) for found in repositories] == [
        "GPL-3.0-only", "MIT", UNREAD, UNREAD, None]
    assert discovery.licence(repositories[2]) is UNREAD
    assert len(logged) == 2 and logged[0].startswith("Licence file of o/gone not read:")


@pytest.mark.parametrize("url, description, homepage, issues, expected", [
    ("https://github.com/GNOME/meld", "Read-only mirror of https://gitlab.gnome.org/GNOME/meld",
     "https://gitlab.gnome.org/GNOME/meld", False, "https://gitlab.gnome.org/GNOME/meld"),
    ("https://github.com/xfce-mirror/thunar", "Mirror repository, PRs are not watched, please "
     "use Xfce's GitLab", "https://gitlab.xfce.org/xfce/thunar", False,
     "https://gitlab.xfce.org/xfce/thunar"),
    # Issues off, the code linked in the description.
    ("https://github.com/videolan/vlc", "VLC media player. Code here: "
     "https://code.videolan.org/videolan/vlc.", "http://www.videolan.org/vlc", False,
     "https://code.videolan.org/videolan/vlc"),
    ("https://github.com/o/app", "A mirror (https://git.example/o/app.git/)", None, True,
     "https://git.example/o/app.git"),
    # A git:// link isn't followed: unauthenticated, often blocked or retired;
    # the GitHub repository stays (#4173).
    ("https://github.com/madnight/nano", "Mirror of git://git.sv.gnu.org/nano.git",
     "https://nano-editor.org", False, None),
    ("https://github.com/BelledonneCommunications/mediastreamer2",
     "Linphone.org mirror for mediastreamer2 (git://git.linphone.org/mediastreamer2.git)",
     "http://linphone.org", True, None),
    ("https://github.com/GeopJr/Collision", "[MIRROR] Check hashes for your files",
     "https://codeberg.org/GeopJr/Collision", False, "https://codeberg.org/GeopJr/Collision"),
    # Not mirrors: a website, a link to another project, issues on.
    ("https://github.com/elementary/files", "File browser", "https://elementary.io", True, None),
    # A homepage counts only for a repository that says it's a mirror.
    ("https://github.com/Hjdskes/gcolor3", "A simple color chooser -- moved to GNOME GitLab",
     "https://www.hjdskes.nl/projects/gcolor3/", False, None),
    ("https://github.com/o/app", "Mirror of https://git.example/o/other", None, False, None),
    ("https://github.com/o/app", "Mirror", "https://github.com/p/app", False, None),
    ("https://github.com/o/app", "App", "https://git.example/o/app", True, None),
    ("https://github.com/o/app", None, None, False, None),
    # Issues off and the same-named repository on a forge as its homepage.
    ("https://github.com/f-droid/fdroidserver", "F-Droid server and build tools.",
     "https://gitlab.com/fdroid/fdroidserver", False, "https://gitlab.com/fdroid/fdroidserver"),
    ("https://github.com/o/app", "App", "https://gitlab.com/o/app", False,
     "https://gitlab.com/o/app"),
    ("https://github.com/o/app", "App", "https://app.example/o/app", False, None),
    # Links of the same name that aren't repositories.
    ("https://github.com/someone/foo", "Mirror of https://sourceforge.net/projects/foo", None,
     True, None),
    ("https://github.com/someone/foo", "Read-only mirror. Docs: https://foo.example.org/manual/foo",
     None, True, None),
    ("https://github.com/someone/foo", "Foo", "https://gitlab.com/groups/foo", False, None),
    ("https://github.com/someone/foo", "Mirror of https://gitlab.gnome.org/GNOME/foo/-/tree/main/foo",
     None, True, None),
    ("https://github.com/someone/foo", "Mirror. Docs: https://codeberg.org/o/foo/wiki/foo", None,
     True, None),
    ("https://github.com/someone/foo", "Mirror of https://bitbucket.org/o/foo/src/main/foo", None,
     True, None)])
def test_upstream(url, description, homepage, issues, expected):
    found = {"url": url, "description": description, "homepageUrl": homepage,
             "hasIssuesEnabled": issues}
    assert discovery.upstream(found) == expected


@pytest.mark.parametrize("is_mirror, mirror_url, expected", [
    # GitHub's own data, as f-droid/fdroidserver has it.
    (True, "https://gitlab.com/fdroid/fdroidserver", "https://gitlab.com/fdroid/fdroidserver"),
    # Whatever its name there.
    (True, "https://gitlab.com/fdroid/server/", "https://gitlab.com/fdroid/server"),
    (True, "https://github.com/f-droid/other", None),
    (False, None, None)])
def test_upstream_github_mirror(is_mirror, mirror_url, expected):
    found = {"url": "https://github.com/f-droid/fdroidserver",
             "description": "F-Droid server and build tools.",
             "homepageUrl": "https://f-droid.org", "hasIssuesEnabled": True,
             "isMirror": is_mirror, "mirrorUrl": mirror_url}
    assert discovery.upstream(found) == expected


@pytest.mark.parametrize("url, expected", [
    ("https://github.com/o/app", "o/app"), ("https://github.com/o/app.git/", "o/app"),
    ("https://gitlab.gnome.org/GNOME/meld", None), ("https://github.com/o", None),
    ("https://github.com/o/app/tree/main", None), (None, None)])
def test_github_name(url, expected):
    assert discovery.github_name(url) == expected


def test_default_pushed_since():
    assert discovery.default_pushed_since(datetime.date(2026, 10, 26)) == datetime.date(2025, 1, 1)


class Response(io.BytesIO):

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()


def http_error(code, body=b"", **headers):
    message = email.message.Message()
    for key, value in headers.items():
        message[key.replace("_", "-")] = value
    return urllib.error.HTTPError("https://api.github.com/x", code, "limited", message,
                                  io.BytesIO(body))


def test_github_waits_out_rate_limits(monkeypatch):
    slept, requests = [], []
    answers = [http_error(403, Retry_After="7"), http_error(502), TimeoutError("timed out"),
               Response(b'{"ok": 1}')]

    def urlopen(request, timeout):
        requests.append(request)
        answer = answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer

    monkeypatch.setattr(discovery, "urlopen", urlopen)
    monkeypatch.setattr(discovery, "time", types.SimpleNamespace(sleep=slept.append))
    assert discovery.github("https://api.github.com/x", "tok", {"q": 1}) == {"ok": 1}
    assert slept == [8, 60, 60]
    assert requests[0].get_header("Authorization") == "Bearer tok"
    assert json.loads(requests[0].data) == {"q": 1}


def test_github_errors(monkeypatch):
    def urlopen(request, timeout):
        raise http_error(403)  # not a rate limit: no retry

    monkeypatch.setattr(discovery, "urlopen", urlopen)
    with pytest.raises(FetchError) as e:
        discovery.github("https://api.github.com/x", "tok")
    assert e.value.status == 403 and not isinstance(e.value, discovery.RateLimited)


def test_github_still_rate_limited(monkeypatch):
    def urlopen(request, timeout):
        raise http_error(429, Retry_After="5")

    monkeypatch.setattr(discovery, "urlopen", urlopen)
    monkeypatch.setattr(discovery, "time", types.SimpleNamespace(sleep=lambda seconds: None))
    with pytest.raises(discovery.RateLimited) as e:
        discovery.github("https://api.github.com/x", "tok", retries=2)
    assert e.value.status == 429
    # Unavailable for now: the generator exits 75, and the workflow warns.
    assert commands.fetch_failed(e.value).exit_code == commands.UNAVAILABLE


def test_github_secondary_rate_limit(monkeypatch):
    # GitHub's secondary rate limit can give neither Retry-After nor 0 left.
    slept, answers = [], [http_error(403, b'{"message": "You have exceeded a secondary rate '
                                          b'limit. Please wait a few minutes."}',
                                     X_RateLimit_Remaining="25"), Response(b'{"ok": 1}')]

    def urlopen(request, timeout):
        answer = answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer

    monkeypatch.setattr(discovery, "urlopen", urlopen)
    monkeypatch.setattr(discovery, "time", types.SimpleNamespace(sleep=slept.append))
    assert discovery.github("https://api.github.com/x", "tok") == {"ok": 1}
    assert slept == [60]


def test_github_unreadable_error_body(monkeypatch):
    class Truncated(io.BytesIO):
        def read(self, *args):
            raise http.client.IncompleteRead(b"", 10)

    def urlopen(request, timeout):
        raise urllib.error.HTTPError("https://api.github.com/x", 403, "Forbidden",
                                     email.message.Message(), Truncated())

    monkeypatch.setattr(discovery, "urlopen", urlopen)
    with pytest.raises(FetchError) as e:
        discovery.github("https://api.github.com/x", "tok")
    assert e.value.status == 403


def test_github_network_error(monkeypatch):
    slept = []

    def urlopen(request, timeout):
        raise urllib.error.URLError("no route")

    monkeypatch.setattr(discovery, "urlopen", urlopen)
    monkeypatch.setattr(discovery, "time", types.SimpleNamespace(sleep=slept.append))
    with pytest.raises(FetchError, match="no route"):
        discovery.github("https://api.github.com/x", "tok", retries=2, wait=5)
    assert slept == [5, 5]


def test_github_not_json(monkeypatch):
    monkeypatch.setattr(discovery, "urlopen", lambda request, timeout: Response(b"<html>"))
    with pytest.raises(FetchError):
        discovery.github("https://api.github.com/x", "tok")


def test_read_licences_rate_limited():
    """Still rate limited, reading stops: the rest are left unread, as a
    search stops."""
    repositories = [repo("o/%s" % name, spdx="NOASSERTION") for name in ("a", "b", "c")]
    repositories.insert(2, repo("o/mit"))
    asked, logged = [], []

    def get(url, token):
        asked.append(url)
        if url.endswith("/o/b/license"):
            raise discovery.RateLimited(url + ": 403", 403)
        return {"content": base64.b64encode(GPL3.encode("utf-8")).decode("ascii")}

    discovery.read_licences(repositories, "t", pause=0, get=get, log=logged.append)
    assert asked == ["https://api.github.com/repos/o/a/license",
                     "https://api.github.com/repos/o/b/license"]
    assert [discovery.licence(found) for found in repositories] == [
        "GPL-3.0-only", UNREAD, "MIT", UNREAD]
    assert len(logged) == 1 and logged[0].startswith("Still rate limited on ")
    assert "more licence files aren't read" in logged[0]


def test_command(amagama_config, repository, tmp_path, monkeypatch):  # noqa: F811
    sources = tmp_path / "sources.toml"
    sources.write_text(block("tool", "git", url="https://github.com/org/tool", files=["po/{lang}.po"]))
    amagama_config(UPDATER_SOURCES=str(sources))
    monkeypatch.setenv("GITHUB_TOKEN", "t")
    monkeypatch.setattr(discovery, "search",
                        lambda query, token, pause=6, **kwargs: (["org/repo", "org/tool"], False))
    monkeypatch.setattr(discovery, "stats", lambda names, token: {
        "org/repo": dict(repo("org/repo", spdx="GPL-2.0"), url=repository.as_uri()),
        "org/tool": repo("org/tool"), "org/old": repo("org/old", archived=True)})
    evaluate, cuts = generate.evaluate, []

    def recorded(*args, **kwargs):
        cuts.append(kwargs.get("min_units"))
        return evaluate(*args, **kwargs)
    monkeypatch.setattr(generate, "evaluate", recorded)
    output = tmp_path / "linguas.toml"
    result = CliRunner().invoke(manage, ("discover_sources", "linguas", "--prefix", "linguas",
                                         "--pushed-since", "2025-01-01", "--min-units", "2",
                                         "--output", str(output)))
    assert result.exit_code == 0, result.output
    # Its directories were counted whole: the check doesn't estimate (#4112).
    assert cuts == [None]
    assert "2 repositories found." in result.output
    assert "1 blocks." in result.output
    assert "Skipped 1 repositories: archived." in result.output
    assert "Skipped 1 repositories: imported by another block." in result.output
    assert output.read_text().startswith(
        "# Generated by: amagama-manage discover_sources linguas --prefix linguas --min-stars 100 "
        "--pushed-since 2025-01-01 --min-units 2 --min-age-days 60 --tag discovered\n")
    [found] = load_sources(str(output))
    assert (found.name, found.licence) == ("linguas-repo", "GPL-2.0-only")
    assert found.selection.mask_texts == ["po/{lang}.po"]
    # The default cut-off isn't written: the next run takes its own.
    result = CliRunner().invoke(manage, ("discover_sources", "linguas", "--prefix", "linguas",
                                         "--min-units", "2", "--output", str(output)))
    assert result.exit_code == 0, result.output
    assert output.read_text().startswith(
        "# Generated by: amagama-manage discover_sources linguas --prefix linguas --min-stars 100 "
        "--min-units 2 --min-age-days 60 --tag discovered\n")


def test_command_keeps_disabled(amagama_config, repository, tmp_path, monkeypatch):  # noqa: F811
    sources = tmp_path / "sources.toml"
    sources.write_text('include = ["linguas.toml"]\n')
    output = tmp_path / "linguas.toml"
    output.write_text('[[block]]\nname = "linguas-mine"\ndisabled = "duplicates tool"\n'
                      'title = "repo"\nsource = "git"\nurl = "%s"\nfiles = ["po/{lang}.po"]\n'
                      'languages = {"pb" = "pt_BR"}\nlicence = "MIT"\n\n'
                      '[[block]]\nname = "linguas-gone"\ndisabled = "duplicates other"\n'
                      'title = "gone"\nsource = "git"\nurl = "https://git.example/o/gone"\n'
                      'files = ["po/{lang}.po"]\n' % repository.as_uri())
    amagama_config(UPDATER_SOURCES=str(sources))
    monkeypatch.setenv("GITHUB_TOKEN", "t")
    monkeypatch.setattr(discovery, "search", lambda query, token, pause=6, **kwargs: (["org/repo"], False))
    monkeypatch.setattr(discovery, "stats", lambda names, token: {
        "org/repo": dict(repo("org/repo"), url=repository.as_uri())})
    result = CliRunner().invoke(manage, ("discover_sources", "linguas", "--prefix", "linguas",
                                         "--min-units", "2", "--output", str(output)))
    assert result.exit_code == 0, result.output
    assert "2 blocks, 2 disabled (1 not found again)." in result.output
    # Regenerated, the block keeps its name, and stays disabled with its reason;
    # one the search didn't find again is kept as it was.
    text = output.read_text()
    assert 'name = "linguas-mine"\ndisabled = "duplicates tool"\n' in text
    # With its hand-added mapping (#4022).
    assert 'languages = {"pb" = "pt_BR"}' in text
    assert ('name = "linguas-gone"\ndisabled = "duplicates other"\ntitle = "gone"\n'
            'url = "https://git.example/o/gone"\n') in text
    # In name order, as the found blocks are.
    assert text.index('name = "linguas-gone"') < text.index('name = "linguas-mine"')
    assert load_sources(str(sources)) == []


def test_command_keeps_added_languages(amagama_config, repository, tmp_path,  # noqa: F811
                                       monkeypatch):
    """Regenerated, a block keeps a languages mapping added by hand, which
    its repository doesn't give (#4022)."""
    sources = tmp_path / "sources.toml"
    sources.write_text('include = ["linguas.toml"]\n')
    output = tmp_path / "linguas.toml"
    output.write_text('[[block]]\nname = "linguas-repo"\ntitle = "repo"\nsource = "git"\n'
                      'url = "%s"\nfiles = ["po/{lang}.po"]\nlanguages = {"pb" = "pt_BR"}\n'
                      'licence = "MIT"\n' % repository.as_uri())
    amagama_config(UPDATER_SOURCES=str(sources))
    monkeypatch.setenv("GITHUB_TOKEN", "t")
    monkeypatch.setattr(discovery, "search", lambda query, token, pause=6, **kwargs: (["org/repo"], False))
    monkeypatch.setattr(discovery, "stats", lambda names, token: {
        "org/repo": dict(repo("org/repo"), url=repository.as_uri())})
    result = CliRunner().invoke(manage, ("discover_sources", "linguas", "--prefix", "linguas",
                                         "--min-units", "2", "--output", str(output)))
    assert result.exit_code == 0, result.output
    [found] = load_sources(str(output))
    assert found.name == "linguas-repo"
    assert found.languages == {"pb": "pt_BR"}


def unclassified_command(amagama_config, repository, tmp_path, monkeypatch, text,  # noqa: F811
                         written=None):
    """discover_sources linguas of a repository whose licence file GitHub
    couldn't classify, of text, over written blocks if given: (output, its
    one block)."""
    sources = tmp_path / "sources.toml"
    sources.write_text('include = ["linguas.toml"]\n')
    output = tmp_path / "linguas.toml"
    output.write_text('[[block]]\nname = "linguas-repo"\ntitle = "repo"\nsource = "git"\n'
                      'url = "%s"\nfiles = ["po/{lang}.po"]\n%s' % (repository.as_uri(), written)
                      if written else "")
    amagama_config(UPDATER_SOURCES=str(sources))
    monkeypatch.setenv("GITHUB_TOKEN", "t")
    monkeypatch.setattr(discovery, "search", lambda query, token, pause=6, **kwargs: (["org/repo"], False))
    monkeypatch.setattr(discovery, "stats", lambda names, token: {
        "org/repo": dict(repo("org/repo", spdx="NOASSERTION"), url=repository.as_uri())})
    read = []

    def read_licences(repositories, token, log=None):
        read.extend(found["url"] for found in repositories)
        for found in repositories:
            # None: the file couldn't be read.
            found["licenceText" if text is not None else "licenceUnread"] = text or True
    monkeypatch.setattr(discovery, "read_licences", read_licences)
    result = CliRunner().invoke(manage, ("discover_sources", "linguas", "--prefix", "linguas",
                                         "--min-units", "2", "--output", str(output)))
    assert result.exit_code == 0, result.output
    assert read == [repository.as_uri()]
    [found] = load_sources(str(output))
    return output.read_text(), found


def test_command_infers_licence(amagama_config, repository, tmp_path, monkeypatch):  # noqa: F811
    """A repository whose licence file GitHub couldn't classify is kept, its
    licence inferred from the file and marked so (#4053)."""
    text, found = unclassified_command(amagama_config, repository, tmp_path, monkeypatch,
                                       "As a special exception, ...\n\n" + GPL3)
    assert 'licence = "GPL-3.0-only"\nlicence_inferred = true\n' in text
    assert (found.name, found.licence, found.licence_inferred) == (
        "linguas-repo", "GPL-3.0-only", True)


def test_command_unrecognised_licence(amagama_config, repository, tmp_path,  # noqa: F811
                                      monkeypatch):
    """One whose file gives no licence surely is written without, for the
    reviewer to set."""
    text, found = unclassified_command(amagama_config, repository, tmp_path, monkeypatch,
                                       "Licensed under the GPL.")
    assert "licence" not in text.split("[[block]]", 1)[1]
    assert (found.name, found.licence, found.licence_inferred) == ("linguas-repo", None, False)


@pytest.mark.parametrize("written, licence, inferred", [
    # Set by hand: kept over the inferred one.
    ('licence = "GPL-3.0-or-later"\n', "GPL-3.0-or-later", False),
    # Inferred before: the new inference replaces it.
    ('licence = "MIT"\nlicence_inferred = true\n', "GPL-3.0-only", True),
    # Inferred, then checked by hand, the mark taken out.
    ('licence = "GPL-3.0-only"\n', "GPL-3.0-only", False),
])
def test_command_keeps_hand_licence(amagama_config, repository, tmp_path,  # noqa: F811
                                    monkeypatch, written, licence, inferred):
    _, found = unclassified_command(amagama_config, repository, tmp_path, monkeypatch, GPL3,
                                    written)
    assert (found.name, found.licence, found.licence_inferred) == (
        "linguas-repo", licence, inferred)


@pytest.mark.parametrize("text, licence, inferred", [
    # The file couldn't be read: the old inference stays.
    (None, "MIT", True),
    # Read, it gives none now: it changed, and so may the licence.
    ("Licensed under the GPL.", None, False),
])
def test_command_old_inference(amagama_config, repository, tmp_path,  # noqa: F811
                               monkeypatch, text, licence, inferred):
    _, found = unclassified_command(amagama_config, repository, tmp_path, monkeypatch, text,
                                    'licence = "MIT"\nlicence_inferred = true\n')
    assert (found.name, found.licence, found.licence_inferred) == (
        "linguas-repo", licence, inferred)


def test_command_detected_licence_replaces_inferred(amagama_config, repository, tmp_path,  # noqa: F811
                                                    monkeypatch):
    sources = tmp_path / "sources.toml"
    sources.write_text('include = ["linguas.toml"]\n')
    output = tmp_path / "linguas.toml"
    output.write_text('[[block]]\nname = "linguas-repo"\ntitle = "repo"\nsource = "git"\n'
                      'url = "%s"\nfiles = ["po/{lang}.po"]\nlicence = "GPL-3.0-only"\n'
                      'licence_inferred = true\n' % repository.as_uri())
    amagama_config(UPDATER_SOURCES=str(sources))
    monkeypatch.setenv("GITHUB_TOKEN", "t")
    monkeypatch.setattr(discovery, "search", lambda query, token, pause=6, **kwargs: (["org/repo"], False))
    monkeypatch.setattr(discovery, "stats", lambda names, token: {
        "org/repo": dict(repo("org/repo", spdx="GPL-3.0"), url=repository.as_uri())})
    result = CliRunner().invoke(manage, ("discover_sources", "linguas", "--prefix", "linguas",
                                         "--min-units", "2", "--output", str(output)))
    assert result.exit_code == 0, result.output
    [found] = load_sources(str(output))
    # GitHub classifies it now: its licence, not marked.
    assert (found.licence, found.licence_inferred) == ("GPL-3.0-only", False)
    assert "licence_inferred" not in output.read_text()


def test_command_mirror(amagama_config, repository, tmp_path, monkeypatch):  # noqa: F811
    amagama_config(UPDATER_SOURCES=str(tmp_path / "missing.toml"))
    monkeypatch.setenv("GITHUB_TOKEN", "t")
    monkeypatch.setattr(discovery, "search", lambda query, token, pause=6, **kwargs: (["org/repo"], False))
    monkeypatch.setattr(discovery, "stats", lambda names, token: {"org/repo": dict(
        repo("org/repo"), url=repository.as_uri(), description="Read-only mirror",
        homepageUrl="https://gitlab.example/org/repo", hasIssuesEnabled=False)})
    output = tmp_path / "linguas.toml"
    result = CliRunner().invoke(manage, ("discover_sources", "linguas", "--prefix", "linguas",
                                         "--min-units", "2", "--weight", "0.8",
                                         "--output", str(output)))
    assert result.exit_code == 0, result.output
    assert "1 mirrors: their blocks use the repositories they copy." in result.output
    [found] = load_sources(str(output))
    # Read from the mirror; the block fetches from the repository it copies.
    assert (found.name, found.fetcher.settings["url"], found.licence, found.weight) == (
        "linguas-repo", "https://gitlab.example/org/repo", "MIT", 0.8)


def test_command_mirrors_first(amagama_config, tmp_path, monkeypatch):
    amagama_config(UPDATER_SOURCES=str(tmp_path / "missing.toml"))
    monkeypatch.setenv("GITHUB_TOKEN", "t")
    monkeypatch.setattr(discovery, "search", lambda query, token, pause=6, **kwargs: (["o/a", "o/b"], False))
    monkeypatch.setattr(discovery, "stats", lambda names, token: {
        "o/a": repo("o/a", stars=900),
        "o/b": dict(repo("o/b"), description="Mirror of https://git.example/o/b")})
    given = []

    def blocks(urls, *args, **kwargs):
        given.append((urls, kwargs["mirrors"]))
        return [], {}

    monkeypatch.setitem(discovery.SIGNALS, "linguas", dict(discovery.SIGNALS["linguas"],
                                                           blocks=blocks))
    result = CliRunner().invoke(manage, ("discover_sources", "linguas", "--prefix", "linguas"))
    assert result.exit_code == 0, result.output
    # The original before a copy with more stars.
    assert given == [(["https://git.example/o/b", "https://github.com/o/a"],
                      {"https://git.example/o/b": "https://github.com/o/b"})]


def test_command_keeps_unread(amagama_config, tmp_path, monkeypatch):
    sources = tmp_path / "sources.toml"
    sources.write_text('include = ["linguas.toml"]\n')
    output = tmp_path / "linguas.toml"
    output.write_text('[[block]]\nname = "linguas-collision"\ntitle = "Collision"\nsource = "git"\n'
                      'url = "https://codeberg.org/o/collision"\nfiles = ["po/{lang}.po"]\n\n'
                      '[[block]]\nname = "linguas-gone"\ntitle = "gone"\nsource = "git"\n'
                      'url = "https://github.com/o/gone"\nfiles = ["po/{lang}.po"]\n')
    amagama_config(UPDATER_SOURCES=str(sources))
    monkeypatch.setenv("GITHUB_TOKEN", "t")
    monkeypatch.setattr(discovery, "search", lambda query, token, pause=6, **kwargs: ([], True))
    monkeypatch.setattr(discovery, "stats", lambda names, token: {})
    result = CliRunner().invoke(manage, ("discover_sources", "linguas", "--prefix", "linguas",
                                         "--output", str(output)))
    assert result.exit_code == 0, result.output
    # Code search missed Collision, which has no GitHub repository to read
    # again: it stays. o/gone was read, and is gone.
    assert "Kept 1 blocks whose repositories weren't read: linguas-collision." in result.output
    assert "0 new and 1 gone since the last run." in result.output
    assert [b.name for b in load_sources(str(sources))] == ["linguas-collision"]


def test_command_rereads_regenerated(amagama_config, tmp_path, monkeypatch):
    sources = tmp_path / "sources.toml"
    sources.write_text(
        block("linguas-gone", "git", url="https://github.com/org/gone", files=["po/{lang}.po"])
        + block("linguas-meld", "git", url="https://gitlab.gnome.org/GNOME/meld",
                mirror="https://github.com/GNOME/meld", files=["po/{lang}.po"])
        + block("other-tool", "git", url="https://github.com/org/tool", files=["po/{lang}.po"]))
    amagama_config(UPDATER_SOURCES=str(sources))
    monkeypatch.setenv("GITHUB_TOKEN", "t")
    monkeypatch.setattr(discovery, "search", lambda query, token, pause=6, **kwargs: (["org/repo"], False))
    asked = []

    def stats(names, token):
        asked.append(names)
        return {}

    monkeypatch.setattr(discovery, "stats", stats)
    result = CliRunner().invoke(manage, ("discover_sources", "linguas", "--prefix", "linguas"))
    assert result.exit_code == 0, result.output
    assert "1 repositories found, and 2 more from the blocks being regenerated." in result.output
    # Another prefix's blocks aren't read again.
    assert asked == [["GNOME/meld", "org/gone", "org/repo"]]


def test_command_bot_prs(amagama_config, tmp_path, monkeypatch):
    amagama_config(UPDATER_SOURCES=str(tmp_path / "missing.toml"))
    monkeypatch.setenv("GITHUB_TOKEN", "t")
    monkeypatch.setattr(discovery, "search", lambda query, token, pause=6, **kwargs: (["org/a"], False))
    since = []

    def search_prs(query, token, start, **kwargs):
        since.append((query, start))
        return ["org/a", "org/b"], False

    monkeypatch.setattr(discovery, "search_prs", search_prs)
    asked = []
    monkeypatch.setattr(discovery, "stats", lambda names, token: asked.append(names) or {})
    result = CliRunner().invoke(manage, ("discover_sources", "crowdin", "--prefix", "crowdin",
                                         "--bot-prs-days", "30"))
    assert result.exit_code == 0, result.output
    assert "2 repositories with a bot's pull request, 1 of them not found by code search." \
        in result.output
    assert since == [(q, datetime.date.today() - datetime.timedelta(days=30))
                     for q in discovery.SIGNALS["crowdin"]["bot_prs"]]
    assert asked == [["org/a", "org/b"]]


def test_command_bot_prs_signal(amagama_config, tmp_path, monkeypatch):
    amagama_config(UPDATER_SOURCES=str(tmp_path / "missing.toml"))
    monkeypatch.setenv("GITHUB_TOKEN", "t")
    result = CliRunner().invoke(manage, ("discover_sources", "linguas", "--prefix", "linguas",
                                         "--bot-prs-days", "30"))
    assert result.exit_code == 2
    assert "linguas has no translation bot's pull requests." in result.output


def test_command_search_pause(amagama_config, tmp_path, monkeypatch):
    amagama_config(UPDATER_SOURCES=str(tmp_path / "missing.toml"))
    monkeypatch.setenv("GITHUB_TOKEN", "t")
    # A workflow's token gets about one code search a minute.
    monkeypatch.setenv("AMAGAMA_SEARCH_PAUSE", "61")
    pauses = []
    monkeypatch.setattr(discovery, "search",
                        lambda query, token, pause=6, **kwargs: pauses.append(pause) or ([], False))
    monkeypatch.setattr(discovery, "stats", lambda names, token: {})
    result = CliRunner().invoke(manage, ("discover_sources", "linguas", "--prefix", "linguas"))
    assert result.exit_code == 0, result.output
    assert pauses == [61]


def test_command_search_minutes(amagama_config, tmp_path, monkeypatch):
    amagama_config(UPDATER_SOURCES=str(tmp_path / "missing.toml"))
    monkeypatch.setenv("GITHUB_TOKEN", "t")
    monkeypatch.setenv("AMAGAMA_SEARCH_MINUTES", "180")
    # The workflow's jobs leave searches for each other (#4162).
    monkeypatch.setenv("AMAGAMA_SEARCH_RESERVE", "3")
    deadlines, reserves = [], []

    def search(query, token, pause=6, deadline=None, log=None, reserve=0):
        deadlines.append(deadline)
        reserves.append(reserve)
        log("searched")
        return [], True
    monkeypatch.setattr(discovery, "search", search)
    monkeypatch.setattr(discovery, "stats", lambda names, token: {})
    report = tmp_path / "report.md"
    started = time.monotonic()
    result = CliRunner().invoke(manage, ("discover_sources", "linguas", "--prefix", "linguas",
                                         "--output", str(tmp_path / "linguas.toml"),
                                         "--report", str(report)))
    assert result.exit_code == 0, result.output
    [deadline] = deadlines
    assert started + 180 * 60 <= deadline <= time.monotonic() + 180 * 60
    assert reserves == [3]
    assert "searched\n" in result.output
    assert report.read_text().splitlines()[2] == (
        "Code search didn't give all its results this run: new candidates may be missing.")


def test_command_no_search_minutes(amagama_config, tmp_path, monkeypatch):
    amagama_config(UPDATER_SOURCES=str(tmp_path / "missing.toml"))
    monkeypatch.setenv("GITHUB_TOKEN", "t")
    deadlines = []
    monkeypatch.setattr(discovery, "search",
                        lambda query, token, pause=6, deadline=None, log=None, reserve=0:
                        deadlines.append(deadline) or ([], False))
    monkeypatch.setattr(discovery, "stats", lambda names, token: {})
    report = tmp_path / "report.md"
    result = CliRunner().invoke(manage, ("discover_sources", "linguas", "--prefix", "linguas",
                                         "--output", str(tmp_path / "linguas.toml"),
                                         "--report", str(report)))
    assert result.exit_code == 0, result.output
    assert deadlines == [None]
    assert "Code search" not in report.read_text()


def test_command_writes_by_name(amagama_config, tmp_path, monkeypatch):
    amagama_config(UPDATER_SOURCES=str(tmp_path / "missing.toml"))
    monkeypatch.setenv("GITHUB_TOKEN", "t")
    monkeypatch.setattr(discovery, "search", lambda query, token, pause=6, **kwargs: ([], False))
    monkeypatch.setattr(discovery, "stats", lambda names, token: {})

    def blocks(urls, *args, **kwargs):
        # Read most stars first.
        return [{"name": "linguas-%s" % name, "title": name, "source": "git",
                 "url": "https://git.example/%s" % name, "files": ["po/{lang}.po"]}
                for name in ("zeta", "Alpha", "beta")], {}

    monkeypatch.setitem(discovery.SIGNALS, "linguas", dict(discovery.SIGNALS["linguas"], blocks=blocks))
    output = tmp_path / "linguas.toml"
    result = CliRunner().invoke(manage, ("discover_sources", "linguas", "--prefix", "linguas",
                                         "--output", str(output)))
    assert result.exit_code == 0, result.output
    assert [b.name for b in load_sources(str(output))] == ["linguas-Alpha", "linguas-beta", "linguas-zeta"]


def test_command_needs_token(amagama_config, tmp_path, monkeypatch):
    amagama_config(UPDATER_SOURCES=str(tmp_path / "missing.toml"))
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    result = CliRunner().invoke(manage, ("discover_sources", "linguas", "--prefix", "linguas"))
    assert result.exit_code == 2
    assert "set GITHUB_TOKEN" in result.output


def test_command_fetch_error(amagama_config, tmp_path, monkeypatch):
    amagama_config(UPDATER_SOURCES=str(tmp_path / "missing.toml"))
    monkeypatch.setenv("GITHUB_TOKEN", "t")

    def search(query, token, pause=6, **kwargs):
        raise FetchError("https://api.github.com/search/code: HTTP Error 401")

    monkeypatch.setattr(discovery, "search", search)
    result = CliRunner().invoke(manage, ("discover_sources", "linguas", "--prefix", "linguas"))
    assert result.exit_code == 1
    assert "HTTP Error 401" in result.output


def test_command_crowdin(amagama_config, crowdin_repository, tmp_path, monkeypatch):  # noqa: F811
    amagama_config(UPDATER_SOURCES=str(tmp_path / "missing.toml"))
    monkeypatch.setenv("GITHUB_TOKEN", "t")
    queries = []

    def search(query, token, pause=6, **kwargs):
        queries.append(query)
        return ["org/repo"], False

    monkeypatch.setattr(discovery, "search", search)
    monkeypatch.setattr(discovery, "stats", lambda names, token: {"org/repo": {
        "url": crowdin_repository, "stargazerCount": 500, "pushedAt": "2026-01-01T00:00:00Z",
        "isArchived": False, "isFork": False, "licenseInfo": {"spdxId": "MIT"}}})
    output = tmp_path / "crowdin.toml"
    result = CliRunner().invoke(manage, ("discover_sources", "crowdin", "--prefix", "crowdin",
                                         "--output", str(output), "--min-units", "1"))
    assert result.exit_code == 0, result.output
    assert queries == discovery.SIGNALS["crowdin"]["queries"]
    assert "1 repositories found." in result.output
    [found] = load_sources(str(output))
    assert (found.name, found.licence, found.selection.mask_texts) == (
        "crowdin-repo", "MIT", ["po/{lang}.po"])


def test_codeberg_repository():
    assert discovery.codeberg_repository({
        "html_url": "https://codeberg.org/o/a", "stars_count": 120, "archived": False,
        "fork": False, "updated_at": "2026-11-02T10:00:00Z", "licenses": ["GPL-3.0-or-later"]}) == {
        "url": "https://codeberg.org/o/a", "stargazerCount": 120, "isArchived": False,
        "isFork": False, "pushedAt": "2026-11-02T10:00:00Z", "description": None,
        "licenseInfo": {"spdxId": "GPL-3.0-or-later"}}


@pytest.mark.parametrize("licences", [[], ["MIT", "GPL-3.0-or-later"], None])
def test_codeberg_repository_licences(licences):
    """No licence or several: none, for the generator's to stand."""
    assert discovery.codeberg_repository({"html_url": "https://codeberg.org/o/a",
                                          "licenses": licences})["licenseInfo"] == {"spdxId": None}


def test_codeberg_get(monkeypatch):
    """404 is None; a transient error is tried again."""
    answers = [urllib.error.HTTPError("u", 503, "busy", http.client.HTTPMessage(), None),
               io.BytesIO(b'{"stars_count": 3}')]

    def urlopen(request, timeout):
        answer = answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer
    monkeypatch.setattr(discovery, "urlopen", urlopen)
    monkeypatch.setattr("amagama.updater.fetchers.time.sleep", lambda seconds: None)
    assert discovery.codeberg_get(discovery.CODEBERG_API + "o/a") == {"stars_count": 3}
    monkeypatch.setattr(discovery, "urlopen", lambda request, timeout: (_ for _ in ()).throw(
        urllib.error.HTTPError("u", 404, "gone", http.client.HTTPMessage(), None)))
    assert discovery.codeberg_get(discovery.CODEBERG_API + "o/gone") is None
    # A certificate that doesn't verify isn't tried again.
    calls = []
    monkeypatch.setattr(discovery, "urlopen", lambda request, timeout: calls.append(1) or (
        _ for _ in ()).throw(urllib.error.URLError(ssl.SSLCertVerificationError("bad"))))
    with pytest.raises(FetchError) as raised:
        discovery.codeberg_get(discovery.CODEBERG_API + "o/a")
    assert not raised.value.transient and calls == [1]
    # A TLS connection dropped while the reply is read is tried again.

    class Dropped(io.BytesIO):
        def read(self, *args):
            raise ssl.SSLError("read", "TLS connection dropped")
    answers[:] = [Dropped(), io.BytesIO(b'{"stars_count": 4}')]
    monkeypatch.setattr(discovery, "urlopen", urlopen)
    assert discovery.codeberg_get(discovery.CODEBERG_API + "o/a") == {"stars_count": 4}


def graphql_get(found):
    """A get() for stats(): GraphQL answering with found's repositories."""
    def get(url, token, data=None):
        assert token == "t"
        return {"data": {alias: found.get(owner + "/" + name) for alias, owner, name in re.findall(
            r'(r\d+): repository\(owner: "([^"]+)", name: "([^"]+)"\)', data["query"])}}
    return get


def repo_stats(url, stars=500, pushed="2026-10-01T00:00:00Z", archived=False, fork=False):
    return {"url": url, "stargazerCount": stars, "pushedAt": pushed, "isArchived": archived,
            "isFork": fork}


def test_repository_stats(monkeypatch):
    """GitHub's in a GraphQL batch, GitLab.com's and Codeberg's by path,
    others left out (#3481)."""
    monkeypatch.setattr(discovery.time, "sleep", lambda seconds: None)
    github = {"o/a": repo_stats("https://github.com/o/a")}
    asked = []
    urls = ["https://github.com/o/a", "https://github.com/o/a.git", "https://github.com/o/gone",
            "https://gitlab.com/g/b", "https://codeberg.org/c/d.git", "https://salsa.debian.org/e/f"]
    found = discovery.repository_stats(
        urls, "t", gitlab=lambda path: repo_stats("https://gitlab.com/" + path, 50),
        get=graphql_get(github),
        codeberg=lambda url: asked.append(url) or {"html_url": "https://codeberg.org/c/d",
                                                   "stars_count": 7})
    assert sorted(found) == ["https://codeberg.org/c/d.git", "https://github.com/o/a",
                             "https://github.com/o/a.git", "https://gitlab.com/g/b"]
    assert found["https://gitlab.com/g/b"]["stargazerCount"] == 50
    assert asked == ["https://codeberg.org/api/v1/repos/c/d"]


def test_forge_licences(monkeypatch):
    """Each repository's licence by normal_url(): stats given are used, the
    rest read; a licence file GitHub couldn't classify is read once, though
    under two URLs; none detected is left out (#4110)."""
    monkeypatch.setattr(discovery.time, "sleep", lambda seconds: None)
    asked = []

    def get(url, token, data=None):
        if data is not None:
            # A fresh answer each: one repository under two URLs, as the
            # case of a name GitHub ignores gives.
            found = {}
            for alias, owner, name in re.findall(
                    r'(r\d+): repository\(owner: "([^"]+)", name: "([^"]+)"\)', data["query"]):
                if name.lower() == "gpl":
                    found[alias] = repo("o/gpl", spdx="NOASSERTION")
                elif name == "none":
                    found[alias] = repo("o/none", spdx=None)
            return {"data": found}
        asked.append(url)
        return {"content": base64.b64encode(GPL3.encode("utf-8")).decode("ascii")}
    licences = discovery.forge_licences(
        ["https://github.com/o/gpl", "https://github.com/O/GPL.git", "https://github.com/o/none",
         "https://gitlab.com/g/b", "https://gitlab.com/g/c", "", "https://git.example/x"], "t",
        gitlab=lambda path: dict(repo("x"), url="https://gitlab.com/" + path,
                                 licenseInfo={"spdxId": "GPL-2.0-or-later"}),
        stats={"https://gitlab.com/g/b": dict(repo("x"), licenseInfo={"spdxId": "MIT"})},
        get=get, codeberg=lambda url: None)
    assert licences == {"github.com/o/gpl": "GPL-3.0-only", "gitlab.com/g/b": "MIT",
                        "gitlab.com/g/c": "GPL-2.0-or-later"}
    assert isinstance(licences["github.com/o/gpl"], Inferred)
    assert asked == ["https://api.github.com/repos/o/gpl/license"]


def test_forge_licences_reads_what_stats_left_unread():
    """A GitLab project's stats from a cut, its licence file unread, are read
    again for its licence; those with a licence or read are used (#4197)."""
    unread = dict(repo("x"), url="https://gitlab.com/g/other",
                  licenseInfo={"spdxId": discovery.UNCLASSIFIED})
    asked = []

    def gitlab(path):
        asked.append(path)
        return dict(unread, inferredLicence="GPL-3.0-only")
    licences = discovery.forge_licences(
        ["https://gitlab.com/g/other", "https://gitlab.com/g/mit", "https://gitlab.com/g/read"],
        gitlab=gitlab, codeberg=lambda url: None,
        stats={"https://gitlab.com/g/other": unread,
               "https://gitlab.com/g/mit": dict(repo("x"), licenseInfo={"spdxId": "MIT"}),
               "https://gitlab.com/g/read": dict(unread, inferredLicence="Apache-2.0")})
    assert asked == ["g/other"]
    assert licences == {"gitlab.com/g/other": "GPL-3.0-only", "gitlab.com/g/mit": "MIT",
                        "gitlab.com/g/read": "Apache-2.0"}


def test_gone_notes(tmp_path, monkeypatch):
    """Why each gone block may have gone: its repository read once at its
    ref, its configuration files, its own files, and the blocks importing it
    already (#4151)."""
    from amagama.tests.test_updater import block
    from amagama.updater.sources import load_sources
    monkeypatch.setattr(discovery.time, "sleep", lambda seconds: None)
    trees = {("https://github.com/o/moved", None): [".tx/config.old", "crowdin.yml", "po/af.po"],
             ("https://github.com/o/dropped", "dev"): ["README", "src/main.c"],
             ("https://github.com/o/kept", None): ["po/LINGUAS", "po/af.po", "po/zu.po"]}
    asked = []

    def tree(url, ref):
        asked.append((url, ref))
        if url == "https://github.com/o/flaky":
            raise FetchError("git clone: Could not resolve host")
        return trees.get((url, ref))
    written = {"tx-moved": {"url": "https://github.com/o/moved", "files": ["po/{lang}.po"]},
               "tx-dropped": {"url": "https://github.com/o/dropped", "ref": "dev",
                              "files": ["po/{lang}.po"]},
               "tx-kept": {"url": "https://github.com/o/kept", "files": ["po/{lang}.po"]},
               "tx-lost": {"url": "https://github.com/o/lost", "files": ["po/{lang}.po"]},
               "tx-flaky": {"url": "https://github.com/o/flaky", "files": ["po/{lang}.po"]},
               "tx-mirrored": {"url": "https://gitlab.com/o/mirrored", "files": ["po/{lang}.po"]},
               # The same repository at the same ref: read once.
               "tx-moved-docs": {"url": "https://github.com/o/moved.git", "files": ["docs/{lang}.po"]}}
    path = tmp_path / "sources.toml"
    path.write_text(block("crowdin-moved", "git", url="https://github.com/O/moved.git",
                          files=["po/{lang}.po"])
                    + block("off", "git", url="https://github.com/o/moved", files=["x/{lang}.po"],
                            disabled="duplicates crowdin-moved")
                    + block("upstream", "git", url="https://git.example/o/mirrored",
                            mirror="https://gitlab.com/o/mirrored", files=["po/{lang}.po"]))
    notes = discovery.gone_notes(["tx-dropped", "tx-flaky", "tx-kept", "tx-lost", "tx-mirrored",
                                  "tx-moved", "tx-moved-docs", "tx-none"],
                                 written, load_sources(str(path), disabled=True), tree=tree)
    assert notes == {
        "tx-moved": ["configuration: crowdin",
                     "its files are still there: it can be kept by hand under its name",
                     "also imported by `crowdin-moved`"],
        "tx-dropped": ["no translation configuration left", "its files are gone"],
        "tx-kept": ["configuration: linguas",
                    "its files are still there: it can be kept by hand under its name"],
        "tx-lost": ["repository or ref HEAD not found"],
        "tx-flaky": ["repository not read: git clone: Could not resolve host"],
        "tx-mirrored": ["repository or ref HEAD not found", "also imported by `upstream`"],
        "tx-moved-docs": ["configuration: crowdin", "its files are gone",
                          "also imported by `crowdin-moved`"]}
    assert len(asked) == 6


def test_forge_licences_without_token():
    """Without a token, GitHub's repositories are left out, and said so."""
    logged = []
    licences = discovery.forge_licences(
        ["https://github.com/o/a", "https://github.com/o/a.git", "https://codeberg.org/c/d"],
        None, codeberg=lambda url: {"html_url": "https://codeberg.org/c/d",
                                    "licenses": ["MPL-2.0"]}, log=logged.append)
    assert licences == {"codeberg.org/c/d": "MPL-2.0"}
    assert logged[0] == ("1 repositories on GitHub are left without their licence: "
                         "set GITHUB_TOKEN.")


def test_repository_stats_needs_token():
    with pytest.raises(FetchError, match="GITHUB_TOKEN"):
        discovery.repository_stats(["https://github.com/o/a"], None)
    # None on GitHub: no token asked for.
    assert discovery.repository_stats(["https://salsa.debian.org/e/f"], None) == {}


def test_cut_blocks():
    """Kept: enough stars and pushed since, or on a kept host; skipped: the
    rest, each repository once, with its reason (#3481)."""
    blocks = [{"name": n, "url": u} for n, u in [
        ("a", "https://github.com/o/a"), ("a-docs", "https://github.com/o/a.git"),
        ("few", "https://github.com/o/few"), ("old", "https://github.com/o/old"),
        ("archived", "https://github.com/o/archived"), ("gone", "https://github.com/o/gone"),
        ("debian", "https://salsa.debian.org/e/f"), ("debian-2", "https://salsa.debian.org/e/f"),
        ("framagit", "https://framagit.org/g/h"), ("framagit-2", "https://framagit.org/g/h.git")]]
    found = {"https://github.com/o/a": repo_stats("https://github.com/o/a"),
             "https://github.com/o/a.git": repo_stats("https://github.com/o/a"),
             "https://github.com/o/few": repo_stats("https://github.com/o/few", stars=99),
             "https://github.com/o/old": repo_stats("https://github.com/o/old",
                                                    pushed="2024-12-31T00:00:00Z"),
             "https://github.com/o/archived": repo_stats("https://github.com/o/archived",
                                                         archived=True)}
    kept, skipped = discovery.cut_blocks(blocks, found, 100, datetime.date(2025, 1, 1),
                                         ["salsa.debian.org"])
    assert [block["name"] for block in kept] == ["a", "a-docs", "debian", "debian-2"]
    assert skipped == {("repositories", "fewer than 100 stars"): 1,
                       ("repositories", "not pushed since 2025-01-01"): 1,
                       ("repositories", "archived"): 1,
                       ("repositories", "no stars to read on github.com"): 1,
                       ("repositories", "on framagit.org, not a kept host"): 1}


def test_select_keeps_existing():
    """A repository that already has a block is kept whatever its stats,
    with why a new one would be left out; asked by name, URL, or another
    case (#4153)."""
    found = {"o/old": repo("o/old", pushed="2024-12-31T23:00:00Z"),
             "o/arch": repo("o/arch", archived=True), "o/few": repo("o/few", stars=5),
             "o/nolic": repo("o/nolic", spdx=None), "o/fork": repo("o/fork", fork=True),
             "o/new": repo("o/new", stars=5)}
    held = {}
    kept, skipped = discovery.select(
        found, 100, datetime.date(2025, 1, 1), held=held,
        existing={"https://github.com/o/old", "https://github.com/O/Arch.git",
                  "https://github.com/o/few/", "https://github.com/o/nolic",
                  "https://github.com/o/fork"})
    assert sorted(r["url"] for r in kept) == [
        "https://github.com/o/arch", "https://github.com/o/few", "https://github.com/o/fork",
        "https://github.com/o/nolic", "https://github.com/o/old"]
    assert skipped == {("repositories", "fewer than 100 stars"): 1}
    assert held == {"https://github.com/o/old": "not pushed since 2025-01-01",
                    "https://github.com/o/arch": "archived",
                    "https://github.com/o/few": "fewer than 100 stars",
                    "https://github.com/o/nolic": "no licence file",
                    "https://github.com/o/fork": "fork"}


def test_cut_blocks_keeps_existing():
    """A block's repository is kept whatever its stats, or with none to read
    (#4153)."""
    blocks = [{"name": n, "url": u} for n, u in [
        ("few", "https://github.com/o/few"), ("gone", "https://github.com/o/gone"),
        ("framagit", "https://framagit.org/g/h"), ("new", "https://github.com/o/new")]]
    found = {"https://github.com/o/few": repo_stats("https://github.com/o/few", stars=5),
             "https://github.com/o/new": repo_stats("https://github.com/o/new", stars=5)}
    held = {}
    kept, skipped = discovery.cut_blocks(
        blocks, found, 100, held=held,
        existing={"https://github.com/o/few", "https://github.com/o/gone",
                  "https://framagit.org/g/h.git"})
    assert [block["name"] for block in kept] == ["few", "gone", "framagit"]
    assert skipped == {("repositories", "fewer than 100 stars"): 1}
    assert held == {"https://github.com/o/few": "fewer than 100 stars",
                    "https://github.com/o/gone": "no stars to read on github.com",
                    "https://framagit.org/g/h": "on framagit.org, not a kept host"}


def test_command_keeps_existing(amagama_config, repository, tmp_path, monkeypatch):  # noqa: F811
    """A block's repository, archived since, keeps it, and the report says
    so; a new archived one is left out (#4153)."""
    sources = tmp_path / "sources.toml"
    sources.write_text('include = ["linguas.toml"]\n')
    output = tmp_path / "linguas.toml"
    output.write_text('[[block]]\nname = "linguas-mine"\ntitle = "repo"\nsource = "git"\n'
                      'url = "%s"\nfiles = ["po/{lang}.po"]\n' % repository.as_uri())
    amagama_config(UPDATER_SOURCES=str(sources))
    monkeypatch.setenv("GITHUB_TOKEN", "t")
    monkeypatch.setattr(discovery, "search",
                        lambda query, token, pause=6, **kwargs: (["org/repo", "org/new"], False))
    monkeypatch.setattr(discovery, "stats", lambda names, token: {
        "org/repo": dict(repo("org/repo", archived=True), url=repository.as_uri()),
        "org/new": repo("org/new", archived=True)})
    report = tmp_path / "report.md"
    result = CliRunner().invoke(manage, ("discover_sources", "linguas", "--prefix", "linguas",
                                         "--no-verify", "--output", str(output),
                                         "--report", str(report)))
    assert result.exit_code == 0, result.output
    assert "Skipped 1 repositories: archived." in result.output
    assert "Kept 1 repositories that already had blocks" in result.output
    assert [b.name for b in load_sources(str(sources))] == ["linguas-mine"]
    text = report.read_text()
    assert "## Kept, though new candidates like them would be left out (1)" in text
    assert "- %s: archived" % repository.as_uri() in text
    assert "## Gone" not in text


def test_select_keeps_existing_renamed():
    """A renamed repository keeps its block though its new name comes first
    and it fails the cuts now (#4153)."""
    found = {"New/Proj": repo("New/Proj", stars=5), "old/proj": repo("New/Proj", stars=5)}
    held = {}
    kept, skipped = discovery.select(found, 100, existing={"https://github.com/old/proj"},
                                     held=held)
    assert [r["url"] for r in kept] == ["https://github.com/New/Proj"]
    assert skipped == {}
    assert held == {"https://github.com/New/Proj": "fewer than 100 stars"}


class HeadedResponse(Response):
    """A response with headers, as urlopen()'s has."""

    def __init__(self, body, **headers):
        super().__init__(body)
        self.headers = {key.replace("_", "-"): value for key, value in headers.items()}


def test_github_notes_limits(monkeypatch):
    """Each response's rate limit is kept by its API path, a refusal's too
    (#4162)."""
    monkeypatch.setattr(discovery, "LIMITS", {})
    answers = [HeadedResponse(b'{"ok": 1}', X_RateLimit_Remaining="7", X_RateLimit_Reset="1060"),
               http_error(403, X_RateLimit_Remaining="0", X_RateLimit_Reset="1120"),
               HeadedResponse(b'{"ok": 2}')]

    def urlopen(request, timeout):
        answer = answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer

    monkeypatch.setattr(discovery, "urlopen", urlopen)
    monkeypatch.setattr(discovery, "time", types.SimpleNamespace(sleep=lambda seconds: None))
    discovery.github("https://api.github.com/search/code?q=a", "t")
    assert discovery.LIMITS == {"/search/code": (7, 1060)}
    # Refused, then answered without the headers: the refusal's stays.
    discovery.github("https://api.github.com/search/issues?q=b", "t")
    assert discovery.LIMITS == {"/search/code": (7, 1060), "/search/issues": (0, 1120)}


@pytest.mark.parametrize("limit, reserve, expected", [
    (None, 0, 0), ((5, 1030), 3, 0), ((3, 1030), 3, 31), ((0, 1030), 0, 31),
    # A reset already past: a second, in case the clocks differ; never longer
    # than LIMIT_WAIT.
    ((0, 990), 0, 1), ((0, 9000), 0, discovery.LIMIT_WAIT)])
def test_limit_wait(monkeypatch, limit, reserve, expected):
    monkeypatch.setattr(discovery, "LIMITS", {"/search/code": limit} if limit else {})
    monkeypatch.setattr(discovery, "time", types.SimpleNamespace(time=lambda: 1000))
    assert discovery.limit_wait("https://api.github.com/search/code?q=x", reserve) == expected


def test_search_paces_by_limit(monkeypatch):
    """With no more than reserve searches left of the token's limit, a
    search waits for its reset; then the pause again (#4162)."""
    clock = Clock()
    clock.time = lambda: 1000 + clock.now
    monkeypatch.setattr(discovery, "time", clock)
    monkeypatch.setattr(discovery, "LIMITS", {"/search/code": (3, 1030)})
    get, asked = searcher({"0..63": 1, "64..127": 1})

    def counted(url, token):
        # Other processes used the rest; then a fresh minute.
        data = get(url, token)
        discovery.LIMITS["/search/code"] = (9, 1000 + int(clock.now) + 60)
        return data

    logged = []
    discovery.search("filename:LINGUAS", "t", pause=6, get=counted, reserve=3, log=logged.append)
    assert clock.slept[0] == 31 and clock.slept[1:] == [6] * (len(asked) - 1)
    assert logged[0] == "3 searches left of the token's limit: waiting 31 s for its reset"
    # No reserve: only the pause, from the second request.
    clock.slept.clear()
    discovery.LIMITS["/search/code"] = (3, int(clock.time()) + 30)
    discovery.search("filename:LINGUAS", "t", pause=6, get=get)
    assert clock.slept == [6] * (len(asked) // 2 - 1)


def test_search_limit_wait_past_deadline(monkeypatch):
    """A wait for the limit's reset that would end past the deadline stops
    the search there, rather than sending one more request after it
    (#4162)."""
    clock = Clock()
    clock.time = lambda: 1000 + clock.now
    monkeypatch.setattr(discovery, "time", clock)
    monkeypatch.setattr(discovery, "LIMITS", {"/search/code": (0, 1060)})
    get, asked = searcher({"0..63": 1})
    names, incomplete = discovery.search("filename:LINGUAS", "t", pause=6, get=get,
                                         deadline=30, reserve=0)
    assert asked == [] and clock.slept == []
    assert incomplete


def test_renamed():
    """A repository GitHub answers under another name was renamed (#4199)."""
    found = {"old/proj": repo("Owner/Proj"), "Owner/Proj": repo("Owner/Proj"),
             "o/same": repo("o/same"),
             "https://gitlab.com/g/p": {"url": "https://gitlab.com/g/p"}}
    assert discovery.renamed(found) == {"github.com/owner/proj": {"github.com/old/proj"}}
