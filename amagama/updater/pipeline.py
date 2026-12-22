#
# Copyright (C) amaGama contributors.
#
# This file is part of amaGama. It is distributed under the GPL3 or
# later license. See the LICENSE file for a copy of the license and
# the AUTHORS.md file for copyright and authorship information.


"""Rebuild a source language from the sources file and swap it in."""

import concurrent.futures
import contextlib
import functools
import hashlib
import itertools
import json
import multiprocessing
import os
import tempfile

import psycopg
from translate.misc.multistring import multistring
from flask import current_app

from amagama import measure, stats
from amagama.commands import file_checksum
from amagama.tmdb import BUILD_PREFIX, OLD_PREFIX, lang_to_table, snapshot_left_out
from amagama import unit_checks
from amagama.unit_checks import reject
from amagama.updater import chromium, compressed
from amagama.updater.formats import CHROMIUM, is_monolingual, keyed, open_pieces, open_store
from amagama.updater.languages import described, described_retired
from amagama.updater.pairing import paired_store, without_ids
from amagama.updater.segment import segmented
from amagama.updater.fetchers import FetchError, HostClosed
from amagama.updater.sources import FAILURES_TO_REPORT, limit_first_fetches, load_sources, select


@functools.lru_cache(maxsize=16)
def _template(path, format, stamp):
    return open_store(path, format)


def template_store(path, format):
    """The English template, read once while the files pairing with it follow
    each other (update orders them so)."""
    stat = os.stat(path)
    return _template(path, format, (stat.st_mtime_ns, stat.st_size))


def import_file(path, slang, tlang, block, licence, format=None, template=None, exclude_ids=(),
                reader_options=None, segment=False, language_in_ids=False, repair=None):
    """Import one file into the build schema.

    The cache keeps the file compressed (path + compressed.SUFFIX); it is
    read from a decompressed copy under the same name. Returns (units,
    skipped), or a reason the file can't be read or its units stored
    (STORE_ERRORS); other database errors raise.
    """
    args = (slang, tlang, block, licence, format, template, exclude_ids, reader_options, segment,
            language_in_ids, repair)
    if os.path.exists(path) or not os.path.exists(path + compressed.SUFFIX):
        return _import_file(path, path, *args)
    with tempfile.TemporaryDirectory() as tmp:
        plain = os.path.join(tmp, os.path.basename(path))
        try:
            compressed.decompress(path + compressed.SUFFIX, plain)
        except Exception as e:
            return "%s: %s" % (type(e).__name__, e)
        return _import_file(plain, path, *args)


def _import_file(path, recorded, slang, tlang, block, licence, format, template, exclude_ids,
                 reader_options, segment, language_in_ids, repair=None):
    """import_file() reading path, recorded as recorded."""
    tmdb = current_app.tmdb
    if not lang_to_table(tlang):
        return "unknown language %s" % tlang
    try:
        if template is not None and not os.path.exists(template):
            return "no English template %s" % os.path.basename(template)
        if template is None and format != CHROMIUM and is_monolingual(format):
            # Fetched before its block had a template: read alone, its ids
            # would be stored as the English.
            return NO_TEMPLATE
        in_pieces = False
        if format == CHROMIUM:
            stores = [chromium.paired_store(path, template)]
        else:
            stores = None if template is not None else \
                open_pieces(path, format, **(reader_options or {}))
            # Every piece has been read already: commit each, so its locks
            # don't hold up other workers until the file is done.
            in_pieces = stores is not None
            if stores is None:
                store = open_store(path, format, **(reader_options or {}))
                if template is not None:
                    store = paired_store(store, template_store(template, format), exclude_ids,
                                         language_in_ids)
                elif _ordinary_po(path, format) and keyed(store):
                    return KEYED_PO
                first, stores = store, [store]
            else:
                first = next(stores, None)
                if first is not None and _ordinary_po(path, format) and keyed(first):
                    return KEYED_PO
                stores = itertools.chain([] if first is None else [first], stores)
            if template is None and exclude_ids:
                stores = (without_ids(store, exclude_ids) for store in stores)
                first = first if first is None else without_ids(first, exclude_ids)
            # Judged by the first piece: an in-context export replaces every
            # string, so a large one is that through and through.
            in_context = first is not None and _in_context(first)
            if in_context:
                return IN_CONTEXT % in_context
        # Whatever the format, Chromium's too (#4181).
        if repair:
            stores = (repaired(store, repair) for store in stores)
    except Exception as e:
        return "%s: %s" % (type(e).__name__, e)
    # The row goes first, so the targets can link to it.
    iid = tmdb.start_import(slang, tlang, recorded, block, licence)
    try:
        return _store_file(tmdb, path, slang, tlang, iid, stores, segment, in_pieces)
    except STORE_ERRORS as e:
        # What this file's text can't be stored as: the file is left out,
        # like one that can't be read, and the update goes on.
        tmdb.forget_import(slang, iid)
        return "%s: %s" % (type(e).__name__, e)


