.. _api:

amaGama API
***********

amaGama answers HTTP requests with JSON. The API lives under ``/api/v1/``;
``/tmserver/`` is the older path to the same read API and still works.
``/api/v2/`` has one lookup, by a client's abstract of the text (:ref:`API v2
<api#v2>`).


.. _api#tm-suggestion-request:

TM suggestion request
=====================

Request TM suggestions with a ``GET`` of
``<SERVER>/api/v1/<SOURCE_LANGUAGE>/<TARGET_LANGUAGE>/unit/<QUERY>``, where:

+-------------------+---------------------------------------+
| Placeholder       | Description                           |
+===================+=======================================+
| <SERVER>          | The URL of the amaGama server         |
+-------------------+---------------------------------------+
| <SOURCE_LANGUAGE> | Source language code: de, en, en_GB   |
+-------------------+---------------------------------------+
| <TARGET_LANGUAGE> | Target language: ar, es_AR, fr, hi    |
+-------------------+---------------------------------------+
| <QUERY>           | The URL escaped string to be queried  |
+-------------------+---------------------------------------+

.. note:: ``<SOURCE_LANGUAGE>`` and ``<TARGET_LANGUAGE>`` should be language
   codes in the form of **LANG** OR **LANG_COUNTRY**. **LANG**
   should be a language code from `ISO 639
   <https://en.wikipedia.org/wiki/List_of_ISO_639-1_codes>`_ and **COUNTRY** a
   country code from `ISO 3166 <https://en.wikipedia.org/wiki/ISO_3166-1>`_. The
   following are valid examples: ar, de, en, en_GB, es_AR, fr, gl, hi, tlh,...
   For the public server the code en is used for the source language for most
   of the FOSS localization files, not en_US.


For example::

    https://amagama-live.translatehouse.org/api/v1/en/af/unit/Computer

The string can also be passed as ``source`` in the query string, which avoids
problems with ``/`` in the string on some web servers::

    https://amagama-live.translatehouse.org/api/v1/en/af/unit/?source=Open%2FSave


.. _api#providing-options:

Providing options
+++++++++++++++++

It is possible to provide some options in the request URL by using a `query
string <https://en.wikipedia.org/wiki/Query_string>`_ with one or more of the
following fields.

+-------------------+-------------------------------------------+
| Option            | Description                               |
+===================+===========================================+
| min_similarity    | The minimum similarity between the string |
|                   | to be searched and the strings to match.  |
|                   | See :ref:`Levenshtein distance            |
|                   | <toolkit:levenshtein_distance>`. Values   |
|                   | below 70 are raised to 70. Default:       |
|                   | :setting:`MIN_SIMILARITY` (70).           |
+-------------------+-------------------------------------------+
| max_candidates    | The maximum number of results, at most    |
|                   | 30. Default: :setting:`MAX_CANDIDATES`    |
|                   | (5).                                      |
+-------------------+-------------------------------------------+
| style             | Accepted, and no longer has an effect:    |
|                   | sources are :ref:`found by abstracts      |
|                   | <api#abstracts>`, which leave out         |
|                   | accelerators of every style (``&`` for    |
|                   | KDE, ``_`` for GNOME).                    |
+-------------------+-------------------------------------------+
| exclude           | Comma-separated globs of :ref:`block names|
|                   | <api#sources>` to leave out, such as      |
|                   | ``hosted-*``. A suggestion stays while    |
|                   | any of its sources is left.               |
+-------------------+-------------------------------------------+
| only              | Comma-separated globs of the block names  |
|                   | to keep, such as ``gnome-*,kde``.         |
|                   | Suggestions with no recorded source are   |
|                   | left out.                                 |
+-------------------+-------------------------------------------+
| weight            | Comma-separated ``glob:weight`` pairs,    |
|                   | weights from 0 to 10, such as             |
|                   | ``gnome-*:1.5,hosted-*:0.5``. Suggestions |
|                   | are ordered by quality times the best     |
|                   | weight of their sources: each source's    |
|                   | first matching glob, else the block's     |
|                   | default ``weight`` in the :ref:`sources   |
|                   | list <api#sources>`. ``quality`` itself   |
|                   | isn't changed.                            |
+-------------------+-------------------------------------------+
| licence           | Comma-separated globs of the SPDX licence |
|                   | identifiers to keep, such as              |
|                   | ``GPL-*,MIT``, or with ``!`` to leave out,|
|                   | such as ``!AGPL-*``: see                  |
|                   | :ref:`api#licences`.                      |
+-------------------+-------------------------------------------+
| licence_inferred  | ``false`` (or ``no``) leaves out the      |
|                   | sources whose licence was inferred from   |
|                   | their licence file (``licenceInferred``   |
|                   | in the :ref:`sources list                 |
|                   | <api#sources>`): see :ref:`api#licences`. |
|                   | Default: ``true``, keeping them.          |
+-------------------+-------------------------------------------+
| exclude_checks    | Comma-separated globs of check names:     |
|                   | suggestions flagged with a matching       |
|                   | ``checks`` name are left out, such as     |
|                   | ``endpunc,variables``; ``*`` leaves       |
|                   | out every flagged suggestion.             |
+-------------------+-------------------------------------------+
| sources           | ``all`` lists every block of each         |
|                   | suggestion in ``sources``; otherwise at   |
|                   | most 10, besides those a ``weight`` glob  |
|                   | matches.                                  |
+-------------------+-------------------------------------------+
| jsoncallback      | Wrap the reply in a call to this          |
|                   | JavaScript function (JSONP), served as    |
|                   | ``text/javascript``. An ASCII name such   |
|                   | as ``f`` or ``app.f``; any other value is |
|                   | ignored.                                  |
+-------------------+-------------------------------------------+

