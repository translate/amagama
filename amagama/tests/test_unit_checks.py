#
# Copyright (C) amaGama contributors.
#
# This file is part of amaGama. It is distributed under the GPL3 or
# later license. See the LICENSE file for a copy of the license and
# the AUTHORS.md file for copyright and authorship information.


import os
import random

import pytest
from click.testing import CliRunner

from amagama import unit_checks
from amagama.cli import manage
from amagama.tests import test_pairing
from amagama.tests.test_updater import block
from amagama.unit_checks import Report, failed_checks, length_step, script, target_script


@pytest.mark.parametrize("source, target, lang, failed", [
    ("Open %s file", "Maak %s lêer oop", "af", []),
    ("Open %s file", "Maak lêer oop", "af", ["printf"]),
    ("Open %(name)s", "Maak %(naam)s oop", "af", ["printf"]),
    ("Open %1$s and %2$s", "%2$s en %1$s", "af", []),
    # A plain conversion may be given its position, to reorder it.
    ("Copy %s to %s", "Kopiere nach %2$s: %1$s", "de", []),
    ("%s", "%1$s", "de", []),
    ("%1$s", "%s", "de", []),
    ("Copy %s to %s", "Kopiere nach %1$s: %1$s", "de", ["printf"]),
    ("%d files", "%i Dateien", "de", []),
    ("%d files", "%s Dateien", "de", ["printf"]),
    ("Line %1 of %2", "Zeile %L1 von %L2", "de", []),
    # glibc's I flag prints the locale's digits (#3890).
    ("Moves Left: %2u", "حرکت‌های مانده: %I2u", "fa", []),
    ("%.3f atm", "%I.3f ض.ج.", "ar", []),
    ("%d items", "%Id مورد", "fa", []),
    # KDE's %2 followed by a letter isn't a conversion (#3861).
    ("will be configured as the %2th sound card (%1)", "va fi configurată ca a %2a placă (%1)",
     "ro", []),
    ("Copy %1 to %2", "Kopiere %1 nach %s", "de", ["printf"]),
    # Placeholders may change places; numbered ones are KDE's and Qt's.
    ("This item costs %1 %2.", "Isto custa %2 %1.", "gl", []),
    ("In %1, a mount point for %2", "În %s, un punct de montare pentru %s", "ro", ["printf"]),
    ("1 minute in the future", "%d menit yang akan datang", "id", ["printf"]),
    ("Products", "%PRODUCTNAME ", "sq", ["printf"]),
    # A date format's fields follow the language.
    ("Today %I:%M %p", "Vandaag %H:%M", "nl", []),
    # Percentages: Basque writes %95, and "100% line" has no placeholder.
    ("Error margin (95%)", "Errore-tartea (%95)", "eu", []),
    ("to 50% maximum brightness", "distira maximoaren %50era", "eu", []),
    ("a single 100% line", "einer einzigen 100-%-Zeile", "de", []),
    ("%d%%", "%Id%%", "ar", []),
    ("Tickets to watch: {$a}", "Kaartjies wat gevolg word", "af", ["braces"]),
    # A plural translated as its argument, as languages without plurals do (#3890).
    ("{count, plural, one {# person joined} other {# people joined}}", "{count} คนเข้าร่วม",
     "th", []),
    ("{n, plural, one {# of {1}} other {# of {1}}}", "{n} dari {1}", "id", []),
    # Its other placeholders are still compared.
    ("{n, plural, one {# of {1}} other {# of {1}}}", "{n} dari", "id", ["braces"]),
    ("{g, select, male {He} other {They}} left", "{g} pergi", "id", ["braces"]),
    ("{0, plural, one {# file} other {# files}}", "{0} berkas", "id", []),
    ("{0, plural, one {# file} other {# files}}", "{0} 个文件", "zh_cn", []),
    # A language with plural forms keeps them.
    ("{count, plural, one {# person joined} other {# people joined}}", "{count} anslöt",
     "sv", ["braces"]),
    ("{0, plural, one {# file} other {# files}}", "berkas", "id", ["braces"]),
    # Turkish writes a percentage %{0}: not a Ruby placeholder (#3861).
    ("{0}% Similarity", "Benzerlik %{0}", "tr", []),
    ("Hello %{name}", "Merhaba %{isim}", "tr", ["braces"]),
    ("{$a->name} has {$a->count}", "{$a->name} het {$ a-> count}", "af", ["braces"]),
    ("Save the {0} image", "Stoor die prent", "af", ["braces"]),
    ("Invalid \"{}\" in \"{}\"", "Ongeldige \"{}\"", "af", ["braces"]),
    ("Click <b>%{change_url}</b>", "Klik <b>%{change..._url}</b>", "af", ["braces"]),
    # Other braces are often text to translate.
    ("{count} files", "{aantal} lêers", "af", []),
    ("-o {filename}", "-o {lêernaam}", "af", []),
    ("\\textsc{small caps}", "\\textsc{klein hoofletters}", "af", []),
    # ICU message format translates the text inside its braces.
    ("{count, plural, one {# file} other {# files}}",
     "{count, plural, one {# lêer} other {# lêers}}", "af", []),
    # Java's choice format translates its branches, as many as the language needs.
    ("{0,choice,0#No pages|1#One page|1<{0} pages}",
     "{0,choice,0#Нет страниц|1#{0} страница|2#{0} страницы|5#{0} страниц}", "ru", []),
    ("Found {0,choice,1#one page|1<{0} pages} in {1}",
     "{1}: {0,choice,1#een bladsy|1<{0} bladsye} gevind", "af", []),
    ("{0,choice,1#one page by {1}|1<{0} pages by {1}}",
     "{0,choice,1#een bladsy|1<{0} bladsye}", "af", ["braces"]),
    ("{0,choice,1#one page|1<{0} pages}", "{0} bladsye", "af", ["braces"]),
    # ICU's plural and select, by number, translate their branches too.
    ("{0, plural, one {{0} file} other {{0} files}}",
     "{0, plural, one {{0} файл} few {{0} файла} many {{0} файлов} other {{0} файла}}", "ru", []),
    ("{0, select, male {{1} left} other {{1} left}}",
     "{0, select, male {{1} het gery} female {{1} het gery} other {{1} het gery}}", "af", []),
    # A named argument is read the same way; dropping the format isn't.
    ("{count, plural, one {# file} other {# files}}", "{count} lêers", "af", ["braces"]),
    ("{名, plural, one {# file} other {# files}}", "{名} lêers", "af", ["braces"]),
    ("{count, plural, one {{0} file} other {{0} files}}",
     "{count, plural, one {{0} lêer} other {{0} lêers}}", "af", []),
    ("{0, plural, one {{0} file} other {{0} files}}", "{0} lêers", "af", ["braces"]),
    # A branch English hasn't: printf placeholders count by branch (#3846).
    ("{TABS_COUNT, plural,\n =1 {%1$d tab}\n other {%1$d tabs}\n }",
     "{TABS_COUNT,plural, =1{%1$d ટૅબ}one{%1$d ટૅબ}other{%1$d ટૅબ}}", "gu", []),
    ("{n, plural, one {%d file} other {%d files}}",
     "{n, plural, one {%d файл} few {%d файла} many {%d файлов} other {%d файла}}", "ru", []),
    ("{n, plural, one {%d file} other {%d files}}", "{n, plural, one {файл} other {%d файлов}}",
     "ru", []),
    ("{n, plural, one {%d file} other {%d files}}", "{n, plural, one {%s} other {%s}}", "ru",
     ["printf"]),
    ("%s: {n, plural, one {%d file} other {%d files}}", "{n, plural, one {%d} other {%d}}", "ru",
     ["printf"]),
    # Outside the plural, each placeholder still counts.
    ("%1$s, %1$s: {n, plural, one {%d file} other {%d files}}",
     "%1$s: {n, plural, one {%d файл} other {%d файлов}}", "ru", ["printf"]),
    # A select's branches too.
    ("{g, select, female {%s shared her file} other {%s shared their file}}",
     "{g, select, female {%s jagas oma faili} male {%s jagas oma faili} other {%s jagas faili}}",
     "et", []),
    ("{g, select, female {%s shared her file} other {%s shared their file}}",
     "{g, select, female {%d jagas} other {%d jagas}}", "et", ["printf"]),
    # A nested plural's surrounding text stays in its branch.
    ("{g, select, female {%s has {n, plural, one {%d file} other {%d files}}} "
     "other {%s has {n, plural, one {%d file} other {%d files}}}}",
     "{g, select, female {%s a {n, plural, one {%d fichier} other {%d fichiers}}} "
     "male {%s a {n, plural, one {%d fichier} other {%d fichiers}}} "
     "other {%s a {n, plural, one {%d fichier} other {%d fichiers}}}}", "fr", []),
    # ICU quotes a literal brace with an apostrophe.
    ("{n, plural, one {'{'%d file} other {'{'%d files}}",
     "{n, plural, one {'{'%d lêer} few {'{'%d lêers} other {'{'%d lêers}}", "af", []),
    # ...and an empty branch isn't the empty placeholder {}.
    ("{count, plural, =1 {{account} followed you.} other {{0} people followed you.}}",
     "{count, plural, one {}=1 {{account} seurasi sinua.} other {{0} käyttäjää seurasi sinua.}}",
     "fi", []),
    ("Saved {} of {count, plural, one {# file} other {# files}}",
     "{count, plural, one {# lêer} other {# lêers}} gestoor", "af", ["braces"]),
    # A typed argument is its argument; a numbered one may be used again.
    ("{0} files", "{0,number} lêers", "af", []),
    ("Saved {0,date,short}", "{0} gestoor", "af", []),
    ("{0} file", "{0} файл, {0}", "ru", []),
    ("{0} of {1}", "{0} van {0}", "af", ["braces"]),
    ("{0,choice,1#one page|1<{0} pages}", "{1,choice,1#een bladsy|1<{1} bladsye}", "af",
     ["braces"]),
    ("<b>Bold</b> text", "<b>Vet</b> teks", "af", []),
    ("<b>Bold</b> text", "Vet teks", "af", ["tags"]),
    # An attribute may be translated.
    ('<img alt="Logo" src="a.png"/>', '<img alt="Embleem" src="a.png"/>', "af", []),
    ("Line\\n", "Lyn", "af", ["escapes"]),
    ("Do you want to save?", "Do you want to save?", "af", ["unchanged"]),
    ("Do you want to save?", "Do you want to save?", "en_gb", []),
    # A name or a term may be the same.
    ("Firefox", "Firefox", "af", []),
    ("Open file", "Open file", "af", []),
    # msgcat's conflict block, its translations under file lines (#3931).
    ("File", "#-#-#-#-#  index.po (PACKAGE VERSION)  #-#-#-#-#\n(~F) Lêer\n"
     "#-#-#-#-#  dialogs.po (PACKAGE VERSION)  #-#-#-#-#\n(~F) Lêer", "af", ["msgcat"]),
    # ...but not a source that has the line too.
    ("#-#-#-#-# %s #-#-#-#-#", "#-#-#-#-# %s #-#-#-#-#", "af", []),
    # Crowdin's in-context placeholder, in place of a translation (#3999).
    ("Save", "crwdns31092:0crwdne31092:0", "mk", ["crowdin"]),
    ("Open %s", "crwdns31038:0crwdne31038:0 %s", "mk", ["crowdin"]),
    # ...but not one the source has too.
    ("crwdns1:0crwdne1:0", "crwdns1:0crwdne1:0", "af", []),
    # A word that only starts like one is a translation.
    ("Rings", "crwdns", "af", []),
])
def test_checks(source, target, lang, failed):
    assert failed_checks(source, target, lang) == failed


