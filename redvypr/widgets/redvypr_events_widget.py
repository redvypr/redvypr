"""
The GUI of the events (redvypr.events), used by the device 'event' and by the map: EventEditor is the form of one
event, EventDialog the form in a window.
"""
import datetime
import logging
import math
import re

import pydantic
import qtawesome
from PyQt6 import QtCore, QtWidgets

from redvypr import events, geodesy, stations
from redvypr import items as redvypr_items
from redvypr.redvypr_address import RedvyprAddress
from redvypr.stations import NO_LIBRARY, same_path

logger = logging.getLogger('redvypr.events_widget')
logger.setLevel(logging.INFO)

UTC = datetime.timezone.utc


def _qtime(t) -> QtCore.QDateTime:
    return QtCore.QDateTime.fromSecsSinceEpoch(math.floor(t.timestamp()), QtCore.QTimeZone.utc())


def _now():
    return datetime.datetime.now(UTC)


class TimeControl(QtWidgets.QWidget):
    """
    A time (UTC), set by hand or by a datastream, or none. choices: {mode: text}, the mode 'at' has a time. The
    widgets for the datastream are in live_row, which has its place elsewhere.
    """
    changed = QtCore.pyqtSignal()
    live_changed = QtCore.pyqtSignal()
    UNITS = {'s': 1, 'min': 60, 'h': 3600, 'days': 86400}

    def __init__(self, choices, empty, choose_address, parent=None):
        super().__init__(parent)
        self._given = None              # the time as it was set, with the fractions of the second
        self.empty = empty              # the mode without a time
        self.mode_box = QtWidgets.QComboBox()
        for mode, text in choices.items():
            self.mode_box.addItem(text, mode)
        self.edit = QtWidgets.QDateTimeEdit(calendarPopup=True)
        self.edit.setTimeZone(QtCore.QTimeZone.utc())
        self.edit.setDisplayFormat("yyyy-MM-dd HH:mm:ss 'UTC'")
        self.now = QtWidgets.QPushButton('Now')
        self.step = QtWidgets.QDoubleSpinBox(minimum=0, maximum=9999, value=10, decimals=0)
        self.unit = QtWidgets.QComboBox()
        self.unit.addItems(list(self.UNITS))
        self.unit.setCurrentText('min')
        self.earlier, self.later = QtWidgets.QPushButton('-'), QtWidgets.QPushButton('+')
        self.earlier.setToolTip('Earlier by this step')
        self.later.setToolTip('Later by this step')
        layout = QtWidgets.QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(4)
        self.time_widgets = (self.edit, self.now, self.earlier, self.step, self.unit, self.later)
        for button in (self.earlier, self.later):
            button.setMaximumWidth(30)
        self.now.setMaximumWidth(60)
        for widget in (self.mode_box,) + self.time_widgets:
            layout.addWidget(widget)
        layout.addStretch(1)
        self.live_row = QtWidgets.QWidget()
        row = QtWidgets.QHBoxLayout(self.live_row)
        row.setContentsMargins(0, 0, 0, 0)
        self.check_live = QtWidgets.QCheckBox('Auto update')
        self.check_live.setToolTip('The time is the one of the datastream until the event is saved')
        self.address = QtWidgets.QLineEdit('t@')
        self.choose = QtWidgets.QPushButton('Datastream')
        row.addWidget(self.check_live)
        row.addWidget(self.address, 1)
        row.addWidget(self.choose)
        self.earlier.clicked.connect(lambda: self._shift(-1))
        self.later.clicked.connect(lambda: self._shift(1))
        self.now.clicked.connect(lambda: self.set_time(_now()))
        self.choose.clicked.connect(lambda: choose_address(self.address))
        self.mode_box.currentIndexChanged.connect(self._mode_changed)
        self.check_live.toggled.connect(self._live_toggled)
        self.address.editingFinished.connect(self.live_changed)
        self.edit.dateTimeChanged.connect(lambda _t: self.changed.emit())
        self._enable()

    @property
    def mode(self) -> str:
        return self.mode_box.currentData()

    def set_mode(self, mode):
        self.mode_box.setCurrentIndex(self.mode_box.findData(mode))

    @property
    def live(self) -> bool:
        return self.mode == 'at' and self.check_live.isChecked()

    @property
    def time(self):
        """The time, None if the mode is not 'at'. A time which was not edited keeps the fractions of its second."""
        if self.mode != 'at':
            return None
        if self._given is not None and _qtime(self._given) == self.edit.dateTime():
            return self._given
        return datetime.datetime.fromtimestamp(self.edit.dateTime().toSecsSinceEpoch(), UTC)

    def set_time(self, t):
        """None: no time."""
        if t is not None:
            self._given = t
            self.edit.setDateTime(_qtime(t))
        self.set_mode('at' if t is not None else self.empty)

    def _shift(self, sign):
        self.edit.setDateTime(self.edit.dateTime().addMSecs(
            int(sign * self.step.value() * self.UNITS[self.unit.currentText()] * 1000)))

    def _mode_changed(self, *_args):
        if self.mode == 'at' and self._given is None:       # not the year 2000
            self.set_time(_now())
        if self.mode != 'at':
            self.check_live.setChecked(False)
        self._enable()
        self.changed.emit()

    def _live_toggled(self, on):
        if on:
            self.set_mode('at')
        self._enable()
        self.live_changed.emit()

    def _enable(self):
        for widget in self.time_widgets:
            widget.setVisible(self.mode == 'at')
            widget.setEnabled(not self.live)


