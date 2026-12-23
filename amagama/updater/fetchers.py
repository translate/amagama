#
# Copyright (C) amaGama contributors.
#
# This file is part of amaGama. It is distributed under the GPL3 or
# later license. See the LICENSE file for a copy of the license and
# the AUTHORS.md file for copyright and authorship information.


"""Fetch translation files from where projects publish them.

Each fetcher downloads one block's files into a directory and reports their
target languages, and computes a fingerprint cheaply enough to check weekly.
"""

import bz2
import contextlib
import contextvars
import datetime
import fnmatch
import functools
import gzip
import hashlib
import http.client
import io
import json
import logging
import lzma
import os
import posixpath
import re
import shutil
import socket
import ssl
import stat
import struct
import subprocess
import tarfile
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
import zipfile
import zlib

import flask
from translate.storage import po

from amagama import __version__
from amagama.updater import compressed
from amagama.updater.progress import Progress

USER_AGENT = "amaGama-updater/%s (+https://github.com/translate/amagama)" % __version__
TIMEOUT = 120
# The longest wait to connect to each of a host's addresses: one that can't
# be reached (an IPv6 route down) costs this, not TIMEOUT, before the next.
CONNECT_TIMEOUT = 10
# The longest a reply's body may take, though data keeps coming; TIMEOUT
# is for each read.
DEADLINE = 3600
# The longest wait for a rate limit to reset.
MAX_WAIT = 900
# A request or git command that fails in a way that can pass (a busy or
# briefly broken server, a dropped connection) is tried RETRIES more times,
# RETRY_WAIT seconds later and twice that the second time, or when the
# server's Retry-After says.
RETRIES = 2
RETRY_WAIT = 60
TRANSIENT_STATUSES = {408, 425, 429, 500, 502, 503, 504}
# git's messages for network failures that can pass.
TRANSIENT_GIT = re.compile(
    r"could not resolve host|failed to connect|connection reset|timed out"
    r"|early eof|unexpected disconnect|rpc failed|hung up unexpectedly|gnutls|ssl_read"
    r"|the requested url returned error: (?:408|429|5\d\d)", re.IGNORECASE)
# Another git process (a gc) rewrote a shared repository under a fetch: the
# repository's, not its host's, so tried again apart from retrying()
# (#4143).
SHALLOW_RACE = re.compile(r"shallow file has changed since we read it", re.IGNORECASE)
# Seconds before that fetch is tried again.
RACE_WAIT = 5
# Hosts still failing after their retries in this run: their requests are
# tried once, so a host that is down doesn't hold up every block on it.
_failing_hosts = set()
# Hosts that asked for a wait too long to sleep through in a fetch run (a
# 429's Retry-After), with when it ends (time.monotonic()): their requests
# fail at once, unsent, until then (#4129).
_closed_hosts = {}
# The longest a host is closed: the fetch unit's own limit, whatever a
# Retry-After says.
LONGEST_CLOSE = 24 * 60 * 60
# Whether such a host is closed: in a fetch run, whose blocks keep their
# last fetch and are tried again next run; elsewhere (a generator, which
# must finish) the wait is slept through.
_CLOSING = contextvars.ContextVar("closing_rate_limited_hosts", default=False)


@contextlib.contextmanager
def closing_rate_limited_hosts():
    """Within it, a host whose rate limit asks for a long wait is closed
    rather than waited for (retrying())."""
    token = _CLOSING.set(True)
    try:
        yield
    finally:
        _CLOSING.reset(token)


class FetchError(Exception):

    def __init__(self, message, status=None, headers=None, transient=None):
        super(FetchError, self).__init__(message)
        self.status = status
        self.headers = headers or {}
        self.transient = status in TRANSIENT_STATUSES if transient is None else transient


class HostClosed(FetchError):
    """A block's request not sent, or refused, as its host asked the fetch
    run to wait (closing_rate_limited_hosts()): the block is skipped, not
    failed (#4141)."""

    def __init__(self, host, until, status=None, sent=False):
        # Dated: a host can stay closed for a day (LONGEST_CLOSE).
        when = datetime.datetime.fromtimestamp(until, datetime.timezone.utc).strftime(
            "%Y-%m-%d %H:%M UTC")
        asked = "HTTP %d" % status if status else "rate limited"
        super(HostClosed, self).__init__(
            "%s asked us to wait (%s) until %s%s" % (host, asked, when,
                                                    "" if sent else "; not requested"),
            status, transient=True)
        self.host, self.until = host, until


def _again_after_race(attempt):
    """attempt(), tried once more if it met another git process rewriting
    the repository's shallow file; its host isn't marked as failing."""
    try:
        return attempt()
    except FetchError as e:
        if not SHALLOW_RACE.search(str(e)):
            raise
        time.sleep(RACE_WAIT)
        return attempt()


def rate_limit_wait(headers, default, longest=MAX_WAIT):
    """Seconds until a rate limit resets, from the response's headers, at
    most longest (None: as long as they say)."""
    if headers.get("Retry-After", "").isdigit():
        # Rounded down: "1" for 1.8 seconds.
        wait = int(headers["Retry-After"]) + 1
    elif headers.get("X-RateLimit-Remaining") == "0" and headers.get("X-RateLimit-Reset", "").isdigit():
        wait = max(int(headers["X-RateLimit-Reset"]) - time.time(), 0) + 1
    else:
        return default
    return wait if longest is None else min(wait, longest)


def retrying(host, attempt):
    """attempt(), tried again while it raises a transient FetchError; host's
    requests are tried once while it is failing. In a fetch run
    (closing_rate_limited_hosts()), a host that asks, by its rate limit,
    for a wait longer than RETRY_WAIT isn't waited for: it is closed, and
    its requests fail at once until the wait is over, so the run goes on
    with other hosts and its blocks stay due (#4129)."""
    closed = _closed_hosts.get(host) if _CLOSING.get() else None
    if closed is not None:
        until, wall, status = closed
        if until - time.monotonic() > 0:
            raise HostClosed(host, wall, status)
        del _closed_hosts[host]
    for n in range(RETRIES + 1):
        try:
            result = attempt()
        except FetchError as e:
            if not e.transient:
                raise
            asked = rate_limit_wait(e.headers, None, None) if e.status in (429, 403) else None
            if host and asked is not None and asked > RETRY_WAIT and _CLOSING.get():
                wait = min(asked, LONGEST_CLOSE)
                _closed_hosts[host] = (time.monotonic() + wait, time.time() + wait, e.status)
                raise HostClosed(host, time.time() + wait, e.status, sent=True) from e
            if n == RETRIES or host in _failing_hosts:
                if host:
                    _failing_hosts.add(host)
                raise
            time.sleep(rate_limit_wait(e.headers, RETRY_WAIT * 2 ** n))
        else:
            _failing_hosts.discard(host)
            return result


def retried(func):
    """func(url, ...) tried again on a transient FetchError (see retrying)."""
    @functools.wraps(func)
    def wrapper(url, *args, **kwargs):
        return retrying(urllib.parse.urlsplit(url).hostname,
                        lambda: func(url, *args, **kwargs))
    return wrapper


def _connect(address, timeout=socket._GLOBAL_DEFAULT_TIMEOUT, source_address=None, *args):
    """A connection to address, CONNECT_TIMEOUT to each of the host's
    addresses, then timeout for each read (#4057)."""
    # No timeout (None, or the default) reads for as long as it takes, but
    # still connects within CONNECT_TIMEOUT.
    unlimited = timeout is None or timeout is socket._GLOBAL_DEFAULT_TIMEOUT
    connect = CONNECT_TIMEOUT if unlimited else min(timeout, CONNECT_TIMEOUT)
    sock = socket.create_connection(address, connect, source_address, *args)
    sock.settimeout(None if unlimited else timeout)
    return sock


class _HTTPConnection(http.client.HTTPConnection):

    def __init__(self, *args, **kwargs):
        super(_HTTPConnection, self).__init__(*args, **kwargs)
        self._create_connection = _connect


class _HTTPSConnection(http.client.HTTPSConnection):

    def __init__(self, *args, **kwargs):
        super(_HTTPSConnection, self).__init__(*args, **kwargs)
        self._create_connection = _connect


class _HTTPHandler(urllib.request.HTTPHandler):

    def http_open(self, req):
        return self.do_open(_HTTPConnection, req)


class _HTTPSHandler(urllib.request.HTTPSHandler):

    def https_open(self, req):
        return self.do_open(_HTTPSConnection, req, context=self._context)


_OPENER = urllib.request.build_opener(_HTTPHandler, _HTTPSHandler)


def urlopen(request, timeout=TIMEOUT):
    """urllib.request.urlopen, connecting to each of the host's addresses for
    at most CONNECT_TIMEOUT, and reading with timeout."""
    return _OPENER.open(request, timeout=timeout)


def setting(name):
    """The running app's setting name; None outside an app (#4211)."""
    return flask.current_app.config.get(name) if flask.has_app_context() else None


def _request(url, method="GET", authorization=None):
    request = urllib.request.Request(url, method=method, headers={"User-Agent": USER_AGENT})
    if authorization:
        # Not sent on to where a redirect leads.
        request.add_unredirected_header("Authorization", authorization)
    try:
        return urlopen(request, timeout=TIMEOUT)
    except urllib.error.HTTPError as e:
        # A 403 with Retry-After is a rate limit.
        headers = e.headers or {}
        raise FetchError("%s: %s" % (url, e), e.code, headers,
                         e.code in TRANSIENT_STATUSES
                         # A 403 whose headers say when a rate limit resets is that limit.
                         or (e.code == 403 and rate_limit_wait(headers, None) is not None))
    except (urllib.error.URLError, OSError) as e:
        # A network error, not an unknown URL scheme or a bad certificate.
        reason = getattr(e, "reason", e)
        raise FetchError("%s: %s" % (url, e), transient=isinstance(reason, OSError)
                         and not isinstance(reason, ssl.SSLCertVerificationError))


