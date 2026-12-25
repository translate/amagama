#
# Copyright (C) amaGama contributors.
#
# This file is part of amaGama. It is distributed under the GPL3 or
# later license. See the LICENSE file for a copy of the license and
# the AUTHORS.md file for copyright and authorship information.


import bz2
import datetime
import functools
import gzip
import http.server
import io
import json
import lzma
import os
import re
import stat
import struct
import subprocess
import tarfile
import threading

import pytest
from click.testing import CliRunner

from amagama.cli import manage
from amagama.source_options import SourceOptions
from amagama.updater import compressed, fetchers, pipeline, sources
from amagama.updater.fetchers import DamnedLies, FetchError, Git, combine
from amagama.updater.languages import map_language
from amagama.updater.sources import load_sources, select, sparse_patterns


def test_files_under(tmp_path):
    """Version control directories are left out; other dot directories aren't."""
    for name in ("po/af.po", ".github/zu.json", "po/.svn/af.po", ".hg/af.po", "CVS/af.po"):
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text("")
    assert sorted(fetchers.files_under(tmp_path)) == [".github/zu.json", "po/af.po"]


def write_tarball(path, members):
    """members: {name: text}"""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with tarfile.open(path, "w:gz") as tar:
        for name, text in members.items():
            data = text.encode("utf-8")
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))


def cpio_entry(name, mode, data, inode=0, nlink=1, crc=False, check=None):
    """One "newc" (or "crc") cpio entry."""
    name = name.encode("utf-8") + b"\0"
    if check is None:
        check = sum(data) & 0xFFFFFFFF if crc else 0
    header = (b"070702" if crc else b"070701") + b"".join(b"%08X" % value for value in (
        inode, mode, 0, 0, nlink, 0, len(data), 0, 0, 0, 0, len(name), check))
    header += name + b"\0" * ((-(110 + len(name))) % 4)
    return header + data + b"\0" * ((-len(data)) % 4)


def write_rpm(path, members, compress="lzma", links=(), cpio=None, trailing=b"\0" * 300):
    """An RPM of members ({name: text}, regular files) and links ({name:
    target}), or of cpio's entries, its payload compressed with compress
    (gzip, bzip2, xz or lzma's own format, as old openSUSE's are) and
    ending in trailing, padding as rpm's is."""
    if cpio is None:
        cpio = b"".join(cpio_entry(name, stat.S_IFREG | 0o644, text.encode("utf-8"))
                        for name, text in members.items())
        cpio += b"".join(cpio_entry(name, stat.S_IFLNK | 0o777, target.encode("utf-8"))
                         for name, target in dict(links).items())
        cpio += cpio_entry("./usr/share", stat.S_IFDIR | 0o755, b"")
    cpio += cpio_entry("TRAILER!!!", 0, b"") + trailing
    payload = compress(cpio) if callable(compress) else {
        "gzip": gzip.compress, "bzip2": bz2.compress, "xz": lzma.compress,
        "lzma": lambda data: lzma.compress(data, format=lzma.FORMAT_ALONE)}[compress](cpio)
    # A signature header of 5 bytes' data, padded to 8; a header unpadded.
    signature = b"\x8e\xad\xe8\x01" + b"\0" * 4 + struct.pack(">II", 1, 5) + b"\0" * 16 + b"sig\0\0"
    main = b"\x8e\xad\xe8\x01" + b"\0" * 4 + struct.pack(">II", 1, 3) + b"\0" * 16 + b"hd\0"
    lead = b"\xed\xab\xee\xdb" + b"\0" * 92
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as f:
        f.write(lead + signature + b"\0" * ((-len(signature)) % 8) + main + payload)


@pytest.mark.parametrize("compress", ["gzip", "bzip2", "xz", "lzma"])
def test_extract_rpm(tmp_path, compress):
    """An RPM's regular files come out as a tarball's; links and
    directories don't (#4072)."""
    path = str(tmp_path / "yast2-trans-zu.rpm")
    write_rpm(path, {"./usr/share/YaST2/locale/zu/LC_MESSAGES/base.mo": "mo",
                     "/usr/share/doc/packages/yast2-trans-zu/README": "doc"},
              compress, links={"./usr/share/link": "/etc/passwd"})
    fetchers.extract_tarball(path, str(tmp_path / "out"))
    assert sorted(fetchers.files_under(str(tmp_path / "out"))) == [
        "usr/share/YaST2/locale/zu/LC_MESSAGES/base.mo",
        "usr/share/doc/packages/yast2-trans-zu/README"]
    assert (tmp_path / "out/usr/share/YaST2/locale/zu/LC_MESSAGES/base.mo").read_text() == "mo"


@pytest.mark.parametrize("name", ["../escape", "./../escape", "usr/../../escape"])
def test_extract_rpm_outside(tmp_path, name):
    path = str(tmp_path / "bad.rpm")
    write_rpm(path, {name: "x"})
    with pytest.raises(FetchError, match="not a path in the fetch"):
        fetchers.extract_tarball(path, str(tmp_path / "out"))
    assert not (tmp_path / "escape").exists()


def test_extract_rpm_hard_links(tmp_path):
    """A hard link's data comes with its last name; the names before it
    get it too."""
    path = str(tmp_path / "links.rpm")
    regular = stat.S_IFREG | 0o644
    write_rpm(path, {}, cpio=cpio_entry("usr/a.mo", regular, b"", inode=7, nlink=2)
              + cpio_entry("usr/b.mo", regular, b"data", inode=7, nlink=2)
              + cpio_entry("usr/c.mo", regular, b"own", inode=8))
    fetchers.extract_tarball(path, str(tmp_path / "out"))
    assert [(tmp_path / "out/usr" / name).read_bytes() for name in ("a.mo", "b.mo", "c.mo")] == [
        b"data", b"data", b"own"]


def test_extract_rpm_crc(tmp_path):
    """A "crc" archive's sums are checked."""
    path = str(tmp_path / "crc.rpm")
    regular = stat.S_IFREG | 0o644
    write_rpm(path, {}, cpio=cpio_entry("usr/a.mo", regular, b"data", crc=True))
    fetchers.extract_tarball(path, str(tmp_path / "out"))
    assert (tmp_path / "out/usr/a.mo").read_bytes() == b"data"
    write_rpm(path, {}, cpio=cpio_entry("usr/a.mo", regular, b"data", crc=True, check=1))
    with pytest.raises(FetchError, match="usr/a.mo's sum doesn't match"):
        fetchers.extract_tarball(path, str(tmp_path / "out2"))


def test_extract_rpm_trailing(tmp_path):
    """The archive is read to its end: padding after it is fine, anything
    else, or a damaged end of its compression, isn't."""
    path = tmp_path / "trailing.rpm"
    write_rpm(str(path), {"usr/a.mo": "a"}, "gzip", trailing=b"\0" * 512 + b"more")
    with pytest.raises(FetchError, match="data after its archive's end"):
        fetchers.extract_tarball(str(path), str(tmp_path / "out"))
    write_rpm(str(path), {"usr/a.mo": "a"}, "gzip")
    data = bytearray(path.read_bytes())
    data[-5] ^= 0xFF  # gzip's CRC of the payload
    path.write_bytes(bytes(data))
    with pytest.raises(FetchError, match="trailing.rpm"):
        fetchers.extract_tarball(str(path), str(tmp_path / "out2"))


def test_extract_zip_as_tarball(tmp_path):
    """A language's download may be a zip, such as TICO-19's (#4080)."""
    import zipfile
    path = str(tmp_path / "all.en-zu.tmx.zip")
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("all.en-zu.tmx", "<tmx/>")
        archive.writestr("../escape.tmx", "<tmx/>")
    fetchers.extract_tarball(path, str(tmp_path / "out"))
    assert sorted(fetchers.files_under(str(tmp_path / "out"))) == ["all.en-zu.tmx", "escape.tmx"]
    assert not (tmp_path / "escape.tmx").exists()


def test_extract_zip_unsupported_compression(tmp_path, monkeypatch):
    """A zip compressed in a way this Python can't read fails the fetch."""
    import zipfile
    path = str(tmp_path / "all.en-zu.tmx.zip")
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("all.en-zu.tmx", "<tmx/>")

    def unsupported(*args, **kwargs):
        raise NotImplementedError("That compression method is not supported")
    monkeypatch.setattr(zipfile.ZipFile, "extractall", unsupported)
    with pytest.raises(FetchError, match="not supported"):
        fetchers.extract_tarball(path, str(tmp_path / "out"))


@pytest.mark.parametrize("kind", ["tar", "zip", "rpm"])
def test_extract_budget(tmp_path, monkeypatch, kind):
    """An archive unpacking to more than the budget's bytes or files is
    refused before it fills the disk (#4090)."""
    import zipfile
    path = str(tmp_path / ("big." + kind))
    members = {"a.po": "x" * 600, "b.po": "y" * 600}
    if kind == "tar":
        write_tarball(path, members)
    elif kind == "zip":
        with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as archive:
            for name, text in members.items():
                archive.writestr(name, text)
    else:
        write_rpm(path, members)
    monkeypatch.setattr(fetchers, "EXTRACT_MAX_BYTES", 1000)
    with pytest.raises(FetchError, match="unpacks to more than 1000 bytes"):
        fetchers.extract_tarball(path, str(tmp_path / "bytes"))
    monkeypatch.setattr(fetchers, "EXTRACT_MAX_BYTES", 10000)
    monkeypatch.setattr(fetchers, "EXTRACT_MAX_FILES", 1)
    with pytest.raises(FetchError, match="or 1 files"):
        fetchers.extract_tarball(path, str(tmp_path / "files"))
    monkeypatch.setattr(fetchers, "EXTRACT_MAX_FILES", 2)
    fetchers.extract_tarball(path, str(tmp_path / "fits"))
    assert sorted(f.rsplit("/", 1)[-1] for f in fetchers.files_under(str(tmp_path / "fits"))) == [
        "a.po", "b.po"]


def test_extract_budget_hard_links(tmp_path, monkeypatch):
    """A hard link's every name is a copy, counted in the budget (#4090)."""
    path = str(tmp_path / "links.rpm")
    regular = stat.S_IFREG | 0o644
    write_rpm(path, {}, cpio=b"".join(cpio_entry("usr/%d.mo" % n, regular, b"", inode=7, nlink=4)
                                      for n in range(3))
              + cpio_entry("usr/3.mo", regular, b"x" * 400, inode=7, nlink=4))
    monkeypatch.setattr(fetchers, "EXTRACT_MAX_BYTES", 1000)
    with pytest.raises(FetchError, match="unpacks to more than 1000 bytes"):
        fetchers.extract_tarball(path, str(tmp_path / "out"))


def forged_lzma(data):
    """data as lzma's own format, its header asking for a 3 GiB dictionary."""
    alone = bytearray(lzma.compress(data, format=lzma.FORMAT_ALONE))
    alone[1:5] = (3 * 2**30).to_bytes(4, "little")
    return bytes(alone)


def forged_xz(data):
    """data as xz, its block header asking for a 4 GiB dictionary (the
    header's CRC32 made right)."""
    import binascii
    xz = bytearray(lzma.compress(data, format=lzma.FORMAT_XZ))
    start = 12
    size = (xz[start] + 1) * 4
    # The LZMA2 filter's ID (0x21) and its properties' size (1), then the
    # dictionary's size, encoded; 40 is the largest, 4 GiB.
    at = start + bytes(xz[start:start + size]).index(b"\x21\x01") + 2
    xz[at] = 40
    xz[start + size - 4:start + size] = struct.pack("<I", binascii.crc32(bytes(xz[start:start + size - 4])))
    return bytes(xz)


@pytest.mark.parametrize("compress", [forged_lzma, forged_xz])
def test_extract_rpm_lzma_memory(tmp_path, compress):
    """A payload whose header asks for gigabytes of dictionary is refused,
    not given them (#4108)."""
    path = str(tmp_path / "forged.rpm")
    write_rpm(path, {"usr/a.mo": "a"}, compress)
    with pytest.raises(FetchError, match="forged.rpm: Memory usage limit exceeded"):
        fetchers.extract_tarball(path, str(tmp_path / "out"))


def test_extract_tar_xz(tmp_path):
    """A .tar.xz is read within the memory limit too: a real one unpacks, a
    forged one is refused (#4108)."""
    data = io.BytesIO()
    with tarfile.open(fileobj=data, mode="w") as tar:
        info = tarfile.TarInfo("po/af.po")
        info.size = 2
        tar.addfile(info, io.BytesIO(b"af"))
    path = tmp_path / "release.tar.xz"
    path.write_bytes(lzma.compress(data.getvalue()))
    fetchers.extract_tarball(str(path), str(tmp_path / "out"))
    assert (tmp_path / "out/po/af.po").read_text() == "af"
    path.write_bytes(forged_xz(data.getvalue()))
    with pytest.raises(FetchError, match="release.tar.xz: Memory usage limit exceeded"):
        fetchers.extract_tarball(str(path), str(tmp_path / "forged"))