@pytest.mark.parametrize("text, expected", [
    ("Lêer", "LATIN"),
    ("Файл", "CYRILLIC"),
    ("මකන්න", "SINHALA"),
    ("ファイル を開く", "KATAKANA"),
    ("Open Файл файл", "CYRILLIC"),
    ("%s 123 …", None),
    ("%(name)s <b>{count}</b> &amp; ගොනුව", "SINHALA"),
    ("ｆｉｌｅ", None),
    # Ordinal indicators aren't a script (#3861).
    ("nº", "LATIN"),
    ("ºª", None),
])
def test_script(text, expected):
    assert script(text) == expected


@pytest.mark.parametrize("source, target, expected", [
    ("Rotate this clip", "이 클립 회전", "HANGUL"),
    ("Open the file", "Ava fail", "LATIN"),
    ("Atmosphere", "වායුගෝලය", "SINHALA"),
    # Kept as they are: a symbol or a name in its own script.
    ("μ", "μ", None),
    ("Ελληνικά", "Ελληνικά", None),
    ("а, б, .., аа, бб (Serbian)", "а, б, .., аа, бб (Serbo)", None),
    ("%s 123", "%s 123", None),
])
def test_target_script(source, target, expected):
    assert target_script(source, target, "LATIN") == expected


def test_length_step():
    assert length_step("short", "much much longer") is None
    assert length_step("a" * 20, "") is None
    assert length_step("a" * 20, "b" * 20) == 0
    assert length_step("a" * 20, "b" * 80) == 2
    assert length_step("a" * 80, "b" * 20) == -2


def test_examples_at_random():
    report = Report(examples=10, rng=random.Random(1))
    for tid in range(1000):
        report.add("printf", "af", tid, "source", "target")
    tids = [example[3] for example in report.examples["printf"]]
    assert len(tids) == 10
    # Not just the first failures.
    assert max(tids) >= 500
    assert report.failures("printf") == 1000