# What reading a response's body can raise, once it has started.
READ_ERRORS = (OSError, http.client.HTTPException)


def _read(response, url):
    """The response's body in pieces, failing once DEADLINE has passed."""
    end = time.monotonic() + DEADLINE
    while True:
        chunk = response.read1(65536)
        # The end too: a server can hold back closing a reply of no length.
        if time.monotonic() > end:
            raise FetchError("%s: took more than %d seconds" % (url, DEADLINE))
        if not chunk:
            return
        yield chunk


@retried
def http_bytes(url, authorization=None):
    with _request(url, authorization=authorization) as response:
        try:
            data = b"".join(_read(response, url))
        except READ_ERRORS as e:
            raise FetchError("%s: %s" % (url, e), transient=True)
        _check_length(response, url, len(data))
        return data


def _check_length(response, url, got):
    # A connection that drops early ends the body without an error.
    length = response.headers.get("Content-Length", "")
    if length.isdigit() and got != int(length):
        raise FetchError("%s: got %d of %s bytes" % (url, got, length), transient=True)


def http_text(url, authorization=None):
    try:
        return http_bytes(url, authorization).decode("utf-8")
    except UnicodeDecodeError as e:
        raise FetchError("%s: %s" % (url, e))


@retried
def http_fingerprint(url):
    """ETag or Last-Modified, with the length; None if the server gives neither."""
    with _request(url, "HEAD") as response:
        headers = response.headers
        tag = headers.get("ETag") or headers.get("Last-Modified")
        if not tag:
            return None
        return "%s %s" % (tag, headers.get("Content-Length", ""))


@retried
def download(url, path):
    with _request(url) as response, open(path, "wb") as f:
        try:
            for chunk in _read(response, url):
                f.write(chunk)
        except READ_ERRORS as e:
            raise FetchError("%s: %s" % (url, e), transient=True)
        _check_length(response, url, f.tell())


# The most an archive may unpack to: past either, the fetch of it fails and
# its block keeps its last fetch, rather than a small archive filling the
# disk (#4090). OpenOffice.org 2.4's l10n tarball is about 1 GB unpacked.
EXTRACT_MAX_BYTES = 4 * 2**30
EXTRACT_MAX_FILES = 1000000


class _Budget(object):
    """What an archive's unpacking has left of EXTRACT_MAX_*."""

    def __init__(self, path):
        self.path, self.bytes, self.files = path, EXTRACT_MAX_BYTES, EXTRACT_MAX_FILES

    def take(self, size):
        """Count a file of size bytes, or refuse the archive past the budget."""
        self.bytes -= size
        self.files -= 1
        if self.bytes < 0 or self.files < 0:
            raise FetchError("%s: unpacks to more than %d bytes or %d files" % (
                self.path, EXTRACT_MAX_BYTES, EXTRACT_MAX_FILES))


def extract_tarball(path, dest):
    """A tarball's files into dest; an RPM's (extract_rpm()) or a zip's
    (extract_zip()) too; within EXTRACT_MAX_BYTES and EXTRACT_MAX_FILES."""
    try:
        with open(path, "rb") as f:
            magic = f.read(len(XZ_MAGIC))
        if magic.startswith(RPM_MAGIC):
            extract_rpm(path, dest)
            return
        if zipfile.is_zipfile(path):
            extract_zip(path, dest)
            return
        budget = _Budget(path)

        def counted(member, where):
            member = tarfile.data_filter(member, where)
            # tarfile writes a member's size as its header gives it.
            if member is not None and member.isfile():
                budget.take(member.size)
            return member
        if magic == XZ_MAGIC:
            # Within LZMA_MEMLIMIT, which tarfile can't be given (#4108).
            with open(path, "rb") as f, tarfile.open(
                    fileobj=lzma_reader(f, lzma.FORMAT_XZ), mode="r|") as tar:
                tar.extractall(dest, filter=counted)
            return
        # Each compression opened as itself: tarfile's own detection would
        # read lzma's "alone" format, which has no magic, unlimited (#4139).
        # A plain tarball whose first name starts as a magic does ("BZh")
        # is tried as plain too.
        modes = [mode for prefix, mode in _TAR_MODES if magic.startswith(prefix)] + ["r:"]
        for mode in modes:
            try:
                with tarfile.open(path, mode) as tar:
                    tar.extractall(dest, filter=counted)
                return
            except tarfile.ReadError:
                continue
        # Not a tarball as it is: lzma's "alone" format, within LZMA_MEMLIMIT.
        with open(path, "rb") as f, tarfile.open(
                fileobj=lzma_reader(f, lzma.FORMAT_ALONE), mode="r|") as tar:
            tar.extractall(dest, filter=counted)
    except (tarfile.TarError, OSError, EOFError, zlib.error, lzma.LZMAError) as e:
        raise FetchError("%s: %s" % (path, e))


# The most memory an lzma or xz decoder may take. A stream's header says
# how big a dictionary it needs, and liblzma takes it before writing a byte,
# so a forged one could ask for gigabytes (#4108); xz -9 needs about 65 MiB.
LZMA_MEMLIMIT = 256 * 2**20
XZ_MAGIC = b"\xfd7zXZ\x00"
# The compressions a tarball is opened as by its magic (#4139); zstd where
# this Python's tarfile reads it.
_TAR_MODES = tuple((prefix, mode) for prefix, mode in (
    (b"\x1f\x8b", "r:gz"), (b"BZh", "r:bz2"), (b"\x28\xb5\x2f\xfd", "r:zst"))
    if mode[2:] in tarfile.TarFile.OPEN_METH)


class _LzmaReader(io.RawIOBase):
    """fileobj's lzma or xz streams (format), decompressed within
    LZMA_MEMLIMIT: lzma.open() can't be given a limit. As lzma.open() reads
    them, streams one after another are one, and what follows the last that
    isn't one is ignored."""

    def __init__(self, fileobj, format):
        self._fp = fileobj
        self._format = format
        self._decompressor = self._new()
        # Whether the decompressor is reading what follows a stream.
        self._after = False
        self._done = False

    def _new(self):
        return lzma.LZMADecompressor(format=self._format, memlimit=LZMA_MEMLIMIT)

    def readable(self):
        return True

    def readinto(self, buffer):
        while not self._done:
            if self._decompressor.eof:
                chunk = self._decompressor.unused_data or self._fp.read(1 << 16)
                if not chunk:
                    break
                self._decompressor, self._after = self._new(), True
            elif self._decompressor.needs_input:
                chunk = self._fp.read(1 << 16)
                if not chunk:
                    raise EOFError("compressed stream ends early")
            else:
                chunk = b""
            try:
                data = self._decompressor.decompress(chunk, max_length=len(buffer))
            except lzma.LZMAError:
                if not self._after:
                    raise
                # Not a stream: the end.
                self._done = True
                break
            self._after = False
            if data:
                buffer[:len(data)] = data
                return len(data)
        return 0


def lzma_reader(fileobj, format=lzma.FORMAT_AUTO):
    """A buffered reader of fileobj's lzma or xz stream, within LZMA_MEMLIMIT."""
    return io.BufferedReader(_LzmaReader(fileobj, format))


RPM_MAGIC = b"\xed\xab\xee\xdb"
_RPM_HEADER = b"\x8e\xad\xe8"
# Its payload's compressions, by their first bytes; lzma's own format has
# no magic, so it's what's left.
_RPM_PAYLOADS = ((b"\x1f\x8b", gzip.open), (b"BZh", bz2.open),
                 (XZ_MAGIC, lambda f: lzma_reader(f, lzma.FORMAT_XZ)))


def extract_rpm(path, dest):
    """An RPM's regular files into dest, as a tarball's are (old releases'
    translations, such as openSUSE's yast2-trans packages, #4072).

    An RPM is a 96-byte lead, a signature header padded to 8 bytes, a
    header, then a compressed cpio archive ("newc"). A path outside dest
    refuses the package, as tarfile's data filter does; links, directories
    and devices are left out.
    """
    try:
        with open(path, "rb") as f:
            if f.read(96)[:4] != RPM_MAGIC:
                raise FetchError("%s: not an RPM" % path)
            for padded in (True, False):
                start = f.read(16)
                if len(start) != 16 or start[:3] != _RPM_HEADER:
                    raise FetchError("%s: not an RPM header" % path)
                entries, size = struct.unpack(">II", start[8:])
                length = 16 * entries + size
                f.seek(length + ((-length) % 8 if padded else 0), os.SEEK_CUR)
            magic = f.read(6)
            f.seek(-len(magic), os.SEEK_CUR)
            opener = next((opener for prefix, opener in _RPM_PAYLOADS if magic.startswith(prefix)),
                          lambda f: lzma_reader(f, lzma.FORMAT_ALONE))
            with opener(f) as payload:
                _extract_cpio(payload, dest, path, _Budget(path))
    except (OSError, EOFError, ValueError, struct.error, zlib.error, lzma.LZMAError) as e:
        raise FetchError("%s: %s" % (path, e))


# A cpio name's longest, its NUL included: PATH_MAX.
_CPIO_NAME_MAX = 4096


