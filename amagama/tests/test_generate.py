#
# Copyright (C) amaGama contributors.
#
# This file is part of amaGama. It is distributed under the GPL3 or
# later license. See the LICENSE file for a copy of the license and
# the AUTHORS.md file for copyright and authorship information.


import subprocess

from amagama.licences import UNREAD, Inferred
from amagama.updater.fetchers import FetchError
from amagama.tests.test_updater import block
from amagama.updater import generate
from amagama.updater.sources import load_sources


def test_names_unique():
    names = generate.Names({"a", "a-2"})
    assert names.unique("a") == "a-3"
    assert names.unique("b") == "b"
    names.take("b")
    assert "b" in names
    assert names.unique("b") == "b-2"
    names.release("b")
    assert names.unique("b") == "b"


def test_names_kept_while_free():
    names = generate.Names({"other"}, {"x": "mine", "y": "other"})
    assert names.kept("x") == "mine"
    assert names.kept("y") is None
    assert names.kept("z") is None
    names.take("mine")
    assert names.kept("x") is None


def test_names_kept_any_licence(tmp_path):
    """A block without a licence keeps the name of the one block that read
    the same with one; with two, neither is taken (#4110)."""
    path = tmp_path / "sources.toml"
    path.write_text("".join([
        block("one", "git", url="https://git.example/one", files=["po/{lang}.po"], licence="MIT"),
        block("two-a", "git", url="https://git.example/two", files=["po/{lang}.po"],
              licence="MIT"),
        block("two-b", "git", url="https://git.example/two", files=["po/{lang}.po"],
              licence="GPL-2.0-only")]))
    names = generate.Names(previous=generate.previous_names(load_sources(str(path))))

    def unlicensed(url):
        return generate.identity(url, None, None, False, None)
    assert names.kept(unlicensed("https://git.example/one"), ["po/{lang}.po"]) == "one"
    assert names.kept(unlicensed("https://git.example/one")) == "one"
    assert names.kept(unlicensed("https://git.example/two"), ["po/{lang}.po"]) is None
    # With a licence, only that licence's.
    assert names.kept(generate.identity("https://git.example/one", None, None, False,
                                        "Apache-2.0")) is None


def test_normal_url():
    assert generate.normal_url("https://user@github.com/Org/App.git/") == "github.com/org/app"
    assert generate.normal_url("https://gitlab.com/O/A") == generate.normal_url("https://gitlab.com/o/a")
    # Elsewhere a path's case may matter.
    assert generate.normal_url("https://git.example/Org/App") == "git.example/Org/App"
    # Every GitLab ignores case.
    assert generate.normal_url("https://gitlab.gnome.org/GNOME/Foo") == "gitlab.gnome.org/gnome/foo"
    assert generate.normal_url("https://invent.kde.org/KDE/Foo") == "invent.kde.org/kde/foo"
    assert generate.normal_url("https://gitlab.example.org/O/A") == "gitlab.example.org/o/a"


def test_matching():
    paths = ["po/af.po", "po/de.po", "res/values/s.xml"]
    assert generate.matching(["po/{lang}.po", "gone/{lang}.po"], paths) == ["po/{lang}.po"]
    assert generate.matching(["po/{lang}.po"], paths, template="res/values/s.xml") == ["po/{lang}.po"]
    assert generate.matching(["po/{lang}.po"], paths, template="res/values/gone.xml") == []
    # Only the file translated: no translation.
    assert generate.matching(["po/{lang}.po"], ["po/en.po"], sources=["po/en.po"]) == []
    assert generate.matching(["l/{lang}/s.json"], ["l/en/s.json"], template="l/en/s.json") == []
    assert generate.matching(["l/{lang}/s.json"], ["l/en/s.json", "l/af/s.json"],
                             template="l/en/s.json") == ["l/{lang}/s.json"]
    # A template that isn't a valid mask matches nothing.
    assert generate.matching(["po/{lang}.po"], paths, template="res/{lang}/s.xml") == []
    assert not generate.matches("po/{lang", "po/af.po")
    # A block's languages table names languages too (#4225).
    assert generate.matching(["t/{lang}/a.po"], ["t/chinese/a.po"]) == []
    assert generate.matching(["t/{lang}/a.po"], ["t/chinese/a.po"],
                             names={"chinese": "zh_CN"}) == ["t/{lang}/a.po"]


