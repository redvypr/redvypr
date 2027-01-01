"""Events on the map: creating, showing, ending and editing them."""
import datetime
import os
import time
import types

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

import pytest
from PyQt6 import QtCore, QtWidgets

import redvypr
from redvypr import events, live_values, stations
from redvypr.devices.plot import map_events, map_plot
from redvypr.redvypr_datadict import create_redvypr_dict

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


def test_events_in_the_menu_of_a_station(r, plot, monkeypatch):
    r.add_items([stations.new_station('TF1', 55, 10), stations.new_station('TF2', 56, 12)])
    plot.stations.refresh()
    menu(plot, 56, 12)
    assert plot.events.station_menu is None and plot.stations.station_menu is not None
    old = events.link_station(events.new_event(num=1, name='A & B', tstart=T0, tend=T0), plot.stations.get('TF1'))
    plot.events.add(old)
    plot.stations.start_event('TF1')
    menu(plot, 55, 10)
    sub = plot.events.station_menu
    titles = [a.text() for a in sub.actions() if a.menu()]
    assert sub.title() == 'Events (2)' and titles[0].startswith('TF1 2, running') and titles[1].startswith('A && B, 2026')
    running, done = [{b.text(): b for b in a.menu().actions()} for a in sub.actions() if a.menu()]
    assert list(running) == ['End event', 'Edit ...', 'Remove ...'] and list(done) == ['Edit ...', 'Remove ...']
    running['End event'].trigger()
    assert plot.stations.state('TF1') == 'done'
    answer(monkeypatch, lambda editor: editor.edit_comment.setPlainText('late'))
    done['Edit ...'].trigger()
    assert {e.name: e.comment for e in events.of_redvypr(r)} == {'A & B': 'late', 'TF1 2': None}
    monkeypatch.setattr(QtWidgets.QMessageBox, 'question', lambda *a: QtWidgets.QMessageBox.StandardButton.Yes)
    done['Remove ...'].trigger()
    assert [e.name for e in plot.stations.events_of('TF1')] == ['TF1 2']
    menu(plot, 55, 10)
    plot.events.station_menu.actions()[-1].trigger()
    assert plot.events.list_window.filter.text() == 'TF1' and plot.events.list_window.proxy.rowCount() == 1


def test_list_on_the_map(r, plot, monkeypatch):
    plot.events.add(events.new_event(num=1, name='A', tstart=T0, lat=55, lon=10, platform='Ship'))
    plot.events.add(events.new_event(num=2, name='No place'))
    monkeypatch.setattr(plot, 'ships', lambda: [('Ship', (54.5, 12.0), 1.0)])
    menu(plot, 57, 20)['List ...'].trigger()
    window = plot.events.list_window
    assert window.isVisible() and window.proxy.rowCount() == 2
    window.table.selectRow(0)
    window.buttons['Show on the map'].click()
    (x0, x1), _y = plot.plotwidget.viewRange()
    assert (x0 + x1) / 2 == pytest.approx(at(plot, 55, 10)[0], abs=(x1 - x0) / 20)
    window.buttons['End event'].click()         # with the position of the ship
    event = events.of_redvypr(r)[0]
    assert (event.lat_end, event.lon_end) == (54.5, 12) and plot.events.shown == [event]
    window.table.selectRow(1)                   # an event without a position can be edited
    assert not window.buttons['Show on the map'].isEnabled()

    def fill(editor):
        editor.edit_lat.setText('56')
        editor.edit_lon.setText('12')
    answer(monkeypatch, fill)
    window.buttons['Edit ...'].click()
    assert [e.name for e in plot.events.shown] == ['A', 'No place'] and window.selected()[0].position == (56, 12)
    answer(monkeypatch, lambda editor: None)
    window.buttons['New ...'].click()
    assert window.proxy.rowCount() == 3


