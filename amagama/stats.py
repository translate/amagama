#
# Copyright (C) amaGama contributors.
#
# This file is part of amaGama. It is distributed under the GPL3 or
# later license. See the LICENSE file for a copy of the license and
# the AUTHORS.md file for copyright and authorship information.


"""The statistics page's figures, kept in a JSON file (STATS_FILE).

Rebuilds and update_stats compute the translation memory's figures from the
live schemas; update_stats --logs counts lookups from the access logs. The web
app only reads the file.
"""

import contextlib
import datetime
import fcntl
import functools
import json
import os
import tempfile

from psycopg2 import sql

from amagama import logsummary, unit_checks
from amagama.tmdb import BUILD_PREFIX, OLD_PREFIX

VERSION = 1
# Rebuilds kept in each source language's history, and days of use. An
# entry for the data before rebuilds (legacy_only()) is kept as well.
HISTORY = 52
USE_DAYS = 366

# Words: the source text split on white space, none in an empty one.
WORDS = (r"COALESCE(array_length(regexp_split_to_array("
         r"NULLIF(regexp_replace(text, '^\s+|\s+$', '', 'g'), ''), '\s+'), 1), 0)")


def path(config, cache_dir=None):
    """STATS_FILE, else stats.json in cache_dir or UPDATER_CACHE_DIR."""
    return os.path.expanduser(config.get("STATS_FILE") or os.path.join(
        cache_dir or config.get("UPDATER_CACHE_DIR") or "~/.cache/amagama-updater",
        "stats.json"))


def load(filename):
    """The figures in filename, or None if there are none yet."""
    try:
        with open(filename, encoding="utf-8") as f:
            figures = json.load(f)
    except (OSError, ValueError):
        return None
    if not isinstance(figures, dict) or figures.get("version") != VERSION:
        return None
    # Figures computed before checks had categories.
    for source in figures.get("sourceLanguages", {}).values():
        checks = source.get("checks") or {}
        if "categories" not in checks:
            checks["categories"] = categories(checks.get("flagged", []) +
                                              checks.get("leftOutChecks", []))
    return figures


def categories(names):
    """{name: its unit_checks.category()} of check names."""
    return {name: unit_checks.category(name) for name in names}


@functools.lru_cache(maxsize=4)
def _read(filename, mtime, size):
    return load(filename)


def cached(filename):
    """load(filename), read again only when the file changes."""
    try:
        stat = os.stat(filename)
    except OSError:
        return None
    return _read(filename, stat.st_mtime_ns, stat.st_size)