def test_context(tmp_path):
    path = tmp_path / "sources.toml"
    path.write_text(
        block("t-app", "git", url="https://git.example/app", files=["po/{lang}.po"])
        + block("t-off", "git", url="https://git.example/off", files=["po/{lang}.po"],
                disabled="duplicates other")
        + block("other", "git", url="https://git.example/other.git", files=["po/{lang}.po"])
        + block("other-off", "git", url="https://git.example/gone", files=["po/{lang}.po"],
                disabled="gone"),
        encoding="utf-8")
    names, covered, disabled = generate.context(load_sources(str(path), disabled=True), "t")
    assert covered == ["https://git.example/other.git"]
    assert "other" in names and "other-off" in names and "t-app" not in names
    assert names.kept(generate.identity("https://git.example/app.git", None, None, False, None)) \
        == "t-app"
    assert list(disabled) == ["t-off"]
    assert disabled["t-off"]["disabled"] == "duplicates other"



def test_context_disabled_versions(tmp_path):
    """A disabled block with versions is one disabled block per version,
    each as loaded (#4124)."""
    path = tmp_path / "sources.toml"
    path.write_text('[[block]]\nname = "app-{version}"\ntitle = "App"\nsource = "git"\n'
                    'url = "https://git.example/app"\nfiles = ["po/{lang}.po"]\n'
                    'disabled = "superseded"\nversions = [{ version = "1", ref = "v1" }, "2"]\n')
    names, covered, disabled = generate.context(load_sources(str(path), disabled=True), "app")
    assert sorted(disabled) == ["app-1", "app-2"]
    assert (disabled["app-1"]["ref"], disabled["app-1"]["disabled"]) == ("v1", "superseded")


def test_context_mirror(tmp_path):
    path = tmp_path / "sources.toml"
    path.write_text(block("other", "git", url="https://codeberg.org/o/app",
                          mirror="https://github.com/o/app", files=["po/{lang}.po"]),
                    encoding="utf-8")
    _, covered, _ = generate.context(load_sources(str(path), disabled=True), "t")
    assert covered == ["https://codeberg.org/o/app", "https://github.com/o/app"]

def test_context_same_identity(tmp_path):
    path = tmp_path / "sources.toml"
    # Two blocks reading the same repository, with no template, share an
    # identity: both were there before all the same.
    path.write_text(
        block("t-app", "git", url="https://git.example/app", files=["po/{lang}.po"])
        + block("t-app-man", "git", url="https://git.example/app", files=["man/po/{lang}.po"]),
        encoding="utf-8")
    names, _, _ = generate.context(load_sources(str(path), disabled=True), "t")
    app = generate.identity("https://git.example/app", None, None, False, None)
    assert names.kept(app) is None
    assert names.kept(app, ["man/po/{lang}.po"]) == "t-app-man"
    assert names.before == {"t-app", "t-app-man"}


def test_with_disabled():
    found = [{"name": "a", "title": "A"}, {"name": "b", "title": "B"}]
    disabled = {"b": {"name": "b", "title": "B", "disabled": "why"},
                "c": {"name": "c", "title": "C", "disabled": "gone"}}
    blocks, missing = generate.with_disabled(found, disabled)
    assert blocks == [{"name": "a", "title": "A"},
                      {"name": "b", "disabled": "why", "title": "B"},
                      {"name": "c", "title": "C", "disabled": "gone"}]
    assert missing == 1


