"""Events on the map: creating, showing, ending and editing them."""
import datetime
import os
import time
import types

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

import pytest
from PyQt6 import QtCore, QtWidgets

import redvypr
from redvypr import events, stations
from redvypr.devices.plot import map_events, map_plot

UTC = datetime.timezone.utc
T0 = datetime.datetime(2026, 5, 1, 10, 0, 0, 250000, tzinfo=UTC)


@pytest.fixture
def r():
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    yield redvypr.Redvypr(hostname='mapevents', nogui=True)
    assert app is not None


@pytest.fixture
def plot(r):
    config = map_plot.ConfigMapPlot(lon_min=5, lon_max=25, lat_min=52, lat_max=60)
    plot = map_plot.MapPlotWidget(config, redvypr_device=types.SimpleNamespace(redvypr=r))
    plot.resize(900, 700)
    plot.show()
    for _i in range(5):
        QtWidgets.QApplication.processEvents()
    yield plot
    plot.unsubscribe()
    plot.close()


def at(plot, lat, lon):
    x, y = plot.projection.forward(lon, lat)
    return float(x[0]), float(y[0])


def menu(plot, lat, lon):
    plot.viewbox.menu_position = at(plot, lat, lon)
    plot.fill_menu()
    return {a.text(): a for a in plot.events.menu.actions()}


def save(dialog):
    dialog.event = None
    dialog.editor.save()


def answer(monkeypatch, fill):
    """The dialogs are filled in and accepted."""
    def execute(dialog):
        fill(dialog.editor)
        save(dialog)
        return dialog.event is not None
    monkeypatch.setattr(map_events.EventDialog, 'exec', execute)


def test_new_event_here(r, plot, monkeypatch):
    def fill(d):
        d.edit_name.setText('Buoy lost')
        d.edit_comment.setPlainText('seen <last>')
        d.combo_type.setCurrentText('mooring')
    answer(monkeypatch, fill)
    menu(plot, 55, 10)['New event here ...'].trigger()
    event, = events.of_redvypr(r)
    assert event.position == pytest.approx((55, 10), abs=1e-6)          # not rounded
    assert (event.name, event.num, event.eventtype, event.station, event.platform) == ('Buoy lost', 1, 'mooring', None, None)
    assert event.running and abs((event.tstart - datetime.datetime.now(UTC)).total_seconds()) < 10
    tool, here = plot.events, at(plot, 55, 10)
    assert tool.shown == [event] and tool.names[0].toPlainText() == 'Buoy lost' and tool.names[0].isVisible()
    assert 'running since' in tool.text_at(*here) and 'seen &lt;last&gt;' in tool.details(event)
    assert tool.clicked(*here) and not tool.clicked(*at(plot, 57, 15))
    # the next one: number and type
    shown = []
    monkeypatch.setattr(map_events.EventDialog, 'exec', lambda d: shown.append(d.editor.edit_name.text()))
    tool.new_dialog()
    assert shown == ['Event 2'] and tool.last_type == 'mooring' and len(events.of_redvypr(r)) == 1
    # its own menu
    menu(plot, 55, 10)
    actions = {a.text(): a for a in tool.event_menu.actions()}
    actions['End event'].trigger()
    event, = events.of_redvypr(r)
    assert not event.running and event.lat_end is None and tool.shown == [event]
    menu(plot, 55, 10)
    assert 'End event' not in [a.text() for a in tool.event_menu.actions()]
    monkeypatch.setattr(QtWidgets.QMessageBox, 'question', lambda *a: QtWidgets.QMessageBox.StandardButton.Yes)
    {a.text(): a for a in tool.event_menu.actions()}['Remove ...'].trigger()
    assert events.of_redvypr(r) == [] == tool.shown
    menu(plot, 55, 10)
    assert tool.event_menu is None


def test_event_at_the_ship(r, plot, monkeypatch):
    ships = [('Ship', (54.0, 11.0), 1.0)]
    monkeypatch.setattr(plot, 'ships', lambda: ships)
    notes = []
    answer(monkeypatch, lambda d: notes.append(d.message.text()))
    menu(plot, 55, 10)['New event at Ship ...'].trigger()
    event, = events.of_redvypr(r)
    assert event.position == (54.0, 11.0) and event.platform == 'Ship' and notes == ['']
    # ended at the position of the ship: a line
    ships[0] = ('Ship', (54.5, 12.0), 1.0)
    ends = menu(plot, 55, 10)['End event'].menu()
    ends.actions()[0].trigger()
    event, = events.of_redvypr(r)
    assert (event.lat_end, event.lon_end) == (54.5, 12.0)
    x, y = plot.events.lines.getData()
    assert plot.events.lines.isVisible()
    assert (x[0], y[0]) == pytest.approx(at(plot, 54, 11)) and (x[-1], y[-1]) == pytest.approx(at(plot, 54.5, 12))
    # an old position
    ships[0] = ('Ship', (54.5, 12.0), 600.0)
    menu(plot, 55, 10)['New event at Ship ...'].trigger()
    assert 'old' in notes[1] and len(events.of_redvypr(r)) == 2


