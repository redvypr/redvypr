"""
Writes datastreams into csv files: one column per configured datastream, one row per packet (or
time step of a packet) with at least one of them.

A file starts with a line naming redvypr and five header lines (column names, address as
configured, address found, unit, comment). Existing files are never overwritten.
"""
import copy
import csv
import datetime
import gzip
import io
import json
import logging
import os
import queue
import time
import typing

import numpy
import pydantic
from PyQt6 import QtCore, QtWidgets

import redvypr
import redvypr.metadata
import redvypr.redvypr_datadict as data_packets
from redvypr.device import RedvyprDevice
from redvypr.project import PROJECT_FOLDER
from redvypr.redvypr_address import RedvyprAddress
from redvypr.devices.fileio.netcdf_writer import netcdf_writer
from redvypr.devices.fileio.xlsx_writer.xlsx_writer import time_steps, value_of

logger = logging.getLogger('redvypr.device.csv_writer')
logger.setLevel(logging.INFO)

redvypr_devicemodule = True
display_name = 'CSV writer'  # shown in "Add Device"


class DeviceBaseConfig(pydantic.BaseModel):
    publishes: bool = False
    subscribes: bool = True
    description: str = "Saves subscribed datastreams in a comma separated value (csv) file"
    gui_tablabel_display: str = 'csv logging status'
    gui_icon: str = 'fa5s.file-csv'


class csv_datastream_strformat(pydantic.BaseModel):
    str_type: str = pydantic.Field(default='{}')
    int_type: str = pydantic.Field(default='{}')
    float_type: str = pydantic.Field(default='{}')
    dict_type: str = pydantic.Field(default='{}')


class csv_datastream_config(pydantic.BaseModel):
    address: str = pydantic.Field(default='*', json_schema_extra={'type=': 'redvypr_address'},
                                  description='The redvypr address string of the datastream')
    address_found: str = pydantic.Field(default='', description='The address of the datastream found for the column')
    strformat: csv_datastream_strformat = pydantic.Field(default=csv_datastream_strformat())
    comment: str = pydantic.Field(default='', description='Comment')
    unit: str = pydantic.Field(default='', description='Unit of the data, empty: from the metadata')


class DeviceCustomConfig(pydantic.BaseModel):
    separator: str = pydantic.Field(default=',', description='Separator between the columns, one character or \\t')
    datastreams: typing.Optional[typing.List[csv_datastream_config]] = pydantic.Field(default=[])
    dt_sync: int = pydantic.Field(default=5, description='Time after which the open file is synced to disk')
    dt_waitbeforewrite: int = pydantic.Field(default=2, description='Time after which the header is written, to '
                                                                    'find the datastreams first')
    dt_newfile: int = pydantic.Field(default=300, description='Time after which a new file is created')
    dt_newfile_unit: typing.Literal['none', 'seconds', 'hours', 'days'] = pydantic.Field(default='seconds')
    dt_update: int = pydantic.Field(default=2, description='Time after which an upate is sent to the gui')
    clearqueue: bool = pydantic.Field(default=True, description='Discard the data received before the start')
    size_newfile: int = pydantic.Field(default=0, description='Size after which a new file is created')
    size_newfile_unit: typing.Literal['none', 'bytes', 'kB', 'MB'] = pydantic.Field(default='bytes')
    datafolder: str = pydantic.Field(default='./', json_schema_extra={PROJECT_FOLDER: 'data'},
                                    description='Folder the data is saved to')
    fileextension: str = pydantic.Field(default='csv', description='File extension, if empty not used')
    fileprefix: str = pydantic.Field(default='redvypr', description='If empty not used')
    filepostfix: str = pydantic.Field(default='csvlogger', description='If empty not used')
    filedateformat: str = pydantic.Field(default='%Y-%m-%d_%H%M%S', description='Dateformat used in the filename, '
                                                                             'must be understood by datetime.strftime')
    filecountformat: str = pydantic.Field(default='04', description='Format of the counter. Add zero if trailing '
                                                                    'zeros are wished, followed by number of digits. '
                                                                    '04 becomes {:04d}')
    filegzipformat: str = pydantic.Field(default='', description='Extension of compressed files (e.g. gz), if empty '
                                                                 'no compression done')


