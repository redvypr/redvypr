"""
Writes the data of the subscribed devices into netCDF4 files.

Layout of a file: one group per host / publisher / device / datakey, in it the unlimited dimension
"time", the variable "time" (seconds since 1970) and the variable of the datakey. The entries of a
dictionary get groups of their own below the datakey. Numbers (also bool) are stored as floating
point numbers, everything else as strings. A datakey changing its type or shape gets a further
group (name_2, ...).
"""
import copy
import datetime
import json
import logging
import os
import queue
import time
import typing

import netCDF4
import numpy
import pydantic
from PyQt6 import QtCore, QtWidgets

import redvypr
import redvypr.metadata
import redvypr.redvypr_datadict as data_packets
from redvypr.device import RedvyprDevice
from redvypr.project import PROJECT_FOLDER
from redvypr.redvypr_address import RedvyprAddress
from redvypr.widgets import dict_qtree_widget
from redvypr.widgets.standard_device_widgets import RedvyprdevicewidgetSimple

logger = logging.getLogger('redvypr.device.netcdf_writer')
logger.setLevel(logging.INFO)

redvypr_devicemodule = True
display_name = 'netCDF writer'  # shown in "Add Device"

#: after this many shapes of one datakey further ones are stored as strings
MAX_SHAPES = 5


class DeviceBaseConfig(pydantic.BaseModel):
    publishes: bool = False
    subscribes: bool = True
    description: str = "Saves subscribed devices in a netCDF4 file"
    gui_tablabel_display: str = 'netCDF logging status'


class DeviceCustomConfig(pydantic.BaseModel):
    dt_sync: int = pydantic.Field(default=60, description='Time after which an open file is synced on disk')
    dt_newfile: int = pydantic.Field(default=3600, description='Time after which a new file is created')
    dt_newfile_unit: typing.Literal['none', 'seconds', 'hours', 'days'] = pydantic.Field(default='seconds')
    dt_update: int = pydantic.Field(default=2, description='Time after which an upate is sent to the gui')
    nc_bufsize: int = pydantic.Field(default=10, description='Number of values of a datakey buffered before '
                                                             'they are written to the file')
    dt_bufsync: float = pydantic.Field(default=10, description='Time after which the buffer is written to the file')
    clearqueue: bool = pydantic.Field(default=True, description='Flag if the buffer of the subscribed queue should '
                                                                'be emptied before start')
    zlib: bool = pydantic.Field(default=False, description='Flag if zlib compression shall be used for the netCDF data')
    size_newfile: int = pydantic.Field(default=500, description='Size of the file after which a new one is created')
    size_newfile_unit: typing.Literal['none', 'bytes', 'kB', 'MB'] = pydantic.Field(default='MB')
    datafolder: str = pydantic.Field(default='.', json_schema_extra={PROJECT_FOLDER: 'data'},
                                    description='Folder the data is saved to')
    fileextension: str = pydantic.Field(default='nc', description='File extension, if empty not used')
    fileprefix: str = pydantic.Field(default='redvypr', description='If empty not used')
    filepostfix: str = pydantic.Field(default='netcdfwriter', description='If empty not used')
    filedateformat: str = pydantic.Field(default='%Y-%m-%d_%H%M%S', description='Dateformat used in the filename, '
                                                                             'must be understood by datetime.strftime')
    filecountformat: str = pydantic.Field(default='04', description='Format of the counter. Add zero if trailing '
                                                                    'zeros are wished, followed by number of digits. '
                                                                    '04 becomes {:04d}')


def filename_of(config: dict, time_string: str, count: int) -> str:
    """Name (without folder) of a file."""
    parts = [config.get('fileprefix', '')]
    if config.get('filedateformat'):
        parts.append(time_string)
    countformat = config.get('filecountformat', '').rstrip('d')
    if countformat:
        parts.append(('{:' + countformat + 'd}').format(count))
    parts.append(config.get('filepostfix', ''))
    name = '_'.join(p for p in parts if p) or 'data'
    if config.get('fileextension'):
        name += '.' + config['fileextension']
    return name


def nc_name(name) -> str:
    """A name allowed for groups, variables and attributes of netCDF."""
    name = str(name).replace('/', '_').strip() or '_'
    return name


def attribute_value(value):
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, (str, int, float)):
        return value
    if isinstance(value, (list, tuple)) and value and all(isinstance(v, (int, float)) for v in value):
        return list(value)
    return '' if value is None else json.dumps(value, default=str)


