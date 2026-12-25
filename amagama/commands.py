#
# Copyright (C) amaGama contributors.
#
# This file is part of amaGama. It is distributed under the GPL3 or
# later license. See the LICENSE file for a copy of the license and
# the AUTHORS.md file for copyright and authorship information.


import collections
import contextlib
import functools
import datetime
import glob
import hashlib
import itertools
import json
import logging
import math
import os
import random
import re
import resource
import shutil
import sys
import time
import tomllib
import urllib.parse

import click
from flask import current_app
from flask.cli import with_appcontext
from psycopg import sql

from translate.lang.data import langcode_ire
from translate.lang.identify import LanguageIdentifier

from amagama import logsummary, stats
from amagama.licences import normalise_licence
from amagama.source_options import MAX_WEIGHT
from amagama.updater import (discovery, failing, generate, gitlab, languages, retirements, status,
                             transifex, weblate)
from amagama.updater.fetchers import (VCS_DIRECTORIES, FetchError, HostClosed,
                                      closing_rate_limited_hosts, remembered_commits)
from amagama.updater.formats import open_pieces, open_store
from amagama.updater.repositories import unread_repositories
from amagama.updater.languages import described, described_retired
from amagama.updater.sources import (DEFAULT_SOURCES, FAILURES_TO_REPORT, REPOSITORIES, TAGS,
                                     limit_first_fetches, load_sources, select,
                                     unused_repositories)
from amagama.tmdb import (BUILD_PREFIX, OLD_PREFIX, _table_name_cache, lang_to_table,
                          snapshot_left_out)

def ensure_source_exists():
    db_name = current_app.config.get("DB_NAME")
    if not current_app.tmdb.source_langs:
        print("No source language is configured in database %s." % db_name)
        raise SystemExit(1)


source_language_option = click.option(
    '--source-language', '-s', 'source_langs', multiple=True, required=True,
    help="Source language to use (may be repeated).",
)

build_option = click.option(
    '--build', is_flag=True,
    help="Use the build schemas (%s<lang>) instead of the live ones." % BUILD_PREFIX,
)


def use_build_schemas(build):
    if build:
        current_app.tmdb.use_schemas(BUILD_PREFIX)


@click.command('initdb')
@source_language_option
@build_option
@with_appcontext
def initdb(source_langs, build):
    """Create the database tables."""
    use_build_schemas(build)
    current_app.tmdb.init_db(source_langs)
    langs = "', '".join(source_langs)
    print("Successfully initialized the database for '%s'." % langs)


@click.command('dropdb')
@source_language_option
@build_option
@click.option('--old', is_flag=True,
              help="Drop the copies (%s<lang>) that swap_db replaced; none is fine." % OLD_PREFIX)
@click.option('--yes', is_flag=True, help="Don't ask for confirmation.")
@with_appcontext
def dropdb(source_langs, build, old, yes):
    """Drop the database."""
    if build and old:
        raise click.UsageError("Use only one of --build and --old.")
    use_build_schemas(build)
    if old:
        current_app.tmdb.use_schemas(OLD_PREFIX)
        # A week whose update changed nothing leaves no replaced copy.
        missing = [lang for lang in source_langs
                   if lang_to_table(lang) not in current_app.tmdb.source_langs]
        for lang in missing:
            print("No replaced copy of '%s' to drop." % lang)
        source_langs = [lang for lang in source_langs if lang not in missing]
        if not source_langs:
            return
    ensure_source_exists()
    if yes or click.confirm("This will permanently destroy all data in the "
                            "configured database. Continue?"):
        current_app.tmdb.drop_db(source_langs)
        langs = "', '".join(source_langs)
        print("Successfully dropped the database for '%s'." % langs)


@click.command('deploy_db')
@build_option
@with_appcontext
def deploy_db(build):
    """Optimise the database for deployment."""
    use_build_schemas(build)
    ensure_source_exists()
    if not click.confirm("This will permanently alter the database. Continue?"):
        return
    for slang in current_app.tmdb.source_langs:
        print('Optimising source language "%s"...' % slang)
        current_app.tmdb.deploy(slang)
        print("Finished optimising for language %s" % slang)
    print("Successfully altered the database for deployment.")


@click.command('tmdb_stats')
@build_option
@with_appcontext
def tmdb_stats(build):
    """Print some (possibly) interesting figures about the TM DB."""
    use_build_schemas(build)
    ensure_source_exists()
    db_name = current_app.config.get("DB_NAME")

    cursor = current_app.tmdb.get_cursor()
    query = """SELECT pg_size_pretty(pg_database_size(%s))"""
    cursor.execute(query, (db_name,))
    result = cursor.fetchone()
    print("Complete database (%s):\t%s" % (db_name, result[0]))

    for slang in current_app.tmdb.source_langs:
        print()
        print("Source language:", slang)
        cursor = current_app.tmdb.get_cursor(current_app.tmdb.schema(slang))
        query = """SELECT
            pg_size_pretty(pg_total_relation_size('sources')),
            pg_size_pretty(pg_total_relation_size('targets')),
            pg_size_pretty(pg_relation_size('sources')),
            pg_size_pretty(pg_relation_size('targets'))
        ;"""
        cursor.execute(query)

        result = cursor.fetchone()
        print("Complete size of sources:\t%s" % result[0])
        print("Complete size of targets:\t%s" % result[1])
        print("sources (table only):\t%s" % result[2])
        print("targets (table only):\t%s" % result[3])

        query = sql.SQL("""COPY (
            SELECT relname,
                   indexrelname,
                   pg_size_pretty(pg_relation_size(CAST(indexrelname as text)))
            FROM pg_stat_user_indexes
            WHERE schemaname = {}
            ORDER BY pg_relation_size(CAST(indexrelname as text)) DESC
        ) TO STDOUT
        ;""").format(sql.Literal(current_app.tmdb.schema(slang)))
        summary = current_app.tmdb.import_summary(slang)
        if summary:
            print("Imports (block, files, languages, units, skipped, last):")
        for block, files, langs, units, skipped, last in summary:
            print("%s\t%d\t%d\t%d\t%d\t%s" % (
                block or '-', files, langs, units, skipped, last.date()))
        logging.info("\nIndex sizes:")
        with cursor.copy(query) as copy:
            for data in copy:
                sys.stdout.write(bytes(data).decode("utf-8"))


@click.command('log_summary')
@click.option('--rates', is_flag=True,
              help="Also measure each client's lookup rate (ordinary and prefetch).")
@click.option('--rate', type=click.FloatRange(min=0, min_open=True),
              help='With --burst: count the lookups a limit_req of this rate a second would refuse.')
@click.option('--burst', type=click.IntRange(min=0),
              help="The limit_req burst for --rate.")
@click.argument('logs', nargs=-1, required=True, type=click.Path(exists=True, dir_okay=False))
def log_summary(rates, rate, burst, logs):
    """Count the API requests in nginx access logs by kind: ordinary
    lookups, prefetches and bulk fetches (from Sec-Purpose)."""
    if (rate is None) != (burst is None):
        raise click.UsageError("--rate and --burst go together.")
    if rate is not None and not math.isfinite(rate):
        raise click.UsageError("--rate must be a number.")
    counts = logsummary.summarise(logs)
    print("kind\trequests\tlimited (429)")
    for kind in logsummary.KINDS:
        print("%s\t%d\t%d" % (kind, *counts[kind]))
    if not rates and rate is None:
        return
    clients = logsummary.lookups_per_second(logs)
    print()
    print("clients\t%d" % len(clients))
    if not clients:
        return
    per_second, per_minute = zip(*map(logsummary.peaks, clients))
    per_second, per_minute = sorted(per_second), sorted(per_minute)
    print("peak lookups\tper second\tper minute")
    for share in (50, 90, 99, 100):
        print("%s\t%d\t%d" % ("max" if share == 100 else "%d%%" % share,
                              logsummary.percentile(per_second, share),
                              logsummary.percentile(per_minute, share)))
    if rate is not None:
        refused = [logsummary.over_limit(c, rate, burst) for c in clients]
        print("refused at %g a second, burst %d\t%d lookups\t%d clients" % (
            rate, burst, sum(refused), sum(1 for n in refused if n)))


@click.command('update_stats')
@click.option('--logs', 'patterns', multiple=True, metavar='PATTERN',
              help="Also count the lookups per day in these nginx access logs (a glob, "
              "such as live-nginx.access.log*; may be repeated).")
@click.option('--only-use', is_flag=True,
              help="Only count the lookups in --logs; leave the translation figures.")
@click.option('--legacy-only', 'snapshot', metavar='NAME',
              help="Instead, add to the history the data served before the first rebuild "
              "with fetched blocks, from snapshot NAME (as snapshot_db --name), dated --until.")
@click.option('--until', metavar='TIME',
              help="With --legacy-only: when that first rebuild swapped in (ISO 8601, in UTC).")
@click.option('-s', '--source-language', 'slang', default='en', show_default=True,
              help="With --legacy-only: the source language.")
