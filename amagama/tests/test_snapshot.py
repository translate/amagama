#
# Copyright (C) amaGama contributors.
#
# This file is part of amaGama. It is distributed under the GPL3 or
# later license. See the LICENSE file for a copy of the license and
# the AUTHORS.md file for copyright and authorship information.


import random
import string
import time

import pytest
from click.testing import CliRunner

from amagama.application import amagama_server_factory
from amagama.cli import manage


PO_FILE = '''msgid ""
msgstr "Content-Type: text/plain; charset=UTF-8\\n"

msgid "%s"
msgstr "%s"
'''


@pytest.fixture
def run(amagama_config):
    runner = CliRunner()

    def run(*args, input=None):
        return runner.invoke(manage, args, input=input)
    return run


@pytest.fixture
def load(run, tmp_path):
    def load(lang, source, target, *options):
        path = tmp_path / ('%s.po' % lang)
        path.write_text(PO_FILE % (source, target), encoding='utf-8')
        result = run('build_tmdb', '-s', 'en', '-t', lang, '-i', str(path), *options)
        assert result.exit_code == 0, result.output
    return load


@pytest.fixture
def live(run, load):
    """A deployed live schema, as the migrated server has."""
    run('initdb', '-s', 'en')
    load('af', 'Open file', 'Maak lêer oop')
    load('zu', 'Open file', 'Vula ifayela')
    run('deploy_db', input='y\n')


def query(pg_connection, sql):
    with pg_connection.cursor() as cursor:
        cursor.execute(sql)
        rows = cursor.fetchall()
    pg_connection.commit()
    return rows


def lookup(client, lang, source):
    response = client.get('/api/v1/en/%s/unit/%s' % (lang, source))
    return [c['target'] for c in response.get_json()]


class TestSnapshot(object):

    def test_snapshot_is_not_served(self, run, live):
        result = run('snapshot_db', '-s', 'en', '--name', 'legacy')
        assert result.exit_code == 0, result.output
        assert "Saved 'en' as _legacy_en: 1 sources, 2 targets." in result.output
        app = amagama_server_factory()
        with app.test_client() as client:
            languages = client.get('/api/v1/languages/').get_json()
        assert languages['sourceLanguages'] == ['en']

    def test_snapshot_exists(self, run, live):
        run('snapshot_db', '-s', 'en', '--name', 'legacy')
        result = run('snapshot_db', '-s', 'en', '--name', 'legacy')
        assert result.exit_code == 1
        assert "Schema _legacy_en already exists." in result.output

    def test_snapshot_needs_live_schema(self, run):
        result = run('snapshot_db', '-s', 'en', '--name', 'legacy')
        assert result.exit_code == 1
        assert "Schema en doesn't exist." in result.output

    @pytest.mark.parametrize('name', ['build', 'old', 'Legacy', 'legacy-2019'])
    def test_snapshot_name(self, run, name):
        result = run('snapshot_db', '-s', 'en', '--name', name)
        assert result.exit_code == 2
        assert "use lower-case letters and digits" in result.output


