"""Download of maps, from a server in this process: the real ones are not used."""
import http.server
import io
import json
import os
import re
import threading
import time
import types
import urllib.parse
import zipfile

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

import netCDF4
import numpy as np
import pytest
from PyQt6 import QtCore, QtWidgets

from redvypr.devices.plot import map_download as dl
from redvypr.devices.plot import map_plot, map_vector_files
from redvypr.devices.plot.map_geography import Region

rasterio = pytest.importorskip('rasterio')
CHECKED = QtCore.Qt.CheckState.Checked


def height(lon, lat):
    """The world of the server, in metres."""
    return (np.asarray(lon) - 12) * 100 + (np.asarray(lat) - 54) * 10


def tiff(west, north, rows, columns, step_lat, step_lon, offset=0.5):
    lon, lat = west + (np.arange(columns) + offset) * step_lon, north - (np.arange(rows) + offset) * step_lat
    with rasterio.MemoryFile() as memory:
        half = offset - 0.5
        transform = rasterio.transform.from_origin(west + half * step_lon, north - half * step_lat, step_lon, step_lat)
        with memory.open(driver='GTiff', width=columns, height=rows, count=1, dtype='float32', crs='EPSG:4326',
                         transform=transform) as f:
            f.write(height(lon[None, :], lat[:, None]).astype('float32'), 1)
        return memory.read()


class Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *_args):
        pass

    def answer(self, code, content=b'', **headers):
        self.send_response(code)
        for name, value in {'Content-Length': len(content), **headers}.items():
            self.send_header(name.replace('_', '-'), str(value))
        self.end_headers()
        self.wfile.write(content)

    def do_GET(self):
        server = self.server
        server.requests.append(self.path)
        if server.failures:
            return self.answer(server.failures.pop(0), b'busy')
        path, _, query = urllib.parse.unquote(self.path).partition('?')
        if path == '/wcs':
            s, n = map(float, re.search(r'Lat\(([^,]*),([^)]*)\)', query).groups())
            w, e = map(float, re.search(r'Long\(([^,]*),([^)]*)\)', query).groups())
            if server.page:
                return self.answer(200, b'<html>Service <b>closed</b></html>')
            return self.answer(200, tiff(w, n, round((n - s) * 960), round((e - w) * 960), 1 / 960, 1 / 960))
        if path == '/etopo.nc':
            (s, n), (w, e) = [tuple(map(float, m)) for m in re.findall(r'\[\(([^)]*)\):1:\(([^)]*)\)\]', query)]
            lat, lon = np.arange(round((n - s) * 240) + 1) / 240 + s, np.arange(round((e - w) * 240) + 1) / 240 + w
            f = netCDF4.Dataset('x', 'w', memory=1024)
            for name, values in (('latitude', lat), ('longitude', lon)):
                f.createDimension(name, len(values))
                f.createVariable(name, 'f8', (name,))[:] = values
            f.createVariable('z', 'f4', ('latitude', 'longitude'))[:] = height(lon[None, :], lat[:, None])
            return self.answer(200, bytes(f.close()))
        if path.startswith('/cop/'):
            north, lat, east, lon = re.search(r'10_([NS])(\d+)_00_([EW])(\d+)_00', path).groups()
            lat, lon = int(lat) * (1 if north == 'N' else -1), int(lon) * (1 if east == 'E' else -1)
            return self.answer(404) if lon >= 13 else self.answer(200, tiff(lon, lat + 1, 360, 240, 1 / 360, 1 / 240, 0))
        if path == '/gshhg.zip':
            start = int((self.headers.get('Range') or 'bytes=0-')[6:-1])
            if server.cut and not start:        # the connection breaks
                self.send_response(200)
                self.send_header('Content-Length', str(len(server.archive)))
                self.end_headers()
                self.wfile.write(server.archive[:server.cut])
                self.close_connection = True
                return None
            return self.answer(206 if start else 200, server.archive[start:])
        return self.answer(404)

    def do_POST(self):
        query = urllib.parse.parse_qs(self.rfile.read(int(self.headers['Content-Length'])).decode())['data'][0]
        self.server.requests.append(query)
        if self.server.slow:
            self.send_response(200)
            self.end_headers()
            try:
                while not self.server.stop.wait(.02):
                    self.wfile.write(b' ' * 70000)
            except OSError:
                pass
            return
        self.answer(200, json.dumps({'elements': self.server.elements, **self.server.more}).encode())


