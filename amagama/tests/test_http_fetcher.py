#
# Copyright (C) amaGama contributors.
#
# This file is part of amaGama. It is distributed under the GPL3 or
# later license. See the LICENSE file for a copy of the license and
# the AUTHORS.md file for copyright and authorship information.


import contextlib
import http.client
import io
import os
import socket
import ssl
import subprocess
import tarfile
import threading
import time
import types
import urllib.error

import pytest

from amagama.updater import fetchers
from amagama.updater.fetchers import FetchError, HttpPerLanguage
from amagama.updater.sources import Block


@pytest.fixture
def fetcher(monkeypatch):
    fetcher = HttpPerLanguage({"base_url": "https://example.org/compendia",
                               "path": "{lang}/{lang}.po", "pause": 0})
    monkeypatch.setattr(fetcher, "languages", lambda: ["fr"])

    def server_error(*args):
        raise FetchError("https://example.org/compendia/fr/fr.po: HTTP Error 500", 500)
    monkeypatch.setattr(fetchers, "http_fingerprint", server_error)
    monkeypatch.setattr(fetchers, "download", server_error)
    return fetcher


def test_rate_limit_wait():
    assert fetchers.rate_limit_wait(
        {"X-RateLimit-Remaining": "0", "X-RateLimit-Reset": "1000000100"}, 60) <= fetchers.MAX_WAIT
    assert fetchers.rate_limit_wait({}, 60) == 60
    # GitHub rounds Retry-After down.
    assert fetchers.rate_limit_wait({"Retry-After": "1"}, 60) == 2
    assert fetchers.rate_limit_wait({"Retry-After": "5000"}, 60) == fetchers.MAX_WAIT


def test_http_error_keeps_headers(monkeypatch):
    headers = http.client.HTTPMessage()
    headers["Retry-After"] = "623"

    def refuse(request, timeout):
        raise urllib.error.HTTPError(request.full_url, 429, "Too Many Requests", headers, None)
    monkeypatch.setattr(fetchers, "urlopen", refuse)
    with pytest.raises(FetchError) as error:
        fetchers.http_text("https://example.org/api/")
    assert error.value.status == 429
    assert error.value.headers["Retry-After"] == "623"
    assert error.value.transient


def failing(errors, body=b"ok"):
    """An urlopen raising errors in turn, then answering body; its requests."""
    requests = []

    def urlopen(request, timeout):
        requests.append(request.full_url)
        if errors:
            raise errors.pop(0)
        response = io.BytesIO(body)
        response.headers = {"Content-Length": str(len(body))}
        return response
    return urlopen, requests


def http_error(code):
    return urllib.error.HTTPError("https://example.org/x", code, "error", http.client.HTTPMessage(), None)


@pytest.mark.parametrize("error", [
    http_error(503), http_error(429),
    urllib.error.URLError(ConnectionResetError("reset")), TimeoutError("timed out")])
def test_transient_errors_retried(monkeypatch, pauses, error):
    urlopen, requests = failing([error, error])
    monkeypatch.setattr(fetchers, "urlopen", urlopen)
    assert fetchers.http_text("https://example.org/x") == "ok"
    assert pauses == [fetchers.RETRY_WAIT, 2 * fetchers.RETRY_WAIT]
    assert len(requests) == 3


@pytest.mark.parametrize("error", [
    http_error(404), http_error(403), urllib.error.URLError("unknown url type: gopher"),
    urllib.error.URLError(ssl.SSLCertVerificationError("certificate verify failed"))])
def test_lasting_errors_not_retried(monkeypatch, pauses, error):
    urlopen, requests = failing([error])
    monkeypatch.setattr(fetchers, "urlopen", urlopen)
    with pytest.raises(FetchError):
        fetchers.http_text("https://example.org/x")
    assert pauses == []
    assert len(requests) == 1


def test_failing_host_tried_once(monkeypatch, pauses):
    errors = [http_error(503)] * (fetchers.RETRIES + 2)
    urlopen, requests = failing(errors)
    monkeypatch.setattr(fetchers, "urlopen", urlopen)
    with pytest.raises(FetchError, match="503"):
        fetchers.http_text("https://example.org/a")
    assert len(requests) == 1 + fetchers.RETRIES
    # The host's next request isn't held up as long again.
    with pytest.raises(FetchError, match="503"):
        fetchers.http_text("https://example.org/b")
    assert len(requests) == 2 + fetchers.RETRIES
    assert len(pauses) == fetchers.RETRIES
    # Until one works.
    assert fetchers.http_text("https://example.org/c") == "ok"
    errors.append(http_error(503))
    assert fetchers.http_text("https://example.org/d") == "ok"
    assert len(pauses) == fetchers.RETRIES + 1


def limited(seconds, code=429):
    headers = http.client.HTTPMessage()
    headers["Retry-After"] = str(seconds)
    return urllib.error.HTTPError("https://example.org/x", code, "limited", headers, None)