def test_extract_tar_xz_streams(tmp_path):
    """Streams one after another are read as one, and what follows the last
    that isn't one is ignored, as lzma.open() reads them (#4108)."""
    data = io.BytesIO()
    with tarfile.open(fileobj=data, mode="w") as tar:
        for name in ("po/af.po", "po/zu.po"):
            info = tarfile.TarInfo(name)
            info.size = 2
            tar.addfile(info, io.BytesIO(name[3:5].encode("ascii")))
    data = data.getvalue()
    path = tmp_path / "release.tar.xz"
    # Split inside the first member's header.
    path.write_bytes(lzma.compress(data[:100]) + lzma.compress(data[100:]) + b"not xz")
    fetchers.extract_tarball(str(path), str(tmp_path / "out"))
    assert (tmp_path / "out/po/zu.po").read_text() == "zu"
    # A stream cut short is an error.
    compressed = lzma.compress(data)
    path.write_bytes(compressed[:len(compressed) // 2])
    with pytest.raises(FetchError, match="release.tar.xz"):
        fetchers.extract_tarball(str(path), str(tmp_path / "short"))


# Fuzz main run 50277527002's input: lzma's "alone" format, properties 0x31,
# asking for a 4 GiB dictionary, without magic (#4139).
ALONE_BOMB = b"1" + b"\xff" * 53 + b"\xfe%"


def test_extract_lzma_alone_within_limit(tmp_path):
    """A tarball in lzma's "alone" format goes through the limited reader,
    not tarfile's own: a forged header is refused, a real one unpacks
    (#4139)."""
    path = tmp_path / "bomb.tar.lzma"
    path.write_bytes(ALONE_BOMB)
    with pytest.raises(FetchError, match="bomb.tar.lzma: Memory usage limit exceeded"):
        fetchers.extract_tarball(str(path), str(tmp_path / "out"))
    data = io.BytesIO()
    with tarfile.open(fileobj=data, mode="w") as tar:
        info = tarfile.TarInfo("po/nso.po")
        info.size = 3
        tar.addfile(info, io.BytesIO(b"nso"))
    path = tmp_path / "release.tar.lzma"
    path.write_bytes(lzma.compress(data.getvalue(), format=lzma.FORMAT_ALONE))
    fetchers.extract_tarball(str(path), str(tmp_path / "real"))
    assert (tmp_path / "real/po/nso.po").read_text() == "nso"


@pytest.mark.parametrize("mode", ["w:gz", "w:bz2", "w"] + (
    ["w:zst"] if "zst" in tarfile.TarFile.OPEN_METH else []))
@pytest.mark.parametrize("name", ["po/ss.po", "BZh/ss.po"])
def test_extract_tarball_compressions(tmp_path, mode, name):
    """gzip, bzip2, zstd (where tarfile reads it) and plain tarballs are
    opened as themselves; a plain one whose first name starts as bzip2's
    magic does too."""
    path = tmp_path / "release.tar"
    with tarfile.open(path, mode) as tar:
        info = tarfile.TarInfo(name)
        info.size = 2
        tar.addfile(info, io.BytesIO(b"ss"))
    fetchers.extract_tarball(str(path), str(tmp_path / "out"))
    assert (tmp_path / "out" / name).read_text() == "ss"
    path.write_bytes(b"not a tarball at all")
    with pytest.raises(FetchError, match="release.tar"):
        fetchers.extract_tarball(str(path), str(tmp_path / "none"))


def test_extract_zip_lzma(tmp_path):
    """A zip member compressed with LZMA unpacks; one asking for a dictionary
    over the limit is refused before zipfile reads it (#4108)."""
    import zipfile
    path = tmp_path / "all.zip"
    with zipfile.ZipFile(path, "w", zipfile.ZIP_LZMA) as archive:
        archive.writestr("af.po", "af" * 100)
    fetchers.extract_tarball(str(path), str(tmp_path / "out"))
    assert (tmp_path / "out/af.po").read_text() == "af" * 100
    data = bytearray(path.read_bytes())
    name_size, extra_size = struct.unpack("<HH", data[26:30])
    # The member's data: LZMA version, properties' size, then the properties.
    at = 30 + name_size + extra_size + 4 + 1
    # The limit counts the decoder's probabilities too: a dictionary of the
    # limit itself is over it.
    for dictionary in (3 * 2**30, fetchers.LZMA_MEMLIMIT):
        data[at:at + 4] = dictionary.to_bytes(4, "little")
        path.write_bytes(bytes(data))
        with pytest.raises(FetchError, match="LZMA dictionary"):
            fetchers.extract_tarball(str(path), str(tmp_path / "forged"))
    data[at - 1] = 255
    path.write_bytes(bytes(data))
    with pytest.raises(FetchError, match="bad LZMA properties"):
        fetchers.extract_tarball(str(path), str(tmp_path / "bad"))


def test_extract_rpm_long_name(tmp_path):
    """A name longer than a path can be refuses the package, before it's read."""
    path = str(tmp_path / "long.rpm")
    write_rpm(path, {"usr/" + "a" * 5000: "x"})
    with pytest.raises(FetchError, match="a name of 5005 bytes"):
        fetchers.extract_tarball(path, str(tmp_path / "out"))


def test_extract_rpm_truncated(tmp_path):
    path = tmp_path / "zu.rpm"
    write_rpm(str(path), {"usr/zu.mo": "x" * 5000}, "gzip")
    data = path.read_bytes()
    for cut in (50, 120, len(data) - 30):
        path.write_bytes(data[:cut])
        with pytest.raises(FetchError, match="zu.rpm"):
            fetchers.extract_tarball(str(path), str(tmp_path / "out"))


PEAK = re.compile(r"Peak memory: \d+ MB(?:, the largest child \d+ MB)?\.\n\Z")


def before_peak(output):
    """A fetch's or rebuild's output but its last line, its peak memory (#4235)."""
    found = PEAK.search(output)
    assert found, output
    return output[:found.start()]


def block(name, source, **settings):
    """One [[block]] of a sources file."""
    lines = ['[[block]]', 'title = "%s"' % name,
             'name = "%s"' % name, 'source = "%s"' % source]
    def toml(value):
        if isinstance(value, dict):
            return "{%s}" % ", ".join("%s = %s" % (json.dumps(k), json.dumps(v))
                                      for k, v in value.items())
        return json.dumps(value)
    lines += ['%s = %s' % (key, toml(value)) for key, value in settings.items()]
    return "\n".join(lines) + "\n"


def write_stats(root, **translated):
    statistics = [{"lang_locale": lang, "ui": {"translated": count}, "doc": {"translated": 0}}
                  for lang, count in translated.items()]
    (root / "api/v1/releases/gnome-51/stats").write_text(
        json.dumps({"release": {"name": "gnome-51"}, "statistics": statistics}))


class QuietHandler(http.server.SimpleHTTPRequestHandler):

    def log_message(self, *args):
        pass


@pytest.fixture
def site(tmp_path):
    """A local web server standing in for l10n.gnome.org and the TP."""
    root = tmp_path / "site"
    (root / "api/v1/releases/gnome-51").mkdir(parents=True)
    write_stats(root, af=10, zu=5, ach=0)
    for lang in ("af", "zu"):
        write_tarball(str(root / "languages" / lang / "gnome-51/ui.tar.gz"), {
            "glib.glib-2-90.%s.po" % lang: "msgid \"\"\nmsgstr \"\"\n",
            "glib.glib-2-90.pot": "msgid \"\"\nmsgstr \"\"\n",
        })
        write_tarball(str(root / "backups/last" / ("%s.tgz" % lang)), {
            "%s/bash-5.2.%s.po" % (lang, lang): "msgid \"\"\nmsgstr \"\"\n",
        })
    server = http.server.ThreadingHTTPServer(
        ("127.0.0.1", 0), functools.partial(QuietHandler, directory=str(root)))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield root, "http://127.0.0.1:%d" % server.server_address[1]
    server.shutdown()
    server.server_close()


@pytest.fixture
def git_repo(tmp_path):
    repo = tmp_path / "repo"
    (repo / "po").mkdir(parents=True)
    (repo / "po/af.po").write_text("af")
    (repo / "po/zu.po").write_text("zu")

    def git(*args):
        subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.org",
                        "-C", str(repo)] + list(args), check=True, capture_output=True)
    git("init", "-q", "-b", "main")
    git("add", ".")
    git("commit", "-q", "-m", "one")
    return repo, git


@pytest.fixture
def run(amagama_config, tmp_path):
    cache = tmp_path / "cache"
    sources = tmp_path / "sources.toml"

    def run(sources_text, *args):
        sources.write_text(sources_text)
        # The statistics outside the cache, so tests see only blocks there.
        amagama_config(UPDATER_SOURCES=str(sources), UPDATER_CACHE_DIR=str(cache),
                       STATS_FILE=str(tmp_path / "stats.json"))
        return CliRunner().invoke(manage, ("fetch_sources",) + args)
    run.cache = cache
    run.stats = tmp_path / "stats.json"
    return run


def fetched(cache, block):
    with open(os.path.join(cache, block, "fetched.json")) as f:
        return [tuple(file) for file in json.load(f)["files"]]


GNOME = '''
[[block]]
title = "T"
name = "gnome-51"
source = "damned-lies"
release = "gnome-51"
base_url = "%s"
# Fetched whenever the release's statistics change, not in rotation.
max_age_days = 0
'''


def test_disabled_blocks(tmp_path):
    path = tmp_path / "sources.toml"
    path.write_text(block("on", "translationproject")
                    + block("off", "translationproject", disabled="duplicates on"))
    assert [b.name for b in load_sources(str(path))] == ["on"]
    assert [(b.name, b.enabled, b.disabled) for b in load_sources(str(path), disabled=True)] == [
        ("on", True, None), ("off", False, "duplicates on")]
    # A disabled block keeps its name.
    path.write_text(block("off", "translationproject", disabled="duplicates on")
                    + block("off", "translationproject"))
    with pytest.raises(ValueError, match="block off: duplicate name"):
        load_sources(str(path))


@pytest.mark.parametrize("reason", ["", " ", True])
def test_disabled_needs_reason(tmp_path, reason):
    path = tmp_path / "sources.toml"
    path.write_text(block("off", "translationproject", disabled=reason))
    with pytest.raises(ValueError, match="disabled must be the reason"):
        load_sources(str(path))


def test_tags(tmp_path):
    path = tmp_path / "sources.toml"
    path.write_text('[defaults]\ntags = ["core"]\n\n'
                    + block("a", "translationproject")
                    + block("b", "translationproject", tags=["trial"])
                    + block("c", "translationproject", tags=["terminology"])
                    + block("d", "git", url="https://git.example/d", files=["po/{lang}.po"],
                            segment=True))
    assert {b.name: b.tags for b in load_sources(str(path))} == {
        "a": {"core", "ui"}, "b": {"core", "trial", "ui"}, "c": {"core", "terminology"},
        "d": {"core", "docs"}}


@pytest.mark.parametrize("tags, error", [
    ("core", "tags must be a list of tags"),
    (["kore"], "unknown kore"),
    (["core", "platform"], "tags can have one of core, platform, discovered"),
])
def test_tags_checked(tmp_path, tags, error):
    path = tmp_path / "sources.toml"
    path.write_text(block("a", "translationproject", tags=tags))
    with pytest.raises(ValueError, match=error):
        load_sources(str(path))


def test_select(tmp_path):
    path = tmp_path / "sources.toml"
    path.write_text(block("a", "translationproject", tags=["core"])
                    + block("b", "translationproject", tags=["platform", "trial"])
                    + block("c", "translationproject"))
    blocks = load_sources(str(path))

    def names(*args):
        return [b.name for b in select(blocks, *args)]
    assert names() == ["a", "b", "c"]
    assert names(["core", "platform"]) == ["a", "b"]
    assert names(None, ["trial"]) == ["a", "c"]
    assert names(["ui"], ["core"]) == ["b", "c"]
    with pytest.raises(ValueError, match="unknown kore"):
        select(blocks, ["kore"])


def test_fetch_sources_tags(run, amagama_config):
    sources = (block("a", "translationproject", tags=["core"])
               + block("b", "translationproject", tags=["platform"])
               + block("c", "translationproject", tags=["platform", "trial"]))
    result = run(sources, "--check")
    assert result.output.split() == ["a", "b", "c"]
    result = run(sources, "--check", "--tag", "platform")
    assert result.output.split() == ["b", "c"]
    amagama_config(UPDATER_TAGS=["platform"], UPDATER_EXCLUDE_TAGS=["trial"])
    result = run(sources, "--check")
    assert result.output.split() == ["b"]
    result = run(sources, "--check", "--block", "a")
    assert result.exit_code == 2
    assert "No block named a." in result.output
    result = run(sources, "--check", "--tag", "kore")
    assert result.exit_code == 2


def test_fetch_sources_peak_memory(run, monkeypatch):
    """A fetch ends with its own peak memory, a failed one too; --check
    downloads nothing and gives only the names (#4235)."""
    from amagama.updater.sources import Block

    def changed(self, cache_dir):
        if self.name == "a":
            raise FetchError("gone")
        return False
    monkeypatch.setattr(Block, "changed", changed)
    sources = block("a", "translationproject") + block("b", "translationproject")
    result = run(sources)
    assert result.exit_code == 1, result.output
    before_peak(result.output)
    # --check lists the changed blocks, and only them.
    monkeypatch.setattr(Block, "changed", lambda self, cache_dir: self.name == "b")
    result = run(sources, "--check")
    assert (result.exit_code, result.output) == (0, "b\n")


def test_update_error_peak_memory(amagama_config, tmp_path):
    """A rebuild stopped by an error gives its peak memory after it."""
    amagama_config(UPDATER_SOURCES=str(tmp_path / "missing.toml"),
                   UPDATER_CACHE_DIR=str(tmp_path / "cache"))
    result = CliRunner().invoke(manage, ("update", "-s", "en"))
    assert result.exit_code == 1, result.output
    assert "missing.toml" in before_peak(result.output)


@pytest.mark.parametrize("platform, own, child, expected", [
    ("linux", 180 * 1024, 640 * 1024, "Peak memory: 180 MB, the largest child 640 MB."),
    ("darwin", 180 * 2**20, 0, "Peak memory: 180 MB."),
])
def test_peak_memory(monkeypatch, platform, own, child, expected):
    from amagama import commands

    class Usage(object):
        def __init__(self, maxrss):
            self.ru_maxrss = maxrss
    monkeypatch.setattr(commands.sys, "platform", platform)
    monkeypatch.setattr(commands.resource, "getrusage", lambda who: Usage(
        own if who == commands.resource.RUSAGE_SELF else child))
    assert commands.peak_memory() == expected


def test_fetch_sources_records_run(run, amagama_config, monkeypatch):
    """A run over every block is recorded in the statistics, with the blocks
    failing 4 runs in a row; a run over some isn't (#3518)."""
    from amagama import stats
    from amagama.updater.sources import Block

    def changed(self, cache_dir):
        # a's server is gone; the others haven't changed.
        if self.name in ("a", "b"):
            raise FetchError("gone")
        return False
    monkeypatch.setattr(Block, "changed", changed)
    sources = (block("a", "translationproject") + block("b", "translationproject")
               + block("c", "translationproject", tags=["trial"]))
    blocks = {b.name: b for b in _configured(run, sources)}
    for _ in range(3):
        blocks["a"].record_failure(str(run.cache), "gone")
    # Only c, which hasn't changed: nothing is fetched.
    result = run(sources, "--tag", "trial")
    assert result.exit_code == 0, result.output
    assert stats.load(str(run.stats)) is None
    result = run(sources)
    assert result.exit_code == 1, result.output
    fetch = stats.load(str(run.stats))["fetch"]
    assert (fetch["blocks"], fetch["waiting"]) == (3, 0)
    # b has failed once: not yet one to call out.
    assert [(b["name"], b["runs"]) for b in fetch["failing"]] == [("a", 4)]
    assert fetch["failing"][0]["since"] == fetch["finished"][:10]


def _configured(run, sources_text):
    path = run.cache.parent / "blocks.toml"
    path.write_text(sources_text)
    return load_sources(str(path))


def test_update_tags(amagama_config, tmp_path, monkeypatch):
    from amagama.updater import pipeline
    called = {}
    monkeypatch.setattr(pipeline, "update", lambda *args, **kwargs: called.update(kwargs))
    amagama_config(UPDATER_TAGS=["core"], UPDATER_EXCLUDE_TAGS=["trial"])
    result = CliRunner().invoke(manage, ("update", "-s", "en"))
    assert result.exit_code == 0, result.output
    assert (called["tags"], called["exclude_tags"]) == (["core"], ["trial"])


@pytest.mark.parametrize("settings, error", [
    ({"language_in_ids": "yes", "format": "json", "template": "en.json"},
     "language_in_ids must be true or false"),
    ({"language_in_ids": True}, "language_in_ids is for blocks with a template"),
])
def test_language_in_ids_checked(tmp_path, settings, error):
    path = tmp_path / "sources.toml"
    path.write_text(block("x", "git", url="https://git.example/x", files=["{lang}.json"],
                          **settings))
    with pytest.raises(ValueError, match=error):
        load_sources(str(path))


