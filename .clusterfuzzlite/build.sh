#!/bin/bash -eu
#
# Copyright (C) amaGama contributors.
#
# This file is part of amaGama. It is distributed under the GPL3 or
# later license. See the LICENSE file for a copy of the license and
# the AUTHORS.md file for copyright and authorship information.

# psycopg[binary] brings its own libpq, which the fuzzers' bundles then
# carry: the runner has none for psycopg to load. Its C code is fuzzed by its
# own project, not here.
CFLAGS="" CXXFLAGS="" pip3 install ".[recommended]" "psycopg[binary]"

for fuzzer in fuzz/fuzz_*.py; do
    name=$(basename "$fuzzer" .py)
    # The readers are imported by name, and the language, script and title
    # data are package files; Babel's locale data imports its modules lazily.
    compile_python_fuzzer "$fuzzer" \
        --collect-submodules translate.storage --collect-submodules babel \
        --collect-data amagama --collect-data pycountry --collect-data translate \
        --collect-data babel
    (cd "fuzz/corpus/$name" && zip -q -r "$OUT/${name}_seed_corpus.zip" .)
done
