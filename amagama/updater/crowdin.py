#
# Copyright (C) amaGama contributors.
#
# This file is part of amaGama. It is distributed under the GPL3 or
# later license. See the LICENSE file for a copy of the license and
# the AUTHORS.md file for copyright and authorship information.


"""Sources-file blocks from repositories' Crowdin configurations, for review.

A repository translated on Crowdin commits crowdin.yml, which gives each
source file and where its translations go, with placeholders for the
language. Crowdin keeps the language list on its server, behind a login, so
the languages are the files in the repository.
"""

import collections
import posixpath
import re

import yaml

from amagama.updater import jsmodule, repositories
from amagama.updater.fetchers import FetchError
from amagama.updater.filemask import compile_mask
from amagama.updater.formats import is_monolingual
from amagama.updater.generate import clone, matches
from amagama.updater.languages import normalise_language
from amagama.updater.repositories import blocks as repository_blocks
from amagama.updater.repositories import candidates as repository_candidates

CONFIG = re.compile(r"(?:^|/)\.?crowdin\.ya?ml\Z")

# Language placeholders, as their code appears in a path.
LANGUAGE = {
    "locale": "{lang}",
    "locale_with_underscore": "{lang}",
    "two_letters_code": "{lang}",
    "three_letters_code": "{lang}",
    "android_code": "{lang}",
    "osx_locale": "{lang}",
    "osx_code": "{lang}.lproj",
}

# Crowdin's own codes that aren't the language's code, as they appear in a
# path: its two_letters_code for Brazilian Portuguese is "pb".
CODES = {"pb": "pt_BR"}

# Names a project gives its source file where the translations' code goes,
# which aren't the source's language though ISO 639 has them: kiwiirc's
# app.dev.po (Dera's code).
SOURCE_NAMES = {"dev", "src", "source", "base", "default", "template"}

# Crowdin file types amaGama reads, as amaGama's format ("po" for none).
TYPES = {
    "gettext": "po",
    "qtts": "ts",
    "xliff": "xliff",
    "android": "android",
    "json": "json",
    "i18next_json": "json",
    "properties": "properties",
    "php": "php",
    "ftl": "fluent",
    "macosx": "strings",
    "arb": "arb",
    "chrome": "webextension",
    "resx": "resx",
}


# A .ts file that is Qt Linguist's, not a TypeScript module, by its root element.
QT_TS_ROOT = re.compile(r"\A\ufeff?\s*(?:(?:<\?.*?\?>|<!--.*?-->|<!DOCTYPE[^>]*>)\s*)*"
                        r"<TS[\s/>]", re.DOTALL)

# An .xml file that is Android's string resources, by its root element.
ANDROID_ROOT = re.compile(r"\A\ufeff?\s*(?:(?:<\?.*?\?>|<!--.*?-->|<!DOCTYPE[^>]*>)\s*)*"
                          r"<resources[\s/>]", re.DOTALL)


def _path(path):
    """A configuration's path, relative to its base path."""
    path = re.sub(r"/+", "/", str(path).strip().replace("\\", "/"))
    while path.startswith(("./", "/")):
        path = path[1:] if path.startswith("/") else path[2:]
    return path


def _format(source, given, xml=None):
    """amaGama's format for a file, or None if amaGama doesn't read it; xml
    gives formats read from the repository: of typeless .xml and .ts
    sources, and po-mono for .po sources keyed by id."""
    read = (xml or {}).get(source)
    if given:
        found = TYPES.get(str(given).lower())
        # Crowdin has no Compose type: projects give theirs as Android's
        # (#4074).
        if found == "android" and repositories.format_of(source) == "compose":
            found = "compose"
    elif source.lower().endswith(".ts"):
        # Read from the repository: Qt's, or a TypeScript module.
        return (xml or {}).get(source, "ts")
    elif source.lower().endswith(".js"):
        return read
    else:
        found = repositories.format_of(source) or read
    return "po-mono" if found == "po" and read == "po-mono" else found