@with_appcontext
def update_stats(patterns, only_use, snapshot, until, slang):
    """Compute the statistics page's figures from the live data."""
    filename = stats.path(current_app.config)
    if snapshot or until:
        if not (snapshot and until) or patterns or only_use:
            raise click.UsageError("--legacy-only needs --until, and neither goes with "
                                   "--logs or --only-use.")
        try:
            entry = stats.legacy_only(filename, current_app.tmdb, lang_to_table(slang),
                                      snapshot, until)
        except ValueError as e:
            raise click.ClickException(str(e))
        print("%s: legacy only until %s: %d sources, %d targets in %d languages." % (
            slang, entry["built"], entry["sources"], entry["targets"], entry["languages"]))
        print("Updated the statistics in %s." % filename)
        return
    if only_use and not patterns:
        raise click.UsageError("--only-use needs --logs.")
    logs = sorted({log for pattern in patterns for log in glob.glob(os.path.expanduser(pattern))
                   if os.path.isfile(log)})
    if patterns and not logs:
        raise click.UsageError("No logs match %s." % ", ".join(patterns))
    if not only_use:
        for slang, figures in stats.update_tm(filename, current_app.tmdb).items():
            print("%s: %d sources, %d targets in %d languages, %d blocks." % (
                slang, figures["sources"], figures["targets"], len(figures["languages"]),
                len(figures["blocks"])))
    if logs:
        days = stats.update_use(filename, logs)
        print("Lookups counted on %d days from %d logs." % (len(days), len(logs)))
    print("Updated the statistics in %s." % filename)


def spdx_expression(ctx, param, value):
    if value is None:
        return None
    try:
        return normalise_licence(value)
    except ValueError as e:
        raise click.BadParameter(str(e))


def file_checksum(filename):
    digest = hashlib.sha256()
    with open(filename, 'rb') as f:
        for chunk in iter(lambda: f.read(1 << 20), b''):
            digest.update(chunk)
    return digest.hexdigest()


class BuildTMDB(object):
    """Populate Translation Memory database from bilingual translation files"""

    def __init__(self, block=None, licence=None):
        self.block = block
        self.licence = licence
        self.files = self.units = self.skipped = 0
        # (file, reason) for each file that couldn't be imported.
        self.failed = []

    def run(self, slang, tlang, project_style, filename, profile_name, verbose):
        """Wrapper to implement profiling if requested.

        Returns the files that couldn't be imported, with the reason.
        """
        ensure_source_exists()
        if profile_name:
            import cProfile
            from amagama.profiling import KCacheGrind
            profiler = cProfile.Profile()
            profiler.runcall(self.real_run, slang, tlang, project_style,
                             filename, verbose)
            profile_file = open(profile_name, 'w+')
            KCacheGrind(profiler).output(profile_file)
            profile_file.close()
        else:
            self.real_run(slang, tlang, project_style, filename, verbose)
        return self.failed

    def real_run(self, slang, tlang, project_style, filename, verbose):
        self.source_lang = slang
        self.target_lang = tlang
        self.project_style = project_style

        # A simple local cache to help speed up imports
        from flask_caching import Cache
        cache = Cache(current_app, config={
            'CACHE_TYPE': 'SimpleCache',
            'CACHE_THRESHOLD': 100000,
        })
        current_app.cache = cache

        for source_lang in current_app.tmdb.source_langs:
            current_app.tmdb.init_imports(source_lang)

        if not os.path.exists(filename):
            logging.error("Cannot process %s: does not exist", filename)
            self.failed.append((filename, "does not exist"))
        elif os.path.isdir(filename):
            self.handledir(filename, verbose)
        else:
            self.handlefile(filename, verbose)

        print("Imported %d files: %d units (%d skipped)." % (self.files, self.units, self.skipped))
        if self.failed:
            print("Couldn't import %d files:" % len(self.failed))
            for path, reason in self.failed:
                print("  %s: %s" % (path, reason))

    def handlefile(self, filename, verbose):
        if verbose:
            print("Importing %s" % filename)

        try:
            stores = open_pieces(filename)
            in_pieces = stores is not None
            stores = iter(stores) if in_pieces else iter([open_store(filename)])
            # The languages and style come from the first piece.
            store = next(stores, None) or open_store(filename)
            source_lang = self.source_lang or store.getsourcelanguage()
            target_lang = self.target_lang or store.gettargetlanguage()
            project_style = self.project_style or store.getprojectstyle()

            if not target_lang:
                short = os.path.splitext(os.path.split(filename)[1])[0]
                if langcode_ire.match(short):
                    target_lang = short
                else:
                    long, short = os.path.split(os.path.split(filename)[0])
                    if langcode_ire.match(short) and short not in ('po', 'www', 'gtk'):
                        target_lang = short
                    else:
                        short = os.path.split(long)[1]
                        if langcode_ire.match(short) and short not in ('po', 'www', 'gtk'):
                            detected = LanguageIdentifier().identify_target_lang(store.units)
                            if short == detected:
                                target_lang = short
                                print('Guessing language "%s" for %s' % (short, filename))

            if not source_lang or not target_lang:
                logging.error("Missing source or target language. Won't "
                              "import %s", filename)
                self.failed.append((filename, "missing source or target language"))
                return
        except ValueError as e:
            if "Unknown filetype" not in str(e):
                logging.exception("Error while handling: %s", filename)
                self.failed.append((filename, "%s: %s" % (type(e).__name__, e)))
            return
        except Exception as e:
            logging.exception("Error while processing: %s", filename)
            self.failed.append((filename, "%s: %s" % (type(e).__name__, e)))
            return

        # Do something useful with the store and the database.
        try:
            logging.info("Importing strings from: %s", filename)
            iid = current_app.tmdb.start_import(source_lang, target_lang, filename,
                                                self.block, self.licence)
            units = skipped = 0
            for store in itertools.chain([store], stores):
                added = current_app.tmdb.add_store(store, source_lang, target_lang,
                                                   project_style, commit=in_pieces, iid=iid)
                units += added
                # A plural stored as two pairs is one unit, not skipped less.
                skipped += sum(1 for u in store.units if u.istranslatable()) - (
                    added - getattr(store, "plural_pairs", 0))
            current_app.tmdb.finish_import(source_lang, iid, units, skipped,
                                           file_checksum(filename))
            self.files += 1
            self.units += units
            self.skipped += skipped
        except Exception:
            logging.exception("Error importing strings from: %s", filename)
            raise

    def handlefiles(self, dirname, filenames, verbose):
        for filename in filenames:
            pathname = os.path.join(dirname, filename)
            if os.path.isdir(pathname):
                self.handledir(pathname, verbose)
            else:
                ext = os.path.splitext(pathname)[-1]
                if ext.lower() in {'.txt', '.utf8', '.pot', '.csv', '.tab'}:
                    continue
                self.handlefile(pathname, verbose)

    def handledir(self, dirname, verbose):
        path, name = os.path.split(dirname)
        if name in VCS_DIRECTORIES:
            return
        entries = os.listdir(dirname)
        self.handlefiles(dirname, entries, verbose)


@click.command('build_tmdb')
@click.option('--source-language', '-s', 'slang', default=None)
@click.option('--target-language', '-t', 'tlang', default=None)
@click.option('--project-style', default=None)
@click.option('--input', '-i', 'filename', required=True,
             help="A file or directory to use")
@click.option('--profile', '-p', 'profile_name', default=None,
             help="Write cProfile/KCacheGrind output to this file")
@click.option('--verbose', is_flag=True, default=False)
@click.option('--block', default=None,
              help="Name the set these files belong to, e.g. gnome-51")
@click.option('--licence', default=None, callback=spdx_expression,
              help="SPDX licence expression of the files, e.g. GPL-2.0-or-later")
@build_option
@with_appcontext
def build_tmdb(slang, tlang, project_style, filename, profile_name, verbose,
               block, licence, build):
    """Populate Translation Memory database from bilingual translation files"""
    use_build_schemas(build)
    if BuildTMDB(block, licence).run(slang, tlang, project_style, filename, profile_name,
                                     verbose):
        raise SystemExit(1)


@click.command('migrate_db')
@with_appcontext
def migrate_db():
    """Copy an old database (sources_<lang> tables) into per-language schemas."""
    tmdb = current_app.tmdb
    langs = tmdb.old_layout_langs()
    if not langs:
        print("No old sources_<lang> tables found.")
        return
    for slang in langs:
        if slang in tmdb.source_langs:
            print("Skipping '%s': already migrated." % slang)
            continue
        sources, targets = tmdb.migrate_old_layout(slang)
        print("Copied '%s': %d sources, %d targets." % (slang, sources, targets))
    print("The old tables are unchanged. Run deploy_db to build the search indexes.")


@click.command('repair_mojibake')
@click.option('--apply', is_flag=True,
              help="Write the fixes. Without it, only report them.")
@with_appcontext
def repair_mojibake(apply):
    """Undo UTF-8 text that was imported as Latin-1 or Windows-1252."""
    ensure_source_exists()
    for slang in sorted(current_app.tmdb.source_langs):
        sources, targets, unconverted = current_app.tmdb.repair_mojibake(slang, apply)
        print("%s '%s': %d sources, %d targets." % (
            "Fixed" if apply else "Would fix", slang, sources, targets))
        for table, text in unconverted:
            print("  Not converted (%s): %r" % (table, text))
    if not apply:
        print("Nothing was changed. Run with --apply to write the fixes.")


def snapshot_name(ctx, param, value):
    if not re.fullmatch('[a-z][a-z0-9]*', value) or value in ('build', 'old'):
        raise click.BadParameter("use lower-case letters and digits, not build or old")
    return value


