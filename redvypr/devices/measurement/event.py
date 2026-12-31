import datetime
import math
from PyQt6 import QtWidgets, QtCore, QtGui
import logging
import sys

import redvypr.metadata
from redvypr.device import RedvyprDeviceCustomConfig, RedvyprDevice
from redvypr.widgets.standard_device_widgets import RedvyprdevicewidgetStartonly, RedvyprdevicewidgetSimple
from redvypr.widgets.redvypr_metadata_widget import MetadataWidget
from redvypr.widgets.redvypr_address_widget import RedvyprAddressWidget, RedvyprMultipleAddressesWidget
from redvypr.redvypr_datadict import check_for_command
from .event_definitions import EventBaseConfig, DatastreamBaseConfig
import pydantic
import typing
import qtawesome
import uuid
import re
from redvypr import geodesy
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
    events: typing.List[EventBaseConfig] = pydantic.Field(default_factory=list)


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

    def create_address_string_from_event(self, event):
        address_str = f"@i:event__{event.uuid} and d:event_metadata"
        return address_str
    def add_event_to_metadata(self, event):
        funcname = __name__ + '.add_event_to_metadata()'
        print(f"{funcname}")
        #print(f"Measurement:{measurement}")
        address_str = self.create_address_string_from_event(event)
        meta_address = RedvyprAddress(address_str)
        meta_address_str = meta_address.to_address_string()
        metadata = event.model_dump()
        #print("Adding metadata",metadata)
        self.redvypr.set_metadata(meta_address_str, metadata=metadata)
        # Try to remove the measurement metadata entries in all datastreams
        self.redvypr.rem_metadata("@", metadata_keys=[meta_address_str], mode="matches")
        for addr_datastream, metadata_datastream in metadata["datastreams"].items():
            print(f"Adding metadata to datastream {addr_datastream}")
            #print("Metadata",metadata_datastream)
            #metadata_datastream_submit = {meta_address_str:metadata_datastream}
            # Do not send the whole metadata, but a link to the metadata
            metadata_datastream_submit = {meta_address_str:f'["datastreams"][{addr_datastream}]'}
            #print("Adding",metadata_datastream_submit)
            self.redvypr.set_metadata(addr_datastream,metadata=metadata_datastream_submit)

    def load_events_from_metadata(self):
        """
        Retrieves all event metadata from redvypr and reconstructs Event objects.
        Returns a list of validated event objects.
        """
        funcname = __name__ + '.load_events_from_metadata()'
        print(f"{funcname}")

        # 1. Define the search pattern based on your address string logic
        # We look for anything starting with 'event__' and containing 'event_metadata'
        search_pattern = "@d:event_metadata"

        # 2. Fetch all matching metadata from redvypr
        # This returns a dict: {address_string: metadata_dict}
        all_metadata = redvypr.get_metadata(search_pattern)

        events = []

        if not all_metadata:
            print("No events found in metadata.")
            return events

        for addr_str, metadata_content in all_metadata.items():
            try:
                # 3. Reconstruct the object via Pydantic
                # Since you saved it using model_dump(), model_validate() is the safest way back
                # Replace 'EventBaseConfig' with your actual Pydantic model class name
                event_obj = EventBaseConfig.model_validate(metadata_content)
                events.append(event_obj)
                print(f"Successfully loaded event: {event_obj.uuid}")

            except Exception as e:
                print(f"Error validating event metadata at {addr_str}: {e}")

        return events

    def rem_event_from_metadata(self, event):
        funcname = __name__ + '.rem_measurement_from_metadata()'
        print(f"{funcname}")
        address_str = self.create_address_string_from_event(event)
        # Delete the whole entry
        print(f"Deleting metadata entry for event:{address_str}")
        self.redvypr.rem_metadata(address_str, metadata_keys=[], constraint_entries=[])
        for addr_datastream, metadata_datastream in event.datastreams.items():
            self.redvypr.rem_metadata(addr_datastream, metadata_keys=[address_str])