def test_with_added_languages():
    """A languages entry written before that the generator didn't give,
    added by hand, is kept; for a code both map, the generated wins (#4022)."""
    found = [{"name": "a", "languages": {"zh": "zh_TW"}}, {"name": "b"}, {"name": "c"}]
    previous = {"a": {"name": "a", "languages": {"ch-CHS": "zh_CN", "zh": "zh_CN"}},
                "b": {"name": "b", "languages": {"pt-POR": "pt_BR"}}}
    assert generate.with_added_languages(found, previous) == [
        {"name": "a", "languages": {"ch-CHS": "zh_CN", "zh": "zh_TW"}},
        {"name": "b", "languages": {"pt-POR": "pt_BR"}},
        {"name": "c"}]


def test_forge_licensed():
    """Blocks without a licence take their repository's, unless written
    before with one not inferred; a GPL -only one is -or-later if the
    project says so, read once per repository; inferred and unread ones
    are marked (#4110)."""
    read = []

    def declared(url, ref):
        read.append((url, ref))
        if "broken" in url:
            raise FetchError(url + ": timed out", transient=True)
        return ["GPL-3.0-or-later"] if "later" in url else []
    blocks = [{"name": "own", "url": "https://github.com/o/own", "licence": "MIT"},
              {"name": "mit", "url": "https://github.com/o/mit"},
              {"name": "later-ui", "url": "https://github.com/o/later"},
              {"name": "later-docs", "url": "https://github.com/o/later.git"},
              {"name": "only", "url": "https://github.com/o/only"},
              {"name": "before", "url": "https://github.com/o/before"},
              {"name": "hand", "url": "https://github.com/o/hand"},
              {"name": "was-inferred", "url": "https://github.com/o/was-inferred"},
              {"name": "broken", "url": "https://github.com/o/broken"},
              {"name": "inferred", "url": "https://github.com/o/inferred"},
              {"name": "unread", "url": "https://github.com/o/unread"},
              {"name": "none", "url": "https://github.com/o/none"}]
    licences = {"github.com/o/own": "GPL-2.0-only", "github.com/o/mit": "MIT",
                "github.com/o/later": "GPL-3.0-only", "github.com/o/only": "GPL-3.0-only",
                "github.com/o/before": "GPL-2.0-only", "github.com/o/broken": "GPL-3.0-only",
                "github.com/o/hand": "MIT", "github.com/o/was-inferred": "MIT",
                "github.com/o/inferred": Inferred("Apache-2.0"), "github.com/o/unread": UNREAD}
    previous = {"before": {"licence": "GPL-2.0-or-later"}, "hand": {"licence": "Apache-2.0"},
                "was-inferred": {"licence": "BSD-3-Clause", "licence_inferred": True}}
    found = generate.forge_licensed(blocks, licences, previous, pause=0, declared=declared)
    assert [(b["name"], b.get("licence")) for b in found] == [
        ("own", "MIT"), ("mit", "MIT"), ("later-ui", "GPL-3.0-or-later"),
        ("later-docs", "GPL-3.0-or-later"), ("only", "GPL-3.0-only"),
        ("before", "GPL-2.0-or-later"), ("hand", "Apache-2.0"), ("was-inferred", "MIT"),
        ("broken", None), ("inferred", "Apache-2.0"),
        ("unread", None), ("none", None)]
    assert [b["name"] for b in found if b.get("licence_inferred")] == ["inferred"]
    # Declarations not read now: no licence, for the next run to read.
    assert [b["name"] for b in found if b.get("licence_unread")] == ["broken", "unread"]
    assert type(found[1]["licence"]) is str
    assert read == [("https://github.com/o/later", None), ("https://github.com/o/only", None),
                    ("https://github.com/o/broken", None)]