@pytest.fixture
def server(monkeypatch):
    server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    server.daemon_threads = True
    server.requests, server.failures, server.elements, server.more = [], [], [], {}
    server.page = server.slow = False
    server.cut, server.stop = 0, threading.Event()
    content = io.BytesIO()
    with zipfile.ZipFile(content, 'w') as z:
        for name in ('i', 'h', 'f'):
            z.writestr(f'GSHHG/gshhs_{name}.b', name * 50000)
        z.writestr('../../evil.b', 'x')
    server.archive = content.getvalue()
    thread = threading.Thread(target=server.serve_forever, kwargs={'poll_interval': .02}, daemon=True)
    thread.start()
    url = f'http://127.0.0.1:{server.server_port}'
    for name, path in (('EMODNET_URL', '/wcs'), ('ETOPO_URL', '/etopo.nc'), ('COPERNICUS_URL', '/cop'), ('OVERPASS_URL', '/osm'),
                       ('GSHHG_URL', '/gshhg.zip')):
        monkeypatch.setattr(dl, name, url + path)
    monkeypatch.setattr(dl, 'WAITS', (0.01, 0.01))
    yield server
    server.stop.set()
    server.shutdown()
    server.server_close()


@pytest.fixture(scope='module')
def app():
    yield QtWidgets.QApplication.instance() or QtWidgets.QApplication([])


@pytest.fixture
def plot(app):
    plot = map_plot.MapPlotWidget(map_plot.ConfigMapPlot(show_layers=True, lon_min=11.9, lon_max=12.3, lat_min=54, lat_max=54.3))
    plot.resize(800, 600)
    plot.show()
    app.processEvents()
    yield plot
    plot.unsubscribe()
    plot.close()


def check_grid(path, tolerance):
    with rasterio.open(path) as f:
        z = f.read(1)
        rows, columns = np.nonzero(np.isfinite(z))
        lon, lat = f.transform * (columns + 0.5, rows + 0.5)
        assert np.abs(z[rows, columns] - height(lon, lat)).max() < tolerance
        return f.bounds, f.shape, np.isfinite(z).mean(), f.overviews(1)


# --- regions ---
def test_regions():
    emodnet, etopo, copernicus, *_rest, gshhg = dl.DATASETS
    r = etopo.region(Region(11.994, 12.501, 54.001, 54.25))
    assert r == pytest.approx((11 + 59 / 60, 12 + 31 / 60, 54, 54.25))
    assert dl.region_name(Region(-12.5, 3, -1, 2.25)) == '1S-2.25N_12.5W-3E'
    assert etopo.region(Region(190, 200, 10, 11))[:2] == pytest.approx((-170, -160))
    assert emodnet.region(Region(40, 50, 30, 31)).lon_max == 43
    for dataset, region, text in ((emodnet, Region(100, 101, 30, 31), 'no data'), (etopo, Region(175, 185, 0, 1), '180'),
                                  (copernicus, Region(0, 10, 0, 10), 'too large')):
        with pytest.raises(dl.DownloadError, match=text):
            dataset.region(region)
    assert gshhg.region(Region(0, 100, 0, 80)) == Region()
    parts = dl._parts(Region(10.5, 14.5, 53, 54.5), 2)
    assert [(p.lon_min, p.lon_max) for p in parts] == [(10.5, 12), (12, 14), (14, 14.5)] * 2
    assert [(p.lat_min, p.lat_max) for p in parts[::3]] == [(53, 54), (54, 54.5)]
    assert copernicus.columns(Region(0, 1, 54, 55)) == 2400 and copernicus.columns(Region(0, 1, -10, 10)) == 3600
    assert copernicus.tiles(Region(-0.5, 1, -0.5, 0.5)) == [(-1, -1), (-1, 0), (0, -1), (0, 0)]


# --- files ---
def test_grids(server, tmp_path):
    region = Region(11.9, 12.2, 53.9, 54.1)
    done = []
    result = dl.Emodnet().download(region, str(tmp_path), dl.Progress(lambda *a: done.append(a)))
    bounds, shape, full, overviews = check_grid(result.path, 1e-2)
    assert bounds == pytest.approx((11.9, 53.9, 12.2, 54.1)) and shape == (192, 288) and full == 1 and overviews
    assert len(server.requests) == 4 and done[-1][0] <= done[-1][1]         # in parts, at 54 and 12 degrees
    assert result.settings['valid_max'] == 0 and 'CC BY' in result.settings['attribution']
    text = open(result.path + '.source.txt', encoding='utf-8').read()
    assert 'CC BY 4.0' in text and '53.9N-54.1N' in text and 'navigation' in text
    assert sorted(os.listdir(tmp_path)) == sorted([os.path.basename(result.path) + e for e in ('', '.source.txt')])
    # not loaded again
    server.requests.clear()
    assert dl.Emodnet().download(region, str(tmp_path)).existed and not server.requests
    assert not dl.Emodnet().download(region, str(tmp_path), again=True).existed and server.requests

    result = dl.Etopo().download(Region(9.5, 10.5, 53.9, 54.1), str(tmp_path))
    bounds, shape, full, _overviews = check_grid(result.path, 1e-2)
    assert bounds == pytest.approx((9.5, 53.9, 10.5, 54.1)) and shape == (48, 240) and full == 1

    result = dl.Copernicus().download(Region(12.5, 13.5, 53.9, 54.1), str(tmp_path))
    _bounds, shape, full, _overviews = check_grid(result.path, 0.5)
    assert shape == (720, 2400) and full == pytest.approx(0.5, abs=0.01)       # no tile of the sea
    with pytest.raises(dl.DownloadError, match='only water'):
        dl.Copernicus().download(Region(13.5, 14, 54, 54.1), str(tmp_path))
    assert not [n for n in os.listdir(tmp_path) if n.endswith('.part')]