def mask(translation, source):
    """(filemask, placeholder) for a translation pattern of source, or (None,
    reason). The source's own placeholders become the matching part of its
    path, so a template and its translations have the same wildcards; the
    first language placeholder is the language, any other the same code."""
    name = posixpath.basename(source)
    stem, extension = posixpath.splitext(name)
    own = {"original_file_name": name, "file_name": stem,
           "file_extension": extension[1:], "original_path": posixpath.dirname(source)}
    language = None

    def replace(match):
        nonlocal language
        placeholder = match.group(1)
        if placeholder in own:
            return own[placeholder]
        if placeholder in LANGUAGE:
            if language is None:
                language = placeholder
                return LANGUAGE[placeholder]
            return "*"
        raise ValueError("placeholder %%%s%%" % placeholder)

    try:
        text = re.sub(r"%(\w+)%", replace, _path(translation))
    except ValueError as e:
        return None, str(e)
    if language is None:
        return None, "translation without a language"
    return posixpath.normpath(text).lstrip("/") if text else text, language


def _languages(mapping, placeholder):
    """{code in the paths: Crowdin's code} from a file's languages_mapping, for
    the codes that wouldn't otherwise be the language Crowdin means."""
    codes = (mapping or {}).get(placeholder) if isinstance(mapping, dict) else None
    found = {}
    for remote, local in (codes or {}).items() if isinstance(codes, dict) else ():
        local = str(local).removesuffix(".lproj") if placeholder == "osx_code" else str(local)
        if normalise_language(local) != normalise_language(str(remote)):
            found[local] = normalise_language(str(remote)) or ""
    return found


def _own_codes(found, paths):
    """Adds to found's languages each of Crowdin's own CODES that its mask
    gives a file among paths, unless the project's mapping already has it."""
    paths = [path for path in paths if any(code in path for code in CODES)]
    if not paths:
        return
    try:
        mask = compile_mask(found["mask"])
    except ValueError:
        return
    for path in paths:
        match = mask.match(path)
        code = match.group("lang") if match else None
        if code in CODES and code not in found["languages"]:
            found["languages"][code] = CODES[code]


def _entries(text, directory):
    """(base, [(entry, source)]) of a crowdin.yml, None for the base of one
    that can't be read; source is None for an entry without one."""
    try:
        # Every value as text: YAML 1.1 reads a language code no as false.
        config = yaml.load(text, Loader=yaml.BaseLoader)
    except yaml.YAMLError:
        config = None
    if not isinstance(config, dict) or not isinstance(config.get("files"), list):
        return None, []
    base = posixpath.normpath(posixpath.join(directory, _path(config.get("base_path") or ".")))
    base = "" if base == "." else base
    entries = []
    for entry in config["files"]:
        if not isinstance(entry, dict) or not entry.get("source") or not entry.get("translation"):
            entries.append((entry, None))
        else:
            entries.append((entry, posixpath.join(base, _path(entry["source"])) if base
                            else _path(entry["source"])))
    return base, entries


def typeless_xml(text, directory=""):
    """The sources of a crowdin.yml that give no type and whose format is in
    the file: .xml ones with no format by name, .ts ones (Qt Linguist's, or
    TypeScript modules) and .js ones (JavaScript modules)."""
    return [source for entry, source in _entries(text, directory)[1]
            if source and not entry.get("type") and (
                source.lower().endswith((".ts", ".js")) or
                source.lower().endswith(".xml") and not repositories.format_of(source))]


def typeless_translations(text, directory=""):
    """{source: the file mask of its translations} for typeless_xml()'s
    sources, whose format may have to be read from a translation (#4158)."""
    base, entries = _entries(text, directory)
    typeless = set(typeless_xml(text, directory))
    found = {}
    for entry, source in entries:
        if source in found or source not in typeless:
            continue
        filemask, _ = mask(entry["translation"], _path(entry["source"]))
        if filemask is not None:
            found[source] = posixpath.join(base, filemask) if base else filemask
    return found


