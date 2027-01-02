"""Raster layers of the map: GeoTIFF, netCDF grids and contour lines."""
import os
import threading
import time

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

import numpy as np
import pyproj
import pytest
from PyQt6 import QtWidgets

import redvypr
from redvypr.devices.plot import map_geography as geo
from redvypr.devices.plot import map_plot
from redvypr.devices.plot import map_raster as raster
from redvypr.redvypr_main_widget import redvyprMainWidget

rasterio = pytest.importorskip('rasterio')
from rasterio.transform import from_origin      # noqa: E402


@pytest.fixture(scope='module')
def app():
    yield QtWidgets.QApplication.instance() or QtWidgets.QApplication([])


def depth(lon, lat):
    """A plane, so that every method of averaging gives the same."""
    return -100 + 5 * (np.asarray(lon) - 15) + 8 * (np.asarray(lat) - 56)


def write(filename, data, transform, crs, **settings):
    data = np.atleast_3d(data.T).T if data.ndim == 2 else data
    with rasterio.open(filename, 'w', driver='GTiff', width=data.shape[2], height=data.shape[1], count=data.shape[0],
                       dtype=data.dtype, crs=crs, transform=transform, **settings) as dataset:
        dataset.write(data)
        if 'photometric' in settings and settings['photometric'] == 'palette':
            dataset.write_colormap(1, {0: (0, 0, 0, 0), 1: (255, 0, 0, 255), 2: (0, 0, 255, 255)})
    return str(filename)


@pytest.fixture(scope='module')
def files(tmp_path_factory):
    folder = tmp_path_factory.mktemp('raster')
    # 10 - 20 E, 53 - 59 N, a gap in the north-west
    lon, lat = 10.005 + np.arange(1000) * .01, 58.995 - np.arange(600) * .01
    z = depth(*np.meshgrid(lon, lat)).astype('f4')
    z[:100, :100] = -9999
    out = {'degrees': write(folder / 'degrees.tif', z, from_origin(10, 59, .01, .01), 'EPSG:4326', nodata=-9999)}
    transformer = pyproj.Transformer.from_crs(4326, 32633, always_xy=True)
    x, y = np.meshgrid(300500 + np.arange(400) * 1000., 6399500 - np.arange(500) * 1000.)
    z = depth(*transformer.transform(x, y, direction='INVERSE')).astype('f4')
    out['utm'] = write(folder / 'utm.tif', z, from_origin(300000, 6400000, 1000, 1000), 'EPSG:32633')
    out['no_crs'] = write(folder / 'no_crs.tif', z, from_origin(300000, 6400000, 1000, 1000), None)
    out['no_reference'] = write(folder / 'no_reference.tif', z, None, None)
    colors = np.zeros((3, 60, 100), 'u1')
    colors[0], colors[1, :30] = 200, 100
    out['rgb'] = write(folder / 'rgb.tif', colors, from_origin(10, 59, .1, .1), 'EPSG:4326', photometric='RGB')
    index = np.repeat(np.arange(3, dtype='u1'), 20)[:, None] * np.ones((1, 100), dtype='u1')
    out['palette'] = write(folder / 'palette.tif', index, from_origin(10, 59, .1, .1), 'EPSG:4326', photometric='palette')
    import netCDF4
    out['netcdf'] = str(folder / 'world.nc')
    with netCDF4.Dataset(out['netcdf'], 'w') as nc:
        nc.createDimension('lat', 180)
        nc.createDimension('lon', 360)
        for name, values, unit in (('lat', -89.5 + np.arange(180), 'degrees_north'),
                                   ('lon', -179.5 + np.arange(360), 'degrees_east')):
            variable = nc.createVariable(name, 'f8', (name,))
            variable[:], variable.units = values, unit
            variable.standard_name = {'lat': 'latitude', 'lon': 'longitude'}[name]
        nc.createVariable('tid', 'i2', ('lat', 'lon'))[:] = 7
        elevation = nc.createVariable('elevation', 'f4', ('lat', 'lon'), zlib=True)
        elevation[:] = (-89.5 + np.arange(180))[:, None] * 10 + np.abs(-179.5 + np.arange(360))[None]
    return out


def sampled(source, projection, region, size=(300, 200)):
    view = raster.View(*projection.region_bounds(region), *size)
    values = raster.sample_view(source, projection, view)
    lon, lat = projection.inverse(*(v.ravel() for v in np.meshgrid(*view.centres())))
    return view, values, lon.reshape(values.shape[:2]), lat.reshape(values.shape[:2])