def repaired(store, mapping):
    """store with mapping's text replaced in its targets, every plural form's
    (a block's repair for the file's language, #4181)."""
    def fix(text):
        for wrong, right in mapping.items():
            text = text.replace(wrong, right)
        return text
    for unit in store.units:
        try:
            target = unit.target
        except ValueError:
            continue
        if not target:
            continue
        strings = getattr(target, "strings", None)
        if strings is not None and len(strings) > 1:
            unit.target = multistring([fix(str(form)) for form in strings])
        else:
            unit.target = fix(str(target))
    return store


# Why a monolingual file fetched before its block had a template is left out.
NO_TEMPLATE = "no English template: fetched before its block had one"
# Why a PO file keyed by id, read as ordinary PO, is left out: its keys would
# be stored as the English.
KEYED_PO = "PO keyed by id: format po-mono, with the English file as template, reads it"


# Why a Crowdin in-context file is left out: its "translations" are Crowdin's
# placeholders, committed under a real language's code (#4026).
IN_CONTEXT = "Crowdin in-context file: %d of its %d translations are placeholders"


def _in_context(store):
    """(placeholders, translations) if most of store's translations are
    Crowdin's in-context placeholders, else None. A real translation never
    has one its source hasn't, so a file this far gone is the in-context
    pseudo-language; one under half keeps its translations, the check
    leaving out the placeholders (unit_checks.crowdin_placeholder)."""
    translations = placeholders = 0
    for unit in store.units:
        try:
            if not (unit.istranslatable() and unit.target):
                continue
            source, target = str(unit.source), str(unit.target)
        except ValueError:
            # One Translate Toolkit can't read (a TS plural with no forms);
            # storing skips it the same way.
            continue
        translations += 1
        placeholders += unit_checks.crowdin_placeholder(source, target)
    if placeholders * 2 > translations:
        return placeholders, translations
    return None


def _ordinary_po(path, format):
    return format == "po" or format is None and path.endswith(".po")


# Errors storing a file's units that come from its text, not the database:
# psycopg refuses a NUL with DataError and an unpaired surrogate with
# ValueError (UnicodeEncodeError), and DataError covers values PostgreSQL
# won't take. A lost connection still stops the update.
STORE_ERRORS = (ValueError, psycopg.DataError)


def _store_file(tmdb, path, slang, tlang, iid, stores, segment, in_pieces):
    """Store the units of a file's stores as import iid: (units, skipped)."""
    units = skipped = 0
    for store in stores:
        # Entries left out for not decoding, and plurals, are skipped too.
        translatable = sum(1 for u in store.units if u.istranslatable()) + sum(
            getattr(store, left_out, 0) for left_out in ("undecodable", "plurals"))
        if segment:
            whole = sum(1 for u in store.units if tmdb._usable_unit(u, tlang))
            store = segmented(store, slang, tlang, lambda u: tmdb._usable_unit(u, tlang))
        added = tmdb.add_store(store, slang, tlang, commit=in_pieces, iid=iid)
        units += added
        # Sentence pairs, and plurals' second pairs, add units; skipped
        # counts the file's own.
        skipped += translatable - (whole if segment
                                   else added - getattr(store, "plural_pairs", 0))
        # Let this piece go before the next is read.
        del store
    tmdb.finish_import(slang, iid, units, skipped, file_checksum(path))
    return units, skipped