def to_time(value) -> typing.Optional[float]:
    if isinstance(value, datetime.datetime):
        return value.timestamp()
    if isinstance(value, (int, float, numpy.number)):
        return float(value)
    return None


def as_column(value) -> tuple:
    """(kind, value) with kind 'number' (a float array) or 'str'."""
    if isinstance(value, str):
        return 'str', value
    if isinstance(value, (bytes, bytearray)):
        return 'str', bytes(value).hex()
    if isinstance(value, datetime.datetime):
        return 'number', numpy.asarray(value.timestamp())
    try:
        array = numpy.asarray(value)
        if array.dtype.kind in 'biuf':
            return 'number', array.astype(float)
        if array.dtype == object:       # e.g. a list of numbers with None
            return 'number', numpy.asarray(value, dtype=float)
    except (ValueError, TypeError):
        pass
    return 'str', json.dumps(value, default=str)


def leaves(value, path: tuple):
    """The entries of (nested) dictionaries with their paths."""
    if isinstance(value, dict) and value:
        for key, entry in value.items():
            yield from leaves(entry, path + (key,))
    else:
        yield path, value


class _Series:
    """One variable of the file with its time and the values not yet written."""

    def __init__(self, group, variable, kind, shape, name):
        self.group = group
        self.variable = variable
        self.kind = kind
        self.shape = shape
        self.name = name            # for messages and the status
        self.times = []
        self.values = []
        self.written = 0

    def append(self, t: float, value):
        self.times.append(t)
        self.values.append(value)

    def flush(self):
        if not self.times:
            return
        n, m = self.written, len(self.times)
        try:
            if self.kind == 'str':
                self.variable[n:n + m] = numpy.array(self.values, dtype=object)
            else:
                self.variable[n:n + m, ...] = numpy.stack(self.values)
            self.group.variables['time'][n:n + m] = numpy.asarray(self.times)
            self.written += m
        finally:
            self.times = []
            self.values = []