def po(*units):
    return 'msgid ""\nmsgstr "Content-Type: text/plain; charset=UTF-8\\n"\n' + ''.join(
        '\nmsgid "%s"\nmsgstr "%s"\n' % unit for unit in units)


@pytest.fixture
def imported(amagama_config, tmp_path):
    runner = CliRunner()
    assert runner.invoke(manage, ('initdb', '-s', 'en')).exit_code == 0

    def imported(block, lang, *units):
        path = tmp_path / ('%s-%s.po' % (block, lang))
        path.write_text(po(*units), encoding='utf-8')
        result = runner.invoke(manage, ('build_tmdb', '-s', 'en', '-t', lang, '-i', str(path),
                                        '--block', block))
        assert result.exit_code == 0, result.output
    return imported


def check(*args):
    result = CliRunner().invoke(manage, ('check_units', '-s', 'en') + args)
    assert result.exit_code == 0, result.output
    return result.output


def test_command(imported, monkeypatch):
    # Three targets can't show a share under 1%.
    monkeypatch.setattr(unit_checks, "SCRIPT_MIN_SHARE", 0.5)
    monkeypatch.setattr(unit_checks, "SCRIPT_MIN_TARGETS", 0)
    imported('gnome', 'et',
             ('Open the %s file now', 'Ava %s fail kohe'),
             ('Delete the selected file', 'Kustuta valitud fail'),
             ('Save all of the open files', 'Salvesta kõik avatud failid'))
    imported('odd', 'et',
             ('Delete everything', 'මකන්න'),
             ('Close the %s window now', 'Sulge aken'),
             # In capitals, so imported, though left in English.
             ('DO YOU WANT TO SAVE?', 'DO YOU WANT TO SAVE?'))
    output = check()
    assert "Checked 'en': 6 targets in 1 languages." in output
    assert "printf: 1 (16.67%)" in output
    assert "  Languages: et 1 (16.7%)" in output
    assert "  Blocks: odd 1" in output
    assert "  [et] 'Close the %s window now' -> 'Sulge aken' (odd)" in output
    assert "unchanged: 1 (16.67%)" in output
    assert "script: 1 (16.67%)" in output
    assert "  [et] 'Delete everything' -> 'මකන්න' (odd)" in output
    assert "tags: 0 (0.00%)" in output


def test_length(imported):
    imported('gnome', 'af',
             ('Delete the selected file', 'Skrap die gekose lêer'),
             ('Save all of the open files', 'Stoor al die oop lêers'),
             ('Close all of the windows', 'Maak al die vensters toe'),
             ('Show the hidden files too', 'Wys ook die versteekte lêers, '
              'en al die ander lêers wat jy nog nooit gesien het nie'))
    output = check('-t', 'af')
    assert "length: 1 (25.00%)" in output
    assert "script: 0 (0.00%)" in output


def test_languages_chosen(imported):
    imported('gnome', 'af', ('Open the %s file now', 'Maak lêer oop'))
    imported('gnome', 'de', ('Open the %s file now', 'Datei öffnen'))
    output = check('-t', 'de', '--examples', '0')
    assert "Checked 'en': 1 targets in 1 languages." in output
    assert "  Languages: de 1 (100.0%)" in output
    assert "[de]" not in output


def test_without_imports(imported, pg_connection):
    imported('gnome', 'af', ('Open the %s file now', 'Maak lêer oop'))
    with pg_connection.cursor() as cursor:
        cursor.execute("DROP TABLE en.target_imports")
    pg_connection.commit()
    output = check()
    assert "  [af] 'Open the %s file now' -> 'Maak lêer oop'\n" in output
    assert "Blocks:" not in output


def test_deployed(imported):
    imported('gnome', 'af', ('Open the %s file now', 'Maak lêer oop'), ('Save the file', 'Stoor'))
    result = CliRunner().invoke(manage, ('deploy_db',), input='y\n')
    assert result.exit_code == 0, result.output
    output = check()
    assert "Checked 'en': 2 targets in 1 languages." in output
    assert "  [af] 'Open the %s file now' -> 'Maak lêer oop' (gnome)" in output


def test_deployed_ttk(imported, styled):
    imported('gnome', 'af', ('_Open the file', 'Maak lêer oop'), ('Save the file', 'Stoor'))
    result = CliRunner().invoke(manage, ('deploy_db',), input='y\n')
    assert result.exit_code == 0, result.output
    output = check('--ttk')
    assert "  [af] '_Open the file' -> 'Maak lêer oop' (gnome)" in output


def test_script_judged_in_larger_languages(imported, monkeypatch):
    monkeypatch.setattr(unit_checks, "SCRIPT_MIN_SHARE", 0.5)
    imported('gnome', 'et', ('Open the file', 'Ava fail'), ('Close the file', 'Sulge fail'))
    imported('odd', 'et', ('Atmosphere', 'වායුගෝලය'))
    assert "script: 0 (0.00%)" in check()
    monkeypatch.setattr(unit_checks, "SCRIPT_MIN_TARGETS", 3)
    assert "script: 1 (33.33%)" in check()


def test_reject(imported, pg_connection, monkeypatch):
    monkeypatch.setattr(unit_checks, "SCRIPT_MIN_TARGETS", 0)
    monkeypatch.setattr(unit_checks, "SCRIPT_MIN_SHARE", 0.5)
    imported('gnome', 'et',
             ('Open the %s file now', 'Ava %s fail kohe'),
             ('Delete the selected file', 'Kustuta valitud fail'),
             ('Save all of the open files', 'Salvesta kõik avatud failid'))
    imported('odd', 'et',
             ('Delete everything', 'මකන්න'),
             ('Close the %s window now', 'Sulge aken'),
             ('DO YOU WANT TO SAVE?', 'DO YOU WANT TO SAVE?'),
             ('Open', '#-#-#-#-#  a.po  #-#-#-#-#\\nAva\\n#-#-#-#-#  b.po  #-#-#-#-#\\nAvage'),
             ('Save', 'crwdns31092:0crwdne31092:0'))
    report = unit_checks.reject(pg_connection, 'en')
    assert {name: report.failures(name) for name in unit_checks.FILTER} == {
        'printf': 1, 'braces': 0, 'msgcat': 1, 'crowdin': 1, 'script': 1}
    with pg_connection.cursor() as cursor:
        cursor.execute("SELECT text FROM en.targets ORDER BY text")
        kept = [text for text, in cursor.fetchall()]
        cursor.execute("""SELECT COUNT(*) FROM en.target_imports l
            LEFT JOIN en.targets t ON t.tid = l.tid WHERE t.tid IS NULL""")
        orphans = cursor.fetchone()[0]
    # Left in English is only reported.
    assert kept == ['Ava %s fail kohe', 'DO YOU WANT TO SAVE?', 'Kustuta valitud fail',
                    'Salvesta kõik avatud failid']
    assert orphans == 0