def _extract_cpio(stream, dest, path, budget):
    """A "newc" cpio archive's regular files into dest. A hard link's data
    comes with its last name, so the names before it get it then; "crc"
    archives' sums are checked; the archive is read to its end, which must
    be padding."""
    def read(size):
        data = stream.read(size)
        if len(data) != size:
            raise FetchError("%s: its archive ends early" % path)
        return data
    links = {}
    while True:
        header = read(110)
        if header[:6] not in (b"070701", b"070702"):
            raise FetchError("%s: not a cpio archive" % path)
        fields = [int(header[6 + 8 * n:14 + 8 * n], 16) for n in range(13)]
        inode, mode, nlink, size, name_size, check = (fields[0], fields[1], fields[4], fields[6],
                                                      fields[11], fields[12])
        if name_size > _CPIO_NAME_MAX:
            raise FetchError("%s: a name of %d bytes in its archive" % (path, name_size))
        name = read(name_size)[:-1].decode("utf-8", "replace")
        read((-(110 + name_size)) % 4)
        if name == "TRAILER!!!":
            break
        name = name[2:] if name.startswith("./") else name.lstrip("/")
        target = inside(dest, name) if stat.S_ISREG(mode) and name else None
        if target:
            budget.take(size)
        key = (inode, fields[7], fields[8])
        if target and nlink > 1 and not size:
            links.setdefault(key, []).append(target)
            target = None
        out = None
        if target:
            os.makedirs(os.path.dirname(target), exist_ok=True)
            out = open(target, "wb")
        crc, total = header[:6] == b"070702", 0
        with out or contextlib.nullcontext():
            left = size
            while left:
                chunk = read(min(left, 1 << 20))
                left -= len(chunk)
                if crc:
                    total += sum(chunk)
                if out:
                    out.write(chunk)
        read((-size) % 4)
        if crc and total & 0xFFFFFFFF != check:
            raise FetchError("%s: %s's sum doesn't match" % (path, name))
        if target and nlink > 1:
            for other in links.pop(key, []):
                # Each name is a copy: it counts as a file of its own.
                budget.take(size)
                os.makedirs(os.path.dirname(other), exist_ok=True)
                shutil.copyfile(target, other)
    while True:
        rest = stream.read(1 << 16)
        if not rest:
            return
        if rest.strip(b"\0"):
            raise FetchError("%s: data after its archive's end" % path)


def _check_zip_lzma(path, info):
    """Refuse a zip member compressed with LZMA whose dictionary is over
    LZMA_MEMLIMIT: zipfile's decoder takes it unlimited (#4108). Its data
    starts with the LZMA version (2 bytes), the properties' size (2) and
    the properties: a byte, then the dictionary's size (4, little-endian).
    The decoder takes the dictionary and its probabilities, 1,536 bytes for
    each lc and lp combination the first byte gives, and some state."""
    with open(path, "rb") as f:
        f.seek(info.header_offset)
        header = f.read(30)
        if len(header) < 30 or header[:4] != b"PK\x03\x04":
            raise zipfile.BadZipFile("%s: bad local header" % info.filename)
        name_size, extra_size = struct.unpack("<HH", header[26:30])
        f.seek(info.header_offset + 30 + name_size + extra_size)
        properties = f.read(9)
    if len(properties) < 9:
        raise zipfile.BadZipFile("%s: LZMA properties cut short" % info.filename)
    first = properties[4]
    if first >= 9 * 5 * 5:
        raise zipfile.BadZipFile("%s: bad LZMA properties" % info.filename)
    lc, lp = first % 9, first // 9 % 5
    dictionary = int.from_bytes(properties[5:9], "little")
    if dictionary + 1536 * (1 << (lc + lp)) + 2**16 > LZMA_MEMLIMIT:
        raise FetchError("%s: %s needs a %d-byte LZMA dictionary, over the %d bytes allowed" % (
            path, info.filename, dictionary, LZMA_MEMLIMIT))


def extract_zip(path, dest):
    """zipfile leaves out absolute paths and .. parts. Within EXTRACT_MAX_*:
    zipfile writes no more of a file than its declared size."""
    try:
        with zipfile.ZipFile(path) as archive:
            budget = _Budget(path)
            for info in archive.infolist():
                if not info.is_dir():
                    budget.take(info.file_size)
                if info.compress_type == zipfile.ZIP_LZMA:
                    _check_zip_lzma(path, info)
            archive.extractall(dest)
    except (zipfile.BadZipFile, OSError, EOFError, zlib.error, NotImplementedError) as e:
        raise FetchError("%s: %s" % (path, e))


def combine(fingerprints):
    """One fingerprint from (name, fingerprint) pairs; None if any is None."""
    if any(fp is None for _, fp in fingerprints):
        return None
    digest = hashlib.sha256()
    for name, fp in sorted(fingerprints):
        digest.update(("%s\t%s\n" % (name, fp)).encode("utf-8"))
    return digest.hexdigest()


VCS_DIRECTORIES = {"CVS", ".svn", "_darcs", ".git", ".hg", ".bzr"}


def files_under(root):
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if d not in VCS_DIRECTORIES)
        for filename in sorted(filenames):
            yield os.path.relpath(os.path.join(dirpath, filename), root)


def inside(dest, *parts):
    """os.path.join(dest, *parts), refusing a path outside dest or dest itself.

    Language codes and file names from a listing or an API become paths.
    """
    path = os.path.normpath(os.path.join(dest, *parts))
    root = os.path.normpath(dest)
    if os.path.commonpath([root, path]) != root or path == root:
        raise FetchError("%s: not a path in the fetch" % os.path.join(*parts))
    return path


class Fetcher(object):
    """Settings come from the block's entry in the sources file."""

    # What its progress lines name: the block's name, set by the block.
    label = None

    def _label(self):
        return self.label or self.settings.get("url") or self.settings.get("base_url") or \
            type(self).__name__

    required = ()
    optional = ()
    # Whether fetch() knows each file's language without a {lang} filemask.
    gives_language = True
    # Whether fetch() also downloads the block's English, the files its
    # template matches; the block then calls use_template().
    needs_template = False
    # Whether fetch() gives files; one that gives none has failed.
    gives_files = True

    def __init__(self, settings):
        missing = [key for key in self.required if key not in settings]
        if missing:
            raise ValueError("missing %s" % ", ".join(missing))
        unknown = set(settings) - set(self.required) - set(self.optional)
        if unknown:
            raise ValueError("unknown %s" % ", ".join(sorted(unknown)))
        self.settings = settings

    def fingerprint(self):
        raise NotImplementedError

    def selected(self):
        """What the fetcher's own settings select, recorded with each fetch:
        when it changes, the next fetch takes every language. None if they
        select nothing."""
        return None

    # Whether languages() lists the languages fetch() can take one at a time,
    # so a block can refresh a share of them per run.
    rotates = False

    def fetch(self, dest, languages=None):
        """Download into dest; return [(path relative to dest, language)].

        With languages (when rotates), only those languages.
        """
        raise NotImplementedError


class TarballPerLanguage(Fetcher):
    """One tarball per language (and per kind, if the site splits them).

    Downloads are pause seconds apart.
    """

    # Whether each tarball already has its files under <lang>/.
    has_lang_dir = False
    rotates = True

    def languages(self):
        raise NotImplementedError

    def urls(self, lang):
        raise NotImplementedError

    def fingerprint(self):
        return combine([(url, http_fingerprint(url))
                        for lang in self.languages() for url in self.urls(lang)])

    def fetch(self, dest, languages=None):
        files = []
        langs = [lang for lang in self.languages() if languages is None or lang in languages]
        progress = Progress(self._label(), len(langs), "languages fetched")
        with tempfile.TemporaryDirectory() as tmp:
            for done, lang in enumerate(langs):
                progress(done)
                lang_dir = inside(dest, lang)
                for url in self.urls(lang):
                    path = os.path.join(tmp, "download")
                    download(url, path)
                    extract_tarball(path, dest if self.has_lang_dir else lang_dir)
                    time.sleep(self.settings.get("pause", 1))
                if os.path.isdir(lang_dir):
                    files.extend((os.path.join(lang, f), lang) for f in files_under(lang_dir))
        return files


class DamnedLies(TarballPerLanguage):
    """GNOME's l10n.gnome.org: per-language tarballs of a release.

    The tarballs are rebuilt daily, so the fingerprint is the release's
    statistics instead: one request, changing when any language's counts do.
    """

    required = ("release",)
    optional = ("tarballs", "base_url", "pause")

    @property
    def base_url(self):
        return self.settings.get("base_url", "https://l10n.gnome.org").rstrip("/")

    def statistics(self):
        if not hasattr(self, "_statistics"):
            url = "%s/api/v1/releases/%s/stats" % (self.base_url, self.settings["release"])
            # Anonymous clients share one limit; a token has its own (#4211).
            # The tarballs aren't limited, and go without it.
            token = setting("DAMNED_LIES_TOKEN")
            try:
                self._statistics = json.loads(http_text(
                    url, "Bearer %s" % token if token else None))["statistics"]
            except (ValueError, KeyError) as e:
                raise FetchError("%s: %s" % (url, e))
        return self._statistics

    def languages(self):
        """Languages with something translated in the tarballs the block takes."""
        kinds = {"doc" if tarball == "doc" else "ui" for tarball in self.settings.get("tarballs", ["ui"])}
        return sorted(lang["lang_locale"] for lang in self.statistics()
                      if any(lang.get(kind, {}).get("translated") for kind in kinds))

    def fingerprint(self):
        stats = json.dumps(sorted(self.statistics(), key=lambda lang: lang["lang_locale"]),
                           sort_keys=True)
        return hashlib.sha256(stats.encode("utf-8")).hexdigest()

    def urls(self, lang):
        return ["%s/languages/%s/%s/%s.tar.gz" % (self.base_url, lang, self.settings["release"], tarball)
                for tarball in self.settings.get("tarballs", ["ui"])]


