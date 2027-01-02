"""
A CSV file as a layer of the map: its positions as points or a line, which can be colored by a column. Only shown, unlike
the import of stations. The file is read in a thread.
"""
import dataclasses
import logging
import threading
import typing

import numpy as np
import pydantic
import pyqtgraph
from pydantic_extra_types import Color as pydColor
from PyQt6 import QtWidgets

from redvypr import geodesy, stations
from redvypr.devices.plot import map_raster as raster
from redvypr.devices.plot.map_path import PathItems, qcolor
from redvypr.devices.plot.map_stations import draw_labels
from redvypr.project import PROJECT_FILE

logger = logging.getLogger('redvypr.device.map_csv')
logger.setLevel(logging.INFO)

AUTOMATIC = ''          # column is found by its name
NEAR = 10               # pixels between the mouse and a point whose values are shown
BEGINNING = 200_000     # bytes read to find the columns


class ConfigMapCsv(pydantic.BaseModel):
    kind: typing.Literal['csv'] = pydantic.Field(default='csv')
    visible: bool = pydantic.Field(default=True, description='Show the layer')
    name: str = pydantic.Field(default='CSV', description='Name of the layer')
    filename: str = pydantic.Field(default='', json_schema_extra={PROJECT_FILE: 'maps'},
                                   description='Table with the columns latitude and longitude')
    lat_column: str = pydantic.Field(default=AUTOMATIC, description='Column with the latitude, empty: found by its name')
    lon_column: str = pydantic.Field(default=AUTOMATIC, description='Column with the longitude, empty: found by its name')
    name_column: str = pydantic.Field(default='', description='Column with names which are shown at the points')
    value_column: str = pydantic.Field(default='', description='Column which colors the points and the line')
    color: pydColor = pydantic.Field(default=pydColor('blue'), description='Color of the points and the line')
    pointsize: float = pydantic.Field(default=6.0, ge=0, description='Size of the points, 0: no points')
    linewidth: float = pydantic.Field(default=0.0, ge=0, description='Width of a line through the positions, 0: no line')
    colormap: str = pydantic.Field(default='viridis', description='Colors of the values, a name of a pyqtgraph color map, bathymetry or topography')
    level_auto: bool = pydantic.Field(default=True, description='Fit the colors to the values')
    level_min: float = pydantic.Field(default=0.0, description='Value of the first color, if not automatic')
    level_max: float = pydantic.Field(default=1.0, description='Value of the last color, if not automatic')

    @property
    def source(self) -> tuple:
        """What is read from which file."""
        return self.filename, self.lat_column, self.lon_column, self.name_column, self.value_column


@dataclasses.dataclass
class CsvData:
    lon: np.ndarray                 # nan: a line without a position
    lat: np.ndarray
    values: typing.Optional[np.ndarray]
    names: typing.Optional[list]
    left_out: int                   # lines without a position


def _numbers(cells) -> np.ndarray:
    """The cells as numbers, nan where there is none. Also with a decimal comma."""
    try:
        return np.array([c or 'nan' for c in cells], dtype=float)
    except ValueError:
        out = np.full(len(cells), np.nan)
        for i, cell in enumerate(cells):
            try:
                out[i] = float(cell.replace(',', '.'))
            except ValueError:
                pass
        return out


def _angles(cells, axis) -> np.ndarray:
    """Latitudes or longitudes in degrees, also as 54 30.5 N, nan where there is none."""
    try:
        out = np.array([c or 'nan' for c in cells], dtype=float)
    except ValueError:
        out = np.full(len(cells), np.nan)
        for i, cell in enumerate(cells):
            try:
                out[i] = geodesy.parse_angle(cell, axis)
            except ValueError:
                pass
    with np.errstate(invalid='ignore'):
        out[~(np.abs(out) <= (90 if axis == 'lat' else 360))] = np.nan
    return out


def columns_of(filename) -> tuple:
    """(names of the columns, {'lat': number, ...} as far as they are known) from the beginning of a file. ValueError, OSError."""
    table = stations.read_csv(stations.read_text(filename, BEGINNING))
    return table.header, stations.default_columns(table)


