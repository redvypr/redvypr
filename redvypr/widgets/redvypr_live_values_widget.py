"""
The panel of the device 'event' with the latest values of its datastreams (redvypr.live_values) and the button
'Event now'.
"""
import time

import qtawesome
from PyQt6 import QtCore, QtGui, QtWidgets

from redvypr import events, geodesy
from redvypr.live_values import POSITION, find_positions, format_value
from redvypr.redvypr_address import RedvyprAddress
from redvypr.widgets.redvypr_events_widget import MeasurementButtons


def format_age(seconds) -> str:
    return f'{max(seconds, 0):.0f} s' if seconds < 60 else geodesy.format_duration(seconds)


class LiveValuesPanel(QtWidgets.QWidget):
    """device: has live_values, update_live(), redvypr and custom_config (live, now_type)."""
    create = QtCore.pyqtSignal()        # 'Event now'
    NAME, VALUE, AGE, ADDRESS = range(4)

    def __init__(self, device, parent=None):
        super().__init__(parent)
        self.device, self.redvypr = device, device.redvypr
        self.values, self.config = device.live_values, device.custom_config.live
        self.now_button = QtWidgets.QPushButton(qtawesome.icon('fa5s.bolt'), 'Event now')
        self.now_button.setToolTip('Saves an event with the time, the position and the values of this moment')
        font = self.now_button.font()
        font.setBold(True)
        self.now_button.setFont(font)
        self.now_button.setMinimumHeight(36)
        self.now_button.clicked.connect(lambda: self.create.emit())
        self.type_box = QtWidgets.QComboBox(editable=True)
        known = {e.eventtype for e in events.of_redvypr(self.redvypr)}
        self.type_box.addItems(sorted(({t for t in known if t} | set(events.EVENT_TYPES)) - {events.MEASUREMENT}))
        self.type_box.setCurrentText(device.custom_config.now_type)
        self.type_box.currentTextChanged.connect(self._type_changed)
        self.message = QtWidgets.QLabel(wordWrap=True)
        row = QtWidgets.QHBoxLayout()
        row.addWidget(self.now_button)
        row.addWidget(QtWidgets.QLabel('Type'))
        row.addWidget(self.type_box)
        self.measurement = MeasurementButtons()
        row.addWidget(self.measurement)
        row.addStretch(1)

        self.table = QtWidgets.QTableWidget(0, 4)
        self.table.setHorizontalHeaderLabels(['Name', 'Value', 'Age', 'Datastream'])
        self.table.verticalHeader().hide()
        self.table.verticalHeader().setDefaultSectionSize(self.fontMetrics().height() + 8)
        self.table.horizontalHeader().setStretchLastSection(True)
        self.table.setSelectionBehavior(QtWidgets.QAbstractItemView.SelectionBehavior.SelectRows)
        for column, width in ((self.NAME, 140), (self.VALUE, 210), (self.AGE, 70)):
            self.table.setColumnWidth(column, width)
        self.table.itemChanged.connect(self._item_changed)
        self.table.itemSelectionChanged.connect(self._selection_changed)
        self.position_button = QtWidgets.QPushButton(qtawesome.icon('fa5s.map-marker-alt'), 'Position')
        self.position_menu = QtWidgets.QMenu(self)
        self.position_menu.aboutToShow.connect(self.fill_position_menu)
        self.position_button.setMenu(self.position_menu)
        self.add_button = QtWidgets.QPushButton(qtawesome.icon('fa5s.plus'), 'Add datastream ...')
        self.add_button.clicked.connect(lambda: self.choose(self.add_stream))
        self.remove_button = QtWidgets.QPushButton(qtawesome.icon('fa5s.minus'), 'Remove datastream')
        self.remove_button.clicked.connect(self.remove_selected)
        buttons = QtWidgets.QHBoxLayout()
        for button in (self.position_button, self.add_button, self.remove_button):
            buttons.addWidget(button)
        buttons.addWidget(self.message, 1)
        layout = QtWidgets.QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addLayout(row)
        layout.addWidget(self.table)
        layout.addLayout(buttons)
        self.rebuild()
        self.timer = QtCore.QTimer(self)
        self.timer.timeout.connect(self.update_values)
        self.timer.start(500)

    def _type_changed(self, text):
        self.device.custom_config.now_type = text.strip() or 'generic'

    def show_message(self, text, warning=False):
        self.message.setStyleSheet('color: #c0392b' if warning else '')
        self.message.setText(text)

    # --- datastreams ---
    def changed(self):
        """After a change of the datastreams."""
        self.rebuild()
        self.device.update_live()

    def choose(self, function):
        """Opens the choice of a datastream, calls function(address)."""
        from redvypr.widgets.redvypr_address_widget import RedvyprAddressWidget
        self.chooser = RedvyprAddressWidget(device=self.device, redvypr=self.redvypr)
        self.chooser.apply.connect(lambda chosen: function(chosen['datastream_address']))
        self.chooser.show()

    def add_stream(self, address):
        if self.config.add(address) is None:
            self.show_message(f'{address} is not added: it is in the list or has no datakey', warning=True)
        else:
            self.changed()

    def set_position(self, lat='', lon=''):
        """The addresses of latitude and longitude, empty: no position."""
        self.config.lat_addr, self.config.lon_addr = RedvyprAddress(lat), RedvyprAddress(lon)
        self.changed()

    def fill_position_menu(self):
        menu, config = self.position_menu, self.config
        menu.clear()
        found = find_positions(self.redvypr.get_datastreams())
        for name, lat, lon in found:
            action = menu.addAction(name)
            action.setCheckable(True)
            action.setChecked((lat, lon) == (str(config.lat_addr), str(config.lon_addr)))
            action.triggered.connect(lambda _c=False, a=(lat, lon): self.set_position(*a))
        if not found:
            menu.addAction('No position found in the data').setEnabled(False)
        menu.addSeparator()
        menu.addAction('Choose latitude ...').triggered.connect(
            lambda _c=False: self.choose(lambda a: self.set_position(a, config.lon_addr)))
        menu.addAction('Choose longitude ...').triggered.connect(
            lambda _c=False: self.choose(lambda a: self.set_position(config.lat_addr, a)))
        menu.addAction('No position').triggered.connect(lambda _c=False: self.set_position())

    def _selected_streams(self) -> list:
        rows = {index.row() for index in self.table.selectionModel().selectedRows()}
        return [self.config.streams[row - 1] for row in sorted(rows) if row > 0]

    def remove_selected(self):
        gone = self._selected_streams()
        self.config.streams[:] = [s for s in self.config.streams if not any(s is g for g in gone)]
        self.changed()

    def _selection_changed(self):
        self.remove_button.setEnabled(bool(self._selected_streams()))

    def _item_changed(self, item):
        """A name was edited."""
        if item.column() == self.NAME and item.row() > 0:
            stream = self.config.streams[item.row() - 1]
            stream.name = self.config.free_name(item.text().strip() or str(stream.address.datakey), but=stream)
            self._set(item.row(), self.NAME, stream.name)

    # --- table: the position in the first row, then the other datastreams ---
    def rebuild(self):
        config, blocker = self.config, QtCore.QSignalBlocker(self.table)
        addresses = ', '.join(str(a) for a in (config.lat_addr, config.lon_addr) if a.datakey)
        rows = [(POSITION, addresses)] + [(s.name, str(s.address)) for s in config.streams]
        self.table.clearSelection()
        self.table.setRowCount(len(rows))
        for i, (name, address) in enumerate(rows):
            for column in range(4):
                item = QtWidgets.QTableWidgetItem()
                flags = QtCore.Qt.ItemFlag.ItemIsEnabled | QtCore.Qt.ItemFlag.ItemIsSelectable
                if column == self.NAME and i > 0:
                    flags |= QtCore.Qt.ItemFlag.ItemIsEditable
                    item.setToolTip('Double click: change the name')
                item.setFlags(flags)
                self.table.setItem(i, column, item)
            self._set(i, self.NAME, name)
            self._set(i, self.ADDRESS, address)
        header, row = self.table.horizontalHeader().sizeHint().height() + 6, self.table.rowHeight(0)
        self.table.setMinimumHeight(header + min(len(rows), 3) * row)
        self.table.setMaximumHeight(header + len(rows) * row)
        del blocker
        self._selection_changed()
        self.update_values()

    def _set(self, row, column, text, old=False):
        item = self.table.item(row, column)
        blocker = QtCore.QSignalBlocker(self.table)
        if item.text() != text:
            item.setText(text)
        item.setForeground(QtGui.QBrush(QtGui.QColor('gray')) if old else QtGui.QBrush())
        del blocker
        self.table.viewport().update()

    def update_values(self):
        """Values and ages, old ones are grey."""
        config, now = self.config, time.time()
        position, t = self.values.position()
        if position is not None:
            text = geodesy.format_position(*position)
        else:
            text = 'waiting for data' if config.has_position else 'not chosen'
        rows = [(text, t)]
        for stream in config.streams:
            value, t = self.values.value(stream.address)
            rows.append(('waiting for data' if value is None else format_value(value, self.values.unit(stream.address)), t))
        stopped = bool(config.addresses()) and not self.device.thread_running()
        for i, (text, t) in enumerate(rows):
            old = t is None or now - t > events.OLD
            self._set(i, self.VALUE, 'stopped' if t is None and stopped else text, old)
            self._set(i, self.AGE, '' if t is None else format_age(now - t), old)