def rebuildable(slang, blocks):
    """Whether the live schema holds only what these blocks re-import.

    False when it has data from elsewhere: a migrated database (no imports
    table), imports outside a block, or blocks no longer listed.
    """
    tmdb = current_app.tmdb
    if not tmdb._schema_exists(tmdb.get_cursor(), slang):
        return True
    cursor = tmdb.get_cursor(slang)
    cursor.execute("SELECT EXISTS(SELECT 1 FROM sources)")
    if not cursor.fetchone()[0]:
        return True
    names = {block.name for block in blocks if block.source != "snapshot"}
    summary = tmdb.import_summary(slang)
    return bool(summary) and all(row[0] in names for row in summary)


def _start_worker():
    from flask_caching import Cache

    from amagama.application import amagama_server_factory
    app = amagama_server_factory()
    app.app_context().push()
    app.tmdb.use_schemas(BUILD_PREFIX)
    app.cache = Cache(app, config={'CACHE_TYPE': 'SimpleCache', 'CACHE_THRESHOLD': 100000})


def _import_task(task):
    return import_file(*task)


# Import tasks built and imported at a time: whole blocks, at least this many
# files, so their tasks aren't all held at once but a pool of workers starts
# only every so often.
IMPORT_CHUNK = 10000

def in_workers(func, tasks, workers, initializer=None):
    """[func(task) for task in tasks] in worker processes.

    A worker that dies (killed for lack of memory, say) raises instead of
    leaving its task unfinished forever.
    """
    try:
        with concurrent.futures.ProcessPoolExecutor(
                workers, mp_context=multiprocessing.get_context("spawn"),
                initializer=initializer) as pool:
            return list(pool.map(func, tasks))
    except concurrent.futures.process.BrokenProcessPool as e:
        raise RuntimeError("An import worker died, perhaps for lack of memory") from e


def _marked(progress, func, task):
    """func(*task), with the file task[0] marked in progress while it runs."""
    mark = os.path.join(progress, str(os.getpid()))
    with open(mark, "w", encoding="utf-8") as f:
        f.write(task[0])
    try:
        return func(*task)
    finally:
        os.remove(mark)


def in_progress(progress):
    """The files left marked by a process killed while importing them, cleared."""
    if not os.path.isdir(progress):
        return []
    paths = []
    for name in sorted(os.listdir(progress)):
        mark = os.path.join(progress, name)
        with open(mark, encoding="utf-8") as f:
            paths.append(f.read())
        os.remove(mark)
    return paths


def import_files(tasks, workers, progress=None):
    """Import import_file() argument tuples; stop on the first error.

    With progress, a directory, each file is marked there while it is
    imported, so in_progress() names those a killed process left unfinished.
    """
    if progress is None:
        func = _import_task
    else:
        os.makedirs(progress, exist_ok=True)
        func = functools.partial(_marked, progress, import_file)
    if workers <= 1:
        return [func(task) for task in tasks]
    return in_workers(func, tasks, workers, _start_worker)


# The key of built_from()'s checks; block names can't start with a dot.
CHECKS = ".checks"


# Under SETTINGS, each block's block_settings(); under LIVE, when the live
# data this record describes last imported (live_built()), so a rollback or
# another build in between doesn't pass for it.
SETTINGS = ".settings"
LIVE = ".live"
# Under SNAPSHOTS, each snapshot block's snapshot_fingerprint().
SNAPSHOTS = ".snapshots"


# Settings that don't change what a block's import stores.
NOT_STORED = {"title", "version", "weight", "tags", "disabled", "max_age_days", "min_age_days",
              "pause", "mirror_lag_days", "licence_inferred"}


# amaGama's modules, besides the updater's and the vendored ones, that decide
# what an import stores: how text is read, checked, repaired and indexed, a
# plural's rule and forms, an import's licence (#3964).
IMPORTER_MODULES = ("licences.py", "mojibake.py", "normalise.py", "plurals.py",
                    "poparser_compat.py", "tmdb.py", "unit_checks.py")
# Those the import path uses that don't change what it stores: lookups
# (pruning, source_options), the connection (postgres), reports (measure,
# stats), and the app and file checksums (application, commands).
NOT_IMPORTER_MODULES = ("application.py", "commands.py", "measure.py", "postgres.py",
                        "pruning.py", "source_options.py", "stats.py")


