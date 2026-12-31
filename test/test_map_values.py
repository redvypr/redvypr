"""Tracks of the map colored by a measured value, also of another device."""
import os
import time

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

import numpy as np
import pytest
from PyQt6 import QtWidgets

import redvypr
from redvypr.devices.plot import map_plot
from redvypr.redvypr_main_widget import redvyprMainWidget


@pytest.fixture(scope='module')
def app():
    yield QtWidgets.QApplication.instance() or QtWidgets.QApplication([])


def packet(device, received, **data):
    out = {'_redvypr': {'device': device, 'packetid': device, 'publisher': device, 't': received,
                        'numpacket': 1, 'host': {'host': 'h', 'uuid': 'u', 'addr': 'a'}}}
    out.update(data)
    return out


def new_track(value="temp@d:'ctd'", **settings):
    return map_plot.Track(map_plot.ConfigMapTrack(name='Ship', lat_addr="lat@d:'gps'", lon_addr="lon@d:'gps'",
                                                  value_addr=value, **settings))


def gps(track, t, **data):
    return track.add_data(packet('gps', t, lat=54 + t / 1000, lon=10.0, **data))


def values(track):
    track.match_values()
    return [None if np.isnan(v) else round(float(v), 6) for v in track.values]


def test_value_nearest_in_time(app):
    track = new_track(max_dt=3)
    track.add_data(packet('ctd', 0.4, temp=1.0))
    for t in range(12):
        assert gps(track, t)
    assert not track.add_data(packet('ctd', 2.6, temp=2.0)) and not track.add_data(packet('ctd', 20, temp=3.0))
    assert not track.add_data(packet('other', 2.6, temp=99.0)) and not track.add_data(packet('ctd', 9, salt=99.0))
    assert values(track) == [1, 1, 2, 2, 2, 2] + [None] * 6
    assert track.last_value == 3 and len(track.positions) == 12


def test_a_later_value_is_used_if_it_is_nearer(app):
    track = new_track(max_dt=10)
    track.add_data(packet('ctd', 0, temp=1.0))
    gps(track, 5)
    gps(track, 6)
    assert values(track) == [1, 1] and len(track._open) == 2
    track.add_data(packet('ctd', 7, temp=2.0))
    assert values(track) == [2, 2]
    track.add_data(packet('ctd', 30, temp=3.0))
    assert values(track) == [2, 2] and len(track._open) == 0


def test_values_stay_when_many_more_arrive(app):
    """The values are forgotten, the positions keep theirs."""
    track = new_track(max_dt=5)
    for t in range(300):
        gps(track, t)
        track.add_data(packet('ctd', t + .5, t=[t + i / 100 for i in range(50)], temp=[float(t)] * 50))
        if t % 7 == 0:
            track.match_values()
    found = values(track)
    assert None not in found and all(abs(v - t) <= 1 for t, v in enumerate(found))
    assert len(track._values) < 1000 and len(track._open) < 10


def test_same_packet(app):
    track = new_track("temp@d:'gps'", max_dt=0)
    gps(track, 0, temp=5)
    gps(track, 1)
    gps(track, 2, temp=float('nan'))
    track.add_data(packet('gps', 5, lat=[54.1, 54.2, 54.3], lon=[10, 10, 10], temp=[1, 2, 3]))      # no times
    assert values(track) == [5, None, None, 1, 2, 3] and not track._values


def test_times_of_a_packet():
    """The clock of the device does not matter, only the distances of its times."""
    assert map_plot.packet_times(packet('a', 100., t=5.0), 1) == [100]
    assert map_plot.packet_times(packet('a', 100., t=[5, 6, 8]), 3) == [97, 98, 100]
    assert map_plot.packet_times(packet('a', 100., t=[5, 6]), 3) == [100] * 3
    assert map_plot.packet_times(packet('a', 100., t=['a', 'b']), 2) == [100] * 2


def test_wrong_values_do_not_stop_the_track(app, caplog):
    plot = map_plot.MapPlotWidget()
    plot.add_track("lat@d:'gps'", "lon@d:'gps'", 'Ship', value_addr="temp@d:'gps'")
    track = plot.tracks[0]
    for t, value in enumerate(['cold', None, 3.0, 'warm']):
        plot.update_data(packet('gps', t, lat=54.0, lon=10 + t, temp=value))
    assert len(track.positions) == 4 and track.rejected == 2 and track.last_value == 3
    assert len([r for r in caplog.records if 'temp' in r.getMessage()]) == 1
    plot.redraw_if_changed()


