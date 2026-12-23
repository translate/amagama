#
# Copyright (C) amaGama contributors.
#
# This file is part of amaGama. It is distributed under the GPL3 or
# later license. See the LICENSE file for a copy of the license and
# the AUTHORS.md file for copyright and authorship information.


import os
import subprocess

import pytest
from click.testing import CliRunner

from amagama.cli import manage
from amagama.commands import generator_of
from amagama.tests.test_updater import block
from amagama.updater import discovery, fetchers, generate, repositories, transifex
from amagama.updater.fetchers import FetchError
from amagama.updater.sources import load_sources

CONFIG = """\
[main]
host = https://app.transifex.com
lang_map = nb: no, pt_BR: pt-br

[o:org:p:app:r:ui]
file_filter = po/<lang>.po
source_file = po/app.pot
source_lang = en
type = PO

[app.docs]
file_filter = .\\docs\\<lang>\\<lang>.po
source_file = docs/en/en.po
source_lang = en_US
type = po

[o:org:p:app:r:android]
file_filter = res/values-<lang>/strings.xml
source_file = res/values/strings.xml
source_lang = en
type = ANDROID
lang_map = de_CH: de-rCH, zh_Hans: zh
"""

TREE = ["po/af.po", "po/no.po", "po/app.pot", "docs/en/en.po", "docs/af/af.po",
        "res/values/strings.xml", "res/values-af/strings.xml", ".tx/config"]


def test_resources():
    found, skipped = transifex.resources(CONFIG, "sub")
    assert skipped == {}
    assert found == [
        {"resource": "ui", "mask": "sub/po/{lang}.po", "format": "po", "template": None,
         "source": "sub/po/app.pot", "languages": {"no": "nb"}},
        # A second <lang> is the same code; ./ and backslashes are paths.
        {"resource": "docs", "mask": "sub/docs/{lang}/*.po", "format": "po", "template": None,
         "source": "sub/docs/en/en.po", "languages": {"no": "nb"}},
        # The section's lang_map adds to [main]'s.
        {"resource": "android", "mask": "sub/res/values-{lang}/strings.xml", "format": "aresource",
         "template": "sub/res/values/strings.xml", "source": None,
         "languages": {"no": "nb", "zh": "zh_CN"}}]


@pytest.mark.parametrize("section, reason", [
    ("file_filter = po/af.po\nsource_lang = en\ntype = PO", "file_filter without <lang>"),
    ("file_filter = po/<lang>.po\nsource_lang = de\ntype = PO", "source not English"),
    ("file_filter = po/<lang>.po\ntype = PO", "source_lang not given"),
    ("file_filter = po/<lang>.po\nsource_file = po/de.po\ntype = PO", "source_lang not given"),
    ("file_filter = po/<lang>.po\nsource_file = po/endings.po\ntype = PO", "source_lang not given"),
    ("file_filter = <lang>.stringsdict\nsource_lang = en\ntype = STRINGSDICT",
     "type STRINGSDICT"),
    ("file_filter = <lang>.po\nsource_lang = en", "type not given"),
    ("file_filter = <lang>.json\nsource_lang = en\ntype = KEYVALUEJSON",
     "monolingual without a source_file"),
])
def test_resources_skipped(section, reason):
    assert transifex.resources("[p.r]\n" + section) == ([], {reason: 1})


def test_resources_strings():
    found, _ = transifex.resources("[p.r]\nfile_filter = App/<lang>.lproj/Localizable.strings\n"
                                   "source_file = App/en.lproj/Localizable.strings\n"
                                   "source_lang = en\ntype = STRINGS\n")
    assert [(r["mask"], r["format"], r["template"]) for r in found] == [
        ("App/{lang}.lproj/Localizable.strings", "strings", "App/en.lproj/Localizable.strings")]


def test_resources_main_settings():
    found, _ = transifex.resources("[main]\ntype = QT\nsource_lang = en\n"
                                   "[p.r]\nfile_filter = t/app_<lang>.ts\n")
    assert [(r["mask"], r["format"]) for r in found] == [("t/app_{lang}.ts", "ts")]