def separator_of(config: dict) -> str:
    separator = config.get('separator', ',')
    if separator == '\\t':
        return '\t'
    if len(separator) > 1:
        separator = separator.strip()
    if len(separator) != 1 or separator in '"\r\n':
        raise ValueError(f"The separator has to be one character, not {config.get('separator')!r}")
    return separator


def plain_value(value):
    """NumPy values as Python values."""
    if isinstance(value, numpy.ndarray):
        return value.tolist()
    if isinstance(value, numpy.generic):
        return value.item()
    return value


def format_value(value, strformat: dict) -> str:
    """The text of a cell. Raises ValueError if the format does not fit the value."""
    if value is None:
        return ''
    if isinstance(value, (bytes, bytearray)):
        value = bytes(value).hex()
    if isinstance(value, bool):
        return str(value)
    name = {int: 'int_type', float: 'float_type', str: 'str_type', dict: 'dict_type'}.get(type(value))
    form = strformat.get(name, '{}')
    if form == '"{:s}"':        # default of older versions, the csv writer quotes itself
        form = '{:s}'
    if form == '{}' and isinstance(value, (dict, list, tuple)):
        return json.dumps(value, default=str)
    try:
        return form.format(value)
    except (KeyError, IndexError, TypeError) as error:
        raise ValueError(f'format {form!r} does not fit: {error}')