def gettext_sources(text, directory=""):
    """The .po sources of a crowdin.yml's gettext files, which may be keyed by
    id: their English is then in the msgstrs (po_format())."""
    return [source for entry, source in _entries(text, directory)[1]
            if source and source.lower().endswith(".po") and
            str(entry.get("type") or "gettext").lower() == "gettext"]


def files(text, directory="", xml=None):
    """(files, skipped) of a crowdin.yml in directory of the repository.

    Each file is a dict of the translations it reads (mask), its format,
    template (a monolingual source), source and language overrides;
    skipped counts files left out, by reason. xml maps sources to the format
    read from the repository: typeless .xml and .ts ones, and .po ones keyed
    by id.
    """
    found, skipped = [], collections.Counter()
    base, entries = _entries(text, directory)
    if base is None:
        skipped["unreadable crowdin.yml"] += 1
        return found, skipped
    for entry, source in entries:
        if source is None:
            skipped["file without source or translation"] += 1
            continue
        file_format = _format(source, entry.get("type"), xml)
        if file_format is None:
            skipped["type %s" % (entry.get("type") or posixpath.splitext(source)[1] or "unknown")] \
                += 1
            continue
        filemask, placeholder = mask(entry["translation"], _path(entry["source"]))
        if filemask is None:
            skipped[placeholder] += 1
            continue
        if base:
            filemask = posixpath.join(base, filemask)
        monolingual = is_monolingual(file_format)
        found.append({"name": _name(source, filemask),
                      "mask": filemask, "format": file_format,
                      "template": source if monolingual else None,
                      "source": None if monolingual else source,
                      "languages": _languages(entry.get("languages_mapping"), placeholder)})
    return found, skipped


def _name(source, filemask):
    """A file's block name: its source's, or the directory of a file pattern;
    "*.strings.xml" is named strings, not .strings."""
    return posixpath.splitext(posixpath.basename(source))[0].replace("*", "").strip("._-") or \
        posixpath.basename(posixpath.dirname(filemask.split("{lang}")[0]) or "files")


def _language(found, code):
    """The language of code where a file found's mask has {lang}, or None
    if it isn't one."""
    if code.lower() in SOURCE_NAMES:
        return None
    if code in found["languages"]:
        return found["languages"][code] or None
    return normalise_language(CODES.get(code, code))


def english_source(found, paths):
    """found, a crowdin.yml's file, with an English source, or None if it
    has none (#3935).

    Crowdin's source language is the project's, not in crowdin.yml; a
    source the translations' mask matches is in the language it gives
    (_locales/zh_CN/messages.json). A monolingual file in another language
    takes the project's English file as its template, if it has one; a
    bilingual one's msgids are in that language, so it has none."""
    source = found["template"] or found["source"]
    try:
        mask = compile_mask(found["mask"], names=found["languages"])
    except ValueError:
        return found
    match = mask.match(source)
    language = _language(found, match.group("lang")) if match else None
    if language is None or repositories.is_english(language):
        return found
    if not found["template"]:
        return None

    def with_code(code):
        return source[:match.start("lang")] + code + source[match.end("lang"):]
    codes = {found_match.group("lang") for found_match in map(mask.match, paths) if found_match}
    # Plain English first: en, then en_US, en_GB...
    english = sorted((language != "en", language, code) for code in codes
                     for language in [_language(found, code)]
                     if language and repositories.is_english(language))
    for _, _, code in english:
        template = with_code(code)
        if any(matches(template, path) for path in paths):
            return dict(found, template=template, name=_name(template, found["mask"]))
    return None


def configs(paths):
    """The Crowdin configurations among a repository's paths, but vendored copies."""
    return repositories.configs(paths, CONFIG)


