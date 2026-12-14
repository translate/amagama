#
# Copyright (C) amaGama contributors.
#
# This file is part of amaGama. It is distributed under the GPL3 or
# later license. See the LICENSE file for a copy of the license and
# the AUTHORS.md file for copyright and authorship information.


import subprocess

import pytest

from amagama.licences import Inferred, or_later
from amagama.updater import crowdin, generate, repositories
from amagama.updater.fetchers import FetchError
from amagama.updater.generate import Names, clone, identity

PO = {"files": ["po/{lang}.po"], "sparse": ["po/*.po"]}
ANDROID = {"files": ["res/values-{lang}/s.xml"], "format": "android", "template": "res/values/s.xml"}


def generated(resolved, urls=None, **kwargs):
    """repositories.blocks() with resolved as {url: resolve's result}."""
    read = []

    def resolve(url):
        read.append(url)
        return resolved.get(url)
    names = Names(kwargs.pop("taken", ()), kwargs.pop("previous", None))
    found, skipped = repositories.blocks(urls or list(resolved), "t", resolve, "things",
                                         names=names, pause=0, **kwargs)
    return found, skipped, read


def test_blocks():
    found, skipped, _ = generated({"https://git.example/org/app": (
        [dict(PO, suffix=None), dict(ANDROID, suffix="android")], {("things", "unread"): 2})})
    assert found == [
        {"name": "t-app", "title": "app", "source": "git", "url": "https://git.example/org/app",
         "files": ["po/{lang}.po"], "sparse": ["po/*.po"]},
        {"name": "t-app-android", "title": "app", "source": "git",
         "url": "https://git.example/org/app", "files": ["res/values-{lang}/s.xml"],
         "format": "android", "template": "res/values/s.xml"}]
    assert skipped == {("things", "unread"): 2}


def test_blocks_skipped():
    found, skipped, read = generated(
        {"https://git.example/b": None,
         "https://git.example/c": ([dict(PO, files=["../{lang}.po"], suffix=None)], {})},
        urls=["https://git.example/a.git", "https://git.example/b", "https://git.example/c"],
        covered=["https://git.example/a"])
    assert found == []
    assert read == ["https://git.example/b", "https://git.example/c"]
    assert skipped == {("repositories", "imported by another block"): 1,
                       ("repositories", "not found"): 1,
                       ("things", "not a valid block: bad filemask '../{lang}.po'"): 1}


def test_blocks_licences_and_mirrors():
    url = "https://gitlab.example/GNOME/app"
    found, _, read = generated({"https://github.com/GNOME/app": ([dict(PO, suffix=None)], {})},
                               urls=[url], licences={"gitlab.example/gnome/app": "GPL-2.0-or-later"},
                               mirrors={url: "https://github.com/GNOME/app"})
    # The mirror is read; the block is the repository's.
    assert read == ["https://github.com/GNOME/app"]
    assert [(b["url"], b["licence"]) for b in found] == [(url, "GPL-2.0-or-later")]


def test_blocks_inferred_licence():
    """A licence inferred from a licence file marks its blocks (#4053)."""
    urls = ["https://git.example/org/app", "https://git.example/org/tool"]
    found, _, _ = generated({url: ([dict(PO, suffix=None)], {}) for url in urls}, urls=urls,
                            licences={"git.example/org/app": Inferred("GPL-3.0-only"),
                                      "git.example/org/tool": "GPL-3.0-only"})
    assert [(b["name"], b["licence"], b.get("licence_inferred")) for b in found] == [
        ("t-app", "GPL-3.0-only", True), ("t-tool", "GPL-3.0-only", None)]
    for block in found:
        generate.check_block(block)


def test_blocks_inferred_licence_or_later(tmp_path):
    url = project(tmp_path, "app", {"po/af.po": "", "README": "GPLv3+"})
    [block] = cloned_blocks([url], {repositories.normal_url(url): Inferred("GPL-3.0-only")})
    # The project's own files are read as for one GitHub detected.
    assert (block["licence"], block["licence_inferred"]) == ("GPL-3.0-or-later", True)


def test_blocks_names():
    resolved = {"https://git.example/org/app": ([dict(PO, suffix=None)], {}),
                "https://git.example/other/app": ([dict(PO, suffix=None), dict(PO, suffix=None)], {})}
    found, _, _ = generated(resolved, taken={"t-other-app"})
    # A taken name gets the owner's too, then a number.
    assert [b["name"] for b in found] == ["t-app", "t-other-app-2", "t-other-app-3"]


def test_blocks_names_kept():
    url = "https://git.example/org/app"
    previous = {identity(url, None, None, False, None): "t-mine",
                identity(url, None, "res/values/s.xml", False, None): "t-taken"}
    found, _, _ = generated({url: ([dict(PO, suffix=None), dict(ANDROID, suffix="android")], {})},
                            previous=previous, taken={"t-taken"})
    assert [b["name"] for b in found] == ["t-mine", "t-app-android"]


