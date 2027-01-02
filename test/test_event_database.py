"""One SQLite database for the data, the events and the measurements."""
import json
import os
import sqlite3
import time

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

import pytest

import redvypr
from redvypr import events, items, project, project_collect, stations
from redvypr import metadata_sources as ms
from redvypr.devices.db.db_engine_sqlite import DbSqlite
from redvypr.devices.db.sqlite_writer import DeviceCustomConfig
from redvypr.project import ProjectOptions
from redvypr.redvypr import merge_configuration
from redvypr.redvypr_datadict import create_redvypr_dict
from redvypr.widgets.redvypr_event_database_widget import EventDatabaseDialog
from test_project_files import app, outside, r      # noqa: F401 (fixtures)

WRITER = 'redvypr.devices.db.sqlite_writer'
DATABASE = ProjectOptions(data=['sqlite'], events='database')


def rows(path, where="uuid = ''"):
    """{address: metadata} in the file."""
    con = sqlite3.connect(path)
    try:
        return {a: json.loads(m) for a, m in con.execute(f'SELECT redvypr_address, metadata FROM redvypr_metadata WHERE {where}')}
    finally:
        con.close()


def writer_config(path, **options):
    config = DeviceCustomConfig().model_copy(deep=True).database
    project.write_into(config, str(path))
    for name, value in options.items():
        setattr(config, name, value)
    return config


def packet(t):
    data = create_redvypr_dict(device='d', packetid='p', tu=t, hostinfo={'host': 'h', 'tstart': 0, 'addr': None, 'uuid': 'u'})
    data.update(t=t, x=1.0)
    return data


@pytest.fixture
def database(r, tmp_path):
    return r.create_metadata_library(str(tmp_path / 'cruise #1 100%.sqlite'), itemtypes=['event'], name='Cruise')


def test_saved_at_once(r, tmp_path, database):
    assert ms.is_database(database) and ms.library_itemtypes(database) == ['event'] and r.library_label(database) == 'Cruise'
    event = events.create_now(r)
    assert list(rows(database)) == [event.address] and not r.library_unsaved()
    events.add(r, event.model_copy(update={'name': 'changed'}))
    assert 'changed' in json.dumps(rows(database)[event.address])
    other = redvypr.Redvypr(hostname='other', nogui=True)
    other.load_metadata_library(database)
    assert [e.name for e in events.of_redvypr(other)] == ['changed'] and not other.library_unsaved()
    r.remove_item(event.ref)
    assert rows(database) == {} and not r.library_unsaved()
    r.add_item(items.Item(itemtype='gadget', id='G1'))           # not made for it
    assert rows(database) == {}


def test_not_possible_to_save(r, database, monkeypatch):
    def locked(*_args):
        raise sqlite3.OperationalError('database is locked')
    with monkeypatch.context() as m:
        m.setattr(ms, '_write_database', locked)
        event = events.create_now(r)
    assert r.library_unsaved() == [event.address] and rows(database) == {}
    events.create_now(r)                # the next one takes it along
    assert len(rows(database)) == 2 and not r.library_unsaved()


def test_writer_and_library(r, database):
    """Each leaves the metadata of the other alone."""
    event = events.create_now(r)
    db = DbSqlite(writer_config(database))
    try:
        db.add_metadata(event.address, 'host', [{'key': 'name', 'value': 'copy of the writer'}])
        db.add_metadata('@d:ctd', 'host', [{'key': 'unit', 'value': 'm'}])
        db.add_metadata("@i:'item' and d:'gadget' and di:'G1'", 'host', [{'key': 'id', 'value': 'G1'}])
        db.insert_packet(packet(100.0))
        db.flush()
        second = events.create_now(r)
        assert set(rows(database)) == {event.address, second.address}
        assert set(rows(database, "uuid = 'host'")) == {'@d:ctd', "@i:'item' and d:'gadget' and di:'G1'"}
        assert set(ms.read_library_storage(database)) == {event.address, second.address}
    finally:
        db.close()
    db = DbSqlite(writer_config(database))          # the next start
    try:
        assert db.conn.execute('SELECT COUNT(*) FROM redvypr_raw').fetchone() == (1,) and len(rows(database)) == 2
    finally:
        db.close()


def test_copies_of_a_writer_are_replaced(r, tmp_path):
    """Events a writer has recorded before the database became the library."""
    event = events.create_now(r)
    path = str(tmp_path / 'data.sqlite')
    db = DbSqlite(writer_config(path))
    db.add_metadata(event.address, 'host', [{'key': 'name', 'value': 'old'}])
    db.close()
    assert not ms.is_database(path)
    events.use_database(r, path)
    assert list(rows(path)) == [event.address] and rows(path, "uuid != ''") == {}


@pytest.mark.parametrize('storage', ['file', 'memory'])
def test_metadata_in_every_file(tmp_path, storage):
    db = DbSqlite(writer_config(tmp_path / 'data.sqlite', storage=storage, append_to_file=False))
    try:
        db.add_metadata('@d:a', 'u', [{'key': 'unit', 'value': 'old'}], sender='one')
        db.add_metadata('@d:gone', 'u', [], sender='one')
        db.add_metadata('@d:b', 'u', [], sender='two')
        db.forget_metadata('one')
        db.add_metadata('@d:a', 'u', [{'key': 'unit', 'value': 'm'}], sender='one')
        first = db.filepath
        db.rotate_database()
        second = db.filepath
    finally:
        db.close()
    assert first != second
    found = rows(second, '1')
    assert set(found) == {'@d:a', '@d:b'} and found['@d:a'][0]['value'] == 'm'