@pytest.mark.parametrize("source_file", [
    "share/translations/keepassxc_en.ts", "translations/en/app.ts", "App/en.lproj/app.ts",
    "t/app_en_GB.ts", "t/app-en-US.ts", "App\\en.lproj\\app.ts"])
def test_resources_english_by_source_file(source_file):
    """Without source_lang, an English code in source_file tells (#4052)."""
    found, skipped = transifex.resources("[p.r]\nfile_filter = t/app_<lang>.ts\n"
                                         "source_file = %s\ntype = QT\n" % source_file)
    assert skipped == {} and [r["format"] for r in found] == ["ts"]


def test_resources_type_ts():
    """Transifex's TS type is Qt Linguist, as QT is (#4052)."""
    found, skipped = transifex.resources("[p.r]\nfile_filter = res/translations/mixxx_<lang>.ts\n"
                                         "source_lang = en\ntype = TS\n")
    assert skipped == {} and [(r["mask"], r["format"]) for r in found] == [
        ("res/translations/mixxx_{lang}.ts", "ts")]


def test_resources_android_type_compose():
    """Transifex has no Compose type: an ANDROID one on Compose's resources
    is Compose's (#4074)."""
    found, skipped = transifex.resources(
        "[p.compose]\nfile_filter = shared/composeResources/values-<lang>/strings.xml\n"
        "source_file = shared/composeResources/values/strings.xml\nsource_lang = en\n"
        "type = ANDROID\n"
        "[p.android]\nfile_filter = app/res/values-<lang>/strings.xml\n"
        "source_file = app/res/values/strings.xml\nsource_lang = en\ntype = ANDROID\n")
    assert skipped == {} and [(r["mask"], r["format"]) for r in found] == [
        ("shared/composeResources/values-{lang}/strings.xml", "cmp-resource"),
        ("app/res/values-{lang}/strings.xml", "aresource")]


def test_resources_unreadable():
    assert transifex.resources("file_filter = <lang>.po") == ([], {"unreadable .tx/config": 1})


def generated(repositories, **kwargs):
    trees = {"https://github.com/org/app": (TREE, {".tx/config": CONFIG})}
    trees.update(kwargs.pop("trees", {}))
    names = generate.Names(kwargs.pop("taken", ()), kwargs.pop("previous", None))
    return transifex.blocks(repositories, "tx", names=names, pause=0, read=trees.get, **kwargs)


def test_blocks():
    found, skipped = generated(["https://github.com/org/app"])
    assert found == [
        {"name": "tx-app", "title": "app", "source": "git", "url": "https://github.com/org/app",
         "files": ["docs/{lang}/*.po", "po/{lang}.po"], "exclude": ["docs/en/en.po"],
         "sparse": ["docs/*/*.po", "po/*.po"], "languages": {"no": "nb"}},
        {"name": "tx-app-android", "title": "app", "source": "git",
         "url": "https://github.com/org/app", "files": ["res/values-{lang}/strings.xml"],
         "sparse": ["res/values-*/strings.xml", "res/values/strings.xml"], "format": "android",
         "template": "res/values/strings.xml", "languages": {"no": "nb", "zh": "zh_CN"}}]
    assert skipped == {}


def test_blocks_round_trip(tmp_path):
    found, _ = generated(["https://github.com/org/app"])
    path = tmp_path / "t.toml"
    path.write_text(generate.toml(found, "Generated"), encoding="utf-8")
    assert [b.name for b in load_sources(str(path))] == ["tx-app", "tx-app-android"]


def test_blocks_subdirectory():
    tree = ["client/.tx/config", "client/po/af.po"]
    config = "[p.r]\nfile_filter = po/<lang>.po\nsource_lang = en\ntype = PO\n"
    found, _ = generated(["https://gitlab.example/org/tool.git"],
                         trees={"https://gitlab.example/org/tool.git":
                                (tree, {"client/.tx/config": config})})
    assert [(b["name"], b["files"]) for b in found] == [("tx-tool", ["client/po/{lang}.po"])]


