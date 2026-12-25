#
# Copyright (C) amaGama contributors.
#
# This file is part of amaGama. It is distributed under the GPL3 or
# later license. See the LICENSE file for a copy of the license and
# the AUTHORS.md file for copyright and authorship information.


import functools
import http.server
import json
import os
import threading

import pytest
from click.testing import CliRunner

from amagama.application import amagama_server_factory
from amagama.tmdb import BUILD_PREFIX
from amagama.cli import manage
from amagama.updater import compressed
from amagama.updater import pipeline
from amagama.tests.test_unit_checks import DEVANAGARI, OL_CHIKI
from amagama.tests.test_updater import QuietHandler, before_peak, block, write_stats, write_tarball
from amagama.tests.test_updater import git_repo  # noqa: F401 - fixture


def po(lang, *pairs):
    units = "".join('\nmsgid "%s"\nmsgstr "%s"\n' % pair for pair in pairs)
    return ('msgid ""\nmsgstr ""\n"Content-Type: text/plain; charset=UTF-8\\n"\n'
            '"Language: %s\\n"\n%s' % (lang, units))


@pytest.fixture
def site(tmp_path):
    """Local stand-ins for l10n.gnome.org and the Translation Project."""
    root = tmp_path / "site"
    (root / "api/v1/releases/gnome-51").mkdir(parents=True)
    write_stats(root, af=1, zu=1)
    write_gnome(root, "af", ("Open file", "Maak lêer oop"))
    write_gnome(root, "zu", ("Open file", "Vula ifayela"))
    write_tarball(str(root / "backups/last/af.tgz"),
                  {"af/bash-5.2.af.po": po("af", ("Save file", "Stoor lêer"))})
    server = http.server.ThreadingHTTPServer(
        ("127.0.0.1", 0), functools.partial(QuietHandler, directory=str(root)))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield root, "http://127.0.0.1:%d" % server.server_address[1]
    server.shutdown()
    server.server_close()


def write_gnome(root, lang, *pairs, extra=None):
    members = {"glib.glib-2-90.%s.po" % lang: po(lang, *pairs),
               "glib.glib-2-90.pot": po("", ("Open file", ""))}
    members.update(extra or {})
    write_tarball(str(root / "languages" / lang / "gnome-51/ui.tar.gz"), members)


@pytest.fixture
def run(amagama_config, tmp_path, site):
    root, url = site
    sources = tmp_path / "sources.toml"
    sources.write_text(
        block("legacy-2019", "snapshot", snapshot="legacy")
        + block("gnome-51", "damned-lies", release="gnome-51", base_url=url, max_age_days=0,
                licence="GPL-2.0-or-later")
        + block("tp", "translationproject", base_url=url + "/backups/last/", max_age_days=0))
    settings = {"UPDATER_SOURCES": str(sources), "UPDATER_CACHE_DIR": str(tmp_path / "cache"),
                "UPDATER_WORKERS": 1}
    amagama_config(**settings)

    def run(*args, input=None, **extra):
        settings.update(extra)
        amagama_config(**settings)
        return CliRunner().invoke(manage, args, input=input)
    return run


def lookup(lang, source):
    app = amagama_server_factory()
    with app.test_client() as client:
        response = client.get("/api/v1/en/%s/unit/%s" % (lang, source))
        return [c["target"] for c in response.get_json()] if response.status_code == 200 else []


def query(pg_connection, sql):
    with pg_connection.cursor() as cursor:
        cursor.execute(sql)
        rows = cursor.fetchall()
    pg_connection.commit()
    return rows


def schemas(pg_connection):
    return {row[0] for row in query(pg_connection, "SELECT nspname FROM pg_namespace")
            if row[0] in ("en", "_build_en", "_old_en", "_legacy_en")}