class CsvWriter:
    def __init__(self, config: dict):
        self.config = config
        self.separator = separator_of(config)
        self.streams = config.get('datastreams') or []
        if not self.streams:
            raise ValueError('No datastreams selected')
        self.addresses = [RedvyprAddress(s['address']) for s in self.streams]
        self.metadata = copy.deepcopy(config.get('metadata_snapshot') or {})
        self.errors = {}
        datefmt = config.get('filedateformat') or ''
        self.time_string = datetime.datetime.now().strftime(datefmt) if datefmt else ''
        factor = {'seconds': 1.0, 'hours': 3600.0, 'days': 86400.0}.get(str(config.get('dt_newfile_unit')).lower(), 0)
        self.dt_new_file_seconds = config.get('dt_newfile', 0) * factor
        factor = {'bytes': 1, 'kb': 1000, 'mb': 1000000}.get(str(config.get('size_newfile_unit')).lower(), 0)
        self.size_new_file = config.get('size_newfile', 0) * factor
        self.file_count = 0
        self.file = None
        self._open_file()

    # --- files ---
    def create_logfile(self) -> str:
        """Name of a new file; an existing one is never overwritten."""
        folder = self.config.get('datafolder') or '.'
        if not os.path.isdir(folder):
            raise FileNotFoundError(f'Data folder {folder} does not exist')
        compression = self.config.get('filegzipformat')

        def name_of(count):
            name = netcdf_writer.filename_of(self.config, self.time_string, count)
            return os.path.join(folder, f'{name}.{compression}' if compression else name)

        filename = name_of(self.file_count)
        number = 2
        while os.path.exists(filename):
            if self.config.get('filecountformat'):
                self.file_count += 1
                filename = name_of(self.file_count)
            else:
                stem, dot, extension = os.path.basename(name_of(0)).partition('.')
                filename = os.path.join(folder, f'{stem}_{number}{dot}{extension}')
                number += 1
        return filename

    def _open_file(self):
        self.filename = self.create_logfile()
        logger.info(f"Will create a new file: {self.filename}")
        opener = gzip.open if self.config.get('filegzipformat') else open
        self.file = opener(self.filename, 'xt', encoding='utf-8', newline='')
        self.t_file_created = self.t_last_sync = time.time()
        self.bytes_written = 0
        self.packets_written = 0
        self.lines_written = 0
        self.rows = []
        self.header_written = False
        self.found = [s.get('address_found', '') for s in self.streams]

    def _write_lines(self, lines: list):
        buffer = io.StringIO()
        csv.writer(buffer, delimiter=self.separator).writerows(lines)
        text = buffer.getvalue()
        self.file.write(text)
        self.bytes_written += len(text.encode('utf-8'))

    def _unit(self, index: int) -> str:
        unit = self.streams[index].get('unit', '')
        if unit or not self.metadata or not self.found[index]:
            return unit
        try:
            address = RedvyprAddress(self.found[index])
            return str(redvypr.metadata.get_metadata({'metadata': self.metadata}, address,
                                                     mode='merge').get('unit', ''))
        except Exception as e:
            self._error(f'{self.found[index]}: unit not read ({e})')
            return ''

    def _header(self) -> list:
        n = range(len(self.streams))
        return [[f'Redvypr {redvypr.version} csvlogger'],
                ['N-Data', 'Packetnum', 'Packettime unix', 'Packettime str'] + [f'Datastream_{i:02d}' for i in n],
                ['Address subscribe', '', '', ''] + [s['address'] for s in self.streams],
                ['Address found', '', '', ''] + self.found,
                ['Unit', '#', 'seconds since 1970-01-01 00:00:00', 'YYYY-MM-DD HH:MM:SS.000']
                + [self._unit(i) for i in n],
                ['Comment', '', '', ''] + [s.get('comment', '') for s in self.streams]]

    def write_rows(self):
        """Writes the header (once) and the collected rows."""
        if not self.header_written:
            self._write_lines(self._header())
            self.header_written = True
        if self.rows:
            self._write_lines(self.rows)
            self.rows = []

    def close(self) -> dict:
        try:
            self.write_rows()
        finally:
            self.file.close()
        logger.info(f"Closed file {self.filename}")
        return self.get_current_status(closed_status=time.time())

    def check_rotation_and_flush(self):
        """Writes what is due, starts a new file when due. Returns the status of a closed file,
        otherwise None."""
        now = time.time()
        if self.header_written or now - self.t_file_created >= self.config.get('dt_waitbeforewrite', 0):
            if self.rows or self.header_written:
                self.write_rows()
        if now - self.t_last_sync >= self.config.get('dt_sync', 5):
            self.file.flush()
            if not self.config.get('filegzipformat'):
                os.fsync(self.file.fileno())
            self.t_last_sync = now
        old_enough = 0 < self.dt_new_file_seconds <= now - self.t_file_created
        large_enough = 0 < self.size_new_file <= self.bytes_written
        if self.packets_written and (old_enough or large_enough):
            status = self.close()
            self.file_count += 1
            self._open_file()
            return status
        return None

    # --- data ---
    def _error(self, message: str):
        if message not in self.errors:
            logger.warning(message)
        self.errors[message] = self.errors.get(message, 0) + 1

    def set_metadata(self, metadata: dict):
        self.metadata = copy.deepcopy(metadata)

    def add_datapacket(self, data):
        matching = []
        for index, address in enumerate(self.addresses):
            try:
                if address.datakey and address.matches(data):
                    matching.append(index)
            except Exception as e:
                self._error(f'{self.streams[index]["address"]}: {e}')
        if not matching:
            return
        header = data.get('_redvypr', {})
        steps = time_steps(data)
        written = False
        for step in steps:
            t = step['t'] if len(steps) > 1 else header.get('t', step['t'])
            cells = [''] * len(self.streams)
            found = False
            for index in matching:
                datakey = self.addresses[index].datakey
                try:
                    value = plain_value(value_of(data if datakey.startswith('_') else step, datakey))
                except (KeyError, IndexError, TypeError):
                    continue
                if not self.found[index]:
                    self.found[index] = RedvyprAddress(data, datakey=datakey).to_address_string()
                try:
                    cells[index] = format_value(value, self.streams[index].get('strformat', {}))
                except ValueError as e:
                    self._error(f'{self.streams[index]["address"]}: {e}, written without format')
                    cells[index] = str(value)
                found = True
            if not found:
                continue
            try:
                text = datetime.datetime.fromtimestamp(t, tz=datetime.timezone.utc).strftime(
                    '%Y-%m-%d %H:%M:%S.%f')[:-3]
            except (TypeError, ValueError, OSError, OverflowError):
                text = ''
            self.lines_written += 1
            self.rows.append([self.lines_written, header.get('numpacket', -1), t, text] + cells)
            written = True
        if written:
            self.packets_written += 1

    # --- status ---
    def get_current_status(self, closed_status=-1):
        structure = {f'Datastream_{i:02d}': {'address': s['address'], 'found': self.found[i]}
                     for i, s in enumerate(self.streams)}
        return {'_deviceinfo': {
            'filename': self.filename,
            'filename_full': os.path.realpath(self.filename),
            'created': self.t_file_created,
            'closed': closed_status,
            'bytes_written': self.bytes_written,
            'packets_written': self.packets_written,
            'errors': dict(self.errors),
            'csv_structure': structure if closed_status == -1 else {}}}