class TranslationProject(TarballPerLanguage):
    """The Translation Project's monthly per-language backups."""

    optional = ("base_url", "pause")

    @property
    def base_url(self):
        return self.settings.get("base_url", "https://translationproject.org/backups/last/").rstrip("/") + "/"

    def languages(self):
        if not hasattr(self, "_languages"):
            listing = http_text(self.base_url)
            self._languages = sorted({urllib.parse.unquote(name) for name in
                                      re.findall(r'href="([^"/]+)\.tgz"', listing)})
        return self._languages

    has_lang_dir = True

    def urls(self, lang):
        return [self.base_url + urllib.parse.quote(lang) + ".tgz"]


class Tarballs(TarballPerLanguage):
    """A release's tarballs at fixed addresses, one per language: url with
    {name}, names giving each language's name in it, or listing the
    languages where the name is the code (old releases kept as downloads,
    such as Translate.org.za's on SourceForge)."""

    required = ("url", "names")
    optional = ("pause",)

    def __init__(self, settings):
        super(Tarballs, self).__init__(settings)
        if not isinstance(settings["url"], str) or "{name}" not in settings["url"]:
            raise ValueError("url must contain {name}")
        names = settings["names"]
        if isinstance(names, list) and all(isinstance(name, str) for name in names):
            names = {name: name for name in names}
        if not isinstance(names, dict) or not names or not all(
                isinstance(name, str) and name for name in list(names) + list(names.values())):
            raise ValueError("names must map languages to their names in url, or list them")
        self.names = names

    def languages(self):
        return sorted(self.names)

    def urls(self, lang):
        return [self.settings["url"].replace("{name}", urllib.parse.quote(self.names[lang], safe="@"))]


class Archive(Fetcher):
    """One archive holding every language's files, such as a release
    tarball: url; files, with {lang}, picks them and gives each one's
    language. The fingerprint is its ETag or Last-Modified."""

    required = ("url",)
    gives_language = False

    def fingerprint(self):
        return http_fingerprint(self.settings["url"])

    def fetch(self, dest, languages=None):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "download")
            download(self.settings["url"], path)
            extract_tarball(path, dest)
        return [(path, None) for path in files_under(dest)]


def run_tool(tool, *args, trusted=None, host=None):
    """A version-control command's output, run outside any repository.

    The caller's GIT_DIR and friends are left out. trusted is a git
    repository of the updater's own (a clone in the cache), or a list of
    them, which git otherwise refuses as "dubious ownership" when another
    user owns the cache (a mounted volume); it is set in the environment so
    the git processes git starts get it too.

    A git network failure is tried again (see retrying), for the host of
    a URL in args, else host.
    """
    host = next((urllib.parse.urlsplit(arg).hostname for arg in args if "://" in arg), host)
    if tool != "git":
        return _run_tool(tool, args, trusted)
    return retrying(host, lambda: _run_tool(tool, args, trusted))


def tool_env(trusted=None):
    """The environment run_tool() runs a tool in: the caller's GIT_ settings
    left out, no login prompt, and trusted (a path or a list of them) set
    as git's safe.directory."""
    env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    # A repository that isn't there fails rather than asking for a login.
    env["GIT_TERMINAL_PROMPT"] = "0"
    if trusted is not None:
        paths = [trusted] if isinstance(trusted, str) else list(trusted)
        env["GIT_CONFIG_COUNT"] = str(len(paths))
        for n, path in enumerate(paths):
            env["GIT_CONFIG_KEY_%d" % n] = "safe.directory"
            env["GIT_CONFIG_VALUE_%d" % n] = os.path.realpath(path)
    return env


def _run_tool(tool, args, trusted):
    env = tool_env(trusted)
    try:
        return subprocess.run((tool,) + args, check=True, capture_output=True, text=True,
                              timeout=3600, cwd=tempfile.gettempdir(), env=env).stdout
    except (subprocess.SubprocessError, OSError) as e:
        stderr = getattr(e, "stderr", None) or ""
        # The 3600-second timeout isn't worth waiting out again.
        transient = (tool == "git" and not isinstance(e, subprocess.TimeoutExpired)
                     and bool(TRANSIENT_GIT.search(stderr)))
        raise FetchError("%s %s: %s %s" % (tool, args[0], e, stderr.strip()), transient=transient)


class HttpPerLanguage(Fetcher):
    """One file per language, in the directories of a listing (Debian's compendia).

    path is the file under base_url, with {lang}. Where it is missing (403 or
    404), the last file in the language's directory matching fallback (a
    filemask with {lang} and *) is used instead; a language with neither is
    skipped. Downloads are pause seconds apart.
    """

    required = ("base_url", "path")
    optional = ("fallback", "pause")
    rotates = True

    def __init__(self, settings):
        super(HttpPerLanguage, self).__init__(settings)
        for key in ("path", "fallback"):
            if key in settings and "{lang}" not in settings[key]:
                raise ValueError("%s must contain {lang}" % key)

    @property
    def base_url(self):
        return self.settings["base_url"].rstrip("/") + "/"

    @staticmethod
    def _listed(url, directories=False):
        pattern = r'href="([^"/?#.][^"/?#]*)/"' if directories else r'href="([^"/?#]+)"'
        return sorted({urllib.parse.unquote(name) for name in re.findall(pattern, http_text(url))})

    def languages(self):
        if not hasattr(self, "_languages"):
            self._languages = self._listed(self.base_url, directories=True)
        return self._languages

    def _url(self, path, lang):
        return self.base_url + urllib.parse.quote(path.replace("{lang}", lang))

    def url(self, lang):
        return self._url(self.settings["path"], lang)

    def fallback_url(self, lang):
        """The last listed file matching fallback, or None."""
        if "fallback" not in self.settings:
            return None
        mask = self.settings["fallback"].replace("{lang}", lang)
        directory = posixpath.dirname(mask)
        names = [name for name in self._listed(self._url(directory + "/", lang))
                 if fnmatch.fnmatchcase(name, posixpath.basename(mask))]
        return self._url(posixpath.join(directory, names[-1]), lang) if names else None

    def _get(self, lang, action):
        """action(url) for path, else for fallback; None if neither exists."""
        try:
            return action(self.url(lang))
        except FetchError as e:
            # A rate-limited 403 isn't a missing file.
            if e.status not in (403, 404) or e.transient:
                raise
        url = self.fallback_url(lang)
        return action(url) if url else None

    def fingerprint(self):
        return combine([(lang, self._get(lang, http_fingerprint) or "missing")
                        for lang in self.languages()])

    def fetch(self, dest, languages=None):
        files = []
        langs = [lang for lang in self.languages() if languages is None or lang in languages]
        progress = Progress(self._label(), len(langs), "languages fetched")
        for done, lang in enumerate(langs):
            progress(done)

            def save(url):
                path = posixpath.join(lang, posixpath.basename(urllib.parse.unquote(url)))
                lang_dir = inside(dest, lang)
                os.makedirs(lang_dir, exist_ok=True)
                try:
                    download(url, inside(dest, path))
                except FetchError:
                    if not os.listdir(lang_dir):
                        os.rmdir(lang_dir)
                    raise
                return path
            path = self._get(lang, save)
            if path:
                files.append((path, lang))
            time.sleep(self.settings.get("pause", 1))
        return files


class Pontoon(Fetcher):
    """Mozilla's Pontoon: each locale's whole translation memory as TMX.

    Pontoon keeps a translation in its memory once it is approved. Locales
    with fewer than min_approved approved strings are skipped. The files are
    generated on request, with no fingerprint. Downloads are pause seconds
    apart.
    """

    optional = ("base_url", "min_approved", "pause")
    rotates = True

    @property
    def base_url(self):
        return self.settings.get("base_url", "https://pontoon.mozilla.org").rstrip("/")

    def languages(self):
        if not hasattr(self, "_languages"):
            codes = []
            url = "%s/api/v2/locales/?page_size=500" % self.base_url
            while url:
                try:
                    page = json.loads(http_text(url))
                    codes += [locale["code"] for locale in page["results"]
                              if locale["approved_strings"] >= self.settings.get("min_approved", 1)]
                except (ValueError, KeyError, TypeError) as e:
                    raise FetchError("%s: %s" % (url, e))
                url = page.get("next")
            self._languages = sorted(codes)
        return self._languages

    def fingerprint(self):
        return None

    def fetch(self, dest, languages=None):
        files = []
        for lang in self.languages():
            if languages is not None and lang not in languages:
                continue
            path = posixpath.join(lang, "%s.all-projects.tmx" % lang)
            os.makedirs(inside(dest, lang))
            download("%s/translation-memory/%s.all-projects.tmx"
                     % (self.base_url, urllib.parse.quote(lang)), inside(dest, path))
            files.append((path, lang))
            time.sleep(self.settings.get("pause", 1))
        return files


# Gitiles hosts give a ref's commit as JSON; ls-remote on chromium/src
# lists millions of refs, whatever the pattern.
GITILES_HOSTS = (".googlesource.com",)
# (url, ref): commit, while remembered_commits() is in effect.
_COMMITS = contextvars.ContextVar("commits", default=None)


@contextlib.contextmanager
def remembered_commits():
    """Ask a repository for a ref's commit once, though several blocks read
    it: for one run of fetching."""
    token = _COMMITS.set({})
    try:
        yield
    finally:
        _COMMITS.reset(token)


# A commit's full SHA, which a block's ref may be: a frozen snapshot.
COMMIT_SHA = re.compile(r"\A[0-9a-fA-F]{40}\Z")