@pytest.mark.parametrize('name', ['degrees', 'utm'])
@pytest.mark.parametrize('projection', ['laea', 'mercator', 'utm', 'robinson', 'north_polar', 'lcc'])
def test_values_are_at_their_position(files, name, projection):
    region = geo.Region(12, 17, 54, 57)
    source = raster.RasterSource(files[name])
    for part in (region, geo.Region(14, 14.1, 55, 55.1), geo.Region(-10, 40, 40, 70)):
        _view, values, lon, lat = sampled(source, geo.Projection(projection, region), part)
        there = np.isfinite(values)
        assert there.any() and np.abs(values - depth(lon, lat))[there].max() < 1.5      # border and gap: nearest
        assert np.median(np.abs(values - depth(lon, lat))[there]) < 0.05
    inside = (lon > 12) & (lon < 17) & (lat > 54) & (lat < 57)
    assert np.isfinite(values[inside]).all() and np.isnan(values[(lon < 9) | (lat > 59.5)]).all()
    source.close()


def test_gap_and_region_of_the_file(files):
    source = raster.RasterSource(files['degrees'])
    _view, values, lon, lat = sampled(source, geo.Projection('mercator'), geo.Region(10, 20, 53, 59))
    assert np.isnan(values[(lon < 10.9) & (lat > 58.1)]).all() and np.isfinite(values[(lon > 11.1) & (lon < 19.9)]).all()
    assert source.region == pytest.approx((10, 20, 53, 59)) and source.kind == 'values'
    region = raster.RasterSource(files['utm']).region
    assert region.lon_min == pytest.approx(11.6, abs=.3) and region.lat_max == pytest.approx(57.7, abs=.3)


def test_netcdf_of_the_world_across_the_dateline(files):
    assert list(raster.variables(files['netcdf'])) == ['tid', 'elevation']
    source = raster.RasterSource(files['netcdf'])       # elevation is preferred
    for projection, region in ((geo.Projection('auto', geo.Region(170, 190, -10, 10)), geo.Region(172, 188, -8, 8)),
                               (geo.Projection('robinson', geo.Region(0, 360, -90, 90)), geo.Region(0, 360, -90, 90)),
                               (geo.Projection('south_polar'), geo.Region(-180, 180, -90, -70))):
        _view, values, lon, lat = sampled(source, projection, region)
        lon = geo.wrap(lon)
        checked = np.isfinite(lon) & (np.abs(lat) < 89) & (np.abs(lon) < 179)
        assert checked.any() and np.isfinite(values[checked]).all()
        assert np.abs(values - (lat * 10 + np.abs(lon)))[checked].max() < 12       # about one cell
        assert np.median(np.abs(values - (lat * 10 + np.abs(lon)))[checked]) < 1
    assert raster.RasterSource(files['netcdf'], 'tid').dataset.read(1).max() == 7
    with pytest.raises(raster.RasterError, match='elevation'):
        raster.RasterSource(files['netcdf'], 'nothing')


def test_pictures(files):
    projection = geo.Projection('mercator')
    for name, north, south in (('rgb', (200, 100, 0, 255), (200, 0, 0, 255)), ('palette', (0, 0, 0, 255), (0, 0, 255, 255))):
        source = raster.RasterSource(files[name])
        assert source.kind == 'image'
        _view, colors, lon, lat = sampled(source, projection, geo.Region(8, 22, 52, 60))
        assert tuple(colors[np.nonzero((lat > 58) & (lat < 58.8) & (lon > 11) & (lon < 19))][0]) == north
        assert tuple(colors[np.nonzero((lat > 53.2) & (lat < 54) & (lon > 11) & (lon < 19))][0]) == south
        assert (colors[lon < 9.9][:, 3] == 0).all()


def test_files_which_cannot_be_shown(files, tmp_path):
    (tmp_path / 'text.tif').write_text('no picture')
    for name, text in ((str(tmp_path / 'missing.tif'), 'no file'), (str(tmp_path / 'text.tif'), 'Cannot read'),
                       (files['no_crs'], 'coordinate system'), (files['no_reference'], 'georeference')):
        with pytest.raises(raster.RasterError, match=text):
            raster.RasterSource(name)
    assert raster.RasterSource(files['no_crs'], crs='32633').region == raster.RasterSource(files['utm']).region
    with pytest.raises(raster.RasterError, match='band'):
        raster.RasterSource(files['utm'], band=2)


def test_contour_lines(files):
    assert raster.contour_levels('off', -100, 0) == [] and raster.contour_levels('', -100, 0) == []
    assert raster.contour_levels('auto', -100, 0) == [-100, -80, -60, -40, -20, 0]
    assert raster.contour_levels('every 50', -120, 20) == [-100, -50, 0]
    assert raster.contour_levels('-10; -50, 5', -100, 0) == [-50, -10]
    assert len(raster.contour_levels('every 0.001', -100, 0)) <= 101
    for wrong in ('every', 'every -1', 'a, b', 'nan'):
        with pytest.raises(ValueError, match='Contour lines'):
            raster.check_contours(wrong)
    source, projection = raster.RasterSource(files['degrees']), geo.Projection('mercator')
    view, values, _lon, _lat = sampled(source, projection, geo.Region(12, 18, 54, 58))
    rendered = raster.render(values, view, raster.Style(contours='-100, -90'), source.region)
    x, y, connect, labels = rendered.lines
    z = depth(*projection.inverse(x, y))
    assert len(x) > 50 and np.minimum(np.abs(z + 100), np.abs(z + 90)).max() < 0.5
    assert np.abs(np.diff(z)[connect[:-1]]).max() < 1 and {label[2] for label in labels} == {-100, -90}