class TestUpdate(object):

    def test_first_update(self, run, pg_connection):
        result = run("update", "-s", "en")
        assert result.exit_code == 0, result.output
        assert "Skipped legacy-2019: no snapshot _legacy_en." in result.output
        assert "Imported 3 files: 3 units (0 skipped)." in result.output
        assert lookup("af", "Open file") == ["Maak lêer oop"]
        assert lookup("zu", "Open file") == ["Vula ifayela"]
        assert lookup("af", "Save file") == ["Stoor lêer"]
        assert query(pg_connection, """SELECT block, licence, COUNT(*) FROM en.imports
            GROUP BY block, licence ORDER BY block""") == [
            ("gnome-51", "GPL-2.0-or-later", 2), ("tp", None, 1)]
        assert query(pg_connection, "SELECT name, title, version FROM en.blocks ORDER BY 1") == [
            ("gnome-51", "gnome-51", None), ("legacy-2019", "legacy-2019", None),
            ("tp", "tp", None)]
        assert schemas(pg_connection) == {"en"}

    def test_nothing_changed(self, run, pg_connection):
        run("update", "-s", "en")
        result = run("update", "-s", "en")
        assert result.exit_code == 0, result.output
        assert before_peak(result.output) == "Nothing changed.\n"
        assert schemas(pg_connection) == {"en"}

    def test_change_rebuilds(self, run, site, pg_connection):
        root, url = site
        run("update", "-s", "en")
        write_gnome(root, "af", ("Open file", "Open lêer"))
        write_stats(root, af=2, zu=1)
        result = run("update", "-s", "en")
        assert result.exit_code == 0, result.output
        assert "Fetched gnome-51: 2 files." in result.output
        assert "Fetched tp" not in result.output
        assert lookup("af", "Open file") == ["Open lêer"]
        assert lookup("af", "Save file") == ["Stoor lêer"]
        assert schemas(pg_connection) == {"en", "_old_en"}
        # Only the last copy is kept for rollback.
        write_gnome(root, "af", ("Open file", "Lêer oopmaak"))
        write_stats(root, af=3, zu=1)
        run("update", "-s", "en")
        assert lookup("af", "Open file") == ["Lêer oopmaak"]
        assert schemas(pg_connection) == {"en", "_old_en"}
        assert run("swap_db", "-s", "en", "--rollback").exit_code == 0
        assert lookup("af", "Open file") == ["Open lêer"]

    def test_failed_import_rebuilds_next_time(self, run, site, pg_connection, monkeypatch):
        root, url = site
        run("update", "-s", "en")
        write_gnome(root, "af", ("Open file", "Open lêer"))
        write_stats(root, af=2, zu=1)
        import_files, calls = pipeline.import_files, []

        def killed_once(tasks, *args):
            calls.append(1)
            if len(calls) == 1:
                raise MemoryError
            return import_files(tasks, *args)
        monkeypatch.setattr(pipeline, "import_files", killed_once)
        assert run("update", "-s", "en").exit_code == 1
        assert lookup("af", "Open file") == ["Maak lêer oop"]
        result = run("update", "-s", "en")
        assert result.exit_code == 0, result.output
        # tp is as the live data was built from: copied, not imported.
        assert "Copied 1 unchanged blocks" in result.output
        assert "Imported 2 files" in result.output
        assert lookup("af", "Open file") == ["Open lêer"]
        assert lookup("af", "Save file") == ["Stoor lêer"]
        assert before_peak(run("update", "-s", "en").output) == "Nothing changed.\n"

    def test_tasks_built_a_chunk_at_a_time(self, run, monkeypatch):
        """Each block's tasks are imported as they're built, not all first."""
        import_files, chunks = pipeline.import_files, []

        def recorded(tasks, *args):
            chunks.append(sorted({task[3] for task in tasks}))
            return import_files(tasks, *args)
        monkeypatch.setattr(pipeline, "import_files", recorded)
        monkeypatch.setattr(pipeline, "IMPORT_CHUNK", 1, raising=False)
        result = run("update", "-s", "en")
        assert result.exit_code == 0, result.output
        assert chunks == [["gnome-51"], ["tp"]]
        assert "Imported 3 files" in result.output

    def test_dead_worker_names_its_file(self, run, tmp_path, monkeypatch):
        def worker_killed(tasks, workers, progress):
            os.makedirs(progress)
            with open(os.path.join(progress, "123"), "w") as f:
                f.write(tasks[0][0])
            raise RuntimeError("An import worker died, perhaps for lack of memory")
        monkeypatch.setattr(pipeline, "import_files", worker_killed)
        result = run("update", "-s", "en")
        assert result.exit_code == 1
        assert str(result.exception) == ("An import worker died, perhaps for lack of memory, "
                                         "while importing gnome-51/af/glib.glib-2-90.af.po")
        # Named once: the next update doesn't report it again.
        monkeypatch.undo()
        assert "stopped while importing" not in run("update", "-s", "en").output

    def test_other_runtime_error_unchanged(self, run, monkeypatch):
        def failed(*args):
            raise RuntimeError("something else")
        monkeypatch.setattr(pipeline, "import_files", failed)
        result = run("update", "-s", "en")
        assert result.exit_code == 1
        assert str(result.exception) == "something else"

    def test_killed_update_reported_next_time(self, run, tmp_path):
        progress = tmp_path / "cache" / ".importing-en"
        progress.mkdir(parents=True)
        (progress / "123").write_text(str(tmp_path / "cache" / "tp" / "af.po"))
        result = run("update", "-s", "en")
        assert result.exit_code == 0, result.output
        assert "The last update stopped while importing tp/af.po." in result.output
        assert list(progress.iterdir()) == []

    def test_force(self, run, pg_connection):
        run("update", "-s", "en")
        result = run("update", "-s", "en", "--force")
        assert result.exit_code == 0, result.output
        assert "Imported 3 files" in result.output
        assert schemas(pg_connection) == {"en", "_old_en"}

    def test_uncompressed_cache_imports(self, run, tmp_path, pg_connection):
        """A cache fetched before files were kept compressed still imports."""
        run("update", "-s", "en")
        for packed in (tmp_path / "cache").rglob("*" + compressed.SUFFIX):
            compressed.decompress(str(packed), str(packed)[:-len(compressed.SUFFIX)])
            packed.unlink()
        result = run("update", "-s", "en", "--force")
        assert result.exit_code == 0, result.output
        assert "Imported 3 files: 3 units (0 skipped)." in result.output
        assert lookup("af", "Open file") == ["Maak lêer oop"]

    def test_corrupt_cache_file_reported(self, run, tmp_path, pg_connection):
        run("update", "-s", "en")
        packed = next((tmp_path / "cache/tp").rglob("*" + compressed.SUFFIX))
        packed.write_bytes(b"not zstd")
        result = run("update", "-s", "en", "--force")
        assert result.exit_code == 0, result.output
        assert "Imported 2 files" in result.output
        assert "Couldn't read 1 files:" in result.output
        assert lookup("af", "Open file") == ["Maak lêer oop"]

    def test_compression_failure_leaves_no_fetch(self, run, site, tmp_path, monkeypatch):
        root, url = site
        run("update", "-s", "en")

        def full_disk(path):
            raise OSError("No space left on device")
        monkeypatch.setattr(compressed, "compress", full_disk)
        write_gnome(root, "af", ("Open file", "Maak die lêer oop"))
        write_stats(root, af=2, zu=1)
        result = run("update", "-s", "en")
        assert result.exit_code == 1
        assert not list((tmp_path / "cache").glob("*.new"))
        assert lookup("af", "Open file") == ["Maak lêer oop"]

    def test_ts_plural_without_forms(self, run, git_repo, tmp_path, pg_connection):  # noqa: F811 - fixture
        """Translate Toolkit can't read the target of a TS plural with no forms;
        that message is skipped, not the update."""
        repo, git = git_repo
        (repo / "ts").mkdir()
        (repo / "ts/af.ts").write_text(
            '<?xml version="1.0" encoding="utf-8"?>\n<!DOCTYPE TS><TS version="2.1" language="af">'
            '<context><name>Main</name><message><source>Open file</source>'
            '<translation>Maak lêer oop</translation></message><message numerus="yes">'
            '<source>%n file(s)</source><translation></translation></message></context></TS>\n')
        git("add", ".")
        git("commit", "-q", "-m", "ts")
        sources = tmp_path / "git.toml"
        sources.write_text(block("x", "git", url=repo.as_uri(), files=["ts/{lang}.ts"]))
        result = run("update", "-s", "en", UPDATER_SOURCES=str(sources))
        assert result.exit_code == 0, result.output
        assert "Imported 1 files: 1 units (1 skipped)." in result.output
        assert lookup("af", "Open file") == ["Maak lêer oop"]

    def test_plural_conflicts_reported(self, run, git_repo, tmp_path, pg_connection):  # noqa: F811 - fixture
        """Plurals whose forms differ from those their target kept are
        counted in the summary (#3940)."""
        repo, git = git_repo
        plural = ('msgid ""\nmsgstr ""\n"Content-Type: text/plain; charset=UTF-8\\n"\n\n'
                  'msgid "%%d file"\nmsgid_plural "%%d files"\nmsgstr[0] "%%d lêer"\nmsgstr[1] "%s"\n')
        # af_ZA is stored as af: the two plurals share a target.
        (repo / "po/af.po").write_text(plural % "%d lêers")
        (repo / "po/af_ZA.po").write_text(plural % "%d lêertjies")
        git("add", ".")
        git("commit", "-q", "-m", "plurals")
        sources = tmp_path / "git.toml"
        sources.write_text(block("x", "git", url=repo.as_uri(), files=["po/{lang}.po"]))
        result = run("update", "-s", "en", UPDATER_SOURCES=str(sources))
        assert result.exit_code == 0, result.output
        assert ("Plurals whose forms differ from those kept: 1 (languages: 1; "
                "see plural_conflicts).") in result.output

    def test_plural_forms_chosen(self, run, git_repo, tmp_path, pg_connection):  # noqa: F811 - fixture
        """A rebuild keeps the plural forms that keep their placeholders, of
        those brought for a target, and says how many changed (#3955)."""
        repo, git = git_repo
        plural = ('msgid ""\nmsgstr ""\n"Content-Type: text/plain; charset=UTF-8\\n"\n\n'
                  'msgid "%%d file"\nmsgid_plural "%%d files"\nmsgstr[0] "%s"\n'
                  'msgstr[1] "%%d lêers"\n')
        (repo / "po/af.po").write_text(plural % "een lêer")
        (repo / "po/af_ZA.po").write_text(plural % "%d lêer")
        git("add", ".")
        git("commit", "-q", "-m", "plurals")
        sources = tmp_path / "git.toml"
        sources.write_text(block("x", "git", url=repo.as_uri(), files=["po/{lang}.po"]))
        result = run("update", "-s", "en", UPDATER_SOURCES=str(sources))
        assert result.exit_code == 0, result.output
        assert "Plurals given other forms than the first imported: 1." in result.output
        assert query(pg_connection, """SELECT forms FROM en.targets
            WHERE text = '%d lêers'""") == [(["%d lêer", "%d lêers"],)]
        assert query(pg_connection, "SELECT forms FROM en.plural_conflicts") == [
            (["een lêer", "%d lêers"],)]

    def test_conflicts_after_checks(self, run, git_repo, tmp_path, pg_connection):  # noqa: F811 - fixture
        """A conflict on a target the checks leave out isn't counted: the
        summary counts what is deployed (#3940)."""
        repo, git = git_repo
        plural = ('msgid ""\nmsgstr ""\n"Content-Type: text/plain; charset=UTF-8\\n"\n\n'
                  'msgid "%%d file in %%s"\nmsgid_plural "%%d files in %%s"\n'
                  'msgstr[0] "lêer"\nmsgstr[1] "%s"\n')
        # The form for one may leave out the count (#3891), not %s too.
        (repo / "po/af.po").write_text(plural % "%d lêers in %s")
        (repo / "po/af_ZA.po").write_text(plural % "%d lêertjies in %s")
        git("add", ".")
        git("commit", "-q", "-m", "plurals")
        sources = tmp_path / "git.toml"
        sources.write_text(block("x", "git", url=repo.as_uri(), files=["po/{lang}.po"]))
        result = run("update", "-s", "en", UPDATER_SOURCES=str(sources))
        assert result.exit_code == 0, result.output
        assert "printf" in result.output, result.output
        assert "Plurals whose forms differ" not in result.output, result.output

    def test_symlink_outside_reported(self, run, git_repo, tmp_path, pg_connection):  # noqa: F811 - fixture
        repo, git = git_repo
        (tmp_path / "secret").write_text('msgid "Open file"\nmsgstr "secret"\n')
        os.symlink(str(tmp_path / "secret"), repo / "po/xh.po")
        git("add", ".")
        git("commit", "-q", "-m", "link")
        sources = tmp_path / "git.toml"
        sources.write_text(block("x", "git", url=repo.as_uri(), files=["po/{lang}.po"]))
        result = run("update", "-s", "en", UPDATER_SOURCES=str(sources))
        assert result.exit_code == 0, result.output
        assert "Symlinks leading outside x, skipped: po/xh.po" in result.output
        assert lookup("xh", "Open file") == []

    def test_snapshot_loaded_first(self, run, tmp_path, pg_connection):
        legacy = tmp_path / "legacy.po"
        legacy.write_text(po("af", ("Close file", "Maak lêer toe")))
        run("initdb", "-s", "en")
        run("build_tmdb", "-s", "en", "-t", "af", "-i", str(legacy))
        # The 2019 database stored some directory names as languages.
        with pg_connection.cursor() as cursor:
            cursor.execute("INSERT INTO en.targets (sid, text, lang) SELECT sid, 'x', 'po' "
                           "FROM en.sources")
        pg_connection.commit()
        run("snapshot_db", "-s", "en", "--name", "legacy")
        result = run("update", "-s", "en")
        assert result.exit_code == 0, result.output
        assert "Loaded legacy-2019: 1 targets (1 skipped)." in result.output
        assert ("Not language codes in legacy-2019, skipped: po (not an ISO 639 code; "
                "1 targets)") in result.output
        assert lookup("af", "Close file") == ["Maak lêer toe"]
        assert lookup("af", "Open file") == ["Maak lêer oop"]

    def test_snapshot_foreign_letters(self, run, tmp_path, pg_connection):
        """The 2019 database stored Crimean Tatar and Azerbaijani as Turkish:
        a tr target with a letter Turkish never writes is left out (#3202)."""
        legacy = tmp_path / "legacy.po"
        legacy.write_text(po("tr", ("Close file", "Dosyayı kapat"), ("Next", "Soñraki"),
                             ("Add", "Əlavə Et"), ("Ñ", "Ñ")))
        run("initdb", "-s", "en")
        run("build_tmdb", "-s", "en", "-t", "tr", "-i", str(legacy))
        run("snapshot_db", "-s", "en", "--name", "legacy")
        result = run("update", "-s", "en")
        assert result.exit_code == 0, result.output
        assert lookup("tr", "Close file") == ["Dosyayı kapat"]
        assert lookup("tr", "Next") == []
        assert lookup("tr", "Add") == []
        # The letter itself, which its source has too, stays.
        assert query(pg_connection, "SELECT text FROM en.targets WHERE lang = 'tr' "
                                    "AND text = 'Ñ'") == [("Ñ",)]

    def test_snapshot_kde_transcripts(self, run, tmp_path, pg_connection):
        """The 2019 database stored KDE transcripts with their translations:
        the translation before |/| is loaded (#3862)."""
        legacy = tmp_path / "legacy.po"
        legacy.write_text(po("sr", ("Items before %1", "Ставке пре %1"), ("Close file", "Затвори"),
                             ("Open file", "Отвори фајл")))
        run("initdb", "-s", "en")
        run("build_tmdb", "-s", "en", "-t", "sr", "-i", str(legacy))
        # As the 2019 database has them, which an import wouldn't store now:
        # a transcript, one that is nothing else, and one that comes to a
        # translation the snapshot has already.
        with pg_connection.cursor() as cursor:
            for source, text in (("Items before %1", "Ставке пре %1 б|/|Ставке $[ген %1]"),
                                 ("Close file", "|/|$[gen file]"),
                                 ("Open file", "Отвори фајл|/|$[x]")):
                cursor.execute("""INSERT INTO en.targets (sid, text, lang)
                    SELECT sid, %s, 'sr' FROM en.sources WHERE text = %s""", (text, source))
        pg_connection.commit()
        run("snapshot_db", "-s", "en", "--name", "legacy")
        result = run("update", "-s", "en")
        assert result.exit_code == 0, result.output
        assert sorted(lookup("sr", "Items before %1")) == ["Ставке пре %1", "Ставке пре %1 б"]
        assert lookup("sr", "Close file") == ["Затвори"]
        assert lookup("sr", "Open file") == ["Отвори фајл"]
        assert query(pg_connection, "SELECT count(*) FROM en.targets WHERE text LIKE '%|/|%'") \
            == [(0,)]

    def test_snapshot_transcript_checked_stripped(self, run, tmp_path, pg_connection):
        """A transcript's text isn't checked for foreign letters or measured
        for the index: only the translation before it is loaded."""
        import random
        letters = random.Random(1)
        noise = "".join(letters.choice("abcdefghijklmnopqrstuvwxyz ") for _ in range(9000))
        legacy = tmp_path / "legacy.po"
        legacy.write_text(po("tr", ("Close file", "Dosyayı kapat")))
        run("initdb", "-s", "en")
        run("build_tmdb", "-s", "en", "-t", "tr", "-i", str(legacy))
        run("snapshot_db", "-s", "en", "--name", "legacy")
        # Into the snapshot, which has no index to refuse them.
        with pg_connection.cursor() as cursor:
            for sid, (source, text) in enumerate((("Open file", "Dosyayı aç|/|$[ñ]"),
                                                  ("Save file", "Dosyayı kaydet|/|$[%s]" % noise)),
                                                 1000):
                cursor.execute("INSERT INTO _legacy_en.sources (sid, text, vector, length) "
                               "VALUES (%s, %s, to_tsvector('simple', %s), %s)",
                               (sid, source, source, len(source)))
                cursor.execute("INSERT INTO _legacy_en.targets (tid, sid, text, lang) "
                               "VALUES (%s, %s, %s, 'tr')", (sid, sid, text))
        pg_connection.commit()
        result = run("update", "-s", "en")
        assert result.exit_code == 0, result.output
        assert lookup("tr", "Open file") == ["Dosyayı aç"]
        assert lookup("tr", "Save file") == ["Dosyayı kaydet"]

    def test_snapshot_keeps_plural_forms(self, run, tmp_path, pg_connection):
        """A snapshot made since targets had plurals' forms loads them (#3351)."""
        legacy = tmp_path / "legacy.po"
        legacy.write_text(po("af", ("Open file", "Maak lêer oop"))
                          + '\nmsgid "%d file"\nmsgid_plural "%d files"\n'
                            'msgstr[0] "%d lêer"\nmsgstr[1] "%d lêers"\n')
        run("initdb", "-s", "en")
        run("build_tmdb", "-s", "en", "-t", "af", "-i", str(legacy))
        run("snapshot_db", "-s", "en", "--name", "legacy")
        result = run("update", "-s", "en")
        assert result.exit_code == 0, result.output
        forms = ["%d lêer", "%d lêers"]
        assert query(pg_connection, """SELECT text, forms, nplurals FROM en.targets
            WHERE forms IS NOT NULL ORDER BY text""") == [("%d lêer", forms, 2),
                                                          ("%d lêers", forms, 2)]

    def test_missing_snapshot_with_live_data(self, run, tmp_path, pg_connection):
        legacy = tmp_path / "legacy.po"
        legacy.write_text(po("af", ("Close file", "Maak lêer toe")))
        run("initdb", "-s", "en")
        run("build_tmdb", "-s", "en", "-t", "af", "-i", str(legacy))
        result = run("update", "-s", "en")
        assert result.exit_code == 1
        assert ("Snapshot _legacy_en doesn't exist: run snapshot_db -s en --name legacy first."
                in result.output)
        assert schemas(pg_connection) == {"en"}
        assert lookup("af", "Close file") == ["Maak lêer toe"]

    def test_empty_live_schema(self, run, pg_connection):
        run("initdb", "-s", "en")
        result = run("update", "-s", "en")
        assert result.exit_code == 0, result.output
        assert lookup("af", "Open file") == ["Maak lêer oop"]

    def test_unreadable_file(self, run, site, pg_connection):
        root, url = site
        write_gnome(root, "zu", ("Open file", "Vula ifayela"),
                    extra={"broken.zu.po": 'msgid "unterminated\n'})
        result = run("update", "-s", "en")
        assert result.exit_code == 0, result.output
        assert "Couldn't read 1 files:" in result.output
        assert "gnome-51/zu/broken.zu.po" in result.output
        assert lookup("zu", "Open file") == ["Vula ifayela"]

    def refuse(self, monkeypatch, source, error=None):
        """Make storing a unit with source fail as the database would."""
        from amagama.tmdb import TMDB
        add_list = TMDB.add_list

        def refusing(tmdb, units, *args, **kwargs):
            if any(unit["source"] == source for unit in units):
                raise error or ValueError("A string literal cannot contain NUL (0x00) characters.")
            return add_list(tmdb, units, *args, **kwargs)
        monkeypatch.setattr(TMDB, "add_list", refusing)

    def test_unstorable_file(self, run, site, pg_connection, monkeypatch):
        """A file whose units can't be stored is left out like one that
        can't be read, and the update goes on (#3848)."""
        root, url = site
        self.refuse(monkeypatch, "Delete file")
        write_gnome(root, "zu", ("Open file", "Vula ifayela"),
                    extra={"refused.zu.po": po("zu", ("Delete file", "Susa ifayela"))})
        result = run("update", "-s", "en")
        assert result.exit_code == 0, result.output
        assert "Couldn't read 1 files:" in result.output
        assert "refused.zu.po: ValueError: A string literal cannot contain NUL" in result.output
        assert "Swapped in 'en'" in result.output
        assert lookup("zu", "Open file") == ["Vula ifayela"]
        assert lookup("zu", "Delete file") == []
        assert query(pg_connection, "SELECT count(*) FROM en.imports "
                                    "WHERE filename LIKE '%refused%'") == [(0,)]

    def test_unstorable_piece(self, run, site, pg_connection, monkeypatch):
        """A file imported in pieces that fails on a later piece leaves
        nothing of its earlier ones."""
        from amagama.updater import formats
        root, url = site
        monkeypatch.setattr(formats, "PIECE_SIZE", 40)
        self.refuse(monkeypatch, "Delete file")
        write_gnome(root, "zu", ("Open file", "Vula ifayela"), extra={
            "pieces.zu.po": po("zu", ("Rename the folder", "Qamba kabusha ifolda"),
                               ("Move the folder", "Hambisa ifolda"),
                               ("Delete file", "Susa ifayela"))})
        result = run("update", "-s", "en")
        assert result.exit_code == 0, result.output
        assert "pieces.zu.po: ValueError" in result.output
        assert lookup("zu", "Open file") == ["Vula ifayela"]
        assert query(pg_connection, "SELECT count(*) FROM en.targets "
                                    "WHERE text LIKE '%ifolda%'") == [(0,)]
        # Nor the English its targets were the only translations of.
        assert query(pg_connection, "SELECT count(*) FROM en.sources "
                                    "WHERE text LIKE '%the folder'") == [(0,)]

    KEYED = [("worldedit.selection.cuboid.primary", "Eerste posisie gestel na %s."),
             ("worldedit.selection.cuboid.secondary", "Tweede posisie gestel na %s."),
             ("commands.wedit:blocks.changed", "%s blokke is verander."),
             ("commands.wedit:tool.bind.navwand", "Navigasiestaf gebind aan %s."),
             ("worldedit.undo.none", "Niks ontdoen nie.")]

    def test_keyed_po(self, run, site, pg_connection):
        """A PO file keyed by id, read as ordinary PO, is left out and named:
        its keys would be stored as the English (#3889)."""
        root, url = site
        write_gnome(root, "af", ("Open file", "Maak lêer oop"),
                    extra={"keyed.af.po": po("af", *self.KEYED)})
        result = run("update", "-s", "en")
        assert result.exit_code == 0, result.output
        assert "Couldn't read 1 files:" in result.output
        assert "keyed.af.po: PO keyed by id" in result.output
        assert lookup("af", "Open file") == ["Maak lêer oop"]
        assert query(pg_connection, "SELECT count(*) FROM en.sources "
                                    "WHERE text LIKE 'worldedit.%'") == [(0,)]

    def test_keyed_po_pieces(self, run, site, pg_connection, monkeypatch):
        """So is one read in pieces, by its first."""
        from amagama.updater import formats
        root, url = site
        monkeypatch.setattr(formats, "PIECE_SIZE", 500)
        write_gnome(root, "af", ("Open file", "Maak lêer oop"),
                    extra={"keyed.af.po": po("af", *self.KEYED * 4)})
        result = run("update", "-s", "en")
        assert result.exit_code == 0, result.output
        assert "keyed.af.po: PO keyed by id" in result.output
        assert query(pg_connection, "SELECT count(*) FROM en.sources "
                                    "WHERE text LIKE 'worldedit.%'") == [(0,)]

    def test_crowdin_in_context_file(self, run, site, pg_connection):
        """A file whose translations are mostly Crowdin's in-context
        placeholders is left out whole and named, an ordinary-looking entry
        too; one with a placeholder among translations keeps them, the
        crowdin check leaving out the placeholder (#4026)."""
        root, url = site
        write_gnome(root, "af", ("Open file", "Maak lêer oop"), extra={
            "incontext.af.po": po("af", ("Save", "crwdns1:0crwdne1:0"),
                                  ("Close", "crwdns2:0crwdne2:0"), ("Quit", "Verlaat")),
            "mostly.af.po": po("af", ("Print", "crwdns3:0crwdne3:0"), ("Undo", "Ontdoen"),
                               ("Redo", "Herdoen"))})
        result = run("update", "-s", "en")
        assert result.exit_code == 0, result.output
        assert "incontext.af.po: Crowdin in-context file: 2 of its 3 translations are " \
            "placeholders" in result.output
        assert lookup("af", "Quit") == []
        assert query(pg_connection, "SELECT count(*) FROM en.sources "
                                    "WHERE text IN ('Save', 'Close', 'Quit')") == [(0,)]
        assert lookup("af", "Undo") == ["Ontdoen"]
        assert query(pg_connection, "SELECT count(*) FROM en.targets "
                                    "WHERE text LIKE 'crwdns%'") == [(0,)]

    def test_unstorable_value(self, run, site, pg_connection, monkeypatch):
        """A value PostgreSQL won't take (DataError) is left out the same way."""
        import psycopg
        root, url = site
        self.refuse(monkeypatch, "Delete file", psycopg.DataError("value too long"))
        write_gnome(root, "zu", ("Open file", "Vula ifayela"),
                    extra={"refused.zu.po": po("zu", ("Delete file", "Susa ifayela"))})
        result = run("update", "-s", "en")
        assert result.exit_code == 0, result.output
        assert "refused.zu.po: DataError: value too long" in result.output

    def test_lost_connection_stops(self, run, site, pg_connection, monkeypatch):
        """A database that goes away still stops the update, before the swap."""
        import psycopg
        root, url = site
        self.refuse(monkeypatch, "Delete file", psycopg.OperationalError("server closed"))
        write_gnome(root, "zu", ("Open file", "Vula ifayela"),
                    extra={"refused.zu.po": po("zu", ("Delete file", "Susa ifayela"))})
        result = run("update", "-s", "en")
        assert result.exit_code == 1
        assert isinstance(result.exception, psycopg.OperationalError)
        assert "Swapped in" not in result.output
        assert schemas(pg_connection) == {"_build_en"}

    def test_unknown_language(self, run, site, pg_connection):
        root, url = site
        write_tarball(str(root / "backups/last/x!.tgz"),
                      {"x!/bash-5.2.x!.po": po("x!", ("Save file", "?"))})
        result = run("update", "-s", "en")
        assert result.exit_code == 0, result.output
        assert "Not language codes in tp, skipped: x! (not an ISO 639 code)" in result.output
        assert lookup("af", "Save file") == ["Stoor lêer"]

    def test_fetch_failure_leaves_live_data(self, run, site, pg_connection):
        root, url = site
        run("update", "-s", "en")
        (root / "languages/zu/gnome-51/ui.tar.gz").unlink()
        write_stats(root, af=2, zu=1)
        result = run("update", "-s", "en")
        assert result.exit_code == 1
        assert "404" in result.output
        assert lookup("af", "Open file") == ["Maak lêer oop"]
        assert schemas(pg_connection) == {"en"}

    def test_failed_block_rebuilt_from_last_fetch(self, run, site, pg_connection):
        root, url = site
        run("update", "-s", "en")
        (root / "languages/zu/gnome-51/ui.tar.gz").unlink()
        write_stats(root, af=2, zu=1)
        tarball = root / "backups/last/af.tgz"
        write_tarball(str(tarball), {"af/bash-5.2.af.po": po("af", ("Save file", "Stoor die lêer"))})
        mtime = os.stat(tarball).st_mtime + 10
        os.utime(tarball, (mtime, mtime))
        result = run("update", "-s", "en")
        assert result.exit_code == 1
        assert "Couldn't fetch 1 blocks:\n  gnome-51: " in result.output
        # GNOME from its last fetch; the Translation Project's change is in.
        assert lookup("af", "Open file") == ["Maak lêer oop"]
        assert lookup("af", "Save file") == ["Stoor die lêer"]
        assert schemas(pg_connection) == {"en", "_old_en"}

    def test_change_check_failure(self, run, site, pg_connection):
        """A block whose server can't say whether it changed is skipped too."""
        root, url = site
        run("update", "-s", "en")
        (root / "api/v1/releases/gnome-51/stats").unlink()
        result = run("update", "-s", "en")
        assert result.exit_code == 1
        assert "Nothing changed.\nCouldn't fetch 1 blocks:\n  gnome-51: " in result.output
        assert lookup("af", "Open file") == ["Maak lêer oop"]

    def test_never_fetched_block(self, run, tmp_path, site, pg_connection):
        root, url = site
        sources = tmp_path / "sources.toml"
        sources.write_text(sources.read_text()
                           + block("gone", "translationproject", base_url=url + "/missing/"))
        result = run("update", "-s", "en")
        assert result.exit_code == 1
        assert "Nothing to import from gone: it has never been fetched." in result.output
        assert lookup("af", "Save file") == ["Stoor lêer"]
        for _ in range(3):
            result = run("update", "-s", "en")
        assert "gone (4 runs in a row, since " in result.output

    def test_workers(self, run, pg_connection):
        result = run("update", "-s", "en", UPDATER_WORKERS=2)
        assert result.exit_code == 0, result.output
        assert "Imported 3 files: 3 units (0 skipped)." in result.output
        assert lookup("zu", "Open file") == ["Vula ifayela"]


