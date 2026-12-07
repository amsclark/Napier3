"""A second spelling that finds more cases for a defendant the first one found.

Iowa Courts answers a case request out of the last result set it produced. A
defendant key is the docket name and date of birth, so two spellings of the
search (a full given name and an initial, say) can both list the same
defendant, and the second can list cases under that defendant that the first
did not. Those cases have to be asked for while the second spelling's results
are what ICOS is holding. Asked for after the first spelling's search, ICOS
keeps showing the page of the case before, three times, and Napier skips the
case as refused while the site is up. Seen on two production runs in
November and December 2026: the last four cases of a group skipped each time.

The names are invented and every case number is 00000-shaped. The repository
is public.
"""

import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import jobs
import tasks
import test_aliases
from test_aliases import (FakeClient, await_job, client, fake_icos,  # noqa: F401
                          results_for, written)

FIRST_ONLY = '00000 SRCR000000'     # listed by both spellings
LATE = '00000 OWCR000000'           # listed only by the second spelling
KEY = '1900-01-01 ALHAMEED, ALI'

FULL = ('Ali', '', 'Alhameed')
INITIAL = ('A', '', 'Alhameed')

RESULTS = {
    ('ALI', 'ALHAMEED'): [FIRST_ONLY],
    ('A', 'ALHAMEED'): [FIRST_ONLY, LATE],
}


