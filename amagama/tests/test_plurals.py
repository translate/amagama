#
# Copyright (C) amaGama contributors.
#
# This file is part of amaGama. It is distributed under the GPL3 or
# later license. See the LICENSE file for a copy of the license and
# the AUTHORS.md file for copyright and authorship information.

"""Plurals are stored with all their forms (#3351)."""

import pytest
from click.testing import CliRunner
from translate.misc.multistring import multistring
from translate.storage.base import TranslationStore, TranslationUnit

from amagama import plurals
from amagama.application import amagama_server_factory
from amagama.cli import manage

RUSSIAN = ("(n%10==1 && n%100!=11 ? 0 : n%10>=2 && n%10<=4 && (n%100<10 || n%100>=20) "
           "? 1 : 2)")


@pytest.mark.parametrize("lang, expected", [
    ("af", (2, "(n != 1)")),
    ("pt_br", (2, "(n > 1)")),
    ("ru", (3, RUSSIAN)),
    ("sr@latin", None),
    ("xx", None),
])
def test_rule_from_the_table(lang, expected):
    found = plurals.rule(TranslationStore(), lang)
    if lang == "sr@latin":
        # Serbian's rule, by the simpler code.
        assert found and found[0] == 3
    else:
        assert found == expected


def unit(sources, targets):
    u = TranslationUnit(multistring(sources))
    u.target = multistring(targets)
    return u


def test_entries():
    rule = (3, RUSSIAN)
    assert plurals.entries(unit(["Save file"], ["Сохранить"]), rule) is None
    assert plurals.entries(unit(["%d file", "%d files"], ["%d файл", "%d файла", "%d файлов"]),
                           rule) == ([("%d file", "%d файл"), ("%d files", "%d файлов")],
                                     ["%d файл", "%d файла", "%d файлов"], 3)
    # Qt numerus: one English text, so the singular only.
    assert plurals.entries(unit(["%n file(s)"], ["%n файл", "%n файла", "%n файлов"]), rule) \
        == ([("%n file(s)", "%n файл")], ["%n файл", "%n файла", "%n файлов"], 3)
    # Fewer forms than the rule has: the missing one's pair is left out.
    assert plurals.entries(unit(["%d file", "%d files"], ["a", "b"]), rule) \
        == ([("%d file", "a")], ["a", "b"], 3)
    # No rule known: the first form, and the second for the plural.
    assert plurals.entries(unit(["%d file", "%d files"], ["a", "b", "c"]), None) \
        == ([("%d file", "a"), ("%d files", "b")], ["a", "b", "c"], 3)


def run(*args, input=None):
    result = CliRunner().invoke(manage, args, input=input)
    assert result.exit_code == 0, result.output
    return result


def lookup(client, source, lang="af"):
    response = client.get("/api/v1/en/%s/unit/%s" % (lang, source))
    assert response.status_code == 200
    return response.get_json()


@pytest.fixture
def loaded(amagama_config, tmp_path):
    path = tmp_path / "af.po"
    path.write_text('msgid ""\nmsgstr ""\n"Content-Type: text/plain; charset=UTF-8\\n"\n\n'
                    'msgid "Save file"\nmsgstr "Stoor lêer"\n\n'
                    'msgid "%d file was saved"\nmsgid_plural "%d files were saved"\n'
                    'msgstr[0] "%d lêer is gestoor"\nmsgstr[1] "%d lêers is gestoor"\n\n'
                    'msgid "%d item"\nmsgid_plural "%d items"\n'
                    'msgstr[0] "%d item"\nmsgstr[1] ""\n', encoding="utf-8")
    run("initdb", "-s", "en")
    run("build_tmdb", "-s", "en", "-t", "af", "-i", str(path))


def test_build_counts(loaded, pg_connection):
    """build_tmdb's counts, as the updater's: 4 pairs stored from 3 units (a
    plural two), none skipped."""
    with pg_connection.cursor() as cursor:
        cursor.execute("SELECT units, skipped FROM en.imports")
        assert cursor.fetchall() == [(4, 0)]