def importer():
    """A fingerprint of the code that reads and checks files, and of
    Translate Toolkit's version: a change may store a block differently, so
    nothing is copied from data built before it."""
    from importlib.metadata import version
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    # The vendored abstraction decides what sources are indexed as (#3603).
    paths = sorted([os.path.join(root, name) for name in IMPORTER_MODULES] + [
        os.path.join(root, directory, name) for directory in ("updater", "vendored")
        for name in os.listdir(os.path.join(root, directory)) if name.endswith(".py")])
    digest = hashlib.sha256(version("translate-toolkit").encode("utf-8"))
    for path in paths:
        with open(path, "rb") as f:
            digest.update(f.read())
    return digest.hexdigest()


def block_settings(block):
    """A fingerprint of what importing block depends on besides its files:
    its settings as the sources file gives them (a changed language map,
    mask or licence changes the data), but those that don't change it."""
    settings = {key: value for key, value in getattr(block, "written", {}).items()
                if key not in NOT_STORED}
    return hashlib.sha256(json.dumps(settings, sort_keys=True, default=str)
                          .encode("utf-8")).hexdigest()


def built_from(blocks, cache_dir, checks):
    """What a rebuild would read: {block name: its fetched content}, under
    CHECKS the checks it runs and under SETTINGS each block's settings."""
    states = ((block.name, block.state(cache_dir)) for block in blocks)
    built = {name: state["content"] for name, state in states if state}
    built[CHECKS] = checks
    built[SETTINGS] = {block.name: block_settings(block) for block in blocks}
    return built


def unchanged_blocks(blocks, cache_dir, last_built, live_built, snapshots=None):
    """The names of blocks whose files and settings are as the live data was
    built from, so their data can be copied from it; none if the record isn't
    of the live data (rolled back, or built before records named it). A
    snapshot block is, if its snapshot (snapshots: {block: fingerprint}) is
    as it was."""
    if not last_built or last_built.get(LIVE) is None or last_built.get(LIVE) != live_built:
        return []
    settings = last_built.get(SETTINGS) or {}
    recorded = last_built.get(SNAPSHOTS) or {}
    names = []
    for block in blocks:
        if block.source == "snapshot":
            fingerprint = (snapshots or {}).get(block.name)
            if fingerprint and recorded.get(block.name) == fingerprint and \
                    settings.get(block.name) == block_settings(block):
                names.append(block.name)
            continue
        state = block.state(cache_dir)
        if state and last_built.get(block.name) == state["content"] and \
                settings.get(block.name) == block_settings(block):
            names.append(block.name)
    return names


