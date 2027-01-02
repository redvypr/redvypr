"""Stations as items, in libraries and on the map."""
import os
import time
import types

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

import pytest
from PyQt6 import QtCore, QtWidgets

import redvypr
from redvypr import events, geodesy, items, metadata_sources, stations
from redvypr.devices.plot import map_plot, map_stations
from redvypr.redvypr_main_widget import redvyprMainWidget


@pytest.fixture(scope='module')
def app():
    yield QtWidgets.QApplication.instance() or QtWidgets.QApplication([])


@pytest.fixture
def r(app):
    return redvypr.Redvypr(hostname='stations', nogui=True)


@pytest.fixture
def plot(app, r):
    plot = new_plot(app, r)
    yield plot
    plot.unsubscribe()
    plot.close()


def new_plot(app, r, config=None):
    plot = map_plot.MapPlotWidget(config or map_plot.ConfigMapPlot(lon_min=5, lon_max=25, lat_min=52, lat_max=60),
                                  redvypr_device=types.SimpleNamespace(redvypr=r))
    plot.resize(900, 700)
    plot.show()
    for _i in range(5):
        app.processEvents()
    return plot


def names(plot):
    return [s.id for s in plot.stations.stations]


def at(plot, lat, lon):
    x, y = plot.projection.forward(lon, lat)
    return float(x[0]), float(y[0])


def test_station_item(r):
    station = stations.new_station('TF 271/a', 54.5, 12.25, depth=20, station_type='CTD', note='extra')
    assert station.position == (54.5, 12.25) and station.ref == 'station/TF 271/a' and station.note == 'extra'
    for args in (('', 1, 1), ("a'b", 1, 1), ('a', 95, 1), ('a', 1, 'x')):
        with pytest.raises((items.ItemError, ValueError)):
            stations.new_station(*args)
    assert r.add_items([station, items.Item(itemtype='logger', id='l1')]) == ['station/TF 271/a', 'logger/l1']
    assert r.add_items([station]) == []
    found, = stations.of_redvypr(r)
    assert found.model_dump(exclude={'type_revision'}) == station.model_dump(exclude={'type_revision'})


def test_create_edit_move(app, plot, r, tmp_path):
    tool = plot.stations
    assert not tool.libraries() and tool.status.text() == ''
    path = tool.create_library(str(tmp_path / 'EMB300.yaml'))
    assert tool.active_library() == path
    tool.add(stations.new_station('TF1', 54.5, 12.25, depth=20), path)
    assert names(plot) == ['TF1'] and tool.library_of(tool.get('TF1')) == path and '1 not saved' in tool.status.text()
    assert len(tool.points.points()) == 1 and tool.names[0].toPlainText() == 'TF1' and tool.names[0].isVisible()
    assert tool.save_library(path) and tool.status.text() == 'Stations: EMB300.yaml'
    # found near it
    x, y = at(plot, 54.5, 12.25)
    width, _height = plot.viewbox.viewPixelSize()
    assert tool.text_at(x + 5 * width, y) == 'TF1 (20 m)' and tool.text_at(x + 30 * width, y) == ''
    point = plot.tool_point(x + 5 * width, y)
    assert point.name == 'TF1' and (point.lat, point.lon) == (54.5, 12.25)
    # a measurement follows the moved station
    plot.measure.begin(point)
    plot.measure.add(map_plot.tools.Point(55.5, 12.25))
    tool.begin_move('TF1')
    assert tool.target.isVisible() and not tool.move_bar.isHidden()
    tool.target.setPos(*at(plot, 55.0, 12.25))
    assert tool.get('TF1').lat == 54.5 and '55.7 km' in tool.move_text.text()
    tool.cancel_move()
    assert tool.get('TF1').lat == 54.5
    tool.begin_move('TF1')
    tool.target.setPos(*at(plot, 55.0, 12.25))
    tool.finish_move()
    assert tool.get('TF1').position == pytest.approx((55, 12.25), abs=1e-6) and tool.get('TF1').depth == 20
    assert plot.measure.points[0].lat == pytest.approx(55) and not tool.target.isVisible()
    assert [e['value'] for e in r.get_item_history('station/TF1') if e['key'] == 'lat'][0] == 54.5
    tool.remove(['TF1'])
    assert not names(plot) and not tool.names[0].isVisible()
    tool.save_library(path)
    assert not metadata_sources.read_library_storage(path)