def test_blocks_xliff_states(tmp_path):
    """tx pull leaves a translated XLIFF target without a state."""
    tree = ["l10n/en.xlf", "l10n/af.xlf", ".tx/config"]
    config = "[p.r]\nfile_filter = l10n/<lang>.xlf\nsource_file = l10n/en.xlf\n" \
        "source_lang = en\ntype = XLIFF\n"
    found, _ = generated(["https://github.com/org/shop"],
                         trees={"https://github.com/org/shop": (tree, {".tx/config": config})})
    assert [(b["format"], b["xliff_states"]) for b in found] == [
        ("xliff", ["none", "translated", "final", "signed-off"])]
    path = tmp_path / "t.toml"
    path.write_text(generate.toml(found, "Generated"), encoding="utf-8")
    [loaded] = load_sources(str(path))
    assert loaded.reader_options["xliff_states"] == ["none", "translated", "final", "signed-off"]


def test_blocks_skipped():
    tree = ["po/af.po"]
    nothing = "[p.r]\nfile_filter = l10n/<lang>.po\nsource_lang = en\ntype = PO\n"
    no_template = ("[p.r]\nfile_filter = res/values-<lang>/s.xml\nsource_file = res/values/s.xml\n"
                   "source_lang = en\ntype = ANDROID\n")
    found, skipped = generated(
        ["https://github.com/org/app", "https://git.example/gone", "https://git.example/plain",
         "https://git.example/empty", "https://git.example/old", "https://git.example/broken"],
        covered=["https://github.com/org/app.git"],
        trees={"https://git.example/plain": (tree, {}),
               "https://git.example/empty": (tree, {".tx/config": nothing}),
               "https://git.example/old": (["res/values-af/s.xml"], {".tx/config": no_template}),
               "https://git.example/broken": (tree, {".tx/config": None})})
    assert found == []
    assert skipped == {("repositories", "imported by another block"): 1,
                       ("repositories", "not found"): 1, ("repositories", "no .tx/config"): 1,
                       ("resources", "file_filter matches nothing"): 2,
                       ("resources", "unreadable .tx/config"): 1}


def test_blocks_resources_skipped():
    config = ("[p.ui]\nfile_filter = po/<lang>.po\nsource_lang = de\ntype = PO\n"
              "[p.up]\nfile_filter = ../po/<lang>.po\nsource_lang = en\ntype = PO\n"
              "[p.res]\nfile_filter = res/*/values-<lang>/s.xml\nsource_file = res/values/s.xml\n"
              "source_lang = en\ntype = ANDROID\n")
    tree = ["po/af.po", "res/a/values-af/s.xml", "res/values/s.xml"]
    found, skipped = generated(["https://git.example/app"],
                               trees={"https://git.example/app": (tree, {".tx/config": config})})
    assert found == []
    assert skipped == {
        ("resources", "source not English"): 1, ("resources", "file_filter matches nothing"): 1,
        ("resources", "not a valid block: template must have the same wildcards as each of files"): 1}


def test_blocks_names():
    trees = {"https://git.example/other/app": (TREE, {".tx/config": CONFIG})}
    found, _ = generated(["https://github.com/org/app", "https://git.example/other/app"],
                         taken={"tx-app-android"}, trees=trees)
    # The template's resource names its block; a repository whose name is
    # taken gets its owner's too.
    assert [b["name"] for b in found] == ["tx-app", "tx-app-android-2", "tx-other-app",
                                          "tx-other-app-android"]


def test_blocks_names_kept():
    from amagama.updater.generate import identity
    previous = {identity("https://github.com/org/app", None, "res/values/strings.xml", False, None):
                "tx-mine"}
    found, _ = generated(["https://github.com/org/app"], previous=previous)
    assert [b["name"] for b in found] == ["tx-app", "tx-mine"]


def test_configs():
    assert transifex.configs([".tx/config", "a/.tx/config", "a.tx/config", ".tx/config.bak",
                              "vendor/lib/.tx/config", "web/node_modules/x/.tx/config"]) \
        == [".tx/config", "a/.tx/config"]