def update(slang, cache_dir, sources_path=None, workers=1, force=False, out=print,
           first_fetches=None, fetch=True, tags=None, exclude_tags=(), build_only=False):
    """Fetch changed blocks, rebuild slang from every block and swap it in.

    The blocks are those with any of tags (None: all) and none of
    exclude_tags.

    Without fetch, the cache is used as it is (fetch_sources keeps it
    current), and slang is rebuilt if it differs from what the last rebuild
    read. Either way it is rebuilt when its checks or checkers have changed.
    At most first_fetches blocks are fetched for the first time; the rest
    wait for later updates. A block that fails to fetch is skipped, and
    rebuilt from its last fetch if it has one. Returns {block name: its
    failures in a row} for those. Any other failure raises before the swap, leaving the live data
    as it was, and the next update rebuilds even if nothing has changed
    since.
    """
    started = stats.now()
    slang = lang_to_table(slang)
    tmdb = current_app.tmdb
    blocks = select(load_sources(sources_path), tags, exclude_tags)
    leave_out = unit_checks.check_names(unit_checks.leave_out(current_app.config))
    flags = [name for name in unit_checks.check_names(
        unit_checks.default_names() + unit_checks.configured_ttk(current_app.config))
        if name not in leave_out]
    styles = {block.name: block.checker for block in blocks if block.checker}
    # What, besides the files, decides what a rebuild stores: a change
    # imports every block again.
    checks = {"leave_out": leave_out, "flags": flags, "checkers": styles,
              "max_length": tmdb.max_import_len, "importer": importer()}
    # Without its snapshot, a rebuild would drop data that only the live
    # schema still has.
    cursor = tmdb.get_cursor()
    snapshots = [block for block in blocks if block.source == "snapshot"]
    missing = [block for block in snapshots if not tmdb._schema_exists(
        cursor, "_%s_%s" % (block.fetcher.settings["snapshot"], slang))]
    # Nothing is swapped in with build_only: nothing of the live data is lost.
    if missing and not rebuildable(slang, blocks) and not build_only:
        name = missing[0].fetcher.settings["snapshot"]
        raise ValueError("Snapshot _%s_%s doesn't exist: run snapshot_db -s %s --name %s first."
                         % (name, slang, slang, name))
    failed = {}

    def checked(block):
        try:
            changed = block.changed(cache_dir)
        except HostClosed as e:
            # Not the source's failure (#4141).
            out("Skipped %s: %s." % (block.name, e))
            return False
        except FetchError as e:
            failed[block.name] = block.record_failure(cache_dir, e)
            return False
        if not changed:
            block.clear_failures(cache_dir)
        return changed
    if fetch:
        due, later = limit_first_fetches(blocks, cache_dir, first_fetches)
        if later:
            out("Blocks not fetched yet, left for later updates: %d." % later)
        changed = [block for block in due if checked(block)]
    else:
        # Blocks not fetched yet are fetch_sources' to fetch: none are due.
        due, changed = [], []
    # Fetches save their state before the rebuild; this marks one still owed.
    pending = os.path.join(cache_dir, ".rebuild-%s" % slang)
    was_pending = os.path.exists(pending)
    # What the last rebuild read, against the cache now.
    record = os.path.join(cache_dir, ".built-%s" % slang)
    try:
        with open(record, encoding="utf-8") as f:
            last_built = json.load(f)
    except (FileNotFoundError, ValueError):
        last_built = None
    # What it would read now, fetched or not: a block's changed settings
    # rebuild it even if its files didn't change.
    cache_changed = built_from(blocks, cache_dir, checks) != {
        key: value for key, value in (last_built or {}).items() if key not in (LIVE, SNAPSHOTS)}
    checks_changed = last_built is not None and last_built.get(CHECKS) != checks
    if not changed and not force and not was_pending and not cache_changed \
            and not checks_changed:
        out("Nothing changed.")
        report_failures(failed, out)
        return failed
    os.makedirs(cache_dir, exist_ok=True)
    # A trial build leaves the live rebuild's markers as they were (#4195).
    if not build_only:
        open(pending, "w").close()
    same = []
    for block in changed:
        try:
            state = block.fetch(cache_dir)
        except HostClosed as e:
            out("Skipped %s: %s." % (block.name, e))
            continue
        except FetchError as e:
            failed[block.name] = block.record_failure(cache_dir, e)
            continue
        block.clear_failures(cache_dir)
        same.append(state["same_as_last"])
        out("Fetched %s: %d files%s." % (block.name, len(state["files"]),
                                        ", as last time" if state["same_as_last"] else ""))
        for code, sources in state["merged_languages"].items():
            out("Codes merged in %s: %s -> %s" % (block.name, ", ".join(sources), code))
        if state["unknown_languages"]:
            out("Not language codes in %s, skipped: %s" % (
                block.name, described(state["unknown_languages"])))
        if state.get("retired_languages"):
            out("Retired codes in %s: %s" % (block.name,
                                             described_retired(state["retired_languages"])))
        if state.get("outside_links"):
            out("Symlinks leading outside %s, skipped: %s" % (
                block.name, ", ".join(state["outside_links"])))
        if state.get("no_template"):
            out("No English template in %s, skipped: %s" % (
                block.name, ", ".join(state["no_template"])))
        if block.mirror_note(cache_dir):
            out("%s: %s" % (block.name, block.mirror_note(cache_dir)))
    if all(same) and not force and not was_pending and not cache_changed \
            and not checks_changed:
        if not build_only:
            os.remove(pending)
        out("Nothing changed.")
        report_failures(failed, out)
        return failed

    # The copy the last swap replaced goes now, not just before this swap:
    # the build's tables and the compacted copy deploy() writes beside them
    # are the database's largest moment, and the live data stays as it is
    # until the swap (#4024).
    if not build_only:
        # A trial keeps the rollback copy (#4195).
        tmdb.use_schemas(OLD_PREFIX)
        tmdb.drop_db([slang])
    tmdb.use_schemas(BUILD_PREFIX)
    tmdb.drop_db([slang])
    tmdb.init_db([slang])
    tmdb.record_blocks(slang, [(block.name, block.title, block.version, block.weight,
                                block.tier, block.licence_inferred) for block in blocks])
    # Blocks unchanged since the live data was built, snapshots too, are
    # copied from it, not imported again; a forced rebuild, or changed
    # checks, imports them all.
    fingerprints = {block.name: tmdb.snapshot_fingerprint(slang, block.fetcher.settings["snapshot"])
                    for block in snapshots}
    reuse = []
    if not force and not checks_changed and tmdb.records_blocks(slang):
        tmdb.use_schemas("")
        reuse = unchanged_blocks(blocks, cache_dir, last_built, tmdb.live_built(slang),
                                 fingerprints)
        tmdb.use_schemas(BUILD_PREFIX)
    # load_snapshot needs an empty schema, so snapshots go first.
    for block in snapshots:
        name = block.fetcher.settings["snapshot"]
        if block.name in reuse:
            continue
        if block in missing:
            out("Skipped %s: no snapshot _%s_%s." % (block.name, name, slang))
            continue
        sources, skipped_sources, targets, skipped_targets, left_out = tmdb.load_snapshot(
            slang, name, block.name, block.licence)
        out("Loaded %s: %d targets (%d skipped)." % (block.name, targets, skipped_targets))
        if left_out:
            out("Not language codes in %s, skipped: %s" % (block.name,
                                                            snapshot_left_out(left_out)))

    copied, copied_counts = set(reuse), (0, 0, 0)
    if reuse:
        counts = tmdb.copy_blocks(slang, reuse)
        copied_counts = (len(reuse), counts[0], counts[2])
        out("Copied %d unchanged blocks from the live data: %d files, %d targets." % (
            len(reuse), counts[0], counts[2]))

    def chunks():
        """Each block's import tasks, a few blocks at a time: building them all
        first would hold every file's task through the run."""
        tasks = []
        for block in blocks:
            if block.source == "snapshot" or block.name in copied:
                continue
            state = block.state(cache_dir)
            if state is None:
                if block in due:
                    out("Nothing to import from %s: it has never been fetched." % block.name)
                continue
            directory = block.directory(cache_dir)
            block_tasks = [(os.path.join(directory, path), slang, lang, block.name, block.licence,
                            block.format, os.path.join(directory, *template) if template else None,
                            block.exclude_ids, block.reader_options, block.segment,
                            block.language_in_ids, block.repair.get(lang))
                           for path, lang, *template in state["files"]]
            # Files sharing an English template in a row, so each worker reads it once.
            tasks += sorted(block_tasks, key=lambda task: (task[6] or "", task[0]))
            if len(tasks) >= IMPORT_CHUNK:
                yield tasks
                tasks = []
        if tasks:
            yield tasks
    progress = os.path.join(cache_dir, ".importing-%s" % slang)

    def names(paths):
        return ", ".join(os.path.relpath(path, cache_dir) for path in paths)
    stopped = in_progress(progress)
    if stopped:
        out("The last update stopped while importing %s." % names(stopped))
    files = units = skipped = 0
    unreadable = []
    try:
        for tasks in chunks():
            for task, result in zip(tasks, import_files(tasks, workers, progress)):
                if isinstance(result, tuple):
                    files += 1
                    units += result[0]
                    skipped += result[1]
                else:
                    unreadable.append((task[0], result))
    except RuntimeError as e:
        stopped = in_progress(progress)
        if not stopped:
            raise
        raise RuntimeError("%s, while importing %s" % (e, names(stopped))) from e
    imported = stats.now()
    out("Imported %d files: %d units (%d skipped)." % (files, units, skipped))
    # What files left out on storing had already stored, now no import runs.
    tmdb.drop_forgotten(slang)
    if unreadable:
        out("Couldn't read %d files:" % len(unreadable))
        for path, reason in unreadable:
            out("  %s: %s" % (os.path.relpath(path, cache_dir), reason))

    rejected = reject(tmdb.get_cursor().connection, tmdb.schema(slang), names=flags,
                      leave_out=leave_out,
                      weigh=leave_out if current_app.config.get("UNIT_CHECKS_SUGGEST_WEIGHTS")
                      else None,
                      styles=styles,
                      workers=unit_checks.workers(current_app.config),
                      measured=slang if copied else None)
    for line in rejected.moved_lines():
        out(line)
    out("Left out %d targets that look broken." % rejected.left_out)
    for line in rejected.lines(leave_out):
        out("  " + line)
    out("Flagged %d targets." % rejected.flagged)
    for line in rejected.summary(flags):
        out("  " + line)
    if current_app.config.get("UNIT_CHECKS_SUGGEST_WEIGHTS"):
        for line in rejected.weight_lines(leave_out, {block.name: block.weight for block in blocks}):
            out(line)
    # Plurals' forms chosen of all brought (#3955), and counted once the
    # checks have left targets out: those deployed.
    changed = tmdb.choose_plural_forms(slang)
    if changed:
        out("Plurals given other forms than the first imported: %d." % changed)
    conflicts = tmdb.plural_conflicts(slang)
    if conflicts and conflicts[0]:
        out("Plurals whose forms differ from those kept: %d (languages: %d; "
            "see plural_conflicts)." % conflicts)

    tmdb.deploy(slang, choose_plurals=False)
    if build_only:
        tmdb.use_schemas("")
        out("Built '%s' as %s%s; not swapped in (--build-only)." % (slang, BUILD_PREFIX, slang))
        report_failures(failed, out)
        return failed
    # Dropped when the build started; this only clears one a rollback made since.
    tmdb.use_schemas(OLD_PREFIX)
    tmdb.drop_db([slang])
    tmdb.use_schemas("")
    tmdb.swap(slang)
    built = built_from(blocks, cache_dir, checks)
    built[LIVE] = tmdb.live_built(slang)
    built[SNAPSHOTS] = fingerprints
    with open(record + ".new", "w", encoding="utf-8") as f:
        json.dump(built, f)
    os.replace(record + ".new", record)
    os.remove(pending)
    out("Swapped in '%s'; the replaced copy is %s%s." % (slang, OLD_PREFIX, slang))
    swapped = stats.now()
    update_stats(slang, cache_dir, stats.left_out(rejected, leave_out), out,
                 stats.rebuild(started, imported, swapped, files, units, skipped,
                               len(unreadable), copied_counts, measured(slang, out)))
    report_failures(failed, out)
    return failed