def test_colors(app):
    plot = map_plot.MapPlotWidget(map_plot.ConfigMapPlot(lon_min=5, lon_max=20, lat_min=50, lat_max=60))
    config = plot.add_track("lat@d:'gps'", "lon@d:'gps'", 'Ship', value_addr="temp@d:'ctd'", pointsize=5, max_dt=.6)
    track = plot.tracks[0]
    for t in range(10):
        plot.update_data(packet('gps', t, lat=54 + t / 10, lon=10.0))
        if t < 6:
            plot.update_data(packet('ctd', t + .1, temp=10. + t))
    plot.redraw_if_changed()
    assert track.levels == (10, 15) and track.colored.isVisible() and track.line.isVisible()
    assert track._colors().tolist() == [0, 13, 25, 38, 50, 63, -1, -1, -1, -1]
    assert len(track.colored.parts) == 5 and not track.colored.boundingRect().isEmpty()
    assert len({point.brush().color().name() for point in track.points.points()}) == 7      # 6 values and red
    assert track.label.toPlainText() == 'Ship: 15'
    bar, = plot.track_colorbars
    assert not bar.isHidden() and bar.levels == (10, 15) and 'temp' in bar.title
    # fixed range
    config.level_auto, config.level_min, config.level_max = False, 0, 20
    plot.applyConfig()
    assert track.levels == (0, 20) and bar.levels == (0, 20)
    # another value: the positions stay, the old values do not
    config.value_addr = redvypr.RedvyprAddress("salt@d:'ctd'")
    plot.applyConfig()
    assert len(track.positions) == 10 and np.isnan(track.values).all() and bar.isHidden()
    # no value
    config.value_addr = redvypr.RedvyprAddress('')
    plot.applyConfig()
    assert not track.colored.isVisible() and track.line.isVisible() and track.label.toPlainText() == 'Ship'
    config.buffersize = 4
    plot.applyConfig()
    plot.update_data(packet('gps', 20, lat=55, lon=11.0))
    assert len(track.positions) == len(track.samples) == 4


def test_line_across_the_dateline(app):
    plot = map_plot.MapPlotWidget()
    plot.add_track("lat@d:'gps'", "lon@d:'gps'", 'Ship', value_addr="temp@d:'gps'")
    for t, lon in enumerate([178, 179, -179, float('nan'), -178, -177]):
        plot.update_data(packet('gps', t, lat=0 if lon == lon else lon, lon=lon, temp=1.0))
    plot.redraw_if_changed()
    _pen, path = plot.tracks[0].colored.parts[0]
    assert path.elementCount() == 4         # 178 - 179 and -178 - -177


def test_dialog(app):
    config = map_plot.ConfigMapTrack(lat_addr='lat', lon_addr='lon')
    dialog = map_plot.TrackDialog(config)
    assert not dialog.colormap.isEnabled()
    dialog.addresses['value_addr'].setText("temp@d:'ctd'")
    assert dialog.colormap.isEnabled() and not dialog.levels[0].isEnabled()
    dialog.level_auto.setChecked(False)
    dialog.levels[0].setValue(20)
    dialog.levels[1].setValue(5)
    dialog.colormap.setCurrentText('plasma')
    dialog.max_dt.setValue(2)
    dialog.accept()
    assert str(config.value_addr.datakey) == 'temp' and (config.level_min, config.level_max) == (5, 20)
    assert config.colormap == 'plasma' and config.max_dt == 2 and not config.level_auto


def test_live_with_two_devices(app, tmp_path):
    """Position of one device, value and unit of another one."""
    window = redvyprMainWidget(width=800, height=600, hostname='values')
    r = window.redvypr_widget.redvypr

    def wait(condition):
        end = time.time() + 20
        while not condition() and time.time() < end:
            app.processEvents()
            time.sleep(.01)
        assert condition()

    def add(module):
        r.add_device(devicemodulename=module)
        return r.devices[-1]['device']
    ship, sensor = add('redvypr.devices.test.test_position'), add('redvypr.devices.test.test_device')
    device = add('redvypr.devices.plot.map_plot')
    ship.custom_config.interval = .05
    plot = device.redvyprdevicewidget.mapplot
    plot.add_track(f"lat@d:'{ship.name}'", f"lon@d:'{ship.name}'", 'Ship', value_addr=f"sine_rand@d:'{sensor.name}'")
    devices = ship, sensor, device
    try:
        for d in devices:
            d.thread_start()
        track = plot.tracks[0]
        wait(lambda: track.levels is not None and np.isfinite(track.values).sum() > 5)
        assert not plot.track_colorbars[0].isHidden()
        wait(lambda: '[g/kg]' in plot.track_colorbars[0].title)
    finally:
        for d in devices:
            d.thread_stop()
        wait(lambda: not any(d.thread_running() for d in devices))
    path = str(tmp_path / 'config.yaml')
    r.save_config(fname=path)
    loaded = redvyprMainWidget(width=800, height=600, hostname='values2',
                               config=redvypr.redvypr.merge_configuration([path]))
    again = [d['device'] for d in loaded.redvypr_widget.redvypr.devices][-1].custom_config.tracks[0]
    assert again.model_dump() == plot.config.tracks[0].model_dump() and str(again.value_addr.datakey) == 'sine_rand'
