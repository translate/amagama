#
# Copyright (C) amaGama contributors.
#
# This file is part of amaGama. It is distributed under the GPL3 or
# later license. See the LICENSE file for a copy of the license and
# the AUTHORS.md file for copyright and authorship information.


import random
import string

import pytest

from amagama import tmdb
# fixtures:
# from amagama.tests.conftest import amagama


@pytest.mark.parametrize("code, table", [
    ("af", "af"),
    ("es_ES", "es"),
    ("pt_BR", "pt_br"),
    ("pt-BR", "pt_br"),
    ("zh-Hans", "zh_cn"),
    ("iw", "he"),
    ("sr", "sr"),
    ("sr@latin", "sr_latin"),
    ("sr_RS@latin", "sr_latin"),
    ("sr-Latn", "sr_latin"),
    ("ca@valencia", "ca_valencia"),
    ("ca_ES@valencia", "ca_valencia"),
    ("ca-ES-valencia", "ca_valencia"),
    ("ca-valencia", "ca_valencia"),
    ("tr@crh", "tr_crh"),
    ("arg", "an"),
    ("deu", "de"),
    # English regions are targets; en_US is the source's English.
    ("en_GB", "en_gb"),
    ("en-AU", "en_au"),
    ("en_CA", "en_ca"),
    ("en_IN", "en_in"),
    ("en_US", "en"),
    ("en-US", "en"),
    ("en", "en"),
    # Bengali's regions are targets but Bangladesh's, which is bn (#3928).
    ("bn_BD", "bn"),
    ("bn-BD", "bn"),
    ("bn_IN", "bn_in"),
    ("bn", "bn"),
    ("x!", None),
    ("sr@lat\u0131n", None),
    ("\u212aa", None),
    ("", None),
])
def test_lang_to_table(code, table):
    assert tmdb.lang_to_table(code) == table


