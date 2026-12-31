"""
Stations on the map (redvypr.stations): showing, creating, moving and listing them, and their libraries.
"""
import csv
import logging
import os
import time

import numpy as np
import pydantic
import pyqtgraph
from pydantic_extra_types import Color as pydColor
from PyQt6 import QtCore, QtGui, QtWidgets

from redvypr import events, geodesy
from redvypr import items as redvypr_items
from redvypr import metadata_sources, stations
from redvypr.devices.plot import map_tools as tools
from redvypr.stations import same_path

logger = logging.getLogger('redvypr.device.map_stations')
logger.setLevel(logging.INFO)

Z_STATIONS = 65         # above the tracks, below the ships
COLORS = ('#1a7f37', '#8250df', '#bc4c00', '#0969da', '#6e7781', '#a40e26')
FAR = 2000.0            # distance of a ship from a station [m] which is asked for
OLD = 60.0              # age of a position [s] which is asked for
MOST_NAMES = 300        # names drawn at the same time
NO_LIBRARY = 'no library, only in the configuration'


def draw_labels(mapplot, labels, x, y, shown, texts, z, boxes=None) -> np.ndarray:
    """
    Texts at points of the map, only the ones in the view which do not cover each other or boxes. labels: list of
    the TextItem, they are used again. Returns the boxes with the new ones: (left, right, top, bottom) in pixels.
    """
    needed, boxes = [], np.empty((0, 4)) if boxes is None else boxes
    if shown.any():
        (x0, x1), (y0, y1) = mapplot.plotwidget.viewRange()
        width, height = mapplot.viewbox.viewPixelSize()
        metrics = QtGui.QFontMetricsF(mapplot.font())
        for i in np.nonzero(shown & (x > x0) & (x < x1) & (y > y0) & (y < y1))[0]:
            left, top = (x[i] - x0) / width, (y1 - y[i]) / height
            right, bottom = left + metrics.horizontalAdvance(texts[i]) + 12, top + metrics.height()
            if ((boxes[:, 0] < right) & (boxes[:, 1] > left) & (boxes[:, 2] < bottom) & (boxes[:, 3] > top)).any():
                continue
            boxes = np.vstack([boxes, (left, right, top, bottom)])
            needed.append(i)
            if len(needed) == MOST_NAMES:
                break
    while len(labels) < len(needed):
        item = pyqtgraph.TextItem(color='#202020', anchor=(-0.05, 0.1))
        item.setZValue(z)
        mapplot.plotwidget.addItem(item, ignoreBounds=True)
        labels.append(item)
    for item, i in zip(labels, needed):
        item.setText(texts[i])
        item.setPos(x[i], y[i])
        item.setVisible(True)
    for item in labels[len(needed):]:
        item.setVisible(False)
    return boxes