def _send(statusqueue, status):
    if statusqueue is not None:
        try:
            statusqueue.put_nowait(status)
        except queue.Full:
            pass


def start(device_info, config, dataqueue=None, datainqueue=None, statusqueue=None):
    if config.get('clearqueue'):
        while True:
            try:
                datainqueue.get_nowait()
            except queue.Empty:
                break
    try:
        writer = CsvWriter(config)
    except Exception as e:
        logger.error(f'Could not create the csv file: {e}')
        _send(statusqueue, {'error': f'Could not create the file: {e}'})
        return

    _send(statusqueue, writer.get_current_status())
    t_last_update = time.time()
    while True:
        try:
            data = datainqueue.get(timeout=0.05)
        except queue.Empty:
            data = None
        try:
            if data is not None:
                command = data_packets.check_for_command(data)
                if command == 'stop':
                    break
                if command == 'info' and RedvyprAddress(data).packetid == 'metadata':
                    writer.set_metadata(data['deviceinfo_all']['metadata'])
                elif command is None:
                    writer.add_datapacket(data)
            closed = writer.check_rotation_and_flush()
            if closed:
                _send(statusqueue, closed)
            if time.time() - t_last_update > config['dt_update']:
                t_last_update = time.time()
                _send(statusqueue, writer.get_current_status())
        except Exception as e:
            logger.warning('csv writer', exc_info=True)
            _send(statusqueue, {'error': str(e)})
    try:
        _send(statusqueue, writer.close())
    except Exception as e:
        logger.error(f'Could not close the file: {e}', exc_info=True)
        _send(statusqueue, {'error': str(e)})
    logger.info('csv writer stopped')


class Device(RedvyprDevice):
    """
    csv writer device
    """

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.subscribe_datastreams()

    def subscribe_datastreams(self):
        for stream in self.custom_config.datastreams or []:
            self.subscribe_address(stream.address)

    def add_datastream(self, datastream, column=-1):
        """Adds the datastream of a RedvyprAddress as a column, -1: at the end."""
        stream = csv_datastream_config(address=datastream.to_address_string())
        if column == -1:
            self.custom_config.datastreams.append(stream)
        else:
            self.custom_config.datastreams.insert(int(column), stream)
        self.subscribe_address(stream.address)

    def thread_start(self, config=None):
        if config is None:
            self.subscribe_datastreams()      # also those of a configuration loaded later
            config = self.custom_config.model_dump()
            # metadata published before the start of the writer
            config['metadata_snapshot'] = self.redvypr._copy_metadata()
        return super().thread_start(config=config)