@pytest.mark.parametrize("deployed", [False, True])
def test_lookups(loaded, deployed):
    if deployed:
        run("deploy_db", input="y\n")
    app = amagama_server_factory()
    with app.test_client() as client:
        forms = ["%d lêer is gestoor", "%d lêers is gestoor"]
        plural = lookup(client, "%d files were saved")
        assert [(s["source"], s["target"], s["forms"], s["nplurals"]) for s in plural][0] == (
            "%d files were saved", "%d lêers is gestoor", forms, 2)
        singular = lookup(client, "%d file was saved")
        assert (singular[0]["target"], singular[0]["forms"]) == ("%d lêer is gestoor", forms)
        # Not a plural: no forms.
        assert "forms" not in lookup(client, "Save file")[0]
        # A partly translated plural: the filled form only, so "%d items" has
        # no entry of its own (the singular's is a near match).
        assert [s["source"] for s in lookup(client, "%d items")] == ["%d item"]
        assert [(s["target"], s["forms"]) for s in lookup(client, "%d item")] == [
            ("%d item", ["%d item", ""])]


@pytest.mark.parametrize("lang, forms, text, expected", [
    ("af", ["Een lêer", "%d lêers"], "Een lêer", True),
    ("af", ["Een lêer", "%d lêers"], "%d lêers", False),
    # Arabic's form for one is the second.
    ("ar", ["0", "ثانية واحدة", "2", "3", "4", "5"], "ثانية واحدة", True),
    ("ar", ["0", "ثانية واحدة", "2", "3", "4", "5"], "0", False),
    # One form for every count: it keeps the count.
    ("ja", ["%d 個のファイル"], "%d 個のファイル", False),
    ("af", None, "Een lêer", False),
    # The same text for one and for most counts: it's the plural's too.
    ("af", ["lêer(s)", "lêer(s)"], "lêer(s)", False),
])
def test_is_form_for_one(lang, forms, text, expected):
    assert plurals.is_form_for_one(lang, forms, text) is expected


def test_rule_out_of_range():
    """A Plural-Forms giving a form past its nplurals isn't used."""
    from translate.storage import po
    store = po.pofile()
    store.updateheader(add=True, plural_forms="nplurals=2; plural=n==1 ? 1 : 5;")
    assert plurals.rule(store, "af") == (2, "(n != 1)")


def test_rule_past_any_language(caplog):
    """A Plural-Forms with far more forms than any language has isn't used;
    one with forms for single numbers beyond CLDR's six is. Each is warned
    about, to find and fix the file."""
    from translate.storage import po
    store = po.pofile()
    store.filename = "po/ar.po"
    store.updateheader(add=True, plural_forms="nplurals=40000; plural=(n != 1);")
    assert plurals.rule(store, "af") == (2, "(n != 1)")
    seven = "nplurals=7; plural=n==0 ? 0 : n==1 ? 1 : n==2 ? 2 : n%100>=3 && n%100<=10 ? 3 : " \
            "n%100>=11 ? 4 : n==1000 ? 6 : 5;"
    store.updateheader(add=True, plural_forms=seven)
    assert plurals.rule(store, "ar")[0] == 7
    assert [r.getMessage() for r in caplog.records] == [
        "po/ar.po: Plural-Forms nplurals=40000 is more than any language has; "
        "using the language's rule.",
        "po/ar.po: Plural-Forms nplurals=7 is more than CLDR's 6 plural categories; check it."]
    caplog.clear()
    store.updateheader(add=True, plural_forms="nplurals=2; plural=(n != 1);")
    assert plurals.rule(store, "af") == (2, "(n != 1)")
    assert caplog.records == []