class TestTMDB(object):

    def test_initdb(self, amagama):
        with amagama.app_context():
            amagama.tmdb.init_db(['en'])
        with amagama.app_context():
            amagama.tmdb.init_db(['fr'])
        with amagama.app_context():
            amagama.tmdb.init_db(['en', 'de'])
        assert sorted(amagama.tmdb.source_langs) == ['de', 'en', 'fr']

    def test_dropdb(self, amagama):
        with amagama.app_context():
            amagama.tmdb.init_db(['en'])
            amagama.tmdb.drop_db(['en'])
        assert sorted(amagama.tmdb.source_langs) == []

    def test_add_store(self, amagama):
        with amagama.app_context():
            # Empty store:
            amagama.tmdb.add_test_unit('Network', 'Netwerk', "en", "en")
            targets = amagama.tmdb.available_languages['targetLanguages']
            assert targets == []

    def test_surrogate_pairs_joined(self, amagama):
        """Android's reader leaves "\\uD83D\\uDC8E" as two surrogates."""
        from translate.storage.aresource import AndroidResourceFile
        from amagama.updater.pairing import paired_store

        def android(strings):
            store = AndroidResourceFile()
            store.parse(('<resources>%s</resources>' % "".join(
                '<string name="%s">%s</string>' % item for item in strings.items())).encode())
            return store
        english = android({"gem": "Claim \\uD83D\\uDC8E", "half": "Half \\uD83D"})
        spanish = android({"gem": "Reclama \\uD83D\\uDC8E", "half": "Medio \\uD83D"})
        with amagama.app_context():
            assert amagama.tmdb.add_store(paired_store(spanish, english), 'en', 'es') == 1
            assert [r['target'] for r in amagama.tmdb.translate_unit('Claim 💎', 'en', 'es')] \
                == ['Reclama 💎']

    def test_add_empty_store(self, amagama):
        from translate.storage.po import pofile
        with amagama.app_context():
            assert amagama.tmdb.add_store(pofile(), 'en', 'af') == 0

    @pytest.mark.parametrize("long_field", ["source", "target"])
    def test_too_long_for_index_skipped(self, amagama, monkeypatch, long_field):
        """Text PostgreSQL can't index is skipped, not an error."""
        # Past the estimate, so only PostgreSQL decides.
        monkeypatch.setattr(tmdb.TMDB, "_indexable_string", staticmethod(lambda s: True))
        rng = random.Random(1)
        text = "".join(rng.choice(string.ascii_letters) for _ in range(6000))
        long_unit = {"source": "Long", "target": "Lank"}
        long_unit[long_field] = text
        with amagama.app_context():
            added = amagama.tmdb.add_list(
                [long_unit, {"source": "Network", "target": "Netwerk"}], "en", "af")
            assert added == 1
            assert [r["target"] for r in amagama.tmdb.translate_unit("Network", "en", "af")] \
                == ["Netwerk"]

    def test_get_sid_not_cached(self, amagama):
        with amagama.app_context():
            amagama.tmdb.add_test_unit('Network', 'Netwerk')
            amagama.cache.clear()
            cursor = amagama.tmdb.get_cursor(amagama.tmdb.schema('en'))
            unit = {'source': 'Network', 'source_lang': 'en'}
            sid = amagama.tmdb.get_sid(unit, cursor)
            key = tmdb.build_cache_key('Network', amagama.tmdb.schema('en'))
            assert amagama.cache.get(key) == sid

    def test_get_sid_missing(self, amagama):
        with amagama.app_context():
            cursor = amagama.tmdb.get_cursor(amagama.tmdb.schema('en'))
            with pytest.raises(Exception, match="sid not found"):
                amagama.tmdb.get_sid({'source': 'Network', 'source_lang': 'en'}, cursor)

    def test_variants_apart(self, amagama):
        with amagama.app_context():
            amagama.tmdb.add_test_unit('Network', 'Мрежа', 'en', 'sr')
            amagama.tmdb.add_test_unit('Network', 'Mreža', 'en', 'sr@latin')
            assert [r['target'] for r in amagama.tmdb.translate_unit('Network', 'en', 'sr')] \
                == ['Мрежа']
            assert [r['target'] for r in amagama.tmdb.translate_unit('Network', 'en', 'sr-Latn')] \
                == ['Mreža']

    def test_listed_variants(self, amagama):
        """Each code the language list gives looks up its own translations,
        though lang_to_table() reads sr_latin as sr, en_pirate as en and
        sr_ijekavian as nothing (#3927)."""
        with amagama.app_context():
            amagama.tmdb.add_test_unit('Network', 'Мрежа', 'en', 'sr')
            amagama.tmdb.add_test_unit('Network', 'Mreža', 'en', 'sr@latin')
            amagama.tmdb.add_test_unit('Network', 'Мрежа (ијекавски)', 'en', 'sr@ijekavian')
            amagama.tmdb.add_test_unit('Network', "Net o' pirates", 'en', 'en@pirate')
            listed = amagama.tmdb.available_languages['targetLanguages']
            assert listed == ['en_pirate', 'sr', 'sr_ijekavian', 'sr_latin']
            found = {code: [r['target'] for r in amagama.tmdb.translate_unit('Network', 'en', code)]
                     for code in listed}
            assert found == {'en_pirate': ["Net o' pirates"], 'sr': ['Мрежа'],
                             'sr_ijekavian': ['Мрежа (ијекавски)'], 'sr_latin': ['Mreža']}
            # Codes as clients write them read as before.
            assert [r['target'] for r in amagama.tmdb.translate_unit('Network', 'en', 'sr-Latn')] \
                == ['Mreža']
            assert [r['target'] for r in amagama.tmdb.translate_unit('Network', 'en', 'sr_RS')] \
                == ['Мрежа']

    def test_english_regions(self, amagama):
        with amagama.app_context():
            amagama.tmdb.add_test_unit('Color', 'Colour', 'en', 'en_AU')
            amagama.tmdb.add_test_unit('Color', 'Color', 'en', 'en_US')
            assert [r['target'] for r in amagama.tmdb.translate_unit('Color', 'en', 'en-AU')] \
                == ['Colour']
            assert amagama.tmdb.available_languages['targetLanguages'] == ['en_au']

    def test_translate_bytes(self, amagama):
        with amagama.app_context():
            amagama.tmdb.add_test_unit('Café', 'Kafee')
            result0 = amagama.tmdb.translate_unit('Café'.encode('utf-8'), 'en', 'af')[0]
            assert result0['target'] == 'Kafee'

    def test_translate_unit(self, amagama):
        with amagama.app_context():
            amagama.tmdb.add_test_unit('Network', 'Netwerk')
            result0 = amagama.tmdb.translate_unit("Network", "en", "af")[0]
            assert result0["source"] == "Network"
            assert result0["target"] == "Netwerk"
            assert result0["quality"] == 100

            result0 = amagama.tmdb.translate_unit("Network:", "en", "af")[0]
            assert result0["source"] == "Network"
            assert result0["quality"] < 100

            result0 = amagama.tmdb.translate_unit("Net_work", "en", "af", project_style="gnome")[0]
            assert result0["source"] == "Network"
            assert result0["quality"] < 100

    @pytest.mark.parametrize("source", [
        '<a "\\b"> link', "Don't 'quote' it", "A \\ back\\slash", "C:\\path & (more) | !not",
        "Quote ''' here", "Back\\'slash here", "<b>bold</b>:* <-> to"])
    def test_translate_unit_quoting(self, amagama, source):
        # Each word is quoted for the text search query.
        with amagama.app_context():
            amagama.tmdb.add_test_unit(source, "Vertaal")
            assert [r["target"] for r in amagama.tmdb.translate_unit(source, "en", "af")] == \
                ["Vertaal"]

    def test_translate_unit_without_standard_strings(self, amagama):
        # A backslash in a plain string literal is then an escape.
        with amagama.app_context():
            amagama.tmdb.add_test_unit("A \\ back\\slash", "Vertaal")
            cursor = amagama.tmdb.get_cursor()
            cursor.execute("SET standard_conforming_strings = off")
            cursor.connection.commit()
            assert [r["target"] for r in amagama.tmdb.translate_unit(
                "A \\ back\\slash", "en", "af")] == ["Vertaal"]

    def test_source_lang_with_region_code(self, amagama):
        with amagama.app_context():
            amagama.tmdb.init_db(['pt_BR'])
            amagama.tmdb.add_test_unit('Hello', 'Ola', 'pt_BR', 'fr')
            result0 = amagama.tmdb.translate_unit("Hello", "pt_BR", "fr")[0]
            assert result0["source"] == "Hello"
            assert result0["target"] == "Ola"
            assert result0["quality"] == 100

    @pytest.mark.parametrize('code, config', [
        ('pt_BR', 'portuguese'), ('pt_br', 'portuguese'), ('pt-BR', 'portuguese'),
        ('en', 'english'), ('en_US', 'english'), ('zu', 'simple'),
    ])
    def test_lang_to_config(self, code, config):
        # A code and its schema name give the same configuration.
        assert tmdb.lang_to_config(code) == config

    def test_drop_table(self, amagama):
        with amagama.app_context():
            cursor = amagama.tmdb.get_cursor()
            cursor.execute("CREATE TABLE scratch (id integer)")
            cursor.connection.commit()
            amagama.tmdb.drop_table('scratch')
            assert not amagama.tmdb.table_exists('scratch')

    def test_length_bounds(self):
        assert tmdb.min_levenshtein_length(100, 70) == 70
        assert tmdb.max_levenshtein_length(100, 70, 1000) == 142
        # We want these functions to return integers.
        assert type(tmdb.min_levenshtein_length(100, 70)) is int
        assert type(tmdb.max_levenshtein_length(100, 70, 1000)) is int

    def test_one_character_source(self, amagama):
        assert tmdb.min_levenshtein_length(1, 70) == 1
        with amagama.app_context():
            amagama.tmdb.add_test_unit('X', 'Y', 'en', 'af')
            result = amagama.tmdb.translate_unit('X', 'en', 'af')
            assert [r['target'] for r in result] == ['Y']

    def test_ca_valencia(self, amagama):
        with amagama.app_context():
            targets = amagama.tmdb.available_languages['targetLanguages']
            assert 'ca' not in targets
            assert 'ca_valencia' not in targets
            amagama.tmdb.add_test_unit('Network', 'Netwerk', 'en', 'ca-valencia')
            targets = amagama.tmdb.available_languages['targetLanguages']
            assert 'ca' not in targets
            assert 'ca_valencia' in targets

    def test_too_long(self, amagama):
        # https://github.com/translate/amagama/issues/3184
        import base64
        from random import getrandbits
        # a long string that won't compress:
        long_str = str(base64.encodebytes(bytes(getrandbits(10000).to_bytes(13000, 'big'))))
        with amagama.app_context():
            amagama.tmdb.add_test_unit('The long one', long_str)


