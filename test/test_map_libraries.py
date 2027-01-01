"""The menu 'Libraries' of the map."""
import os
import types

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

import pytest
from PyQt6 import QtWidgets

import redvypr
from redvypr import events, items, metadata_sources, stations
from redvypr.devices.plot import map_plot, map_stations
from redvypr.redvypr_main_widget import redvyprMainWidget


@pytest.fixture(scope='module')
def app():
    yield QtWidgets.QApplication.instance() or QtWidgets.QApplication([])


@pytest.fixture
def r(app):
    return redvypr.Redvypr(hostname='libraries', nogui=True)


@pytest.fixture
def plot(app, r):
    plot = map_plot.MapPlotWidget(map_plot.ConfigMapPlot(lon_min=5, lon_max=25, lat_min=52, lat_max=60),
                                  redvypr_device=types.SimpleNamespace(redvypr=r))
    yield plot
    plot.unsubscribe()
    plot.close()


def menu(plot):
    """{title without the number of changes: {text: action}}, and the actions of the menu itself under None."""
    plot.fill_menu()
    found = plot.libraries.menu.actions()
    out = {a.text().split(' (')[0]: {b.text(): b for b in a.menu().actions()} for a in found if a.menu()}
    out[None] = {a.text(): a for a in found if not a.menu()}
    return out


def test_all_loaded_libraries_are_shown(r, plot, tmp_path):
    for name, itemtypes in (('general', None), ('sensors', ['sensor', 'logger']), ('stations', ['station']),
                            ('events', ['event'])):
        r.create_metadata_library(str(tmp_path / f'{name}.yaml'), itemtypes=itemtypes)
    actions = menu(plot)
    new = {name[:-5]: [t for t in ('New stations go here', 'New events go here') if t in actions[name]]
           for name in actions if name}
    assert new == {'general': ['New stations go here', 'New events go here'], 'sensors': [],
                   'stations': ['New stations go here'], 'events': ['New events go here']}
    assert not actions['sensors.yaml']['Only for: sensor, logger'].isEnabled() and 'Unload' in actions['sensors.yaml']
    assert 'Show stations' in actions['stations.yaml'] and 'Show stations' not in actions['general.yaml']
    # a general library can be chosen although there is nothing in it
    actions['general.yaml']['New stations go here'].trigger()
    actions['general.yaml']['New events go here'].trigger()
    general = str(tmp_path / 'general.yaml')
    assert plot.stations.active_library() == plot.events.active_library() == general
    assert plot.stations.status.text() == 'Stations and events: general.yaml'
    assert map_stations.StationDialog(plot.stations, position=(55, 10)).library == general
    assert plot.events.dialog(events.new_event(lat=55, lon=10), new=True).editor.library == general
    actions = menu(plot)
    assert actions['general.yaml']['New events go here'].isChecked()
    assert not actions['events.yaml']['New events go here'].isChecked()


def test_one_library_for_both(r, plot, tmp_path, monkeypatch):
    event = plot.events.add(events.new_event(num=1, name='early', lat=55, lon=10))
    monkeypatch.setattr(QtWidgets.QInputDialog, 'getItem', lambda *a, **k: ('Stations and events', True))
    monkeypatch.setattr(QtWidgets.QFileDialog, 'getSaveFileName', lambda *a, **k: (str(tmp_path / 'cruise'), ''))
    plot.libraries.create_dialog()
    path = str(tmp_path / 'cruise.yaml')
    assert metadata_sources.library_itemtypes(path) == ['station', 'event']
    plot.stations.add(stations.new_station('A', 55, 11), plot.stations.target_library())
    started = plot.stations.start_event('A')
    assert {r.library_of(a) for a in (event.address, started.address, plot.stations.get('A').address)} == {path}
    assert plot.stations.status.text() == 'Stations and events: cruise.yaml (3 not saved)'
    menu(plot)[None]['Save all'].trigger()
    assert r.library_unsaved() == [] and len(metadata_sources.read_library_storage(path)) == 3
    actions = menu(plot)
    assert not actions[None]['Save all'].isEnabled() and not actions['cruise.yaml']['Save'].isEnabled()
    actions['cruise.yaml']['Unload'].trigger()
    assert not plot.stations.stations and not plot.events.events and plot.stations.status.text() == ''
    plot.libraries.load(path)
    assert plot.stations.active_library() == plot.events.active_library() == path


def test_save_all_includes_other_items(r, plot, tmp_path):
    paths = [r.create_metadata_library(str(tmp_path / f'{t}.yaml'), itemtypes=[t]) for t in ('logger', 'station')]
    r.add_items([items.Item(itemtype='logger', id='l1')], library=paths[0])
    plot.stations.add(stations.new_station('A', 55, 11), paths[1])
    assert plot.libraries.unsaved() == dict.fromkeys(paths, 1)
    assert plot.libraries.save_all()
    assert [len(metadata_sources.read_library_storage(p)) for p in paths] == [1, 1]


def test_stations_without_a_library(plot):
    plot.stations.add(stations.new_station('A', 55, 11))
    assert list(menu(plot)) == [map_stations.NO_LIBRARY, None]
    menu(plot)[map_stations.NO_LIBRARY]['Show stations'].trigger()
    assert not plot.stations.points.points().size


def test_same_choice_for_map_and_event_device(app, tmp_path):
    main = redvyprMainWidget(width=800, height=600, hostname='a')      # has to be kept
    r = main.redvypr_widget.redvypr
    for name in ('plot.map_plot', 'measurement.event'):
        r.add_device(devicemodulename=f'redvypr.devices.{name}')
    mapdevice, eventdevice = [d['device'] for d in r.devices[-2:]]
    plot = mapdevice.redvyprdevicewidget.mapplot
    paths = [events.create_library(r, str(tmp_path / f'{n}.yaml')) for n in ('one', 'two')]
    plot.events.set_active(paths[1])
    assert eventdevice.custom_config.event_library == mapdevice.custom_config.event_library == paths[1]
    assert events.active_library(r) == paths[1]
    # a map in a dashboard has its configuration elsewhere: it uses the same library
    other = map_plot.MapPlotWidget(map_plot.ConfigMapPlot(), redvypr_device=types.SimpleNamespace(redvypr=r))
    assert other.events.active_library() == paths[1]
    widget = eventdevice.redvyprdevicewidget
    widget = next(w for w in [widget] + widget.findChildren(QtWidgets.QWidget) if hasattr(w, 'set_library'))
    widget.set_library(paths[0])
    assert plot.events.active_library() == other.events.active_library() == paths[0]
    other.unsubscribe()
    other.close()


def test_choice_without_a_device_is_kept_in_the_map(r, plot, tmp_path):
    paths = [events.create_library(r, str(tmp_path / f'{n}.yaml')) for n in ('one', 'two')]
    assert plot.events.active_library() == paths[0]
    plot.events.set_active(paths[1])
    config = map_plot.ConfigMapPlot.model_validate(plot.config.model_dump())
    assert config.event_library == paths[1] and plot.events.active_library() == paths[1]
    plot.stations.add(stations.new_station('A', 55, 11))
    assert r.library_of(plot.stations.start_event('A').address) == paths[1]