class TestSourcesFile(object):

    def test_aimeos_by_hand(self):
        """Aimeos's repositories are read by replacements.toml's blocks, a code
        catalog keyed by code (#3924): transifex-github.toml's are disabled,
        and its regeneration finds the repositories imported already."""
        from amagama.updater import generate
        every = load_sources(disabled=True)
        by_name = {block.name: block for block in every}
        assert not by_name["transifex-ai-client-html"].enabled
        assert not by_name["transifex-ai-admin-jqadm"].enabled
        assert all(by_name[name].enabled for name in (
            "aimeos-admin-jqadm", "aimeos-admin-jqadm-code",
            "aimeos-client-html", "aimeos-client-html-code"))
        code = by_name["aimeos-client-html-code"]
        assert (code.format, code.template) == ("po-mono", "i18n/code/en.po")
        _, covered, _ = generate.context(every, "transifex")
        assert {"https://github.com/aimeos/ai-client-html",
                "https://github.com/aimeos/ai-admin-jqadm"} <= set(covered)
    def test_part_db_by_hand(self):
        """Part-DB's keyed XLIFF 2.0 is read by replacements.toml's block, with
        its English files as templates (#3979)."""
        every = load_sources(disabled=True)
        by_name = {block.name: block for block in every}
        assert not by_name["crowdin-Part-DB-server"].enabled
        part_db = by_name["part-db"]
        assert part_db.enabled
        assert (part_db.format, part_db.template) == ("xliff-monolingual", "translations/*.en.xlf")
        assert part_db.selection.select("translations/messages.cs.xlf", None) == "cs"
        assert part_db.selection.select("translations/messages.en.xlf", None) is None
        assert part_db.selection.select(
            "translations/SchebTwoFactorBundle.cs.xlf", None) is None
    def test_replacements_keep_their_tier(self):
        """Each hand block states the licence, tier, weight and age of the
        block it replaces: replacements.toml has no defaults for them, and a
        merge that drops them loses no error (#3981)."""
        import tomllib
        path = os.path.join(os.path.dirname(sources.DEFAULT_SOURCES), "replacements.toml")
        with open(path, "rb") as f:
            blocks = tomllib.load(f)["block"]
        assert blocks
        for block in blocks:
            assert {"licence", "weight", "tags", "min_age_days"} <= set(block), block["name"]

    def test_castopod_by_hand(self):
        """Castopod is read by replacements.toml's blocks, leaving out the
        Plugin.php code in each Plugins language folder (#3981), from Ad
        Aures' GitHub copy (#4208); both of crowdin-github.toml's are
        disabled, and its regeneration finds the repository imported
        already."""
        from amagama.updater import generate
        every = load_sources(disabled=True)
        by_name = {block.name: block for block in every}
        assert not by_name["crowdin-castopod-Language"].enabled
        assert not by_name["crowdin-castopod-Language-2"].enabled
        assert by_name["castopod"].enabled
        modules = by_name["castopod-modules"]
        assert modules.enabled
        assert modules.selection.select("modules/Plugins/Language/br/Plugin.php", None) is None
        assert modules.selection.select("modules/Admin/Language/br/Episode.php", None) == "br"
        _, covered, _ = generate.context(every, "crowdin")
        assert "https://github.com/ad-aures/castopod" in covered

    def test_vanilla_os_by_hand(self):
        """Vanilla OS's keyed apx catalogs are read by replacements.toml's block,
        po-mono with the English as template (#3944); the generated one is
        disabled."""
        by_name = {block.name: block for block in load_sources(disabled=True)}
        assert not by_name["hosted-vanilla-os-3"].enabled
        apx = by_name["vanilla-os-apx"]
        assert apx.enabled
        assert (apx.format, apx.template) == (
            "po-mono", "cmd/locales/en/LC_MESSAGES/org.vanillaos.apx.po")
        assert "platform" in apx.tags
    def test_kde_takes_catalogs_only(self):
        """The kde block takes .po files, not the build files and Lokalize
        projects beside them (#3948)."""
        kde = {block.name: block for block in load_sources()}["kde"]
        assert kde.selection.select("de/messages/kdelibs/kio6.po", "de") == "de"
        for path in ("de/messages/libksysguard/CMakeLists.txt", "tok/messages/main.lqa",
                     "tok/messages/lokalize-files/toki pona.lokalize"):
            assert kde.selection.select(path, path.split("/")[0]) is None

    def test_grocy_by_hand(self):
        """grocy's keyed component catalogs are read as po-mono by replacements.toml's
        block, its other catalogs by another; the generated block is disabled
        (#3946)."""
        by_name = {block.name: block for block in load_sources(disabled=True)}
        assert not by_name["transifex-grocy"].enabled
        components = by_name["grocy-components"]
        assert components.enabled and by_name["grocy"].enabled
        assert (components.format, components.template) == (
            "po-mono", "localization/en/component_translations.po")
        others = by_name["grocy"]
        assert others.selection.select("localization/de/strings.po", None) == "de"
        assert others.selection.select("localization/de/component_translations.po", None) is None

    def test_pkmn_chest_by_hand(self):
        """pkmn-chest's chs and cht are Chinese, brh a joke language: read by
        replacements.toml's block; the generated one is disabled (#3933)."""
        from amagama.updater.languages import map_language
        by_name = {block.name: block for block in load_sources(disabled=True)}
        assert not by_name["crowdin-pkmn-chest-gui"].enabled
        block = by_name["pkmn-chest-gui"]
        assert block.enabled
        assert [map_language(code, block.languages) for code in ("chs", "cht", "brh", "ger")] \
            == ["zh_CN", "zh_TW", None, "de"]

    def test_translate_mozilla(self):
        """Translate.org.za's Pootle translations of Mozilla's products are
        read as PO, ranked below the live mozilla block (#3987)."""
        by_name = {block.name: block for block in load_sources()}
        live = by_name["mozilla"]
        for name in ("translate-mozilla", "translate-mozilla-websites", "translate-mozilla-gaia"):
            block = by_name[name]
            assert block.enabled
            assert block.selection.mask_texts == ["{lang}/**/*.po"]
            assert block.weight < live.weight
            assert block.selection.select("nso/browser/chrome/browser/browser.properties.po",
                                          None) == "nso"
            assert block.selection.select("templates/browser.properties.pot", None) is None
        assert "docs" in by_name["translate-mozilla-websites"].tags
        languages = by_name["translate-mozilla"].languages
        assert languages["roa-ES-val"] == "ca@valencia"
        assert languages["en-ARRR"] == ""

    def test_organized_app_languages(self):
        """organized-app's Jehovah's Witnesses codes: ch-CHS is Chinese
        Simplified, not Chamorro (#4001); pt-POR and pt-LSB are Brazilian
        Portuguese, pt-TPO European (#4004)."""
        block = {block.name: block for block in load_sources()}["crowdin-organized-app-locales"]
        assert block.selection.select("src/locales/ch-CHS/activities.json", None) == "ch-CHS"
        assert {code: map_language(code, block.languages)
                for code in ("ch-CHS", "pt-POR", "pt-LSB", "pt-TPO")} == {
            "ch-CHS": "zh_CN", "pt-POR": "pt_BR", "pt-LSB": "pt_BR", "pt-TPO": "pt"}

    def test_libreoffice_3_4(self):
        """LibreOffice 3.4's OpenOffice.org translations: a tag, files then
        under translations/, weighted like the legacy snapshots (#4033)."""
        blocks = {block.name: block for block in load_sources()}
        old, current = blocks["libreoffice-3.4"], blocks["libreoffice-26.2"]
        assert (old.fetcher.settings["ref"], old.weight, old.licence) == (
            "libreoffice-3.4.0.2", 0.8, "LGPL-3.0-only")
        assert old.fetcher.settings["sparse"] == ["translations/source/*/**/*.po"]
        assert (current.fetcher.settings["sparse"], current.weight, current.licence) == (
            ["source/*/**/*.po"], 1, "MPL-2.0")
        early_2014 = blocks["libreoffice-4.2"]
        assert (early_2014.fetcher.settings["ref"], early_2014.fetcher.settings["sparse"],
                early_2014.weight, early_2014.licence) == (
            "libreoffice-4.2.8.2", ["source/*/**/*.po"], 0.8, "MPL-2.0")

    def test_collabora_online(self):
        """Collabora Online's own components, from its Gerrit (#4037)."""
        blocks = {block.name: block for block in load_sources()
                  if block.name.startswith("collabora-online")}
        assert sorted(blocks) == ["collabora-online", "collabora-online-android-app",
                                  "collabora-online-android-lib", "collabora-online-ios",
                                  "collabora-online-qt"]
        assert {(b.fetcher.settings["url"], b.weight, b.licence) for b in blocks.values()} == {
            ("https://gerrit.collaboraoffice.com/online", 0.8, "MPL-2.0")}
        # Only the files Weblate reads, the Android and iOS English with them.
        assert "browser/po/ui-*.po" in blocks["collabora-online"].fetcher.settings["sparse"]
        assert "android/app/src/main/res/values/strings.xml" in \
            blocks["collabora-online-android-app"].fetcher.settings["sparse"]
        assert not any("demo" in pattern for b in blocks.values()
                       for pattern in b.fetcher.settings["sparse"])

    def test_tuxpaint_0_9_22(self):
        """Tux Paint 0.9.22's translations, frozen at its release tag (#4062)."""
        blocks = {block.name: block for block in load_sources()}
        old = blocks["tuxpaint-0.9.22"]
        assert (old.fetcher.settings["ref"], old.weight, old.licence, old.display_title,
                old.min_age_days) == (
            "tuxpaint-0_9_22-2014-08-23", 0.8, "GPL-2.0-or-later", "Tux Paint 0.9.22", 7)
        assert old.fetcher.settings["sparse"] == ["src/po/*.po"]

    def test_gcompris_gtk(self):
        """GCompris's GTK translations, frozen at 13.11's tag (#4065)."""
        block = {block.name: block for block in load_sources()}["gcompris-13.11"]
        assert (block.fetcher.settings["url"], block.fetcher.settings["ref"], block.weight,
                block.licence, block.fetcher.settings["sparse"], block.min_age_days) == (
            "https://gitlab.gnome.org/Archive/gcompris.git", "GCOMPRIS_13_11", 0.8,
            "GPL-3.0-or-later", ["po/*.po"], 7)

    def test_retroarch_languages(self):
        """RetroArch's store texts name Chinese chs and cht and Valencian val,
        a retired code and other languages' (#4030); its vn reads as Vietnamese
        already, a country's code."""
        blocks = {block.name: block for block in load_sources()}
        for name in ("crowdin-RetroArch-steam_us", "crowdin-RetroArch-googleplay_us"):
            assert {code: map_language(code, blocks[name].languages)
                    for code in ("chs", "cht", "val", "vn", "pt_br")} == {
                "chs": "zh_CN", "cht": "zh_TW", "val": "ca@valencia", "vn": "vi",
                "pt_br": "pt_BR"}

    def test_legacy_ranks_below_current(self):
        """Legacy OSS ranks just below current blocks: a tie goes to the
        current one, a weaker current match doesn't beat it (#4003)."""
        weights = {block.name: block.weight for block in load_sources() if block.weight != 1}
        assert weights["legacy-2019"] == 0.9

        def top(*results):
            return SourceOptions().choose([dict(r) for r in results], 5, weights)[0]["target"]
        legacy = {"target": "old", "quality": 100, "sources": ["legacy-2019"]}
        assert top(legacy, {"target": "new", "quality": 100, "sources": ["kde"]}) == "new"
        assert top(legacy, {"target": "near", "quality": 89, "sources": ["kde"]}) == "old"
        # Found in a current block too, a legacy translation takes its weight.
        both = dict(legacy, sources=["kde", "legacy-2019"])
        assert top({"target": "near", "quality": 95, "sources": ["gnome-51"]}, both) == "old"
        assert top({"target": "near", "quality": 95, "sources": ["gnome-51"]}, legacy) == "near"

    def test_shipped_sources(self):
        blocks = load_sources()
        assert len(blocks) == 5678
        # Discover's jobs, one per file, can each add a repository (#4198).
        from amagama.updater import generate
        assert generate.duplicates(blocks) == []
        ubuntu = {block.name: block for block in blocks if block.name.startswith("ubuntu-")}
        lucid, noble = ubuntu["ubuntu-10.04"], ubuntu["ubuntu-24.04"]
        # GNOME 2.14's and 2.22's too, set up as 10.04 is (#4064).
        for name, series in (("ubuntu-6.06", "dapper"), ("ubuntu-8.04", "hardy")):
            old = ubuntu[name]
            assert (old.fetcher.settings["series"], old.fetcher.settings["flavours"],
                    old.fetcher.settings["base_url"], old.weight, old.max_age_days) == (
                series, ["gnome"], "https://old-releases.ubuntu.com/ubuntu", 0.8, 0)
            assert old.selection.selects("xh/usr/share/locale-langpack/xh/LC_MESSAGES/gimp20.mo")
        # GNOME 2.30's translations, every domain, frozen (#4048).
        assert (lucid.fetcher.settings["series"], lucid.fetcher.settings["flavours"],
                lucid.fetcher.settings["base_url"], lucid.weight, lucid.max_age_days,
                lucid.licence) == ("lucid", ["gnome"], "https://old-releases.ubuntu.com/ubuntu",
                                   0.8, 0, noble.licence)
        assert lucid.selection.selects("xh/usr/share/locale-langpack/xh/LC_MESSAGES/gimp20.mo")
        assert not noble.selection.selects("af/usr/share/locale-langpack/af/LC_MESSAGES/gimp20.mo")
        assert (blocks[0].name, blocks[0].title, blocks[0].source) == \
            ("legacy-2019", "Legacy OSS", "snapshot")
        assert (blocks[1].name, blocks[1].display_title, blocks[1].source, blocks[1].weight) == \
            ("legacy-2012", "Legacy OSS 2012", "git", 0.8)
        assert [(block.name, block.source, block.weight, block.licence) for block in blocks[2:6]] == [
            ("translate-org-za-ooo-1.1.0", "tarballs", 0.8, "LGPL-2.1-only"),
            ("translate-org-za-kde-3.2.0", "tarballs", 0.8, "GPL-2.0-or-later"),
            ("translate-org-za-mozilla-1.7.3", "tarballs", 0.8,
             "MPL-1.1 OR GPL-2.0-or-later OR LGPL-2.1-or-later"),
            ("translate-org-za-firefox-1.0", "tarballs", 0.8,
             "MPL-1.1 OR GPL-2.0-or-later OR LGPL-2.1-or-later")]
        assert blocks[3].display_title == "KDE 3.2.0"
        assert [block.name for block in blocks[6:14]] == ["gnome-%d" % n for n in range(44, 52)]
        assert {block.title for block in blocks[6:14]} == {"GNOME"}
        assert blocks[13].display_title == "GNOME 51"
        assert blocks[0].display_title == "Legacy OSS"

    @pytest.mark.parametrize("text, error", [
        ('[[block]]\nsource = "git"', "block 1: no name"),
        (block("a/b", "translationproject"), "can't contain /"),
        (block("a.new", "translationproject"), "can't end with .new, .old, .failed"),
        (block("a.old", "translationproject"), "can't end with .new, .old, .failed"),
        (block("a.failed", "translationproject"), "can't end with .new, .old, .failed"),
        (block("a.mirror", "translationproject"), "can't end with .new, .old, .failed"),
        (block("a.skipped", "translationproject"), "can't end with .new, .old, .failed"),
        (block("a", "cvs"), "source must be one of"),
        (block("a", "translationproject") + block("a", "translationproject"),
         "block a: duplicate name"),
        (block("a", "damned-lies"), "block a: missing release"),
        (block("a", "translationproject", branch="x"), "unknown branch"),
        (block("a", "git", url="x"), "files must give each file's language with {lang}"),
        (block("a", "git", url="x", files=["po/*.po"]), "files must give each file's language"),
        (block("a", "git", url="x", files="po/{lang}.po"), "files must be a list of filemasks"),
        (block("a", "translationproject", files=["../{lang}.po"]), "bad filemask"),
        (block("a", "translationproject", files=["{lang}/{lang}.po"]), "{lang} at most once"),
        (block("a", "translationproject", exclude=["{lang}.po"]), "not in exclude"),
        (block("a", "translationproject", languages=["af"]), "languages must map codes"),
        (block("a", "translationproject", format="toml"), "format must be one of"),
        (block("a", "translationproject", checker="gtk"), "checker must be one of"),
        (block("a", "translationproject", checker=["gnome"]), "block a: checker must be one of"),
        (block("a", "translationproject", format="android"), "format android needs a template"),
        (block("a", "translationproject", format="po", template="en.po"),
         "template is for monolingual formats only"),
        (block("a", "translationproject", format="json", files=["{lang}.json"],
               template="{lang}.json"), "template must be a path, without {lang}"),
        (block("a", "translationproject", format="json", files=["*/{lang}.json"],
               template="en.json"), "template must have the same wildcards"),
        (block("a", "translationproject", format="json", template="en.json"),
         "template must have the same wildcards"),
        (block("a", "translationproject", exclude_ids="@*"), "exclude_ids must be a list"),
        (block("a", "translationproject", keep="*.grdp"), "keep must be a list of filemasks"),
        (block("a", "translationproject", keep=["{lang}.grdp"]), "not in exclude"),
        (block("a", "translationproject", columns=["source", "target"]),
         "columns and header_row are for format csv only"),
        (block("a", "translationproject", format="csv", columns=["source", "english"]),
         "columns must list"),
        (block("a", "translationproject", format="csv", columns=["source"]), "columns must list"),
        (block("a", "translationproject", format="csv", header_row=3),
         "header_row must be true, false or the first cell"),
        (block("a", "translationproject", format="csv", header_row=True), "header_row needs columns"),
        (block("a", "translationproject", format="po", xliff_states=["none"]),
         "xliff_states is for XLIFF files only"),
        (block("a", "translationproject", xliff_states=["done"]), "xliff_states must list"),
        (block("a", "translationproject", xliff_states=[]), "xliff_states must list"),
        (block("a", "translationproject", max_age_days=-1), "max_age_days must be a whole number"),
        (block("a", "translationproject", max_age_days=1.5), "max_age_days must be a whole number"),
        (block("a", "translationproject", segment="yes"), "segment must be true or false"),
        (block("a", "translationproject", weight=11), "weight must be a number from 0 to 10"),
        (block("a", "translationproject", weight=-0.5), "weight must be a number from 0 to 10"),
        (block("a", "translationproject", weight="1"), "weight must be a number from 0 to 10"),
        (block("a", "translationproject", weight=True), "weight must be a number from 0 to 10"),
        (block("a", "git", url="x", files=["{lang}.po"], sparse="*.po"),
         "sparse must be a list of patterns"),
        (block("a", "http", base_url="x", path="all.po"), "path must contain {lang}"),
        (block("a", "tarballs", url="x/all.tgz", names={"af": "af"}), "url must contain {name}"),
        (block("a", "tarballs", url="x/{name}.tgz", names={}), "names must map languages"),
        (block("a", "tarballs", url="x/{name}.tgz", names={"af": ""}), "names must map languages"),
        (block("a", "tarballs", url="x/{name}.tgz", names=["af", ""]), "names must map languages"),
        (block("a", "tarballs", url="x/{name}.tgz", names=[["af"]]), "names must map languages"),
        (block("a", "tarballs", url="x/{name}.tgz"), "missing names"),
        (block("a", "archive", files=["po/{lang}.po"]), "missing url"),
        (block("a", "http", base_url="x", path="{lang}.po", fallback="*.po"),
         "fallback must contain {lang}"),
        (block("a", "translationproject", licence="GPL2"), "not a current SPDX licence expression"),
        (block("a", "translationproject", licence="()"), "block a: not a current SPDX licence"),
        (block("a", "translationproject", licence=","), "block a: not a current SPDX licence"),
        (block("a", "translationproject", licence=" "), "block a: not a current SPDX licence"),
        (block("a", "translationproject", licence=42), "block a: not a current SPDX licence"),
        ('[[block]\n', "sources.toml"),
        ('[[block]]\nname = "a"\ntitle = " "\nsource = "translationproject"',
         "block a: no title"),
        ('[[block]]\nname = "a"\ntitle = "A"\nsource = "snapshot"',
         "block a: missing snapshot"),
        ('[[block]]\nname = "a"\ntitle = "A"\nversion = 51\nsource = "translationproject"',
         "block a: version must be a non-empty string"),
    ])
    def test_invalid(self, tmp_path, text, error):
        path = tmp_path / "sources.toml"
        path.write_text(text)
        with pytest.raises(ValueError, match=error):
            load_sources(str(path))

    def test_defaults(self, tmp_path):
        (tmp_path / "sources.toml").write_text(
            'include = ["w.toml"]\n[defaults]\nsource = "translationproject"\nmin_age_days = 60\n'
            '[[block]]\nname = "a"\ntitle = "A"\n'
            '[[block]]\nname = "b"\ntitle = "B"\nmin_age_days = 7\n')
        (tmp_path / "w.toml").write_text(block("c", "translationproject"))
        blocks = {b.name: b for b in load_sources(str(tmp_path / "sources.toml"))}
        assert {name: (b.source, b.min_age_days) for name, b in blocks.items()} == {
            "a": ("translationproject", 60), "b": ("translationproject", 7),
            # An included file's blocks don't take the including file's defaults.
            "c": ("translationproject", 0)}

    def test_weight(self, tmp_path):
        (tmp_path / "sources.toml").write_text(
            '[defaults]\nsource = "translationproject"\nweight = 0.5\n'
            '[[block]]\nname = "a"\ntitle = "A"\n'
            '[[block]]\nname = "b"\ntitle = "B"\nweight = 2\n')
        (tmp_path / "plain.toml").write_text(block("c", "translationproject"))
        blocks = load_sources(str(tmp_path / "sources.toml")) + load_sources(
            str(tmp_path / "plain.toml"))
        assert [(b.name, b.weight) for b in blocks] == [("a", 0.5), ("b", 2.0), ("c", 1.0)]

    @pytest.mark.parametrize("text", ['defaults = 1\n', '[defaults]\nname = "x"\n',
                                      '[defaults]\nversions = ["1"]\n'])
    def test_defaults_invalid(self, tmp_path, text):
        (tmp_path / "sources.toml").write_text(text)
        with pytest.raises(ValueError, match="defaults must be a table of block settings"):
            load_sources(str(tmp_path / "sources.toml"))

    def test_include(self, tmp_path):
        (tmp_path / "more").mkdir()
        (tmp_path / "sources.toml").write_text(
            'include = ["more/weblate.toml"]\n' + block("a", "translationproject"))
        (tmp_path / "more/weblate.toml").write_text(
            'include = ["deeper.toml"]\n' + block("b", "translationproject"))
        (tmp_path / "more/deeper.toml").write_text(block("c", "translationproject"))
        assert [b.name for b in load_sources(str(tmp_path / "sources.toml"))] == ["a", "b", "c"]

    @pytest.mark.parametrize("files, error", [
        ({"sources.toml": 'include = ["w.toml"]\n' + block("a", "translationproject"),
          "w.toml": block("a", "translationproject")}, "w.toml: block a: duplicate name"),
        ({"sources.toml": 'include = ["w.toml"]\n', "w.toml": 'include = ["sources.toml"]\n'},
         "sources.toml is included twice"),
        ({"sources.toml": 'include = "w.toml"\n'}, "include must be a list of files"),
        ({"sources.toml": 'include = ["missing.toml"]\n'}, "missing.toml"),
    ])
    def test_include_invalid(self, tmp_path, files, error):
        for name, text in files.items():
            (tmp_path / name).write_text(text)
        with pytest.raises((ValueError, OSError), match=error):
            load_sources(str(tmp_path / "sources.toml"))

    def test_licence_normalised(self, tmp_path):
        path = tmp_path / "sources.toml"
        path.write_text(block("a", "translationproject", licence="gpl-2.0-or-later"))
        assert load_sources(str(path))[0].licence == "GPL-2.0-or-later"

    def test_licence_inferred(self, tmp_path):
        path = tmp_path / "sources.toml"
        path.write_text(block("a", "translationproject", licence="MIT", licence_inferred=True)
                        + block("b", "translationproject", licence="MIT"))
        assert [b.licence_inferred for b in load_sources(str(path))] == [True, False]

    @pytest.mark.parametrize("settings, error", [
        ({"licence": "MIT", "licence_inferred": "yes"}, "licence_inferred must be true or false"),
        ({"licence_inferred": True}, "licence_inferred is for a block with a licence")])
    def test_licence_inferred_invalid(self, tmp_path, settings, error):
        path = tmp_path / "sources.toml"
        path.write_text(block("a", "translationproject", **settings))
        with pytest.raises(ValueError, match="block a: " + error):
            load_sources(str(path))

    def test_licence_inferred_not_stored(self, tmp_path):
        """Checking an inferred licence by hand changes nothing imported."""
        from amagama.updater.pipeline import block_settings
        settings = []
        for marked in (True, False):
            path = tmp_path / ("%s.toml" % marked)
            path.write_text(block("a", "translationproject", licence="MIT",
                                  **({"licence_inferred": True} if marked else {})))
            settings.append(block_settings(load_sources(str(path))[0]))
        assert settings[0] == settings[1]


