"""The device event: editor and events."""
import datetime
import os
import time

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

import pytest
from PyQt6 import QtWidgets

from redvypr.devices.measurement import event as event_device
from redvypr.devices.measurement.event_definitions import EventBaseConfig
from redvypr.redvypr_main_widget import redvyprMainWidget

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
    old = EventBaseConfig(name='old', num=1, lat=-60.123456789, lon=-30.5, tstart=T0)
    editor = event_device.EventConfigEditor(old)
    saved = []
    editor.config_updated.connect(saved.append)
    editor.new_data([packet(54, 12, T0.timestamp() + 1000)])
    editor.save_to_config()
    assert (saved[0].lat, saved[0].lon, saved[0].tstart, saved[0].tend) == (old.lat, old.lon, T0, None)
    assert saved[0].uuid == old.uuid and saved[0].tmodified is not None
    editor.check_live.setChecked(True)
    editor.new_data([packet(54, 12, T0.timestamp() + 1000)])
    assert editor.position == (54, 12) and editor.start.time == T0


def test_new_event_follows_the_data(app):
    editor = event_device.EventConfigEditor(EventBaseConfig(name='CTD 09', num=9), new=True)
    saved = []
    editor.config_updated.connect(saved.append)
    assert editor.position is None
    editor.new_data([{'x': 1}, packet(54, 12, T0.timestamp()), packet(54.1, float('nan'), T0.timestamp() + 1)])
    assert editor.position == (54.1, 12) and editor.start.time == T0 + datetime.timedelta(seconds=1)
    editor.save_to_config(close_after=False)
    # the next one: new number, no values of the last one
    assert (editor.edit_name.text(), editor.edit_num.value()) == ('CTD 10', 10) and editor.position is None
    editor.new_data([packet(55, 13, T0.timestamp() + 60)])
    editor.save_to_config()
    assert [(e.name, e.lat, e.tend) for e in saved] == [('CTD 09', 54.1, None), ('CTD 10', 55, None)]
    assert saved[0].uuid != saved[1].uuid


def test_editor_checks_the_values(app):
    editor = event_device.EventConfigEditor(EventBaseConfig(name='a', tstart=T0))
    saved = []
    editor.config_updated.connect(saved.append)
    editor.save_to_config()
    assert (saved[0].lat, saved[0].lon) == (None, None)     # not 0, 0
    editor.edit_lat.setText('54 30 N')
    editor.save_to_config()
    assert len(saved) == 1 and 'longitude' in editor.message.text()
    editor.edit_lon.setText('12,25')
    editor.end.set_time(T0 - datetime.timedelta(hours=1))
    editor.save_to_config()
    assert len(saved) == 1 and 'before' in editor.message.text()
    editor.end.set_time(T0 + datetime.timedelta(hours=1))
    editor.save_to_config()
    assert (saved[1].lat, saved[1].lon, saved[1].tend) == (54.5, 12.25, T0 + datetime.timedelta(hours=1))
    editor.end.check_use.setChecked(False)
    editor.save_to_config()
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