@pytest.fixture
def closing():
    with fetchers.closing_rate_limited_hosts():
        yield


def test_rate_limited_host_closed(monkeypatch, pauses, closing):
    """In a fetch run, a host asking for a long wait isn't waited for, nor
    asked again until it's over; other hosts go on (#4129)."""
    now = [1000.0]
    monkeypatch.setattr(fetchers.time, "monotonic", lambda: now[0])
    urlopen, requests = failing([limited(3600)])
    monkeypatch.setattr(fetchers, "urlopen", urlopen)
    with pytest.raises(fetchers.HostClosed, match=r"asked us to wait \(HTTP 429\) until "
                       r"\d{4}-\d\d-\d\d \d\d:\d\d UTC\Z"):
        fetchers.http_text("https://example.org/a")
    assert pauses == [] and len(requests) == 1
    # Not asked again: skipped at once, unsent, as transient.
    with pytest.raises(fetchers.HostClosed, match="not requested") as error:
        fetchers.http_text("https://example.org/b")
    assert error.value.transient and len(requests) == 1
    assert fetchers.http_text("https://other.example/c") == "ok"
    # The whole hour, not MAX_WAIT.
    now[0] += fetchers.MAX_WAIT + 1
    with pytest.raises(fetchers.HostClosed, match="not requested"):
        fetchers.http_text("https://example.org/d")
    now[0] += 3600
    assert fetchers.http_text("https://example.org/e") == "ok"
    assert len(requests) == 3


@pytest.mark.parametrize("error", [limited(900, 403), limited(900)])
def test_rate_limited_forbidden_closed(monkeypatch, pauses, error, closing):
    """A 403 with Retry-After is a rate limit too."""
    urlopen, requests = failing([error])
    monkeypatch.setattr(fetchers, "urlopen", urlopen)
    with pytest.raises(FetchError):
        fetchers.http_text("https://example.org/a")
    with pytest.raises(FetchError, match="not requested"):
        fetchers.http_text("https://example.org/b")
    assert len(requests) == 1 and pauses == []


def test_long_rate_limit_waited_out_elsewhere(monkeypatch, pauses):
    """Outside a fetch run (a generator, which must finish) a long wait is
    slept through, at most MAX_WAIT."""
    urlopen, requests = failing([limited(3600)])
    monkeypatch.setattr(fetchers, "urlopen", urlopen)
    assert fetchers.http_text("https://example.org/a") == "ok"
    assert pauses == [fetchers.MAX_WAIT] and len(requests) == 2


def test_short_rate_limit_slept(monkeypatch, pauses, closing):
    urlopen, requests = failing([limited(5)])
    monkeypatch.setattr(fetchers, "urlopen", urlopen)
    assert fetchers.http_text("https://example.org/a") == "ok"
    assert pauses == [6] and len(requests) == 2


def git_failure(stderr):
    return subprocess.CalledProcessError(128, ["git"], stderr=stderr)


def test_git_network_failure_retried(monkeypatch, pauses):
    answers = [git_failure("fatal: unable to access 'https://git.example/r/': "
                           "Could not resolve host: git.example"),
               subprocess.CompletedProcess(["git"], 0, stdout="abc\tHEAD\n")]

    def run(*args, **kwargs):
        answer = answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer
    monkeypatch.setattr(fetchers.subprocess, "run", run)
    assert fetchers.run_tool("git", "ls-remote", "https://git.example/r", "HEAD") == "abc\tHEAD\n"
    assert pauses == [fetchers.RETRY_WAIT]


def test_git_host_from_url(monkeypatch, pauses):
    # A failing mirror doesn't stop the upstream's retries.
    fetchers._failing_hosts.add("mirror.example")
    answers = [git_failure("fatal: early EOF"), subprocess.CompletedProcess(["git"], 0, stdout="")]

    def run(*args, **kwargs):
        answer = answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer
    monkeypatch.setattr(fetchers.subprocess, "run", run)
    fetchers.run_tool("git", "ls-remote", "https://up.example/r", "HEAD", host="mirror.example")
    assert pauses == [fetchers.RETRY_WAIT]


def test_shallow_race_tried_again(pauses):
    """A fetch that met another git process rewriting the repository's
    shallow file is tried once more, its host not marked as failing
    (#4143)."""
    answers = [FetchError("git fetch: fatal: shallow file has changed since we read it"), "ok"]

    def attempt():
        answer = answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer
    assert fetchers._again_after_race(attempt) == "ok"
    assert pauses == [fetchers.RACE_WAIT] and fetchers._failing_hosts == set()
    # Another error isn't.
    with pytest.raises(FetchError, match="not found"):
        fetchers._again_after_race(lambda: (_ for _ in ()).throw(FetchError("repository not found")))
    assert pauses == [fetchers.RACE_WAIT]