class Git(Fetcher):
    """A shallow clone of one branch, tag or commit (its full SHA); files
    gives each file's language.

    With sparse, a list of gitignore-style patterns, only matching files
    are downloaded and checked out. With store set (by the block), the clone
    is one partial repository per URL kept there and shared by the blocks
    that fetch from it: a refetch downloads only what changed since. A
    mirror is a copy of url the block may fetch from instead (see
    Block.mirror_lag_days); the repository is still url's. With history
    ("every-commit"), the block's files hold every translation the ref's
    history has held (history.py, #4113).
    """

    # Where the shared repositories are kept; None makes a throwaway clone.
    store = None
    # The URL to fetch from: url, or the mirror (set by the block).
    source = None

    required = ("url",)
    optional = ("ref", "sparse", "mirror", "history", "history_period")
    gives_language = False

    def __init__(self, settings):
        super(Git, self).__init__(settings)
        ref = settings.get("ref")
        if isinstance(ref, str) and COMMIT_SHA.match(ref):
            # A commit as git writes it, so its fingerprint is the same.
            settings["ref"] = ref.lower()
        sparse = settings.get("sparse")
        if sparse is not None and (not isinstance(sparse, list) or not sparse or not all(
                isinstance(pattern, str) for pattern in sparse)):
            raise ValueError("sparse must be a list of patterns")
        mirror = settings.get("mirror")
        if mirror is not None and (not isinstance(mirror, str) or "://" not in mirror
                                   or mirror == settings["url"]):
            raise ValueError("mirror must be the URL of a copy of url")
        history = settings.get("history")
        if history is not None and history not in ("every-commit", "snapshots"):
            raise ValueError('history must be "every-commit" or "snapshots"')
        if (history == "snapshots") != ("history_period" in settings):
            raise ValueError('history_period goes with history = "snapshots", and it with one')

    def selected(self):
        # A block's files read differently with its history.
        history = self.settings.get("history")
        if not history:
            return None
        selected = {"history": history}
        if self.settings.get("history_period"):
            selected["history_period"] = self.settings["history_period"]
        return selected

    def _git(self, *args, clone=None):
        return run_tool("git", *args, trusted=clone,
                        host=urllib.parse.urlsplit(self.source or self.settings["url"]).hostname)

    def fingerprint(self):
        return self.commit(self.settings["url"])

    def commit(self, url):
        """The commit of the block's ref at url; a ref that is a commit's
        full SHA is that commit (#4082)."""
        ref = self.settings.get("ref", "HEAD")
        if COMMIT_SHA.match(ref):
            return ref
        known = _COMMITS.get()
        if known is not None and (url, ref) in known:
            return known[url, ref]
        host = urllib.parse.urlsplit(url).hostname or ""
        if host.endswith(GITILES_HOSTS):
            commit = self._gitiles_commit(url, ref)
        else:
            # ls-remote lists every ref ending in /ref (l10n/main for main);
            # take the one fetch takes, in git's order.
            refs = {}
            for line in self._git("ls-remote", url, ref).splitlines():
                commit, _, name = line.partition("\t")
                refs.setdefault(name, commit)
            names = [name for name in (ref, "refs/" + ref, "refs/tags/" + ref,
                                       "refs/heads/" + ref) if name in refs]
            if not names:
                raise FetchError("%s: no ref %s" % (url, ref))
            commit = refs[names[0]]
        if known is not None:
            known[url, ref] = commit
        return commit

    def _gitiles_commit(self, url, ref):
        url = "%s/+/%s?format=JSON" % (url.rstrip("/"), urllib.parse.quote(ref))
        try:
            # Gitiles prefixes its JSON with )]}' to stop it being run as script.
            return json.loads(http_text(url).split("\n", 1)[1])["commit"]
        except (IndexError, ValueError, KeyError, TypeError) as e:
            raise FetchError("%s: %s" % (url, e))

    def repository(self, store=None):
        """The shared repository for the URL: store/host/path.git."""
        parts = urllib.parse.urlsplit(self.settings["url"])
        names = [parts.hostname or "local"] + [name for name in parts.path.split("/") if name]
        names = [re.sub(r"[^A-Za-z0-9._-]", "_", name).lstrip(".") or "_" for name in names]
        path = os.path.join(store or self.store, *names)
        return path if path.endswith(".git") else path + ".git"

    def fetch(self, dest):
        if self.store is None:
            return self._clone(dest)
        with self.worktree(dest) as trusted:
            sparse = self.settings.get("sparse")
            if sparse:
                self._git("-C", dest, "sparse-checkout", "set", "--no-cone", *sparse,
                          clone=trusted)
            self._git("-C", dest, "checkout", "--quiet", clone=trusted)
        return [(path, None) for path in files_under(dest)]

    @contextlib.contextmanager
    def worktree(self, dest):
        """dest as a worktree of the shared repository at the ref, nothing
        checked out; afterwards a plain directory. Gives the repositories
        git must trust."""
        repo = self.repository()
        url = self.source or self.settings["url"]
        ref = self.settings.get("ref", "HEAD")
        trusted = (repo, dest)
        # git init writes HEAD first: a repository is set up once it has
        # the setting written last.
        try:
            made = self._git("--git-dir", repo, "config", "--local",
                             "remote.origin.partialclonefilter", clone=trusted)
        except FetchError:
            made = False
        if not made:
            shutil.rmtree(repo, ignore_errors=True)
            os.makedirs(repo)
            self._git("init", "--quiet", "--bare", repo, clone=trusted)
            self._git("-C", repo, "remote", "add", "origin", url, clone=trusted)
            # Blobs come when a checkout needs them, from origin.
            self._git("-C", repo, "config", "remote.origin.promisor", "true", clone=trusted)
            self._git("-C", repo, "config", "remote.origin.partialclonefilter", "blob:none",
                      clone=trusted)
        self._git("-C", repo, "remote", "set-url", "origin", url, clone=trusted)
        # Its gc, and the maintenance a fetch starts, run to the end before
        # the next block fetches from it: detached, they rewrite its shallow
        # file under that fetch (#4143).
        for key in ("gc.autoDetach", "maintenance.autoDetach"):
            self._git("-C", repo, "config", key, "false", clone=trusted)
        self._git("-C", repo, "worktree", "prune", clone=trusted)
        # Kept as a local ref, so the next fetch sends only what's new.
        local = "refs/fetched/" + ref
        _again_after_race(lambda: self._git(
            "-C", repo, "fetch", "--quiet", "--depth", "1", "--filter=blob:none", "origin",
            "+%s:%s" % (ref, local), clone=trusted))
        self._git("-C", repo, "worktree", "add", "--quiet", "--no-checkout", "--detach",
                  dest, local, clone=trusted)
        try:
            yield trusted
        finally:
            # A plain directory again; the repository forgets the worktree.
            if os.path.exists(os.path.join(dest, ".git")):
                os.remove(os.path.join(dest, ".git"))
            self._git("-C", repo, "worktree", "prune", clone=trusted)
        # The fetch is done; a gc that fails (another's lock) can wait.
        try:
            self._git("-C", repo, "gc", "--auto", "--quiet", clone=trusted)
        except FetchError as e:
            logging.warning("%s", e)

    def _clone(self, dest):
        sparse = self.settings.get("sparse")
        if COMMIT_SHA.match(self.settings.get("ref", "")):
            # clone --branch takes no commit: fetch it into a new repository.
            self._git("init", "--quiet", dest, clone=dest)
            self._git("-C", dest, "fetch", "--quiet", "--depth", "1",
                      *(["--filter=blob:none"] if sparse else []),
                      self.source or self.settings["url"], self.settings["ref"], clone=dest)
            if sparse:
                self._git("-C", dest, "sparse-checkout", "set", "--no-cone", *sparse, clone=dest)
            self._git("-C", dest, "checkout", "--quiet", "FETCH_HEAD", clone=dest)
            shutil.rmtree(os.path.join(dest, ".git"))
            return [(path, None) for path in files_under(dest)]
        args = ["clone", "--quiet", "--depth", "1"]
        if "ref" in self.settings:
            args += ["--branch", self.settings["ref"]]
        if sparse:
            args += ["--filter=blob:none", "--sparse", "--no-checkout"]
        self._git(*(args + [self.source or self.settings["url"], dest]), clone=dest)
        if sparse:
            self._git("-C", dest, "sparse-checkout", "set", "--no-cone", *sparse, clone=dest)
            self._git("-C", dest, "checkout", "--quiet", clone=dest)
        shutil.rmtree(os.path.join(dest, ".git"))
        return [(path, None) for path in files_under(dest)]


class Svn(Fetcher):
    """A Subversion tree with one directory per language (KDE's l10n-kf6).

    dirs lists what to export from each language's directory (default: all
    of it); only, the languages to take (default: all). Exports are paced,
    pause seconds apart, to go easy on the server.
    """

    required = ("url",)
    optional = ("dirs", "only", "pause")
    rotates = True

    def __init__(self, settings):
        super(Svn, self).__init__(settings)
        only = settings.get("only")
        if only is not None and (not isinstance(only, list) or not only or not all(
                isinstance(lang, str) and lang for lang in only)):
            raise ValueError("only must be a list of language directories")

    def selected(self):
        only = self.settings.get("only")
        return sorted(only) if only else None

    @property
    def url(self):
        return self.settings["url"].rstrip("/")

    def languages(self):
        """The top-level directories; files there (KDE's teamnames) aren't languages."""
        if not hasattr(self, "_languages"):
            only = self.settings.get("only")
            self._languages = sorted(name[:-1] for name in run_tool(
                "svn", "ls", "--non-interactive", self.url).split()
                if name.endswith("/") and (only is None or name[:-1] in only))
        return self._languages

    def fingerprint(self):
        return run_tool("svn", "info", "--non-interactive", "--show-item",
                        "last-changed-revision", self.url).strip()

    def fetch(self, dest, languages=None):
        files = []
        for lang in self.languages():
            if languages is not None and lang not in languages:
                continue
            lang_dir = inside(dest, lang)
            for directory in self.settings.get("dirs", [""]):
                target = os.path.join(lang_dir, directory)
                os.makedirs(os.path.dirname(target.rstrip(os.sep)), exist_ok=True)
                url = "/".join(part for part in (self.url, lang, directory) if part)
                try:
                    # Not svn:externals, which can name any server; a
                    # prompt for a login or certificate fails rather than waits.
                    run_tool("svn", "export", "--quiet", "--force", "--non-interactive",
                             "--ignore-externals", url, target)
                except FetchError as e:
                    # Not every language has every directory.
                    if "E170000" not in str(e) and "doesn't exist" not in str(e):
                        raise
                time.sleep(self.settings.get("pause", 1))
            if os.path.isdir(lang_dir):
                files.extend((os.path.join(lang, path), lang) for path in files_under(lang_dir))
        return files


