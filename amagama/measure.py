#
# Copyright (C) amaGama contributors.
#
# This file is part of amaGama. It is distributed under the GPL3 or
# later license. See the LICENSE file for a copy of the license and
# the AUTHORS.md file for copyright and authorship information.

"""How fast lookups are and how big a source language's schema is, measured
after each rebuild swaps in (#3905), so its record shows what a change did.

The lookups are the same every time: common words, sentences, a phrase with
a placeholder and text no source has, into a few target languages; they're
looked up once to warm the caches, then timed.
"""

import statistics
import time

from amagama.tmdb import lang_to_table

TEXTS = ["File", "Open", "Save as", "Settings", "Print preview", "Delete the selected files?",
         "Could not open %s", "No such file or directory", "Are you sure you want to quit?",
         "The changes you made will be lost if you don't save them.",
         "Snorkel badger pancake", "The marmalade cartographer sneezed twice"]
LANGS = ["de", "af", "zu"]


def lookup_times(tmdb, slang):
    """{lookups, lookup_median_ms, lookup_slowest_ms} of TEXTS into each of
    LANGS but slang itself, from slang, in tmdb's live schemas."""
    lookups = [(text, lang) for lang in LANGS if lang_to_table(lang) != lang_to_table(slang)
               for text in TEXTS]
    for text, lang in lookups:
        tmdb.translate_unit(text, slang, lang)
    times = []
    for text, lang in lookups:
        started = time.perf_counter()
        tmdb.translate_unit(text, slang, lang)
        times.append(time.perf_counter() - started)
    return {"lookups": len(times),
            "lookup_median_ms": round(1000 * statistics.median(times), 1),
            "lookup_slowest_ms": round(1000 * max(times), 1)}


def sizes(tmdb, slang):
    """{size_schema, size_sources, size_targets} of slang's live schema, in
    bytes: in all (tables, their indexes and sequences), and its sources and
    targets with their indexes."""
    cursor = tmdb.get_cursor()
    schema = tmdb.schema(slang)
    cursor.execute("""SELECT COALESCE(SUM(pg_total_relation_size(c.oid)), 0)
        FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
        WHERE n.nspname = %s AND c.relkind IN ('r', 'm', 'S')""", (schema,))
    found = {"size_schema": int(cursor.fetchone()[0])}
    for table in ("sources", "targets"):
        cursor.execute("SELECT COALESCE(pg_total_relation_size(to_regclass(%s)), 0)",
                       ('"%s".%s' % (schema, table),))
        found["size_" + table] = int(cursor.fetchone()[0])
    cursor.connection.commit()
    return found


def measure(tmdb, slang):
    """lookup_times() and sizes() of slang's live schema."""
    return dict(lookup_times(tmdb, slang), **sizes(tmdb, slang))