class ResultSetClient(FakeClient):
    """Answers a case only if the last search listed it, as ICOS does."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.listed = set()
        self.refused = []

    def search(self, first, middle, last):
        self.searched.append((first, middle, last))
        self.trace.append(('search', (first.upper(), last.upper())))
        cases = RESULTS.get((first.upper(), last.upper()), [])
        self.listed = set(cases)
        return results_for('ALHAMEED', 'ALI', cases)

    def case_bundle(self, case_id):
        self.cases.append(case_id)
        self.trace.append(('case', case_id))
        if case_id not in self.listed:
            self.refused.append(case_id)
            raise tasks.IcosCaseRefused(
                "Iowa Courts is up but would not serve this case.")
        return b"<summary>", b"<charges>", b"<financials>"


@pytest.fixture(autouse=True)
def result_set_icos(fake_icos, monkeypatch):  # noqa: F811
    monkeypatch.setattr(tasks, 'IcosClient', ResultSetClient)
    yield


def search_then_build(client):  # noqa: F811
    form = {'username': 'ILATEST', 'password': 'secret',
            'firstname': [FULL[0], INITIAL[0]],
            'middlename': [FULL[1], INITIAL[1]],
            'lastname': [FULL[2], INITIAL[2]]}
    response = client.post('/search', data=form)
    search_id = response.headers['Location'].rsplit('/', 1)[-1]
    await_job(client, search_id)
    client.get('/results/' + search_id)
    assert jobs.get(search_id).result['keys'] == [KEY]
    started = client.post('/crs-job', json={'search_job_id': search_id,
                                            'keys': [KEY]})
    job_id = started.get_json()['job_id']
    return job_id, await_job(client, job_id)


class TestOneClientTwoSpellings:
    def test_the_late_case_is_asked_for_after_the_spelling_that_found_it(
            self, client):  # noqa: F811
        search_then_build(client)
        icos = FakeClient.instances[-1]
        assert icos.refused == [], icos.trace

    def test_every_case_reaches_the_workbook(self, client):  # noqa: F811
        job_id, state = search_then_build(client)
        assert state['status'] == 'done'
        assert sorted(written[-1]) == sorted([FIRST_ONLY, LATE])
        assert written[-1].count(FIRST_ONLY) == 1

    def test_the_retry_reselects_the_spelling_behind_the_late_case(
            self, client):  # noqa: F811
        """A short run's retry signs in fresh. The late case still has to
        follow the spelling that listed it."""
        original = ResultSetClient.case_bundle
        calls = {'n': 0}

        def fail_late_once(self, case_id):
            if case_id == LATE and calls['n'] == 0:
                calls['n'] += 1
                self.cases.append(case_id)
                self.trace.append(('case', case_id))
                raise tasks.IcosError("Iowa Courts did not answer.")
            return original(self, case_id)

        ResultSetClient.case_bundle = fail_late_once
        try:
            job_id, _ = search_then_build(client)
        finally:
            ResultSetClient.case_bundle = original
        assert jobs.get(job_id).result['retry'] is not None
        response = client.post('/retry/' + job_id,
                               data={'username': 'ILATEST',
                                     'password': 'secret'})
        retry_id = response.headers['Location'].rsplit('/', 1)[-1]
        await_job(client, retry_id)
        retry_icos = FakeClient.instances[-1]
        assert retry_icos.refused == [], retry_icos.trace
        assert LATE in written[-1]


class TestAClinicListWithAnAka:
    def test_the_late_case_follows_its_own_spelling(self, client):  # noqa: F811
        response = client.post('/batch', data={
            'username': 'ILATEST', 'password': 'secret',
            'roster': "Alhameed, Ali aka Alhameed, A"})
        search_id = response.headers['Location'].rsplit('/', 1)[-1]
        await_job(client, search_id)
        client.get('/roster/' + search_id)
        result = jobs.get(search_id).result
        picks = [{'client': index, 'keys': entry['keys']}
                 for index, entry in enumerate(result['clients'])
                 if entry['keys']]
        assert picks and picks[0]['keys'] == [KEY]
        started = client.post('/batch-crs', json={'search_job_id': search_id,
                                                  'picks': picks}).get_json()
        await_job(client, started['job_id'])
        icos = FakeClient.instances[-1]
        assert icos.refused == [], icos.trace
        assert sorted(written[-1]) == sorted([FIRST_ONLY, LATE])


# Three spellings. The first lists case C under one docket name; the second
# finds the picked defendant under another docket name, with case D only; the
# third lists C and D under that second docket name. C was never listed by the
# spelling that found the defendant, so it has to follow a spelling that did
# list it -- the first or the third -- and not the second.
SHARED_C = '00000 SRCR000001'
ONLY_D = '00000 OWCR000001'
SPACED = '1900-01-01 AL HAMEED, ALI'

THREE = [('Ali', '', 'Alhameed'), ('Ali', '', 'Al Hameed'),
         ('A', '', 'Al Hameed')]
THREE_RESULTS = {
    ('ALI', 'ALHAMEED'): ('ALHAMEED', [SHARED_C]),
    ('ALI', 'AL HAMEED'): ('AL HAMEED', [ONLY_D]),
    ('A', 'AL HAMEED'): ('AL HAMEED', [SHARED_C, ONLY_D]),
}


class ThreeSpellingClient(ResultSetClient):
    def search(self, first, middle, last):
        self.searched.append((first, middle, last))
        self.trace.append(('search', (first.upper(), last.upper())))
        surname, cases = THREE_RESULTS.get((first.upper(), last.upper()),
                                           ('NOBODY', []))
        self.listed = set(cases)
        return results_for(surname, 'ALI', cases)


class TestThreeSpellings:
    def test_a_case_follows_a_spelling_that_listed_it(
            self, client, monkeypatch):  # noqa: F811
        monkeypatch.setattr(tasks, 'IcosClient', ThreeSpellingClient)
        form = {'username': 'ILATEST', 'password': 'secret',
                'firstname': [p[0] for p in THREE],
                'middlename': [p[1] for p in THREE],
                'lastname': [p[2] for p in THREE]}
        response = client.post('/search', data=form)
        search_id = response.headers['Location'].rsplit('/', 1)[-1]
        await_job(client, search_id)
        client.get('/results/' + search_id)
        assert SPACED in jobs.get(search_id).result['keys']
        started = client.post('/crs-job', json={'search_job_id': search_id,
                                                'keys': [SPACED]})
        state = await_job(client, started.get_json()['job_id'])
        icos = FakeClient.instances[-1]
        assert icos.refused == [], icos.trace
        assert state['status'] == 'done'
        assert sorted(written[-1]) == sorted([SHARED_C, ONLY_D])
