"""
Lines and points of a file as a layer of the map: GeoJSON, Shapefile or GeoPackage, e.g. borders of areas, planned
transects, coasts or sea marks.
"""
import os
import typing

import numpy as np
import pydantic
import pyqtgraph
from pydantic_extra_types import Color as pydColor
from PyQt6 import QtCore, QtGui, QtWidgets

from redvypr.devices.plot import map_vector_files as files
from redvypr.devices.plot.map_path import FileLayer, qcolor
from redvypr.devices.plot.map_stations import draw_labels
from redvypr.project import PROJECT_FILE

NEAR_LINE = 6               # pixels between the mouse and a line which is described
LARGE = 50_000_000          # bytes, a GeoJSON file larger than this is not read to show its properties


class ConfigMapVector(pydantic.BaseModel):
    kind: typing.Literal['vector'] = pydantic.Field(default='vector')
    visible: bool = pydantic.Field(default=True, description='Show the layer')
    name: str = pydantic.Field(default='Lines', description='Name of the layer')
    filename: str = pydantic.Field(default='', json_schema_extra={PROJECT_FILE: 'maps'},
                                   description='GeoJSON, Shapefile or GeoPackage')
    layer: str = pydantic.Field(default='', description='Layer of a GeoPackage, empty: the first one')
    crs: str = pydantic.Field(default='', description='Coordinate system (EPSG code or PROJ text), only for files which do not contain it')
    name_field: str = pydantic.Field(default='', description='Property with names which are shown on the map')
    color: pydColor = pydantic.Field(default=pydColor('blue'), description='Color of the lines and points')
    linewidth: float = pydantic.Field(default=1.5, ge=0, description='Width of the lines, 0: no lines')
    pointsize: float = pydantic.Field(default=7.0, ge=0, description='Size of the points, 0: no points')
    file_colors: bool = pydantic.Field(default=True, description='Points with a property marker-color have this color')
    attribution: str = pydantic.Field(default='', description='Source of the data, shown on the map')

    @property
    def source(self) -> tuple:
        """What is read from which file."""
        return self.filename, self.layer, self.crs


