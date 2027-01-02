"""Projects: a folder with the configuration, libraries and data (redvypr.project)."""
import os
import shutil
import sys
import time

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

import pytest
import yaml
from PyQt6 import QtWidgets

import redvypr
from redvypr import events, project
from redvypr.devices.db import sqlite_writer
from redvypr.devices.plot import map_plot
from redvypr.redvypr import load_config_file, merge_configuration
from redvypr.widgets.redvypr_project_widget import NewProjectDialog

CSV = 'redvypr.devices.fileio.csv_writer.csv_writer'
SQLITE = 'redvypr.devices.db.sqlite_writer'
MAP = 'redvypr.devices.plot.map_plot'


@pytest.fixture(scope='module')
def app():
    yield QtWidgets.QApplication.instance() or QtWidgets.QApplication([])


@pytest.fixture(autouse=True)
def start_folder(tmp_path, monkeypatch):
    """An open project changes the working directory."""
    monkeypatch.setattr(sys, 'path', list(sys.path))
    (tmp_path / 'start').mkdir()
    monkeypatch.chdir(tmp_path / 'start')
    return tmp_path / 'start'


@pytest.fixture
def r(app):
    return redvypr.Redvypr(hostname='ship', nogui=True)


def open_(file):
    return redvypr.Redvypr(config=merge_configuration(str(file)), hostname='ship', nogui=True)


def device(r, name):
    return next(d['device'] for d in r.devices if d['device'].name == name)


def same(a, b):
    return os.path.normcase(os.path.realpath(a)) == os.path.normcase(os.path.realpath(b))


def test_paths(tmp_path):
    folder = str(tmp_path / 'p')
    config = {'a': [os.path.join(folder, 'data', 'x.db'), folder, folder + '2', 'temp @', './', 5],
              'metadata': {'x': os.path.join(folder, 'y')}, 'b': (str(tmp_path), None)}
    saved = project.to_placeholders(config, folder)
    assert saved['a'] == ['{project}/data/x.db', '{project}', folder + '2', 'temp @', './', 5]
    assert saved['b'] == config['b'] and saved['metadata'] == config['metadata']
    assert project.from_placeholders(saved, folder) == config
    other = str(tmp_path / 'other')
    assert project.from_placeholders(saved, other)['a'][0] == os.path.join(other, 'data', 'x.db')


def test_create_and_open(r, tmp_path, start_folder):
    file = r.create_project(str(tmp_path / 'cruise'), 'Cruise 1', use_current=False)
    with pytest.raises(FileExistsError):
        r.create_project(str(tmp_path / 'cruise'))
    assert sorted(os.listdir(tmp_path / 'cruise')) == ['data', 'libraries', 'maps', 'redvypr.yaml']
    assert r.project is None and same(os.getcwd(), start_folder)        # it is not opened
    assert project.is_project(file) and project.is_project(tmp_path / 'cruise')
    saved = yaml.safe_load(open(file))
    assert saved['project'] == {'name': 'Cruise 1'} and saved['metadata_libraries'] == ['{project}/libraries/project.yaml']
    p = open_(tmp_path / 'cruise')                                      # the folder is enough
    assert p.project.name == 'Cruise 1' and same(os.getcwd(), tmp_path / 'cruise')
    assert same(p.metadata_libraries[0], tmp_path / 'cruise' / 'libraries' / 'project.yaml')
    assert not p.metadata_unsaved() and not p.is_empty()
    # events go into its library
    events.create_now(p)
    assert p.save_metadata_libraries() == {p.metadata_libraries[0]: 1}