def test_double_click(r, plot, monkeypatch):
    plot.events.add(events.new_event(num=1, name='A', tstart=T0, lat=55, lon=10))
    edited = []
    monkeypatch.setattr(plot.events, 'edit_dialog', lambda event: edited.append(event.name))

    def click(lat, lon, double):
        x, y = at(plot, lat, lon)
        accepted = []
        plot.mouse_clicked(types.SimpleNamespace(
            button=lambda: QtCore.Qt.MouseButton.LeftButton, double=lambda: double, accept=lambda: accepted.append(1),
            scenePos=lambda: plot.viewbox.mapViewToScene(QtCore.QPointF(x, y))))
        QtWidgets.QApplication.processEvents()
        return bool(accepted)
    assert click(55, 10, False) and not edited
    assert not click(57, 15, True) and not edited
    assert click(55, 10, True)
    QtWidgets.QApplication.processEvents()
    assert edited == ['A']


def sail(plot, track, times, lats, device=None):
    """Adds positions of a track received at these times."""
    device = device or track.config.name
    for t, lat in zip(times, lats):
        packet = create_redvypr_dict(device=device, packetid=device)
        packet.update(lat=lat, lon=12.0, temp=8.0)
        packet['_redvypr']['t'] = t
        plot.update_data(packet)


def add_ship(plot, name):
    plot.config.tracks.append(map_plot.ConfigMapTrack(name=name, lat_addr=f"lat @ d:'{name}'", lon_addr=f"lon @ d:'{name}'"))
    plot.applyConfig()
    return plot.tracks[-1]


def test_one_click(r, plot):
    tool = plot.events
    tool.now_button.click()                                     # no ship
    event, = events.of_redvypr(r)
    assert event.position is None and 'without a position' in plot.status.text()
    ship, now = add_ship(plot, 'Ship'), time.time()
    sail(plot, ship, [now - 2, now - 1, now], [54.0, 54.1, float('nan')])
    tool.now_button.click()
    event = events.of_redvypr(r)[-1]
    assert (event.position, event.platform, event.tend) == ((54.1, 12.0), 'Ship', event.tstart)
    assert event.values['Position']['age'] >= 1                 # of the last valid one
    tool.measurement.start.click()
    measurement, = events.running_measurements(events.of_redvypr(r))
    assert measurement.datastreams == {'Latitude': "lat @ d:'Ship'", 'Longitude': "lon @ d:'Ship'"}
    assert not tool.measurement.stop.isHidden()
    sail(plot, ship, [time.time()], [54.3])
    menu(plot, 55, 10)['Stop Measurement 3'].trigger()
    measurement = events.of_redvypr(r)[-1]
    assert (measurement.lat_end, measurement.lon_end) == (54.3, 12.0) and tool.measurement.stop.isHidden()
    # two ships: a menu, or the one which is followed
    other = add_ship(plot, 'Other')
    sail(plot, other, [time.time()], [57.0])
    tool.now_button.click()
    assert [a.text() for a in tool.ship_menu.actions()] == ['Ship', 'Other'] and len(events.of_redvypr(r)) == 3
    tool.ship_menu.actions()[1].trigger()
    tool.ship_menu.hide()
    assert events.of_redvypr(r)[-1].platform == 'Other'
    # a measurement of the other ship does not have the position of the last one
    of_other = tool.start_measurement('Other')
    assert of_other.datastreams == {'Latitude': "lat @ d:'Other'", 'Longitude': "lon @ d:'Other'"} and of_other.position == (57.0, 12.0)
    assert 'as Measurement 3' in plot.status.text()
    plot.config.follow = 'Ship'
    tool.now_button.click()
    assert events.of_redvypr(r)[-1].platform == 'Ship'
    assert {'Event now (Ship)', 'Start measurement (Other)'} <= set(menu(plot, 55, 10))
    menu(plot, 55, 10)['Show buttons'].trigger()
    assert tool.buttons.isHidden()


