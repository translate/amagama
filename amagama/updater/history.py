#
# Copyright (C) amaGama contributors.
#
# This file is part of amaGama. It is distributed under the GPL3 or
# later license. See the LICENSE file for a copy of the license and
# the AUTHORS.md file for copyright and authorship information.


"""Every committed version of a git block's translation files (#4113).

A git block with ``history = "every-commit"`` imports, for each of its
files, every translation any commit of its ref has held, not only the
last: a translation changed, made fuzzy or removed since, and a file
deleted since, are kept. Each file's versions are read oldest first, and a
later translation of the same source and context replaces an earlier one.

The history comes from a repository of the ref's commits and trees,
without file contents, kept beside the shared repositories (or a
throwaway one); only the versions of the block's files are downloaded,
in batches, and a refetch downloads only what's new.
"""

import contextlib
import datetime
import logging
import os
import re
import shutil
import subprocess
import tempfile

from translate.misc.multistring import multistring
from translate.storage import po

from amagama.updater.fetchers import FetchError, inside, tool_env

# The values history may have.
EVERY_COMMIT = "every-commit"
SNAPSHOTS = "snapshots"
HISTORIES = (EVERY_COMMIT, SNAPSHOTS)
# The calendar periods history_period may be (#4116); or "N days".
PERIODS = ("year", "quarter", "month", "week", "day")
DAYS = re.compile(r"\A([1-9][0-9]*) days?\Z")