def test_blocks_licences_and_mirrors():
    url = "https://gitlab.example/org/app"
    found, _ = generated([url], licences={"gitlab.example/org/app": "MIT"},
                         mirrors={url: "https://github.com/org/app"})
    assert {(b["url"], b["licence"]) for b in found} == {(url, "MIT")}


@pytest.fixture
def repository(tmp_path):
    """A local repository translated on Transifex, in two directories."""
    repo = tmp_path / "repo"
    for directory in ("", "web/"):
        (repo / directory / ".tx").mkdir(parents=True)
        (repo / directory / ".tx/config").write_text(
            "[p.r]\nfile_filter = po/<lang>.po\nsource_lang = en\ntype = PO\n")
        (repo / directory / "po").mkdir()
        # A translation, as the check against the repository reads (#4106).
        (repo / directory / "po/af.po").write_text('msgid "File"\nmsgstr "L\u00eaer"\n')
    subprocess.run(["sh", "-c", "git init -q -b main && git add . && git -c user.name=t "
                    "-c user.email=t@example.org commit -q -m tx"], cwd=repo, check=True)
    return repo.as_uri()


def test_repository(repository, tmp_path):
    paths, texts, keyed = transifex.repository(repository)
    assert sorted(texts) == [".tx/config", "web/.tx/config"]
    # No source_file: nothing to read for keys (#4177).
    assert keyed == {}
    assert "web/po/af.po" in paths
    assert transifex.repository((tmp_path / "nothing").as_uri()) is None


def test_repository_unreadable_config(repository, monkeypatch):
    """A config that can't be read is a repository not read, not one without it."""
    def unreadable(directory, path):
        raise FetchError("git show failed")
    monkeypatch.setattr(repositories, "read_file", unreadable)
    with pytest.raises(FetchError, match="git show failed"):
        transifex.repository(repository)


def test_command_keeps_unreadable_config(amagama_config, repository, tmp_path, monkeypatch):
    sources = tmp_path / "sources.toml"
    sources.write_text('include = ["transifex.toml"]\n')
    output = tmp_path / "transifex.toml"
    output.write_text("")
    amagama_config(UPDATER_SOURCES=str(sources))
    assert CliRunner().invoke(manage, ("transifex_sources", repository, "--prefix", "tx",
                                       "--output", str(output))).exit_code == 0
    def unreadable(directory, path):
        raise FetchError("git show failed")
    monkeypatch.setattr(repositories, "read_file", unreadable)
    result = CliRunner().invoke(manage, ("transifex_sources", repository, "--prefix", "tx",
                                         "--output", str(output)))
    assert result.exit_code == 0, result.output
    assert [found.name for found in load_sources(str(output))] == ["tx-repo"]


def test_command(amagama_config, repository, tmp_path):
    sources = tmp_path / "sources.toml"
    sources.write_text(block("tool", "git", url="https://git.example/tool", files=["po/{lang}.po"]))
    amagama_config(UPDATER_SOURCES=str(sources))
    # A space in its name: one argument in [generator] (#4104).
    listed = tmp_path / "found repositories.txt"
    listed.write_text("# Found by code search\nhttps://git.example/tool\n\n")
    output = tmp_path / "transifex.toml"
    result = CliRunner().invoke(manage, ("transifex_sources", repository, "--prefix", "tx",
                                         "--from-file", str(listed), "--output", str(output)))
    assert result.exit_code == 0, result.output
    assert "1 blocks." in result.output
    assert "Skipped 1 repositories: imported by another block." in result.output
    text = output.read_text()
    assert text.startswith("# Generated by: amagama-manage transifex_sources --prefix tx %s "
                           "--from-file %s --min-age-days 60 --tag discovered\n" % (repository, listed))
    assert generator_of(str(output)) == [
        "transifex_sources", "--prefix", "tx", repository, "--from-file", str(listed),
        "--min-age-days", "60", "--tag", "discovered"]
    [found] = load_sources(str(output))
    assert (found.name, found.min_age_days) == ("tx-repo", 60)
    assert found.selection.mask_texts == ["po/{lang}.po", "web/po/{lang}.po"]