def test_dialog(app, plot, tmp_path):
    tool = plot.stations
    path = tool.create_library(str(tmp_path / 'one.yaml'))
    other = tool.create_library(str(tmp_path / 'two.yaml'))
    tool.set_active(path)
    dialog = map_stations.StationDialog(tool, position=(54.123456789, 12.0), depth=33.3)
    assert dialog.library == path and dialog.depth.text() == '33.3'
    dialog.id.setText('TF009')
    dialog.type.setCurrentText('CTD')
    dialog.accept()
    assert dialog.station.lat == 54.123456789 and dialog.station.station_type == 'CTD'      # not rounded
    tool.add(dialog.station, dialog.library)
    tool.last = {'id': 'TF009'}
    assert tool.next_name() == 'TF010'
    dialog = map_stations.StationDialog(tool)
    for lat, lon, name, message in (('54 30', '', 'a', 'position'), ('54 70', '12', 'a', 'minutes'),
                                    ('54', '12', 'TF009', 'already'), ('54', '12', '', 'non-empty')):
        dialog.lat.setText(lat), dialog.lon.setText(lon), dialog.id.setText(name)
        dialog.accept()
        assert dialog.station is None and message in dialog.message.text()
    # edit: another position, library, and an empty field
    dialog = map_stations.StationDialog(tool, station=tool.get('TF009'))
    assert not dialog.id.isEnabled() and dialog.library == path
    dialog.lon.setText('12 30,6 E')
    dialog.type.setCurrentText('')
    dialog.library_box.setCurrentIndex(dialog.library_box.findData(other))
    dialog.accept()
    tool.add(dialog.station, dialog.library)
    station = tool.get('TF009')
    assert station.lon == pytest.approx(12.51) and station.station_type is None and tool.library_of(station) == other
    for library in (path, other):
        tool.save_library(library)
    assert [len(metadata_sources.read_library_storage(p)) for p in (path, other)] == [0, 1]


def test_libraries(app, plot, r, tmp_path):
    tool = plot.stations
    tool.add(stations.new_station('free', 54, 10))
    assert tool.library_of(tool.get('free')) is None
    one = tool.create_library(str(tmp_path / 'one.yaml'))
    two = tool.create_library(str(tmp_path / 'two.yaml'))
    r.add_items([stations.new_station('A', 55, 11), stations.new_station('B', 55, 12)], library=one)
    r.add_items([stations.new_station('C', 56, 12)], library=two)
    for _i in range(100):         # the signal of the changed metadata arrives
        app.processEvents()
        QtCore.QThread.msleep(5)
        if tool.update():
            break
    assert names(plot) == ['A', 'B', 'C', 'free'] and tool.library_of(tool.get('free')) == one
    assert len({p.brush().color().name() for p in tool.points.points()}) == 2
    tool.set_library_visible(one, False)
    assert len(tool.points.points()) == 1 and tool.nearest(*at(plot, 55, 11)) == (None, None)
    tool.set_library_color(two, '#ff0000')
    assert '#ff0000' in {p.brush().color().name() for p in tool.points.points()}
    r.save_metadata_libraries()
    # the configuration keeps the appearance
    config = map_plot.ConfigMapPlot.model_validate(plot.config.model_dump())
    again = new_plot(app, r, config)
    again.stations.update()
    assert len(again.stations.points.points()) == 1
    r.unload_metadata_library(one)
    tool.refresh()
    assert names(plot) == ['C']
    again.unsubscribe()
    again.close()
    # the same name at another place
    storage = {}
    for station in (stations.new_station('C', 57, 12), stations.new_station('D', 57, 13)):
        items.add_item(storage, station)
    three = str(tmp_path / 'three.yaml')
    metadata_sources.save_metadata_library(three, storage)
    (old, new, distance), = tool.load_library(three)
    assert (old.lat, new.lat) == (56, 57) and distance == pytest.approx(geodesy.distance_course(56, 12, 57, 12)[0])
    assert 'D' in names(plot) and tool.active_library() == three      # contains stations


