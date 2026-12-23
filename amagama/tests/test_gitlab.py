#
# Copyright (C) amaGama contributors.
#
# This file is part of amaGama. It is distributed under the GPL3 or
# later license. See the LICENSE file for a copy of the license and
# the AUTHORS.md file for copyright and authorship information.

"""GitLab.com candidates for discover_sources --forge gitlab."""

import base64
import http.client
import io
import json
import urllib.error

import pytest
from click.testing import CliRunner

from amagama.cli import manage
from amagama.licences import UNREAD, Inferred
from amagama.tests.test_linguas import repository  # noqa: F401 (fixture)
from amagama.tests.test_updater import block
from amagama.updater import discovery, gitlab
from amagama.updater.fetchers import FetchError
from amagama.updater.sources import load_sources


def project(number, path, stars=50, activity="2026-11-01T00:00:00Z", **settings):
    return dict({"id": number, "path_with_namespace": path, "web_url": "https://gitlab.com/" + path,
                 "star_count": stars, "last_activity_at": activity, "archived": False,
                 "default_branch": "main", "empty_repo": False}, **settings)


@pytest.mark.parametrize(("key", "spdx"), [
    ("mit", "MIT"), ("gpl-3.0", "GPL-3.0"), ("apache-2.0", "Apache-2.0"), ("other", None),
    (None, None), ("not-a-licence", None),
    # GitLab says "or later" with a plus.
    ("gpl-2.0+", "GPL-2.0-or-later"), ("lgpl-2.1+", "LGPL-2.1-or-later"), ("mit+", None)])
def test_spdx(key, spdx):
    assert gitlab.spdx(key) == spdx


def test_repository():
    found = gitlab.repository(project(1, "g/app", stars=30, forked_from_project={"id": 2},
                                      description="A mirror of https://git.example/app"), "gpl-3.0")
    assert found["url"] == "https://gitlab.com/g/app"
    assert (found["stargazerCount"], found["isFork"], found["isArchived"]) == (30, True, False)
    # GitLab's GPL-3.0 is GPL-3.0-only, as GitHub's is.
    assert discovery.licence(found) == "GPL-3.0-only"
    assert discovery.licence(gitlab.repository(project(1, "g/a"), "gpl-3.0+")) == "GPL-3.0-or-later"


def test_repository_unclassified():
    """A licence file GitLab couldn't classify is GitHub's NOASSERTION: kept,
    its licence inferred from its text (#4053)."""
    found = gitlab.repository(project(1, "g/a"), "other")
    assert found["licenseInfo"] == {"spdxId": "NOASSERTION"}
    assert discovery.licence(found) is None
    kept, skipped = discovery.select({"a": found}, 25, None)
    assert len(kept) == 1 and skipped == {}
    found = gitlab.repository(project(1, "g/a"), "other", "LGPL-2.1-only")
    assert discovery.licence(found) == "LGPL-2.1-only"
    assert isinstance(discovery.licence(found), Inferred)
    # Read, and none inferred.
    assert discovery.licence(gitlab.repository(project(1, "g/a"), "other", "")) is None
    # One that couldn't be read.
    found = gitlab.repository(project(1, "g/a"), "other", licence_unread=True)
    assert discovery.licence(found) is UNREAD
    # None at all is still left out.
    _, skipped = discovery.select({"b": gitlab.repository(project(2, "g/b"))}, 25, None)
    assert skipped == {("repositories", "no licence file"): 1}


class Lab(gitlab.GitLab):
    """A GitLab answering from pages {(path, params as a tuple): JSON}."""

    def __init__(self, pages, cache_path=None):
        super(Lab, self).__init__("tok", cache_path, pause=0)
        self.pages, self.asked, self.params = pages, [], []

    def get(self, endpoint, **params):
        key = (endpoint, params.get("path"), params.get("page"))
        self.asked.append(key)
        self.params.append((endpoint, params))
        return self.pages.get(key)