class TestLoadSnapshot(object):

    def test_rebuild_with_snapshot(self, run, load, live, pg_connection):
        run('snapshot_db', '-s', 'en', '--name', 'legacy')
        run('initdb', '-s', 'en', '--build')
        result = run('load_snapshot', '-s', 'en', '--name', 'legacy', '--block', 'legacy-2019')
        assert result.exit_code == 0, result.output
        assert ("Loaded _legacy_en into _build_en: 1 sources (0 skipped), "
                "2 targets (0 skipped).") in result.output
        assert query(pg_connection, "SELECT sid, text FROM _build_en.sources") == \
            query(pg_connection, "SELECT sid, text FROM en.sources")
        assert query(pg_connection, """SELECT block, filename, checksum, lang, units, skipped
            FROM _build_en.imports ORDER BY lang""") == [
            ('legacy-2019', '_legacy_en', None, 'af', 1, 0),
            ('legacy-2019', '_legacy_en', None, 'zu', 1, 0)]

        # New imports add to it and dedupe against it.
        load('af', 'Open file', 'Maak lêer oop', '--build')
        load('af', 'Save file', 'Stoor lêer', '--build')
        assert query(pg_connection, "SELECT COUNT(*) FROM _build_en.targets") == [(3,)]
        run('deploy_db', '--build', input='y\n')
        run('swap_db', '-s', 'en')
        app = amagama_server_factory()
        with app.test_client() as client:
            assert lookup(client, 'zu', 'Open file') == ['Vula ifayela']
            assert lookup(client, 'af', 'Save file') == ['Stoor lêer']

    def test_rebuild_keeps_import_order(self, run, load):
        # Imported longest first; deploy_db clusters the live schema, and so
        # the snapshot, shortest first.
        targets = ['Löschen', 'Entfernen', 'Ausradieren', 'Tilgen', 'Lösche', 'Slet', 'Del']
        run('initdb', '-s', 'en')
        for target in targets:
            load('de', 'Delete', target)
        run('deploy_db', input='y\n')
        run('snapshot_db', '-s', 'en', '--name', 'legacy')
        run('initdb', '-s', 'en', '--build')
        result = run('load_snapshot', '-s', 'en', '--name', 'legacy', '--block', 'legacy-2019')
        assert result.exit_code == 0, result.output
        load('de', 'Delete', 'Entferne', '--build')
        run('deploy_db', '--build', input='y\n')
        run('swap_db', '-s', 'en')
        app = amagama_server_factory()
        with app.test_client() as client:
            assert lookup(client, 'de', 'Delete') == targets[:5]

    def test_imports_without_accelerators(self, run, load, pg_connection):
        """A file's translations are stored without their accelerator (#4009)."""
        run('initdb', '-s', 'en')
        load('af', '_Open the file', 'Maak die lêer _oop')
        load('ja', '&File', 'ファイル(&F)')
        assert query(pg_connection, "SELECT text FROM en.targets ORDER BY text") == [
            ('Maak die lêer oop',), ('ファイル',)]

    def test_loads_without_accelerators(self, run, live, pg_connection):
        """A snapshot's targets are loaded without their accelerator, as a
        file's are; one that is then another of its source's is dropped, and
        the snapshot keeps them as they were (#4009)."""
        # "Open file" has no accelerator: only LibreOffice's ~ goes. The live
        # fixture has 'Maak lêer oop' and 'Vula ifayela' already.
        with pg_connection.cursor() as cursor:
            cursor.execute("""INSERT INTO en.targets (sid, text, lang)
                SELECT sid, t, l FROM en.sources, (VALUES ('Maak lêer o~op', 'af'),
                    ('V~ula ifayela', 'zu'), ('B~ula faele', 'st'), ('Bula ~faele', 'st'),
                    ('Bula ~faele', 'nso'), ('R&D', 'xh'), ('Vula i_fayela', 'xh'))
                AS v (t, l) WHERE text = 'Open file'""")
            # A plural's forms too.
            cursor.execute("""INSERT INTO en.targets (sid, text, lang, forms, nplurals)
                SELECT sid, 'Vula ~fayela', 'ss', ARRAY['Vula ~fayela', 'Vula ~tifayela'], 2
                FROM en.sources WHERE text = 'Open file'""")
        pg_connection.commit()
        run('snapshot_db', '-s', 'en', '--name', 'legacy')
        run('initdb', '-s', 'en', '--build')
        result = run('load_snapshot', '-s', 'en', '--name', 'legacy')
        assert result.exit_code == 0, result.output
        # Another target's text now: dropped; two that became one: one kept.
        assert query(pg_connection, """SELECT lang, text FROM _build_en.targets
            ORDER BY lang, text""") == [
            ('af', 'Maak lêer oop'), ('nso', 'Bula faele'), ('ss', 'Vula fayela'),
            ('st', 'Bula faele'), ('xh', 'R&D'), ('xh', 'Vula i_fayela'), ('zu', 'Vula ifayela')]
        assert query(pg_connection, """SELECT forms FROM _build_en.targets
            WHERE lang = 'ss'""") == [(['Vula fayela', 'Vula tifayela'],)]
        assert query(pg_connection, """SELECT lang, units FROM _build_en.imports
            ORDER BY lang""") == [('af', 1), ('nso', 1), ('ss', 1), ('st', 1), ('xh', 2),
                                  ('zu', 1)]
        assert ('zu', 'V~ula ifayela') in query(
            pg_connection, "SELECT lang, text FROM _legacy_en.targets")

    def test_strips_onto_a_changing_target(self, run, live, pg_connection):
        """A target stripped to another's old text, which is stripped too,
        loads: the unique index doesn't refuse it mid-update (#4046)."""
        with pg_connection.cursor() as cursor:
            # The pair both ways round: whichever order the update takes the
            # rows in, one pair writes onto the other's old text first.
            for source, pair in (('_Find', ('_Traži (&T)', '_Traži')),
                                 ('_Search', ('_Traži', '_Traži (&T)'))):
                cursor.execute("""INSERT INTO en.sources (text, vector, length)
                    VALUES (%s, TO_TSVECTOR('english', %s), %s) RETURNING sid""",
                               (source, source, len(source)))
                sid = cursor.fetchone()[0]
                for text in pair:
                    cursor.execute("""INSERT INTO en.targets (sid, text, lang)
                        VALUES (%s, %s, 'hr')""", (sid, text))
        pg_connection.commit()
        run('snapshot_db', '-s', 'en', '--name', 'legacy')
        run('initdb', '-s', 'en', '--build')
        result = run('load_snapshot', '-s', 'en', '--name', 'legacy')
        assert result.exit_code == 0, result.output
        assert query(pg_connection, """SELECT text FROM _build_en.targets
            WHERE lang = 'hr' ORDER BY text""") == [
            ('Traži',), ('Traži',), ('_Traži',), ('_Traži',)]
        # The unique index is back, as it was.
        assert query(pg_connection, """SELECT indexdef LIKE '%UNIQUE%(sid, text, lang)%'
            FROM pg_indexes WHERE schemaname = '_build_en'
            AND indexname = 'targets_unique_idx'""") == [(True,)]

    def test_strips_many_accelerators_quickly(self, run, live, pg_connection):
        """Stripping is set-based: tens of thousands of targets take seconds,
        not the quadratic hours Legacy OSS's 1.5 million took (#4044)."""
        with pg_connection.cursor() as cursor:
            cursor.execute("""INSERT INTO en.targets (sid, text, lang)
                SELECT sid, 'V~ula ' || n, 'zu' FROM en.sources, generate_series(1, 40000) n
                WHERE text = 'Open file'""")
            # Alike once stripped: one of each pair stays.
            cursor.execute("""INSERT INTO en.targets (sid, text, lang)
                SELECT sid, 'Vu~la ' || n, 'zu' FROM en.sources, generate_series(1, 100) n
                WHERE text = 'Open file'""")
        pg_connection.commit()
        run('snapshot_db', '-s', 'en', '--name', 'legacy')
        run('initdb', '-s', 'en', '--build')
        start = time.monotonic()
        result = run('load_snapshot', '-s', 'en', '--name', 'legacy')
        elapsed = time.monotonic() - start
        assert result.exit_code == 0, result.output
        assert elapsed < 30, elapsed
        assert query(pg_connection, """SELECT count(*), count(DISTINCT text)
            FROM _build_en.targets WHERE lang = 'zu' AND text ~ '^Vula [0-9]+$'""") == [
            (40000, 40000)]
        assert query(pg_connection, """SELECT count(*) FROM _build_en.targets
            WHERE lang = 'zu' AND text LIKE '%~%'""") == [(0,)]

    def test_skips_text_imports_refuse(self, run, live, pg_connection):
        # Random text can't compress into an index entry.
        def random_text(length):
            return ''.join(random.choice(string.ascii_letters) for _ in range(length))
        insert_source = """INSERT INTO en.sources (text, vector, length)
            VALUES (%(t)s, TO_TSVECTOR('english', %(t)s), LENGTH(%(t)s)) RETURNING sid"""
        with pg_connection.cursor() as cursor:
            # Over MAX_LENGTH: skipped with its target.
            cursor.execute(insert_source, {'t': 'Short' + ' word' * 999})
            cursor.execute("INSERT INTO en.targets (sid, text, lang) VALUES (%s, 'Kort', 'af')",
                           (cursor.fetchone()[0],))
            # Long but indexable: kept.
            cursor.execute(insert_source, {'t': random_text(1500)})
            cursor.execute("INSERT INTO en.targets (sid, text, lang) VALUES (%s, 'Lank', 'af')",
                           (cursor.fetchone()[0],))
            # Too long to index: skipped.
            cursor.execute("""INSERT INTO en.targets (sid, text, lang)
                SELECT sid, %s, 'zu' FROM en.sources WHERE text = 'Open file'""",
                           (random_text(9000),))
            # Long but compressible: kept.
            cursor.execute("""INSERT INTO en.targets (sid, text, lang)
                SELECT sid, %s, 'xh' FROM en.sources WHERE text = 'Open file'""",
                           ('Vula ' * 300,))
        pg_connection.commit()
        run('snapshot_db', '-s', 'en', '--name', 'legacy')
        run('initdb', '-s', 'en', '--build')
        result = run('load_snapshot', '-s', 'en', '--name', 'legacy')
        assert result.exit_code == 0, result.output
        assert ("Loaded _legacy_en into _build_en: 2 sources (1 skipped), "
                "4 targets (2 skipped).") in result.output
        assert query(pg_connection, """SELECT lang, units, skipped FROM _build_en.imports
            ORDER BY lang""") == [('af', 2, 1), ('xh', 1, 0), ('zu', 1, 1)]

    def test_skips_short_text_too_many_bytes_to_index(self, run, live, pg_connection):
        # Under 1000 characters, but about 3000 bytes that don't compress.
        random.seed(1)
        source = ''.join(chr(random.randint(0x4e00, 0x9fff)) for _ in range(999))
        target = ''.join(chr(random.randint(0x4e00, 0x9fff)) for _ in range(999))
        with pg_connection.cursor() as cursor:
            cursor.execute("""INSERT INTO en.sources (text, vector, length)
                VALUES (%(t)s, TO_TSVECTOR('english', %(t)s), 999)""", {'t': source})
            cursor.execute("""INSERT INTO en.targets (sid, text, lang)
                SELECT sid, %s, 'zu' FROM en.sources WHERE text = 'Open file'""",
                           (target,))
        pg_connection.commit()
        run('snapshot_db', '-s', 'en', '--name', 'legacy')
        run('initdb', '-s', 'en', '--build')
        result = run('load_snapshot', '-s', 'en', '--name', 'legacy')
        assert result.exit_code == 0, result.output
        assert ("Loaded _legacy_en into _build_en: 1 sources (1 skipped), "
                "2 targets (1 skipped).") in result.output

    def test_needs_snapshot(self, run, live):
        run('initdb', '-s', 'en', '--build')
        result = run('load_snapshot', '-s', 'en', '--name', 'legacy')
        assert result.exit_code == 1
        assert "Schema _legacy_en doesn't exist." in result.output

    def test_needs_empty_build(self, run, load, live):
        run('snapshot_db', '-s', 'en', '--name', 'legacy')
        run('initdb', '-s', 'en', '--build')
        load('af', 'Save file', 'Stoor lêer', '--build')
        result = run('load_snapshot', '-s', 'en', '--name', 'legacy')
        assert result.exit_code == 1
        assert "Schema _build_en isn't empty." in result.output

    def test_not_after_deploy(self, run, live):
        run('snapshot_db', '-s', 'en', '--name', 'legacy')
        run('initdb', '-s', 'en', '--build')
        run('deploy_db', '--build', input='y\n')
        result = run('load_snapshot', '-s', 'en', '--name', 'legacy')
        assert result.exit_code == 1
        assert "Schema _build_en was deployed; load snapshots before deploy_db." in result.output

    def test_skips_codes_that_are_not_languages(self, run, live, pg_connection):
        # The 2019 database stored some directory names and countries' codes as languages.
        with pg_connection.cursor() as cursor:
            for lang in ('po', 'mac', 'bad', 'ber', 'gr'):
                cursor.execute("""INSERT INTO en.targets (sid, text, lang)
                    SELECT sid, 'x', %s FROM en.sources WHERE text = 'Open file'""", (lang,))
        pg_connection.commit()
        run('snapshot_db', '-s', 'en', '--name', 'legacy')
        run('initdb', '-s', 'en', '--build')
        result = run('load_snapshot', '-s', 'en', '--name', 'legacy')
        assert result.exit_code == 0, result.output
        assert ("Loaded _legacy_en into _build_en: 1 sources (0 skipped), "
                "4 targets (3 skipped).") in result.output
        assert ("Not language codes, skipped: "
                "bad (a directory name, though the Banda languages' code; 1 targets), "
                "mac (a directory name, though Macedonian's bibliographic code; 1 targets), "
                "po (not an ISO 639 code; 1 targets)") in result.output
        # A country's code is its language's; a collective code is kept.
        assert query(pg_connection, "SELECT DISTINCT lang FROM _build_en.targets ORDER BY lang") \
            == [('af',), ('ber',), ('el',), ('zu',)]
        assert query(pg_connection, """SELECT lang, units FROM _build_en.imports
            ORDER BY lang""") == [('af', 1), ('ber', 1), ('el', 1), ('zu', 1)]

    def test_stores_codes_lookups_use(self, run, live, pg_connection):
        # The 2019 database stored some languages under ISO 639-2 or retired
        # codes, which no lookup reached (#3930).
        with pg_connection.cursor() as cursor:
            for lang, text in (('fry', 'Triem iepen'), ('kor', 'Pad openen'), ('iw', 'x'),
                               ('zul', 'Vula ifayela'), ('sr_latin', 'Otvori'),
                               ('oci_aranes', 'y'), ('spa_es', 'Abrir archivo'),
                               ('pt_br', 'Abrir arquivo'), ('cmn_hans', '打开文件'),
                               ('gom', 'Fail ugdi'), ('roa_tara', 'Apre'),
                               ('sat_olchiki', 'ᱨᱮᱫ'), ('sr_ije', 'Otvori datoteku'),
                               ('bn_bd', 'ফাইল খুলুন'), ('zh_hant', '開啟檔案')):
                cursor.execute("""INSERT INTO en.targets (sid, text, lang)
                    SELECT sid, %s, %s FROM en.sources WHERE text = 'Open file'""",
                    (text, lang))
        pg_connection.commit()
        run('snapshot_db', '-s', 'en', '--name', 'legacy')
        run('initdb', '-s', 'en', '--build')
        result = run('load_snapshot', '-s', 'en', '--name', 'legacy')
        assert result.exit_code == 0, result.output
        # zul's translation is zu's already: one target.
        assert query(pg_connection, """SELECT lang, text FROM _build_en.targets
            ORDER BY lang, text""") == [
            ('af', 'Maak lêer oop'), ('bn', 'ফাইল খুলুন'), ('es', 'Abrir archivo'),
            ('fy', 'Triem iepen'), ('he', 'x'), ('ko', 'Pad openen'),
            ('kok_latin', 'Fail ugdi'), ('nap_tara', 'Apre'), ('oc_aranes', 'y'),
            ('pt_br', 'Abrir arquivo'), ('sat', 'ᱨᱮᱫ'), ('sr_ijekavian', 'Otvori datoteku'),
            ('sr_latin', 'Otvori'), ('zh_cn', '打开文件'), ('zh_tw', '開啟檔案'),
            ('zu', 'Vula ifayela')]
        assert query(pg_connection, """SELECT lang, units, skipped FROM _build_en.imports
            ORDER BY lang""") == [
            ('af', 1, 0), ('bn', 1, 0), ('es', 1, 0), ('fy', 1, 0), ('he', 1, 0),
            ('ko', 1, 0), ('kok_latin', 1, 0), ('nap_tara', 1, 0), ('oc_aranes', 1, 0),
            ('pt_br', 1, 0), ('sat', 1, 0), ('sr_ijekavian', 1, 0), ('sr_latin', 1, 0),
            ('zh_cn', 1, 0), ('zh_tw', 1, 0), ('zu', 1, 1)]
        run('swap_db', '-s', 'en')
        app = amagama_server_factory()
        with app.test_client() as client:
            assert lookup(client, 'fy', 'Open file') == ['Triem iepen']
            assert lookup(client, 'fry', 'Open file') == ['Triem iepen']
            assert lookup(client, 'ko', 'Open file') == ['Pad openen']
            assert lookup(client, 'es_ES', 'Open file') == ['Abrir archivo']
            assert lookup(client, 'zh_CN', 'Open file') == ['打开文件']
            assert lookup(client, 'gom', 'Open file') == ['Fail ugdi']
            assert lookup(client, 'sat-Olck', 'Open file') == ['ᱨᱮᱫ']
            assert lookup(client, 'bn_BD', 'Open file') == ['ফাইল খুলুন']
            assert lookup(client, 'zh-Hant', 'Open file') == ['開啟檔案']
