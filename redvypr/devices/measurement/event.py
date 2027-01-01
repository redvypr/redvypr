import datetime
import math
import os
from PyQt6 import QtWidgets, QtCore, QtGui
import logging
import sys

from redvypr.device import RedvyprDeviceCustomConfig, RedvyprDevice
from redvypr.widgets.standard_device_widgets import RedvyprdevicewidgetStartonly
from redvypr.widgets.redvypr_address_widget import RedvyprAddressWidget
from redvypr.redvypr_datadict import check_for_command
from redvypr.widgets.redvypr_items_widget import LIBRARY_FILTER, unload_with_question
from .event_definitions import EventBaseConfig
import pydantic
import typing
import qtawesome
import re
from redvypr import events, geodesy, stations
from redvypr.redvypr_address import RedvyprAddress

logging.basicConfig(stream=sys.stderr)
logger = logging.getLogger('redvypr.device.event')
logger.setLevel(logging.INFO)

redvypr_devicemodule = True

class DeviceBaseConfig(pydantic.BaseModel):
    publishes: bool = False
    subscribes: bool = True
    description: str = 'A device to create/edit/delete events like measurements, stations or notes, which are saved as metadata objects'


class DeviceCustomConfig(RedvyprDeviceCustomConfig):
    events: typing.List[EventBaseConfig] = pydantic.Field(
        default_factory=list, description='Copies of the events which are not in a library file')
    event_library: typing.Optional[str] = pydantic.Field(default=None, description='Library into which new events are saved')


def start(device_info, config=None, dataqueue=None, datainqueue=None, statusqueue=None):
    funcname = __name__ + '.start():'
    logger.debug(funcname)
    # print('Config',config)
    pdconfig = DeviceCustomConfig.model_validate(config)
    while True:
        try:
            data = datainqueue.get()
        except:
            data = None
        if (data is not None):
            command = check_for_command(data, thread_uuid=device_info['thread_uuid'])
            logger.debug('Got a command: {:s}'.format(str(data)))
            if (command == 'stop'):
                logger.debug('Command is for me: {:s}'.format(str(command)))
                break

        dataqueue.put(data)


class Device(RedvyprDevice):
    """
    A measurement device
    """
    def __init__(self, **kwargs):
        """
        """
        funcname = __name__ + '.__init__()'
        super(Device, self).__init__(**kwargs)
        self._live = {}         # editor -> addresses it needs

    def set_live_addresses(self, owner, addresses):
        """Subscribes to the addresses all open editors need, the thread runs only as long as there are some."""
        before = {str(a) for wanted in self._live.values() for a in wanted}
        self._live.pop(owner, None)
        if addresses:
            self._live[owner] = list(addresses)
        wanted = {str(a): a for needed in self._live.values() for a in needed}
        if set(wanted) != before:
            self.unsubscribe_all()
            for address in wanted.values():
                self.subscribe_address(address)
        if wanted and not self.thread_running():
            self.thread_start()
        elif not wanted and self.thread_running():
            self.thread_stop()

    # --- the events are items of the metadata (redvypr.events) ---
    def take_over_config_events(self):
        """
        Writes the events of the configuration into the metadata, with the time of their last change: a newer
        state in the metadata stays.
        """
        known = {e.id: e for e in events.of_redvypr(self.redvypr)}
        for config in self.custom_config.events:
            try:
                event = events.from_config(config)
            except ValueError:
                logger.warning(f'Event {config.name} ({config.uuid}) is not valid', exc_info=True)
                continue
            old = known.get(event.id)
            if old is None or (event.tmodified and old.tmodified and event.tmodified > old.tmodified):
                t = event.tmodified or event.tcreated or event.tstart or datetime.datetime.now(datetime.timezone.utc)
                self.redvypr.add_items([event], valid_from=t, library=events.active_library(self.redvypr))

    def list_events(self) -> list:
        """The events of the metadata. The ones which are not in a library file are also kept in the configuration."""
        found = events.of_redvypr(self.redvypr)
        unsaved = set(self.redvypr.library_unsaved())
        self.custom_config.events[:] = [EventBaseConfig.model_validate(e.model_dump(exclude_none=True))
                                        for e in found if e.address in unsaved or self.redvypr.library_of(e.address) is None]
        return found


