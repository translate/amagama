#
# Copyright (C) amaGama contributors.
#
# This file is part of amaGama. It is distributed under the GPL3 or
# later license. See the LICENSE file for a copy of the license and
# the AUTHORS.md file for copyright and authorship information.


"""GET /api/v1/sources/ (#3315)."""

import re

import pytest
from click.testing import CliRunner

from amagama.application import amagama_server_factory
from amagama.cli import manage


def run(*args):
    result = CliRunner().invoke(manage, args)
    assert result.exit_code == 0, result.output
    return result


@pytest.fixture
def load(amagama_config, tmp_path):
    """Import one unit for lang as block, with any build_tmdb options."""
    def load(block, lang, *options):
        path = tmp_path / ('%s-%s.po' % (block, lang))
        path.write_text('msgid ""\nmsgstr "Content-Type: text/plain; charset=UTF-8\\n"\n\n'
                        'msgid "Open file"\nmsgstr "%s %s"\n' % (block, lang), encoding='utf-8')
        run('build_tmdb', '-s', 'en', '-t', lang, '-i', str(path), '--block', block, *options)
    return load


def sources():
    app = amagama_server_factory()
    with app.test_client() as client:
        response = client.get('/api/v1/sources/')
        assert response.status_code == 200
        assert response.headers['Cache-Control'] == 'max-age=3600, public'
        return response.get_json()['sources']


def record_blocks(blocks):
    app = amagama_server_factory()
    with app.app_context():
        app.tmdb.record_blocks('en', blocks)


def query(pg_connection, sql):
    with pg_connection.cursor() as cursor:
        cursor.execute(sql)
    pg_connection.commit()


class TestSources(object):

    def test_blocks(self, load):
        run('initdb', '-s', 'en')
        load('gnome-51', 'zu', '--licence', 'GPL-2.0-or-later')
        load('gnome-51', 'af', '--licence', 'GPL-2.0-or-later')
        load('kde', 'af')
        record_blocks([('gnome-51', 'GNOME', '51', 1), ('kde', 'KDE', None, 1)])
        listed = sources()
        for block in listed:
            assert re.fullmatch(r'\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ', block.pop('imported'))
        assert listed == [
            {'name': 'gnome-51', 'title': 'GNOME', 'version': '51', 'displayTitle': 'GNOME 51',
             'weight': 1,
             'licence': 'GPL-2.0-or-later', 'licenceInferred': False, 'sourceLanguage': 'en',
             'targetLanguages': ['af', 'zu'], 'units': 2},
            {'name': 'kde', 'title': 'KDE', 'version': None, 'displayTitle': 'KDE', 'licence': None,
             'licenceInferred': False, 'weight': 1,
             'sourceLanguage': 'en', 'targetLanguages': ['af'], 'units': 1}]

    def test_untitled_block_shows_its_name(self, load):
        run('initdb', '-s', 'en')
        load('debian', 'af')
        [block] = sources()
        assert (block['name'], block['title'], block['version']) == ('debian', 'debian', None)

    def test_mixed_licences_are_no_licence(self, load):
        run('initdb', '-s', 'en')
        load('mixed', 'af', '--licence', 'MIT')
        load('mixed', 'zu', '--licence', 'GPL-3.0-only')
        [block] = sources()
        assert block['licence'] is None

    def test_licence_inferred(self, load):
        """A block whose licence was inferred from its licence file is marked
        (#4053); one with no licence, or a mix, isn't."""
        run('initdb', '-s', 'en')
        load('app', 'af', '--licence', 'GPL-3.0-only')
        load('tool', 'af', '--licence', 'MIT')
        load('mixed', 'af', '--licence', 'MIT')
        load('mixed', 'zu', '--licence', 'GPL-3.0-only')
        load('bare', 'af')
        record_blocks([('app', 'App', None, 1, None, True), ('tool', 'Tool', None, 1, None, False),
                       ('mixed', 'Mixed', None, 1, None, True), ('bare', 'Bare', None, 1)])
        assert {block['name']: block['licenceInferred'] for block in sources()} == {
            'app': True, 'tool': False, 'mixed': False, 'bare': False}

    def test_blocks_table_without_licence_inferred(self, load, pg_connection):
        """Data built before blocks recorded it is served, none inferred."""
        run('initdb', '-s', 'en')
        load('app', 'af', '--licence', 'GPL-3.0-only')
        record_blocks([('app', 'App', None, 1, None, True)])
        query(pg_connection, "ALTER TABLE en.blocks DROP COLUMN licence_inferred")
        [block] = sources()
        assert (block['title'], block['licenceInferred']) == ('App', False)

    def test_import_without_block_isnt_listed(self, amagama_config, tmp_path):
        run('initdb', '-s', 'en')
        path = tmp_path / 'af.po'
        path.write_text('msgid "Open file"\nmsgstr "Maak lêer oop"\n', encoding='utf-8')
        run('build_tmdb', '-s', 'en', '-t', 'af', '-i', str(path))
        assert sources() == []

    def test_retitled_block(self, load):
        run('initdb', '-s', 'en')
        load('kde', 'af')
        record_blocks([('kde', 'KDE', None, 1)])
        record_blocks([('kde', 'KDE Plasma', '6', 1)])
        [block] = sources()
        assert (block['title'], block['version']) == ('KDE Plasma', '6')

    def test_schema_without_blocks_table(self, load, pg_connection):
        run('initdb', '-s', 'en')
        load('kde', 'af')
        query(pg_connection, "DROP TABLE en.blocks")
        [block] = sources()
        assert (block['title'], block['licenceInferred']) == ('kde', False)

    def test_schema_without_imports_table(self, load, pg_connection):
        run('initdb', '-s', 'en')
        query(pg_connection, "DROP TABLE en.imports")
        assert sources() == []

    def test_no_database(self, amagama_config):
        assert sources() == []