def test_with_hand_licences():
    """A licence set by hand is kept over an inferred one or none; one the
    forge detected replaces it, and a new inference an old one (#4053)."""
    inferred = {"licence": "GPL-3.0-only", "licence_inferred": True}
    found = [
        dict(name="detected", licence="MIT"),
        dict(name="detected-over-hand", licence="MIT"),
        dict(name="hand", title="Hand", files=["po/{lang}.po"], **inferred),
        dict(name="hand-over-none", title="None"),
        dict(name="checked", **inferred),
        dict(name="inferred-again", licence="GPL-2.0-only", licence_inferred=True),
        dict(name="inferred-before", title="Before"),
        dict(name="unread", title="Unread", licence_unread=True),
        dict(name="hand-unread", licence_unread=True),
        dict(name="new", **inferred)]
    previous = {"detected": dict(name="detected", **inferred),
                "detected-over-hand": {"name": "detected-over-hand", "licence": "Apache-2.0"},
                "hand": {"name": "hand", "licence": "GPL-3.0-or-later"},
                "hand-over-none": {"name": "hand-over-none", "licence": "MIT"},
                # Inferred, and the mark taken out once checked.
                "checked": {"name": "checked", "licence": "GPL-3.0-only"},
                "inferred-again": dict(name="inferred-again", **inferred),
                "inferred-before": dict(name="inferred-before", **inferred),
                "unread": dict(name="unread", **inferred),
                "hand-unread": {"name": "hand-unread", "licence": "MIT"}}
    assert generate.with_hand_licences(found, previous) == [
        {"name": "detected", "licence": "MIT"},
        {"name": "detected-over-hand", "licence": "MIT"},
        # In its place, unmarked.
        {"name": "hand", "title": "Hand", "files": ["po/{lang}.po"],
         "licence": "GPL-3.0-or-later"},
        {"name": "hand-over-none", "title": "None", "licence": "MIT"},
        {"name": "checked", "licence": "GPL-3.0-only"},
        {"name": "inferred-again", "licence": "GPL-2.0-only", "licence_inferred": True},
        # The file read gives none now: it changed, and the old inference goes.
        {"name": "inferred-before", "title": "Before"},
        # The file couldn't be read: the old inference stays, marked.
        {"name": "unread", "title": "Unread", "licence": "GPL-3.0-only",
         "licence_inferred": True},
        {"name": "hand-unread", "licence": "MIT"},
        dict(name="new", **inferred)]
    # Unread, with nothing before: just no licence.
    assert generate.with_hand_licences([{"name": "x", "licence_unread": True}], {}) == [
        {"name": "x"}]


def test_unchanged_licence_inferred():
    """A block whose licence is no longer, or now, inferred is checked again,
    not kept as written."""
    previous = {"w-app": {"name": "w-app", "title": "App", "url": "u", "files": ["po/{lang}.po"],
                          "licence": "MIT", "licence_inferred": True}}
    found = [{"name": "w-app", "title": "App", "source": "git", "url": "u",
              "files": ["po/{lang}.po"], "licence": "MIT"}]
    assert generate.unchanged(found, previous) == ([], found)


def test_changes():
    found = [{"name": "tx-new"}, {"name": "tx-kept"}, {"name": "tx-off", "disabled": "duplicate"}]
    new, gone = generate.changes(found, {"tx-kept", "tx-off", "tx-gone", "tx-off2"},
                                 {"tx-off": {}, "tx-off2": {}})
    # A disabled block is neither new nor gone, found again or not.
    assert ([block["name"] for block in new], gone) == (["tx-new"], ["tx-gone"])


def test_report():
    found = [{"name": "tx-app", "title": "app", "url": "https://git.example/app",
              "files": ["po/{lang}.po"]}, {"name": "tx-off", "disabled": "duplicates tool"}]
    text = generate.report(found, {"tx-old", "tx-off"}, {"tx-off": {"disabled": "duplicates tool"}},
                           "transifex_sources --prefix tx")
    assert text == (
        "Regenerated by `amagama-manage transifex_sources --prefix tx`: 1 new, 1 gone, 1 disabled.\n"
        "\n"
        "Keep a new candidate, or reject it with `disabled = \"<reason>\"`: a disabled block stays "
        "disabled when the file is regenerated.\n"
        "\n## New (1)\n\n- `tx-app`: app, https://git.example/app (po/{lang}.po)\n"
        "\n## Gone (1)\n\n- `tx-old`\n"
        "\n## Disabled (1)\n\n- `tx-off`: duplicates tool\n")


