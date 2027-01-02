"""The files an instance uses, adding libraries, databases and maps (redvypr.project_files) and the window."""
import os
import shutil
import sqlite3
import sys

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

import pytest
from PyQt6 import QtCore, QtWidgets

import redvypr
from redvypr import events, item_attachments, items, project, project_files
from redvypr import metadata_sources as ms
from redvypr.devices.plot import map_raster
from redvypr.metadata_sources import LoadCancelled
from redvypr.redvypr import merge_configuration
from redvypr.widgets.redvypr_files_widget import FilesWidget, NewLibraryDialog

MAP = 'redvypr.devices.plot.map_plot'
T0 = '2026-11-01T00:00:00+00:00'


@pytest.fixture(scope='module')
def app():
    yield QtWidgets.QApplication.instance() or QtWidgets.QApplication([])


@pytest.fixture
def r(app, tmp_path, monkeypatch):
    """An instance with an open project."""
    monkeypatch.setattr(sys, 'path', list(sys.path))
    monkeypatch.chdir(tmp_path)
    plain = redvypr.Redvypr(hostname='ship', nogui=True)
    file = plain.create_project(str(tmp_path / 'cruise'), use_current=False)
    return redvypr.Redvypr(config=merge_configuration(file), hostname='ship', nogui=True)


@pytest.fixture
def outside(tmp_path):
    folder = tmp_path / 'outside'
    folder.mkdir()
    return folder


def make_library(path, item_id='G1'):
    storage = {}
    items.add_item(storage, items.Item(itemtype='gadget', id=item_id, name='one'), valid_from=T0)
    ms.save_metadata_library(str(path), storage)
    return str(path)


def make_database(path):
    """A database as the writer makes it."""
    from redvypr.redvypr_datadict import create_redvypr_dict
    from redvypr.devices.db.db_engine_sqlite import DbSqlite, SqliteConfig
    from redvypr.devices.db.db_config_util import DbTableConfig, DbWriteConfig
    db = DbSqlite(SqliteConfig(filepath=str(path), storage='file', append_to_file=True, dt_newfile=0,
                               dt_newfile_unit='none', max_file_size_mb=None, write_config=DbWriteConfig(tables={
                                   'flat': DbTableConfig(tablename='flat', tabletype='data_flat', addresses=['@'])})))
    packet = create_redvypr_dict(device='cam', packetid='p', tu=1000, hostinfo={'host': 'h', 'tstart': 0, 'addr': None, 'uuid': 'u'})
    packet.update(t=1000, temp=1.0)
    db.insert_packet(packet)
    db.close()
    return str(path)


def entries(r, kind):
    return [e for e in project_files.list_files(r) if e.kind == kind]


def entry(r, name):
    return next(e for e in project_files.list_files(r) if e.name == name)


def inside(r, path):
    return project.inside(os.path.abspath(path), r.project.folder)


def test_sizes():
    assert [project_files.size_text(n) for n in (None, 0, 999, 1500, 250e6, 7.44e9, 5e12)] == [
        '', '0 B', '999 B', '1.5 kB', '250 MB', '7.4 GB', '5000 GB']


def test_libraries(r, outside):
    path = make_library(outside / 'sensors.yaml')
    assert project_files.add_library(r, path) == path and r.metadata_libraries[-1] == path
    with pytest.raises(ValueError):
        project_files.add_library(r, path)
    found = entry(r, 'sensors.yaml')
    assert found.state == '' and found.used_by == 'all item types'
    found.remove()
    assert len(r.metadata_libraries) == 1 and not r.list_items('gadget') and os.path.exists(path)
    # a copy
    copy = project_files.add_library(r, path, copy=True)
    assert inside(r, copy) == 'libraries/sensors.yaml' and len(r.list_items('gadget')) == 1
    with pytest.raises(FileExistsError):
        project_files.add_library(r, path, copy=True)
    # unsaved changes are shown and not thrown away
    r.add_item(items.Item(itemtype='gadget', id='G2'), valid_from=T0)
    assert entry(r, 'sensors.yaml').state == '1 unsaved'
    with pytest.raises(ValueError, match='not saved'):
        entry(r, 'sensors.yaml').remove()
    # no library
    (outside / 'text.yaml').write_text('- 1\n- 2\n')
    with pytest.raises(Exception):
        project_files.add_library(r, str(outside / 'text.yaml'), copy=True)
    assert sorted(os.listdir(os.path.join(r.project.folder, 'libraries'))) == [
        'attachments', 'project.yaml', 'sensors.yaml']


@pytest.mark.parametrize('name', ['sensors.yaml', 'sensors'])
def test_copy_with_attachments_without_git(r, outside, name):
    source = redvypr.Redvypr(hostname='lab', nogui=True)
    library = source.create_metadata_library(str(outside / name))
    source.add_item(items.Item(itemtype='gadget', id='G1'), valid_from=T0)
    item = source.list_items('gadget')[0]
    (outside / 'note.txt').write_text('calibrated')
    item_attachments.add_attachment(source, item, str(outside / 'note.txt'), source.item_attachments_folder(item))
    source.save_metadata_libraries()
    if os.path.isdir(library):
        os.makedirs(os.path.join(library, '.git'))
    copy = project_files.add_library(r, library, copy=True)
    item = r.list_items('gadget')[0]
    attachment = item_attachments.attachments_of(item)[0]
    path = item_attachments.attachment_path(r.item_attachments_folder(item), item, attachment)
    assert inside(r, path).startswith('libraries/') and open(path).read() == 'calibrated'
    assert not os.path.exists(os.path.join(copy, '.git'))