class WordPress(Fetcher):
    """WordPress.org's language packs: a zip per language of core, or of each
    plugin or theme in slugs.

    For core, release names a WordPress release: each language's pack is the
    one that release installs, which may be an older one.

    The fingerprint is every pack's version and update time, one request per
    slug. Downloads are pause seconds apart.
    """

    required = ("kind",)
    optional = ("slugs", "release", "base_url", "pause")
    kinds = ("core", "plugins", "themes")
    rotates = True

    # Register and spelling variants, kept with their language.
    locales = {
        "de_CH_informal": "de_CH", "de_DE_formal": "de_DE", "nl_NL_formal": "nl_NL",
        "pt_PT_ao90": "pt_PT",
    }

    def __init__(self, settings):
        super(WordPress, self).__init__(settings)
        if settings["kind"] not in self.kinds:
            raise ValueError("kind must be one of %s" % ", ".join(self.kinds))
        slugs = settings.get("slugs")
        if (settings["kind"] == "core") != (slugs is None) or slugs is not None and (
                not isinstance(slugs, list) or not slugs
                or not all(isinstance(slug, str) and re.fullmatch(r"[a-z0-9-]+", slug)
                           for slug in slugs)):
            raise ValueError("slugs must list the plugins or themes, and only for them")
        if "release" in settings and (settings["kind"] != "core" or not isinstance(
                settings["release"], str) or not re.fullmatch(r"\d+(\.\d+)+", settings["release"])):
            raise ValueError("release must be a WordPress release such as 7.1, for core only")

    @property
    def base_url(self):
        return self.settings.get("base_url", "https://api.wordpress.org/translations").rstrip("/")

    def packs(self):
        """[(slug, WordPress locale, version, updated, zip URL)]"""
        if not hasattr(self, "_packs"):
            kind = self.settings["kind"]
            self._packs = []
            for slug in self.settings.get("slugs", ["core"]):
                url = "%s/%s/1.0/" % (self.base_url, kind)
                if kind != "core":
                    url += "?slug=" + urllib.parse.quote(slug)
                elif "release" in self.settings:
                    url += "?version=" + self.settings["release"]
                try:
                    self._packs += [(slug, pack["language"], pack["version"], pack["updated"],
                                     pack["package"])
                                    for pack in json.loads(http_text(url))["translations"]]
                except (ValueError, KeyError, TypeError) as e:
                    raise FetchError("%s: %s" % (url, e))
        return self._packs

    def fingerprint(self):
        return combine([("%s %s" % (slug, lang), "%s %s" % (version, updated))
                        for slug, lang, version, updated, url in self.packs()])

    def languages(self):
        """The languages files are given, with their register variants."""
        return sorted({self.locales.get(lang, lang) for slug, lang, *rest in self.packs()})

    def fetch(self, dest, languages=None):
        files = []
        with tempfile.TemporaryDirectory() as tmp:
            for slug, lang, version, updated, url in self.packs():
                if languages is not None and self.locales.get(lang, lang) not in languages:
                    continue
                path = os.path.join(tmp, "pack.zip")
                download(url, path)
                directory = inside(dest, slug, lang)
                extract_zip(path, directory)
                files.extend((os.path.join(slug, lang, f), self.locales.get(lang, lang))
                             for f in files_under(directory))
                time.sleep(self.settings.get("pause", 1))
        return files


class GlotPress(Fetcher):
    """A GlotPress project's translations (translate.wordpress.org): a PO export
    of the current translations per locale and translation set, of the locales
    with anything translated.

    project is the project's path, such as apps/android/dev. Its page lists
    every locale and set with its translated count, which is the fingerprint.
    Files are given the locale's slug as their language, so a formal or other
    set goes with its language. Exports are pause seconds apart.
    """

    required = ("project",)
    optional = ("base_url", "pause")
    rotates = True

    # Slugs that aren't language codes as they are.
    locales = {"ca-val": "ca@valencia"}
    # Emoji and pirate English.
    not_languages = {"art-xemoji", "pirate"}

    def __init__(self, settings):
        super(GlotPress, self).__init__(settings)
        if not isinstance(settings["project"], str) or not re.fullmatch(
                r"[a-z0-9][a-z0-9-]*(/[a-z0-9][a-z0-9.-]*)*", settings["project"]):
            raise ValueError("project must be a GlotPress project path such as apps/android/dev")

    @property
    def project_url(self):
        return "%s/projects/%s/" % (self.settings.get(
            "base_url", "https://translate.wordpress.org").rstrip("/"), self.settings["project"])

    def sets(self):
        """[(locale slug, set slug, translated count)] with something translated."""
        if not hasattr(self, "_sets"):
            path = re.escape(urllib.parse.urlsplit(self.project_url).path)
            page = http_text(self.project_url)
            rows = re.findall(path + r'([a-z0-9-]+)/([a-z0-9-]+)/\?filters%5Bstatus%5D=current"'
                              r'>([\d,]+)</a>', page)
            if not rows:
                raise FetchError("%s: no locales listed" % self.project_url)
            self._sets = sorted((slug, name, int(count.replace(",", "")))
                                for slug, name, count in rows
                                if count.strip("0,") and slug not in self.not_languages)
        return self._sets

    def fingerprint(self):
        return combine([("%s/%s" % (slug, name), str(count)) for slug, name, count in self.sets()])

    def languages(self):
        return sorted({self.locales.get(slug, slug) for slug, name, count in self.sets()})

    def fetch(self, dest, languages=None):
        files = []
        for slug, name, count in self.sets():
            lang = self.locales.get(slug, slug)
            if languages is not None and lang not in languages:
                continue
            path = os.path.join(slug, name + ".po")
            os.makedirs(os.path.join(dest, slug), exist_ok=True)
            # Current only: a whole export is mostly untranslated entries.
            url = "%s%s/%s/export-translations/?format=po&filters%%5Bstatus%%5D=current" % (
                self.project_url, slug, name)
            download(url, os.path.join(dest, path))
            files.append((path, lang))
            time.sleep(self.settings.get("pause", 5))
        return files


class Drupal(Fetcher):
    """localize.drupal.org: a .po per language of each project's latest
    stable release.

    The languages come from the translation server's l10n_server.xml, and
    each release from the project's release history. With core, a Drupal
    major version, each release is the newest for that core. The files are
    rebuilt daily, so the fingerprint is the releases. A language with no
    file for a project is skipped. Downloads are pause seconds apart.
    """

    required = ("projects",)
    optional = ("core", "base_url", "releases_url", "pause")
    rotates = True

    def __init__(self, settings):
        super(Drupal, self).__init__(settings)
        projects = settings["projects"]
        if not isinstance(projects, list) or not projects or not all(
                isinstance(project, str) and re.fullmatch(r"[a-z0-9_]+", project)
                for project in projects):
            raise ValueError("projects must list Drupal project names")
        if "core" in settings and not (isinstance(settings["core"], str)
                                       and settings["core"].isdigit()):
            raise ValueError("core must be a Drupal major version, such as \"11\"")

    @property
    def base_url(self):
        return self.settings.get("base_url", "https://ftp.drupal.org/files/translations").rstrip("/")

    @staticmethod
    def _xml(url):
        try:
            return ET.fromstring(http_text(url))
        except ET.ParseError as e:
            raise FetchError("%s: %s" % (url, e))

    def languages(self):
        if not hasattr(self, "_languages"):
            server = self._xml(self.base_url + "/l10n_server.xml")
            self._languages = sorted(code.text for code in server.iter("code"))
        return self._languages

    @staticmethod
    def core_majors(compatibility):
        """The Drupal majors a core_compatibility such as "^10.3 || ^11" allows."""
        majors = set()
        for alternative in (compatibility or "").split("||"):
            lowest = re.search(r"(?:^|[\s^~=])(\d+)(?:\.|\s|$)", alternative.replace(">=", "="))
            below = re.search(r"<\s*(\d+)", alternative)
            if lowest and below:
                majors.update(range(int(lowest.group(1)), int(below.group(1))))
            elif lowest:
                majors.add(int(lowest.group(1)))
        return majors

    def release(self, project):
        """The newest published version that isn't a pre-release (for core)."""
        url = "%s/%s/current" % (self.settings.get(
            "releases_url", "https://updates.drupal.org/release-history").rstrip("/"), project)
        core = self.settings.get("core")
        for release in self._xml(url).iter("release"):
            version = release.findtext("version") or ""
            if release.findtext("status") != "published" or re.search(
                    r"(alpha|beta|rc|dev)\d*$", version):
                continue
            if core is None:
                return version
            if project == "drupal":
                if version.split(".")[0] == core:
                    return version
            elif int(core) in self.core_majors(release.findtext("core_compatibility")):
                return version
        raise FetchError("%s: no stable release%s" % (url, " for core %s" % core if core else ""))

    def releases(self):
        if not hasattr(self, "_releases"):
            self._releases = [(project, self.release(project))
                              for project in self.settings["projects"]]
        return self._releases

    def fingerprint(self):
        return combine(self.releases())

    def fetch(self, dest, languages=None):
        files = []
        for project, version in self.releases():
            os.makedirs(os.path.join(dest, project))
            for lang in self.languages():
                if languages is not None and lang not in languages:
                    continue
                name = "%s-%s.%s.po" % (project, version, lang)
                try:
                    download("%s/all/%s/%s" % (self.base_url, project, urllib.parse.quote(name)),
                             inside(dest, project, name))
                    files.append((os.path.join(project, name), lang))
                except FetchError as e:
                    if e.status != 404:
                        raise
                time.sleep(self.settings.get("pause", 1))
        return files