class EventTableModel(QtCore.QAbstractTableModel):
    # Map für interne Feldnamen zu Anzeigenamen
    COLUMN_MAP = {
        "num": "Num",
        "eventtype": "Type",
        "name": "Name",
        "tstart": "Start Time",
        "tend": "End Time",
        "location": "Location",
        "uuid": "UUID",
        "lon": "Longitude",
        "lat": "Latitude"
    }

    def __init__(self, events: typing.List[EventBaseConfig]):
        super().__init__()
        self.event_list = events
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
        return str(val)

    def headerData(self, section, orientation, role):
        if role == QtCore.Qt.ItemDataRole.DisplayRole and orientation == QtCore.Qt.Orientation.Horizontal:
            return self.COLUMN_MAP[self._all_columns[section]]
        return None

    def refresh(self):
        self.layoutChanged.emit()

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
        self.step.setFixedWidth(60)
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

    def __init__(self, config: EventBaseConfig, parent=None, device=None, new=False):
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
        self.combo_type.addItems(EventBaseConfig.default_event_types)
        self.edit_num = QtWidgets.QSpinBox(minimum=0, maximum=99999)
        self.edit_description = QtWidgets.QLineEdit()
        self.base_form.addRow('Event Name:', self.edit_name)
        self.base_form.addRow('Event Type:', self.combo_type)
        self.base_form.addRow('Event Number:', self.edit_num)
        self.base_form.addRow('Description:', self.edit_description)
        self.layout.addWidget(base_group)

        self.time_sec, time_content = self.create_section('Time & Duration', checked=True)
        form = QtWidgets.QFormLayout(time_content)
        self.start = TimeControl(self.choose_address)
        self.end = TimeControl(self.choose_address)
        self.times = (self.start, self.end)
        form.addRow('Start:', self.start)
        form.addRow('End:', self.end)
        self.layout.addWidget(self.time_sec)

        self.loc_sec, loc_content = self.create_section('Location & Coordinates', checked=True)
        self.location_form = form = QtWidgets.QFormLayout(loc_content)
        self.edit_loc = QtWidgets.QLineEdit()
        self.edit_lat = QtWidgets.QLineEdit(placeholderText='54.5083 or 54 30.5 N, empty: unknown')
        self.edit_lon = QtWidgets.QLineEdit(placeholderText='12.25 or 12 15 E, empty: unknown')
        self.check_live = QtWidgets.QCheckBox('Auto update')
        self.check_live.setToolTip('The position is the one of the datastreams until the event is saved')
        self.address_lat, self.address_lon = QtWidgets.QLineEdit('lat@'), QtWidgets.QLineEdit('lon@')
        self.address_edits = (self.address_lat, self.address_lon)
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
        self.edit_name.setText(self.config.name)
        self.combo_type.setCurrentText(self.config.eventtype)
        self.edit_num.setValue(self.config.num)
        self.edit_description.setText(self.config.description or '')
        self.start.set_time(self.config.tstart)
        self.end.set_time(self.config.tend)
        self.edit_loc.setText(self.config.location or '')
        self.set_position(self.config.lat, self.config.lon)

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
        return {'name': self.edit_name.text(), 'eventtype': self.combo_type.currentText(), 'num': self.edit_num.value(),
                'description': self.edit_description.text().strip() or None, 'tstart': start, 'tend': end,
                'location': self.edit_loc.text().strip() or None, 'lat': lat, 'lon': lon}

    def save_to_config(self, close_after: bool = True):
        """Validates the values and emits the event."""
        try:
            values = {**self.config.model_dump(), **self.fields(), 'tmodified': datetime.datetime.now(datetime.timezone.utc)}
            event = type(self.config).model_validate(values)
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
        name = re.sub(rf'(?<!\d)0*{saved.num}$', lambda m: str(number).zfill(len(m.group())), saved.name)
        self.config = saved.model_copy(update={
            'uuid': str(uuid.uuid4()), 'num': number, 'name': name, 'tstart': None, 'tend': None, 'lat': None, 'lon': None,
            'tcreated': datetime.datetime.now(datetime.timezone.utc), 'tmodified': None})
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

        #self.redvypr.metadata_changed_signal.connect(self.check_for_remote_measurements)


    def setup_event_list_dashboard(self):
        container = QtWidgets.QWidget()
        layout = QtWidgets.QVBoxLayout(container)

        m_group = QtWidgets.QGroupBox("Event Management")
        m_lay = QtWidgets.QVBoxLayout(m_group)

        # Tabelle und Model initialisieren
        self.event_table = QtWidgets.QTableView()
        # Wir nutzen die Liste direkt aus der custom_config
        self.event_model = EventTableModel(self.custom_config.events)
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

        sync_btn = QtWidgets.QPushButton(" Sync to Metadata")
        sync_btn.setIcon(qtawesome.icon('fa5s.sync'))
        sync_btn.setToolTip("Upload all local events to Redvypr metadata")
        sync_btn.clicked.connect(self.sync_events_to_remote)

        load_btn = QtWidgets.QPushButton(" Load from Metadata")
        load_btn.setIcon(qtawesome.icon('fa5s.cloud-download-alt'))
        load_btn.setToolTip("Fetch all events from Redvypr metadata")
        load_btn.clicked.connect(self.load_events_from_remote)

        btn_lay.addWidget(sync_btn)
        btn_lay.addWidget(load_btn)
        btn_lay.addWidget(add_m_btn)
        btn_lay.addWidget(rem_m_btn)

        m_lay.addWidget(self.event_table)
        m_lay.addLayout(btn_lay)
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

    def remove_measurement(self):
        indices = self.event_table.selectionModel().selectedRows()
        if not indices:
            return

        # Von hinten löschen, damit die Indices stabil bleiben
        for index in sorted(indices, reverse=True):
            del self.custom_config.events[index.row()]

        self.event_model.refresh()

    def sync_events_to_remote(self):
        """Push all local events from custom_config to the Redvypr metadata store."""
        if not self.custom_config.events:
            QtWidgets.QMessageBox.information(self, "Sync", "No local events to sync.")
            return

        reply = QtWidgets.QMessageBox.question(
            self, "Sync Metadata",
            f"Do you want sync {len(self.custom_config.events)} events to metadata?",
            QtWidgets.QMessageBox.StandardButton.Yes | QtWidgets.QMessageBox.StandardButton.No
        )

        if reply == QtWidgets.QMessageBox.StandardButton.Yes:
            try:
                for event in self.custom_config.events:
                    # Calling the method we defined in the Device class earlier
                    self.device.add_event_to_metadata(event)
                QtWidgets.QMessageBox.information(self, "Success",
                                                  "Metadata sync complete.")
            except Exception as e:
                QtWidgets.QMessageBox.critical(self, "Error", f"Sync failed: {e}")

    def load_events_from_remote(self):
        """Fetch events from Redvypr metadata and merge them into the local list."""
        try:
            # Using the 'load' method from the Device class
            remote_events = self.device.load_events_from_metadata()

            if not remote_events:
                QtWidgets.QMessageBox.information(self, "Load",
                                                  "No events found in metadata")
                return

            # Avoid duplicates by checking UUIDs
            local_uuids = [e.uuid for e in self.custom_config.events]
            new_count = 0

            for r_event in remote_events:
                if r_event.uuid not in local_uuids:
                    self.custom_config.events.append(r_event)
                    new_count += 1
                else:
                    # Optional: Update existing local event with remote data
                    idx = local_uuids.index(r_event.uuid)
                    self.custom_config.events[idx] = r_event

            if new_count > 0 or remote_events:
                self.event_model.refresh()
                QtWidgets.QMessageBox.information(
                    self, "Load Complete",
                    f"Loaded {len(remote_events)} events ({new_count} were new)."
                )

        except Exception as e:
            QtWidgets.QMessageBox.critical(self, "Error",
                                           f"Failed to load metadata: {e}")

    # --- Measurement Logic ---

    def open_event_widget(self, new=False):
        """Öffnet den EventConfigEditor in einem neuen Tab."""
        if new:
            # Erstelle ein neues Event-Objekt mit Standardwerten
            # Wir berechnen die nächste Nummer basierend auf der Liste
            next_num = max([e.num for e in self.custom_config.events],
                           default=0) + 1
            event_to_edit = EventBaseConfig(
                name=f"New Event {next_num}",
                num=next_num,
                tcreated=datetime.datetime.now(datetime.timezone.utc)
            )
        else:
            # Bestehendes Event aus der Auswahl holen
            index = self.event_table.currentIndex()
            if not index.isValid():
                QtWidgets.QMessageBox.information(self, "Selection",
                                                  "Please select an event to edit.")
                return
            event_to_edit = self.custom_config.events[index.row()]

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

    def on_event_config_updated(self, updated_config):
        """Replaces the event with the same uuid, or adds a new one."""
        events = self.custom_config.events
        for i, event in enumerate(events):
            if event.uuid == updated_config.uuid:
                events[i] = updated_config
                break
        else:
            events.append(updated_config)

        # Tabelle im Haupt-Tab aktualisieren
        self.event_model.refresh()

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