def read_positions(filename, lat_column='', lon_column='', name_column='', value_column='') -> CsvData:
    """Reads the columns of a file. ValueError with the reason if this is not possible, OSError."""
    table = stations.read_csv(stations.read_text(filename))
    known = stations.default_columns(table)

    def column(name, what=None):
        number = known.get(what) if not name else table.header.index(name) if name in table.header else None
        if number is None and (name or what):
            raise ValueError(f'there is no column "{name}"' if name else
                             f'the column with the {"latitude" if what == "lat" else "longitude"} was not found, choose it '
                             'in the settings')
        return number

    def cells(number):
        return [row[number] for _line, row in table.rows]
    if not lat_column and not lon_column and 'position' in known and 'lat' not in known:
        pairs = []
        for cell in cells(known['position']):
            try:
                pairs.append(stations._split_position(cell))
            except ValueError:
                pairs.append(('', ''))
        lat, lon = _angles([p[0] for p in pairs], 'lat'), _angles([p[1] for p in pairs], 'lon')
    else:
        lat, lon = _angles(cells(column(lat_column, 'lat')), 'lat'), _angles(cells(column(lon_column, 'lon')), 'lon')
    missing = np.isnan(lat) | np.isnan(lon)
    if missing.all():
        raise ValueError('there are no positions in these columns')
    lat[missing] = lon[missing] = np.nan
    return CsvData(lon, lat, _numbers(cells(column(value_column))) if value_column else None,
                   cells(column(name_column)) if name_column else None, int(missing.sum()))


class CsvLayer(PathItems):
    """The items of a CSV layer."""

    def __init__(self, config: ConfigMapCsv, mapplot):
        super().__init__()
        self.config, self.map = config, mapplot
        self.data = None            # CsvData
        self.error = ''
        self.changed = False
        self.names = []             # TextItem
        self.z = 0
        self._requested = None
        for item in (self.line, self.colored, self.points):
            mapplot.plotwidget.addItem(item, ignoreBounds=True)

    @property
    def source(self) -> tuple:
        return self.config.source

    @property
    def value_name(self) -> str:
        return self.config.value_column

    def set_order(self, z):
        self.z = z
        self.set_path_order(z)
        for item in self.names:
            item.setZValue(z + 0.006)

    def apply_config(self):
        self.set_path_color()
        self.changed = True
        if self._requested != self.source:
            self.read()

    def read(self):
        """Reads the file in a thread, set_result() is called afterwards."""
        source = self._requested = self.source

        def work():
            try:
                result = read_positions(*source)
            except Exception as e:
                if not isinstance(e, (OSError, ValueError)):
                    logger.warning(f'{source[0]} not read', exc_info=True)
                result = e
            try:
                self.map.csv_read.emit(self, source, result)
            except RuntimeError:        # the map has been closed
                pass
        threading.Thread(target=work, daemon=True, name='map_csv').start()

    def set_result(self, result):
        failed = isinstance(result, Exception)
        self.data = None if failed else result
        self.error = '' if not failed else f'There is no file {self.config.filename}' \
            if isinstance(result, FileNotFoundError) else str(result)
        self.changed = True

    def redraw(self):
        self.changed = False
        if self.data is None or not self.config.visible:
            self.levels = None
            for item in (self.line, self.colored, self.points):
                item.setVisible(False)
        else:
            self.draw_path(self.map.projection, self.data.lon, self.data.lat, self.data.values)

    def draw_names(self, boxes=None):
        """Called for every new view, only names which do not cover each other or boxes are drawn. Returns all boxes."""
        x, y, _connect = self.projected
        shown = self.data is not None and self.data.names is not None and self.config.visible and len(x) == len(self.data.names)
        return draw_labels(self.map, self.names, x if shown else np.empty(0), y if shown else np.empty(0),
                           np.isfinite(x) if shown else np.empty(0, bool), self.data.names if shown else [], self.z + 0.006, boxes)

    def text_at(self, x, y) -> str:
        """Name and value of the point near a place of the map, '' without."""
        px, py, _connect = self.projected
        if self.data is None or not self.config.visible or not self.config.pointsize or len(px) != len(self.data.lat):
            return ''
        width, height = self.map.viewbox.viewPixelSize()
        distance = np.hypot((px - x) / width, (py - y) / height)
        distance[np.isnan(distance)] = np.inf
        i = int(np.argmin(distance)) if len(distance) else 0
        if not len(distance) or distance[i] > NEAR:
            return ''
        texts = [self.data.names[i]] if self.data.names is not None else []
        if self.data.values is not None and np.isfinite(self.data.values[i]):
            texts.append(f'{self.config.value_column} {self.data.values[i]:.5g}')
        return f'{self.config.name}: {", ".join(t for t in texts if t) or f"point {i + 1}"}'

    def remove(self):
        for item in (self.line, self.colored, self.points, *self.names):
            self.map.plotwidget.removeItem(item)
        self.names = []


