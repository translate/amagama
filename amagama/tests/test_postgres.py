#
# Copyright (C) amaGama contributors.
#
# This file is part of amaGama. It is distributed under the GPL3 or
# later license. See the LICENSE file for a copy of the license and
# the AUTHORS.md file for copyright and authorship information.


import gc
import pickle
import weakref

import psycopg
import pytest

from amagama.application import amagama_server_factory
from amagama.postgres import _make_row
from amagama.tests.test_write_api import PO_FILE


@pytest.fixture
def app(amagama_config):
    """An app built as deployed, with the write API on and one unit."""
    amagama_config(ENABLE_DATA_ALTERING_API=True)
    app = amagama_server_factory()
    app.testing = True
    app.tmdb.init_db(['en'])
    response = app.test_client().put('/api/v1/en/af/store/x.po', data=PO_FILE)
    assert response.status_code == 200
    return app


def close_app_connections(pg_connection):
    """Have the server close every connection but the fixture's own."""
    with pg_connection.cursor() as cursor:
        cursor.execute(
            "SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
            "WHERE datname = 'amagama_test' AND pid <> pg_backend_pid()")
    pg_connection.commit()


def lookup(client):
    response = client.get('/api/v1/en/af/unit/Open file')
    assert response.status_code == 200
    return [(c['source'], c['target']) for c in response.get_json()]


class TestClosedConnections(object):

    def test_lookup(self, app, pg_connection):
        client = app.test_client()
        for _ in range(2):
            close_app_connections(pg_connection)
            assert lookup(client) == [('Open file', 'Maak lêer oop')]

    def test_write(self, app, pg_connection):
        client = app.test_client()
        close_app_connections(pg_connection)
        response = client.put('/api/v1/en/af/unit/Save file',
                              json={'source': 'Save file', 'target': 'Stoor lêer'})
        assert response.status_code == 200
        response = client.get('/api/v1/en/af/unit/Save file')
        assert response.get_json()[0]['target'] == 'Stoor lêer'

    def test_replaced_connection_is_forgotten(self, app, pg_connection):
        lookup(app.test_client())
        tmdb = app.tmdb
        conn = tmdb.pool.getconn()
        assert conn in tmdb._prepared_statements
        assert conn in tmdb._last_schema
        close_app_connections(pg_connection)
        lookup(app.test_client())
        assert conn.closed
        assert conn not in tmdb._prepared_statements
        assert conn not in tmdb._last_schema

    def test_connection_the_pool_closes(self, app):
        # The pool closes a connection put back while it holds minconn idle
        # ones. A connection it opens later can get the closed one's id(), so
        # nothing may stay remembered under it.
        client = app.test_client()
        lookup(client)
        tmdb = app.tmdb
        conn = tmdb.pool.getconn()
        while len(tmdb.pool._pool) < tmdb.pool.minconn:
            tmdb.pool._connect()
        tmdb.pool.putconn(conn)
        assert conn.closed
        closed = weakref.ref(conn)
        del conn
        gc.collect()
        assert closed() is None
        remembered = list(tmdb._prepared_statements) + list(tmdb._last_schema)
        assert all(isinstance(conn, psycopg.Connection) and not conn.closed
                   for conn in remembered)
        assert lookup(client) == [('Open file', 'Maak lêer oop')]

def test_rollback_undoes_set_schema(app):
    """A rollback undoes the SET SCHEMA in its transaction, so the next
    cursor for that schema sets it again."""
    with app.app_context():
        cursor = app.tmdb.get_cursor('public')
        cursor.connection.commit()
        cursor = app.tmdb.get_cursor('en')
        app.tmdb.rollback(cursor.connection)
        cursor = app.tmdb.get_cursor('en')
        cursor.execute("SELECT current_schema()")
        assert cursor.fetchone()[0] == 'en'


def test_a_debug_request_ended_by_an_exception_sets_the_schema_again(app):
    app.debug = True
    with app.test_request_context():
        cursor = app.tmdb.get_cursor('en')
        conn = cursor.connection
        app.tmdb.bailout(app, RuntimeError())
        assert conn not in app.tmdb._last_schema


def test_row_by_position_and_name():
    row = _make_row(("sid", "text"), (1, "file"))
    assert row[0] == row["sid"] == 1 and row[1] == row["text"] == "file"
    sid, text = row
    assert (sid, text) == (1, "file")
    assert dict(row) == {"sid": 1, "text": "file"}
    assert "text" in row and "file" not in row
    assert row.get("lang") is None


def test_row_pickles_with_a_repeated_name():
    """A repeated column name is the last column's, after pickling too."""
    row = _make_row(("a", "b", "a"), (1, 2, 3))
    assert row["a"] == 3
    again = pickle.loads(pickle.dumps(row))
    assert tuple(again) == (1, 2, 3)
    assert (again["a"], again["b"]) == (3, 2)