snapshot_option = click.option(
    '--name', required=True, callback=snapshot_name,
    help="Snapshot name: the schema is _<name>_<lang>, e.g. _legacy_en",
)


@click.command('check_units')
@source_language_option
@click.option('--target-language', '-t', 'target_langs', multiple=True,
              help="Target language to check (may be repeated). Default: all.")
@click.option('--examples', default=3, show_default=True, help="Examples to show per check.")
@click.option('--top', default=10, show_default=True,
              help="Languages and blocks to list per check.")
@click.option('--ttk', is_flag=True,
              help="Also run translate-toolkit's checks (UNIT_CHECKS_TTK).")
@click.option('--check', 'names', multiple=True,
              help="Run only this check (may be repeated), amaGama's or translate-toolkit's.")
@click.option('--workers', type=click.IntRange(min=1), default=None,
              help="Processes running the checks. Default: UNIT_CHECKS_WORKERS.")
@click.option('--sample', default=None, metavar='CHECK',
              help="Run only this check and list --examples of its failures per language.")
@click.option('--seed', type=int, default=None, help="Seed for choosing examples.")
@click.option('--by-source', type=click.Path(dir_okay=False, allow_dash=True), default=None,
              metavar='FILE', help="Write each source language, block and language's targets "
              "and failures per check, tab-separated ('-': standard output, the report going "
              "to standard error).")
@click.option('--suggest-weights', is_flag=True,
              help="Suggest lower weights for blocks failing more than the rest: by the "
              "--check checks, else those rebuilds leave out. Nothing is changed.")
@build_option
@with_appcontext
def check_units(source_langs, target_langs, examples, top, ttk, names, workers, sample, seed,
                by_source, suggest_weights, build):
    """Report stored translations that look broken. Nothing is changed."""
    from amagama import unit_checks
    use_build_schemas(build)
    ensure_source_exists()
    chosen = list(names)
    names = [sample] if sample else chosen or unit_checks.default_names() + (
        unit_checks.configured_ttk(current_app.config) if ttk else [])
    weigh = None
    if suggest_weights:
        weigh = chosen or unit_checks.leave_out(current_app.config)
        names = names + weigh
    elif by_source:
        weigh = []
    try:
        names = unit_checks.check_names(names)
        weigh = weigh if weigh is None else unit_checks.check_names(weigh)
    except ValueError as e:
        raise click.UsageError(str(e))
    # Only translate-toolkit's checks and weights need the sources file.
    blocks = sources_file_blocks() if suggest_weights or set(names) - set(
        unit_checks.default_names()) else []
    styles = {block.name: block.checker for block in blocks if block.checker}
    # The table on standard output, the report goes to standard error.
    out = functools.partial(print, file=sys.stderr) if by_source == '-' else print
    tmdb = current_app.tmdb
    with (click.open_file(by_source, 'w', encoding='utf-8') if by_source
          else contextlib.nullcontext()) as table:
        for n, slang in enumerate(source_langs):
            report = unit_checks.check_units(
                tmdb.get_cursor().connection, tmdb.schema(lang_to_table(slang)),
                [lang_to_table(lang) for lang in target_langs], examples, names, styles,
                unit_checks.workers(current_app.config, workers), sample, random.Random(seed),
                weigh)
            out("Checked '%s': %d targets in %d languages." % (
                slang, report.targets, len(report.languages)))
            for line in report.moved_lines():
                out(line)
            if table is not None:
                for row in report.source_table(slang, names, header=not n):
                    table.write("\t".join(str(field) for field in row) + "\n")
            if sample:
                out(next(report.summary([sample])))
                for line in report.sample_lines():
                    out("  " + line)
                continue
            for line in report.lines(names, top):
                out(line)
            if suggest_weights:
                weights = {block.name: block.weight for block in blocks}
                for line in report.weight_lines(weigh, weights):
                    out(line)


def sources_file_blocks():
    """The sources file's blocks, disabled ones too; exits on a sources file
    that isn't valid."""
    try:
        return load_sources(current_app.config.get('UPDATER_SOURCES'), disabled=True)
    except (OSError, ValueError) as e:
        print(e)
        raise SystemExit(1)


@click.command('snapshot_db')
@source_language_option
@snapshot_option
@with_appcontext
def snapshot_db(source_langs, name):
    """Keep a copy of the live data that each rebuild can load."""
    for slang in source_langs:
        try:
            sources, targets = current_app.tmdb.snapshot(slang, name)
        except ValueError as e:
            print(e)
            raise SystemExit(1)
        print("Saved '%s' as _%s_%s: %d sources, %d targets." % (slang, name, slang, sources, targets))


@click.command('load_snapshot')
@source_language_option
@snapshot_option
@click.option('--block', default=None, help="Name to record the snapshot under, e.g. legacy-2019")
@click.option('--licence', default=None, callback=spdx_expression,
              help="SPDX licence expression of the snapshot")
@with_appcontext
def load_snapshot(source_langs, name, block, licence):
    """Copy a snapshot into the empty build schemas."""
    current_app.tmdb.use_schemas(BUILD_PREFIX)
    for slang in source_langs:
        try:
            *counts, left_out = current_app.tmdb.load_snapshot(slang, name, block, licence)
        except ValueError as e:
            print(e)
            raise SystemExit(1)
        print("Loaded _%s_%s into %s%s: %d sources (%d skipped), %d targets (%d skipped)."
              % ((name, slang, BUILD_PREFIX, slang) + tuple(counts)))
        if left_out:
            print("Not language codes, skipped: %s" % snapshot_left_out(left_out))


def use_retirements(cache_dir):
    """Download ISO 639-3's retired codes if the copy is old, and use them."""
    filename = retirements.path(current_app.config, cache_dir)
    note = retirements.refresh(filename)
    if note:
        print(note)
    languages.use_retirements(retirements.load(filename))
    _table_name_cache.clear()


def configured_blocks(tags=()):
    """The sources file's blocks in the configured set, and with any of tags
    if given; exits on a sources file or tag that isn't valid."""
    try:
        blocks = select(load_sources(current_app.config.get('UPDATER_SOURCES')),
                        current_app.config.get('UPDATER_TAGS'),
                        current_app.config.get('UPDATER_EXCLUDE_TAGS', ()))
        return select(blocks, list(tags)) if tags else blocks
    except (OSError, ValueError) as e:
        print(e)
        raise SystemExit(1)


# The longest a fetch run waits at its end for a closed host's wait to end,
# to fetch the blocks skipped for it (#4166).
LATE_WAIT = 5 * 60


@click.command('fetch_sources')
@click.option('--block', 'block_names', multiple=True,
              help="Only this block (may be repeated).")
@click.option('--tag', 'tags', multiple=True, type=click.Choice(TAGS),
              help="Only blocks with this tag (may be repeated).")
@click.option('--check', is_flag=True,
              help="Only list the blocks that changed since they were last fetched.")