def test_writers_write_into_data(r, tmp_path):
    p = open_(r.create_project(str(tmp_path / 'cruise'), use_current=False))
    data = str(tmp_path / 'cruise' / 'data')
    for name in ('csv_writer.csv_writer', 'netcdf_writer.netcdf_writer', 'xlsx_writer.xlsx_writer', 'rawdata.rawdata_writer'):
        p.add_device(devicemodulename=f'redvypr.devices.fileio.{name}')
        assert same(p.devices[-1]['device'].custom_config.datafolder, data), name
    p.add_device(devicemodulename=SQLITE)
    database = p.devices[-1]['device'].custom_config.database
    assert database.filepath == os.path.join(p.project.folder, 'data', 'data.sqlite')
    assert sqlite_writer.DeviceCustomConfig().database.filepath == 'data.sqlite'    # the default is as before
    # a folder chosen by the user stays
    device(p, 'csv_writer').custom_config.datafolder = str(tmp_path)
    p.save_config(p.project.file)
    text = open(p.project.file).read()
    assert '{project}/data/data.sqlite' in text and 'cruise\\' not in text
    # the folder is moved
    os.chdir(tmp_path)
    shutil.copytree(tmp_path / 'cruise', tmp_path / 'moved')
    moved = open_(tmp_path / 'moved')
    assert same(device(moved, 'sqlite_writer').custom_config.database.filepath, tmp_path / 'moved' / 'data' / 'data.sqlite')
    assert same(device(moved, 'netcdf_writer').custom_config.datafolder, tmp_path / 'moved' / 'data')
    assert same(device(moved, 'csv_writer').custom_config.datafolder, tmp_path)
    assert same(moved.metadata_libraries[0], tmp_path / 'moved' / 'libraries' / 'project.yaml')


def test_without_a_project_nothing_changes(r, tmp_path, start_folder):
    r.add_device(devicemodulename=CSV)
    r.save_config(str(tmp_path / 'plain.yaml'))
    assert not project.is_project(tmp_path / 'plain.yaml') and not project.is_project(tmp_path / 'missing.yaml')
    again = open_(tmp_path / 'plain.yaml')
    assert device(again, 'csv_writer').custom_config.datafolder == './'
    assert again.project is None and same(os.getcwd(), start_folder)


def test_project_from_the_present_state(r, tmp_path, start_folder):
    (start_folder / 'grid.tif').write_bytes(b'')
    r.add_device(devicemodulename=MAP, custom_config=None)
    config = r.devices[-1]['device'].custom_config
    config.rasters.append(map_plot.ConfigMapRaster(filename='grid.tif'))
    for _ in range(2):
        r.add_device(devicemodulename=SQLITE)
    other = str(tmp_path / 'elsewhere' / 'x.sqlite')
    r.devices[-1]['device'].custom_config.database.filepath = other
    library = r.create_metadata_library(str(tmp_path / 'sensors.yaml'), itemtypes=['logger'])
    events.create_now(r)
    assert r.metadata_unsaved()
    file = r.create_project(str(tmp_path / 'one'))
    assert not r.metadata_unsaved()
    assert r.devices[1]['device'].custom_config.database.filepath == 'data.sqlite'      # this session stays as it is
    one = open_(file)
    assert same(one.devices[0]['device'].custom_config.rasters[0].filename, start_folder / 'grid.tif')
    assert same(one.devices[1]['device'].custom_config.database.filepath, tmp_path / 'one' / 'data' / 'data.sqlite')
    assert one.devices[2]['device'].custom_config.database.filepath == other
    assert [os.path.basename(p) for p in one.metadata_libraries] == ['project.yaml', 'sensors.yaml']
    assert same(one.metadata_libraries[1], library) and len(events.of_redvypr(one)) == 1
    # the next cruise: the same devices, they write into the new project
    one.save_metadata_libraries()
    two = open_(one.create_project(str(tmp_path / 'two')))
    assert same(two.devices[1]['device'].custom_config.database.filepath, tmp_path / 'two' / 'data' / 'data.sqlite')
    assert two.devices[2]['device'].custom_config.database.filepath == other
    assert len(two.metadata_libraries) == 2 and same(two.metadata_libraries[0], tmp_path / 'two' / 'libraries' / 'project.yaml')
    assert not events.of_redvypr(two)


def test_saved_outside_it_is_no_project(r, tmp_path):
    p = open_(r.create_project(str(tmp_path / 'cruise'), use_current=False))
    p.add_device(devicemodulename=SQLITE)
    p.save_config(str(tmp_path / 'copy.yaml'))
    assert not project.is_project(tmp_path / 'copy.yaml')
    config = load_config_file(str(tmp_path / 'copy.yaml'))
    assert config.project is None and same(config.metadata_libraries[0], tmp_path / 'cruise' / 'libraries' / 'project.yaml')