def build(tmp_path, name, units, lang="af", header=""):
    path = tmp_path / ("%s.po" % name)
    path.write_text('msgid ""\nmsgstr ""\n"Content-Type: text/plain; charset=UTF-8\\n"\n'
                    + header + "\n" + units, encoding="utf-8")
    run("build_tmdb", "-s", "en", "-t", lang, "-i", str(path))


def forms_of(pg_connection):
    with pg_connection.cursor() as cursor:
        cursor.execute("""SELECT text, forms, nplurals FROM en.targets
            WHERE forms IS NOT NULL ORDER BY text""")
        found = cursor.fetchall()
    pg_connection.commit()
    return found


def test_first_form_empty(amagama_config, tmp_path, pg_connection):
    """Arabic's first form is for 0: empty, the others are still taken."""
    run("initdb", "-s", "en")
    build(tmp_path, "ar", 'msgid "%d file"\nmsgid_plural "%d files"\n'
          + "".join('msgstr[%d] "%s"\n' % (i, "" if i == 0 else "<form %d>" % i)
                    for i in range(6)),
          lang="ar", header='"Plural-Forms: nplurals=6; plural=n==0 ? 0 : n==1 ? 1 : n==2 ? 2 : '
          'n%100>=3 && n%100<=10 ? 3 : n%100>=11 ? 4 : 5;\\n"\n')
    forms = [""] + ["<form %d>" % i for i in range(1, 6)]
    assert forms_of(pg_connection) == [("<form 1>", forms, 6), ("<form 4>", forms, 6)]


def test_plural_after_ordinary(amagama_config, tmp_path, pg_connection):
    """A plural's forms fill the row an ordinary translation with the same
    text made first."""
    run("initdb", "-s", "en")
    build(tmp_path, "one", 'msgid "%d file"\nmsgstr "%d lêer"\n')
    build(tmp_path, "two", 'msgid "%d file"\nmsgid_plural "%d files"\n'
          'msgstr[0] "%d lêer"\nmsgstr[1] "%d lêers"\n')
    forms = ["%d lêer", "%d lêers"]
    assert forms_of(pg_connection) == [("%d lêer", forms, 2), ("%d lêers", forms, 2)]


def test_forms_without_transcripts(amagama_config, tmp_path, pg_connection):
    """A KDE transcript is dropped from the forms, as from the target."""
    run("initdb", "-s", "en")
    build(tmp_path, "kde", 'msgid "%d file"\nmsgid_plural "%d files"\n'
          'msgstr[0] "%d lêer"\nmsgstr[1] "%d lêers|/|$[x %d]"\n')
    forms = ["%d lêer", "%d lêers"]
    assert forms_of(pg_connection) == [("%d lêer", forms, 2), ("%d lêers", forms, 2)]


def test_header_past_any_language(amagama_config, tmp_path, pg_connection):
    """A file whose Plural-Forms claims more forms than any language has is
    imported, its plurals with the language's own count."""
    run("initdb", "-s", "en")
    build(tmp_path, "af", 'msgid "Save file"\nmsgstr "Stoor lêer"\n\n'
          'msgid "%d file"\nmsgid_plural "%d files"\nmsgstr[0] "%d lêer"\nmsgstr[1] "%d lêers"\n',
          header='"Plural-Forms: nplurals=40000; plural=(n != 1);\\n"\n')
    forms = ["%d lêer", "%d lêers"]
    assert forms_of(pg_connection) == [("%d lêer", forms, 2), ("%d lêers", forms, 2)]


def test_neither_form_in_the_file(amagama_config, tmp_path, pg_connection):
    """A plural missing both the forms its rule picks is left out, and the
    rest of the file is imported."""
    run("initdb", "-s", "en")
    build(tmp_path, "af", 'msgid "Save file"\nmsgstr "Stoor lêer"\n\n'
          'msgid "%d file"\nmsgid_plural "%d files"\nmsgstr[0] "a"\nmsgstr[1] "b"\n',
          header='"Plural-Forms: nplurals=4; plural=n==1 ? 2 : 3;\\n"\n')
    with pg_connection.cursor() as cursor:
        cursor.execute("SELECT text FROM en.targets ORDER BY text")
        assert cursor.fetchall() == [("Stoor lêer",)]
    pg_connection.commit()