def test_measured_source_language():
    """A source language among the targets isn't looked up into itself: that
    lookup is refused (#3905)."""
    from amagama import measure

    class TMDB:
        def __init__(self):
            self.pairs = set()

        def translate_unit(self, text, slang, tlang):
            assert slang != tlang
            self.pairs.add((slang, tlang))
    tmdb = TMDB()
    assert measure.lookup_times(tmdb, "de")["lookups"] == 24
    assert tmdb.pairs == {("de", "af"), ("de", "zu")}


def test_import_file_unknown_language(amagama, tmp_path):
    path = tmp_path / "x.po"
    path.write_text(po("x!", ("Save file", "?")))
    with amagama.app_context():
        assert pipeline.import_file(str(path), "en", "x!", "tp", None) == "unknown language x!"


def test_import_file_monolingual_without_template(amagama, tmp_path):
    """A monolingual file fetched before its block had a template is left
    out, not read alone with its ids as the English (#3902)."""
    path = tmp_path / "af.po"
    path.write_text(po("af", ("app.save", "Stoor"), ("app.open", "Maak oop")))
    with amagama.app_context():
        assert pipeline.import_file(str(path), "en", "af", "x", None, format="po-mono") == \
            pipeline.NO_TEMPLATE
        assert pipeline.import_file(str(path), "en", "af", "x", None, format="json") == \
            pipeline.NO_TEMPLATE


