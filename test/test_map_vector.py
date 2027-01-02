"""Lines and points as layers of the map."""
import json
import os
import time

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

import numpy as np
import pytest
from PyQt6 import QtWidgets

from redvypr import project_files
from redvypr.devices.plot import map_plot, map_vector

CONTENT = {'type': 'FeatureCollection', 'features': [
    {'type': 'Feature', 'properties': {'name': 'Area', 'kind': 'park'}, 'geometry': {
        'type': 'Polygon', 'coordinates': [[[12, 54], [13, 54], [13, 55], [12, 55], [12, 54]]]}},
    {'type': 'Feature', 'properties': {'name': 'Buoy', 'marker-color': '#ff0000'}, 'geometry': {
        'type': 'Point', 'coordinates': [14, 54.5]}},
    {'type': 'Feature', 'properties': {'name': None, 'kind': 'rock'}, 'geometry': {'type': 'Point', 'coordinates': [11, 54.5]}},
    {'type': 'Feature', 'properties': {}, 'geometry': None}]}


@pytest.fixture(scope='module')
def app():
    yield QtWidgets.QApplication.instance() or QtWidgets.QApplication([])


@pytest.fixture
def plot(app):
    plot = map_plot.MapPlotWidget(map_plot.ConfigMapPlot(show_layers=True, lon_min=10, lon_max=15, lat_min=53, lat_max=57))
    plot.resize(900, 600)
    plot.show()
    app.processEvents()
    yield plot
    plot.unsubscribe()
    plot.close()


@pytest.fixture
def file(tmp_path):
    path = tmp_path / 'area.geojson'
    path.write_text(json.dumps(CONTENT))
    return str(path)


def wait(app, plot):
    end = time.time() + 15
    while any(layer.data is None and not layer.error for layer in plot.file_layers):
        assert time.time() < end
        app.processEvents()
        time.sleep(.01)


def test_layer(app, plot, file):
    config = plot.add_vector(file, name_field='name', attribution='© somebody')
    wait(app, plot)
    layer, = plot.file_layers
    assert layer.line.isVisible() and len(layer.line.getData()[0]) == 5 and len(layer.points.data) == 2
    assert [p.brush().color().name() for p in layer.points.points()] == ['#ff0000', map_plot.qcolor(config.color).name()]
    assert sorted(t.toPlainText() for t in layer.names if t.isVisible()) == ['Area', 'Buoy']
    assert plot.sources.text() == '© somebody' and plot.sources.isVisible()
    assert '1 features without' in plot.panel.list.item(0).toolTip()
    def at(lon, lat):
        x, y = plot.projection.forward([lon], [lat])
        return layer.text_at(x[0], y[0])
    assert at(14, 54.5) == 'area: Buoy' and at(11, 54.5) == 'area: kind rock'
    assert at(13, 54.3) == 'area: Area, kind park' and at(12.5, 54.5) == ''         # at the border, in the middle
    plot.set_layer_visible(config, False)
    assert not layer.line.isVisible() and not layer.points.isVisible() and not any(t.isVisible() for t in layer.names)
    assert plot.sources.isHidden() and at(14, 54.5) == ''
    plot.set_layer_visible(config, True)
    assert layer.line.isVisible() and plot.file_layers == [layer]
    config.linewidth, config.file_colors = 0, False
    plot.applyConfig()
    assert not layer.line.isVisible() and at(13, 54.3) == '' and len({p.brush().color().name() for p in layer.points.points()}) == 1
    plot.show_layer(config)
    region = plot.view_region()
    assert region.lon_min < 11 and region.lon_max > 14 and region.width < 6
    again = map_plot.ConfigMapPlot.model_validate(plot.config.model_dump())
    assert again == plot.config and isinstance(again.layers[0], map_vector.ConfigMapVector)
    plot.remove_layer(config)
    assert plot.file_layers == [] and layer.line.scene() is None and plot.sources.isHidden()


def test_large_line(app, plot, tmp_path):
    """Only the corners which are seen are drawn."""
    t = np.linspace(0, 1, 100000)
    file = tmp_path / 'coast.geojson'
    file.write_text(json.dumps({'type': 'LineString', 'coordinates': np.column_stack(
        [10 + 5 * t, 55 + np.sin(t * 300) * 0.5 + np.sin(t * 20000) * 0.01]).round(6).tolist()}))
    plot.add_vector(str(file))
    wait(app, plot)
    layer, = plot.file_layers
    assert 1000 < len(layer.line.getData()[0]) < 40000
    before = len(layer.line.getData()[0])
    plot.set_region(12.4, 12.41, 54.9, 55.1)
    plot.update_background()
    x, _y = layer.line.getData()
    (x0, x1), _range = plot.plotwidget.viewRange()
    assert len(x) < before / 2 and ((x > x0) & (x < x1)).sum() > 100       # all corners here
    plot.set_projection('mercator')
    plot.redraw_if_changed()
    assert layer.line.isVisible()


def test_dialog(app, plot, file, tmp_path, monkeypatch):
    def accept(dialog):
        assert dialog.name_field.currentText() == 'name' and dialog.crs.placeholderText() == 'from the file'
        for spin in dialog.numbers.values():
            spin.setValue(0)
        dialog.accept()
        assert 'nothing' in dialog.message.text() and not dialog.result()
        dialog.numbers['linewidth'].setValue(3)
        dialog.attribution.setText('me')
        dialog.accept()
        return dialog.result()
    monkeypatch.setattr(QtWidgets.QFileDialog, 'getOpenFileName', lambda *a, **k: (file, ''))
    monkeypatch.setattr(map_plot.VectorDialog, 'exec', accept)
    next(a for a in plot.panel.add_button.menu().actions() if a.text().startswith('Lines')).trigger()
    config, = plot.config.layers
    assert (config.name, config.name_field, config.linewidth, config.attribution) == ('area', 'name', 3, 'me')


def test_dialog_of_other_files(app, tmp_path):
    from test_map_vector_files import blob, geopackage, wkb
    import shapefile
    file = geopackage(tmp_path / 'a.gpkg', {'one': (4326, [('p', blob(wkb(1, [10, 54])))]),
                                            'two': (0, [('p', blob(wkb(1, [600000, 5900000])))])})
    config = map_vector.ConfigMapVector(filename=file)
    dialog = map_vector.VectorDialog(config, new=True)
    assert dialog.crs.placeholderText() == 'WGS 84' and dialog.name_field.currentText() == 'name' and not dialog.message.text()
    dialog.layer.setCurrentText('two')
    assert 'not known' in dialog.crs.placeholderText() and not dialog.message.text()
    dialog.accept()
    assert 'EPSG:4326' in dialog.message.text()
    dialog.crs.setText('25832')
    dialog.accept()
    assert dialog.result() and (config.layer, config.crs) == ('two', '25832')
    with shapefile.Writer(str(tmp_path / 'b.shp'), shapeType=shapefile.POINT) as w:
        w.field('Title', 'C')
        w.point(1, 2)
        w.record('x')
    dialog = map_vector.VectorDialog(map_vector.ConfigMapVector(filename=str(tmp_path / 'b.shp')), new=True)
    dialog.accept()
    assert dialog.name_field.currentText() == 'Title' and not dialog.result()
    assert {os.path.basename(f[0]) for f in project_files.files_beside(str(tmp_path / 'b.shp'))} == {'b.shx', 'b.dbf'}
