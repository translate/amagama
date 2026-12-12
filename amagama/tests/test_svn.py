#
# Copyright (C) amaGama contributors.
#
# This file is part of amaGama. It is distributed under the GPL3 or
# later license. See the LICENSE file for a copy of the license and
# the AUTHORS.md file for copyright and authorship information.


import subprocess

import pytest

from amagama.updater import fetchers
from amagama.updater.fetchers import FetchError, Svn
from amagama.updater.sources import Block


def svn(*args):
    subprocess.run(args, check=True, capture_output=True)


@pytest.fixture
def repo(tmp_path):
    """A Subversion repository laid out like KDE's l10n-kf6."""
    path = tmp_path / "svnrepo"
    svn("svnadmin", "create", str(path))
    tree = tmp_path / "tree"
    for name, text in {
        "af/messages/app/app.po": "af",
        "af/docmessages/app/app.po": "af docs",
        "de/messages/app/app.po": "de",
        "de/messages/lib/lib.po": "de",
        "zu/docmessages/app/app.po": "zu docs",
        "teamnames": "af=Afrikaans",
    }.items():
        (tree / name).parent.mkdir(parents=True, exist_ok=True)
        (tree / name).write_text(text)
    url = path.as_uri() + "/trunk/l10n-kf6"
    svn("svn", "import", "-q", "-m", "l10n", str(tree), url)
    return url, tmp_path


def test_languages_are_directories(repo):
    url, tmp_path = repo
    assert Svn({"url": url}).languages() == ["af", "de", "zu"]


def test_only_some_languages(repo):
    """only takes just those languages, whatever else the tree has (#4034)."""
    url, tmp_path = repo
    fetcher = Svn({"url": url, "only": ["af", "zu", "xh"], "pause": 0})
    assert fetcher.languages() == ["af", "zu"]
    assert sorted(fetcher.fetch(str(tmp_path / "dest"))) == [
        ("af/docmessages/app/app.po", "af"), ("af/messages/app/app.po", "af"),
        ("zu/docmessages/app/app.po", "zu")]
    assert not (tmp_path / "dest/de").exists()


def test_only_changed_refetches(repo):
    """Changing only takes effect at the next fetch, for every language,
    though the tree's revision is the same (#4039)."""
    url, tmp_path = repo
    block = Block("k", "K", "svn", url=url, only=["zu", "af"])
    state = {"selection": block.selection.recorded(), "fetcher_selection": block.fetcher.selected()}
    assert state["fetcher_selection"] == ["af", "zu"]
    assert not block.reselected(state)
    assert not Block("k", "K", "svn", url=url, only=["af", "zu"]).reselected(state)
    assert Block("k", "K", "svn", url=url, only=["af"]).reselected(state)
    assert Block("k", "K", "svn", url=url).reselected(state)
    # A fetcher that selects nothing, fetched before this was recorded.
    assert not Block("k", "K", "svn", url=url).reselected({"selection": state["selection"]})


@pytest.mark.parametrize("only", [[], "af", ["af", ""], [1]])
def test_only_checked(only):
    with pytest.raises(ValueError, match="only must be a list"):
        Svn({"url": "svn://x", "only": only})


def test_fetch_dirs(repo):
    url, tmp_path = repo
    files = Svn({"url": url, "dirs": ["messages"], "pause": 0}).fetch(str(tmp_path / "dest"))
    # zu has no messages; docmessages aren't asked for.
    assert sorted(files) == [("af/messages/app/app.po", "af"), ("de/messages/app/app.po", "de"),
                             ("de/messages/lib/lib.po", "de")]


def test_fetch_some_languages(repo):
    url, tmp_path = repo
    files = Svn({"url": url, "dirs": ["messages"], "pause": 0}).fetch(str(tmp_path / "dest"), ["de"])
    assert sorted(files) == [("de/messages/app/app.po", "de"), ("de/messages/lib/lib.po", "de")]
    assert not (tmp_path / "dest/af").exists()


def test_fetch_whole_language(repo):
    url, tmp_path = repo
    files = Svn({"url": url, "pause": 0}).fetch(str(tmp_path / "dest"))
    assert ("zu/docmessages/app/app.po", "zu") in files
    assert len(files) == 5


def test_fingerprint_changes_on_commit(repo):
    url, tmp_path = repo
    fetcher = Svn({"url": url})
    before = fetcher.fingerprint()
    (tmp_path / "new.po").write_text("new")
    svn("svn", "import", "-q", "-m", "more", str(tmp_path / "new.po"), url + "/af/messages/new.po")
    assert fetcher.fingerprint() != before


def test_unreachable(tmp_path):
    with pytest.raises(FetchError, match="svn info"):
        Svn({"url": (tmp_path / "missing").as_uri()}).fingerprint()


def test_export_failure_stops_fetch(repo, monkeypatch):
    url, tmp_path = repo
    fetcher = Svn({"url": url, "dirs": ["messages"], "pause": 0})
    fetcher.languages()

    def broken(tool, *args):
        raise FetchError("svn export: E175002: Connection reset")
    monkeypatch.setattr(fetchers, "run_tool", broken)
    with pytest.raises(FetchError, match="Connection reset"):
        fetcher.fetch(str(tmp_path / "dest"))


def test_never_prompts_or_follows_externals(monkeypatch, tmp_path):
    calls = []

    def run_tool(tool, *args, trusted=None):
        calls.append(args)
        return "af/\nteamnames\n" if args[0] == "ls" else "7\n"
    monkeypatch.setattr(fetchers, "run_tool", run_tool)
    fetcher = Svn({"url": "svn://example.org/l10n-kf6", "dirs": ["messages"], "pause": 0})
    fetcher.fingerprint()
    fetcher.fetch(str(tmp_path / "dest"))
    assert [call[0] for call in calls] == ["info", "ls", "export"]
    assert all("--non-interactive" in call for call in calls)
    assert "--ignore-externals" in calls[2]
