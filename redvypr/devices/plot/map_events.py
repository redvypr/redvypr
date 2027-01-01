"""
Events on the map (redvypr.events): creating, showing, ending and editing them. The ones at a station which is on the
map are shown by the symbol of the station (map_stations), all others have an own symbol.
"""
import datetime
import html
import logging

import numpy as np
import pyqtgraph
from PyQt6 import QtCore, QtGui, QtWidgets

from redvypr import events, geodesy
from redvypr.devices.plot import map_tools as tools
from redvypr.devices.plot.map_stations import OLD, Z_STATIONS, draw_labels
from redvypr.widgets.redvypr_events_widget import EventDialog, EventList, remove_with_question

logger = logging.getLogger('redvypr.device.map_events')
logger.setLevel(logging.INFO)

Z_EVENTS = Z_STATIONS + 2       # still below the ships
RUNNING, DONE = '#ff8c00', '#6e7781'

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
        self.list_window = None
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
        if self.list_window is not None:
            self.list_window.stop()
            self.list_window.close()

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
        if self.list_window is not None:
            self.list_window.refresh()

    def add(self, event, library=None):
        """Writes a new or changed event."""
        event = events.save(self.redvypr, event, library, suggested=self.active_library())
        self._changed()
        return event

    def finish(self, event):
        self.map.stations.finish_event(event)
        self._changed()

    def new_dialog(self, position=None, ship=None):
        """ship: an entry of the ships() of the map, then the event has its position and name."""
        name, note = None, ''
        if ship is not None:
            name, position, age = ship
            if age > OLD:
                note = f'The position of {name} is {geodesy.format_duration(age)} old.'
        lat, lon = position or (None, None)
        number, now = events.next_number(self.events), datetime.datetime.now(datetime.timezone.utc)
        event = events.new_event(num=number, name=f'Event {number}', eventtype=self.last_type, lat=lat, lon=lon,
                                 platform=name, tcreated=now, tstart=now)
        dialog = self.dialog(event, new=True, note=note)
        if dialog.exec():
            self.last_type = dialog.event.eventtype
            event = self.add(dialog.event, dialog.library)
            self.map.show_message(f'Event {event.name or event.num} created')

    def dialog(self, event, **kwargs):
        return EventDialog(event, self.redvypr, library=self.target_library(), parent=self.map,
                           position_format=self.map.config.position_format, **kwargs)

    def edit_dialog(self, event):
        dialog = self.dialog(event)
        if dialog.exec():
            self.add(dialog.event, dialog.library)

    def remove_dialog(self, event):
        if remove_with_question(self.map, self.redvypr, [event]):
            self._changed()

    def show_list(self, text=None):
        """The list of all events. text: for its filter."""
        if self.list_window is None:
            self.list_window = EventList(self.redvypr, new=self.new_dialog, edit=self.edit_dialog, finish=self.finish,
                                         show=self.show_events, active_library=self.active_library,
                                         set_library=self.set_active)
            self.list_window.setWindowTitle('Events')
            self.list_window.resize(1000, 500)
        if text is not None:
            self.list_window.filter.setText(text)
        self.list_window.refresh()
        self.list_window.show()
        self.list_window.raise_()

    def show_events(self, found):
        """Moves the view to these events."""
        positions = [e.position for e in found if e.position is not None]
        if positions:
            self.map.show_positions(positions, 'The events are')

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
        if events.values_text(event):
            lines.append(html.escape(events.values_text(event)))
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

    def double_clicked(self, x, y) -> bool:
        """Opens the form of the event here. False without one."""
        event = self.nearest(x, y)
        if event is None:
            return False
        QtWidgets.QToolTip.hideText()
        QtCore.QTimer.singleShot(0, lambda: self.edit_dialog(event))      # after the click is handled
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
        action(sub, 'List ...', self.show_list)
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

    MOST_IN_MENU = 15

    def fill_station_menu(self, menu, station):
        """The events of a station, the last one first."""
        found = self.map.stations.events_of(station)
        self.station_menu = None
        if not found:
            return
        sub = self.station_menu = menu.addMenu(f'Events ({len(found)})')
        found = sorted(found, key=lambda e: (e.tstart.timestamp() if e.tstart else float('inf'), e.num), reverse=True)
        for event in found[:self.MOST_IN_MENU]:
            own = sub.addMenu(f'{event.name or event.num}, {self.times(event)}'.replace('&', '&&'))
            functions = [('Edit ...', self.edit_dialog), ('Remove ...', self.remove_dialog)]
            if event.running:
                functions.insert(0, ('End event', self.finish))
            for text, function in functions:
                own.addAction(text).triggered.connect(lambda _c=False, f=function, e=event: f(e))
        sub.addSeparator()
        sub.addAction('Show in the list ...').triggered.connect(lambda _c=False: self.show_list(station))

    def _set(self, name, value):
        setattr(self.map.config, name, bool(value))
        self.redraw()