@pytest.mark.parametrize("header", ["plural=(n == 1);", "nplurals=; plural=(n == 1);",
                                    "nplurals=two; plural=(n == 1);",
                                    "nplurals=2.5; plural=(n == 1);",
                                    "nplurals=%s; plural=(n == 1);" % ("9" * 5000)])
def test_rule_without_a_count(header):
    """A Plural-Forms without a usable nplurals isn't used (#3942): its
    expression, unlike Afrikaans' own, isn't what's returned."""
    from translate.storage import po
    store = po.pofile()
    store.updateheader(add=True, plural_forms=header)
    assert plurals.rule(store, "af") == (2, "(n != 1)")


def test_header_without_a_count(amagama_config, tmp_path, pg_connection):
    """A file whose Plural-Forms has no nplurals is imported, with the
    language's rule (#3942): by the header's, the singular would take the
    second form."""
    run("initdb", "-s", "en")
    build(tmp_path, "af", 'msgid "%d file"\nmsgid_plural "%d files"\n'
          'msgstr[0] "%d lêer"\nmsgstr[1] "%d lêers"\n',
          header='"Plural-Forms: plural=(n == 1);\\n"\n')
    forms = ["%d lêer", "%d lêers"]
    assert forms_of(pg_connection) == [("%d lêer", forms, 2), ("%d lêers", forms, 2)]
    with pg_connection.cursor() as cursor:
        cursor.execute("""SELECT s.text, t.text FROM en.targets t
            JOIN en.sources s ON s.sid = t.sid ORDER BY 1""")
        assert cursor.fetchall() == [("%d file", "%d lêer"), ("%d files", "%d lêers")]
    pg_connection.commit()


PLURAL = 'msgid "%%d file"\nmsgid_plural "%%d files"\nmsgstr[0] "%s"\nmsgstr[1] "%s"\n'


def conflicts_of(pg_connection):
    with pg_connection.cursor() as cursor:
        cursor.execute("""SELECT t.text, c.forms FROM en.plural_conflicts c
            JOIN en.targets t ON t.tid = c.tid ORDER BY 1, 2""")
        found = cursor.fetchall()
    pg_connection.commit()
    return found


def test_conflicting_forms_recorded(amagama, amagama_config, tmp_path, pg_connection):
    """Two plurals sharing a target but not their forms: the first's forms
    are kept, the other's recorded (#3940); the same forms again aren't."""
    run("initdb", "-s", "en")
    build(tmp_path, "one", PLURAL % ("%d lêer", "%d lêers"))
    build(tmp_path, "same", PLURAL % ("%d lêer", "%d lêers"))
    build(tmp_path, "two", PLURAL % ("%d lêer", "%d lêertjies"))
    assert ("%d lêer", ["%d lêer", "%d lêers"], 2) in forms_of(pg_connection)
    assert conflicts_of(pg_connection) == [("%d lêer", ["%d lêer", "%d lêertjies"])]
    with amagama.app_context():
        assert amagama.tmdb.plural_conflicts("en") == (1, 1)


def test_conflicting_forms_in_one_file(amagama_config, tmp_path, pg_connection):
    """Two plurals of one file (one batch) sharing a target are recorded too."""
    run("initdb", "-s", "en")
    build(tmp_path, "af", 'msgctxt "a"\n' + PLURAL % ("%d lêer", "%d lêers")
          + '\nmsgctxt "b"\n' + PLURAL % ("%d lêer", "%d lêertjies"))
    assert conflicts_of(pg_connection) == [("%d lêer", ["%d lêer", "%d lêertjies"])]