class TestFetch(object):

    def test_damned_lies(self, run, site, tmp_path):
        root, url = site
        result = run(GNOME % url)
        assert result.exit_code == 0, result.output
        assert "gnome-51: 2 files, 2 languages." in result.output
        assert fetched(run.cache, "gnome-51") == [
            ("af/glib.glib-2-90.af.po", "af"), ("zu/glib.glib-2-90.zu.po", "zu")]
        # Kept compressed.
        assert not (run.cache / "gnome-51/af/glib.glib-2-90.af.po").exists()
        compressed.decompress(str(run.cache / "gnome-51/af/glib.glib-2-90.af.po.zst"),
                              str(tmp_path / "af.po"))
        assert (tmp_path / "af.po").read_text() == "msgid \"\"\nmsgstr \"\"\n"
        assert not (run.cache / "gnome-51/af/glib.glib-2-90.pot").exists()
        # Nothing translated: not downloaded (its tarball would be only templates).
        assert not (run.cache / "gnome-51/ach").exists()

    def test_damned_lies_languages_per_tarball(self, site):
        root, url = site
        (root / "api/v1/releases/gnome-51/stats").write_text(json.dumps({"statistics": [
            {"lang_locale": "af", "ui": {"translated": 5}, "doc": {"translated": 2}},
            {"lang_locale": "zu", "ui": {"translated": 5}, "doc": {"translated": 0}},
        ]}))
        help_block = DamnedLies({"release": "gnome-51", "tarballs": ["doc"], "base_url": url})
        ui_block = DamnedLies({"release": "gnome-51", "base_url": url})
        assert help_block.languages() == ["af"]
        assert ui_block.languages() == ["af", "zu"]

    @pytest.mark.parametrize("token", ["abc", None])
    def test_damned_lies_token(self, monkeypatch, site, tmp_path, token):
        """The DAMNED_LIES_TOKEN setting goes with the statistics request,
        kept from a redirect, and not with the tarballs (#4211)."""
        import flask
        root, url = site
        sent, urlopen = [], fetchers.urlopen

        def recording(request, timeout=fetchers.TIMEOUT):
            sent.append((request.full_url.replace(url, ""),
                         request.unredirected_hdrs.get("Authorization"),
                         request.headers.get("Authorization")))
            return urlopen(request, timeout)
        monkeypatch.setattr(fetchers, "urlopen", recording)
        app = flask.Flask(__name__)
        app.config["DAMNED_LIES_TOKEN"] = token
        with app.app_context():
            DamnedLies({"release": "gnome-51", "base_url": url}).fetch(str(tmp_path / "out"))
        assert sent == [("/api/v1/releases/gnome-51/stats", token and "Bearer abc", None),
                        ("/languages/af/gnome-51/ui.tar.gz", None, None),
                        ("/languages/zu/gnome-51/ui.tar.gz", None, None)]

    def test_damned_lies_no_app(self, site):
        """Outside an app, as in a test, the statistics go without a token."""
        root, url = site
        assert fetchers.setting("DAMNED_LIES_TOKEN") is None
        assert DamnedLies({"release": "gnome-51", "base_url": url}).languages() == ["af", "zu"]

    def compendia(self, root):
        for lang in ("de", "fr"):
            path = root / "compendia" / lang / ("compendium-%s-LATEST.po" % lang)
            path.parent.mkdir(parents=True)
            path.write_text("msgid \"\"\nmsgstr \"\"\n")
        # Only pre-compendia: the newest is used.
        for stamp in ("20261023", "20261024"):
            path = root / "compendia/wo" / ("pre-compendium-wo-stamp%s.po" % stamp)
            path.parent.mkdir(exist_ok=True)
            path.write_text("msgid \"\"\nmsgstr \"\"\n")
        # Listed, but with neither.
        (root / "compendia/xh").mkdir()
        return block("debian", "http", base_url=self.url + "/compendia/", max_age_days=0,
                     path="{lang}/compendium-{lang}-LATEST.po",
                     fallback="{lang}/pre-compendium-{lang}-stamp*.po", pause=0)

    def test_http_per_language(self, run, site):
        root, self.url = site
        result = run(self.compendia(root))
        assert result.exit_code == 0, result.output
        assert fetched(run.cache, "debian") == [
            ("de/compendium-de-LATEST.po", "de"), ("fr/compendium-fr-LATEST.po", "fr"),
            ("wo/pre-compendium-wo-stamp20261024.po", "wo")]
        assert not (run.cache / "debian/xh").exists()

    def test_http_per_language_change(self, run, site):
        root, self.url = site
        text = self.compendia(root)
        run(text)
        assert run(text, "--check").output == ""
        path = root / "compendia/fr/compendium-fr-LATEST.po"
        path.write_text("changed")
        mtime = os.stat(path).st_mtime + 10
        os.utime(path, (mtime, mtime))
        assert run(text, "--check").output == "debian\n"

    def test_tarballs_paced(self, run, site, pauses):
        root, url = site
        run(block("tp", "translationproject", base_url=url + "/backups/last/", pause=2,
                  max_age_days=0))
        assert pauses == [2, 2]

    def test_translationproject(self, run, site):
        root, url = site
        result = run(block("tp", "translationproject", base_url=url + "/backups/last/",
                           max_age_days=0))
        assert result.exit_code == 0, result.output
        assert fetched(run.cache, "tp") == [("af/bash-5.2.af.po", "af"), ("zu/bash-5.2.zu.po", "zu")]

    def test_tarballs(self, run, site):
        """A release's tarballs at fixed addresses: each language's name in the
        address may differ from its code, and files picks what to keep (#4032)."""
        root, url = site
        for name in ("ven", "zu"):
            write_tarball(str(root / ("old/kde-i18n-%s-3.2.0.tar.bz2" % name)), {
                "kde-i18n-%s/messages/kdelibs.po" % name: "msgid \"\"\nmsgstr \"\"\n",
                "kde-i18n-%s/Makefile.am" % name: "SUBDIRS = messages\n"})
        text = block("kde", "tarballs", url=url + "/old/kde-i18n-{name}-3.2.0.tar.bz2",
                     names={"ve": "ven", "zu": "zu"}, files=["**/*.po"], max_age_days=0,
                     pause=0)
        result = run(text)
        assert result.exit_code == 0, result.output
        assert fetched(run.cache, "kde") == [
            ("ve/kde-i18n-ven/messages/kdelibs.po", "ve"),
            ("zu/kde-i18n-zu/messages/kdelibs.po", "zu")]
        # Unchanged tarballs aren't fetched again.
        assert run(text, "--check").output == ""
        # Listed, the name is the code.
        result = run(block("zu", "tarballs", url=url + "/old/kde-i18n-{name}-3.2.0.tar.bz2",
                           names=["zu"], files=["**/*.po"], max_age_days=0, pause=0))
        assert result.exit_code == 0, result.output
        assert fetched(run.cache, "zu") == [("zu/kde-i18n-zu/messages/kdelibs.po", "zu")]

    def test_tarballs_rpm(self, run, site):
        """A language's package may be an RPM, such as old openSUSE's
        yast2-trans (#4072)."""
        root, url = site
        for lang in ("af", "zu"):
            write_rpm(str(root / ("oss/yast2-trans-%s-2.19.0.noarch.rpm" % lang)), {
                "./usr/share/YaST2/locale/%s/LC_MESSAGES/base.mo" % lang: "mo",
                "./usr/share/doc/packages/yast2-trans-%s/README" % lang: "doc"})
        result = run(block("yast", "tarballs", url=url + "/oss/yast2-trans-{name}-2.19.0.noarch.rpm",
                           names=["af", "zu"], files=["**/*.mo"], max_age_days=0, pause=0))
        assert result.exit_code == 0, result.output
        assert fetched(run.cache, "yast") == [
            ("af/usr/share/YaST2/locale/af/LC_MESSAGES/base.mo", "af"),
            ("zu/usr/share/YaST2/locale/zu/LC_MESSAGES/base.mo", "zu")]

    def test_old_yast(self):
        """openSUSE 11.4's YaST packages, every language's but US English,
        frozen and weighted like the other old releases (#4072)."""
        yast = {block.name: block for block in load_sources()}["yast-11.4"]
        assert yast.fetcher.languages() == sorted(
            "af ar ast bg bn bs ca cs cy da de el en_GB es et fa fi fr gl gu hi hr hu id it ja jv ka"
            " km kn ko ku lo lt mk mr nb nds nl pa pl pt pt_BR ro ru si sk sl sr sv sw ta tg th tr"
            " uk vi wa xh zh_CN zh_TW zu".split())
        assert yast.fetcher.urls("zu") == [
            "https://ftp5.gwdg.de/pub/opensuse/discontinued/distribution/11.4/repo/oss/suse/"
            "noarch/yast2-trans-zu-2.19.0-31.34.1.noarch.rpm"]
        assert (yast.weight, yast.max_age_days, yast.licence, yast.display_title) == (
            0.8, 0, "GPL-2.0-only", "YaST 11.4")

    def test_tico_19(self):
        """TICO-19's English pairs, a zipped TMX each, frozen (#4080)."""
        tico = {block.name: block for block in load_sources()}["tico-19"]
        # amaGama's code: TICO-19's, where they differ.
        theirs = {"es_419": "es-LA", "pt_BR": "pt-BR", "zh_CN": "zh"}
        languages = ("ar bn ckb din es_419 fa fr fuv ha hi id km kr ku lg ln mr ms my ne nus om prs"
                     " ps pt_BR ru rw so sw ta ti_ER ti_ET tl ur zh_CN zu").split()
        assert {lang: tico.fetcher.urls(lang) for lang in tico.fetcher.languages()} == {
            lang: ["https://tico-19.github.io/data/TM/all.en-%s.tmx.zip" % theirs.get(lang, lang)]
            for lang in languages}
        assert (tico.licence, tico.max_age_days, tico.weight) == ("CC0-1.0", 0, 1.0)

    def test_mozilla_history(self):
        """translate/mozilla-l10n at each year's end, 2012-2016, frozen at
        its commit (#4082), every language as the head block takes (#4084);
        disabled, as the head block's history holds them (#4124)."""
        blocks = {block.name: block for block in load_sources(disabled=True)}
        old = [blocks["translate-mozilla-%d" % year] for year in range(2012, 2017)]
        assert blocks["translate-mozilla"].fetcher.settings["history"] == "every-commit"
        assert all("history" in block.disabled for block in old)
        assert all(fetchers.COMMIT_SHA.match(block.fetcher.settings["ref"]) for block in old)
        assert {(block.fetcher.settings["url"], block.weight, block.licence) for block in old} == {
            (blocks["translate-mozilla"].fetcher.settings["url"], 0.8, "MPL-2.0")}
        head = blocks["translate-mozilla"]
        assert all(block.fetcher.settings["sparse"] == head.fetcher.settings["sparse"]
                   and block.languages == head.languages for block in old)

    def test_tarballs_zip(self, run, site):
        """A language's download may be a zip, its files under the language's
        directory as a tarball's are (#4092)."""
        import zipfile
        root, url = site
        (root / "TM").mkdir()
        for lang in ("af", "zu"):
            with zipfile.ZipFile(str(root / "TM" / ("all.en-%s.tmx.zip" % lang)), "w") as archive:
                archive.writestr("all.en-%s.tmx" % lang, "<tmx/>")
        tico = {block.name: block for block in load_sources()}["tico-19"]
        assert tico.selection.selects("zu/all.en-zu.tmx")
        result = run(block("tm", "tarballs", url=url + "/TM/all.{name}.tmx.zip",
                           names={"af": "en-af", "zu": "en-zu"}, files=["**/*.tmx"],
                           max_age_days=0, pause=0))
        assert result.exit_code == 0, result.output
        assert fetched(run.cache, "tm") == [("af/all.en-af.tmx", "af"), ("zu/all.en-zu.tmx", "zu")]

    def test_mozilla_websites_history(self):
        """translate/mozilla-lang at each year's end, 2012-2016, frozen at
        its commit, set up as the head block (#4094); disabled, as the head
        block's history holds them (#4124)."""
        blocks = {block.name: block for block in load_sources(disabled=True)}
        head = blocks["translate-mozilla-websites"]
        old = [blocks["translate-mozilla-websites-%d" % year] for year in range(2012, 2017)]
        assert head.fetcher.settings["history"] == "every-commit"
        assert all("history" in block.disabled for block in old)
        assert len({block.fetcher.settings["ref"] for block in old}) == 5
        assert all(fetchers.COMMIT_SHA.match(block.fetcher.settings["ref"])
                   and block.fetcher.settings["url"] == head.fetcher.settings["url"]
                   and (block.weight, block.licence, block.tags, block.checker)
                   == (head.weight, head.licence, head.tags, head.checker)
                   and block.fetcher.settings["sparse"] == head.fetcher.settings["sparse"]
                   and block.languages == head.languages for block in old)

    def test_old_kde(self):
        """KDE 4.12.5's tarballs and the final KDE 3 and 4 translations of the
        South African languages, frozen and weighted like legacy (#4034). KDE
        4's branch has no catalogs for them: disabled (#4041)."""
        blocks = {block.name: block for block in load_sources(disabled=True)}
        tarballs, kde3, kde4 = blocks["kde-4.12.5"], blocks["kde-3.5"], blocks["kde-4.14"]
        assert (tarballs.enabled, kde3.enabled, kde4.enabled) == (True, True, False)
        assert len(tarballs.fetcher.languages()) == 52
        assert tarballs.fetcher.urls("ca@valencia") == [
            "https://download.kde.org/Attic/4.12.5/src/kde-l10n/kde-l10n-ca@valencia-4.12.5.tar.xz"]
        assert kde3.fetcher.settings["only"] == ["af", "nso", "ss", "ven", "xh", "zu"]
        assert kde3.languages == {"ven": "ve"}
        assert kde4.fetcher.settings["only"] == ["af", "nso", "xh"]
        assert {(b.weight, b.max_age_days, b.licence, b.checker)
                for b in (tarballs, kde3, kde4, blocks["translate-org-za-kde-3.2.0"])} == {
            (0.8, 0, "GPL-2.0-or-later", "kde")}

    def test_archive(self, run, site):
        """One archive holding every language: files picks the translations
        and gives their language; the rest is left out (#4050)."""
        root, url = site
        write_tarball(str(root / "rel/pidgin-2.14.14.tar.bz2"), {
            "pidgin-2.14.14/po/af.po": "msgid \"\"\nmsgstr \"\"\n",
            "pidgin-2.14.14/po/zu.po": "msgid \"\"\nmsgstr \"\"\n",
            "pidgin-2.14.14/po/pidgin.pot": "msgid \"\"\nmsgstr \"\"\n",
            "pidgin-2.14.14/pidgin/gtkmain.c": "int main(void) {}\n"})
        text = block("pidgin", "archive", url=url + "/rel/pidgin-2.14.14.tar.bz2",
                     files=["*/po/{lang}.po"], max_age_days=0)
        result = run(text)
        assert result.exit_code == 0, result.output
        assert fetched(run.cache, "pidgin") == [
            ("pidgin-2.14.14/po/af.po", "af"), ("pidgin-2.14.14/po/zu.po", "zu")]
        assert not (run.cache / "pidgin/pidgin-2.14.14/pidgin/gtkmain.c").exists()
        # Unchanged, by its fingerprint, it isn't fetched again; changed, it is.
        assert run(text, "--check").output == ""
        path = root / "rel/pidgin-2.14.14.tar.bz2"
        write_tarball(str(path), {"pidgin-2.14.14/po/af.po": "msgid \"\"\nmsgstr \"\"\n"})
        mtime = os.stat(path).st_mtime + 10
        os.utime(path, (mtime, mtime))
        assert run(text, "--check").output == "pidgin\n"

    def test_languages_normalised(self, run, git_repo):
        repo, git = git_repo
        (repo / "po/pt-BR.po").write_text("pt")
        (repo / "po/sr-Latn.po").write_text("sr")
        git("add", ".")
        git("commit", "-q", "-m", "codes")
        result = run(block("x", "git", url=repo.as_uri(), files=["po/{lang}.po"],
                           languages={"zu": ""}))
        assert result.exit_code == 0, result.output
        assert fetched(run.cache, "x") == [
            ("po/af.po", "af"), ("po/pt-BR.po", "pt_BR"), ("po/sr-Latn.po", "sr@latin")]
        assert "not language codes" not in result.output

    def test_language_names(self, run, git_repo):
        """Folders named by language name are read through the block's
        languages table (#4225)."""
        repo, git = git_repo
        for folder in ("chinese", "portuguese_brazil", "klingon"):
            (repo / "translations" / folder).mkdir(parents=True)
            (repo / "translations" / folder / "app.po").write_text(folder)
        git("add", ".")
        git("commit", "-q", "-m", "names")
        result = run(block("x", "git", url=repo.as_uri(), files=["translations/{lang}/*.po"],
                           languages={"chinese": "zh_CN", "portuguese_brazil": "pt_BR"}))
        assert result.exit_code == 0, result.output
        assert fetched(run.cache, "x") == [("translations/chinese/app.po", "zh_CN"),
                                           ("translations/portuguese_brazil/app.po", "pt_BR")]

    def test_language_overrides(self, run, site):
        root, url = site
        result = run(block("tp", "translationproject", base_url=url + "/backups/last/",
                           languages={"af": "af_ZA", "zu": ""}))
        assert result.exit_code == 0, result.output
        assert fetched(run.cache, "tp") == [("af/bash-5.2.af.po", "af_ZA")]

    def test_unknown_language_codes(self, run, site):
        root, url = site
        write_tarball(str(root / "backups/last/x!.tgz"), {"x!/bash-5.2.x!.po": "x"})
        result = run(block("tp", "translationproject", base_url=url + "/backups/last/",
                           max_age_days=0))
        assert result.exit_code == 0, result.output
        assert "tp: not language codes, skipped: x! (not an ISO 639 code)" in result.output
        assert [lang for path, lang in fetched(run.cache, "tp")] == ["af", "zu"]

    def test_merged_languages(self, run, git_repo):
        repo, git = git_repo
        (repo / "po/de.po").write_text("de")
        (repo / "po/de-formal.po").write_text("de")
        (repo / "po/sr-Latn.po").write_text("sr")
        (repo / "po/sr@latin.po").write_text("sr")
        git("add", ".")
        git("commit", "-q", "-m", "variants")
        result = run(block("x", "git", url=repo.as_uri(), files=["po/{lang}.po"],
                           languages={"de-formal": "de"}))
        assert result.exit_code == 0, result.output
        # Accepted in languages: not reported; sr-Latn and sr@latin weren't.
        assert "x: codes merged: sr-Latn, sr@latin -> sr@latin" in result.output
        assert "-> de" not in result.output
        with open(run.cache / "x/fetched.json") as f:
            state = json.load(f)
        assert state["languages"]["de"] == ["de", "de-formal"]
        assert list(state["merged_languages"]) == ["sr@latin"]

    def test_git(self, run, git_repo):
        repo, git = git_repo
        (repo / "README").write_text("not a translation")
        git("add", ".")
        git("commit", "-q", "-m", "readme")
        result = run(block("x", "git", url=repo.as_uri(), files=["po/{lang}.po"]))
        assert result.exit_code == 0, result.output
        assert fetched(run.cache, "x") == [("po/af.po", "af"), ("po/zu.po", "zu")]
        assert not (run.cache / "x/.git").exists()

    def test_git_commit_ref(self, run, git_repo, tmp_path):
        """A ref that is a commit's full SHA: fetched as it is, through the
        shared repository and a throwaway clone; its own fingerprint, with
        no request (#4082)."""
        repo, git = git_repo
        first = subprocess.run(["git", "-C", str(repo), "rev-parse", "HEAD"],
                               capture_output=True, text=True, check=True).stdout.strip()
        (repo / "po/xh.po").write_text("xh")
        git("add", ".")
        git("commit", "-q", "-m", "xh")
        result = run(block("old", "git", url=repo.as_uri(), ref=first, files=["po/{lang}.po"]))
        assert result.exit_code == 0, result.output
        assert fetched(run.cache, "old") == [("po/af.po", "af"), ("po/zu.po", "zu")]
        fetcher = Git({"url": "https://git.invalid/x", "ref": first.upper()})
        assert fetcher.fingerprint() == first
        dest = tmp_path / "throwaway"
        files = Git({"url": repo.as_uri(), "ref": first, "sparse": ["po/af.po"]}).fetch(str(dest))
        assert files == [("po/af.po", None)] and not (dest / ".git").exists()

    def test_git_dot_directories(self, run, git_repo):
        """Translations under .github/ or docs/.vitepress/ are fetched."""
        repo, git = git_repo
        (repo / ".github/Listings").mkdir(parents=True)
        (repo / ".github/Listings/af.json").write_text("{}")
        (repo / "docs/.vitepress/strings").mkdir(parents=True)
        (repo / "docs/.vitepress/strings/zu.json").write_text("{}")
        git("add", ".")
        git("commit", "-q", "-m", "dot directories")
        expected = [(".github/Listings/af.json", "af"), ("docs/.vitepress/strings/zu.json", "zu")]
        result = run(block("x", "git", url=repo.as_uri(), files=[
            ".github/Listings/{lang}.json", "docs/.vitepress/strings/{lang}.json"]))
        assert result.exit_code == 0, result.output
        assert fetched(run.cache, "x") == expected
        result = run(block("y", "git", url=repo.as_uri(), files=["**/{lang}.json"], sparse=["**"]))
        assert result.exit_code == 0, result.output
        assert fetched(run.cache, "y") == expected

    def test_unchanged_files_not_compressed_again(self, run, git_repo, tmp_path, monkeypatch):
        repo, git = git_repo
        text = block("x", "git", url=repo.as_uri(), files=["po/{lang}.po"])
        assert run(text).exit_code == 0
        (repo / "po/af.po").write_text("af changed")
        git("commit", "-q", "-am", "af")
        done = []
        compress = compressed.compress
        monkeypatch.setattr(compressed, "compress", lambda path: done.append(path) or compress(path))
        assert run(text).exit_code == 0
        assert [os.path.relpath(path, run.cache / "x.new") for path in done] == ["po/af.po"]
        for lang, text in (("af", "af changed"), ("zu", "zu")):
            compressed.decompress(str(run.cache / "x/po" / (lang + ".po.zst")), str(tmp_path / lang))
            assert (tmp_path / lang).read_text() == text

    def test_git_symlinks(self, run, git_repo, tmp_path):
        """A link to a kept file is kept; one leading outside the clone isn't."""
        repo, git = git_repo
        (tmp_path / "secret").write_text("not for import")
        # Linked to a kept file, and to a file that isn't kept.
        os.symlink("af.po", repo / "po/af_ZA.po")
        (repo / "README").write_text("readme")
        os.symlink("../README", repo / "po/ab.po")
        # Leading outside the clone.
        os.symlink(str(tmp_path / "secret"), repo / "po/xh.po")
        os.symlink("../../secret", repo / "po/st.po")
        git("add", ".")
        git("commit", "-q", "-m", "links")
        # The whole tree, so the link targets are there.
        result = run(block("x", "git", url=repo.as_uri(), files=["po/{lang}.po"], sparse=["**"]))
        assert result.exit_code == 0, result.output
        assert [path for path, lang in fetched(run.cache, "x")] == [
            "po/ab.po", "po/af.po", "po/af_ZA.po", "po/zu.po"]
        assert "x: symlinks leading outside the block, skipped: po/st.po, po/xh.po" in result.output
        unpacked = tmp_path / "ab.po"
        compressed.decompress(str(run.cache / "x/po/ab.po.zst"), str(unpacked))
        assert unpacked.read_text() == "readme"
        assert not list((run.cache / "x").rglob("*.po"))

    def test_git_nongnu(self, run, git_repo):
        repo, git = git_repo
        (repo / "af").mkdir()
        (repo / "af/app.po").write_text("af")
        (repo / "README").write_text("not in a language directory")
        git("add", ".")
        git("commit", "-q", "-m", "nongnu")
        # po/af.po would match too, with "po" as its language.
        result = run(block("x", "git", url=repo.as_uri(), files=["{lang}/*.po"], exclude=["po/**"]))
        assert result.exit_code == 0, result.output
        assert fetched(run.cache, "x") == [("af/app.po", "af")]
        assert not (run.cache / "x/README").exists()

    def test_git_sparse(self, git_repo, tmp_path):
        repo, git = git_repo
        (repo / "res/values-af").mkdir(parents=True)
        (repo / "res/values-af/strings.xml").write_text("af")
        (repo / "res/values-af/icon.png").write_text("not text")
        git("add", ".")
        git("commit", "-q", "-m", "res")
        fetcher = Git({"url": repo.as_uri(), "sparse": ["res/values*/strings.xml"]})
        assert fetcher.fetch(str(tmp_path / "x")) == [("res/values-af/strings.xml", None)]

    def test_git_shared_repository(self, run, git_repo):
        repo, git = git_repo
        (repo / "help").mkdir()
        (repo / "help/af.po").write_text("af help")
        (repo / "big.bin").write_bytes(os.urandom(100000))
        git("add", ".")
        git("commit", "-q", "-m", "help")
        git("config", "uploadpack.allowfilter", "true")
        text = (block("ui", "git", url=repo.as_uri(), files=["po/{lang}.po"])
                + block("help", "git", url=repo.as_uri(), files=["help/{lang}.po"]))
        assert run(text).exit_code == 0
        assert fetched(run.cache, "ui") == [("po/af.po", "af"), ("po/zu.po", "zu")]
        assert fetched(run.cache, "help") == [("help/af.po", "af")]
        # One repository for both, without the files neither reads.
        shared = run.cache / ".repos/local"
        assert [path.name for path in shared.rglob("*.git")] == ["repo.git"]
        clone = next(shared.rglob("*.git"))
        missing = fetchers.run_tool("git", "-C", str(clone), "rev-list", "--objects",
                                    "--missing=print", "refs/fetched/HEAD", trusted=str(clone))
        assert len([line for line in missing.splitlines() if line.startswith("?")]) == 1
        assert not fetchers.run_tool("git", "-C", str(clone), "worktree", "list", "--porcelain",
                                     trusted=str(clone)).count("worktree") > 1
        # gc and maintenance don't run detached under the next fetch (#4143).
        config = fetchers.run_tool("git", "-C", str(clone), "config", "--list", "--local",
                                   trusted=str(clone))
        assert "gc.autodetach=false" in config and "maintenance.autodetach=false" in config
        # A refetch brings the change.
        (repo / "po/af.po").write_text("af changed")
        git("commit", "-q", "-am", "af")
        assert run(text, "--block", "ui").exit_code == 0
        compressed.decompress(str(run.cache / "ui/po/af.po.zst"), str(run.cache / "af"))
        assert (run.cache / "af").read_text() == "af changed"

    @pytest.mark.parametrize("global_setting", [False, True])
    def test_git_half_made_repository(self, run, git_repo, tmp_path, monkeypatch,
                                      global_setting):
        """A shared repository left after git init only is set up again,
        whatever the user's git config says."""
        repo, git = git_repo
        if global_setting:
            (tmp_path / "home").mkdir()
            (tmp_path / "home/.gitconfig").write_text(
                '[remote "origin"]\n\tpartialclonefilter = blob:none\n')
            monkeypatch.setenv("HOME", str(tmp_path / "home"))
            monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
        shared = Git({"url": repo.as_uri()}).repository(str(run.cache / ".repos"))
        os.makedirs(shared)
        fetchers.run_tool("git", "init", "--quiet", "--bare", shared, trusted=shared)
        text = block("ui", "git", url=repo.as_uri(), files=["po/{lang}.po"])
        result = run(text)
        assert result.exit_code == 0, result.output
        assert fetched(run.cache, "ui") == [("po/af.po", "af"), ("po/zu.po", "zu")]

    def test_git_sparse_from_files(self, git_repo, tmp_path):
        repo, git = git_repo
        (repo / "README").write_text("not a translation")
        git("add", ".")
        git("commit", "-q", "-m", "readme")
        sources = tmp_path / "sources.toml"
        sources.write_text(block("x", "git", url=repo.as_uri(), files=["po/{lang}.po"]))
        fetcher = load_sources(str(sources))[0].fetcher
        assert fetcher.settings["sparse"] == ["po/*.po"]
        assert fetcher.fetch(str(tmp_path / "x")) == [("po/af.po", None), ("po/zu.po", None)]

    def test_sparse_patterns(self):
        assert sparse_patterns(["a/{lang}.json", "b/**/{lang}.json"], "a/en.json",
                               ["b/**/*.grdp"]) == ["a/*.json", "a/en.json", "b/**/*.grdp",
                                                    "b/**/*.json"]

    def test_gitiles_fingerprint(self, monkeypatch):
        urls = []

        def http_text(url):
            urls.append(url)
            return ')]}\'\n{"commit": "eb3df117", "tree": "d58fe66d"}'
        monkeypatch.setattr(fetchers, "http_text", http_text)
        git = Git({"url": "https://chromium.googlesource.com/chromium/src", "ref": "main"})
        assert git.fingerprint() == "eb3df117"
        assert urls == ["https://chromium.googlesource.com/chromium/src/+/main?format=JSON"]

    def test_gitiles_fingerprint_bad_json(self, monkeypatch):
        monkeypatch.setattr(fetchers, "http_text", lambda url: "<html>")
        with pytest.raises(FetchError, match="format=JSON"):
            Git({"url": "https://chromium.googlesource.com/chromium/src"}).fingerprint()

    def test_template(self, run, git_repo):
        repo, git = git_repo
        (repo / "en.json").write_text('{"save": "Save"}')
        git("add", ".")
        git("commit", "-q", "-m", "en")
        result = run(block("x", "git", url=repo.as_uri(), files=["po/{lang}.po"],
                           format="json", template="en.json"))
        assert result.exit_code == 0, result.output
        assert before_peak(result.output) == "x: 2 files, 2 languages.\n"

    def test_git_ref(self, run, git_repo):
        repo, git = git_repo
        git("checkout", "-q", "-b", "stable")
        (repo / "po/nl.po").write_text("nl")
        git("add", ".")
        git("commit", "-q", "-m", "stable")
        git("checkout", "-q", "main")
        result = run(block("x", "git", url=repo.as_uri(), ref="stable", files=["po/{lang}.po"]))
        assert result.exit_code == 0, result.output
        assert ("po/nl.po", "nl") in fetched(run.cache, "x")

    def test_git_ref_fingerprint(self, git_repo):
        """Not the commit of another branch whose name ends in the ref."""
        repo, git = git_repo
        git("branch", "l10n/main")
        git("commit", "-q", "--allow-empty", "-m", "two")
        main = subprocess.run(["git", "-C", str(repo), "rev-parse", "main"], check=True,
                              capture_output=True, text=True).stdout.strip()
        assert Git({"url": repo.as_uri(), "ref": "main"}).fingerprint() == main

    def test_git_missing_path(self, run, git_repo):
        repo, git = git_repo
        result = run(block("x", "git", url=repo.as_uri(), files=["l10n/{lang}.po"]))
        assert result.exit_code == 1
        assert "x: failed: no file matches l10n/{lang}.po" in result.output
        assert not run.cache.joinpath("x").exists()

    def test_git_unreachable(self, run, tmp_path):
        result = run(block("x", "git", url=(tmp_path / "missing").as_uri(), files=["{lang}.po"]))
        assert result.exit_code == 1
        assert "x: failed: git ls-remote" in result.output

    def test_git_gc_failure(self, run, git_repo, monkeypatch, caplog):
        """The fetch is kept; the gc error is logged."""
        repo, git = git_repo
        real = Git._git

        def failing_gc(self, *args, clone=None):
            if "gc" in args:
                raise FetchError("git -C: gc failed")
            return real(self, *args, clone=clone)
        monkeypatch.setattr(Git, "_git", failing_gc)
        result = run(block("ui", "git", url=repo.as_uri(), files=["po/{lang}.po"]))
        assert result.exit_code == 0, result.output
        assert fetched(run.cache, "ui") == [("po/af.po", "af"), ("po/zu.po", "zu")]
        assert "gc failed" in caplog.text

    def test_corrupt_tarball(self, run, site):
        root, url = site
        (root / "languages/zu/gnome-51/ui.tar.gz").write_bytes(b"not a tarball")
        result = run(GNOME % url)
        assert result.exit_code == 1
        assert "gnome-51: failed:" in result.output
        # No partial fetch, just the failure on record.
        assert os.listdir(run.cache) == ["gnome-51.failed"]

    def test_snapshot(self, run):
        text = '[[block]]\ntitle = "Legacy OSS"\nname = "legacy-2019"\n' \
            'source = "snapshot"\nsnapshot = "legacy"'
        result = run(text)
        assert result.exit_code == 0, result.output
        assert "legacy-2019: 0 files, 0 languages." in result.output
        assert run(text, "--check").output == ""

    def test_select_from_tarballs(self, run, site):
        root, url = site
        result = run(block("tp", "translationproject", base_url=url + "/backups/last/",
                           files=["{lang}/*.po"], exclude=["zu/**"]))
        assert result.exit_code == 0, result.output
        assert fetched(run.cache, "tp") == [("af/bash-5.2.af.po", "af")]
        assert not (run.cache / "tp/zu").exists()

    def test_failure_keeps_previous(self, run, site):
        root, url = site
        run(GNOME % url)
        (root / "languages/zu/gnome-51/ui.tar.gz").unlink()
        write_stats(root, af=11, zu=5, ach=0)
        result = run(GNOME % url)
        assert result.exit_code == 1
        assert "gnome-51: failed:" in result.output
        assert "404" in result.output
        assert len(fetched(run.cache, "gnome-51")) == 2
        assert sorted(os.listdir(run.cache)) == ["gnome-51", "gnome-51.failed"]
        with open(run.cache / "gnome-51.failed") as f:
            assert json.load(f)["runs"] == 1
        # A fetch that works again clears it.
        write_tarball(str(root / "languages/zu/gnome-51/ui.tar.gz"),
                      {"glib.glib-2-90.zu.po": "msgid \"\"\nmsgstr \"\"\n"})
        assert run(GNOME % url).exit_code == 0
        assert sorted(os.listdir(run.cache)) == ["gnome-51"]

    def test_unchanged_not_fetched(self, run, site):
        root, url = site
        run(GNOME % url)
        result = run(GNOME % url)
        assert result.exit_code == 0, result.output
        assert before_peak(result.output) == "Unchanged since the last fetch: 1 blocks.\n"
        # Named, it's fetched anyway.
        assert "gnome-51: 2 files" in run(GNOME % url, "--block", "gnome-51").output

    def test_only_named_block(self, run, site):
        root, url = site
        text = GNOME % url + block("tp", "translationproject", base_url=url + "/backups/last/")
        result = run(text, "--block", "tp")
        assert result.exit_code == 0, result.output
        assert os.listdir(run.cache) == ["tp"]

    def test_unknown_block(self, run, site):
        root, url = site
        result = run(GNOME % url, "--block", "kde")
        assert result.exit_code == 2
        assert "No block named kde." in result.output

    def test_bad_sources_file(self, run):
        result = run(block("a", "cvs"))
        assert result.exit_code == 1
        assert "source must be one of" in result.output