def test_discover_sources(amagama_config, repository, tmp_path, monkeypatch):
    amagama_config(UPDATER_SOURCES=str(tmp_path / "missing.toml"))
    monkeypatch.setenv("GITHUB_TOKEN", "t")
    queries = []

    def search(query, token, **kwargs):
        queries.append(query)
        return ["org/repo"], False

    monkeypatch.setattr(discovery, "search", search)
    monkeypatch.setattr(discovery, "stats", lambda names, token: {"org/repo": {
        "url": repository, "stargazerCount": 500, "pushedAt": "2026-01-01T00:00:00Z",
        "isArchived": False, "isFork": False, "licenseInfo": {"spdxId": "MIT"}}})
    output = tmp_path / "transifex.toml"
    # Its fixture's files hold a unit each.
    result = CliRunner().invoke(manage, ("discover_sources", "transifex", "--prefix", "transifex",
                                         "--output", str(output), "--min-units", "1"))
    assert result.exit_code == 0, result.output
    assert queries == ["filename:config path:.tx"]
    [found] = load_sources(str(output))
    assert (found.name, found.licence) == ("transifex-repo", "MIT")
    assert found.selection.mask_texts == ["po/{lang}.po", "web/po/{lang}.po"]


def test_command_forge_licences(amagama_config, repository, tmp_path, monkeypatch):
    """Blocks take their repository's licence, and a block written before
    without one keeps its name (#4110)."""
    amagama_config(UPDATER_SOURCES=str(tmp_path / "missing.toml"))
    found = {}
    monkeypatch.setattr(discovery, "forge_licences", lambda urls, *args, **kwargs: dict(found))
    output = tmp_path / "transifex.toml"
    arguments = ("transifex_sources", repository, "--prefix", "tx", "--output", str(output))
    assert CliRunner().invoke(manage, arguments).exit_code == 0
    assert [(b.name, b.licence) for b in load_sources(str(output))] == [("tx-repo", None)]
    # Its name chosen by hand, as a reviewer may.
    output.write_text(output.read_text().replace('name = "tx-repo"', 'name = "tx-kept"'))
    amagama_config(UPDATER_SOURCES=str(output))
    # GPL-family: its name is tried under -only and -or-later too.
    found[generate.normal_url(repository)] = "GPL-3.0-only"
    result = CliRunner().invoke(manage, arguments)
    assert result.exit_code == 0, result.output
    assert [(b.name, b.licence) for b in load_sources(str(output))] == [
        ("tx-kept", "GPL-3.0-only")]


def test_command_forge_licences_not_covered(amagama_config, repository, tmp_path, monkeypatch):
    """A repository another block imports isn't asked about (#4110)."""
    sources = tmp_path / "sources.toml"
    sources.write_text(block("tool", "git", url="https://git.example/tool", files=["po/{lang}.po"]))
    amagama_config(UPDATER_SOURCES=str(sources))
    asked = []
    monkeypatch.setattr(discovery, "forge_licences",
                        lambda urls, *args, **kwargs: asked.append(urls) or {})
    result = CliRunner().invoke(manage, ("transifex_sources", repository, "https://git.example/tool",
                                         "--prefix", "tx", "--output", str(tmp_path / "tx.toml")))
    assert result.exit_code == 0, result.output
    assert asked == [[repository]]


def test_command_min_units(amagama_config, repository, tmp_path):
    """--min-units leaves out a block with fewer translated units, and is
    recorded for the next run (#4112)."""
    amagama_config(UPDATER_SOURCES=str(tmp_path / "missing.toml"))
    output = tmp_path / "transifex.toml"
    result = CliRunner().invoke(manage, ("transifex_sources", repository, "--prefix", "tx",
                                         "--output", str(output), "--min-units", "3"))
    assert result.exit_code == 0, result.output
    # Its two files hold one translated unit each.
    assert "fewer than 3 translated units" in result.output
    assert load_sources(str(output)) == []
    assert generator_of(str(output))[-6:-4] == ["--min-units", "3"]