@with_appcontext
@remembered_commits()
def fetch_sources(block_names, tags, check):
    """Download the translations in the sources file.

    After fetching every block, the shared git repositories no block of the
    sources file uses are removed.
    """
    cache_dir = os.path.expanduser(current_app.config.get('UPDATER_CACHE_DIR'))
    use_retirements(cache_dir)
    blocks = configured_blocks(tags)
    unknown = set(block_names) - {block.name for block in blocks}
    if unknown:
        raise click.UsageError("No block named %s." % ", ".join(sorted(unknown)))
    configured, later = blocks, 0
    if block_names:
        blocks = [block for block in blocks if block.name in block_names]
    else:
        blocks, later = limit_first_fetches(
            blocks, cache_dir, current_app.config.get('UPDATER_FIRST_FETCHES'))
        if later:
            print("Blocks not fetched yet, left for later runs: %d." % later)
    failed = False
    unchanged = 0

    def one(block):
        """Fetch block (or check it): "fetched", "unchanged", "failed", or
        the HostClosed it was skipped for."""
        nonlocal failed, unchanged
        outcome = "fetched"
        try:
            if check:
                if block.changed(cache_dir):
                    print(block.name)
            elif not block_names and not block.changed(cache_dir):
                unchanged += 1
                outcome = "unchanged"
            else:
                state = block.fetch(cache_dir)
                print("%s: %d files, %d languages." % (
                    block.name, len(state['files']), len({entry[1] for entry in state['files']})))
                for code, sources in state['merged_languages'].items():
                    print("%s: codes merged: %s -> %s" % (block.name, ", ".join(sources), code))
                if state['unknown_languages']:
                    print("%s: not language codes, skipped: %s" % (
                        block.name, described(state['unknown_languages'])))
                if state.get('retired_languages'):
                    print("%s: retired codes: %s" % (
                        block.name, described_retired(state['retired_languages'])))
                if state.get('outside_links'):
                    print("%s: symlinks leading outside the block, skipped: %s" % (
                        block.name, ", ".join(state['outside_links'])))
                if state.get('no_template'):
                    print("%s: no English template, skipped: %s" % (
                        block.name, ", ".join(state['no_template'])))
                if block.mirror_note(cache_dir):
                    print("%s: %s" % (block.name, block.mirror_note(cache_dir)))
        except HostClosed as e:
            # Not the source's failure: it keeps its last fetch and stays
            # due (#4141). Its failures in a row end here; the skip is
            # recorded instead (#4209). A check records nothing.
            print("%s: skipped: %s" % (block.name, e))
            if not check:
                block.record_skip(cache_dir, e)
            return e
        except FetchError as e:
            block.clear_skip(cache_dir)
            failures = block.record_failure(cache_dir, e)
            often = (" (%d runs in a row)" % failures["runs"]
                     if failures["runs"] >= FAILURES_TO_REPORT else "")
            print("%s: failed%s: %s" % (block.name, often, e))
            failed = True
            return "failed"
        if check:
            return "checked"
        block.clear_failures(cache_dir)
        block.clear_skip(cache_dir)
        return outcome
    # A host that rate-limits the run for long is skipped, not waited for (#4129).
    # Its blocks skipped so far are tried once more as soon as its wait is
    # over, in the order they were skipped, and at the end those whose wait
    # ends within LATE_WAIT; a host that asks again isn't tried again in the
    # run (#4166). A check fetches nothing, so it doesn't.
    skipped, refused, outcomes = [], set(), collections.Counter()

    def again(at_end=False):
        # Until nothing is tried: a wait slept out, or a long fetch, can bring
        # a block passed over earlier into reach.
        tried = True
        while tried:
            tried = False
            for block, e in list(skipped):
                if e.host in refused:
                    continue
                wait = e.until - time.time()
                if wait > (LATE_WAIT if at_end else 0):
                    continue
                if wait > 0:
                    time.sleep(wait + 1)
                tried = True
                skipped.remove((block, e))
                outcome = one(block)
                if isinstance(outcome, HostClosed):
                    # The host that asked, which may not be the one it
                    # was skipped for.
                    refused.add(outcome.host)
                    skipped.append((block, outcome))
                    outcome = "skipped"
                outcomes[outcome] += 1
    with closing_rate_limited_hosts():
        for block in blocks:
            outcome = one(block)
            if isinstance(outcome, HostClosed):
                skipped.append((block, outcome))
            if not check:
                again()
        if not check:
            again(at_end=True)
    if outcomes:
        print("Tried again after their hosts' waits: %d blocks: %d fetched, %d unchanged, "
              "%d failed; %d still skipped." % (
                  sum(outcomes.values()), outcomes["fetched"], outcomes["unchanged"],
                  outcomes["failed"], len(skipped)))
    if unchanged:
        print("Unchanged since the last fetch: %d blocks." % unchanged)
    if not (block_names or tags or check):
        unused = unused_repositories(
            load_sources(current_app.config.get('UPDATER_SOURCES'), disabled=True), cache_dir)
        for path in unused:
            shutil.rmtree(path)
        if unused:
            print("Removed %d repositories no block uses." % len(unused))
        record_fetch(cache_dir, configured, later)
    if not check:
        print(peak_memory())
    if failed:
        raise SystemExit(1)


def peak_memory():
    """The process's peak resident size, and the largest of its children's
    (git, extraction tools, the rebuild's workers), as a line (#4235): the
    unit's memory peak counts the page cache too."""
    # Linux gives kilobytes, macOS bytes.
    scale = 1 if sys.platform == "darwin" else 1024
    own = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss * scale
    child = resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss * scale
    line = "Peak memory: %d MB" % round(own / 2**20)
    if child:
        line += ", the largest child %d MB" % round(child / 2**20)
    return line + "."


def record_fetch(cache_dir, blocks, waiting):
    """Record a run over every block in the statistics, for the alerts; a
    failure is reported, not raised."""
    failing = {}
    for block in blocks:
        failures = block.failures(cache_dir)
        if failures and failures["runs"] >= FAILURES_TO_REPORT:
            failing[block.name] = failures
    filename = stats.path(current_app.config, cache_dir)
    try:
        stats.update_fetch(filename, len(blocks), waiting, failing)
    except OSError as e:
        print("Couldn't update the statistics in %s: %s" % (filename, e))


@click.command('sources_status')
@click.option('--source-language', '-s', 'slang', default='en', show_default=True,
              help="Source language whose last build gives the units imported.")
@click.option('--tag', 'tags', multiple=True, type=click.Choice(TAGS),
              help="Only blocks with this tag (may be repeated).")
@click.option('--failing', is_flag=True, help="Only blocks whose last fetch failed.")
@click.option('--skipped', is_flag=True,
              help="Only blocks the last run skipped, their host having asked it to wait.")
@click.option('--empty', is_flag=True, help="Only blocks fetched or built with nothing to import.")
@click.option('--never-fetched', is_flag=True, help="Only blocks not fetched yet.")
@click.option('--json', 'as_json', is_flag=True, help="Print JSON, a list of block statuses.")
@with_appcontext
def sources_status(slang, tags, failing, skipped, empty, never_fetched, as_json):
    """Show how each block is doing: its last fetch, failures and last build."""
    cache_dir = os.path.expanduser(current_app.config.get('UPDATER_CACHE_DIR'))
    blocks = configured_blocks(tags)
    try:
        imported = {row[0]: row[3] or 0 for row in current_app.tmdb.import_summary(slang)}
    except Exception as e:
        click.echo("Units imported not known: %s" % e, err=True)
        imported = {}
    statuses = [status.block_status(block, cache_dir, imported) for block in blocks]
    if failing:
        statuses = [s for s in statuses if s["failures"]]
    if skipped:
        statuses = [s for s in statuses if s["skipped"]]
    if empty:
        statuses = [s for s in statuses if status.is_empty(s)]
    if never_fetched:
        statuses = [s for s in statuses if s["fetched"] is None]
    if as_json:
        click.echo(json.dumps(statuses, indent=1))
        return
    for one in statuses:
        for line in status.describe(one):
            click.echo(line)
    click.echo("%d blocks." % len(statuses), err=True)


@click.command('check_sources')
@click.option('--remote', is_flag=True,
              help="Also check that each git block's repository has its ref and files.")
@click.option('--block', 'block_names', multiple=True,
              help="Only this block (may be repeated), with --remote.")
@click.option('--tag', 'tags', multiple=True, type=click.Choice(TAGS),
              help="Only blocks with this tag (may be repeated), with --remote.")
@with_appcontext
def check_sources(remote, block_names, tags):
    """Check the sources file, and with --remote what its git blocks read."""
    try:
        every = load_sources(current_app.config.get('UPDATER_SOURCES'), disabled=True)
    except (OSError, ValueError) as e:
        print(e)
        raise SystemExit(1)
    print("%d blocks, %d disabled." % (len(every), sum(1 for b in every if not b.enabled)))
    if not remote:
        return
    blocks = configured_blocks(tags)
    if block_names:
        unknown = set(block_names) - {block.name for block in blocks}
        if unknown:
            raise click.UsageError("No block named %s." % ", ".join(sorted(unknown)))
        blocks = [block for block in blocks if block.name in block_names]
    problems = status.check_remote(blocks)
    for name, found in problems.items():
        for problem in found:
            print("%s: %s" % (name, problem))
    print("%d git blocks checked, %d with problems." % (
        sum(1 for block in blocks if block.source == "git"), len(problems)))
    if problems:
        raise SystemExit(1)


@click.command('sources_pot')
@click.option('--check', is_flag=True,
              help="Exit 1 if amagama/po/sources/sources.pot isn't current; write nothing.")
def sources_pot(check):
    """Write the template for translating block titles, from amaGama's own sources file."""
    from amagama.titles import TEMPLATE, template
    try:
        text = template(load_sources())
    except (OSError, ValueError) as e:
        print(e)
        raise SystemExit(1)
    write_pot(TEMPLATE, text, check, 'sources_pot')


@click.command('web_pot')
@click.option('--check', is_flag=True,
              help="Exit 1 if amagama/po/web/web.pot isn't current; write nothing.")
def web_pot(check):
    """Write the template for translating the lookup page, from its templates."""
    from amagama.webtext import TEMPLATE, template
    write_pot(TEMPLATE, template(), check, 'web_pot')


def write_pot(path, text, check, command):
    """Write text to the template at path, or with check exit 1 if it differs."""
    if check:
        try:
            with open(path, encoding='utf-8') as f:
                current = f.read() == text
        except FileNotFoundError:
            current = False
        if not current:
            print("%s is out of date: run amagama-manage %s." % (path, command))
            raise SystemExit(1)
        return
    with open(path, 'w', encoding='utf-8') as f:
        f.write(text)


# A generator's exit status when a server is only unavailable for now (still
# rate limited, say, after its retries): EX_TEMPFAIL.
UNAVAILABLE = 75


class Unavailable(click.ClickException):
    exit_code = UNAVAILABLE


def fetch_failed(error):
    """The ClickException a generator exits with for error."""
    return (Unavailable if error.transient else click.ClickException)(str(error))


def generator_options(tags):
    """The options of a command writing sources-file blocks for review, tags
    being the default tags of its blocks."""
    def options(command):
        return _generator_options(command, tags)
    return options


def _generator_options(command, tags):
    for option in reversed((
            click.option('--prefix', required=True, help="Start of each block's name, such as fedora."),
            click.option('--output', type=click.Path(dir_okay=False),
                         help="File to write; else standard output."),
            click.option('--min-age-days', type=click.IntRange(min=0), default=60, show_default=True,
                         help="Days after a fetch before each block is checked again."),
            click.option('--weight', type=click.FloatRange(0, MAX_WEIGHT), default=1,
                         show_default=True, help="Each block's default weight in lookups."),
            click.option('--tag', 'tags', multiple=True, default=tags, show_default=True,
                         type=click.Choice(TAGS), help="The blocks' tags (may be repeated)."),
            click.option('--report', type=click.Path(dir_okay=False),
                         help="Markdown file to write of the blocks new, gone and disabled since "
                         "the last run, for review."))):
        command = option(command)
    return command


