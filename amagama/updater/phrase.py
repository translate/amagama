#
# Copyright (C) amaGama contributors.
#
# This file is part of amaGama. It is distributed under the GPL3 or
# later license. See the LICENSE file for a copy of the license and
# the AUTHORS.md file for copyright and authorship information.


"""Sources-file blocks from repositories' Phrase configurations, for review.

A project translated on Phrase Strings commits .phrase.yml (or, from
PhraseApp's days, .phraseapp.yml), its settings under "phrase" (or
"phraseapp") (#4120). push.sources are the files pushed, each a file path
with params; pull.targets the files pulled, where <locale_name> or
<locale_code> is the language and <tag> any tag. A file's format is its
params.file_format, else the configuration's file_format, else its
extension's. A pulled file with a language is the translations; a pushed
one in English is their source. A configuration that only pushes its
English files (the Archive of Our Own's) gives each one's path with its
English code as the language.
"""

import collections
import posixpath
import re

import yaml

from amagama.updater.formats import is_monolingual
from amagama.updater.repositories import blocks as repository_blocks
from amagama.updater.repositories import candidates, format_of, is_english, join
from amagama.updater.repositories import read as read_configs

CONFIG = re.compile(r"(?:^|/)\.phrase(?:app)?\.ya?ml\Z")
LANGUAGE = ("<locale_name>", "<locale_code>")
# English's code as a path's segment or a file's name: en, en-US, en_GB.
ENGLISH = re.compile(r"(?<![A-Za-z0-9])en(?:[-_][A-Za-z]{2})?(?![A-Za-z0-9])")

# Phrase file formats amaGama reads, as amaGama's format ("po" for none).
FORMATS = {
    "yml": "ruby-yaml",
    "yml_symfony": "yaml",
    "yml_symfony2": "yaml",
    "gettext": "po",
    "xml": "android",
    "strings": "strings",
    "json": "json",
    "simple_json": "json",
    "nested_json": "json",
    "i18next": "json",
    "i18next_4": "json",
    "react_simple_json": "json",
    "react_nested_json": "json",
    "angular_translate": "json",
    "properties": "properties",
    "xlf": "xliff",
    "xliff": "xliff",
    "arb": "arb",
    "php_array": "php",
    "laravel": "laravel",
    "resx": "resx",
    "ts": "ts",
}


def _list(value):
    return value if isinstance(value, list) else [value] if value is not None else []


def _format(path, params, default):
    """amaGama's format of a file: the more specific of its path's (a
    WebExtension's _locales/*/messages.json) and Phrase's format."""
    by_path = format_of(path)
    if by_path in ("webextension", "compose", "android"):
        return by_path
    kind = params.get("file_format") or default
    if kind:
        return FORMATS.get(kind) if isinstance(kind, str) else None
    return by_path


def _files(entries, directory, default):
    """(path, format, params) of entries (push.sources or pull.targets);
    (path, None, reason) for one that can't be read."""
    found = []
    for entry in _list(entries):
        if not isinstance(entry, dict) or not isinstance(entry.get("file"), str):
            found.append((None, None, "entry without a file"))
            continue
        params = entry.get("params") if isinstance(entry.get("params"), dict) else {}
        path = join(directory, entry["file"])
        if path is None:
            found.append((None, None, "file outside the repository"))
            continue
        file_format = _format(path, params, default)
        if not file_format:
            found.append((path, None, "format amaGama doesn't read"))
            continue
        found.append((path, file_format, params))
    return found


def _mask(path):
    """path's first language placeholder as {lang}, the others and <tag>
    as *; None if it has no language."""
    first = min((path.find(tag) for tag in LANGUAGE if tag in path), default=-1)
    if first < 0:
        return None
    tag = next(tag for tag in LANGUAGE if path.startswith(tag, first))
    mask = path[:first] + "{lang}" + path[first + len(tag):]
    for other in LANGUAGE + ("<tag>",):
        mask = mask.replace(other, "*")
    return mask


def _locale_mask(path, locale):
    """path with locale, as it appears in it, as {lang}; None if it
    doesn't."""
    if not isinstance(locale, str) or not locale.strip():
        return None
    matches = list(re.finditer(r"(?<![A-Za-z0-9])%s(?![A-Za-z0-9])" % re.escape(locale), path))
    if not matches:
        return None
    last = matches[-1]
    return path[:last.start()] + "{lang}" + path[last.end():]


def _english_mask(path, params):
    """path, an English file's, with its English code as {lang}: the
    locale its params name, else the last code in its path; None if there
    isn't one."""
    locale = params.get("locale_id") or params.get("locale_name")
    if isinstance(locale, str) and is_english(locale):
        pattern = re.compile(r"(?<![A-Za-z0-9])%s(?![A-Za-z0-9])" % re.escape(locale))
    else:
        pattern = ENGLISH
    matches = list(pattern.finditer(path))
    if not matches:
        return None
    last = matches[-1]
    return path[:last.start()] + "{lang}" + path[last.end():]


# Directories named for what they hold, not the project's part.
GENERIC = {"locales", "locale", "i18n", "l10n", "lang", "langs", "languages", "translations",
           "strings", "messages", "res", "src", "config", "_locales"}


