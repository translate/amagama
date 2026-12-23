.. _settings:

amaGama settings
****************

amaGama has some settings to allow tuning its behaviour. Below you can see
a detailed description for each setting and its default values.

amaGama settings are stored in :file:`amagama/settings.py`.

Alternatively you can specify settings in a separate file to override the
built-in settings in :file:`amagama/settings.py`. This avoids having to edit a
file that is tracked in the version control system. To use these settings, set
the environment variable `AMAGAMA_CONFIG` to the full path of your file. This
should be used as overrides to the default settings, so whatever is specified
in this file will take precedence over the file :file:`settings.py`.


.. _settings#global-settings:

Global settings
===============

Settings to define amaGama server behavior.


.. setting:: DEBUG

``DEBUG``
  Default: ``False``

  Indicates if debug mode is enabled.


.. setting:: SECRET_KEY

``SECRET_KEY``
  Default: ``foobar``

  The secret key to use for keeping the sessions secure. Choose a long random
  string and keep this secret. amaGama logs a warning at startup while it is
  still the default.


.. setting:: ENABLE_WEB_UI

``ENABLE_WEB_UI``
  Default: ``False``

  Enables the web interface: a page for looking up translations, in the
  language of its ``?lang=`` argument or else the browser's, as the
  :ref:`sources list <api#sources>` is.

  The page is translated in :file:`amagama/po/web/`: one :file:`<lang>.po`
  per language, from the template :file:`web.pot`, as :ref:`block titles
  <sources#titles>` are. After changing the page's text, regenerate the
  template; the tests fail while it's out of date:

  .. code-block:: bash

      $ amagama-manage web_pot


.. setting:: ENABLE_DATA_ALTERING_API

``ENABLE_DATA_ALTERING_API``
  Default: ``False``

  Enables the operations of the amaGama API that alters data. If set to
  ``False``, the system can be considered read-only.

  This doesn't affect to the part of the API that is used to perform queries
  that don't alter the data. For example retrieving translations is always
  enabled.


.. _settings#database-settings:

Database settings
=================

Settings used for connecting to the amaGama database.


.. setting:: DB_HOST

``DB_HOST``
  Default: ``"localhost"``

  Hostname of the server where the amaGama database is located.


.. setting:: DB_NAME

``DB_NAME``
  Default: ``"amagama"``

  amaGama database name.


.. setting:: DB_PASSWORD

``DB_PASSWORD``
  Default: ``""``

  Password for the amaGama database user.


.. setting:: DB_PORT

``DB_PORT``
  Default: ``"5432"``

  Port number where the database server holding the amaGama database is
  listening.


.. setting:: DB_USER

``DB_USER``
  Default: ``"postgres"``

  User name for connecting to the amaGama database.


.. _settings#database-pool-settings:

Database pool settings
======================

Settings for the database pool.

.. setting:: DB_MAX_CONNECTIONS

``DB_MAX_CONNECTIONS``
  Default: ``20``

  Maximum number of connections in the database pool.


.. setting:: DB_MIN_CONNECTIONS

``DB_MIN_CONNECTIONS``
  Default: ``2``

  Minimum number of connections in the database pool.


.. _settings#cache-settings:

Cache settings
==============

amaGama uses `Flask-Caching <https://flask-caching.readthedocs.io/>`_ to
cache source-id lookups. Any of Flask-Caching's ``CACHE_*`` settings can be
set here to configure it.

.. setting:: CACHE_TYPE

``CACHE_TYPE``
  Default: ``SimpleCache``

  The Flask-Caching backend to use. The default is a simple per-process
  in-memory cache. For a deployment running multiple worker processes, a
  shared backend such as ``RedisCache`` (with ``CACHE_REDIS_URL``) gives a
  better cache hit rate.


.. _settings#updater-settings:

Updater settings
================

Settings for fetching translations to import, see :ref:`sources`.

.. setting:: UPDATER_CACHE_DIR

``UPDATER_CACHE_DIR``
  Default: ``~/.cache/amagama-updater``

  Where fetched translations are kept, one directory per block. Each
  translation file is kept zstd-compressed (``.zst``, about a fifth of its size)
  and decompressed only while it is imported; templates are kept as they are.
  ``.repos`` holds the git repositories the blocks fetch from, which the
  commands writing blocks also read when the cache exists.


.. setting:: ISO639_RETIREMENTS_FILE

``ISO639_RETIREMENTS_FILE``
  Default: ``None``

  Where ``fetch_sources`` and ``update`` keep ISO 639-3's table of retired
  codes, downloaded from iso639-3.sil.org (see :ref:`sources <sources>`),
  and the web app reads it, so a retired code is looked up as it was
  imported. ``None`` is :file:`iso-639-3_Retirements.tab` in
  :setting:`UPDATER_CACHE_DIR`. When the web app and the updater have
  settings files of their own, set it in both.


.. setting:: UPDATER_EXCLUDE_TAGS

``UPDATER_EXCLUDE_TAGS``
  Default: ``[]``

  Blocks with any of these :ref:`tags <sources>` are left out of fetching and
  building, such as ``["trial"]``.


