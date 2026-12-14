#
# Copyright (C) amaGama contributors.
#
# This file is part of amaGama. It is distributed under the GPL3 or
# later license. See the LICENSE file for a copy of the license and
# the AUTHORS.md file for copyright and authorship information.


"""Choosing suggestions by source with ?exclude=, ?only= and ?weight= (#3406)."""

import pytest
from click.testing import CliRunner

from amagama.application import amagama_server_factory
from amagama.cli import manage
from amagama.source_options import SourceOptions, licence_allowed
from amagama.vendored import abstraction


class TestSourceOptions(object):

    def test_from_args(self):
        options = SourceOptions.from_args({'exclude': 'hosted-*, ', 'only': 'gnome-*,kde',
                                           'weight': 'gnome-*:1.5,hosted-*:0'})
        assert options.exclude == ['hosted-*']
        assert options.only == ['gnome-*', 'kde']
        assert options.weights == [('gnome-*', 1.5), ('hosted-*', 0.0)]

    def test_none(self):
        assert not SourceOptions.from_args({})

    def test_exclude_checks(self):
        options = SourceOptions.from_args({'exclude_checks': 'accel*, tags'})
        assert options and options.exclude_checks == ['accel*', 'tags']
        results = [{'target': 'a', 'quality': 100, 'sources': ['x'], 'checks': ['accelerators']},
                   {'target': 'b', 'quality': 90, 'sources': ['x'], 'checks': ['endpunc']},
                   {'target': 'c', 'quality': 80, 'sources': ['x']}]
        assert [r['target'] for r in options.choose(results, 5)] == ['b', 'c']

    def test_licence_args(self):
        options = SourceOptions.from_args({'licence': 'GPL-*, MIT'})
        assert options and options.licences == ('GPL-*', 'MIT')

    @pytest.mark.parametrize('value, kept', [
        ('', True), ('true', True), ('Yes', True), ('1', True),
        ('false', False), ('no', False), (' NO ', False), ('0', False)])
    def test_licence_inferred_args(self, value, kept):
        options = SourceOptions.from_args({'licence_inferred': value})
        assert options.licence_inferred is kept
        assert bool(options) is not kept

    @pytest.mark.parametrize('value', ['maybe', 'off', '2'])
    def test_bad_licence_inferred(self, value):
        with pytest.raises(ValueError):
            SourceOptions.from_args({'licence_inferred': value})

    @pytest.mark.parametrize('names, kept', [
        (['gnome-51', 'app'], ['gnome-51']),
        # Only sources with an inferred licence: left out.
        (['app'], None),
        ([], []),
    ])
    def test_kept_without_inferred(self, names, kept):
        """licence_inferred=false leaves out the sources whose licence was
        inferred (#4053); by default they count."""
        assert SourceOptions(licence_inferred=False).kept(names, inferred={'app'}) == kept
        assert SourceOptions().kept(names, inferred={'app'}) == names

    def test_licence_with_inferred(self):
        """licence treats an inferred licence as any other."""
        licences = {'gnome-51': 'GPL-2.0-or-later', 'app': 'GPL-3.0-only'}
        assert SourceOptions(licences=['GPL-*']).kept(['app'], licences, {'app'}) == ['app']
        assert SourceOptions(licences=['GPL-*'], licence_inferred=False).kept(
            ['gnome-51', 'app'], licences, {'app'}) == ['gnome-51']

    @pytest.mark.parametrize('expression, allowed, result', [
        ('GPL-2.0-or-later', ('GPL-*',), True),
        # A glob is matched whole: GPL-* isn't LGPL.
        ('LGPL-2.1-or-later', ('GPL-*',), False),
        # Either side of OR will do; every side of AND is needed.
        ('LGPL-2.1-or-later OR GPL-3.0-only', ('GPL-*',), True),
        ('MIT AND (Apache-2.0 OR BSD-3-Clause)', ('MIT', 'BSD-*'), True),
        ('MIT AND (Apache-2.0 OR BSD-3-Clause)', ('BSD-*',), False),
        # An exception only adds permissions.
        ('GPL-2.0-or-later WITH Classpath-exception-2.0', ('GPL-2.0-or-later',), True),
        # SPDX identifiers ignore case.
        ('GPL-2.0-or-later', ('gpl-*',), True),
        # ! leaves licences out; on its own, it allows every other licence.
        ('AGPL-3.0-only', ('*', '!AGPL-*'), False),
        ('AGPL-3.0-only', ('!AGPL-*',), False),
        ('MIT', ('!AGPL-*',), True),
        ('MIT OR AGPL-3.0-only', ('!AGPL-*',), True),
        ('MIT AND AGPL-3.0-only', ('!AGPL-*',), False),
        ('GPL-3.0-only', ('GPL-*', '!GPL-3.0-*'), False),
        ('GPL-2.0-only', ('GPL-*', '!GPL-3.0-*'), True),
        (None, ('*',), False),
        ('(MIT', ('*',), False),
        # license-expression gives None or an error of its own for these.
        (' ', ('*',), False),
        ('()', ('*',), False),
        (',', ('*',), False),
        ('(and +', ('*',), False),
    ])
    def test_licence_allowed(self, expression, allowed, result):
        assert licence_allowed(expression, allowed) is result

    @pytest.mark.parametrize('names, kept', [
        (['gnome-51', 'kde'], ['gnome-51']),
        (['kde'], None),
        # Unknown licences and unrecorded sources don't count as allowed.
        (['mixed'], None),
        ([], None),
    ])
    def test_kept_by_licence(self, names, kept):
        licences = {'gnome-51': 'GPL-2.0-or-later', 'kde': 'LGPL-2.1-or-later', 'mixed': None}
        assert SourceOptions(licences=['GPL-*']).kept(names, licences) == kept

    @pytest.mark.parametrize('weight', ['gnome', ':2', 'gnome:', 'gnome:x', 'gnome:-1',
                                        'gnome:11', 'gnome:nan', 'gnome:inf'])
    def test_bad_weight(self, weight):
        with pytest.raises(ValueError):
            SourceOptions.from_args({'weight': weight})

    @pytest.mark.parametrize('options, names, kept', [
        # A suggestion stays while any of its sources does.
        ({'exclude': ['hosted-*']}, ['gnome-51', 'hosted-x'], ['gnome-51']),
        ({'exclude': ['hosted-*']}, ['hosted-x'], None),
        # Unrecorded sources are left out only by only.
        ({'exclude': ['hosted-*']}, [], []),
        ({'only': ['gnome-*']}, [], None),
        ({'only': ['gnome-*']}, ['gnome-51', 'kde'], ['gnome-51']),
        ({'only': ['gnome-*'], 'exclude': ['gnome-50']}, ['gnome-50'], None),
    ])
    def test_kept(self, options, names, kept):
        assert SourceOptions(**options).kept(names) == kept

    def test_default_weights(self):
        defaults = {'hosted-x': 0.5, 'kde': 3}
        assert SourceOptions().weight(['hosted-x'], defaults) == 0.5
        assert SourceOptions().weight(['hosted-x', 'gnome-51'], defaults) == 1.0
        # A client's weight replaces the default.
        assert SourceOptions(weights=[('kde', 0.1)]).weight(['kde'], defaults) == 0.1

    def test_listed(self):
        names = ['b', 'a', 'kde', 'hosted-x', 'c']
        defaults = {'kde': 2, 'hosted-x': 0.5}
        # The heaviest first, then by name.
        assert SourceOptions().listed(names, defaults) == ['kde', 'a', 'b', 'c', 'hosted-x']
        assert SourceOptions().listed(names, defaults, 2) == ['kde', 'a']
        # A request's weight replaces the default, and a block it weighs is
        # always listed (#3910).
        options = SourceOptions(weights=[('hosted-*', 0.1)])
        assert options.listed(names, defaults, 2) == ['kde', 'hosted-x']
        assert options.listed(names, defaults, 0) == ['hosted-x']
        assert SourceOptions(weights=[('*', 1)]).listed(names, defaults, 1) == \
            ['a', 'b', 'c', 'hosted-x', 'kde']

    def test_weight(self):
        options = SourceOptions(weights=[('hosted-*', 0.5), ('*', 2)])
        assert options.weight([]) == 1.0
        assert options.weight(['hosted-x']) == 0.5
        # The first matching glob counts, and the best source.
        assert options.weight(['hosted-x', 'kde']) == 2
        assert SourceOptions(weights=[('hosted-*', 0.5)]).weight(['hosted-x', 'kde']) == 1.0