def test_menu(app, plot, tmp_path):
    tool = plot.stations
    path = tool.create_library(str(tmp_path / 'one.yaml'))
    tool.add(stations.new_station('A', 55, 11), path)
    plot.viewbox.menu_position = at(plot, 55, 11)
    plot.fill_menu()
    assert tool.station_menu.title() == 'Station A'
    {a.text(): a for a in tool.station_menu.actions()}['Move'].trigger()
    assert tool.moving == 'A'
    tool.cancel_move()
    actions = {a.text(): a for a in tool.menu.actions()}
    assert 'New station here ...' in actions
    actions['Show stations'].trigger()
    assert not plot.config.show_stations and not tool.points.points().size
    actions['Show stations'].trigger()
    libraries = {a.text(): a for a in plot.libraries.menu.actions()}
    library = {a.text(): a for a in libraries['one.yaml (1 not saved)'].menu().actions()}
    assert library['New stations go here'].isChecked() and 'New events go here' not in library
    library['Show stations'].trigger()
    assert not tool.points.points().size


def test_depth_from_a_raster(app, plot):
    layer = types.SimpleNamespace(value_at=lambda x, y: -45.04, config=types.SimpleNamespace(variable='', name='GEBCO'))
    plot.rasters = [layer]
    assert plot.stations.depth_at(55, 11) == 45
    layer.value_at = lambda x, y: 12.0
    assert plot.stations.depth_at(55, 11) is None       # land
    layer.config.variable = 'depth'
    assert plot.stations.depth_at(55, 11) == 12
    plot.rasters = []


def test_list(app, plot, r, tmp_path):
    tool = plot.stations
    path = tool.create_library(str(tmp_path / 'one.yaml'))
    r.add_items([stations.new_station(n, lat, 12, sequence=q, group=g) for n, lat, q, g in
                 (('S10', 56, 2, 'x'), ('S2', 55, 10, 'y'), ('S3', 58, None, 'y'))], library=path)
    tool.refresh()
    plot.cursor_tool.set(54, 12)
    tool.show_list()
    window = tool.list_window

    def column(j):
        return [window.table.item(i, j).text() for i in range(window.table.rowCount())]
    window.table.sortByColumn(window.DISTANCE, QtCore.Qt.SortOrder.AscendingOrder)
    window.update_distances()
    assert column(0) == ['S2', 'S10', 'S3']
    assert column(window.DISTANCE)[0] == geodesy.format_distance(geodesy.distance_course(54, 12, 55, 12)[0])
    window.table.sortByColumn(3, QtCore.Qt.SortOrder.AscendingOrder)
    assert column(0) == ['S10', 'S2', 'S3']     # by the number, without one: last
    window.filter.setText('y')
    assert sum(not window.table.isRowHidden(i) for i in range(3)) >= 2
    window.filter.setText('s10')
    assert [window.table.isRowHidden(i) for i in range(3)] == [False, True, True]
    window.table.selectRow(0)
    assert window.selected() == ['S10'] and window.buttons['Edit ...'].isEnabled()
    window.show_selected()
    (x0, x1), _y = plot.plotwidget.viewRange()
    assert (x0 + x1) / 2 == pytest.approx(at(plot, 56, 12)[0], abs=(x1 - x0) / 20)
    tool.add(stations.new_station('S4', 57, 12), path)
    assert window.table.rowCount() == 4 and window.selected() == ['S10']