def now():
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _utc(stamp):
    return stamp.astimezone(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ") \
        if stamp else None


@contextlib.contextmanager
def _updating(filename):
    """Yield the figures in filename (new ones if none) to change, then write
    them, readable by all, in place of the file. One change at a time. A file
    load() can't use (unreadable, or another version) is kept as
    filename.<n>, as its history can't be computed again."""
    directory = os.path.dirname(os.path.abspath(filename))
    os.makedirs(directory, exist_ok=True)
    with open(filename + ".lock", "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        figures = load(filename)
        unusable = figures is None and os.path.exists(filename)
        if figures is None:
            figures = {"version": VERSION, "sourceLanguages": {}, "use": None}
        yield figures
        fd, new = tempfile.mkstemp(dir=directory, prefix=".stats-", suffix=".json")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(figures, f, ensure_ascii=False, sort_keys=True)
            os.chmod(new, 0o644)
            if unusable:
                n = 1
                while os.path.lexists("%s.%d" % (filename, n)):
                    n += 1
                try:
                    os.link(filename, "%s.%d" % (filename, n))
                except OSError:  # No hard links here: moved, a moment without one.
                    os.rename(filename, "%s.%d" % (filename, n))
            os.replace(new, filename)
        except BaseException:
            os.remove(new)
            raise


def _exists(cursor, schema, table, column=None):
    if column is None:
        cursor.execute("SELECT to_regclass(%s) IS NOT NULL",
                       (sql.Identifier(schema, table).as_string(cursor),))
    else:
        cursor.execute("""SELECT EXISTS(SELECT 1 FROM information_schema.columns
            WHERE table_schema = %s AND table_name = %s AND column_name = %s)""",
                       (schema, table, column))
    return cursor.fetchone()[0]


def _failures(rows, names):
    """{key: {check: failures}} from (key, mask, targets) rows; names: {bit: check}."""
    found = {}
    for key, mask, n in rows:
        counts = found.setdefault(key, {})
        for bit, name in names.items():
            if mask & (1 << bit):
                counts[name] = counts.get(name, 0) + n
    return found


def _tiers(cursor, s):
    """{tier: {"targets", "only"}}: the targets of the blocks of each tier
    (blocks.tier, "none" for none), counted in each of their blocks' tiers,
    and those in no other tier's block, from provenance_counts."""
    cursor.execute(sql.SQL("""WITH tiered AS (
            SELECT p.id, ARRAY(SELECT DISTINCT COALESCE(b.tier, 'none')
                FROM UNNEST(p.blocks) u (block) LEFT JOIN {0}.blocks b ON b.name = u.block
                ORDER BY 1) AS tiers
            FROM {0}.provenance p)
        SELECT t.tiers, SUM(c.n)::bigint FROM provenance_counts c
        JOIN tiered t ON t.id = c.provenance GROUP BY 1""").format(s))
    tiers = {}
    for found, n in cursor.fetchall():
        for tier in found:
            counts = tiers.setdefault(tier, {"targets": 0, "only": 0})
            counts["targets"] += int(n)
            if len(found) == 1:
                counts["only"] += int(n)
    return tiers


def compute(tmdb, slang, schema=None):
    """The figures of the slang schema (or of schema, such as a snapshot's):
    volume, languages, blocks, tiers and checks."""
    schema = schema or tmdb.schema(slang)
    cursor = tmdb.get_cursor()
    s = sql.Identifier(schema)
    cursor.execute(sql.SQL("SELECT COUNT(*), COALESCE(SUM(%s), 0) FROM {}.sources" % WORDS)
                   .format(s))
    sources, words = cursor.fetchone()
    cursor.execute(sql.SQL("""WITH w AS (SELECT sid, %s AS words FROM {0}.sources),
            per AS (SELECT lang, sid, COUNT(*) AS n FROM {0}.targets GROUP BY lang, sid)
        SELECT per.lang, SUM(per.n), COUNT(*), COALESCE(SUM(w.words), 0)
        FROM per JOIN w ON w.sid = per.sid GROUP BY per.lang ORDER BY per.lang""" % WORDS)
                   .format(s))
    languages = [{"code": lang, "targets": int(targets), "sources": int(translated),
                  "words": int(lang_words),
                  "coverage": round(translated / sources, 4) if sources else 0}
                 for lang, targets, translated, lang_words in cursor.fetchall()]

    flagged = {}
    left_out_names = []
    if _exists(cursor, schema, "check_names") and _exists(cursor, schema, "targets", "checks"):
        cursor.execute(sql.SQL("SELECT bit, name, left_out FROM {}.check_names ORDER BY bit")
                       .format(s))
        for bit, name, left_out in cursor.fetchall():
            if left_out:
                left_out_names.append(name)
            else:
                flagged[bit] = name
    by_language = {}
    if flagged:
        cursor.execute(sql.SQL("""SELECT lang, checks, COUNT(*) FROM {}.targets
            WHERE checks IS NOT NULL GROUP BY 1, 2""").format(s))
        by_language = _failures(cursor.fetchall(), flagged)
    for language in languages:
        language["checks"] = by_language.get(language["code"], {})

    blocks = []
    if _exists(cursor, schema, "imports"):
        titled = _exists(cursor, schema, "blocks")
        cursor.execute(sql.SQL("""SELECT i.block, {1}, COUNT(DISTINCT i.lang), MAX(i.imported)
            FROM {0}.imports i {2} WHERE i.block IS NOT NULL GROUP BY 1, 2, 3 ORDER BY 1""").format(
            s, sql.SQL("b.title, b.version" if titled else "NULL, NULL"),
            sql.SQL("LEFT JOIN {}.blocks b ON b.name = i.block").format(s) if titled
            else sql.SQL("")))
        blocks = [{"name": name, "title": title or name, "version": version,
                   "languages": langs, "imported": _utc(imported), "targets": None, "checks": {}}
                  for name, title, version, langs, imported in cursor.fetchall()]
    tiers = None
    linked = blocks and _exists(cursor, schema, "provenance")
    if linked:
        # Deployed (#3554): each combination of imports once, with its blocks,
        # counted from the targets grouped by it: counted once, for the
        # blocks and their tiers.
        cursor.execute("DROP TABLE IF EXISTS pg_temp.provenance_counts")
        cursor.execute(sql.SQL("""CREATE TEMPORARY TABLE provenance_counts AS
            SELECT provenance, COUNT(*) AS n FROM {0}.targets GROUP BY 1""").format(s))
        cursor.execute(sql.SQL("""SELECT b.block, SUM(c.n)::bigint FROM provenance_counts c
            JOIN {0}.provenance p ON p.id = c.provenance, UNNEST(p.blocks) b (block)
            GROUP BY 1""").format(s))
        targets = dict(cursor.fetchall())
        if _exists(cursor, schema, "blocks", "tier"):
            tiers = _tiers(cursor, s)
        cursor.execute("DROP TABLE pg_temp.provenance_counts")
        by_block = {}
        if flagged:
            cursor.execute(sql.SQL("""SELECT b.block, c.checks, SUM(c.n)::bigint FROM (
                    SELECT provenance, checks, COUNT(*) AS n FROM {0}.targets
                    WHERE checks IS NOT NULL GROUP BY 1, 2) c
                JOIN {0}.provenance p ON p.id = c.provenance, UNNEST(p.blocks) b (block)
                GROUP BY 1, 2""").format(s))
            by_block = _failures(cursor.fetchall(), flagged)
    elif blocks and _exists(cursor, schema, "target_imports"):
        linked = True
        cursor.execute(sql.SQL("""SELECT block, COUNT(*) FROM (
                SELECT DISTINCT i.block, l.tid FROM {0}.target_imports l
                JOIN {0}.imports i ON i.iid = l.iid WHERE i.block IS NOT NULL) d
            GROUP BY block""").format(s))
        targets = dict(cursor.fetchall())
        by_block = {}
        if flagged:
            cursor.execute(sql.SQL("""SELECT i.block, t.checks, COUNT(DISTINCT t.tid)
                FROM {0}.targets t JOIN {0}.target_imports l ON l.tid = t.tid
                JOIN {0}.imports i ON i.iid = l.iid
                WHERE t.checks IS NOT NULL AND i.block IS NOT NULL GROUP BY 1, 2""").format(s))
            by_block = _failures(cursor.fetchall(), flagged)
    if linked:
        for block in blocks:
            block["targets"] = int(targets.get(block["name"], 0))
            block["checks"] = by_block.get(block["name"], {})

    # The rebuild's mark, in full: two rebuilds can fall in one second.
    built = None
    if blocks:
        cursor.execute(sql.SQL("SELECT MAX(imported) FROM {}.imports WHERE block IS NOT NULL")
                       .format(s))
        built = cursor.fetchone()[0].astimezone(datetime.timezone.utc).strftime(
            "%Y-%m-%dT%H:%M:%S.%fZ")
    totals = {name: sum(lang.get(name, 0) for lang in by_language.values())
              for name in flagged.values()}
    cursor.connection.commit()
    return {
        "built": built,
        "sources": int(sources),
        "words": int(words),
        "targets": sum(language["targets"] for language in languages),
        "languages": languages,
        "blocks": blocks,
        "tiers": tiers,
        "checks": {"flagged": sorted(flagged.values()), "failures": totals,
                   "leftOutChecks": left_out_names, "leftOut": None,
                   "categories": categories(list(flagged.values()) + left_out_names)},
    }


def left_out(report, names):
    """What a rebuild's unit_checks.reject() report left out: the targets, and
    the failures of each of names (a target can fail several)."""
    return {"targets": report.left_out, "checks": {name: report.failures(name) for name in names}}


def rebuild(started, imported, swapped, files, units, skipped, unreadable, copied=(0, 0, 0),
            measured=None):
    """A rebuild's record for update_tm(): when it started, finished importing
    and swapped in, the files and units it imported, skipped and couldn't
    read, the (blocks, files, targets) it copied from the live data, and what
    was measured once it was live (amagama.measure)."""
    blocks, copied_files, targets = copied
    return dict({"started": started, "imported": imported, "swapped": swapped, "files": files,
                 "units": units, "skipped": skipped, "unreadable": unreadable,
                 "copied_blocks": blocks, "copied_files": copied_files,
                 "copied_targets": targets}, **(measured or {}))


def _entry(figures):
    """figures' totals, as a history entry."""
    entry = {key: figures[key] for key in ("built", "sources", "targets", "words")}
    entry["languages"] = len(figures["languages"])
    if figures.get("tiers"):
        entry["tiers"] = figures["tiers"]
    return entry


def _kept(history, entry):
    """history with entry added, or in place of one of its kind with its
    built, sorted: the last HISTORY rebuilds and any legacy-only entry."""
    same = (entry["built"], bool(entry.get("legacyOnly")))
    history = [old for old in history if (old.get("built"), bool(old.get("legacyOnly"))) != same]
    history.append(entry)
    history.sort(key=lambda old: old.get("built") or "")
    rebuilds = [old for old in history if not old.get("legacyOnly")]
    last = set(id(old) for old in rebuilds[-HISTORY:])
    return [old for old in history if old.get("legacyOnly") or id(old) in last]


def _history(previous, figures):
    """previous's history with figures' rebuild added or replaced."""
    entry = _entry(figures)
    left_out = (figures.get("checks") or {}).get("leftOut")
    if left_out:
        entry["leftOut"] = left_out
    if figures.get("rebuild"):
        entry["rebuild"] = figures["rebuild"]
    return _kept((previous or {}).get("history", []), entry)


def legacy_only(filename, tmdb, slang, snapshot, until):
    """Add to slang's history in filename the data served before the first
    rebuild with fetched blocks swapped in at until (an ISO 8601 time): the
    snapshot taken of it, _<snapshot>_<slang>, marked legacyOnly and dated
    until. Done again, it replaces the entry. Returns the entry."""
    when = datetime.datetime.fromisoformat(until.replace("Z", "+00:00"))
    if when.tzinfo is None:
        raise ValueError("%s has no time zone." % until)
    schema = "_%s_%s" % (snapshot, slang)
    if schema.startswith((BUILD_PREFIX, OLD_PREFIX)):
        raise ValueError("%s is a rebuild's schema, not a snapshot." % schema)
    if not tmdb._schema_exists(tmdb.get_cursor(), schema):
        raise ValueError("Snapshot %s doesn't exist." % schema)
    figures = compute(tmdb, slang, schema)
    entry = dict(_entry(figures), legacyOnly=True, snapshot=snapshot,
                 built=when.astimezone(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ"))
    with _updating(filename) as stored:
        language = stored.setdefault("sourceLanguages", {}).get(slang)
        if language is None:
            raise ValueError("No figures for %s yet: run update_stats first." % slang)
        history = [old for old in language.get("history", []) if not old.get("legacyOnly")]
        language["history"] = _kept(history, entry)
    return entry


def update_tm(filename, tmdb, slangs=None, rejected=None, rebuilt=None):
    """Compute the figures of slangs (None: every live source language) into
    filename. rejected is {slang: left_out()} and rebuilt {slang: rebuild()} of
    a rebuild just done; otherwise a language keeps what the rebuild of its
    data left out and its record, if known."""
    rejected = rejected or {}
    rebuilt = rebuilt or {}
    everything = slangs is None
    slangs = sorted(tmdb.source_langs if slangs is None else slangs)
    computed = {slang: compute(tmdb, slang) for slang in slangs}
    with _updating(filename) as figures:
        languages = figures.setdefault("sourceLanguages", {})
        for slang, new in computed.items():
            previous = languages.get(slang)
            if slang in rejected:
                new["checks"]["leftOut"] = rejected[slang]
            elif previous and previous.get("built") == new["built"]:
                new["checks"]["leftOut"] = previous.get("checks", {}).get("leftOut")
            if slang in rebuilt:
                new["rebuild"] = rebuilt[slang]
            elif previous and previous.get("built") == new["built"] and previous.get("rebuild"):
                new["rebuild"] = previous["rebuild"]
            new["history"] = _history(previous, new)
            new["computed"] = now()
            languages[slang] = new
        if everything:
            for gone in set(languages) - set(tmdb.source_langs):
                del languages[gone]
        figures["computed"] = now()
    return computed


def update_fetch(filename, blocks, waiting, failing):
    """Record a fetch run over every block in filename: how many blocks it
    had, how many wait for their first fetch, and the failing ones as
    {name: {"runs", "since"}}."""
    with _updating(filename) as figures:
        figures["fetch"] = {
            "finished": now(), "blocks": blocks, "waiting": waiting,
            "failing": [{"name": name, "runs": failures["runs"],
                         "since": failures["since"][:10]}
                        for name, failures in sorted(failing.items())]}


def update_use(filename, logs):
    """Add the lookups per day in logs to filename, keeping each day's highest
    counts (a day can be split between logs) for the USE_DAYS days up to the
    newest counted."""
    counted = logsummary.lookups_per_day(logs)
    with _updating(filename) as figures:
        days = {day["date"]: day for day in (figures.get("use") or {}).get("days", [])}
        for date, counts in counted.items():
            old = days.get(date, {})
            day = {key: max(n, old.get(key, 0)) for key, n in counts.items()
                   if key not in logsummary.TIMES}
            # The times of whichever run timed more of the day's lookups, with
            # that number: an average of two runs' would count some twice.
            timed = [found for found in (counts, old) if logsummary.TIMES[-1] in found]
            if timed:
                most = max(timed, key=lambda found: found[logsummary.TIMES[-1]])
                day.update({key: most[key] for key in logsummary.TIMES})
            days[date] = dict(day, date=date)
        kept = sorted(days)
        if kept:
            first = (datetime.date.fromisoformat(kept[-1])
                     - datetime.timedelta(days=USE_DAYS - 1)).isoformat()
            kept = [date for date in kept if date >= first]
        figures["use"] = {"computed": now(), "days": [days[date] for date in kept]}
    return counted