def period_key(period):
    """A function of a commit's time (seconds since 1970) giving the period
    it falls in, in UTC: a calendar period of PERIODS, or "N days" counted
    from 1970-01-01, so a period's bounds don't move between runs.
    ValueError if period is neither."""
    def date(seconds):
        return datetime.datetime.fromtimestamp(seconds, datetime.timezone.utc)
    if period == "year":
        return lambda seconds: date(seconds).year
    if period == "quarter":
        return lambda seconds: (date(seconds).year, (date(seconds).month - 1) // 3)
    if period == "month":
        return lambda seconds: (date(seconds).year, date(seconds).month)
    if period == "week":
        return lambda seconds: tuple(date(seconds).isocalendar()[:2])
    if period == "day":
        return lambda seconds: date(seconds).date()
    match = DAYS.match(period) if isinstance(period, str) else None
    if match:
        length = int(match.group(1)) * 24 * 60 * 60
        return lambda seconds: seconds // length
    raise ValueError('history_period must be one of %s, or "N days"' % ", ".join(PERIODS))

# Blob ids asked for in one fetch: command-line arguments.
BATCH = 1000
# The history repository's own settings (#4132).
SETTINGS = (("gc.auto", "0"), ("maintenance.auto", "false"),
            ("core.packedGitLimit", "128m"), ("core.packedGitWindowSize", "4m"),
            ("core.deltaBaseCacheLimit", "32m"))

# How often a long history step says how far it has got: every so many
# batches downloaded, and files merged.
PROGRESS_BATCHES = 100
PROGRESS_FILES = 5000


def repository_path(git, store=None):
    """Where git's history repository is kept (in store, default git's):
    beside its shared repository, or None for a throwaway one."""
    if (store or git.store) is None:
        return None
    return git.repository(store)[:-len(".git")] + ".history.git"


@contextlib.contextmanager
def history_repository(git):
    """(repository, commit): a repository of the commits and trees of git's
    ref, without blobs, and the commit fetched."""
    path = repository_path(git)
    with contextlib.ExitStack() as stack:
        if path is None:
            path = os.path.join(stack.enter_context(tempfile.TemporaryDirectory()), "history.git")
        url = git.source or git.settings["url"]
        ref = git.settings.get("ref", "HEAD")
        try:
            made = git._git("--git-dir", path, "config", "--local",
                            "remote.origin.partialclonefilter", clone=path)
        except FetchError:
            made = False
        if not made:
            # As Git.worktree() sets up its repository: set up once the
            # setting written last is there, else (a run stopped part way)
            # started again.
            shutil.rmtree(path, ignore_errors=True)
            os.makedirs(path)
            git._git("init", "--quiet", "--bare", path, clone=path)
            git._git("-C", path, "remote", "add", "origin", url, clone=path)
            git._git("-C", path, "config", "remote.origin.promisor", "true", clone=path)
            git._git("-C", path, "config", "remote.origin.partialclonefilter", "blob:none",
                     clone=path)
        git._git("-C", path, "remote", "set-url", "origin", url, clone=path)
        # Within the fetch's memory (#4132): no gc or maintenance started
        # by a fetch, which repacks a million objects in the background
        # (the multi-pack index is what reading needs), and the packs read
        # through small windows.
        for key, value in SETTINGS:
            git._git("-C", path, "config", key, value, clone=path)
        local = "refs/fetched/" + ref
        git._git("-C", path, "fetch", "--quiet", "--no-tags", "--filter=blob:none", "origin",
                 "+%s:%s" % (ref, local), clone=path)
        commit = git._git("-C", path, "rev-parse", local, clone=path).strip()
        yield path, commit


def _records(repository, *args):
    """The NUL-separated records of a git command's output, read as it
    comes, as bytes."""
    process = subprocess.Popen(("git", "-C", repository) + args, stdout=subprocess.PIPE,
                               stderr=subprocess.PIPE, env=tool_env(repository),
                               cwd=tempfile.gettempdir())
    pending = b""
    try:
        while True:
            chunk = process.stdout.read(1 << 16)
            if not chunk:
                break
            pending += chunk
            *records, pending = pending.split(b"\0")
            yield from records
        if pending:
            yield pending
    finally:
        process.stdout.close()
        error = process.stderr.read().decode("utf-8", "replace")
        process.stderr.close()
        if process.wait() != 0:
            raise FetchError("git %s: %s" % (args[0], error.strip()))


def file_versions(repository, commit, wanted, period=None):
    """{path: blob ids}, oldest first, of each file wanted(path) that a
    commit of commit's history added or changed, a merge's resolution
    included (-m): one byte string of 20-byte ids each, as a million ids
    as objects of their own take hundreds of MB (#4132). With period (a
    history_period), only each file's last version in each period, by its
    commit's time (#4116)."""
    key = period_key(period) if period else None
    versions, last_period, current = {}, {}, None
    records = _records(repository, "log", "--reverse", "--no-renames", "--raw", "--no-abbrev",
                       "-m", "-z", "--format=%x01%ct", commit)
    for record in records:
        # A commit's time, then for each file ":old-mode new-mode old-id
        # new-id status" and its path.
        record = record.lstrip(b"\n")
        if record.startswith(b"\x01"):
            current = key(int(record[1:])) if key else None
            continue
        if not record.startswith(b":"):
            continue
        fields = record.split()
        path = next(records, b"").decode("utf-8", "surrogateescape")
        if len(fields) < 5 or fields[4][:1] not in (b"A", b"M") or not wanted(path):
            continue
        blob = bytes.fromhex(fields[3].decode("ascii"))
        found = versions.setdefault(path, bytearray())
        if found[-20:] == blob:
            continue
        if key and found and last_period.get(path) == current:
            # A later version in the same period replaces the earlier.
            found[-20:] = blob
        else:
            found += blob
        last_period[path] = current
    return {path: bytes(found) for path, found in versions.items()}


def ids(found):
    """The 20-byte ids in a byte string of them."""
    return [found[start:start + 20] for start in range(0, len(found), 20)]


def missing_blobs(repository, versions):
    """The ids among versions' that repository lacks, packed into one byte
    string in id order. Neither is held as objects (#4132): the wanted ids
    are sorted by sort(1), as hex, and walked beside git's own listing of
    what it has, which is in id order."""
    missing = bytearray()
    with tempfile.TemporaryFile() as wanted:
        for found in versions.values():
            wanted.write(b"".join(found[start:start + 20].hex().encode("ascii") + b"\n"
                                  for start in range(0, len(found), 20)))
        wanted.seek(0)
        sorter = subprocess.Popen(("sort", "-u", "-S", "32M"), stdin=wanted, stdout=subprocess.PIPE,
                                  env=dict(tool_env(), LC_ALL="C"), cwd=tempfile.gettempdir())
        have = run_lines(repository, "cat-file", "--batch-all-objects",
                         "--batch-check=%(objectname)")
        current = next(have, None)
        for line in sorter.stdout:
            want = line.strip().decode("ascii")
            while current is not None and current < want:
                current = next(have, None)
            if current != want:
                missing += bytes.fromhex(want)
        sorter.stdout.close()
        if sorter.wait() != 0:
            raise FetchError("sort of the file versions failed")
        # The rest of git's listing, so it ends as it should.
        for _ in have:
            pass
    return bytes(missing)


def run_lines(repository, *args):
    """A git command's output lines, read as they come."""
    process = subprocess.Popen(("git", "-C", repository) + args, stdout=subprocess.PIPE,
                               stderr=subprocess.DEVNULL, env=tool_env(repository),
                               cwd=tempfile.gettempdir(), text=True)
    try:
        for line in process.stdout:
            yield line.rstrip("\n")
    finally:
        process.stdout.close()
        if process.wait() != 0:
            raise FetchError("git %s failed" % args[0])


def fetch_blobs(git, repository, blobs):
    """Download blobs repository lacks (20-byte ids packed into one byte
    string), BATCH at a time, saying how far it has got. Each batch comes
    as a pack of its own: index_packs() before reading them."""
    count = len(blobs) // 20
    for start in range(0, count, BATCH):
        batch = ids(blobs[start * 20:(start + BATCH) * 20])
        git._git("-C", repository, "-c", "fetch.negotiationAlgorithm=noop", "fetch", "--quiet",
                 "--no-tags", "--no-write-fetch-head", "--recurse-submodules=no",
                 "--filter=blob:none", "origin", *(blob.hex() for blob in batch),
                 clone=repository)
        done = min(start + BATCH, count)
        if done % (BATCH * PROGRESS_BATCHES) == 0 and done < count:
            progress("%s: downloaded %d of %d file versions" % (git.settings["url"], done, count))


def index_packs(git, repository):
    """Write repository's multi-pack index, so a read looks an object up
    once, not in each of the hundreds of packs batches and refetches leave
    (#4132); not for a repository whose objects are all loose, which git
    refuses."""
    pack = os.path.join(repository, "objects", "pack")
    if os.path.isdir(pack) and any(name.endswith(".pack") for name in os.listdir(pack)):
        git._git("-C", repository, "multi-pack-index", "write", clone=repository)


def progress(message):
    """Say how far a long history step has got, as fetch_sources reports
    its blocks: in the journal."""
    print(message, flush=True)


class BlobReader(object):
    """Blobs' contents from repository, through one git cat-file."""

    def __init__(self, repository):
        self.process = subprocess.Popen(
            ("git", "-C", repository, "cat-file", "--batch"), stdin=subprocess.PIPE,
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, env=tool_env(repository),
            cwd=tempfile.gettempdir())

    def read(self, blob):
        self.process.stdin.write(blob.hex().encode("ascii") + b"\n")
        self.process.stdin.flush()
        header = self.process.stdout.readline().split()
        if len(header) != 3:
            raise FetchError("git cat-file: %s missing" % blob.hex())
        data = self.process.stdout.read(int(header[2]))
        self.process.stdout.read(1)
        return data

    def close(self):
        self.process.stdin.close()
        self.process.stdout.close()
        self.process.wait()


def _key(unit):
    source = tuple(unit.source.strings) if unit.hasplural() else (str(unit.source),)
    return unit.getcontext() or "", source


def merged(versions):
    """A PO file of every translation, not fuzzy, the PO files versions
    (their bytes, oldest first) hold, a later one replacing an earlier of
    the same source and context; None if there are none. A version that
    can't be parsed is skipped. The header's language and plural forms are
    the last parsed version's."""
    translations, header = {}, None
    for data in versions:
        try:
            store = po.pofile.parsestring(data)
        except Exception:
            continue
        header = store.parseheader()
        for unit in store.units:
            if unit.isheader() or unit.isobsolete() or not unit.istranslated():
                continue
            key = _key(unit)
            # Kept as text: a unit would keep its whole store alive.
            translations.pop(key, None)
            translations[key] = list(unit.target.strings) if unit.hasplural() else \
                [str(unit.target)]
    if not translations:
        return None
    out = po.pofile()
    out.init_headers(charset="UTF-8", encoding="8bit")
    fields = {name.replace("-", "_"): header[name] for name in ("Language", "Plural-Forms")
              if header and header.get(name)}
    if fields:
        out.updateheader(add=True, **fields)
    for (context, source), target in translations.items():
        unit = out.UnitClass(multistring(list(source)))
        unit.target = multistring(target)
        if context:
            unit.setcontext(context)
        out.addunit(unit)
    return bytes(out)


def _target(dest, path):
    """The file to write path to in dest, its directories made, refusing a
    directory that is a link (a repository's, checked out); a link at the
    file itself is removed, not followed. None if path can't be written."""
    inside(dest, path)
    parts = path.split("/")
    current = os.path.realpath(dest)
    for part in parts[:-1]:
        current = os.path.join(current, part)
        if os.path.islink(current):
            return None
        if not os.path.isdir(current):
            if os.path.lexists(current):
                return None
            os.mkdir(current)
    target = os.path.join(current, parts[-1])
    if os.path.islink(target) or os.path.isfile(target):
        os.remove(target)
    elif os.path.lexists(target):
        return None
    return target


def harvest(git, dest, wanted):
    """Write into dest, at its path, each file wanted(path) of git's ref's
    history merged from all its versions (merged()); one with no
    translation isn't written. Gives the paths written."""
    url = git.settings["url"]
    with history_repository(git) as (repository, commit):
        period = git.settings.get("history_period") \
            if git.settings.get("history") == SNAPSHOTS else None
        versions = file_versions(repository, commit, wanted, period)
        missing = missing_blobs(repository, versions)
        if missing:
            progress("%s: downloading %d file versions" % (url, len(missing) // 20))
            fetch_blobs(git, repository, missing)
            del missing
        index_packs(git, repository)
        reader = BlobReader(repository)
        written = []
        try:
            for number, path in enumerate(sorted(versions), 1):
                data = merged(reader.read(blob) for blob in ids(versions[path]))
                if number % PROGRESS_FILES == 0:
                    progress("%s: merged %d of %d files" % (url, number, len(versions)))
                if data is None:
                    continue
                target = _target(dest, path)
                if target is None:
                    logging.warning("%s: %s not written: a link or not a file in the fetch",
                                    git.settings["url"], path)
                    continue
                # A new file, never through a link.
                fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL
                             | getattr(os, "O_NOFOLLOW", 0), 0o644)
                with os.fdopen(fd, "wb") as f:
                    f.write(data)
                written.append(path)
        finally:
            reader.close()
        return written