def test_projects_stop_below_min_stars():
    first = [project(n, "g/p%d" % n, stars=200 - n) for n in range(100)]
    second = [project(100 + n, "g/q%d" % n, stars=90 - n) for n in range(100)]
    lab = Lab({("projects", None, 1): first, ("projects", None, 2): second,
               ("projects", None, 3): []})
    found = lab.projects(min_stars=50)
    assert len(found) == 100 + 41
    # The second page went below 50 stars: no third is asked for.
    assert [page for _, _, page in lab.asked] == [1, 2]


def test_projects_stop_at_gitlab_limit(monkeypatch):
    monkeypatch.setattr(gitlab, "MAX_PAGES", 2)
    full = [project(n, "g/p%d" % n, stars=500) for n in range(100)]
    lab = Lab({("projects", None, 1): full, ("projects", None, 2): full})
    assert len(lab.projects(min_stars=1)) == 200 and lab.truncated
    # Page 3 is past the limit: not asked for.
    assert [page for _, _, page in lab.asked] == [1, 2]


def test_has_config(tmp_path):
    app, tool, empty = project(1, "g/app"), project(2, "g/tool"), project(3, "g/e", empty_repo=True)
    pages = {("projects/1/repository/tree", None, 1): [{"name": "crowdin.yml"}, {"name": "po"}],
             ("projects/1/repository/tree", "po", 1): [{"name": "LINGUAS"}, {"name": "af.po"}],
             ("projects/2/repository/tree", None, 1): [{"name": "po"}],
             ("projects/2/repository/tree", "po", 1): [{"name": "af.po"}]}
    cache = tmp_path / "gitlab.json"
    lab = Lab(pages, str(cache))
    assert lab.has_config(app, "crowdin") and lab.has_config(app, "linguas")
    assert not lab.has_config(tool, "crowdin") and not lab.has_config(tool, "linguas")
    assert not lab.has_config(empty, "linguas")
    assert lab.has_config(app, "linguas")
    # Each listing once, and none for an empty repository.
    assert len(lab.asked) == 4
    lab.save()
    # A later run reads the cache, until the project changes.
    again = Lab(pages, str(cache))
    assert again.has_config(app, "crowdin") and again.asked == []
    assert again.has_config(dict(app, last_activity_at="2026-11-20T00:00:00Z"), "crowdin")
    assert len(again.asked) == 1


def test_names_pages():
    first = [{"name": "file%03d" % n} for n in range(100)]
    lab = Lab({("projects/1/repository/tree", None, 1): first,
               ("projects/1/repository/tree", None, 2): [{"name": "crowdin.yml"}]})
    # The configuration is on the second page of a big top level.
    assert lab.has_config(project(1, "g/app"), "crowdin")
    assert [page for _, _, page in lab.asked] == [1, 2]


def test_licence_key():
    lab = Lab({("projects/1", None, None): {"id": 1, "license": {"key": "mit"}},
               ("projects/2", None, None): {"id": 2, "license": None}})
    assert lab.licence_key(project(1, "g/app")) == "mit"
    assert lab.licence_key(project(2, "g/tool")) is None


def test_licensed():
    """A project's stats with its licence: GitLab's key, else inferred from
    its file, else unread, said so (#4110)."""
    gpl = "GNU GENERAL PUBLIC LICENSE\nVersion 3, 29 June 2007\n"
    lab = Lab({("projects/1", None, None): {"id": 1, "license": {"key": "mit"}},
               ("projects/2", None, None): {
                   "id": 2, "license": {"key": "other"},
                   "license_url": "https://gitlab.com/g/b/-/blob/main/COPYING"},
               ("projects/2/repository/files/COPYING", None, None): {
                   "content": base64.b64encode(gpl.encode("utf-8")).decode("ascii")},
               ("projects/3", None, None): {
                   "id": 3, "license": {"key": "other"},
                   "license_url": "https://gitlab.com/g/c/-/blob/main/COPYING"}})
    logged = []
    found = [discovery.licence(gitlab.licensed(lab, project(number, path), logged.append))
             for number, path in ((1, "g/a"), (2, "g/b"), (3, "g/c"))]
    assert found == ["MIT", "GPL-3.0-only", ""]
    assert isinstance(found[1], Inferred) and found[2] is UNREAD
    assert len(logged) == 1 and logged[0].startswith("Licence file of https://gitlab.com/g/c not read")