def test_blocks_names_kept_only_unique():
    url = "https://git.example/org/app"
    previous = {identity(url, None, None, False, None): "t-mine"}
    found, _, _ = generated({url: ([dict(PO, suffix=None), dict(PO, files=["l10n/{lang}.po"],
                                                                 suffix="l10n")], {})},
                            previous=previous)
    # Two blocks read the same as far as identity() tells: neither keeps it.
    assert [b["name"] for b in found] == ["t-app", "t-app-l10n"]


def project(tmp_path, name, files):
    """A git repository of files, as a URL."""
    path = tmp_path / name
    for file, text in files.items():
        (path / file).parent.mkdir(parents=True, exist_ok=True)
        if isinstance(text, bytes):
            (path / file).write_bytes(text)
        else:
            (path / file).write_text(text, encoding="utf-8")

    def git(*args):
        subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.org",
                        "-C", str(path)] + list(args), check=True, capture_output=True)
    git("init", "-q", "-b", "main")
    git("add", ".")
    git("commit", "-q", "-m", "one")
    return path.as_uri()


def cloned_blocks(urls, licences, **kwargs):
    """repositories.blocks() with a resolver that clones, as discovery's do."""
    def resolve(url):
        with clone(url, None) as cloned:
            return cloned and ([dict(PO, suffix=None)], {})
    return repositories.blocks(urls, "t", resolve, "things", pause=0, licences=licences,
                               **kwargs)[0]


def test_blocks_licence_or_later(tmp_path):
    later = project(tmp_path, "later", {"po/af.po": "", "meson.build":
                                        "project('later', license: 'GPL-3.0-or-later')\n"})
    only = project(tmp_path, "only", {"po/af.po": "", "README.md": "Licensed under GPLv3."})
    mit = project(tmp_path, "mit", {"po/af.po": "", "package.json": '{"license": "GPL-3.0+"}'})
    licences = {repositories.normal_url(later): "GPL-3.0-only",
                repositories.normal_url(only): "GPL-3.0-only",
                repositories.normal_url(mit): "MIT"}
    found = cloned_blocks([later, only, mit], licences)
    # GitHub detects GPL-3.0, which is -only; the project's meson.build says
    # or later (#3937).
    assert [block["licence"] for block in found] == ["GPL-3.0-or-later", "GPL-3.0-only", "MIT"]


def test_blocks_licence_or_later_keeps_name(tmp_path):
    url = project(tmp_path, "app", {"po/af.po": "", "README": "GPLv3+"})
    # The block was written under GitHub's -only before.
    previous = {identity(url, None, None, False, "GPL-3.0-only"): "t-mine"}
    found = cloned_blocks([url], {repositories.normal_url(url): "GPL-3.0-only"},
                          names=Names((), previous))
    assert [(block["name"], block["licence"]) for block in found] == [
        ("t-mine", "GPL-3.0-or-later")]


def test_blocks_licence_back_to_only_keeps_name(tmp_path):
    url = project(tmp_path, "app", {"po/af.po": "", "README": "Licensed under the GPL."})
    # Written as -or-later before; the project no longer says so.
    previous = {identity(url, None, None, False, "GPL-3.0-or-later"): "t-mine"}
    found = cloned_blocks([url], {repositories.normal_url(url): "GPL-3.0-only"},
                          names=Names((), previous))
    assert [(block["name"], block["licence"]) for block in found] == [("t-mine", "GPL-3.0-only")]


def test_blocks_licence_declaration_not_text(tmp_path):
    url = project(tmp_path, "app", {"po/af.po": "", "README": b"\xff\xfe GPL-3.0-only \xff",
                                    "meson.build": "license: 'GPL-3.0-or-later'"})
    found = cloned_blocks([url], {repositories.normal_url(url): "GPL-3.0-only"})
    # The README is left out (read, its -only would win); meson.build is read.
    assert [block["licence"] for block in found] == ["GPL-3.0-or-later"]


def test_blocks_licence_declaration_unread(tmp_path, monkeypatch):
    url = project(tmp_path, "app", {"po/af.po": "", "README": "GPLv3+"})
    run_tool = generate.run_tool

    def failing(tool, *args, **kwargs):
        if "show" in args:
            raise FetchError("git show: timed out", transient=True)
        return run_tool(tool, *args, **kwargs)
    monkeypatch.setattr(generate, "run_tool", failing)
    with repositories.unread_repositories() as unread:
        found = cloned_blocks([url], {repositories.normal_url(url): "GPL-3.0-only"})
    # Not read for now: its blocks are kept as they were, not written -only.
    assert found == []
    assert unread == {repositories.normal_url(url)}