def test_conflicting_long_forms_recorded(amagama_config, tmp_path, pg_connection):
    """A target too long to batch is stored one at a time: its conflict is
    recorded the same way."""
    run("initdb", "-s", "en")
    long = "lêer " * 600
    build(tmp_path, "one", PLURAL % (long, "%d lêers"))
    build(tmp_path, "two", PLURAL % (long, "%d lêertjies"))
    assert conflicts_of(pg_connection) == [(long, [long, "%d lêertjies"])]


def test_conflicting_forms_in_deployed_schema(amagama_config, tmp_path, pg_connection):
    """An import into a deployed schema (one target at a time, no unique
    index) records its conflict too."""
    run("initdb", "-s", "en")
    build(tmp_path, "one", PLURAL % ("%d lêer", "%d lêers"))
    run("deploy_db", input="y\n")
    build(tmp_path, "two", PLURAL % ("%d lêer", "%d lêertjies"))
    assert conflicts_of(pg_connection) == [("%d lêer", ["%d lêer", "%d lêertjies"])]


def test_forgotten_import_drops_its_conflicts(amagama, amagama_config, tmp_path, pg_connection):
    """Forgetting an import forgets the conflicts it brought."""
    run("initdb", "-s", "en")
    build(tmp_path, "one", PLURAL % ("%d lêer", "%d lêers"))
    build(tmp_path, "two", PLURAL % ("%d lêer", "%d lêertjies"))
    with pg_connection.cursor() as cursor:
        cursor.execute("SELECT iid FROM en.imports WHERE filename LIKE %s", ("%two.po",))
        (iid,) = cursor.fetchone()
    pg_connection.commit()
    assert conflicts_of(pg_connection) == [("%d lêer", ["%d lêer", "%d lêertjies"])]
    with amagama.app_context():
        amagama.tmdb.forget_import("en", iid)
    assert conflicts_of(pg_connection) == []


def test_conflict_without_an_import(amagama, pg_connection):
    """Units added without an import record their conflicts too, with no
    import (#3940)."""
    with amagama.app_context():
        for forms in (["%d lêer", "%d lêers"], ["%d lêer", "%d lêertjies"]):
            amagama.tmdb.add_list([{"source": "%d file", "target": "%d lêer",
                                    "forms": forms, "nplurals": 2}], "en", "af")
    assert conflicts_of(pg_connection) == [("%d lêer", ["%d lêer", "%d lêertjies"])]
    with pg_connection.cursor() as cursor:
        cursor.execute("SELECT iid FROM en.plural_conflicts")
        assert cursor.fetchall() == [(None,)]
    pg_connection.commit()


def test_existing_targets_without_forms_column(amagama_config, tmp_path, pg_connection):
    """A schema without the forms column (made before plurals had them)
    still takes a target it has already."""
    run("initdb", "-s", "en")
    with pg_connection.cursor() as cursor:
        cursor.execute("ALTER TABLE en.targets DROP COLUMN forms, DROP COLUMN nplurals")
    pg_connection.commit()
    build(tmp_path, "one", 'msgid "Save file"\nmsgstr "Stoor lêer"\n')
    build(tmp_path, "two", 'msgid "Save file"\nmsgstr "Stoor lêer"\n')
    with pg_connection.cursor() as cursor:
        cursor.execute("SELECT count(*) FROM en.targets")
        assert cursor.fetchall() == [(1,)]
    pg_connection.commit()


def test_conflicts_against_the_forms_kept(amagama_config, tmp_path, pg_connection):
    """A batch's plurals are compared with the forms their target keeps, not
    with the batch's first: of A and B against a target keeping B, only A
    differs (#3940)."""
    run("initdb", "-s", "en")
    build(tmp_path, "one", PLURAL % ("%d lêer", "%d lêertjies"))
    build(tmp_path, "two", 'msgctxt "a"\n' + PLURAL % ("%d lêer", "%d lêers")
          + '\nmsgctxt "b"\n' + PLURAL % ("%d lêer", "%d lêertjies"))
    assert conflicts_of(pg_connection) == [("%d lêer", ["%d lêer", "%d lêers"])]