def measured(slang, out=print):
    """measure.measure() of the swapped-in slang, said; a failure is reported,
    not raised: the rebuild is live already."""
    tmdb = current_app.tmdb
    try:
        found = measure.measure(tmdb, slang)
    except (psycopg.Error, OSError) as e:
        with contextlib.suppress(psycopg.Error):
            tmdb.rollback(tmdb.connection)
        out("Couldn't measure the lookups: %s" % e)
        return {}
    out("Lookups: median %.1f ms, slowest %.1f ms (%d); '%s' is %.2f GB." % (
        found["lookup_median_ms"], found["lookup_slowest_ms"], found["lookups"], slang,
        found["size_schema"] / 1e9))
    return found


def update_stats(slang, cache_dir, left_out, out=print, rebuild=None):
    """Compute the statistics page's figures of the swapped-in slang; a failure
    is reported, not raised: the rebuild is live already."""
    filename = stats.path(current_app.config, cache_dir)
    try:
        stats.update_tm(filename, current_app.tmdb, [slang], {slang: left_out},
                        {slang: rebuild} if rebuild else None)
    except (OSError, psycopg.Error) as e:
        # Not get_cursor(): its check fails in an aborted transaction.
        with contextlib.suppress(psycopg.Error):
            current_app.tmdb.rollback(current_app.tmdb.connection)
        out("Couldn't update the statistics in %s: %s" % (filename, e))
        return
    out("Updated the statistics in %s." % filename)


def report_failures(failed, out=print):
    """List the blocks that failed to fetch, calling out repeated failures."""
    if not failed:
        return
    out("Couldn't fetch %d blocks:" % len(failed))
    for name, failures in sorted(failed.items()):
        often = (" (%d runs in a row, since %s)" % (failures["runs"], failures["since"][:10])
                 if failures["runs"] >= FAILURES_TO_REPORT else "")
        out("  %s%s: %s" % (name, often, failures["error"]))
