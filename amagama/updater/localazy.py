#
# Copyright (C) amaGama contributors.
#
# This file is part of amaGama. It is distributed under the GPL3 or
# later license. See the LICENSE file for a copy of the license and
# the AUTHORS.md file for copyright and authorship information.


"""Sources-file blocks from repositories' Localazy configurations, for review.

A project translated on Localazy commits localazy.json (#4120). Its upload
section names the source files: each of upload.files is a pattern, with a
type (else upload's, else the file's extension), the language it's in
("inherited" or none for the project's source) and the remote file it
becomes (file, else the pattern's name). Its download section says where
the translations are written: download.files is an output path, or a
list of them, each for the files its conditions pick ("equals: ${file},
app.json"), under download.folder; ${lang}, ${langLsrDash} and the like
are the language, and an upload entry's own settings (${file}, ${path},
or one the project adds, such as ${module}) fill the rest. Without a
download section, an upload entry whose language is ${autodetectLang}
gives its pattern, its one * the language.
"""

import collections
import json
import posixpath
import re

from amagama.updater.formats import is_monolingual
from amagama.updater.repositories import blocks as repository_blocks
from amagama.updater.repositories import candidates, format_of, is_english, join
from amagama.updater.repositories import read as read_configs

CONFIG = re.compile(r"(?:^|/)localazy\.json\Z")

# A language in an output path: ${lang}, ${locale}, ${langLsrDash},
# ${langLsrUnderscore}, ${langAndroidRes} and the like.
LANGUAGE = re.compile(r"\$\{(?:lang|locale)[A-Za-z]*\}")
AUTODETECT = "${autodetectLang}"
VARIABLE = re.compile(r"\$\{([A-Za-z_][\w-]*)\}")
# A condition: "equals: ${file}, app.json", or "!equals: ...".
CONDITION = re.compile(r"\A\s*(!?)equals:\s*\$\{([A-Za-z_][\w-]*)\}\s*,\s*(.*?)\s*\Z")

# Localazy file types amaGama reads, as amaGama's format ("po" for none).
TYPES = {
    "json": "json",
    "po": "po",
    "android": "android",
    "ios-strings": "strings",
    "properties": "properties",
    "xliff": "xliff",
    "arb": "arb",
    "flutter": "arb",
    "php": "php",
    "resx": "resx",
    "qt-ts": "ts",
}


def _list(value):
    return value if isinstance(value, list) else [value] if value is not None else []


def _sources(upload, directory):
    """(sources, wildcards, skipped) of upload.files: each source a dict of
    its settings with "path" (relative to the repository), "format" and
    "file"; each wildcard (pattern, format, excludes) of an entry whose
    language Localazy reads from the path."""
    sources, wildcards, skipped = [], [], collections.Counter()
    # Patterns are under upload.folder (VyOS's docs/_build/gettext).
    folder = upload.get("folder") if isinstance(upload.get("folder"), str) else ""
    for entry in _list(upload.get("files")):
        if isinstance(entry, str):
            entry = {"pattern": entry}
        if not isinstance(entry, dict) or not isinstance(entry.get("pattern"), str):
            skipped["upload entry without a pattern"] += 1
            continue
        path = join(directory, posixpath.join(folder, entry["pattern"]))
        if path is None:
            skipped["pattern outside the repository"] += 1
            continue
        kind = entry.get("type") or upload.get("type")
        lang = entry.get("lang") or upload.get("lang")
        if not isinstance(kind, (str, type(None))) or not isinstance(lang, (str, type(None))):
            skipped["upload entry with a type or language that isn't text"] += 1
            continue
        file_format = TYPES.get(kind) if kind else format_of(path)
        if not file_format:
            skipped["type amaGama doesn't read"] += 1
            continue
        if lang == AUTODETECT:
            wildcards.append((path, file_format, [join(directory, exclude) for exclude in
                                                  _list(entry.get("excludes"))
                                                  if isinstance(exclude, str)]))
            continue
        if "*" in path:
            skipped["source pattern with a wildcard"] += 1
            continue
        if lang not in (None, "inherited") and not is_english(lang):
            # Another language's own file (BambuStudio lists each); its
            # translations come from the download section.
            continue
        settings = {key: value for key, value in entry.items() if isinstance(value, str)}
        settings.setdefault("file", posixpath.basename(path))
        sources.append(dict(settings, path=path, format=file_format))
    return sources, wildcards, skipped


def _outputs(download):
    """(output, conditions) of download.files."""
    found = []
    for item in _list(download.get("files")):
        if isinstance(item, str):
            found.append((item, []))
        elif isinstance(item, dict) and isinstance(item.get("output"), str):
            found.append((item["output"], [condition for condition in _list(item.get("conditions"))
                                           if isinstance(condition, str)]))
    return found


def _applies(conditions, source):
    """Whether conditions pick source; None if one can't be read."""
    for condition in conditions:
        match = CONDITION.match(condition)
        if not match:
            return None
        negated, name, value = match.groups()
        if (source.get(name) == value) == bool(negated):
            return False
    return True


def _mask(path):
    """path's first language placeholder as {lang}, the others as *; None
    if it has none, or a variable no setting filled."""
    if not LANGUAGE.search(path):
        return None
    mask = LANGUAGE.sub("{lang}", path, count=1)
    mask = LANGUAGE.sub("*", mask)
    return None if VARIABLE.search(mask) else mask


# Directories named for what they hold, not the project's part.
GENERIC = {"locales", "locale", "i18n", "l10n", "lang", "langs", "languages", "translations",
           "strings", "messages", "res", "src"}


