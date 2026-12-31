"""The same item in two loaded libraries: saving must not remove or overwrite one of the copies."""
import datetime
import os

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

import pytest

import redvypr
import redvypr.items as ritems
from redvypr import metadata_sources as ms

ADDRESS = ritems.item_address('item', 'one')


def time(month):
    return datetime.datetime(2026, month, 1, tzinfo=datetime.timezone.utc)


def write(path, name, month):
    if not os.path.splitext(path)[1]:
        os.makedirs(path)
    r = redvypr.Redvypr(hostname='write', nogui=True)
    r.add_item(ritems.get_item_type('item')(itemtype='item', id='one', name=name), valid_from=time(month))
    r.save_metadata_library(path)


def names_in(path):
    return sorted(e['value'] for e in ms.read_library_storage(path)[ADDRESS] if e['key'] == 'name')


def load(paths):
    r = redvypr.Redvypr(hostname='read', nogui=True)
    for p in paths:
        r.load_metadata_library(p)
    return r


@pytest.mark.parametrize('second', ['copy.sqlite', 'copy.yaml', 'other'])
@pytest.mark.parametrize('same', [True, False])
@pytest.mark.parametrize('reverse', [False, True])
def test_both_copies_survive(tmp_path, second, same, reverse):
    paths = [str(tmp_path / 'library'), str(tmp_path / second)]
    values = ['original', 'original' if same else 'copy']
    write(paths[0], values[0], 1)
    write(paths[1], values[1], 1 if same else 2)
    if reverse:
        paths, values = paths[::-1], values[::-1]
    r = load(paths)
    assert r.library_duplicates() == {ADDRESS: paths} and r.library_of(ADDRESS) == paths[0]
    r.save_metadata_libraries()
    r.save_metadata_libraries()
    assert [names_in(p) for p in paths] == [[v] for v in values]
    assert r.library_unsaved() == []
    # a change goes into the first library only
    item = r.get_item('item/one')
    r.add_item(item.model_copy(update={'name': 'changed'}), valid_from=time(6))
    assert r.library_unsaved() == [ADDRESS]
    r.save_metadata_libraries()
    assert 'changed' in names_in(paths[0]) and names_in(paths[1]) == [values[1]]
    assert r.library_unsaved() == []
    assert load(paths).library_duplicates_text()