def test_inferred_licence(tmp_path):
    text = "GNU GENERAL PUBLIC LICENSE\nVersion 3, 29 June 2007\n"

    def encoded(text):
        return {"content": base64.b64encode(text.encode("utf-8")).decode("ascii")}
    pages = {("projects/1", None, None): {
                 "id": 1, "license": {"key": "other"},
                 "license_url": "https://gitlab.com/g/app/-/blob/main/doc/COPYING%20GPL"},
             ("projects/1/repository/files/doc%2FCOPYING%20GPL", None, None): encoded(text),
             ("projects/5", None, None): {"id": 5, "license_url": "https://gitlab.com/g/x/-/blob/main/C"},
             ("projects/5/repository/files/C", None, None): encoded("All rights reserved."),
             # Not on the default branch, no file, an empty one, one not base64.
             ("projects/2", None, None): {
                 "id": 2, "license_url": "https://gitlab.com/g/tool/-/blob/old/COPYING"},
             ("projects/3", None, None): {"id": 3, "license_url": None},
             ("projects/4", None, None): {"id": 4, "license_url": "https://gitlab.com/g/e/-/blob/main/E"},
             ("projects/4/repository/files/E", None, None): {"content": ""},
             ("projects/6", None, None): {"id": 6, "license_url": "https://gitlab.com/g/b/-/blob/main/B"},
             ("projects/6/repository/files/B", None, None): {"content": "a"}}
    cache = tmp_path / "gitlab.json"
    lab = Lab(pages, str(cache))
    app = project(1, "g/app")
    assert lab.licence_key(app) == "other"
    assert lab.inferred_licence(app) == "GPL-3.0-only"
    # One request for the project, for its key and its file's URL both.
    assert lab.asked == [("projects/1", None, None),
                         ("projects/1/repository/files/doc%2FCOPYING%20GPL", None, None)]
    # The file as it is on the default branch.
    assert lab.params[1] == ("projects/1/repository/files/doc%2FCOPYING%20GPL", {"ref": "main"})
    # Read, it gives none.
    assert lab.inferred_licence(project(5, "g/x")) == ""
    # Not read: not kept, so asked again next time.
    for number in (2, 3, 4, 6):
        with pytest.raises(FetchError):
            lab.inferred_licence(project(number, "g/p%d" % number))
    assert "6:2026-11-01T00:00:00Z" not in lab.cache[gitlab.INFERRED]
    lab.save()
    # Kept until the project changes, the licence and not the file's text.
    assert "29 June 2007" not in cache.read_text()
    again = Lab(pages, str(cache))
    assert again.inferred_licence(app) == "GPL-3.0-only" and again.asked == []
    # A new activity's entry replaces the old one's.
    again.inferred_licence(dict(app, last_activity_at="2026-12-01T00:00:00Z"))
    assert list(again.cache[gitlab.INFERRED]) == ["5:2026-11-01T00:00:00Z",
                                                      "1:2026-12-01T00:00:00Z"]


def test_cache_drops_inferences_under_other_rules(tmp_path):
    """Inferences made under other rules than infer_licence()'s now are made
    again (#4053)."""
    cache = tmp_path / "gitlab.json"
    cache.write_text('{"inferred-licences-0": {"1:x": ""}, "%s": {"2:y": "MIT"}}'
                     % gitlab.INFERRED)
    lab = Lab({}, str(cache))
    assert "inferred-licences-0" not in lab.cache and lab.cache[gitlab.INFERRED] == {"2:y": "MIT"}


def test_cache_drops_old_licence_keys(tmp_path):
    cache = tmp_path / "gitlab.json"
    cache.write_text('{"licences": {"1:x": "mit"}, "names": {"1:x": ["po"]}}')
    assert gitlab.GitLab("tok", str(cache), pause=0).cache == {"names": {"1:x": ["po"]}}


class Response(io.BytesIO):

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()