def test_command_min_stars(amagama_config, repository, tmp_path, monkeypatch):
    """--min-stars cuts the repositories before any is read, as
    weblate_sources does; one another block imports isn't asked about, and
    the stats read give the licences (#4118)."""
    sources = tmp_path / "sources.toml"
    sources.write_text(block("tool", "git", url="https://github.com/o/tool", files=["po/{lang}.po"]))
    amagama_config(UPDATER_SOURCES=str(sources))
    asked, read, given = [], [], []

    def stats(urls, *args, **kwargs):
        asked.append(sorted(urls))
        return {"https://github.com/o/big": {
                    "url": "https://github.com/o/big", "stargazerCount": 500,
                    "pushedAt": "2026-11-01T00:00:00Z", "isArchived": False, "isFork": False},
                "https://github.com/o/small": {
                    "url": "https://github.com/o/small", "stargazerCount": 5,
                    "pushedAt": "2026-11-01T00:00:00Z", "isArchived": False, "isFork": False},
                # Enough stars, but not pushed since --pushed-since.
                "https://github.com/o/stale": {
                    "url": "https://github.com/o/stale", "stargazerCount": 500,
                    "pushedAt": "2025-06-01T00:00:00Z", "isArchived": False, "isFork": False}}
    monkeypatch.setattr(discovery, "repository_stats", stats)
    monkeypatch.setattr(discovery, "forge_licences", lambda urls, *args, **kwargs: given.append(
        (sorted(urls), sorted(args[2] or {}))) or {})
    real = transifex.repository
    monkeypatch.setattr(transifex, "repository", lambda url: read.append(url) or real(repository))
    output = tmp_path / "transifex.toml"
    result = CliRunner().invoke(manage, (
        "transifex_sources", "https://github.com/o/big", "https://github.com/o/small",
        "https://github.com/o/stale", "https://github.com/o/tool", "https://git.example/kept", "https://git.example2/cut",
        "--prefix", "tx", "--output", str(output), "--no-verify",
        "--min-stars", "100", "--pushed-since", "2026-01-01", "--keep-host", "git.example"))
    assert result.exit_code == 0, result.output
    assert asked == [["https://git.example2/cut", "https://github.com/o/big",
                      "https://github.com/o/small", "https://github.com/o/stale"]]
    assert "Skipped 1 repositories: fewer than 100 stars." in result.output
    assert "Skipped 1 repositories: not pushed since 2026-01-01." in result.output
    assert "Skipped 1 repositories: on git.example2, not a kept host." in result.output
    assert "Skipped 1 repositories: imported by another block." in result.output
    # Only those kept are read, and their licences come from the stats.
    assert read == ["https://github.com/o/big", "https://git.example/kept"]
    assert given == [(["https://git.example/kept", "https://github.com/o/big"],
                      ["https://github.com/o/big", "https://github.com/o/small",
                       "https://github.com/o/stale"])]
    arguments = generator_of(str(output))
    start = arguments.index("--min-stars")
    assert arguments[start:start + 6] == [
        "--min-stars", "100", "--pushed-since", "2026-01-01", "--keep-host", "git.example"]


def test_command_cut_options_need_min_stars(amagama_config, repository, tmp_path):
    result = CliRunner().invoke(manage, ("transifex_sources", repository, "--prefix", "tx",
                                         "--keep-host", "git.example"))
    assert result.exit_code != 0
    assert "--pushed-since and --keep-host go with --min-stars." in result.output


