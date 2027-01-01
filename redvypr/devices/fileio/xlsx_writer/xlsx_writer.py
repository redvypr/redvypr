"""
Writes the data of the subscribed devices into Excel files.

A file has a summary sheet, a sheet with the metadata and one sheet per source (host, publisher,
device) with one column per datakey and one row per packet (or time step of a packet). The rows are
kept in memory; the file is written every ``dt_sync`` seconds, before a new file is started and
when the writer stops.
"""
import copy
import datetime
import json
import logging
import math
import os
import queue
import re
import time
import typing

import numpy
import pydantic
import xlsxwriter
from PyQt6 import QtWidgets

import redvypr
import redvypr.metadata
import redvypr.redvypr_datadict as data_packets
from redvypr.device import RedvyprDevice
from redvypr.project import PROJECT_FOLDER
from redvypr.redvypr_address import RedvyprAddress
from redvypr.devices.fileio.netcdf_writer import netcdf_writer

logger = logging.getLogger('redvypr.device.xlsx_writer')
logger.setLevel(logging.INFO)

redvypr_devicemodule = True
display_name = 'XLSX writer'  # shown in "Add Device"

time_format = 'yyyy-mm-dd HH:MM:SS.000'

row_address = 0
row_host = 1
row_uuid = 2
row_device = 3
row_publisher = 4
row_packetid = 5
row_datakey = 6
row_dataunit = 7
row_firstdata = row_dataunit + 1

#: limits of an Excel sheet
MAX_ROWS = 1048576 - row_firstdata
MAX_COLUMNS = 16384
MAX_TEXT = 32767
#: rows of the header of a sheet with the attributes of the address
HEADER = ((row_host, 'host'), (row_uuid, 'uuid'), (row_device, 'device'), (row_publisher, 'publisher'),
          (row_packetid, 'packetid'))


class DeviceBaseConfig(pydantic.BaseModel):
    publishes: bool = False
    subscribes: bool = True
    description: str = "Saves subscribed devices in a xlsx file"
    clear_datainqueue_before_thread_starts: bool = True
    gui_tablabel_display: str = 'xlsx logging status'
    gui_icon: str = 'fa5s.file-excel'


class DeviceCustomConfig(pydantic.BaseModel):
    dt_sync: int = pydantic.Field(default=60, description='Time after which the open file is written to disk, '
                                                          '0: only when it is closed')
    dt_newfile: int = pydantic.Field(default=3600, description='Time after which a new file is created')
    dt_newfile_unit: typing.Literal['none', 'seconds', 'hours', 'days'] = pydantic.Field(default='seconds')
    rows_newfile: int = pydantic.Field(default=50000, description='Rows of a sheet after which a new file is '
                                                                  'created, 0: the limit of Excel')
    dt_update: int = pydantic.Field(default=2, description='Time after which an upate is sent to the gui')
    datakey_expansionlevel: int = pydantic.Field(default=3, description='Level of the datakey expansionlevel')
    datafolder: str = pydantic.Field(default='./', json_schema_extra={PROJECT_FOLDER: 'data'},
                                    description='Folder the data is saved to')
    fileextension: str = pydantic.Field(default='xlsx', description='File extension, if empty not used')
    fileprefix: str = pydantic.Field(default='redvypr', description='If empty not used')
    filepostfix: str = pydantic.Field(default='xlsxwriter', description='If empty not used')
    filedateformat: str = pydantic.Field(default='%Y-%m-%d_%H%M%S', description='Dateformat used in the filename, '
                                                                             'must be understood by datetime.strftime')
    filecountformat: str = pydantic.Field(default='04', description='Format of the counter. Add zero if trailing '
                                                                    'zeros are wished, followed by number of digits. '
                                                                    '04 becomes {:04d}')


def cell_value(value):
    """The value as a type an Excel cell can hold."""
    if value is None or isinstance(value, datetime.datetime):
        return value
    if isinstance(value, (bool, numpy.bool_)):
        return bool(value)
    if isinstance(value, (int, numpy.integer)):
        value = int(value)
        return value if abs(value) <= 2 ** 53 else str(value)      # more digits than Excel keeps
    if isinstance(value, (float, numpy.floating)):
        value = float(value)
        return value if math.isfinite(value) else str(value)       # NaN and inf as text
    if isinstance(value, str):
        return value[:MAX_TEXT]
    if isinstance(value, (bytes, bytearray)):
        return bytes(value).hex()[:MAX_TEXT]
    if isinstance(value, numpy.ndarray):
        value = value.tolist()
    return json.dumps(value, default=str)[:MAX_TEXT]


