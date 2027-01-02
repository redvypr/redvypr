"""
Tools of the map: measuring distances, a cursor which shows its position and the scale bar.
"""
import dataclasses
import typing

import numpy as np
import pyqtgraph
from PyQt6 import QtCore, QtGui, QtWidgets

from redvypr import geodesy

Z_TOOLS = 90
SNAP_DISTANCE = 12      # pixels


class MapViewBox(pyqtgraph.ViewBox):
    """Remembers where the menu was opened."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.menu_position = None       # in the coordinates of the projection

    def raiseContextMenu(self, ev):
        point = self.mapSceneToView(ev.scenePos())
        self.menu_position = point.x(), point.y()
        super().raiseContextMenu(ev)


@dataclasses.dataclass
class Point:
    """A point of a measurement. With 'follow' (a function returning (lat, lon) or None) it moves."""
    lat: float
    lon: float
    name: str = ''
    follow: typing.Optional[typing.Callable] = None

    def update(self) -> bool:
        """Takes the new position, True if it has changed."""
        position = self.follow() if self.follow is not None else None
        if position is None or tuple(position) == (self.lat, self.lon):
            return False
        self.lat, self.lon = position
        return True


def text_item(color='black', anchor=(0, 1)):
    item = pyqtgraph.TextItem(color=color, anchor=anchor, fill=pyqtgraph.mkBrush(255, 255, 255, 200))
    item.setZValue(Z_TOOLS + 2)
    return item


class MeasureTool(QtWidgets.QWidget):
    """
    Measures the distance along points which are clicked on the map. This widget is the bar with the
    sum below the map.
    """
    COLOR = '#c2185b'

    def __init__(self, mapplot):
        super().__init__()
        self.map = mapplot
        self.points = []
        self.active = False             # clicks add points
        self._mouse = None              # Point below the mouse
        layout = QtWidgets.QHBoxLayout(self)
        layout.setContentsMargins(4, 0, 4, 0)
        self.text = QtWidgets.QLabel()
        layout.addWidget(self.text, 1)
        self.speed = QtWidgets.QDoubleSpinBox(minimum=0, maximum=1000, decimals=1, suffix=' kn',
                                              value=mapplot.config.measure_speed)
        self.speed.setToolTip('Speed for the time of travel, 0: do not show it')
        self.speed.valueChanged.connect(self._speed_changed)
        layout.addWidget(self.speed)
        self.buttons = {}
        for name, tip, function in (('Undo', 'Remove the last point (Backspace)', self.undo),
                                    ('Finish', 'Keep the measurement and stop adding points (Esc or double click)',
                                     self.finish),
                                    ('Copy', 'Copy the points, distances and courses as a table', self.copy),
                                    ('Close', 'Remove the measurement', self.close_tool)):
            button = self.buttons[name] = QtWidgets.QPushButton(name)
            button.setToolTip(tip)
            button.clicked.connect(lambda _c=False, f=function: f())
            layout.addWidget(button)
        self.line = pyqtgraph.PlotCurveItem(pen=pyqtgraph.mkPen(self.COLOR, width=2))
        self.preview = pyqtgraph.PlotCurveItem(
            pen=pyqtgraph.mkPen(self.COLOR, width=1.5, style=QtCore.Qt.PenStyle.DashLine))
        self.dots = pyqtgraph.ScatterPlotItem(size=8, brush=pyqtgraph.mkBrush(self.COLOR),
                                              pen=pyqtgraph.mkPen('w'))
        for item in (self.line, self.preview, self.dots):
            item.setZValue(Z_TOOLS)
            mapplot.plotwidget.addItem(item, ignoreBounds=True)
        self.labels = []
        self.hide()

    # --- actions ---
    def begin(self, point: typing.Optional[Point] = None):
        self.points = [point] if point is not None else []
        self.active, self._mouse = True, None
        self.show()
        self.map.tool_changed()
        self.redraw()

    def add(self, point: Point):
        if self.points and (self.points[-1].lat, self.points[-1].lon) == (point.lat, point.lon):
            return
        self.points.append(point)
        self.redraw()

    def undo(self):
        if self.points:
            self.points.pop()
            self.redraw()

    def finish(self):
        self.active, self._mouse = False, None
        self.map.tool_changed()
        if len(self.points) < 2:
            self.close_tool()
        else:
            self.redraw()

    def close_tool(self):
        self.points, self.active, self._mouse = [], False, None
        self.hide()
        self.map.tool_changed()
        self.redraw()

    def mouse_moved(self, point: typing.Optional[Point]):
        if self.active:
            self._mouse = point
            self.redraw_preview()

    def refresh(self):
        """Points which follow a track have moved."""
        if any([point.update() for point in self.points]):
            self.redraw()

    # --- result ---
    def legs(self) -> list:
        """(distance [m], course [degrees]) between the points."""
        return [geodesy.distance_course(a.lat, a.lon, b.lat, b.lon) for a, b in zip(self.points, self.points[1:])]

    def time_text(self, distance) -> str:
        speed = self.speed.value()
        if speed <= 0:
            return ''
        return f'{geodesy.format_duration(distance / (speed * geodesy.KNOT))} at {speed:g} kn'

    def table(self) -> str:
        """Tab separated table of the points, for a spreadsheet."""
        rows = [('point', 'lat', 'lon', 'distance_m', 'course_deg', 'sum_m')]
        total = 0.0
        for i, (point, leg) in enumerate(zip(self.points, [None] + self.legs()), start=1):
            total += leg[0] if leg else 0
            rows.append((point.name or str(i), f'{point.lat:.6f}', f'{point.lon:.6f}',
                         f'{leg[0]:.1f}' if leg else '', f'{leg[1]:.1f}' if leg else '', f'{total:.1f}'))
        return '\n'.join('\t'.join(row) for row in rows)

    def copy(self):
        QtWidgets.QApplication.clipboard().setText(self.table())

    # --- drawing ---
    def _speed_changed(self, value):
        self.map.config.measure_speed = value
        self.update_text()

    def update_text(self):
        for name in ('Undo', 'Copy'):
            self.buttons[name].setEnabled(bool(self.points))
        self.buttons['Finish'].setEnabled(self.active)
        legs = self.legs()
        total = sum(distance for distance, _course in legs)
        parts = []
        if legs:
            parts.append(f'<b>{geodesy.format_distance(total)}</b>')
            if len(legs) == 1:
                parts.append(f'course {geodesy.format_course(legs[0][1])}')
            parts.append(self.time_text(total))
        if self.active and self.points and self._mouse is not None:
            last, mouse = self.points[-1], self._mouse
            distance, course = geodesy.distance_course(last.lat, last.lon, mouse.lat, mouse.lon)
            name = f' to {mouse.name}' if mouse.name else ''
            parts.append(f'next{name}: {geodesy.format_distance(distance)}, {geodesy.format_course(course)}')
        elif self.active and not self.points:
            parts.append('Click on the map. Points near a ship, a station or the cursor are taken from it.')
        self.text.setText('&nbsp;&nbsp; '.join(p for p in parts if p))

    def _set_line(self, item, points):
        if len(points) < 2:
            item.setVisible(False)
            return
        parts = [geodesy.geodesic(a.lat, a.lon, b.lat, b.lon) for a, b in zip(points, points[1:])]
        lat, lon = (np.concatenate([part[i] for part in parts]) for i in (0, 1))
        x, y, connect = self.map.projection.line(lon, lat)
        ok = np.isfinite(x)
        item.setVisible(bool(ok.any() and connect.any()))
        if ok.any():
            item.setData(np.where(ok, x, x[ok][0]), np.where(ok, y, y[ok][0]), connect=connect)

    def redraw(self):
        for label in self.labels:
            self.map.plotwidget.removeItem(label)
        self.labels = []
        self._set_line(self.line, self.points)
        if self.points:
            x, y = self.map.projection.forward([p.lon for p in self.points], [p.lat for p in self.points])
            ok = np.isfinite(x)
            self.dots.setData(x[ok], y[ok])
            texts = [''] + [f'{geodesy.format_distance(d)}\n{geodesy.format_course(c)}' for d, c in self.legs()]
            for px, py, text in zip(x, y, texts):
                if text and np.isfinite(px):
                    label = text_item(self.COLOR, anchor=(-0.05, 0))
                    label.setText(text)
                    label.setPos(px, py)
                    self.map.plotwidget.addItem(label, ignoreBounds=True)
                    self.labels.append(label)
        self.dots.setVisible(bool(self.points))
        self.redraw_preview()

    def redraw_preview(self):
        points = [self.points[-1], self._mouse] if self.active and self.points and self._mouse is not None else []
        self._set_line(self.preview, points)
        self.update_text()


class Cursor:
    """A cross on the map which can be moved. It shows its position and the values of the raster layers."""

    def __init__(self, mapplot):
        self.map = mapplot
        self.position = None            # (lat, lon)
        self.target = pyqtgraph.TargetItem(size=18, symbol='crosshair', movable=True, pen=pyqtgraph.mkPen('k', width=1.5),
                                           hoverPen=pyqtgraph.mkPen('#c2185b', width=2))
        self.target.setZValue(Z_TOOLS + 1)
        self.target.setVisible(False)
        self.target.sigPositionChanged.connect(self._moved)
        self.label = text_item(anchor=(-0.06, 1.1))
        self.label.setVisible(False)
        for item in (self.target, self.label):
            mapplot.plotwidget.addItem(item, ignoreBounds=True)
        self._setting = False

    def set(self, lat: float, lon: float):
        self.position = float(lat), float(lon)
        self.redraw()

    def remove(self):
        self.position = None
        self.redraw()

    def _moved(self, *_args):
        if self._setting:
            return
        point = self.target.pos()
        position = self.map.position_at(point.x(), point.y())
        if position is not None:        # else: outside of the map, it goes back at the end
            self.position = position
        self.redraw()

    def text(self) -> str:
        lines = [geodesy.format_position(*self.position, self.map.config.position_format)]
        x, y = self.map.projection.forward(self.position[1], self.position[0])
        return '\n'.join(lines + self.map.layer_values(float(x[0]), float(y[0])))

    def redraw(self):
        there = False
        if self.position is not None:
            x, y = (float(v[0]) for v in self.map.projection.forward(self.position[1], self.position[0]))
            there = bool(np.isfinite(x) and np.isfinite(y))
        self.target.setVisible(there)
        self.label.setVisible(there)
        if there:
            self._setting = True
            self.target.setPos(x, y)
            self._setting = False
            self.label.setPos(x, y)
            self.label.setText(self.text())


def round_length(longest: float) -> float:
    """The largest of 1, 2, 5, 10, 20, 50 ... which is not larger."""
    power = 10.0 ** np.floor(np.log10(longest))
    return float(next(n * power for n in (5, 2, 1) if n * power <= longest * (1 + 1e-9)))


class Sources(QtWidgets.QLabel):
    """The sources of the data of the layers which are shown, at the lower right of the map."""

    def __init__(self, mapplot):
        super().__init__(mapplot.plotwidget)
        self.map = mapplot
        self.setAttribute(QtCore.Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.setTextFormat(QtCore.Qt.TextFormat.PlainText)
        self.setStyleSheet('background: rgba(255, 255, 255, 170); color: #202020; font-size: 7pt; padding: 1px 3px')
        self.setWordWrap(True)
        self.hide()

    def update_text(self):
        texts = dict.fromkeys(c.attribution for c in self.map.config.layers if c.visible and getattr(c, 'attribution', ''))
        area = self.map.viewbox.sceneBoundingRect()
        width = area.width() - ScaleBar.LONGEST - 4 * ScaleBar.MARGIN        # beside the scale
        if not texts or width < 60:
            self.hide()
            return
        self.setText(', '.join(texts))
        width = min(int(width), self.fontMetrics().horizontalAdvance(self.text()) + 12)
        self.resize(width, self.heightForWidth(width))
        self.move(int(area.right()) - self.width(), int(area.bottom()) - self.height())
        self.show()


class ScaleBar(QtWidgets.QWidget):
    """
    A bar with a round length at the lower left of the map. The scale is not the same everywhere in a projection: the
    length is the one at the place of the bar, or in the middle of the map if there is no earth below the bar.
    """
    LONGEST = 150           # pixels
    MARGIN = 12
    UNITS = {'km': ('km',), 'nm': ('nm',), 'both': ('km', 'nm')}

    def __init__(self, mapplot):
        super().__init__(mapplot.plotwidget)
        self.map = mapplot
        self.bars = []              # [(pixels, text)]
        self.setAttribute(QtCore.Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.hide()

    def _distances(self, x, y):
        """The distances [m] from the left end to the pixels x of the scene, None outside of the earth."""
        points = [self.map.viewbox.mapSceneToView(QtCore.QPointF(px, y)) for px in x]
        lon, lat = self.map.projection.inverse(np.array([p.x() for p in points]), np.array([p.y() for p in points]))
        if not np.isfinite(lon).all():
            return None
        steps = [geodesy.distance_course(lat[i], lon[i], lat[i + 1], lon[i + 1])[0] for i in range(len(x) - 1)]
        return np.concatenate([[0.0], np.cumsum(np.asarray(steps, dtype=float).ravel())])

    def update_scale(self):
        units = self.UNITS.get(self.map.config.scale, ())
        area = self.map.viewbox.sceneBoundingRect()
        self.bars = []
        longest = min(self.LONGEST, area.width() / 2)
        if units and longest > 30 and self.map.projection is not None:
            pixels = np.linspace(0, longest, 9)
            distances = self._distances(area.left() + self.MARGIN + pixels, area.bottom() - self.MARGIN)
            if distances is None:
                distances = self._distances(area.center().x() - longest / 2 + pixels, area.center().y())
            if distances is not None and distances[-1] > 0:
                for unit in units:
                    metres = 1852.0 if unit == 'nm' else 1000.0
                    if unit == 'km' and distances[-1] < 1000:
                        unit, metres = 'm', 1.0
                    length = round_length(distances[-1] / metres)
                    self.bars.append((float(np.interp(length * metres, distances, pixels)), f'{length:g} {unit}'))
        if not self.bars:
            self.hide()
            return
        metrics = self.fontMetrics()
        height = (metrics.height() + 7) * len(self.bars) + 4
        width = max(max(n, metrics.horizontalAdvance(text)) for n, text in self.bars) + 12
        self.setGeometry(int(area.left()) + self.MARGIN - 6, int(area.bottom() - self.MARGIN - height + 6),
                         int(width) + 1, int(height))
        self.show()
        self.update()

    def paintEvent(self, _event):
        painter = QtGui.QPainter(self)
        painter.fillRect(self.rect(), QtGui.QColor(255, 255, 255, 170))
        painter.setPen(QtGui.QPen(QtGui.QColor('#202020'), 2))
        metrics = self.fontMetrics()
        for number, (length, text) in enumerate(self.bars):
            top = number * (metrics.height() + 7) + 1
            y = top + metrics.height() + 4
            painter.drawText(6, top + metrics.ascent(), text)
            painter.drawPolyline([QtCore.QPointF(*p) for p in ((6, y - 5), (6, y), (6 + length, y), (6 + length, y - 5))])