class TestFirstFetches(object):

    def sources(self, url, *names):
        return "".join(block(name, "translationproject", base_url=url + "/backups/last/")
                       for name in names)

    def test_empty_cache_fills_over_runs(self, run, site, amagama_config):
        root, url = site
        amagama_config(UPDATER_FIRST_FETCHES=2)
        text = self.sources(url, "a", "b", "c")
        result = run(text)
        assert result.exit_code == 0, result.output
        assert "Blocks not fetched yet, left for later runs: 1." in result.output
        assert len(os.listdir(run.cache)) == 2
        result = run(text)
        assert "left for later" not in result.output
        assert sorted(os.listdir(run.cache)) == ["a", "b", "c"]

    def test_core_blocks_come_first(self, run, site, amagama_config):
        """First fetches go tier by tier: core, platform, discovered, then
        blocks with no tier."""
        root, url = site
        amagama_config(UPDATER_FIRST_FETCHES=1)
        text = "".join(block(name, "translationproject", base_url=url + "/backups/last/",
                             **({"tags": [tier]} if tier else {}))
                       for name, tier in (("untiered", None), ("found", "discovered"),
                                          ("weblate", "platform"), ("main", "core")))
        fetched = []
        for _ in range(4):
            assert run(text).exit_code == 0
            fetched.append(sorted(set(os.listdir(run.cache)) - set(fetched))[0])
        assert fetched == ["main", "weblate", "found", "untiered"]

    def test_failed_first_fetch_does_not_count(self, run, site, amagama_config, tmp_path):
        root, url = site
        amagama_config(UPDATER_FIRST_FETCHES=1)
        bad = block("x", "git", url=(tmp_path / "missing").as_uri(), files=["{lang}.po"])
        assert run(bad).exit_code == 1
        assert os.listdir(run.cache) == ["x.failed"]
        # x is retried but doesn't take the one first fetch.
        result = run(bad + self.sources(url, "a"))
        assert result.exit_code == 1
        assert "x: failed" in result.output
        assert sorted(os.listdir(run.cache)) == ["a", "x.failed"]

    def test_named_blocks_ignore_limit(self, run, site, amagama_config):
        root, url = site
        amagama_config(UPDATER_FIRST_FETCHES=1)
        result = run(self.sources(url, "a", "b"), "--block", "a", "--block", "b")
        assert result.exit_code == 0, result.output
        assert sorted(os.listdir(run.cache)) == ["a", "b"]

    def test_no_limit(self, run, site, amagama_config):
        root, url = site
        amagama_config(UPDATER_FIRST_FETCHES=None)
        assert run(self.sources(url, "a", "b")).exit_code == 0
        assert sorted(os.listdir(run.cache)) == ["a", "b"]


