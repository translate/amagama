#
# Copyright (C) amaGama contributors.
#
# This file is part of amaGama. It is distributed under the GPL3 or
# later license. See the LICENSE file for a copy of the license and
# the AUTHORS.md file for copyright and authorship information.


"""Candidate repositories on GitLab.com for discover_sources.

GitLab.com has no code search across projects, so its public projects are
listed by stars and each one's top-level files show whether it commits a
signal's configuration (LINGUAS in po/). Configurations kept deeper in a
repository are missed. A project's listings and licence are cached by its
last activity, so a run of every signal reads each project once.
"""

import base64
import json
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request

import spdx_license_list

from amagama.licences import INFERENCE, infer_licence
from amagama.updater import discovery
from amagama.updater.fetchers import (TIMEOUT, USER_AGENT, FetchError, TRANSIENT_STATUSES, retrying,
                                      urlopen)

API = "https://gitlab.com/api/v4"
HOST = "gitlab.com"

# The top-level names that show each signal's configuration.
TOP_LEVEL = {
    "crowdin": {"crowdin.yml", "crowdin.yaml", ".crowdin.yml"},
    "l10n-toml": {"l10n.toml"},
    "lingui": {"lingui.config.js", "lingui.config.ts", ".linguirc"},
    "inlang": {"project.inlang"},
    "transifex": {".tx"},
    "weblate": {".weblate"},
    "localazy": {"localazy.json"},
    "phrase": {".phrase.yml", ".phrase.yaml", ".phraseapp.yml", ".phraseapp.yaml"},
}
# The pages of 100 GitLab lists projects by offset.
MAX_PAGES = 500

# A signal whose file is in a directory: (directory, file).
INSIDE = {"linguas": ("po", "LINGUAS")}


def spdx(key):
    """The SPDX id of a GitLab licence key ("gpl-3.0", "mit"), or None.
    GitLab's "gpl-2.0+" is SPDX's deprecated GPL-2.0+: GPL-2.0-or-later."""
    if not key or key == "other":
        return None
    later = key.endswith("+")
    key = key.removesuffix("+").lower()
    for spdx_id in spdx_license_list.LICENSES:
        if spdx_id.lower() == key:
            if later and spdx_id + "-or-later" in spdx_license_list.LICENSES:
                return spdx_id + "-or-later"
            return None if later else spdx_id
    return None


# GitLab's key of a licence file it couldn't classify.
OTHER = "other"
# Where a licence file is looked for when GitLab links none, in this order
# (#4197): the names, without case, start with one of LICENCE_NAMES.
LICENCE_DIRECTORIES = (None, "licenses", "LICENSES")
LICENCE_NAMES = ("license", "licence", "copying", "notice")


def repository(project, licence_key=None, inferred=None, licence_unread=False):
    """A project's stats in the shape discovery.select() and licence() read:
    a licence file GitLab couldn't classify is GitHub's NOASSERTION, and
    inferred the licence read in it ("" for none), if read; licence_unread
    if it couldn't be."""
    found = {
        "url": project["web_url"],
        "stargazerCount": project.get("star_count", 0),
        "isArchived": bool(project.get("archived")),
        "isFork": bool(project.get("forked_from_project")),
        # GitLab gives no push date: activity, which issues count too.
        "pushedAt": project.get("last_activity_at"),
        "description": project.get("description"),
        "hasIssuesEnabled": project.get("issues_enabled", True),
        "licenseInfo": {"spdxId": discovery.UNCLASSIFIED if licence_key == OTHER
                        else spdx(licence_key)},
    }
    if inferred is not None:
        found["inferredLicence"] = inferred
    if licence_unread:
        found["licenceUnread"] = True
    return found


# The cache table of inferred licences, by the rules they were made under.
INFERRED = "inferred-licences-%d" % INFERENCE


def licensed(lab, project, log=None, infer=True):
    """repository() of project with its licence: GitLab's key for it, and
    where GitLab couldn't classify the licence file, the licence inferred
    from its text; if that can't be read, licence_unread, and log, if given,
    is told (#4110). Without infer the file isn't read, for stats that need
    no licence (#4197)."""
    licence_key = lab.licence_key(project)
    inferred, licence_unread = None, False
    if licence_key == OTHER and infer:
        try:
            inferred = lab.inferred_licence(project)
        except FetchError as e:
            if log:
                log("Licence file of %s not read: %s" % (project["web_url"], e))
            licence_unread = True
    return repository(project, licence_key, inferred, licence_unread)