def shared_repositories():
    """generate.shared_repositories() of the cache's, if there is a cache."""
    cache_dir = os.path.expanduser(current_app.config.get('UPDATER_CACHE_DIR'))
    return generate.shared_repositories(
        os.path.join(cache_dir, REPOSITORIES) if os.path.isdir(cache_dir) else None)


def with_shared_repositories(command):
    """command, run with shared_repositories()."""
    @functools.wraps(command)
    def wrapped(*args, **kwargs):
        with shared_repositories():
            return command(*args, **kwargs)
    return wrapped


def generated_sources():
    """The sources file's blocks, disabled ones too, for a generator: none
    without a sources file, but one that doesn't load stops it, as its
    blocks would be lost."""
    path = current_app.config.get('UPDATER_SOURCES')
    try:
        if path:
            os.stat(path)
    except FileNotFoundError:
        return []
    except OSError:
        pass
    try:
        return load_sources(path, disabled=True)
    except (OSError, ValueError) as e:
        raise click.ClickException("The sources file doesn't load: %s" % e)


def generated_context(prefix):
    """generate.context() of the sources file, for writing blocks whose
    names start with prefix."""
    return generate.context(generated_sources(), prefix)


def generated_urls(prefix, host):
    """normal_url() of the repositories on host of the blocks whose names
    start with prefix: each block's own, or its mirror's."""
    found = set()
    for block in generated_sources():
        if block.name.startswith(prefix + "-") and block.source == "git":
            for url in (block.fetcher.settings.get("url"), block.fetcher.settings.get("mirror")):
                if url and urllib.parse.urlsplit(url).hostname == host:
                    found.add(generate.normal_url(url))
    return found


def gitlab_stats(signal, prefix, min_stars, pushed_since, token, log, deadline=None, held=None):
    """(stats as discovery.stats() gives them, skipped, normal_url() of the
    repositories read, whether some weren't) of GitLab.com's public projects
    with min_stars that commit signal's configuration, and of the blocks being
    regenerated. Once deadline (a time.monotonic()) has passed, no more
    projects are read. A block's project is read whatever its stats, held
    getting those the cuts would leave out (#4153)."""
    cache_dir = os.path.expanduser(current_app.config.get('UPDATER_CACHE_DIR'))
    lab = gitlab.GitLab(token, os.path.join(cache_dir, "gitlab-discovery.json"))
    try:
        projects = {generate.normal_url(project["web_url"]): project
                    for project in lab.projects(min_stars)}
        listed = len(projects)
        # The blocks being regenerated are read again, whatever their stars now;
        # one whose project is gone is read too, and dropped.
        regenerated = generated_urls(prefix, gitlab.HOST)
        for url in sorted(regenerated - set(projects)):
            project = lab.project(url.split("/", 1)[1])
            if project:
                projects[generate.normal_url(project["web_url"])] = project
        log("%d projects with at least %d stars%s%s." % (
            listed, min_stars, ", and %d more from the blocks being regenerated" % (
                len(projects) - listed) if len(projects) > listed else "",
            "; GitLab lists no more: raise --min-stars" if lab.truncated else ""))
        # Only those select() keeps, its licence aside, are read.
        kept, skipped = discovery.select(
            {url: gitlab.repository(project) for url, project in projects.items()},
            min_stars, pushed_since, licensed=False, existing=regenerated, held=held)
        stats, unread = {}, set()
        for kept_repository in kept:
            project = projects[generate.normal_url(kept_repository["url"])]
            if deadline is not None and time.monotonic() >= deadline:
                unread.add(generate.normal_url(project["web_url"]))
                continue
            if lab.has_config(project, signal):
                stats[project["web_url"]] = gitlab.licensed(lab, project, log)
            else:
                key = ("repositories", "no %s configuration where it's looked for" % signal)
                skipped[key] = skipped.get(key, 0) + 1
    finally:
        lab.save()
    if unread:
        log("Out of time: %d projects not read." % len(unread))
    return stats, skipped, (set(projects) | regenerated) - unread, bool(unread) or lab.truncated


def gitlab_licensed(log=None):
    """A function of a GitLab.com project's path giving its stats with its
    licence (gitlab.licensed()), or None if it isn't there; GITLAB_TOKEN's,
    if set. Licences are cached as gitlab_stats() caches them: its save()
    keeps what was read."""
    cache_dir = os.path.expanduser(current_app.config.get('UPDATER_CACHE_DIR'))
    lab = gitlab.GitLab(os.environ.get("GITLAB_TOKEN"),
                        os.path.join(cache_dir, "gitlab-discovery.json"))
    asked = []

    def repository(path, infer=True):
        asked.append(path)
        project = lab.project(path)
        return gitlab.licensed(lab, project, log, infer) if project else None

    def save():
        if asked:
            lab.save()
    repository.save = save
    # For a cut by stats, before the licences of the blocks left are read
    # (forge_licences()): no licence file is read (#4197).
    repository.stats = lambda path: repository(path, infer=False)
    return repository


def generated_written(prefix):
    """generate.written() of the sources file, for blocks whose names start
    with prefix."""
    return generate.written(generated_sources(), prefix)


def existing_urls(written):
    """The repository URLs, and mirrors, of generated_written()'s blocks:
    kept whatever their stats (#4153)."""
    return {settings[key] for settings in written.values() for key in ("url", "mirror")
            if settings.get(key)}


def failed_repositories(prefix, found, failed):
    """The blocks written with prefix, not in found, whose repositories (or
    mirrors) are in failed: couldn't be read this time, so kept as they were."""
    names = {block["name"] for block in found}
    return [settings for name, settings in sorted(generated_written(prefix).items())
            if name not in names and {generate.normal_url(settings.get(key))
                                      for key in ("url", "mirror") if settings.get(key)} & failed]


def generated_repositories(prefix):
    """The GitHub repositories ("owner/name") of the blocks whose names start
    with prefix: each block's own, or its mirror's."""
    existing = generated_sources()
    found = set()
    for block in existing:
        if block.name.startswith(prefix + "-") and block.source == "git":
            settings = block.fetcher.settings
            name = discovery.github_name(settings.get("url")) or \
                discovery.github_name(settings.get("mirror"))
            if name:
                found.add(name)
    return found


def generated_file(path):
    """Whether the sources file at path is a generated one: it starts with
    the header a generator writes, or has a [generator] table."""
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            text = f.read()
    except OSError:
        return False
    return text.startswith("# Generated by: ") or \
        re.search(r"(?m)^\[generator\]$", text) is not None


def defined_elsewhere(output):
    """The names of the sources file's blocks, disabled ones too, kept by
    hand: in a file that isn't a generated one, nor output (the file being
    written). Another generated file isn't counted, so a file regenerated
    to a scratch path keeps its blocks."""
    target = os.path.realpath(output) if output else None
    try:
        blocks = load_sources(current_app.config.get('UPDATER_SOURCES'), disabled=True)
    except (OSError, ValueError):
        return set()
    files = {}
    for block in blocks:
        path = os.path.realpath(block.path)
        if path not in files:
            files[path] = path != target and not generated_file(path)
    return {block.name for block in blocks if files[os.path.realpath(block.path)]}


def write_generated(found, skipped, command, min_age_days, weight, tags, output, disabled=None,
                    names=None, report=None, note=None, by_name=False, previous=None, held=None):
    """Write found blocks for review, then report them and skipped:
    {(what, reason): count}. A block named in disabled stays disabled, with
    its reason; one not found again is kept as it was, so it doesn't come
    back enabled when it is. previous is the blocks as written before
    (generate.written()): a languages entry the generator didn't give, added
    by hand, is kept, and so is a licence set by hand
    (generate.with_hand_licences()). names is the generate.Names of the last run's
    blocks; report a Markdown file to write of what changed since then, with
    note, if given, under its first line, and held, {URL: reason}, the
    repositories kept as they already had blocks though the cuts would leave
    them out now (#4153). by_name writes the blocks sorted by name, the
    disabled ones too."""
    # The command as data, which regenerate reruns (#4104): a list, so an
    # argument with a space stays one.
    generator = list(command) + ["--min-age-days", str(min_age_days)]
    if weight != 1:
        generator += ["--weight", "%g" % weight]
    for tag in tags:
        generator += ["--tag", tag]
    header = ("Generated by: amagama-manage %s\n"
              "Review before use: drop what amaGama shouldn't import.") % " ".join(generator)
    defaults = {"source": "git"}
    if min_age_days:
        defaults["min_age_days"] = min_age_days
    if weight != 1:
        defaults["weight"] = weight
    if tags:
        defaults["tags"] = list(tags)
    disabled = disabled or {}
    # Only those whose blocks are written: a repository kept past the cuts
    # can still lose its block (its configuration gone, say).
    written_urls = {generate.normal_url(block[key]) for block in found
                    for key in ("url", "mirror") if block.get(key)}
    held = {url: reason for url, reason in (held or {}).items()
            if generate.normal_url(url) in written_urls}
    # A disabled block's hand mapping and licence too, so enabling it later
    # keeps them.
    written = dict(disabled, **(previous or {}))
    if written:
        found = generate.with_added_languages(found, written)
    found = generate.with_hand_licences(found, written)
    found, missing = generate.with_disabled(found, disabled)
    # A block of the same name in another file, kept there by hand, stays
    # there: writing it here too would name it twice (#4169).
    elsewhere = defined_elsewhere(output)
    kept_elsewhere = sorted(block["name"] for block in found if block["name"] in elsewhere)
    if kept_elsewhere:
        found = [block for block in found if block["name"] not in elsewhere]
        click.echo("Left out %d blocks kept in another file: %s." % (
            len(kept_elsewhere), ", ".join(kept_elsewhere)), err=True)
    if by_name:
        found.sort(key=lambda block: block["name"])
    text = generate.toml(found, header, defaults, generator)
    if output:
        with open(output, "w", encoding="utf-8") as f:
            f.write(text)
    else:
        click.echo(text, nl=False)
    click.echo("%d blocks%s%s." % (
        len(found), ", %d disabled" % len(disabled) if disabled else "",
        " (%d not found again)" % missing if missing else ""), err=True)
    previous = names.before if names else set()
    new, gone = generate.changes(found, previous, disabled)
    click.echo("%d new and %d gone since the last run." % (len(new), len(gone)), err=True)
    if report:
        # Why each gone block may have gone: its repository read again (#4151).
        notes = discovery.gone_notes(gone, written, generated_sources()) if gone else {}
        with open(report, "w", encoding="utf-8") as f:
            f.write(generate.report(found, previous, disabled, " ".join(command), note, held,
                                    notes))
    for (what, reason), count in sorted(skipped.items()):
        click.echo("Skipped %d %s: %s." % (count, what, reason), err=True)
    if held:
        click.echo("Kept %d repositories that already had blocks, though the cuts would leave "
                   "them out now (#4153)." % len(held), err=True)