def test_station_is_offered_and_shows_the_event(r, plot, monkeypatch):
    r.add_items([stations.new_station('TF1', 55, 10), stations.new_station('Far', 58, 20)])
    plot.stations.refresh()
    dialog = plot.events.dialog(events.new_event(lat=55.005, lon=10, tstart=T0), new=True)
    editor = dialog.editor
    assert 'TF1' in editor.use_nearest.text() and not editor.use_nearest.isHidden() and editor.station_box.currentData() is None
    editor.use_nearest.click()
    assert editor.station_box.currentData() == 'TF1' and editor.use_nearest.isHidden()
    save(dialog)
    event = plot.events.add(dialog.event)
    assert (event.station, event.station_lat, event.station_lon) == ('TF1', 55, 10)
    # the station shows it, without the station the event has its own symbol
    assert plot.events.shown == [] and plot.stations.state('TF1') == 'running'
    plot.stations._set('show_stations', False)
    assert [e.id for e in plot.events.shown] == [event.id]
    plot.stations._set('show_stations', True)
    assert plot.events.shown == []
    plot.stations._set('show_station_state', False)
    assert [e.id for e in plot.events.shown] == [event.id]
    plot.events._set('show_events', False)
    assert plot.events.shown == []
    plot.events._set('show_events', True)
    # the planned position stays if the station moves
    plot.stations.add(stations.new_station('TF1', 55.1, 10))
    dialog = plot.events.dialog(event)
    save(dialog)
    assert dialog.event.station_lat == 55


def test_edit(r, plot):
    old = events.new_event(num=7, name='Net', tstart=T0, tend=T0 + datetime.timedelta(hours=2), lat=54.123456789, lon=11,
                           lat_end=54.2, lon_end=11.1, platform='Ship', contacts=['A'], note='extra')
    old = plot.events.add(old)
    dialog = plot.events.dialog(old)
    save(dialog)
    assert dialog.event == old                              # nothing is lost or rounded
    dialog.editor.end.set_mode('moment')
    save(dialog)
    assert dialog.event.tend == T0 and dialog.event.lat_end is None and dialog.event.contacts == ['A']
    plot.events.add(dialog.event)
    event, = events.of_redvypr(r)
    assert event.tend == T0 and event.lat_end is None and event.platform == 'Ship' and not event.running
    # errors
    dialog = plot.events.dialog(old)
    dialog.editor.end.edit.setDateTime(QtCore.QDateTime.fromSecsSinceEpoch(int(T0.timestamp()) - 60, QtCore.QTimeZone.utc()))
    save(dialog)
    assert 'before the start' in dialog.editor.message.text() and dialog.event is None
    dialog = plot.events.dialog(old)
    dialog.editor.edit_lat.setText('95')
    save(dialog)
    assert dialog.editor.message.text() and dialog.event is None
    # without start and position: stays so
    bare = plot.events.add(events.new_event(num=8, name='Plan'))
    dialog = plot.events.dialog(bare)
    save(dialog)
    assert dialog.event == bare and bare not in plot.events.shown


def test_library(r, plot, tmp_path):
    path = events.create_library(r, str(tmp_path / 'events.yaml'))
    stations.create_library(r, str(tmp_path / 'stations.yaml'))
    dialog = plot.events.dialog(events.new_event(lat=55, lon=10), new=True)
    assert [dialog.editor.library_box.itemData(i) for i in range(dialog.editor.library_box.count())] == [path]
    save(dialog)
    event = plot.events.add(dialog.event, dialog.library)
    assert r.library_unsaved_of(path) == [event.address]
    menu(plot, 55, 10)
    library, = [a.menu() for a in plot.libraries.menu.actions() if a.text() == 'events.yaml (1 not saved)']
    {a.text(): a for a in library.actions()}['Save'].trigger()
    assert r.library_unsaved() == []


def test_other_changes_are_shown(r, plot):
    events.add(r, events.new_event(num=1, name='From the device', tstart=T0, lat=55, lon=10))
    end = time.monotonic() + 5          # the signal comes from a timer
    while not plot.events.shown and time.monotonic() < end:
        QtWidgets.QApplication.processEvents()
        time.sleep(0.02)
    assert [e.name for e in plot.events.shown] == ['From the device']