class GitLab(object):
    """GitLab.com's API with a token, requests pause seconds apart; cache_path
    is a JSON file of listings and licences kept between runs."""

    def __init__(self, token, cache_path=None, pause=0.5):
        self.token = token
        self.pause = pause
        # Whether projects() stopped at the end of what GitLab lists.
        self.truncated = False
        self.cache_path = cache_path
        self.cache = {}
        if cache_path and os.path.exists(cache_path):
            try:
                with open(cache_path, encoding="utf-8") as f:
                    self.cache = json.load(f)
            except (OSError, ValueError):
                self.cache = {}
        # Only keys, before licence() kept the licence file's URL too; and
        # inferences made under other rules than infer_licence()'s now.
        self.cache.pop("licences", None)
        for kind in [kind for kind in self.cache if kind.startswith("inferred-licences")
                     and kind != INFERRED]:
            del self.cache[kind]

    def save(self):
        if self.cache_path:
            os.makedirs(os.path.dirname(self.cache_path) or ".", exist_ok=True)
            with open(self.cache_path + ".new", "w", encoding="utf-8") as f:
                json.dump(self.cache, f)
            os.replace(self.cache_path + ".new", self.cache_path)

    def get(self, endpoint, **params):
        """An API request's JSON, or None for 404; transient errors are tried
        again (fetchers.retrying)."""
        url = "%s/%s?%s" % (API, endpoint, urllib.parse.urlencode(params))
        # Without a token, public projects only (#3481).
        headers = {"User-Agent": USER_AGENT}
        if self.token:
            headers["PRIVATE-TOKEN"] = self.token
        request = urllib.request.Request(url, headers=headers)

        def attempt():
            time.sleep(self.pause)
            try:
                with urlopen(request, timeout=TIMEOUT) as response:
                    return json.loads(response.read().decode("utf-8"))
            except urllib.error.HTTPError as e:
                if e.code == 404:
                    return None
                raise FetchError("%s/%s: %s" % (API, endpoint, e), e.code, e.headers or {},
                                 e.code in TRANSIENT_STATUSES)
            except (urllib.error.URLError, OSError) as e:
                raise FetchError("%s/%s: %s" % (API, endpoint, e), transient=True)
            except ValueError as e:
                raise FetchError("%s/%s: %s" % (API, endpoint, e))
        return retrying(HOST, attempt)

    def projects(self, min_stars):
        """Public projects with at least min_stars, most stars first."""
        found = []
        # GitLab pages a listing by offset up to 50,000 projects only.
        for page in range(1, MAX_PAGES + 1):
            batch = self.get("projects", visibility="public", order_by="star_count",
                             sort="desc", per_page=100, page=page) or []
            found += [project for project in batch if project.get("star_count", 0) >= min_stars]
            if len(batch) < 100 or batch[-1].get("star_count", 0) < min_stars:
                return found
        self.truncated = True
        return found

    def project(self, path):
        """A project by its path ("group/name"), or None."""
        return self.get("projects/%s" % urllib.parse.quote(path, safe=""))

    def _cached(self, kind, project, compute):
        """compute()'s result for project, kept until its next activity: an
        entry for its earlier activity is dropped, so the cache doesn't
        grow. One that raises isn't kept."""
        key = "%s:%s" % (project["id"], project.get("last_activity_at"))
        table = self.cache.setdefault(kind, {})
        if key not in table:
            value = compute()
            for old in [old for old in table if old.split(":", 1)[0] == str(project["id"])]:
                del table[old]
            table[key] = value
        return table[key]

    def names(self, project, directory=None, files=False):
        """The names at the top of a project's default branch, or in
        directory; with files, only those of files, not directories."""
        if project.get("empty_repo") or not project.get("default_branch"):
            return []
        params = {"per_page": 100}
        if directory:
            params["path"] = directory

        def listing():
            names = []
            for page in range(1, 1000):
                batch = self.get("projects/%d/repository/tree" % project["id"], page=page,
                                 **params) or []
                names += [item["name"] for item in batch
                          if not files or item.get("type") == "blob"]
                if len(batch) < 100:
                    break
            return sorted(names)
        kind = "files" if files else "names"
        return self._cached(kind if directory is None else kind + "/" + directory, project,
                            listing)

    def has_config(self, project, signal):
        """Whether a project commits signal's configuration where it's looked for."""
        if signal in INSIDE:
            directory, name = INSIDE[signal]
            return directory in self.names(project) and name in self.names(project, directory)
        return bool(TOP_LEVEL[signal] & set(self.names(project)))

    def _licence(self, project):
        """The project's licence and licence file URL, as GitLab gives them
        ({"key", "url"}): one request, for licence_key() and
        inferred_licence() both."""
        def read():
            found = self.get("projects/%d" % project["id"], license="true") or {}
            return {"key": (found.get("license") or {}).get("key"),
                    "url": found.get("license_url")}
        return self._cached("licence", project, read)

    def licence_file(self, project):
        """The path of the project's licence file on its default branch, for
        one GitLab links none for (#4197): the first LICENCE_NAMES gives in
        the first of LICENCE_DIRECTORIES that has one, or None."""
        top = self.names(project)
        for directory in LICENCE_DIRECTORIES:
            if directory is not None and directory not in top:
                continue
            # Files only: not licenses/ itself, nor a directory named LICENSE.
            names = self.names(project, directory, files=True)
            for start in LICENCE_NAMES:
                for name in names:
                    if name.lower().startswith(start):
                        return name if directory is None else directory + "/" + name
        return None

    def licence_key(self, project):
        """GitLab's key for a project's licence ("mit"), or None."""
        return self._licence(project)["key"]

    def inferred_licence(self, project):
        """The licence licences.infer_licence() reads in a project's licence
        file on its default branch, "" for none: for one whose licence GitLab
        couldn't classify. Only that is kept, not the file. FetchError if the
        file can't be read (not there, empty, not base64), so the project's
        blocks keep the licence inferred before."""
        def read():
            branch = project.get("default_branch")
            url = self._licence(project)["url"] or ""
            match = re.search(r"/(?:-/)?blob/%s/(.+)\Z" % re.escape(branch or ""), url)
            path = urllib.parse.unquote(match.group(1)) if match and branch else \
                self.licence_file(project)
            if not path:
                raise FetchError("%s: no licence file on %s" % (project["web_url"], branch))
            found = self.get("projects/%d/repository/files/%s" % (
                project["id"], urllib.parse.quote(path, safe="")), ref=branch) or {}
            try:
                # Strictly: a character that isn't base64 is an error, not
                # left out, so a garbled file isn't kept as read.
                text = base64.b64decode("".join((found.get("content") or "").split()),
                                        validate=True).decode("utf-8", "replace")
            except ValueError as e:
                raise FetchError("%s: licence file not read: %s" % (project["web_url"], e))
            if not text.strip():
                raise FetchError("%s: licence file empty or missing" % project["web_url"])
            return infer_licence(text) or ""
        return self._cached(INFERRED, project, read)