def test_git_lasting_failure_not_retried(monkeypatch, pauses):
    calls = []

    def run(*args, **kwargs):
        calls.append(args)
        raise git_failure("remote: Repository not found.\nfatal: repository not found")
    monkeypatch.setattr(fetchers.subprocess, "run", run)
    with pytest.raises(FetchError, match="not found"):
        fetchers.run_tool("git", "ls-remote", "https://git.example/r", "HEAD")
    assert len(calls) == 1
    assert pauses == []


def test_rate_limited_403_is_not_missing(fetcher, monkeypatch):
    def limited(url):
        raise FetchError(url + ": HTTP Error 403", 403, {"Retry-After": "5"}, transient=True)
    monkeypatch.setattr(fetchers, "http_fingerprint", limited)
    with pytest.raises(FetchError, match="403"):
        fetcher.fingerprint()

    def forbidden(url):
        raise FetchError(url + ": HTTP Error 403", 403)
    monkeypatch.setattr(fetchers, "http_fingerprint", lambda url: None)
    missing = fetcher.fingerprint()
    monkeypatch.setattr(fetchers, "http_fingerprint", forbidden)
    assert fetcher.fingerprint() == missing


def test_url(fetcher):
    assert fetcher.url("pt_BR") == "https://example.org/compendia/pt_BR/pt_BR.po"


def test_server_error_stops_fingerprint(fetcher):
    with pytest.raises(FetchError, match="HTTP Error 500"):
        fetcher.fingerprint()


def test_server_error_stops_fetch(fetcher, tmp_path):
    with pytest.raises(FetchError, match="HTTP Error 500"):
        fetcher.fetch(str(tmp_path))


def test_fetch_some_languages(fetcher, monkeypatch, tmp_path):
    monkeypatch.setattr(fetcher, "languages", lambda: ["de", "fr"])
    monkeypatch.setattr(fetchers, "download", lambda url, path: open(path, "w").close())
    assert fetcher.fetch(str(tmp_path), ["fr"]) == [("fr/fr.po", "fr")]


@pytest.mark.parametrize("length, body, pause, close_after", [
    # A byte now and then.
    (b"Content-Length: 6\r\n", [bytes([byte]) for byte in b"af.po\n"], 0.5, 0),
    # All of a reply of no length, but the connection held open.
    (b"", [b"af.po\n"], 0, 1.5),
])
def test_slow_download_times_out(monkeypatch, tmp_path, length, body, pause, close_after):
    """A reply still coming at DEADLINE is cut off."""
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen(1)

    def trickle():
        connection, _ = listener.accept()
        with connection, contextlib.suppress(OSError):
            connection.recv(4096)
            connection.sendall(b"HTTP/1.1 200 OK\r\n" + length + b"\r\n")
            for piece in body:
                connection.sendall(piece)
                time.sleep(pause)
            time.sleep(close_after)
    threading.Thread(target=trickle, daemon=True).start()
    monkeypatch.setattr(fetchers, "DEADLINE", 1, raising=False)
    url = "http://127.0.0.1:%d/af.po" % listener.getsockname()[1]
    try:
        with pytest.raises(FetchError, match="took more than 1 seconds"):
            fetchers.download(url, str(tmp_path / "af.po"))
    finally:
        listener.close()


@pytest.mark.parametrize("parts", [("fr",), ("fr", "fr.po"), ("a/../fr",)])
def test_inside(parts, tmp_path):
    assert fetchers.inside(str(tmp_path), *parts) == os.path.normpath(os.path.join(tmp_path, *parts))


@pytest.mark.parametrize("parts", [("..",), (".",), ("../x",), ("fr", "../../x"), ("/etc",)])
def test_inside_refuses(parts, tmp_path):
    with pytest.raises(FetchError, match="not a path in the fetch"):
        fetchers.inside(str(tmp_path), *parts)


def test_listed_code_outside_fetch(monkeypatch, tmp_path):
    """A listing entry that decodes to ../ isn't fetched outside the fetch."""
    fetcher = HttpPerLanguage({"base_url": "https://example.org/compendia",
                               "path": "{lang}/{lang}.po", "pause": 0})
    monkeypatch.setattr(fetchers, "http_text", lambda url: '<a href="%2e%2e%2fescaped/">x</a>')
    monkeypatch.setattr(fetchers, "download", lambda url, path: open(path, "w").close())
    assert fetcher.languages() == ["../escaped"]
    with pytest.raises(FetchError, match="not a path in the fetch"):
        fetcher.fetch(str(tmp_path / "out"))
    assert not (tmp_path / "escaped").exists()


def test_block_refuses_path_outside_fetch(monkeypatch, tmp_path):
    """A fetcher's path outside the fetch isn't removed as an unknown language."""
    victim = tmp_path / "victim"
    victim.mkdir()
    (victim / "notes.txt").write_text("keep")
    block = Block("x", "X", "http", base_url="https://example.org/", path="{lang}/{lang}.po")
    monkeypatch.setattr(block.fetcher, "fetch", lambda dest: [("../victim/notes.txt", "xx")])
    monkeypatch.setattr(block, "fingerprint", lambda cache_dir: None)
    monkeypatch.setattr(block.fetcher, "rotates", False)
    with pytest.raises(FetchError, match="not a path in the fetch"):
        block.fetch(str(tmp_path))
    assert (victim / "notes.txt").read_text() == "keep"