def write_cell(sheet, row: int, column: int, value, cell_format=None):
    value = cell_value(value)
    if value is None:
        return
    if isinstance(value, bool):
        sheet.write_boolean(row, column, value, cell_format)
    elif isinstance(value, str):
        sheet.write_string(row, column, value, cell_format)    # never a formula
    elif isinstance(value, datetime.datetime):
        sheet.write_datetime(row, column, value, cell_format)
    else:
        sheet.write_number(row, column, value, cell_format)


def value_of(data: dict, datakey: str):
    """The stored value of a datakey like "d['m']" or "x[0]". Not read with RedvyprAddress: there
    a text that is also a key of the packet gives the value of that key."""
    if datakey in data:
        return data[datakey]
    head = datakey.split('[', 1)[0]
    value = data[head]
    for name, index in re.findall(r"\[(?:'(.*?)'|(\d+))\]", datakey[len(head):]):
        value = value[int(index)] if index else value[name]
    return value


def time_steps(data: dict) -> list:
    """The packet as one dictionary per time step: a list of times holds several steps of the
    datakeys of that length."""
    content = {k: v for k, v in data.items() if not str(k).startswith('_')}
    t = content.get('t')
    if t is None:
        t = data.get('_redvypr', {}).get('t', time.time())
    if not isinstance(t, (list, tuple, numpy.ndarray)) or len(t) == 0:
        content['t'] = t
        return [content]
    steps = []
    for i, t_step in enumerate(t):
        step = {k: v[i] if isinstance(v, (list, tuple, numpy.ndarray)) and len(v) == len(t) else v
                for k, v in content.items()}
        step['t'] = t_step
        steps.append(step)
    return steps


class _Sheet:
    def __init__(self, address: str, name: str):
        self.address = address
        self.name = name
        self.columns = {'t': 2}     # datakey -> column (0: numpacket, 1: Excel time)
        self.addresses = {}         # datakey -> RedvyprAddress
        self.rows = []              # (numpacket, {column: value})