class Moodle(Fetcher):
    """Moodle's language packs for a release: a zip per language, listed in
    the index Moodle's language installer reads, English included.

    The fingerprint is the index, which gives each pack's MD5. Downloads are
    checked against it, pause seconds apart.
    """

    required = ("release",)
    optional = ("base_url", "pause")
    rotates = True

    def __init__(self, settings):
        super(Moodle, self).__init__(settings)
        if not isinstance(settings["release"], str) or not re.fullmatch(
                r"\d+\.\d+", settings["release"]):
            raise ValueError("release must be a Moodle release such as 5.1")

    @property
    def url(self):
        return "%s/%s/" % (self.settings.get(
            "base_url", "https://packaging.moodle.org/langpack").rstrip("/"),
            self.settings["release"])

    def index(self):
        """[(language, MD5 of its pack)]"""
        if not hasattr(self, "_index"):
            url = self.url + "languages.md5"
            lines = http_text(url).splitlines()
            index = [re.match(r"([a-z]{2,3}(?:_[a-z0-9]+)*),([0-9a-f]{32}),", line)
                     for line in lines if line.strip()]
            if not index or not all(index):
                raise FetchError("%s: not a language pack index" % url)
            self._index = [(match.group(1), match.group(2)) for match in index]
        return self._index

    def fingerprint(self):
        return combine(self.index())

    def languages(self):
        return [lang for lang, md5 in self.index()]

    def fetch(self, dest, languages=None):
        files = []
        if languages is not None:
            # English is the template the others pair with: always fetched.
            languages = set(languages) | {"en"}
        with tempfile.TemporaryDirectory() as tmp:
            for lang, md5 in self.index():
                if languages is not None and lang not in languages:
                    continue
                path = os.path.join(tmp, "pack.zip")
                url = "%s%s.zip" % (self.url, lang)
                download(url, path)
                with open(path, "rb") as f:
                    if hashlib.md5(f.read()).hexdigest() != md5:
                        raise FetchError("%s: MD5 doesn't match the index" % url)
                extract_zip(path, dest)
                lang_dir = inside(dest, lang)
                if os.path.isdir(lang_dir):
                    files.extend((os.path.join(lang, f), lang) for f in files_under(lang_dir))
                time.sleep(self.settings.get("pause", 1))
        return files


class Joomla(Fetcher):
    """Joomla's accredited language packs for a major release, with the
    English they translate from joomla-cms.

    The packs are listed in translationlist_<release>.xml, and each pack's
    details give its zip and SHA-256; a pack that doesn't match is skipped.
    The English is the files of joomla-cms at ref that the block's template
    matches. The fingerprint is the packs' versions and ref's commit.
    Downloads are pause seconds apart.
    """

    required = ("release", "ref")
    optional = ("base_url", "repository", "pause")
    rotates = True
    needs_template = True
    # Where Joomla installs each client's files.
    clients = {"site": "language", "administrator": "administrator/language",
               "api": "api/language"}

    def __init__(self, settings):
        super(Joomla, self).__init__(settings)
        if not isinstance(settings["release"], str) or not settings["release"].isdigit():
            raise ValueError("release must be a Joomla major version, such as \"5\"")

    def use_template(self, template):
        if not template:
            raise ValueError("joomla needs a template: the English files of joomla-cms")
        self.git = Git({"url": self.settings.get("repository", "https://github.com/joomla/joomla-cms"),
                        "ref": self.settings["ref"], "sparse": [template]})

    @property
    def base_url(self):
        return self.settings.get("base_url", "https://update.joomla.org/language").rstrip("/")

    def packs(self):
        """[(language, version, details URL)]"""
        if not hasattr(self, "_packs"):
            url = "%s/translationlist_%s.xml" % (self.base_url, self.settings["release"])
            try:
                listing = ET.fromstring(http_text(url))
            except ET.ParseError as e:
                raise FetchError("%s: %s" % (url, e))
            self._packs = [(pack.get("element", "").removeprefix("pkg_"), pack.get("version"),
                            pack.get("detailsurl")) for pack in listing.iter("extension")]
            if not self._packs or not all(all(pack) for pack in self._packs):
                raise FetchError("%s: not a list of language packs" % url)
        return self._packs

    def fingerprint(self):
        return combine([(lang, version) for lang, version, details in self.packs()]
                       + [("en-GB", self.git.fingerprint())])

    def _download(self, details, version):
        """The URL and SHA-256 of a pack's version."""
        try:
            updates = ET.fromstring(http_text(details)).iter("update")
            update = next(update for update in updates if update.findtext("version") == version)
            return update.findtext("downloads/downloadurl").strip(), update.findtext("sha256").strip()
        except (ET.ParseError, StopIteration, AttributeError) as e:
            raise FetchError("%s: no download for %s (%s)" % (details, version, e))

    def _unpack_clients(self, pack, lang):
        """Unpack the zip per client that a package manifest names, as Joomla does."""
        for manifest in sorted(os.listdir(pack)):
            if not manifest.endswith(".xml"):
                continue
            try:
                files = ET.parse(os.path.join(pack, manifest)).getroot().iter("file")
            except ET.ParseError:
                continue
            for element in files:
                inner = os.path.join(pack, os.path.basename((element.text or "").strip()))
                client = self.clients.get(element.get("client"))
                if element.get("type") == "language" and client and zipfile.is_zipfile(inner):
                    extract_zip(inner, os.path.join(pack, *client.split("/"), lang))

    def languages(self):
        return [lang for lang, version, details in self.packs()]

    def fetch(self, dest, languages=None):
        with tempfile.TemporaryDirectory() as tmp:
            self.git.fetch(os.path.join(tmp, "english"))
            # Links as they are, for the block to check.
            shutil.copytree(os.path.join(tmp, "english"), dest, symlinks=True, dirs_exist_ok=True)
            found = {path: "en-GB" for path in files_under(os.path.join(tmp, "english"))}
            for lang, version, details in self.packs():
                if languages is not None and lang not in languages:
                    continue
                url, sha256 = self._download(details, version)
                path = os.path.join(tmp, "pack.zip")
                download(url, path)
                with open(path, "rb") as f:
                    if hashlib.sha256(f.read()).hexdigest() != sha256:
                        # Teams publish the hashes by hand: one bad one
                        # mustn't stop the other languages.
                        logging.warning("%s: SHA-256 doesn't match %s, skipped", url, details)
                        continue
                pack = os.path.join(tmp, lang)
                extract_zip(path, pack)
                self._unpack_clients(pack, lang)
                # Only its language's files, from where Joomla installs them:
                # some packs add a folder around them, the installer scripts
                # have the same name in every pack, and some zips carry
                # macOS's __MACOSX copies.
                own = re.compile(r"(?:^|/)((?:administrator/|api/)?language/%s/[^/]+)$"
                                 % re.escape(lang))
                for name in files_under(pack):
                    match = own.search(name.replace("\\", "/"))
                    if not match or "__MACOSX/" in name or match.group(1).rsplit("/", 1)[1].startswith("._"):
                        continue
                    if match.group(1) in found:
                        continue  # the same tree twice in one pack
                    target = os.path.join(dest, *match.group(1).split("/"))
                    os.makedirs(os.path.dirname(target), exist_ok=True)
                    shutil.copyfile(os.path.join(pack, name), target)
                    found[match.group(1)] = lang
                time.sleep(self.settings.get("pause", 1))
        return sorted(found.items())


