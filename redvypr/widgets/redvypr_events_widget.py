"""
The GUI of the events (redvypr.events), used by the device 'event' and by the map: EventEditor is the form of one
event, EventDialog the form in a window, EventList the table of all events.
"""
import datetime
import logging
import math
import os
import re

import pydantic
import qtawesome
from PyQt6 import QtCore, QtGui, QtWidgets

from redvypr import events, geodesy, measurement_data, stations
from redvypr import items as redvypr_items
from redvypr.live_values import POSITION
from redvypr.redvypr_address import RedvyprAddress
from redvypr.stations import NO_LIBRARY, same_path
from redvypr.widgets.redvypr_items_widget import LIBRARY_FILTER, unload_with_question

logger = logging.getLogger('redvypr.events_widget')
logger.setLevel(logging.INFO)

UTC = datetime.timezone.utc


def _qtime(t) -> QtCore.QDateTime:
    return QtCore.QDateTime.fromSecsSinceEpoch(math.floor(t.timestamp()), QtCore.QTimeZone.utc())


def _now():
    return datetime.datetime.now(UTC)


def started_text(event, source) -> tuple:
    """(message, is it a warning) after the start of a measurement, see events.start_measurement()."""
    if not event.datastreams:
        return f'{event.name} started without datastreams, choose them with Edit ...', True
    names = ', '.join(event.datastreams)
    return f'{event.name} started: {names}' + (f' (as {source})' if source else ''), False


def created_text(event) -> tuple:
    """(message, is it a warning) after 'Event now'."""
    text = f'{event.name} created at {event.tstart:%H:%M:%S} UTC'
    if event.position is None:
        return text + ' without a position', True
    old = (event.values or {}).get(POSITION, {}).get('age', 0) > events.OLD
    return (f'{text}, {events.values_text(event)}' if old else text), old


class MeasurementButtons(QtWidgets.QWidget):
    """Starts a measurement and stops the running one. Of several ones a menu asks which."""
    started = QtCore.pyqtSignal()
    stopped = QtCore.pyqtSignal(object)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.running = []
        self.start = QtWidgets.QPushButton(qtawesome.icon('fa5s.play'), 'Start measurement')
        self.start.setToolTip('Starts a measurement with the datastreams and contacts of the last one. The data are not '
                              'recorded by this, a writer has to run.')
        self.stop = QtWidgets.QPushButton(qtawesome.icon('fa5s.stop', color='#ff8c00'), '')
        self.stop_menu = QtWidgets.QMenu(self)
        self.start.clicked.connect(lambda: self.started.emit())
        self.stop.clicked.connect(self._stop)
        layout = QtWidgets.QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self.start)
        layout.addWidget(self.stop)
        self.timer = QtCore.QTimer(self)
        self.timer.timeout.connect(self._update)
        self.timer.start(1000)
        self._update()

    def set_events(self, found):
        self.running = events.running_measurements(found)
        self._update()

    def _update(self):
        self.stop.setVisible(bool(self.running))
        if len(self.running) == 1:
            event, = self.running
            seconds = max(int((_now() - event.tstart).total_seconds()), 0)
            self.stop.setText(f'Stop {event.name or event.num} ({seconds // 3600}:{seconds // 60 % 60:02d}:{seconds % 60:02d})')
        else:
            self.stop.setText(f'Stop ({len(self.running)}) ...')

    def _stop(self):
        if len(self.running) == 1:
            self.stopped.emit(self.running[0])
            return
        self.stop_menu.clear()
        for event in self.running:
            self.stop_menu.addAction(event.name or str(event.num)).triggered.connect(
                lambda _c=False, e=event: self.stopped.emit(e))
        self.stop_menu.popup(self.stop.mapToGlobal(QtCore.QPoint(0, self.stop.height())))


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


