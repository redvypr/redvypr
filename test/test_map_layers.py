"""Layers of the map: order, visibility and the list beside the map."""
import os
import time

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

import pytest
import yaml
from PyQt6 import QtCore, QtWidgets

import redvypr
from redvypr import stations
from redvypr.devices.plot import map_plot
from redvypr.devices.plot.map_layers import CHECKED, UNCHECKED
from redvypr.redvypr import merge_configuration

POSITION = {'lat_addr': "lat@d:'gps'", 'lon_addr': "lon@d:'gps'"}


@pytest.fixture(scope='module')
def app():
    yield QtWidgets.QApplication.instance() or QtWidgets.QApplication([])


@pytest.fixture
def plot(app):
    plot = map_plot.MapPlotWidget(map_plot.ConfigMapPlot(show_layers=True))
    plot.resize(900, 600)
    plot.show()
    app.processEvents()
    yield plot
    plot.unsubscribe()
    plot.close()


def packet(**data):
    return {'_redvypr': {'device': 'gps', 'packetid': 'gps', 'publisher': 'gps', 't': time.time(), 'numpacket': 1,
                         'host': {'host': 'h', 'uuid': 'u', 'addr': 'a'}}, **data}


def names(plot):
    return [plot.panel.list.item(i).text() for i in range(plot.panel.list.count())]


def fixed(plot):
    return {plot.panel.fixed.item(i).text(): plot.panel.fixed.item(i) for i in range(plot.panel.fixed.count())}


# --- configuration ---
def test_configuration_with_two_lists():
    """As it was saved before the lists were one."""
    old = {'rasters': [{'name': 'Depth', 'filename': 'a.tif', 'visible': False}, {'name': 'Chart', 'filename': 'b.tif'}],
           'tracks': [{'name': 'Ship', 'buffersize': 7, **POSITION}], 'follow': 'Ship'}
    config = map_plot.DeviceCustomConfig.model_validate(old)
    assert [(x.kind, x.name) for x in config.layers] == [('raster', 'Depth'), ('raster', 'Chart'), ('track', 'Ship')]
    assert not config.layers[0].visible and config.tracks[0].buffersize == 7 and 'tracks' in old
    again = map_plot.DeviceCustomConfig.model_validate(config.model_dump())
    assert again == config and 'tracks' not in config.model_dump() and [type(x) for x in again.layers] == [type(x) for x in config.layers]
    config = map_plot.ConfigMapPlot(tracks=[map_plot.ConfigMapTrack(name='A')])
    assert [x.name for x in config.layers] == ['A']


def test_old_configuration_of_a_device_and_a_dashboard(app, tmp_path):
    from redvypr.devices.plot.dashboard import DeviceCustomConfig
    file = tmp_path / 'old.yaml'
    file.write_text(yaml.safe_dump({'hostname': 'h', 'devices': [
        {'config_type': 'device', 'devicemodulename': 'redvypr.devices.plot.map_plot', 'custom_config': {'tracks': [{'name': 'Ship', **POSITION}]}}]}))
    r = redvypr.Redvypr(config=merge_configuration(str(file)), nogui=True)
    config = r.devices[0]['device'].custom_config
    assert [x.name for x in config.layers] == ['Ship'] and config.show_layers
    dashboard = DeviceCustomConfig.model_validate({'plots': {'a': {'plottype': 'Map', 'config': {
        'type': 'Map', 'rasters': [{'name': 'Depth'}], 'tracks': []}}}})
    assert [x.name for x in dashboard.plots['a'].config.layers] == ['Depth']


def test_new_layers_and_order(plot):
    """Rasters go below the tracks, unless they are moved."""
    plot.add_track(*POSITION.values(), name='Ship')
    lower, upper = plot.add_raster('a.tif'), plot.add_raster('b.tif')
    assert [x.name for x in plot.config.layers] == ['a', 'b', 'Ship']
    track, (a, b) = plot.tracks[0], plot.rasters
    shore = plot.shorelines[0].zValue()
    assert a.image.zValue() < a.lines.zValue() < b.image.zValue() < shore < track.line.zValue() < track.marker.zValue()
    plot.move_layer(upper, 1)
    assert [x.name for x in plot.config.layers] == ['a', 'Ship', 'b']
    assert a.image.zValue() < shore < track.points.zValue() < b.image.zValue() < track.marker.zValue()
    assert names(plot) == ['b', 'Ship', 'a'] and plot.rasters == [a, b]
    assert lower is plot.config.layers[0]