The source options are applied before ``max_candidates``, and a suggestion's
``sources`` lists only the sources it keeps.
Of equally good suggestions, the one more of its kept sources supplied comes
first.

For example::

    https://amagama-live.translatehouse.org/api/v1/en/af/unit/File?style=gnome&max_candidates=10
    https://amagama-live.translatehouse.org/api/v1/en/af/unit/File?exclude=hosted-*&weight=gnome-*:1.5


.. _api#licences:

Choosing by licence
+++++++++++++++++++

``licence`` lists the licences a client can use its suggestions under, as
globs of `SPDX identifiers <https://spdx.org/licenses/>`_ (case doesn't
matter). Each source's licence is an SPDX expression, and a source is kept
when the expression can be met with the listed licences alone:

- ``A OR B`` lets you choose either licence, so one of them listed is enough.
- ``A AND B`` applies both licences, so both must be listed.
- ``A WITH exception`` only adds permissions to A, so A listed is enough.

With ``licence=GPL-*,MIT``:

+--------------------------------------------------+------+----------------------------------+
| Source's licence                                 | Kept | Because                          |
+==================================================+======+==================================+
| ``GPL-2.0-or-later``                             | yes  | GPL-* matches it                 |
+--------------------------------------------------+------+----------------------------------+
| ``LGPL-2.1-or-later``                            | no   | a glob matches the whole         |
|                                                  |      | identifier: GPL-* isn't LGPL     |
+--------------------------------------------------+------+----------------------------------+
| ``LGPL-2.1-or-later OR GPL-3.0-only``            | yes  | you can use it under GPL-3.0-only|
+--------------------------------------------------+------+----------------------------------+
| ``MIT AND Apache-2.0``                           | no   | Apache-2.0 also applies, and     |
|                                                  |      | isn't listed                     |
+--------------------------------------------------+------+----------------------------------+
| ``MIT AND (Apache-2.0 OR GPL-2.0-only)``         | yes  | MIT, and GPL-2.0-only for the    |
|                                                  |      | choice                           |
+--------------------------------------------------+------+----------------------------------+
| ``GPL-2.0-or-later WITH Classpath-exception-2.0``| yes  | GPL-* matches the licence        |
+--------------------------------------------------+------+----------------------------------+

A glob starting with ``!`` leaves licences out: a licence is allowed when it
matches a listed glob and no ``!`` one. With only ``!`` globs, every other
licence is allowed. With ``licence=!AGPL-*``:

+--------------------------------------------------+------+----------------------------------+
| Source's licence                                 | Kept | Because                          |
+==================================================+======+==================================+
| ``MIT``                                          | yes  | every licence but AGPL is allowed|
+--------------------------------------------------+------+----------------------------------+
| ``AGPL-3.0-only``                                | no   | AGPL-* is left out               |
+--------------------------------------------------+------+----------------------------------+
| ``MIT OR AGPL-3.0-only``                         | yes  | you can use it under MIT         |
+--------------------------------------------------+------+----------------------------------+
| ``MIT AND AGPL-3.0-only``                        | no   | AGPL-3.0-only also applies       |
+--------------------------------------------------+------+----------------------------------+

``licence=GPL-*,!GPL-3.0-*`` keeps GPL-2.0-only but not GPL-3.0-only.

Sources with no known licence, or files under different licences, are left
out. A suggestion stays while any of its sources is kept, as with ``only``.

Most sources' licence is the one their project's forge detected, or one
set by hand. Where the forge couldn't classify a project's licence file (a
GPL with an exception, or with other text added), the licence may have been
inferred from the file's text instead, and the :ref:`sources list
<api#sources>` marks it ``licenceInferred``. ``licence`` treats an inferred
licence as any other; ``licence_inferred=false`` leaves out the sources with
one, and the suggestions only they give, whatever their licence. To keep
only suggestions from sources under the GPL whose licence wasn't inferred::

    https://amagama-live.translatehouse.org/api/v1/en/af/unit/File?licence=GPL-*&licence_inferred=false