class RedvyprDeviceWidget(netcdf_writer.RedvyprDeviceWidget):
    CONFIG = DeviceCustomConfig
    STRUCTURE = 'csv_structure'
    #: columns of the table of the datastreams: (title, attribute of the datastream)
    COLUMNS = (('Address', 'address'), ('Unit', 'unit'), ('Comment', 'comment'),
               ('Float format', 'float_type'), ('Int format', 'int_type'))

    def _add_settings(self, form):
        self.separator_edit = QtWidgets.QLineEdit()
        self.separator_edit.setMaximumWidth(60)
        self.separator_edit.editingFinished.connect(self.widgets_to_config)
        form.addRow('Separator', self.separator_edit)
        self.gzip_check = QtWidgets.QCheckBox('Compress the files (gzip)')
        self.gzip_check.toggled.connect(self.widgets_to_config)
        form.addRow('', self.gzip_check)
        self.table = QtWidgets.QTableWidget(0, len(self.COLUMNS))
        self.table.setHorizontalHeaderLabels([title for title, _ in self.COLUMNS])
        self.table.setSelectionBehavior(QtWidgets.QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.horizontalHeader().setSectionResizeMode(0, QtWidgets.QHeaderView.ResizeMode.Stretch)
        self.table.setMinimumHeight(180)
        self.table.cellChanged.connect(self.cell_changed)
        form.addRow(QtWidgets.QLabel('Datastreams (columns of the file)'))
        form.addRow(self.table)
        buttons = QtWidgets.QHBoxLayout()
        for text, function in (('Add datastreams ...', self.add_clicked), ('Remove', self.remove_selected),
                               ('Up', lambda: self.move_selected(-1)), ('Down', lambda: self.move_selected(1))):
            button = QtWidgets.QPushButton(text)
            button.clicked.connect(function)
            buttons.addWidget(button)
        buttons.addStretch()
        form.addRow(buttons)

    def _settings_to_widgets(self, config):
        self.separator_edit.setText(config.separator)
        self.gzip_check.setChecked(bool(config.filegzipformat))
        self.fill_table()

    def _widgets_to_settings(self, config):
        config.separator = self.separator_edit.text() or ','
        config.filegzipformat = (config.filegzipformat or 'gz') if self.gzip_check.isChecked() else ''

    def _update_preview(self):
        super()._update_preview()
        compression = self.device.custom_config.filegzipformat
        if compression:
            self.preview.setText(f'{self.preview.text()}.{compression}')

    def fill_table(self):
        streams = self.device.custom_config.datastreams or []
        self.table.blockSignals(True)
        self.table.setRowCount(len(streams))
        for row, stream in enumerate(streams):
            for column, (_, name) in enumerate(self.COLUMNS):
                value = getattr(stream.strformat if name.endswith('_type') else stream, name)
                item = QtWidgets.QTableWidgetItem(value)
                if name == 'address':
                    item.setFlags(item.flags() & ~QtCore.Qt.ItemFlag.ItemIsEditable)
                    item.setToolTip(value)
                self.table.setItem(row, column, item)
        self.table.blockSignals(False)

    def cell_changed(self, row: int, column: int):
        stream = self.device.custom_config.datastreams[row]
        name = self.COLUMNS[column][1]
        if name.endswith('_type'):
            # an own object: the formats of a new datastream can be the shared default
            stream.strformat = stream.strformat.model_copy(update={name: self.table.item(row, column).text()})
        else:
            setattr(stream, name, self.table.item(row, column).text())

    def add_clicked(self):
        self.address_widget = redvypr.gui.RedvyprMultipleAddressesWidget(self.device.redvypr, closeAfterApply=True)
        self.address_widget.apply.connect(self.datastreams_chosen)
        self.address_widget.show()

    def datastreams_chosen(self, chosen: dict):
        for address in chosen['datastreams_address']:
            self.device.add_datastream(address)
        self.fill_table()

    def _selected_rows(self) -> list:
        return sorted({index.row() for index in self.table.selectedIndexes()})

    def remove_selected(self):
        for row in reversed(self._selected_rows()):
            del self.device.custom_config.datastreams[row]
        self.fill_table()

    def move_selected(self, step: int):
        rows = self._selected_rows()
        streams = self.device.custom_config.datastreams
        if len(rows) != 1 or not 0 <= rows[0] + step < len(streams):
            return
        row = rows[0]
        streams[row], streams[row + step] = streams[row + step], streams[row]
        self.fill_table()
        self.table.selectRow(row + step)