class VectorLayer(FileLayer):
    """The items of a layer with lines and points."""
    LEFT_OUT = 'features without lines and points are not shown'

    def __init__(self, config: ConfigMapVector, mapplot):
        super().__init__(config, mapplot)
        self._line = self._drawn = np.empty(0), np.empty(0), np.empty(0, dtype=bool)        # all corners, the ones drawn
        self._features = np.empty(0, dtype=int)     # of the corners drawn
        self._points = np.empty(0), np.empty(0)
        self._labels = np.empty(0), np.empty(0), []

    @staticmethod
    def read_source(source):
        return files.read_vector(*source)

    def positions(self) -> tuple:
        return np.concatenate([self.data.lon, self.data.point_lon]), np.concatenate([self.data.lat, self.data.point_lat])

    def draw(self):
        config, data, projection = self.config, self.data, self.map.projection
        self._line = projection.line(data.lon, data.lat) if len(data.lon) else self._line
        self._points = px, py = projection.forward(data.point_lon, data.point_lat) if len(data.point_lon) else \
            (np.empty(0), np.empty(0))
        ok = np.isfinite(px)
        shown = config.pointsize > 0 and bool(ok.any())
        if shown:
            colors = [data.properties[i].get('marker-color') if config.file_colors else None for i in data.point_feature[ok]]
            brushes = {None: pyqtgraph.mkBrush(qcolor(config.color))}
            for color in set(colors) - {None}:
                c = QtGui.QColor(str(color))
                brushes[color] = pyqtgraph.mkBrush(c) if c.isValid() else brushes[None]
            self.points.setPen(pyqtgraph.mkPen('#404040', width=0.5) if len(brushes) > 1 else None)
            self.points.setData(px[ok], py[ok], size=config.pointsize, brush=[brushes[c] for c in colors])
        self.points.setVisible(shown)
        self._labels = self._find_labels()
        self.update_view()

    def _find_labels(self) -> tuple:
        """Place and text of the names: at the first point of a feature or in the middle of its longest line."""
        data, field = self.data, self.config.name_field
        if not field:
            return np.empty(0), np.empty(0), []
        places = {}
        x, y, _connect = self._line
        if len(x):
            ends = np.nonzero(np.isnan(data.lon))[0]
            for first, last in zip(np.concatenate([[0], ends[:-1] + 1]), ends):
                feature = int(data.line_feature[first])
                if last - first > places.get(feature, (0,))[0]:
                    middle = (first + last) // 2
                    places[feature] = last - first, x[middle], y[middle]
        for i in range(len(data.point_feature) - 1, -1, -1):
            places[int(data.point_feature[i])] = 0, self._points[0][i], self._points[1][i]
        named = [(p[1], p[2], str(data.properties[i][field])) for i, p in sorted(places.items())
                 if data.properties[i].get(field) not in (None, '')]
        return np.array([n[0] for n in named]), np.array([n[1] for n in named]), [n[2] for n in named]

    def update_view(self):
        """The lines with the corners which are needed for this view: a coast can have millions of them."""
        x, y, connect = self._line
        if self.data is None or not self.config.visible or not self.config.linewidth or not len(x):
            self.line.setVisible(False)
            self._drawn = np.empty(0), np.empty(0), np.empty(0, dtype=bool)
            return
        (x0, x1), (y0, y1) = self.map.plotwidget.viewRange()
        width, height = x1 - x0, y1 - y0            # the view can be moved by its size until this is called again
        chosen = files.thin_out(x, y, connect, (x0 - width, x1 + width, y0 - height, y1 + height),
                                self.map.viewbox.viewPixelSize())
        self._drawn = x[chosen], y[chosen], files.connections(connect, chosen)
        self._features = self.data.line_feature[chosen]
        self.line.setData(self._drawn[0], self._drawn[1], connect=self._drawn[2])
        self.line.setVisible(bool(self._drawn[2].any()))

    def draw_names(self, boxes=None):
        """Called for every new view, only names which do not cover each other or boxes are drawn. Returns all boxes."""
        x, y, texts = self._labels if self.data is not None and self.config.visible else (np.empty(0), np.empty(0), [])
        return draw_labels(self.map, self.names, x, y, np.isfinite(x), texts, self.z + 0.006, boxes)

    def text_at(self, x, y) -> str:
        """The properties of the point or line near a place of the map, '' without."""
        if self.data is None or not self.config.visible:
            return ''
        i = self.nearest_point(*self._points, x, y) if self.config.pointsize else None
        feature = self._line_at(x, y) if i is None else self.data.point_feature[i]
        if feature is None:
            return ''
        text = files.describe(self.data.properties[feature], self.config.name_field)
        return f'{self.config.name}: {text}' if text else self.config.name

    def _line_at(self, x, y) -> typing.Optional[int]:
        lx, ly, connect = self._drawn
        first = np.nonzero(connect)[0]
        if not len(first):
            return None
        width, height = self.map.viewbox.viewPixelSize()
        ax, ay = (lx[first] - x) / width, (ly[first] - y) / height
        dx, dy = (lx[first + 1] - lx[first]) / width, (ly[first + 1] - ly[first]) / height
        length = np.maximum(dx ** 2 + dy ** 2, 1e-12)
        t = np.clip(-(ax * dx + ay * dy) / length, 0, 1)
        distance = np.hypot(ax + t * dx, ay + t * dy)
        i = int(np.argmin(distance))
        return int(self._features[first[i]]) if distance[i] <= NEAR_LINE else None


def fields_of(filename, layer='', crs='') -> list:
    """The names of the properties, [] if the file is too large to look."""
    if files.kind_of(filename) == 'geojson' and os.path.getsize(filename) > LARGE:
        return []
    return files.read_vector(filename, layer, crs or 'EPSG:4326').fields


