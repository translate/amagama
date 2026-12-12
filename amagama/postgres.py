#
# Copyright (C) amaGama contributors.
#
# This file is part of amaGama. It is distributed under the GPL3 or
# later license. See the LICENSE file for a copy of the license and
# the AUTHORS.md file for copyright and authorship information.


"""PostgreSQL access and helpers."""

import functools
import re
import threading
import weakref

import psycopg
from flask import g, got_request_exception, has_request_context
from psycopg import sql
from psycopg.pq import TransactionStatus


class Row(tuple):
    """A row read by position, as a tuple, or by column name, as a mapping:
    psycopg2's DictRow did both, and callers do both. dict(row) gives
    {column: value}, and in looks in the columns."""

    __slots__ = ()
    _index = {}
    _names = ()

    def __getitem__(self, key):
        if isinstance(key, str):
            key = self._index[key]
        return tuple.__getitem__(self, key)

    def __contains__(self, key):
        return key in self._index

    def keys(self):
        return iter(self._index)

    def values(self):
        return (tuple.__getitem__(self, n) for n in self._index.values())

    def items(self):
        return ((name, tuple.__getitem__(self, n)) for name, n in self._index.items())

    def get(self, key, default=None):
        try:
            return self[key]
        except (KeyError, IndexError):
            return default

    def __reduce__(self):
        return _make_row, (self._names, tuple(self))


@functools.lru_cache(maxsize=1024)
def _row_class(names):
    # A repeated name is the last column's, as it was psycopg2's.
    index = {name: n for n, name in enumerate(names)}
    return type("Row", (Row,), {"__slots__": (), "_index": index, "_names": names})


def _make_row(names, values):
    return _row_class(names)(values)


def row_factory(cursor):
    """psycopg row factory making Rows."""
    description = cursor.description or ()
    return _row_class(tuple(column.name for column in description))


_PLACEHOLDER = re.compile(r"%%|%\((\w+)\)s|%s")


def execute_values(cursor, query, argslist, template=None, page_size=100, fetch=False):
    """Run query, whose VALUES list is its one %s, for argslist a page at a
    time, as psycopg2.extras.execute_values did: a row is template, with %s
    or %(name)s placeholders filled from one of argslist's sequences or
    mappings. With fetch, return the rows every page's query gave."""
    found = [match for match in _PLACEHOLDER.finditer(query) if match.group() != "%%"]
    if [match.group() for match in found] != ["%s"]:
        raise ValueError("query needs one %s placeholder, for the VALUES list")
    before, after = query[:found[0].start()], query[found[0].end():]
    argslist = list(argslist)
    if template is None and argslist:
        template = "(%s)" % ", ".join(["%s"] * len(argslist[0]))
    names = [match.group(1) for match in _PLACEHOLDER.finditer(template or "")
             if match.group() != "%%"]
    # Every row's values as the query's positional parameters.
    row = _PLACEHOLDER.sub(lambda match: match.group() if match.group() == "%%" else "%s",
                           template or "")
    rows = []
    for start in range(0, len(argslist), page_size):
        page = argslist[start:start + page_size]
        if any(names):
            params = [args[name] for args in page for name in names]
        else:
            params = [value for args in page for value in args]
        cursor.execute(before + ", ".join([row] * len(page)) + after, params)
        if fetch:
            rows.extend(cursor.fetchall())
    return rows if fetch else None


class PoolError(psycopg.Error):
    pass


class PersistentConnectionPool(object):
    """A pool that assigns persistent connections to different threads.

    Until a thread puts away its connection, it gets the same one from
    every getconn(); a thread can't use more than one. Up to minconn
    connections put away wait idle for the next thread, at most maxconn
    are in use. (psycopg2's pool of that name, which psycopg doesn't have.)
    """

    def __init__(self, minconn, maxconn, **kwargs):
        self.minconn = int(minconn)
        self.maxconn = int(maxconn)
        self.closed = False
        self._kwargs = kwargs
        self._pool = []
        # thread id -> its connection, and connection -> thread id
        self._used = {}
        self._rused = {}
        self._lock = threading.Lock()
        for _ in range(self.minconn):
            self._connect()

    def _connect(self, key=None):
        """Open a connection, for thread key or, without one, the idle ones."""
        conn = psycopg.connect(**self._kwargs)
        if key is None:
            self._pool.append(conn)
        else:
            self._used[key] = conn
            self._rused[conn] = key
        return conn

    def getconn(self):
        """This thread's connection."""
        key = threading.current_thread().ident
        with self._lock:
            if self.closed:
                raise PoolError("connection pool is closed")
            if key in self._used:
                return self._used[key]
            if self._pool:
                conn = self._used[key] = self._pool.pop()
                self._rused[conn] = key
                return conn
            if len(self._used) >= self.maxconn:
                raise PoolError("connection pool exhausted")
            return self._connect(key)

    def putconn(self, conn=None, close=False):
        """Put away this thread's connection, or conn; with close, close it."""
        with self._lock:
            if self.closed:
                raise PoolError("connection pool is closed")
            if conn is None:
                conn = self._used[threading.current_thread().ident]
            key = self._rused.pop(conn, None)
            if key is None:
                raise PoolError("trying to put unkeyed connection")
            del self._used[key]
            if close or conn.closed or len(self._pool) >= self.minconn:
                conn.close()
                return
            # Idle, out of any transaction, for the next thread.
            status = conn.info.transaction_status
            if status == TransactionStatus.UNKNOWN:
                conn.close()
                return
            if status != TransactionStatus.IDLE:
                conn.rollback()
            self._pool.append(conn)

    def closeall(self):
        """Close every connection, even those in use."""
        with self._lock:
            for conn in self._pool + list(self._used.values()):
                try:
                    conn.close()
                except Exception:
                    pass
            self.closed = True