class StationDialog(QtWidgets.QDialog):
    """The fields of a station. The result is in 'station' and 'library'."""

    def __init__(self, tool, station=None, position=None, depth=None, parent=None):
        super().__init__(parent)
        self.tool, self.old = tool, station
        self.station = None
        self.setWindowTitle(f'Station {station.id}' if station is not None else 'New station')
        layout = QtWidgets.QFormLayout(self)
        style = tool.map.config.position_format
        lat, lon = station.position if station is not None else position or (None, None)
        self.lat = QtWidgets.QLineEdit('' if lat is None else geodesy.format_angle(lat, 'NS', style))
        self.lon = QtWidgets.QLineEdit('' if lon is None else geodesy.format_angle(lon, 'EW', style))
        self._given = {}        # text -> value: a position which was not edited is not rounded
        for edit, value in ((self.lat, lat), (self.lon, lon)):
            edit.setPlaceholderText('54.5083 or 54 30.5 N')
            if value is not None:
                self._given[edit] = edit.text(), value
        self.id = QtWidgets.QLineEdit(station.id if station is not None else tool.next_name())
        self.id.setEnabled(station is None)
        self.id.setToolTip('Unique name, also over several libraries')
        if station is None:
            self.id.selectAll()
        depth = station.depth if station is not None else depth
        self.depth = QtWidgets.QLineEdit('' if depth is None else f'{depth:.6g}')
        self.type = QtWidgets.QComboBox(editable=True)
        self.type.addItems([''] + sorted(set(stations.STATION_TYPES) | {s.station_type for s in tool.stations if s.station_type}))
        self.type.setCurrentText((station.station_type if station is not None else tool.last.get('station_type')) or '')
        self.group = QtWidgets.QComboBox(editable=True)
        self.group.addItems([''] + sorted({s.group for s in tool.stations if s.group}))
        self.group.setCurrentText((station.group if station is not None else tool.last.get('group')) or '')
        self.sequence = QtWidgets.QLineEdit('' if station is None or station.sequence is None else str(station.sequence))
        self.title = QtWidgets.QLineEdit((station.name if station is not None else '') or '')
        self.comment = QtWidgets.QLineEdit((station.comment if station is not None else '') or '')
        self.library_box = QtWidgets.QComboBox()
        current = tool.library_of(station) if station is not None else tool.active_library()
        for path in tool.possible_libraries():
            self.library_box.addItem(tool.label(path), path)
            if same_path(path, current):
                self.library_box.setCurrentIndex(self.library_box.count() - 1)
        if not self.library_box.count():
            self.library_box.addItem(NO_LIBRARY, None)
        for label, widget in (('Name', self.id), ('Latitude', self.lat), ('Longitude', self.lon),
                              ('Depth [m]', self.depth), ('Type', self.type), ('Group', self.group),
                              ('Order in the group', self.sequence), ('Long name', self.title),
                              ('Comment', self.comment), ('Library', self.library_box)):
            layout.addRow(label, widget)
        self.message = QtWidgets.QLabel(wordWrap=True)
        self.message.setStyleSheet('color: red')
        layout.addRow(self.message)
        buttons = QtWidgets.QDialogButtonBox(QtWidgets.QDialogButtonBox.StandardButton.Ok |
                                             QtWidgets.QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addRow(buttons)

    def _angle(self, edit, axis):
        text, value = self._given.get(edit, (None, None))
        return value if edit.text() == text else geodesy.parse_angle(edit.text(), axis)

    @property
    def library(self):
        return self.library_box.currentData()

    def accept(self):
        name = self.id.text().strip()
        try:
            if self.old is None and any(s.id == name for s in self.tool.stations):
                raise ValueError(f'There is a station {name} already')
            fields = {'lat': self._angle(self.lat, 'lat'), 'lon': self._angle(self.lon, 'lon'),
                      'depth': float(self.depth.text().replace(',', '.')) if self.depth.text().strip() else None,
                      'station_type': self.type.currentText().strip() or None,
                      'group': self.group.currentText().strip() or None,
                      'sequence': int(self.sequence.text()) if self.sequence.text().strip() else None,
                      'name': self.title.text().strip() or None, 'comment': self.comment.text().strip() or None}
            kept = self.old.model_dump(exclude={'itemtype', 'id'}) if self.old is not None else {}
            self.station = stations.new_station(name, **{**kept, **fields})
        except pydantic.ValidationError as e:
            self.message.setText('; '.join(f"{error['loc'][-1] if error['loc'] else ''}: {error['msg']}" for error in e.errors()))
            return
        except (ValueError, redvypr_items.ItemError) as e:
            self.message.setText(str(e))
            return
        super().accept()


class ImportDialog(QtWidgets.QDialog):
    """Columns of a CSV file and a preview of what the import changes."""
    FIELDS = {'id': 'Name', 'lat': 'Latitude', 'lon': 'Longitude', 'position': 'Latitude and longitude in one column',
              'depth': 'Depth [m]', 'station_type': 'Type', 'group': 'Group', 'sequence': 'Order in the group',
              'name': 'Long name', 'comment': 'Comment'}
    COLORS = {'new': '#1a7f37', 'changed': '#bc4c00', 'same': '#6e7781', 'error': '#cf222e'}
    PREVIEW = ('', 'Line', 'Name', 'Latitude', 'Longitude', 'Depth [m]', 'Type', 'Group', '')
    MOST_ROWS = 1000        # in the preview

    def __init__(self, tool, path, parent=None):
        super().__init__(parent)
        self.tool, self.path = tool, path
        self.text = stations.read_text(path)
        self.table = stations.read_csv(self.text)       # ValueError without data
        self.result = []                # (state, station, CsvStation)
        self.setWindowTitle(f'Import {os.path.basename(path)}')
        self.resize(1000, 700)
        layout = QtWidgets.QVBoxLayout(self)
        row = QtWidgets.QHBoxLayout()
        self.delimiter = QtWidgets.QComboBox()
        for delimiter, name in stations.DELIMITERS.items():
            self.delimiter.addItem(name, delimiter)
        self.delimiter.setCurrentIndex(self.delimiter.findData(self.table.delimiter))
        self.header = QtWidgets.QCheckBox('The first line contains the names of the columns', checked=self.table.has_header)
        row.addWidget(QtWidgets.QLabel('Separator'))
        row.addWidget(self.delimiter)
        row.addWidget(self.header)
        row.addStretch(1)
        layout.addLayout(row)
        grid = QtWidgets.QGridLayout()
        self.columns = {}
        for i, (field, label) in enumerate(self.FIELDS.items()):
            self.columns[field] = QtWidgets.QComboBox()
            grid.addWidget(QtWidgets.QLabel(label), i // 2, i % 2 * 2)
            grid.addWidget(self.columns[field], i // 2, i % 2 * 2 + 1)
        layout.addLayout(grid)
        form = QtWidgets.QFormLayout()
        self.prefix = QtWidgets.QLineEdit(placeholderText='e.g. EMB300_')
        self.prefix.setToolTip('Is put before each name, to make them unique')
        self.type = QtWidgets.QComboBox(editable=True)
        self.type.addItems(['', *stations.STATION_TYPES])
        self.group = QtWidgets.QLineEdit()
        self.library_box = QtWidgets.QComboBox()
        for library in tool.possible_libraries():
            self.library_box.addItem(tool.label(library), library)
        self.new_library = os.path.splitext(os.path.abspath(path))[0] + '.yaml'
        if not os.path.exists(self.new_library):
            self.library_box.addItem(f'New library {self.new_library}', self.new_library)
        if not self.library_box.count():
            self.library_box.addItem(NO_LIBRARY, None)
        self.library_box.setCurrentIndex(max(self.library_box.findData(tool.active_library()), 0))
        for label, widget in (('Text before the names', self.prefix), ('Type, if not in the file', self.type),
                              ('Group, if not in the file', self.group), ('Library of new stations', self.library_box)):
            form.addRow(label, widget)
        self.extra = QtWidgets.QCheckBox('Keep the other columns as further fields', checked=True)
        self.change = QtWidgets.QCheckBox('Change stations which exist already', checked=True)
        form.addRow(self.extra)
        form.addRow(self.change)
        layout.addLayout(form)
        self.preview = QtWidgets.QTableWidget(0, len(self.PREVIEW))
        self.preview.setHorizontalHeaderLabels(self.PREVIEW)
        self.preview.setEditTriggers(QtWidgets.QAbstractItemView.EditTrigger.NoEditTriggers)
        self.preview.verticalHeader().hide()
        self.preview.horizontalHeader().setStretchLastSection(True)
        layout.addWidget(self.preview, 1)
        self.summary = QtWidgets.QLabel(wordWrap=True)
        layout.addWidget(self.summary)
        self.buttons = QtWidgets.QDialogButtonBox(QtWidgets.QDialogButtonBox.StandardButton.Ok |
                                                  QtWidgets.QDialogButtonBox.StandardButton.Cancel)
        self.ok = self.buttons.button(QtWidgets.QDialogButtonBox.StandardButton.Ok)
        self.ok.setText('Import')
        self.buttons.accepted.connect(self.accept)
        self.buttons.rejected.connect(self.reject)
        layout.addWidget(self.buttons)
        self.fill_columns()
        self.delimiter.currentIndexChanged.connect(self.read_again)
        self.header.toggled.connect(self.read_again)
        self.extra.toggled.connect(self.update_preview)
        self.change.toggled.connect(self.update_summary)
        self.prefix.textChanged.connect(self.update_preview)
        self.group.textChanged.connect(self.update_preview)
        self.type.currentTextChanged.connect(self.update_preview)
        for box in self.columns.values():
            box.currentIndexChanged.connect(self.update_preview)
        self.update_preview()

    @property
    def library(self):
        return self.library_box.currentData()

    def read_again(self, *_args):
        self.table = stations.read_csv(self.text, self.delimiter.currentData(), self.header.isChecked())
        self.fill_columns()
        self.update_preview()

    def fill_columns(self):
        chosen = stations.default_columns(self.table)
        for field, box in self.columns.items():
            box.blockSignals(True)
            box.clear()
            box.addItem('', None)
            for i, name in enumerate(self.table.header):
                box.addItem(name, i)
            box.setCurrentIndex(chosen[field] + 1 if field in chosen else 0)
            box.blockSignals(False)

    def update_preview(self, *_args):
        columns = {field: box.currentData() for field, box in self.columns.items() if box.currentData() is not None}
        defaults = {'station_type': self.type.currentText().strip(), 'group': self.group.text().strip()}
        found = stations.from_table(self.table, columns, defaults, self.prefix.text().strip(), self.extra.isChecked())
        known = {s.id: s for s in self.tool.stations}
        style = self.tool.map.config.position_format
        self.result = []
        self.preview.setRowCount(min(len(found), self.MOST_ROWS))
        for i, read in enumerate(found):
            state, station, note = 'error', None, read.error
            if read.station is not None:
                state, station = stations.compare(known.get(read.name), read.station)
                if state == 'changed':
                    distance, _course = geodesy.distance_course(*known[read.name].position, *station.position)
                    note = f'moved by {geodesy.format_distance(distance)}' if distance > 0.05 else 'other fields'
            self.result.append((state, station, read))
            if i >= self.MOST_ROWS:
                continue
            texts = [state, str(read.line), read.name]
            texts += [''] * 5 if station is None else [
                geodesy.format_angle(station.lat, 'NS', style), geodesy.format_angle(station.lon, 'EW', style),
                '' if station.depth is None else f'{station.depth:g}', station.station_type or '', station.group or '']
            for j, text in enumerate(texts + [note]):
                cell = QtWidgets.QTableWidgetItem(text)
                if j == 0:
                    cell.setForeground(QtGui.QColor(self.COLORS[state]))
                self.preview.setItem(i, j, cell)
        self.preview.resizeColumnsToContents()
        self.update_summary()

    def stations(self) -> list:
        """The stations to be written."""
        wanted = ('new', 'changed') if self.change.isChecked() else ('new',)
        return [station for state, station, _read in self.result if state in wanted]

    def update_summary(self, *_args):
        n = {state: sum(s == state for s, _station, _read in self.result) for state in self.COLORS}
        changed = f"{n['changed']} changed" + ('' if self.change.isChecked() or not n['changed'] else ' (left out)')
        text = f"{n['new']} new, {changed}, {n['same']} unchanged"
        if n['error']:
            text += f", <span style='color: {self.COLORS['error']}'>{n['error']} lines without a station (left out)</span>"
        if len(self.result) > self.MOST_ROWS:
            text += f'. The table shows the first {self.MOST_ROWS} lines'
        self.summary.setText(text)
        self.ok.setEnabled(bool(self.stations()))


class _Cell(QtWidgets.QTableWidgetItem):
    """Sorted by its value, not by its text. Empty ones are the last."""

    def __init__(self, text='', value=None):
        super().__init__(text)
        self.value = value

    def __lt__(self, other):
        a, b = self.value, other.value
        if a is None or b is None:
            return a is not None
        try:
            return a < b
        except TypeError:
            return str(a) < str(b)


class StationList(QtWidgets.QWidget):
    """All stations with distance, course and time of travel from a ship or the cursor."""
    COLUMNS = ('Name', 'Type', 'Group', 'Order', 'Latitude', 'Longitude', 'Depth [m]', 'Distance', 'Course', 'Travel',
               'State', 'Events', 'Last event', 'Library')
    DISTANCE = 7

    def __init__(self, tool):
        super().__init__()
        self.tool = tool
        self.setWindowTitle('Stations')
        self.resize(1000, 500)
        self.filter = QtWidgets.QLineEdit(placeholderText='Filter (name, type, group, state, library)', clearButtonEnabled=True)
        self.filter.textChanged.connect(self.apply_filter)
        self.reference = QtWidgets.QComboBox()
        self.reference.setToolTip('Distance, course and time of travel are the ones from here')
        self.reference.currentIndexChanged.connect(self.update_distances)
        top = QtWidgets.QHBoxLayout()
        top.addWidget(self.filter, 1)
        top.addWidget(QtWidgets.QLabel('From'))
        top.addWidget(self.reference)
        self.table = QtWidgets.QTableWidget(0, len(self.COLUMNS))
        self.table.setHorizontalHeaderLabels(self.COLUMNS)
        self.table.setSelectionBehavior(QtWidgets.QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setEditTriggers(QtWidgets.QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.verticalHeader().hide()
        self.table.setSortingEnabled(True)
        self.table.sortByColumn(0, QtCore.Qt.SortOrder.AscendingOrder)
        self.table.doubleClicked.connect(lambda _i: self.show_selected())
        self.table.itemSelectionChanged.connect(self._selection_changed)
        self.buttons = {}
        row = QtWidgets.QHBoxLayout()
        for name, function in (('New ...', lambda: tool.new_dialog()), ('Show on the map', self.show_selected),
                               ('Edit ...', lambda: tool.edit_dialog(self.selected()[0])),
                               ('Remove', lambda: tool.remove_dialog(self.selected())),
                               ('Export CSV ...', lambda: tool.export_dialog(self.shown()))):
            self.buttons[name] = QtWidgets.QPushButton(name)
            self.buttons[name].clicked.connect(lambda _c=False, f=function: f())
            row.addWidget(self.buttons[name])
        row.addStretch(1)
        layout = QtWidgets.QVBoxLayout(self)
        layout.addLayout(top)
        layout.addWidget(self.table)
        layout.addLayout(row)
        self.refresh()

    def selected(self) -> list:
        """The names of the selected stations."""
        return [self.table.item(i.row(), 0).text() for i in self.table.selectionModel().selectedRows()]

    def shown(self) -> list:
        """The names of the selected stations, without a selection the ones which pass the filter."""
        return self.selected() or [self.table.item(i, 0).text() for i in range(self.table.rowCount())
                                   if not self.table.isRowHidden(i)]

    def _selection_changed(self):
        n = len(self.selected())
        self.buttons['Edit ...'].setEnabled(n == 1)
        self.buttons['Show on the map'].setEnabled(n > 0)
        self.buttons['Remove'].setEnabled(n > 0)

    def show_selected(self):
        self.tool.show_stations(self.selected())

    def refresh(self):
        selected = set(self.selected())
        style = self.tool.map.config.position_format
        table = self.table
        table.setSortingEnabled(False)
        table.setRowCount(len(self.tool.stations))
        for i, s in enumerate(self.tool.stations):
            cells = [_Cell(s.id, s.id.lower()), _Cell(s.station_type or '', s.station_type), _Cell(s.group or '', s.group),
                     _Cell('' if s.sequence is None else str(s.sequence), s.sequence),
                     _Cell(geodesy.format_angle(s.lat, 'NS', style), s.lat),
                     _Cell(geodesy.format_angle(s.lon, 'EW', style), s.lon),
                     _Cell('' if s.depth is None else f'{s.depth:g}', s.depth), _Cell(), _Cell(), _Cell()]
            found = self.tool.events_of(s.id)
            last = max((e.tend or e.tstart for e in found if e.tstart or e.tend), default=None)
            cells += [_Cell(self.tool.state(s.id), self.tool.state(s.id)), _Cell(str(len(found)) if found else '', len(found)),
                      _Cell(f'{last:%Y-%m-%d %H:%M}' if last else '', last.timestamp() if last else None)]
            library = self.tool.library_of(s)
            cells.append(_Cell(self.tool.label(library) if library else '', library))
            for j, cell in enumerate(cells):
                table.setItem(i, j, cell)
        self.reference.blockSignals(True)
        current = self.reference.currentText()
        self.reference.clear()
        self.reference.addItems([name for name, _f in self.tool.map.snap_targets()])
        self.reference.setCurrentIndex(max(self.reference.findText(current), 0))
        self.reference.blockSignals(False)
        self.update_distances()
        table.resizeColumnsToContents()
        table.clearSelection()
        mode = QtCore.QItemSelectionModel.SelectionFlag.Select | QtCore.QItemSelectionModel.SelectionFlag.Rows
        for i in range(table.rowCount()):
            if table.item(i, 0).text() in selected:
                table.selectionModel().select(table.model().index(i, 0), mode)
        self.apply_filter()
        self._selection_changed()

    def update_distances(self, *_args):
        here = next((f() for name, f in self.tool.map.snap_targets() if name == self.reference.currentText()), None)
        table, speed = self.table, self.tool.map.config.measure_speed
        table.setSortingEnabled(False)
        known = {s.id: s for s in self.tool.stations}
        for i in range(table.rowCount()):
            station = known.get(table.item(i, 0).text())
            texts, values = [''] * 3, [None] * 3
            if here is not None and station is not None:
                distance, course = geodesy.distance_course(*here, *station.position)
                travel = distance / (speed * geodesy.KNOT) if speed > 0 else None
                values = [distance, course, travel]
                texts = [geodesy.format_distance(distance), geodesy.format_course(course),
                         '' if travel is None else geodesy.format_duration(travel)]
            for j in range(3):
                cell = table.item(i, self.DISTANCE + j)
                cell.value = values[j]
                cell.setText(texts[j])
        table.setSortingEnabled(True)
        self.apply_filter()

    def apply_filter(self, *_args):
        needle = self.filter.text().strip().lower()
        for i in range(self.table.rowCount()):
            texts = [self.table.item(i, j).text().lower() for j in (0, 1, 2, self.COLUMNS.index('State'), len(self.COLUMNS) - 1)]
            self.table.setRowHidden(i, bool(needle) and not any(needle in t for t in texts))


class StationTool(QtCore.QObject):
    """The stations of one map."""

    def __init__(self, mapplot):
        super().__init__(mapplot)
        self.map = mapplot
        self.redvypr = mapplot.redvypr
        self.stations = []
        self.last = {}                  # type and group of the last new station
        self._libraries_of = {}         # name -> library
        self._events = {}               # name -> events at the station
        self._x = self._y = np.empty(0)
        self._shown = np.empty(0, dtype=bool)
        self._state = None
        self._dirty = True
        self._distances_updated = self._status_updated = 0.0
        self._unsaved = None
        self.names = []                 # TextItem
        self.label_boxes = None         # where names are, see draw_labels()
        self.changed = None             # function called after drawing
        self.list_window = None
        self.points = pyqtgraph.ScatterPlotItem(pxMode=True)
        self.points.setZValue(Z_STATIONS)
        mapplot.plotwidget.addItem(self.points, ignoreBounds=True)
        self.status = QtWidgets.QLabel()        # the active library
        self.status.setToolTip('Library into which new stations are saved')
        # Moving a station
        self.moving = None              # name
        self.target = pyqtgraph.TargetItem(size=20, movable=True, pen=pyqtgraph.mkPen('#c2185b', width=2))
        self.target.setZValue(tools.Z_TOOLS + 1)
        self.target.setVisible(False)
        self.target.sigPositionChanged.connect(self._target_moved)
        mapplot.plotwidget.addItem(self.target, ignoreBounds=True)
        self.move_bar = QtWidgets.QWidget()
        row = QtWidgets.QHBoxLayout(self.move_bar)
        row.setContentsMargins(4, 0, 4, 0)
        self.move_text = QtWidgets.QLabel()
        row.addWidget(self.move_text, 1)
        self.move_buttons = {}
        for name, function in (('Save position', self.finish_move), ('Cancel', self.cancel_move)):
            self.move_buttons[name] = QtWidgets.QPushButton(name)
            self.move_buttons[name].clicked.connect(lambda _c=False, f=function: f())
            row.addWidget(self.move_buttons[name])
        self.move_bar.hide()
        if self.redvypr is not None:
            self.redvypr.metadata_changed_signal.connect(self._metadata_changed)

    def stop(self):
        if self.redvypr is not None:
            try:
                self.redvypr.metadata_changed_signal.disconnect(self._metadata_changed)
            except (TypeError, RuntimeError):       # not connected any more
                pass
        if self.list_window is not None:
            self.list_window.close()

    def _metadata_changed(self):
        self._dirty = True

    # --- stations ---
    def update(self) -> bool:
        """Reads the stations if the metadata have changed. True if they are different."""
        if self.list_window is not None and self.list_window.isVisible() and time.monotonic() - self._distances_updated > 2:
            self._distances_updated = time.monotonic()
            self.list_window.update_distances()
        if self.redvypr is None:
            return False
        if not self._dirty:
            if time.monotonic() - self._status_updated > 2:
                self._status_updated = time.monotonic()
                unsaved = self.redvypr.library_unsaved()
                if unsaved != self._unsaved:        # e.g. saved in the Metadata window
                    self._unsaved = unsaved
                    self.update_status()
            return False
        self._dirty = False
        return self.refresh()

    def refresh(self) -> bool:
        if self.redvypr is None:
            return False
        found = stations.of_redvypr(self.redvypr)
        of = {s.id: self.redvypr.library_of(s.address) for s in found}
        if None in of.values() and self.redvypr.metadata_libraries:
            # new ones without a chosen library: where they will be saved
            assigned = self.redvypr.entry_libraries()
            of = {s.id: of[s.id] or assigned.get(s.address) for s in found}
        at_stations = events.by_station(events.of_redvypr(self.redvypr))
        state = [s.model_dump() for s in found], of, list(self.redvypr.metadata_libraries), \
            {name: [e.model_dump() for e in at_stations[name]] for name in at_stations}
        self.update_status()
        if state == self._state:
            return False
        self._state = state
        self.stations, self._libraries_of, self._events = found, of, at_stations
        if self.moving is not None and self.get(self.moving) is None:
            self.cancel_move()
        self.redraw()
        if self.list_window is not None:
            self.list_window.refresh()
        return True

    def get(self, name):
        return next((s for s in self.stations if s.id == name), None)

    def follow(self, name):
        """A function returning the position of the station of this name, for the measurement."""
        def position():
            station = self.get(name)
            return None if station is None else station.position
        return position

    def library_of(self, station):
        return self._libraries_of.get(station.id)

    def next_name(self) -> str:
        """The name after the last new one: TF12 -> TF13, else Station 1, ..."""
        names = {s.id for s in self.stations}
        last = self.last.get('id', 'Station 0')
        digits = len(last) - len(last.rstrip('0123456789'))
        base, number = (last[:-digits], last[-digits:]) if digits else (last + ' ', '1')
        n = int(number)
        while True:
            n += 1
            name = f'{base}{n:0{len(number)}d}'
            if name not in names:
                return name

    def add(self, station, library=None):
        """Writes a new or changed station."""
        known = self.get(station.id)
        self.redvypr.add_items([station], library=library if known is None else None)
        if known is not None and library is not None and not same_path(library, self.library_of(known)):
            self.redvypr.set_entries_library([station.address], library)
        self.refresh()
        self.map.measure.refresh()

    def import_stations(self, found, library=None) -> int:
        """Writes many stations. library: for the new ones, it is created if it is not loaded. Number of changes."""
        if library is not None and library not in self.redvypr.metadata_libraries:
            library = self.create_library(library)
        elif library is not None and any(same_path(library, p) for p in self.libraries()):
            self.set_active(library)
        changed = self.redvypr.add_items(found, library=library)
        self.refresh()
        self.map.measure.refresh()
        return len(changed)

    def export_csv(self, names, path):
        """Writes the stations of these names into a CSV file."""
        with open(path, 'w', encoding='utf-8', newline='') as f:
            f.write(stations.to_csv([s for s in self.stations if s.id in set(names)]))

    def remove(self, names):
        for name in names:
            self.redvypr.remove_item(redvypr_items.make_ref(stations.Station.ITEMTYPE, name))
        self.refresh()

    def depth_at(self, lat, lon):
        """The water depth of the uppermost raster layer with a depth here, None without."""
        x, y = (float(v[0]) for v in self.map.projection.forward(lon, lat))
        for layer in reversed(self.map.layers):
            value = layer.value_at(x, y) if np.isfinite(x) else None
            if value is None:
                continue
            if value < 0:
                return round(-value, 1)
            if 'depth' in f'{layer.config.variable} {layer.config.name}'.lower():
                return round(value, 1)
        return None

    # --- events at the stations (redvypr.events) ---
    def events_of(self, name) -> list:
        return self._events.get(name, [])

    def state(self, name) -> str:
        return events.station_state(self.events_of(name))

    def start_event(self, name, ship=None):
        """Starts an event at a station. ship: an entry of the ships() of the map. Asks if it is far away."""
        station = self.get(name)
        ship_name, position, age = ship or (None, None, None)
        distance = geodesy.distance_course(*station.position, *position)[0] if position is not None else None
        doubts = []
        if distance is not None and distance > FAR:
            doubts.append(f'{ship_name} is {geodesy.format_distance(distance)} away from {name}.')
        if age is not None and age > OLD:
            doubts.append(f'The position of {ship_name} is {geodesy.format_duration(age)} old.')
        if doubts and QtWidgets.QMessageBox.question(self.map, 'Start event', ' '.join(doubts) + ' Start the event?') != \
                QtWidgets.QMessageBox.StandardButton.Yes:
            return None
        event = events.start_at_station(self.redvypr, station, position, ship_name)
        self.refresh()
        where = '' if distance is None else f', {geodesy.format_distance(distance)} from the station'
        self.map.show_message(f'Event {event.name} started{where}')
        return event

    def finish_event(self, event):
        """Ends an event, with the position of the ship it was started with if this is up to date."""
        ships = {name: position for name, position, age in self.map.ships() if age <= OLD}
        event = events.finish(self.redvypr, event, ships.get(event.platform))
        self.refresh()
        self.map.show_message(f'Event {event.name} ended')
        return event

    # --- libraries ---
    def libraries(self) -> list:
        return stations.libraries(self.redvypr) if self.redvypr is not None else []

    def possible_libraries(self) -> list:
        """The libraries a station can be saved into, the ones with stations first."""
        first = self.libraries()
        return first + [p for p in self.redvypr.metadata_libraries
                        if p not in first and metadata_sources.library_itemtypes(p) is None]

    def active_library(self):
        """The library for new stations: the chosen one, else the first one with stations."""
        found = self.libraries()
        return next((p for p in found if same_path(p, self.map.config.station_library)), found[0] if found else None)

    def set_active(self, path):
        self.map.config.station_library = path
        self.update_status()

    def label(self, path) -> str:
        return self.redvypr.library_label(path)

    def style(self, path, create=False):
        """The appearance of the stations of a library; create: it becomes part of the configuration."""
        found = next((c for c in self.map.config.station_libraries if same_path(c.path, path)), None)
        if found is None:
            from redvypr.devices.plot.map_plot import ConfigMapStationLibrary
            known = [None] + self.libraries()
            number = next((i for i, p in enumerate(known) if same_path(p, path)), 0)
            # the first library has the first color, stations in no library the last one
            found = ConfigMapStationLibrary(path=path or '', color=pydColor(COLORS[(number - 1) % len(COLORS)]))
            if create:
                self.map.config.station_libraries.append(found)
        return found

    def set_library_visible(self, path, visible):
        self.style(path, create=True).visible = bool(visible)
        self.redraw()

    def set_library_color(self, path, color):
        self.style(path, create=True).color = pydColor(color)
        self.redraw()

    def create_library(self, path, name=None):
        path = stations.create_library(self.redvypr, path, name=name)
        self.set_active(path)
        self.refresh()
        return path

    def load_library(self, path) -> list:
        """
        Loads a library and makes it the active one if it is made for stations. Returns the stations
        which are known already at another position (stations.conflicts()).
        """
        storage = metadata_sources.read_library_storage(path)
        found = stations.conflicts(self.stations, stations.in_storage(storage))
        self.redvypr.load_metadata_library(path)
        if any(same_path(p, path) for p in self.libraries()):
            self.set_active(path)
        self.refresh()
        return found

    def update_status(self):
        """The active library and the number of changes which are not saved."""
        active = self.active_library()
        if active is None:
            self.status.setText('')
            return
        unsaved = len(self.redvypr.library_unsaved_of(active))
        self.status.setText(f'Stations: {self.label(active)}' + (f' ({unsaved} not saved)' if unsaved else ''))

    def save_library(self, path):
        try:
            self.redvypr.save_metadata_library(path)
        except Exception as e:
            logger.warning(f'{path} not saved', exc_info=True)
            QtWidgets.QMessageBox.critical(self.map, 'Station library', f'{path} is not saved: {e}')
            return False
        self.map.show_message(f'{path} saved')
        self.update_status()
        return True

    # --- drawing ---
    def redraw(self):
        config = self.map.config
        found = self.stations
        self._x, self._y = self.map.projection.forward([s.lon for s in found], [s.lat for s in found]) \
            if found else (np.empty(0), np.empty(0))
        styles = {}
        for s in found:
            path = self.library_of(s)
            if path not in styles:
                styles[path] = self.style(path)
        self._shown = np.array([config.show_stations and styles[self.library_of(s)].visible for s in found], dtype=bool) \
            & np.isfinite(self._x)
        brushes = [pyqtgraph.mkBrush(QtGui.QColor(*styles[self.library_of(s)].color.as_rgb_tuple(alpha=False)))
                   for s, shown in zip(found, self._shown) if shown]
        pens, sizes = [], []
        for i, k in enumerate(np.nonzero(self._shown)[0]):
            state = self.state(found[k].id) if config.show_station_state else 'open'
            color = brushes[i].color()
            if state == 'done':         # hollow
                pens.append(pyqtgraph.mkPen(color, width=2))
                brushes[i] = pyqtgraph.mkBrush(255, 255, 255, 160)
            else:
                pens.append(pyqtgraph.mkPen('#ff8c00', width=3) if state == 'running' else pyqtgraph.mkPen('w'))
            sizes.append(config.station_size * (1.5 if state == 'running' else 1.0))
        self.points.setData(self._x[self._shown], self._y[self._shown], size=sizes, symbol='t1', brush=brushes, pen=pens)
        self.draw_names()
        self._show_target()
        if self.changed is not None:
            self.changed()

    def draw_names(self):
        """The names of the stations in the view which do not cover each other."""
        shown = self._shown if self.map.config.show_station_names else np.zeros(len(self.stations), dtype=bool)
        self.label_boxes = draw_labels(self.map, self.names, self._x, self._y, shown, [s.id for s in self.stations],
                                       Z_STATIONS + 1)

    def names_shown(self) -> set:
        """The names of the stations with a symbol on the map."""
        return {s.id for s, shown in zip(self.stations, self._shown) if shown}

    def nearest(self, x, y) -> tuple:
        """(station, distance in pixels) of the station shown nearby, (None, None) without."""
        if not self._shown.any():
            return None, None
        width, height = self.map.viewbox.viewPixelSize()
        distance = np.where(self._shown, np.hypot((self._x - x) / width, (self._y - y) / height), np.inf)
        i = int(np.argmin(distance))
        return (self.stations[i], float(distance[i])) if distance[i] <= tools.SNAP_DISTANCE else (None, None)

    def text_at(self, x, y) -> str:
        station, _distance = self.nearest(x, y)
        if station is None:
            return ''
        more = [station.name, station.station_type, station.group, None if station.depth is None else f'{station.depth:g} m',
                {'open': None}.get(self.state(station.id), self.state(station.id))]
        text = ', '.join(t for t in more if t)
        return f'{station.id} ({text})' if text else station.id

    def show_stations(self, names):
        """Moves the view to these stations."""
        found = [i for i, s in enumerate(self.stations) if s.id in names and np.isfinite(self._x[i])]
        if not found:
            self.map.show_message('The stations are outside of the map, choose another projection or region')
            return
        x, y = self._x[found], self._y[found]
        (x0, x1), (y0, y1) = self.map.plotwidget.viewRange()
        if len(found) == 1:         # the zoom stays
            dx, dy = (x1 - x0) / 2, (y1 - y0) / 2
        else:
            dx = dy = 1000 / self.map.projection.unit
        self.map.show_bounds(x.min() - dx, x.max() + dx, y.min() - dy, y.max() + dy, padding=0 if len(found) == 1 else 0.1)

    # --- moving ---
    def begin_move(self, name):
        station = self.get(name)
        self.moving, self._new_position = name, station.position
        self.move_bar.show()
        self._show_target()

    def _show_target(self):
        there = False
        if self.moving is not None:
            x, y = (float(v[0]) for v in self.map.projection.forward(self._new_position[1], self._new_position[0]))
            there = bool(np.isfinite(x))
        self.target.setVisible(there)
        if there:
            self.target.blockSignals(True)
            self.target.setPos(x, y)
            self.target.blockSignals(False)
        self._update_move_text()

    def _target_moved(self, *_args):
        point = self.target.pos()
        position = self.map.position_at(point.x(), point.y())
        if position is not None:
            self._new_position = position
        self._show_target()

    def _update_move_text(self):
        station = self.get(self.moving) if self.moving is not None else None
        if station is None:
            return
        distance, course = geodesy.distance_course(*station.position, *self._new_position)
        text = f'Move <b>{station.id}</b>: drag the cross. ' \
               + geodesy.format_position(*self._new_position, self.map.config.position_format)
        if distance > 0.05:
            text += f'&nbsp;&nbsp; {geodesy.format_distance(distance)}, {geodesy.format_course(course)} from the old position'
        self.move_text.setText(text)

    def finish_move(self):
        station, position = self.get(self.moving), self._new_position
        self.cancel_move()
        if station is not None and position != station.position:
            self.add(station.model_copy(update={'lat': position[0], 'lon': position[1]}))

    def cancel_move(self):
        self.moving = None
        self.move_bar.hide()
        self.target.setVisible(False)

    # --- dialogs ---
    def new_dialog(self, position=None):
        depth = self.depth_at(*position) if position is not None else None
        dialog = StationDialog(self, position=position, depth=depth, parent=self.map)
        if dialog.exec():
            station = dialog.station
            self.last = {'id': station.id, 'station_type': station.station_type, 'group': station.group}
            self.add(station, dialog.library)

    def edit_dialog(self, name):
        dialog = StationDialog(self, station=self.get(name), parent=self.map)
        if dialog.exec():
            self.add(dialog.station, dialog.library)

    def remove_dialog(self, names):
        text = names[0] if len(names) == 1 else f'{len(names)} stations'
        if QtWidgets.QMessageBox.question(self.map, 'Remove stations', f'Remove {text} with the history?') == \
                QtWidgets.QMessageBox.StandardButton.Yes:
            self.remove(names)

    def show_list(self):
        if self.list_window is None:
            self.list_window = StationList(self)
        self.list_window.refresh()
        self.list_window.show()
        self.list_window.raise_()

    def _folder(self) -> str:
        active = self.active_library()
        return os.path.dirname(active) if active else ''

    def create_library_dialog(self):
        path, _filter = QtWidgets.QFileDialog.getSaveFileName(
            self.map, 'New station library', os.path.join(self._folder(), 'stations.yaml'), 'YAML (*.yaml)',
            options=QtWidgets.QFileDialog.Option.DontConfirmOverwrite)
        if path:
            try:
                self.create_library(path if path.lower().endswith(('.yaml', '.yml')) else path + '.yaml')
            except FileExistsError:
                QtWidgets.QMessageBox.warning(self.map, 'New station library', f'{path} exists already. Load it, or '
                                              'choose another name.')
            except OSError as e:
                QtWidgets.QMessageBox.critical(self.map, 'New station library', str(e))

    def load_library_dialog(self):
        from redvypr.widgets.redvypr_items_widget import LIBRARY_FILTER
        path, _filter = QtWidgets.QFileDialog.getOpenFileName(self.map, 'Load station library', self._folder(), LIBRARY_FILTER)
        if not path:
            return
        try:
            found = self.load_library(path)
        except Exception as e:
            logger.warning(f'{path} not loaded', exc_info=True)
            QtWidgets.QMessageBox.critical(self.map, 'Load station library', f'{path} is not loaded: {e}')
            return
        if found:
            lines = [f'{new.id}: {geodesy.format_distance(distance)}' for _old, new, distance in found]
            more = f'\n... and {len(lines) - 15} more' if len(lines) > 15 else ''
            QtWidgets.QMessageBox.warning(
                self.map, 'Load station library', 'These stations are also in another library, at another position. '
                'Names must be unique:\n\n' + '\n'.join(lines[:15]) + more)

    def import_dialog(self):
        path, _filter = QtWidgets.QFileDialog.getOpenFileName(self.map, 'Import stations', self._folder(),
                                                              'Tables (*.csv *.txt *.tsv *.dat);;All files (*)')
        if not path:
            return
        try:
            dialog = ImportDialog(self, path, self.map)
        except (OSError, ValueError, csv.Error) as e:
            QtWidgets.QMessageBox.warning(self.map, 'Import stations', f'{path} cannot be read: {e}')
            return
        if dialog.exec():
            try:
                n = self.import_stations(dialog.stations(), dialog.library)
            except OSError as e:
                QtWidgets.QMessageBox.critical(self.map, 'Import stations', str(e))
                return
            self.show_stations([s.id for s in dialog.stations()])
            self.map.show_message(f'{n} stations imported from {path}, the library is not saved yet')

    def export_dialog(self, names):
        path, _filter = QtWidgets.QFileDialog.getSaveFileName(
            self.map, 'Export stations', os.path.join(self._folder(), 'stations.csv'), 'CSV (*.csv)')
        if path:
            try:
                self.export_csv(names, path)
            except OSError as e:
                QtWidgets.QMessageBox.critical(self.map, 'Export stations', str(e))
                return
            self.map.show_message(f'{len(names)} stations written into {path}')

    def unload_library(self, path):
        from redvypr.widgets.redvypr_items_widget import unload_with_question
        if unload_with_question(self.map, self.redvypr, path):
            self.refresh()

    def color_dialog(self, path):
        old = QtGui.QColor(*self.style(path).color.as_rgb_tuple(alpha=False))
        color = QtWidgets.QColorDialog.getColor(old, self.map, 'Color of the stations')
        if color.isValid():
            self.set_library_color(path, color.name())

    # --- menu ---
    def fill_menu(self, menu):
        """The station where the menu was opened, and the menu 'Stations'."""
        def action(target, text, function, enabled=True):
            a = target.addAction(text)
            a.setEnabled(enabled)
            a.triggered.connect(lambda _c=False: function())
            return a

        def check(target, text, value, function):
            a = target.addAction(text)
            a.setCheckable(True)
            a.setChecked(value)
            a.triggered.connect(lambda on: function(on))
            return a
        if self.redvypr is None:
            return
        mapplot, where = self.map, self.map.viewbox.menu_position
        here = None if where is None else mapplot.position_at(*where)
        station = None if where is None else self.nearest(*where)[0]
        self.station_menu = None
        if station is not None:
            name = station.id
            sub = self.station_menu = menu.addMenu(f'Station {name}')
            for event in self.events_of(name):
                if event.running:
                    action(sub, f'End event {event.name or event.num}', lambda e=event: self.finish_event(e))
            ships = mapplot.ships()
            for ship in ships:
                action(sub, 'Start event here' + (f' ({ship[0]})' if len(ships) > 1 else ''), lambda s=ship: self.start_event(name, s))
            if not ships:
                action(sub, 'Start event here (without a position)', lambda: self.start_event(name))
            sub.addSeparator()
            action(sub, 'Edit ...', lambda: self.edit_dialog(name))
            action(sub, 'Move', lambda: self.begin_move(name))
            action(sub, 'Measure from here', lambda: mapplot.measure.begin(tools.Point(*station.position, name, self.follow(name))))
            action(sub, 'Copy position', lambda: QtWidgets.QApplication.clipboard().setText(
                geodesy.format_position(*station.position, mapplot.config.position_format)))
            action(sub, 'Remove ...', lambda: self.remove_dialog([name]))
        sub = self.menu = menu.addMenu('Stations')
        action(sub, 'New station here ...', lambda: self.new_dialog(here), here is not None)
        for target, function in mapplot.snap_targets():
            position = function()
            if position is not None:
                action(sub, f'New station at {target} ...', lambda p=position: self.new_dialog(p))
        action(sub, 'New station ...', self.new_dialog)
        action(sub, 'List ...', self.show_list)
        check(sub, 'Show stations', mapplot.config.show_stations, lambda on: self._set('show_stations', on))
        check(sub, 'Show names', mapplot.config.show_station_names, lambda on: self._set('show_station_names', on))
        check(sub, 'Show running and done', mapplot.config.show_station_state, lambda on: self._set('show_station_state', on))
        sub.addSeparator()
        action(sub, 'New station library ...', self.create_library_dialog)
        action(sub, 'Load station library ...', self.load_library_dialog)
        action(sub, 'Import CSV ...', self.import_dialog)
        active, paths = self.active_library(), self.libraries()
        if any(library is None for library in self._libraries_of.values()):
            paths = paths + [None]
        for path in paths:
            library = sub.addMenu(NO_LIBRARY if path is None else self.label(path))
            if path is not None:
                check(library, 'Active: new stations go here', same_path(path, active), lambda _on, p=path: self.set_active(p))
            check(library, 'Show', self.style(path).visible, lambda on, p=path: self.set_library_visible(p, on))
            action(library, 'Color ...', lambda p=path: self.color_dialog(p))
            action(library, 'Show its region',
                   lambda p=path: self.show_stations([s.id for s in self.stations if self.library_of(s) == p]))
            action(library, 'Export CSV ...',
                   lambda p=path: self.export_dialog([s.id for s in self.stations if self.library_of(s) == p]))
            if path is not None:
                action(library, 'Save', lambda p=path: self.save_library(p))
                action(library, 'Unload', lambda p=path: self.unload_library(p))

    def _set(self, name, value):
        setattr(self.map.config, name, bool(value))
        self.redraw()
