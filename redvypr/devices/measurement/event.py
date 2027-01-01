import datetime
import os
from PyQt6 import QtWidgets, QtCore, QtGui
import logging
import sys

from redvypr.device import RedvyprDeviceCustomConfig, RedvyprDevice
from redvypr.widgets.standard_device_widgets import RedvyprdevicewidgetStartonly
from redvypr.widgets.redvypr_events_widget import EventEditor
from redvypr.redvypr_datadict import check_for_command
from redvypr.widgets.redvypr_items_widget import LIBRARY_FILTER, unload_with_question
from .event_definitions import EventBaseConfig
import pydantic
import typing
import qtawesome
from redvypr import events, stations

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
        """Opens the form of an event in a new tab."""
        if new:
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

        editor = EventEditor(event_to_edit, redvypr=self.device.redvypr, device=self.device, new=new)

        # Signale verbinden
        editor.saved.connect(self.save_event)
        editor.request_close.connect(lambda: self.close_active_editor_tab(editor))

        # Icon und Titel festlegen
        icon = qtawesome.icon('fa5s.plus-circle' if new else 'fa5s.edit')
        title = "New Event" if new else f"Edit: {event_to_edit.name}"

        # Tab hinzufügen und darauf fokussieren
        new_tab_index = self.tabs.addTab(editor, icon, title)
        self.tabs.setCurrentIndex(new_tab_index)

    def save_event(self, event, library=None):
        """Writes a new or changed event into the metadata."""
        events.save(self.device.redvypr, event, library)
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