# Santali in Ol Chiki, and in Devanagari.
OL_CHIKI = [("Open", "ᱡᱷᱤᱡ"), ("Close", "ᱵᱚᱸᱫ"), ("Save", "ᱥᱟᱺᱪᱟᱣ"), ("Delete", "ᱢᱮᱴᱟᱣ")]
DEVANAGARI = [("Open file", "फ़ाइल खोलें"), ("Close file", "फ़ाइल बंद करें")]


def targets(pg_connection):
    with pg_connection.cursor() as cursor:
        cursor.execute("""SELECT t.lang, t.text, COUNT(l.iid) FROM en.targets t
            LEFT JOIN en.target_imports l ON l.tid = t.tid GROUP BY 1, 2 ORDER BY 1, 2""")
        return cursor.fetchall()


def test_mixed_scripts_moved(imported, pg_connection):
    """A language's targets in another script than its code's go to that
    script's code, merged into one with the same text there (#3929)."""
    imported('mediawiki', 'sat', *OL_CHIKI)
    imported('libreoffice', 'sat', *DEVANAGARI)
    imported('kde', 'sat@devanagari', DEVANAGARI[0])
    report = unit_checks.reject(pg_connection, 'en')
    assert report.moved == {('sat', 'sat_devanagari'): 2}
    assert report.merged == 1
    assert report.left_out == 0
    assert list(report.moved_lines()) == [
        "Moved 2 targets to the language of their script (1 merged into one there):",
        "  sat -> sat_devanagari: 2"]
    assert targets(pg_connection) == sorted(
        [('sat', target, 1) for _, target in OL_CHIKI]
        + [('sat_devanagari', 'फ़ाइल खोलें', 2), ('sat_devanagari', 'फ़ाइल बंद करें', 1)])


def test_moved_to_a_new_language_measured(imported, pg_connection):
    """Targets moved to a language with none of its own are measured there
    before they're checked, in a check of every language (#3991): the
    length check needs the language's usual length."""
    long_ol_chiki = [(en * 3, ol) for en, ol in OL_CHIKI]
    long_devanagari = [("Open the selected file now", "चुनी गई फ़ाइल अभी खोलें"),
                       ("Close the selected file now", "चुनी गई फ़ाइल अभी बंद करें"),
                       ("Save the selected file now", "चुनी गई फ़ाइल अभी सहेजें"),
                       # Eight times as long as its English: a length failure,
                       # judged by the moved targets' usual length.
                       ("Print the selected file now", "चुनी गई फ़ाइल अभी छापें " * 8)]
    imported('mediawiki', 'sat', *long_ol_chiki)
    imported('libreoffice', 'sat', *long_devanagari)
    report = unit_checks.reject(pg_connection, 'en', names=["length"])
    assert report.moved == {('sat', 'sat_devanagari'): 4}
    assert report.failures("length") == 1
    assert {lang for lang, _, _ in targets(pg_connection)} == {'sat', 'sat_devanagari'}


def test_length_check_without_a_measure():
    """A language with no usual length isn't judged by length (#3991)."""
    checks = unit_checks.Checks(["length"], usual={})
    assert checks.mask("xx", None, "Open the selected file now", "x" * 200) == 0


@pytest.mark.parametrize("kept, conflicts", [
    (None, []),
    (["फ़ाइल खोलें", "फ़ाइलें खोलें"], [(["फ़ाइल खोलें", "फ़ाइलों खोलें"], 2)]),
])
def test_merged_plural_keeps_its_forms(imported, pg_connection, kept, conflicts):
    imported('mediawiki', 'sat', *OL_CHIKI)
    imported('libreoffice', 'sat', *DEVANAGARI)
    imported('kde', 'sat@devanagari', DEVANAGARI[0])
    moved = ["फ़ाइल खोलें", "फ़ाइलों खोलें"]
    with pg_connection.cursor() as cursor:
        cursor.execute("UPDATE en.targets SET forms = %s, nplurals = 2 "
                       "WHERE lang = 'sat' AND text = %s", (moved, DEVANAGARI[0][1]))
        cursor.execute("UPDATE en.targets SET forms = %s, nplurals = %s "
                       "WHERE lang = 'sat_devanagari'", (kept, 2 if kept else None))
    pg_connection.commit()
    unit_checks.reject(pg_connection, 'en')
    with pg_connection.cursor() as cursor:
        cursor.execute("SELECT tid, forms FROM en.targets WHERE lang = 'sat_devanagari' "
                       "AND text = %s", (DEVANAGARI[0][1],))
        tid, forms = cursor.fetchone()
        cursor.execute("SELECT forms, nplurals FROM en.plural_conflicts WHERE tid = %s", (tid,))
        assert cursor.fetchall() == conflicts
    assert forms == (kept or moved)


def test_merged_plural_without_imports(imported, pg_connection):
    imported('mediawiki', 'sat', *OL_CHIKI)
    imported('libreoffice', 'sat', *DEVANAGARI)
    imported('kde', 'sat@devanagari', DEVANAGARI[0])
    with pg_connection.cursor() as cursor:
        cursor.execute("UPDATE en.targets SET forms = ARRAY[text, text || 'ं'], nplurals = 2 "
                       "WHERE text = %s", (DEVANAGARI[0][1],))
        cursor.execute("UPDATE en.targets SET forms = ARRAY[text, text] "
                       "WHERE text = %s AND lang = 'sat_devanagari'", (DEVANAGARI[0][1],))
        cursor.execute("DROP TABLE en.target_imports")
    pg_connection.commit()
    report = unit_checks.reject(pg_connection, 'en')
    assert report.merged == 1
    with pg_connection.cursor() as cursor:
        cursor.execute("SELECT iid, nplurals FROM en.plural_conflicts")
        assert cursor.fetchall() == [(None, 2)]


def test_filtered_check_measures_where_moved(imported, monkeypatch):
    """A destination language outside the chosen ones is measured with its
    own targets too: here they make its Ol Chiki one a rare script."""
    monkeypatch.setattr(unit_checks, "SCRIPT_MIN_TARGETS", 0)
    monkeypatch.setattr(unit_checks, "SCRIPT_MIN_SHARE", 0.25)
    imported('mediawiki', 'sat', *OL_CHIKI)
    imported('libreoffice', 'sat', *DEVANAGARI)
    imported('kde', 'sat@devanagari', ('Copy', 'कॉपी करें'), ('Paste', 'चिपकाएँ'),
             ('Cut', 'काटें'), ('Undo', 'ᱫᱚᱦᱲᱟ'))
    output = check('-t', 'sat')
    assert "  sat -> sat_devanagari: 2" in output
    assert "script: 1 " in output