def _translation_text(directory, translations, paths):
    """The text of the first of paths, in a clone at directory, that the file
    mask translations matches with a language code for its {lang}, or None."""
    try:
        mask = compile_mask(translations)
    except ValueError:
        return None
    for path in paths:
        match = mask.match(path)
        code = match.group("lang") if match else None
        if code and code.lower() not in SOURCE_NAMES and normalise_language(CODES.get(code, code)):
            try:
                return repositories.read_file(directory, path)
            except (FetchError, UnicodeError):
                return None
    return None


def xml_format(directory, source, paths, translations=None):
    """The format of a typeless .xml or .ts source, from the first file it
    matches in a clone, or if it matches none the first translation its
    translations' file mask matches (#4158): "android" for string
    resources, "ts" for Qt Linguist's, "js-module" for a TypeScript or
    JavaScript module exporting its messages (#3845), else None. A module
    is monolingual: it's read only with its English, the source itself."""
    text = repositories.first_text(directory, source, paths)
    own = text is not None
    if text is None and translations:
        text = _translation_text(directory, translations, paths)
    if text is None:
        return None
    if source.lower().endswith(".ts") and QT_TS_ROOT.match(text):
        return "ts"
    if source.lower().endswith((".ts", ".js")):
        return "js-module" if own and jsmodule.is_module(text) else None
    return "android" if ANDROID_ROOT.match(text) else None


def repository(url):
    """(paths, {config: text}, {source: format read from it}) of url's
    Crowdin configurations, or None if the repository isn't there; see
    repositories.read() for a config that can't be read. The formats are of
    typeless .xml, .ts and .js sources, and po-mono for .po ones keyed by id."""
    with clone(url, None) as cloned:
        if cloned is None:
            return None
        directory, paths = cloned
        texts, xml = {}, {}
        for path in configs(paths):
            texts[path] = repositories.read_file(directory, path)
            translations = typeless_translations(texts[path], posixpath.dirname(path))
            for source in typeless_xml(texts[path], posixpath.dirname(path)):
                if source not in xml:
                    xml[source] = xml_format(directory, source, paths, translations.get(source))
            for source in gettext_sources(texts[path], posixpath.dirname(path)):
                if source not in xml and repositories.po_format(directory, source, paths):
                    xml[source] = "po-mono"
        return paths, texts, xml


def blocks(repositories, prefix, covered=(), names=None, pause=1, read=None, licences=None,
           mirrors=None, min_units=None):
    """(blocks, skipped) for repositories' Crowdin files; see
    repositories.blocks() for the arguments and what skipped counts.

    A repository's bilingual files of one format and language overrides
    share a block, but a monolingual file has its own, for its template,
    named by it. Masks matching no file in the repository are dropped.
    Translated units aren't counted (min_units): a monolingual file needs its
    template to count.
    """
    def resolve(url):
        read_back = (read or repository)(url)
        if read_back is None:
            return None
        paths, texts, *xml = read_back
        xml = xml[0] if xml else {}
        if not texts:
            return [], {("repositories", "no crowdin.yml"): 1}
        skipped = collections.Counter()
        entries = []
        for config, text in sorted(texts.items()):
            if text is None:
                skipped["files", "unreadable crowdin.yml"] += 1
                continue
            found_files, reasons = files(text, posixpath.dirname(config), xml)
            skipped.update({("files", reason): count for reason, count in reasons.items()})
            entries += found_files
        english = []
        for entry in entries:
            _own_codes(entry, paths)
            entry = english_source(entry, paths)
            if entry is None:
                skipped["files", "source not English"] += 1
            else:
                english.append(entry)
        found, reasons = repository_candidates(english, paths, "files",
                                               "translation matches nothing")
        return found, skipped + reasons

    return repository_blocks(repositories, prefix, resolve, "files", covered, names, pause,
                             licences, mirrors)