def test_command_report(amagama_config, repository, tmp_path, monkeypatch):
    # The gone block's repository, read again for the report (#4151).
    real = generate.tree
    monkeypatch.setattr(generate, "tree", lambda url, ref: (
        ["README", "crowdin.yml", "po/af.po"] if url == "https://git.example/gone" else real(url, ref)))
    sources = tmp_path / "sources.toml"
    sources.write_text('include = ["transifex.toml"]\n')
    output = tmp_path / "transifex.toml"
    # The last run's file: a block gone since, and one rejected.
    output.write_text(block("tx-gone", "git", url="https://git.example/gone", files=["po/{lang}.po"])
                      + block("tx-off", "git", url="https://git.example/off", files=["po/{lang}.po"],
                              disabled="duplicates tool"))
    amagama_config(UPDATER_SOURCES=str(sources))
    report = tmp_path / "report.md"
    result = CliRunner().invoke(manage, ("transifex_sources", repository, "--prefix", "tx",
                                         "--output", str(output), "--report", str(report)))
    assert result.exit_code == 0, result.output
    assert "1 new and 1 gone since the last run." in result.output
    text = report.read_text()
    assert ": 1 new, 1 gone, 1 disabled." in text.splitlines()[0]
    assert "- `tx-repo`: repo, %s (po/{lang}.po, web/po/{lang}.po)" % repository in text
    assert ("## Gone (1)\n\n- `tx-gone`: configuration: crowdin; its files are still there: it "
            "can be kept by hand under its name\n") in text
    assert "- `tx-off`: duplicates tool" in text


def test_command_sources_not_loading(amagama_config, repository, tmp_path):
    # A sources file that doesn't load would lose its blocks' names and
    # disabled reasons: the command stops.
    sources = tmp_path / "sources.toml"
    sources.write_text('include = ["missing.toml"]\n')
    amagama_config(UPDATER_SOURCES=str(sources))
    output = tmp_path / "transifex.toml"
    result = CliRunner().invoke(manage, ("transifex_sources", repository, "--prefix", "tx",
                                         "--output", str(output)))
    assert result.exit_code == 1
    assert "The sources file doesn't load" in result.output
    assert not output.exists()


@pytest.mark.skipif(os.name != "posix" or os.geteuid() == 0, reason="needs file permissions")
def test_command_sources_not_reachable(amagama_config, repository, tmp_path):
    # A sources file that can't be reached isn't one that isn't there.
    hidden = tmp_path / "hidden"
    hidden.mkdir()
    (hidden / "sources.toml").write_text("")
    amagama_config(UPDATER_SOURCES=str(hidden / "sources.toml"))
    hidden.chmod(0)
    try:
        result = CliRunner().invoke(manage, ("transifex_sources", repository, "--prefix", "tx",
                                             "--output", str(tmp_path / "transifex.toml")))
    finally:
        hidden.chmod(0o755)
    assert result.exit_code == 1
    assert "The sources file doesn't load" in result.output


def test_command_needs_repositories(amagama_config, tmp_path):
    amagama_config(UPDATER_SOURCES=str(tmp_path / "missing.toml"))
    result = CliRunner().invoke(manage, ("transifex_sources", "--prefix", "tx"))
    assert result.exit_code == 2
    assert "Give repositories, or --from-file." in result.output


def test_command_keeps_unreadable(amagama_config, repository, tmp_path, monkeypatch):
    """A block whose repository couldn't be read is kept; one gone isn't."""
    sources = tmp_path / "sources.toml"
    sources.write_text('include = ["transifex.toml"]\n')
    output = tmp_path / "transifex.toml"
    output.write_text(block("tx-down", "git", url="https://git.example/down", files=["po/{lang}.po"])
                      + block("tx-gone", "git", url="https://git.example/gone", files=["po/{lang}.po"]))
    amagama_config(UPDATER_SOURCES=str(sources))
    run_tool = generate.run_tool

    def failing(*args, **kwargs):
        if "https://git.example/down" in args:
            raise FetchError("fatal: unable to access 'https://git.example/down/': "
                             "Could not resolve host: git.example")
        if "https://git.example/gone" in args:
            raise FetchError("remote: Repository not found.")
        return run_tool(*args, **kwargs)
    monkeypatch.setattr(generate, "run_tool", failing)
    monkeypatch.setattr(fetchers, "run_tool", failing)
    result = CliRunner().invoke(manage, ("transifex_sources", repository, "https://git.example/down",
                                         "https://git.example/gone", "--prefix", "tx",
                                         "--output", str(output)))
    assert result.exit_code == 0, result.output
    assert sorted(found.name for found in load_sources(str(output))) == ["tx-down", "tx-repo"]