def test_many_stations(app, plot, r, tmp_path):
    """Names do not cover each other, and the map stays fast."""
    path = plot.stations.create_library(str(tmp_path / 'one.yaml'))
    r.add_items([stations.new_station(f'N{i}', 53 + i % 40 * .15, 6 + i // 40 * .7) for i in range(1000)], library=path)
    plot.stations.refresh()
    shown = [n for n in plot.stations.names if n.isVisible()]
    assert len(names(plot)) == 1000 and 20 < len(shown) <= map_stations.MOST_NAMES


def test_saved_configuration(app, tmp_path):
    """The library is loaded with the configuration, its stations are not in the configuration."""
    r = redvyprMainWidget(width=800, height=600, hostname='a').redvypr_widget.redvypr
    r.add_device(devicemodulename='redvypr.devices.plot.map_plot')
    plot = r.devices[-1]['device'].redvyprdevicewidget.mapplot
    path = plot.stations.create_library(str(tmp_path / 'one.yaml'), 'My stations')
    plot.stations.add(stations.new_station('Saved station', 55, 11), path)
    plot.stations.save_library(path)
    config = str(tmp_path / 'config.yaml')
    r.save_config(fname=config)
    assert 'Saved station' not in open(config, encoding='utf-8').read()
    loaded = redvyprMainWidget(width=800, height=600, hostname='b', config=redvypr.redvypr.merge_configuration([config]))
    plot = loaded.redvypr_widget.redvypr.devices[-1]['device'].redvyprdevicewidget.mapplot
    plot.redraw_if_changed()
    assert names(plot) == ['Saved station'] and plot.stations.status.text() == 'Stations: My stations'


def test_events_at_a_station(app, plot, r, monkeypatch):
    tool = plot.stations
    r.add_items([stations.new_station('TF1', 54.5, 12.25), stations.new_station('TF2', 55.5, 14)])
    tool.refresh()
    ship = ('Ship', (54.501, 12.25), 1.0)
    monkeypatch.setattr(plot, 'ships', lambda: [ship])
    asked = []
    answer = [QtWidgets.QMessageBox.StandardButton.No]
    monkeypatch.setattr(QtWidgets.QMessageBox, 'question', lambda *a: asked.append(a[2]) or answer[0])

    def menu():
        plot.viewbox.menu_position = at(plot, 54.5, 12.25)
        plot.fill_menu()
        return {a.text(): a for a in tool.station_menu.actions()}
    assert 'Start event here' in menu()
    menu()['Start event here'].trigger()
    event, = events.of_redvypr(r)
    assert (event.station, event.position, event.platform, event.eventtype) == ('TF1', ship[1], 'Ship', 'station')
    assert tool.state('TF1') == 'running' and tool.state('TF2') == 'open' and not asked
    assert 'running' in tool.text_at(*at(plot, 54.5, 12.25))
    sizes = [p.size() for p in tool.points.points()]
    assert sizes[0] > sizes[1]
    menu()[f'End event {event.name}'].trigger()
    event, = events.of_redvypr(r)
    assert not event.running and (event.lat_end, event.lon_end) == ship[1] and tool.state('TF1') == 'done'
    # too far away or an old position: a question
    assert tool.start_event('TF2', ship) is None and 'away' in asked[0]
    assert tool.start_event('TF1', ('Ship', ship[1], 600.0)) is None and 'old' in asked[1]
    answer[0] = QtWidgets.QMessageBox.StandardButton.Yes
    assert tool.start_event('TF2', ship).num == 2
    monkeypatch.setattr(plot, 'ships', lambda: [])
    assert 'Start event here (without a position)' in menu()
    tool.show_list()
    table, state = tool.list_window.table, tool.list_window.COLUMNS.index('State')
    rows = {table.item(i, 0).text(): [table.item(i, j).text() for j in (state, state + 1)] for i in range(2)}
    assert rows == {'TF1': ['done', '1'], 'TF2': ['running', '1']}
    tool.list_window.filter.setText('running')
    assert tool.list_window.shown() == ['TF2']


def test_age_of_the_position_of_a_ship(app, plot):
    plot.add_track('lat', 'lon', name='Ship')
    assert plot.ships() == []
    packet = {'lat': 54.0, 'lon': 12.0, '_redvypr': {'t': time.time() - 100}}
    plot.tracks[0].add_data(packet)
    (name, position, age), = plot.ships()
    assert (name, position) == ('Ship', (54, 12)) and 99 < age < 110