class VSCode(Fetcher):
    """VS Code's language packs from vscode-loc, paired with the English of the
    VS Code release they target, as a PO file per language and part.

    Core strings are keyed by module and message id, so their English comes
    from that release's build on Microsoft's CDN, as does each extension's
    package strings; bundle strings are keyed by their English. Strings
    with no English there (node-only modules) are left out. The fingerprint
    is vscode-loc's commit.
    """

    optional = ("repository", "ref", "update_url", "cdn_url")

    def __init__(self, settings):
        super(VSCode, self).__init__(settings)
        self.git = Git({"url": settings.get("repository", "https://github.com/microsoft/vscode-loc"),
                        "ref": settings.get("ref", "main"),
                        "sparse": ["/i18n/vscode-language-pack-*/package.json",
                                   "/i18n/vscode-language-pack-*/translations/"]})

    def fingerprint(self):
        return self.git.fingerprint()

    @staticmethod
    def _json(url, missing_ok=False):
        """url's JSON, unzipped if the CDN sent it gzipped; None if missing_ok and 404."""
        try:
            data = http_bytes(url)
        except FetchError as e:
            if missing_ok and e.status == 404:
                return None
            raise
        if data[:2] == b"\x1f\x8b":
            data = gzip.decompress(data)
        try:
            return json.loads(data.decode("utf-8-sig"))
        except ValueError as e:
            raise FetchError("%s: %s" % (url, e))

    def english(self, packs):
        """(core English by (module, id), CDN base) for the release packs target."""
        with open(os.path.join(packs[0], "package.json"), encoding="utf-8-sig") as f:
            version = json.load(f)["engines"]["vscode"].lstrip("^~>=")
        url = "%s/api/versions/%s/linux-x64/stable" % (
            self.settings.get("update_url", "https://update.code.visualstudio.com").rstrip("/"),
            version)
        commit = self._json(url).get("version")
        if not commit:
            raise FetchError("%s: no commit" % url)
        base = "%s/%s" % (self.settings.get("cdn_url", "https://main.vscode-cdn.net/stable")
                          .rstrip("/"), commit)
        keys = self._json(base + "/out/nls.keys.json")
        messages = iter(self._json(base + "/out/nls.messages.json"))
        return {(module, key): next(messages) for module, ids in keys for key in ids}, base

    def fetch(self, dest):
        files = []
        with tempfile.TemporaryDirectory() as tmp:
            loc = os.path.join(tmp, "loc")
            self.git.fetch(loc)
            root = os.path.join(loc, "i18n")
            packs = sorted(os.path.join(root, name) for name in os.listdir(root)
                           if name.startswith("vscode-language-pack-"))
            if not packs:
                raise FetchError("%s: no language packs" % self.git.settings["url"])
            core, base = self.english(packs)
            extensions = {}
            for pack in packs:
                lang = os.path.basename(pack).removeprefix("vscode-language-pack-")
                translations = os.path.join(pack, "translations")
                for name in files_under(translations):
                    with open(os.path.join(translations, name), encoding="utf-8-sig") as f:
                        contents = json.load(f).get("contents", {})
                    extension = os.path.basename(name).removesuffix(".i18n.json")
                    store = po.pofile()
                    for section, strings in sorted(contents.items()):
                        if section == "bundle":
                            english = {text: text for text in strings}
                        elif section == "package":
                            if extension not in extensions:
                                # Built-in extensions are named without "vscode."
                                extensions[extension] = self._json("%s/extensions/%s/package.nls.json" % (
                                    base, extension.removeprefix("vscode.")), missing_ok=True) or {}
                            english = extensions[extension]
                        else:
                            english = {key: core.get((section, key)) for key in strings}
                        for key, target in sorted(strings.items()):
                            source = english.get(key)
                            if isinstance(source, dict):  # {"message": ..., "comment": ...}
                                source = source.get("message")
                            if isinstance(source, str) and source and isinstance(target, str):
                                unit = store.addsourceunit(source)
                                unit.target = target
                                unit.setcontext("%s:%s" % (section, key))
                    if store.units:
                        path = os.path.join(lang, os.path.splitext(name)[0] + ".po")
                        os.makedirs(os.path.dirname(os.path.join(dest, path)), exist_ok=True)
                        store.savefile(os.path.join(dest, path))
                        files.append((path, lang))
        return files


class Snapshot(Fetcher):
    """Data kept in the database by snapshot_db; nothing to download."""

    required = ("snapshot",)
    gives_files = False

    def fingerprint(self):
        return "snapshot %s" % self.settings["snapshot"]

    def fetch(self, dest):
        return []


def deb_data(path):
    """(name, contents) of a .deb's data.tar.* member; a .deb is an ar archive."""
    with open(path, "rb") as f:
        if f.read(8) != b"!<arch>\n":
            raise FetchError("%s: not a .deb" % path)
        while len(header := f.read(60)) == 60:
            name = header[:16].decode("ascii", "replace").strip().rstrip("/")
            size = int(header[48:58])
            data = f.read(size)
            f.read(size % 2)
            if name.startswith("data.tar"):
                return name, data
    raise FetchError("%s: no data.tar" % path)


class UbuntuLanguagePacks(Fetcher):
    """Ubuntu's language packs of a series: language-pack-<lang>-base, the
    translations Launchpad exports for the release, as .mo files under
    usr/share/locale-langpack/<locale>/; with flavours (gnome, kde), also
    language-pack-<flavour>-<lang>-base, under the same language.

    The archive's package index of the series, then of its -updates pocket,
    gives each pack's newest .deb and its SHA512, or SHA256 in an old
    series' index (xz, or bz2 or gz before xz).
    """

    required = ("series",)
    optional = ("base_url", "flavours", "pause")
    rotates = True
    FLAVOURS = ("gnome", "kde")
    PACKAGE = re.compile(r"language-pack-(?:(gnome|kde)-)?(.+)-base")
    LOCALES = "usr/share/locale-langpack/"
    INDEXES = (("Packages.xz", lzma.open), ("Packages.bz2", bz2.open), ("Packages.gz", gzip.open))

    def __init__(self, settings):
        super(UbuntuLanguagePacks, self).__init__(settings)
        flavours = settings.get("flavours", [])
        if not isinstance(flavours, list) or not all(
                flavour in self.FLAVOURS for flavour in flavours):
            raise ValueError("flavours must be a list of %s" % ", ".join(self.FLAVOURS))

    @property
    def base_url(self):
        return self.settings.get("base_url", "https://archive.ubuntu.com/ubuntu").rstrip("/")

    def _index(self, suite):
        """The suite's package index as text; None for a pocket with none."""
        directory = "%s/dists/%s/main/binary-amd64/" % (self.base_url, suite)
        for name, opener in self.INDEXES:
            url = directory + name
            with tempfile.TemporaryDirectory() as tmp:
                path = os.path.join(tmp, name)
                try:
                    download(url, path)
                    # Old series' indexes have a Latin-1 description or two
                    # (Bokmål); only the fields read here matter (#4064).
                    with opener(path, "rt", encoding="utf-8", errors="replace") as f:
                        return f.read()
                except FetchError as e:
                    # An old series has bz2 or gz, not xz.
                    if e.status == 404:
                        continue
                    raise
                except (lzma.LZMAError, OSError, EOFError) as e:
                    raise FetchError("%s: %s" % (url, e))
        # A pocket with nothing in it yet has no index.
        if suite.endswith("-updates"):
            return None
        raise FetchError("%s: no Packages.xz, .bz2 or .gz" % directory)

    def packs(self):
        """{(pack's language, flavour or ""): (path in the archive, hash
        name, digest)}."""
        if not hasattr(self, "_packs"):
            self._packs = {}
            flavours = set(self.settings.get("flavours", []))
            for suite in (self.settings["series"], self.settings["series"] + "-updates"):
                index = self._index(suite)
                if index is None:
                    continue
                for stanza in index.split("\n\n"):
                    fields = dict(line.split(": ", 1) for line in stanza.splitlines()
                                  if ": " in line and not line.startswith(" "))
                    match = self.PACKAGE.fullmatch(fields.get("Package", ""))
                    if not match or "Filename" not in fields:
                        continue
                    flavour, lang = match.group(1) or "", match.group(2)
                    if flavour and flavour not in flavours:
                        continue
                    for name in ("SHA512", "SHA256"):
                        if name in fields:
                            self._packs[lang, flavour] = (fields["Filename"], name, fields[name])
                            break
        return self._packs

    def languages(self):
        return sorted({lang for lang, _ in self.packs()})

    def fingerprint(self):
        # Without flavours, as before they were taken.
        return combine([(lang if not flavour else "%s %s" % (lang, flavour), digest)
                        for (lang, flavour), (_, _, digest) in self.packs().items()])

    def fetch(self, dest, languages=None):
        files, unpacked = [], set()
        packs = [(key, pack) for key, pack in sorted(self.packs().items())
                 if languages is None or key[0] in languages]
        # An old release's packs take most of an hour (#4133).
        progress = Progress(self._label(), len(packs), "language packs fetched")
        with tempfile.TemporaryDirectory() as tmp:
            for done, ((lang, flavour), (filename, name, digest)) in enumerate(packs):
                progress(done)
                url = "%s/%s" % (self.base_url, filename)
                deb = os.path.join(tmp, "pack.deb")
                download(url, deb)
                with open(deb, "rb") as f:
                    if hashlib.new(name.lower(), f.read()).hexdigest() != digest:
                        raise FetchError("%s: %s doesn't match the index" % (url, name))
                name, data = deb_data(deb)
                if name.endswith(".zst"):
                    packed = os.path.join(tmp, "data.tar" + compressed.SUFFIX)
                    with open(packed, "wb") as f:
                        f.write(data)
                    compressed.decompress(packed, os.path.join(tmp, "data.tar"))
                    with open(os.path.join(tmp, "data.tar"), "rb") as f:
                        data = f.read()
                lang_dir = inside(dest, lang)
                try:
                    with tarfile.open(fileobj=io.BytesIO(data)) as tar:
                        members = [member for member in tar.getmembers() if member.isfile()
                                   and member.name.lstrip("./").startswith(self.LOCALES)]
                        tar.extractall(lang_dir, members, filter="data")
                except tarfile.TarError as e:
                    raise FetchError("%s: %s" % (url, e))
                unpacked.add(lang)
                time.sleep(self.settings.get("pause", 1))
        # Once a language's packs (general and flavours) are all unpacked.
        for lang in sorted(unpacked):
            lang_dir = inside(dest, lang)
            if os.path.isdir(lang_dir):
                files.extend((os.path.join(lang, f), lang) for f in files_under(lang_dir))
        return files


FETCHERS = {
    "damned-lies": DamnedLies,
    "drupal": Drupal,
    "translationproject": TranslationProject,
    "tarballs": Tarballs,
    "archive": Archive,
    "ubuntu-langpacks": UbuntuLanguagePacks,
    "vscode": VSCode,
    "git": Git,
    "glotpress": GlotPress,
    "http": HttpPerLanguage,
    "joomla": Joomla,
    "moodle": Moodle,
    "pontoon": Pontoon,
    "wordpress": WordPress,
    "svn": Svn,
    "snapshot": Snapshot,
}
