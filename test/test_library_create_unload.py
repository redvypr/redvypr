"""Creating an empty library, libraries for certain item types and unloading a library."""
import os

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

import pytest
from PyQt6 import QtWidgets

import redvypr
import redvypr.items as ritems
from redvypr import metadata_sources as ms
from redvypr.widgets import redvypr_items_widget


@pytest.fixture(scope='module')
def app():
    yield QtWidgets.QApplication.instance() or QtWidgets.QApplication([])


@pytest.fixture
def r(app):
    return redvypr.Redvypr(hostname='libs', nogui=True)


def add(r, itemtype, item_id, **fields):
    item = ritems.Item(itemtype=itemtype, id=item_id, **fields)
    r.add_item(item, valid_from='2020-01-01T00:00:00+00:00' if not r.get_item(item.ref) else None)


def ids(r, itemtype=None):
    return sorted(i.id for i in r.list_items(itemtype))


@pytest.mark.parametrize('name', ['places.yaml', 'places'])
def test_library_for_a_type(r, tmp_path, name):
    path = r.create_metadata_library(str(tmp_path / name), itemtypes=['place'], name='Places of 2026')
    with pytest.raises(FileExistsError):
        r.create_metadata_library(path)
    assert r.metadata_libraries == [path] and r.library_label(path) == 'Places of 2026'
    add(r, 'place', 'p1', name='A')
    add(r, 'logger', 'l1', name='B')        # stays in the configuration
    assert len(r.library_unsaved()) == 1 and len(r.library_unsaved_of(path)) == 1
    assert r.save_metadata_libraries() == {path: 1}
    assert not r.library_unsaved() and ms.library_itemtypes(path) == ['place'] and r.library_label(path) == 'Places of 2026'
    assert list(ms.read_library_storage(path)) == [ritems.item_address('place', 'p1')]
    # with a general library the logger has a place
    general = r.create_metadata_library(str(tmp_path / 'general.yaml'))
    add(r, 'place', 'p2')
    r.save_metadata_libraries()
    assert len(ms.read_library_storage(path)) == 2
    assert list(ms.read_library_storage(general)) == [ritems.item_address('logger', 'l1')]


def test_general_library_first(r, tmp_path):
    """The first item of a type goes into the library made for it, not into the first one."""
    general = r.create_metadata_library(str(tmp_path / 'general.yaml'))
    places = r.create_metadata_library(str(tmp_path / 'places.yaml'), itemtypes=['place'])
    add(r, 'logger', 'l1')
    add(r, 'place', 'p1')
    assert r.default_library('place') == places and r.default_library('logger') == general
    assert r.save_metadata_libraries() == {general: 1, places: 1}


def test_unload(r, tmp_path):
    one, two = (r.create_metadata_library(str(tmp_path / f'{n}.yaml'), itemtypes=['place']) for n in ('one', 'two'))
    add(r, 'logger', 'l1')
    for item_id, path in (('p1', one), ('p2', two)):
        r.set_library_target(ritems.item_address('place', item_id), path)
        add(r, 'place', item_id, name='old')
    r.save_metadata_libraries()
    add(r, 'place', 'p1', name='new')
    before = open(one, encoding='utf-8').read()
    with pytest.raises(ValueError, match='1 changes'):
        r.unload_metadata_library(one)
    assert r.unload_metadata_library(one, discard=True) == 1
    assert r.metadata_libraries == [two] and ids(r) == ['l1', 'p2'] and not r.library_unsaved()
    assert open(one, encoding='utf-8').read() == before
    with pytest.raises(ValueError, match='not loaded'):
        r.unload_metadata_library(one)
    r.load_metadata_library(one)
    assert ids(r, 'place') == ['p1', 'p2'] and r.get_item('place/p1').name == 'old'
    # a new item which is not in the file yet, and a removed one
    r.set_library_target(ritems.item_address('place', 'p3'), one)
    add(r, 'place', 'p3')
    r.remove_item('place/p1')
    assert len(r.library_unsaved_of(one)) == 2 and not r.library_unsaved_of(two)
    r.unload_metadata_library(one, discard=True)
    assert ids(r, 'place') == ['p2'] and not r.library_unsaved()


@pytest.mark.parametrize('first', [True, False])
def test_unload_a_copy(r, tmp_path, first):
    """An item in two libraries stays with the values of the other one."""
    storages = []
    for name, value in (('a', 'from a'), ('b', 'from b')):
        path = str(tmp_path / f'{name}.yaml')
        storage = {}
        ritems.add_item(storage, ritems.Item(itemtype='place', id='p1', name=value, comment=name),
                        valid_from='2020-01-01T00:00:00+00:00')
        ms.save_metadata_library(path, storage)
        r.load_metadata_library(path)
        storages.append((path, value))
    (gone, _v), (stays, value) = storages if first else storages[::-1]
    r.unload_metadata_library(gone, discard=True)
    assert r.get_item('place/p1').name == value and r.library_of(ritems.item_address('place', 'p1')) == stays
    assert not r.library_unsaved()
    r.save_metadata_libraries()
    loaded = redvypr.Redvypr(hostname='again', nogui=True)
    loaded.load_metadata_library(stays)
    assert loaded.get_item('place/p1').name == value and len(loaded.get_item_history('place/p1')) == \
        len(r.get_item_history('place/p1'))


def test_unload_a_copy_keeps_changes(r, tmp_path):
    for name in ('a', 'b'):
        path = str(tmp_path / f'{name}.yaml')
        storage = {}
        ritems.add_item(storage, ritems.Item(itemtype='place', id='p1', name='old'), valid_from='2020-01-01T00:00:00+00:00')
        ms.save_metadata_library(path, storage)
        r.load_metadata_library(path)
    add(r, 'place', 'p1', name='new')
    first, second = r.metadata_libraries
    r.unload_metadata_library(second, discard=True)
    assert r.get_item('place/p1').name == 'new' and len(r.library_unsaved_of(first)) == 1
    names = [e['value'] for e in r.get_item_history('place/p1') if e['key'] == 'name']
    assert sorted(names) == ['new', 'old']


def test_question(r, tmp_path, monkeypatch):
    path = r.create_metadata_library(str(tmp_path / 'one.yaml'), itemtypes=['place'])
    add(r, 'place', 'p1')
    buttons = QtWidgets.QMessageBox.StandardButton
    answers = [buttons.Cancel, buttons.Save]
    monkeypatch.setattr(QtWidgets.QMessageBox, 'question', lambda *a, **k: answers.pop(0))
    assert not redvypr_items_widget.unload_with_question(None, r, path) and r.metadata_libraries
    assert redvypr_items_widget.unload_with_question(None, r, path) and not r.metadata_libraries
    assert len(ms.read_library_storage(path)) == 1 and not ids(r)