def test_get(monkeypatch, pauses):
    requests, answers = [], [
        urllib.error.HTTPError("u", 429, "limited", http.client.HTTPMessage(), None),
        Response(b'[{"id": 1}]')]

    def urlopen(request, timeout):
        requests.append(request)
        answer = answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer
    monkeypatch.setattr(gitlab, "urlopen", urlopen)
    lab = gitlab.GitLab("tok", pause=0)
    assert lab.get("projects", page=1) == [{"id": 1}]
    assert requests[0].get_header("Private-token") == "tok"
    # Without a token: public projects only, no header (#3481).
    answers.append(Response(b'[]'))
    gitlab.GitLab(None, pause=0).get("projects", page=2)
    assert requests[-1].get_header("Private-token") is None
    assert requests[0].full_url == "https://gitlab.com/api/v4/projects?page=1"
    # The 429 waited and was tried again.
    assert len(pauses) == 1

    # A directory's listing passes its path as a parameter.
    monkeypatch.setattr(gitlab, "urlopen",
                        lambda request, timeout: requests.append(request) or Response(
                            b'[{"name": "LINGUAS"}]'))
    assert lab.names(project(1, "g/app"), "po") == ["LINGUAS"]
    assert requests[-1].full_url.endswith("/projects/1/repository/tree?page=1&per_page=100&path=po")

    def missing(request, timeout):
        raise urllib.error.HTTPError("u", 404, "missing", http.client.HTTPMessage(), None)
    monkeypatch.setattr(gitlab, "urlopen", missing)
    assert lab.get("projects/9") is None

    def forbidden(request, timeout):
        raise urllib.error.HTTPError("u", 403, "forbidden", http.client.HTTPMessage(), None)
    monkeypatch.setattr(gitlab, "urlopen", forbidden)
    with pytest.raises(FetchError, match="403"):
        lab.get("projects")


def command_lab(monkeypatch, projects, configs, licences, single=None, inferred=None):
    monkeypatch.setattr(gitlab.GitLab, "projects", lambda self, min_stars: projects)
    monkeypatch.setattr(gitlab.GitLab, "project", lambda self, path: (single or {}).get(path))
    monkeypatch.setattr(gitlab.GitLab, "has_config",
                        lambda self, found, signal: found["web_url"] in configs)
    monkeypatch.setattr(gitlab.GitLab, "licence_key",
                        lambda self, found: licences.get(found["web_url"]))

    def inferred_licence(self, found):
        licence = (inferred or {})[found["web_url"]]
        if isinstance(licence, Exception):
            raise licence
        return licence
    monkeypatch.setattr(gitlab.GitLab, "inferred_licence", inferred_licence)


def test_get_errors(monkeypatch, pauses):
    answers = [urllib.error.URLError(ConnectionResetError("reset")), Response(b"<html>")]

    def urlopen(request, timeout):
        answer = answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer
    monkeypatch.setattr(gitlab, "urlopen", urlopen)
    # A dropped connection is tried again; a page that isn't JSON isn't.
    with pytest.raises(FetchError, match="Expecting value") as error:
        gitlab.GitLab("tok", pause=0).get("projects")
    assert not error.value.transient
    assert len(pauses) == 1


def test_project_path(monkeypatch):
    asked = []
    monkeypatch.setattr(gitlab.GitLab, "get", lambda self, endpoint, **params: asked.append(
        endpoint) or {"id": 1})
    assert gitlab.GitLab("tok").project("g/sub group/app") == {"id": 1}
    assert asked == ["projects/g%2Fsub%20group%2Fapp"]