class TestCheck(object):

    def test_unfetched_block_changed(self, run, site):
        root, url = site
        result = run(GNOME % url, "--check")
        assert result.exit_code == 0, result.output
        assert result.output == "gnome-51\n"
        assert not run.cache.exists()

    def test_damned_lies_statistics_change(self, run, site):
        root, url = site
        run(GNOME % url)
        assert run(GNOME % url, "--check").output == ""
        write_stats(root, af=11, zu=5, ach=0)
        assert run(GNOME % url, "--check").output == "gnome-51\n"

    def test_tarball_change(self, run, site):
        root, url = site
        text = block("tp", "translationproject", base_url=url + "/backups/last/", max_age_days=0)
        run(text)
        assert run(text, "--check").output == ""
        tarball = root / "backups/last/af.tgz"
        write_tarball(str(tarball), {"af/bash-5.2.af.po": "changed"})
        mtime = os.stat(tarball).st_mtime + 10
        os.utime(tarball, (mtime, mtime))
        assert run(text, "--check").output == "tp\n"

    def test_git_change(self, run, git_repo):
        repo, git = git_repo
        text = block("x", "git", url=repo.as_uri(), files=["po/{lang}.po"])
        run(text)
        assert run(text, "--check").output == ""
        (repo / "po/af.po").write_text("af, changed")
        git("commit", "-q", "-am", "two")
        assert run(text, "--check").output == "x\n"

    def test_min_age_days(self, run, git_repo, monkeypatch):
        repo, git = git_repo
        text = block("x", "git", url=repo.as_uri(), files=["po/{lang}.po"], min_age_days=10)
        run(text)
        (repo / "po/af.po").write_text("af, changed")
        git("commit", "-q", "-am", "two")
        state_path = run.cache / "x/fetched.json"
        state = json.loads(state_path.read_text())

        def age(days, fetches):
            fetched = datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(days=days)
            state_path.write_text(json.dumps(dict(state, fetched=fetched.isoformat(),
                                                  fetches=fetches)))
        # Resting: not even checked.
        age(0, 2)
        with monkeypatch.context() as patch:
            patch.setattr(Git, "fingerprint", lambda self: pytest.fail("checked"))
            assert run(text, "--check").output == ""
        age(10, 2)
        assert run(text, "--check").output == "x\n"

    def test_languages_remapped(self, run, git_repo):
        """A languages mapping added for a code the block has is a change,
        even while it rests: only a fetch maps its files (#3896)."""
        repo, git = git_repo
        (repo / "po/pb.po").write_text("pb")
        git("add", ".")
        git("commit", "-q", "-m", "two")
        text = block("x", "git", url=repo.as_uri(), files=["po/{lang}.po"], min_age_days=10)
        run(text)
        mapped = block("x", "git", url=repo.as_uri(), files=["po/{lang}.po"], min_age_days=10,
                       languages={"pb": "pt_BR"})
        assert run(mapped, "--check").output == "x\n"
        run(mapped, "--block", "x")
        state = json.loads((run.cache / "x/fetched.json").read_text())
        assert state["languages"]["pt_BR"] == ["pb"]
        assert run(mapped, "--check").output == ""
        # Nor is a mapping for a code it hasn't; skipping one it has is.
        other = block("x", "git", url=repo.as_uri(), files=["po/{lang}.po"], min_age_days=10,
                      languages={"pb": "pt_BR", "xh": "zu"})
        assert run(other, "--check").output == ""
        skipped = block("x", "git", url=repo.as_uri(), files=["po/{lang}.po"], min_age_days=10,
                        languages={"pb": "pt_BR", "zu": ""})
        assert run(skipped, "--check").output == "x\n"
        # And taking a skipped one in again, once that's fetched.
        run(skipped, "--block", "x")
        assert run(skipped, "--check").output == ""
        again = block("x", "git", url=repo.as_uri(), files=["po/{lang}.po"], min_age_days=10,
                      languages={"pb": "pt_BR", "zu": "zu"})
        assert run(again, "--check").output == "x\n"

    def test_selection_changed(self, run, git_repo):
        """files or exclude changed since the last fetch is a change, even
        while the block rests: only a fetch applies it (#3995)."""
        repo, git = git_repo
        (repo / "extra").mkdir()
        (repo / "extra/xh.po").write_text("xh")
        git("add", ".")
        git("commit", "-q", "-m", "extra")
        text = block("x", "git", url=repo.as_uri(), files=["po/{lang}.po"], min_age_days=10)
        run(text)
        assert run(text, "--check").output == ""
        widened = block("x", "git", url=repo.as_uri(), min_age_days=10,
                        files=["po/{lang}.po", "extra/{lang}.po"])
        assert run(widened, "--check").output == "x\n"
        run(widened, "--block", "x")
        assert fetched(run.cache, "x") == [
            ("extra/xh.po", "xh"), ("po/af.po", "af"), ("po/zu.po", "zu")]
        assert run(widened, "--check").output == ""
        run(text, "--block", "x")
        excluded = block("x", "git", url=repo.as_uri(), files=["po/{lang}.po"], min_age_days=10,
                         exclude=["po/zu.po"])
        assert run(excluded, "--check").output == "x\n"
        run(excluded, "--block", "x")
        assert fetched(run.cache, "x") == [("po/af.po", "af")]
        assert run(excluded, "--check").output == ""
        # Taking it in again is a change too.
        assert run(text, "--check").output == "x\n"

    def test_template_given(self, run, git_repo):
        """A template given since the last fetch is a change, even while the
        block rests: only a fetch records each file's English (#3902)."""
        repo, git = git_repo
        (repo / "po/en.po").write_text("en")
        (repo / "po/en_US.po").write_text("en")
        git("add", ".")
        git("commit", "-q", "-m", "two")
        settings = {"url": repo.as_uri(), "files": ["po/{lang}.po"],
                    "exclude": ["po/en.po", "po/en_US.po"], "min_age_days": 10}
        run(block("x", "git", **settings))
        templated = block("x", "git", format="po-mono", template="po/en.po", **settings)
        assert run(templated, "--check").output == "x\n"
        run(templated, "--block", "x")
        state = json.loads((run.cache / "x/fetched.json").read_text())
        assert sorted(tuple(entry) for entry in state["files"]) == [
            ("po/af.po", "af", "po/en.po"), ("po/zu.po", "zu", "po/en.po")]
        assert run(templated, "--check").output == ""
        # Another template since is a change too, the repository as it was.
        moved = block("x", "git", format="po-mono", template="po/en_US.po", **settings)
        assert run(moved, "--check").output == "x\n"

    def test_first_rest_staggered(self):
        def rest(name, fetches):
            b = load_sources_text(block(name, "translationproject", min_age_days=60))[0]
            return b.rest({"fetches": fetches}).days
        firsts = {rest("w%d" % i, 1) for i in range(20)}
        # Spread over the period, the same each time for a block.
        assert len(firsts) > 10 and max(firsts) < 60 and rest("w1", 1) == rest("w1", 1)
        assert rest("w1", 2) == 60

    def test_no_fingerprint_always_changed(self):
        assert combine([("a", "etag"), ("b", None)]) is None
        assert combine([("a", "1"), ("b", "2")]) == combine([("b", "2"), ("a", "1")])