def test_report_gone_notes():
    """A gone block's notes follow its name (#4151)."""
    text = generate.report([], {"tx-old", "tx-other"}, {}, "c",
                           gone_notes={"tx-old": ["its files are gone", "also imported by `x`"]})
    assert "\n## Gone (2)\n\n- `tx-old`: its files are gone; also imported by `x`\n- `tx-other`\n" \
        in text


def test_report_nothing_changed():
    assert generate.report([{"name": "tx-app"}], {"tx-app"}, {}, "c").splitlines()[0] == \
        "Regenerated by `amagama-manage c`: 0 new, 0 gone, 0 disabled."


def test_report_note():
    assert generate.report([], set(), {}, "c", "Searched only some.").splitlines()[:4] == [
        "Regenerated by `amagama-manage c`: 0 new, 0 gone, 0 disabled.", "", "Searched only some.", ""]


class Clock(object):

    def __init__(self):
        self.now, self.slept = 100.0, []

    def monotonic(self):
        return self.now

    def sleep(self, seconds):
        self.slept.append(round(seconds, 3))
        self.now += seconds


def test_pacer(monkeypatch):
    clock = Clock()
    monkeypatch.setattr(generate, "time", clock)
    monkeypatch.setattr(generate.random, "uniform", lambda low, high: (low + high) / 2)
    pacer = generate.Pacer(2, 6)
    pacer.wait("https://forge.example/a")
    pacer.wait("https://other.example/b")
    pacer.wait("https://forge.example/c")
    clock.now += 1
    pacer.wait("https://forge.example/d")
    # A host's next request waits until a pause (here 4 s) after its last;
    # another host's doesn't, and time spent since counts.
    assert clock.slept == [4, 3]


def test_pacer_random(monkeypatch):
    clock = Clock()
    monkeypatch.setattr(generate, "time", clock)
    pacer = generate.Pacer(2, 6)
    for _ in range(20):
        pacer.wait("https://forge.example/")
    assert all(2 <= seconds <= 6 for seconds in clock.slept) and len(set(clock.slept)) > 1
    assert generate.Pacer.of(0).high == 0 and generate.Pacer.of(None).high == generate.PAUSE[1]


def test_unchanged():
    previous = {"w-app": {"name": "w-app", "title": "Old", "url": "u", "files": ["po/{lang}.po"],
                          "sparse": ["po/*.po"], "mirror": "m"},
                "w-tool": {"name": "w-tool", "title": "Tool", "url": "u2", "files": ["po/{lang}.po"]}}
    found = [{"name": "w-app", "title": "App", "source": "git", "url": "u", "files": ["po/{lang}.po"],
              "sparse": ["po/*.po"]},
             {"name": "w-tool", "title": "Tool", "source": "git", "url": "u2", "files": ["l10n/{lang}.po"]},
             {"name": "w-new", "title": "New", "source": "git", "url": "u3", "files": ["po/{lang}.po"]},
             {"name": "w-off", "title": "Off", "source": "git", "url": "u4", "files": ["po/{lang}.po"]}]
    kept, rest = generate.unchanged(found, previous, skip={"w-off"})
    # As written (its mirror kept), with the new title; a disabled one isn't checked.
    assert kept == [{"name": "w-app", "title": "App", "url": "u", "files": ["po/{lang}.po"],
                     "sparse": ["po/*.po"], "mirror": "m", "source": "git"}, found[3]]
    assert [block["name"] for block in rest] == ["w-tool", "w-new"]


def test_written(tmp_path):
    path = tmp_path / "w.toml"
    path.write_text('[defaults]\nsource = "git"\n\n'
                    + block("w-app", "git", url="https://git.example/app", files=["po/{lang}.po"])
                    + block("w-off", "git", url="https://git.example/off", files=["po/{lang}.po"],
                            disabled="duplicate")
                    + block("x-other", "git", url="https://git.example/x", files=["po/{lang}.po"]))
    found = generate.written(load_sources(str(path), disabled=True), "w")
    assert list(found) == ["w-app"]
    assert found["w-app"]["files"] == ["po/{lang}.po"]