@pytest.fixture
def server():
    """A local HTTP server sending replies[path] as raw bytes, then closing."""
    replies = {}
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen(5)

    def serve():
        while True:
            try:
                connection, _ = listener.accept()
            except OSError:
                return
            with connection:
                request = connection.recv(4096).decode("latin-1")
                connection.sendall(replies[request.split()[1]])
    threading.Thread(target=serve, daemon=True).start()
    yield "http://127.0.0.1:%d" % listener.getsockname()[1], replies
    with contextlib.suppress(OSError):
        listener.shutdown(socket.SHUT_RDWR)
    listener.close()


def test_connect_timeout_per_address(server, monkeypatch):
    """Each of a host's addresses gets CONNECT_TIMEOUT to connect, so one that
    can't be reached costs that, not TIMEOUT; reads then get TIMEOUT (#4057)."""
    url, replies = server
    replies["/x"] = b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\nok"
    connected = []
    create = socket.create_connection

    def spy(address, timeout, *args):
        sock = create(address, timeout, *args)
        connected.append((timeout, sock))
        return sock
    monkeypatch.setattr(fetchers.socket, "create_connection", spy)
    with fetchers._request(url + "/x") as response:
        assert response.read() == b"ok"
        [(timeout, sock)] = connected
        assert timeout == fetchers.CONNECT_TIMEOUT < fetchers.TIMEOUT
        assert sock.gettimeout() == fetchers.TIMEOUT
    # No timeout: reads as long as it takes, connects within CONNECT_TIMEOUT.
    request = fetchers.urllib.request.Request(url + "/x")
    with fetchers.urlopen(request, timeout=None) as response:
        assert response.read() == b"ok"
        timeout, sock = connected[-1]
        assert timeout == fetchers.CONNECT_TIMEOUT and sock.gettimeout() is None


def test_download(server, tmp_path):
    url, replies = server
    replies["/fr.po"] = b"HTTP/1.1 200 OK\r\nContent-Length: 5\r\n\r\nfr po"
    fetchers.download(url + "/fr.po", str(tmp_path / "fr.po"))
    assert (tmp_path / "fr.po").read_bytes() == b"fr po"


def test_read_error_retried(monkeypatch, pauses):
    class Reset(io.BytesIO):
        headers = {}

        def read1(self, size):
            raise ConnectionResetError("reset")
    monkeypatch.setattr(fetchers, "urlopen", lambda request, timeout: Reset())
    with pytest.raises(FetchError, match="reset") as error:
        fetchers.http_text("https://example.org/x")
    assert error.value.transient
    assert len(pauses) == fetchers.RETRIES


def test_short_text_retried(server, pauses):
    url, replies = server
    replies["/api/"] = b"HTTP/1.1 200 OK\r\nContent-Length: 1000\r\n\r\n" + b"x" * 10
    with pytest.raises(FetchError, match="got 10 of 1000 bytes"):
        fetchers.http_text(url + "/api/")
    assert len(pauses) == fetchers.RETRIES


def test_short_download_fails(server, tmp_path):
    url, replies = server
    replies["/fr.po"] = b"HTTP/1.1 200 OK\r\nContent-Length: 1000\r\n\r\n" + b"x" * 10
    with pytest.raises(FetchError, match="got 10 of 1000 bytes"):
        fetchers.download(url + "/fr.po", str(tmp_path / "fr.po"))


def test_cut_chunked_download_fails(server, tmp_path):
    url, replies = server
    replies["/fr.po"] = b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n10\r\nfr po"
    with pytest.raises(FetchError, match="IncompleteRead"):
        fetchers.download(url + "/fr.po", str(tmp_path / "fr.po"))


def test_text_not_utf8_fails(server):
    url, replies = server
    replies["/"] = b"HTTP/1.1 200 OK\r\nContent-Length: 4\r\n\r\n\xff\xfe<a"
    with pytest.raises(FetchError, match="can't decode"):
        fetchers.http_text(url + "/")


def test_truncated_tarball_fails(tmp_path):
    path = tmp_path / "fr.tgz"
    with tarfile.open(path, "w:gz") as tar:
        data = os.urandom(100000)
        info = tarfile.TarInfo("fr/fr.po")
        info.size = len(data)
        tar.addfile(info, io.BytesIO(data))
    path.write_bytes(path.read_bytes()[:20000])
    with pytest.raises(FetchError, match="fr.tgz"):
        fetchers.extract_tarball(str(path), str(tmp_path / "out"))