def test_move_events(app, r, tmp_path):
    library = r.create_metadata_library(str(tmp_path / 'project.yaml'), itemtypes=['station', 'event'])
    r.add_items([stations.new_station('S1', 54.0, 12.0)], library=library)
    event = events.create_now(r)
    r.save_metadata_library(library)
    r.add_device(devicemodulename=WRITER)
    writer = r.devices[0]['device']
    path = str(tmp_path / 'data' / 'project.sqlite')
    assert not events.use_database(r, path, writer=writer)
    assert list(rows(path)) == [event.address] and not r.library_unsaved()
    left = ms.read_library_storage(library)
    assert len(left) == 1 and event.address not in left
    assert events.active_library(r) == path and events.database_path(r) == path
    config = writer.custom_config.database
    assert (config.filepath, config.storage, config.append_to_file) == (path, 'file', True)


def test_dialog(app, r, tmp_path):
    library = r.create_metadata_library(str(tmp_path / 'events.yaml'), itemtypes=['event'])
    event = events.create_now(r)
    dialog = EventDatabaseDialog(r)
    assert dialog.writer.currentText() == 'by a new SQLite writer' and '(1)' in dialog.move.text()
    dialog.path.setText(str(tmp_path / 'events.txt'))
    assert not dialog.buttons.button(dialog.buttons.StandardButton.Ok).isEnabled()
    path = str(tmp_path / 'project.sqlite')
    dialog.path.setText(path)
    dialog.accept()
    writer, = events.sqlite_writers(r)
    assert writer.custom_config.database.append_to_file and r.library_of(event.address) == path
    assert not ms.read_library_storage(library)


def test_window_of_the_writer(app, r, tmp_path):
    """It shows the new file, and does not write its old settings back."""
    from redvypr.devices.db.sqlite_writer import RedvyprDeviceWidget
    r.add_device(devicemodulename=WRITER)
    device = r.devices[0]['device']
    widget = RedvyprDeviceWidget(device=device)
    path = str(tmp_path / 'project.sqlite')
    events.use_database(r, path, writer=device)
    shown = widget.db_config_widget.get_config()
    for config in (shown, device.custom_config.database):
        assert (config.filepath, config.storage, config.append_to_file) == (path, 'file', True)


def open_project(file):
    opened = redvypr.Redvypr(config=merge_configuration(file), nogui=True)
    return opened


def test_new_project(r, tmp_path):
    file = r.create_project(str(tmp_path / 'second'), use_current=False, options=DATABASE)
    opened = open_project(file)
    path = os.path.join(opened.project.folder, 'data', 'project.sqlite')
    config = opened.devices[0]['device'].custom_config.database
    assert (os.path.normpath(config.filepath), config.storage, config.append_to_file) == (path, 'file', True)
    assert [ms.library_itemtypes(p) for p in opened.metadata_libraries] == [['station'], ['event']]
    assert events.active_library(opened) == path
    event = events.create_now(opened)
    assert list(rows(path)) == [event.address]
    with open(file) as f:
        text = f.read()
    assert '{project}/data/project.sqlite' in text and DeviceCustomConfig().database.storage == 'memory'
    assert opened.item_attachments_folder(event) == os.path.join(opened.project.folder, 'libraries', 'attachments')
    assert path not in opened.item_git_paths()
    # the next cruise has a database of its own
    after = opened.create_project(str(tmp_path / 'next'), options=DATABASE)
    following = open_project(after)
    assert events.of_redvypr(following) == [] and len(following.metadata_libraries) == 2
    assert len(following.devices) == 1 and project.inside(
        following.devices[0]['device'].custom_config.database.filepath, str(tmp_path / 'next')) == 'data/project.sqlite'


def test_options():
    assert 'need SQLite' in ProjectOptions(events='database').problem()
    assert DATABASE.problem() == ''


def test_collect(r, outside):
    """The database is library, file of the writer and data at once: there is one copy."""
    path = os.path.join(str(outside), 'project.sqlite')
    r.add_device(devicemodulename=WRITER)
    event = events.create_now(r)
    events.use_database(r, path, writer=r.devices[0]['device'])
    plan = [e for e in project_collect.make_plan(r) if os.path.normcase(e.path) == os.path.normcase(path)]
    assert len(plan) == 1 and plan[0].possible and plan[0].folder == 'data' and plan[0].used_by
    project_collect.collect(r, plan)
    new = os.path.join(r.project.folder, 'data', 'project.sqlite')
    assert r.library_of(event.address) == new and r.devices[0]['device'].custom_config.database.filepath == new
    second = events.create_now(r)
    assert set(rows(new)) == {event.address, second.address} and set(rows(path)) == {event.address}


def test_recording(app, r, tmp_path):
    """The running writer, events meanwhile and after it has stopped."""
    path = str(tmp_path / 'project.sqlite')
    r.add_device(devicemodulename=WRITER)
    device = r.devices[0]['device']
    events.use_database(r, path, writer=device)
    r.add_item(items.Item(itemtype='gadget', id='G1'))

    def wait(condition):
        end = time.time() + 20
        while not condition():
            assert time.time() < end
            app.processEvents()
            time.sleep(0.02)
    device.thread_start()
    try:
        wait(lambda: any("'gadget'" in a for a in rows(path, "uuid != ''")))
        measurement, _source = events.start_measurement(r)
        events.finish(r, measurement)
        wait(lambda: '"tend"' in json.dumps(rows(path).get(measurement.address)))
    finally:
        device.thread_stop()
        wait(lambda: not device.thread_running())
    after = events.create_now(r)
    assert set(rows(path)) == {measurement.address, after.address}
    assert not any("'event'" in a for a in rows(path, "uuid != ''"))
