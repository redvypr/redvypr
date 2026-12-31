"""Redvypr.rem_metadata(): some keys, all entries of an address, matching addresses."""
import os

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

import pytest
from PyQt6 import QtWidgets

import redvypr

CTD, ADCP = "@d:'ctd'", "@d:'adcp'"


@pytest.fixture
def r():
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    r = redvypr.Redvypr(hostname='rem', nogui=True)
    r.add_metadata(CTD, {'location': 'Winch', 'owner': 'IOW'})
    r.add_metadata(ADCP, {'location': 'Hull'})
    yield r
    assert app is not None


def test_one_key(r):
    r.rem_metadata(CTD, metadata_keys=['owner'])
    assert r.get_metadata() == {CTD: {'location': 'Winch'}, ADCP: {'location': 'Hull'}}


@pytest.mark.parametrize('kwargs', [{}, {'metadata_keys': None}, {'metadata_keys': []}])
def test_all_entries_of_the_address(r, kwargs):
    r.rem_metadata(CTD, **kwargs)
    assert r.get_metadata() == {ADCP: {'location': 'Hull'}}


def test_unknown_address(r):
    r.rem_metadata("@d:'other'")
    assert set(r.get_metadata()) == {CTD, ADCP}


def test_matching_addresses(r):
    r.rem_metadata('@', metadata_keys=['location'], mode='matches')
    assert r.get_metadata() == {CTD: {'owner': 'IOW'}}


POS = "@d:'pos'"


@pytest.fixture
def history(r):
    for month, value in ((1, 'Kiel'), (5, 'Typo'), (8, 'Gotland')):
        r.add_metadata(POS, {'location': value}, valid_from=f'2026-{month:02d}-01T00:00:00Z')
    return r


def locations(r):
    return [e['value'] for e in r.get_metadata(POS, mode='all')]


def test_one_entry_of_the_history(history):
    r = history
    r.rem_metadata(POS, ['location'], [{'valid_from': '2026-05-01 00:00:00'}])      # another spelling of the time
    assert locations(r) == ['Kiel', 'Gotland']
    r.rem_metadata(POS, ['location'], [{'valid_from': '2026-05-01'}])
    r.rem_metadata(POS, ['other'], [{'valid_from': '2026-01-01'}])
    assert locations(r) == ['Kiel', 'Gotland']
    r.rem_metadata(POS, constraint_entries=[{'valid_until': None}])                 # the open one
    assert locations(r) == ['Kiel'] and 'location' not in r.get_metadata(POS, mode='merge')
    with pytest.raises(ValueError):
        r.rem_metadata(POS, constraint_entries=[{'valid_from': 'yesterday'}])
    r.rem_metadata(POS, values=['Kiel'])
    assert POS not in r.get_metadata(mode='expanded', time_range=('2020-01-01', '2030-01-01'))


def test_context(r):
    for site in ('lab', 'field'):
        r.add_metadata(CTD, {'cal': site}, constraints={'site': site})
    r.rem_metadata(CTD, ['cal'], [{'site': 'lab'}])
    assert [e['value'] for e in r.get_metadata(CTD, mode='all') if e['key'] == 'cal'] == ['field']


def test_delete_in_the_table(history):
    from redvypr import items
    from redvypr.widgets.redvypr_metadata_table import RedvyprMetadataTable
    r = history
    # differ only in the context, or only in the value
    r.add_metadata(POS, {'location': 'Gotland'}, constraints={'site': 'lab'}, valid_from='2026-08-01T00:00:00Z')
    r.add_items([items.Item(itemtype='logger', id='L1')])
    w = RedvyprMetadataTable(r, library_filter=True)

    def select(**wanted):
        w.table_view.clearSelection()
        for row, e in enumerate(w.base_model._raw_data):
            if e['source_address'] == wanted['address'] and str(e['value']) == wanted['value'] and \
                    e['constraints'].get('site') == wanted.get('site'):
                w.table_view.selectRow(w.proxy_model.mapFromSource(w.base_model.index(row, 0)).row())
                return
        raise AssertionError(wanted)

    assert not w.btn_delete.isEnabled() and w.delete_selected(confirm=lambda t: True) == 0
    select(address=POS, value='Gotland')
    asked = []
    assert w.btn_delete.isEnabled() and w.delete_selected(confirm=lambda t: asked.append(t)) == 0
    assert 'location = Gotland' in asked[0] and len(locations(r)) == 4
    w.proxy_model.set_column_filter_values(1, ['location'])
    select(address=POS, value='Gotland')
    assert w.delete_selected(confirm=lambda t: True) == 1
    left = [(e['value'], e['constraints'].get('site')) for e in r.get_metadata(POS, mode='all')]
    assert left == [('Kiel', None), ('Typo', None), ('Gotland', 'lab')]
    assert w.proxy_model.rowCount() == 5 and not w.btn_delete.isEnabled()           # the filter stays
    # the entries of the libraries are not deleted here
    w.refresh_and_clear_filters()
    w.show_library_entries.setChecked(True)
    row = next(i for i, e in enumerate(w.base_model._raw_data) if "di:'L1'" in e['source_address'])
    w.table_view.selectRow(w.proxy_model.mapFromSource(w.base_model.index(row, 0)).row())
    assert not w.btn_delete.isEnabled()
    w.close()


def test_delete_one_of_two_corrections(r):
    from redvypr.widgets.redvypr_metadata_table import RedvyprMetadataTable
    for value in ('A', 'B', 'C'):           # A and B: the same constraints, never valid
        r.add_metadata(POS, {'location': value}, valid_from='2026-05-01T00:00:00Z')
    w = RedvyprMetadataTable(r)
    row = next(i for i, e in enumerate(w.base_model._raw_data) if e['value'] == 'A')
    w.table_view.selectRow(row)
    assert w.delete_selected(confirm=lambda t: True) == 1 and locations(r) == ['B', 'C']