def test_command_no_verify(amagama_config, repository, tmp_path, monkeypatch):
    """--no-verify writes what the configurations say, unchecked, and is
    recorded for the next run (#4106)."""
    amagama_config(UPDATER_SOURCES=str(tmp_path / "missing.toml"))
    monkeypatch.setattr(generate, "evaluate", lambda *args, **kwargs: pytest.fail("checked"))
    output = tmp_path / "transifex.toml"
    result = CliRunner().invoke(manage, ("transifex_sources", repository, "--prefix", "tx",
                                         "--no-verify", "--output", str(output)))
    assert result.exit_code == 0, result.output
    assert "--no-verify" in generator_of(str(output))
    assert [found.name for found in load_sources(str(output))] == ["tx-repo"]


def test_command_min_stars_keeps_existing(amagama_config, repository, tmp_path, monkeypatch):
    """A repository that already has a block is read whatever its stars
    (#4153)."""
    sources = tmp_path / "sources.toml"
    sources.write_text('include = ["transifex.toml"]\n')
    output = tmp_path / "transifex.toml"
    output.write_text('[[block]]\nname = "tx-small"\ntitle = "small"\nsource = "git"\n'
                      'url = "https://github.com/o/small"\nfiles = ["po/{lang}.po"]\n')
    amagama_config(UPDATER_SOURCES=str(sources))
    monkeypatch.setattr(discovery, "repository_stats", lambda urls, *args, **kwargs: {
        url: {"url": url, "stargazerCount": 5, "pushedAt": "2026-11-01T00:00:00Z",
              "isArchived": False, "isFork": False} for url in urls})
    monkeypatch.setattr(discovery, "forge_licences", lambda urls, *args, **kwargs: {})
    read = []
    real = transifex.repository
    monkeypatch.setattr(transifex, "repository", lambda url: read.append(url) or real(repository))
    result = CliRunner().invoke(manage, (
        "transifex_sources", "https://github.com/o/small", "https://github.com/o/new",
        "--prefix", "tx", "--output", str(output), "--no-verify", "--min-stars", "100"))
    assert result.exit_code == 0, result.output
    assert read == ["https://github.com/o/small"]
    assert "Skipped 1 repositories: fewer than 100 stars." in result.output
    assert "Kept 1 repositories that already had blocks" in result.output


def keyed_repository(tmp_path, keyed):
    """A local Transifex repository whose PO source file is keyed by id, or
    not."""
    repo = tmp_path / ("keyed" if keyed else "plain")
    (repo / ".tx").mkdir(parents=True)
    (repo / ".tx/config").write_text("[p.r]\nfile_filter = po/<lang>.po\nsource_file = po/en.po\n"
                                     "source_lang = en\ntype = PO\n")
    (repo / "po").mkdir()
    names = ["File", "Edit", "View", "Help", "Quit", "Save"]
    ids = ["app.menu.%s" % name.lower() for name in names] if keyed else names
    (repo / "po/en.po").write_text("".join(
        'msgid "%s"\nmsgstr "%s"\n\n' % (key, name) for key, name in zip(ids, names)))
    (repo / "po/af.po").write_text("".join(
        'msgid "%s"\nmsgstr "x%s"\n\n' % (key, name) for key, name in zip(ids, names)))
    subprocess.run(["sh", "-c", "git init -q -b main && git add . && git -c user.name=t "
                    "-c user.email=t@example.org commit -q -m t"], cwd=repo, check=True)
    return repo.as_uri()


@pytest.mark.parametrize("keyed", [True, False])
def test_blocks_keyed_po(tmp_path, keyed):
    """A PO resource whose source file is keyed by id is read as po-mono,
    with that file as its template (#4177)."""
    url = keyed_repository(tmp_path, keyed)
    paths, texts, found_keyed = transifex.repository(url)
    assert found_keyed == ({"po/en.po": "po-mono"} if keyed else {})
    found, _ = transifex.blocks([url], "tx", pause=0, read=transifex.repository)
    [block] = found
    if keyed:
        assert (block["format"], block["template"]) == ("po-mono", "po/en.po")
    else:
        assert "format" not in block and "template" not in block
