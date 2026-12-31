"""Two inventories with directory libraries of the same folder name, loaded together."""
import os

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

import pytest
from PyQt6 import QtWidgets

import redvypr
import redvypr.items as ritems
from redvypr import metadata_sources as ms
from redvypr.widgets.redvypr_items_widget import NewItemDialog, RedvyprItemsWidget
from redvypr.widgets.redvypr_metadata_overview import RedvyprMetadataOverview


@pytest.fixture(scope='module')
def app():
    yield QtWidgets.QApplication.instance() or QtWidgets.QApplication([])


def inventory(root, repo, files_repo, ident, extra=''):
    library = root / repo / 'library'
    library.mkdir(parents=True)
    (library / ms.LIBRARY_MARKER).write_text(f'format: 1\ninventory: {ident}\n{extra}', encoding='utf-8')
    files = root / files_repo / ms.ATTACHMENTS_FOLDER
    files.mkdir(parents=True)
    (files / ms.ATTACHMENTS_MARKER).write_text(f'format: 1\ninventory: {ident}\n', encoding='utf-8')
    return str(library), str(files)


def item_file(library, itemtype, item_id):
    return os.path.join(library, 'items', itemtype, item_id + '.yaml')


def new_item(widget, itemtype, item_id, **kw):
    assert widget.create_item(itemtype, item_id, **kw), widget.status.text()


@pytest.fixture
def two(app, tmp_path):
    sensors = inventory(tmp_path, 'ces_library', 'ces_attachments', 'ce-sensors',
                        'name: ce-sensors Sensoren\ndescription: Sensoren und Kalibrierungen\n')
    general = inventory(tmp_path, 'inventory_redvypr', 'inventory_redvypr_files', 'general-devices')
    r = redvypr.Redvypr(hostname='libs', nogui=True)
    widget = RedvyprItemsWidget(r)
    for path in ms.libraries_of_folder(tmp_path):
        r.load_metadata_library(path)
    assert sorted(r.metadata_libraries) == sorted([sensors[0], general[0]])
    r.set_library_target(ritems.item_address('ntc_sensor', 'n1'), sensors[0])
    r.set_library_target(ritems.item_address('battery_pack', 'b1'), general[0])
    new_item(widget, 'ntc_sensor', 'n1', library=sensors[0])
    new_item(widget, 'battery_pack', 'b1', library=general[0])
    r.save_metadata_libraries()
    return r, widget, sensors, general, tmp_path


def test_names_are_unique():
    names = ms.library_names(['D:/a/library', 'D:/b/library'])
    assert list(names.values()) == ['library', 'b/library']


def test_entries_stay_in_their_library(two):
    r, widget, sensors, general, root = two
    assert os.path.isfile(item_file(sensors[0], 'ntc_sensor', 'n1'))
    assert os.path.isfile(item_file(general[0], 'battery_pack', 'b1'))
    assert not os.path.exists(item_file(sensors[0], 'battery_pack', 'b1'))
    # new items without a choice follow their type; a second save moves nothing
    new_item(widget, 'battery_pack', 'b2')
    new_item(widget, 'ntc_sensor', 'n2')
    r.save_metadata_libraries()
    r.save_metadata_libraries()
    assert os.path.isfile(item_file(general[0], 'battery_pack', 'b2'))
    assert os.path.isfile(item_file(sensors[0], 'ntc_sensor', 'n2'))
    assert r.library_unsaved() == []
    # loaded again by another instance: everything where it was, nothing to change
    other = redvypr.Redvypr(hostname='libs2', nogui=True)
    for path in r.metadata_libraries:
        other.load_metadata_library(path)
    for ref, library in (('battery_pack/b1', general[0]), ('battery_pack/b2', general[0]),
                         ('ntc_sensor/n1', sensors[0]), ('ntc_sensor/n2', sensors[0])):
        assert other.library_of(ritems.item_address(*ref.split('/'))) == library, ref
    other.save_metadata_libraries()
    assert all(n == {'written': 0, 'removed': 0} for n in other.last_save.values())
    other.reload_metadata_library(general[0])
    assert other.get_item('ntc_sensor/n1') is not None and other.get_item('battery_pack/b2') is not None