def block_rows(pg_connection, schema, block):
    """(source, target, lang, checks, file) of what block supplied in schema."""
    return sorted(query(pg_connection, """SELECT s.text, t.text, t.lang, t.checks, i.filename
        FROM {0}.targets t JOIN {0}.sources s ON s.sid = t.sid
        JOIN {0}.target_imports l ON l.tid = t.tid JOIN {0}.imports i ON i.iid = l.iid
        WHERE i.block = '{1}'""".format(schema, block)))


class TestCopyBlocks(object):

    def test_copied_as_imported(self, run, pg_connection):
        """A block copied from live into a new build is what importing its
        files again stored (#3599)."""
        assert run("update", "-s", "en").exit_code == 0
        live = block_rows(pg_connection, "en", "gnome-51")
        assert live
        app = amagama_server_factory()
        with app.app_context():
            app.tmdb.use_schemas(BUILD_PREFIX)
            app.tmdb.drop_db(["en"])
            app.tmdb.init_db(["en"])
            copied = app.tmdb.copy_blocks("en", ["gnome-51"])
        assert copied[0] == len({row[4] for row in live})
        assert block_rows(pg_connection, "_build_en", "gnome-51") == live
        # Only what was asked for.
        assert block_rows(pg_connection, "_build_en", "tp") == []

    def test_shared_with_the_build(self, run, pg_connection):
        """A target the build has already gets the copied block's link."""
        assert run("update", "-s", "en").exit_code == 0
        app = amagama_server_factory()
        with app.app_context():
            app.tmdb.use_schemas(BUILD_PREFIX)
            app.tmdb.drop_db(["en"])
            app.tmdb.init_db(["en"])
            app.tmdb.copy_blocks("en", ["gnome-51"])
            # Again: nothing new, but each import's links are there once.
            again = app.tmdb.copy_blocks("en", ["gnome-51"])
        assert again[1:3] == (0, 0)
        assert len(block_rows(pg_connection, "_build_en", "gnome-51")) == \
            2 * len(block_rows(pg_connection, "en", "gnome-51"))


