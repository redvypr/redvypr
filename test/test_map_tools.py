"""Measuring and the cursor of the map."""
import os

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

import numpy as np
import pytest
from PyQt6 import QtCore, QtTest, QtWidgets

from redvypr import geodesy
from redvypr.devices.plot import map_plot


@pytest.fixture(scope='module')
def app():
    yield QtWidgets.QApplication.instance() or QtWidgets.QApplication([])


@pytest.fixture
def plot(app):
    plot = map_plot.MapPlotWidget(map_plot.ConfigMapPlot(lon_min=5, lon_max=25, lat_min=52, lat_max=60))
    plot.resize(900, 700)
    plot.show()
    for _i in range(5):
        app.processEvents()
    yield plot
    plot.close()


def pixel(plot, lat, lon):
    x, y = plot.projection.forward(lon, lat)
    point = plot.viewbox.mapViewToScene(QtCore.QPointF(float(x[0]), float(y[0])))
    return plot.plotwidget.mapFromScene(point)


def click(plot, lat, lon, double=False):
    # Not twice within the time of a double click
    QtTest.QTest.qWait(QtWidgets.QApplication.doubleClickInterval() // 10)
    where = pixel(plot, lat, lon)
    mouse = QtTest.QTest
    target = plot.plotwidget.viewport(), QtCore.Qt.MouseButton.LeftButton
    mouse.mouseClick(*target, pos=where)
    if double:      # as the window system does: click, double click, release
        mouse.mouseDClick(*target, pos=where)
        mouse.mouseRelease(*target, pos=where)


def packet(lat, lon):
    return {'_redvypr': {'device': 'gps', 'packetid': 'gps', 'publisher': 'gps', 't': 1., 'numpacket': 1,
                         'host': {'host': 'h', 'uuid': 'u', 'addr': 'a'}}, 'lat': lat, 'lon': lon}


def test_measure_with_the_mouse(app, plot):
    measure = plot.measure
    click(plot, 54, 10)
    assert not measure.points and not measure.isVisible()
    measure.begin()
    assert measure.isVisible() and 'Click' in measure.text.text()
    for _i in range(3):
        app.processEvents()             # the bar makes the map smaller
    for position in ((54, 10), (55, 14), (57, 19)):
        click(plot, *position)
    assert len(measure.points) == 3
    assert [p.lat for p in measure.points] == pytest.approx([54, 55, 57], abs=.05)
    total = sum(d for d, _c in measure.legs())
    assert total == pytest.approx(geodesy.distance_course(54, 10, 55, 14)[0] + geodesy.distance_course(55, 14, 57, 19)[0],
                                  rel=.02)
    assert geodesy.format_distance(total) in measure.text.text() and 'at 10 kn' in measure.text.text()
    assert len(measure.labels) == 2 and measure.line.isVisible()
    # the line to the mouse
    where = pixel(plot, 58, 20)
    plot.mouse_moved(plot.plotwidget.mapToScene(where))
    assert measure.preview.isVisible() and 'next' in measure.text.text()
    QtTest.QTest.keyClick(plot, QtCore.Qt.Key.Key_Backspace)
    measure.undo() if len(measure.points) == 3 else None       # offscreen windows get no shortcuts
    assert len(measure.points) == 2
    measure.finish()
    assert not measure.active and not measure.preview.isVisible() and 'course' in measure.text.text()
    click(plot, 56, 10)
    assert len(measure.points) == 2
    measure.copy()
    rows = [row.split('\t') for row in app.clipboard().text().split('\n')]
    assert len(rows) == 3 and rows[0][0] == 'point' and float(rows[2][3]) == pytest.approx(measure.legs()[0][0], abs=.1)
    measure.close_tool()
    assert not measure.labels and not measure.isVisible() and not measure.line.isVisible()


def test_double_click_ends(app, plot):
    plot.measure.begin()
    for _i in range(3):
        app.processEvents()
    click(plot, 54, 10)
    click(plot, 55, 14)
    click(plot, 57, 19, double=True)
    assert not plot.measure.active and len(plot.measure.points) == 3


def test_measure_to_the_ship(app, plot):
    """A point on the ship moves with it."""
    plot.add_track("lat@d:'gps'", "lon@d:'gps'", 'Ship')
    plot.update_data(packet(55, 12))
    plot.redraw_if_changed()
    plot.measure.begin()
    for _i in range(3):
        app.processEvents()
    click(plot, 55.01, 12.01)
    click(plot, 56, 12)
    ship, free = plot.measure.points
    assert ship.name == 'Ship' and (ship.lat, ship.lon) == (55, 12) and free.follow is None
    before = plot.measure.legs()[0][0]
    plot.update_data(packet(55.5, 12))
    plot.redraw_if_changed()
    assert plot.measure.legs()[0][0] == pytest.approx(before / 2, rel=.03)
    plot.clear_tracks()                 # the last position stays
    plot.measure.refresh()
    assert ship.lat == 55.5


def test_cursor(app, plot):
    cursor = plot.cursor_tool
    cursor.set(54.5, 12.25)
    assert cursor.target.isVisible() and cursor.label.toPlainText() == "54°30.000'N 12°15.000'E"
    plot.set_position_format('decimal')
    assert cursor.label.toPlainText() == '54.50000, 12.25000'
    x, y = plot.projection.forward(14, 56)
    cursor.target.setPos(float(x[0]), float(y[0]))        # as by dragging
    assert cursor.position == pytest.approx((56, 14), abs=1e-6)
    plot.set_projection('mercator')
    x, y = plot.projection.forward(14, 56)
    assert cursor.target.pos().x() == pytest.approx(float(x[0])) and cursor.position == pytest.approx((56, 14), abs=1e-6)
    plot.set_projection('south_polar')      # not visible there
    assert not cursor.target.isVisible() or np.isfinite(cursor.target.pos().x())
    cursor.remove()
    assert not cursor.target.isVisible() and not cursor.label.isVisible()


def test_menu(app, plot):
    plot.fill_menu()
    assert not plot.here_menu.isEnabled()
    x, y = plot.projection.forward(12.25, 54.5)
    plot.viewbox.menu_position = float(x[0]), float(y[0])
    plot.fill_menu()
    actions = {a.text(): a for a in plot.here_menu.actions()}
    actions['Copy 54.50000, 12.25000'].trigger()
    assert app.clipboard().text() == '54.50000, 12.25000'
    actions['Set cursor'].trigger()
    assert plot.cursor_tool.position == pytest.approx((54.5, 12.25))
    actions['Measure from here'].trigger()
    assert plot.measure.active and len(plot.measure.points) == 1 and plot.measure.points[0].name == 'Cursor'
    # the position of a real right click
    plot.viewbox.menu_position = None
    where = pixel(plot, 56, 15)
    QtTest.QTest.mouseClick(plot.plotwidget.viewport(), QtCore.Qt.MouseButton.RightButton, pos=where)
    assert plot.position_at(*plot.viewbox.menu_position) == pytest.approx((56, 15), abs=.05)
    plot.menu.close()


def test_line_across_the_dateline(app):
    plot = map_plot.MapPlotWidget()
    plot.measure.begin()
    for lat, lon in ((0, 170), (10, -170)):
        plot.measure.add(map_plot.tools.Point(lat, lon))
    assert plot.measure.legs()[0][0] < 3e6
    x, _y = plot.measure.line.getData()
    connect = plot.measure.line.opts['connect']
    jumps = np.abs(np.diff(x))[np.asarray(connect[:-1], dtype=bool)]
    assert jumps.max() < 0.1 * (plot.projection.bounds[1] - plot.projection.bounds[0])
    plot.close()