class TestListingFails(object):
    """A listing that fails, served as a success, keeps the last fetch."""

    @pytest.fixture
    def listing(self, monkeypatch):
        pages = {}
        monkeypatch.setattr(fetchers, "http_text", lambda url: pages["listing"])
        monkeypatch.setattr(fetchers, "download", lambda url, path: open(path, "w").write(
            'msgid ""\nmsgstr ""\n\nmsgid "a"\nmsgstr "b"\n'))
        monkeypatch.setattr(fetchers.time, "sleep", lambda seconds: None)
        return pages

    def block(self):
        return Block("debian", "Debian", "http", base_url="https://example.org/",
                     path="{lang}/{lang}.po", max_age_days=1)

    def fetch_all(self, listing, cache, *langs):
        listing["listing"] = "".join('<a href="%s/">%s</a>' % (lang, lang) for lang in langs)
        state = self.block().fetch(str(cache))
        assert sorted(lang for path, lang in state["files"]) == sorted(langs)

    def test_no_languages(self, listing, tmp_path):
        self.fetch_all(listing, tmp_path, "af", "fr")
        listing["listing"] = "<html>Down for maintenance</html>"
        with pytest.raises(FetchError, match="0 languages listed, 2 last time"):
            self.block().fetch(str(tmp_path))
        assert sorted(os.listdir(tmp_path / "debian")) == ["af", "fetched.json", "fr"]

    def test_few_languages(self, listing, tmp_path):
        self.fetch_all(listing, tmp_path, "af", "de", "fr", "zu")
        listing["listing"] = '<a href="af/">af</a>'
        with pytest.raises(FetchError, match="1 languages listed, 4 last time"):
            self.block().fetch(str(tmp_path))

    def test_nothing_fetched(self, monkeypatch, tmp_path):
        block = Block("x", "X", "http", base_url="https://example.org/", path="{lang}/{lang}.po")
        monkeypatch.setattr(block.fetcher, "rotates", False)
        monkeypatch.setattr(block, "fingerprint", lambda cache_dir: None)
        monkeypatch.setattr(block.fetcher, "fetch", lambda dest: [])
        with pytest.raises(FetchError, match="no files fetched"):
            block.fetch(str(tmp_path))


def test_fetch_run_closes_rate_limited_hosts(monkeypatch, amagama_config, tmp_path):
    """fetch_sources fetches its blocks closing rate-limited hosts (#4129)."""
    from click.testing import CliRunner

    from amagama.cli import manage
    from amagama.tests.test_updater import block
    from amagama.updater import sources
    seen = []

    def fetch(self, cache_dir):
        seen.append(fetchers._CLOSING.get())
        raise FetchError("example.org: rate limited")
    monkeypatch.setattr(sources.Block, "fetch", fetch)
    path = tmp_path / "sources.toml"
    path.write_text(block("a", "translationproject"))
    amagama_config(UPDATER_SOURCES=str(path), UPDATER_CACHE_DIR=str(tmp_path / "cache"),
                   STATS_FILE=str(tmp_path / "stats.json"))
    result = CliRunner().invoke(manage, ("fetch_sources",))
    # The run ends as a run with a failed block does, not with an error.
    assert (result.exit_code, type(result.exception)) == (1, SystemExit), result.output
    assert "a: failed: example.org: rate limited" in result.output
    assert seen == [True] and fetchers._CLOSING.get() is False


def test_closed_host_open_outside_a_fetch_run(monkeypatch, pauses):
    """A host closed by a fetch run isn't closed to a generator after it."""
    monkeypatch.setattr(fetchers, "_closed_hosts", {"example.org": (float("inf"), 0, 429)})
    urlopen, requests = failing([])
    monkeypatch.setattr(fetchers, "urlopen", urlopen)
    assert fetchers.http_text("https://example.org/a") == "ok"


def test_huge_retry_after_closed_for_a_day(monkeypatch, pauses, closing):
    urlopen, requests = failing([limited("9" * 400)])
    monkeypatch.setattr(fetchers, "urlopen", urlopen)
    with pytest.raises(FetchError, match="429"):
        fetchers.http_text("https://example.org/a")
    assert fetchers._closed_hosts["example.org"][0] <= \
        fetchers.time.monotonic() + fetchers.LONGEST_CLOSE


def test_forbidden_with_reset_is_a_rate_limit(monkeypatch, pauses, closing):
    """A 403 saying when its limit resets, without Retry-After, closes too."""
    import time as real_time
    headers = http.client.HTTPMessage()
    headers["X-RateLimit-Remaining"] = "0"
    headers["X-RateLimit-Reset"] = str(int(real_time.time()) + 3600)
    error = urllib.error.HTTPError("https://example.org/x", 403, "limited", headers, None)
    urlopen, requests = failing([error])
    monkeypatch.setattr(fetchers, "urlopen", urlopen)
    with pytest.raises(FetchError) as raised:
        fetchers.http_text("https://example.org/a")
    assert raised.value.transient
    with pytest.raises(FetchError, match="not requested"):
        fetchers.http_text("https://example.org/b")
    assert len(requests) == 1