def _name(path):
    """A block's name for a source file: its name, or where that's
    English's code (the Archive of Our Own's controllers/en.yml), the
    nearest directory that says more."""
    stem = posixpath.splitext(posixpath.basename(path))[0]
    if stem and "{lang}" not in stem and "*" not in stem and not is_english(stem):
        return stem
    for part in reversed(posixpath.dirname(path).split("/")):
        if part and "{lang}" not in part and "*" not in part \
                and part.lower() not in GENERIC and not is_english(part):
            return part
    return "messages"


def _entry(mask, file_format, english, name):
    monolingual = is_monolingual(file_format)
    return {"name": name, "mask": mask, "format": file_format,
            "template": english if monolingual else None,
            "source": None if monolingual else english, "languages": {}}


def files(path, text):
    """(files, skipped) of a Phrase configuration at path in the
    repository: the dicts repositories.candidates() takes."""
    found, skipped = [], collections.Counter()
    try:
        config = yaml.load(text, Loader=yaml.BaseLoader)
    except yaml.YAMLError:
        config = None
    if not isinstance(config, dict):
        skipped["unreadable Phrase configuration"] += 1
        return found, skipped
    settings = config.get("phrase", config.get("phraseapp"))
    if not isinstance(settings, dict):
        skipped["not a Phrase configuration"] += 1
        return found, skipped
    directory = posixpath.dirname(path)
    default = settings.get("file_format")
    push = settings.get("push") if isinstance(settings.get("push"), dict) else {}
    pull = settings.get("pull") if isinstance(settings.get("pull"), dict) else {}
    sources, translations = [], []
    for kind, entries in (("source", push.get("sources")), ("target", pull.get("targets"))):
        for file_path, file_format, params in _files(entries, directory, default):
            if file_format is None:
                skipped[params] += 1
                continue
            mask = _mask(file_path)
            locale = params.get("locale_id") or params.get("locale_name")
            if mask:
                translations.append((mask, file_format))
            elif kind == "target" and isinstance(locale, str) and is_english(locale):
                # English's own export: a template.
                sources.append((file_path, file_format, params))
            elif kind == "target":
                # One target per language (the Archive of Our Own's
                # phrase-exports/<code>.yml): its code as the language.
                mask = _locale_mask(file_path, locale)
                if mask:
                    translations.append((mask, file_format))
                else:
                    skipped["target for one language"] += 1
            elif "*" in file_path and not ENGLISH.search(file_path):
                skipped["source pattern with a wildcard"] += 1
            else:
                locale = params.get("locale_id") or params.get("locale_name")
                if isinstance(locale, str) and not is_english(locale):
                    skipped["source not English"] += 1
                    continue
                sources.append((file_path, file_format, params))
    seen = set()
    for mask, file_format in translations:
        if (mask, file_format) in seen:
            continue
        seen.add((mask, file_format))
        # English's own file: the mask's; else each English file pushed in
        # the format, which Phrase merges into the translations (the
        # Archive of Our Own's), a block each pairing its own keys; else
        # the mask's in English.
        same = [source for source, source_format, _ in sources if source_format == file_format]
        english = [source for source in same
                   if re.fullmatch(re.escape(mask).replace(r"\{lang\}", r"[^/]+")
                                   .replace(r"\*", r"[^/]*"), source)]
        if not english and is_monolingual(file_format):
            english = same
        if not english:
            # Android's English is the default values, without a qualifier.
            english = [mask.replace("-{lang}", "", 1) if file_format in ("android", "compose")
                       else mask.replace("{lang}", "en", 1)]
        for source in english:
            found.append(_entry(mask, file_format, source, _name(source)))
    if not translations:
        # Only English pushed: its files with their code as the language.
        for source, file_format, params in sources:
            mask = _english_mask(source, params)
            if mask is None:
                skipped["English file without a language code in its path"] += 1
                continue
            found.append(_entry(mask, file_format, source, _name(source)))
    if not found and not skipped:
        skipped["no files"] += 1
    return found, skipped


def repository(url):
    """repositories.read() of url's Phrase configurations."""
    return read_configs(url, CONFIG)


def blocks(repositories, prefix, covered=(), names=None, pause=1, read=None, licences=None,
           mirrors=None, min_units=None):
    """(blocks, skipped) for repositories' Phrase configurations; see
    repositories.blocks() for the arguments and what skipped counts. Units
    are counted by the shared check (min_units)."""
    def resolve(url):
        read_back = (read or repository)(url)
        if read_back is None:
            return None
        paths, texts = read_back
        if not texts:
            return [], {("repositories", "no Phrase configuration"): 1}
        skipped = collections.Counter()
        entries = []
        for config, text in sorted(texts.items()):
            if text is None:
                skipped["patterns", "unreadable Phrase configuration"] += 1
                continue
            found, reasons = files(config, text)
            skipped.update({("patterns", reason): count for reason, count in reasons.items()})
            entries += found
        found, reasons = candidates(entries, paths, "patterns", "file matches nothing")
        return found, skipped + reasons

    return repository_blocks(repositories, prefix, resolve, "patterns", covered, names, pause,
                             licences, mirrors)