def test_colors(files):
    z = np.array([[-100., -50, 0, 50, np.nan]])
    view = raster.View(0, 1, 0, 1, 5, 1)
    style = raster.Style('topography', False, -100, 50, None, None)
    image = raster.render(z, view, style, geo.WORLD).image
    assert image[0, :, 3].tolist() == [255] * 4 + [0]
    assert image[0, 0, 2] > image[0, 0, 0] and image[0, 3].tolist()[:3] == [255, 255, 255]      # blue, white
    image = raster.render(z, view, style._replace(valid_max=-10), geo.WORLD).image
    assert image[0, :, 3].tolist() == [255, 255, 0, 0, 0]
    assert raster.render(z * np.nan, view, style, geo.WORLD).levels is None
    for name in raster.COLORMAPS:
        assert raster.lookup_table(name).shape == (512, 3)


# --- in the map ---
def wait(app, plot, seconds=15):
    end = time.time() + seconds
    while time.time() < end:
        app.processEvents()
        layers = [layer for layer in plot.rasters if layer.config.visible]
        if not plot.view_timer.isActive() and all(
                layer.error or (layer.rendered is not None and layer.rendered.view == layer.requested.view
                                and layer.settled) for layer in layers):
            return
        time.sleep(.01)
    raise AssertionError('the layers have not been rendered')


@pytest.fixture
def plot(app):
    widget = map_plot.MapPlotWidget(map_plot.ConfigMapPlot(lon_min=8, lon_max=22, lat_min=52, lat_max=60))
    widget.resize(500, 400)
    widget.show()
    app.processEvents()
    yield widget
    widget.close()


def test_layer(app, plot, files):
    config = plot.add_raster(files['degrees'], contours='auto')
    wait(app, plot)
    layer = plot.rasters[0]
    assert config.name == 'degrees' and layer.image.isVisible() and layer.labels and not plot.colorbar.isHidden()
    assert plot.colorbar.ticks()
    x, y = (float(v[0]) for v in plot.projection.forward(15, 56))
    assert layer.value_at(x, y) == pytest.approx(-100, abs=1)
    # the same view: nothing is read again. Other colors: the same values. Zoom: again
    requested, values = layer.requested, layer.rendered.values
    plot.update_background()
    assert layer.requested is requested
    config.colormap, config.valid_max = 'viridis', -100
    plot.applyConfig()
    wait(app, plot)
    assert layer.requested.view == requested.view and layer.rendered.levels[1] <= -100
    assert layer.value_at(*(float(v[0]) for v in plot.projection.forward(17, 56))) is None
    plot.show_bounds(*plot.projection.region_bounds(geo.Region(14, 15, 55, 55.5)))
    wait(app, plot)
    assert layer.requested.view != requested.view and values is not layer.rendered.values
    # another projection
    plot.set_projection('mercator')
    wait(app, plot)
    x, y = (float(v[0]) for v in plot.projection.forward(14, 55))
    assert layer.value_at(x, y) == pytest.approx(-113, abs=1)
    plot.set_layer_visible(config, False)
    assert not layer.image.isVisible() and plot.colorbar.isHidden() and not layer.labels
    plot.remove_layer(config)
    assert plot.rasters == [] and layer.image.scene() is None


def test_several_layers(app, plot, files, caplog):
    lower = plot.add_raster(files['netcdf'], 'World')
    upper = plot.add_raster(files['rgb'], 'Picture', opacity=.5)
    bad = plot.add_raster(files['no_crs'], 'Bad')
    wait(app, plot)
    assert [layer.config.name for layer in plot.rasters] == ['World', 'Picture', 'Bad']
    assert 'coordinate system' in plot.rasters[2].error and not plot.rasters[2].image.isVisible()
    assert len([r for r in caplog.records if 'Bad' in r.getMessage()]) == 1
    assert plot.rasters[1].image.zValue() > plot.rasters[0].image.zValue()
    assert plot.colorbar.title == 'World'       # a picture has no values
    plot.move_layer(lower, 1)
    assert plot.config.layers == [upper, lower, bad]
    assert plot.rasters[1].config is lower and plot.rasters[1].image.zValue() > plot.rasters[0].image.zValue()
    # corrected in the settings
    bad.crs = '32633'
    plot.applyConfig()
    wait(app, plot)
    assert not plot.rasters[2].error and plot.rasters[2].image.isVisible()
    # a changed copy of the configuration keeps the pictures
    layers = plot.rasters
    plot.config = plot.config.model_copy(deep=True)
    plot.applyConfig()
    assert plot.rasters == layers and layers[0].config is plot.config.rasters[0]
    plot.set_region(100, 110, 0, 10)
    plot.show_raster_region(plot.config.rasters[0])
    region = plot.view_region()
    assert region.lon_min < 12 and region.lon_max > 18 and region.width < 40
    plot.fill_menu()
    plot.set_layers_shown(True)
    assert [plot.panel.list.item(i).text() for i in range(3)] == ['Bad', 'World', 'Picture']