def test_library_which_is_missing_stays_in_the_configuration(r, outside, app):
    path = project_files.add_library(r, make_library(outside / 'sensors.yaml'))
    r.save_config(r.project.file)
    os.rename(path, outside / 'moved.yaml')
    later = redvypr.Redvypr(config=merge_configuration(r.project.file), hostname='ship', nogui=True)
    again = redvypr.Redvypr(config=merge_configuration(r.project.file), hostname='ship', nogui=True)
    found = entry(again, 'sensors.yaml')
    assert found.missing and again.metadata_libraries == r.metadata_libraries[:1]
    again.save_config(again.project.file)
    assert 'sensors.yaml' in open(r.project.file).read()
    found.set_path(str(outside / 'moved.yaml'))
    assert not again.libraries_not_loaded and len(again.list_items('gadget')) == 1
    assert not [e for e in project_files.list_files(again) if e.missing]
    # the drive is there again: the same path
    os.rename(outside / 'moved.yaml', path)
    entry(later, 'sensors.yaml').set_path(path)
    assert not later.libraries_not_loaded and path in later.metadata_libraries


def test_databases(r, outside):
    path = make_database(outside / 'old cruise.sqlite')
    linked = project_files.add_database(r, path)
    assert linked.name == 'old cruise' and linked.filepath == path
    with pytest.raises(ValueError):
        project_files.add_database(r, path)
    copied = project_files.add_database(r, path, copy=True)
    assert copied.name == 'old cruise 2' and inside(r, copied.filepath) == 'data/old cruise.sqlite'
    assert [s.address.split()[0] for s in r.get_datasource_reader(copied.name).datastreams()] == ['temp']
    os.rename(path, outside / 'x.sqlite')
    assert entry(r, 'old cruise').missing
    entry(r, 'old cruise').set_path(str(outside / 'x.sqlite'))
    assert r.get_datasource('old cruise').filepath == str(outside / 'x.sqlite')
    entry(r, 'old cruise 2').remove()
    assert [d.name for d in r.datasources] == ['old cruise'] and os.path.exists(copied.filepath)
    (outside / 'no.sqlite').write_text('text')
    with pytest.raises(Exception):
        project_files.add_database(r, str(outside / 'no.sqlite'), copy=True)
    assert os.listdir(os.path.join(r.project.folder, 'data')) == ['old cruise.sqlite']


def test_copy_of_a_database_in_use(outside):
    source, target = str(outside / 'a.db'), str(outside / 'b.db')
    c = sqlite3.connect(source)
    c.execute('CREATE TABLE t (x)')
    c.executemany('INSERT INTO t VALUES (?)', [(i,) for i in range(1000)])
    c.commit()
    c.execute('INSERT INTO t VALUES (-1)')          # not committed yet
    reported = []
    project_files.copy_path(source, target, lambda *a: reported.append(a))
    c.close()
    assert sqlite3.connect(target).execute('SELECT COUNT(*) FROM t').fetchone() == (1000,) and reported


def test_cancelled_copy_leaves_nothing(outside):
    (outside / 'folder').mkdir()
    for name in 'ab':
        (outside / 'folder' / name).write_bytes(b'1' * 10)
    calls = []

    def progress(*_args):
        calls.append(1)
        if len(calls) == 2:
            raise LoadCancelled()
    with pytest.raises(LoadCancelled):
        project_files.copy_path(str(outside / 'folder'), str(outside / 'copy'), progress)
    assert os.listdir(outside) == ['folder'] and len(os.listdir(outside / 'folder')) == 2


@pytest.mark.skipif(not map_raster.available(), reason='needs rasterio')
def test_maps(r, outside):
    (outside / 'depth.tif').write_bytes(b'x')
    (outside / 'depth.tfw').write_text('1')
    (outside / 'other.tfw').write_text('1')
    assert not project_files.maps_of(r)
    r.add_device(devicemodulename=MAP)
    (name, device, config), = project_files.maps_of(r)
    project_files.add_map(str(outside / 'depth.tif'), device, config, r, copy=True)
    linked = project_files.add_map(str(outside / 'depth.tif'), device, config, r)
    assert sorted(os.listdir(os.path.join(r.project.folder, 'maps'))) == ['depth.tfw', 'depth.tif']
    found = entries(r, project_files.MAP)
    assert [e.used_by for e in found] == ['map_plot reads'] * 2 and inside(r, found[0].path) == 'maps/depth.tif'
    found[0].remove()
    assert config.rasters == [linked]
    entry(r, 'depth').set_path(str(outside / 'new.tif'))
    assert linked.filename == str(outside / 'new.tif') and entry(r, 'depth').missing