def test_command(amagama_config, repository, tmp_path, monkeypatch):  # noqa: F811
    amagama_config(UPDATER_SOURCES=str(tmp_path / "missing.toml"),
                   UPDATER_CACHE_DIR=str(tmp_path / "cache"))
    monkeypatch.setenv("GITLAB_TOKEN", "t")
    app = dict(project(1, "g/app", stars=60), web_url=repository.as_uri())
    command_lab(monkeypatch, [app, project(2, "g/plain"), project(3, "g/old", archived=True),
                              project(4, "g/closed")],
                configs={repository.as_uri(), "https://gitlab.com/g/closed"},
                licences={repository.as_uri(): "gpl-2.0"})
    output = tmp_path / "linguas-gitlab.toml"
    result = CliRunner().invoke(manage, (
        "discover_sources", "linguas", "--forge", "gitlab", "--prefix", "linguas-gitlab",
        "--min-stars", "25", "--pushed-since", "2025-01-01", "--min-units", "2",
        "--output", str(output)))
    assert result.exit_code == 0, result.output
    assert "4 projects with at least 25 stars." in result.output
    assert "Skipped 1 repositories: archived." in result.output
    assert "Skipped 1 repositories: no linguas configuration where it's looked for." \
        in result.output
    assert "Skipped 1 repositories: no licence file." in result.output
    assert output.read_text().startswith(
        "# Generated by: amagama-manage discover_sources linguas --forge gitlab "
        "--prefix linguas-gitlab --min-stars 25 --pushed-since 2025-01-01 --min-units 2 ")
    [found] = load_sources(str(output))
    assert (found.name, found.licence) == ("linguas-gitlab-repo", "GPL-2.0-only")


def test_command_infers_licence(amagama_config, repository, tmp_path, monkeypatch):  # noqa: F811
    amagama_config(UPDATER_SOURCES=str(tmp_path / "missing.toml"),
                   UPDATER_CACHE_DIR=str(tmp_path / "cache"))
    monkeypatch.setenv("GITLAB_TOKEN", "t")
    app = dict(project(1, "g/app", stars=60), web_url=repository.as_uri())
    command_lab(monkeypatch, [app], configs={repository.as_uri()},
                licences={repository.as_uri(): "other"},
                inferred={repository.as_uri(): "MPL-2.0"})
    output = tmp_path / "linguas-gitlab.toml"
    result = CliRunner().invoke(manage, (
        "discover_sources", "linguas", "--forge", "gitlab", "--prefix", "linguas-gitlab",
        "--min-stars", "25", "--min-units", "2", "--output", str(output)))
    assert result.exit_code == 0, result.output
    [found] = load_sources(str(output))
    assert (found.licence, found.licence_inferred) == ("MPL-2.0", True)


def test_command_licence_unread(amagama_config, repository, tmp_path, monkeypatch):  # noqa: F811
    """A licence file that couldn't be read keeps the licence inferred before."""
    sources = tmp_path / "sources.toml"
    sources.write_text('include = ["linguas-gitlab.toml"]\n')
    output = tmp_path / "linguas-gitlab.toml"
    output.write_text('[[block]]\nname = "linguas-gitlab-repo"\ntitle = "repo"\nsource = "git"\n'
                      'url = "%s"\nfiles = ["po/{lang}.po"]\nlicence = "MPL-2.0"\n'
                      'licence_inferred = true\n' % repository.as_uri())
    amagama_config(UPDATER_SOURCES=str(sources), UPDATER_CACHE_DIR=str(tmp_path / "cache"))
    monkeypatch.setenv("GITLAB_TOKEN", "t")
    app = dict(project(1, "g/app", stars=60), web_url=repository.as_uri())
    command_lab(monkeypatch, [app], configs={repository.as_uri()},
                licences={repository.as_uri(): "other"},
                inferred={repository.as_uri(): FetchError("timed out", transient=True)})
    result = CliRunner().invoke(manage, (
        "discover_sources", "linguas", "--forge", "gitlab", "--prefix", "linguas-gitlab",
        "--min-stars", "25", "--min-units", "2", "--output", str(output)))
    assert result.exit_code == 0, result.output
    assert "Licence file of %s not read: timed out" % repository.as_uri() in result.output
    [found] = load_sources(str(output))
    assert (found.name, found.licence, found.licence_inferred) == (
        "linguas-gitlab-repo", "MPL-2.0", True)