.. setting:: UPDATER_FIRST_FETCHES

``UPDATER_FIRST_FETCHES``
  Default: ``100``

  How many blocks one run of :ref:`fetch_sources <managing#fetch-sources>` or
  :ref:`update <managing#update>` fetches for the first time, ``core`` blocks
  first, then ``platform``, ``discovered`` and untiered ones, picked at random
  within each tier, so an empty cache fills over several days instead of in
  one burst on every source. A block whose first fetch failed is retried without counting.
  ``None`` is no limit.


.. setting:: UPDATER_SOURCES

``UPDATER_SOURCES``
  Default: ``None``

  The sources file to use instead of :file:`amagama/upstreams/sources.toml`.


.. setting:: UPDATER_TAGS

``UPDATER_TAGS``
  Default: ``None``

  The :ref:`tags <sources>` of the blocks this server fetches and builds:
  blocks with any of them, such as ``["core", "platform"]``. ``None`` is every
  block.


.. setting:: UPDATER_WORKERS

``UPDATER_WORKERS``
  Default: ``4``

  How many files :ref:`update <managing#update>` imports at once, each in its
  own process with its own database connection.


.. setting:: DAMNED_LIES_TOKEN

``DAMNED_LIES_TOKEN``
  Default: ``None``

  An API token of an l10n.gnome.org account (its profile's "create token"),
  sent with the Damned Lies blocks' requests for their release's statistics.
  Damned Lies lets anonymous clients, all of them together, make 20 API
  requests an hour, fewer than a fetch run's Damned Lies blocks; a token has
  its own 500. The tarballs are downloaded without it.


.. _settings#unit-checks-settings:

Unit checks settings
====================

Settings for the checks of stored translations, see :ref:`check_units
<managing#check-units>`.

.. setting:: UNIT_CHECKS_LEAVE_OUT

``UNIT_CHECKS_LEAVE_OUT``
  Default: ``[]``

  Checks whose failures :ref:`update <managing#update>` leaves out, besides
  ``printf``, ``braces``, ``msgcat``, ``crowdin`` and ``script``, such as ``["variables"]``: amaGama's
  or translate-toolkit's, once a :ref:`sample <managing#check-units>` of their
  failures shows broken translations. The others only flag a translation.


.. setting:: UNIT_CHECKS_SUGGEST_WEIGHTS

``UNIT_CHECKS_SUGGEST_WEIGHTS``
  Default: ``False``

  Whether :ref:`update <managing#update>` lists lower weights for the blocks
  whose translations fail the checks it leaves out more often than the rest,
  as ``check_units --suggest-weights`` does. Weights stay as the sources file
  sets them.


.. setting:: UNIT_CHECKS_TTK

``UNIT_CHECKS_TTK``
  Default: ``None``

  The translate-toolkit checks :ref:`update <managing#update>` flags
  translations with, and ``check_units --ttk`` runs, such as
  ``["accelerators", "endpunc", "variables"]``. ``None`` is every one that
  suits stored translations; leave out ``sentencecount``, the slowest, to save
  time.


.. setting:: UNIT_CHECKS_WORKERS

``UNIT_CHECKS_WORKERS``
  Default: ``None``

  How many processes run the checks. ``None`` is one per CPU.


.. _settings#levenshtein-settings:

Levenshtein settings
====================

Settings for Levenshtein algorithm. See :ref:`Levenshtein distance
<toolkit:levenshtein_distance>` for more information.


.. setting:: MAX_CANDIDATES

``MAX_CANDIDATES``
  Default: ``5``

  The maximum number of results returned. This can be overridden by providing
  another value using a :ref:`query string <api#providing-options>`.


.. setting:: MAX_LENGTH

``MAX_LENGTH``
  Default: ``2000``

  Maximum length of source strings. If a string is longer, then it won't be
  matched or returned in the results. This setting is also used during import
  to filter out source strings. It is therefore not very meaningful to increase
  this after importing translations. Note that a value above 3000 characters
  (or even less for CJK languages) might give problems, and is less likely to
  be useful to users. It is after all about a whole page of text in one string!


.. setting:: MIN_SIMILARITY

``MIN_SIMILARITY``
  Default: ``70``

  The minimum similarity between the query string and the candidate strings.

  This can be overridden by providing a higher value using a :ref:`query string
  <api#providing-options>`, but the setting is considered a lower limit. This
  setting is used during database deployment to determine optimal settings for
  the database indexes. It will be detrimental to performance to lower this
  setting after deploying the database, up to the point of possibly enabling
  denial of service attacks.


.. _settings#statistics-settings:

Statistics settings
===================

.. setting:: STATS_FILE

``STATS_FILE``
  Default: ``None``

  The JSON file holding the :ref:`statistics page's <managing#update-stats>`
  figures, which rebuilds and ``update_stats`` write and the web app reads.
  ``None`` is :file:`stats.json` in :setting:`UPDATER_CACHE_DIR`. When the web
  app and the updater have settings files of their own, set it in both. A file
  that can't be read, or of another version, is kept beside it with ``.1`` (or
  the next free number) added to its name before new figures replace it.
