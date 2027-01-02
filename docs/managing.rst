.. _managing:

Managing amaGama
****************

.. note:: The :command:`amagama-manage` command comes with the
   :ref:`installation <installation#requirements>`.

amaGama is managed through the :command:`amagama-manage` command. Try running
it with no arguments for usage help:

.. code-block:: bash

    $ amagama-manage


The :command:`amagama-manage` command exposes several management subcommands,
each having it's own :option:`--help` option that displays its usage
information:

.. code-block:: bash

    $ amagama-manage SUBCOMMAND --help


See below for the available subcommands.


.. _managing#available-subcommands:

Available subcommands
=====================

These are the available management subcommands for amaGama:


.. _managing#benchmark-tmdb:

benchmark_tmdb
--------------

This subcommand benchmarks the application by querying for all strings in the
given file.

.. note:: For more information please check the help of this subcommand.


.. _managing#build-tmdb:

build_tmdb
----------

This subcommand is used to import translations into amaGama from bilingual
translation files. Please refer to the :ref:`importing translations
<importing>` section for a complete usage example. With ``--build`` it imports
into the build schema (see :ref:`swap_db <managing#swap-db>`).


.. _managing#check-sources:

check_sources
-------------

This subcommand loads the :ref:`sources file <sources>` and every file it
includes, disabled blocks too, and says how many blocks there are; a block
that doesn't load is named and the command fails. With ``--remote`` it also
reads each git block's repository (its trees only, from the block's
``mirror`` if it has one) and names what's missing: the ref, the template, or
files a mask matches, so a block that would fail is found before it's
fetched. ``--block`` and ``--tag`` check only those blocks:

.. code-block:: console

    $ amagama-manage check_sources --remote --tag discovered
    2000 blocks, 50 disabled.
    linguas-app: filemask po/{lang}.po matches nothing
    200 git blocks checked, 1 with problems.


.. _managing#deploy-db:

deploy_db
---------

This subcommand is used to optimize the database for deployment, or with
``--build`` the build schemas:

.. code-block:: bash

    $ amagama-manage deploy_db
    This will permanently alter the database. Continue? [n] y
    Successfully altered the database for deployment.

.. note:: This is an irreversible step that alters the database permanently.

It builds the full-text indexes lookups use, one per band of source lengths;
the two longer bands' indexes hold each source's length too, so a lookup reads only
the sources of lengths it can match. That needs PostgreSQL's ``btree_gin``
extension, which it installs in ``public`` if the database user may (it is a
trusted extension, so a user with CREATE on the database may); without it they hold the
words alone. It also counts how many sources have each word (``word_counts``),
so a lookup of several words matches only sources with enough of its rarer
ones to rank: the same suggestions, from far fewer sources read.

Each translation's imports, a row per import while a rebuild runs, become one
of the distinct combinations of them (``provenance``, with their blocks), and
``target_imports`` a view of the same links: a few hundred thousand
combinations in place of tens of millions of rows and their index. A
deployed schema adds to a translation's combination where it would add a link
(the write API, :ref:`repair_mojibake <managing#repair-mojibake>`).

For :ref:`concordance search <api#concordance>` of part of a word, it indexes
the sources' trigrams (PostgreSQL's ``pg_trgm`` extension, also trusted and
installed in ``public`` if the user may): about twice the size of the sources'
text. Without it, such a search reads every source; one that takes longer
than ``CONCORDANCE_TIMEOUT`` (5 seconds) returns no matches, so on a large
database part-of-word searches may find nothing without the index.

.. _managing#dropdb:

dropdb
------

This subcommand is used to drop the tables for one or more source languages
from the amaGama database:

.. code-block:: bash

    $ amagama-manage dropdb -s fr -s de
    This will permanently destroy all data in the configured database. Continue? [n] y
    Successfully dropped the database for 'fr', 'de'.

With ``--build`` it drops the build schemas instead, and with ``--old`` the
copies that :ref:`swap_db <managing#swap-db>` replaced; a source language
with no replaced copy is skipped, not an error. ``--yes`` doesn't ask first.


.. _managing#fetch-sources:

fetch_sources
-------------

This subcommand downloads the blocks in the :ref:`sources file <sources>`
that have changed since they were last fetched (see ``min_age_days`` and
``max_age_days``) into :setting:`UPDATER_CACHE_DIR`, or with ``--block`` the
named ones whether or not they have:

.. code-block:: bash

    $ amagama-manage fetch_sources --block gnome-51
    gnome-51: 6908 files, 167 languages.
    Peak memory: 180 MB, the largest child 95 MB.

The last line gives the run's own peak memory, and that of the largest
process it started (git, an extraction tool, or for ``update`` an import
worker). A systemd unit's memory peak counts the page cache too, so it reaches
the unit's ``MemoryHigh`` whatever the run itself needs.

Templates (``.pot``) are not kept. A block's previous download is replaced
only once its new one is complete; a failure names the block (with how many
runs in a row it has failed, from 4) and leaves the previous download in
place. With ``--check`` it downloads nothing and lists
the blocks that changed since they were last fetched.

An empty cache fills over several runs: each run fetches at most
:setting:`UPDATER_FIRST_FETCHES` blocks for the first time, ``core`` blocks
first, then ``platform``, ``discovered`` and untiered ones, picked at random
within each tier, so an upstream sees its share over several runs rather than
all of it at once. ``--block`` fetches the named blocks whatever the limit.

A repository several blocks read is asked for its commit once a run. After a
run over every block (no ``--block``, ``--tag`` or ``--check``), the shared
git repositories in ``.repos`` that no block of the sources file uses,
disabled ones included, are removed, and the run is recorded in the
statistics (``fetch`` in :ref:`the API <api#stats>`): when it finished, how
many blocks wait for their first fetch, and those failing 4 runs in a row.

Only the blocks :setting:`UPDATER_TAGS` and :setting:`UPDATER_EXCLUDE_TAGS`
select are fetched; ``--tag`` (repeatable) narrows them to those with one of
its :ref:`tags <sources>`.


.. _managing#initdb:

initdb
------

This subcommand is used to create the tables in the database for one or several
source languages. It can be run several times to specify additional source
languages. The following example creates the tables for English and French:

.. code-block:: bash

    $ amagama-manage initdb -s en -s fr
    Successfully initialized the database for 'en', 'fr'.

With ``--build`` it creates the build schemas instead.


.. _managing#load-snapshot:

load_snapshot
-------------

This subcommand copies a snapshot made by :ref:`snapshot_db
<managing#snapshot-db>` into an empty build schema, before any other import, so
that a rebuild keeps data that can't be imported from files again:

.. code-block:: bash

    $ amagama-manage initdb -s en --build
    $ amagama-manage load_snapshot -s en --name legacy --block legacy-2019
    Loaded _legacy_en into _build_en: 1000 sources (2 skipped), 5000 targets (3 skipped).
    Not language codes, skipped: po (not an ISO 639 code; 3 targets)

Source ids are kept. Text that an import would also refuse is skipped: sources
longer than ``MAX_LENGTH``, text too long for the database indexes, and
targets stored under a code that isn't a language's, listed with why.
Targets stored under a code imports would write another way are stored under
that one, the code lookups use: a country's (``gr``) as its language's
(``el``), a three-letter or replaced code (``kor``, ``iw``) as the
two-letter or current one (``ko``, ``he``), an individual language checked
to be its macrolanguage as the macrolanguage (``cmn_hans`` as
``zh_cn``), and a region lookups drop as the language's (``spa_es`` as
``es``). Each target language is recorded as an :ref:`import
<importing#record>` under the given ``--block`` and optional
``--licence``.


