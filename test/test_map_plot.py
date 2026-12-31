"""Map: projections, shorelines and tracks."""
import os
import time

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

import numpy as np
import pytest
from PyQt6 import QtCore, QtWidgets

import redvypr
from redvypr.devices.plot import map_geography as geo
from redvypr.devices.plot import map_plot
from redvypr.redvypr_main_widget import redvyprMainWidget

BALTIC = geo.Region.create(5, 30, 53, 66)
CASES = [(name, region) for name in geo.PROJECTIONS if name != 'custom'
         for region in (geo.WORLD, BALTIC, geo.Region.create(170, -170, -30, -5))]


@pytest.fixture(scope='module')
def app():
    yield QtWidgets.QApplication.instance() or QtWidgets.QApplication([])


@pytest.fixture
def window(app):
    return redvyprMainWidget(width=800, height=600, hostname='map')


def packet(device, **data):
    out = {'_redvypr': {'device': device, 'packetid': device, 'publisher': device, 't': time.time(),
                        'numpacket': 1, 'host': {'host': 'h', 'uuid': 'u', 'addr': 'a'}}}
    out.update(data)
    return out


# --- geography ---
@pytest.mark.parametrize('name, region', CASES)
def test_projection_and_back(name, region):
    projection = geo.Projection(name, region)
    lon, lat = np.meshgrid(np.linspace(region.lon_min + 1, region.lon_max - 1, 15),
                           np.linspace(max(region.lat_min, -88), min(region.lat_max, 88), 15))
    x, y = projection.forward(lon.ravel(), lat.ravel())
    ok = np.isfinite(x)
    assert (ok == projection.visible(lon.ravel(), lat.ravel())).all()
    if name not in ('north_polar', 'south_polar', 'utm'):
        assert ok.sum() > 100
    if ok.any():
        lon2, lat2 = projection.inverse(x[ok], y[ok])
        limit = 1e-4 if projection.name == 'robinson' else 1e-6     # interpolated by PROJ
        assert np.abs(geo.wrap(lon2 - lon.ravel()[ok])).max() < limit and np.abs(lat2 - lat.ravel()[ok]).max() < limit


def test_automatic_projection_and_custom():
    assert [geo.Projection('auto', r).name for r in (geo.WORLD, BALTIC, geo.Region.create(-180, 180, 65, 90),
                                                     geo.Region.create(-180, 180, -90, -60))] == \
        ['robinson', 'laea', 'north_polar', 'south_polar']
    x, y = geo.Projection('custom', geo.WORLD, '3035').forward(10, 52)
    assert x[0] == pytest.approx(4321000) and y[0] == pytest.approx(3210000)
    with pytest.raises(ValueError):
        geo.Projection('custom', geo.WORLD, 'nonsense')
    with pytest.raises(ValueError):
        geo.Region.create(0, 10, 50, 50)


def sample_land(projection, lon, lat, areas):
    """Is the position land? Odd-even rule for each level as in the plot."""
    x, y = (float(v[0]) for v in projection.forward(lon, lat))
    land = False
    for level in sorted(areas):
        ax, ay, fill, _draw = areas[level]
        inside = False
        start = 0
        for end in np.nonzero(~fill)[0]:
            px, py = ax[start:end + 1], ay[start:end + 1]
            px2, py2 = np.roll(px, -1), np.roll(py, -1)
            cross = (py > y) != (py2 > y)
            if cross.any():
                at = px[cross] + (y - py[cross]) / (py2[cross] - py[cross]) * (px2[cross] - px[cross])
                inside ^= bool(np.count_nonzero(at > x) % 2)
            start = end + 1
        if inside:
            land = level % 2 == 1
    return land


PLACES = [('Germany', 10, 51, True), ('Baltic Sea', 19, 57, False), ('Atlantic', -35, 40, False),
          ('Siberia', 179, 68, True), ('Fiji Sea', 175, -25, False), ('Antarctica', 80, -80, True),
          ('South Pole', 45, -88, True), ('Caspian Sea', 51, 42, False), ('Brazil', -55, -15, True),
          ('Australia', 134, -25, True), ('Arctic Ocean', 0, 89, False), ('Lake Superior', -87.5, 47.7, False)]


