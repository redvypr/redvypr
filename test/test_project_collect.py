"""Collect files: everything a project uses from outside is copied into it."""
import os
import shutil

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

import pytest
from PyQt6 import QtCore, QtWidgets

import redvypr
from redvypr import item_attachments, items, project, project_collect as pc, project_files
from redvypr import metadata_sources as ms
from redvypr.datasource import DataSourceConfig
from redvypr.metadata_sources import LoadCancelled
from redvypr.redvypr import merge_configuration
from redvypr.widgets.redvypr_collect_widget import CollectDialog
from redvypr.widgets.redvypr_files_widget import FilesWidget
from test_project_files import MAP, T0, app, inside, make_database, make_library, outside, r      # noqa: F401 (fixtures)

WRITER, READER = 'redvypr.devices.db.sqlite_writer', 'redvypr.devices.fileio.file_reader'


def content(folder):
    """{path: bytes} of all files."""
    out = {}
    for base, _folders, names in os.walk(folder):
        for name in names:
            if name.endswith(('-shm', '-wal')):         # of SQLite, while a database is open
                continue
            path = os.path.join(base, name)
            with open(path, 'rb') as f:
                out[os.path.relpath(path, folder).replace(os.sep, '/')] = f.read()
    return out


def by_name(plan):
    return {e.name: e for e in plan}


def lab(path, inventory=None, note='calibrated'):
    """A library of another instance with an item that has an attachment."""
    source = redvypr.Redvypr(hostname='lab', nogui=True)
    ms.create_metadata_library(str(path), inventory=inventory)
    source.load_metadata_library(str(path))
    if inventory:
        ms.create_attachments_folder(os.path.join(os.path.dirname(path), 'files'), inventory)
    source.add_item(items.Item(itemtype='gadget', id='G1'), valid_from=T0)
    item, = source.list_items('gadget')
    text = os.path.join(os.path.dirname(path), 'note.txt')
    with open(text, 'w') as f:
        f.write(note)
    item_attachments.add_attachment(source, item, text, source.item_attachments_folder(item))
    source.save_metadata_libraries()
    return str(path)


def attachment(r, name='gadget'):
    item, = r.list_items(name)
    return item_attachments.attachment_path(r.item_attachments_folder(item), item, item_attachments.attachments_of(item)[0])


def test_nothing_to_do(r, app):
    assert pc.make_plan(r) == []
    with pytest.raises(ValueError):
        pc.make_plan(redvypr.Redvypr(hostname='plain', nogui=True))


def test_everything_and_the_folder_alone_is_enough(r, outside, tmp_path, monkeypatch):
    library = lab(outside / 'sensors.yaml')
    r.load_metadata_library(library)
    database = make_database(outside / 'old.sqlite')
    r.add_datasource(DataSourceConfig(name='old', filepath=database))
    (outside / 'depth.tif').write_bytes(b'x' * 1000)
    (outside / 'depth.tfw').write_text('1')
    (outside / 'depth.tif.ovr').write_text('2')
    (outside / 'lines.txt').write_text('a\nb\n')
    r.add_device(devicemodulename=MAP)
    config = r.devices[-1]['device'].custom_config
    from redvypr.devices.plot.map_plot import ConfigMapCsv, ConfigMapVector, ConfigMapRaster, ConfigMapStationLibrary
    config.layers += [ConfigMapRaster(filename=str(outside / 'depth.tif'), name=n) for n in ('deep', 'shallow')]
    (outside / 'points.csv').write_text('lat,lon\n54,12\n')
    config.layers.append(ConfigMapCsv(filename=str(outside / 'points.csv')))
    for ending in ('shp', 'shx', 'dbf', 'prj'):
        (outside / f'area.{ending}').write_text('1')
    config.layers.append(ConfigMapVector(filename=str(outside / 'area.shp')))
    config.station_library = library
    config.station_libraries.append(ConfigMapStationLibrary(path=library, visible=False))
    r.add_device(devicemodulename=READER)
    r.devices[-1]['device'].custom_config.files += [str(outside / 'lines.txt'), str(outside / 'gone.txt')]
    before = content(outside)

    plan = by_name(pc.make_plan(r))
    assert set(plan) == {'sensors.yaml', 'old.sqlite', 'depth.tif', 'points.csv', 'area.shp', 'lines.txt', 'gone.txt'}
    assert plan['depth.tif'].size == 1002 and plan['depth.tif'].used_by == ['map_plot reads']
    assert plan['sensors.yaml'].size == os.path.getsize(library) + len('calibrated')
    assert plan['sensors.yaml'].note == 'with 1 attachment'
    assert not plan['gone.txt'].possible and plan['gone.txt'].note == 'missing'
    with pytest.raises(ValueError, match='missing'):
        pc.collect(r, plan.values())
    result = pc.collect(r, [e for e in plan.values() if e.possible])
    assert content(outside) == before and result.restart == []
    assert result.size == sum(e.size for e in plan.values())
    assert [inside(r, x.filename) for x in config.rasters] == ['maps/depth.tif'] * 2
    assert inside(r, config.layers[-2].filename) == 'maps/points.csv'
    assert sorted(os.listdir(os.path.join(r.project.folder, 'maps'))) == ['area.dbf', 'area.prj', 'area.shp', 'area.shx', 'depth.tfw', 'depth.tif', 'depth.tif.ovr', 'points.csv']
    assert inside(r, config.station_library) == inside(r, config.station_libraries[0].path) == 'libraries/sensors.yaml'
    assert r.library_unsaved() == [] and open(attachment(r)).read() == 'calibrated'
    assert [e.name for e in pc.make_plan(r)] == ['gone.txt']
    # a change goes into the copy
    r.add_item(items.Item(itemtype='gadget', id='G1', name='new name'), valid_from=T0)
    r.save_metadata_libraries()
    assert content(outside) == before and 'new name' in open(r.metadata_libraries[-1]).read()

    # the folder somewhere else, without the originals
    r.save_config(r.project.file)
    saved = open(r.project.file).read()
    assert saved.count('outside') == 1 and 'gone.txt' in saved
    shutil.copytree(r.project.folder, tmp_path / 'archive')
    shutil.rmtree(outside)
    other = redvypr.Redvypr(config=merge_configuration(str(tmp_path / 'archive' / 'redvypr.yaml')), hostname='lab', nogui=True)
    assert [e.name for e in project_files.list_files(other) if e.missing] == ['gone.txt']
    assert other.list_items('gadget')[0].name == 'new name' and open(attachment(other)).read() == 'calibrated'
    assert str(tmp_path / 'archive') in attachment(other)
    assert [s.address.split()[0] for s in other.get_datasource_reader('old').datastreams()] == ['temp']