@pytest.mark.parametrize("source, target, stored", [
    # Inline, whatever the project's marker (#4009).
    ("_Open", "_Öffnen", "Öffnen"),
    ("&Edit", "&Bearbeiten", "Bearbeiten"),
    ("~Edit", "Wy~sig", "Wysig"),
    ("Sa_ve", "Wydarz_enie", "Wydarzenie"),
    # Inside an acronym in the translation: still the accelerator.
    ("Disable _support for POP3", "P_OP3 tiltása", "POP3 tiltása"),
    ("HT~ML Source", "HTM~L - Quelltext", "HTML - Quelltext"),
    # Another project's marker.
    ("Duplicate ~Slide", "Dia dupli_ceren", "Dia dupliceren"),
    # Bracketed, whole, whatever the source has.
    ("&File", "ファイル(&F)", "ファイル"),
    ("Cu_t", "ቁረጥ (_t)", "ቁረጥ"),
    ("Join", "參加（_J）", "參加"),
    # A ~ before a letter without the source's say-so; not & or _.
    ("User", "U~suario", "Usuario"),
    ("Cut", "A_usschneiden", "A_usschneiden"),
    ("about", "~5 MB", "~5 MB"),
    ("Pacific/Guam", "Tihi_ocean/Gvam", "Tihi_ocean/Gvam"),
    # Text, not accelerators.
    ("R&D", "R&D", "R&D"),
    ("USER_STATUS", "USER_STATUS", "USER_STATUS"),
    ("create_makefiles(1)", "create_makefiles(1)", "create_makefiles(1)"),
    ("Q&&A", "Q&&A", "Q&&A"),
    ("&nbsp;Open &File", "&nbsp;&Ouvrir", "&nbsp;Ouvrir"),
    ("~/Documents", "~/Dokumente", "~/Dokumente"),
    ("Save", "Stoor", "Stoor"),
])
def test_without_accelerator(source, target, stored):
    assert tmdb.without_accelerator(source, target) == stored