# --- list ---
def test_check_boxes(app, plot):
    plot.set_region(9, 11, 53, 55)
    ship = plot.add_track(*POSITION.values(), name='Ship', pointsize=3)
    for i in range(3):
        plot.update_data(packet(lat=54 + i / 10, lon=10.0))
    plot.redraw_if_changed()
    track = plot.tracks[0]
    assert track.line.isVisible() and track.marker.isVisible()
    plot.panel.list.item(0).setCheckState(UNCHECKED)
    app.processEvents()
    assert not ship.visible and not any(i.isVisible() for i in track.items)
    plot.update_data(packet(lat=54.5, lon=10.0))            # goes on
    plot.redraw_if_changed()
    assert len(track.positions) == 4 and not any(i.isVisible() for i in track.items) and len(plot.snap_targets()) == 1
    assert plot.panel.list.item(0).checkState() == UNCHECKED
    plot.panel.list.item(0).setCheckState(CHECKED)
    app.processEvents()
    assert ship.visible and track.line.isVisible() and track.points.isVisible()
    row = fixed(plot)
    assert list(row) == ['Graticule', 'Shoreline and land']        # without redvypr there are no stations
    row['Graticule'].setCheckState(UNCHECKED)
    app.processEvents()
    plot.set_shoreline('l')
    fixed(plot)['Shoreline and land'].setCheckState(UNCHECKED)
    app.processEvents()
    assert not plot.config.show_graticule and plot.config.shoreline == 'off'
    fixed(plot)['Shoreline and land'].setCheckState(CHECKED)
    app.processEvents()
    assert plot.config.shoreline == 'l'


def test_drag_buttons_and_menu(app, plot, monkeypatch):
    for name in ('A', 'B', 'C'):
        plot.add_track(*POSITION.values(), name=name)
    panel = plot.panel
    assert names(plot) == ['C', 'B', 'A'] and not panel.buttons['Up'].isEnabled()
    panel.list.insertItem(2, panel.list.takeItem(0))            # what a drop does
    panel.list.dropped.emit()
    app.processEvents()
    assert names(plot) == ['B', 'A', 'C'] and [x.name for x in plot.config.layers] == ['C', 'A', 'B']
    panel.list.setCurrentRow(2)
    assert panel.buttons['Up'].isEnabled() and not panel.buttons['Down'].isEnabled()
    panel.buttons['Up'].click()
    assert names(plot) == ['B', 'C', 'A'] and panel.current().name == 'C'
    menu = {a.text(): a for a in panel.menu_of(panel.current()).actions()}
    menu['Follow'].trigger()
    assert plot.config.follow == 'C'
    answers = [QtWidgets.QMessageBox.StandardButton.No, QtWidgets.QMessageBox.StandardButton.Yes]
    monkeypatch.setattr(QtWidgets.QMessageBox, 'question', lambda *a, **k: answers.pop(0))
    panel.buttons['Remove'].click()
    assert len(names(plot)) == 3
    panel.list.setCurrentRow(1)
    panel.buttons['Remove'].click()
    assert names(plot) == ['B', 'A'] and plot.config.follow == ''


def test_shown_and_add_menu(app, plot, monkeypatch):
    plot.layers_button.click()
    assert plot.panel.isHidden() and not plot.config.show_layers
    plot.add_track(*POSITION.values(), name='Ship')
    plot.fill_menu()
    next(a for a in plot.menu.actions() if a.text() == 'Layers').trigger()
    assert plot.panel.isVisible() and names(plot) == ['Ship'] and plot.layers_button.isChecked()
    menu = next(a.menu() for a in plot.menu.actions() if a.text() == 'Add layer')
    assert [a.text() for a in menu.actions()] == [a.text() for a in plot.panel.add_button.menu().actions()]
    assert map_plot.DeviceCustomConfig().show_layers and not map_plot.ConfigMapPlot().show_layers


def test_stations(app, tmp_path):
    r = redvypr.Redvypr(hostname='h', nogui=True)
    for name in ('one', 'two'):
        path = r.create_metadata_library(str(tmp_path / f'{name}.yaml'), itemtypes=['station'])
        r.add_items([stations.new_station(name, 54.0, 12.0)], library=path)
    r.add_device(devicemodulename='redvypr.devices.plot.map_plot')
    plot = map_plot.MapPlotWidget(redvypr_device=r.devices[0]['device'], config=r.devices[0]['device'].custom_config)
    try:
        plot.show()
        app.processEvents()
        plot.stations.refresh()
        plot.panel.refresh()
        one, two = 'Stations: one.yaml', 'Stations: two.yaml'
        assert {one, two, 'Events', 'Measurements on the tracks'} <= set(fixed(plot))
        fixed(plot)[one].setCheckState(UNCHECKED)
        app.processEvents()
        assert plot.stations._shown.tolist().count(True) == 1 and fixed(plot)[two].checkState() == CHECKED
        plot.stations._set('show_stations', False)
        plot.panel.refresh()
        assert fixed(plot)[two].checkState() == UNCHECKED
        fixed(plot)[one].setCheckState(CHECKED)            # only this one
        app.processEvents()
        assert fixed(plot)[one].checkState() == CHECKED and fixed(plot)[two].checkState() == UNCHECKED
        menu = QtWidgets.QMenu()
        plot.panel.entries[0][1](menu)
        assert 'Export CSV ...' in [a.text() for a in menu.actions()]
    finally:
        plot.unsubscribe()
        plot.close()
