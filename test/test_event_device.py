"""The device event: editor and events."""
import datetime
import os
import time

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

import pytest
import yaml
from PyQt6 import QtCore, QtWidgets

from redvypr import events, metadata_sources, stations
from redvypr.devices.measurement import event as event_device
from redvypr.devices.measurement.event_definitions import EventBaseConfig
from redvypr.redvypr_main_widget import redvyprMainWidget
from redvypr.widgets.redvypr_events_widget import EventEditor

UTC = datetime.timezone.utc
T0 = datetime.datetime(2020, 1, 1, 12, 0, 0, 250000, tzinfo=UTC)


@pytest.fixture(scope='module')
def app():
    yield QtWidgets.QApplication.instance() or QtWidgets.QApplication([])


@pytest.fixture
def main(app):
    main = redvyprMainWidget(width=800, height=600, hostname='events')
    main.r = main.redvypr_widget.redvypr
    main.r.add_device(devicemodulename='redvypr.devices.measurement.event')
    main.device = main.r.devices[-1]['device']
    main.widget = main.device.redvyprdevicewidget
    yield main
    if main.device.thread_running():
        main.device.thread_stop()


def packet(lat, lon, t):
    return {'lat': lat, 'lon': lon, 't': t}


def test_existing_event_keeps_its_values(app):
    old = events.new_event(name='old', num=1, lat=-60.123456789, lon=-30.5, tstart=T0)
    editor = EventEditor(old, live=True)
    saved = []
    editor.saved.connect(lambda event, _library: saved.append(event))
    editor.new_data([packet(54, 12, T0.timestamp() + 1000)])
    editor.save()
    assert (saved[0].lat, saved[0].lon, saved[0].tstart, saved[0].tend) == (old.lat, old.lon, T0, None)
    assert saved[0].uuid == old.uuid
    editor.check_live.setChecked(True)
    editor.new_data([packet(54, 12, T0.timestamp() + 1000)])
    assert editor.position == (54, 12) and editor.start.time == T0


def test_new_event_follows_the_data(app):
    editor = EventEditor(events.new_event(name='CTD 09', num=9), new=True, live=True)
    saved = []
    editor.saved.connect(lambda event, _library: saved.append(event))
    assert editor.position is None
    editor.new_data([{'x': 1}, packet(54, 12, T0.timestamp()), packet(54.1, float('nan'), T0.timestamp() + 1)])
    assert editor.position == (54.1, 12) and editor.start.time == T0 + datetime.timedelta(seconds=1)
    editor.save(close_after=False)
    # the next one: new number, no values of the last one
    assert (editor.edit_name.text(), editor.edit_num.value()) == ('CTD 10', 10) and editor.position is None
    editor.new_data([packet(55, 13, T0.timestamp() + 60)])
    editor.save()
    assert [(e.name, e.lat, e.tend) for e in saved] == [('CTD 09', 54.1, None), ('CTD 10', 55, None)]
    assert saved[0].uuid != saved[1].uuid


def test_editor_checks_the_values(app):
    editor = EventEditor(events.new_event(name='a', tstart=T0))
    saved = []
    editor.saved.connect(lambda event, _library: saved.append(event))
    editor.save()
    assert (saved[0].lat, saved[0].lon) == (None, None)     # not 0, 0
    editor.edit_lat.setText('54 30 N')
    editor.save()
    assert len(saved) == 1 and 'longitude' in editor.message.text()
    editor.edit_lon.setText('12,25')
    editor.end.set_time(T0 - datetime.timedelta(hours=1))
    editor.save()
    assert len(saved) == 1 and 'before' in editor.message.text()
    editor.end.set_time(T0 + datetime.timedelta(hours=1))
    editor.save()
    assert (saved[1].lat, saved[1].lon, saved[1].tend) == (54.5, 12.25, T0 + datetime.timedelta(hours=1))
    editor.end.set_mode('running')
    editor.save()
    assert saved[2].tend is None


def wait_for(app, condition, seconds=10):
    end = time.monotonic() + seconds
    while time.monotonic() < end and not condition():
        app.processEvents()
        time.sleep(0.01)
    return condition()