class RowTable(QtWidgets.QWidget):
    """A small table of texts, edited in the cells. add: widget in front of 'Remove'."""

    def __init__(self, titles, *buttons):
        super().__init__()
        self.table = QtWidgets.QTableWidget(0, len(titles))
        self.table.setHorizontalHeaderLabels(titles)
        self.table.horizontalHeader().setSectionResizeMode(QtWidgets.QHeaderView.ResizeMode.Stretch)
        self.table.verticalHeader().hide()
        self.table.setFixedHeight(self.fontMetrics().height() * 9)
        self.remove = QtWidgets.QPushButton('Remove')
        self.remove.clicked.connect(self.remove_selected)
        row = QtWidgets.QHBoxLayout()
        for button in (*buttons, self.remove):
            row.addWidget(button)
        row.addStretch(1)
        layout = QtWidgets.QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self.table)
        layout.addLayout(row)

    def rows(self) -> list:
        """Tuples of the texts, without empty rows."""
        found = [tuple(self.table.item(i, j).text().strip() if self.table.item(i, j) else '' for j in range(self.table.columnCount()))
                 for i in range(self.table.rowCount())]
        return [row for row in found if any(row)]

    def set_rows(self, rows):
        self.table.setRowCount(0)
        for row in rows:
            self.add_row(*row)

    def add_row(self, *texts):
        i = self.table.rowCount()
        self.table.insertRow(i)
        for j in range(self.table.columnCount()):
            self.table.setItem(i, j, QtWidgets.QTableWidgetItem(texts[j] if j < len(texts) else ''))
        self.table.scrollToBottom()

    def remove_selected(self):
        for i in sorted({index.row() for index in self.table.selectedIndexes()}, reverse=True):
            self.table.removeRow(i)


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
        self.live_values = getattr(device, 'live_values', None)     # the chosen datastreams of the device
        self.new, self.with_live = new, device is not None if live is None else live
        self.position_format = position_format
        self.config = event.model_copy()        # changes can be discarded
        self._given = {}                        # position edit -> (text, value): not rounded if not edited
        self.stations = stations.of_redvypr(redvypr) if redvypr is not None else []
        self.events = events.of_redvypr(redvypr) if redvypr is not None else []
        self._loaded = [], []                   # rows of the datastreams and contacts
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
        known = {e.eventtype for e in self.events}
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

        self._setup_measurement()
        layout.addWidget(self.streams_section)
        layout.addWidget(self.contacts_section)
        self.more = Section('More')
        self.edit_platform = QtWidgets.QLineEdit()
        self.edit_platform.setToolTip('e.g. the ship whose position it is')
        self.edit_loc = QtWidgets.QLineEdit()
        self.edit_description = QtWidgets.QLineEdit()
        for label, edit in (('Platform', self.edit_platform), ('Name of the location', self.edit_loc),
                            ('Description', self.edit_description)):
            self.more.form.addRow(label, edit)
        layout.addWidget(self.more)

        self.values_text = QtWidgets.QLabel(wordWrap=True)
        self.values_text.setTextInteractionFlags(QtCore.Qt.TextInteractionFlag.TextSelectableByMouse)
        form.addRow('Values', self.values_text)

        self.datastreams = Section('Values of datastreams', is_open=self.new)
        self.check_live = QtWidgets.QCheckBox('Auto update')
        self.check_live.setToolTip('The position is the one of the datastreams until the event is saved')
        self.address_lat, self.address_lon = QtWidgets.QLineEdit('lat@'), QtWidgets.QLineEdit('lon@')
        self.address_edits = (self.address_lat, self.address_lon)
        if self.live_values is not None and self.live_values.config.has_position:
            self.address_lat.setText(str(self.live_values.config.lat_addr))
            self.address_lon.setText(str(self.live_values.config.lon_addr))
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

    def _setup_measurement(self):
        """The datastreams of a measurement, the events during it and the contacts."""
        self.events_text = QtWidgets.QLabel(wordWrap=True)
        self.form.addRow('Events', self.events_text)
        self.streams_section = Section('Datastreams of the measurement')
        add = QtWidgets.QPushButton('Add ...')
        add.setEnabled(self.redvypr is not None)
        add.clicked.connect(lambda: self._choose(self.add_stream))
        live = QtWidgets.QPushButton('Live values')
        live.setToolTip('Replaces them by the datastreams shown in the device event')
        self.live_streams = {}
        for device in events.live_devices(self.redvypr) if self.redvypr is not None else []:
            self.live_streams = self.live_streams or device.live_values.config.named()
        live.setEnabled(bool(self.live_streams))
        live.clicked.connect(lambda: self.streams.set_rows(self.live_streams.items()))
        self.streams = RowTable(['Name', 'Datastream'], add, live)
        self.streams_section.form.addRow(self.streams)
        self.contacts_section = Section('Contacts')
        new = QtWidgets.QPushButton('New')
        new.clicked.connect(lambda: self.contacts.add_row())
        known = QtWidgets.QPushButton('Known')
        known.setToolTip('The contacts of the other events')
        self.known_menu = QtWidgets.QMenu(self)
        known.setMenu(self.known_menu)
        for contact in sorted({self._contact_row(c) for e in self.events for c in e.contacts or []}):
            self.known_menu.addAction(', '.join(filter(None, contact[:2]))).triggered.connect(
                lambda _c=False, c=contact: self.contacts.add_row(*c))
        known.setEnabled(not self.known_menu.isEmpty())
        self.contacts = RowTable(['Name', 'Role', 'E-mail', 'Phone'], new, known)
        self.contacts_section.form.addRow(self.contacts)
        self.combo_type.currentTextChanged.connect(self._type_changed)

    CONTACT = ('name', 'role', 'email', 'phone')

    @classmethod
    def _contact_row(cls, contact) -> tuple:
        name = events.contact_name(contact)
        contact = contact if isinstance(contact, dict) else {}
        return (name, *(str(contact.get(key) or '') for key in cls.CONTACT[1:]))

    def _type_changed(self, text):
        is_measurement = text.strip() == events.MEASUREMENT
        if is_measurement and self.new and not self.streams.rows():
            datastreams, contacts, _source = events.measurement_defaults(self.events, self.live_streams)
            self.streams.set_rows(datastreams.items())
            if not self.contacts.rows():
                self.contacts.set_rows([self._contact_row(c) for c in contacts or []])
        if is_measurement:
            self.streams_section.open()
        self.streams_section.setVisible(is_measurement or bool(self.streams.rows()))
        found = events.during(self.events, self.config) if is_measurement and not self.new else []
        names = [e.name or str(e.num) for e in found]
        self.events_text.setText(', '.join(names[:10]) + (f' and {len(names) - 10} more' if len(names) > 10 else ''))
        self.form.setRowVisible(self.events_text, bool(names))

    def add_stream(self, address):
        name, used = str(RedvyprAddress(address).datakey or ''), {row[0] for row in self.streams.rows()}
        number, free = 2, name
        while free in used:
            free, number = f'{name} {number}', number + 1
        self.streams.add_row(free, str(address))

    def _measurement_fields(self) -> dict:
        """Datastreams and contacts, ValueError. What was not edited stays as it is."""
        fields = {}
        if self.streams.rows() != self._loaded[0]:
            datastreams = {}
            for name, text in self.streams.rows():
                try:
                    datakey = RedvyprAddress(text).datakey
                except Exception as e:
                    raise ValueError(f'{text} is not an address: {e}') from None
                if not datakey:
                    raise ValueError(f'The datastream {name or text} needs an address with a datakey')
                name = name or str(datakey)
                if name in datastreams:
                    raise ValueError(f'There are two datastreams with the name {name}')
                datastreams[name] = text
            fields['datastreams'] = datastreams or None
        if self.contacts.rows() != self._loaded[1]:
            fields['contacts'] = [{k: v for k, v in zip(self.CONTACT, row) if v} for row in self.contacts.rows()] or None
        return fields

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
        self.values_text.setText(events.values_text(event))
        self.form.setRowVisible(self.values_text, bool(self.values_text.text()))
        self.streams.set_rows([(name, a if isinstance(a, str) else name) for name, a in (event.datastreams or {}).items()])
        self.contacts.set_rows([self._contact_row(c) for c in event.contacts or []])
        self._loaded = self.streams.rows(), self.contacts.rows()
        self.contacts_section.open(bool(event.contacts))
        self._type_changed(event.eventtype)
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
        fields.update(self._measurement_fields())
        if self.new and self.start.live and self.live_values is not None:       # an event of this moment
            fields['values'] = self.live_values.snapshot() or None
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
        kept = saved.model_dump(exclude={'id', 'uuid', 'tstart', 'tend', 'lat', 'lon', 'lat_end', 'lon_end', 'tcreated', 'tmodified', 'attachments', 'values',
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
        def chosen(address):
            edit.setText(address.to_address_string())
            self.update_live()
        self._choose(chosen)

    def _choose(self, function):
        """Opens the choice of a datastream, calls function(address)."""
        from redvypr.widgets.redvypr_address_widget import RedvyprAddressWidget
        chooser = self._chooser = RedvyprAddressWidget(device=self.device, redvypr=self.redvypr)
        chooser.setWindowModality(QtCore.Qt.WindowModality.ApplicationModal)        # also above the form in a dialog
        chooser.apply.connect(lambda chosen: function(chosen['datastream_address']))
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


class EventTableModel(QtCore.QAbstractTableModel):
    COLUMN_MAP = {'num': 'No.', 'name': 'Name', 'eventtype': 'Type', 'station': 'Station', 'tstart': 'Start [UTC]',
                  'tend': 'End [UTC]', 'state': 'State', 'comment': 'Comment', 'values': 'Values', 'measurement': 'Measurement', 'library': 'Library', 'platform': 'Platform',
                  'location': 'Location', 'lat': 'Latitude', 'lon': 'Longitude', 'uuid': 'UUID'}
    HIDDEN = ('platform', 'location', 'lat', 'lon', 'uuid')
    SORT = QtCore.Qt.ItemDataRole.UserRole

    def __init__(self, parent=None):
        super().__init__(parent)
        self.event_list = []
        self.libraries = {}             # address -> name of the library
        self.measurements = {}          # id -> names of the measurements during the event
        self.columns = list(self.COLUMN_MAP)

    def rowCount(self, parent=QtCore.QModelIndex()):
        return 0 if parent.isValid() else len(self.event_list)

    def columnCount(self, parent=QtCore.QModelIndex()):
        return 0 if parent.isValid() else len(self.columns)

    def value(self, event, column):
        if column == 'state':
            return events.event_state(event)
        if column == 'library':
            return self.libraries.get(event.address)
        if column == 'measurement':
            return ', '.join(self.measurements.get(event.id, [])) or None
        if column == 'values':
            return events.values_text(event) or None
        return getattr(event, column, None)

    def data(self, index, role=QtCore.Qt.ItemDataRole.DisplayRole):
        if not index.isValid():
            return None
        value = self.value(self.event_list[index.row()], self.columns[index.column()])
        if role == self.SORT:
            return value.timestamp() if isinstance(value, datetime.datetime) else value
        if role == QtCore.Qt.ItemDataRole.ToolTipRole and self.columns[index.column()] in ('comment', 'values'):
            return value
        if role != QtCore.Qt.ItemDataRole.DisplayRole:
            return None
        if isinstance(value, datetime.datetime):
            return value.astimezone(UTC).strftime('%Y-%m-%d %H:%M')
        if isinstance(value, float):
            return f'{value:.5f}'
        return '' if value is None else ' '.join(str(value).split())

    def headerData(self, section, orientation, role=QtCore.Qt.ItemDataRole.DisplayRole):
        if role == QtCore.Qt.ItemDataRole.DisplayRole and orientation == QtCore.Qt.Orientation.Horizontal:
            return self.COLUMN_MAP[self.columns[section]]
        return None

    def set_events(self, event_list, libraries=None):
        self.beginResetModel()
        self.event_list, self.libraries = list(event_list), dict(libraries or {})
        self.measurements = events.measurements_by_event(self.event_list)
        self.endResetModel()


class _Sorted(QtCore.QSortFilterProxyModel):
    """Sorted by the values, empty ones at the end. The filter finds a text in any column."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.needle = ''
        self.setSortRole(EventTableModel.SORT)

    def set_filter(self, text):
        self.needle = text.strip().lower()
        self.invalidateFilter()

    def lessThan(self, left, right):
        a, b = left.data(EventTableModel.SORT), right.data(EventTableModel.SORT)
        if a is None or b is None:
            return (b is None and a is not None) == (self.sortOrder() == QtCore.Qt.SortOrder.AscendingOrder) and a != b
        return a.lower() < b.lower() if isinstance(a, str) else a < b

    def filterAcceptsRow(self, row, parent):
        model = self.sourceModel()
        return not self.needle or any(
            self.needle in model.data(model.index(row, j)).lower() for j, name in enumerate(model.columns) if name != 'uuid')


class EventList(QtWidgets.QWidget):
    """
    All events, with their libraries. What happens with an event is decided by the functions:
    new(), edit(event), finish(event), show(events) (optional, a button 'Show on the map'), and
    for the libraries read() -> events, active_library() and set_library(path).
    """

    refreshed = QtCore.pyqtSignal(list)     # the events have changed

    def __init__(self, redvypr, new, edit, finish=None, show=None, read=None, active_library=None, set_library=None,
                 parent=None):
        super().__init__(parent)
        self.redvypr = redvypr
        self.edit = edit
        self.finish = finish or (lambda event: events.finish(redvypr, event))
        self.read = read or (lambda: events.of_redvypr(redvypr))
        self.active_library = active_library or (lambda: events.active_library(redvypr))
        self._set_library = set_library or (lambda path: events.choose_library(redvypr, path))
        self._dirty, self._library_state = False, None
        self.filter = QtWidgets.QLineEdit(placeholderText='Filter (name, type, station, state, comment, library ...)',
                                          clearButtonEnabled=True)
        self.model = EventTableModel(self)
        self.proxy = _Sorted(self)
        self.proxy.setSourceModel(self.model)
        self.filter.textChanged.connect(self.proxy.set_filter)
        self.table = QtWidgets.QTableView()
        self.table.setModel(self.proxy)
        self.table.setSortingEnabled(True)
        self.table.sortByColumn(self.model.columns.index('tstart'), QtCore.Qt.SortOrder.AscendingOrder)
        self.table.setSelectionBehavior(QtWidgets.QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setAlternatingRowColors(True)
        self.table.verticalHeader().hide()
        header = self.table.horizontalHeader()
        header.setStretchLastSection(True)
        header.setToolTip('Right click: choose the columns')
        for widget in (self.table, header):
            widget.setContextMenuPolicy(QtCore.Qt.ContextMenuPolicy.CustomContextMenu)
            widget.customContextMenuRequested.connect(lambda _pos: self.column_menu().exec(QtGui.QCursor.pos()))
        for name in self.model.HIDDEN:
            self.table.setColumnHidden(self.model.columns.index(name), True)
        self.table.doubleClicked.connect(lambda index: self.edit(self._event(index)))
        self.table.selectionModel().selectionChanged.connect(self._selection_changed)
        self.proxy.modelReset.connect(self._selection_changed)
        self.buttons = {}
        row = QtWidgets.QHBoxLayout()
        functions = [('New ...', 'fa5s.plus-circle', new), ('Edit ...', 'fa5s.edit', lambda: self.edit(self.selected()[0])),
                     ('End event', 'fa5s.stop-circle', self.finish_selected),
                     ('Data ...', 'fa5s.database', self.show_data), ('Remove', 'fa5s.trash-alt', self.remove_selected)]
        if show is not None:
            functions.insert(1, ('Show on the map', 'fa5s.map-marker-alt', lambda: show(self.selected())))
        for name, icon, function in functions:
            button = self.buttons[name] = QtWidgets.QPushButton(qtawesome.icon(icon), name)
            button.clicked.connect(lambda _c=False, f=function: f())
            row.addWidget(button)
        self.buttons['Data ...'].setToolTip('Recorded data of a measurement: check and export')
        row.addStretch(1)
        library_row = QtWidgets.QHBoxLayout()
        self.library_box = QtWidgets.QComboBox()
        self.library_box.setToolTip('Library into which new events are saved')
        self.library_box.activated.connect(lambda _i: self.set_library(self.library_box.currentData()))
        library_row.addWidget(QtWidgets.QLabel('Library of new events'))
        library_row.addWidget(self.library_box, 1)
        self.library_buttons = {}
        for name, function in (('Database ...', self.use_database_dialog), ('New ...', self.create_library_dialog), ('Load ...', self.load_library_dialog),
                               ('Save', self.save_libraries), ('Unload', self.unload_library)):
            button = self.library_buttons[name] = QtWidgets.QPushButton(name)
            button.clicked.connect(lambda _c=False, f=function: f())
            library_row.addWidget(button)
        self.library_buttons['Database ...'].setToolTip(
            'Save the events into the SQLite database, together with the data')
        layout = QtWidgets.QVBoxLayout(self)
        layout.addWidget(self.filter)
        layout.addWidget(self.table)
        layout.addLayout(row)
        layout.addLayout(library_row)
        self.refresh()
        self.table.resizeColumnsToContents()
        self._selection_changed()
        self.redvypr.metadata_changed_signal.connect(self._metadata_changed)
        self.refresh_timer = QtCore.QTimer(self)
        self.refresh_timer.timeout.connect(self._refresh_if_changed)
        self.refresh_timer.start(1000)

    def stop(self):
        self.refresh_timer.stop()
        try:
            self.redvypr.metadata_changed_signal.disconnect(self._metadata_changed)
        except (TypeError, RuntimeError):       # not connected any more
            pass

    # --- events ---
    def _event(self, index):
        return self.model.event_list[self.proxy.mapToSource(index).row()]

    def selected(self) -> list:
        return [self._event(i) for i in self.table.selectionModel().selectedRows()]

    def select(self, ids):
        """Selects the events with these ids."""
        selection = self.table.selectionModel()
        selection.clearSelection()
        mode = QtCore.QItemSelectionModel.SelectionFlag.Select | QtCore.QItemSelectionModel.SelectionFlag.Rows
        for i in range(self.proxy.rowCount()):
            index = self.proxy.index(i, 0)
            if self._event(index).id in ids:
                selection.select(index, mode)

    def show_event(self, event):
        """Selects an event and scrolls to it."""
        self.select({event.id})
        index = next(iter(self.table.selectionModel().selectedRows()), None)
        if index is not None:
            self.table.scrollTo(index)

    def _selection_changed(self, *_args):
        found = self.selected()
        self.buttons['Edit ...'].setEnabled(len(found) == 1)
        self.buttons['End event'].setEnabled(any(e.running for e in found))
        self.buttons['Data ...'].setEnabled(len(found) == 1 and measurement_data.has_period(found[0]))
        self.buttons['Remove'].setEnabled(bool(found))
        if 'Show on the map' in self.buttons:
            self.buttons['Show on the map'].setEnabled(any(e.position is not None for e in found))

    def finish_selected(self):
        for event in self.selected():
            if event.running:
                self.finish(event)
        self.refresh()

    def show_data(self):
        """The recorded data of the selected measurement, in a window of its own."""
        from redvypr.widgets.redvypr_measurement_data_widget import show_data
        return show_data(self.redvypr, self.selected()[0], self)

    def remove_selected(self):
        if remove_with_question(self, self.redvypr, self.selected()):
            self.refresh()

    def column_menu(self):
        """The menu which shows and hides columns."""
        menu = QtWidgets.QMenu(self)
        for i, name in enumerate(self.model.columns):
            action = menu.addAction(self.model.COLUMN_MAP[name])
            action.setCheckable(True)
            action.setChecked(not self.table.isColumnHidden(i))
            action.toggled.connect(lambda on, i=i: self.table.setColumnHidden(i, not on))
        return menu

    def _metadata_changed(self):
        self._dirty = True

    def _refresh_if_changed(self):
        if self._dirty:
            self.refresh()
        elif self.isVisible():
            self.update_libraries()         # e.g. saved in the Metadata window

    def refresh(self):
        """Reads the events, the selection stays."""
        self._dirty = False
        found = self.read()
        paths = {e.address: self.redvypr.library_of(e.address) for e in found}
        if None in paths.values() and self.redvypr.metadata_libraries:      # where they will be saved
            assigned = self.redvypr.entry_libraries()
            paths = {address: path or assigned.get(address) for address, path in paths.items()}
        labels = {path: self.redvypr.library_label(path) for path in set(paths.values()) if path}
        libraries = {address: labels.get(path) for address, path in paths.items()}
        if (found, libraries) != (self.model.event_list, self.model.libraries):
            selected = {e.id for e in self.selected()}
            self.model.set_events(found, libraries)
            self.select(selected)
            self.refreshed.emit(found)
        self.update_libraries()

    # --- libraries ---
    def update_libraries(self):
        r = self.redvypr
        found, active = events.libraries(r), self.active_library()
        if active is not None and active not in found:      # a general one without events
            found.append(active)
        changes = [len(r.library_unsaved_of(p)) for p in found]
        state = [r.library_label(p) + (f' ({n} not saved)' if n else '') for p, n in zip(found, changes)], found, active
        if state != self._library_state:
            self._library_state = state
            self.library_box.clear()
            for label, path in zip(state[0], found):
                self.library_box.addItem(label, path)
            if not found:
                self.library_box.addItem(NO_LIBRARY, None)
            self.library_box.setCurrentIndex(max(self.library_box.findData(active), 0))
            self.library_buttons['Unload'].setEnabled(bool(found))
        self.library_buttons['Save'].setEnabled(any(changes))

    def set_library(self, path):
        self._set_library(path)
        self.update_libraries()

    def _folder(self) -> str:
        active = self.active_library()
        return os.path.dirname(active) if active else ''

    def create_library(self, path):
        """Creates a library for events. The events which are in no library are saved into it."""
        path = events.create_library(self.redvypr, path)
        self.set_library(path)
        self.refresh()
        return path

    def create_library_dialog(self):
        path, _filter = QtWidgets.QFileDialog.getSaveFileName(
            self, 'New event library', os.path.join(self._folder(), 'events.yaml'), 'YAML (*.yaml)',
            options=QtWidgets.QFileDialog.Option.DontConfirmOverwrite)
        if path:
            try:
                self.create_library(path if path.lower().endswith(('.yaml', '.yml')) else path + '.yaml')
            except FileExistsError:
                QtWidgets.QMessageBox.warning(self, 'New event library', f'{path} exists already. Load it, or choose '
                                              'another name.')
            except OSError as e:
                QtWidgets.QMessageBox.critical(self, 'New event library', str(e))

    def use_database_dialog(self):
        from redvypr.widgets.redvypr_event_database_widget import EventDatabaseDialog
        if EventDatabaseDialog(self.redvypr, self).exec():
            self.set_library(events.active_library(self.redvypr))
            self.refresh()

    def load_library(self, path):
        self.redvypr.load_metadata_library(path)
        if any(same_path(path, p) for p in events.libraries(self.redvypr)):
            self.set_library(path)
        self.refresh()

    def load_library_dialog(self):
        path, _filter = QtWidgets.QFileDialog.getOpenFileName(self, 'Load event library', self._folder(), LIBRARY_FILTER)
        if path:
            try:
                self.load_library(path)
            except Exception as e:
                logger.warning(f'{path} not loaded', exc_info=True)
                QtWidgets.QMessageBox.critical(self, 'Load event library', f'{path} is not loaded: {e}')

    def save_libraries(self):
        """Saves all libraries with changed events."""
        r = self.redvypr
        for path in [self.library_box.itemData(i) for i in range(self.library_box.count())]:
            if path and r.library_unsaved_of(path):
                try:
                    r.save_metadata_library(path)
                except Exception as e:
                    logger.warning(f'{path} not saved', exc_info=True)
                    QtWidgets.QMessageBox.critical(self, 'Event library', f'{path} is not saved: {e}')
        self.refresh()

    def unload_library(self):
        path = self.library_box.currentData()
        if path and unload_with_question(self, self.redvypr, path):
            self.refresh()


def remove_with_question(parent, redvypr, found) -> bool:
    """Removes events after a question. False if they stay."""
    if not found:
        return False
    text = f'the event {found[0].name or found[0].num}' if len(found) == 1 else f'{len(found)} events'
    if QtWidgets.QMessageBox.question(parent, 'Remove events', f'Remove {text} with the history?') != \
            QtWidgets.QMessageBox.StandardButton.Yes:
        return False
    for event in found:
        redvypr.remove_item(event.ref)
    return True