def po(*units):
    return 'msgid ""\nmsgstr "Content-Type: text/plain; charset=UTF-8\\n"\n' + ''.join(
        '\nmsgid "%s"\nmsgstr "%s"\n' % unit for unit in units)


LICENCES = {'gnome-51': 'GPL-2.0-or-later', 'hosted-x': 'MIT',
            'kde': 'LGPL-2.1-or-later OR GPL-3.0-only'}


@pytest.fixture
def client(amagama_config, tmp_path):
    runner = CliRunner()
    assert runner.invoke(manage, ('initdb', '-s', 'en')).exit_code == 0
    for block, units in (
            ('gnome-51', [('Open file', 'Maak lêer oop')]),
            ('hosted-x', [('Open file', 'Maak lêer oop'), ('Open file', 'Open lêer')]),
            ('kde', [('Open files', 'Maak lêers oop')])):
        for n, unit in enumerate(units):
            path = tmp_path / ('%s-%d.po' % (block, n))
            path.write_text(po(unit), encoding='utf-8')
            result = runner.invoke(manage, ('build_tmdb', '-s', 'en', '-t', 'af', '-i', str(path),
                                            '--block', block, '--licence', LICENCES[block]))
            assert result.exit_code == 0, result.output
    with amagama_server_factory().test_client() as client:
        yield client


