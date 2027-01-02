"""CSV files as layers of the map."""
import os
import time

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

import numpy as np
import pytest
from PyQt6 import QtWidgets

from redvypr.devices.plot import map_csv, map_plot

TEXT = 'Station;Lat;Lon;Temp\nA;54,5;12,0;10,5\nB;54 45.0 N;12 30.0 E;11\nC;;;\nD;55;13;x\n'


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
    path = tmp_path / 'points.csv'
    path.write_text(TEXT, encoding='utf-8')
    return str(path)


def wait(app, plot):
    end = time.time() + 10
    while any(layer.data is None and not layer.error for layer in plot.file_layers):
        assert time.time() < end
        app.processEvents()
        time.sleep(.01)


def test_read(tmp_path, file):
    data = map_csv.read_positions(file, name_column='Station', value_column='Temp')
    assert data.lat[[0, 1, 3]].tolist() == [54.5, 54.75, 55] and data.lon[[0, 1, 3]].tolist() == [12, 12.5, 13]
    assert np.isnan(data.lat[2]) and np.isnan(data.lon[2]) and data.left_out == 1
    assert data.values[:2].tolist() == [10.5, 11] and np.isnan(data.values[2:]).all() and data.names == list('ABCD')
    path = tmp_path / 'other.csv'
    path.write_text('Position,v\n"54 30 N 12 15 E",1\n"55.5, 13",2\n')
    data = map_csv.read_positions(path)
    assert data.lat.tolist() == [54.5, 55.5] and data.lon.tolist() == [12.25, 13] and data.values is None
    path.write_text('a,b,c\n1,54,12\n2,95,12\n')
    with pytest.raises(ValueError, match='latitude was not found'):
        map_csv.read_positions(path)
    assert map_csv.read_positions(path, 'b', 'c').left_out == 1          # 95 degrees
    with pytest.raises(ValueError, match='no column "d"'):
        map_csv.read_positions(path, 'b', 'd')
    path.write_text('lat,lon\nx,y\n')
    with pytest.raises(ValueError, match='no positions'):
        map_csv.read_positions(path)


def test_beginning_of_a_large_file(tmp_path, monkeypatch):
    path = tmp_path / 'large.csv'
    path.write_text('lat,lon,größe\n' + '54.5,12.25,ä\n' * 2000, encoding='utf-8')
    for size in range(100, 130):
        monkeypatch.setattr(map_csv, 'BEGINNING', size)
        header, known = map_csv.columns_of(path)
        assert header == ['lat', 'lon', 'größe'] and known == {'lat': 0, 'lon': 1}


def test_layer(app, plot, file):
    config = plot.add_csv(file, value_column='Temp', name_column='Station', linewidth=2)
    wait(app, plot)
    layer = plot.file_layers[0]
    assert layer.points.isVisible() and len(layer.points.data) == 3 and layer.colored.isVisible()
    assert layer.levels == (10.5, 11) and plot.track_colorbars[0].title == 'points: Temp'
    assert layer.projected[2].tolist() == [True, False, False, False]       # a gap where there is no position
    assert sorted(t.toPlainText() for t in layer.names if t.isVisible()) == ['A', 'B', 'D']
    x, y = layer.projected[0][1], layer.projected[1][1]
    assert layer.text_at(x, y) == 'points: B, Temp 11' and layer.text_at(x + 1e5, y) == ''
    assert '1 lines without a position' in plot.panel.list.item(0).toolTip()
    # names of stations and events come first
    plot.draw_file_names(np.array([[-1e4, 1e4, -1e4, 1e4]]))
    assert not any(t.isVisible() for t in layer.names)
    plot.update_background()
    assert sum(t.isVisible() for t in layer.names) == 3
    plot.set_layer_visible(config, False)
    assert not layer.points.isVisible() and not any(t.isVisible() for t in layer.names) and plot.track_colorbars[0].isHidden()
    assert layer.text_at(x, y) == ''
    plot.set_layer_visible(config, True)
    assert layer.points.isVisible() and plot.file_layers == [layer]
    # order and another projection
    track = plot.add_track("lat@d:'gps'", "lon@d:'gps'")
    assert layer.points.zValue() < plot.tracks[0].line.zValue() and track.color != config.color
    plot.move_layer(config, 1)
    assert layer.line.zValue() > plot.tracks[0].points.zValue()
    before = layer.projected[0].copy()
    plot.set_projection('mercator')
    assert not np.allclose(before[0], layer.projected[0][0])
    plot.show_layer(config)
    region = plot.view_region()
    assert region.lon_min < 12 and region.lon_max > 13 and region.width < 4
    plot.remove_layer(config)
    assert plot.file_layers == [] and layer.points.scene() is None


def test_changes_and_errors(app, plot, file):
    config = plot.add_csv(file)
    wait(app, plot)
    layer = plot.file_layers[0]
    with open(file, 'a') as f:
        f.write('E;56;14;1\n')
    plot.read_file_again(config)
    end = time.time() + 10
    while len(layer.data.lat) != 5 and time.time() < end:
        app.processEvents()
        time.sleep(.01)
    assert len(layer.points.data) == 4
    # a changed copy of the configuration keeps what was read
    plot.config = plot.config.model_copy(deep=True)
    plot.applyConfig()
    assert plot.file_layers == [layer] and layer.config is plot.config.layers[0]
    plot.config.layers[0].lat_column = 'x'
    plot.applyConfig()
    end = time.time() + 10
    while not layer.error and time.time() < end:
        app.processEvents()
        time.sleep(.01)
    assert 'no column "x"' in layer.error and not layer.points.isVisible()
    assert 'no column "x"' in plot.panel.list.item(0).toolTip()
    plot.add_csv(file + 'x')
    wait(app, plot)
    assert 'There is no file' in plot.file_layers[1].error


def test_dialog_and_configuration(app, plot, file, tmp_path, monkeypatch):
    def accept(dialog):
        assert dialog.columns['lat_column'].currentText() == 'automatic: Lat' and not dialog.colormap.isEnabled()
        dialog.columns['value_column'].setCurrentText('Temp')
        assert dialog.colormap.isEnabled()
        dialog.numbers['pointsize'].setValue(0)
        dialog.accept()
        assert 'nothing' in dialog.message.text() and not dialog.result()
        dialog.numbers['linewidth'].setValue(3)
        dialog.accept()
        return dialog.result()
    monkeypatch.setattr(QtWidgets.QFileDialog, 'getOpenFileName', lambda *a, **k: (file, ''))
    monkeypatch.setattr(map_plot.CsvDialog, 'exec', accept)
    next(a for a in plot.panel.add_button.menu().actions() if a.text() == 'CSV file ...').trigger()
    config, = plot.config.layers
    assert (config.name, config.value_column, config.linewidth, config.pointsize) == ('points', 'Temp', 3, 0)
    again = map_plot.ConfigMapPlot.model_validate(plot.config.model_dump())
    assert again == plot.config and isinstance(again.layers[0], map_csv.ConfigMapCsv)
    other = tmp_path / 'other.csv'
    other.write_text('a,b\n1,54\n')
    dialog = map_csv.CsvDialog(map_csv.ConfigMapCsv(filename=str(other)))
    dialog.accept()
    assert 'latitude' in dialog.message.text()
