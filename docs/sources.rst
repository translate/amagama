.. _sources:

Translation sources
*******************

The translations amaGama imports are listed in a sources file,
:file:`amagama/upstreams/sources.toml` unless :setting:`UPDATER_SOURCES` names
another. Each ``[[block]]`` is a set of files fetched and imported together,
such as one GNOME release:

.. code-block:: toml

    [[block]]
    name = "gnome-51"
    title = "GNOME"
    version = "51"
    source = "damned-lies"
    release = "gnome-51"
    licence = "GPL-2.0-or-later"

A sources file can include others, named relative to it, whose blocks follow
its own; block names must be unique across them all:

.. code-block:: toml

    include = ["weblate-fedora.toml"]

The included Weblate files are written by :ref:`weblate_sources
<managing#weblate-sources>`; :ref:`transifex_sources
<managing#transifex-sources>` writes blocks the same way from repositories'
Transifex configurations, and :ref:`discover_sources
<managing#discover-sources>` from repositories it finds by the localisation
configuration they commit.

A ``[defaults]`` table gives settings for every block in its file (not in the
files it includes); a block's own settings take precedence. ``name`` and
``versions`` can't be defaults:

.. code-block:: toml

    [defaults]
    source = "git"
    min_age_days = 60

``name``
  The block's fixed reference: it names the block's directory in the cache
  and its :ref:`imports <importing#record>`, so never rename or reuse one.
  Blocks are read in the order they appear in the file.

``title``
  The name shown to people, such as ``GNOME`` or ``Legacy OSS``. Titles are
  :ref:`translated <sources#titles>`, so keep release numbers in ``version``.

``version``
  Optional release, such as ``"51"``; shown after the title (GNOME 51).

``versions``
  Instead of ``version``, a list of releases: the block stands for one block
  per release, with ``{version}`` replaced in every setting, so adding a
  release is one more item. The name must contain ``{version}``. An item can
  be a table giving values that differ by release:

  .. code-block:: toml

      [[block]]
      name = "gnome-{version}"
      title = "GNOME"
      source = "damned-lies"
      release = "gnome-{version}"
      versions = ["50", "51"]

      [[block]]
      name = "libreoffice-{version}"
      title = "LibreOffice"
      source = "git"
      url = "https://git.libreoffice.org/translations"
      files = ["source/{lang}/**/*.po"]
      versions = [
        { version = "26.2", ref = "libreoffice-26-2" },
        { version = "26.8", ref = "libreoffice-26-8" },
      ]

``source``
  How to fetch the files; the other keys depend on it (below).

``licence``
  Optional `SPDX licence expression <https://spdx.org/licenses/>`_, checked as
  for ``build_tmdb``.

``licence_inferred``
  ``true`` when ``licence`` was inferred from the text of a licence file the
  project's forge couldn't classify, as :ref:`discover_sources
  <managing#discover-sources>` writes it, rather than detected or checked by
  hand; only with a ``licence``. The :ref:`sources list <api#sources>` marks
  such a block ``licenceInferred``, and lookups can leave it out
  (:ref:`api#licences`). Take it out once the licence is checked: the
  licence then counts as set by hand, and a regenerated file keeps it.
  Default ``false``.

``files``
  Optional filemasks choosing which of the block's files to import, relative
  to its directory. ``*`` matches within a directory, ``**`` any number of
  directories, and ``{lang}`` the target language (a code such as ``af``,
  ``pt_BR``, ``sr@latin`` or ``b+sr+Latn``), which then overrides the
  language the source gives:

  .. code-block:: toml

      files = ["addons/*/i18n/{lang}.po"]
      files = ["translations/*_{lang}.ts"]
      files = ["**/locale/{lang}/LC_MESSAGES/django.po"]

  Without it every file is imported. A block whose masks match no file
  fails, rather than loading nothing.

``exclude``
  Optional masks, without ``{lang}``, of files to leave out, such as
  ``["**/qqq.json"]``.

``keep``
  Optional masks, without ``{lang}``, of files the import needs beside the
  translations but that aren't imported themselves, such as the
  :file:`.grdp` parts a Chromium :file:`.grd` includes.