class XlsxWriter:
    def __init__(self, device_info, config):
        self.device_info = device_info
        self.config = config
        self.file_count = 0
        self.metadata = copy.deepcopy(config.get('metadata_snapshot') or {})
        self.errors = {}            # message -> number of times
        datefmt = config.get('filedateformat') or ''
        self.time_string = datetime.datetime.now().strftime(datefmt) if datefmt else ''
        factor = {'seconds': 1.0, 'hours': 3600.0, 'days': 86400.0}.get(str(config.get('dt_newfile_unit')).lower(), 0)
        self.dt_new_file_seconds = config.get('dt_newfile', 0) * factor
        self.rows_new_file = min(config.get('rows_newfile') or MAX_ROWS, MAX_ROWS)
        self.filename = ''
        self._open_file()

    # --- files ---
    def create_logfile(self) -> str:
        """Name of a new file; an existing one is never overwritten."""
        folder = self.config.get('datafolder') or '.'
        if not os.path.isdir(folder):
            raise FileNotFoundError(f'Data folder {folder} does not exist')
        name_of = netcdf_writer.filename_of
        filename = os.path.join(folder, name_of(self.config, self.time_string, self.file_count))
        number = 2
        while os.path.exists(filename):
            if self.config.get('filecountformat'):
                self.file_count += 1
                filename = os.path.join(folder, name_of(self.config, self.time_string, self.file_count))
            else:
                base, ext = os.path.splitext(os.path.join(folder, name_of(self.config, self.time_string, 0)))
                filename = f'{base}_{number}{ext}'
                number += 1
        logger.info(f"Will create a new file: {filename}")
        return filename

    def _open_file(self):
        self.filename = self.create_logfile()
        self.t_file_created = time.time()
        self.packets_written = 0
        self.sheets = {}            # address of the source -> _Sheet
        self.save()                 # takes the name and shows at once if the folder is not writable

    def save(self):
        """Writes the whole file."""
        t_start = time.time()
        temporary = self.filename + '.tmp'
        workbook = xlsxwriter.Workbook(temporary, {'in_memory': True})
        try:
            self._write_workbook(workbook)
        finally:
            workbook.close()
        os.replace(temporary, self.filename)    # fails if the file is open in Excel
        self.t_last_save = time.time()
        self.save_duration = self.t_last_save - t_start
        self.changed = False

    def close(self) -> dict:
        try:
            self.save()
        except PermissionError:
            temporary = self.filename + '.tmp'
            base, ext = os.path.splitext(self.filename)
            self._error(f'{self.filename} is in use, the data is saved as {base}_new{ext}')
            self.filename = f'{base}_new{ext}'
            os.replace(temporary, self.filename)
        logger.info(f"Closed file {self.filename}")
        return self.get_current_status(closed_status=time.time())

    def check_rotation_and_flush(self):
        """Writes the file when due, starts a new one when due. Returns the status of a closed
        file, otherwise None."""
        now = time.time()
        old_enough = 0 < self.dt_new_file_seconds <= now - self.t_file_created
        large_enough = any(len(s.rows) >= self.rows_new_file for s in self.sheets.values())
        if large_enough or (old_enough and self.sheets):
            status = self.close()
            self.file_count += 1
            self._open_file()
            return status
        # Writing a large file takes time: not more than a small part of the time is spent on it
        interval = self.config.get('dt_sync') or 0
        if self.changed and interval and now - self.t_last_save >= max(interval, 20 * self.save_duration):
            try:
                self.save()
            except OSError as e:
                self.t_last_save = now
                self._error(f'{self.filename} could not be written ({e})')
        return None

    # --- data ---
    def _error(self, message: str):
        if message not in self.errors:
            logger.warning(message)
        self.errors[message] = self.errors.get(message, 0) + 1

    def set_metadata(self, metadata: dict):
        self.metadata = copy.deepcopy(metadata)
        self.changed = True

    def _sheet(self, address: RedvyprAddress) -> _Sheet:
        source = address.to_address_string('h,p,d')
        sheet = self.sheets.get(source)
        if sheet is None:
            device = str(address.device)
            for character in '[]:*?/\\':
                device = device.replace(character, '_')
            name = f'{len(self.sheets) + 1:02d}_{device}'[:31]
            sheet = self.sheets[source] = _Sheet(source, name)
        return sheet

    def add_datapacket(self, data):
        """Adds the data of a packet."""
        if not [k for k in data.keys() if not str(k).startswith('_') and k != 't']:
            return
        sheet = self._sheet(RedvyprAddress(data))
        numpacket = data.get('_redvypr', {}).get('numpacket', -1)
        for step in time_steps(data):
            step['_redvypr'] = data.get('_redvypr', {})
            datadict = data_packets.RedvyprDatadict(step)
            keys = datadict.datakeys(expand=self.config['datakey_expansionlevel'], return_type='list')
            values = {}
            for key in ['t'] + [k for k in keys if k != 't']:
                try:
                    value = value_of(step, key)
                    column = sheet.columns.get(key)
                    if column is None:
                        column = max(sheet.columns.values()) + 1
                        if column >= MAX_COLUMNS:
                            raise ValueError('the sheet has no columns left')
                        sheet.columns[key] = column
                    if key not in sheet.addresses:
                        sheet.addresses[key] = RedvyprAddress(data, datakey=key)
                    values[column] = value
                except Exception as e:
                    self._error(f'{sheet.address} {key}: not stored ({e})')
            sheet.rows.append((numpacket, values))
            if len(sheet.rows) >= MAX_ROWS:     # a packet with very many time steps
                raise ValueError(f'{sheet.address}: the sheet is full')
        self.packets_written += 1
        self.changed = True

    # --- content of the file ---
    def _metadata_of(self, address: RedvyprAddress) -> dict:
        if not self.metadata:
            return {}
        try:
            return redvypr.metadata.get_metadata({'metadata': self.metadata}, address, mode='merge')
        except Exception as e:
            self._error(f'{address}: metadata not written ({e})')
            return {}

    def _write_workbook(self, workbook):
        bold = workbook.add_format({'bold': True, 'bg_color': '#F0F0F0'})
        date = workbook.add_format({'num_format': time_format})
        summary = workbook.add_worksheet('summary')
        for row, (name, value) in enumerate((('redvypr', 'xlsxwriter'), ('version', f'redvypr {redvypr.version}'))):
            summary.write_string(row, 0, name)
            summary.write_string(row, 1, value)
        for column, title in enumerate(('device', 'worksheet', 'rows')):
            summary.write_string(2, column, title, bold)
        metadata_sheet = workbook.add_worksheet('metadata')
        for row, title in HEADER + ((row_datakey, 'datakey'),):
            metadata_sheet.write_string(row, 0, title, bold)
        metadata_keys = {}          # key -> row
        metadata_column = 1
        for number, sheet in enumerate(self.sheets.values()):
            summary.write_string(3 + number, 0, sheet.address)
            summary.write_string(3 + number, 1, sheet.name)
            summary.write_number(3 + number, 2, len(sheet.rows))
            worksheet = workbook.add_worksheet(sheet.name)
            worksheet.write_string(row_address, 0, 'Address', bold)
            worksheet.write_string(row_address, 1, sheet.address, bold)
            for row, title in HEADER + ((row_datakey, 'datakey'),):
                if row != row_datakey:
                    worksheet.write_string(row, 0, title, bold)
            worksheet.write_string(row_datakey, 0, 'Numpacket', bold)
            worksheet.write_string(row_dataunit, 0, '#', bold)
            worksheet.write_string(row_datakey, 1, 'Excel time', bold)
            worksheet.write_string(row_dataunit, 1, time_format, bold)
            for key, column in sheet.columns.items():
                address = sheet.addresses.get(key)
                if address is None:
                    continue
                metadata = self._metadata_of(address)
                unit = metadata.get('unit', 'unix time' if key == 't' else '')
                for row, attribute in HEADER:
                    write_cell(worksheet, row, column, getattr(address, attribute), bold)
                write_cell(worksheet, row_datakey, column, key, bold)
                write_cell(worksheet, row_dataunit, column, unit, bold)
                if metadata:
                    for row, attribute in HEADER:
                        write_cell(metadata_sheet, row, metadata_column, getattr(address, attribute), bold)
                    write_cell(metadata_sheet, row_datakey, metadata_column, key, bold)
                    for name in sorted(metadata, key=lambda k: (k != 'unit', str(k))):
                        row = metadata_keys.get(name)
                        if row is None:
                            row = metadata_keys[name] = row_firstdata + len(metadata_keys)
                            write_cell(metadata_sheet, row, 0, str(name), bold)
                        write_cell(metadata_sheet, row, metadata_column, metadata[name])
                    metadata_column += 1
            for line, (numpacket, values) in enumerate(sheet.rows):
                row = row_firstdata + line
                write_cell(worksheet, row, 0, numpacket)
                try:
                    write_cell(worksheet, row, 1, datetime.datetime.fromtimestamp(values[2]), date)
                except (KeyError, TypeError, ValueError, OSError, OverflowError):
                    pass        # no valid time: only the value of the datakey t
                for column, value in values.items():
                    write_cell(worksheet, row, column, value)
            worksheet.autofit()
            worksheet.set_column(1, 1, 25)
        summary.autofit()
        metadata_sheet.autofit()

    # --- status ---
    def get_current_status(self, closed_status=-1):
        structure = {s.name: {'address': s.address, 'rows': len(s.rows),
                              'datakeys': [k for k in s.columns]} for s in self.sheets.values()}
        return {'_deviceinfo': {
            'filename': self.filename,
            'filename_full': os.path.realpath(self.filename),
            'created': self.t_file_created,
            'closed': closed_status,
            'bytes_written': os.path.getsize(self.filename),
            'packets_written': self.packets_written,
            'errors': dict(self.errors),
            'structure': structure if closed_status == -1 else {}}}