.. _managing#log-summary:

log_summary
-----------

This subcommand counts the API requests in nginx access logs (rotated
``.gz`` ones too) by kind: ordinary lookups, prefetches and bulk fetches, from
the logged :ref:`Sec-Purpose <api#prefetch>` header, with how many of each got
a 429:

.. code-block:: bash

    $ amagama-manage log_summary /srv/amagama/logs/live-nginx.access.log
    kind	requests	limited (429)
    ordinary	3907	0
    prefetch	512	0
    bulk	2210	14

Lines without the header field, from before it was logged, count as ordinary.
It prints only counts.

``--rates`` also measures how fast each client looks things up (ordinary
lookups and prefetches, which nginx limits together): the number of clients,
then the median, 90th and 99th percentile and highest of their busiest second
and busiest 60 seconds. ``--rate`` and ``--burst`` (which imply ``--rates``)
count how many lookups, from how many clients, a ``limit_req`` with that rate
a second and burst would have refused. The logs time lookups to the second,
so the count is close, not exact. Clients aren't named.

.. code-block:: bash

    $ amagama-manage log_summary --rate 5 --burst 50 /srv/amagama/logs/live-nginx.access.log*


.. _managing#migrate-db:

migrate_db
----------

This subcommand copies a database made by older amaGama releases, which keep
each source language in ``public.sources_<lang>`` and ``public.targets_<lang>``
tables, into the per-language schemas current amaGama uses. It has no options:

.. code-block:: bash

    $ amagama-manage migrate_db
    Copied 'en': 782372 sources, 21101176 targets.
    The old tables are unchanged. Run deploy_db to build the search indexes.

Each source language is copied in one transaction, and a language that is
already migrated is skipped, so the command can be run again. The old tables
are left in place, so the old code keeps working until you switch over; drop
them once the new version is in use. Run :ref:`deploy_db <managing#deploy-db>`
afterwards.


.. _managing#repair-mojibake:

repair_mojibake
---------------

This subcommand finds text that was UTF-8 decoded as Latin-1 or Windows-1252
before import (``LÃªer`` for ``Lêer``) and converts it back. Without options
it only reports what it would fix:

.. code-block:: bash

    $ amagama-manage repair_mojibake
    Would fix 'en': 4 sources, 1420 targets.
    Nothing was changed. Run with --apply to write the fixes.

With ``--apply`` it writes the fixes, one transaction per source
language: a broken target beside a correct copy is removed, other broken
targets and sources are replaced, and a source whose fixed text already exists
is merged into it. Text is only changed when all of it converts, and text that
looks mangled but doesn't convert is listed and left alone.


.. _managing#check-units:

check_units
-----------

This subcommand reports stored translations that look broken rather than
styled differently. Nothing is changed:

.. code-block:: console

    $ amagama-manage check_units -s en
    Checked 'en': 6 targets in 1 languages.
    printf: 1 (16.67%)
      Languages: et 1 (16.7%)
      Blocks: odd 1
      [et] 'Close the %s window now' -> 'Sulge aken' (odd)
    braces: 0 (0.00%)
    ...

A target fails:

- ``printf`` when its printf (``%s``, ``%1$s``, ``%(name)s``), numbered
  (``%1``) or LibreOffice (``%PRODUCTNAME``) placeholders don't match the
  source's, in any order. Date formats are left out, and a placeholder of a
  kind the source doesn't use is ignored (Basque writes 95% as ``%95``). A
  plural's form for one may leave out one placeholder that can be the count
  (``%d``, ``%u``, Qt's ``%n``, a numbered ``%2``): many languages write
  "one file", not "1 file".
- ``braces`` when its brace placeholders don't: Moodle's ``{$a}``, numbered
  ``{0}``, empty ``{}`` and ``%{name}``. Java's choice format
  (``{0,choice,1#one file|1<{0} files}``) is compared by its argument and the
  placeholders its branches use, not by its branches. Other braces, and TeX,
  are often text to translate.
- ``tags`` when its XML tags don't, by name; attributes may be translated.
- ``escapes`` when its backslash escapes don't.
- ``unchanged`` when it is a source of three words or more left in English,
  in a language that isn't a variant of English. Imports skip most of these
  (:ref:`importing#record`); the check finds the rest, such as those in a
  snapshot.
- ``script`` when most of its letters are in a script under 1% of the
  language's targets, in a language with 1000 of them or more. A script other
  than the source language's that the source has too (``μ``, a language's own
  name) is kept as it is, and isn't counted.

  Before the checks, a language whose targets are in two or more scripts has
  those in another script than its code's moved to that script's code:
  Santali in Devanagari under ``sat`` (Ol Chiki) goes to ``sat@devanagari``
  (stored, and reported, as ``sat_devanagari``), Latin Uzbek under
  ``uz@cyrillic`` to ``uz``, Kurdish in Arabic script to ``ckb``. A code's script is the one it names, else the language's usual
  one (CLDR's likely script, or Latin where projects write the language in
  it). A script moves when it has 1% of the language's targets, and only if
  the code's own script has 10% of them: otherwise the code is written in
  another script all along and is left as it is. A copy of the source's text
  (a name, a code, a date pattern) and mojibake don't move. A moved target
  with the same text as one in its new language is merged into that one.
- ``msgcat`` when it is msgcat's conflict block, not a translation: where
  msgcat merges catalogs that translate a msgid differently, it writes each
  translation under a ``#-#-#-#-#  file.po (project)  #-#-#-#-#`` line in one
  msgstr. A source with that line is left alone.
- ``crowdin`` when it has Crowdin's in-context placeholder
  (``crwdns31092:0crwdne31092:0``), which Crowdin's in-context pseudo-language
  has for each string in place of a translation; a project that commits that
  file under a real language's code would have them imported. A source with
  one is left alone. A whole in-context file is left out on :ref:`update
  <managing#update>`.
- ``length`` when it is four or more times longer or shorter, relative to its
  source of 20 characters or more, than the language's usual. A long or short
  translation can be right, so this one is only for looking at.

:ref:`update <managing#update>` leaves out the targets failing ``printf``,
``braces``, ``msgcat``, ``crowdin`` or ``script``, and those :setting:`UNIT_CHECKS_LEAVE_OUT` adds; the
others only flag a translation.

With ``--ttk`` it also runs `translate-toolkit's checks
<https://docs.translatehouse.org/projects/translate-toolkit/en/latest/commands/pofilter_tests.html>`_
(``endpunc``, ``variables``, ``sentencecount`` and the others
:setting:`UNIT_CHECKS_TTK` lists; ``accelerators`` only if listed there, as
targets are stored without them), each with the checker of the
:ref:`blocks <sources>` a target came from (their ``checker``; blocks without
one don't count), else the standard one, and the target language's rules. A
target from blocks with different checkers gets the standard one.
translate-toolkit's ``printf``, ``escapes`` and ``unchanged`` are left to
amaGama's own, and checks that need a dictionary or word lists aren't run. Many of these failures are differences of
style rather than broken translations. ``--check`` runs only the named checks,
amaGama's or translate-toolkit's (may be repeated).

Each check lists the languages and blocks with the most failures (``--top``,
default 10) and examples chosen at random (``--examples``, default 3). ``-t``
checks only the given target languages, and ``--build`` the build schemas. The
targets are read twice, the first time to find each language's usual scripts
and length. The checks run in :setting:`UNIT_CHECKS_WORKERS` processes
(``--workers``). translate-toolkit's checks cost about 85 CPU seconds per
million targets of interface text, five times amaGama's own;
``sentencecount`` is a sixth of that, and is skipped on text over 1000
characters, where it gets slow; ``functions`` is skipped on text over 500.

A check earns a place in :setting:`UNIT_CHECKS_LEAVE_OUT` when its failures
turn out to be broken translations rather than style. ``--sample`` runs just
that check and lists ``--examples`` of its failures in each language, chosen
at random, for someone who reads the language to judge (``--seed`` gives the
same sample again):

.. code-block:: console

    $ amagama-manage check_units -s en --sample endpunc --examples 20
    Checked 'en': 5000 targets in 2 languages.
    endpunc: 40 (0.80%)
      [af] 'Open the file.' -> 'Maak die lêer oop' (gnome-51)
    ...

``--by-source FILE`` writes each block's targets in each language and their
failures per check, tab-separated, for comparing sources and languages; with
``-`` the table goes to standard output and the report to standard error:

.. code-block:: console

    $ amagama-manage check_units -s en --ttk --by-source - > by-source.tsv
    $ head -2 by-source.tsv
    source	block	language	targets	printf	braces	...
    en	gnome-51	af	1000	2	0	...

``--suggest-weights`` lists blocks of 1000 targets or more whose share failing
the ``--check`` checks (else the checks rebuilds leave out) is over the share
of all targets, with a lower :ref:`weight <sources>`: the block's weight less
twice the difference, by at most half, in steps of 0.05 (none for a weight of
0.05 or less). It is only a suggestion, to copy into the sources file. On live
data the left-out targets are gone already;
:setting:`UNIT_CHECKS_SUGGEST_WEIGHTS` has each rebuild list the suggestions
before it leaves them out.


.. _managing#snapshot-db:

snapshot_db
-----------

This subcommand copies a source language's live data into ``_<name>_<lang>``,
which isn't served, for :ref:`load_snapshot <managing#load-snapshot>` to load
into each rebuild:

.. code-block:: bash

    $ amagama-manage snapshot_db -s en --name legacy
    Saved 'en' as _legacy_en: 782372 sources, 21101176 targets.

The name is lower-case letters and digits; ``build`` and ``old`` are reserved.


.. _managing#sources-status:

sources_status
--------------

This subcommand shows each block of the :ref:`sources file <sources>`: when
it was last fetched, its files and languages, the units the last build of
``--source-language`` (default ``en``) imported from it, and below that its
failed runs in a row, when and why its last run skipped it, and why it was
fetched from upstream rather than its mirror. ``--failing``, ``--skipped``,
``--empty`` (nothing to import), ``--never-fetched`` and ``--tag`` list only
those blocks, and ``--json`` prints the statuses as JSON:

.. code-block:: console

    $ amagama-manage sources_status --failing
    fedora-app: fetched 9.0 days ago, 100 files, 50 languages, 5000 units imported
      failed 4 runs in a row: git fetch: repository not found
    1 blocks.


.. _managing#fix-failing:

fix_failing
-----------

This subcommand reads the repositories of git blocks failing to fetch again
and proposes a fix for each: ``--block`` names one (repeatable), and
``--stats`` takes the live server's ``/api/v1/stats/`` JSON, whose blocks
failing 4 runs in a row it reads. For each block it says what it found:

* its files are there now: nothing to change;
* moved: a block ``discover_sources`` or ``transifex_sources`` wrote, whose
  repository's configuration, read again as that generator reads one
  repository, gives it other files or reads them otherwise (other
  ``exclude``, ``sparse``, ``format``, ``template`` or ``languages``), is
  written again so under its name (``weblate_sources``' blocks aren't read
  again: Weblate's components say what they read);
* pinned: no translation the block's masks match is left at its ref, and a
  commit in its history removed them: the block is kept by hand, pinned to
  the last commit with them, moved from a generated file into the sources
  file (with that file's defaults, but its tags);
* nothing proposed, with why: its ref gone, only its template missing (it
  may have moved), no commit that removed its files, pinned to a commit
  already, its repository or history not read (a timeout or a server
  error: the next run tries again), or no git block of that name.

``--report`` writes that as Markdown, and ``--write`` makes the changes, for
review in a pull request: keeping translations a project removed stays a
decision. Run ``sources_pot`` after a move into the sources file.

Weekly, :file:`.github/workflows/failing.yml` runs it on the live server's
statistics, and when it changes anything pushes the ``failing-blocks``
branch and opens an issue with the report and the command that opens its
pull request, as the Discover sources workflow does. A dispatch with
``publish`` off shows the changes without pushing.

.. code-block:: console

    $ amagama-manage fix_failing --block crowdin-weektodo-en
    Blocks failing to fetch, read again (#4228):

    - `crowdin-weektodo-en`: pinned to the last commit with its files; filemask src/assets/languages/{lang}.json matches nothing; its configuration, read again, gives no block for it; its files were removed: the last commit with them is 32a8984a3c46fac8042354217cd41881201fbc8e


.. _managing#swap-db:

swap_db
-------

This subcommand replaces a source language's data with a rebuilt copy. Build
the copy with ``--build`` on :ref:`initdb <managing#initdb>`,
:ref:`build_tmdb <managing#build-tmdb>` and :ref:`deploy_db
<managing#deploy-db>`: it goes into the ``_build_<lang>`` schema, which isn't
served. Then swap it in:

.. code-block:: bash

    $ amagama-manage initdb -s en --build
    $ amagama-manage load_snapshot -s en --name legacy --block legacy-2019
    $ amagama-manage build_tmdb -s en -t af -i af.po --build
    $ amagama-manage deploy_db --build
    $ amagama-manage swap_db -s en
    Swapped in 'en'; the replaced copy is _old_en.

The live and build schemas are renamed in one transaction, so lookups switch
to the new data at once, without a restart. The replaced data stays in
``_old_<lang>``: ``swap_db --rollback`` puts it back, and ``dropdb --old``
removes it. The language list served by the API refreshes when amaGama is
restarted, and the statistics page with :ref:`update_stats
<managing#update-stats>`.


.. _managing#tmdb-stats:

tmdb_stats
----------

This subcommand is used to print out some figures about the amaGama database,
or with ``--build`` the build schemas, including a summary of the
:ref:`recorded imports <importing#record>`:

.. code-block:: bash

    $ amagama-manage tmdb_stats
    Complete database (amagama):	400 MB
    Complete size of sources_en:	234 MB
    Complete size of targets_en:	160 MB
    sources_en (table only):	85 MB
    targets_en (table only):	66 MB
    sources_en	sources_en_text_idx	83 MB
    targets_en	targets_en_unique_idx	79 MB
    sources_en	sources_en_text_unique_idx	53 MB
    targets_en	targets_en_pkey	16 MB
    sources_en	sources_en_pkey	13 MB


.. _managing#update:

update
------

This subcommand refreshes a source language from the :ref:`sources file
<sources>`. It fetches the blocks that changed and, if any did (or with
``--force``), rebuilds from every block and swaps the result in:

.. code-block:: bash

    $ amagama-manage update -s en
    Fetched gnome-51: 6908 files.
    Loaded legacy-2019: 5000 targets (3 skipped).
    Imported 120 files: 9000 units (40 skipped).
    Moved 30 targets to the language of their script (2 merged into one there):
      sat -> sat_devanagari: 30
    Left out 10 targets that look broken.
      printf: 6 (0.07%)
    ...
    Flagged 2000 targets.
      tags: 10 (0.11%)
    ...
    Plurals given other forms than the first imported: 1.
    Plurals whose forms differ from those kept: 3 (languages: 2; see plural_conflicts).
    Swapped in 'en'; the replaced copy is _old_en.
    Peak memory: 410 MB, the largest child 690 MB.

A plural is stored as up to two targets, each with all its forms (see
:ref:`the API's plurals <api#plurals>`). Each plural whose forms differ from
those its target kept is recorded in the build's ``plural_conflicts`` table
(the target's ``tid``, the import's ``iid``, NULL for units stored without an
import, the other forms and their ``nplurals``). Before the build is
deployed, each target keeps, of all the forms brought for it, those as many
as a number of forms accepted for the language, then those whose every form
keeps the source's placeholders, then the first imported; the others are the
conflicts. The accepted numbers are the count of CLDR's plural categories that
whole numbers reach (Russian's three, French's three with ``many`` for
millions) and the ``nplurals`` of the language's rule in Translate Toolkit's
table (French's two), with no preference between them. The summary counts the targets given
other forms than the first imported, and the conflicts, to find the projects
that disagree. The conflicts of
an unchanged block are copied with it, those of a forgotten import are
dropped, and those of a target deleted since are dropped when the build is
deployed.

The build starts empty: snapshot blocks are loaded first. A block whose files
and settings are as they were when the live data was built is copied from the
live data (its imports, sources, targets with their check flags, and links)
instead of being imported again, and so is a snapshot block whose snapshot is
unchanged. Copied targets keep their flags and aren't checked again, except a
language's whose rare scripts or usual length step moved since, and all of
them when the source language's script changed or the live data has no
record of its measures. So what the checks below list as left out is what
the targets they checked lost: the newly imported ones, and any copied ones
checked again. Every block but the snapshots is imported
with ``--force``; when the checks, :setting:`MAX_LENGTH`, amaGama's code that
decides what an import stores (reading, checking, repairing and indexing
text, plurals, licences), or the version of Translate Toolkit change; and when
the live data isn't what the last rebuild swapped in (after ``swap_db
--rollback``, say). The first rebuild
after this was deployed imports every block too: it has no record yet of what
the live data was built from.
Then every file of every other block, :setting:`UPDATER_WORKERS` at a time, each with its known
target language, block name and licence. Files that can't be read are listed
and left out, and so is a Crowdin in-context file, most of whose translations
are the ``crowdin`` check's placeholders (judged by its first piece, after
``exclude_ids``), and so is a target with a letter its language never writes
that its source hasn't (a Turkish one with Crimean Tatar's ``ñ`` or
Azerbaijani's ``ə``). A KDE translation's scripted alternative after
``|/|`` (a transcript, which only KDE reads) is dropped when the source has no
``|/|``, keeping the translation before it; a target with nothing before it is
left out. A target is stored without its accelerator, as where it goes is one
program's choice and lookups match without it: one in brackets (``(&F)``,
``（_F）``) goes whole; otherwise the target's one ``_``, ``&`` or ``~`` before
a letter or digit, outside placeables, goes if its source has an accelerator,
and a ``~`` before a letter goes even if it hasn't (LibreOffice's). A source
whose marker is text leaves its target as it is: an ``&`` or ``_`` between
two capitals (R&D, ``USER_STATUS``), or an ``_`` inside a lowercase word
(``create_makefiles``). A snapshot's targets are loaded the same way, the
snapshot keeping them as they were. Before the swap, targets failing the ``printf``, ``braces``,
``msgcat``, ``crowdin`` or ``script`` checks of :ref:`check_units <managing#check-units>`, and those
:setting:`UNIT_CHECKS_LEAVE_OUT` adds, are left out,
and listed by check, language and block. The other checks, amaGama's and
the translate-toolkit ones :setting:`UNIT_CHECKS_TTK` lists, flag the targets
they keep: each target's failures are recorded as a bit mask (``targets.checks``,
``NULL`` for none) whose bits ``check_names`` names, and lookups return them
(:ref:`checks <api#tm-suggestion-results>`, ``exclude_checks``). Targets added later through the write API have no flags
until the next rebuild. The checks run in :setting:`UNIT_CHECKS_WORKERS`
processes. A database error stops it before the swap, leaving the live data
as it was. So does an import worker dying (killed for lack of memory, say):
the error names the files being imported, and if the whole update is killed,
the next one names them. The previous copy is kept as ``_old_<lang>`` until
the next update starts building (``swap_db --rollback`` restores it until
then): dropping it then, not at the swap, keeps it out of the database's
largest moment, when the build's tables and their compacted copy are both
there. So during a rebuild there is no copy to roll back to, though the live
data stays as it is until the swap. After the swap it
computes the :ref:`statistics <managing#update-stats>` of the new data; a
failure there is reported and doesn't fail the update.

Like ``fetch_sources``, an update fetches at most
:setting:`UPDATER_FIRST_FETCHES` blocks for the first time; the others are left
out until a later update has fetched them.

The build holds the blocks :setting:`UPDATER_TAGS` and
:setting:`UPDATER_EXCLUDE_TAGS` select, so a server or a test instance can
build a set of them, such as only ``core``.

With ``--no-fetch`` it fetches nothing and rebuilds from the cache as it is,
if the cache has changed since the last rebuild (each rebuild records what it
read): for a scheduled update when ``fetch_sources`` runs on its own schedule.

``--workers N`` imports with N processes for this run instead of
:setting:`UPDATER_WORKERS`. ``--build-only`` builds as a rebuild does, the
checks and compaction included, and stops before the swap: the live data, its
rollback copy, the rebuild's records and the statistics stay as they are, and a
missing snapshot block isn't refused, as nothing is swapped in. With a sources
file of a sample of the blocks and ``--force``, it measures a rebuild's speed
and memory without touching the live data; the next rebuild replaces its build.

A request or git command that fails in a way that can pass (a 429 Too Many
Requests, a 500, 502, 503 or 504, a dropped connection) is tried twice more, a
minute and then two minutes later, or after the seconds a ``Retry-After`` gives,
up to 15 minutes. A host still failing after that has its other requests in the
run tried once. In a fetch (``fetch_sources``, or ``update``'s own), a host
whose rate limit asks for longer than a minute (a 429's, or a 403's,
``Retry-After``, or ``X-RateLimit-Reset``) isn't waited for: its requests fail
at once, without being sent, until that time has passed (a day at most), so
the run goes on with other hosts. Its blocks are skipped, not failed
(``gnome-48: skipped: l10n.gnome.org asked us to wait (HTTP 429) until
2026-12-18 17:41 UTC; not requested``): they keep their last fetch, are tried again next run,
and don't fail the run. A skip ends the runs in a row a failing block is
reported after, which start again from the block's next fetch that fails, and
:ref:`sources_status <managing#sources-status>` shows it until a run that
doesn't skip the block, whether it fetches the block, finds it unchanged or
fails it (``skipped 2026-12-18 16:41 UTC: l10n.gnome.org asked us to wait
...``). In a ``fetch_sources`` run, though not with ``--check``, which
fetches nothing, each is tried once more as soon as its host's wait is over,
in the order they were skipped, before the run goes on. At the end of the run, the blocks whose wait ends within five minutes are
tried too, the run waiting out what is left; those with longer to wait are
left for the next run. A host that asks again isn't tried again in that run,
and its blocks are left for the next (``Tried again after their hosts' waits:
15 blocks: 15 fetched, 0 unchanged, 0 failed; 0 still skipped.``). The commands that write sources files still wait a
limit out, as they must finish.

``fetch_sources`` says one line per block, when it ends. A step that runs
for long says how far it has got, at most every five minutes, as each item
starts: a release's languages or language packs fetched one by one
(``tarballs``, Damned Lies, ``http``, ``ubuntu-langpacks``) and a big
block's files compressed. A history says how many file versions it has
downloaded every 100,000, and how many files it has merged every 5,000.

A block that fails to fetch (its server down, its repository moved) doesn't
stop the update: it is rebuilt from its last fetch, or left out if it has
none, and listed at the end with the error. Once it has failed 4 runs in a
row the list says so and since when, a sign the block needs fixing or
removing. With any
failure the update still swaps in, but exits with status 1 so a timer can
alert.

When nothing changed it prints ``Nothing changed.`` and exits, so it can run
from a timer: :file:`deploy/` has systemd units for a daily ``fetch_sources``
and a weekly ``update`` (see :file:`deploy/README.rst`). It refuses to run while a snapshot block's snapshot is missing
and the live data holds anything the blocks don't re-import, such as a
migrated database: run :ref:`snapshot_db <managing#snapshot-db>` first.


.. _managing#update-stats:

update_stats
------------

This subcommand computes the figures of the statistics page (``/stats/``) and
:ref:`its JSON <api#stats>`, from the live data, into :setting:`STATS_FILE`.
Each :ref:`update <managing#update>` that swaps in a rebuild does the same for
its source language, so it is only needed after a ``swap_db``, or to fill the
page on a server rebuilt before it existed. It reads the whole database, which
can take a long while (over 10 minutes for 36 million targets); ``--only-use``
(below) counts only the lookups, without reading the database, and leaves the
translation figures to the next rebuild:

.. code-block:: bash

    $ amagama-manage update_stats
    en: 1000 sources, 5000 targets in 20 languages, 3 blocks.
    Updated the statistics in /srv/amagama/cache/stats.json.

For each source language it keeps:

- the source strings, their words (split on white space) and the translations;
- for each target language, its translations, the source strings it has a
  translation for and their words, and its coverage: that share of all the
  source strings;
- for each block, its languages, the translations it supplied and when it was
  last imported. The page shows blocks with the same title and version (a
  project's components) as one row: their translations and check failures
  added up, the most languages of any, and the newest import;
- for each check that flags translations, how many fail it, by language and by
  block, and what the last rebuild left out (only a rebuild knows that; run
  here, the figures of the same rebuild are kept);
- each check's category, translate-toolkit's: critical, functional, cosmetic
  or extraction. amaGama's printf, braces, tags, escapes and script are
  critical, its unchanged and length functional, its msgcat and crowdin
  extraction. The
  page lists the checks by category, most serious first;
- the translations of each tier of blocks: snapshots, ``core``, ``platform``,
  ``discovered`` and blocks with none, and those in no other tier's block,
  as each rebuild records its blocks' tiers;
- the same totals at each of the last 52 rebuilds.

``--legacy-only`` adds one more to that history, once: the data the server
had before the first rebuild with fetched blocks swapped in, worked out from
the snapshot taken of it (``--legacy-only`` takes the snapshot's name, as
given to :ref:`snapshot_db <managing#snapshot-db>`) and dated by ``--until``,
when that rebuild swapped in. It isn't counted in the 52, and running it
again replaces it:

.. code-block:: bash

    $ amagama-manage update_stats --legacy-only legacy --until 2026-10-27T01:26:07Z
    en: legacy only until 2026-10-27T01:26:07.000000Z: 782366 sources, 21100833 targets in 282 languages.
    Updated the statistics in /srv/amagama/cache/stats.json.

``--logs`` also counts the lookups (``GET`` requests of ``.../unit/...``) in
nginx access logs, per day and by kind, as :ref:`log_summary
<managing#log-summary>` tells them apart: ordinary, prefetch and bulk, with
how many were refused (429). Lookups by Virtaal test instances (a user agent
ending in ``Test/instance``) are left out, and nothing about a client is kept.
It takes glob patterns and may be repeated. A day split between two logs
keeps the highest count seen for it, so reading only the newest logs every day
never lowers a day counted before; the 366 days up to the newest counted are
kept.
``--only-use`` counts the lookups without the translation figures:

.. code-block:: bash

    $ amagama-manage update_stats --only-use --logs '/srv/amagama/logs/live-nginx.access.log*'
    Lookups counted on 30 days from 2 logs.
    Updated the statistics in /srv/amagama/cache/stats.json.

The page charts the totals at each rebuild and the lookups per day, by kind,
with the refused ones as a line; beyond 92 days the lookups are averaged by
week. The numbers are in tables below the charts.

The web app reads the file when it changes, so neither needs a restart. Until
the figures exist the page says they haven't been computed yet. :file:`deploy/`
has a daily timer counting the lookups (see :file:`deploy/README.rst`).


.. _managing#weblate-sources:

weblate_sources
---------------

This subcommand writes :ref:`sources file <sources>` blocks for a Weblate
instance's projects, to review before including them. It reads the instance's
component list (a few API requests) and turns each component into a ``git``
block on its repository, with its filemask, template, format and licence;
the translations then come from the repositories, not from Weblate:

.. code-block:: bash

    $ amagama-manage weblate_sources https://translate.fedoraproject.org \
          --prefix fedora --docs 'fedora-docs-*' \
          --output amagama/upstreams/weblate-fedora.toml
    259 blocks.
    Skipped 174 components: glossary (terminology).
    Skipped 14 components: source not English.

Components of one repository, branch, format and licence share a block, and
many single-file components under one directory are read as that directory's
files. A project on several branches gets a block per branch, with a branch
that looks like a release as its version. ``--project`` limits it to project
slugs matching a glob, and ``--docs`` marks documentation for ``segment``:
globs of a project's slug or of ``project/component``. Left out, and counted:
glossaries, components whose source isn't English, formats amaGama doesn't
read, no-derivatives licences, repositories another block already imports,
repositories on archived hosts (pagure.io), and blocks that wouldn't load. The
file's ``[defaults]`` give every block ``source = "git"``, ``min_age_days``
from ``--min-age-days`` (default 60), a :ref:`weight <sources>` from
``--weight`` (default 1) and :ref:`tags <sources>` from ``--tag`` (repeatable,
default ``platform``; ``discovered`` for ``transifex_sources`` and
``discover_sources``).

A block whose repository is on a community project's host (gitlab.gnome.org,
invent.kde.org, salsa.debian.org, Codeberg and the like) gets the project's
own GitHub :ref:`mirror <sources>` if it has one (GNOME, KDE, Xfce) or one
``discover_sources`` read it from.

An instance as big as Hosted Weblate is cut to the repositories worth
importing with ``--min-stars``: a repository on GitHub, GitLab.com or
Codeberg is kept with at least that many stars, not archived or a fork, and
pushed since ``--pushed-since`` (a date), if given; one on another host only if
``--keep-host`` (repeatable) names it, which keeps a host's repositories
whole (salsa.debian.org, gitlab.gnome.org). The cut is for new candidates:
a repository that already has a block in the file is kept whatever its stats,
as a quiet or archived project's translations are still of use, and the
report lists those a new candidate's stats would have left out, to disable by
hand if the project is no use any more. The stats are read as
``discover_sources`` reads them, GitHub's with the token in
``GITHUB_TOKEN``, GitLab.com's with ``GITLAB_TOKEN`` if set; Codeberg's
"pushed" is its last update, which a change of settings moves too. The
options are recorded in the file's ``[generator]`` table (below), so a rerun
cuts it the same way::

    $ amagama-manage weblate_sources https://hosted.weblate.org --prefix hosted \
          --min-stars 100 --pushed-since 2025-01-01 --keep-host salsa.debian.org \
          --output amagama/upstreams/weblate-hosted.toml

The monthly run (below) regenerates :file:`weblate-hosted.toml` too, after
the other files, with the cut its ``[generator]`` table records.

A component that states no licence gets its repository's, as
``discover_sources`` reads it: the licence GitHub, GitLab.com or Codeberg
detects (with "or later" if the project's own files say so for a GPL-family
licence), or one inferred from a licence file the forge couldn't classify,
marked ``licence_inferred``. Only those components' licence files are read,
not those of the components that state a licence. A licence written for the
block before, not inferred (set by hand, or the forge's then), is kept. GitHub's need
``GITHUB_TOKEN``; without it, their blocks are left without a licence, and
the run says how many.

When :setting:`UPDATER_CACHE_DIR` exists, the repositories are read through
its shared git repositories, so a repository a block already fetches isn't
downloaded again.

Weblate's data can be out of date, and a configuration can name files that
hold nothing, so every command that writes blocks (``weblate_sources``,
``transifex_sources`` and ``discover_sources``) then checks each block new or
reading differently since the file was last written against its repository,
from one clone of its file list without the files, through its mirror if it
has one: a branch that's gone falls back to the default branch, masks that
match nothing are dropped, and a block left with none, or whose template is
missing, is left out. So is a block that would import nothing: its template
has no units, or none of the files read has a translation. At most 100 of a
block's files are read, spread over them and downloaded together. With
``--min-units`` (``discover_sources``: default 100; ``weblate_sources`` and
``transifex_sources``: none unless given), the translated units of the files
read, not fuzzy, in every language, are counted and scaled to all the block's
files (from those that could be parsed), and a block with fewer is left out.
``linguas`` is the exception: it counts every :file:`.po` file exactly when it
finds a directory (below), so its check doesn't estimate again. A block
that reads as before is kept as written, unchecked, and one whose repository
can't be read now is kept as it was last written (as found, if it's new).
``--no-verify`` skips the check, and is recorded for the next run.

The commands writing blocks space their requests to each host by a random
pause of 2 to 6 seconds, so no forge or Weblate gets a burst.

A block of the file being regenerated that is ``disabled`` (see
:ref:`sources file <sources>`) stays disabled with its reason, and one not
found again is kept as it was, so a block left out for a reason doesn't come
back. A ``languages`` entry added by hand, for a code the block's repository
doesn't map, is kept too; for a code both map, the regenerated mapping wins,
and an entry upstream has dropped since stays until taken out by hand. A
``licence`` set by hand (without ``licence_inferred``) is kept over an
inferred one or none; a licence the forge detected replaces it. An inferred
licence is replaced by a new inference, and kept, still marked, only when
the licence file couldn't be read this time. A licence file that is read
but gives no licence now has changed since: the old inference is dropped,
and the block is written without a licence. This holds for every command
that writes blocks.

Every command that writes blocks records itself at the top of the file, as a
``[generator]`` table, its name and its arguments as a list, which the
sources file ignores; the ``# Generated by`` comment above it says the same
for people::

    [generator]
    command = "discover_sources"
    arguments = ["linguas", "--prefix", "linguas", "--min-stars", "100", "--min-units", "100", "--min-age-days", "60", "--weight", "0.8", "--tag", "discovered"]

``amagama-manage regenerate FILE`` reruns that command over the file (its
``--output``), with ``--report`` if given, and exits with the command's
status; only ``weblate_sources``, ``transifex_sources`` and
``discover_sources`` are run. A file written before the table existed is
rerun by its comment's command.

To review a rerun, every command that writes blocks takes ``--report``, a
Markdown file of the blocks new since the file was last written, those gone,
and those disabled with their reasons; it also prints how many are new and
gone. Each gone block's repository is read again, once at each ref, to say why
it may have gone: the repository or the block's ref isn't there (or it
couldn't be read), which translation configuration files it has now (a
``crowdin.yml`` where ``.tx/config`` was), whether the block's own files are
still there, so it can be kept by hand under its name, and which other blocks
already import the repository. Rerun a file with ``regenerate`` and propose
the diff in a pull request with the report as its description. The monthly
:file:`.github/workflows/discover.yml` reruns each file it lists in a job of
its own, four at a time, with :file:`devsupport/regenerate-sources.sh`,
through ``regenerate``, so a slow file costs only itself; a last job gathers
the files and reports and, when it publishes, runs ``amagama-manage
sources_pot`` and the block count in ``test_shipped_sources``. A file whose job stopped before its end is
kept as it was, and the report says so. Run by hand, it takes ``files`` (some of
its files, by name without ``.toml``) and ``publish`` (off: print what changed,
push nothing), to try a change on a few files. The reports are in the run's
summary. When a file changed, it pushes the result to the ``discovered-sources``
branch and opens an issue with each file's counts, or that it failed, linking
the run, whose ``regenerated-<file>`` artifacts hold the reports too. A rerun replaces the branch, updates that
issue, and starts the tests of a pull request already open on the branch; if
that pull request has commits added in review, the rerun fails and pushes
nothing, so merge or close it first. A maintainer reviews the branch and opens
its pull request when it's ready; merging it closes the issue.
In review, keep a new
candidate, or reject it with ``disabled = "<reason>"``, which keeps it out of
every later run. A block moved by hand into a file no generator writes, such
as :file:`sources.toml`, keeps its generated name there; the generator leaves
that name out of its own file, so a project that comes back to its tool isn't
named twice. Check each licence marked ``licence_inferred = true``
against the repository: correct it if need be and take the mark out, which
makes it a licence set by hand, and set the licence of a candidate written
without one. Changes to blocks already imported are the updater's to
find (see :ref:`update <managing#update>`), not this. A command whose server is
only unavailable for now exits with status 75: a Weblate instance or a GitHub
API request still rate limited, or failing with a 5xx or a dropped connection,
after its retries. The workflow keeps that file as it was and warns, rather
than failing, and the next run tries again. A code search still rate limited
isn't one: it stops searching, and the command reads what it found.


.. _managing#transifex-sources:

transifex_sources
-----------------

This subcommand writes :ref:`sources file <sources>` blocks for repositories
translated on Transifex, to review before including them. It clones each
repository's default branch without its files, reads every
:file:`.tx/config` in it, and turns its resources into ``git`` blocks:
``file_filter`` gives the files (``<lang>`` is the language), ``source_file``
the template of a monolingual format, ``type`` the format (Transifex has no
Compose Multiplatform type, so ``ANDROID`` on files under
:file:`composeResources/` is Compose's), and ``lang_map`` the block's
``languages``. The repositories come as arguments, or one per
line from ``--from-file``:

.. code-block:: console

    $ amagama-manage transifex_sources --prefix transifex \
          https://github.com/mapeditor/tiled https://github.com/BOINC/boinc \
          https://github.com/OpenRefine/OpenRefine --output transifex.toml
    3 blocks.
    Skipped 1 repositories: imported by another block.

A repository's resources of one format share a block; a monolingual
resource has its own, for its template. A source file its own filter matches
(:file:`tiled_en.ts`) is excluded. Left out, and counted: repositories another
block already imports, or without a :file:`.tx/config` (vendored copies,
under :file:`vendor/`, :file:`node_modules/` and the like, don't count); resources whose
source isn't English, of a type amaGama doesn't read, or whose files aren't
in the repository. ``--prefix``, ``--output``, ``--min-age-days``,
``--weight`` and ``--tag`` are as for :ref:`weblate_sources <managing#weblate-sources>`,
and so are ``--min-stars``, ``--pushed-since`` and ``--keep-host``: the
repositories are cut by their stats before any is cloned, and the stats read
give the licences too.
Transifex doesn't give a licence: each block gets its repository's, as a
Weblate component that states none does (:ref:`weblate_sources
<managing#weblate-sources>`); check the blocks without one before including
them.


.. _managing#discover-sources:

discover_sources
----------------

This subcommand finds repositories that commit their translations, by the
localisation configuration they commit, and writes :ref:`sources file
<sources>` blocks for them, to review before including them. Its argument is
the signal: ``linguas`` is gettext's :file:`po/LINGUAS`, ``crowdin`` is
Crowdin's :file:`crowdin.yml`, ``l10n-toml`` Mozilla's :file:`l10n.toml`,
``lingui`` Lingui's configuration, ``inlang`` inlang's
:file:`project.inlang/settings.json`, ``transifex`` Transifex's
:file:`.tx/config`, ``weblate`` the wlc client's :file:`.weblate` and
``localazy`` Localazy's :file:`localazy.json` and ``phrase`` Phrase's
:file:`.phrase.yml` (or :file:`.phrase.yaml`, :file:`.phraseapp.yml`,
:file:`.phraseapp.yaml`). GitHub's code search
finds the files; it needs a token, in ``GITHUB_TOKEN``:

.. code-block:: console

    $ GITHUB_TOKEN=$(gh auth token) amagama-manage discover_sources linguas \
          --prefix linguas --weight 0.8 --output amagama/upstreams/linguas-github.toml

Code search allows a token 10 requests a minute (``--search-pause``, default
6 seconds; a GitHub Actions workflow's token gets about one a minute, so
:file:`.github/workflows/discover.yml` searches with a token from the
``DISCOVER_TOKEN`` secret when it's set and works, and otherwise, with a
warning if it's set, with its own token; its four jobs at a time each pause
four times as long, ``AMAGAMA_SEARCH_PAUSE`` 24 seconds, or 244 with the
workflow's token)
and gives at most 1,000 results a query, so the query is split by file size
until each part is under that; a part that can't be split further is reported
as incomplete. A part's count can also grow as its pages come in, which
means code search left some of its results out (a project's own repository,
among its copies): its pages are read by the latest count, and it is split
again until its count holds. Each request is logged with how long it took, waits for the
rate limit included. ``--search-minutes`` stops the search after that long and
reads what it found, the largest files (the most languages) first; each of
the workflow's jobs searches for at most 180 minutes, so it ends within its
time limit. Each response says how many searches the token has left in its
minute: ``--search-reserve`` (``AMAGAMA_SEARCH_RESERVE``, default 0) waits for
the minute's reset once no more than that many are left, so processes
searching with one token at once don't have requests refused; the workflow
sets it to 3, for its other jobs. The pause is still the least wait between
requests.
A request still rate limited after its retries stops the search the same way.
Either way, the report says new candidates may be missing. Code search
gives a different set of results each run, so the repositories of the blocks
being regenerated (a block's own GitHub repository, or its mirror) are read
as well. ``--bot-prs-days`` adds the repositories where a translation bot's pull
request was merged in that many days, which shows the translations are
committed (``crowdin``: "New Crowdin updates"); one without a configuration is
counted, not made a block. Each
repository's stats then select it: not archived or a fork, at least
``--min-stars`` stars (default 100), pushed since ``--pushed-since`` (default
1 January of last year), and a licence file. These select new candidates
only: a repository that already has a block keeps it, whatever its stats,
while its configuration and files are still there, and the report lists it
under "Kept, though new candidates like them would be left out". The licence GitHub detected
becomes the block's, unless it couldn't classify the file (``NOASSERTION``,
below). GitHub gives ``GPL-3.0`` and its like, which SPDX defines as
``GPL-3.0-only``, since a licence file doesn't say "or later". For these,
the project's own top-level files are read while it's cloned
(:file:`meson.build`, :file:`package.json`, :file:`pyproject.toml`,
:file:`setup.cfg`, :file:`setup.py`, :file:`Cargo.toml`, a :file:`.spec`
and the README), and the block records ``GPL-3.0-or-later`` where one says so:
``GPL-3.0-or-later`` or ``GPL-3.0+``, ``GPLv3+`` or "GPL v3 or later", the
licence notice's "version 3 of the License, or (at your option) any later
version", or "version 3 or later" beside the licence's name. One saying
``GPL-3.0-only`` keeps it. A file that isn't text is left out; one that
can't be fetched for now leaves the repository unread, so its blocks are kept
as they were. A block found again keeps its name either way.

A licence file GitHub couldn't classify (``NOASSERTION``: a GPL with an
exception, or with the project's own notice or other licences added) is
read, with one request for each such repository, and the licence is
inferred from its text where it surely can be: the GPL, LGPL and AGPL by the title and dated version at
the head of their text, MPL-2.0, Apache-2.0, EPL-2.0 and BSL-1.0 by theirs,
and MIT, BSD-2-Clause, BSD-3-Clause, ISC, Zlib and the Unlicense by their
grant and conditions. A GNU licence is ``-only`` unless the file says "or
later" as above, outside the licence's own appendix on applying it. A file
with several licences' texts gives none (but LGPL-3.0's beside the GPL-3.0
it adds to), as does one with a clause that makes a licence another
(BSD's advertising clause, the Commons Clause, a non-commercial licence),
and a permissive licence's text in a file that also names a GNU licence,
for the whole work or a part ("available as a whole under the GNU GPL").
A file with no licence's text may be a notice: its
``SPDX-License-Identifier`` lines, which must agree, or words naming the
licence with its version where versions matter ("GNU General Public
License version 2 or (at your option) any later version", ``GPLv2+``,
"Apache License, Version 2.0", "MIT License"). "Or later" or ``+`` is
``-or-later``, a plain version ``-only``, and licences one sentence offers
as a choice ("GPLv2 or GPLv3") are an ``OR``, but not across a table's
cells or a list's items, which name separate parts' licences, so give
none. An exception that only
grants a permission on top of the licence (linking with OpenSSL or
independent modules, embedding a font) leaves the licence named, without a
``WITH``, as it does beside a licence's text. A notice naming a licence
without its version ("the GPL"), with other exceptions or added terms,
terms that restrict ("may not be used for commercial purposes"), or other
licences or parts licensed apart ("the icons are CC-BY") gives none.
A block whose licence file gives none is written without a licence, for
the reviewer to set; one with an inferred licence has
``licence_inferred = true``.

GitLab.com has no code search across projects, so ``--forge gitlab`` lists
its public projects instead, most stars first down to ``--min-stars``, with a
token in ``GITLAB_TOKEN`` (a fine-grained token with Project: Read is
enough), and reads those whose top-level files hold the signal's
configuration (:file:`po/LINGUAS` for ``linguas``):

.. code-block:: console

    $ GITLAB_TOKEN=... amagama-manage discover_sources linguas --forge gitlab \
          --prefix gitlab-linguas --min-stars 25 --output amagama/upstreams/linguas-gitlab.toml

The prefix mustn't begin with another generated file's prefix and a hyphen:
a command regenerating ``linguas`` takes every block named ``linguas-...`` as
its own, so ``linguas-gitlab`` would be rewritten by the GitHub run.

A configuration kept deeper in a repository is missed. GitLab gives no push
date, so ``--pushed-since`` goes by a project's last activity, issues
included, and its licence key is taken as the SPDX id (``gpl-3.0`` as
``GPL-3.0-only``); a licence file GitLab couldn't classify (``other``) is
read and its licence inferred, as GitHub's are. Where GitLab links no file
for it, the first :file:`LICENSE*`, :file:`LICENCE*`, :file:`COPYING*` or
:file:`NOTICE*` at the top of the repository is read, or in
:file:`licenses/` or :file:`LICENSES/`. GitLab projects have fewer stars than GitHub's: about
2,000 public ones had 25 or more in November 2026; GitLab lists at most 50,000
this way, so a lower ``--min-stars`` may stop short, and the report says so. Each project's listings
and licence are kept in :file:`gitlab-discovery.json` in ``UPDATER_CACHE_DIR``
until its next activity, so a run of every signal lists each project once.
The repositories of the blocks being regenerated are looked up and read again
too, and a block whose project is gone is dropped. ``--search-minutes`` stops
reading more projects: the blocks of those not read are kept, and the report
says new candidates may be missing. ``--bot-prs-days`` is GitHub's only.

A project's mirror on GitHub (GNOME's, Xfce's) is read from GitHub, but its
block fetches from the repository it copies: a repository is taken as a
mirror when GitHub says it is one and of what; when its description says
"mirror" or its issues are off, and its description links a repository of
the same name elsewhere; when its description says "mirror" and its
homepage is that repository; or when its issues are off and its homepage is
that repository on a forge (GitLab, Codeberg and the like). Mirrors are
read first, as the originals of copies with more stars.

The repositories are read most stars first, each from a clone of its file
list without the files. For ``linguas``, each :file:`po/LINGUAS` (but under
:file:`vendor/`, :file:`node_modules/`, :file:`wp-content/`,
:file:`subprojects/` or :file:`third_party/`) gives a block of the
:file:`po/{lang}.po` beside it; its languages are the files there. Its
:file:`.po` files are checked out and counted: a directory with fewer than
``--min-units`` translated units (default 100), not fuzzy, is left out, as is
one with the same POT (else the same :file:`.po` files) as a repository read
before it, a copy. A repository's second :file:`po` directory is named by its
path. Repositories another block already imports are left out, as for
:ref:`weblate_sources <managing#weblate-sources>`, and so are ``--prefix``,
``--output``, ``--min-age-days``, ``--weight`` and ``--tag``.

For ``crowdin`` (:file:`crowdin.yml`, :file:`crowdin.yaml` or
:file:`.crowdin.yml`, which needs PyYAML), each file's ``translation`` gives
the files: its first language placeholder (``%locale%``,
``%two_letters_code%``, ``%android_code%``, ``%osx_code%`` and the like) is
the language, and ``%original_file_name%``, ``%file_name%``,
``%file_extension%`` and ``%original_path%`` are the source's own, so a
monolingual source is the template. ``languages_mapping`` gives the block's
``languages``; ``type``, else the extension, the format: an :file:`.xml`
source outside a :file:`values*/` directory is Android's string resources
if the first of its files has ``<resources>`` as its root. Crowdin has no
Compose Multiplatform type, so an Android one on a source under
:file:`composeResources/` is Compose's. Bilingual files of a
repository share a block, and a monolingual file has its own. Crowdin keeps a
project's source language, not :file:`crowdin.yml`: a source its
``translation`` pattern matches is in the language it gives
(:file:`_locales/zh_CN/messages.json`), but a name that isn't one there
(``dev``). A monolingual file whose source isn't English takes the project's
English file as its template (:file:`i18n/en.json` for :file:`i18n/ja.json`);
a bilingual one, whose msgids are in that language, or one with no English
file, is left out as "source not English". Left out, and counted
too: files of a type amaGama doesn't read (:file:`.stringsdict`), with
a placeholder it can't (``%language%``) or none, and patterns matching no
file, such as a configuration whose translations aren't committed.
``--min-units`` applies through the check, from the files it reads.

For ``l10n-toml``, each ``[[paths]]`` gives the English (``reference``) and
the translations (``l10n``, with ``{locale}`` or ``{android_locale}``) after
the ``[env]`` variables are put in, relative to ``basepath``; a ``**`` reads
every file below, one block per extension found under the reference.
Translations kept in another repository (``{l10n_base}`` elsewhere) match
nothing and are left out. For ``lingui`` (:file:`lingui.config.js` or
``.ts``, :file:`.linguirc`, or a ``lingui`` key in the root
:file:`package.json`), each catalog ``path`` with ``{locale}`` gives the
files: PO, or JSON (the source locale's file the template) when the
configuration names a JSON format. A JS or TS configuration is read with
patterns, never run, so one whose catalog paths aren't plain strings is
counted and left out. For ``inlang``, each plugin's ``pathPattern`` (with
``{languageTag}`` or ``{locale}``), relative to the directory holding
:file:`project.inlang`, gives JSON files, the source language's the template.
For ``weblate``, :file:`.weblate` names an instance and a project (and
component), not paths. On an instance ``weblate_sources`` generates blocks
for (Hosted Weblate, Fedora), the project's components in this repository
(or in the repository of the component it names, renamed since) are looked
up and written as ``weblate_sources`` would, each on its own branch, named
and versioned by branch when there are several. Any other instance is
counted, with its number of components, as a candidate for its own
``weblate_sources`` run.
For ``localazy``, :file:`localazy.json`'s ``upload`` names the English files
(each of ``upload.files``, under ``upload.folder``; another language's own
entry is passed over) and its type, and ``download`` where the translations
are written: each output, for the upload entries its ``conditions`` pick
(``equals: ${file}, app.json``), under ``download.folder``, with
``${lang}``, ``${langLsrDash}`` and the like as the language and an upload
entry's own settings (``${file}``, ``${path}``, or one the project adds, such
as ``${module}``) filled in. A configuration without ``download`` gives the
upload entries whose language is ``${autodetectLang}``, their one ``*`` the
language, less its ``excludes``; one without ``upload``, its outputs without
``conditions``, English's file their source.
A monolingual file's English file is its template, and a block is named by
its remote file, or by its directory when that file is named for English.
For ``phrase``, ``pull.targets`` give the translations: a file with
``<locale_name>`` or ``<locale_code>`` (``<tag>`` matching any), or one per
language whose ``locale_id`` or ``locale_name`` names the code in its path.
``push.sources`` give English: the file the translations' path gives for
English; else, for a monolingual format, each English file of the format,
a block each pairing its own keys with the translations (Phrase merges them
into one file per language); else the translations' path in English. A
configuration that only pushes its English files gives each with its
English code as the language. A file's format is its
``params.file_format``, else the configuration's ``file_format``, else its
extension's; a WebExtension's or Android's path says more than Phrase's
``json`` or ``xml``, and Android's English is the default ``values``.
For every signal, a configuration in a test directory (:file:`tests/`, :file:`fixtures/` and the
like) is left out.