def test_left_behind_judged_where_they_stay(imported, pg_connection, monkeypatch):
    """Mojibake that isn't moved with its script's targets is measured
    against what stays: here a rare script, left out."""
    monkeypatch.setattr(unit_checks, "SCRIPT_MIN_TARGETS", 0)
    monkeypatch.setattr(unit_checks, "SCRIPT_MIN_SHARE", 0.25)
    imported('odd', 'sat', *OL_CHIKI, ('Remove', 'Hatao'), ('Rename', 'Nam badlao'),
             ('Open file', 'ã¯å°ãªã'))
    report = unit_checks.reject(pg_connection, 'en')
    assert report.moved == {('sat', 'sat_latin'): 2}
    assert report.left_out == 1


def test_mixed_scripts_previewed(imported, pg_connection):
    imported('mediawiki', 'sat', *OL_CHIKI)
    imported('libreoffice', 'sat', *DEVANAGARI)
    output = check()
    assert "Moved 2 targets to the language of their script (0 merged into one there):" in output
    assert "  sat -> sat_devanagari: 2" in output
    # A check changes nothing.
    assert {lang for lang, _, _ in targets(pg_connection)} == {'sat'}


def test_mixed_scripts_previewed_when_deployed(imported, pg_connection):
    imported('mediawiki', 'sat', *OL_CHIKI)
    imported('libreoffice', 'sat', *DEVANAGARI)
    imported('kde', 'sat@devanagari', DEVANAGARI[0])
    result = CliRunner().invoke(manage, ('deploy_db',), input='y\n')
    assert result.exit_code == 0, result.output
    output = check()
    assert "Moved 2 targets to the language of their script (1 merged into one there):" in output
    assert {lang for lang, _, _ in targets(pg_connection)} == {'sat', 'sat_devanagari'}
    assert len(targets(pg_connection)) == 7


def test_mixed_scripts_checked_where_moved(imported):
    imported('mediawiki', 'sat', *OL_CHIKI)
    imported('libreoffice', 'sat', *DEVANAGARI)
    imported('gnome', 'af', ('Open', 'Oop'))
    output = check('-t', 'sat')
    assert "Checked 'en': 6 targets in 2 languages." in output


def test_kurdish_in_arabic_script_is_sorani(imported, pg_connection):
    imported('kde', 'ku', ('Open', 'Veke'), ('Close', 'Bigire'), ('Save', 'Tomar bike'),
             ('Delete', 'Jê bibe'))
    imported('crowdin', 'ku', ('Cancel', 'ڕەتکردنەوە'))
    report = unit_checks.reject(pg_connection, 'en')
    assert report.moved == {('ku', 'ckb'): 1}


@pytest.mark.parametrize("units", [
    # Written in another script all along: its code's is under MIXED_MIN_SHARE.
    [("Open", "Kholo"), ("Close", "Bondo"), ("Save", "Rakho")],
    # Names and codes kept as the source has them.
    OL_CHIKI + [("GMail", "GMail"), ("%d ms", "%d ms")],
    # Mojibake: UTF-8 read as Latin-1, with bytes lost.
    OL_CHIKI + [("Open file", "ã¯å°ãªã")],
])
def test_mixed_scripts_kept(imported, pg_connection, units):
    imported('odd', 'sat', *units)
    report = unit_checks.reject(pg_connection, 'en')
    assert not report.moved
    assert {lang for lang, _, _ in targets(pg_connection)} == {'sat'}


@pytest.mark.parametrize("source, target, expected", [
    ("Close", "ᱵᱚᱸᱫ", "olck"),
    ("Close file", "फ़ाइल बंद करें", "deva"),
    ("Casablanca", "Kasablanka", "latn"),
    ("Pike", "Pike", None),
    ("M/y", "y-MM", None),
    ("Open file", "ã¯å°ãªã", None),
    ("Open", "", None),
])
def test_other_script(source, target, expected):
    word = target_script(source, target, "LATIN")
    assert unit_checks.other_script(source, target, word, "LATIN") == expected


@pytest.mark.parametrize("lang, code, expected", [
    ("sat", "deva", "sat_devanagari"),
    ("mni", "mtei", "mni_mtei"),
    ("uz_cyrillic", "latn", "uz"),
    ("sr", "latn", "sr_latin"),
    ("pt_br", "cyrl", "pt_br_cyrillic"),
    ("ku", "arab", "ckb"),
    ("sr", "cyrl", None),
    ("ca_valencia", "arab", None),
])
def test_recoded(lang, code, expected):
    assert unit_checks.recoded(lang, code) == expected


def test_reject_flags(imported, pg_connection):
    imported('gnome', 'af', ('Open the %s file now', 'Maak lêer oop'),
             ('DO YOU WANT TO SAVE?', 'DO YOU WANT TO SAVE?'),
             ('Save the file.', 'Stoor die lêer'), ('Close the file.', 'Maak die lêer toe.'))
    report = unit_checks.reject(pg_connection, 'en', names=['unchanged', 'endpunc'],
                                leave_out=['printf'])
    assert (report.left_out, report.flagged) == (1, 2)
    with pg_connection.cursor() as cursor:
        cursor.execute("SELECT bit, name, left_out FROM en.check_names ORDER BY bit")
        names = cursor.fetchall()
        cursor.execute("SELECT text, checks FROM en.targets ORDER BY text")
        targets = cursor.fetchall()
    assert names == [(0, 'printf', True), (1, 'unchanged', False), (2, 'endpunc', False)]
    assert targets == [('DO YOU WANT TO SAVE?', 2), ('Maak die lêer toe.', None),
                       ('Stoor die lêer', 4)]


update = test_pairing.update


def test_update_leaves_out(update, tmp_path, pg_connection):
    url = test_pairing.git_repo(tmp_path / "repo", {"po/af.po": po(
        ('Open the %s file now', 'Maak die lêer oop'), ('Save the file', 'Stoor die lêer'),
        ('_Close the window', 'Maak die venster toe'))})
    result = update(block("x", "git", url=url, files=["po/{lang}.po"], checker="gnome"))
    assert result.exit_code == 0, result.output
    assert "Left out 1 targets that look broken." in result.output
    assert "  printf: 1 (33.33%)" in result.output
    assert "Flagged 1 targets." in result.output
    assert "  accelerators: 1 (33.33%)" in result.output
    assert "  endpunc: 0 (0.00%)" in result.output
    assert test_pairing.lookup("af", "Open the %s file now") == []
    assert test_pairing.lookup("af", "Save the file") == ["Stoor die lêer"]
    # Deployed and swapped in, with the flags.
    with pg_connection.cursor() as cursor:
        cursor.execute("""SELECT t.text, n.name FROM en.targets t
            JOIN en.check_names n ON t.checks & (1::BIGINT << n.bit) <> 0""")
        assert cursor.fetchall() == [('Maak die venster toe', 'accelerators')]
        cursor.execute("SELECT to_regclass('en.targets_lang_sid_idx') IS NOT NULL")
        assert cursor.fetchone()[0]
    pg_connection.commit()