def test_conflicts_table_added_to_older_schema(amagama_config, tmp_path, pg_connection):
    """Importing into a schema made before plural_conflicts existed adds the
    table, and records conflicts in it (#3940)."""
    run("initdb", "-s", "en")
    with pg_connection.cursor() as cursor:
        cursor.execute("DROP TABLE en.plural_conflicts")
    pg_connection.commit()
    build(tmp_path, "one", PLURAL % ("%d lêer", "%d lêers"))
    build(tmp_path, "two", PLURAL % ("%d lêer", "%d lêertjies"))
    assert conflicts_of(pg_connection) == [("%d lêer", ["%d lêer", "%d lêertjies"])]


def test_deploy_drops_conflicts_of_deleted_targets(amagama_config, tmp_path, pg_connection):
    """A conflict whose target was deleted since (by the checks, say) goes
    when the schema is deployed (#3940)."""
    run("initdb", "-s", "en")
    build(tmp_path, "one", PLURAL % ("%d lêer", "%d lêers"))
    build(tmp_path, "two", PLURAL % ("%d lêer", "%d lêertjies"))
    with pg_connection.cursor() as cursor:
        cursor.execute("SELECT count(*) FROM en.plural_conflicts")
        assert cursor.fetchall() == [(1,)]
        cursor.execute("DELETE FROM en.target_imports WHERE tid IN "
                       "(SELECT tid FROM en.targets WHERE text = '%d lêer')")
        cursor.execute("DELETE FROM en.targets WHERE text = '%d lêer'")
    pg_connection.commit()
    run("deploy_db", input="y\n")
    with pg_connection.cursor() as cursor:
        cursor.execute("SELECT count(*) FROM en.plural_conflicts")
        assert cursor.fetchall() == [(0,)]
    pg_connection.commit()


@pytest.mark.parametrize("lang, count", [
    ("af", 2), ("ru", 3), ("pl", 3), ("cs", 3), ("sr", 3), ("sr_latin", 3), ("pt_br", 3),
    ("fr", 3), ("ar", 6), ("ja", 1), ("xx", None)])
def test_cldr_forms(lang, count):
    """CLDR's categories whole numbers reach: not Russian's, Polish's or
    Czech's for fractions; French's many, for millions (#3955)."""
    assert plurals.cldr_forms(lang) == count


@pytest.mark.parametrize("lang, counts", [
    ("sr", {3}), ("ru", {3}), ("ar", {6}), ("af", {2}), ("ja", {1}),
    # CLDR's many for millions, which gettext rules leave out: both accepted.
    ("fr", {2, 3}), ("pt_br", {2, 3}), ("es", {2, 3}), ("ca", {2, 3}),
    ("xx", set())])
def test_accepted_counts(lang, counts):
    assert plurals.accepted_counts(lang) == counts