@pytest.mark.parametrize('name, region, custom', [(n, r, '') for n, r in CASES] + [
    ('robinson', geo.Region.create(120, -60, -90, 90), ''), ('laea', geo.Region.create(-140, -120, -60, -40), ''),
    ('custom', geo.WORLD, '+proj=ortho +lon_0=10 +lat_0=50'), ('custom', geo.WORLD, '4326')])
def test_land_and_water(name, region, custom):
    """Also with the dateline, a pole or the opposite side of the world in the map."""
    projection = geo.Projection(name, region, custom)
    areas = geo.shoreline_areas(projection, geo.load_shoreline(geo.shoreline_files()['c']))
    for place, lon, lat, land in PLACES:
        if projection.visible(lon, lat):
            assert sample_land(projection, lon, lat, areas) == land, place
    # around a view
    box = geo.Region(5, 30, 50, 66)
    if projection.visible(10, 51):
        areas = geo.shoreline_areas(projection, geo.load_shoreline(geo.shoreline_files()['l']), box)
        assert sample_land(projection, 10, 51, areas) and not sample_land(projection, 19, 57, areas)


def test_shoreline_files(tmp_path):
    assert {'c', 'l'} <= set(geo.shoreline_files())
    assert sum(os.path.getsize(f) for f in geo.shoreline_files().values()) < 2e6      # part of the package
    folder = tmp_path / 'binary'
    folder.mkdir()
    data = open(geo.shoreline_files()['l'], 'rb').read()
    (folder / 'gshhs_h.b').write_bytes(data)
    (folder / 'gshhs_f.b').write_bytes(data[:1000])
    files = geo.shoreline_files(str(tmp_path))
    assert files['h'] == str(folder / 'gshhs_h.b') and len(geo.load_shoreline(files['h'])) > 1000
    with pytest.raises(ValueError):
        geo.load_shoreline(files['f'])
    assert geo.choose_resolution(4e7, files) == 'c'
    assert geo.choose_resolution(1e6, files) == 'l'         # i is missing
    assert geo.choose_resolution(3e5, files) == 'h'
    assert geo.choose_resolution(3e5, files, 'c') == 'c'
    assert geo.choose_resolution(3e5, {}) is None


def test_line_across_the_dateline():
    lon, lat = [178, 179, -179, -178, np.nan, -177], [0, 1, 2, 3, np.nan, 4]
    assert geo.Projection('robinson').line(lon, lat)[2].tolist() == [True, False, True, False, False, False]
    pacific = geo.Projection('auto', geo.Region.create(170, -170, -10, 10))
    assert pacific.line(lon, lat)[2].tolist() == [True, True, True, False, False, False]


def test_graticule_labels():
    assert geo.format_lat(54.5) == "54°30'N" and geo.format_lon(-10) == '10°W' and geo.format_lon(190) == '170°W'
    assert geo.format_lon(180) == '180°' and geo.format_lat(0) == '0°'
    assert geo.format_lat(54.005, minutes=False, decimals=3) == '54.005°N'
    projection = geo.Projection('mercator', BALTIC)
    x0, x1, y0, _y1 = projection.region_bounds(BALTIC)
    found = geo.crossings(projection, np.linspace(x0, x1, 200), np.full(200, y0), [10, 20], 'lon')
    assert [v for _i, v in found] == [10, 20] and found[0][0] == pytest.approx(199 * 5 / 25)


def test_heading_on_the_map():
    projection = geo.Projection('north_polar')
    assert geo.screen_angle(projection, 0, 70, 0) == pytest.approx(0, abs=.1)
    assert geo.screen_angle(projection, 90, 70, 0) == pytest.approx(-90, abs=.1)
    assert geo.screen_angle(geo.Projection('mercator'), 90, 70, 45) == pytest.approx(45, abs=.1)