def test_attachments_go_to_their_inventory(two):
    r, widget, sensors, general, root = two
    photo = root / 'report.txt'
    photo.write_text('report')
    for ref, files in (('battery_pack/b1', general[1]), ('ntc_sensor/n1', sensors[1])):
        widget.current_ref = ref
        assert widget.add_attachment(str(photo)), widget.status.text()
        itemtype, item_id = ref.split('/')
        assert os.path.isdir(os.path.join(files, itemtype, item_id))
    # a copy into the other library takes its files along
    source = r.get_item('battery_pack/b1')
    new_item(widget, 'battery_pack', 'b3', source=source, copy_attachments=True, library=sensors[0])
    assert os.path.isdir(os.path.join(sensors[1], 'battery_pack', 'b3'))
    assert {f for f, _p in r.item_attachments_folders()} == {sensors[1], general[1]}


def test_dialog_and_overview(two):
    r, widget, sensors, general, root = two
    libraries = [(p, r.library_label(p), ms.library_info(p)[1]) for p in r.metadata_libraries]
    dlg = NewItemDialog(widget, itemtype='battery_pack', libraries=libraries, default_library=r.default_library)
    assert dlg.selected_library() == general[0]
    dlg.itemtype.setCurrentText('ntc_sensor')
    assert dlg.selected_library() == sensors[0]
    assert NewItemDialog(widget, libraries=libraries[:1]).selected_library() is None
    overview = RedvyprMetadataOverview(r)
    overview.refresh()
    names = {overview.libraries.item(row, 0).text() for row in range(overview.libraries.rowCount())}
    assert 'ce-sensors Sensoren' in names and len(names) == 2
    assert sensors[1] in overview.attachments.text() and general[1] in overview.attachments.text()


def test_calibration_follows_its_sensor(two):
    r, widget, sensors, general, root = two
    cal = {'key': 'calibration', 'value': {'sensor_model': 'ntc_sensor', 'sn': 'n1'}, 'constraints': {}}
    item = {'key': 'name', 'value': 'x', 'constraints': {}}
    storage = {ritems.item_address('battery_pack', 'x'): [item],
               ritems.item_address('ntc_sensor', 'n1'): [item],
               "@i:calibration and d:'ntc'": [cal]}
    targets = {ritems.item_address('battery_pack', 'x'): general[0], ritems.item_address('ntc_sensor', 'n1'): sensors[0]}
    out = ms.assign_library_entries(storage, [general[0], sensors[0]], targets=targets)
    assert "@i:calibration and d:'ntc'" in out[sensors[0]]


def test_item_list_shows_and_filters_the_library(two):
    r, widget, sensors, general, root = two
    widget.refresh()

    def rows():
        return {widget.tree.topLevelItem(i).text(0): widget.tree.topLevelItem(i).text(5)
                for i in range(widget.tree.topLevelItemCount())}
    assert not widget.tree.isColumnHidden(5)
    assert rows() == {'battery_pack/b1': r.library_label(general[0]), 'ntc_sensor/n1': 'ce-sensors Sensoren'}
    widget.library_filter.setCurrentIndex(widget.library_filter.findData(sensors[0]))
    assert list(rows()) == ['ntc_sensor/n1']
    widget.library_filter.setCurrentIndex(0)
    widget.search.setText('ce-sensors')
    widget.refresh()
    assert list(rows()) == ['ntc_sensor/n1']


def test_one_library_has_no_library_filter(app, tmp_path):
    library, _files = inventory(tmp_path, 'one', 'one_files', 'one')
    r = redvypr.Redvypr(hostname='libs1', nogui=True)
    r.load_metadata_library(library)
    widget = RedvyprItemsWidget(r)
    widget.refresh()
    assert not widget.tree.isColumnHidden(5) and widget.library_filter.isHidden()