class NetCDFWriter:
    def __init__(self, device_info, config):
        self.device_info = device_info
        self.config = config
        self.file_count = 0
        self.packets_written = 0
        self.bytes_written = 0
        self.metadata = copy.deepcopy(config.get('metadata_snapshot') or {})
        self.errors = {}            # message -> number of times
        datefmt = config.get('filedateformat') or ''
        self.time_string = datetime.datetime.now().strftime(datefmt) if datefmt else ''
        factor = {'seconds': 1.0, 'hours': 3600.0, 'days': 86400.0}.get(str(config.get('dt_newfile_unit')).lower(), 0)
        self.dt_new_file_seconds = config.get('dt_newfile', 0) * factor
        factor = {'bytes': 1.0, 'kb': 1e3, 'mb': 1e6}.get(str(config.get('size_newfile_unit')).lower(), 0)
        self.size_new_file_bytes = config.get('size_newfile', 0) * factor
        self.nc = None
        self.filename = ''
        self._open_file()

    # --- files ---
    def create_logfile(self):
        """A new file; an existing one is never overwritten."""
        folder = self.config.get('datafolder') or '.'
        if not os.path.isdir(folder):
            raise FileNotFoundError(f'Data folder {folder} does not exist')
        filename = os.path.join(folder, filename_of(self.config, self.time_string, self.file_count))
        number = 2
        while os.path.exists(filename):
            if self.config.get('filecountformat'):
                self.file_count += 1
                filename = os.path.join(folder, filename_of(self.config, self.time_string, self.file_count))
            else:
                base, ext = os.path.splitext(os.path.join(folder, filename_of(self.config, self.time_string, 0)))
                filename = f'{base}_{number}{ext}'
                number += 1
        logger.info(f"Will create a new file: {filename}")
        return netCDF4.Dataset(filename, mode='w', format='NETCDF4', clobber=False), filename

    def _open_file(self):
        self.nc, self.filename = self.create_logfile()
        self.nc.redvypr_version = f"redvypr {redvypr.version}"
        self.t_file_created = self.t_last_sync = self.t_last_flush = time.time()
        self.packets_written = 0
        self.bytes_written = 0
        self.series = {}            # path of a datakey -> list of _Series
        self._groups = {}           # (parent path, name of the group) -> what it is for
        self._annotated = []        # (group or variable, address, is the group of a device)

    def close(self) -> dict:
        self.flush()
        status = self.get_current_status(closed_status=time.time())
        self.nc.close()
        logger.info(f"Closed file {self.filename}")
        return status

    def flush(self):
        """Writes all buffered values."""
        self.t_last_flush = time.time()
        for variants in self.series.values():
            for series in variants:
                try:
                    series.flush()
                except Exception as e:
                    self._error(f'{series.name}: could not be written ({e})')

    def check_rotation_and_flush(self, force_close=False):
        """Writes the buffer and syncs the file when due, starts a new file when due.
        Returns the status of a closed file, otherwise None."""
        if force_close:
            return self.close()
        now = time.time()
        if now - self.t_last_flush > self.config['dt_bufsync']:
            self.flush()
        if now - self.t_last_sync > self.config['dt_sync']:
            self.flush()
            self.nc.sync()
            self.t_last_sync = now
        self.bytes_written = os.path.getsize(self.filename)
        old_enough = 0 < self.dt_new_file_seconds <= now - self.t_file_created
        large_enough = 0 < self.size_new_file_bytes <= self.bytes_written
        if old_enough or large_enough:
            status = self.close()
            self.file_count += 1
            self._open_file()
            return status
        return None

    # --- metadata ---
    def set_metadata(self, metadata: dict):
        self.metadata = copy.deepcopy(metadata)
        for target, address, is_device in self._annotated:
            self._annotate(target, address, is_device)

    def _annotate(self, target, address: RedvyprAddress, is_device: bool):
        if not self.metadata:
            return
        try:
            metadata = self.metadata
            if is_device:       # metadata of single datakeys belong to their variables
                metadata = {k: v for k, v in metadata.items() if RedvyprAddress(k).datakey is None}
            entries = redvypr.metadata.get_metadata({'metadata': metadata}, address, mode='merge')
            for key, value in entries.items():
                name = nc_name(key)
                if name.startswith('_') or name == 'redvypr_address':
                    name = 'meta' + name
                target.setncattr(name, attribute_value(value))
        except Exception as e:
            self._error(f'{address}: metadata not written ({e})')

    # --- data ---
    def _error(self, message: str):
        if message not in self.errors:
            logger.warning(message)
        self.errors[message] = self.errors.get(message, 0) + 1

    def _group(self, parent, parent_path: tuple, name: str, owner):
        """The group of owner below parent; another name if the name belongs to something else."""
        candidate, number = nc_name(name), 2
        while self._groups.get((parent_path, candidate), owner) != owner:
            candidate = f'{nc_name(name)}_{number}'
            number += 1
        self._groups[(parent_path, candidate)] = owner
        if candidate not in parent.groups:
            parent.createGroup(candidate)
        return parent.groups[candidate], parent_path + (candidate,)

    def _device_group(self, data) -> tuple:
        address = RedvyprAddress(data)
        if address.uuid == self.device_info['hostinfo']['uuid']:
            host = self.device_info['hostinfo']['host']
        else:
            host = f"{address.host}__UUID__{address.uuid}"
        group, path = self.nc, ()
        for name in (host, address.publisher, address.device):
            is_new = nc_name(name) not in group.groups
            group, path = self._group(group, path, name, ('node', name))
        if is_new:
            group.redvypr_address = address.to_address_string()
            self._annotated.append((group, address, True))
            self._annotate(group, address, True)
        return group, path

    def _get_series(self, data, device_group, device_path: tuple, keys: tuple, kind: str, shape: tuple) -> _Series:
        """The series of a datakey with this kind and shape, created if necessary."""
        variants = self.series.setdefault(device_path + keys, [])
        for series in variants:
            if series.kind == kind and series.shape == shape:
                return series
        group, path = device_group, device_path
        for key in keys[:-1]:
            group, path = self._group(group, path, key, ('node', key))
        key = keys[-1]
        owner = ('node', key) if not variants else ('variant', key, len(variants))
        name = key if not variants else f'{nc_name(key)}_{len(variants) + 1}'
        group, path = self._group(group, path, name, owner)
        datakey = str(keys[0]) + ''.join(f'[{k!r}]' for k in keys[1:])
        address = RedvyprAddress(data, datakey=datakey)
        variable_name = nc_name(key)
        if variable_name == 'time':
            variable_name = 'time_data'
        if 'time' not in group.dimensions:
            group.createDimension('time', None)
            t = group.createVariable('time', float, ('time',))
            t.units = 'seconds since 1970-01-01 00:00:00'
        dimensions = ['time']
        for i, size in enumerate(shape):
            group.createDimension(f'{variable_name}_n_{i}', size)
            dimensions.append(f'{variable_name}_n_{i}')
        if kind == 'str':
            variable = group.createVariable(variable_name, str, ('time',))
        else:
            chunk = max(1, min(1024, 8192 // max(1, int(numpy.prod(shape)))))
            variable = group.createVariable(variable_name, float, dimensions, zlib=self.config.get('zlib', False),
                                            chunksizes=(chunk,) + shape)
        for target in (group, variable):
            target.redvypr_address = address.to_address_string()
        self._annotated.append((variable, address, False))
        self._annotate(variable, address, False)
        series = _Series(group, variable, kind, shape, datakey)
        variants.append(series)
        return series

    def _add_value(self, data, device_group, device_path, keys, value, t, times):
        variants = self.series.get(device_path + keys, [])
        if value is None:           # a gap in a numeric series
            for series in variants:
                if series.kind == 'number':
                    series.append(t, numpy.full(series.shape, numpy.nan))
                    break
            return
        kind, column = as_column(value)
        # A packet with a list of times holds several time steps of the datakeys of that length
        steps = None
        if times is not None:
            if kind == 'number' and column.ndim >= 1 and len(column) == len(times):
                steps = column
            elif kind == 'str' and isinstance(value, (list, tuple)) and len(value) == len(times):
                steps = [str(v) for v in value]
        rows = [(t, column)] if steps is None else list(zip(times, steps))
        for t_row, row in rows:
            shape = () if kind == 'str' else numpy.shape(row)
            row_kind = kind
            if 0 in shape:
                continue
            if row_kind == 'number' and len(variants) >= MAX_SHAPES and \
                    not any(s.kind == 'number' and s.shape == shape for s in variants):
                row_kind, shape, row = 'str', (), json.dumps(row.tolist())
            series = self._get_series(data, device_group, device_path, keys, row_kind, shape)
            series.append(t_row, row)
            if len(series.times) >= self.config['nc_bufsize']:
                series.flush()

    def add_datapacket(self, data):
        """Adds the data of a packet."""
        keys = [k for k in data.keys() if not str(k).startswith('_') and k != 't']
        if not keys:
            return
        t = data.get('t')
        times = None
        if isinstance(t, (list, tuple, numpy.ndarray)):
            times = [to_time(v) for v in t]
            if not times or None in times:
                times = None
            t = times[0] if times else None
        t = to_time(t)
        if t is None:
            t = to_time(data.get('_redvypr', {}).get('t'))
        if t is None:
            t = time.time()
        device_group, device_path = self._device_group(data)
        for key in keys:
            for path, value in leaves(data[key], (key,)):
                try:
                    self._add_value(data, device_group, device_path, path, value, t, times)
                except Exception as e:
                    self._error(f"{RedvyprAddress(data).device} {'/'.join(map(str, path))}: not stored ({e})")
        self.packets_written += 1

    # --- status ---
    def get_nc_structure(self, nc_object=None):
        """ Recursively scans the NetCDF structure """
        nc_object = self.nc if nc_object is None else nc_object
        structure = {'attributes': {a: nc_object.getncattr(a) for a in nc_object.ncattrs()},
                     'variables': {}, 'groups': {}}
        for name, variable in nc_object.variables.items():
            structure['variables'][name] = {
                'shape': variable.shape,
                'dimensions': variable.dimensions,
                'attributes': {a: variable.getncattr(a) for a in variable.ncattrs()}}
        for name, group in nc_object.groups.items():
            structure['groups'][name] = self.get_nc_structure(group)
        return structure

    def get_current_status(self, closed_status=-1):
        """ Generates status dictionary for queue communication """
        self.bytes_written = os.path.getsize(self.filename)
        self.nc.filename = self.filename
        self.nc.filename_full = os.path.realpath(self.filename)
        self.nc.closed = closed_status
        self.nc.bytes_written = self.bytes_written
        self.nc.packets_written = self.packets_written
        return {'_deviceinfo': {
            'filename': self.filename,
            'filename_full': os.path.realpath(self.filename),
            'created': self.t_file_created,
            'closed': closed_status,
            'bytes_written': self.bytes_written,
            'packets_written': self.packets_written,
            'errors': dict(self.errors),
            'nc_structure': self.get_nc_structure() if closed_status == -1 else {}}}


def _send(statusqueue, status):
    if statusqueue is not None:
        try:
            statusqueue.put_nowait(status)
        except queue.Full:
            pass


def start(device_info, config, dataqueue=None, datainqueue=None, statusqueue=None):
    logger.debug('Starting netCDF writer')
    if config.get('clearqueue'):
        while not datainqueue.empty():
            try:
                datainqueue.get(block=False)
            except Exception:
                break
    try:
        writer = NetCDFWriter(device_info, config)
    except Exception as e:
        logger.error(f'Could not create the netCDF file: {e}')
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
            logger.warning('netCDF writer', exc_info=True)
            _send(statusqueue, {'error': str(e)})
    try:
        _send(statusqueue, writer.close())
    except Exception as e:
        logger.error(f'Could not close the file: {e}', exc_info=True)
        _send(statusqueue, {'error': str(e)})
    logger.info('netCDF writer stopped')


class Device(RedvyprDevice):
    """
    netCDF writer device
    """

    def thread_start(self, config=None):
        if config is None:
            config = self.custom_config.model_dump()
            # metadata published before the start of the writer
            config['metadata_snapshot'] = self.redvypr._copy_metadata()
        return super().thread_start(config=config)


class RedvyprDeviceWidget(RedvyprdevicewidgetSimple):
    """Settings and written files of a file writer; also used by the XLSX writer."""
    CONFIG = DeviceCustomConfig
    #: (field of the configuration, label) after which a new file is created
    NEWFILE = (('dt_newfile', 'New file after time'), ('size_newfile', 'New file after size'))
    #: entry of the status with the content of the file
    STRUCTURE = 'nc_structure'
    #: (field of the configuration, label)
    NAME_PARTS = (('fileprefix', 'Prefix'), ('filedateformat', 'Date/time'), ('filecountformat', 'Counter'),
                  ('filepostfix', 'Postfix'), ('fileextension', 'Extension'))

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.tabs = QtWidgets.QTabWidget()
        self.layout.addWidget(self.tabs)
        self._create_settings()
        self._create_status()
        self.config_to_widgets()
        self.device.config_changed_signal.connect(self.config_to_widgets)
        self.queue_timer = QtCore.QTimer(self)
        self.queue_timer.timeout.connect(self.read_status)
        self.queue_timer.start(500)

    def _create_settings(self):
        self.settings = QtWidgets.QWidget()
        form = QtWidgets.QFormLayout(self.settings)
        folder = QtWidgets.QHBoxLayout()
        self.folder_edit = QtWidgets.QLineEdit()
        self.folder_edit.editingFinished.connect(self.widgets_to_config)
        button = QtWidgets.QPushButton('Choose ...')
        button.clicked.connect(self.choose_folder)
        folder.addWidget(self.folder_edit)
        folder.addWidget(button)
        form.addRow('Folder', folder)
        self.name_widgets = {}
        for field, label in self.NAME_PARTS:
            row = QtWidgets.QHBoxLayout()
            check = QtWidgets.QCheckBox()
            edit = QtWidgets.QLineEdit()
            check.toggled.connect(self.widgets_to_config)
            check.toggled.connect(edit.setEnabled)
            edit.editingFinished.connect(self.widgets_to_config)
            row.addWidget(check)
            row.addWidget(edit)
            form.addRow(label, row)
            self.name_widgets[field] = (check, edit)
        self.preview = QtWidgets.QLabel()
        form.addRow('File name', self.preview)
        self.newfile_spins = {}
        for field, label in self.NEWFILE:
            row = QtWidgets.QHBoxLayout()
            spin = QtWidgets.QSpinBox()
            spin.setRange(0, 10 ** 9)
            spin.valueChanged.connect(self.widgets_to_config)
            row.addWidget(spin, 1)
            combo = None
            if field + '_unit' in self.CONFIG.model_fields:
                combo = QtWidgets.QComboBox()
                combo.addItems(typing.get_args(self.CONFIG.model_fields[field + '_unit'].annotation))
                combo.currentTextChanged.connect(self.widgets_to_config)
                row.addWidget(combo)
            form.addRow(label, row)
            self.newfile_spins[field] = (spin, combo)
        self._add_settings(form)
        self.config_widgets.append(self.settings)
        self.tabs.addTab(self.settings, 'Settings')

    def _add_settings(self, form):
        """Further settings of this writer."""
        self.zlib_check = QtWidgets.QCheckBox('Compress the data (zlib)')
        self.zlib_check.toggled.connect(self.widgets_to_config)
        form.addRow('', self.zlib_check)

    def _settings_to_widgets(self, config):
        self.zlib_check.setChecked(config.zlib)

    def _widgets_to_settings(self, config):
        config.zlib = self.zlib_check.isChecked()

    def _create_status(self):
        status = QtWidgets.QWidget()
        layout = QtWidgets.QVBoxLayout(status)
        self.error_label = QtWidgets.QLabel()
        self.error_label.setWordWrap(True)
        self.error_label.setStyleSheet('color: #d04437')
        self.error_label.setVisible(False)
        self.filetable = QtWidgets.QTableWidget(0, 5)
        self.filetable.setHorizontalHeaderLabels(['File', 'Bytes', 'Packets', 'Created', 'Closed'])
        self.filetable.setEditTriggers(QtWidgets.QAbstractItemView.EditTrigger.NoEditTriggers)
        self.tree = dict_qtree_widget.Dictqtreewidget(dataname='content of the file', show_datatype=False)
        layout.addWidget(self.error_label)
        layout.addWidget(self.filetable, 1)
        layout.addWidget(self.tree, 2)
        self.tabs.addTab(status, 'Files')

    def choose_folder(self):
        folder = QtWidgets.QFileDialog.getExistingDirectory(self, 'Data folder', self.folder_edit.text())
        if folder:
            self.folder_edit.setText(folder)
            self.widgets_to_config()

    def config_to_widgets(self):
        config = self.device.custom_config
        self._filling = True
        self.folder_edit.setText(config.datafolder)
        for field, (check, edit) in self.name_widgets.items():
            value = getattr(config, field)
            check.setChecked(bool(value))
            edit.setEnabled(bool(value))
            edit.setText(value or self.CONFIG.model_fields[field].default)
        for field, (spin, combo) in self.newfile_spins.items():
            spin.setValue(getattr(config, field))
            if combo is not None:
                combo.setCurrentText(getattr(config, field + '_unit'))
        self._settings_to_widgets(config)
        self._filling = False
        self._update_preview()

    def widgets_to_config(self, *_args):
        if getattr(self, '_filling', True):
            return
        config = self.device.custom_config
        config.datafolder = self.folder_edit.text()
        for field, (check, edit) in self.name_widgets.items():
            setattr(config, field, edit.text() if check.isChecked() else '')
        for field, (spin, combo) in self.newfile_spins.items():
            setattr(config, field, spin.value())
            if combo is not None:
                setattr(config, field + '_unit', combo.currentText())
        self._widgets_to_settings(config)
        self._update_preview()

    def _update_preview(self):
        config = self.device.custom_config.model_dump()
        try:
            datefmt = config['filedateformat']
            text = filename_of(config, datetime.datetime.now().strftime(datefmt) if datefmt else '', 0)
        except Exception as e:
            text = f'not a valid format: {e}'
        self.preview.setText(text)

    def start_clicked(self):
        if self.startbutton.isChecked():
            self.widgets_to_config()
            self.error_label.setVisible(False)
            self.tabs.setCurrentIndex(1)
        super().start_clicked()

    def read_status(self):
        while True:
            try:
                status = self.device.statusqueue.get_nowait()
            except queue.Empty:
                return
            self.show_status(status)

    def show_status(self, status: dict):
        if 'error' in status:
            self.error_label.setText(status['error'])
            self.error_label.setVisible(True)
            return
        info = status.get('_deviceinfo')
        if info is None:
            return
        row = next((r for r in range(self.filetable.rowCount())
                    if self.filetable.item(r, 0).toolTip() == info['filename_full']), None)
        if row is None:
            row = 0
            self.filetable.insertRow(0)

        def timestr(t):
            return datetime.datetime.fromtimestamp(t).strftime('%Y-%m-%d %H:%M:%S') if t > 0 else ''

        texts = [os.path.basename(info['filename']), str(info['bytes_written']), str(info['packets_written']),
                 timestr(info['created']), timestr(info['closed'])]
        for column, text in enumerate(texts):
            self.filetable.setItem(row, column, QtWidgets.QTableWidgetItem(text))
        self.filetable.item(row, 0).setToolTip(info['filename_full'])
        self.filetable.resizeColumnsToContents()
        if info['errors']:
            self.error_label.setText('\n'.join(f'{n}x {m}' for m, n in list(info['errors'].items())[-5:]))
            self.error_label.setVisible(True)
        if info[self.STRUCTURE]:
            bar = self.tree.verticalScrollBar()
            position = bar.value()
            self.tree.reload_data(info[self.STRUCTURE])
            bar.setSliderPosition(position)