# --- plot ---
def test_tracks(app, caplog):
    plot = map_plot.MapPlotWidget()
    ship = plot.add_track("lat@d:'gps'", "lon@d:'gps'", 'Ship', heading_addr="cog@d:'gps'")
    buoy = plot.add_track("lat@d:'buoy'", "lon@d:'buoy'")
    assert buoy.name == 'Track 2' and buoy.color != ship.color
    plot.update_data(packet('gps', lat=54.0, lon=10.0, cog=90))
    plot.update_data(packet('gps', lat=[54.1, 54.2], lon=[10.1, 10.2]))
    plot.update_data(packet('gps', temperature=3))
    plot.update_data(packet('gps', lat=float('nan'), lon=float('nan')))
    plot.update_data(packet('gps', lat=float('nan'), lon=float('nan')))
    for lat, lon in ((95, 10), ('text', 10), ([1, 2], 3), (None, 3)):
        plot.update_data(packet('gps', lat=lat, lon=lon))
    plot.update_data(packet('gps', lat=54.3, lon=10.3))
    track, other = plot.tracks
    assert len(track.positions) == 5 and track.rejected == 3 and len(other.positions) == 0
    assert len([r for r in caplog.records if 'Ship' in r.getMessage()]) == 1
    plot.redraw_if_changed()
    assert track.line.isVisible() and track.marker.isVisible() and not other.marker.isVisible()
    assert track.last_position == (10.3, 54.3)
    # another projection keeps the positions
    x = track.marker.getData()[0][0]
    plot.set_projection('mercator')
    assert track.marker.getData()[0][0] != x and len(track.positions) == 5
    # a changed copy of the configuration as well
    plot.config = plot.config.model_copy(deep=True)
    plot.applyConfig()
    assert plot.tracks[0] is track and track.config is plot.config.tracks[0]
    assert plot.show_tracks()
    region = plot.view_region()
    assert region.lon_min < 10 and region.lon_max > 10.3 and region.width < 3
    plot.clear_tracks()
    assert len(track.positions) == 0 and not track.marker.isVisible() and not plot.show_tracks()
    plot.remove_track(plot.config.tracks[0])
    assert [t.config.name for t in plot.tracks] == ['Track 2'] and track.line.scene() is None


def test_region_projection_and_follow(app):
    plot = map_plot.MapPlotWidget()
    plot.resize(600, 400)
    assert plot.projection.name == 'robinson' and plot.shoreline_resolution == 'c'
    plot.set_region(9, 12, 54, 55)
    assert plot.projection.name == 'laea' and plot.shoreline_resolution == 'l'
    assert not plot.areas[0].path().isEmpty()
    labels = [text for _v, text in plot.axes['bottom']._tickLevels[0]]
    assert '10°E' in labels
    plot.set_region(170, -170, -20, -10)
    assert plot.projection.lon0 in (180, -180) and plot.config.lon_max == 190
    # wrong entries keep the map
    old = plot.projection
    plot.set_projection('custom', 'nonsense')
    assert plot.projection is old and plot.config.projection == 'auto' and 'nonsense' in plot.status.text()
    plot.set_projection('custom', '3035')
    assert plot.projection.name == 'custom'
    plot.set_projection('auto')
    plot.set_region(9, 12, 54, 55)
    plot.add_track('lat', 'lon', 'Ship')
    plot.set_follow('Ship')
    plot.update_data(packet('gps', lat=58.0, lon=20.0))
    plot.redraw_if_changed()
    region = plot.view_region()
    assert region.lon_min < 20 < region.lon_max and region.lat_min < 58 < region.lat_max and region.width < 10
    plot.set_shoreline('off')
    assert plot.areas[0].path().isEmpty() and plot.shoreline_resolution is None


def test_higher_resolution_only_around_the_view(app, tmp_path):
    (tmp_path / 'gshhs_i.b').write_bytes(open(geo.shoreline_files()['l'], 'rb').read())
    plot = map_plot.MapPlotWidget(map_plot.ConfigMapPlot(shoreline_folder=str(tmp_path), lon_min=5, lon_max=30,
                                                         lat_min=53, lat_max=66))
    assert plot.shoreline_resolution == 'i'
    first = plot._shoreline_region
    assert first.width < 180 and first.lon_min < 5
    plot.show_bounds(*plot.projection.region_bounds(geo.Region(60, 70, 40, 45)))
    plot.update_background()
    assert plot.shoreline_resolution == 'i' and plot._shoreline_region.lon_min > 35


def test_find_positions():
    text = "{}@d:'{}' and i:'{}'"
    streams = [text.format(k, d, i) for k, d, i in (('lat', 'gps', 'GGA'), ('lon', 'gps', 'GGA'), ('lat', 'x', 'x'),
                                                    ('Latitude', 'b', 'b'), ('Longitude', 'b', 'b'),
                                                    ("gnss['lat']", 'c', 'c'), ("gnss['lon']", 'c', 'c'),
                                                    ('plate', 'd', 'd'), ('plone', 'd', 'd'))]
    found = map_plot.find_positions(streams)
    assert [f[0] for f in found] == ['gps (GGA)', 'b', 'c']
    name, lat, lon = found[2]
    plot = map_plot.ConfigMapTrack(lat_addr=lat, lon_addr=lon)
    track = map_plot.Track(plot)
    assert track.add_data(packet('c', gnss={'lat': 1.0, 'lon': 2.0})) and list(track.positions) == [(2.0, 1.0)]