@click.command('weblate_sources')
@click.argument('url')
@click.option('--project', 'projects', multiple=True, default=["*"], show_default=True,
              help="Glob of the project slugs to include; repeatable.")
@click.option('--docs', multiple=True, help="Glob of documentation, project or "
              "project/component, imported with segmentation; repeatable.")
@click.option('--no-verify', is_flag=True, help="Don't check blocks against their "
              "repositories.")
@click.option('--min-stars', type=click.IntRange(min=0),
              help="Keep only repositories with at least this many stars, not archived or forks; "
              "without it, every repository. GitHub's stats need GITHUB_TOKEN.")
@click.option('--pushed-since', type=click.DateTime(formats=["%Y-%m-%d"]),
              help="With --min-stars: and pushed on or since this date.")
@click.option('--keep-host', 'keep_hosts', multiple=True,
              help="With --min-stars: a host whose repositories are all kept; repeatable.")
@click.option('--min-units', type=click.IntRange(min=0), default=0,
              help="Leave out a new or changed block with fewer translated units, not fuzzy, "
              "estimated from the files its check reads; 0: none.")
@generator_options(("platform",))
@with_appcontext
@with_shared_repositories
def weblate_sources(url, projects, docs, no_verify, min_stars, pushed_since, keep_hosts, min_units,
                    prefix, output, min_age_days, weight, tags, report):
    """Write sources-file blocks for a Weblate instance's projects, for review.

    Repositories that blocks in the sources file already import are left out,
    but for blocks with the same prefix, which this regenerates. With
    --min-stars, a repository on GitHub, GitLab.com or Codeberg is kept if
    it has that many stars, isn't archived or a fork and was pushed since
    --pushed-since; one on another host only if --keep-host names it (#3481).
    Each block new or reading differently since the last run is checked
    against its repository, and left out if it would import nothing, unless
    --no-verify.
    """
    if min_stars is None and (pushed_since or keep_hosts):
        raise click.UsageError("--pushed-since and --keep-host go with --min-stars.")
    names, covered, disabled = generated_context(prefix)
    previous = generated_written(prefix)
    cut, stats, held = {}, {}, {}

    def log(message):
        click.echo(message, err=True)
    gitlab_repository = gitlab_licensed(log)
    try:
        found, skipped = weblate.blocks(weblate.components(url), prefix, projects, docs, covered,
                                        names)
        if min_stars is not None:
            kept_hosts = {host.lower() for host in keep_hosts}
            urls = sorted({block["url"] for block in found if block.get("url") and (
                urllib.parse.urlsplit(block["url"]).hostname or "").lower() not in kept_hosts})
            stats = discovery.repository_stats(
                urls, os.environ.get("GITHUB_TOKEN"), gitlab_repository.stats, log=log)
            found, cut = discovery.cut_blocks(found, stats, min_stars,
                                              pushed_since.date() if pushed_since else None,
                                              keep_hosts, existing_urls(previous), held)
        # A component that states no licence: its repository's (#4110).
        unlicensed = [block["url"] for block in found
                      if block.get("url") and not block.get("licence")]
        if unlicensed:
            licences = discovery.forge_licences(unlicensed, os.environ.get("GITHUB_TOKEN"),
                                                gitlab_repository, stats, log=log)
            found = generate.forge_licensed(found, licences, previous)
    except FetchError as e:
        raise fetch_failed(e)
    finally:
        gitlab_repository.save()
    # Before comparing: a mapping added by hand doesn't make a block differ.
    found = generate.with_added_languages(found, previous)
    if not no_verify:
        # Only what's new or reads differently since the last run is checked.
        found, problems = generate.evaluate(found, previous, disabled, min_units=min_units)
        skipped.update(problems)
    command = ["weblate_sources", url, "--prefix", prefix]
    for pattern in projects:
        if pattern != "*":
            command += ["--project", pattern]
    for pattern in docs:
        command += ["--docs", pattern]
    # It changes what's written: a rerun keeps it (#4104).
    if no_verify:
        command += ["--no-verify"]
    if min_stars is not None:
        command += ["--min-stars", str(min_stars)]
    if pushed_since:
        command += ["--pushed-since", pushed_since.date().isoformat()]
    for host in keep_hosts:
        command += ["--keep-host", host]
    if min_units:
        command += ["--min-units", str(min_units)]
    skipped = {("components", reason): count for reason, count in skipped.items()}
    skipped.update(cut)
    write_generated(found, skipped,
                    command, min_age_days, weight, tags, output, disabled, names, report,
                    previous=previous, held=held)


def failing_readers(blocks):
    """{path: reread(block)} for failing.propose_all(): for each generated
    file whose generator reads repositories one by one, its blocks'
    repositories read again as its generator would."""
    readers = {}
    for path in sorted({block.path for block in blocks}):
        if not generated_file(path):
            continue
        try:
            generator = generator_of(path)
        except (OSError, ValueError, click.UsageError):
            continue
        read = failing.reader(generator)
        if not read or "--prefix" not in generator[:-1]:
            continue
        prefix = generator[generator.index("--prefix") + 1]
        names = generate.context(blocks, prefix)[0]

        def reread(block, read=read, prefix=prefix, names=names):
            # Read from its mirror, as its generator reads a mirrored block.
            url = block.fetcher.settings["url"]
            return read([url], prefix, names=names, pause=0,
                        mirrors={url: block.mirror} if block.mirror else None)[0]
        readers[path] = reread
    return readers


@click.command('fix_failing')
@click.option('--block', 'names', multiple=True, help="A block failing to fetch; repeatable.")
@click.option('--stats', type=click.File(encoding="utf-8"),
              help="The live server's /api/v1/stats/ JSON, whose blocks failing to fetch "
              "are read.")
@click.option('--report', type=click.Path(dir_okay=False),
              help="Markdown file to write of what was found.")
@click.option('--write', is_flag=True, help="Make the proposed changes in the sources files.")
@with_appcontext
def fix_failing(names, stats, report, write):
    """Read failing blocks' repositories again and propose fixes (#4228).

    A block whose files are back needs nothing. One a generator wrote whose
    configuration, read again, gives it other files, is written again so.
    One whose files its project removed is kept by hand, pinned to the last
    commit with them: a generated file's block is moved to the sources file.
    Anything else is only said. With --write the changes are made, for
    review in a pull request; keeping translations a project removed stays
    a decision.
    """
    names = list(names)
    if stats:
        try:
            failing_blocks = (json.load(stats).get("fetch") or {}).get("failing") or []
            names += [entry["name"] for entry in failing_blocks]
        except (ValueError, AttributeError, KeyError, TypeError):
            raise click.UsageError("%s isn't the stats' JSON." % stats.name)
    names = list(dict.fromkeys(names))
    if not names:
        click.echo("No failing blocks.", err=True)
        return
    blocks = generated_sources()
    proposals = failing.propose_all(blocks, names, failing_readers(blocks))
    text = failing.report(proposals)
    click.echo(text, nl=False)
    if report:
        with open(report, "w", encoding="utf-8") as f:
            f.write(text)
    if write:
        # The sources file the blocks were loaded from: the default one unless
        # set.
        sources = current_app.config.get('UPDATER_SOURCES') or DEFAULT_SOURCES
        changed = failing.apply(proposals, blocks, sources, generated_file)
        click.echo("Changed %d files%s" % (len(changed), ": " + ", ".join(
            os.path.relpath(path) for path in changed) if changed else "."), err=True)


# The commands a generated file's [generator] table may name.
GENERATORS = ("weblate_sources", "transifex_sources", "discover_sources")
HEADER = "# Generated by: amagama-manage "