class TestUnchangedCopied(object):
    """A rebuild copies the blocks unchanged since the live data was built
    from it, and imports the others (#3599)."""

    def changed_gnome(self, root):
        write_gnome(root, "af", ("Open file", "Maak lêer oop"), ("Close file", "Maak lêer toe"))
        write_stats(root, af=2, zu=1)

    def test_plural_forms_copied(self, run, site, pg_connection):
        """A copied plural keeps its forms (#3351)."""
        root, url = site
        write_tarball(str(root / "backups/last/af.tgz"), {"af/bash-5.2.af.po": po(
            "af", ("Save file", "Stoor lêer"))
            + '\nmsgid "%d file"\nmsgid_plural "%d files"\n'
              'msgstr[0] "%d lêer"\nmsgstr[1] "%d lêers"\n'})
        assert run("update", "-s", "en").exit_code == 0
        # The file has two units: the plural's second pair adds one, and
        # none is skipped.
        assert query(pg_connection, """SELECT units, skipped FROM en.imports
            WHERE block = 'tp'""") == [(3, 0)]
        plural = """SELECT text, forms, nplurals FROM en.targets
            WHERE forms IS NOT NULL ORDER BY text"""
        forms = ["%d lêer", "%d lêers"]
        assert query(pg_connection, plural) == [("%d lêer", forms, 2), ("%d lêers", forms, 2)]
        self.changed_gnome(root)
        result = run("update", "-s", "en")
        assert result.exit_code == 0, result.output
        assert "Copied 1 unchanged blocks" in result.output, result.output
        assert query(pg_connection, plural) == [("%d lêer", forms, 2), ("%d lêers", forms, 2)]

    def test_plural_conflicts_copied(self, run, site, pg_connection):
        """A copied block's plural conflicts are copied with it (#3940)."""
        root, url = site
        plural = '\nmsgid "%%d file"\nmsgid_plural "%%d files"\nmsgstr[0] "%%d lêer"\nmsgstr[1] "%s"\n'
        write_tarball(str(root / "backups/last/af.tgz"), {
            "af/bash-5.2.af.po": po("af", ("Save file", "Stoor lêer")) + plural % "%d lêers",
            "af/coreutils-9.5.af.po": po("af", ("Copy", "Kopieer")) + plural % "%d lêertjies"})
        result = run("update", "-s", "en")
        assert result.exit_code == 0, result.output
        line = "Plurals whose forms differ from those kept: 1 (languages: 1; see plural_conflicts)."
        assert line in result.output
        self.changed_gnome(root)
        result = run("update", "-s", "en")
        assert result.exit_code == 0, result.output
        assert "Copied 1 unchanged blocks" in result.output, result.output
        assert line in result.output
        # The copy's target and import, as the build numbered them.
        assert query(pg_connection, """SELECT i.block, t.text FROM en.plural_conflicts c
            JOIN en.targets t ON t.tid = c.tid JOIN en.imports i ON i.iid = c.iid""") == [
            ("tp", "%d lêer")]

    def test_copied_plural_meets_other_forms(self, run, site, pg_connection):
        """A copied plural whose target the build has already, with other
        forms, is recorded as a conflict (#3940)."""
        root, url = site
        write_tarball(str(root / "backups/last/af.tgz"), {"af/bash-5.2.af.po": po(
            "af", ("Save file", "Stoor lêer"))
            + '\nmsgid "%d file"\nmsgid_plural "%d files"\n'
              'msgstr[0] "%d lêer"\nmsgstr[1] "%d lêers"\n'})
        assert run("update", "-s", "en").exit_code == 0
        app = amagama_server_factory()
        with app.app_context():
            app.tmdb.use_schemas(BUILD_PREFIX)
            app.tmdb.drop_db(["en"])
            app.tmdb.init_db(["en"])
            app.tmdb.add_list([{"source": "%d file", "target": "%d lêer",
                                "forms": ["%d lêer", "%d lêertjies"], "nplurals": 2}],
                              "en", "af")
            app.tmdb.copy_blocks("en", ["tp"])
        assert query(pg_connection, """SELECT t.text, t.forms, c.forms FROM _build_en.plural_conflicts c
            JOIN _build_en.targets t ON t.tid = c.tid""") == [
            ("%d lêer", ["%d lêer", "%d lêertjies"], ["%d lêer", "%d lêers"])]

    def test_copied_conflict_not_blamed_for_kept_forms(self, run, site, tmp_path,
                                                       pg_connection):
        """The forms a target kept aren't put down to a copied import that live
        recorded as bringing others: forms equal to the build's are no
        conflict (#3940)."""
        root, url = site
        plural = '\nmsgid "%%d file"\nmsgid_plural "%%d files"\nmsgstr[0] "%%d lêer"\nmsgstr[1] "%s"\n'
        legacy = tmp_path / "legacy.po"
        legacy.write_text(po("af", ("Close file", "Maak lêer toe")) + plural % "%d lêers")
        run("initdb", "-s", "en")
        run("build_tmdb", "-s", "en", "-t", "af", "-i", str(legacy))
        run("snapshot_db", "-s", "en", "--name", "legacy")
        write_tarball(str(root / "backups/last/af.tgz"), {"af/bash-5.2.af.po": po(
            "af", ("Save file", "Stoor lêer")) + plural % "%d lêertjies"})
        result = run("update", "-s", "en")
        assert result.exit_code == 0, result.output
        # Live kept the snapshot's forms, and recorded tp's.
        assert query(pg_connection, """SELECT i.block, c.forms FROM en.plural_conflicts c
            JOIN en.imports i ON i.iid = c.iid""") == [("tp", ["%d lêer", "%d lêertjies"])]
        app = amagama_server_factory()
        with app.app_context():
            app.tmdb.use_schemas(BUILD_PREFIX)
            app.tmdb.drop_db(["en"])
            app.tmdb.init_db(["en"])
            app.tmdb.add_list([{"source": "%d file", "target": "%d lêer",
                                "forms": ["%d lêer", "%d lêertjies"], "nplurals": 2}],
                              "en", "af")
            app.tmdb.copy_blocks("en", ["tp"])
        assert query(pg_connection, "SELECT count(*) FROM _build_en.plural_conflicts") == [(0,)]

    def test_copied_conflict_needs_kept_forms(self, run, site, pg_connection):
        """A copied conflict isn't recorded against a target the build has
        with no forms (an ordinary translation): nothing differs (#3940)."""
        root, url = site
        plural = '\nmsgid "%%d file"\nmsgid_plural "%%d files"\nmsgstr[0] "%%d lêer"\nmsgstr[1] "%s"\n'
        write_tarball(str(root / "backups/last/af.tgz"), {
            "af/bash-5.2.af.po": po("af", ("Save file", "Stoor lêer")) + plural % "%d lêers",
            "af/coreutils-9.5.af.po": po("af", ("Copy", "Kopieer")) + plural % "%d lêertjies"})
        assert run("update", "-s", "en").exit_code == 0
        assert query(pg_connection, "SELECT count(*) FROM en.plural_conflicts") == [(1,)]
        app = amagama_server_factory()
        with app.app_context():
            app.tmdb.use_schemas(BUILD_PREFIX)
            app.tmdb.drop_db(["en"])
            app.tmdb.init_db(["en"])
            app.tmdb.add_list([{"source": "%d file", "target": "%d lêer"}], "en", "af")
            app.tmdb.copy_blocks("en", ["tp"])
        assert query(pg_connection, "SELECT count(*) FROM _build_en.plural_conflicts") == [(0,)]

    def test_copied_moved_to_their_script(self, run, site, pg_connection):
        """A copied block's targets in another script than their language's
        move too, as from live data built before they did (#3929)."""
        root, url = site
        write_gnome(root, "sat", *(OL_CHIKI + DEVANAGARI))
        write_stats(root, af=1, zu=1, sat=6)
        result = run("update", "-s", "en")
        assert "  sat -> sat_devanagari: 2" in result.output, result.output
        langs = "SELECT lang, COUNT(*) FROM en.targets WHERE lang LIKE 'sat%' GROUP BY 1 ORDER BY 1"
        assert query(pg_connection, langs) == [("sat", 4), ("sat_devanagari", 2)]
        query(pg_connection, "UPDATE en.targets SET lang = 'sat' WHERE lang = 'sat_devanagari' "
                             "RETURNING tid")
        write_tarball(str(root / "backups/last/af.tgz"),
                      {"af/bash-5.2.af.po": po("af", ("Save file", "Stoor lêer"), ("Close", "Sluit"))})
        result = run("update", "-s", "en")
        assert result.exit_code == 0, result.output
        assert "Copied 1 unchanged blocks" in result.output, result.output
        assert "  sat -> sat_devanagari: 2" in result.output, result.output
        assert query(pg_connection, langs) == [("sat", 4), ("sat_devanagari", 2)]

    def test_unchanged_copied(self, run, site, pg_connection):
        root, url = site
        assert run("update", "-s", "en").exit_code == 0
        before = block_rows(pg_connection, "en", "tp")
        self.changed_gnome(root)
        result = run("update", "-s", "en")
        assert result.exit_code == 0, result.output
        assert "Copied 1 unchanged blocks from the live data: 1 files" in result.output
        assert block_rows(pg_connection, "en", "tp") == before
        assert lookup("af", "Save file") == ["Stoor lêer"]
        assert lookup("af", "Close file") == ["Maak lêer toe"]
        # The next one copies from this build too.
        write_gnome(root, "af", ("Open file", "Maak lêer oop"))
        write_stats(root, af=1, zu=1)
        result = run("update", "-s", "en")
        assert "Copied 1 unchanged blocks" in result.output, result.output
        assert lookup("af", "Save file") == ["Stoor lêer"]

    def test_copied_in_statistics(self, run, site, tmp_path):
        """The statistics' rebuild record says what was copied, beside what was
        imported, so fewer files imported isn't a smaller memory."""
        root, url = site
        assert run("update", "-s", "en").exit_code == 0
        self.changed_gnome(root)
        assert run("update", "-s", "en").exit_code == 0
        with open(tmp_path / "cache" / "stats.json", encoding="utf-8") as f:
            rebuild = json.load(f)["sourceLanguages"]["en"]["rebuild"]
        assert (rebuild["copied_blocks"], rebuild["copied_files"], rebuild["copied_targets"],
                rebuild["files"]) == (1, 1, 1, 2)

    def test_measured(self, run, site, tmp_path):
        """Once swapped in, the lookups are timed and the schema measured, in
        the statistics' rebuild record (#3905)."""
        result = run("update", "-s", "en")
        assert result.exit_code == 0, result.output
        assert "Lookups: median " in result.output
        with open(tmp_path / "cache" / "stats.json", encoding="utf-8") as f:
            rebuild = json.load(f)["sourceLanguages"]["en"]["rebuild"]
        # The same 36 every time, so rebuilds compare.
        assert rebuild["lookups"] == 36
        assert 0 < rebuild["lookup_median_ms"] <= rebuild["lookup_slowest_ms"]
        assert 0 < rebuild["size_sources"] < rebuild["size_schema"]
        assert 0 < rebuild["size_targets"] < rebuild["size_schema"]

    def test_measuring_fails(self, run, site, tmp_path, monkeypatch):
        """A failure to measure is said, and the rebuild stays live."""
        import psycopg
        from amagama import measure

        def fail(tmdb, slang):
            raise psycopg.OperationalError("gone")
        monkeypatch.setattr(measure, "measure", fail)
        result = run("update", "-s", "en")
        assert result.exit_code == 0, result.output
        assert "Couldn't measure the lookups: gone" in result.output
        assert "Updated the statistics" in result.output
        assert lookup("zu", "Open file") == ["Vula ifayela"]

    def test_forced_imports_all(self, run, site):
        root, url = site
        assert run("update", "-s", "en").exit_code == 0
        result = run("update", "-s", "en", "--force")
        assert result.exit_code == 0, result.output
        assert "Copied" not in result.output

    def test_rollback_imports_all(self, run, site):
        """After a rollback the live data isn't what the record describes."""
        root, url = site
        assert run("update", "-s", "en").exit_code == 0
        self.changed_gnome(root)
        assert run("update", "-s", "en").exit_code == 0
        assert run("swap_db", "-s", "en", "--rollback").exit_code == 0
        write_gnome(root, "af", ("Open file", "Maak lêer oop"))
        write_stats(root, af=1, zu=1)
        result = run("update", "-s", "en")
        assert result.exit_code == 0, result.output
        assert "Swapped in 'en'" in result.output
        assert "Copied" not in result.output
        assert "Imported 3 files" in result.output

    def test_changed_exclude_imported(self, run, site, tmp_path):
        """So is one whose exclude changed, though its files didn't."""
        root, url = site
        assert run("update", "-s", "en").exit_code == 0
        sources = tmp_path / "sources.toml"
        sources.write_text(sources.read_text().replace(
            'name = "tp"', 'name = "tp"\nexclude = ["*/nothing.po"]'))
        self.changed_gnome(root)
        result = run("update", "-s", "en")
        assert result.exit_code == 0, result.output
        assert "Copied" not in result.output

    def test_long_text_copied(self, run, site, pg_connection):
        """Live, without unique indexes, can hold a target too long for the
        build's as it is; it's copied as an import would store it."""
        root, url = site
        assert run("update", "-s", "en").exit_code == 0
        long = "Lêer " * 2000
        with pg_connection.cursor() as cursor:
            # Linked as tp's targets are: live keeps their imports as one
            # combination (provenance).
            cursor.execute("""INSERT INTO en.targets (sid, text, lang, provenance)
                SELECT t.sid, %s, 'af', t.provenance FROM en.targets t
                JOIN en.provenance p ON p.id = t.provenance
                WHERE 'tp' = ANY(p.blocks) AND t.lang = 'af' LIMIT 1""", (long,))
        pg_connection.commit()
        self.changed_gnome(root)
        result = run("update", "-s", "en")
        assert result.exit_code == 0, result.output
        # tp's file, and its two targets: the short one and the long one.
        assert "Copied 1 unchanged blocks from the live data: 1 files, 2 targets." in result.output
        assert query(pg_connection, "SELECT count(*) FROM en.targets WHERE text = '%s'"
                     % long) == [(1,)]

    def test_unindexable_text_left_out(self, run, site, pg_connection):
        """Long text that doesn't compress enough for the index is left out of
        the copy, as an import leaves it out, instead of stopping it."""
        import random
        root, url = site
        assert run("update", "-s", "en").exit_code == 0
        letters = random.Random(1)
        noise = "".join(letters.choice("abcdefghijklmnopqrstuvwxyz ") for _ in range(9000))
        with pg_connection.cursor() as cursor:
            # Linked as tp's targets are: live keeps their imports as one
            # combination (provenance).
            cursor.execute("""INSERT INTO en.targets (sid, text, lang, provenance)
                SELECT t.sid, %s, 'af', t.provenance FROM en.targets t
                JOIN en.provenance p ON p.id = t.provenance
                WHERE 'tp' = ANY(p.blocks) AND t.lang = 'af' LIMIT 1""", (noise,))
        pg_connection.commit()
        self.changed_gnome(root)
        result = run("update", "-s", "en")
        assert result.exit_code == 0, result.output
        assert "Copied 1 unchanged blocks" in result.output
        assert query(pg_connection, "SELECT count(*) FROM en.targets WHERE length(text) = 9000") \
            == [(0,)]
        assert lookup("af", "Save file") == ["Stoor lêer"]

    def test_changed_importer_imports_all(self, run, site, monkeypatch):
        """Other code reading or checking files may store a block differently:
        nothing is copied from data built before it."""
        root, url = site
        assert run("update", "-s", "en").exit_code == 0
        monkeypatch.setattr(pipeline, "importer", lambda: "another version")
        self.changed_gnome(root)
        result = run("update", "-s", "en")
        assert result.exit_code == 0, result.output
        assert "Copied" not in result.output

    def test_importer_modules_listed(self):
        """Every amaGama module the import path imports is fingerprinted, or
        listed as one that doesn't change what it stores (#3964)."""
        import ast
        root = os.path.dirname(os.path.dirname(os.path.abspath(pipeline.__file__)))
        paths = [os.path.join(root, name) for name in pipeline.IMPORTER_MODULES] + [
            os.path.join(root, "updater", name)
            for name in os.listdir(os.path.join(root, "updater")) if name.endswith(".py")]
        imported = set()
        for path in paths:
            with open(path, encoding="utf-8") as f:
                tree = ast.parse(f.read())
            for node in ast.walk(tree):
                if isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                    if node.module == "amagama":
                        imported |= {alias.name for alias in node.names}
                    elif node.module.startswith("amagama."):
                        imported.add(node.module.split(".")[1])
        modules = {name + ".py" for name in imported
                   if os.path.isfile(os.path.join(root, name + ".py"))}
        assert modules
        assert modules <= set(pipeline.IMPORTER_MODULES) | set(pipeline.NOT_IMPORTER_MODULES)

    def test_importer_fingerprints_plurals(self, monkeypatch, tmp_path):
        """A change to a module that decides what's stored changes the
        fingerprint (#3964)."""
        before = pipeline.importer()
        real_open = open
        root = os.path.dirname(os.path.dirname(os.path.abspath(pipeline.__file__)))
        changed = os.path.join(root, "plurals.py")

        def fake_open(path, *args, **kwargs):
            if path == changed:
                copy = tmp_path / "plurals.py"
                with real_open(changed, "rb") as f:
                    copy.write_bytes(f.read() + b"# changed\n")
                return real_open(copy, *args, **kwargs)
            return real_open(path, *args, **kwargs)
        monkeypatch.setattr("builtins.open", fake_open)
        assert pipeline.importer() != before

    def test_changed_max_length_imports_all(self, run, site):
        root, url = site
        assert run("update", "-s", "en").exit_code == 0
        self.changed_gnome(root)
        result = run("update", "-s", "en", MAX_LENGTH=500)
        assert result.exit_code == 0, result.output
        assert "Copied" not in result.output

    def test_changed_settings_rebuild(self, run, site, tmp_path):
        """A setting changed with no upstream change rebuilds, fetching or not."""
        root, url = site
        assert run("update", "-s", "en").exit_code == 0
        sources = tmp_path / "sources.toml"
        sources.write_text(sources.read_text().replace(
            'name = "tp"', 'name = "tp"\nlicence = "GPL-3.0-or-later"'))
        result = run("update", "-s", "en")
        assert result.exit_code == 0, result.output
        assert "Swapped in 'en'" in result.output
        assert "Copied 1 unchanged blocks" in result.output

    def test_changed_settings_imported(self, run, site, tmp_path):
        """A block whose settings changed (its licence here) is imported."""
        root, url = site
        assert run("update", "-s", "en").exit_code == 0
        sources = tmp_path / "sources.toml"
        sources.write_text(sources.read_text().replace(
            'name = "tp"', 'name = "tp"\nlicence = "GPL-3.0-or-later"'))
        self.changed_gnome(root)
        result = run("update", "-s", "en")
        assert result.exit_code == 0, result.output
        assert "Copied" not in result.output