def test_errors(server, tmp_path):
    region = Region(12, 12.1, 54, 54.1)
    server.failures = [503, 500]
    assert os.path.isfile(dl.Emodnet().download(region, str(tmp_path / 'a')).path) and len(server.requests) == 3
    for failures, text in (([503] * 3, 'busy'), ([500] * 3, 'error \\(500'), ([403], '403')):
        server.failures = failures
        with pytest.raises(dl.DownloadError, match=text):
            dl.Emodnet().download(region, str(tmp_path / 'b'))
        assert os.listdir(tmp_path / 'b') == [] and not server.failures
    server.page = True
    with pytest.raises(dl.DownloadError, match='Service closed'):
        dl.Emodnet().download(region, str(tmp_path / 'b'))
    assert os.listdir(tmp_path / 'b') == []
    server.shutdown()
    server.server_close()
    with pytest.raises(dl.DownloadError, match='cannot be reached'):
        dl.Etopo().download(region, str(tmp_path / 'b'))


def test_openstreetmap(server, tmp_path):
    region = Region(11, 12, 54, 55)
    server.elements = [{'type': 'way', 'id': 1, 'tags': {'natural': 'coastline'},
                        'geometry': [{'lat': 54, 'lon': 11}, {'lat': 54.5, 'lon': 11.5}, {'lat': 55, 'lon': 12}]}]
    result = dl.OsmCoast().download(region, str(tmp_path))
    assert '54.00000,11.00000,55.00000,12.00000' in server.requests[0] and 'OpenStreetMap' in result.settings['attribution']
    assert np.isfinite(map_vector_files.read_vector(result.path).lon).sum() == 3
    server.elements = [
        {'type': 'node', 'id': 1, 'lat': 54.1, 'lon': 11.1, 'tags': {
            'seamark:type': 'buoy_lateral', 'seamark:name': 'Größe 7', 'seamark:buoy_lateral:colour': 'green',
            'seamark:light:character': 'Fl', 'seamark:light:group': '2', 'seamark:light:colour': 'green', 'seamark:light:period': '5'}},
        {'type': 'way', 'id': 2, 'center': {'lat': 54.2, 'lon': 11.2}, 'tags': {'seamark:type': 'wreck'}},
        {'type': 'node', 'id': 3, 'lat': 54.1, 'lon': 11.1, 'tags': {}}]
    data = map_vector_files.read_vector(dl.OsmSeamarks().download(region, str(tmp_path)).path)
    assert map_vector_files.describe(data.properties[0]) == 'Größe 7, type buoy lateral, colour green, light Fl(2) green 5 s'
    assert data.properties[0]['marker-color'] == '#00a040' and data.point_lat.tolist() == [54.1, 54.2]
    server.more = {'remark': 'runtime error: Query timed out'}
    with pytest.raises(dl.DownloadError, match='timed out.*smaller'):
        dl.OsmSeamarks().download(region, str(tmp_path), again=True)
    server.elements, server.more = [], {}
    with pytest.raises(dl.DownloadError, match='no coast'):
        dl.OsmCoast().download(region, str(tmp_path), again=True)
    assert len(os.listdir(tmp_path)) == 4       # the old files are still there


def test_shoreline_goes_on(server, tmp_path):
    server.cut = len(server.archive) // 3
    with pytest.raises(dl.DownloadError, match='goes on where it has stopped'):
        dl.Gshhg().download(None, str(tmp_path))
    part = tmp_path / 'gshhg' / 'gshhg.zip.part'
    assert part.stat().st_size == server.cut and not dl.Gshhg().exists(None, str(tmp_path))
    result = dl.Gshhg().download(None, str(tmp_path))
    assert sorted(os.listdir(result.path)) == ['gshhg.source.txt', 'gshhs_f.b', 'gshhs_h.b', 'gshhs_i.b']
    assert open(os.path.join(result.path, 'gshhs_h.b')).read() == 'h' * 50000
    assert os.listdir(tmp_path) == ['gshhg'] and dl.Gshhg().download(None, str(tmp_path)).existed