def generator_of(path):
    """[command, argument, ...] that wrote the generated sources file at
    path: its [generator] table, else (a file from before #4104) its
    "Generated by" header line; None if it has neither."""
    with open(path, "rb") as f:
        data = tomllib.load(f)
    generator = data.get("generator")
    if isinstance(generator, dict):
        command, arguments = generator.get("command"), generator.get("arguments", [])
        if isinstance(command, str) and isinstance(arguments, list) and all(
                isinstance(argument, str) for argument in arguments):
            return [command] + arguments
        raise click.UsageError("%s: [generator] needs a command and a list of arguments." % path)
    with open(path, encoding="utf-8") as f:
        for line in f:
            if line.startswith(HEADER):
                return line[len(HEADER):].split()
    return None


@click.command('regenerate')
@click.argument('path', type=click.Path(exists=True, dir_okay=False))
@click.option('--report', type=click.Path(dir_okay=False),
              help="Markdown file to write of the blocks new, gone and disabled since the last run.")
@click.pass_context
def regenerate(ctx, path, report):
    """Write a generated sources file again with the command that wrote it,
    as its [generator] table records it, and with --report what changed.

    Its exit status is the command's: 75 if a server was unavailable.
    """
    generator = generator_of(path)
    if not generator:
        raise click.UsageError("%s has no [generator] table." % path)
    if generator[0] not in GENERATORS:
        raise click.UsageError("%s: %s doesn't write sources files." % (path, generator[0]))
    group = ctx.parent.command
    command = group.get_command(ctx.parent, generator[0])
    arguments = generator[1:] + ["--output", path] + (["--report", report] if report else [])
    click.echo("amagama-manage %s" % " ".join(generator), err=True)
    # The command's own exit status ends the run.
    command.main(args=arguments, prog_name="amagama-manage %s" % generator[0], obj=ctx.obj)


@click.command('transifex_sources')
@click.argument('repositories', nargs=-1)
@click.option('--no-verify', is_flag=True, help="Don't check blocks against their "
              "repositories.")
@click.option('--from-file', type=click.File(encoding="utf-8"),
              help="File of repository URLs, one per line.")
@click.option('--min-stars', type=click.IntRange(min=0),
              help="Keep only repositories with at least this many stars, not archived or forks; "
              "without it, every repository. GitHub's stats need GITHUB_TOKEN.")
@click.option('--pushed-since', type=click.DateTime(formats=["%Y-%m-%d"]),
              help="With --min-stars: and pushed on or since this date.")
@click.option('--keep-host', 'keep_hosts', multiple=True,
              help="With --min-stars: a host whose repositories are all kept; repeatable.")
@click.option('--min-units', type=click.IntRange(min=0), default=0,
              help="Leave out a new or changed block with fewer translated units, not fuzzy, "
              "estimated from the files its check reads; 0: none.")
@generator_options(("discovered",))
@with_appcontext
@with_shared_repositories
def transifex_sources(repositories, no_verify, from_file, min_stars, pushed_since, keep_hosts,
                      min_units, prefix, output, min_age_days, weight, tags, report):
    """Write sources-file blocks for repositories translated on Transifex, for review.

    Each repository's default branch is cloned without its files, and every
    .tx/config in it read. Repositories that blocks in the sources file
    already import are left out, but for blocks with the same prefix, which
    this regenerates. With --min-stars, the repositories are cut first, as
    weblate_sources cuts them (#4118).
    """
    if min_stars is None and (pushed_since or keep_hosts):
        raise click.UsageError("--pushed-since and --keep-host go with --min-stars.")
    command = (["transifex_sources", "--prefix", prefix] + list(repositories)
               + (["--from-file", from_file.name] if from_file else [])
               + (["--no-verify"] if no_verify else [])
               + (["--min-units", str(min_units)] if min_units else [])
               + (["--min-stars", str(min_stars)] if min_stars is not None else [])
               + (["--pushed-since", pushed_since.date().isoformat()] if pushed_since else [])
               + [argument for host in keep_hosts for argument in ("--keep-host", host)])
    repositories = list(repositories)
    if from_file:
        repositories += [line.strip() for line in from_file
                         if line.strip() and not line.startswith("#")]
    if not repositories:
        raise click.UsageError("Give repositories, or --from-file.")
    names, covered, disabled = generated_context(prefix)

    def log(message):
        click.echo(message, err=True)
    gitlab_repository = gitlab_licensed(log)
    imported = {generate.normal_url(url) for url in covered}
    stats, cut, held = {}, {}, {}
    try:
        if min_stars is not None:
            # Before any clone; those other blocks import stay, to be
            # counted as such.
            kept_hosts = {host.lower() for host in keep_hosts}
            candidates = [url for url in repositories
                          if generate.normal_url(url) not in imported]
            stats = discovery.repository_stats(
                [url for url in candidates
                 if (urllib.parse.urlsplit(url).hostname or "").lower() not in kept_hosts],
                os.environ.get("GITHUB_TOKEN"), gitlab_repository.stats, log=log)
            kept, cut = discovery.cut_blocks([{"url": url} for url in candidates], stats,
                                             min_stars,
                                             pushed_since.date() if pushed_since else None,
                                             keep_hosts, existing_urls(generated_written(prefix)),
                                             held)
            kept = {block["url"] for block in kept}
            repositories = [url for url in repositories
                            if url in kept or generate.normal_url(url) in imported]
        # Each repository's licence, as discover_sources reads it (#4110):
        # not those other blocks import, which aren't written.
        licences = discovery.forge_licences(
            [url for url in repositories if generate.normal_url(url) not in imported],
            os.environ.get("GITHUB_TOKEN"), gitlab_repository, stats, log=log)
    except FetchError as e:
        raise fetch_failed(e)
    finally:
        gitlab_repository.save()
    with unread_repositories() as failed:
        found, skipped = transifex.blocks(repositories, prefix, covered, names,
                                          licences=licences)
    for key, count in cut.items():
        skipped[key] = skipped.get(key, 0) + count
    found += failed_repositories(prefix, found, failed)
    if no_verify:
        found = generate.add_mirrors(found)
    else:
        # Only what's new or reads differently since the last run (#4106);
        # a mapping added by hand doesn't make a block differ.
        previous = generated_written(prefix)
        found = generate.with_added_languages(found, previous)
        found, problems = generate.evaluate(found, previous, disabled, min_units=min_units)
        skipped.update({("blocks", reason): count for reason, count in problems.items()})
    write_generated(found, skipped, command, min_age_days, weight, tags, output, disabled,
                    names, report, previous=generated_written(prefix), held=held)


@click.command('discover_sources')
@click.argument('signal', type=click.Choice(sorted(discovery.SIGNALS)))
@click.option('--no-verify', is_flag=True, help="Don't check blocks against their "
              "repositories.")
@click.option('--min-stars', type=click.IntRange(min=0), default=100, show_default=True,
              help="Fewest stars a repository needs.")
@click.option('--pushed-since', type=click.DateTime(formats=["%Y-%m-%d"]),
              help="Leave out repositories not pushed since this date; else 1 January "
              "of last year.")
@click.option('--min-units', type=click.IntRange(min=0), default=100, show_default=True,
              help="Fewest translated units, not fuzzy, a block needs: counted in every file "
              "for linguas, estimated from the files its check reads for the others.")
@click.option('--search-pause', type=click.FloatRange(min=0), default=6, show_default=True,
              envvar='AMAGAMA_SEARCH_PAUSE',
              help="Seconds between code searches: GitHub allows a token 10 a minute, but "
              "a workflow's token about one.")
@click.option('--search-reserve', type=click.IntRange(min=0), default=0, show_default=True,
              envvar='AMAGAMA_SEARCH_RESERVE',
              help="Wait for the token's search limit to reset once no more than this many "
              "searches are left of it, for others searching with the token at once.")
@click.option('--search-minutes', type=click.FloatRange(min=0), default=0,
              envvar='AMAGAMA_SEARCH_MINUTES',
              help="Stop searching after this long and read what was found, the largest "
              "files first; 0 doesn't stop.")
@click.option('--bot-prs-days', type=click.IntRange(min=0), default=0, show_default=True,
              help="Also read repositories with a translation bot's pull request merged in "
              "the last days (crowdin).")
@click.option('--forge', type=click.Choice(["github", "gitlab"]), default="github",
              show_default=True,
              help="GitHub's code search (GITHUB_TOKEN), or GitLab.com's public projects by "
              "stars, their top-level files read (GITLAB_TOKEN).")