class TestVersions(object):

    def load(self, tmp_path, text):
        path = tmp_path / "sources.toml"
        path.write_text(text)
        return load_sources(str(path))

    def test_expand(self, tmp_path):
        blocks = self.load(tmp_path, '''
[[block]]
name = "lo-{version}"
title = "LibreOffice"
source = "git"
url = "https://example.org/translations"
ref = "release-{version}"
files = ["source/{lang}/{version}/*.po"]
languages = { xx = "x-{version}" }
max_age_days = 7
versions = ["26.2", { version = "26.8", ref = "libreoffice-26-8" }]
''')
        assert [(b.name, b.version, b.display_title) for b in blocks] == [
            ("lo-26.2", "26.2", "LibreOffice 26.2"), ("lo-26.8", "26.8", "LibreOffice 26.8")]
        assert [b.fetcher.settings["ref"] for b in blocks] == ["release-26.2", "libreoffice-26-8"]
        # {version} is filled inside lists and tables; {lang} is left for the filemask.
        assert blocks[0].selection.mask_texts == ["source/{lang}/26.2/*.po"]
        assert blocks[1].languages == {"xx": "x-26.8"}
        assert [b.max_age_days for b in blocks] == [7, 7]

    @pytest.mark.parametrize("versions, error", [
        ('"51"', "versions must be a list"),
        ("[]", "versions must be a list"),
        ("[51]", "each of versions must be a version, or a table with one"),
        ('[{ ref = "x" }]', "each of versions must be a version, or a table with one"),
        ('["51", "51"]', "block gnome-51: duplicate name"),
    ])
    def test_invalid(self, tmp_path, versions, error):
        text = ('[[block]]\nname = "gnome-{version}"\ntitle = "GNOME"\nsource = "damned-lies"\n'
                'release = "gnome-{version}"\nversions = %s\n' % versions)
        with pytest.raises(ValueError, match=error):
            self.load(tmp_path, text)

    def test_name_needs_version(self, tmp_path):
        with pytest.raises(ValueError, match="a name with versions must contain {version}"):
            self.load(tmp_path, '[[block]]\nname = "gnome"\ntitle = "GNOME"\n'
                                'source = "damned-lies"\nrelease = "gnome-{version}"\n'
                                'versions = ["51"]\n')

    def test_version_and_versions(self, tmp_path):
        with pytest.raises(ValueError, match="give version or versions, not both"):
            self.load(tmp_path, '[[block]]\nname = "gnome-{version}"\ntitle = "GNOME"\n'
                                'version = "50"\nsource = "damned-lies"\n'
                                'release = "gnome-{version}"\nversions = ["51"]\n')


def load_sources_text(text):
    import tempfile
    with tempfile.TemporaryDirectory() as tmp:
        path = os.path.join(tmp, "sources.toml")
        with open(path, "w") as f:
            f.write(text)
        return load_sources(path)


def test_git_trusts_its_clone(tmp_path):
    """git may run on a clone in a cache another user owns (a mounted volume)."""
    def trusted(**kwargs):
        # The machine's own config may trust directories too (CI runners do);
        # the updater's setting is the one git reports as from the command.
        scopes = fetchers.run_tool("git", "config", "--show-scope", "--get-all", "safe.directory",
                                   **kwargs)
        return [line.split()[1] for line in scopes.splitlines() if line.startswith("command")]
    clone = tmp_path / "block.new"
    assert trusted(trusted=str(clone)) == [os.path.realpath(clone)]
    repo = tmp_path / "repo.git"
    assert trusted(trusted=(str(repo), str(clone))) == [os.path.realpath(repo),
                                                        os.path.realpath(clone)]