def _name(source):
    """A block's name for source: its remote file's, or where that is
    English's code (Indiekit's en.json in each package), the nearest
    directory that says more. Only English counts: ISO 639-3 has codes
    such as "app"."""
    stem = posixpath.splitext(posixpath.basename(source["file"]))[0]
    if stem and not is_english(stem):
        return stem
    for part in reversed(posixpath.dirname(source["path"]).split("/")):
        if part and part.lower() not in GENERIC and not is_english(part):
            return part
    return "messages"


def _entry(source, mask, name):
    monolingual = is_monolingual(source["format"])
    return {"name": name, "mask": mask, "format": source["format"],
            "template": source["path"] if monolingual else None,
            "source": None if monolingual else source["path"], "languages": {}}


def files(path, text):
    """(files, skipped) of a localazy.json at path in the repository: the
    dicts repositories.candidates() takes."""
    found, skipped = [], collections.Counter()
    try:
        config = json.loads(text)
    except ValueError:
        config = None
    if not isinstance(config, dict):
        skipped["unreadable localazy.json"] += 1
        return found, skipped
    upload, download = config.get("upload"), config.get("download")
    if not isinstance(upload, dict) and not isinstance(download, dict):
        # A file of the same name for something else (a Scoop manifest).
        skipped["not a Localazy configuration"] += 1
        return found, skipped
    directory = posixpath.dirname(path)
    if not isinstance(upload, dict):
        return _download_only(download, directory)
    sources, wildcards, reasons = _sources(upload, directory)
    skipped.update(reasons)
    if isinstance(download, dict) and download.get("files"):
        if not sources:
            skipped["no English source file"] += 1
        folder = download.get("folder") if isinstance(download.get("folder"), str) else ""
        for output, conditions in _outputs(download):
            for source in sources:
                applies = _applies(conditions, source)
                if applies is None:
                    skipped["condition amaGama doesn't read"] += 1
                    break
                if not applies:
                    continue
                filled = VARIABLE.sub(
                    lambda match: match.group(0) if LANGUAGE.fullmatch(match.group(0))
                    else source.get(match.group(1), match.group(0)), output)
                relative = join(directory, posixpath.join(folder, filled))
                mask = relative and _mask(relative)
                if not mask:
                    skipped["output without a language, or with a variable not set"] += 1
                    continue
                found.append(_entry(source, mask, _name(source)))
        return found, skipped
    # No download section: the paths Localazy reads the languages from.
    templates = {source["format"]: source for source in sources}
    for pattern, file_format, excludes in wildcards:
        if pattern.count("*") != 1 or "**" in pattern:
            skipped["autodetected pattern amaGama can't read a language from"] += 1
            continue
        source = next((source for source in sources if source["format"] == file_format
                       and posixpath.dirname(source["path"]) == posixpath.dirname(pattern)),
                      templates.get(file_format))
        if source is None:
            skipped["no source file for the translations"] += 1
            continue
        # What the configuration leaves out stays out (#4120).
        found.append(dict(_entry(source, pattern.replace("*", "{lang}"), _name(source)),
                          excludes=[exclude for exclude in excludes
                                    if exclude and exclude != source["path"]]))
    if not found and not skipped:
        skipped["no download output"] += 1
    return found, skipped


def _download_only(download, directory):
    """(files, skipped) of a configuration with a download section only
    (unsaged's): its outputs are the translations, English's file their
    source."""
    found, skipped = [], collections.Counter()
    folder = download.get("folder") if isinstance(download.get("folder"), str) else ""
    for output, conditions in _outputs(download):
        if conditions:
            # They pick upload entries, which there aren't.
            skipped["output with conditions, without an upload section"] += 1
            continue
        relative = join(directory, posixpath.join(folder, output))
        mask = relative and _mask(relative)
        if not mask:
            skipped["output without a language, or with a variable not set"] += 1
            continue
        source = mask.replace("{lang}", "en", 1)
        file_format = format_of(source)
        if not file_format or "*" in source:
            skipped["output amaGama can't find English's file for"] += 1
            continue
        found.append(_entry({"path": source, "format": file_format,
                             "file": posixpath.basename(source)}, mask,
                            _name({"path": source, "file": posixpath.basename(source)})))
    if not found and not skipped:
        skipped["no download output"] += 1
    return found, skipped


def repository(url):
    """repositories.read() of url's Localazy configurations."""
    return read_configs(url, CONFIG)


def blocks(repositories, prefix, covered=(), names=None, pause=1, read=None, licences=None,
           mirrors=None, min_units=None):
    """(blocks, skipped) for repositories' Localazy configurations; see
    repositories.blocks() for the arguments and what skipped counts. Units
    are counted by the shared check (min_units)."""
    def resolve(url):
        read_back = (read or repository)(url)
        if read_back is None:
            return None
        paths, texts = read_back
        if not texts:
            return [], {("repositories", "no localazy.json"): 1}
        skipped = collections.Counter()
        entries = []
        for config, text in sorted(texts.items()):
            if text is None:
                skipped["patterns", "unreadable localazy.json"] += 1
                continue
            found, reasons = files(config, text)
            skipped.update({("patterns", reason): count for reason, count in reasons.items()})
            entries += found
        found, reasons = candidates(entries, paths, "patterns", "output matches nothing")
        return found, skipped + reasons

    return repository_blocks(repositories, prefix, resolve, "patterns", covered, names, pause,
                             licences, mirrors)