@generator_options(("discovered",))
@with_appcontext
@with_shared_repositories
def discover_sources(signal, no_verify, min_stars, pushed_since, min_units, search_pause,
                     search_reserve, search_minutes, bot_prs_days, forge, prefix, output,
                     min_age_days, weight, tags, report):
    """Write sources-file blocks for repositories that commit a signal's
    localisation configuration, for review.

    GitHub's code search finds them, with the token in GITHUB_TOKEN. Those not
    archived or forks, with enough stars, pushed recently and with a licence
    file, are cloned without their files, mirrors then most stars first, and
    read. A licence the forge couldn't classify is inferred from the file's
    text where it surely can be, and marked licence_inferred.
    A mirror's block is of the repository it copies. The repositories of the
    blocks being regenerated are read too, as code search misses some each
    run. Repositories that blocks in the sources file already import are left
    out, but for blocks with the same prefix, which this regenerates.

    With --forge gitlab, GitLab.com's public projects with enough stars are
    listed instead, and those whose top-level files (po/ for LINGUAS) hold
    the signal's configuration are read.
    """
    token = os.environ.get("GITLAB_TOKEN" if forge == "gitlab" else "GITHUB_TOKEN")
    if not token:
        raise click.UsageError(
            "GitLab's projects API needs a token: set GITLAB_TOKEN." if forge == "gitlab"
            else "GitHub's code search needs a token: set GITHUB_TOKEN.")
    bot_prs = discovery.SIGNALS[signal].get("bot_prs", [])
    if bot_prs_days and (not bot_prs or forge == "gitlab"):
        raise click.UsageError("%s has no translation bot's pull requests%s." % (
            signal, " on GitLab" if forge == "gitlab" and bot_prs else ""))
    # Only a date given is kept for the next run; the default moves each year.
    given = " --pushed-since %s" % pushed_since.date().isoformat() if pushed_since else ""
    pushed_since = pushed_since.date() if pushed_since else discovery.default_pushed_since()
    deadline = time.monotonic() + search_minutes * 60 if search_minutes else None

    def log(message):
        click.echo(message, err=True)

    held = {}
    try:
        names, incomplete = set(), False
        if forge == "gitlab":
            found_stats, skipped_before, read, incomplete = gitlab_stats(
                signal, prefix, min_stars, pushed_since, token, log, deadline, held)
        else:
            for query in discovery.SIGNALS[signal]["queries"]:
                found, missing = discovery.search(query, token, pause=search_pause,
                                                  deadline=deadline, log=log,
                                                  reserve=search_reserve)
                names, incomplete = names | set(found), incomplete or missing
            if bot_prs_days:
                since = datetime.date.today() - datetime.timedelta(days=bot_prs_days)
                merged = set()
                for query in bot_prs:
                    found, missing = discovery.search_prs(query, token, since, deadline=deadline,
                                                          log=log, reserve=search_reserve)
                    merged, incomplete = merged | set(found), incomplete or missing
                click.echo("%d repositories with a bot's pull request, %d of them not found by "
                           "code search." % (len(merged), len(merged - names)), err=True)
                names |= merged
            # Code search's results differ from run to run: the blocks being
            # regenerated are read again whether it found them or not.
            regenerated = generated_repositories(prefix)
            previous = regenerated - names
            click.echo("%d repositories found%s%s." % (
                len(names), ", some of the search's results missing" if incomplete else "",
                ", and %d more from the blocks being regenerated" % len(previous)
                if previous else ""), err=True)
            names = sorted(names | previous)
            read = {generate.normal_url("https://github.com/" + name) for name in names}
            found_stats, skipped_before = discovery.stats(names, token), {}
        # The blocks being regenerated keep their repositories, whatever their
        # stats now (#4153).
        existing = existing_urls(generated_written(prefix))
        if forge != "gitlab":
            existing |= {"https://github.com/" + name for name in regenerated}
        kept, skipped = discovery.select(found_stats, min_stars, pushed_since,
                                         existing=existing, held=held)
        if forge == "github":
            discovery.read_licences(kept, token, log=log)
        for key, count in skipped_before.items():
            skipped[key] = skipped.get(key, 0) + count
    except FetchError as e:
        raise fetch_failed(e)
    # A mirror's block is its upstream's, read from the mirror; mirrors come
    # first, as originals of the copies with more stars.
    pairs = sorted(((discovery.upstream(repository) or repository["url"], repository)
                    for repository in kept), key=lambda pair: pair[0] == pair[1]["url"])
    urls = [url for url, _ in pairs]
    kept = [repository for _, repository in pairs]
    mirrors = {url: repository["url"] for url, repository in pairs if url != repository["url"]}
    if mirrors:
        click.echo("%d mirrors: their blocks use the repositories they copy." % len(mirrors),
                   err=True)
    names, covered, disabled = generated_context(prefix)
    names.renamed = discovery.renamed(found_stats)
    with unread_repositories() as failed:
        found, resolved = discovery.SIGNALS[signal]["blocks"](
            urls, prefix, covered, names,
            licences={generate.normal_url(url): discovery.licence(repository)
                      for url, repository in zip(urls, kept)},
            min_units=min_units, mirrors=mirrors)
    found = generate.add_mirrors(found)
    skipped.update(resolved)
    # A block whose repository wasn't read (code search missed it, and it has
    # no GitHub repository to read again), or couldn't be, is kept as it was.
    names_found = {block["name"] for block in found}
    unread = [settings for name, settings in sorted(generated_written(prefix).items())
              if name not in names_found and not {
                  generate.normal_url(settings[key]) for key in ("url", "mirror")
                  if settings.get(key)} & read]
    unread += [settings for settings in failed_repositories(prefix, found, failed)
               if settings not in unread]
    if unread:
        click.echo("Kept %d blocks whose repositories weren't read: %s." % (
            len(unread), ", ".join(block["name"] for block in unread)), err=True)
    found += unread
    if not no_verify:
        # Only what's new or reads differently since the last run; the
        # mirrors are already added, and a mapping added by hand doesn't make
        # a block differ (#4106).
        previous = generated_written(prefix)
        found = generate.with_added_languages(found, previous)
        # LINGUAS directories were counted whole when found.
        found, problems = generate.evaluate(found, previous, disabled, mirrors=False,
                                            min_units=None if signal == "linguas" else min_units)
        skipped.update({("blocks", reason): count for reason, count in problems.items()})
    command = (["discover_sources", signal] + (["--forge", "gitlab"] if forge == "gitlab" else [])
               + ["--prefix", prefix, "--min-stars", str(min_stars)] + given.split()
               + ["--min-units", str(min_units)]
               + (["--bot-prs-days", str(bot_prs_days)] if bot_prs_days else [])
               + (["--no-verify"] if no_verify else []))
    write_generated(found, skipped, command, min_age_days, weight, tags, output, disabled,
                    names, report, note=(
                        "Not every project was read this run: new candidates may be missing."
                        if forge == "gitlab" else "Code search didn't give all its results this "
                        "run: new candidates may be missing.") if incomplete else None,
                    # Read most stars first, but written by name: stars change every run.
                    by_name=True, previous=generated_written(prefix), held=held)

@click.command('update')
@source_language_option
@click.option('--force', is_flag=True, help="Rebuild even if no source changed.")
@click.option('--no-fetch', 'fetch', is_flag=True, flag_value=False, default=True,
              help="Rebuild from the cache as it is, if it changed since the last rebuild; "
              "for when fetch_sources keeps it current.")
@click.option('--build-only', is_flag=True,
              help="Build as a rebuild does, but don't swap it in: the live data, its rollback "
              "copy and the rebuild's records stay as they are. For trials.")
@click.option('--workers', type=click.IntRange(min=1), default=None,
              help="Import processes. Default: UPDATER_WORKERS.")
@with_appcontext
@remembered_commits()
def update(source_langs, force, fetch, build_only, workers):
    """Fetch the sources, rebuild from them and swap the result in."""
    from amagama.updater.pipeline import update as update_from_sources
    cache_dir = os.path.expanduser(current_app.config.get('UPDATER_CACHE_DIR'))
    failed = False
    try:
        use_retirements(cache_dir)
        # Its fetch, as fetch_sources's, skips a host rate-limiting it for
        # long (#4129).
        with closing_rate_limited_hosts():
            for slang in source_langs:
                failed |= bool(update_from_sources(
                    slang, cache_dir, current_app.config.get('UPDATER_SOURCES'),
                    workers or current_app.config.get('UPDATER_WORKERS', 4), force,
                    first_fetches=current_app.config.get('UPDATER_FIRST_FETCHES'), fetch=fetch,
                    tags=current_app.config.get('UPDATER_TAGS'),
                    exclude_tags=current_app.config.get('UPDATER_EXCLUDE_TAGS', ()),
                    build_only=build_only))
    except (OSError, ValueError, FetchError) as e:
        print(e)
        print(peak_memory())
        raise SystemExit(1)
    print(peak_memory())
    if failed:
        # Rebuilt without them, but a scheduled run should alert.
        raise SystemExit(1)


@click.command('swap_db')
@source_language_option
@click.option('--rollback', is_flag=True,
              help="Make the replaced copy live again.")
@with_appcontext
def swap_db(source_langs, rollback):
    """Make the build schemas live, keeping the replaced ones."""
    for slang in source_langs:
        try:
            current_app.tmdb.swap(slang, rollback)
        except ValueError as e:
            print(e)
            raise SystemExit(1)
        if rollback:
            print("Rolled back '%s'; the replaced copy is %s%s again." % (slang, BUILD_PREFIX, slang))
        else:
            print("Swapped in '%s'; the replaced copy is %s%s." % (slang, OLD_PREFIX, slang))


cli_commands = (
    initdb,
    dropdb,
    deploy_db,
    migrate_db,
    repair_mojibake,
    check_units,
    tmdb_stats,
    build_tmdb,
    snapshot_db,
    load_snapshot,
    log_summary,
    update_stats,
    fetch_sources,
    update,
    swap_db,
    weblate_sources,
    transifex_sources,
    discover_sources,
    regenerate,
    fix_failing,
    sources_status,
    check_sources,
    sources_pot,
    web_pot,
)