def test_values_of_the_device_event(plot, r, monkeypatch):
    """With a device 'event' its values are saved too, the position is the one of the ship."""
    config = live_values.LiveConfig(lat_addr="lat @ d:'gps'", lon_addr="lon @ d:'gps'")
    config.add("temp @ d:'ctd'")
    live = live_values.LiveValues(config)
    now = time.time()
    for device, values in (('gps', {'lat': 50.0, 'lon': 5.0}), ('ctd', {'temp': 8.5})):
        packet = create_redvypr_dict(device=device, packetid=device)
        packet.update(values)
        live.add_data(packet)
    monkeypatch.setattr(events, 'live_devices', lambda _r: [types.SimpleNamespace(live_values=live)])
    ship = add_ship(plot, 'Ship')
    event = plot.events.event_now()
    assert event.position == (50.0, 5.0) and event.platform is None
    sail(plot, ship, [now], [54.0])
    event = plot.events.event_now('Ship')
    assert event.position == (54.0, 12.0) and event.values['temp']['value'] == 8.5
    assert event.values['Position']['value'] == [54.0, 12.0]
    assert list(plot.events.start_measurement('Ship').datastreams) == ['Latitude', 'Longitude', 'temp']


def test_measurement_is_marked_on_the_track(r, plot):
    tool, now = plot.events, time.time()
    ship = add_ship(plot, 'Ship')
    sail(plot, ship, [now - 100 + 10 * i for i in range(10)], [54 + 0.1 * i for i in range(10)])
    plot.redraw_if_changed()
    done, running = tool.marks[map_events.MEASURED], tool.marks[map_events.RUNNING]
    assert not done.isVisible() and not running.isVisible()

    def when(seconds):
        return datetime.datetime.fromtimestamp(now + seconds, UTC)
    first = tool.add(events.new_event(name='M1', eventtype='measurement', tstart=when(-81), tend=when(-49), lat=54.2, lon=12,
                                      lat_end=54.5, lon_end=12, datastreams={'Latitude': "lat @ d:'Ship'", 'Longitude': "lon @ d:'Ship'"}))
    tool.add(events.new_event(name='M2', eventtype='measurement', tstart=when(-25), platform='Ship'))
    plot.redraw_if_changed()
    assert done.isVisible() and running.isVisible()
    x, y = done.getData()
    assert len(x) == 4 and (x[0], y[0]) == pytest.approx(at(plot, 54.2, 12)) and (x[-1], y[-1]) == pytest.approx(at(plot, 54.5, 12))
    assert len(running.getData()[0]) == 2
    assert not tool.lines.isVisible()                   # no straight line in addition
    # the running one grows with the track
    sail(plot, ship, [now], [55.0])
    plot.redraw_if_changed()
    assert len(running.getData()[0]) == 3
    # another track: only the one of the measurement
    other = add_ship(plot, 'Other')
    sail(plot, other, [now - 70, now - 60], [57.0, 57.1])
    plot.redraw_if_changed()
    assert tool.tracks_of(first) == [ship] and len(done.getData()[0]) == 4
    def found(**fields):
        return tool.tracks_of(events.new_event(eventtype='measurement', tstart=T0, **fields))
    assert found(datastreams={'x': "lat @ d:'Other' and i:'Other'", 'y': 'lon @'}) == [other]
    assert found(platform='Ship') == [ship] and found() == [] == found(platform='Third')
    menu(plot, 55, 10)['Mark measurements on the tracks'].trigger()
    plot.redraw_if_changed()
    assert not done.isVisible() and not running.isVisible() and tool.lines.isVisible()
    tool._set('show_measurements', True)
    plot.set_projection('mercator')
    plot.redraw_if_changed()
    x, y = done.getData()
    assert (x[0], y[0]) == pytest.approx(at(plot, 54.2, 12))
    plot.remove_track(plot.config.tracks[0])            # the other ship did not measure
    assert found() == [other]
    plot.redraw_if_changed()
    assert not done.isVisible()