@pytest.mark.parametrize("licence, texts, expected", [
    ("GPL-3.0-only", ["project('a', license: 'GPL-3.0-or-later')"], "GPL-3.0-or-later"),
    ("GPL-3.0-only", ["License: GPL-3.0+"], "GPL-3.0-or-later"),
    ("GPL-3.0-only", ["License :: OSI Approved :: GNU General Public License v3 or later "
                      "(GPLv3+)"], "GPL-3.0-or-later"),
    ("GPL-2.0-only", ["either version 2 of the License, or (at your option) any later "
                      "version."], "GPL-2.0-or-later"),
    ("LGPL-2.1-only", ["GNU Lesser General Public License ... version 2.1 of the License, "
                       "or (at your option) any later version"], "LGPL-2.1-or-later"),
    ("LGPL-2.1-only", ['"license": "LGPL-2.1-or-later"'], "LGPL-2.1-or-later"),
    ("AGPL-3.0-only", ["AGPLv3+"], "AGPL-3.0-or-later"),
    ("GPL-3.0-only", ["GPL v3 or later"], "GPL-3.0-or-later"),
    ("GPL-3.0-only", ["GPLv3 or any later"], "GPL-3.0-or-later"),
    ("GPL-3.0-only", ["GNU GPL version 3 or later"], "GPL-3.0-or-later"),
    # Each notice is of the licence named before it.
    ("GPL-3.0-only", ["The app: GNU General Public License, either version 3 of the License, "
                      "or (at your option) any later version.\n\nThe library: GNU Lesser "
                      "General Public License, version 3 of the License, or (at your option) "
                      "any later version."], "GPL-3.0-or-later"),
    ("LGPL-3.0-only", ["GNU General Public License, either version 3 of the License, or (at "
                       "your option) any later version."], "LGPL-3.0-only"),
    # The notice in a source file's comment, wrapped.
    ("GPL-3.0-only", [" * the Free Software Foundation, either version 3 of the License, or\n"
                      " * (at your option) any later version.\n * GNU General Public License"],
     "GPL-3.0-or-later"),
    ("GPL-3.0-only", ["# either version 3 of the License, or\n# (at your option) any later "
                      "version."], "GPL-3.0-or-later"),
    ("LGPL-2.1-only", ["LGPL 2.1 or later"], "LGPL-2.1-or-later"),
    # A version or later, with no licence named, says nothing.
    ("GPL-3.0-only", ["Requires Python version 3 or later."], "GPL-3.0-only"),
    # Part of a longer word isn't a declaration.
    ("GPL-3.0-only", ["GPLv3+x"], "GPL-3.0-only"),
    # One declaration saying -only wins.
    ("GPL-3.0-only", ['"license": "GPL-3.0-only"', "GPLv3+"], "GPL-3.0-only"),
    # Another licence's or later, or another version's, isn't this one's.
    ("GPL-3.0-only", ["LGPLv3+"], "GPL-3.0-only"),
    ("GPL-3.0-only", ["GPL-2.0-or-later"], "GPL-3.0-only"),
    ("AGPL-3.0-only", ["GPL-3.0-or-later"], "AGPL-3.0-only"),
    ("GPL-3.0-only", ["GNU Lesser General Public License, either version 3 of the License, "
                      "or (at your option) any later version"], "GPL-3.0-only"),
    ("GPL-3.0-only", [], "GPL-3.0-only"),
    ("MIT", ["GPLv3+"], "MIT"),
    (None, ["GPLv3+"], None),
])
def test_or_later(licence, texts, expected):
    assert or_later(licence, texts) == expected


def test_slug():
    assert repositories.slug("--My App (beta)/x--") == "My-App-beta-x"


def test_configs_left_out():
    assert repositories.configs(["crowdin.yml", "a/crowdin.yml", "vendor/x/crowdin.yml",
                                 "tests/fixtures/crowdin.yml", "src/__tests__/crowdin.yml"],
                                crowdin.CONFIG) == ["crowdin.yml", "a/crowdin.yml"]


def test_join():
    assert repositories.join("web", "./po/{lang}.po") == "web/po/{lang}.po"
    assert repositories.join("", "/po//x.po") == "po/x.po"
    assert repositories.join("a", "..") == ""
    assert repositories.join("a", "../../x") is None


def test_format_of():
    assert repositories.format_of("res/values-de/strings.xml") == "android"
    assert repositories.format_of("x/strings.xml") is None
    assert repositories.format_of("a/b.FTL") == "fluent"


def test_blocks_mirror_covered():
    """A repository whose mirror another block imports is left out."""
    url = "https://codeberg.org/o/app"
    found, skipped, read = generated({"https://github.com/o/app": ([dict(PO, suffix=None)], {})},
                                     urls=[url], mirrors={url: "https://github.com/o/app"},
                                     covered=["https://github.com/O/app.git"])
    assert found == [] and read == []
    assert skipped == {("repositories", "imported by another block"): 1}