def test_live_data_of_a_device(app, main):
    main.r.add_device(devicemodulename='redvypr.devices.test.test_position')
    ship = main.r.devices[-1]['device']
    ship.custom_config.interval = 0.1
    main.widget.open_event_widget(new=True)
    first = main.widget.tabs.widget(1)
    main.widget.open_event_widget(new=True)
    ship.thread_start()
    try:
        assert wait_for(app, lambda: first.position is not None)
    finally:
        ship.thread_stop()
    # the thread runs until the last editor is closed
    main.widget.close_tab(1)
    assert main.device.thread_running() and main.device._live
    main.widget.close_tab(1)
    assert not main.device._live and wait_for(app, lambda: not main.device.thread_running())


def add(main, **fields):
    main.widget.save_event(events.new_event(**fields))


def table(main, column=1):
    model = main.widget.list.proxy
    return [model.data(model.index(i, column)) for i in range(model.rowCount())]


def test_events_are_items_in_a_library(app, main, tmp_path, monkeypatch):
    r, widget = main.r, main.widget.list
    add(main, name='first', num=1, tstart=T0, lat=54.5, lon=12)
    event, = events.of_redvypr(r)
    assert event.id.endswith(event.uuid[:8]) and event.running and event.position == (54.5, 12)
    assert [e.name for e in main.device.custom_config.events] == ['first']      # no library yet
    path = widget.create_library(str(tmp_path / 'EMB300_events.yaml'))
    assert events.active_library(r) == path == main.device.custom_config.event_library
    assert r.library_of(event.address) == path and 'not saved' in widget.library_box.currentText()
    add(main, name='second', num=2)
    assert table(main) == ['first', 'second'] and events.next_number(events.of_redvypr(r)) == 3
    widget.save_libraries()
    assert main.device.custom_config.events == [] and 'not saved' not in widget.library_box.currentText()
    assert len(events.in_storage(metadata_sources.read_library_storage(path))) == 2
    # a change is written with its history
    events.add(r, event.model_copy(update={'tend': T0 + datetime.timedelta(hours=1)}))
    widget.refresh()
    assert not events.of_redvypr(r)[0].running and len(events.of_redvypr(r)) == 2
    assert [e.name for e in main.device.custom_config.events] == ['first']      # not saved
    widget.table.selectRow(1)
    monkeypatch.setattr(QtWidgets.QMessageBox, 'question', lambda *a: QtWidgets.QMessageBox.StandardButton.Yes)
    widget.remove_selected()
    assert table(main) == ['first']


def test_configuration_of_before(app, main, tmp_path):
    """Events which were stored in the configuration become items, also with the metadata not saved."""
    old = [dict(EventBaseConfig(name='a', num=3, tstart=T0, tcreated=T0, lat=1, lon=2).model_dump(mode='json')),
           dict(EventBaseConfig(name='b', num=4, contacts=[{'first_name': 'X'}]).model_dump(mode='json'))]
    for event in old:
        event['datastream'] = '@'
    r = main.r
    for _i in range(2):
        r.add_device(devicemodulename='redvypr.devices.measurement.event', custom_config=event_device.DeviceCustomConfig.model_validate({'events': old}))
        assert sorted(e.name for e in events.of_redvypr(r)) == ['a', 'b']       # not twice
    found = {e.name: e for e in events.of_redvypr(r)}
    assert (found['a'].num, found['a'].position, found['a'].uuid) == (3, (1, 2), old[0]['uuid'])
    assert found['b'].contacts[0]['first_name'] == 'X'
    fname = str(tmp_path / 'config.yaml')
    r.save_config(fname, add_metadata=False)
    with open(fname) as f:
        saved = yaml.safe_load(f)
    again = saved['devices'][-1]['custom_config']['events']
    assert sorted(e['name'] for e in again) == ['a', 'b']
    # read in another instance
    other = redvyprMainWidget(width=800, height=600, hostname='events2')
    r2 = other.redvypr_widget.redvypr
    r2.load_config(fname)
    assert wait_for(app, lambda: len(events.of_redvypr(r2)) == 2)
    assert {e.id for e in events.of_redvypr(r2)} == {e.id for e in found.values()}