class VectorDialog(QtWidgets.QDialog):
    """Coordinate system, names and appearance of a layer with lines and points."""

    def __init__(self, config: ConfigMapVector, parent=None, title='Lines and points', new=False):
        super().__init__(parent)
        self.setWindowTitle(title)
        self.config, self.new = config, new
        layout = QtWidgets.QFormLayout(self)
        self.message = QtWidgets.QLabel(wordWrap=True)
        self.message.setStyleSheet('color: red')
        self.name = QtWidgets.QLineEdit(config.name)
        layout.addRow('Name', self.name)
        layout.addRow('File', QtWidgets.QLabel(config.filename, wordWrap=True))
        self.layer = QtWidgets.QComboBox()
        try:
            self.layer.addItems(files.layers_of(config.filename))
        except (OSError, ValueError) as e:
            self.message.setText(str(e))
        if self.layer.count():
            self.layer.setCurrentText(config.layer or self.layer.itemText(0))
            layout.addRow('Layer of the file', self.layer)
        self.crs = QtWidgets.QLineEdit(config.crs)
        self.crs.setToolTip('EPSG code or PROJ text, only for files which do not contain their coordinate system')
        layout.addRow('Coordinate system', self.crs)
        self.name_field = QtWidgets.QComboBox(editable=True)
        self.name_field.setToolTip('The property whose text is shown on the map')
        layout.addRow('Names on the map', self.name_field)
        self.color = pyqtgraph.ColorButton(color=qcolor(config.color))
        layout.addRow('Color', self.color)
        self.file_colors = QtWidgets.QCheckBox('use the colors of the file for points', checked=config.file_colors)
        layout.addRow('', self.file_colors)
        self.numbers = {}
        for key, label in (('linewidth', 'Width of the lines'), ('pointsize', 'Size of the points')):
            self.numbers[key] = QtWidgets.QDoubleSpinBox(maximum=100, decimals=1, singleStep=0.5, value=getattr(config, key))
            self.numbers[key].setSpecialValueText('none')
            layout.addRow(label, self.numbers[key])
        self.attribution = QtWidgets.QLineEdit(config.attribution, placeholderText='shown on the map, e.g. © name')
        layout.addRow('Source', self.attribution)
        layout.addRow(self.message)
        buttons = QtWidgets.QDialogButtonBox(QtWidgets.QDialogButtonBox.StandardButton.Ok |
                                             QtWidgets.QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addRow(buttons)
        self.layer.currentTextChanged.connect(self._layer_changed)
        self._layer_changed()

    def _layer_changed(self, *_args):
        """What is in the file, or in this layer of it."""
        layer = self.layer.currentText()
        QtWidgets.QApplication.setOverrideCursor(QtCore.Qt.CursorShape.WaitCursor)
        try:
            self.system = files.coordinate_system(self.config.filename, layer)
            fields = fields_of(self.config.filename, layer, self.crs.text().strip())
            self.message.clear()
        except (OSError, ValueError) as e:
            self.system, fields = None, []
            # without a coordinate system the positions look wrong, that is not the problem then
            self.message.setText('' if self.system is None and 'not on the earth' in str(e) else str(e))
        finally:
            QtWidgets.QApplication.restoreOverrideCursor()
        self.crs.setPlaceholderText(self.system or 'not known, e.g. EPSG:4326')
        self.name_field.clear()
        self.name_field.addItem('')
        self.name_field.addItems(fields)
        guess = files.name_field([f for f in fields if f.lower() != 'id']) if self.new else ''
        self.name_field.setCurrentText(self.config.name_field or guess)

    def accept(self):
        config, crs = self.config, self.crs.text().strip()
        if not any(spin.value() for spin in self.numbers.values()):
            self.message.setText('Without lines and points nothing would be seen')
            return
        try:
            if crs:
                files._crs(crs)
            elif files.coordinate_system(config.filename, self.layer.currentText()) is None:
                raise ValueError('The file does not contain its coordinate system, enter it, e.g. EPSG:4326 for longitude and '
                                 'latitude')
        except (OSError, ValueError) as e:
            self.message.setText(str(e))
            return
        config.name = self.name.text().strip() or 'Lines'
        config.layer, config.crs = self.layer.currentText(), crs
        config.name_field = self.name_field.currentText().strip()
        config.color, config.file_colors = pydColor(self.color.color().name()), self.file_colors.isChecked()
        for key, spin in self.numbers.items():
            setattr(config, key, spin.value())
        config.attribution = self.attribution.text().strip()
        super().accept()