class TestRotation(object):
    """A per-language source refreshes its languages over max_age_days."""

    LANGS = ("af", "st", "xh", "zu")

    def write(self, root, lang, text):
        write_tarball(str(root / "backups/last" / ("%s.tgz" % lang)),
                      {"%s/bash.%s.po" % (lang, lang): 'msgid "Save"\nmsgstr "%s"\n' % text})

    def cached(self, cache, lang, tmp_path):
        plain = tmp_path / ("%s.po" % lang)
        compressed.decompress(str(cache / "tp" / lang / ("bash.%s.po.zst" % lang)), str(plain))
        return plain.read_text().split('msgstr "')[1].rstrip('"\n')

    def age(self, cache, days, stagger=False):
        """Move the fetch dates back days; with stagger, af oldest and zu newest."""
        path = cache / "tp" / "fetched.json"
        state = json.loads(path.read_text())

        def back(date, extra=0):
            return (datetime.datetime.fromisoformat(date)
                    - datetime.timedelta(days=days + extra)).isoformat()
        dates = state["language_fetched"]
        state["language_fetched"] = {lang: back(dates[lang], 3 - n if stagger else 0)
                                     for n, lang in enumerate(sorted(dates))}
        state["fetched"] = back(state["fetched"])
        path.write_text(json.dumps(state))

    def fill(self, run, text):
        """The first fetch takes a day's share, then each day a language more."""
        for n in range(len(self.LANGS)):
            if n:
                self.age(run.cache, 1)
            assert run(text).exit_code == 0
            state = json.loads((run.cache / "tp/fetched.json").read_text())
            assert sorted(state["language_fetched"]) == list(self.LANGS[:n + 1])
            assert state["language_count"] == len(self.LANGS)

    def test_rotation(self, run, site, tmp_path):
        root, url = site
        for lang in self.LANGS:
            self.write(root, lang, "one")
        text = block("tp", "translationproject", base_url=url + "/backups/last/", max_age_days=4)
        self.fill(run, text)
        # Not due again until max_age_days / 4 has passed.
        assert run(text, "--check").output == ""
        for lang in self.LANGS:
            self.write(root, lang, "two")
        # 2 of 4 days: ceil(4 x 2 / 4) = 2 languages, those fetched longest ago.
        self.age(run.cache, 2)
        assert run(text, "--check").output == "tp\n"
        result = run(text)
        assert result.exit_code == 0, result.output
        assert [self.cached(run.cache, lang, tmp_path) for lang in self.LANGS] == [
            "two", "two", "one", "one"]
        state = json.loads((run.cache / "tp/fetched.json").read_text())
        assert len(state["files"]) == 4 and sorted(state["by_language"]) == list(self.LANGS)
        # The other two next time round.
        self.age(run.cache, 2)
        run(text)
        assert [self.cached(run.cache, lang, tmp_path) for lang in self.LANGS] == ["two"] * 4

    def test_languages_come_and_go(self, run, site, tmp_path):
        root, url = site
        for lang in self.LANGS:
            self.write(root, lang, "one")
        text = block("tp", "translationproject", base_url=url + "/backups/last/", max_age_days=4)
        self.fill(run, text)
        # A new language goes ahead of the oldest; a withdrawn one is dropped.
        self.write(root, "nso", "one")
        (root / "backups/last/zu.tgz").unlink()
        self.age(run.cache, 1)
        assert run(text).exit_code == 0
        state = json.loads((run.cache / "tp/fetched.json").read_text())
        assert sorted(state["language_fetched"]) == ["af", "nso", "st", "xh"]
        assert state["language_fetched"]["nso"] > state["language_fetched"]["st"]
        assert sorted(lang for path, lang in fetched(run.cache, "tp")) == ["af", "nso", "st", "xh"]
        assert not (run.cache / "tp/zu").exists()

    def test_carried_file_missing(self, run, site, tmp_path):
        """A language not due whose file is gone from the cache is fetched again."""
        root, url = site
        for lang in self.LANGS:
            self.write(root, lang, "one")
        text = block("tp", "translationproject", base_url=url + "/backups/last/", max_age_days=4)
        self.fill(run, text)
        (run.cache / "tp/zu/bash.zu.po.zst").unlink()
        self.age(run.cache, 1)
        result = run(text)
        assert result.exit_code == 0, result.output
        assert self.cached(run.cache, "zu", tmp_path) == "one"
        assert sorted(lang for path, lang in fetched(run.cache, "tp")) == list(self.LANGS)

    def test_remapped_fetches_every_language(self, run, site, tmp_path):
        """A rotating block whose languages are mapped otherwise fetches them
        all at once: a carried language would keep its old code, and the block
        stay changed (#3896). A skipped code is remembered while it isn't due."""
        root, url = site
        for lang in self.LANGS:
            self.write(root, lang, "one")
        text = block("tp", "translationproject", base_url=url + "/backups/last/", max_age_days=4)
        self.fill(run, text)
        mapped = block("tp", "translationproject", base_url=url + "/backups/last/",
                       max_age_days=4, languages={"st": "", "zu": "zu_ZA"})
        assert run(mapped, "--check").output == "tp\n"
        assert run(mapped).exit_code == 0
        state = json.loads((run.cache / "tp/fetched.json").read_text())
        assert sorted(state["languages"]) == ["af", "xh", "zu_ZA"]
        assert state["skipped_languages"] == ["st"]
        assert run(mapped, "--check").output == ""
        # A day on, a share is due; st is still known as skipped.
        self.age(run.cache, 1)
        assert run(mapped).exit_code == 0
        state = json.loads((run.cache / "tp/fetched.json").read_text())
        assert state["skipped_languages"] == ["st"]
        assert sorted(state["languages"]) == ["af", "xh", "zu_ZA"]

    def test_reselected_fetches_every_language(self, run, site, tmp_path):
        """A rotating block whose files or exclude changed fetches every
        language at once: a carried one would keep files it no longer selects
        until due (#3995). So does a fetch from before selections were
        recorded that holds a file not selected now."""
        root, url = site
        for lang in self.LANGS:
            write_tarball(str(root / "backups/last" / ("%s.tgz" % lang)),
                          {"%s/bash.%s.po" % (lang, lang): 'msgid "Save"\nmsgstr "one"\n',
                           "%s/CMakeLists.txt" % lang: "install()\n"})
        base = url + "/backups/last/"
        text = block("tp", "translationproject", base_url=base, max_age_days=4)
        self.fill(run, text)
        assert len(fetched(run.cache, "tp")) == 2 * len(self.LANGS)
        for lang in self.LANGS:
            write_tarball(str(root / "backups/last" / ("%s.tgz" % lang)),
                          {"%s/bash.%s.po" % (lang, lang): 'msgid "Save"\nmsgstr "two"\n',
                           "%s/CMakeLists.txt" % lang: "install()\n"})
        narrowed = block("tp", "translationproject", base_url=base, max_age_days=4,
                         exclude=["**/CMakeLists.txt"])
        assert run(narrowed, "--check").output == "tp\n"
        assert run(narrowed).exit_code == 0
        assert fetched(run.cache, "tp") == [
            ("%s/bash.%s.po" % (lang, lang), lang) for lang in self.LANGS]
        # Downloaded again, not carried.
        assert [self.cached(run.cache, lang, tmp_path) for lang in self.LANGS] == [
            "two"] * len(self.LANGS)
        assert run(narrowed, "--check").output == ""
        assert run(text, "--check").output == "tp\n"
        # Before selections were recorded: only a file not selected now counts.
        run(text)
        path = run.cache / "tp/fetched.json"
        state = json.loads(path.read_text())
        del state["selection"]
        path.write_text(json.dumps(state))
        assert run(text, "--check").output == ""
        assert run(narrowed, "--check").output == "tp\n"

    def test_rotating_after_whole_fetches(self, run, site, tmp_path):
        root, url = site
        for lang in self.LANGS:
            self.write(root, lang, "one")
        run(block("tp", "translationproject", base_url=url + "/backups/last/", max_age_days=0))
        # Without dates to rotate by, the first rotating fetch takes every language.
        path = run.cache / "tp/fetched.json"
        state = json.loads(path.read_text())
        state["fetched"] = (datetime.datetime.fromisoformat(state["fetched"])
                            - datetime.timedelta(days=1)).isoformat()
        path.write_text(json.dumps(state))
        run(block("tp", "translationproject", base_url=url + "/backups/last/", max_age_days=4))
        state = json.loads(path.read_text())
        assert sorted(state["language_fetched"]) == list(self.LANGS)

    def test_max_age_zero_fetches_whole(self, run, site, tmp_path):
        root, url = site
        for lang in self.LANGS:
            self.write(root, lang, "one")
        text = block("tp", "translationproject", base_url=url + "/backups/last/", max_age_days=0)
        run(text)
        state = json.loads((run.cache / "tp/fetched.json").read_text())
        assert "language_fetched" not in state

    def test_carry_copies_without_links(self, tmp_path, monkeypatch):
        """A carried file comes with its template, copied where links fail."""
        from amagama.updater import sources
        final, new = tmp_path / "x", tmp_path / "x.new"
        (final / "af").mkdir(parents=True)
        (final / "af/strings.xml.zst").write_text("af")
        (final / "en.xml").write_text("en")
        (new).mkdir()
        (new / "en.xml").write_text("fetched again")

        def no_links(source, target):
            raise OSError("links not supported")
        monkeypatch.setattr(os, "link", no_links)
        sources._carry(str(final), str(new), ["af/strings.xml", "af", "en.xml"], {})
        assert (new / "af/strings.xml.zst").read_text() == "af"
        assert (new / "en.xml").read_text() == "fetched again"


class TestUnexpectedErrors(object):
    """An error a fetcher doesn't expect fails its block; the run goes on."""

    def sources(self, url):
        return (block("bad", "translationproject", base_url=url + "/backups/bad/")
                + block("good", "translationproject", base_url=url + "/backups/last/"))

    def test_truncated_tarball(self, run, site):
        root, url = site
        (root / "backups/bad").mkdir()
        whole = (root / "backups/last/af.tgz").read_bytes()
        (root / "backups/bad/af.tgz").write_bytes(whole[:len(whole) // 2])
        result = run(self.sources(url))
        assert result.exit_code == 1
        assert "bad: failed: " in result.output
        assert fetched(run.cache, "good")
        assert sorted(os.listdir(run.cache)) == ["bad.failed", "good"]

    def test_error_from_fetcher(self, run, site, monkeypatch, caplog):
        root, url = site
        languages = fetchers.TranslationProject.languages

        def failing(self):
            if "/bad/" in self.base_url:
                raise KeyError("code")
            return languages(self)
        monkeypatch.setattr(fetchers.TranslationProject, "languages", failing)
        result = run(self.sources(url))
        assert result.exit_code == 1
        assert "bad: failed: KeyError: 'code'" in result.output
        assert fetched(run.cache, "good")
        assert "bad: unexpected error" in caplog.text
        assert "Traceback" in caplog.text


def test_directory_link_outside_dropped(tmp_path):
    """A directory link leading outside, which a template could be read
    through, is dropped; one inside is kept."""
    root, outside = tmp_path / "block", tmp_path / "outside"
    (root / "res").mkdir(parents=True)
    outside.mkdir()
    (outside / "en.properties").write_text("a=Secret\n")
    os.symlink(str(outside), root / "eng")
    os.symlink("res", root / "same")
    assert sources._resolve_links(str(root)) == ["eng"]
    assert not os.path.lexists(root / "eng")
    assert os.path.islink(root / "same")


def test_carry_through_link_outside(tmp_path):
    """A last fetch's template reached through a link leading outside isn't
    carried into the new fetch."""
    final, new, outside = tmp_path / "x", tmp_path / "x.new", tmp_path / "outside"
    for directory in (final / "res", new, outside):
        directory.mkdir(parents=True)
    (final / ("res/af.properties" + compressed.SUFFIX)).write_bytes(b"")
    (outside / "en.properties").write_text("a=Secret\n")
    os.symlink(str(outside), final / "eng")
    entry = ["res/af.properties", "af", "eng/en.properties"]
    assert sources._carry(str(final), str(new), entry, {}) is False
    assert not os.path.exists(new / "eng")


def test_carry_with_template_fetched_again(tmp_path):
    """A file is still carried when this fetch brought its template, though
    the last fetch's copy was reached through a link leading outside."""
    final, new, outside = tmp_path / "x", tmp_path / "x.new", tmp_path / "outside"
    for directory in (final / "res", new / "eng", outside):
        directory.mkdir(parents=True)
    (final / ("res/af.properties" + compressed.SUFFIX)).write_bytes(b"af")
    (outside / "en.properties").write_text("a=Secret\n")
    os.symlink(str(outside), final / "eng")
    (new / "eng/en.properties").write_text("a=File\n")
    entry = ["res/af.properties", "af", "eng/en.properties"]
    assert sources._carry(str(final), str(new), entry, {}) is True
    assert (new / ("res/af.properties" + compressed.SUFFIX)).read_bytes() == b"af"
    assert (new / "eng/en.properties").read_text() == "a=File\n"


@pytest.mark.parametrize("repair", [
    "ę=ê", {"af": "ę=ê"}, {"af": {}}, {"af": {"": "ê"}}, {"af": {"ę": 1}}, ["af"]])
def test_repair_setting_refused(repair):
    with pytest.raises(ValueError, match="repair must map languages"):
        sources.Block("b", "B", "git", url="https://git.example/b", files=["po/{lang}.po"],
                      repair=repair)


def test_repaired():
    """A block's repair replaces text in its language's targets, every plural
    form's, and nothing else (#4181)."""
    block = sources.Block("b", "B", "git", url="https://git.example/b", files=["po/{lang}.po"],
                          repair={"af": {"ę": "ê", "ď": "ï"}})
    assert block.repair == {"af": {"ę": "ê", "ď": "ï"}}
    from translate.storage import po
    store = po.pofile(('msgid ""\nmsgstr ""\n"Content-Type: text/plain; charset=UTF-8\\n"\n\n'
                       'msgid "File"\nmsgstr "Lęer"\n\n'
                       'msgid "%d file"\nmsgid_plural "%d files"\nmsgstr[0] "%d lęer"\n'
                       'msgstr[1] "%d lęers"\n\n'
                       'msgid "Naive"\nmsgstr "Naďef"\n\nmsgid "Empty"\nmsgstr ""\n').encode("utf-8"))
    pipeline.repaired(store, block.repair["af"])
    units = {unit.source: unit for unit in store.units if not unit.isheader()}
    assert str(units["File"].target) == "Lêer"
    assert list(units["%d file"].target.strings) == ["%d lêer", "%d lêers"]
    assert str(units["Naive"].target) == "Naïef"
    assert not units["Empty"].target


def test_punes_leaves_out_qt_copies():
    """puNES keeps copies of Qt's own translations beside its own; only its
    own are read (#4179)."""
    punes = {block.name: block for block in load_sources()}["crowdin-puNES"]
    folder = "src/gui/designer/translations/"
    own = ["ar_AR", "de_DE", "es_ES", "fr_FR", "hu_HU", "it_IT", "pl_PL", "pt_BR", "ru_RU",
           "tr_TR", "zh_CN"]
    qt = ["qt_ar", "qt_de", "qt_pt_BR", "qt_zh_CN"]
    selected = [name for name in own + qt + ["en_EN"]
                if punes.selection.selects(folder + name + ".ts")]
    assert selected == own
