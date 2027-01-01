"""
Events on the map (redvypr.events): creating, showing, ending and editing them. The ones at a station which is on the
map are shown by the symbol of the station (map_stations), all others have an own symbol.
"""
import datetime
import html
import logging

import numpy as np
import pydantic
import pyqtgraph
from PyQt6 import QtCore, QtGui, QtWidgets

from redvypr import events, geodesy
from redvypr import items as redvypr_items
from redvypr.devices.plot import map_tools as tools
from redvypr.devices.plot.map_stations import FAR, NO_LIBRARY, OLD, Z_STATIONS, draw_labels
from redvypr.stations import same_path

logger = logging.getLogger('redvypr.device.map_events')
logger.setLevel(logging.INFO)

Z_EVENTS = Z_STATIONS + 2       # still below the ships
RUNNING, DONE = '#ff8c00', '#6e7781'
STATES = {'running': 'Running, the end is open', 'moment': 'A moment, the end is the start', 'ended': 'Ended at'}


def _qtime(t) -> QtCore.QDateTime:
    return QtCore.QDateTime.fromSecsSinceEpoch(int(t.timestamp() // 1), QtCore.QTimeZone.utc())


def _now():
    return datetime.datetime.now(datetime.timezone.utc)


class TimeEdit(QtWidgets.QDateTimeEdit):
    """A time in UTC. A time which was not edited keeps the fractions of its second."""

    def __init__(self, t):
        super().__init__(calendarPopup=True)
        self.setTimeZone(QtCore.QTimeZone.utc())
        self.setDisplayFormat("yyyy-MM-dd HH:mm:ss 'UTC'")
        self._given = t
        self.setDateTime(_qtime(t))

    @property
    def time_utc(self) -> datetime.datetime:
        if self.dateTime() == _qtime(self._given):
            return self._given
        return datetime.datetime.fromtimestamp(self.dateTime().toSecsSinceEpoch(), datetime.timezone.utc)


class EventDialog(QtWidgets.QDialog):
    """The fields of a new or an existing event. The result is in 'event' and 'library'."""

    def __init__(self, tool, event=None, position=None, platform=None, note='', parent=None):
        super().__init__(parent)
        self.tool, self.old, self.platform = tool, event, platform
        self.event = None
        self.setWindowTitle(f'Event {event.name or event.num}' if event is not None else 'New event')
        self.setMinimumWidth(480)
        layout = QtWidgets.QFormLayout(self)
        style = tool.map.config.position_format
        self.number = event.num if event is not None else events.next_number(tool.events)
        self.name = QtWidgets.QLineEdit((event.name or '') if event is not None else f'Event {self.number}')
        self.name.selectAll()
        self.type = QtWidgets.QComboBox(editable=True)
        self.type.addItems(sorted(set(events.EVENT_TYPES) | {e.eventtype for e in tool.events if e.eventtype}))
        self.type.setCurrentText(event.eventtype if event is not None else tool.last_type)
        lat, lon = (event.lat, event.lon) if event is not None else position or (None, None)
        self.lat = QtWidgets.QLineEdit('' if lat is None else geodesy.format_angle(lat, 'NS', style))
        self.lon = QtWidgets.QLineEdit('' if lon is None else geodesy.format_angle(lon, 'EW', style))
        self._given = {self.lat: (self.lat.text(), lat), self.lon: (self.lon.text(), lon)}     # not edited: not rounded
        self.station = QtWidgets.QComboBox()
        self.station.addItem('', None)
        for s in tool.map.stations.stations:
            self.station.addItem(s.id, s.id)
        if event is not None and event.station:
            if self.station.findData(event.station) < 0:        # its library is not loaded
                self.station.addItem(event.station, event.station)
            self.station.setCurrentIndex(self.station.findData(event.station))
        self.nearest = QtWidgets.QPushButton()
        self.nearest.clicked.connect(lambda: self.station.setCurrentIndex(self.station.findData(self._nearest)))
        station_row = QtWidgets.QHBoxLayout()
        station_row.addWidget(self.station, 1)
        station_row.addWidget(self.nearest)
        start = event.tstart if event is not None else _now()
        self.use_start = QtWidgets.QCheckBox(checked=start is not None)
        self.use_start.setToolTip('Off: the event has no start')
        self.start = TimeEdit(start or _now())
        self.start.setEnabled(start is not None)
        start_row = QtWidgets.QHBoxLayout()
        start_row.addWidget(self.use_start)
        start_row.addWidget(self.start, 1)
        self.state = QtWidgets.QComboBox()
        for state, text in STATES.items():
            self.state.addItem(text, state)
        end = event.tend if event is not None else None
        state = 'running' if end is None else 'moment' if end == start else 'ended'
        self.state.setCurrentIndex(self.state.findData(state))
        self.end = TimeEdit(end or _now())
        self.end.setVisible(state == 'ended')
        end_row = QtWidgets.QHBoxLayout()
        end_row.addWidget(self.state)
        end_row.addWidget(self.end, 1)
        self.use_start.toggled.connect(self.start.setEnabled)
        self.state.currentIndexChanged.connect(lambda _i: self.end.setVisible(self.state.currentData() == 'ended'))
        self.comment = QtWidgets.QPlainTextEdit((event.comment or '') if event is not None else '')
        self.comment.setMaximumHeight(80)
        self.library_box = QtWidgets.QComboBox()
        current = tool.redvypr.library_of(event.address) if event is not None else tool.target_library()
        for path in tool.possible_libraries():
            self.library_box.addItem(tool.redvypr.library_label(path), path)
            if same_path(path, current):
                self.library_box.setCurrentIndex(self.library_box.count() - 1)
        if not self.library_box.count():
            self.library_box.addItem(NO_LIBRARY, None)
        for label, widget in (('Name', self.name), ('Type', self.type), ('Latitude', self.lat), ('Longitude', self.lon),
                              ('Station', station_row), ('Start', start_row), ('End', end_row),
                              ('Comment', self.comment), ('Library', self.library_box)):
            layout.addRow(label, widget)
        if platform:
            layout.addRow('Position of', QtWidgets.QLabel(platform))
        self.message = QtWidgets.QLabel(note, wordWrap=True)
        self.message.setStyleSheet('color: red')
        layout.addRow(self.message)
        buttons = QtWidgets.QDialogButtonBox(QtWidgets.QDialogButtonBox.StandardButton.Ok |
                                             QtWidgets.QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addRow(buttons)
        for edit in (self.lat, self.lon):
            edit.setPlaceholderText('54.5083 or 54 30.5 N')
            edit.textChanged.connect(self.update_nearest)
        self.station.currentIndexChanged.connect(self.update_nearest)
        self.update_nearest()

    def position(self) -> tuple:
        """(lat, lon), (None, None) if both are empty. ValueError."""
        if not self.lat.text().strip() and not self.lon.text().strip():
            return None, None
        return tuple(value if edit.text() == text else geodesy.parse_angle(edit.text(), axis)
                     for edit, axis in ((self.lat, 'lat'), (self.lon, 'lon')) for text, value in [self._given[edit]])

    def update_nearest(self, *_args):
        """The button which takes the nearest station."""
        self._nearest = None
        try:
            position = self.position()
        except ValueError:
            position = None, None
        if None not in position:
            station, distance = events.nearest_station(self.tool.map.stations.stations, position)
            if station is not None and distance <= FAR and station.id != self.station.currentData():
                self._nearest = station.id
                self.nearest.setText(f'Take {station.id}, {geodesy.format_distance(distance)} away')
        self.nearest.setVisible(self._nearest is not None)

    @property
    def library(self):
        return self.library_box.currentData()

    def accept(self):
        try:
            lat, lon = self.position()
            start = self.start.time_utc if self.use_start.isChecked() else None
            state = self.state.currentData()
            end = {'running': None, 'moment': start}.get(state) if state != 'ended' else self.end.time_utc
            if state != 'running' and start is None:
                raise ValueError('An event with an end needs a start')
            if end is not None and end < start:
                raise ValueError('The end is before the start')
            fields = {'num': self.number, 'name': self.name.text().strip() or None,
                      'eventtype': self.type.currentText().strip() or 'generic', 'lat': lat, 'lon': lon,
                      'tstart': start, 'tend': end, 'comment': self.comment.toPlainText().strip() or None}
            if self.old is None:
                event = events.new_event(**fields, platform=self.platform)
            else:
                if state != 'ended':
                    fields.update(lat_end=None, lon_end=None)
                event = type(self.old).model_validate({**self.old.model_dump(), **fields})
            name = self.station.currentData()
            if name != event.station:
                event = events.link_station(event, self.tool.map.stations.get(name) if name else None)
        except pydantic.ValidationError as e:
            self.message.setText('; '.join(f"{error['loc'][-1] if error['loc'] else ''}: {error['msg']}" for error in e.errors()))
            return
        except (ValueError, redvypr_items.ItemError) as e:
            self.message.setText(str(e))
            return
        self.event = event
        super().accept()


class EventTool(QtCore.QObject):
    """The events of one map."""

    def __init__(self, mapplot):
        super().__init__(mapplot)
        self.map = mapplot
        self.redvypr = mapplot.redvypr
        self.events = []                # all
        self.last_type = 'generic'
        self.shown = []                 # the ones with a symbol
        self._x = self._y = np.empty(0)
        self._dirty = True
        self.names = []                 # TextItem
        self.lines = pyqtgraph.PlotCurveItem(pen=pyqtgraph.mkPen(DONE, width=1.5))
        self.points = pyqtgraph.ScatterPlotItem(pxMode=True)
        for item in (self.lines, self.points):
            item.setZValue(Z_EVENTS)
            mapplot.plotwidget.addItem(item, ignoreBounds=True)
        if self.redvypr is not None:
            self.redvypr.metadata_changed_signal.connect(self._metadata_changed)

    def stop(self):
        if self.redvypr is not None:
            try:
                self.redvypr.metadata_changed_signal.disconnect(self._metadata_changed)
            except (TypeError, RuntimeError):       # not connected any more
                pass

    def _metadata_changed(self):
        self._dirty = True

    def update(self):
        """Reads the events if the metadata have changed."""
        if self._dirty and self.redvypr is not None:
            self.refresh()

    def refresh(self):
        self._dirty = False
        found = events.of_redvypr(self.redvypr)
        if found != self.events:
            self.events = found
            self.redraw()

    # --- changes ---
    def possible_libraries(self) -> list:
        """The libraries an event can be saved into, the ones with events first."""
        return events.possible_libraries(self.redvypr)

    def active_library(self):
        """The library for new events, see events.active_library()."""
        return events.active_library(self.redvypr, self.map.config.event_library) if self.redvypr is not None else None

    def target_library(self):
        """Where a new event goes if nothing else is chosen, also a library without events."""
        return self.active_library() or next(iter(self.possible_libraries()), None)

    def set_active(self, path):
        """New events go there, also the ones of the device 'event'."""
        self.map.config.event_library = path
        events.choose_library(self.redvypr, path)
        self.map.stations.update_status()

    def _changed(self):
        self.map.stations.refresh()
        self.refresh()

    def add(self, event, library=None):
        """Writes a new or changed event."""
        known = any(e.id == event.id for e in self.events)
        event = events.add(self.redvypr, event, library=library or self.active_library())
        if known and library is not None and not same_path(library, self.redvypr.library_of(event.address)):
            self.redvypr.set_entries_library([event.address], library)
        self._changed()
        return event

    def finish(self, event):
        self.map.stations.finish_event(event)
        self.refresh()

    def remove(self, event):
        self.redvypr.remove_item(event.ref)
        self._changed()

    def new_dialog(self, position=None, ship=None):
        """ship: an entry of the ships() of the map, then the event has its position and name."""
        name, note = None, ''
        if ship is not None:
            name, position, age = ship
            if age > OLD:
                note = f'The position of {name} is {geodesy.format_duration(age)} old.'
        dialog = EventDialog(self, position=position, platform=name, note=note, parent=self.map)
        if dialog.exec():
            self.last_type = dialog.event.eventtype
            event = self.add(dialog.event, dialog.library)
            self.map.show_message(f'Event {event.name or event.num} created')

    def edit_dialog(self, event):
        dialog = EventDialog(self, event=event, parent=self.map)
        if dialog.exec():
            self.add(dialog.event, dialog.library)

    def remove_dialog(self, event):
        if QtWidgets.QMessageBox.question(self.map, 'Remove event', f'Remove the event {event.name or event.num} with '
                                          'its history?') == QtWidgets.QMessageBox.StandardButton.Yes:
            self.remove(event)

    # --- drawing ---
    def redraw(self):
        config = self.map.config
        at_stations = self.map.stations.names_shown() if config.show_station_state else set()
        found = [e for e in self.events if e.position is not None and e.station not in at_stations] \
            if config.show_events else []
        x, y = self.map.projection.forward([e.lon for e in found], [e.lat for e in found]) \
            if found else (np.empty(0), np.empty(0))
        inside = np.isfinite(x) & np.isfinite(y)
        self.shown = [e for e, ok in zip(found, inside) if ok]
        self._x, self._y = x[inside], y[inside]
        size = config.station_size
        self.points.setData(self._x, self._y, symbol='d', pen=pyqtgraph.mkPen('w'),
                            size=[size * (1.7 if e.running else 1.3) for e in self.shown],
                            brush=[pyqtgraph.mkBrush(RUNNING if e.running else DONE) for e in self.shown])
        parts = []
        for e in self.shown:
            if e.lat_end is None or e.lon_end is None or (e.lat_end, e.lon_end) == e.position:
                continue
            lat, lon = geodesy.geodesic(*e.position, e.lat_end, e.lon_end)
            px, py, connect = self.map.projection.line(lon, lat)
            connect = np.array(connect, dtype=bool)
            connect[-1] = False                     # not to the line of the next event
            parts.append((px, py, connect))
        self.lines.setVisible(bool(parts))
        if parts:
            px, py, connect = (np.concatenate(values) for values in zip(*parts))
            ok = np.isfinite(px)
            if ok.any():
                self.lines.setData(np.where(ok, px, px[ok][0]), np.where(ok, py, py[ok][0]), connect=connect)
            else:
                self.lines.setVisible(False)
        self.draw_names()

    def draw_names(self):
        shown = np.full(len(self.shown), self.map.config.show_event_names)
        draw_labels(self.map, self.names, self._x, self._y, shown, [e.name or str(e.num) for e in self.shown],
                    Z_EVENTS, self.map.stations.label_boxes)

    def nearest(self, x, y):
        """The event with a symbol nearby or None, of several at the same place the last one."""
        if not self.shown:
            return None
        width, height = self.map.viewbox.viewPixelSize()
        distance = np.hypot((self._x - x) / width, (self._y - y) / height)
        i = len(distance) - 1 - int(np.argmin(distance[::-1]))
        return self.shown[i] if distance[i] <= tools.SNAP_DISTANCE else None

    @staticmethod
    def times(event) -> str:
        if event.tstart is None:
            return 'no start'
        start = f'{event.tstart:%Y-%m-%d %H:%M}'
        if event.running:
            return f'running since {start} UTC'
        if event.tend == event.tstart:
            return f'{start} UTC'
        same_day = event.tend.date() == event.tstart.date()
        return f'{start} - {event.tend:{"%H:%M" if same_day else "%Y-%m-%d %H:%M"}} UTC'

    def text_at(self, x, y) -> str:
        event = self.nearest(x, y)
        return '' if event is None else f'{event.name or event.num} ({event.eventtype}, {self.times(event)})'

    def details(self, event) -> str:
        lines = [f'<b>{html.escape(event.name or str(event.num))}</b> ({html.escape(event.eventtype)})', self.times(event),
                 geodesy.format_position(*event.position, self.map.config.position_format)]
        for label, text in (('Station', event.station), ('Platform', event.platform)):
            if text:
                lines.append(f'{label}: {html.escape(text)}')
        if event.comment:
            lines.append(html.escape(event.comment).replace('\n', '<br>'))
        return '<br>'.join(lines)

    def clicked(self, x, y) -> bool:
        """Shows the event here. False without one."""
        event = self.nearest(x, y)
        if event is None:
            return False
        QtWidgets.QToolTip.showText(QtGui.QCursor.pos(), self.details(event), self.map, QtCore.QRect(), 20000)
        return True

    # --- menu ---
    def fill_menu(self, menu):
        """The event where the menu was opened, and the menu 'Events'."""
        def action(target, text, function, enabled=True):
            a = target.addAction(text)
            a.setEnabled(enabled)
            a.triggered.connect(lambda _c=False: function())
        self.event_menu = None
        if self.redvypr is None:
            return
        mapplot, where = self.map, self.map.viewbox.menu_position
        here = None if where is None else mapplot.position_at(*where)
        event = None if where is None else self.nearest(*where)
        if event is not None:
            sub = self.event_menu = menu.addMenu(f'Event {event.name or event.num}')
            if event.running:
                action(sub, 'End event', lambda: self.finish(event))
            action(sub, 'Edit ...', lambda: self.edit_dialog(event))
            action(sub, 'Measure from here', lambda: mapplot.measure.begin(tools.Point(*event.position, event.name or '')))
            action(sub, 'Copy position', lambda: QtWidgets.QApplication.clipboard().setText(
                geodesy.format_position(*event.position, mapplot.config.position_format)))
            action(sub, 'Remove ...', lambda: self.remove_dialog(event))
        sub = self.menu = menu.addMenu('Events')
        action(sub, 'New event here ...', lambda: self.new_dialog(here), here is not None)
        for ship in mapplot.ships():
            action(sub, f'New event at {ship[0]} ...', lambda s=ship: self.new_dialog(ship=s))
        running = [e for e in self.events if e.running]
        if running:
            ends = sub.addMenu('End event')
            for e in running:
                action(ends, e.name or str(e.num), lambda e=e: self.finish(e))
        for text, name in (('Show events', 'show_events'), ('Show names', 'show_event_names')):
            a = sub.addAction(text)
            a.setCheckable(True)
            a.setChecked(getattr(mapplot.config, name))
            a.triggered.connect(lambda on, n=name: self._set(n, on))

    def _set(self, name, value):
        setattr(self.map.config, name, bool(value))
        self.redraw()