class TestCheckedOnce(object):
    """A rebuild checks only the targets it didn't copy with their check
    bits, and copies an unchanged snapshot instead of loading it (#3599)."""

    def checked_texts(self, monkeypatch):
        """The targets the checks' second pass reads, as they're read."""
        from amagama import unit_checks
        rows, seen = unit_checks._rows, []

        def spy(connection, schema, langs, styled=False, unchecked=False):
            for row in rows(connection, schema, langs, styled, unchecked):
                if unchecked:
                    seen.append(row[3])
                yield row
        monkeypatch.setattr(unit_checks, "_rows", spy)
        return seen

    def test_only_new_checked(self, run, site, pg_connection, monkeypatch):
        root, url = site
        assert run("update", "-s", "en").exit_code == 0
        write_gnome(root, "af", ("Open file", "Maak lêer oop"), ("Close file", "Maak lêer toe"))
        write_stats(root, af=2, zu=1)
        checked = self.checked_texts(monkeypatch)
        result = run("update", "-s", "en")
        assert result.exit_code == 0, result.output
        assert "Copied 1 unchanged blocks" in result.output
        assert "Maak lêer toe" in checked
        assert "Stoor lêer" not in checked
        assert query(pg_connection, "SELECT to_regclass('en.checked_before') IS NULL") == [(True,)]

    def test_shifted_measures_check_again(self, run, site, monkeypatch):
        """A language whose rare scripts or usual length moved has its copied
        targets checked again: their measure bits may no longer hold."""
        from amagama import unit_checks
        root, url = site
        assert run("update", "-s", "en").exit_code == 0
        write_gnome(root, "af", ("Open file", "Maak lêer oop"), ("Close file", "Maak lêer toe"))
        write_stats(root, af=2, zu=1)
        checked = self.checked_texts(monkeypatch)
        monkeypatch.setattr(unit_checks, "_shifted", lambda cursor, schema, checks: ["af"])
        result = run("update", "-s", "en")
        assert result.exit_code == 0, result.output
        assert "Copied 1 unchanged blocks" in result.output
        assert "Stoor lêer" in checked

    def test_weights_check_all(self, run, site, monkeypatch):
        """Suggesting weights needs every block's failures: all are checked."""
        root, url = site
        assert run("update", "-s", "en").exit_code == 0
        write_gnome(root, "af", ("Open file", "Maak lêer oop"), ("Close file", "Maak lêer toe"))
        write_stats(root, af=2, zu=1)
        checked = self.checked_texts(monkeypatch)
        result = run("update", "-s", "en", UNIT_CHECKS_SUGGEST_WEIGHTS=True)
        assert result.exit_code == 0, result.output
        assert "Copied 1 unchanged blocks" in result.output
        assert checked == []

    def test_snapshot_copied(self, run, tmp_path, site, pg_connection):
        root, url = site
        legacy = tmp_path / "legacy.po"
        legacy.write_text(po("af", ("Close the window", "Maak die venster toe")))
        run("initdb", "-s", "en")
        run("build_tmdb", "-s", "en", "-t", "af", "-i", str(legacy))
        run("snapshot_db", "-s", "en", "--name", "legacy")
        assert "Loaded legacy-2019" in run("update", "-s", "en").output
        write_gnome(root, "af", ("Open file", "Maak lêer oop"), ("Close file", "Maak lêer toe"))
        write_stats(root, af=2, zu=1)
        result = run("update", "-s", "en")
        assert result.exit_code == 0, result.output
        assert "Loaded legacy-2019" not in result.output
        assert "Copied 2 unchanged blocks" in result.output
        assert lookup("af", "Close the window") == ["Maak die venster toe"]


    def test_snapshot_made_again_loaded(self, run, tmp_path, site, pg_connection):
        """A snapshot made again, even with as many rows, is loaded again."""
        root, url = site
        legacy = tmp_path / "legacy.po"
        legacy.write_text(po("af", ("Close the window", "Maak die venster toe")))
        run("initdb", "-s", "en")
        run("build_tmdb", "-s", "en", "-t", "af", "-i", str(legacy))
        run("snapshot_db", "-s", "en", "--name", "legacy")
        assert run("update", "-s", "en").exit_code == 0
        with pg_connection.cursor() as cursor:
            cursor.execute("ALTER SCHEMA _legacy_en RENAME TO _legacy_en_was")
            cursor.execute("CREATE SCHEMA _legacy_en")
            for table in ("sources", "targets"):
                cursor.execute("CREATE TABLE _legacy_en.%s AS TABLE _legacy_en_was.%s"
                               % (table, table))
            cursor.execute("UPDATE _legacy_en.targets SET text = 'Sluit die venster'")
        pg_connection.commit()
        write_gnome(root, "af", ("Open file", "Maak lêer oop"), ("Close file", "Maak lêer toe"))
        write_stats(root, af=2, zu=1)
        result = run("update", "-s", "en")
        assert result.exit_code == 0, result.output
        assert "Loaded legacy-2019" in result.output
        assert lookup("af", "Close the window") == ["Sluit die venster"]