def test_command_rereads_regenerated(amagama_config, tmp_path, monkeypatch):
    sources = tmp_path / "sources.toml"
    sources.write_text(block("linguas-gitlab-few", "git", url="https://gitlab.com/g/few",
                             files=["po/{lang}.po"]))
    amagama_config(UPDATER_SOURCES=str(sources), UPDATER_CACHE_DIR=str(tmp_path / "cache"))
    monkeypatch.setenv("GITLAB_TOKEN", "t")
    looked_up = []

    def lookup(self, path):
        looked_up.append(path)
        return project(5, "g/few", stars=3)
    command_lab(monkeypatch, [], configs=set(), licences={})
    monkeypatch.setattr(gitlab.GitLab, "project", lookup)
    result = CliRunner().invoke(manage, (
        "discover_sources", "linguas", "--forge", "gitlab", "--prefix", "linguas-gitlab",
        "--min-stars", "25", "--output", str(tmp_path / "out.toml")))
    assert result.exit_code == 0, result.output
    # A block being regenerated is looked up though it has too few stars now,
    # and kept past the cut (#4153), but dropped with its configuration gone.
    assert looked_up == ["g/few"]
    assert "0 projects with at least 25 stars, and 1 more from the blocks being regenerated." \
        in result.output
    assert "Skipped 1 repositories: no linguas configuration where it's looked for." \
        in result.output
    assert "fewer than 25 stars" not in result.output
    assert "Kept 1 repositories" not in result.output
    assert "linguas-gitlab-few" not in (tmp_path / "out.toml").read_text()


def test_command_drops_gone_project(amagama_config, tmp_path, monkeypatch):
    sources = tmp_path / "sources.toml"
    sources.write_text(block("gitlab-linguas-gone", "git", url="https://gitlab.com/g/gone",
                             files=["po/{lang}.po"]))
    amagama_config(UPDATER_SOURCES=str(sources), UPDATER_CACHE_DIR=str(tmp_path / "cache"))
    monkeypatch.setenv("GITLAB_TOKEN", "t")
    command_lab(monkeypatch, [], configs=set(), licences={})
    output = tmp_path / "out.toml"
    result = CliRunner().invoke(manage, (
        "discover_sources", "linguas", "--forge", "gitlab", "--prefix", "gitlab-linguas",
        "--min-stars", "25", "--output", str(output)))
    assert result.exit_code == 0, result.output
    # Deleted or made private: its block goes.
    assert "gitlab-linguas-gone" not in output.read_text()
    assert "Kept" not in result.output


def test_command_out_of_time(amagama_config, tmp_path, monkeypatch):
    sources = tmp_path / "sources.toml"
    sources.write_text('include = ["linguas-gitlab.toml"]\n')
    # A generated file's, not one kept by hand (#4169).
    (tmp_path / "linguas-gitlab.toml").write_text(
        "# Generated by: amagama-manage discover_sources linguas\n\n"
        + block("gitlab-linguas-app", "git", url="https://gitlab.com/g/app",
                files=["po/{lang}.po"]))
    amagama_config(UPDATER_SOURCES=str(sources), UPDATER_CACHE_DIR=str(tmp_path / "cache"))
    monkeypatch.setenv("GITLAB_TOKEN", "t")
    command_lab(monkeypatch, [project(1, "g/app", stars=60)],
                configs={"https://gitlab.com/g/app"}, licences={})
    output = tmp_path / "out.toml"
    report = tmp_path / "report.md"
    result = CliRunner().invoke(manage, (
        "discover_sources", "linguas", "--forge", "gitlab", "--prefix", "gitlab-linguas",
        "--min-stars", "25", "--search-minutes", "0.000001", "--output", str(output),
        "--report", str(report)))
    assert result.exit_code == 0, result.output
    assert "Out of time: 1 projects not read." in result.output
    # Not read, so its block is kept as it was.
    assert "Kept 1 blocks whose repositories weren't read: gitlab-linguas-app." in result.output
    assert 'name = "gitlab-linguas-app"' in output.read_text()
    assert "Not every project was read this run" in report.read_text()


@pytest.mark.parametrize(("arguments", "error"), [
    ((), "set GITLAB_TOKEN"),
    (("--bot-prs-days", "7"), "no translation bot's pull requests on GitLab")])
