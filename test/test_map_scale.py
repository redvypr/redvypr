"""Scale bar of the map."""
import os

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

import numpy as np
import pytest
from PyQt6 import QtCore, QtWidgets

from redvypr import geodesy
from redvypr.devices.plot import map_plot, map_tools


@pytest.fixture(scope='module')
def app():
    yield QtWidgets.QApplication.instance() or QtWidgets.QApplication([])


@pytest.fixture
def plot(app):
    plot = map_plot.MapPlotWidget()
    plot.resize(900, 700)
    plot.show()
    app.processEvents()
    yield plot
    plot.unsubscribe()
    plot.close()


def test_round_length():
    assert [map_tools.round_length(v) for v in (1, 1.9, 2, 4.99, 7, 99, 0.3, 1234)] == [1, 1, 2, 2, 5, 50, 0.2, 1000]


@pytest.mark.parametrize('region', [(10, 14, 53, 56), (11.99, 12.01, 54.49, 54.51), (-180, 180, -90, 90), (-180, 180, 70, 90)])
@pytest.mark.parametrize('projection', ['auto', 'mercator'])
def test_length(app, plot, region, projection):
    """The bar is as long as the distance measured below it."""
    plot.config.scale = 'both'
    plot.config.projection = projection
    plot.set_region(*region)
    app.processEvents()
    bar = plot.scale_bar
    assert not bar.isHidden() and len(bar.bars) == 2
    area = plot.viewbox.sceneBoundingRect()
    y, left = area.bottom() - bar.MARGIN, area.left() + bar.MARGIN
    if plot.position_at(*(lambda p: (p.x(), p.y()))(plot.viewbox.mapSceneToView(QtCore.QPointF(left, y)))) is None:
        return      # the scale of the middle
    for pixels, text in bar.bars:
        number, unit = text.split()
        points = [plot.viewbox.mapSceneToView(QtCore.QPointF(x, y)) for x in np.linspace(left, left + pixels, 30)]
        positions = [plot.position_at(p.x(), p.y()) for p in points]
        if None in positions:
            continue
        distance = sum(geodesy.distance_course(*a, *b)[0] for a, b in zip(positions, positions[1:]))
        assert 10 < pixels <= bar.LONGEST
        assert distance == pytest.approx(float(number) * {'km': 1000, 'm': 1, 'nm': 1852}[unit], rel=0.02)


def test_zoom_and_units(app, plot):
    plot.set_region(10, 14, 53, 56)
    app.processEvents()
    before = plot.scale_bar.bars
    assert before[0][1].endswith(' km')
    plot.viewbox.scaleBy((0.001, 0.001))
    app.processEvents()
    assert plot.scale_bar.bars != before and plot.scale_bar.bars[0][1].endswith(' m')
    plot.set_scale('nm')
    assert len(plot.scale_bar.bars) == 1 and plot.scale_bar.bars[0][1].endswith(' nm')
    plot.set_scale('off')
    assert plot.scale_bar.isHidden()
    plot.fill_menu()
    menu = next(a.menu() for a in plot.menu.actions() if a.text() == 'Scale')
    assert [a.text() for a in menu.actions() if a.isChecked()] == ['Off']