def lookup(client, query=''):
    response = client.get('/api/v1/en/af/unit/Open file?' + query)
    assert response.status_code == 200
    return [(c['target'], c['sources']) for c in response.get_json()]


class TestLookup(object):

    def test_default(self, client):
        assert sorted(lookup(client)) == [
            ('Maak lêer oop', ['gnome-51', 'hosted-x']), ('Maak lêers oop', ['kde']),
            ('Open lêer', ['hosted-x'])]

    def test_exclude(self, client):
        assert sorted(lookup(client, 'exclude=hosted-*')) == [
            ('Maak lêer oop', ['gnome-51']), ('Maak lêers oop', ['kde'])]

    def test_only(self, client):
        assert lookup(client, 'only=kde') == [('Maak lêers oop', ['kde'])]

    def test_weight_reorders(self, client):
        assert lookup(client, 'weight=kde:2')[0] == ('Maak lêers oop', ['kde'])
        response = client.get('/api/v1/en/af/unit/Open file?weight=kde:2')
        # Quality is the similarity, not weighted.
        assert response.get_json()[0]['quality'] < 100

    def test_max_candidates_after_choosing(self, client):
        assert lookup(client, 'only=kde&max_candidates=1') == [('Maak lêers oop', ['kde'])]

    @pytest.mark.parametrize('value', ['0', '-1', '-3'])
    def test_max_candidates_below_one_is_the_default(self, client, value):
        assert lookup(client, 'max_candidates=' + value) == lookup(client)

    def test_bad_weight(self, client):
        assert client.get('/api/v1/en/af/unit/Open file?weight=kde').status_code == 400

    def test_licence(self, client):
        assert sorted(lookup(client, 'licence=GPL-*')) == [
            ('Maak lêer oop', ['gnome-51']), ('Maak lêers oop', ['kde'])]
        assert lookup(client, 'licence=MIT') == [
            ('Maak lêer oop', ['hosted-x']), ('Open lêer', ['hosted-x'])]
        assert lookup(client, 'licence=Apache-2.0') == []
        assert sorted(lookup(client, 'licence=!MIT')) == [
            ('Maak lêer oop', ['gnome-51']), ('Maak lêers oop', ['kde'])]


def record_inferred(names):
    app = amagama_server_factory()
    with app.app_context():
        app.tmdb.record_blocks('en', [(name, name, None, 1, None, True) for name in names])


class TestLicenceInferred(object):
    """?licence_inferred=false leaves out the suggestions only sources whose
    licence was inferred give (#4053)."""

    def test_lookup(self, client):
        record_inferred(['hosted-x'])
        with amagama_server_factory().test_client() as fresh:
            assert sorted(lookup(fresh, 'licence_inferred=false')) == [
                ('Maak lêer oop', ['gnome-51']), ('Maak lêers oop', ['kde'])]
            assert sorted(lookup(fresh)) == sorted(lookup(fresh, 'licence_inferred=true'))
            assert len(lookup(fresh)) == 3
            # licence treats the inferred licence as any other.
            assert lookup(fresh, 'licence=MIT') == [
                ('Maak lêer oop', ['hosted-x']), ('Open lêer', ['hosted-x'])]
            assert lookup(fresh, 'licence=MIT&licence_inferred=no') == []
            assert fresh.get('/api/v1/en/af/unit/Open file?licence_inferred=maybe').status_code \
                == 400

    def test_blocks_table_without_it(self, client, pg_connection):
        record_inferred(['hosted-x'])
        with pg_connection.cursor() as cursor:
            cursor.execute("ALTER TABLE en.blocks DROP COLUMN licence_inferred")
        pg_connection.commit()
        with amagama_server_factory().test_client() as fresh:
            # Data built before the column: none inferred, none left out.
            assert len(lookup(fresh, 'licence_inferred=false')) == 3

    def test_api_v2(self, client):
        record_inferred(['hosted-x'])
        query = abstraction.abstract('Open file')[0]
        with amagama_server_factory().test_client() as fresh:
            response = fresh.get('/api/v2/en/af/unit/', query_string={
                'q': query, 'av': abstraction.ABSTRACTION_VERSION, 'licence_inferred': 'false'})
            assert response.status_code == 200
            assert sorted(c['target'] for c in response.get_json()) == [
                'Maak lêer oop', 'Maak lêers oop']


def record_weights(weights):
    app = amagama_server_factory()
    with app.app_context():
        app.tmdb.record_blocks('en', [(name, name, None, weight) for name, weight in weights])