def test_repair_only_its_language(run, tmp_path, site, pg_connection):
    """A block's repair changes its language's targets as they are imported,
    and no other language's (#4181)."""
    _, url = site
    sources = tmp_path / "repair.toml"
    sources.write_text(
        block("legacy-2019", "snapshot", snapshot="legacy")
        + block("gnome-51", "damned-lies", release="gnome-51", base_url=url, max_age_days=0,
                licence="GPL-2.0-or-later")
        + 'repair = {af = {"lêer" = "LEER", "ifayela" = "X"}}\n', encoding="utf-8")
    assert run("update", "-s", "en", UPDATER_SOURCES=str(sources)).exit_code == 0
    targets = {(lang, target) for _, target, lang, _, _ in block_rows(pg_connection, "en", "gnome-51")}
    assert ("af", "Maak LEER oop") in targets
    assert ("zu", "Vula ifayela") in targets


def all_block_rows(pg_connection, schema):
    """block_rows() of every block schema has imports of."""
    blocks = [row[0] for row in query(pg_connection,
                                      "SELECT DISTINCT block FROM %s.imports" % schema)]
    return {block: block_rows(pg_connection, schema, block) for block in sorted(blocks)}


def test_build_only(run, tmp_path, pg_connection, monkeypatch):
    """--build-only builds as a rebuild does and stops before the swap: the
    live data, its rollback copy, the rebuild's records and the statistics
    are as they were; --workers reaches the import (#4195)."""
    assert run("update", "-s", "en").exit_code == 0
    assert run("update", "-s", "en", "--force").exit_code == 0
    assert {"en", "_old_en"} <= schemas(pg_connection)
    live = all_block_rows(pg_connection, "en")
    old = all_block_rows(pg_connection, "_old_en")
    assert {"gnome-51", "tp"} <= set(live)
    cache = tmp_path / "cache"
    record = (cache / ".built-en").read_text()
    stats_file = cache / "stats.json"
    stats_before = stats_file.read_bytes() if stats_file.exists() else None
    workers = []
    import_files = pipeline.import_files

    def spied(tasks, count, *args, **kwargs):
        workers.append(count)
        return import_files(tasks, count, *args, **kwargs)
    monkeypatch.setattr(pipeline, "import_files", spied)
    result = run("update", "-s", "en", "--build-only", "--force", "--workers", "2")
    assert result.exit_code == 0, result.output
    # The setting says 1; the option's 2 reached the import.
    assert workers and set(workers) == {2}
    assert "Built 'en' as _build_en; not swapped in (--build-only)." in result.output
    assert "Swapped in" not in result.output
    assert {"en", "_old_en", "_build_en"} <= schemas(pg_connection)
    assert all_block_rows(pg_connection, "en") == live
    assert all_block_rows(pg_connection, "_old_en") == old
    assert all_block_rows(pg_connection, "_build_en") == live
    assert (cache / ".built-en").read_text() == record
    assert not (cache / ".rebuild-en").exists()
    assert (stats_file.read_bytes() if stats_file.exists() else None) == stats_before