class PostGres(object):
    INIT_SQL = None

    def __init__(self, app=None):
        self.app = None
        self.pool = None
        # conn -> the schema last set on it. Keyed by the connection, not its
        # id(): the pool closes connections, and a new one can reuse the id.
        self._last_schema = weakref.WeakKeyDictionary()

        if app:
            self.init_app(app)

    def cleanup(self, response):
        """Return connection to pool on request end."""
        #FIXME: we should have better dirty detection, maybe wrap up insert
        # queries?
        if getattr(g, 'transaction_dirty', False):
            connection = self.connection
            if connection.closed:
                self._discard(connection)
                return response
            if response.status_code < 400:
                connection.commit()
            else:
                self.rollback(connection)
            self.pool.putconn(connection)
        return response

    def bailout(self, app, exception):
        """Return connection to pool on request ended by unhandled exception."""
        if app.debug and getattr(g, 'transaction_dirty', False):
            self.rollback(self.connection)
            self.pool.putconn()

    def init_app(self, app):
        self.app = app
        # Read config.
        db_args = {
            'minconn': app.config.get('DB_MIN_CONNECTIONS', 2),
            'maxconn': app.config.get('DB_MAX_CONNECTIONS', 20),
            'dbname': app.config.get('DB_NAME'),
            'user': app.config.get('DB_USER'),
            'password': app.config.get('DB_PASSWORD', ''),
            # Only what tmdb PREPAREs itself is prepared, as with psycopg2:
            # psycopg's own would be new to the pgpool-II in front of the
            # live server.
            'prepare_threshold': None,
        }
        if 'DB_HOST' in app.config:
            db_args['host'] = app.config.get('DB_HOST')
        if 'DB_PORT' in app.config:
            db_args['port'] = app.config.get('DB_PORT')

        self.pool = PersistentConnectionPool(**db_args)

        app.after_request(self.cleanup)

        got_request_exception.connect(self.bailout, app)

    @property
    def connection(self):
        """Get a thread local database connection object."""
        #FIXME: this is dirty can we detect when in request context?
        try:
            g.transaction_dirty = True
        except Exception:
            # Using connection outside request context.
            pass

        return self.pool.getconn()

    def rollback(self, conn):
        """Roll back conn's transaction, and with it any SET SCHEMA it ran."""
        conn.rollback()
        self.forget_connection(conn)

    def forget_connection(self, conn):
        """Drop what is remembered about a connection."""
        self._last_schema.pop(conn, None)

    def _discard(self, conn):
        """Close a connection and take it out of the pool."""
        self.forget_connection(conn)
        self.pool.putconn(conn, close=True)

    def _live_connection(self):
        """Get this thread's connection, replacing any the server has closed."""
        for _ in range(self.pool.maxconn + 1):
            conn = self.connection
            try:
                with conn.cursor() as cursor:
                    cursor.execute("SELECT 1")
                return conn
            except psycopg.Error as e:
                # A server that ends the connection may say why first, in an
                # error of another class (IdleInTransactionSessionTimeout).
                if not (conn.closed or isinstance(
                        e, (psycopg.InterfaceError, psycopg.OperationalError))):
                    raise
                self._discard(conn)
        return self.connection

    def get_cursor(self, schema=None):
        """Get a database cursor object to be used for making queries.

        The optional schema indicated will cause a SET SCHEMA command, but
        only if required. If schema is None, it means that any previous SET
        SCHEMA command on the connection won't matter (the queries will use
        explicit schemas)."""
        #FIXME: maybe use server side cursors?
        if has_request_context() and g.get('connection_live'):
            conn = self.connection
        else:
            conn = self._live_connection()
            if has_request_context():
                g.connection_live = True
        cursor = conn.cursor(row_factory=row_factory)
        if schema and self._last_schema.get(conn) != schema:
            cursor.execute(sql.SQL("SET SCHEMA {}").format(sql.Literal(schema)))
            self._last_schema[conn] = schema
        return cursor

    def init_db(self, *args, **kwargs):
        """Initialize the database."""
        if not self.INIT_SQL:
            return
        cursor = self.get_cursor()
        cursor.execute(self.INIT_SQL)
        cursor.connection.commit()

    def function_exists(self, function):
        """Check if the SQL function already exists in the database."""
        query = """SELECT EXISTS(SELECT proname FROM pg_proc WHERE proname = %(function)s)"""
        cursor = self.get_cursor()
        cursor.execute(query, {'function': function})
        return cursor.fetchone()[0]

    def table_exists(self, table):
        """Check if table already exists in the database."""
        query = """SELECT EXISTS(SELECT relname FROM pg_class WHERE relname = %(table)s and relkind='r')"""
        cursor = self.get_cursor()
        cursor.execute(query, {'table': table})
        return cursor.fetchone()[0]

    def prepared_statement_exists(self, statement):
        """Check if statement already exists in the database."""
        query = """SELECT EXISTS(SELECT name FROM pg_prepared_statements WHERE name = %(stmt)s)"""
        cursor = self.get_cursor()
        cursor.execute(query, {'stmt': statement})
        return cursor.fetchone()[0]

    def drop_table(self, table):
        """Drop the table if it exists."""
        query = sql.SQL("DROP TABLE IF EXISTS {} CASCADE").format(sql.Identifier(table))
        cursor = self.get_cursor()
        cursor.execute(query)
        cursor.connection.commit()