def test_station_of_an_event(app, main):
    r = main.r
    r.add_items([stations.new_station('TF1', 54.5, 12), stations.new_station('TF2', 55.5, 13)])
    main.widget.open_event_widget(new=True)
    editor = main.widget.tabs.widget(1)
    assert editor.station_text.text() == '' and editor.use_nearest.isHidden()
    editor.new_data([packet(54.501, 12, T0.timestamp())])
    assert editor.nearest.id == 'TF1' and editor.use_nearest.text().startswith('Take TF1, 111')
    assert editor.station_box.currentData() is None         # only suggested
    editor.use_nearest.click()
    assert editor.station_box.currentData() == 'TF1' and editor.station_text.text().startswith('111')
    editor.save()
    event, = events.of_redvypr(r)
    assert event.station == 'TF1' and round(events.distance_to_station(event)) == 111
    assert events.station_state([event]) == 'running'
    # the station moves and disappears: the event keeps the position of that time
    r.add_items([stations.new_station('TF1', 50, 12)])
    r.remove_item('station/TF1')
    main.widget.list.refresh()
    main.widget.list.table.selectRow(0)
    main.widget.open_event_widget(new=False)
    editor = main.widget.tabs.widget(1)
    assert editor.station_box.currentText() == 'TF1 (not known)'
    editor.save()
    event, = events.of_redvypr(r)
    assert (event.station, event.station_lat) == ('TF1', 54.5)
    assert events.station_state([]) == 'open' and events.station_state([events.new_event(tend=T0)]) == 'done'


def test_list(app, main, tmp_path):
    widget = main.widget.list
    path = widget.create_library(str(tmp_path / 'events.yaml'))
    add(main, name='b', num=1, tstart=T0, comment='lost a\nbuoy')
    add(main, name='C', num=10, tstart=T0 - datetime.timedelta(days=1), tend=T0, station='TF1')
    add(main, name='a', num=2)
    assert table(main) == ['C', 'b', 'a']           # by start, the one without at the end
    columns = widget.model.columns
    assert table(main, columns.index('state')) == ['done', 'running', 'planned']
    assert table(main, columns.index('library')) == ['events.yaml'] * 3
    for column, up, down in (('num', ['b', 'a', 'C'], ['C', 'a', 'b']), ('name', ['a', 'b', 'C'], ['C', 'b', 'a']),
                             ('tstart', ['C', 'b', 'a'], ['b', 'C', 'a'])):
        for order, names in ((QtCore.Qt.SortOrder.AscendingOrder, up), (QtCore.Qt.SortOrder.DescendingOrder, down)):
            widget.table.sortByColumn(columns.index(column), order)
            assert table(main) == names, (column, order)
    for text, names in (('BUOY', ['b']), ('tf1', ['C']), ('running', ['b']), ('', ['b', 'C', 'a'])):
        widget.filter.setText(text)
        assert table(main) == names
    # the buttons
    assert not widget.buttons['Edit ...'].isEnabled() and 'Show on the map' not in widget.buttons
    widget.table.selectRow(1)
    assert widget.buttons['Edit ...'].isEnabled() and not widget.buttons['End event'].isEnabled()
    widget.table.selectRow(0)
    widget.buttons['End event'].click()
    assert [e.name for e in widget.selected()] == ['b'] and not widget.selected()[0].running
    # one form for each event
    for _i in range(2):
        widget.buttons['Edit ...'].click()
    assert main.widget.tabs.count() == 2
    editor = main.widget.tabs.widget(1)
    assert editor.edit_comment.toPlainText() == 'lost a\nbuoy' and editor.library == path
    editor.cancel_btn.click()
    assert main.widget.tabs.count() == 1
    actions = {a.text(): a for a in widget.column_menu().actions()}
    assert not actions['Latitude'].isChecked()
    actions['Latitude'].trigger()
    assert not widget.table.isColumnHidden(columns.index('lat'))