@pytest.mark.parametrize("candidates, lang, source, chosen", [
    # An accepted count first, even over placeholders kept.
    ([["%d a", "%d b", "%d c", "%d d"], ["a", "%d b", "%d c"]], "sr", "%d files", 1),
    # Of accepted counts none is preferred: French's 3 doesn't beat its 2.
    ([["%d a", "%d b"], ["%d a", "%d b", "%d c"]], "fr", "%d files", 0),
    ([["un fichier", "%d fichiers", "%d fichiers"], ["%d fichier", "%d fichiers"]], "fr",
     "%d files", 1),
    # A count neither accepts loses to one they do.
    ([["%d a", "%d b", "%d c", "%d d"], ["%d a", "%d b"]], "fr", "%d files", 1),
    # Then every form keeping the source's placeholders.
    ([["um ficheiro", "%d ficheiros"], ["%d ficheiro", "%d ficheiros"]], "pt", "%d files", 1),
    ([["um ficheiro", "%1 ficheiros"], ["%1 ficheiro", "%1 ficheiros"]], "pt", "%1 files", 1),
    ([["{0} a", "b"], ["{0} a", "{0} b"]], "af", "{0} files", 1),
    # As often as the source has them.
    ([["{0} a", "{0} b"], ["{0} {0} a", "{0} {0} b"]], "af", "{0} of {0} files", 1),
    ([["%1 a", "%1 b"], ["%1 %1 a", "%1 %1 b"]], "af", "%1 of %1 files", 1),
    # An ICU plural is its argument, and its branches' placeholders count.
    ([["lêer", "lêers"], ["{n, plural, one {# lêer} other {# lêers}}"] * 2], "af",
     "{n, plural, one {# file} other {# files}}", 1),
    # ...used as text's own in the source, in a branch in the form.
    ([["lêer", "lêers"], ["{n, plural, one {%d lêer} other {%d lêers}}"] * 2], "af",
     "%d files", 1),
    ([["{n, plural, one {lêer} other {lêers}}"] * 2,
      ["{n, plural, one {%d lêer} other {%d lêers}}"] * 2], "af",
     "{n, plural, one {%d file} other {%d files}}", 1),
    # Then the first.
    ([["%d lêer", "%d lêers"], ["%d lêer", "%d lêertjies"]], "af", "%d files", 0),
    ([["a", "b"], ["c", "d"]], "xx", "files", 0),
])
def test_choose(candidates, lang, source, chosen):
    assert plurals.choose(candidates, lang, source) == chosen


SERBIAN_RULE = ("n%10==1 && n%100!=11 ? 0 : n%10>=2 && n%10<=4 && (n%100<10 || n%100>=20) "
                "? 1 : 2")


def serbian(forms):
    return ('msgid "%d file"\nmsgid_plural "%d files"\n'
            + "".join('msgstr[%d] "%s"\n' % (i, form) for i, form in enumerate(forms)))


def conflicts_with(pg_connection):
    with pg_connection.cursor() as cursor:
        cursor.execute("""SELECT t.text, c.forms, c.nplurals, i.filename LIKE '%%' || %s
            FROM en.plural_conflicts c JOIN en.targets t ON t.tid = c.tid
            LEFT JOIN en.imports i ON i.iid = c.iid ORDER BY 1, 2""", ("first.po",))
        found = cursor.fetchall()
    pg_connection.commit()
    return found


def test_forms_chosen_by_cldr_count(amagama_config, tmp_path, pg_connection):
    """Serbian imported first with KDE's four forms, then with CLDR's three:
    the three are kept, and the four recorded as the first import's (#3955)."""
    run("initdb", "-s", "en")
    four = ["%d фајл", "%d фајла", "%d фајлова", "%d фајл"]
    three = four[:3]
    build(tmp_path, "first", serbian(four), lang="sr",
          header='"Plural-Forms: nplurals=4; plural=n==1 ? 3 : %s;\\n"\n' % SERBIAN_RULE)
    build(tmp_path, "second", serbian(three), lang="sr",
          header='"Plural-Forms: nplurals=3; plural=%s;\\n"\n' % SERBIAN_RULE)
    assert [row[1:] for row in forms_of(pg_connection)] == [(four, 4), (four, 4)]
    run("deploy_db", input="y\n")
    assert forms_of(pg_connection) == [("%d фајл", three, 3), ("%d фајлова", three, 3)]
    assert conflicts_with(pg_connection) == [("%d фајл", four, 4, True),
                                             ("%d фајлова", four, 4, True)]