def test_update_closes_rate_limited_hosts(monkeypatch, amagama_config, tmp_path):
    """update's own fetch closes rate-limited hosts as fetch_sources does."""
    from click.testing import CliRunner

    from amagama.cli import manage
    from amagama.updater import pipeline
    seen = []
    monkeypatch.setattr(pipeline, "update", lambda *args, **kwargs: seen.append(
        fetchers._CLOSING.get()) or {})
    amagama_config(UPDATER_SOURCES=str(tmp_path / "sources.toml"),
                   UPDATER_CACHE_DIR=str(tmp_path / "cache"))
    result = CliRunner().invoke(manage, ("update", "-s", "en"))
    assert result.exit_code == 0, result.output
    assert seen == [True]


def test_fetch_run_skips_closed_host(monkeypatch, amagama_config, tmp_path):
    """A block whose host is closed is skipped, not failed: no failure
    recorded, the run doesn't fail (#4141)."""
    from click.testing import CliRunner

    from amagama.cli import manage
    from amagama.tests.test_updater import block
    from amagama.updater import sources

    def fetch(self, cache_dir):
        raise fetchers.HostClosed("l10n.gnome.org", 0, 429)
    monkeypatch.setattr(sources.Block, "fetch", fetch)
    path = tmp_path / "sources.toml"
    path.write_text(block("a", "translationproject"))
    cache = tmp_path / "cache"
    amagama_config(UPDATER_SOURCES=str(path), UPDATER_CACHE_DIR=str(cache),
                   STATS_FILE=str(tmp_path / "stats.json"))
    result = CliRunner().invoke(manage, ("fetch_sources",))
    assert result.exit_code == 0, result.output
    assert ("a: skipped: l10n.gnome.org asked us to wait (HTTP 429) until 1970-01-01 00:00 UTC; "
            "not requested") in result.output
    [a] = sources.load_sources(str(path))
    assert a.failures(str(cache)) is None


def test_fetch_run_skip_ends_failures(monkeypatch, amagama_config, tmp_path):
    """A skip ends a block's failures in a row and is recorded until a run
    that doesn't skip the block; the alert's statistics don't list it, and a
    --check records nothing (#4209)."""
    import json

    from click.testing import CliRunner

    from amagama.cli import manage
    from amagama.tests.test_updater import block
    from amagama.updater import sources

    outcome = []

    def fetch(self, cache_dir):
        raise outcome[0]

    def changed(self, cache_dir):
        # A --check asks only this: closed, the host skips the block here too.
        if checking:
            raise outcome[0]
        return not unchanged
    checking = unchanged = False
    monkeypatch.setattr(sources.Block, "fetch", fetch)
    monkeypatch.setattr(sources.Block, "changed", changed)
    path = tmp_path / "sources.toml"
    path.write_text(block("a", "translationproject"))
    cache = str(tmp_path / "cache")
    stats_file = tmp_path / "stats.json"
    amagama_config(UPDATER_SOURCES=str(path), UPDATER_CACHE_DIR=cache,
                   STATS_FILE=str(stats_file))
    [a] = sources.load_sources(str(path))
    for _ in range(sources.FAILURES_TO_REPORT):
        a.record_failure(cache, "rate limited")
    outcome[:] = [fetchers.HostClosed("l10n.gnome.org", 0, 429)]
    result = CliRunner().invoke(manage, ("fetch_sources",))
    assert result.exit_code == 0, result.output
    assert a.failures(cache) is None
    assert a.skipped(cache)["reason"].startswith("l10n.gnome.org asked us to wait (HTTP 429)")
    assert json.loads(stats_file.read_text())["fetch"]["failing"] == []
    result = CliRunner().invoke(manage, ("sources_status", "--skipped"))
    assert "  skipped " in result.output and "1 blocks." in result.output
    assert "1 blocks." not in CliRunner().invoke(manage, ("sources_status", "--failing")).output

    outcome[:] = [fetchers.FetchError("404")]
    assert CliRunner().invoke(manage, ("fetch_sources",)).exit_code == 1
    assert a.skipped(cache) is None
    assert a.failures(cache)["runs"] == 1

    # A check records nothing: a skip doesn't end the failures, and a check
    # that does reach the host doesn't clear a skip.
    outcome[:] = [fetchers.HostClosed("l10n.gnome.org", 0, 429)]
    checking = True
    result = CliRunner().invoke(manage, ("fetch_sources", "--check"))
    assert result.exit_code == 0, result.output
    assert "a: skipped: " in result.output
    assert a.skipped(cache) is None
    assert a.failures(cache)["runs"] == 1
    checking = False
    assert CliRunner().invoke(manage, ("fetch_sources",)).exit_code == 0
    skip = a.skipped(cache)
    assert skip is not None
    checking, outcome[:] = False, [AssertionError("a check doesn't fetch")]
    result = CliRunner().invoke(manage, ("fetch_sources", "--check"))
    assert result.exit_code == 0, result.output
    assert a.skipped(cache) == skip
    # The host answered that nothing changed: the run didn't skip it.
    unchanged = True
    assert CliRunner().invoke(manage, ("fetch_sources",)).exit_code == 0
    assert a.skipped(cache) is None