A request returns 404 if the source language isn't in the database or if no
string is given. It returns 400 if the source and target languages are the
same (``en_US`` is the same as ``en``, ``en_GB`` isn't), if a weight isn't
``glob:weight``, or if ``licence_inferred`` isn't ``true``, ``false``, ``yes``,
``no``, ``1`` or ``0`` (in any case, with spaces around it or not; empty is
``true``). Replies may be cached for an hour (``Cache-Control:
max-age=3600, public``).


.. _api#prefetch:

Prefetch and bulk requests
++++++++++++++++++++++++++

A client asking ahead of need says so with a ``Sec-Purpose`` header: ``prefetch``
for a lookup it expects to need soon (the next units), ``prefetch;bulk`` for one
of many fetched together (a whole file, to work offline). Ordinary lookups send
neither. Prefetches are answered like ordinary lookups. The public server
limits bulk requests from each client, and in total, so they can't crowd out
people translating now: one over the limit gets a 429 with ``Retry-After``,
and the client should wait that many seconds before its next bulk request.
Other lookups have a separate, higher limit for each client, well above what
someone translating sends; one over it gets a 429 with ``Retry-After`` too.


.. _api#tm-suggestion-results:

TM suggestion results
=====================

The results from a TM suggestion request are provided in JSON format. It is a
list containing zero or more results. The results contain the following fields:

+---------------+---------------------------------------+
| Field         | Description                           |
+===============+=======================================+
| source        | Matching unit's source language text  |
+---------------+---------------------------------------+
| target        | Matching unit's target language text  |
+---------------+---------------------------------------+
| quality       | A Levenshtein distance measure of     |
|               | quality as percent                    |
+---------------+---------------------------------------+
| rank          | An internal quantity that might       |
|               | disappear. Ignore.                    |
+---------------+---------------------------------------+
| sources       | The :ref:`blocks <sources>` whose     |
|               | imports supplied this translation:    |
|               | ``api`` for the :ref:`write API       |
|               | <api#write>`. The most telling first: |
|               | by weight (as ``weight`` gives it,    |
|               | else the block's default), then by    |
|               | name. At most 10 (a common            |
|               | translation can come from hundreds),  |
|               | and every block a ``weight`` glob     |
|               | matches, so a client can weigh the    |
|               | suggestion; ``sources=all`` lists     |
|               | them all. Empty if none was recorded. |
+---------------+---------------------------------------+
| sources_count | How many of the blocks kept by        |
|               | ``exclude``, ``only``, ``licence``    |
|               | and ``licence_inferred`` supplied     |
|               | this translation:                     |
|               | ``sources`` may list fewer.           |
+---------------+---------------------------------------+
| checks        | The names of the :ref:`checks         |
|               | <managing#check-units>` this          |
|               | translation fails, in the order the   |
|               | rebuild ran them, such as             |
|               | ``["endpunc"]``: maybe broken, maybe  |
|               | only styled differently. Empty if it  |
|               | fails none, or wasn't checked (added  |
|               | since the last rebuild).              |
+---------------+---------------------------------------+
| forms         | Only for a plural: every form of its  |
|               | translation, in its file's order      |
|               | (``target`` is one of them, and a     |
|               | form may be empty). A plural is       |
|               | usually two suggestions: found by its |
|               | singular English (with the form for   |
|               | one), and by its plural (with the     |
|               | form the language uses for most       |
|               | counts); only the first where it has  |
|               | one English text (Qt) or that form is |
|               | empty.                                |
+---------------+---------------------------------------+
| nplurals      | Only for a plural: how many forms the |
|               | language has, by the file's           |
|               | Plural-Forms, else Translate          |
|               | Toolkit's table; where neither is     |
|               | known, how many forms the file has.   |
|               | ``null`` if that is more than ten,    |
|               | more than any language has (a         |
|               | Plural-Forms claiming more isn't      |
|               | used).                                |
+---------------+---------------------------------------+

An example:

.. code-block:: json

    [
      {
        "source": "Computer",
        "quality": 100.0,
        "target": "Rekenaar",
        "rank": 100.0,
        "sources": ["gnome-51", "kde"],
        "sources_count": 2,
        "checks": []
      },
      {
        "source": "Computers",
         "quality": 88.888888888888886,
         "target": "Rekenaars",
         "rank": 100.0,
         "sources": ["kde"],
         "sources_count": 1,
         "checks": []
       },
       {
         "source": "&Computer",
         "quality": 88.888888888888886,
         "target": "Rekenaar",
         "rank": 100.0,
         "sources": ["kde"],
         "sources_count": 1,
         "checks": []
       },
       {
         "source": "_Computer",
         "quality": 88.888888888888886,
         "target": "_Rekenaar",
         "rank": 100.0,
         "sources": ["gnome-51"],
         "sources_count": 1,
         "checks": []
       },
       {
         "source": "My Computer",
         "quality": 72.727272727272734,
         "target": "My Rekenaar",
         "rank": 100.0,
         "sources": ["legacy-2019"],
         "sources_count": 1,
         "checks": []
       }
     ]

.. _api#plurals:

Plurals
+++++++

A plural message is stored as up to two translations: its singular English
with the form the language uses for one, and its plural English with the form
for most counts. Each is found like any other translation, by its English, and
each suggestion has all the plural's forms (``forms``) and how many the
language has (``nplurals``), so a client filling a plural message can take
every form from either. A suggestion that isn't from a plural has neither
field.

Projects can translate the same plural differently. A translation is stored
once, with one plural's forms: of all the forms given for it, those as many as
a number of forms accepted for the language (Serbian's three, not KDE's four;
French's two and three alike), then those whose every form keeps the
English's placeholders (``%d ficheiro`` over ``um ficheiro``), then the first
imported. It is suggested with those forms.

``%d files`` in Russian, whose plural English takes the form for most counts,
the third:

.. code-block:: json

    [
      {
        "source": "%d files",
        "quality": 100.0,
        "target": "%d файлов",
        "rank": 100.0,
        "sources": ["gnome-51"],
        "sources_count": 1,
        "checks": [],
        "forms": ["%d файл", "%d файла", "%d файлов"],
        "nplurals": 3
      }
    ]


.. _api#abstracts:

Finding sources by abstract
===========================

Sources are found by their abstract: the text with each placeable (a
variable such as ``%s`` or ``{0}``, a tag, an entity, a URL, an e-mail
address, a file name, a number or an option) replaced by one marker
character for its kind, and the accelerator left out, so ``Copy %s to %s``
and ``Copy {0} to {1}`` are found alike. Text that is placeables alone (a URL,
a path) is found by its text, having no words in its abstract. A lookup finds
sources by the query's abstract, and scores their text against the query's.


.. _api#v2:

Lookups by abstract (API v2)
============================

API v2 takes an abstract the client made and scores the sources' abstracts
against it, for a client that puts its own placeables back into a suggestion
(as Virtaal does):

``GET <SERVER>/api/v2/<SOURCE_LANGUAGE>/<TARGET_LANGUAGE>/unit/?q=<ABSTRACT>&av=<VERSION>``

``av`` is the version of the abstraction the client used, Virtaal's
``ABSTRACTION_VERSION``. If it isn't the server's, the reply is a 409 with
``error`` and the server's ``version``, and the client should use API v1;
without a ``q``, or with an ``av`` that isn't a number, it's a 400. An
abstract of placeables alone has no words to find sources by: API v1 finds
those by their text. The options and the reply are those of :ref:`API v1
<api#tm-suggestion-results>`; ``source`` and ``target`` are the stored text,
not abstracts.


.. _api#concordance:

Concordance search
==================

A concordance search lists the translations whose source text (in
``SOURCE_LANGUAGE``, English on amaGama's server) holds a phrase,
found as Virtaal finds it in its own translation memory: past placeables and
accelerators, so ``Open File`` finds ``Open &File...`` and ``Open %d file``
finds ``Open %s file``:

``GET <SERVER>/api/v1/<SOURCE_LANGUAGE>/<TARGET_LANGUAGE>/concordance?q=<PHRASE>``

with these options:

``side``
  ``source`` (the default) searches the source text. ``both`` searches the
  source text too, and its reply is never complete; ``target`` is a 400, as
  translations have no index to search by yet.

``case``
  ``1`` for the phrase's own case only.

``whole``
  ``1`` for whole words only; otherwise the phrase may be part of a word.

``limit``
  The most matches listed, from 1 to 200 (the default).

Up to 1,000 translations are read, those with the shortest source text first
(each placeable counted as one character). A
search that reads them for longer than the server allows
(``CONCORDANCE_TIMEOUT``, 5 seconds) lists none. The reply has ``matches``,
best first: whole words before part of a word, the phrase's own case before
another, then shorter source text. ``total`` counts the translations read that
matched, and ``complete`` is false when more may match than were read. Each
match has ``source``, ``target``, the blocks it was imported from
(``sources``) and the :ref:`checks <api#tm-suggestion-results>` it is flagged
with, as a suggestion has, and:

``hits``
  ``source``: the ``[start, end]`` of each place the phrase is in the
  source text, in characters.

``whole``
  Whether a hit is whole words.

``exact``
  Whether a hit has the phrase's own case.

A phrase shorter than two characters finds nothing. For example::

    https://amagama-live.translatehouse.org/api/v1/en/af/concordance?q=open%20file&whole=1

.. code-block:: json

    {
      "complete": true,
      "matches": [
        {
          "checks": [],
          "exact": false,
          "hits": {"source": [[0, 9]]},
          "source": "Open file",
          "sources": ["gnome-51"],
          "target": "Maak lêer oop",
          "whole": true
        }
      ],
      "total": 1
    }


.. _api#languages:

Available languages
===================

``GET <SERVER>/api/v1/languages/`` lists the languages in the database:

.. code-block:: json

    {
      "sourceLanguages": ["en"],
      "targetLanguages": ["af", "ar", "de", "pt_br", "sr", "sr_latin"]
    }

The codes are the names translations are stored under: lower case, with a
variant after ``_`` (``sr_latin`` is ``sr@latin``). Each looks up its own
translations, as does any spelling of it (``sr@latin``, ``sr-Latn``,
``pt-BR``).


.. _api#sources:

Sources
=======

``GET <SERVER>/api/v1/sources/`` lists the :ref:`blocks <sources>` the
translations were imported from, one entry per block and source language.
The names are those suggestions give in :ref:`sources
<api#tm-suggestion-results>`. Titles are in the language ``?lang=`` asks for,
or else the best of ``Accept-Language``, among the :ref:`translated ones
<sources#titles>`; otherwise English. The reply gives that language as
``lang`` and its text direction (``ltr`` or ``rtl``) as ``dir``. It changes only
with a rebuild, or with units added through the :ref:`write API
<api#write>`: it has an ``ETag``, so a client that sends it back
(``If-None-Match``) gets a 304 instead of the list again.

+-----------------+-------------------------------------------------+
| Field           | Description                                     |
+=================+=================================================+
| name            | The block's name                                |
+-----------------+-------------------------------------------------+
| title           | Its title, or its name if it has none           |
+-----------------+-------------------------------------------------+
| version         | Its release, such as ``"51"``, or null          |
+-----------------+-------------------------------------------------+
| displayTitle    | The title with its release, worded for the      |
|                 | language                                        |
+-----------------+-------------------------------------------------+
| licence         | Its SPDX licence expression, or null            |
+-----------------+-------------------------------------------------+
| licenceInferred | Whether its licence was inferred from its       |
|                 | licence file's text, which the forge couldn't   |
|                 | classify, rather than detected or set by hand:  |
|                 | see :ref:`api#licences`                         |
+-----------------+-------------------------------------------------+
| sourceLanguage  | The source language                             |
+-----------------+-------------------------------------------------+
| targetLanguages | The target languages it was imported for        |
+-----------------+-------------------------------------------------+
| units           | How many units its files gave, before those     |
|                 | already there from other files were merged      |
+-----------------+-------------------------------------------------+
| imported        | When it was last imported, in UTC               |
+-----------------+-------------------------------------------------+
| weight          | Its default ``weight`` in lookups: 1 unless the |
|                 | server sets one                                 |
+-----------------+-------------------------------------------------+

.. code-block:: json

    {
      "lang": "en",
      "dir": "ltr",
      "sources": [
        {
          "name": "gnome-51",
          "title": "GNOME",
          "version": "51",
          "displayTitle": "GNOME 51",
          "licence": "GPL-2.0-or-later",
          "licenceInferred": false,
          "sourceLanguage": "en",
          "targetLanguages": ["af", "ar", "de"],
          "units": 5000,
          "weight": 1.0,
          "imported": "2026-10-25T12:00:00Z"
        }
      ]
    }


.. _api#stats:

Statistics
==========

``GET <SERVER>/api/v1/stats/`` returns the figures of the statistics page
(``/stats/``), as :ref:`update_stats <managing#update-stats>` last computed
them; until it has, the reply is a 404 with an ``error``. Times are in UTC.

+-----------------+-------------------------------------------------+
| Field           | Description                                     |
+=================+=================================================+
| version         | The format's version, 1                         |
+-----------------+-------------------------------------------------+
| computed        | When the translation figures were last computed |
+-----------------+-------------------------------------------------+
| sourceLanguages | The figures of each source language, by code    |
+-----------------+-------------------------------------------------+
| use             | The lookups per day, or null                    |
+-----------------+-------------------------------------------------+
| fetch           | The last :ref:`fetch <managing#fetch-sources>`  |
|                 | over every block: when it ``finished``, its     |
|                 | ``blocks``, how many are ``waiting`` for their  |
|                 | first fetch, and the ``failing`` ones (each     |
|                 | ``name``, ``runs`` in a row and ``since``, from |
|                 | 4 runs); absent until one has run               |
+-----------------+-------------------------------------------------+

Each source language has:

+-----------------+-------------------------------------------------+
| Field           | Description                                     |
+=================+=================================================+
| built           | When the data was rebuilt (its last import)     |
+-----------------+-------------------------------------------------+
| sources         | Source strings                                  |
+-----------------+-------------------------------------------------+
| words           | Their words                                     |
+-----------------+-------------------------------------------------+
| targets         | Translations                                    |
+-----------------+-------------------------------------------------+
| languages       | Per target language: ``code``, ``targets``,     |
|                 | ``sources`` (the source strings it translates), |
|                 | ``words`` (theirs), ``coverage`` (``sources``   |
|                 | as a share of all, 0 to 1) and ``checks``       |
|                 | (failures by check)                             |
+-----------------+-------------------------------------------------+
| blocks          | Per :ref:`block <sources>`: ``name``,           |
|                 | ``title``, ``version``, ``languages`` (how      |
|                 | many), ``targets`` (null for data built before  |
|                 | translations recorded their imports),           |
|                 | ``imported`` and ``checks``                     |
+-----------------+-------------------------------------------------+
| tiers           | Per tier of the blocks (``snapshot`` for a      |
|                 | snapshot block, the :ref:`tier tag <sources>`   |
|                 | ``core``, ``platform`` or ``discovered``, and   |
|                 | ``none``): ``targets`` (those of its blocks; a  |
|                 | translation in blocks of two tiers counts in    |
|                 | both) and ``only`` (those in no other tier's    |
|                 | block); null for data built before rebuilds     |
|                 | recorded the tiers                              |
+-----------------+-------------------------------------------------+
| checks          | ``flagged``: the checks that flag translations; |
|                 | ``failures``: each one's failures;              |
|                 | ``leftOutChecks``: the checks whose failures    |
|                 | rebuilds leave out; ``leftOut``: what the last  |
|                 | rebuild left out (``targets``, and ``checks``   |
|                 | by check), or null if unknown; ``categories``:  |
|                 | each check's category, as translate-toolkit's   |
|                 | ``critical``, ``functional``, ``cosmetic`` or   |
|                 | ``extraction``                                  |
+-----------------+-------------------------------------------------+
| rebuild         | The last rebuild: when it ``started``, finished |
|                 | importing (``imported``) and ``swapped`` in,    |
|                 | and the ``files`` it imported, the ``units`` it |
|                 | added and ``skipped``, and the files it         |
|                 | couldn't read (``unreadable``); the blocks,     |
|                 | files and targets it copied unchanged from the  |
|                 | live data (``copied_blocks``, ``copied_files``, |
|                 | ``copied_targets``); once live, the median and  |
|                 | slowest of a fixed set of ``lookups``           |
|                 | (``lookup_median_ms``, ``lookup_slowest_ms``)   |
|                 | and the schema's size in bytes, in all and of   |
|                 | its sources and targets with their indexes      |
|                 | (``size_schema``, ``size_sources``,             |
|                 | ``size_targets``); absent if unknown            |
+-----------------+-------------------------------------------------+
| history         | ``built``, ``sources``, ``words``, ``targets``  |
|                 | and ``languages`` (how many) at each of the     |
|                 | last 52 rebuilds, oldest first, with ``tiers``, |
|                 | ``leftOut`` and ``rebuild`` when known; and the |
|                 | data served before the first rebuild with       |
|                 | fetched blocks, if added (see                   |
|                 | :ref:`update_stats <managing#update-stats>`),   |
|                 | with ``legacyOnly`` true and the ``snapshot``   |
|                 | it was computed from, dated when that rebuild   |
|                 | swapped in                                      |
+-----------------+-------------------------------------------------+
| computed        | When these figures were computed                |
+-----------------+-------------------------------------------------+

``use`` has ``computed`` and ``days``: per day (in the server's time zone),
``date`` and the lookups by kind, ``ordinary``, ``prefetch`` and ``bulk``
(see :ref:`Sec-Purpose <api#prefetch>`), with ``limited``, how many of them
were refused with a 429, and the median and 95th percentile times in
milliseconds of those answered with a 200 (``lookup_median_ms``,
``lookup_p95_ms``) and how many those were (``lookup_timed``), where the log
has times. They are totals only.

A daily workflow keeps these figures over time on the repository's
``metrics`` branch: a row per source language and rebuild in ``rebuilds.csv``,
the lookups per day in ``use.csv``, and each source language's figures at each
rebuild in ``builds/``. The same workflow keeps one issue open, "The live
server needs attention", while something does: the statistics can't be
fetched, no rebuild has swapped in for 8 days, no fetch has finished for 3,
a block has failed to fetch 4 runs in a row, the lookups per day haven't
been counted for 2, or the site's TLS certificate expires within 21 days or
can't be read (``devsupport/health.py``). It comments when that changes
and closes the issue when nothing needs attention.

.. code-block:: json

    {
      "version": 1,
      "computed": "2026-11-01T18:00:00Z",
      "sourceLanguages": {
        "en": {
          "built": "2026-11-01T12:00:00.000000Z",
          "computed": "2026-11-01T18:00:00Z",
          "sources": 1000,
          "words": 5000,
          "targets": 2000,
          "languages": [
            {"code": "af", "targets": 2000, "sources": 900, "words": 4000,
             "coverage": 0.9, "checks": {"tags": 10}}
          ],
          "blocks": [
            {"name": "gnome-51", "title": "GNOME", "version": "51", "languages": 1,
             "targets": 2000, "imported": "2026-11-01T12:00:00Z",
             "checks": {"tags": 10}}
          ],
          "tiers": {"core": {"targets": 2000, "only": 2000}},
          "checks": {
            "flagged": ["tags"],
            "failures": {"tags": 10},
            "leftOutChecks": ["printf", "braces", "msgcat", "crowdin", "script"],
            "leftOut": {"targets": 5, "checks": {"printf": 5, "braces": 0, "msgcat": 0,
                                                 "crowdin": 0, "script": 0}},
            "categories": {"tags": "critical", "printf": "critical", "braces": "critical",
                           "msgcat": "extraction", "crowdin": "extraction",
                           "script": "critical"}
          },
          "rebuild": {"started": "2026-11-01T05:00:00Z", "imported": "2026-11-01T12:00:00Z",
                      "swapped": "2026-11-01T13:00:00Z", "files": 100, "units": 2200,
                      "skipped": 400, "unreadable": 1, "copied_blocks": 0,
                      "copied_files": 0, "copied_targets": 0, "lookups": 36,
                      "lookup_median_ms": 12.5, "lookup_slowest_ms": 80.2,
                      "size_schema": 4100000, "size_sources": 900000,
                      "size_targets": 2600000},
          "history": [
            {"built": "2026-11-01T12:00:00.000000Z", "sources": 1000, "words": 5000,
             "targets": 2000, "languages": 1,
             "tiers": {"core": {"targets": 2000, "only": 2000}},
             "leftOut": {"targets": 5, "checks": {"printf": 5, "braces": 0, "msgcat": 0,
                                                  "crowdin": 0, "script": 0}},
             "rebuild": {"started": "2026-11-01T05:00:00Z", "imported": "2026-11-01T12:00:00Z",
                         "swapped": "2026-11-01T13:00:00Z", "files": 100, "units": 2200,
                         "skipped": 400, "unreadable": 1, "copied_blocks": 0,
                         "copied_files": 0, "copied_targets": 0, "lookups": 36,
                         "lookup_median_ms": 12.5, "lookup_slowest_ms": 80.2,
                         "size_schema": 4100000, "size_sources": 900000,
                         "size_targets": 2600000}}
          ]
        }
      },
      "use": {
        "computed": "2026-11-02T00:30:00Z",
        "days": [
          {"date": "2026-11-01", "ordinary": 1000, "prefetch": 500, "bulk": 100,
           "limited": 0}
        ]
      }
    }


.. _api#write:

Adding translations
===================

When :setting:`ENABLE_DATA_ALTERING_API` is on (it is off by default), the
API also accepts translations. ``style`` can be passed as for lookups.

+--------+-------------------------------------+---------------------------------+
| Method | Path                                | Body                            |
+========+=====================================+=================================+
| PUT or | ``/api/v1/<SRC>/<TGT>/unit/<QUERY>``| JSON object with ``source`` and |
| POST   |                                     | ``target``                      |
+--------+-------------------------------------+---------------------------------+
| POST   | ``/api/v1/<SRC>/<TGT>/store/<NAME>``| JSON list of objects with       |
|        |                                     | ``source`` and ``target``       |
+--------+-------------------------------------+---------------------------------+
| PUT    | ``/api/v1/<SRC>/<TGT>/store/<NAME>``| A translation file; its format  |
|        |                                     | is taken from ``<NAME>``        |
+--------+-------------------------------------+---------------------------------+

The store requests reply ``added <N> units from <NAME>``.
A request with a language code that isn't valid, a body not shaped as above, or
a file that can't be read returns 400.
Strings too long for the database's index are skipped.
Each request is :ref:`recorded <importing#record>` as an import of block
``api``, named ``unit`` or ``<NAME>``.