class TestDefaultWeights(object):

    def test_reorder_lookups(self, client):
        record_weights([('kde', 2), ('gnome-51', 1)])
        with amagama_server_factory().test_client() as fresh:
            assert lookup(fresh)[0] == ('Maak lêers oop', ['kde'])
            # A client's weight replaces the default.
            assert lookup(fresh, 'weight=kde:1')[0][0] != 'Maak lêers oop'

    def test_listed_in_sources(self, client):
        record_weights([('kde', 2)])
        with amagama_server_factory().test_client() as fresh:
            weights = {s['name']: s['weight']
                       for s in fresh.get('/api/v1/sources/').get_json()['sources']}
        assert weights == {'gnome-51': 1.0, 'hosted-x': 1.0, 'kde': 2.0}

    def test_blocks_table_without_weights(self, client, pg_connection):
        record_weights([('kde', 2)])
        with pg_connection.cursor() as cursor:
            cursor.execute("ALTER TABLE en.blocks DROP COLUMN weight")
        pg_connection.commit()
        with amagama_server_factory().test_client() as fresh:
            assert len(lookup(fresh)) == 3
            assert {s['weight'] for s in fresh.get('/api/v1/sources/').get_json()['sources']} \
                == {1.0}


class TestListedSources(object):

    @pytest.fixture
    def common(self, amagama_config, tmp_path, monkeypatch):
        """'Open' translated alike by 12 blocks, b00 to b11."""
        runner = CliRunner()
        assert runner.invoke(manage, ('initdb', '-s', 'en')).exit_code == 0
        for n in range(12):
            path = tmp_path / ('%d.po' % n)
            path.write_text(po(('Open', 'Oop')), encoding='utf-8')
            result = runner.invoke(manage, ('build_tmdb', '-s', 'en', '-t', 'af', '-i', str(path),
                                            '--block', 'b%02d' % n))
            assert result.exit_code == 0, result.output
        with amagama_server_factory().test_client() as client:
            yield client

    def get(self, client, path):
        response = client.get(path)
        assert response.status_code == 200
        [suggestion] = response.get_json()
        return suggestion['sources'], suggestion['sources_count']

    @pytest.mark.parametrize('prefix', ['/tmserver', '/api/v1'])
    def test_bounded(self, common, prefix):
        assert self.get(common, prefix + '/en/af/unit/Open') == (
            ['b%02d' % n for n in range(10)], 12)

    def test_bounded_v2(self, common):
        assert self.get(common, '/api/v2/en/af/unit/?q=Open&av=%d'
                        % abstraction.ABSTRACTION_VERSION) == (['b%02d' % n for n in range(10)], 12)

    def test_all(self, common):
        assert self.get(common, '/api/v1/en/af/unit/Open?sources=all') == (
            ['b%02d' % n for n in range(12)], 12)

    def test_weighted_blocks_listed(self, common):
        # A client weighing suggestions by blocks gets those it weighs.
        sources, count = self.get(common, '/api/v1/en/af/unit/Open?weight=b11:0.5')
        assert sources == ['b%02d' % n for n in range(9)] + ['b11'] and count == 12
        sources, count = self.get(common, '/api/v1/en/af/unit/Open?weight=b11:2')
        assert sources == ['b11'] + ['b%02d' % n for n in range(9)]

    def test_kept_sources_counted(self, common):
        assert self.get(common, '/api/v1/en/af/unit/Open?exclude=b0*') == (['b10', 'b11'], 2)


class TestAgreement(object):

    @pytest.fixture
    def delete(self, amagama_config, tmp_path):
        runner = CliRunner()
        assert runner.invoke(manage, ('initdb', '-s', 'en')).exit_code == 0
        # Imported first, so import order alone would prefer it.
        for block, target in (('odd', 'Slet'), ('gnome', 'Löschen'), ('kde', 'Löschen')):
            path = tmp_path / ('%s.po' % block)
            path.write_text(po(('Delete', target)), encoding='utf-8')
            result = runner.invoke(manage, ('build_tmdb', '-s', 'en', '-t', 'de', '-i', str(path),
                                            '--block', block))
            assert result.exit_code == 0, result.output
        with amagama_server_factory().test_client() as client:
            yield client

    def best(self, client, query=''):
        response = client.get('/api/v1/en/de/unit/Delete?max_candidates=1' + query)
        assert response.status_code == 200
        return [(c['target'], c['sources']) for c in response.get_json()]

    def test_more_sources_win_ties(self, delete):
        assert self.best(delete) == [('Löschen', ['gnome', 'kde'])]

    def test_excluded_sources_dont_count(self, delete):
        assert self.best(delete, '&exclude=kde') == [('Slet', ['odd'])]

    def test_weight_comes_first(self, delete):
        assert self.best(delete, '&weight=odd:2') == [('Slet', ['odd'])]