def test_open_in_a_running_instance(r, tmp_path):
    assert r.is_empty()
    one, two = (r.create_project(str(tmp_path / n), use_current=False) for n in ('one', 'two'))
    r.apply_config(one)
    assert r.project.name == 'one' and not r.is_empty()
    r.apply_config(two)                     # added, but the project stays
    assert r.project.name == 'one' and len(r.metadata_libraries) == 2


def test_database_is_written_into_the_project(r, app, tmp_path):
    p = open_(r.create_project(str(tmp_path / 'cruise'), use_current=False))
    p.add_device(devicemodulename='redvypr.devices.test.test_device')
    p.add_device(devicemodulename=SQLITE, subscriptions=['@'])
    writer, source = p.devices[1]['device'], p.devices[0]['device']
    writer.subscribe_address('@')
    writer.thread_start()
    source.thread_start()
    end = time.time() + 20
    data = tmp_path / 'cruise' / 'data'
    while time.time() < end and not list(data.glob('data*.sqlite')):
        app.processEvents()
        time.sleep(0.05)
    time.sleep(0.5)
    source.thread_stop()
    writer.thread_stop()
    while time.time() < end and (writer.thread_running() or source.thread_running()):
        time.sleep(0.05)
    assert list(data.glob('data*.sqlite')) and not list((tmp_path / 'start').iterdir())


def test_dialog(app, tmp_path):
    dialog = NewProjectDialog(folder=str(tmp_path))
    assert not dialog.ok.isEnabled()
    dialog.name.setText('a/b')
    assert not dialog.ok.isEnabled()
    dialog.name.setText('cruise')
    assert dialog.ok.isEnabled() and same(dialog.folder(), tmp_path / 'cruise')
    (tmp_path / 'cruise').mkdir()
    (tmp_path / 'cruise' / 'redvypr.yaml').write_text('')
    dialog.update_info()
    assert not dialog.ok.isEnabled() and 'already' in dialog.info.text()


def test_menu(app, tmp_path, monkeypatch):
    from redvypr.redvypr_main_widget import redvyprMainWidget
    w = redvyprMainWidget(width=800, height=600, hostname='ship', config=redvypr.RedvyprConfig(hostname='ship'))
    widget, r = w.redvypr_widget, w.redvypr_widget.redvypr
    actions = {a.text().replace('&', ''): a for a in w.project_menu.actions()}
    w.update_project_actions()
    assert [a.isEnabled() for a in actions.values()] == [True, True, True, False, False, False]
    one, two = (r.create_project(str(tmp_path / n), use_current=False) for n in ('one', 'two'))
    widget.open_project(one)                # nothing is loaded: here
    assert r.project.name == 'one' and w.windowTitle() == 'one - ship' and same(widget.config_folder, tmp_path / 'one')
    w.update_project_actions()
    assert all(a.isEnabled() for a in actions.values())
    r.add_device(devicemodulename=SQLITE)
    actions['Save'].trigger()
    assert '{project}/data/data.sqlite' in open(one).read()
    # another one: redvypr closes and starts again with it
    closed = []
    monkeypatch.setattr(w, 'close_application', lambda: closed.append(widget.start_after_close) or False)
    monkeypatch.setattr(QtWidgets.QMessageBox, 'question', lambda *a: QtWidgets.QMessageBox.StandardButton.Ok)
    widget.open_project(two)
    assert len(closed) == 1 and same(closed[0], two) and widget.start_after_close is None
    # started with a project
    os.chdir(tmp_path)
    w = redvyprMainWidget(width=800, height=600, hostname='ship', config=merge_configuration(two))
    assert w.windowTitle() == 'two - ship' and same(os.getcwd(), tmp_path / 'two')
    assert same(w.redvypr_widget.redvypr.metadata_libraries[0], tmp_path / 'two' / 'libraries' / 'project.yaml')
    command, environment = project.start_command(two, 'ship')
    assert command[-4:] == ['-c', two, '-hn', 'ship'] and environment['PYTHONPATH']
