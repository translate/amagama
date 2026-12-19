#
# Copyright (C) amaGama contributors.
#
# This file is part of amaGama. It is distributed under the GPL3 or
# later license. See the LICENSE file for a copy of the license and
# the AUTHORS.md file for copyright and authorship information.


"""Every committed version of a git block's files (#4113)."""

import os
import subprocess

import pytest
from translate.storage import po

from amagama.tests.test_updater import block, fetched, run  # noqa: F401 (fixture)
from amagama.updater import compressed, history, sources
from amagama.updater.fetchers import Git

HEADER = 'msgid ""\nmsgstr ""\n"Language: af\\n"\n"Plural-Forms: nplurals=2; plural=(n != 1);\\n"\n\n'


def entry(source, target, fuzzy=False, context=None):
    return "%s%smsgid \"%s\"\nmsgstr \"%s\"\n\n" % (
        "#, fuzzy\n" if fuzzy else "", 'msgctxt "%s"\n' % context if context else "",
        source, target)


@pytest.fixture
def history_repo(tmp_path):
    """A repository whose af translations changed over three commits."""
    repo = tmp_path / "repo"
    repo.mkdir()

    def git(*args):
        return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.org",
                               "-C", str(repo)] + list(args), check=True, capture_output=True,
                              text=True).stdout

    def commit(files, message, remove=()):
        for name, text in files.items():
            (repo / name).parent.mkdir(parents=True, exist_ok=True)
            (repo / name).write_text(text, encoding="utf-8")
        for name in remove:
            git("rm", "-q", name)
        git("add", "-A")
        git("commit", "-q", "-m", message)

    git("init", "-q", "-b", "main")
    # Fetched by blob id, as from a forge.
    git("config", "uploadpack.allowfilter", "true")
    git("config", "uploadpack.allowanysha1inwant", "true")
    commit({"af/a.po": HEADER + entry("Save", "Stoor") + entry("Open", "Oop")
            + entry("File", "Lêer", context="menu"),
            "af/old.po": HEADER + entry("Quit", "Verlaat"),
            "zu/a.po": HEADER + entry("Save", "")}, "one")
    commit({"af/a.po": HEADER + entry("Save", "Bewaar") + entry("Open", "Maak oop", fuzzy=True)
            + entry("Close", "Sluit") + entry("File", "Lêer", context="menu"),
            "af/broken.po": HEADER + 'msgid "A"\nmsgstr "B"\nmsgid'}, "two")
    commit({"af/a.po": HEADER + entry("Save", "Bewaar") + entry("Close", "Sluit")
            + 'msgid "One file"\nmsgid_plural "%d files"\nmsgstr[0] "Een lêer"\n'
            'msgstr[1] "%d lêers"\n\n'}, "three", remove=["af/old.po"])
    return repo, commit


def translations(data):
    store = po.pofile.parsestring(data)
    return {(unit.getcontext(), str(unit.source)): (
        list(unit.target.strings) if unit.hasplural() else str(unit.target))
        for unit in store.units if not unit.isheader()}, store


def test_merged():
    data = history.merged([
        (HEADER + entry("Save", "Stoor") + entry("Open", "Oop")).encode("utf-8"),
        b"not a po file\nmsgid",
        (HEADER + entry("Save", "Bewaar") + entry("Open", "", fuzzy=True)).encode("utf-8")])
    found, store = translations(data)
    # The later translation wins; one made fuzzy or empty later is kept.
    assert found == {("", "Save"): "Bewaar", ("", "Open"): "Oop"}
    assert store.parseheader()["Plural-Forms"] == "nplurals=2; plural=(n != 1);"
    assert history.merged([(HEADER + entry("Save", "")).encode("utf-8")]) is None
    assert history.merged([b"msgid"]) is None


def test_harvest(history_repo, tmp_path):
    repo, commit = history_repo
    git = Git({"url": repo.as_uri()})
    dest = tmp_path / "dest"
    dest.mkdir()
    written = history.harvest(git, str(dest), lambda path: path.endswith(".po"))
    # zu's has no translation; af/old.po is gone at HEAD, but was translated.
    assert written == ["af/a.po", "af/old.po"]
    found, _ = translations((dest / "af/a.po").read_bytes())
    assert found == {("", "Save"): "Bewaar", ("", "Open"): "Oop", ("menu", "File"): "Lêer",
                     ("", "Close"): "Sluit", ("", "One file"): ["Een lêer", "%d lêers"]}
    assert translations((dest / "af/old.po").read_bytes())[0] == {("", "Quit"): "Verlaat"}