def test_toml_generator(tmp_path):
    """The command that wrote the blocks, as a [generator] table that
    load_sources() leaves alone (#4104)."""
    text = generate.toml([{"name": "w-app", "title": "App", "url": "u", "files": ["po/{lang}.po"]}],
                         "Generated",
                         {"source": "git"}, ["weblate_sources", "https://w.example", "--docs", "*docs"])
    assert text.startswith('# Generated\n\n[generator]\ncommand = "weblate_sources"\n'
                           'arguments = ["https://w.example", "--docs", "*docs"]\n\n[defaults]\n')
    path = tmp_path / "w.toml"
    path.write_text(text)
    assert [b.name for b in load_sources(str(path))] == ["w-app"]


def test_report_held():
    """The repositories kept though the cuts would leave them out (#4153)."""
    text = generate.report([], set(), {}, "cmd", held={"https://x/b": "archived",
                                                       "https://x/a": "fewer than 100 stars"})
    assert ("## Kept, though new candidates like them would be left out (2)\n\n"
            "Their blocks stay while their files are there; disable one by hand if its "
            "project is no use any more.\n\n"
            "- https://x/a: fewer than 100 stars\n- https://x/b: archived\n") in text
    assert "Kept, though" not in generate.report([], set(), {}, "cmd")


def test_check_template_pattern(tmp_path):
    """A template that is a pattern, matched per file as the fetcher does,
    is read through the files it matches, not as one path (#4189)."""
    repo = tmp_path / "repo"
    files = {
        "core/src/composeResources/values/strings.xml":
            '<resources><string name="a">Save</string></resources>',
        "core/src/composeResources/values-af/strings.xml":
            '<resources><string name="a">Stoor</string></resources>',
        "app/src/composeResources/values/strings.xml":
            '<resources><string name="b">Open</string></resources>',
        "app/src/composeResources/values-af/strings.xml":
            '<resources><string name="b">Maak oop</string></resources>',
        "Core/Properties/Resources.resx": '<root><data name="a"><value>Save</value></data></root>',
        "Core/Properties/Resources.af.resx": '<root><data name="a"><value>Stoor</value></data></root>',
        "empty/one/values/strings.xml": "<resources></resources>",
        "empty/one/values-af/strings.xml": '<resources><string name="a">A</string></resources>',
        # A template with units, but not the one the translation pairs with.
        "unpaired/a/Resources.resx": '<root><data name="a"><value>Save</value></data></root>',
        "unpaired/b/Resources.af.resx": '<root><data name="a"><value>Stoor</value></data></root>',
        # Translations only where the block excludes them.
        "excluded/a/Resources.resx": '<root><data name="a"><value>Save</value></data></root>',
        "excluded/a/Resources.af.resx": '<root><data name="a"><value>Stoor</value></data></root>',
    }
    for name, text in files.items():
        (repo / name).parent.mkdir(parents=True, exist_ok=True)
        (repo / name).write_text(text, encoding="utf-8")
    subprocess.run(["sh", "-c", "git init -q -b main && git add . && git -c user.name=t "
                    "-c user.email=t@example.org commit -q -m l10n"], cwd=repo, check=True)
    url = repo.as_uri()
    blocks = [
        {"name": "compose", "url": url, "format": "compose",
         "files": ["**/composeResources/values-{lang}/strings.xml"],
         "template": "**/composeResources/values/strings.xml"},
        {"name": "resx", "url": url, "format": "resx", "files": ["**/Resources.{lang}.resx"],
         "template": "**/Resources.resx"},
        {"name": "empty", "url": url, "format": "android",
         "files": ["empty/*/values-{lang}/strings.xml"], "template": "empty/*/values/strings.xml"},
        {"name": "unpaired", "url": url, "format": "resx",
         "files": ["unpaired/*/Resources.{lang}.resx"], "template": "unpaired/*/Resources.resx"},
        {"name": "excluded", "url": url, "format": "resx",
         "files": ["excluded/*/Resources.{lang}.resx"], "template": "excluded/*/Resources.resx",
         "exclude": ["excluded/a/*"]},
    ]
    kept, problems = generate.check(blocks, pause=0)
    assert [b["name"] for b in kept] == ["compose", "resx"]
    assert problems == {"template has no units": 2, "no translations": 1}