@pytest.mark.parametrize("wait, refuse_again, tried", [
    (120, False, True),
    (120, True, True),
    (3600, False, False),
])
def test_fetch_run_fetches_late(monkeypatch, amagama_config, tmp_path, wait, refuse_again,
                                tried):
    """Blocks skipped for a closed host whose wait is over, or nearly, by the
    end of the run are fetched then, once, in the order they were skipped; a
    host that refuses again isn't tried again, and one with longer to wait
    isn't tried (#4166). Through the fetchers' own closing and reopening."""
    import time

    from click.testing import CliRunner

    from amagama.cli import manage
    from amagama.tests.test_updater import block
    from amagama.updater import sources
    sent = []

    def attempt(name):
        sent.append(name)
        if len(sent) == 1 or refuse_again:
            raise fetchers.FetchError("HTTP Error 429", 429, {"Retry-After": str(wait)})
        return {"files": [], "merged_languages": {}, "unknown_languages": []}

    def fetch(self, cache_dir):
        return fetchers.retrying("l10n.gnome.org", lambda: attempt(self.name))
    # The clocks move by what's slept.
    slept, wall, steady = [], time.time, time.monotonic
    monkeypatch.setattr(sources.Block, "fetch", fetch)
    monkeypatch.setattr(time, "sleep", slept.append)
    monkeypatch.setattr(time, "time", lambda: wall() + sum(slept))
    monkeypatch.setattr(time, "monotonic", lambda: steady() + sum(slept))
    # The fetchers have their own clock (the pauses fixture's): the same one.
    monkeypatch.setattr(fetchers, "time", types.SimpleNamespace(
        sleep=slept.append, time=time.time, monotonic=time.monotonic))
    path = tmp_path / "sources.toml"
    path.write_text(block("a", "translationproject") + block("b", "translationproject"))
    amagama_config(UPDATER_SOURCES=str(path), UPDATER_CACHE_DIR=str(tmp_path / "cache"),
                   STATS_FILE=str(tmp_path / "stats.json"))
    result = CliRunner().invoke(manage, ("fetch_sources",))
    assert result.exit_code == 0, result.output
    if not tried:
        # b's request not even sent.
        assert sent == ["a"] and slept == []
        assert "Tried again" not in result.output
        assert "l10n.gnome.org" in fetchers._closed_hosts
    elif refuse_again:
        # a's sent again and refused: b isn't tried, and the host stays closed.
        assert sent == ["a", "a"] and len(slept) == 1
        assert ("Tried again after their hosts' waits: 1 blocks: 0 fetched, 0 unchanged, "
                "0 failed; 2 still skipped.") in result.output
        assert "l10n.gnome.org" in fetchers._closed_hosts
    else:
        assert sent == ["a", "a", "b"] and len(slept) == 1
        assert ("Tried again after their hosts' waits: 2 blocks: 2 fetched, 0 unchanged, "
                "0 failed; 0 still skipped.") in result.output



def test_fetch_run_fetches_once_wait_is_over(monkeypatch, amagama_config, tmp_path):
    """A block skipped for a closed host is fetched as soon as the host's
    wait is over, before the run goes on, not at its end (#4166)."""
    import time

    from click.testing import CliRunner

    from amagama.cli import manage
    from amagama.tests.test_updater import block
    from amagama.updater import sources
    hosts = {"a": "l10n.gnome.org", "b": "example.org", "c": "example.org"}
    sent = []
    slept, wall, steady = [], time.time, time.monotonic

    def attempt(name):
        sent.append(name)
        if sent == ["a"]:
            raise fetchers.FetchError("HTTP Error 429", 429, {"Retry-After": "120"})
        if name == "b":
            # A long block: the wait passes meanwhile.
            slept.append(150)
        return {"files": [], "merged_languages": {}, "unknown_languages": []}

    def fetch(self, cache_dir):
        return fetchers.retrying(hosts[self.name], lambda: attempt(self.name))
    monkeypatch.setattr(sources.Block, "fetch", fetch)
    monkeypatch.setattr(time, "sleep", slept.append)
    monkeypatch.setattr(time, "time", lambda: wall() + sum(slept))
    monkeypatch.setattr(time, "monotonic", lambda: steady() + sum(slept))
    monkeypatch.setattr(fetchers, "time", types.SimpleNamespace(
        sleep=slept.append, time=time.time, monotonic=time.monotonic))
    path = tmp_path / "sources.toml"
    path.write_text("".join(block(name, "translationproject") for name in "abc"))
    amagama_config(UPDATER_SOURCES=str(path), UPDATER_CACHE_DIR=str(tmp_path / "cache"),
                   STATS_FILE=str(tmp_path / "stats.json"))
    result = CliRunner().invoke(manage, ("fetch_sources",))
    assert result.exit_code == 0, result.output
    # a again right after b, before c; nothing waited for.
    assert sent == ["a", "b", "a", "c"] and slept == [150]
    lines = result.output.splitlines()
    assert lines.index("a: 0 files, 0 languages.") < lines.index("c: 0 files, 0 languages.")
    assert ("Tried again after their hosts' waits: 1 blocks: 1 fetched, 0 unchanged, "
            "0 failed; 0 still skipped.") in result.output