def _send(statusqueue, status):
    if statusqueue is not None:
        try:
            statusqueue.put_nowait(status)
        except queue.Full:
            pass


def start(device_info, config, dataqueue=None, datainqueue=None, statusqueue=None):
    logger.debug('Starting xlsx writer')
    try:
        writer = XlsxWriter(device_info, config)
    except Exception as e:
        logger.error(f'Could not create the xlsx file: {e}')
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
            logger.warning('xlsx writer', exc_info=True)
            _send(statusqueue, {'error': str(e)})
    try:
        _send(statusqueue, writer.close())
    except Exception as e:
        logger.error(f'Could not close the file: {e}', exc_info=True)
        _send(statusqueue, {'error': str(e)})
    logger.info('xlsx writer stopped')


class Device(RedvyprDevice):
    """
    xlsxwriter device
    """

    def thread_start(self, config=None):
        if config is None:
            config = self.custom_config.model_dump()
            # metadata published before the start of the writer
            config['metadata_snapshot'] = self.redvypr._copy_metadata()
        return super().thread_start(config=config)


class RedvyprDeviceWidget(netcdf_writer.RedvyprDeviceWidget):
    CONFIG = DeviceCustomConfig
    NEWFILE = (('dt_newfile', 'New file after time'), ('rows_newfile', 'New file after rows'))
    STRUCTURE = 'structure'

    def _add_settings(self, form):
        pass

    def _settings_to_widgets(self, config):
        pass

    def _widgets_to_settings(self, config):
        pass