def test_names_kept_renamed():
    """A renamed repository's blocks keep the names they had under its old
    URL (#4199)."""
    old = generate.identity("https://github.com/o/app-electron", None, "po/en.po", False, "MIT")
    names = generate.Names(previous={(old, ("po/{lang}.po",)): "mine"}, renamed={
        generate.normal_url("https://github.com/o/app"):
            {generate.normal_url("https://github.com/o/app-electron")}})
    new = generate.identity("https://github.com/o/app", None, "po/en.po", False, "MIT")
    assert names.kept(new, ["po/{lang}.po"]) == "mine"
    assert names.kept(new, ["other/{lang}.po"]) is None
    other = generate.identity("https://github.com/o/other", None, "po/en.po", False, "MIT")
    assert names.kept(other, ["po/{lang}.po"]) is None


def test_duplicates(tmp_path):
    """Blocks of two files reading the same files of one repository are
    found, each named once; one file's, or other files', aren't (#4198)."""
    (tmp_path / "sources.toml").write_text('include = ["a.toml", "b.toml"]\n' + block(
        "hand", "git", url="https://git.example/hand", files=["po/{lang}.po"]))
    (tmp_path / "a.toml").write_text("".join([
        # Its mask twice: named once.
        block("a-doc", "git", url="https://github.com/o/Doc.git",
              files=["web/{lang}.po", "web/{lang}.po"]),
        block("a-two", "git", url="https://git.example/two", files=["po/{lang}.po"]),
        # One file's two blocks reading the same files: not Discover's doing.
        block("a-two-help", "git", url="https://git.example/two", files=["po/{lang}.po"]),
        block("a-off", "git", url="https://git.example/off", files=["po/{lang}.po"])]))
    (tmp_path / "b.toml").write_text("".join([
        block("b-doc", "git", url="https://github.com/o/doc", files=["web/{lang}.po"]),
        block("b-two", "git", url="https://git.example/two", files=["other/{lang}.po"]),
        block("b-off", "git", url="https://git.example/off", files=["po/{lang}.po"],
              disabled="duplicates a-off")]))
    found = generate.duplicates(load_sources(str(tmp_path / "sources.toml"), disabled=True))
    assert found == [("github.com/o/doc", "web/{lang}.po", ["a-doc", "b-doc"])]


def test_ts_plural_without_forms_counted(tmp_path):
    """Discovery's count of translated units leaves out a TS plural with no
    forms, rather than stopping (#4244)."""
    path = tmp_path / "af.ts"
    path.write_text(
        '<?xml version="1.0"?><!DOCTYPE TS><TS version="2.1" language="af"><context>'
        '<name>C</name><message><source>Open</source><translation>Open</translation>'
        '</message><message numerus="yes"><source>%n file(s)</source>'
        '<translation></translation></message></context></TS>', encoding="utf-8")
    store = generate._store(str(tmp_path), "af.ts", None)
    assert generate._translated(store, False) == 1
    assert generate._has_translations(store, False)


def test_issue_summary():
    """The report issue lists each file's counts, not its report, which
    could take it past GitHub's limit (#4245)."""
    reports = [("weblate-xwiki", "Regenerated by `amagama-manage weblate_sources x`: 143 new, "
                "0 gone, 0 disabled.\n\n## New (143)\n\n- `a`\n"),
               ("crowdin-github", "Regenerating crowdin-github failed; see the workflow log.\n")]
    assert generate.issue_summary(reports, "https://run") == (
        "- `weblate-xwiki`: 143 new, 0 gone, 0 disabled.\n"
        "- `crowdin-github`: Regenerating crowdin-github failed; see the workflow log.\n\n"
        "Each file's full report is in [the run](https://run): its summary, and the file's "
        "`regenerated-<file>` artifact.\n")