class CsvDialog(QtWidgets.QDialog):
    """Columns and appearance of a CSV layer."""

    def __init__(self, config: ConfigMapCsv, parent=None, title='CSV file'):
        super().__init__(parent)
        self.setWindowTitle(title)
        self.config = config
        layout = QtWidgets.QFormLayout(self)
        self.message = QtWidgets.QLabel(wordWrap=True)
        self.message.setStyleSheet('color: red')
        header, known = [], {}
        try:
            header, known = columns_of(config.filename)
        except (OSError, ValueError) as e:
            self.message.setText(str(e))
        self.name = QtWidgets.QLineEdit(config.name)
        layout.addRow('Name', self.name)
        layout.addRow('File', QtWidgets.QLabel(config.filename, wordWrap=True))
        self.columns = {}
        both = 'position' in known and 'lat' not in known
        for key, label, field in (('lat_column', 'Latitude', 'lat'), ('lon_column', 'Longitude', 'lon'),
                                  ('name_column', 'Names (optional)', None), ('value_column', 'Color by value (optional)', None)):
            box = self.columns[key] = QtWidgets.QComboBox()
            number = known.get('position' if both else field) if field else None
            box.addItem('none' if field is None else f'automatic: {header[number]}' if number is not None else 'not found, choose', '')
            for column in dict.fromkeys(header + [getattr(config, key)]):
                if column:
                    box.addItem(column, column)
            box.setCurrentIndex(max(0, box.findData(getattr(config, key))))
            layout.addRow(label, box)
        self.color = pyqtgraph.ColorButton(color=qcolor(config.color))
        layout.addRow('Color', self.color)
        self.numbers = {}
        for key, label in (('pointsize', 'Size of the points'), ('linewidth', 'Width of the line')):
            self.numbers[key] = QtWidgets.QDoubleSpinBox(maximum=100, decimals=1, value=getattr(config, key))
            self.numbers[key].setSpecialValueText('none')
            layout.addRow(label, self.numbers[key])
        self.colormap = QtWidgets.QComboBox()
        self.colormap.addItems(raster.COLORMAPS + [c for c in [config.colormap] if c not in raster.COLORMAPS])
        self.colormap.setCurrentText(config.colormap)
        layout.addRow('Color map', self.colormap)
        self.level_auto = QtWidgets.QCheckBox('fit to the values', checked=config.level_auto)
        self.levels = [QtWidgets.QDoubleSpinBox(minimum=-1e9, maximum=1e9, decimals=3, value=v)
                       for v in (config.level_min, config.level_max)]
        row = QtWidgets.QHBoxLayout()
        for widget in (self.level_auto, *self.levels):
            row.addWidget(widget)
        layout.addRow('Color range', row)
        self.level_auto.toggled.connect(self._enable)
        self.columns['value_column'].currentIndexChanged.connect(self._enable)
        layout.addRow(self.message)
        buttons = QtWidgets.QDialogButtonBox(QtWidgets.QDialogButtonBox.StandardButton.Ok |
                                             QtWidgets.QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addRow(buttons)
        self._known = known
        self._enable()

    def _enable(self, *_args):
        colored = bool(self.columns['value_column'].currentData())
        self.colormap.setEnabled(colored)
        self.level_auto.setEnabled(colored)
        for spin in self.levels:
            spin.setEnabled(colored and not self.level_auto.isChecked())

    def accept(self):
        columns = {key: box.currentData() for key, box in self.columns.items()}
        both = 'position' in self._known and not (columns['lat_column'] or columns['lon_column'])
        for key, field in (('lat_column', 'lat'), ('lon_column', 'lon')):
            if not columns[key] and field not in self._known and not both:
                self.message.setText(f'Choose the column with the {"latitude" if field == "lat" else "longitude"}')
                return
        if not any(spin.value() for spin in self.numbers.values()):
            self.message.setText('Without points and line nothing would be seen')
            return
        config = self.config
        for key, column in columns.items():
            setattr(config, key, column)
        config.name = self.name.text().strip() or 'CSV'
        config.color = pydColor(self.color.color().name())
        for key, spin in self.numbers.items():
            setattr(config, key, spin.value())
        config.colormap, config.level_auto = self.colormap.currentText(), self.level_auto.isChecked()
        config.level_min, config.level_max = sorted(spin.value() for spin in self.levels)
        super().accept()