def test_update_unknown_check(update, amagama_config, tmp_path):
    url = test_pairing.git_repo(tmp_path / "repo", {"po/af.po": po(('Save', 'Stoor'))})
    amagama_config(UNIT_CHECKS_TTK=["endpunc", "spelling"])
    result = update(block("x", "git", url=url, files=["po/{lang}.po"]))
    assert result.exit_code == 1
    assert "Not checks: spelling" in result.output


@pytest.mark.parametrize("style, source, target, failed", [
    (None, "Open the file.", "Maak die lêer oop", ["endpunc"]),
    (None, "_Open", "Oop", []),
    # GNOME marks accelerators with _.
    ("gnome", "_Open", "Oop", ["accelerators"]),
    ("kde", "&Open", "&Oop", []),
    ("kde", "&Open", "Oop", ["accelerators"]),
])
def test_ttk_checks(style, source, target, failed):
    checks = unit_checks.Checks(unit_checks.check_names(["accelerators", "endpunc"]))
    assert checks.failed(checks.mask("af", style, source, target)) == failed


def test_ttk_check_by_language():
    checks = unit_checks.Checks(["endpunc"])
    # Japanese ends a sentence with its own full stop.
    assert checks.mask("ja", None, "Save the file.", "ファイルを保存します。") == 0


def test_slow_check_left_out_on_long_text(monkeypatch):
    monkeypatch.setattr(unit_checks, "SLOW_CHECKS", {"sentencecount": 30})
    checks = unit_checks.Checks(["sentencecount"])
    assert checks.mask("af", None, "Open it. Save it.", "Maak oop en stoor.") == 1
    assert checks.mask("af", None, "Open the file now. Save the file now.",
                       "Maak die lêer nou oop en stoor dit.") == 0


def test_functions_check_left_out_on_long_text(monkeypatch):
    checked = []
    monkeypatch.setattr(unit_checks.checks.StandardChecker, "functions",
                        lambda self, str1, str2: checked.append(str2) or True, raising=False)
    checks = unit_checks.Checks(["functions"])
    checks.mask("af", None, "Run setup() now", "Begin nou")
    # Cubic backtracking: minutes for this, were it checked.
    checks.mask("af", None, "x ()", "a." * 2000 + " ()")
    assert checked == ["Begin nou"]


def test_functions_check_on_short_text():
    checks = unit_checks.Checks(["functions"])
    assert checks.mask("af", None, "Run setup() now", "Begin nou") == 1


def test_broken_ttk_check_passes(monkeypatch):
    def broken(self, str1, str2):
        raise KeyError(str1)
    monkeypatch.setattr(unit_checks.checks.StandardChecker, "endpunc", broken, raising=False)
    checks = unit_checks.Checks(["endpunc"])
    assert checks.mask("af", None, "Open the file.", "Maak oop") == 0


def test_check_names():
    assert unit_checks.check_names(["endpunc", "length", "printf", "endpunc"]) == [
        "printf", "length", "endpunc"]
    # A project checker's own.
    assert unit_checks.check_names(["gconf"]) == ["gconf"]
    with pytest.raises(ValueError, match="Not checks: spelling"):
        unit_checks.check_names(["spelling"])


def test_check_names_fit_a_mask(monkeypatch):
    names = unit_checks.default_names() + sorted(unit_checks.ttk_names())
    assert len(names) <= unit_checks.MAX_CHECKS
    monkeypatch.setattr(unit_checks, "MAX_CHECKS", 2)
    with pytest.raises(ValueError, match="At most 2 checks"):
        unit_checks.check_names(["printf", "braces", "tags"])


def test_default_ttk_checks():
    assert "sentencecount" in unit_checks.TTK_CHECKS
    # amaGama has its own; these need what amaGama hasn't got.
    assert not {"printf", "escapes", "unchanged", "spellcheck", "untranslated"} & set(
        unit_checks.TTK_CHECKS)


@pytest.fixture
def styled(amagama_config, tmp_path):
    """A sources file giving block gnome GNOME's checker."""
    sources = tmp_path / "sources.toml"
    sources.write_text(block("gnome", "translationproject", checker="gnome")
                       + block("odd", "translationproject"))
    amagama_config(UPDATER_SOURCES=str(sources), UNIT_CHECKS_WORKERS=1)


def test_command_ttk(imported, styled):
    imported('gnome', 'af', ('_Open the file', 'Maak die lêer oop'),
             ('Save the file.', 'Stoor die lêer.'))
    imported('odd', 'af', ('_Close the file', 'Maak die lêer toe'),
             ('Save the file.', 'Stoor die lêer'))
    output = check('--ttk', '--examples', '1')
    assert "printf: 0 (0.00%)" in output
    # Only GNOME marks accelerators with _.
    assert "accelerators: 1 (25.00%)" in output
    assert "  [af] '_Open the file' -> 'Maak die lêer oop' (gnome)" in output
    assert "endpunc: 1 (25.00%)" in output
    assert "sentencecount: 0 (0.00%)" in output
    imported('gnome', 'de', ('_Save', 'Speichern'))
    assert "accelerators: 2 (40.00%)" in check('--ttk')
    assert "accelerators: 1 (25.00%)" in check('--ttk', '-t', 'af')


def test_command_chosen_checks(imported, styled):
    imported('gnome', 'af', ('_Open the file', 'Maak die lêer oop'),
             ('Open the %s file now', 'Maak lêer oop'))
    output = check('--check', 'accelerators', '--check', 'printf')
    assert output.splitlines()[1:] == [
        "printf: 1 (50.00%)", "  Languages: af 1 (50.0%)", "  Blocks: gnome 1",
        "  [af] 'Open the %s file now' -> 'Maak lêer oop' (gnome)",
        "accelerators: 1 (50.00%)", "  Languages: af 1 (50.0%)", "  Blocks: gnome 1",
        "  [af] '_Open the file' -> 'Maak die lêer oop' (gnome)"]


def test_command_unknown_check(imported):
    result = CliRunner().invoke(manage, ('check_units', '-s', 'en', '--check', 'spelling'))
    assert result.exit_code == 2
    assert "Not checks: spelling" in result.output


def test_command_workers(imported, styled, monkeypatch):
    # Batches of one, so the rows don't fit the first.
    monkeypatch.setattr(unit_checks, "BATCH", 1)
    imported('gnome', 'af', *[('Save file %d.' % n, 'Stoor lêer %d' % n) for n in range(10)])
    output = check('--check', 'endpunc', '--check', 'printf', '--check', 'script',
                   '--workers', '2', '--examples', '10')
    assert "endpunc: 10 (100.00%)" in output
    assert "printf: 0 (0.00%)" in output
    assert "  [af] 'Save file 9.' -> 'Stoor lêer 9' (gnome)" in output


def die(batch):
    os._exit(1)