class EventTableModel(QtCore.QAbstractTableModel):
    # Map für interne Feldnamen zu Anzeigenamen
    COLUMN_MAP = {
        "num": "Num",
        "eventtype": "Type",
        "name": "Name",
        "station": "Station",
        "tstart": "Start Time",
        "tend": "End Time",
        "location": "Location",
        "uuid": "UUID",
        "lon": "Longitude",
        "lat": "Latitude"
    }

    def __init__(self, event_list=()):
        super().__init__()
        self.event_list = list(event_list)
        self._all_columns = list(self.COLUMN_MAP.keys())

    def rowCount(self, parent=QtCore.QModelIndex()):
        return len(self.event_list)

    def columnCount(self, parent=QtCore.QModelIndex()):
        return len(self._all_columns)

    def data(self, index, role=QtCore.Qt.ItemDataRole.DisplayRole):
        if not index.isValid() or role != QtCore.Qt.ItemDataRole.DisplayRole:
            return None

        event = self.event_list[index.row()]
        col_key = self._all_columns[index.column()]

        val = getattr(event, col_key, None)

        if isinstance(val, datetime.datetime):
            return val.strftime('%Y-%m-%d %H:%M')
        if val is None:
            return ""
        if isinstance(val, float):
            return f'{val:.5f}'
        return str(val)

    def headerData(self, section, orientation, role):
        if role == QtCore.Qt.ItemDataRole.DisplayRole and orientation == QtCore.Qt.Orientation.Horizontal:
            return self.COLUMN_MAP[self._all_columns[section]]
        return None

    def set_events(self, event_list):
        self.beginResetModel()
        self.event_list = list(event_list)
        self.endResetModel()

def to_qdatetime(t: datetime.datetime) -> QtCore.QDateTime:
    return QtCore.QDateTime.fromSecsSinceEpoch(math.floor(t.timestamp()), QtCore.Qt.TimeSpec.UTC)


