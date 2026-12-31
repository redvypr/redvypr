"""
Table of the latest values of datastreams: one row per datastream (of any number of devices)
with value, unit, age and source, optionally the previous values beside them.
"""
import collections
import datetime
import logging
import time
import typing

import pydantic
from PyQt6 import QtCore, QtGui, QtWidgets

from redvypr.redvypr_address import RedvyprAddress
from redvypr.redvypr_datadict import RedvyprDatadict, check_for_command

logger = logging.getLogger('redvypr.device.TablePlotWidget')
logger.setLevel(logging.INFO)

ISO8601 = 'ISO8601'
FIXED_COLUMNS = ('Datakey', 'Value', 'Unit', 'Age', 'Device')
VALUE, UNIT, AGE = 1, 2, 3


class ConfigTablePlot(pydantic.BaseModel):
    type: typing.Literal['TablePlot'] = pydantic.Field(default='TablePlot')
    datastreams: typing.List[RedvyprAddress] = pydantic.Field(
        default=[], description='The datastreams to show, none: all data the device receives')
    formats: typing.Dict[str, str] = pydantic.Field(
        default={}, description="Format of a value, e.g. '{:.2f}' or ISO8601; key: datakey or "
                                "datakey @ d:'device'")
    history: int = pydantic.Field(default=0, ge=0, le=100, description='Number of previous values shown')
    expansion_level: int = pydantic.Field(default=100, description='The level of expansion of the datakeys')
    ignore_command_packets: bool = pydantic.Field(default=True, description='Ignore command packets')
    ignore_metadata_packets: bool = pydantic.Field(default=True, description='Ignore metadata packets')
    show_unit: bool = pydantic.Field(default=True, description='Show the unit')


class _Row:
    def __init__(self, datakey, device, stream):
        self.datakey = datakey
        self.device = device
        self.stream = stream                    # RedvyprAddress of the datastream
        self.header = {}                        # _redvypr of its last packet
        self.values = collections.deque(maxlen=101)     # newest first
        self.received = 0.0

    @property
    def name(self) -> str:
        """Key of the format of this row."""
        return f"{self.datakey} @ d:'{self.device}'"


