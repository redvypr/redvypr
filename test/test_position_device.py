"""The simulated ship (redvypr.devices.test.test_position)."""
import os
import queue
import time

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

import pytest
from PyQt6 import QtWidgets

from redvypr.devices.plot import map_geography, map_plot
from redvypr.devices.test import test_position as position
from redvypr.redvypr_main_widget import redvyprMainWidget

GEOD = position.GEOD


def distance(a, b):
    return GEOD.inv(a.lon if hasattr(a, 'lon') else a[1], a.lat if hasattr(a, 'lat') else a[0], b[1], b[0])[2]


def test_waypoints():
    ship = position.Ship(position.DeviceCustomConfig(waypoints='54, 12; 54, 13; 55, 13'))
    assert (ship.lat, ship.lon) == (54, 12)
    ship.move(1000)
    assert distance(ship, (54, 12)) == pytest.approx(1000) and ship.course == pytest.approx(89.6, abs=.1)
    first = GEOD.inv(12, 54, 13, 54)[2]
    ship.move(first)            # around the corner
    assert ship.course == pytest.approx(0, abs=.01) and distance(ship, (54, 13)) == pytest.approx(1000)
    ship.move(ship.length - first - 1000)
    assert distance(ship, (54, 12)) < 0.1       # around once
    ship.move(ship.length * 7 + 500)
    assert distance(ship, (54, 12)) == pytest.approx(500, abs=.1)
    for wrong in ('', '54, 12', '54, 12; 54, 12', '54; 12', 'a, b; 1, 2', '95, 12; 54, 12'):
        with pytest.raises(ValueError):
            position.read_waypoints(wrong)


def test_circle_and_random():
    ship = position.Ship(position.DeviceCustomConfig(mode='circle', lat=57, lon=179.9, radius=20))
    for _i in range(20):
        old = ship.lat, ship.lon
        ship.move(100)
        assert distance(ship, (57, 179.9)) == pytest.approx(20000)
        course = GEOD.inv(old[1], old[0], ship.lon, ship.lat)[0] % 360
        assert abs(map_geography.wrap(course - ship.course)) < 1
    ship = position.Ship(position.DeviceCustomConfig(mode='random', lat=89.9, lon=0, noise=5))
    for _i in range(200):
        old = ship.lat, ship.lon
        ship.move(1000)
        assert distance(ship, old) == pytest.approx(1000) and abs(ship.data()['lat']) <= 90 and 0 <= ship.course < 360


def test_default_route_is_on_the_water():
    ship = position.Ship(position.DeviceCustomConfig())
    shoreline = map_geography.load_shoreline(map_geography.shoreline_files()['l'])
    box = map_geography.Region(10, 24, 53, 60)
    land = [shoreline.polygon(i) for i in shoreline.select(box) if shoreline.level[i] == 1]
    for _i in range(int(ship.length / 5000)):
        ship.move(5000)
        assert not any(map_geography.contains(lon, lat, ship.lon, ship.lat) for lon, lat in land), (ship.lat, ship.lon)


def test_wrong_waypoints_end_the_device(caplog):
    position.start({'device': 'ship', 'thread_uuid': 'u'}, {'waypoints': 'nonsense'}, queue.Queue(), queue.Queue())
    assert 'nonsense' in caplog.text


def test_live_on_the_map():
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    window = redvyprMainWidget(width=800, height=600, hostname='position')
    r = window.redvypr_widget.redvypr

    def wait(condition):
        end = time.time() + 15
        while not condition() and time.time() < end:
            app.processEvents()
            time.sleep(.01)
        assert condition()
    r.add_device(devicemodulename='redvypr.devices.test.test_position')
    ship = r.devices[-1]['device']
    ship.custom_config.interval = .05
    r.add_device(devicemodulename='redvypr.devices.plot.map_plot')
    device = r.devices[-1]['device']
    plot = device.redvyprdevicewidget.mapplot
    ship.thread_start()
    device.thread_start()
    try:
        wait(lambda: map_plot.find_positions(r.get_datastreams()))
        (name, lat, lon), = map_plot.find_positions(r.get_datastreams())
        plot.add_track(lat, lon, name, heading_addr=lat.replace('lat', 'cog', 1))
        track = plot.tracks[0]
        wait(lambda: len(track.positions) >= 5)
        assert track.heading is not None and track.rejected == 0
        assert 54 < track.last_position[1] < 59 and 12 < track.last_position[0] < 21
    finally:
        ship.thread_stop()
        device.thread_stop()
        wait(lambda: not ship.thread_running())