def test_dead_check_worker(monkeypatch):
    monkeypatch.setattr(unit_checks, "BATCH", 1)
    monkeypatch.setattr(unit_checks, "_check_batch", die)
    rows = [("af", n, "Save.", "Stoor", None) for n in range(3)]
    with pytest.raises(RuntimeError, match="A check worker died"):
        list(unit_checks.masks(rows, unit_checks.Checks(["endpunc"]), workers=2))


def test_masks_read_rows_as_checked(monkeypatch):
    monkeypatch.setattr(unit_checks, "BATCH", 2)
    read = []

    def rows():
        for n in range(10):
            read.append(n)
            yield ("af", n, "Save.", "Stoor", None, False)
    masks = unit_checks.masks(rows(), unit_checks.Checks(["endpunc"]))
    assert next(masks)[1] == 1
    # The first batch, not the whole table.
    assert len(read) == 2
    assert len(list(masks)) == 9


def test_check_batch():
    checks = unit_checks.Checks(["endpunc"])
    unit_checks._start_worker(checks)
    assert unit_checks._check_batch([("af", 1, "Save.", "Stoor", None, False),
                                     ("af", 2, "Save.", "Stoor.", None, False)]) == [1, 0]


def test_failures_copied_in_batches(imported, monkeypatch):
    monkeypatch.setattr(unit_checks, "COPY_BATCH", 2)
    imported('gnome', 'af', *[('Save file %d.' % n, 'Stoor lêer %d' % n) for n in range(5)])
    output = check('--check', 'endpunc')
    assert "endpunc: 5 (100.00%)" in output
    assert "  Blocks: gnome 5" in output


def test_command_invalid_sources(imported, amagama_config, tmp_path):
    sources = tmp_path / "sources.toml"
    sources.write_text(block("a", "translationproject", checker="gtk"))
    amagama_config(UPDATER_SOURCES=str(sources))
    result = CliRunner().invoke(manage, ('check_units', '-s', 'en', '--ttk'))
    assert result.exit_code == 1
    assert "block a: checker must be one of" in result.output


def test_sample(imported, styled):
    imported('gnome', 'af', *[('Save file %d.' % n, 'Stoor lêer %d' % n) for n in range(5)])
    imported('odd', 'de', ('Save the file.', 'Datei speichern'), ('Open it.', 'Öffnen.'))
    output = check('--sample', 'endpunc', '--examples', '2', '--seed', '1')
    lines = output.splitlines()
    assert lines[1] == "endpunc: 6 (85.71%)"
    assert len(lines) == 5
    assert [line[:6] for line in lines[2:]] == ["  [af]", "  [af]", "  [de]"]
    assert "  [de] 'Save the file.' -> 'Datei speichern' (odd)" in lines
    # The same seed, the same sample.
    assert check('--sample', 'endpunc', '--examples', '2', '--seed', '1') == output


@pytest.mark.parametrize("source, target, form_for_one, failed", [
    ("%n file(s)", "Eine Datei", True, False),
    ("%d second", "ثانية واحدة", True, False),
    ("%1 has %2 unread message", "رسالة واحدة غير مقروءة في %1", True, False),
    ("%s of %d", "%s van een", True, False),
    ("%d of %s", "een van %s", True, False),
    ("%(count)d file", "een lêer", True, False),
    ("100%% of %d file", "100%% van een lêer", True, False),
    # Only the form for one, and only a placeholder that can be the count.
    ("%d file", "een lêer", False, True),
    ("%s has %d file", "een lêer", True, True),
    ("%s: %d file", "%d: een lêer", True, True),
    ("%d file in %s", "een lêer", True, True),
    ("%1 has %2 unread message", "een boodskap", True, True),
])
def test_printf_form_for_one(source, target, form_for_one, failed):
    """A plural's form for one may leave out the count (#3891)."""
    assert unit_checks._printf_differs(source, target, form_for_one) is failed


def test_update_keeps_form_for_one(update, tmp_path):
    """A plural's form for one without the count is kept; the same text as
    an ordinary translation isn't (#3891)."""
    plural = ('msgid ""\nmsgstr ""\n"Content-Type: text/plain; charset=UTF-8\\n"\n'
              '"Plural-Forms: nplurals=2; plural=(n != 1);\\n"\n\n'
              'msgid "%d file was deleted"\nmsgid_plural "%d files were deleted"\n'
              'msgstr[0] "Een lêer is geskrap"\nmsgstr[1] "%d lêers is geskrap"\n\n'
              'msgid "%d window was closed"\nmsgstr "Een venster is toegemaak"\n')
    url = test_pairing.git_repo(tmp_path / "repo", {"po/af.po": plural})
    result = update(block("x", "git", url=url, files=["po/{lang}.po"]))
    assert result.exit_code == 0, result.output
    assert "Left out 1 targets that look broken." in result.output
    # The exact form first; the other one matches too, less closely.
    assert test_pairing.lookup("af", "%d file was deleted")[0] == "Een lêer is geskrap"
    assert test_pairing.lookup("af", "%d files were deleted")[0] == "%d lêers is geskrap"
    assert test_pairing.lookup("af", "%d window was closed") == []


def test_update_leaves_out_promoted_check(update, amagama_config, tmp_path):
    url = test_pairing.git_repo(tmp_path / "repo", {"po/af.po": po(
        ('Save the file.', 'Stoor die lêer'), ('Close every window.', 'Maak elke venster toe.'))})
    amagama_config(UNIT_CHECKS_LEAVE_OUT=["endpunc"])
    result = update(block("x", "git", url=url, files=["po/{lang}.po"]))
    assert result.exit_code == 0, result.output
    assert "Left out 1 targets that look broken." in result.output
    assert "  endpunc: 1 (50.00%)" in result.output
    assert "  [af] 'Save the file.' -> 'Stoor die lêer' (x)" in result.output
    assert test_pairing.lookup("af", "Save the file.") == []
    assert test_pairing.lookup("af", "Close every window.") == ["Maak elke venster toe."]


def test_by_source(imported, styled, tmp_path):
    imported('gnome', 'af', ('_Open the file', 'Maak die lêer oop'), ('Save the file.', 'Stoor.'))
    imported('gnome', 'de', ('Save the file.', 'Speichern'))
    imported('odd', 'af', ('_Close the file', 'Maak die lêer toe'), ('Save the file.', 'Stoor.'))
    table = tmp_path / "by-source.tsv"
    check('--check', 'accelerators', '--check', 'endpunc', '--by-source', str(table))
    assert table.read_text(encoding="utf-8").splitlines() == [
        "source\tblock\tlanguage\ttargets\taccelerators\tendpunc",
        "en\tgnome\taf\t2\t1\t0",
        "en\tgnome\tde\t1\t0\t1",
        "en\todd\taf\t2\t0\t0"]
    check('--check', 'endpunc', '-t', 'de', '--by-source', str(table))
    assert table.read_text(encoding="utf-8").splitlines() == [
        "source\tblock\tlanguage\ttargets\tendpunc", "en\tgnome\tde\t1\t1"]