class TablePlotWidget(QtWidgets.QWidget):
    def __init__(self, *args, config=None, redvypr_device=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.config = config if config is not None else ConfigTablePlot()
        self.device = redvypr_device
        self.redvypr = None if redvypr_device is None else redvypr_device.redvypr
        self.rows = {}                  # key of a datastream -> _Row, in the order of the table
        self._subscribed = []           # addresses this table has subscribed itself
        self.layout = QtWidgets.QVBoxLayout(self)
        self.hint = QtWidgets.QLabel('Right click: add datastreams. Without a selection all data '
                                     'the device receives is shown.')
        self.hint.setWordWrap(True)
        self.table = QtWidgets.QTableWidget()
        self.table.verticalHeader().setVisible(False)
        self.table.setEditTriggers(QtWidgets.QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QtWidgets.QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setContextMenuPolicy(QtCore.Qt.ContextMenuPolicy.CustomContextMenu)
        self.table.customContextMenuRequested.connect(self.show_context_menu)
        self.layout.addWidget(self.hint)
        self.layout.addWidget(self.table)
        self.age_timer = QtCore.QTimer(self)
        self.age_timer.timeout.connect(self.update_ages)
        self.age_timer.start(1000)
        self.apply_config()

    # --- configuration ---
    def apply_config(self):
        """Subscribes the datastreams of the configuration and starts an empty table."""
        self._subscribe()
        self.reset_table()

    def _subscribe(self):
        """Subscribes what is configured; only subscriptions made here are removed again, so the
        ones of the user and of other widgets of the device stay."""
        if self.device is None:
            return
        wanted = list(self.config.datastreams)
        for address in list(self._subscribed):
            if address not in wanted:
                self.device.unsubscribe_address(address)
                self._subscribed.remove(address)
        for address in wanted:
            if address not in self.device.subscribed_addresses:
                self.device.subscribe_address(address)
                self._subscribed.append(address)

    def unsubscribe(self):
        """Removes the subscriptions of this table (it is closed)."""
        for address in self._subscribed:
            self.device.unsubscribe_address(address)
        self._subscribed = []

    def set_datastreams(self, addresses):
        unique = []
        for address in (RedvyprAddress(a) for a in addresses):
            if address not in unique:
                unique.append(address)
        self.config.datastreams = unique
        self.apply_config()

    def reset_table(self):
        self.rows = {}
        history = self.config.history
        labels = list(FIXED_COLUMNS) + [f'-{n}' for n in range(1, history + 1)]
        self.table.clear()
        self.table.setRowCount(0)
        self.table.setColumnCount(len(labels))
        self.table.setHorizontalHeaderLabels(labels)
        self.table.setColumnHidden(UNIT, not self.config.show_unit)
        self.hint.setVisible(True)

    # --- data ---
    def _streams_of(self, rdata) -> list:
        """[(datakey, datastream address)] of a packet which are to be shown."""
        level = self.config.expansion_level
        everything = rdata.datakeys(None, expand=level, return_type='list')
        present = set(everything)
        selected = self.config.datastreams
        if not selected:
            keys = [(k, None) for k in everything]
        else:
            keys = []
            for address in selected:
                if not address.matches_packetfilter(rdata):
                    continue
                if address.datakey is None:         # everything of a device
                    keys += [(k, None) for k in everything]
                else:
                    keys += [(k, None) for k in rdata.datakeys([address], expand=level, return_type='list')
                             if k in present or k.startswith('_redvypr')]
        out = {}
        for key, _ in keys:
            streams = rdata.datastreams([RedvyprAddress(key)], expand=level)
            out[key] = streams[0] if streams else RedvyprAddress(key)
        return list(out.items())

    def update_plot(self, data):
        rdata = RedvyprDatadict(data)
        if self.config.ignore_command_packets and check_for_command(data) is not None:
            return
        if self.config.ignore_metadata_packets and rdata.address.packetid == 'metadata':
            return
        new_rows = False
        for datakey, stream in self._streams_of(rdata):
            key = (datakey, stream.device, stream.packetid, stream.uuid)
            row = self.rows.get(key)
            if row is None:
                row = self.rows[key] = _Row(datakey, stream.device, stream)
                self._add_table_row(row)
                new_rows = True
            row.values.appendleft(rdata[datakey])
            row.header = rdata['_redvypr']
            row.received = time.monotonic()
            self._show_values(list(self.rows).index(key), row)
        if new_rows:
            self.hint.setVisible(False)
            self.table.resizeColumnsToContents()

    def _add_table_row(self, row):
        r = self.table.rowCount()
        self.table.insertRow(r)
        for column in range(self.table.columnCount()):
            self.table.setItem(r, column, QtWidgets.QTableWidgetItem(''))
        self.table.item(r, 0).setText(row.datakey)
        self.table.item(r, 0).setToolTip(str(row.stream))
        self.table.item(r, len(FIXED_COLUMNS) - 1).setText(str(row.device))
        if self.config.show_unit and self.redvypr is not None:
            try:
                unit = self.redvypr.get_metadata(row.stream, mode='merge').get('unit', '')
            except Exception:
                logger.debug('no unit', exc_info=True)
                unit = ''
            self.table.item(r, UNIT).setText(str(unit or ''))

    def format_value(self, row, value) -> str:
        fmt = self.config.formats.get(row.name) or self.config.formats.get(row.datakey)
        if fmt is None and isinstance(value, float) and (row.datakey == 't' or row.datakey.endswith('["t"]')):
            fmt = ISO8601
        if fmt is None and isinstance(value, float):
            fmt = '{:.6g}'      # six significant digits
        try:
            if fmt == ISO8601:
                return datetime.datetime.fromtimestamp(value, datetime.timezone.utc).isoformat()
            return (fmt or '{}').format(value)
        except Exception:       # a format that does not fit the value
            return str(value)

    def _show_values(self, r, row):
        columns = [VALUE] + [len(FIXED_COLUMNS) + n for n in range(self.config.history)]
        for column, value in zip(columns, row.values):
            self.table.item(r, column).setText(self.format_value(row, value))
        self.table.item(r, AGE).setText('0 s')

    def update_ages(self):
        now = time.monotonic()
        for r, row in enumerate(self.rows.values()):
            age = now - row.received
            text = f'{age:.0f} s' if age < 120 else f'{age / 60:.0f} min' if age < 7200 else f'{age / 3600:.0f} h'
            self.table.item(r, AGE).setText(text)

    # --- actions ---
    def selected_rows(self) -> list:
        rows = list(self.rows.values())
        return [rows[i.row()] for i in self.table.selectionModel().selectedRows() if i.row() < len(rows)]

    def add_datastreams_dialog(self):
        from redvypr.widgets.redvypr_address_widget import RedvyprAddressWidget
        self.address_widget = RedvyprAddressWidget(redvypr=self.redvypr, device=self.device)
        self.address_widget.setWindowTitle('Add datastream to the table')
        self.address_widget.apply.connect(
            lambda d: self.set_datastreams(list(self.config.datastreams) + [d['datastream_address']]))
        self.address_widget.show()

    def show_only(self, rows):
        self.set_datastreams([row.name for row in rows])

    def remove_rows(self, rows):
        """Removes the datastreams of the configuration which show these rows."""
        def shows(address, row):
            return (address.datakey is None or row.datakey == address.datakey
                    or row.datakey.startswith(address.datakey + '[')) and \
                address.matches_packetfilter({'_redvypr': row.header})
        self.set_datastreams([a for a in self.config.datastreams if not any(shows(a, r) for r in rows)])

    def set_format(self, rows, fmt: str):
        formats = dict(self.config.formats)
        for row in rows:
            if fmt:
                formats[row.name] = fmt
            else:
                formats.pop(row.name, None)
                formats.pop(row.datakey, None)
        self.config.formats = formats
        for r, row in enumerate(self.rows.values()):
            self._show_values(r, row)

    def set_history(self, history: int):
        self.config.history = history
        self.reset_table()

    def format_dialog(self, rows):
        current = self.config.formats.get(rows[0].name, '')
        fmt, ok = QtWidgets.QInputDialog.getText(
            self, 'Format', "Python format, e.g. {:.2f}, or ISO8601 for times; empty: as it is", text=current)
        if ok:
            self.set_format(rows, fmt.strip())

    def create_xyplot(self, row):
        import redvypr.devices.plot.xy_plot as xy_plot
        from redvypr.device import RedvyprDeviceParameter
        try:
            custom_config = xy_plot.DeviceCustomConfig()
            custom_config.lines[0].y_addr = RedvyprAddress(row.name)
            device = self.redvypr.add_device(devicemodulename='redvypr.devices.plot.xy_plot',
                                             base_config=RedvyprDeviceParameter(name=f'XYPlot({row.datakey})'),
                                             custom_config=custom_config)
            device.thread_start()
        except Exception:
            logger.warning('could not add the XY plot', exc_info=True)

    def context_menu(self) -> QtWidgets.QMenu:
        menu = QtWidgets.QMenu(self)
        rows = self.selected_rows()
        menu.addAction('Add datastream ...', self.add_datastreams_dialog).setEnabled(self.device is not None)
        if rows:
            menu.addAction('Show only the selected', lambda: self.show_only(rows))
            if self.config.datastreams:
                menu.addAction('Remove', lambda: self.remove_rows(rows))
            menu.addAction('Format ...', lambda: self.format_dialog(rows))
            menu.addAction('Plot XY', lambda: self.create_xyplot(rows[0])).setEnabled(self.redvypr is not None)
        if self.config.datastreams:
            menu.addAction('Show all data', lambda: self.set_datastreams([]))
        history = menu.addMenu('Previous values')
        for n in (0, 5, 10, 20):
            action = history.addAction(str(n), lambda n=n: self.set_history(n))
            action.setCheckable(True)
            action.setChecked(n == self.config.history)
        menu.addAction('Clear', self.reset_table)
        return menu

    def show_context_menu(self, position):
        self.context_menu().exec(self.table.viewport().mapToGlobal(position))