def test_forms_chosen_keeping_placeholders(amagama_config, tmp_path, pg_connection):
    """Of two Portuguese plurals sharing "%d ficheiros", the one whose every
    form keeps %d is kept, though imported second (#3955)."""
    run("initdb", "-s", "en")
    build(tmp_path, "first", PLURAL % ("um ficheiro", "%d ficheiros"), lang="pt")
    build(tmp_path, "second", PLURAL % ("%d ficheiro", "%d ficheiros"), lang="pt")
    run("deploy_db", input="y\n")
    assert ("%d ficheiros", ["%d ficheiro", "%d ficheiros"], 2) in forms_of(pg_connection)
    assert conflicts_with(pg_connection) == [
        ("%d ficheiros", ["um ficheiro", "%d ficheiros"], 2, True)]


def test_forms_first_kept_on_a_tie(amagama_config, tmp_path, pg_connection):
    """Variants equal by CLDR's count and placeholders: the first stays."""
    run("initdb", "-s", "en")
    build(tmp_path, "first", PLURAL % ("%d lêer", "%d lêers"))
    build(tmp_path, "second", PLURAL % ("%d lêer", "%d lêertjies"))
    run("deploy_db", input="y\n")
    assert ("%d lêer", ["%d lêer", "%d lêers"], 2) in forms_of(pg_connection)
    assert conflicts_with(pg_connection) == [("%d lêer", ["%d lêer", "%d lêertjies"], 2, False)]


def test_forms_chosen_in_one_file(amagama_config, tmp_path, pg_connection):
    """Both variants from one file: the forms given up are that import's,
    not of no import (#3955)."""
    run("initdb", "-s", "en")
    build(tmp_path, "first", 'msgctxt "a"\n' + PLURAL % ("um ficheiro", "%d ficheiros")
          + '\nmsgctxt "b"\n' + PLURAL % ("%d ficheiro", "%d ficheiros"), lang="pt")
    run("deploy_db", input="y\n")
    assert ("%d ficheiros", ["%d ficheiro", "%d ficheiros"], 2) in forms_of(pg_connection)
    assert conflicts_with(pg_connection) == [
        ("%d ficheiros", ["um ficheiro", "%d ficheiros"], 2, True)]


def test_deploy_without_forms_column(amagama_config, tmp_path, pg_connection):
    """A schema whose targets have no forms (made before plurals had them)
    deploys: there are no forms to choose (#3955)."""
    run("initdb", "-s", "en")
    with pg_connection.cursor() as cursor:
        cursor.execute("ALTER TABLE en.targets DROP COLUMN forms, DROP COLUMN nplurals")
    pg_connection.commit()
    build(tmp_path, "one", 'msgid "Save file"\nmsgstr "Stoor lêer"\n')
    run("deploy_db", input="y\n")


def test_forms_not_chosen_between_accepted_counts(amagama_config, tmp_path, pg_connection):
    """French with gettext's two forms, then with CLDR's three (many for
    millions): both counts are accepted, so the first stays (#3955)."""
    run("initdb", "-s", "en")
    build(tmp_path, "first", PLURAL % ("%d fichier", "%d fichiers"), lang="fr",
          header='"Plural-Forms: nplurals=2; plural=(n > 1);\\n"\n')
    build(tmp_path, "second", 'msgid "%d file"\nmsgid_plural "%d files"\n'
          'msgstr[0] "%d fichier"\nmsgstr[1] "%d de fichiers"\nmsgstr[2] "%d fichiers"\n',
          lang="fr", header='"Plural-Forms: nplurals=3; plural=(n == 0 || n == 1) ? 0 : '
          '(n != 0 && n % 1000000 == 0) ? 1 : 2;\\n"\n')
    run("deploy_db", input="y\n")
    assert ("%d fichier", ["%d fichier", "%d fichiers"], 2) in forms_of(pg_connection)
    assert conflicts_with(pg_connection) == [
        ("%d fichier", ["%d fichier", "%d de fichiers", "%d fichiers"], 3, False),
        ("%d fichiers", ["%d fichier", "%d de fichiers", "%d fichiers"], 3, False)]