def test_loader_latest_request_and_stop(files):
    results, blocked, entered = [], threading.Event(), threading.Event()

    def done(key, request, result):
        results.append((key, request, result))
        entered.set()
        blocked.wait(10)
    loader = raster.RasterLoader(done)
    projection = geo.Projection('mercator')

    def request(width):
        view = raster.View(*projection.region_bounds(geo.Region(12, 18, 54, 58)), width, 50)
        return raster.Request((files['utm'], '', 1, ''), projection, view, raster.Style())
    loader.request('a', request(50))
    assert entered.wait(10)
    for width in (60, 70, 80):
        loader.request('a', request(width))
    blocked.set()
    end = time.time() + 10
    while len(results) < 2 and time.time() < end:
        time.sleep(.01)
    time.sleep(.1)
    assert [r[1].view.width for r in results] == [50, 80]
    thread = loader._thread
    loader.stop()
    thread.join(5)
    assert not thread.is_alive()
    loader.request('b', request(40))        # works again
    while len(results) < 3 and time.time() < end:
        time.sleep(.01)
    assert results[-1][0] == 'b' and isinstance(results[-1][2], raster.Rendered)
    loader.stop()


def test_dialog(app, files):
    config = map_plot.ConfigMapRaster(filename=files['netcdf'], name='World')
    dialog = map_plot.RasterDialog(config)
    assert dialog.variable.currentText() == 'elevation'
    dialog.contours.setCurrentText('nonsense')
    dialog.accept()
    assert 'Contour lines' in dialog.message.text() and not dialog.result()
    dialog.contours.setCurrentText('every 100')
    dialog.valid[1].setText('0')
    dialog.level_auto.setChecked(False)
    dialog.levels[0].setValue(-500)
    dialog.accept()
    assert dialog.result() and config.valid_max == 0 and config.valid_min is None and config.contours == 'every 100'
    assert config.level_min == -500 and not config.level_auto and config.variable == 'elevation'
    dialog = map_plot.RasterDialog(map_plot.ConfigMapRaster(filename=files['no_crs']))
    dialog.accept()
    assert 'coordinate system' in dialog.message.text()
    dialog.crs.setText('32633')
    dialog.accept()
    assert dialog.result()


def test_dashboard_save_and_load(app, files, tmp_path):
    window = redvyprMainWidget(width=800, height=600, hostname='raster')
    r = window.redvypr_widget.redvypr
    r.add_device(devicemodulename='redvypr.devices.plot.dashboard')
    widget = r.devices[-1]['device'].redvyprdevicewidget
    widget.add_plot('Map')
    plot = widget.plot_widgets['Map 1']
    plot.add_raster(files['degrees'], 'Depth', contours='-100, -50', valid_max=0, contour_color='red')
    path = str(tmp_path / 'config.yaml')
    r.save_config(fname=path)
    loaded = redvyprMainWidget(width=800, height=600, hostname='raster2',
                               config=redvypr.redvypr.merge_configuration([path]))
    again = [d['device'] for d in loaded.redvypr_widget.redvypr.devices][-1].redvyprdevicewidget.plot_widgets['Map 1']
    assert again.config.rasters[0].model_dump() == plot.config.rasters[0].model_dump()
    assert again.config.rasters[0].valid_max == 0 and len(again.rasters) == 1
    plot.resize(400, 300)
    plot.update_rasters()
    thread = plot.loader._thread
    widget.dockarea.docks['Map 1'].close()
    if thread is not None:
        thread.join(10)
        assert not thread.is_alive()


def test_without_rasterio(app, plot, files, monkeypatch):
    def missing():
        raise raster.RasterError('Raster layers need the package rasterio: pip install redvypr[map]')
    monkeypatch.setattr(raster, 'rasterio_module', missing)
    assert not raster.available()
    plot.add_raster(files['degrees'])
    wait(app, plot)
    assert 'pip install redvypr[map]' in plot.rasters[0].error and 'pip install' in plot.status.text()