def test_by_source_to_stdout(imported, styled, tmp_path):
    imported('gnome', 'af', ('Save the file.', 'Stoor.'))
    runner = CliRunner()
    assert runner.invoke(manage, ('initdb', '-s', 'fr')).exit_code == 0
    path = tmp_path / 'fr-af.po'
    path.write_text(po(('Enregistrer.', 'Stoor')), encoding='utf-8')
    assert runner.invoke(manage, ('build_tmdb', '-s', 'fr', '-t', 'af', '-i', str(path),
                                  '--block', 'odd')).exit_code == 0
    result = runner.invoke(manage, ('check_units', '-s', 'en', '-s', 'fr', '--check', 'endpunc',
                                    '--by-source', '-'))
    assert result.exit_code == 0, result.output
    # One table, the report beside it.
    assert result.stdout.splitlines() == [
        "source\tblock\tlanguage\ttargets\tendpunc",
        "en\tgnome\taf\t1\t0",
        "fr\todd\taf\t1\t1"]
    assert "Checked 'en': 1 targets in 1 languages." in result.stderr
    assert "Checked 'fr': 1 targets in 1 languages." in result.stderr


def test_suggested_weights():
    report = Report()
    report.targets = 12000
    report.source_targets = {("good", "af"): 5000, ("good", "de"): 5000, ("poor", "af"): 1000,
                             ("small", "af"): 999, ("weighted", "af"): 1001}
    report.weighed.update({None: 1000, "good": 400, "poor": 300, "small": 999, "weighted": 200})
    # 8.33% of all targets fail: poor 30% loses 2 x 21.67%, weighted 20% from
    # its 0.8; good is better than average, small too small to judge.
    assert report.suggested_weights({"weighted": 0.8}) == [
        ("poor", 1.0, 0.55, 0.3), ("weighted", 0.8, 0.6, 200 / 1001)]
    # At most half.
    report.weighed["poor"] = 1000
    assert report.suggested_weights()[0] == ("poor", 1.0, 0.5, 1.0)
    # Half, up to a step of 0.05; none without a lower step.
    assert report.suggested_weights({"poor": 0.33})[0] == ("poor", 0.33, 0.2, 1.0)
    assert report.suggested_weights({"poor": 0.08})[0] == ("poor", 0.08, 0.05, 1.0)
    assert [w[0] for w in report.suggested_weights({"poor": 0.04})] == ["weighted"]


def test_command_suggest_weights(imported, amagama_config, tmp_path, monkeypatch):
    monkeypatch.setattr(unit_checks, "WEIGHT_MIN_TARGETS", 1)
    sources = tmp_path / "sources.toml"
    sources.write_text(block("good", "translationproject")
                       + block("poor", "translationproject", weight=0.8))
    amagama_config(UPDATER_SOURCES=str(sources), UNIT_CHECKS_WORKERS=1)
    imported('good', 'af', ('Save the file.', 'Stoor die lêer.'), ('Open it.', 'Maak oop.'))
    imported('poor', 'af', ('Close the file.', 'Maak die lêer toe'), ('Quit now.', 'Hou op.'))
    output = check('--check', 'endpunc', '--suggest-weights')
    assert "Suggested weights, by endpunc (25.00% of all targets fail): " in output
    assert "  poor: 0.8 -> 0.4 (50.00% fail)" in output
    # By the checks rebuilds leave out, which none fail.
    output = check('--suggest-weights')
    assert "Suggested weights, by printf, braces, msgcat, crowdin, script (0.00% of all targets fail): none" \
        in output


def test_update_suggests_weights(update, amagama_config, tmp_path, monkeypatch):
    monkeypatch.setattr(unit_checks, "WEIGHT_MIN_TARGETS", 1)
    url = test_pairing.git_repo(tmp_path / "repo", {"po/af.po": po(
        ('Open the %s file now', 'Maak die lêer oop'), ('Save the file', 'Stoor die lêer'))})
    url2 = test_pairing.git_repo(tmp_path / "repo2", {"po/af.po": po(
        ('Close every window', 'Maak elke venster toe'))})
    amagama_config(UNIT_CHECKS_SUGGEST_WEIGHTS=True)
    result = update(block("x", "git", url=url, files=["po/{lang}.po"])
                    + block("y", "git", url=url2, files=["po/{lang}.po"]))
    assert result.exit_code == 0, result.output
    assert "Suggested weights, by printf, braces, msgcat, crowdin, script (33.33% of all targets fail): \n" \
        "  x: 1 -> 0.65 (50.00% fail)" in result.output


def suggestions(lang, source, query=""):
    app = test_pairing.amagama_server_factory()
    with app.test_client() as client:
        response = client.get("/api/v1/en/%s/unit/%s%s" % (lang, source, query))
    return sorted((c["target"], c["checks"]) for c in response.get_json())


def test_lookup_checks(update, tmp_path):
    url = test_pairing.git_repo(tmp_path / "repo", {"po/af.po": po(
        ('_Close the window', 'Maak die venster toe'),
        ('Close the windows', 'Maak die vensters toe'))})
    result = update(block("x", "git", url=url, files=["po/{lang}.po"], checker="gnome"))
    assert result.exit_code == 0, result.output
    assert suggestions("af", "Close the window") == [
        ("Maak die venster toe", ["accelerators"]), ("Maak die vensters toe", [])]
    assert suggestions("af", "Close the window", "?exclude_checks=*") == [
        ("Maak die vensters toe", [])]
    assert suggestions("af", "Close the window", "?exclude_checks=endpunc,tags") == [
        ("Maak die venster toe", ["accelerators"]), ("Maak die vensters toe", [])]
    assert suggestions("af", "Close the window", "?exclude_checks=accel*") == [
        ("Maak die vensters toe", [])]
    # The old API too.
    app = test_pairing.amagama_server_factory()
    with app.test_client() as client:
        response = client.get("/tmserver/en/af/unit/_Close the window")
    assert sorted(c["checks"] for c in response.get_json()) == [[], ["accelerators"]]


def test_lookup_checks_old_schema(imported, pg_connection):
    # Made before rebuilds recorded checks, and deployed.
    imported('gnome', 'af', ('_Close the window', 'Maak die venster toe'))
    with pg_connection.cursor() as cursor:
        cursor.execute("ALTER TABLE en.targets DROP COLUMN checks")
    pg_connection.commit()
    result = CliRunner().invoke(manage, ('deploy_db',), input='y\n')
    assert result.exit_code == 0, result.output
    assert suggestions("af", "Close the window") == [("Maak die venster toe", [])]
    assert suggestions("af", "Close the window", "?exclude_checks=*") == [
        ("Maak die venster toe", [])]
