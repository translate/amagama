#
# Copyright (C) amaGama contributors.
#
# This file is part of amaGama. It is distributed under the GPL3 or
# later license. See the LICENSE file for a copy of the license and
# the AUTHORS.md file for copyright and authorship information.

"""Sources are indexed by their abstracts (#1967), and API v2 looks up by one (#3603)."""

import urllib.parse

import pytest
from click.testing import CliRunner

from amagama.application import amagama_server_factory
from amagama.cli import manage
from amagama.tmdb import indexed
from amagama.vendored import abstraction


def run(*args, input=None):
    result = CliRunner().invoke(manage, args, input=input)
    assert result.exit_code == 0, result.output
    return result


def test_indexed():
    assert indexed("&File") == ("File", 4)
    assert indexed("Copy {0} to {1}")[0] == indexed("Copy %s to %s")[0]
    assert indexed("Fish &amp; chips")[0] == "Fish  chips"


@pytest.fixture
def client(amagama_config, tmp_path):
    path = tmp_path / "af.po"
    path.write_text('msgid ""\nmsgstr ""\n"Content-Type: text/plain; charset=UTF-8\\n"\n\n'
                    'msgid "Copy {0} to {1}"\nmsgstr "Kopieer {0} na {1}"\n\n'
                    'msgid "&Open file"\nmsgstr "Maak lêer &oop"\n', encoding="utf-8")
    run("initdb", "-s", "en")
    run("build_tmdb", "-s", "en", "-t", "af", "-i", str(path))
    app = amagama_server_factory()
    with app.test_client() as client:
        yield client


def v2(client, text, version=abstraction.ABSTRACTION_VERSION):
    query = urllib.parse.urlencode({"q": abstraction.abstract(text)[0], "av": version})
    return client.get("/api/v2/en/af/unit/?" + query)


def test_v2_matches_other_placeables(client):
    response = v2(client, "Copy %s to %s")
    assert response.status_code == 200
    found = response.get_json()
    # The raw source and target, for the client to put its own placeables in.
    assert [(s["source"], s["target"], s["quality"]) for s in found] == [
        ("Copy {0} to {1}", "Kopieer {0} na {1}", 100)]


def test_v2_other_version(client):
    response = v2(client, "Copy %s to %s", version=abstraction.ABSTRACTION_VERSION + 1)
    assert response.status_code == 409
    assert response.get_json()["version"] == abstraction.ABSTRACTION_VERSION
    assert client.get("/api/v2/en/af/unit/?av=2").status_code == 400
    # No version, or not a number: not a conflict, a bad request.
    assert client.get("/api/v2/en/af/unit/?q=Copy").status_code == 400
    assert client.get("/api/v2/en/af/unit/?q=Copy&av=two").status_code == 400


def test_v1_as_before(client):
    found = client.get("/api/v1/en/af/unit/Copy {0} to {1}").get_json()
    assert [(s["source"], s["quality"]) for s in found] == [("Copy {0} to {1}", 100)]
    # The accelerator isn't indexed: "Open file" finds "&Open file".
    found = client.get("/api/v1/en/af/unit/Open file").get_json()
    assert [s["source"] for s in found] == ["&Open file"]


def test_snapshot_reindexed(amagama_config, tmp_path, pg_connection):
    """A snapshot's sources, indexed otherwise, are indexed by their abstracts
    when loaded."""
    path = tmp_path / "af.po"
    path.write_text('msgid ""\nmsgstr ""\n"Content-Type: text/plain; charset=UTF-8\\n"\n\n'
                    'msgid "Copy {0} to {1}"\nmsgstr "Kopieer {0} na {1}"\n', encoding="utf-8")
    run("initdb", "-s", "en")
    run("build_tmdb", "-s", "en", "-t", "af", "-i", str(path))
    # As an older indexing left it: the raw text.
    with pg_connection.cursor() as cursor:
        cursor.execute("""UPDATE en.sources SET vector = TO_TSVECTOR('english', text),
            length = LENGTH(text)""")
    pg_connection.commit()
    run("snapshot_db", "-s", "en", "--name", "earlier")
    run("dropdb", "-s", "en", input="y\n")
    run("initdb", "-s", "en")
    app = amagama_server_factory()
    with app.app_context():
        app.tmdb.load_snapshot("en", "earlier")
    with pg_connection.cursor() as cursor:
        cursor.execute("""SELECT length, vector = TO_TSVECTOR('english', %s) FROM en.sources""",
                       (indexed("Copy {0} to {1}")[0],))
        assert cursor.fetchall() == [(len(indexed("Copy {0} to {1}")[0]), True)]
    pg_connection.commit()


def test_nntp_url_is_a_placeable():
    """An nntp:// URL is a placeable, as an https:// one is (#4201)."""
    nntp = abstraction.abstract("Read nntp://news.example.org/comp.lang.python first.")[0]
    https = abstraction.abstract("Read https://news.example.org/comp.lang.python first.")[0]
    assert nntp == https
    assert "nntp" not in nntp


def test_email_matches_as_translate_toolkits():
    """The email placeable, patched by Virtaal's placeables_compat, finds
    what translate-toolkit's own regex does (#4214)."""
    import random
    import re

    from translate.storage.placeables import general
    upstream = re.compile(
        r"((mailto:)|)[A-Za-z0-9]+[-a-zA-Z0-9._%]*@(([-A-Za-z0-9]+)\.)+[a-zA-Z]{2,4}")
    assert general.EmailPlaceable.regex.pattern != upstream.pattern
    rng = random.Random(4214)
    pieces = ["a", "Z", "7", "-", ".", "_", "%", "@", "mailto:", " ", "x.org", "b.co", ":"]
    for _ in range(5000):
        text = "".join(rng.choice(pieces) for _ in range(rng.randint(1, 14)))
        assert [m.span() for m in general.EmailPlaceable.regex.finditer(text)] == \
            [m.span() for m in upstream.finditer(text)], text
    assert abstraction.abstract("Write to mailto:help@example.org or x-y@example.org.")[0] \
        == abstraction.abstract("Write to mailto:a@b.example.com or b@example.net.")[0]


@pytest.mark.parametrize("text", ["aBcD" * 5000, "1" * 20000, "aBcD" * 5000 + " a@b",
                                  "1" * 20000 + "@x"])
def test_long_run_is_quick(text):
    """A long run of letters or digits, with an @ after it or none, is read
    quickly: translate-toolkit's email placeable took 85 seconds over 6,000
    letters, as Virtaal found (its #4335); its vendored placeables_compat
    is applied (#4214)."""
    import time
    start = time.perf_counter()
    assert abstraction.EMAIL not in abstraction.abstract("Key: %s." % text)[0]
    assert time.perf_counter() - start < 5