class TimeControl(QtWidgets.QWidget):
    """A time (UTC) or none, set by hand or by a datastream."""
    changed = QtCore.pyqtSignal()
    live_changed = QtCore.pyqtSignal()
    UNITS = {'s': 1, 'min': 60, 'h': 3600, 'days': 86400}

    def __init__(self, choose_address, parent=None):
        super().__init__(parent)
        self._given = None              # the time as it was set, with the fractions of the second
        self.check_use = QtWidgets.QCheckBox('Use')
        self.edit = QtWidgets.QDateTimeEdit(calendarPopup=True)
        self.edit.setTimeSpec(QtCore.Qt.TimeSpec.UTC)
        self.edit.setDisplayFormat("yyyy-MM-dd HH:mm:ss 'UTC'")
        self.step = QtWidgets.QDoubleSpinBox(minimum=0, maximum=9999, value=10)
        self.step.setFixedWidth(100)
        self.unit = QtWidgets.QComboBox()
        self.unit.addItems(list(self.UNITS))
        self.earlier, self.later = QtWidgets.QPushButton('-'), QtWidgets.QPushButton('+')
        self.now = QtWidgets.QPushButton('Now')
        self.check_live = QtWidgets.QCheckBox('Auto update')
        self.check_live.setToolTip('The time is the one of the datastream until the event is saved')
        self.address = QtWidgets.QLineEdit('t@')
        self.choose = QtWidgets.QPushButton('Datastream')
        layout = QtWidgets.QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(4)
        for widget in (self.check_use, self.step, self.unit, self.earlier, self.later, self.edit, self.now,
                       self.check_live, self.address, self.choose):
            layout.addWidget(widget)
        self.earlier.clicked.connect(lambda: self._shift(-1))
        self.later.clicked.connect(lambda: self._shift(1))
        self.now.clicked.connect(lambda: self.set_time(datetime.datetime.now(datetime.timezone.utc)))
        self.choose.clicked.connect(lambda: choose_address(self.address))
        self.check_use.toggled.connect(self._use_toggled)
        self.check_live.toggled.connect(self._live_toggled)
        self.address.editingFinished.connect(self.live_changed)
        self.edit.dateTimeChanged.connect(lambda _t: self.changed.emit())
        self._enable()

    @property
    def live(self) -> bool:
        return self.check_use.isChecked() and self.check_live.isChecked()

    @property
    def time(self) -> typing.Optional[datetime.datetime]:
        if not self.check_use.isChecked():
            return None
        if self._given is not None and to_qdatetime(self._given) == self.edit.dateTime():
            return self._given
        return datetime.datetime.fromtimestamp(self.edit.dateTime().toSecsSinceEpoch(), datetime.timezone.utc)

    def set_time(self, t: typing.Optional[datetime.datetime]):
        """None: no time."""
        self.check_use.setChecked(t is not None)
        if t is not None:
            self._given = t
            self.edit.setDateTime(to_qdatetime(t))

    def _shift(self, sign):
        self.edit.setDateTime(self.edit.dateTime().addSecs(int(sign * self.step.value() * self.UNITS[self.unit.currentText()])))

    def _use_toggled(self, on):
        if on and self._given is None:      # not the year 2000
            self.set_time(datetime.datetime.now(datetime.timezone.utc))
        if not on:
            self.check_live.setChecked(False)
        self._enable()
        self.changed.emit()

    def _live_toggled(self, _on):
        self._enable()
        self.live_changed.emit()

    def _enable(self):
        use, live = self.check_use.isChecked(), self.check_live.isChecked()
        for widget in (self.step, self.unit, self.earlier, self.later, self.edit, self.now):
            widget.setEnabled(use and not live)
        for widget in (self.check_live, self.address, self.choose):
            widget.setEnabled(use)