# --- window ---
def run(app, dialog, seconds=20):
    end = time.time() + seconds
    while dialog.running:
        assert time.time() < end
        app.processEvents()
        time.sleep(.005)


def test_window(app, plot, server, tmp_path):
    plot.redvypr = types.SimpleNamespace(project=types.SimpleNamespace(folder=str(tmp_path)))
    next(a for a in plot.panel.add_button.menu().actions() if a.text() == 'Download ...').trigger()
    dialog = plot.download_dialog
    assert dialog.borders['West'].value() < 11.95 and not dialog.start_button.isEnabled()
    assert 'about' in dialog.items['emodnet'].text(2) and os.path.join('maps', 'downloads') in dialog.place.text()
    for name, value in (('West', 12), ('East', 12.2), ('South', 54), ('North', 54.2)):
        dialog.borders[name].setValue(value)
    server.elements = [{'lat': 54.1, 'lon': 12.1, 'tags': {'seamark:type': 'rock'}}]
    for key in ('emodnet', 'osm_coast', 'osm_seamarks'):       # there is no coast
        dialog.items[key].setCheckState(0, CHECKED)
    dialog.start_button.click()
    assert dialog.running and not dialog.start_button.isEnabled()
    run(app, dialog)
    assert [c.name for c in plot.config.layers] == ['EMODnet Bathymetry', 'Sea marks of OpenStreetMap']
    assert plot.config.layers[0].valid_max == 0 and 'no coast' in dialog.items['osm_coast'].text(3)
    assert [d.key for d in dialog.chosen()] == ['osm_coast'] and dialog.start_button.isEnabled()
    assert os.path.dirname(plot.config.layers[0].filename) == str(tmp_path / 'maps' / 'downloads')
    assert 'EMODnet' in plot.sources.text() and 'OpenStreetMap' in plot.sources.text()
    # the same again: the layer is shown, not added a second time
    plot.set_layer_visible(plot.config.layers[0], False)
    dialog.use_view()
    for name, value in (('West', 12), ('East', 12.2), ('South', 54), ('North', 54.2)):
        dialog.borders[name].setValue(value)
    assert dialog.items['emodnet'].text(3) == 'already there'
    dialog.items['osm_coast'].setCheckState(0, QtCore.Qt.CheckState.Unchecked)
    dialog.items['emodnet'].setCheckState(0, CHECKED)
    dialog.start()
    run(app, dialog)
    assert len(plot.config.layers) == 2 and plot.config.layers[0].visible
    dialog.borders['East'].setValue(60)
    dialog.borders['North'].setValue(60)
    assert 'too large' in dialog.items['osm_coast'].text(3)
    dialog.borders['East'].setValue(5)
    assert 'larger than West' in dialog.items['emodnet'].text(3)


def test_cancel_and_folder(app, plot, server, tmp_path, monkeypatch):
    plot.show_downloads()
    dialog = plot.download_dialog
    assert 'asked for' in dialog.place.text()
    answers = ['', str(tmp_path)]
    monkeypatch.setattr(QtWidgets.QFileDialog, 'getExistingDirectory', lambda *a, **k: answers.pop(0))
    server.slow = True
    for key in ('osm_coast', 'osm_seamarks'):
        dialog.items[key].setCheckState(0, CHECKED)
    dialog.start()
    assert not dialog.running
    dialog.start()
    assert dialog.running and plot.config.download_folder == str(tmp_path)
    end = time.time() + 10
    while 'MB' not in dialog.items['osm_coast'].text(3) and time.time() < end:
        app.processEvents()
        time.sleep(.005)
    dialog.close()
    app.processEvents()
    assert dialog.running                       # goes on
    plot.show_downloads()
    assert plot.download_dialog is dialog and dialog.isVisible()
    dialog.cancel_button.click()
    run(app, dialog)
    assert [dialog.items[k].text(3) for k in ('osm_coast', 'osm_seamarks')] == ['cancelled'] * 2
    assert os.listdir(tmp_path) == [] and not plot.config.layers and dialog.start_button.isEnabled()


def test_shoreline_is_used(app, plot, tmp_path):
    plot.config.shoreline = 'off'
    plot.add_download(dl.Gshhg(), dl.Result(str(tmp_path)))
    assert plot.config.shoreline == 'auto' and plot.config.shoreline_folder == str(tmp_path) and not plot.config.layers