def run_with_clock(monkeypatch, amagama_config, tmp_path, names, attempt, host):
    """fetch_sources over translationproject blocks named names, each
    fetch going through fetchers.retrying(host(name), attempt(name)), the
    clocks moving by what's slept; its output and what was slept."""
    import time

    from click.testing import CliRunner

    from amagama.cli import manage
    from amagama.tests.test_updater import block
    from amagama.updater import sources
    slept, wall, steady = [], time.time, time.monotonic

    def fetch(self, cache_dir):
        return fetchers.retrying(host(self.name), lambda: attempt(self.name, slept))
    monkeypatch.setattr(sources.Block, "fetch", fetch)
    monkeypatch.setattr(time, "sleep", slept.append)
    monkeypatch.setattr(time, "time", lambda: wall() + sum(slept))
    monkeypatch.setattr(time, "monotonic", lambda: steady() + sum(slept))
    monkeypatch.setattr(fetchers, "time", types.SimpleNamespace(
        sleep=slept.append, time=time.time, monotonic=time.monotonic))
    path = tmp_path / "sources.toml"
    path.write_text("".join(block(name, "translationproject") for name in names))
    amagama_config(UPDATER_SOURCES=str(path), UPDATER_CACHE_DIR=str(tmp_path / "cache"),
                   STATS_FILE=str(tmp_path / "stats.json"))
    result = CliRunner().invoke(manage, ("fetch_sources",))
    assert result.exit_code == 0, result.output
    return result.output, slept


def test_fetch_run_end_pass_looks_again(monkeypatch, amagama_config, tmp_path):
    """A block passed over at the end of a run, its wait over five minutes,
    is tried once waiting out a later block's wait brings it within them
    (#4166)."""
    sent = []
    waits = {"a": 360, "b": 240}

    def attempt(name, slept):
        sent.append(name)
        if sent.count(name) == 1:
            raise fetchers.FetchError("HTTP Error 429", 429, {"Retry-After": str(waits[name])})
        return {"files": [], "merged_languages": {}, "unknown_languages": []}
    output, slept = run_with_clock(monkeypatch, amagama_config, tmp_path, "ab", attempt,
                                   {"a": "one.example", "b": "two.example"}.get)
    assert sent == ["a", "b", "b", "a"] and len(slept) == 2
    assert ("Tried again after their hosts' waits: 2 blocks: 2 fetched, 0 unchanged, "
            "0 failed; 0 still skipped.") in output


def test_fetch_run_refuses_host_that_asked(monkeypatch, amagama_config, tmp_path):
    """A retried block refused by another host than the one it was skipped
    for leaves that host's blocks untried in the run (#4166)."""
    sent = []

    def attempt(name, slept):
        sent.append(name)
        if name == "c":
            slept.append(150)
        elif sent.count(name) == 1 or name == "a":
            raise fetchers.FetchError("HTTP Error 429", 429, {"Retry-After": "120"})
        return {"files": [], "merged_languages": {}, "unknown_languages": []}

    def host(name):
        # a's first fetch reaches one.example, its second two.example.
        return "one.example" if name == "a" and "a" not in sent else {
            "a": "two.example", "b": "two.example", "c": "three.example"}[name]
    output, slept = run_with_clock(monkeypatch, amagama_config, tmp_path, "abc", attempt, host)
    # a again after c, refused by two.example: b, two.example's, not sent.
    assert sent == ["a", "b", "c", "a"]
    assert ("Tried again after their hosts' waits: 1 blocks: 0 fetched, 0 unchanged, "
            "0 failed; 2 still skipped.") in output


def test_fetch_check_doesnt_wait(monkeypatch, amagama_config, tmp_path):
    """--check fetches nothing, so it doesn't wait for a closed host
    (#4166)."""
    import time

    from click.testing import CliRunner

    from amagama.cli import manage
    from amagama.tests.test_updater import block
    from amagama.updater import sources

    def changed(self, cache_dir):
        raise fetchers.HostClosed("l10n.gnome.org", time.time() + 60, 429)
    slept = []
    monkeypatch.setattr(sources.Block, "changed", changed)
    monkeypatch.setattr(time, "sleep", slept.append)
    path = tmp_path / "sources.toml"
    path.write_text(block("a", "translationproject"))
    amagama_config(UPDATER_SOURCES=str(path), UPDATER_CACHE_DIR=str(tmp_path / "cache"),
                   STATS_FILE=str(tmp_path / "stats.json"))
    result = CliRunner().invoke(manage, ("fetch_sources", "--check"))
    assert result.exit_code == 0, result.output
    assert slept == [] and "Tried again" not in result.output