class EventConfigEditor(QtWidgets.QWidget):
    """
    The fields of an event. Only a new event takes position and start from the datastreams by itself,
    an existing one keeps its values until 'Auto update' is switched on.
    """
    config_updated = QtCore.pyqtSignal(object)
    request_close = QtCore.pyqtSignal()

    def __init__(self, config: events.Event, parent=None, device=None, new=False):
        super().__init__(parent)
        self.device = device
        self.new = new
        self.config = config.model_copy()       # changes can be discarded
        self._given = {}                        # position edit -> (text, value): not rounded if not edited
        self.setup_ui()
        self.load_config_into_ui()
        for control in self.times:
            control.live_changed.connect(self.update_live)
        self.check_live.toggled.connect(self._live_position_toggled)
        for edit in self.address_edits:
            edit.editingFinished.connect(self.update_live)
        if self.device is not None:
            self.device.new_data.connect(self.new_data)
        if new:
            self.begin_live()
        self._live_position_toggled()

    def setup_ui(self):
        self.main_layout = QtWidgets.QVBoxLayout(self)
        scroll = QtWidgets.QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QtWidgets.QFrame.Shape.NoFrame)
        content = QtWidgets.QWidget()
        self.layout = QtWidgets.QVBoxLayout(content)

        base_group = QtWidgets.QGroupBox('Basic Event Metadata')
        self.base_form = QtWidgets.QFormLayout(base_group)
        self.edit_name = QtWidgets.QLineEdit()
        self.combo_type = QtWidgets.QComboBox(editable=True)
        self.combo_type.addItems(events.EVENT_TYPES)
        self.edit_num = QtWidgets.QSpinBox(minimum=0, maximum=99999)
        self.edit_description = QtWidgets.QLineEdit()
        self.base_form.addRow('Event Name:', self.edit_name)
        self.base_form.addRow('Event Type:', self.combo_type)
        self.base_form.addRow('Event Number:', self.edit_num)
        self.base_form.addRow('Description:', self.edit_description)
        self.layout.addWidget(base_group)

        self.time_sec, time_content = self.create_section('Time && Duration', checked=True)
        form = QtWidgets.QFormLayout(time_content)
        self.start = TimeControl(self.choose_address)
        self.end = TimeControl(self.choose_address)
        self.times = (self.start, self.end)
        form.addRow('Start:', self.start)
        form.addRow('End:', self.end)
        self.layout.addWidget(self.time_sec)

        self.stations = stations.of_redvypr(self.device.redvypr) if self.device is not None else []
        self.station_box = QtWidgets.QComboBox()
        self.station_box.addItem('', None)
        for station in self.stations:
            self.station_box.addItem(station.id, station.id)
        self.station_box.currentIndexChanged.connect(self.update_station)
        self.use_nearest = QtWidgets.QPushButton('Use the nearest')
        self.use_nearest.clicked.connect(lambda: self.set_station(self.nearest.id))
        self.nearest = None
        self.station_text = QtWidgets.QLabel()

        self.loc_sec, loc_content = self.create_section('Location && Coordinates', checked=True)
        self.location_form = form = QtWidgets.QFormLayout(loc_content)
        self.edit_loc = QtWidgets.QLineEdit()
        self.edit_lat = QtWidgets.QLineEdit(placeholderText='54.5083 or 54 30.5 N, empty: unknown')
        self.edit_lon = QtWidgets.QLineEdit(placeholderText='12.25 or 12 15 E, empty: unknown')
        for edit in (self.edit_lat, self.edit_lon):
            edit.textChanged.connect(self.update_station)
        self.check_live = QtWidgets.QCheckBox('Auto update')
        self.check_live.setToolTip('The position is the one of the datastreams until the event is saved')
        self.address_lat, self.address_lon = QtWidgets.QLineEdit('lat@'), QtWidgets.QLineEdit('lon@')
        self.address_edits = (self.address_lat, self.address_lon)
        row = QtWidgets.QHBoxLayout()
        row.addWidget(self.station_box, 1)
        row.addWidget(self.station_text, 1)
        row.addWidget(self.use_nearest)
        form.addRow('Station:', row)
        form.addRow('Location Label:', self.edit_loc)
        form.addRow('Latitude:', self.edit_lat)
        form.addRow('Longitude:', self.edit_lon)
        form.addRow('', self.check_live)
        for label, edit in (('Datastream latitude:', self.address_lat), ('Datastream longitude:', self.address_lon)):
            row = QtWidgets.QHBoxLayout()
            button = QtWidgets.QPushButton('Datastream')
            button.clicked.connect(lambda _c=False, e=edit: self.choose_address(e))
            row.addWidget(edit, 1)
            row.addWidget(button)
            form.addRow(label, row)
        self.layout.addWidget(self.loc_sec)

        self.layout.addStretch()
        scroll.setWidget(content)
        self.main_layout.addWidget(scroll)

        self.message = QtWidgets.QLabel(wordWrap=True)
        self.message.setStyleSheet('color: red')
        self.main_layout.addWidget(self.message)
        buttons = QtWidgets.QHBoxLayout()
        self.save_next_btn = QtWidgets.QPushButton('Apply && Next')
        self.save_next_btn.setIcon(qtawesome.icon('fa5s.redo-alt'))
        self.save_next_btn.setToolTip('Save the event and continue with a new one with the next number')
        self.save_next_btn.clicked.connect(lambda: self.save_to_config(close_after=False))
        self.save_btn = QtWidgets.QPushButton('Apply && Save Event')
        self.save_btn.setIcon(qtawesome.icon('fa5s.check'))
        self.save_btn.setStyleSheet('font-weight: bold;')
        self.save_btn.clicked.connect(lambda: self.save_to_config(close_after=True))
        buttons.addStretch()
        buttons.addWidget(self.save_next_btn)
        buttons.addWidget(self.save_btn)
        self.main_layout.addLayout(buttons)

    def create_section(self, title: str, checked: bool = False):
        """A group box whose content is hidden if it is not checked."""
        group = QtWidgets.QGroupBox(title)
        group.setCheckable(True)
        group.setChecked(checked)
        layout = QtWidgets.QVBoxLayout(group)
        content = QtWidgets.QWidget()
        content.setVisible(checked)
        layout.addWidget(content)
        group.toggled.connect(content.setVisible)
        return group, content

    # --- fields ---
    def load_config_into_ui(self):
        self.edit_name.setText(self.config.name or '')
        self.combo_type.setCurrentText(self.config.eventtype)
        self.edit_num.setValue(self.config.num)
        self.edit_description.setText(self.config.description or '')
        self.start.set_time(self.config.tstart)
        self.end.set_time(self.config.tend)
        self.edit_loc.setText(self.config.location or '')
        self.set_station(self.config.station)
        self.set_position(self.config.lat, self.config.lon)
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
        """Distance to the chosen station, and the suggestion of the nearest one."""
        position, name = self.position, self.station_box.currentData()
        self.nearest, text = None, ''
        if position is not None:
            distance = events.distance_to_station(self.linked(self.config.model_copy(
                update={'lat': position[0], 'lon': position[1]})))
            if distance is not None:
                text = f'{geodesy.format_distance(distance)} from here'
            self.nearest, distance = events.nearest_station(self.stations, position)
            if self.nearest is not None and self.nearest.id == name:
                self.nearest = None
            if self.nearest is not None:
                text += (', nearest: ' if text else 'Nearest: ') + f'{self.nearest.id}, {geodesy.format_distance(distance)}'
        self.station_text.setText(text)
        self.use_nearest.setEnabled(self.nearest is not None)

    def set_position(self, lat=None, lon=None):
        for edit, value in ((self.edit_lat, lat), (self.edit_lon, lon)):
            edit.setText('' if value is None else f'{value:.6f}')
            self._given[edit] = edit.text(), value

    def _angle(self, edit, axis):
        text, value = self._given.get(edit, ('', None))
        if edit.text() == text:
            return value
        return geodesy.parse_angle(edit.text(), axis) if edit.text().strip() else None

    @property
    def position(self) -> typing.Optional[tuple]:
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
        if start is not None and end is not None and end < start:
            raise ValueError('The end is before the start')
        return {'name': self.edit_name.text().strip() or None, 'eventtype': self.combo_type.currentText(), 'num': self.edit_num.value(),
                'description': self.edit_description.text().strip() or None, 'tstart': start, 'tend': end,
                'location': self.edit_loc.text().strip() or None, 'lat': lat, 'lon': lon}

    def save_to_config(self, close_after: bool = True):
        """Validates the values and emits the event."""
        try:
            values = {**self.config.model_dump(), **self.fields()}
            event = self.linked(type(self.config).model_validate(values))
        except ValueError as e:         # also the ValidationError of pydantic
            self.message.setText(str(e))
            return
        self.message.setText('')
        self.config_updated.emit(event)
        if close_after:
            self.request_close.emit()
        else:
            self._prepare_next_event(event)

    def _prepare_next_event(self, saved):
        """A new event with the next number, the other fields as in the last one."""
        number = saved.num + 1
        name = re.sub(rf'(?<!\d)0*{saved.num}$', lambda m: str(number).zfill(len(m.group())), saved.name or '')
        kept = saved.model_dump(exclude={'id', 'uuid', 'tstart', 'tend', 'lat', 'lon', 'lat_end', 'lon_end', 'tcreated', 'tmodified', 'attachments',
                                        'station', 'station_lat', 'station_lon'})
        self.config = events.new_event(**{**kept, 'num': number, 'name': name})
        self.new = True
        self.load_config_into_ui()
        self.begin_live()
        self.edit_name.setFocus()
        self.edit_name.selectAll()

    # --- values of the datastreams ---
    def begin_live(self):
        """Position and start of a new event follow the datastreams."""
        self.start.set_time(self.start.time or datetime.datetime.now(datetime.timezone.utc))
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
        chooser = self._chooser = RedvyprAddressWidget(device=self.device, redvypr=self.device.redvypr)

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
                        t = datetime.datetime.fromtimestamp(t, datetime.timezone.utc)
                    if isinstance(t, datetime.datetime):
                        control.set_time(t if t.tzinfo is not None else t.replace(tzinfo=datetime.timezone.utc))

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


