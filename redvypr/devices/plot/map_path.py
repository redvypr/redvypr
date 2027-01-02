"""Lines and points of the map which can be colored by a value, used by the tracks and the CSV layers."""
import numpy as np
import pyqtgraph
from PyQt6 import QtCore, QtGui

from redvypr.devices.plot import map_raster as raster


def qcolor(color) -> QtGui.QColor:
    return QtGui.QColor(*color.as_rgb_tuple(alpha=False))


class ColoredLine(pyqtgraph.GraphicsObject):
    """A line whose parts have different colors: one path for each color."""

    def __init__(self):
        super().__init__()
        self.parts = []
        self.width = 1.0
        self.bounds = QtCore.QRectF()

    def set_data(self, x, y, connect, colors, table, width):
        """The part from the point i to i + 1 has the color table[colors[i + 1]], negative: no color."""
        self.prepareGeometryChange()
        self.parts, self.bounds, self.width = [], QtCore.QRectF(), width
        ends = np.nonzero(connect[:-1])[0] + 1
        ends = ends[colors[ends] >= 0]
        for color in np.unique(colors[ends]):
            i = np.repeat(ends[colors[ends] == color], 2)
            i[::2] -= 1
            path = pyqtgraph.arrayToQPath(x[i], y[i], 'pairs', finiteCheck=False)
            self.parts.append((pyqtgraph.mkPen(table[color], width=width), path))
            self.bounds |= path.controlPointRect()
        self.update()

    def boundingRect(self):
        size = self.pixelVectors()
        margin = (self.width + 2) * max([abs(v.x()) + abs(v.y()) for v in size if v is not None] or [0])
        return self.bounds.adjusted(-margin, -margin, margin, margin)

    def paint(self, painter, *_args):
        for pen, path in self.parts:
            painter.setPen(pen)
            painter.drawPath(path)

class PathItems:
    """
    A line and points. Their configuration has linewidth, pointsize, color, colormap, level_auto, level_min and
    level_max.
    """
    COLORS = 64

    def __init__(self):
        self.levels = None          # values of the first and the last color
        self.projected = np.empty(0), np.empty(0), np.empty(0, dtype=bool)      # x, y, connect of the positions
        self.line = pyqtgraph.PlotCurveItem()
        self.colored = ColoredLine()
        self.points = pyqtgraph.ScatterPlotItem()

    def set_path_order(self, z):
        for item, value in ((self.line, z), (self.colored, z + 0.002), (self.points, z + 0.004)):
            item.setZValue(value)

    def set_path_color(self):
        color = qcolor(self.config.color)
        self.line.setPen(pyqtgraph.mkPen(color, width=self.config.linewidth))
        self.points.setBrush(pyqtgraph.mkBrush(color))
        self.points.setPen(None)

    def value_colors(self, values) -> np.ndarray:
        """Number of the color of each value, -1: no value. Sets the levels."""
        config = self.config
        ok = np.isfinite(values)
        self.levels = None
        colors = np.full(len(values), -1)
        if ok.any():
            low, high = (float(values[ok].min()), float(values[ok].max())) if config.level_auto else \
                sorted((config.level_min, config.level_max))
            if high <= low:
                low, high = low - 0.5, high + 0.5
            self.levels = low, high
            position = np.clip(raster.color_position(config.colormap, values[ok], low, high), 0, 1)
            colors[ok] = np.rint(position * (self.COLORS - 1)).astype(int)
        return colors

    def draw_path(self, projection, lon, lat, values=None):
        """Draws the positions, colored if there are values (nan: the color of the configuration)."""
        config = self.config
        x, y, connect = projection.line(lon, lat) if len(lon) else (np.empty(0), np.empty(0), np.empty(0, dtype=bool))
        self.projected = x, y, connect
        ok = np.isfinite(x)
        colors, table, self.levels = None, None, None
        if values is not None:
            colors = self.value_colors(values)
            table = raster.lookup_table(config.colormap)
            table = table[np.linspace(0, len(table) - 1, self.COLORS).astype(int)]
        if config.linewidth > 0 and connect.any():
            # The points outside are not connected with anything, their coordinates do not matter
            x_line, y_line = np.where(ok, x, x[ok][0]), np.where(ok, y, y[ok][0])
            plain = connect
            if colors is not None:
                self.colored.set_data(x_line, y_line, connect, colors, table, config.linewidth)
                plain = connect.copy()      # without a value: color of the track
                plain[:-1] &= colors[1:] < 0
            self.colored.setVisible(colors is not None)
            self.line.setData(x_line, y_line, connect=plain)
            self.line.setVisible(bool(plain.any()))
        else:
            self.line.setVisible(False)
            self.colored.setVisible(False)
        if config.pointsize > 0:
            if colors is None:
                self.points.setData(x[ok], y[ok], size=config.pointsize)
            else:
                brushes = np.array([pyqtgraph.mkBrush(c) for c in table] + [pyqtgraph.mkBrush(qcolor(config.color))])
                self.points.setData(x[ok], y[ok], size=config.pointsize, brush=brushes[colors[ok]])
        self.points.setVisible(config.pointsize > 0)