def test_files_of_devices(r):
    r.add_device(devicemodulename='redvypr.devices.db.sqlite_writer')
    r.add_device(devicemodulename='redvypr.devices.fileio.file_reader')
    config = r.devices[-1]['device'].custom_config
    config.files += ['a.txt', r.project.file]
    written, = [e for e in entries(r, project_files.DATA) if e.output]
    assert written.used_by == 'sqlite_writer writes' and written.state == ''       # it is not there yet, that is no problem
    a, b = [e for e in entries(r, project_files.DATA) if not e.output]
    assert a.missing and not b.missing
    a.set_path(r.project.file)
    assert config.files == [r.project.file] * 2


def test_window(r, outside, monkeypatch, app):
    w = FilesWidget(r)

    def rows():
        out = {}
        for i in range(w.tree.topLevelItemCount()):
            top = w.tree.topLevelItem(i)
            out[top.text(0)] = [[top.child(k).text(c) for c in range(5)] for k in range(top.childCount())]
        return out

    def select(name):
        w.tree.setCurrentItem(next(i for i in w.tree.findItems(name, QtCore.Qt.MatchFlag.MatchRecursive, 0)))
    assert list(rows()) == ['Configuration', 'Libraries', 'Data', 'Maps']
    assert rows()['Configuration'][0][2] == 'redvypr.yaml' and rows()['Libraries'][0][:3] == [
        'cruise', 'station, event', 'libraries/project.yaml']
    assert not w.map_button.isEnabled() and not w.remove_button.isEnabled()
    library = make_library(outside / 'sensors.yaml')
    answers = [None, True, False]
    monkeypatch.setattr(w, 'ask_copy', lambda paths, prefer_copy: answers.pop(0))
    monkeypatch.setattr(QtWidgets.QFileDialog, 'getOpenFileNames', lambda *a, **k: ([library], ''))
    w.add_library_file()                        # cancelled
    assert len(rows()['Libraries']) == 2        # with the attachments
    w.add_library_file()
    assert rows()['Libraries'][1][2] == 'libraries/sensors.yaml' and 'loaded' in w.message.text()
    select('sensors.yaml')
    assert w.remove_button.isEnabled() and not w.locate_button.isEnabled()
    w.remove()
    assert len(rows()['Libraries']) == 2
    monkeypatch.setattr(QtWidgets.QFileDialog, 'getOpenFileNames', lambda *a, **k: ([str(outside / 'missing.sqlite')], ''))
    w.add_database()                            # an error is shown
    assert w.message.styleSheet() and not r.datasources
    # unsaved events
    events.create_now(r)
    w.refresh()
    assert rows()['Libraries'][0][4] == '1 unsaved'
    w.close()


def test_question_copy_or_link(r, outside, monkeypatch):
    w = FilesWidget(r)
    path = make_library(outside / 'sensors.yaml')
    asked = []
    for start, result in (('Copy into the project (', True), ('Link', False), ('Cancel', None)):
        def run(box, start=start):
            button = next(b for b in box.buttons() if b.text().replace('&', '').startswith(start))
            asked.append(start)
            monkeypatch.setattr(QtWidgets.QMessageBox, 'clickedButton', lambda _self: button)
        monkeypatch.setattr(QtWidgets.QMessageBox, 'exec', run)
        assert w.ask_copy([path], True) is result
    assert w.ask_copy([r.project.file], True) is False and len(asked) == 3      # in the project already: no question


def test_dialogs(r, app):
    folder = os.path.join(r.project.folder, 'libraries')
    dialog = NewLibraryDialog(folder)
    assert not dialog.ok.isEnabled()
    dialog.name.setText('project')              # exists
    assert not dialog.ok.isEnabled()
    dialog.name.setText('moorings')
    assert dialog.ok.isEnabled() and dialog.itemtypes() is None
    dialog.types.setCurrentIndex(1)
    assert dialog.itemtypes() == ['station', 'event']


def test_menu_window_of_a_dashboard_map(app, outside, tmp_path, monkeypatch):
    """A raster added in the window is shown by the map of a dashboard."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(map_raster, 'available', lambda: True)
    from redvypr.redvypr_main_widget import redvyprMainWidget
    main = redvyprMainWidget(width=800, height=600, hostname='ship', config=redvypr.RedvyprConfig(hostname='ship'))
    r = main.redvypr_widget.redvypr
    r.add_device(devicemodulename='redvypr.devices.plot.dashboard')
    board = r.devices[-1]['device'].redvyprdevicewidget
    board.add_plot('Map')
    files = main.redvypr_widget.open_files()
    assert files.map_button.isEnabled() and 'No project' in files.title.text()
    monkeypatch.setattr(QtWidgets.QFileDialog, 'getOpenFileNames', lambda *a, **k: ([str(outside / 'depth.tif')], ''))
    files.add_map()
    mapplot = next(iter(board.plot_widgets.values()))
    assert [layer.config.name for layer in mapplot.layers] == ['depth']
    assert main.redvypr_widget.open_files() is files
    assert main.redvypr_widget.devicetabs.currentWidget() is main.redvypr_widget.project_widget