#
#
#
# Redvypr device
#
#
#
class RedvyprDeviceWidget(RedvyprdevicewidgetStartonly):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # Access the central configuration
        self.custom_config = self.device.custom_config

        # Clean up existing UI from the inherited class
        self.statustimer.stop()
        if self.layout is not None:
            while self.layout.count():
                item = self.layout.takeAt(0)
                if item.widget():
                    item.widget().deleteLater()

        # Initialize Main Tab Widget
        self.tabs = QtWidgets.QTabWidget()
        self.tabs.setTabsClosable(True)
        self.tabs.tabCloseRequested.connect(self.close_tab)
        self.layout.addWidget(self.tabs)

        # Setup Permanent Dashboard Tabs
        self.setup_event_list_dashboard()  # Permanent Tab 0

        self._dirty, self._library_state = False, None
        self.device.take_over_config_events()
        self.refresh()
        self.device.redvypr.metadata_changed_signal.connect(self._metadata_changed)
        self.refresh_timer = QtCore.QTimer(self)
        self.refresh_timer.timeout.connect(self._refresh_if_changed)
        self.refresh_timer.start(1000)


    def setup_event_list_dashboard(self):
        container = QtWidgets.QWidget()
        layout = QtWidgets.QVBoxLayout(container)

        m_group = QtWidgets.QGroupBox("Event Management")
        m_lay = QtWidgets.QVBoxLayout(m_group)

        # Tabelle und Model initialisieren
        self.event_table = QtWidgets.QTableView()
        self.event_model = EventTableModel()
        self.event_table.setModel(self.event_model)

        # Header-Kontextmenü für Spalten-Sichtbarkeit
        header = self.event_table.horizontalHeader()
        header.setContextMenuPolicy(QtCore.Qt.ContextMenuPolicy.CustomContextMenu)
        header.customContextMenuRequested.connect(self.show_column_menu)
        # Also in the table
        self.event_table.setContextMenuPolicy(
            QtCore.Qt.ContextMenuPolicy.CustomContextMenu)
        self.event_table.customContextMenuRequested.connect(
            self.show_table_context_menu)

        # Standardmäßig einige Spalten verstecken (z.B. UUID)
        self.hide_column_by_name("uuid")

        # UI Optimierung
        self.event_table.setSelectionBehavior(
            QtWidgets.QAbstractItemView.SelectionBehavior.SelectRows)
        self.event_table.horizontalHeader().setSectionResizeMode(
            QtWidgets.QHeaderView.ResizeMode.Stretch)
        self.event_table.setAlternatingRowColors(True)

        self.event_table.doubleClicked.connect(
            lambda: self.open_event_widget(new=False))

        btn_lay = QtWidgets.QHBoxLayout()
        add_m_btn = QtWidgets.QPushButton(" Add Event")
        add_m_btn.setIcon(qtawesome.icon('fa5s.plus-circle'))
        add_m_btn.clicked.connect(lambda: self.open_event_widget(new=True))

        rem_m_btn = QtWidgets.QPushButton(" Remove Selected")
        rem_m_btn.setIcon(qtawesome.icon('fa5s.trash-alt'))
        rem_m_btn.clicked.connect(self.remove_measurement)

        btn_lay.addWidget(add_m_btn)
        btn_lay.addWidget(rem_m_btn)

        m_lay.addWidget(self.event_table)
        m_lay.addLayout(btn_lay)
        library_lay = QtWidgets.QHBoxLayout()
        self.library_box = QtWidgets.QComboBox()
        self.library_box.setToolTip('Library into which new events are saved')
        self.library_box.activated.connect(lambda _i: self.set_library(self.library_box.currentData()))
        library_lay.addWidget(QtWidgets.QLabel('Library of new events'))
        library_lay.addWidget(self.library_box, 1)
        self.library_buttons = {}
        for name, function in (('New ...', self.create_library_dialog), ('Load ...', self.load_library_dialog),
                               ('Save', self.save_libraries), ('Unload', self.unload_library)):
            button = self.library_buttons[name] = QtWidgets.QPushButton(name)
            button.clicked.connect(lambda _c=False, f=function: f())
            library_lay.addWidget(button)
        m_lay.addLayout(library_lay)
        layout.addWidget(m_group)

        self.tabs.addTab(container, qtawesome.icon('fa5s.layer-group'), "Events")

    def show_table_context_menu(self, pos):
        self.show_column_menu(pos)
    def show_column_menu(self, pos):
        """Erzeugt ein Menü zum Ein/Ausblenden von Spalten."""
        menu = QtWidgets.QMenu(self)
        model = self.event_model

        for i, col_key in enumerate(model._all_columns):
            action = QtGui.QAction(model.COLUMN_MAP[col_key], menu)
            action.setCheckable(True)
            # Prüfen, ob die Spalte aktuell sichtbar ist
            action.setChecked(not self.event_table.isColumnHidden(i))

            # Lambda mit i=i fixiert den aktuellen Wert von i in der Schleife
            action.toggled.connect(
                lambda checked, idx=i: self.event_table.setColumnHidden(idx,
                                                                        not checked))
            menu.addAction(action)

        menu.exec(self.event_table.horizontalHeader().mapToGlobal(pos))

    def hide_column_by_name(self, name):
        """Hilfsfunktion zum Verstecken über den Feldnamen."""
        if name in self.event_model._all_columns:
            idx = self.event_model._all_columns.index(name)
            self.event_table.setColumnHidden(idx, True)

    def selected_events(self) -> list:
        return [self.event_model.event_list[i.row()] for i in self.event_table.selectionModel().selectedRows()]

    def remove_measurement(self):
        found = self.selected_events()
        if not found:
            return
        text = f'event {found[0].name or found[0].num}' if len(found) == 1 else f'{len(found)} events'
        if QtWidgets.QMessageBox.question(self, 'Remove events', f'Remove {text} with the history?') == \
                QtWidgets.QMessageBox.StandardButton.Yes:
            for event in found:
                self.device.redvypr.remove_item(event.ref)
            self.refresh()

    # --- events and libraries ---
    def _metadata_changed(self):
        self._dirty = True

    def _refresh_if_changed(self):
        if self._dirty:
            self.refresh()
        elif self.isVisible():
            self.update_libraries()         # e.g. saved in the Metadata window

    def refresh(self):
        """Reads the events of the metadata, the selection stays."""
        self._dirty = False
        found = self.device.list_events()
        if [e.model_dump() for e in found] != [e.model_dump() for e in self.event_model.event_list]:
            selected = {e.id for e in self.selected_events()}
            self.event_model.set_events(found)
            mode = QtCore.QItemSelectionModel.SelectionFlag.Select | QtCore.QItemSelectionModel.SelectionFlag.Rows
            for i, event in enumerate(found):
                if event.id in selected:
                    self.event_table.selectionModel().select(self.event_model.index(i, 0), mode)
        self.update_libraries()

    def update_libraries(self):
        r = self.device.redvypr
        found, active = events.libraries(r), events.active_library(r)
        if active is not None and active not in found:        # one without events, chosen on a map
            found.append(active)
        changes = [len(r.library_unsaved_of(p)) for p in found]
        state = [r.library_label(p) + (f' ({n} not saved)' if n else '') for p, n in zip(found, changes)], found, active
        if state != self._library_state:
            self._library_state = state
            self.library_box.clear()
            for label, path in zip(state[0], found):
                self.library_box.addItem(label, path)
            if not found:
                self.library_box.addItem('no library, only in the configuration', None)
            self.library_box.setCurrentIndex(max(self.library_box.findData(active), 0))
            self.library_buttons['Unload'].setEnabled(bool(found))
        self.library_buttons['Save'].setEnabled(any(changes))

    def set_library(self, path):
        self.custom_config.event_library = path
        events.choose_library(self.device.redvypr, path)        # also for the maps
        self.update_libraries()

    def _folder(self) -> str:
        active = events.active_library(self.device.redvypr)
        return os.path.dirname(active) if active else ''

    def create_library(self, path):
        """Creates a library for events. The events which are in no library are saved into it."""
        r = self.device.redvypr
        free = [e.address for e in events.of_redvypr(r) if r.library_of(e.address) is None]
        path = events.create_library(r, path)
        if free:
            r.set_entries_library(free, path)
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

    def load_library(self, path):
        self.device.redvypr.load_metadata_library(path)
        if any(stations.same_path(path, p) for p in events.libraries(self.device.redvypr)):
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
        r = self.device.redvypr
        for path in events.libraries(r):
            if r.library_unsaved_of(path):
                try:
                    r.save_metadata_library(path)
                except Exception as e:
                    logger.warning(f'{path} not saved', exc_info=True)
                    QtWidgets.QMessageBox.critical(self, 'Event library', f'{path} is not saved: {e}')
        self.refresh()

    def unload_library(self):
        path = self.library_box.currentData()
        if path and unload_with_question(self, self.device.redvypr, path):
            self.refresh()

    # --- Measurement Logic ---

    def open_event_widget(self, new=False):
        """Öffnet den EventConfigEditor in einem neuen Tab."""
        if new:
            # Erstelle ein neues Event-Objekt mit Standardwerten
            # Wir berechnen die nächste Nummer basierend auf der Liste
            next_num = events.next_number(self.event_model.event_list)
            event_to_edit = events.new_event(name=f"New Event {next_num}", num=next_num)
        else:
            # Bestehendes Event aus der Auswahl holen
            index = self.event_table.currentIndex()
            if not index.isValid():
                QtWidgets.QMessageBox.information(self, "Selection",
                                                  "Please select an event to edit.")
                return
            event_to_edit = self.event_model.event_list[index.row()]

        # Den Editor instanziieren (wir nutzen die Klasse von vorhin)
        editor = EventConfigEditor(config=event_to_edit, device=self.device, new=new)

        # Signale verbinden
        editor.config_updated.connect(
            self.on_event_config_updated)
        editor.request_close.connect(lambda: self.close_active_editor_tab(editor))

        # Icon und Titel festlegen
        icon = qtawesome.icon('fa5s.plus-circle' if new else 'fa5s.edit')
        title = "New Event" if new else f"Edit: {event_to_edit.name}"

        # Tab hinzufügen und darauf fokussieren
        new_tab_index = self.tabs.addTab(editor, icon, title)
        self.tabs.setCurrentIndex(new_tab_index)

    def on_event_config_updated(self, event):
        """Writes a new or changed event into the metadata."""
        events.add(self.device.redvypr, event)
        self.refresh()

    def close_active_editor_tab(self, widget):
        """Schließt den Tab, der das spezifische Widget enthält."""
        index = self.tabs.indexOf(widget)
        if index != -1:
            self.tabs.removeTab(index)
            widget.stop()
            widget.deleteLater()

    def close_tab(self, index):
        """Handler für das 'X' am Tab-Header."""
        # Tab 0 (Event Liste) sollte permanent bleiben
        if index == 0:
            return

        widget = self.tabs.widget(index)
        if widget:
            self.tabs.removeTab(index)
            widget.stop()
            widget.deleteLater()