def test_two_files_with_the_same_name(r, outside):
    """Also libraries: the second copy has another name, its entries are still saved into it."""
    for name, item in (('a', 'G1'), ('b', 'G2')):
        (outside / name).mkdir()
        r.load_metadata_library(make_library(outside / name / 'sensors.yaml', item))
    pc.collect(r, pc.make_plan(r))
    assert [inside(r, p) for p in r.metadata_libraries] == [
        'libraries/project.yaml', 'libraries/sensors.yaml', 'libraries/sensors_2.yaml']
    assert r.library_unsaved() == []
    for item, name in (('G1', 'sensors.yaml'), ('G2', 'sensors_2.yaml')):
        address, = [i.address for i in r.list_items('gadget') if i.id == item]
        assert os.path.basename(r.library_of(address)) == name
        sources = {s for e in r._copy_metadata()[address] for s in ms.sources_of(e['constraints'])}
        assert sources == {f'library:{name}'}
        r.add_item(items.Item(itemtype='gadget', id=item, name='changed'), valid_from=T0)
    r.save_metadata_libraries()
    for item, name in (('G1', 'sensors.yaml'), ('G2', 'sensors_2.yaml')):
        text = open(os.path.join(r.project.folder, 'libraries', name)).read()
        assert 'changed' in text and {'G1': 'G2', 'G2': 'G1'}[item] not in text


@pytest.mark.parametrize('name', ['lib.yaml', 'lib'])
def test_library_with_an_inventory(r, outside, name):
    """Its attachments need a folder of their own, the one of the project belongs to another inventory."""
    r.load_metadata_library(lab(outside / name, inventory='X-1'))
    path = attachment(r)
    assert not inside(r, path) and open(path).read() == 'calibrated'
    pc.collect(r, pc.make_plan(r))
    assert inside(r, attachment(r)).startswith('libraries/lib_attachments/gadget/')
    assert open(attachment(r)).read() == 'calibrated' and r.item_attachments_problem(library=r.metadata_libraries[-1]) is None
    assert pc.make_plan(r) == []


def test_attachments_of_the_configuration(r, outside):
    r.load_metadata_library(lab(outside / 'sensors.yaml'))
    r.item_attachments_path = str(outside / 'attachments')
    plan = by_name(pc.make_plan(r))
    assert plan['Attachments'].size == len('calibrated') and plan['sensors.yaml'].attachments == []
    pc.collect(r, plan.values())
    assert inside(r, r.item_attachments_path) == 'libraries/attachments' and open(attachment(r)).read() == 'calibrated'


