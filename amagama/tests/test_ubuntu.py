#
# Copyright (C) amaGama contributors.
#
# This file is part of amaGama. It is distributed under the GPL3 or
# later license. See the LICENSE file for a copy of the license and
# the AUTHORS.md file for copyright and authorship information.


import bz2
import hashlib
import io
import lzma
import os
import tarfile
import urllib.parse

import pytest

from amagama.updater import compressed, fetchers
from amagama.updater.fetchers import FetchError, UbuntuLanguagePacks, deb_data
from amagama.updater.sources import Block


def deb(files, compression="xz"):
    """A .deb (an ar archive) whose data.tar.<compression> holds files."""
    tar_bytes = io.BytesIO()
    with tarfile.open(fileobj=tar_bytes, mode="w") as tar:
        for name, data in files.items():
            info = tarfile.TarInfo("./" + name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    data = tar_bytes.getvalue()
    if compression == "xz":
        data = lzma.compress(data)
    else:
        data = compressed._frame(data, 3)
    members = [("debian-binary", b"2.0\n"), ("control.tar.xz", lzma.compress(b"")),
               ("data.tar." + compression, data)]
    archive = b"!<arch>\n"
    for name, content in members:
        archive += ("%-16s%-12s%-6s%-6s%-8s%-10d`\n" % (name, 0, 0, 0, 100644, len(content))).encode()
        archive += content + (b"\n" if len(content) % 2 else b"")
    return archive


MO = "usr/share/locale-langpack/%s/LC_MESSAGES/%s.mo"


@pytest.fixture
def archive(tmp_path):
    """An Ubuntu archive with a series and its -updates pocket."""
    root = tmp_path / "ubuntu"

    def publish(suite, packs):
        index = []
        for package, content in packs.items():
            path = root / "pool" / suite / (package + ".deb")
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(content)
            index.append("Package: %s\nArchitecture: all\nFilename: pool/%s/%s.deb\n"
                         "SHA512: %s\nDescription: a pack\n multi-line" % (
                             package, suite, package, hashlib.sha512(content).hexdigest()))
        directory = root / "dists" / suite / "main" / "binary-amd64"
        directory.mkdir(parents=True)
        (directory / "Packages.xz").write_bytes(lzma.compress("\n\n".join(index).encode()))

    publish("noble", {
        "language-pack-af-base": deb({MO % ("af", "apport"): b"old", "usr/share/doc/x": b"doc"}),
        "language-pack-pt-base": deb({MO % ("pt", "apport"): b"pt", MO % ("pt_BR", "apport"): b"br"},
                                     "zst"),
        "language-pack-gnome-af-base": deb({MO % ("af", "gnome-shell"): b"gnome"}),
        "language-support-af": deb({}),
    })
    # The pocket's newer pack replaces the series'.
    publish("noble-updates", {"language-pack-af-base": deb({MO % ("af", "apport"): b"new"})})
    return root.as_uri()


def fetcher(archive, **settings):
    return UbuntuLanguagePacks(dict({"series": "noble", "base_url": archive, "pause": 0}, **settings))


def test_languages(archive):
    assert fetcher(archive).languages() == ["af", "pt"]


def test_fetch(archive, tmp_path):
    dest = tmp_path / "dest"
    found = fetcher(archive).fetch(str(dest))
    # Only the translations, under the pack's language.
    assert sorted(found) == [("af/" + MO % ("af", "apport"), "af"),
                             ("pt/" + MO % ("pt", "apport"), "pt"),
                             ("pt/" + MO % ("pt_BR", "apport"), "pt")]
    assert (dest / "af" / (MO % ("af", "apport"))).read_bytes() == b"new"
    assert (dest / "pt" / (MO % ("pt_BR", "apport"))).read_bytes() == b"br"


def test_fetch_progress(archive, tmp_path, monkeypatch, capsys):
    """A release's packs say how far they have got (#4133)."""
    from amagama.updater import progress
    monkeypatch.setattr(progress, "INTERVAL", 0)
    found = fetcher(archive)
    found.label = "ubuntu-26.04"
    found.fetch(str(tmp_path / "dest"))
    assert "ubuntu-26.04: 1 of " in capsys.readouterr().out


def test_fetch_some_languages(archive, tmp_path):
    assert fetcher(archive).fetch(str(tmp_path), ["pt"]) == [
        ("pt/" + MO % ("pt", "apport"), "pt"), ("pt/" + MO % ("pt_BR", "apport"), "pt")]


def test_fingerprint(archive, tmp_path):
    first = fetcher(archive).fingerprint()
    assert first == fetcher(archive).fingerprint()
    pool = tmp_path / "ubuntu" / "pool" / "noble-updates" / "language-pack-af-base.deb"
    pool.write_bytes(deb({MO % ("af", "apport"): b"newer"}))
    # The index still gives the old SHA512: the download doesn't match it.
    with pytest.raises(FetchError, match="SHA512 doesn't match the index"):
        fetcher(archive).fetch(str(tmp_path / "dest"), ["af"])


def test_updates_pocket_missing(archive, monkeypatch):
    download = fetchers.download

    def missing_updates(url, path):
        if "-updates/" in url:
            raise FetchError("%s: HTTP Error 404: Not Found" % url, 404)
        return download(url, path)

    monkeypatch.setattr(fetchers, "download", missing_updates)
    assert fetcher(archive).languages() == ["af", "pt"]


def test_series_missing(archive):
    with pytest.raises(FetchError):
        fetcher(archive, series="nonesuch").languages()


def test_deb_data_errors(tmp_path):
    path = tmp_path / "x.deb"
    path.write_bytes(b"not an archive")
    with pytest.raises(FetchError, match="not a .deb"):
        deb_data(str(path))
    path.write_bytes(b"!<arch>\n")
    with pytest.raises(FetchError, match="no data.tar"):
        deb_data(str(path))


def test_block(archive, tmp_path):
    block = Block("ubuntu", "Ubuntu", "ubuntu-langpacks", series="noble", base_url=archive, pause=0,
                  files=["*/usr/share/locale-langpack/{lang}/LC_MESSAGES/apport.mo"])
    assert block.rotates
    found = block.fetcher.fetch(str(tmp_path))
    # The language is the locale in the path, not the pack's.
    assert sorted(block.selection.select(path, lang) for path, lang in found) == ["af", "pt", "pt_BR"]


def test_index_unreadable(archive, tmp_path):
    (tmp_path / "ubuntu/dists/noble/main/binary-amd64/Packages.xz").write_bytes(b"not xz")
    with pytest.raises(FetchError, match="Packages.xz"):
        fetcher(archive).languages()


def test_data_unreadable(archive, tmp_path):
    broken = b"!<arch>\n" + b"%-16s%-12s%-6s%-6s%-8s%-10d`\n" % (
        b"data.tar.xz", b"0", b"0", b"0", b"100644", 6) + b"not xz"
    pool = tmp_path / "ubuntu/pool/noble/language-pack-pt-base.deb"
    pool.write_bytes(broken)
    index = tmp_path / "ubuntu/dists/noble/main/binary-amd64/Packages.xz"
    index.write_bytes(lzma.compress(
        ("Package: language-pack-pt-base\nFilename: pool/noble/language-pack-pt-base.deb\n"
         "SHA512: %s\n" % hashlib.sha512(broken).hexdigest()).encode()))
    with pytest.raises(FetchError, match="language-pack-pt-base.deb"):
        fetcher(archive).fetch(str(tmp_path / "dest"), ["pt"])


@pytest.fixture
def old_archive(tmp_path):
    """A series from before xz and SHA512 indexes (10.04): Packages.bz2 and
    SHA256, packs as data.tar.bz2, and GNOME packs."""
    root = tmp_path / "old"
    packs = {
        "language-pack-xh-base": {MO % ("xh", "apport"): b"base"},
        "language-pack-gnome-xh-base": {MO % ("xh", "gedit"): b"gnome"},
        "language-pack-kde-xh-base": {MO % ("xh", "kdelibs"): b"kde"},
    }
    index = []
    for package, files in packs.items():
        tar_bytes = io.BytesIO()
        with tarfile.open(fileobj=tar_bytes, mode="w:bz2") as tar:
            for name, data in files.items():
                info = tarfile.TarInfo("./" + name)
                info.size = len(data)
                tar.addfile(info, io.BytesIO(data))
        content = b"!<arch>\n"
        for name, data in (("debian-binary", b"2.0\n"), ("data.tar.bz2", tar_bytes.getvalue())):
            content += ("%-16s%-12s%-6s%-6s%-8s%-10d`\n" % (
                name, 0, 0, 0, 100644, len(data))).encode() + data + (b"\n" if len(data) % 2 else b"")
        path = root / "pool" / (package + ".deb")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
        index.append("Package: %s\nFilename: pool/%s.deb\nSHA256: %s" % (
            package, package, hashlib.sha256(content).hexdigest()))
    # A description in Latin-1, as old series' indexes have (#4064).
    index.append("Package: language-pack-nb-base\nDescription: Bokm\xe5l")
    directory = root / "dists" / "lucid" / "main" / "binary-amd64"
    directory.mkdir(parents=True)
    (directory / "Packages.bz2").write_bytes(bz2.compress("\n\n".join(index).encode("latin-1")))
    return root.as_uri()


@pytest.fixture
def as_http(monkeypatch):
    """A missing file:// path answers as an HTTP archive's does: 404."""
    download = fetchers.download

    def http_download(url, path):
        if url.startswith("file://") and not os.path.exists(urllib.parse.urlparse(url).path):
            raise FetchError("%s: HTTP Error 404: Not Found" % url, 404)
        return download(url, path)
    monkeypatch.setattr(fetchers, "download", http_download)


def test_old_series_with_gnome(old_archive, tmp_path, as_http):
    """10.04: a bz2 index (no xz), no -updates index, SHA256, and the GNOME
    pack beside the general one, not the KDE pack unless asked for (#4048)."""
    fetcher = UbuntuLanguagePacks({"series": "lucid", "base_url": old_archive, "pause": 0,
                                   "flavours": ["gnome"]})
    assert fetcher.languages() == ["xh"]
    files = fetcher.fetch(str(tmp_path / "dest"))
    assert sorted(path for path, _ in files) == [
        "xh/" + MO % ("xh", "apport"), "xh/" + MO % ("xh", "gedit")]
    # Without flavours, only the general pack.
    plain = UbuntuLanguagePacks({"series": "lucid", "base_url": old_archive, "pause": 0})
    assert [path for path, _ in plain.fetch(str(tmp_path / "plain"))] == ["xh/" + MO % ("xh", "apport")]
    assert plain.fingerprint() != fetcher.fingerprint()


def test_old_series_hash_checked(old_archive, tmp_path, as_http):
    fetcher = UbuntuLanguagePacks({"series": "lucid", "base_url": old_archive, "pause": 0})
    pack = tmp_path / "old/pool/language-pack-xh-base.deb"
    pack.write_bytes(pack.read_bytes() + b"x")
    with pytest.raises(FetchError, match="SHA256 doesn't match"):
        fetcher.fetch(str(tmp_path / "dest"))


@pytest.mark.parametrize("flavours", ["gnome", ["xfce"], [1]])
def test_flavours_checked(flavours):
    with pytest.raises(ValueError, match="flavours must be a list"):
        UbuntuLanguagePacks({"series": "lucid", "flavours": flavours})


def test_no_index_at_all(old_archive, tmp_path, as_http):
    (tmp_path / "old/dists/lucid/main/binary-amd64/Packages.bz2").unlink()
    with pytest.raises(FetchError, match="no Packages.xz, .bz2 or .gz"):
        UbuntuLanguagePacks({"series": "lucid", "base_url": old_archive}).languages()