class TestSourcesReplyKept(object):
    """The reply is made once for the blocks read, not for each request (#3911)."""

    @pytest.fixture
    def app(self, load, monkeypatch, amagama_config):
        from amagama import titles
        amagama_config(ENABLE_DATA_ALTERING_API=True)
        run('initdb', '-s', 'en')
        load('gnome-51', 'af')
        made = []
        localise = titles.localise
        monkeypatch.setattr(titles, 'localise', lambda sources, lang: made.append(lang) or
                            localise(sources, lang))
        app = amagama_server_factory()
        app.made = made
        return app

    def test_made_once(self, app):
        with app.test_client() as client:
            first = client.get('/api/v1/sources/')
            second = client.get('/api/v1/sources/')
        assert first.get_data() == second.get_data()
        assert app.made == ['en']

    def test_made_again_when_blocks_read_again(self, app):
        with app.test_client() as client:
            client.get('/api/v1/sources/')
            app.tmdb.use_schemas('')
            client.get('/api/v1/sources/')
        assert app.made == ['en', 'en']

    def test_made_again_after_write(self, app):
        """A unit added through the write API is an import listed with the
        blocks: the reply is made again."""
        with app.test_client() as client:
            client.get('/api/v1/sources/')
            response = client.put('/api/v1/en/af/unit/Save', json={'source': 'Save',
                                                                    'target': 'Stoor'})
            assert response.status_code == 200
            listed = client.get('/api/v1/sources/').get_json()['sources']
        assert app.made == ['en', 'en']
        assert 'api' in [block['name'] for block in listed]

    def test_unchanged_reply_not_sent_again(self, app):
        with app.test_client() as client:
            first = client.get('/api/v1/sources/')
            assert first.headers['ETag']
            again = client.get('/api/v1/sources/',
                               headers={'If-None-Match': first.headers['ETag']})
        assert again.status_code == 304 and again.get_data() == b''

    def test_jsonp(self, app):
        with app.test_client() as client:
            plain = client.get('/api/v1/sources/').get_data(as_text=True)
            wrapped = client.get('/api/v1/sources/?jsoncallback=cb')
        assert wrapped.get_data(as_text=True) == 'cb(%s)' % plain
        assert 'ETag' not in wrapped.headers

    def test_most_recent_kept(self, app):
        """A reply asked for again is kept over ones asked for since."""
        from amagama.views import api
        with app.test_request_context('/api/v1/sources/'):
            api._sources_reply('l0')
            for n in range(1, api.SOURCES_REPLIES + 1):
                api._sources_reply('l0')
                api._sources_reply('l%d' % n)
            assert ('l0', False) in app.tmdb.sources_replies

    def test_bounded(self, app):
        from amagama.views import api
        with app.test_request_context('/api/v1/sources/'):
            for lang in ['l%d' % n for n in range(api.SOURCES_REPLIES + 2)]:
                api._sources_reply(lang)
            assert len(app.tmdb.sources_replies) == api.SOURCES_REPLIES
