"""Copying items into other libraries and moving them between loaded ones (redvypr.item_copy)."""
import os

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

import pytest
from PyQt6 import QtCore

import redvypr
import redvypr.item_copy as ic
import redvypr.items as ritems
from redvypr import metadata_sources as ms


def make(path, *items):
    os.makedirs(path, exist_ok=True)
    r = redvypr.Redvypr(hostname='write', nogui=True)
    for itemtype, item_id, fields in items:
        r.add_item(ritems.get_item_type(itemtype)(itemtype=itemtype, id=item_id, **fields))
    r.save_metadata_library(path)


def calibration(sn):
    address = f"@i:calibration and d:'ntc' and di:'{sn}'"
    return {address: {'calibration': {'calibration_type': 'ntc', 'sensor_model': 'ntc_sensor', 'sn': sn,
                                      'calibration_uuid': 'uuid-' + sn, 'date': '2026-01-01T00:00:00Z',
                                      'coeff': [1.0, 2.0]}}}


def load(*paths):
    r = redvypr.Redvypr(hostname='read', nogui=True)
    for p in paths:
        r.load_metadata_library(p)
    return r


def refs(r):
    return sorted(i.ref for i in r.list_items())


@pytest.fixture
def setup(tmp_path):
    a, b = str(tmp_path / 'a' / 'library'), str(tmp_path / 'b' / 'library')
    make(a, ('item', 'board', {}), ('ntc_sensor', 's1', {'parent': 'item/board'}), ('ntc_sensor', 's2', {}))
    make(b, ('item', 'other', {}))
    for library, ident in ((a, 'inv-a'), (b, 'inv-b')):      # like two repositories with their files
        with open(os.path.join(library, ms.LIBRARY_MARKER), 'a', encoding='utf-8') as f:
            f.write(f'inventory: {ident}\n')
        files = os.path.join(os.path.dirname(library), ms.ATTACHMENTS_FOLDER)
        os.makedirs(files)
        with open(os.path.join(files, ms.ATTACHMENTS_MARKER), 'w', encoding='utf-8') as f:
            f.write(f'format: 1\ninventory: {ident}\n')
    r = load(a, b)
    r.set_metadata_from_dict(calibration('s1'))
    r.save_metadata_libraries()
    photo = tmp_path / 'photo.txt'
    photo.write_text('photo')
    import redvypr.item_attachments as att
    att.add_attachment(r, r.get_item('ntc_sensor/s1'), str(photo), r.item_attachments_folder(library=a))
    r.save_metadata_libraries()
    return r, a, b, tmp_path


def files_of(r, ref):
    import redvypr.item_attachments as att
    item = r.get_item(ref)
    base = r.item_attachments_folder(item)
    return [os.path.isfile(att.attachment_path(base, item, x)) for x in att.attachments_of(item)]


@pytest.mark.parametrize('name', ['export', 'export.sqlite', 'export.yaml'])
def test_copy_to_a_new_library(setup, name):
    r, a, b, root = setup
    target = str(root / 'out' / name)
    os.makedirs(os.path.dirname(target))
    result = ic.copy_to(r, ['item/board'], target, mounted=True)
    assert (result.items, result.calibrations, result.files) == (2, 1, 1), result.text()
    other = load(target)
    assert refs(other) == ['item/board', 'ntc_sensor/s1']
    assert files_of(other, 'ntc_sensor/s1') == [True]
    # again, another item: added, the first ones stay
    ic.copy_to(r, ['ntc_sensor/s2'], target, attachments=False)
    assert refs(load(target)) == ['item/board', 'ntc_sensor/s1', 'ntc_sensor/s2']
    assert refs(r) == ['item/board', 'item/other', 'ntc_sensor/s1', 'ntc_sensor/s2']
    assert r.library_unsaved() == []


def test_copy_refuses_loaded_libraries_and_other_files(setup):
    r, a, b, root = setup
    note = root / 'note.yaml'
    note.write_text('a: 1\n')
    for target in (a, str(note), str(root)):
        with pytest.raises(ValueError):
            ic.copy_to(r, ['item/board'], target)
    assert note.read_text() == 'a: 1\n'


def test_copy_a_whole_library(setup):
    r, a, b, root = setup
    result = ic.copy_library_to(r, a, str(root / 'all'))
    assert (result.items, result.calibrations) == (3, 1)
    assert refs(load(str(root / 'all'))) == ['item/board', 'ntc_sensor/s1', 'ntc_sensor/s2']


@pytest.mark.parametrize('target', ['library', 'target.sqlite'])
def test_move_between_loaded_libraries(setup, target):
    r, a, b, root = setup
    if target != 'library':
        b = str(root / 'b' / target)
        make_path = str(root / 'b' / target)
        ms.save_metadata_library(make_path, {})
        r.load_metadata_library(make_path)
    result = ic.move_to_library(r, ['item/board'], b, mounted=True)
    # an SQLite library names no inventory: the files stay where they are
    moved_files = 1 if target == 'library' else 0
    assert (result.items, result.calibrations, result.files) == (2, 1, moved_files), result.text()
    assert r.library_unsaved() == [] and r.library_duplicates() == {}
    assert r.library_of(ritems.item_address('ntc_sensor', 's1')) == b
    assert files_of(r, 'ntc_sensor/s1') == [True]
    assert refs(load(a)) == ['ntc_sensor/s2']
    moved = load(b)
    assert {'item/board', 'ntc_sensor/s1'} <= set(refs(moved))
    assert len(ms.library_entries(moved._copy_metadata())) >= 3      # with the calibration
    # and back again (from an SQLite library as well)
    ic.move_to_library(r, ['item/board'], a, mounted=True)
    assert refs(load(a)) == ['item/board', 'ntc_sensor/s1', 'ntc_sensor/s2']
    assert 'item/board' not in refs(load(b))
    assert not any(kind == 'calibration' for kind, _e in
                   ms.library_entries(ms.read_library_storage(b)).values()) if os.path.exists(b) else True
    assert files_of(r, 'ntc_sensor/s1') == [True]


def test_menu_of_the_selected_items(setup):
    from PyQt6 import QtWidgets
    from redvypr.widgets.item_copy_dialogs import CopyDialog, MoveDialog
    from redvypr.widgets.redvypr_items_widget import RedvyprItemsWidget
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    r, a, b, root = setup
    widget = RedvyprItemsWidget(r)
    widget.refresh()
    widget.tree.clearSelection()
    for row in widget.tree.findItems('ntc_sensor/s', QtCore.Qt.MatchFlag.MatchStartsWith |
                                     QtCore.Qt.MatchFlag.MatchRecursive):
        row.setSelected(True)
    assert sorted(widget.selected_refs()) == ['ntc_sensor/s1', 'ntc_sensor/s2']
    assert [x.text() for x in widget.context_menu().actions()] == ['Copy 2 items to ...',
                                                                   'Move 2 items to library ...']
    assert widget.copy_selected(target=str(root / 'x.sqlite'), attachments=False, mounted=False).items == 2
    assert widget.copy_library(library=b, target=str(root / 'y'), attachments=True).items == 1
    assert widget.move_selected(library=b, attachments=True, mounted=True).items == 2, widget.status.text()
    assert refs(load(b)) == ['item/other', 'ntc_sensor/s1', 'ntc_sensor/s2']
    libraries = [(a, 'a'), (b, 'b')]
    dialog = CopyDialog(libraries=libraries, mounted=False)
    dialog.target.setText('t')
    assert dialog.values() == {'target': 't', 'attachments': True, 'library': a}
    assert MoveDialog(libraries=libraries).values()['library'] == a