def test_attachments_outside_of_a_library_in_the_project(r, outside):
    """The repository of the attachments beside the project."""
    library = lab(outside / 'lib.yaml', inventory='X-2')
    shutil.copy(library, os.path.join(r.project.folder, 'lib.yaml'))
    shutil.move(str(outside / 'files'), os.path.join(os.path.dirname(r.project.folder), 'files'))
    r.load_metadata_library(os.path.join(r.project.folder, 'lib.yaml'))
    assert not inside(r, attachment(r))
    entry, = pc.make_plan(r)
    assert entry.what == pc.ATTACHMENTS and entry.size == len('calibrated')
    pc.collect(r, [entry])
    assert inside(r, attachment(r)).startswith('attachments/gadget') and open(attachment(r)).read() == 'calibrated'
    assert pc.make_plan(r) == []


def test_item_types_beside_a_library(r, outside):
    from redvypr import item_types
    defn = item_types.TypeDefinition(name='float_xyz', fields={})
    item_types.write_definition(str(outside / 'types.yaml'), defn)
    storage = {}
    items.add_item(storage, items.Item(itemtype='float_xyz', id='F1'), valid_from=T0)
    ms.save_metadata_library(str(outside / 'floats.yaml'), storage)
    r.load_metadata_library(str(outside / 'floats.yaml'))
    assert item_types.DATA_TYPES['float_xyz']
    pc.collect(r, pc.make_plan(r))
    assert {'floats.yaml', 'types.yaml'} <= set(os.listdir(os.path.join(r.project.folder, 'libraries')))


def test_unsaved_changes(r, outside):
    r.load_metadata_library(make_library(outside / 'sensors.yaml'))
    entry, = pc.make_plan(r)
    r.add_item(items.Item(itemtype='gadget', id='G1', name='changed'), valid_from=T0)
    with pytest.raises(ValueError, match='not saved'):
        pc.collect(r, [entry])
    entry, = pc.make_plan(r)
    assert not entry.possible and 'not saved: 1' in entry.note


def test_writers(r, outside, monkeypatch):
    """New data go into the project, what was recorded is copied. Not while it is written."""
    for folder in ('a', 'b'):
        (outside / folder / 'rec').mkdir(parents=True)
    (outside / 'data').mkdir()
    make_database(outside / 'a' / 'ctd_000_x.db')
    r.add_device(devicemodulename=WRITER)
    writer = r.devices[-1]['device']
    writer.custom_config.database.filepath = str(outside / 'a' / 'ctd.db')
    folders = [outside / 'a' / 'rec', outside / 'b' / 'rec', outside / 'data']
    for folder in folders:
        r.add_device(devicemodulename='redvypr.devices.fileio.netcdf_writer.netcdf_writer')
        r.devices[-1]['device'].custom_config.datafolder = str(folder)
    monkeypatch.setattr(writer, 'thread_running', lambda: True)
    plan = by_name(pc.make_plan(r))
    assert 'stop sqlite_writer first' in plan['ctd.db'].note and not plan['ctd.db'].possible
    assert not plan['ctd_000_x.db'].possible and plan['rec'].possible
    monkeypatch.undo()
    plan = pc.make_plan(r)
    assert [e.size for e in plan if e.what == pc.OUTPUT] == [0] * 4
    pc.collect(r, plan)
    assert inside(r, writer.custom_config.database.filepath) == 'data/ctd.db'
    assert [inside(r, d['device'].custom_config.datafolder) for d in r.devices[1:]] == ['data/rec', 'data/rec_2', 'data']
    assert sorted(os.listdir(os.path.join(r.project.folder, 'data'))) == ['ctd_000_x.db', 'rec', 'rec_2']
    assert pc.make_plan(r) == []


def test_a_writer_which_was_not_chosen_stays(r, outside):
    """Also if the file it continues is copied."""
    path = make_database(outside / 'one.sqlite')
    r.add_device(devicemodulename=WRITER)
    database = r.devices[-1]['device'].custom_config.database
    database.filepath = path
    pc.collect(r, [e for e in pc.make_plan(r) if e.what == pc.FILE])
    assert r.devices[-1]['device'].custom_config.database.filepath == path
    assert os.listdir(os.path.join(r.project.folder, 'data')) == ['one.sqlite']