def test_harvest_links(history_repo, tmp_path):
    """A link checked out where a file or a directory goes isn't written
    through: a linked file is replaced, a linked directory skipped."""
    repo, commit = history_repo
    commit({"zu/a.po": HEADER + entry("Save", "Gcina")}, "zu")
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "a.po").write_text("mine")
    dest = tmp_path / "dest"
    (dest / "af").mkdir(parents=True)
    os.symlink(outside / "a.po", dest / "af/a.po")
    os.symlink(outside, dest / "zu")
    written = history.harvest(Git({"url": repo.as_uri()}), str(dest),
                              lambda path: path.endswith(".po"))
    assert written == ["af/a.po", "af/old.po"]
    assert (outside / "a.po").read_text() == "mine" and sorted(os.listdir(outside)) == ["a.po"]
    assert not os.path.islink(dest / "af/a.po")
    assert ("", "Save") in translations((dest / "af/a.po").read_bytes())[0]


def test_harvest_merge_resolution(history_repo, tmp_path):
    """A translation only a merge's resolution holds is read."""
    repo, commit = history_repo

    def git(*args):
        subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.org",
                        "-C", str(repo)] + list(args), check=True, capture_output=True)
    git("checkout", "-q", "-b", "side")
    commit({"af/c.po": HEADER + entry("Help", "Hulp2")}, "side")
    git("checkout", "-q", "main")
    commit({"af/c.po": HEADER + entry("Help", "Hulp1")}, "main")
    # Both added af/c.po: a conflict, resolved by hand.
    merging = subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.org",
                              "-C", str(repo), "merge", "-q", "side"], capture_output=True)
    assert merging.returncode != 0
    (repo / "af/c.po").write_text(HEADER + entry("Help", "Hulp3") + entry("Extra", "Ekstra"),
                                  encoding="utf-8")
    git("commit", "-q", "-am", "merged")
    parents = subprocess.run(["git", "-C", str(repo), "log", "-1", "--format=%P"],
                             capture_output=True, text=True, check=True).stdout.split()
    assert len(parents) == 2
    dest = tmp_path / "dest"
    dest.mkdir()
    history.harvest(Git({"url": repo.as_uri()}), str(dest), lambda path: path == "af/c.po")
    assert translations((dest / "af/c.po").read_bytes())[0] == {
        ("", "Help"): "Hulp3", ("", "Extra"): "Ekstra"}


def test_harvest_after_stopped_setup(history_repo, tmp_path):
    """A history repository whose setup stopped part way is set up again."""
    repo, commit = history_repo
    git = Git({"url": repo.as_uri()})
    git.store = str(tmp_path / "store")
    path = history.repository_path(git)
    os.makedirs(path)
    subprocess.run(["git", "init", "-q", "--bare", path], check=True)
    subprocess.run(["git", "-C", path, "remote", "add", "origin", repo.as_uri()], check=True)
    dest = tmp_path / "dest"
    dest.mkdir()
    assert history.harvest(git, str(dest), lambda path: path.endswith(".po")) == [
        "af/a.po", "af/old.po"]


def test_missing_blobs(history_repo, tmp_path):
    """The ids a repository lacks, found beside git's sorted listing of what
    it has, without a set of every blob (#4132)."""
    repo, commit = history_repo
    git = Git({"url": repo.as_uri()})
    git.store = str(tmp_path / "store")
    with history.history_repository(git) as (repository, head):
        versions = history.file_versions(repository, head, lambda path: path.startswith("af/"))
        assert all(isinstance(found, bytes) and len(found) % 20 == 0
                   for found in versions.values())
        wanted = sorted({blob for found in versions.values() for blob in history.ids(found)})
        # Packed, in id order.
        assert history.missing_blobs(repository, versions) == b"".join(wanted)
        history.fetch_blobs(git, repository, b"".join(wanted[:2]))
        assert history.missing_blobs(repository, versions) == b"".join(wanted[2:])


def test_index_packs_loose(tmp_path):
    """A repository whose objects are all loose gets no multi-pack index,
    which git refuses to write."""
    repo = tmp_path / "loose.git"
    subprocess.run(["git", "init", "-q", "--bare", str(repo)], check=True)
    history.index_packs(Git({"url": "https://git.example/r"}), str(repo))
    assert not os.path.exists(repo / "objects/pack/multi-pack-index")