class Section(QtWidgets.QWidget):
    """A form with a title which can be folded."""

    def __init__(self, title, is_open=False):
        super().__init__()
        self.button = QtWidgets.QToolButton(text=title, autoRaise=True)
        self.button.setToolButtonStyle(QtCore.Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.content = QtWidgets.QWidget()
        self.form = QtWidgets.QFormLayout(self.content)
        layout = QtWidgets.QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self.button)
        layout.addWidget(self.content)
        self.button.clicked.connect(lambda: self.open(self.content.isHidden()))
        self.open(is_open)

    def open(self, on=True):
        self.button.setArrowType(QtCore.Qt.ArrowType.DownArrow if on else QtCore.Qt.ArrowType.RightArrow)
        self.content.setVisible(on)


class EventEditor(QtWidgets.QWidget):
    """
    The fields of an event, saved() has the changed event and its library. With a device 'event' position and times can
    follow datastreams: a new event does so by itself, an existing one keeps its values until 'Auto update' is
    switched on.

    redvypr: for the stations and libraries. library: suggested for a new event. live: with the datastreams,
    default: if there is a device. note: a text shown at the beginning.
    """
    saved = QtCore.pyqtSignal(object, object)
    request_close = QtCore.pyqtSignal()
    STARTS = {'at': 'At', 'none': 'Not known'}
    ENDS = {'running': 'Open (running)', 'moment': 'Same as start', 'at': 'At'}

    def __init__(self, event, redvypr=None, device=None, new=False, live=None, library=None, position_format='decimal',
                 note='', parent=None):
        super().__init__(parent)
        self.device, self.redvypr = device, redvypr
        self.new, self.with_live = new, device is not None if live is None else live
        self.position_format = position_format
        self.config = event.model_copy()        # changes can be discarded
        self._given = {}                        # position edit -> (text, value): not rounded if not edited
        self.stations = stations.of_redvypr(redvypr) if redvypr is not None else []
        self._setup(library)
        self.message.setText(note)
        self.load()
        for control in self.times:
            control.live_changed.connect(self.update_live)
        self.check_live.toggled.connect(self._live_position_toggled)
        for edit in self.address_edits:
            edit.editingFinished.connect(self.update_live)
        if self.device is not None:
            self.device.new_data.connect(self.new_data)
        if new and self.with_live:
            self.begin_live()
        self._live_position_toggled()
        self.edit_name.selectAll()

    def _setup(self, library):
        main_layout = QtWidgets.QVBoxLayout(self)
        scroll = QtWidgets.QScrollArea(widgetResizable=True)
        scroll.setFrameShape(QtWidgets.QFrame.Shape.NoFrame)
        content = QtWidgets.QWidget()
        layout = QtWidgets.QVBoxLayout(content)
        form = self.form = QtWidgets.QFormLayout()
        layout.addLayout(form)
        self.edit_name = QtWidgets.QLineEdit()
        self.combo_type = QtWidgets.QComboBox(editable=True)
        known = {e.eventtype for e in events.of_redvypr(self.redvypr)} if self.redvypr is not None else set()
        self.combo_type.addItems(sorted({t for t in known if t} | set(events.EVENT_TYPES)))
        self.edit_num = QtWidgets.QSpinBox(minimum=0, maximum=99999, prefix='No. ')
        row = QtWidgets.QHBoxLayout()
        row.addWidget(self.combo_type, 1)
        row.addWidget(self.edit_num)
        form.addRow('Name', self.edit_name)
        form.addRow('Type', row)

        self.station_box = QtWidgets.QComboBox()
        self.station_box.addItem('', None)
        for station in self.stations:
            self.station_box.addItem(station.id, station.id)
        self.station_box.currentIndexChanged.connect(self.update_station)
        self.station_text = QtWidgets.QLabel()
        self.use_nearest = QtWidgets.QPushButton()
        self.use_nearest.clicked.connect(lambda: self.set_station(self.nearest.id))
        self.nearest = None
        row = QtWidgets.QHBoxLayout()
        row.addWidget(self.station_box, 1)
        row.addWidget(self.station_text)
        row.addWidget(self.use_nearest)
        form.addRow('Station', row)
        self.edit_lat = QtWidgets.QLineEdit(placeholderText='54.5083 or 54 30.5 N, empty: unknown')
        self.edit_lon = QtWidgets.QLineEdit(placeholderText='12.25 or 12 15 E, empty: unknown')
        for edit in (self.edit_lat, self.edit_lon):
            edit.textChanged.connect(self.update_station)
        form.addRow('Latitude', self.edit_lat)
        form.addRow('Longitude', self.edit_lon)
        self.start = TimeControl(self.STARTS, 'none', self.choose_address)
        self.end = TimeControl(self.ENDS, 'running', self.choose_address)
        self.times = (self.start, self.end)
        form.addRow('Start', self.start)
        form.addRow('End', self.end)
        self.edit_comment = QtWidgets.QPlainTextEdit(tabChangesFocus=True)
        self.edit_comment.setMaximumHeight(80)
        form.addRow('Comment', self.edit_comment)
        self.library_box = QtWidgets.QComboBox()
        if self.redvypr is not None:
            self._fill_libraries(library)
            form.addRow('Library', self.library_box)

        self.more = Section('More')
        self.edit_platform = QtWidgets.QLineEdit()
        self.edit_platform.setToolTip('e.g. the ship whose position it is')
        self.edit_loc = QtWidgets.QLineEdit()
        self.edit_description = QtWidgets.QLineEdit()
        for label, edit in (('Platform', self.edit_platform), ('Name of the location', self.edit_loc),
                            ('Description', self.edit_description)):
            self.more.form.addRow(label, edit)
        layout.addWidget(self.more)

        self.datastreams = Section('Values of datastreams', is_open=self.new)
        self.check_live = QtWidgets.QCheckBox('Auto update')
        self.check_live.setToolTip('The position is the one of the datastreams until the event is saved')
        self.address_lat, self.address_lon = QtWidgets.QLineEdit('lat@'), QtWidgets.QLineEdit('lon@')
        self.address_edits = (self.address_lat, self.address_lon)
        self.datastreams.form.addRow('Position', self.check_live)
        for label, edit in (('Latitude', self.address_lat), ('Longitude', self.address_lon)):
            button = QtWidgets.QPushButton('Datastream')
            button.clicked.connect(lambda _c=False, e=edit: self.choose_address(e))
            row = QtWidgets.QHBoxLayout()
            row.addWidget(edit, 1)
            row.addWidget(button)
            self.datastreams.form.addRow(label, row)
        for label, control in (('Start', self.start), ('End', self.end)):
            self.datastreams.form.addRow(label, control.live_row)
        self.datastreams.setVisible(self.with_live)
        layout.addWidget(self.datastreams)
        layout.addStretch()
        scroll.setWidget(content)
        main_layout.addWidget(scroll)

        self.message = QtWidgets.QLabel(wordWrap=True)
        self.message.setStyleSheet('color: red')
        main_layout.addWidget(self.message)
        buttons = QtWidgets.QHBoxLayout()
        self.cancel_btn = QtWidgets.QPushButton('Cancel')
        self.cancel_btn.clicked.connect(lambda: self.request_close.emit())
        self.save_next_btn = QtWidgets.QPushButton('Save && next')
        self.save_next_btn.setIcon(qtawesome.icon('fa5s.redo-alt'))
        self.save_next_btn.setToolTip('Save the event and continue with a new one with the next number')
        self.save_next_btn.clicked.connect(lambda: self.save(close_after=False))
        self.save_next_btn.setVisible(self.with_live)
        self.save_btn = QtWidgets.QPushButton('Save')
        self.save_btn.setIcon(qtawesome.icon('fa5s.check'))
        self.save_btn.setDefault(True)
        self.save_btn.clicked.connect(lambda: self.save())
        buttons.addStretch()
        for button in (self.cancel_btn, self.save_next_btn, self.save_btn):
            buttons.addWidget(button)
        main_layout.addLayout(buttons)
        for button in self.findChildren(QtWidgets.QPushButton):      # Return in a window saves
            button.setAutoDefault(button is self.save_btn)

    def _fill_libraries(self, suggested):
        current = None if self.new else self.redvypr.library_of(self.config.address)
        current = current or suggested or events.active_library(self.redvypr)
        for path in events.possible_libraries(self.redvypr):
            self.library_box.addItem(self.redvypr.library_label(path), path)
            if same_path(path, current):
                self.library_box.setCurrentIndex(self.library_box.count() - 1)
        if not self.library_box.count():
            self.library_box.addItem(NO_LIBRARY, None)

    # --- fields ---
    def load(self):
        event = self.config
        self.edit_name.setText(event.name or '')
        self.combo_type.setCurrentText(event.eventtype)
        self.edit_num.setValue(event.num)
        self.start.set_time(event.tstart)
        self.end.set_time(event.tend)
        if event.tend is not None and event.tend == event.tstart:
            self.end.set_mode('moment')
        self.edit_comment.setPlainText(event.comment or '')
        self.edit_platform.setText(event.platform or '')
        self.edit_loc.setText(event.location or '')
        self.edit_description.setText(event.description or '')
        if event.location or event.description or event.platform:
            self.more.open()
        self.set_station(event.station)
        self.set_position(event.lat, event.lon)
        self.update_station()

    def set_station(self, name):
        if name and self.station_box.findData(name) < 0:        # removed, or its library is not loaded
            self.station_box.addItem(f'{name} (not known)', name)
        self.station_box.setCurrentIndex(max(self.station_box.findData(name), 0) if name else 0)

    def linked(self, event):
        """The event at the chosen station. The same station as before keeps its position of that time."""
        name = self.station_box.currentData()
        if name == self.config.station:
            return event
        return events.link_station(event, next((s for s in self.stations if s.id == name), None))

    def update_station(self, *_args):
        """Distance to the chosen station. The nearest one can be taken with a button if it is close."""
        position, name = self.position, self.station_box.currentData()
        self.nearest, text = None, ''
        if position is not None:
            distance = events.distance_to_station(self.linked(self.config.model_copy(
                update={'lat': position[0], 'lon': position[1]})))
            if distance is not None:
                text = f'{geodesy.format_distance(distance)} from here'
            nearest, distance = events.nearest_station(self.stations, position)
            if nearest is not None and nearest.id != name:
                if distance <= events.NEAR:
                    self.nearest = nearest
                    self.use_nearest.setText(f'Take {nearest.id}, {geodesy.format_distance(distance)} away')
                elif name is None:
                    text = f'Nearest: {nearest.id}, {geodesy.format_distance(distance)}'
        self.station_text.setText(text)
        self.use_nearest.setVisible(self.nearest is not None)

    def set_position(self, lat=None, lon=None):
        for edit, value, letters in ((self.edit_lat, lat, 'NS'), (self.edit_lon, lon, 'EW')):
            text = '' if value is None else geodesy.format_angle(value, letters, self.position_format)
            self._given[edit] = text, value
            edit.setText(text)

    def _angle(self, edit, axis):
        text, value = self._given.get(edit, ('', None))
        if edit.text() == text:
            return value
        return geodesy.parse_angle(edit.text(), axis) if edit.text().strip() else None

    @property
    def position(self):
        """(lat, lon), None if they are not complete."""
        try:
            lat, lon = self._angle(self.edit_lat, 'lat'), self._angle(self.edit_lon, 'lon')
        except ValueError:
            return None
        return None if lat is None or lon is None else (lat, lon)

    def fields(self) -> dict:
        """The values of the widgets, ValueError if they are not valid."""
        lat, lon = self._angle(self.edit_lat, 'lat'), self._angle(self.edit_lon, 'lon')
        if (lat is None) != (lon is None):
            raise ValueError('A position needs latitude and longitude')
        start, end = self.start.time, self.end.time
        if self.end.mode == 'moment':
            if start is None:
                raise ValueError('An end which is the same as the start needs a start')
            end = start
        if start is not None and end is not None and end < start:
            raise ValueError('The end is before the start')
        fields = {'num': self.edit_num.value(), 'eventtype': self.combo_type.currentText().strip() or 'generic',
                  'lat': lat, 'lon': lon, 'tstart': start, 'tend': end}
        if self.end.mode != 'at':           # the position of the end belongs to an end
            fields.update(lat_end=None, lon_end=None)
        for name, text in (('name', self.edit_name.text()), ('comment', self.edit_comment.toPlainText()),
                           ('platform', self.edit_platform.text()), ('location', self.edit_loc.text()),
                           ('description', self.edit_description.text())):
            fields[name] = text.strip() or None
        return fields

    @property
    def library(self):
        return self.library_box.currentData()

    def save(self, close_after: bool = True):
        """Validates the values and emits the event."""
        try:
            event = self.linked(type(self.config).model_validate({**self.config.model_dump(), **self.fields()}))
        except pydantic.ValidationError as e:
            self.message.setText('; '.join(f"{error['loc'][-1] if error['loc'] else ''}: {error['msg']}" for error in e.errors()))
            return
        except (ValueError, redvypr_items.ItemError) as e:
            self.message.setText(str(e))
            return
        self.message.setText('')
        self.saved.emit(event, self.library)
        if close_after:
            self.request_close.emit()
        else:
            self._prepare_next_event(event)

    def _prepare_next_event(self, saved):
        """A new event with the next number, the other fields as in the last one."""
        number = saved.num + 1
        name = re.sub(rf'(?<!\d)0*{saved.num}$', lambda m: str(number).zfill(len(m.group())), saved.name or '')
        kept = saved.model_dump(exclude={'id', 'uuid', 'tstart', 'tend', 'lat', 'lon', 'lat_end', 'lon_end', 'tcreated', 'tmodified', 'attachments',
                                        'station', 'station_lat', 'station_lon', 'comment'})
        self.config = events.new_event(**{**kept, 'num': number, 'name': name})
        self.new = True
        self.load()
        self.begin_live()
        self.edit_name.setFocus()
        self.edit_name.selectAll()

    # --- values of the datastreams ---
    def begin_live(self):
        """Position and start of a new event follow the datastreams."""
        self.start.set_time(self.start.time or _now())
        self.start.check_live.setChecked(True)
        self.check_live.setChecked(True)

    def _live_position_toggled(self, *_args):
        for edit in (self.edit_lat, self.edit_lon):
            edit.setReadOnly(self.check_live.isChecked())
        self.update_live()

    def live_addresses(self) -> list:
        texts = [e.text() for e in self.address_edits] if self.check_live.isChecked() else []
        texts += [control.address.text() for control in self.times if control.live]
        out = []
        for text in texts:
            try:
                out.append(RedvyprAddress(text))
            except Exception:
                self.message.setText(f'{text} is not an address')
        return out

    def update_live(self, *_args):
        if self.device is not None:
            self.device.set_live_addresses(self, self.live_addresses())

    def stop(self):
        """To be called before the editor is deleted."""
        if self.device is not None:
            self.device.set_live_addresses(self, [])
            try:
                self.device.new_data.disconnect(self.new_data)
            except (TypeError, RuntimeError):       # not connected any more
                pass

    def choose_address(self, edit):
        """Fills an address edit with a datastream."""
        from redvypr.widgets.redvypr_address_widget import RedvyprAddressWidget
        chooser = self._chooser = RedvyprAddressWidget(device=self.device, redvypr=self.redvypr)

        def chosen(address_dict):
            edit.setText(address_dict['datastream_address'].to_address_string())
            self.update_live()
        chooser.apply.connect(chosen)
        chooser.show()

    def new_data(self, data_list):
        for data in data_list:
            if self.check_live.isChecked():
                lat = self._number(self.address_lat.text(), data)
                lon = self._number(self.address_lon.text(), data)
                if lat is not None or lon is not None:
                    old_lat, old_lon = self._given[self.edit_lat][1], self._given[self.edit_lon][1]
                    self.set_position(old_lat if lat is None else lat, old_lon if lon is None else lon)
            for control in self.times:
                if control.live:
                    t = self._value(control.address.text(), data)
                    if isinstance(t, (int, float)) and not isinstance(t, bool) and math.isfinite(t):
                        t = datetime.datetime.fromtimestamp(t, UTC)
                    if isinstance(t, datetime.datetime):
                        control.set_time(t if t.tzinfo is not None else t.replace(tzinfo=UTC))

    @staticmethod
    def _value(address, data):
        """The value of an address in a packet, None if it is not in there."""
        try:
            address = RedvyprAddress(address)
            return address(data) if address.matches(data) else None
        except Exception:
            return None

    @classmethod
    def _number(cls, address, data):
        value = cls._value(address, data)
        try:
            return float(value) if math.isfinite(value) else None
        except (TypeError, ValueError):
            return None


class EventDialog(QtWidgets.QDialog):
    """The form of an event in a window. After exec() the result is in 'event' and 'library'."""

    def __init__(self, event, redvypr, new=False, parent=None, **kwargs):
        super().__init__(parent)
        self.event = self.library = None
        self.setWindowTitle('New event' if new else f'Event {event.name or event.num}')
        self.editor = EventEditor(event, redvypr=redvypr, new=new, **kwargs)
        layout = QtWidgets.QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self.editor)
        self.editor.saved.connect(self._saved)
        self.editor.request_close.connect(self._close)
        self.resize(740, 620)

    def _saved(self, event, library):
        self.event, self.library = event, library

    def _close(self):
        self.editor.stop()
        self.accept() if self.event is not None else self.reject()