def test_command_usage(amagama_config, tmp_path, monkeypatch, arguments, error):
    amagama_config(UPDATER_SOURCES=str(tmp_path / "missing.toml"))
    if arguments:
        monkeypatch.setenv("GITLAB_TOKEN", "t")
    else:
        monkeypatch.delenv("GITLAB_TOKEN", raising=False)
    result = CliRunner().invoke(manage, ("discover_sources", "crowdin", "--forge", "gitlab",
                                         "--prefix", "crowdin-gitlab") + arguments)
    assert result.exit_code == 2
    assert error in result.output


def test_cache_survives_bad_file(tmp_path):
    cache = tmp_path / "gitlab.json"
    cache.write_text("{not json")
    lab = gitlab.GitLab("tok", str(cache), pause=0)
    assert lab.cache == {}
    lab.cache["names"] = {"1:x": ["po"]}
    lab.save()
    assert json.loads(cache.read_text()) == {"names": {"1:x": ["po"]}}


def test_licence_file_without_link():
    """A licence GitLab can't classify and links no file for is read from
    the first licence file at the top, else in licenses/ (#4197)."""
    gpl = "GNU GENERAL PUBLIC LICENSE\nVersion 3, 29 June 2007\n"

    def encoded(text):
        return {"content": base64.b64encode(text.encode("utf-8")).decode("ascii")}

    def listed(names):
        # A name ending in / is a directory's.
        return [{"name": n.rstrip("/"), "type": "tree" if n.endswith("/") else "blob"}
                for n in names]
    pages = {}
    for number, top, inside, path in (
            (1, ["README.md", "licenses/", "src/"], ["LICENSE"], "licenses%2FLICENSE"),
            (2, ["COPYING.md", "NOTICE", "licenses/"], ["LICENSE"], "COPYING.md"),
            (3, ["LICENSE/", "NOTICE", "readme"], None, "NOTICE"),
            (4, ["README.md", "LICENSES/"], ["GPL-3.0.txt", "license.txt"],
             "LICENSES%2Flicense.txt")):
        pages["projects/%d" % number, None, None] = {"id": number, "license": {"key": "other"}}
        pages["projects/%d/repository/tree" % number, None, 1] = listed(top)
        if inside:
            directory = "LICENSES" if number == 4 else "licenses"
            pages["projects/%d/repository/tree" % number, directory, 1] = listed(inside)
        pages["projects/%d/repository/files/%s" % (number, path), None, None] = encoded(gpl)
    pages["projects/5", None, None] = {"id": 5, "license": {"key": "other"}}
    pages["projects/5/repository/tree", None, 1] = listed(["README.md"])
    # Not base64: unread, not kept as read.
    pages["projects/7", None, None] = {"id": 7, "license": {"key": "other"}}
    pages["projects/7/repository/tree", None, 1] = listed(["COPYING"])
    pages["projects/7/repository/files/COPYING", None, None] = {"content": "R1BM*IHYz"}
    lab = Lab(pages)
    for number in (1, 2, 3, 4):
        assert lab.inferred_licence(project(number, "g/p%d" % number)) == "GPL-3.0-only", number
    with pytest.raises(FetchError, match="no licence file on main"):
        lab.inferred_licence(project(5, "g/p5"))
    with pytest.raises(FetchError, match="licence file not read"):
        lab.inferred_licence(project(7, "g/p7"))
    assert not any(key.startswith("7:") for key in lab.cache.get(gitlab.INFERRED, {}))


def test_licensed_without_inference():
    """Stats for a cut read no licence file (#4197)."""
    lab = Lab({("projects/2", None, None): {
        "id": 2, "license": {"key": "other"},
        "license_url": "https://gitlab.com/g/b/-/blob/main/COPYING"}})
    found = gitlab.licensed(lab, project(2, "g/b"), infer=False)
    assert found["licenseInfo"] == {"spdxId": discovery.UNCLASSIFIED}
    assert "inferredLicence" not in found and "licenceUnread" not in found
    assert lab.asked == [("projects/2", None, None)]