def test_device_and_dashboard(app, window, tmp_path):
    r = window.redvypr_widget.redvypr
    r.add_device(devicemodulename='redvypr.devices.plot.map_plot')
    device = r.devices[-1]['device']
    device.redvyprdevicewidget.update_data(packet('gps', lat=1, lon=2))
    device.redvyprdevicewidget.mapplot.add_track("lat@d:'gps'", "lon@d:'gps'", 'Ship')
    r.add_device(devicemodulename='redvypr.devices.plot.dashboard')
    dashboard = r.devices[-1]['device']
    widget = dashboard.redvyprdevicewidget
    assert widget.add_plot('Map') and widget.add_plot('Datatable')
    plot = widget.plot_widgets['Map 1']
    plot.add_track("lat@d:'gps'", "lon@d:'gps'", 'Ship')
    plot.set_region(5, 30, 53, 66)
    widget.update_plot(packet('gps', lat=54.0, lon=10.0))
    assert len(plot.tracks[0].positions) == 1
    assert sorted(str(a.datakey) for a in dashboard.subscribed_addresses if str(a.datakey) in ('lat', 'lon')) == ['lat', 'lon']
    path = str(tmp_path / 'config.yaml')
    r.save_config(fname=path)
    loaded = redvyprMainWidget(width=800, height=600, hostname='map2',
                               config=redvypr.redvypr.merge_configuration([path]))
    devices = [d['device'] for d in loaded.redvypr_widget.redvypr.devices]
    maps = [d.redvyprdevicewidget for d in devices if hasattr(d.redvyprdevicewidget, 'mapplot')]
    assert [t.name for t in maps[0].mapplot.config.tracks] == ['Ship']
    again = devices[-1].redvyprdevicewidget.plot_widgets['Map 1']
    assert again.projection.region == plot.projection.region and again.config.tracks[0].name == 'Ship'
    widget.dockarea.docks['Map 1'].close()
    assert not [a for a in dashboard.subscribed_addresses if str(a.datakey) in ('lat', 'lon')]


def test_track_dialog(app, window):
    r = window.redvypr_widget.redvypr
    config = map_plot.ConfigMapTrack(lat_addr='', lon_addr='')
    dialog = map_plot.TrackDialog(config, r)
    dialog.accept()
    assert dialog.message.text() and not dialog.result()
    dialog.addresses['lat_addr'].setText("lat@d:'gps'")
    dialog.addresses['lon_addr'].setText("lon@d:'gps'")
    dialog.name.setText('Ship')
    dialog.color.setColor('#0000ff')
    dialog.accept()
    assert dialog.result() and config.name == 'Ship' and str(config.lat_addr.datakey) == 'lat'
    assert map_plot.qcolor(config.color).name() == '#0000ff'


def test_region_is_shown_after_the_window_got_its_size(app):
    """The configuration is applied before the window is shown."""
    plot = map_plot.MapPlotWidget(map_plot.ConfigMapPlot(lon_min=9, lon_max=31, lat_min=53, lat_max=61))
    plot.resize(1000, 700)
    plot.show()
    app.processEvents()

    def fits():
        x0, x1, y0, y1 = plot.projection.region_bounds(plot.projection.region)
        (vx0, vx1), (vy0, vy1) = plot.plotwidget.viewRange()
        inside = vx0 <= x0 and vx1 >= x1 and vy0 <= y0 and vy1 >= y1
        return inside and min((vx1 - vx0) / (x1 - x0), (vy1 - vy0) / (y1 - y0)) < 1.1
    assert fits()
    plot.resize(400, 600)
    app.processEvents()
    assert fits()
    # moved by the user: a new size does not bring the region back
    plot.plotwidget.plotItem.vb.translateBy(x=1e6)
    plot.plotwidget.plotItem.vb.sigRangeChangedManually.emit([True, True])
    plot.resize(600, 600)
    app.processEvents()
    assert not fits()
    plot.close()