``languages``
  Optional table of a source's language codes to amaGama's, applied before
  the normalising below; map a code to ``""`` to leave it out:

  .. code-block:: toml

      languages = { no = "nb", xxx = "" }

  A filemask's ``{lang}`` takes the table's keys too, so a project whose
  folders are named by language name can map each name to its code:

  .. code-block:: toml

      files = ["translations/{lang}/*.po"]
      languages = { chinese = "zh_CN", portuguese_brazil = "pt_BR" }

``format``
  Optional reader for the block's files, when their extension doesn't say:
  ``po``, ``mo``, ``ts``, ``tmx``, ``tbx``, ``xliff``, ``csv`` or
  ``nextcloud-json`` (Nextcloud's ``l10n/<lang>.json``, keyed by the English
  text). Without it the extension picks the reader.

  Monolingual formats hold one language per file, keyed by an id, and need a
  ``template``: ``android`` (:file:`strings.xml`), ``compose`` (Compose
  Multiplatform's, under :file:`composeResources/values-<lang>/`), ``php``,
  ``laravel`` (Laravel's :file:`lang/<lang>/*.php`), ``properties``
  (Java's ISO-8859-1; ``properties-utf8`` and ``properties-utf16`` for files in
  those encodings), ``joomla-ini``, ``json`` (key to message), ``fluent``,
  ``arb`` (Flutter's :file:`app_<lang>.arb`; a key left ``null``, untranslated,
  is skipped), ``webextension``
  (:file:`_locales/<lang>/messages.json`), ``resx`` (.NET's
  :file:`Resources.<lang>.resx`, with the neutral :file:`Resources.resx` as
  the template), ``po-mono`` (PO keyed by id, an empty or fuzzy ``msgstr``
  untranslated), ``dtd``, ``yaml`` (key to message), ``ruby-yaml`` (Rails'
  locale files, each under its language's key, which ids leave out);
  ``xwiki-properties`` and
  ``xwiki-page`` (XWiki's properties, and its wiki pages holding them);
  ``xliff-monolingual``, XLIFF whose ``<source>`` is the message's id and
  whose template's ``<target>`` is the English (Symfony's); and
  ``js-module``, a TypeScript or JavaScript module exporting its messages as
  an object (``export default {...}``, ``export const lang = {...}`` or
  ``module.exports = {...}``), read as ``json`` is.

  A ``js-module`` file is read, never run: its object's keys are quoted or
  bare, its values strings (perhaps joined with ``+``) or objects of them;
  booleans, ``null``, ``undefined`` and numbers are untranslated. A spread
  before the keys (defaults they override) is left out. Anything else that is
  code, such as a function call, a computed key or a template literal with
  ``${...}``, makes the file unreadable.

  XLIFF 1.2 and 2.0 are both read, as ``xliff`` or ``xliff-monolingual``:
  the file's ``version`` (or, without one, its namespace) says which.

  ``strings`` is Apple's :file:`.strings`, in UTF-16 or UTF-8, usually as
  :file:`<lang>.lproj/Localizable.strings` with :file:`en.lproj` or
  :file:`Base.lproj` as the template; beside a :file:`Base.lproj` template,
  :file:`en.lproj` isn't imported. Plurals (:file:`.stringsdict`) and String
  Catalogs (:file:`.xcstrings`) aren't read.

  For ``php`` and ``laravel``, an entry whose value isn't text (quoted, perhaps
  joined with simple variables) but another entry's (``$_lang['b']``) or one
  computed (``''.(int) config('age')``) is skipped, and the rest of the file
  is read.

  For ``android`` and ``compose``, a ``{lang}`` in a :file:`values-` directory
  must be a locale qualifier alone (``af``, ``pt-rBR``, ``b+sr+Latn``):
  directories that add another qualifier, such as :file:`values-af-watch` or
  :file:`values-fr-feminine`, and the pseudo-locales ``en-rXA``, ``ar-rXB``
  and ``en-rXC`` are left out. Files under plain codes elsewhere (Moko
  Resources' :file:`moko-resources/pt-BR/`) take any language code.

  ``xtb`` is Chromium's: each :file:`.xtb` translation is keyed by a
  fingerprint of the English message, which is in a :file:`.grd` (and the
  :file:`.grdp` parts it includes, which ``keep`` must keep). Each
  :file:`.grd` lists its :file:`.xtb` files and their languages, so without
  a ``template`` that list pairs them:

  .. code-block:: toml

      format = "xtb"
      files = ["**/*.xtb"]
      keep = ["**/*.grdp"]

  A ``template`` pairs by path instead, with ``files`` giving the language:

  .. code-block:: toml

      format = "xtb"
      files = ["*/strings/translations/*_{lang}.xtb"]
      template = "*/strings/*.grd"
      keep = ["**/*.grdp"]

``template``
  For a monolingual format, the English file each translation pairs with by
  id: a path with the same wildcards as ``files``, each taking what it
  matched in the translation's path:

  .. code-block:: toml

      files = ["res/values-{lang}/strings.xml"]
      template = "res/values/strings.xml"

      files = ["{lang}/*.php"]
      template = "en/*.php"

  The template is kept but not imported itself. JSON keyed by its English
  with the template's values left empty (``{"Save the file": ""}``) takes a
  top-level key with white space as the English. Messages with no English,
  and plurals, are left out, except an Android plural: its one and
  other forms each pair with the translation's, where it has them. A
  translation whose template is missing is listed as unreadable.

``columns`` and ``header_row``
  For ``format = "csv"``: what each column holds, from ``"source"``,
  ``"target"`` and ``"location"``, with ``""`` for a column to ignore; and
  whether the first row is a header to skip, or the header row's first cell,
  so that the rows before it (a notice, say) are skipped too. Files are then
  read as plain comma-separated values:

  .. code-block:: toml

      format = "csv"
      columns = ["", "source", "target"]
      header_row = true

``xliff_states``
  For XLIFF files: the target states that count as translated, from XLIFF
  1.2's ``new``, ``needs-translation``, ``needs-review-translation``,
  ``translated``, ``final``, ``signed-off`` and the like, ``x-`` custom
  states, and ``"none"`` for a target without a state. A unit with
  ``approved="yes"`` always counts. Without it, ``translated``, ``final`` and
  ``signed-off`` count:

  .. code-block:: toml

      xliff_states = ["none", "translated", "final", "signed-off"]

  XLIFF 2.0's states are its segments': ``initial``, ``translated``,
  ``reviewed`` and ``final``. ``reviewed`` and ``final`` always count, as
  approved; without ``xliff_states``, ``translated`` counts too, and
  ``initial`` doesn't.

``segment``
  Optional ``true`` to also import each multi-sentence message as sentence
  pairs, so a single sentence of a long message can match: worthwhile for
  documentation. A message is split only when its English and translation
  have the same number of sentences and no inline tag crosses a sentence
  (an element around the whole message, such as LibreOffice's ``<ahelp>``,
  is set aside first). The whole message is imported too.

``weight``
  Optional number from 0 to 10, default 1: how suggestions from the block
  rank in lookups, by quality times weight, unless a client gives its own
  :ref:`weight <api#providing-options>`. A translation also found in a block
  of higher weight takes that weight. Set it in a file's ``[defaults]`` to
  weight all of an included file's blocks.

``checker``
  Optional translate-toolkit checker for the block's translations, such as
  ``gnome``, ``kde``, ``libreoffice``, ``mozilla`` or ``drupal``: the
  :ref:`translate-toolkit checks <managing#check-units>` then know the
  project's accelerators and variables. A translation from blocks with
  different checkers gets the standard one; blocks without one don't count.

``tags``
  Optional list grouping blocks apart from the file they're in, so a server
  can :ref:`build a set of them <managing#update>`. A file's ``[defaults]``
  tags add to each block's own. A block has at most one tier, how it was
  chosen:

  - ``core``: by hand (:file:`sources.toml`)
  - ``platform``: from a translation platform's listing (``weblate_sources``)
  - ``discovered``: by a search of repositories (``discover_sources``,
    ``transifex_sources``)

  and a content tag, ``ui``, ``docs`` or ``terminology``; without one it is
  ``docs`` if ``segment`` is set, else ``ui``. ``trial`` marks blocks being
  tried out:

  .. code-block:: toml

      tags = ["terminology", "trial"]

``disabled``
  Optional reason to leave the block out: it isn't fetched, imported or
  listed, but keeps its name. The commands that write blocks keep it when
  they regenerate the file:

  .. code-block:: toml

      disabled = "duplicates Damned Lies module meld"

``min_age_days`` and ``max_age_days``
  Both count days since the block was last fetched; ``min_age_days`` is a
  floor and ``max_age_days`` a ceiling.

  ``min_age_days`` (default 0): until the block's copy is this old, it isn't
  checked at all, so its server gets no request; this keeps many small
  sources from being fetched more often than they're worth. Blocks first
  fetched together would all come due on one day, so a block's first
  refetch comes after a fraction of ``min_age_days`` taken from a hash of its
  name. 0 checks the block on every run.

  ``max_age_days`` (default 30): a copy this old is fetched again, though
  nothing says it changed. For a source with one download per language
  (``damned-lies``, ``tarballs``, ``translationproject``, ``ubuntu-langpacks``, ``http``,
  ``pontoon``, ``wordpress``, ``drupal``, ``moodle``, ``joomla``, ``svn``) it
  applies to each language, and the downloads are spread out: a run takes its share of
  the languages for the days since the last fetch (rounded up; a day's share
  the first time), languages never fetched first, then those fetched longest
  ago. With 57 languages a daily run fetches 2, so the first fetch takes
  ``max_age_days`` too, and the block isn't due again until
  ``max_age_days`` / 57 days later. Such a source is refreshed by age, not by
  its fingerprint, so its server never gets every language at once. 0 turns that off: the whole block is fetched whenever its
  fingerprint changes, or on every run without one.

  An old release that hardly changes can have a longer ``max_age_days`` than
  the current ones, as an item of ``versions``.

  Within ``min_age_days`` a block isn't touched, even past ``max_age_days``.

  A changed ``files`` or ``exclude``, a ``template`` given or changed, or a
  ``languages`` mapping changed for a code the block has, is the exception to
  both: only a fetch applies it, so the next run fetches the block, every
  language at once, even within ``min_age_days``. Of a selection changed
  since a fetch made before amaGama recorded it, only a file it now leaves out
  is seen.

``exclude_ids``
  Optional patterns of message ids to leave out, such as ``["@metadata*"]``
  (MediaWiki), ``["*.description"]`` (Signal) or a TMX ``tuid`` prefix
  (``["foundation-website-content:*"]``). JSON ids are matched without their
  leading ``.``.

``language_in_ids``
  Optional ``true`` for a block with a ``template`` whose message ids name
  their file's language, such as CLDR's ``main.de.localeDisplayNames....``
  or Rails' ``de.errors....``: the id segment where every one of the
  template's ids has the same English code is left out of each id before a
  translation is matched with its English.

``repair``
  Text to replace in one language's targets, for a source whose letters
  went through the wrong charset where it came from: a table of
  replacements per language, as amaGama stores the language's code. Only
  that block's targets in that language change.

  .. code-block:: toml

      # Its Afrikaans has ê and ï as ISO-8859-2 read them.
      repair = {af = {"ę" = "ê", "ď" = "ï"}}

Templates (:file:`.pot`) are never imported.

Every language code is turned into one form, language with optional
``_REGION`` and ``@variant``, whichever way the source writes it: ``pt-BR``,
Android's ``pt-rBR`` and ``pt_br`` become ``pt_BR``; ``sr-Latn``,
``b+sr+Latn`` and ``sr@Latn`` become ``sr@latin``; a script by its code or
name (``mni@bengali``, ``sat@olchiki``, ``kok@roman``) is left out where it's
the language's usual one, CLDR's likely script (``mni``, ``sat``), and
otherwise kept (``kok@latin``), but Crimean Tatar's usual script is Latin, as
projects write it; ``sr@ije`` becomes ``sr@ijekavian``; ``zh-Hans`` and ``zh-Hant``
become ``zh_CN`` and ``zh_TW``; ``ca-valencia`` becomes ``ca@valencia``;
replaced codes such as ``iw`` become ``he``; a country's code used for its
language (``cn``, ``ua``) becomes the language's (``zh_CN``, ``uk``); and a
three-letter ISO 639 code with a two-letter one becomes it (``arg`` and
``deu`` become ``an`` and ``de``). Some individual languages become their
macrolanguage: ``cmn``, ``kmr``, ``gug``, ``dgo``, ``kpv``, ``ory``,
``bxr`` and ``zlm`` become ``zh``, ``ku``, ``gn``, ``doi``, ``kv``, ``or``,
``bua`` and ``ms``. These are pairs CLDR aliases (but ``zlm``) that were
checked to be the same language and script in the data. ``gom`` (Goan
Konkani) is CLDR's ``kok`` too, but Mozilla writes it in Latin script and
``kok`` is Devanagari, so it becomes ``kok@latin`` (``gom-Deva`` is
``kok``). CLDR aliases many more
(``tw`` to ``ak``, ``pnb`` to ``lah``), but whether two codes name one
language is often a linguistic or political question, so they stay apart;
each is added only after the same check. Tarantino's ``roa-tara`` and
``nap-x-tara`` become ``nap@tara``. ISO 639-3's languages and ISO 639-5's
collective codes (``son``, Songhai languages) are languages. Special codes
(``mul``, ``und``, ``zxx``) and codes in neither (``fu``) are left out, and
listed with why by ``fetch_sources`` and ``update``; a block's ``languages``
table can map them to a specific language::

    Not language codes in hosted-plone-18.x.x, skipped: fu (not an ISO 639 code)

A code ISO 639-3 has retired becomes its successor where it has one (a
change, duplicate or merge), and is kept as it is where it was split or never
in use, listed with the candidates for a block's ``languages`` table::

    Retired codes in mediawiki-1.46: dat (retired 2008-01-14, a duplicate (mhu); now mhu)

The retired codes come from ISO 639-3, iso639-3.sil.org: ``fetch_sources``
and ``update`` download its `retirements table
<https://iso639-3.sil.org/sites/iso639-3/files/downloads/iso-639-3_Retirements.tab>`_
into :setting:`ISO639_RETIREMENTS_FILE` when the copy there is over 90 days
old, under its `terms of use
<https://iso639-3.sil.org/code_tables/download_tables#termsofuse>`_: the
table isn't redistributed or served. Without a copy, retired codes aren't
recognised.

:ref:`fetch_sources <managing#fetch-sources>` downloads the blocks into
:setting:`UPDATER_CACHE_DIR`, and :ref:`update <managing#update>` rebuilds the
database from them.


Source types
============

``damned-lies``
  GNOME's `l10n.gnome.org <https://l10n.gnome.org>`_: one tarball per language
  of a release, for every language with translations in it. ``release`` (required) is a
  release name such as ``gnome-51``; ``tarballs`` (default ``["ui"]``) can add
  ``"doc"``, or split the UI into ``"ui-libs"`` and ``"ui-apps"``.

``drupal``
  `localize.drupal.org <https://localize.drupal.org>`_: a :file:`.po` per
  language of the latest stable release of each of ``projects`` (required),
  such as ``["drupal", "token"]``. With ``core``, a Drupal major version
  such as ``"11"``, each release is the newest for that core: core's own
  in that series, and a module's whose core compatibility includes it.
  The languages are the translation
  server's; a language with no file for a project is skipped. ``base_url``
  and ``releases_url`` can name mirrors of the files and the release
  history; ``pause`` (default 1) is the seconds between downloads.

``archive``
  One archive holding every language's files, such as a project's release
  tarball: ``url`` (required); ``files``, with ``{lang}``, picks the
  translations and gives each one's language, and the rest of the archive is
  left out. Its fingerprint is the ETag or Last-Modified header:

  .. code-block:: toml

      [[block]]
      name = "pidgin-{version}"
      title = "Pidgin"
      source = "archive"
      url = "https://downloads.sourceforge.net/project/pidgin/Pidgin/{version}/pidgin-{version}.tar.bz2"
      files = ["*/po/{lang}.po"]
      versions = ["2.14.14"]

``tarballs``
  A release's tarballs at fixed addresses, one per language, such as
  Translate.org.za's old releases on SourceForge: ``url`` (required) has
  ``{name}``, and ``names`` (required) gives each language's name in it, or
  is a list of the languages where the name is the code.
  ``files`` picks what to import from each tarball; ``pause`` (default 1) is
  the seconds between downloads. A tarball may also be an RPM, such as old
  openSUSE releases' ``yast2-trans`` packages, or a zip, such as TICO-19's
  translation memories: its files are read the same way. An archive that
  would unpack to more than 4 GiB or a million files fails, and its block
  keeps its last fetch; so does one whose lzma or xz compression would take
  more than 256 MiB of memory to unpack. A release that no longer changes takes
  ``max_age_days = 0``, so it's fetched again only if its fingerprint changes,
  where the server sends an ETag or Last-Modified header (without either,
  every run fetches it):

  .. code-block:: toml

      [[block]]
      name = "translate-org-za-kde-3.2.0"
      title = "KDE"
      version = "3.2.0"
      source = "tarballs"
      url = "https://downloads.sourceforge.net/project/translate/OldFiles/kde-i18n-{name}-3.2.0.tar.bz2"
      names = {"af" = "af", "ve" = "ven", "zu" = "zu"}
      files = ["**/*.po"]
      max_age_days = 0

``translationproject``
  The `Translation Project <https://translationproject.org>`_'s monthly backup
  of every package, one tarball per language.

``ubuntu-langpacks``
  Ubuntu's language packs of a ``series`` (required, such as ``"noble"``):
  ``language-pack-<lang>-base``, the translations Launchpad exports for the
  release, one :file:`.deb` per language. The archive's package index of the
  series, then of its ``-updates`` pocket, gives each pack's newest
  :file:`.deb`, checked against the index's SHA512 (SHA256 for an old
  series, whose index is :file:`Packages.bz2` or :file:`Packages.gz`); only its
  :file:`usr/share/locale-langpack/` is kept, under the pack's language, so
  ``files`` picks the domains and gives the locale:

  .. code-block:: toml

      files = ["*/usr/share/locale-langpack/{lang}/LC_MESSAGES/apport.mo"]

  A pack mixes upstream projects' translations with Launchpad's edits of
  them, unmarked, so the shipped block takes only Ubuntu's own packages'
  domains, except for 6.06, 8.04 and 10.04, whose GNOME translations Legacy OSS
  holds without a source: those take every domain. ``flavours`` (``gnome``, ``kde``) also takes
  ``language-pack-<flavour>-<lang>-base``, under the same language.
  ``base_url`` (default ``https://archive.ubuntu.com/ubuntu``) names a mirror,
  or ``https://old-releases.ubuntu.com/ubuntu`` for a series past its end of
  life; ``pause`` (default 1) is the seconds between downloads.

``git``
  A shallow clone of ``url`` at ``ref`` (default: the default branch; a
  commit's full SHA takes that commit, a snapshot that never changes). A
  repository doesn't say which files are translations, so ``files`` is
  required and every mask must contain ``{lang}``. Only the files the block
  reads are downloaded and checked out: ``files`` with ``{lang}`` as ``*``,
  ``template`` and ``keep``, or ``sparse``, a list of gitignore-style
  patterns, instead:

  .. code-block:: toml

      sparse = ["**/res/values*/strings.xml"]

  The clone is kept, one per ``url``, in ``.repos`` in
  :setting:`UPDATER_CACHE_DIR`, and shared by the blocks that fetch from it:
  a release's or a component's block downloads only what changed since any
  of them last fetched.

  ``mirror`` is a copy of ``url`` to fetch from instead, to take load off a
  community project's servers, such as GNOME's GitHub copy of a
  gitlab.gnome.org repository. ``url`` stays the block's repository. Each
  check compares the two refs' commits: the mirror is used while it has
  ``url``'s commit, or is behind but moved less than ``mirror_lag_days``
  (default 14, a block setting that ``[defaults]`` can give) ago. After
  that, or when it can't be reached, ``url`` is, and ``fetch_sources`` and
  ``update`` say so; a mirror that hasn't moved for twice that is asked
  about. When ``url`` can't be reached, the block fails and keeps its last
  fetch, since whether the mirror is current can't be told without it:

  .. code-block:: toml

      url = "https://gitlab.gnome.org/GNOME/meld"
      mirror = "https://github.com/GNOME/meld"

  ``history = "every-commit"`` imports every translation the ref's history
  has held, not only its last: for a block of PO files (``files`` ending in
  ``.po``), each file's committed versions are read oldest first and merged,
  a later translation of the same source and context replacing an earlier
  one. A translation changed, made fuzzy or removed since, and a file deleted
  since, are kept; fuzzy and untranslated ones stay out, as always. It's for
  long-lived repositories whose small-language teams changed their
  translations over the years (translate/mozilla-l10n gives about 74% more
  Afrikaans than its last commit). The history, the ref's commits and trees
  without the files, is kept beside the shared clone as
  :file:`{name}.history.git`, and only the versions of the block's files
  are downloaded, so a refetch takes only what's new. Turning it on or off
  fetches the block again.

  ``history = "snapshots"`` reads, for each file, only its last version in
  each ``history_period``, and merges those the same way: a calendar
  ``"year"``, ``"quarter"``, ``"month"``, ``"week"`` or ``"day"`` (UTC), or
  ``"N days"`` counted from 1970-01-01, so a period's bounds don't move between
  runs. A translation that lived only within a period, changed again before
  its end, is left out; a file deleted in a period keeps that period's last
  version. It costs a fraction of ``"every-commit"`` on a busy repository:
  ``"day"`` is close to it for most translation repositories.
  ``history_period`` is required with ``"snapshots"`` and refused with any
  other ``history``; changing it fetches the block again.

  .. code-block:: toml

      history = "snapshots"
      history_period = "quarter"

``http``
  One file per language under a directory listing, such as Debian's
  compendia: ``base_url`` is the listing, whose subdirectories are the
  languages, and ``path`` the file under it, with ``{lang}``. Where that file
  is missing (403 or 404), ``fallback``, a filemask with ``{lang}`` and
  ``*``, picks the last matching file in the listing of its directory; a
  language with neither is skipped. ``pause`` (default 1) is the seconds
  between downloads.

``svn``
  A Subversion tree with one directory per language, such as KDE's
  ``l10n-kf6``. ``url`` (required) is the tree; ``dirs`` lists what to export
  from each language's directory (default: all of it), such as
  ``["messages"]``; ``only`` lists the language directories to take (default:
  all), such as the few a frozen branch has that no other block does;
  ``pause`` (default 1) is the seconds between exports, to go easy on a
  shared server. Needs the ``svn`` command.

``joomla``
  `Joomla <https://www.joomla.org>`_'s accredited language packs for a major
  ``release`` (required), such as ``"5"``, with the English they translate
  from: the files of joomla-cms at ``ref`` (required), such as
  ``"5.4-dev"``, that ``template`` (required) matches. Each pack's files are
  placed where Joomla installs them, beside the English:

  .. code-block:: toml

      files = ["**/language/{lang}/*.ini"]
      format = "joomla-ini"
      template = "**/language/en-GB/*.ini"

  A pack whose SHA-256 doesn't match its details is skipped. ``base_url``
  and ``repository`` can name mirrors; ``pause`` (default 1) is the seconds
  between downloads.

``moodle``
  `Moodle <https://moodle.org>`_'s language packs for ``release`` (required),
  such as ``"5.3"``: a zip per language, English included, from the index
  Moodle's own language installer reads. Each pack holds
  :file:`{lang}/{component}.php`, so the English pack is the template:

  .. code-block:: toml

      files = ["{lang}/*.php"]
      format = "php"
      template = "en/*.php"

  Downloads are checked against the index's MD5s. ``base_url`` can name a
  mirror; ``pause`` (default 1) is the seconds between downloads.

``pontoon``
  Mozilla's `Pontoon <https://pontoon.mozilla.org>`_: each locale's whole
  translation memory as one TMX file, holding only approved translations,
  for every locale with at least ``min_approved`` (default 1) approved
  strings. ``base_url`` can name another Pontoon; ``pause`` (default 1) is
  the seconds between downloads.

``vscode``
  `VS Code <https://code.visualstudio.com>`_'s language packs from
  `vscode-loc <https://github.com/microsoft/vscode-loc>`_ (``repository``,
  ``ref`` default ``main``), paired with the English of the VS Code release
  the packs target, from Microsoft's CDN (``update_url``, ``cdn_url``), as
  PO files. Strings whose English the web build doesn't have (node-only
  modules) are left out.

``wordpress``
  `WordPress.org <https://translate.wordpress.org>`_'s language packs: one
  zip per language, each holding :file:`.po` files (select them with
  ``files = ["**/*.po"]``). ``kind`` (required) is ``core``, ``plugins`` or
  ``themes``; ``slugs`` lists the plugins or themes. For ``core``,
  ``release`` (such as ``"7.1"``) takes the pack each language has for that
  release, which may be an older one; without it, each language's newest
  pack. WordPress's formal, informal and ``ao90`` variants are kept with
  their language. ``base_url`` can name a mirror of the API; ``pause``
  (default 1) is the seconds between downloads.

``glotpress``
  A `GlotPress <https://glotpress.blog>`_ project's translations, for
  WordPress.org's projects without language packs: one :file:`.po` export
  of the current translations per locale and translation set, of the locales
  with anything translated.
  ``project`` (required) is the project's path, such as ``apps/android/dev``.
  A formal or other set goes with its language. ``base_url`` (default
  ``https://translate.wordpress.org``) names the GlotPress site; ``pause``
  (default 5) is the seconds between exports.

``snapshot``
  Data kept in the database by :ref:`snapshot_db <managing#snapshot-db>`,
  named by ``snapshot``; nothing is downloaded and it never changes.

Both tarball sources take ``base_url`` to use a mirror, and ``pause``
(default 1), the seconds between downloads.


Change detection
================

Each fetch records a fingerprint of the block: for ``damned-lies`` the
release's translation statistics (one request; a reworded translation alone
doesn't change them), for ``wordpress`` every pack's version and update time, for ``glotpress`` the
project page's translated count per locale (one request; like Damned Lies,
a rewording alone doesn't change it),
for ``moodle`` the pack index with its MD5s, for ``ubuntu-langpacks`` the
packs' SHA512s in the package indexes, for ``joomla`` the packs'
versions and the English ref's commit, for ``drupal`` the projects' releases
(the files are rebuilt daily), for ``pontoon`` none (its files are generated
on request), for ``archive``, ``tarballs`` and ``translationproject`` the ETag
or Last-Modified header of every archive, for ``git`` and ``vscode`` the commit of the ref (from Gitiles'
JSON on ``googlesource.com``, where ``ls-remote`` is too costly).
``fetch_sources --check`` recomputes it without downloading and lists the
blocks whose fingerprint changed.

A server that sends neither header gives no fingerprint: such a block counts
as changed once its last fetch is ``max_age_days`` old. A block with one
download per language refreshes its languages in turn instead, and
``fetch_sources --check`` lists it when some are due. A block younger than
``min_age_days`` isn't checked at all. Every fetch also records a hash of the files it kept, and when
all the blocks :ref:`update <managing#update>` fetched are the same as last
time, it doesn't rebuild.


.. _sources#titles:

Translated titles
=================

Block titles are translated in :file:`amagama/po/sources/`: one
:file:`<lang>.po` per language, from the template :file:`sources.pot`. Beside
the titles, translators word "{title} {version}" for their language and give
its text direction. After adding or changing a title, here or with
:ref:`weblate_sources <managing#weblate-sources>`, :ref:`transifex_sources
<managing#transifex-sources>` or :ref:`discover_sources
<managing#discover-sources>`, regenerate the template;
the tests fail while it's out of date:

.. code-block:: bash

    $ amagama-manage sources_pot