def test_harvest_progress(history_repo, tmp_path, monkeypatch, capsys):
    """A long history step says how far it has got, and indexes its packs."""
    repo, commit = history_repo
    monkeypatch.setattr(history, "BATCH", 2)
    monkeypatch.setattr(history, "PROGRESS_BATCHES", 1)
    monkeypatch.setattr(history, "PROGRESS_FILES", 1)
    git = Git({"url": repo.as_uri()})
    git.store = str(tmp_path / "store")
    dest = tmp_path / "dest"
    dest.mkdir()
    history.harvest(git, str(dest), lambda path: path.startswith("af/"))
    out = capsys.readouterr().out
    assert "%s: downloading 5 file versions" % repo.as_uri() in out
    assert "downloaded 2 of 5 file versions" in out and "downloaded 4 of 5" in out
    assert "merged 1 of 3 files" in out
    pack = os.path.join(history.repository_path(git), "objects", "pack")
    assert "multi-pack-index" in os.listdir(pack)
    # No gc or maintenance a fetch would start (#4132).
    config = subprocess.run(["git", "--git-dir", history.repository_path(git), "config", "--list",
                             "--local"], capture_output=True, text=True, check=True).stdout
    assert "gc.auto=0" in config and "maintenance.auto=false" in config


def test_harvest_shared(history_repo, tmp_path, monkeypatch):
    """With a store, the history repository is kept and a refetch downloads
    only the new versions."""
    repo, commit = history_repo
    git = Git({"url": repo.as_uri()})
    git.store = str(tmp_path / "store")
    asked = []
    fetch_blobs = history.fetch_blobs
    monkeypatch.setattr(history, "fetch_blobs", lambda git, repository, blobs: asked.append(
        len(blobs) // 20) or fetch_blobs(git, repository, blobs))
    dest = tmp_path / "one"
    dest.mkdir()
    history.harvest(git, str(dest), lambda path: path.startswith("af/"))
    assert os.path.isdir(history.repository_path(git))
    commit({"af/a.po": HEADER + entry("Save", "Berg")}, "four")
    dest = tmp_path / "two"
    dest.mkdir()
    history.harvest(git, str(dest), lambda path: path.startswith("af/"))
    # Five af versions (broken.po's too), then the new one.
    assert asked == [5, 1]
    assert translations((dest / "af/a.po").read_bytes())[0][("", "Save")] == "Berg"


def test_block_fetch(run, history_repo):  # noqa: F811
    """A block with history imports its files' every version, a file gone
    since included; one without, its ref's only."""
    repo, commit = history_repo
    text = (block("hist", "git", url=repo.as_uri(), files=["{lang}/*.po"], history="every-commit")
            + block("head", "git", url=repo.as_uri(), files=["{lang}/*.po"]))
    result = run(text)
    assert result.exit_code == 0, result.output
    assert fetched(run.cache, "hist") == [("af/a.po", "af"), ("af/broken.po", "af"),
                                          ("af/old.po", "af"), ("zu/a.po", "zu")]
    assert fetched(run.cache, "head") == [("af/a.po", "af"), ("af/broken.po", "af"),
                                          ("zu/a.po", "zu")]
    out = run.cache / "a.po"
    compressed.decompress(str(run.cache / "hist/af/a.po.zst"), str(out))
    assert translations(out.read_bytes())[0][("", "Open")] == "Oop"
    # A full run's clean-up keeps the history, for the next fetch (#4122).
    assert list(run.cache.glob(".repos/**/*.history.git"))


@pytest.mark.parametrize("settings, message", [
    ({"history": "yearly"}, 'history must be "every-commit"'),
    ({"history": "every-commit", "files": ["{lang}/*.json"]}, "history reads PO files only"),
    ({"history": "every-commit", "files": ["{lang}/*.po"], "format": "xliff"},
     "history reads PO files only"),
])
def test_block_settings(settings, message):
    settings = dict({"files": ["{lang}/*.po"], "url": "https://git.example/r"}, **settings)
    with pytest.raises(ValueError, match=message):
        sources.Block("b", "B", "git", **settings)


def test_selected():
    """A block's fetch records its history, so turning it on refetches."""
    assert Git({"url": "https://git.example/r"}).selected() is None
    assert Git({"url": "https://git.example/r", "history": "every-commit"}).selected() == {
        "history": "every-commit"}


def dated_repo(tmp_path):
    """A repository whose af file changes at set times: a translation that
    lived only in March 2020, then each year's own."""
    repo = tmp_path / "dated"
    repo.mkdir()

    def commit(text, when):
        (repo / "af").mkdir(exist_ok=True)
        (repo / "af/a.po").write_text(HEADER + text, encoding="utf-8")
        env = dict(os.environ, GIT_AUTHOR_DATE=when, GIT_COMMITTER_DATE=when)
        subprocess.run(["sh", "-c", "git add -A && git -c user.name=t -c user.email=t@example.org "
                        "commit -q -m c"], cwd=repo, check=True, env=env)
    subprocess.run(["git", "init", "-q", "-b", "main", str(repo)], check=True)
    for config in (("uploadpack.allowfilter", "true"), ("uploadpack.allowanysha1inwant", "true")):
        subprocess.run(["git", "-C", str(repo), "config", *config], check=True)
    commit(entry("Draft", "Konsep") + entry("Save", "Stoor"), "2020-03-01T00:00:00Z")
    commit(entry("Save", "Stoor"), "2020-03-02T00:00:00Z")
    commit(entry("Save", "Bewaar"), "2020-11-01T00:00:00Z")
    commit(entry("Save", "Berg"), "2021-05-01T00:00:00Z")
    return repo


def test_snapshots(tmp_path):
    """Each file's last version in each period, merged: a translation that
    lived only within a period is left out, as every commit keeps it (#4116)."""
    repo = dated_repo(tmp_path)
    found = {}
    for settings in ({"history": "every-commit"},
                     {"history": "snapshots", "history_period": "year"},
                     {"history": "snapshots", "history_period": "day"}):
        git = Git(dict({"url": repo.as_uri()}, **settings))
        dest = tmp_path / ("dest-" + settings.get("history_period", "all"))
        dest.mkdir()
        history.harvest(git, str(dest), lambda path: path.endswith(".po"))
        found[settings.get("history_period", "all")] = translations(
            (dest / "af/a.po").read_bytes())[0]
    assert found["all"] == {("", "Draft"): "Konsep", ("", "Save"): "Berg"}
    # 2020's last (Bewaar), then 2021's (Berg): no Draft.
    assert found["year"] == {("", "Save"): "Berg"}
    # Each day's last: the 1 March version holds Draft.
    assert found["day"] == found["all"]


def test_snapshot_versions(tmp_path):
    """Versions within one period collapse to its last."""
    repo = dated_repo(tmp_path)
    git = Git({"url": repo.as_uri()})
    with history.history_repository(git) as (repository, commit):
        def count(period):
            versions = history.file_versions(repository, commit, lambda path: True, period)
            return len(versions["af/a.po"]) // 20
        assert (count(None), count("year"), count("quarter"), count("2 days")) == (4, 2, 3, 3)


@pytest.mark.parametrize("period, seconds, key", [
    ("year", 1609459199, 2020), ("quarter", 1585699200, (2020, 1)),
    ("month", 1585699200, (2020, 4)), ("week", 1585699200, (2020, 14)),
    ("14 days", 14 * 86400 * 3 + 5, 3), ("1 day", 86400, 1)])
def test_period_key(period, seconds, key):
    assert history.period_key(period)(seconds) == key


@pytest.mark.parametrize("period", ["fortnight", "0 days", "-3 days", "", None, 7])
def test_period_key_refused(period):
    with pytest.raises(ValueError, match="history_period must be"):
        history.period_key(period)


@pytest.mark.parametrize("settings, message", [
    ({"history": "snapshots"}, "history_period goes with"),
    ({"history": "every-commit", "history_period": "year"}, "history_period goes with"),
    ({"history": "snapshots", "history_period": "fortnight"}, "history_period must be"),
    ({"history": "snapshots", "history_period": None}, "history_period must be"),
])
def test_snapshot_settings(settings, message):
    settings = dict({"files": ["{lang}/*.po"], "url": "https://git.example/r"}, **settings)
    with pytest.raises(ValueError, match=message):
        sources.Block("b", "B", "git", **settings)
    assert Git({"url": "https://git.example/r", "history": "snapshots",
                "history_period": "month"}).selected() == {
        "history": "snapshots", "history_period": "month"}