def test_nothing_is_left_if_it_fails(r, outside, monkeypatch):
    r.load_metadata_library(lab(outside / 'sensors.yaml', inventory='X-3'))
    r.add_datasource(DataSourceConfig(name='old', filepath=make_database(outside / 'old.sqlite')))
    r.add_datasource(DataSourceConfig(name='server', dbtype='timescaledb'))
    plan = pc.make_plan(r)
    assert by_name(plan)['server'].note == 'stays on the server'
    chosen = [e for e in plan if e.possible]
    before, libraries = content(r.project.folder), list(r.metadata_libraries)

    def cancel(text, _done, _total):
        if 'old.sqlite' in text:
            raise LoadCancelled()
    with pytest.raises(LoadCancelled):
        pc.collect(r, chosen, cancel)
    monkeypatch.setattr(pc, 'free_space', lambda _r: 10)
    with pytest.raises(OSError, match='free'):
        pc.collect(r, chosen)
    assert content(r.project.folder) == before and r.metadata_libraries == libraries
    assert sorted(os.listdir(os.path.join(r.project.folder, 'libraries'))) == ['attachments', 'project.yaml']
    assert r.get_datasource('old').filepath == str(outside / 'old.sqlite')


def test_window(r, outside, monkeypatch):
    w = FilesWidget(r)
    w.collect()
    assert 'in its folder already' in w.message.text()
    r.load_metadata_library(make_library(outside / 'sensors.yaml'))
    r.add_datasource(DataSourceConfig(name='old', filepath=make_database(outside / 'old.sqlite')))
    r.add_datasource(DataSourceConfig(name='server', dbtype='timescaledb'))
    seen = []

    def run(dialog):
        seen.append(dialog)
        assert dialog.total.text().startswith('2 of 2 chosen') and dialog.ok.isEnabled()
        rows = {i.text(0): i for i in dialog.items()}
        rows['old.sqlite'].setCheckState(0, QtCore.Qt.CheckState.Unchecked)
        assert dialog.total.text().startswith('1 of 2 chosen') and [e.name for e in dialog.chosen()] == ['sensors.yaml']
        assert not rows['server'].flags() & QtCore.Qt.ItemFlag.ItemIsEnabled
        return len(seen) > 1
    monkeypatch.setattr(CollectDialog, 'exec', run)
    w.collect()                     # cancelled
    assert not inside(r, r.metadata_libraries[-1])
    w.collect()
    assert inside(r, r.metadata_libraries[-1]) == 'libraries/sensors.yaml' and 'originals' in w.message.text()
    assert not CollectDialog(pc.make_plan(r), 10).ok.isEnabled()
    w.close()


def test_windows_of_the_devices_show_the_new_paths(app, outside, tmp_path, monkeypatch):
    """A device reads its window at the start, it must not bring the old path back."""
    from redvypr.redvypr_main_widget import redvyprMainWidget
    monkeypatch.chdir(tmp_path)
    main = redvyprMainWidget(width=800, height=600, hostname='ship', config=redvypr.RedvyprConfig(hostname='ship'))
    r = main.redvypr_widget.redvypr
    (tmp_path / 'cruise' / 'data').mkdir(parents=True)
    r.project = project.ProjectConfig(name='c', folder=str(tmp_path / 'cruise'), file=str(tmp_path / 'cruise' / 'redvypr.yaml'))
    (outside / 'lines.txt').write_text('a')
    (outside / 'rec').mkdir()
    for module in (WRITER, READER, 'redvypr.devices.fileio.rawdata.rawdata_writer', 'redvypr.devices.fileio.rawdata.rawdata_replay'):
        r.add_device(devicemodulename=module)
    writer, reader, raw, replay = [d['device'] for d in r.devices]
    writer.custom_config.database.filepath = str(outside / 'ctd.db')
    writer.redvyprdevicewidget.db_config_widget.path_edit.setText(str(outside / 'ctd.db'))
    raw.custom_config.datafolder = str(outside / 'rec')
    for device in (reader, replay):
        device.custom_config.files.append(str(outside / 'lines.txt'))
    pc.collect(r, pc.make_plan(r))
    data = tmp_path / 'cruise' / 'data'
    assert writer.redvyprdevicewidget.db_config_widget.path_edit.text() == str(data / 'ctd.db')
    assert writer.custom_config.database.filepath == str(data / 'ctd.db')
    edits = [e.text() for e in QtWidgets.QApplication.allWidgets() if isinstance(e, QtWidgets.QLineEdit)]
    assert raw.custom_config.datafolder == str(data / 'rec') and str(data / 'rec') in edits
    for device in (reader, replay):
        assert device.custom_config.files == [str(data / 'lines.txt')]
    texts = [t.item(i, c).text() for t in QtWidgets.QApplication.allWidgets() if isinstance(t, QtWidgets.QTableWidget)
             for i in range(t.rowCount()) for c in range(t.columnCount()) if t.item(i, c)]
    assert texts.count(str(data / 'lines.txt')) >= 2 and str(outside / 'lines.txt') not in texts
