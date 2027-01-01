"""
The recorded data of a measurement (or another event with a start and an end, see redvypr.events): which packets the
databases have of it, whether its datastreams are complete, and the export into files. The packets are read as by the
database replay and written by the file writers of redvypr, no device is needed. Without a gui, the window is
redvypr.widgets.redvypr_measurement_data_widget.

    with Recording(event, candidates(redvypr)) as recording:
        result = check(recording)
        for stream in result.streams:
            print(stream.name, stream.num, stream.state(result))
        export(recording, 'exports', ['netcdf'], result=result, metadata=redvypr._copy_metadata())
"""
import array
import collections
import dataclasses
import datetime
import glob
import logging
import os
import re
import shutil
import time
import typing

import numpy as np
import yaml

from redvypr import project
from redvypr import items as redvypr_items
from redvypr import metadata_sources as ms
from redvypr.datasource import DataSourceConfig, open_datasource
from redvypr.metadata import to_datetime
from redvypr.redvypr_address import RedvyprAddress
from redvypr.serialize import deserialize_json

logger = logging.getLogger('redvypr.measurement_data')

UTC = datetime.timezone.utc
SQLITE_FILES = ('.sqlite', '.sqlite3', '.db')
CSV, NETCDF, XLSX = FORMATS = 'csv', 'netcdf', 'xlsx'
GAP_FACTOR, GAP_MIN = 5, 5.0        # a gap is longer than this many usual intervals and than this time [s]
PROGRESS = 200                      # packets between two calls of progress()
CHUNK = 2000                        # packets between two writes of a csv file


def has_period(event) -> bool:
    """True for an event which has recorded data: it has started, and not ended at the same moment."""
    return event.tstart is not None and (event.tend is None or event.tend > event.tstart)


# --- where the data are ---
def _files_of_writer(config) -> list:
    """The files a SQLite writer has written with its present configuration."""
    folder, name = os.path.split(os.path.abspath(config.filepath))
    stem, extension = os.path.splitext(name)
    pattern = os.path.splitext(config.file_format)[0]
    pattern = glob.escape(stem).join(glob.escape(part) for part in pattern.split('{name}'))
    pattern = re.sub(r'\{[^}]*\}', '*', pattern)
    found = glob.glob(os.path.join(glob.escape(folder), pattern + '*' + glob.escape(extension)))
    return [os.path.join(folder, name)] + sorted(found)


def candidates(redvypr) -> typing.List[DataSourceConfig]:
    """
    The databases which can have the data: the data sources, those the devices write or replay, and the SQLite files in
    the folder "data" of the project. Files which are not there are left out, except the ones of the data sources.
    """
    out, seen = [], set()

    def add(config, always=False):
        if config.dbtype == 'sqlite':
            path = os.path.abspath(config.filepath) if config.filepath else ''
            if not always and not os.path.isfile(path):
                return
            key = os.path.normcase(path)
        else:
            key = config.host, config.port, config.dbname
        if key not in seen:
            seen.add(key)
            out.append(config)

    def add_file(path):
        add(DataSourceConfig(name=os.path.basename(path), filepath=path))

    for config in redvypr.datasources:
        add(config, always=True)
    for entry in redvypr.devices:
        custom = entry['device'].custom_config
        database = getattr(custom, 'database', None)
        if getattr(database, 'dbtype', None) == 'sqlite' and hasattr(database, 'file_format'):
            for path in _files_of_writer(database):
                add_file(path)
        elif getattr(database, 'dbtype', None) == 'timescaledb':
            add(DataSourceConfig(name=entry['device'].name, dbtype='timescaledb', host=database.host, port=database.port,
                                 dbname=database.dbname, user=database.user, password=database.password))
        for database in getattr(custom, 'databases', None) or []:
            if isinstance(database, DataSourceConfig):
                add(database)
    if redvypr.project is not None:
        folder = os.path.join(redvypr.project.folder, project.DATA)
        for path in sorted(glob.glob(os.path.join(glob.escape(folder), '**', '*'), recursive=True)):
            if path.lower().endswith(SQLITE_FILES):
                add_file(path)
    return out


def writer_notes(redvypr, event) -> typing.List[str]:
    """Why the end of a measurement can be missing at the moment: writers which keep the data in the memory."""
    out = []
    for entry in redvypr.devices:
        device = entry['device']
        database = getattr(device.custom_config, 'database', None)
        if getattr(database, 'storage', None) == 'memory' and device.thread_running():
            end = event.tend.timestamp() if event.tend else time.time()
            if time.time() - end < 2 * database.dt_backup:
                out.append(f'{device.name} copies its data to the file every {database.dt_backup} s, so the last ones can '
                           'be missing. Stop it or check again later.')
    return out


class Recording:
    """The packets of the period of an event in several databases, a context manager."""

    def __init__(self, event, sources: typing.Iterable[DataSourceConfig], progress=None):
        """progress(text, done, total) may raise LoadCancelled."""
        from redvypr.devices.db import db_replay
        if not has_period(event):
            raise ValueError('The event has no start and end, so there are no data of it')
        self.event = event
        self.t_start = event.tstart.timestamp()
        self.t_end = event.tend.timestamp() if event.tend is not None else time.time()
        self.names = []             # databases with packets of the period
        self.problems = []          # texts, of databases which could not be read
        self.searched = 0
        self.total = 0              # packets, as far as they are counted: also commands and copies
        self._readers, self._tables = [], []
        sources = list(sources)
        try:
            for number, config in enumerate(sources):
                if progress is not None:
                    progress('Searching the databases', number, len(sources))
                reader = None
                try:
                    reader = open_datasource(config)
                    tables = db_replay.packet_tables(reader)
                    counts = [db_replay.count_packets(reader, t, self.t_start, self.t_end) for t in tables]
                except Exception as e:
                    logger.debug(f'{config.name} not read', exc_info=True)
                    self.problems.append(f'{config.name} could not be read: {e}')
                    if reader is not None:
                        reader.close()
                    continue
                self.searched += 1
                if not tables:
                    self.problems.append(f'{config.name} has no table with whole packets (type redvypr_datapacket)')
                if sum(counts):
                    self.names.append(config.name)
                    self.total += sum(counts)
                    self._readers.append(reader)
                    self._tables += [(reader, table) for table, n in zip(tables, counts) if n]
                else:
                    reader.close()
        except BaseException:
            self.close()
            raise

    def close(self):
        for reader in self._readers:
            reader.close()
        self._readers, self._tables = [], []

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        self.close()
        return False

    def packets(self, text='Reading', progress=None):
        """(time received, packet) in the order of the time. A packet which is in several databases is given once."""
        from redvypr.devices.db.db_config_util import packet_uid
        from redvypr.devices.db.db_replay import merged_packets
        recent, seen = collections.deque(), set()
        for number, (t, data) in enumerate(merged_packets(self._tables, self.t_start, self.t_end)):
            if progress is not None and number % PROGRESS == 0:
                progress(text, number, self.total)
            data = deserialize_json(data) if isinstance(data, str) else data
            if not data or '_redvypr' not in data or '_redvypr_command' in data:
                continue
            if len(self._tables) > 1:       # SQLite and TimescaleDB write the same packet in another way
                while recent and t - recent[0][0] > 1:
                    seen.discard(recent.popleft()[1])
                uid = packet_uid(data), data['_redvypr'].get('numpacket'), data['_redvypr'].get('publisher')
                if uid in seen:
                    continue
                seen.add(uid)
                recent.append((t, uid))
            yield t, data

    def metadata(self, instance: typing.Optional[dict] = None) -> dict:
        """
        The metadata valid during the period, of the databases and of a storage (the one of a running redvypr), as the
        writers need it: without limits in time, as they ask for the metadata of now.
        """
        sources = [(r.config.name, ms.tag_storage(r.metadata_storage(), f'db:{r.config.name}', force=True))
                   for r in self._readers]
        storage, _conflicts = ms.merge_storages(sources + ([('instance', instance)] if instance else []))
        return valid_during(storage, self.t_start, self.t_end)


def valid_during(storage: dict, t_start: float, t_end: float) -> dict:
    """The entries of a metadata storage valid in a period (of several the latest one), without limits in time."""
    begin = datetime.datetime.min.replace(tzinfo=UTC)
    start, end = (datetime.datetime.fromtimestamp(t, UTC) for t in (t_start, t_end))
    out = {}
    for address, entries in storage.items():
        if redvypr_items.parse_item_address(address):
            continue
        found = []
        for entry in entries:
            constraints = dict(entry.get('constraints') or {})
            valid_from = to_datetime(constraints.pop('valid_from', None)) or begin
            valid_until = to_datetime(constraints.pop('valid_until', None))
            if valid_from <= end and (valid_until is None or valid_until > start):
                found.append((valid_from, {**entry, 'constraints': constraints}))
        if found:
            out[address] = [entry for _t, entry in sorted(found, key=lambda x: x[0])]
    return out


# --- check ---
@dataclasses.dataclass
class StreamCheck:
    name: str
    address: str
    num: int = 0                            # packets with the datastream
    invalid: int = 0                        # of them without a value (nan, empty)
    t_first: typing.Optional[float] = None
    t_last: typing.Optional[float] = None
    interval: typing.Optional[float] = None         # usual time between two packets (median) [s]
    gaps: list = dataclasses.field(default_factory=list)        # [(from, to)], also at the start and the end
    minimum: typing.Optional[float] = None
    maximum: typing.Optional[float] = None
    found: list = dataclasses.field(default_factory=list)       # addresses of the packets
    problem: str = ''                       # the address cannot be used

    def state(self, result) -> str:
        """What is wrong in the period of a Check, 'complete' if nothing is."""
        from redvypr.geodesy import format_duration

        def duration(gap):
            seconds = gap[1] - gap[0]
            return f'{seconds:.0f} s' if seconds < 120 else format_duration(seconds)
        if self.problem:
            return self.problem
        if not self.num:
            return 'no data'
        out = []
        inner = [g for g in self.gaps if g[0] != result.t_start and g[1] != result.t_end]
        for gap in self.gaps:
            if gap[0] == result.t_start:
                out.append(f'starts {duration(gap)} late')
        if inner:
            longest = duration(max(inner, key=lambda g: g[1] - g[0]))
            out.append(f'gap of {longest}' if len(inner) == 1 else f'{len(inner)} gaps, up to {longest}')
        for gap in self.gaps:
            if gap[1] == result.t_end and gap[0] != result.t_start:
                out.append(f'ends {duration(gap)} early')
        if self.invalid:
            out.append(f'{self.invalid} without a value')
        if len(self.found) > 1:
            out.append(f'{len(self.found)} sources')
        return ', '.join(out) or 'complete'


@dataclasses.dataclass
class Check:
    t_start: float
    t_end: float
    streams: typing.List[StreamCheck]
    databases: typing.List[str]             # names of the ones with data of the period
    problems: typing.List[str]
    packets: int = 0                        # all packets of the period
    devices: typing.List[str] = dataclasses.field(default_factory=list)     # which sent them

    @property
    def complete(self) -> bool:
        return bool(self.packets) and all(s.state(self) == 'complete' for s in self.streams)


def _range(value) -> typing.Optional[tuple]:
    """(smallest, largest) number of a value, (None, None) of something else, None: it has no value."""
    if value is None or (isinstance(value, (str, bytes, list, tuple, dict)) and len(value) == 0):
        return None
    try:
        numbers = np.asarray(value)
        if numbers.dtype.kind not in 'biuf':
            return None, None
        numbers = numbers[np.isfinite(numbers)]
    except (ValueError, TypeError):
        return None, None
    return (float(numbers.min()), float(numbers.max())) if numbers.size else None


def find_gaps(times, t_start: float, t_end: float) -> tuple:
    """(usual interval, [(from, to)] without data) of the times of the packets in a period."""
    times = np.sort(np.asarray(times, dtype=float))
    if not len(times):
        return None, [(t_start, t_end)]
    interval = float(np.median(np.diff(times))) if len(times) > 1 else None
    limit = max(GAP_FACTOR * (interval or 0), GAP_MIN)
    edges = np.concatenate(([t_start], times, [t_end]))
    return interval, [(float(edges[i]), float(edges[i + 1])) for i in np.nonzero(np.diff(edges) > limit)[0]]


def check(recording: Recording, progress=None) -> Check:
    """Reads all packets of the period and looks for the datastreams of the event."""
    from redvypr.devices.db.db_config_util import packet_header
    streams, addresses = [], []
    for name, text in (recording.event.datastreams or {}).items():
        stream, address = StreamCheck(name, str(text)), None
        try:
            address = RedvyprAddress(text)
            if not address.datakey:
                raise ValueError('no datakey')
        except Exception as e:
            stream.problem, address = f'the address cannot be read ({e})', None
        streams.append(stream)
        addresses.append(address)
    result = Check(recording.t_start, recording.t_end, streams, list(recording.names), list(recording.problems))
    times = [array.array('d') for _ in streams]
    devices = {}
    for t, data in recording.packets('Checking the packets', progress):
        result.packets += 1
        devices.setdefault(str(data['_redvypr'].get('device')))
        for stream, address, received in zip(streams, addresses, times):
            if address is None:
                continue
            try:
                value = address(data)
            except Exception:           # not in this packet
                continue
            received.append(t)
            source = packet_header(data)['address']
            if source not in stream.found:
                stream.found.append(source)
            limits = _range(value)
            if limits is None:
                stream.invalid += 1
            elif limits[0] is not None:
                stream.minimum = limits[0] if stream.minimum is None else min(stream.minimum, limits[0])
                stream.maximum = limits[1] if stream.maximum is None else max(stream.maximum, limits[1])
    for stream, received in zip(streams, times):
        stream.num = len(received)
        if received:
            stream.t_first, stream.t_last = min(received), max(received)
        stream.interval, stream.gaps = find_gaps(received, recording.t_start, recording.t_end)
    result.devices = sorted(devices)
    return result


# --- export ---
@dataclasses.dataclass
class Export:
    folder: str
    files: typing.List[str]
    packets: int                            # written ones
    warnings: typing.List[str]


def folder_name(event) -> str:
    """Name of the folder (and files) of an export: start and name, so they are sorted by the time."""
    name = re.sub(r'[^\w\-]+', '_', event.name or str(event.num)).strip('_')[:60]
    return f'{event.tstart.astimezone(UTC):%Y-%m-%d_%H%M%S}' + (f'_{name}' if name else '')


def _new_folder(parent: str, name: str) -> str:
    os.makedirs(parent, exist_ok=True)
    number = 1
    while True:
        folder = os.path.join(parent, name if number == 1 else f'{name}_{number}')
        try:
            os.mkdir(folder)
            return folder
        except FileExistsError:
            number += 1


def _only(data: dict, addresses: list) -> typing.Optional[dict]:
    """The packet with the datakeys of these datastreams only, None if it has none of them."""
    keys = set()
    for address in addresses:
        if address.matches(data):
            keys.add(address.datakey if address.datakey in data else str(address.datakey).split('[', 1)[0])
    return {k: v for k, v in data.items() if str(k).startswith('_') or k == 't' or k in keys} if keys else None


def _writer(kind, folder, name, result, metadata, hostinfo):
    """A writer of redvypr for one file without a time or size after which it starts a new one."""
    from redvypr.devices.fileio.csv_writer import csv_writer
    from redvypr.devices.fileio.netcdf_writer import netcdf_writer
    from redvypr.devices.fileio.xlsx_writer import xlsx_writer
    module = {CSV: csv_writer, NETCDF: netcdf_writer, XLSX: xlsx_writer}[kind]
    settings = {'datafolder': folder, 'fileprefix': name, 'filepostfix': '', 'filedateformat': '', 'filecountformat': '',
                'dt_newfile_unit': 'none'}
    if kind == CSV:
        settings['datastreams'] = [
            csv_writer.csv_datastream_config(
                address=s.address, comment=s.name,
                address_found=RedvyprAddress(s.found[0], datakey=RedvyprAddress(s.address).datakey).to_address_string()
                if s.found else '') for s in result.streams if not s.problem]
    elif kind == NETCDF:
        settings.update(zlib=True, nc_bufsize=1000)
    else:
        settings.update(rows_newfile=0, dt_sync=0)
    if kind != XLSX:
        settings['size_newfile_unit'] = 'none'
    config = module.DeviceCustomConfig(**settings).model_dump()
    config['metadata_snapshot'] = metadata
    if kind == CSV:
        return csv_writer.CsvWriter(config)
    return (netcdf_writer.NetCDFWriter if kind == NETCDF else xlsx_writer.XlsxWriter)({'hostinfo': hostinfo}, config)


def _isotime(t) -> typing.Optional[str]:
    return None if t is None else datetime.datetime.fromtimestamp(t, UTC).isoformat()


def description(event, result: Check, everything: bool) -> dict:
    """The measurement and its check, for the file measurement.yaml."""
    streams = []
    for s in result.streams:
        entry = {'name': s.name, 'address': s.address, 'state': s.state(result), 'packets': s.num,
                 'first': _isotime(s.t_first), 'last': _isotime(s.t_last), 'interval': s.interval, 'minimum': s.minimum,
                 'maximum': s.maximum, 'sources': s.found, 'gaps': [[_isotime(a), _isotime(b)] for a, b in s.gaps]}
        streams.append({k: v for k, v in entry.items() if v not in (None, [])})
    return {'measurement': event.model_dump(mode='json', exclude_none=True),
            'export': {'from': _isotime(result.t_start), 'to': _isotime(result.t_end),
                       'content': 'all data of the period' if everything else 'the datastreams of the measurement',
                       'databases': result.databases, 'packets in the period': result.packets, 'devices': result.devices},
            'datastreams': streams}


def export(recording: Recording, parent: str, formats: typing.Iterable[str], result: typing.Optional[Check] = None,
           everything: bool = False, metadata: typing.Optional[dict] = None, hostinfo: typing.Optional[dict] = None,
           progress=None) -> Export:
    """
    Writes the packets of the period into a new folder within parent, one file per format, and measurement.yaml with the
    event and the check. everything: all data of the period, not only the datastreams of the event (csv: always only
    these). metadata: storage of redvypr (units etc.), joined with the one of the databases. Nothing is left if it
    does not get to the end.
    """
    from redvypr.devices.fileio.netcdf_writer.netcdf_writer import attribute_value
    event, formats = recording.event, list(dict.fromkeys(formats))
    unknown = set(formats) - set(FORMATS)
    if unknown or not formats:
        raise ValueError(f'Unknown format {", ".join(unknown)}' if unknown else 'No format chosen')
    if result is None:
        result = check(recording, progress)
    usable = [s for s in result.streams if not s.problem]
    if not result.packets:
        raise ValueError('There are no data of this time')
    if not any(s.num for s in usable) and (CSV in formats or not everything):
        raise ValueError('There are no data of the datastreams of the measurement')
    addresses = [RedvyprAddress(s.address) for s in usable]
    valid = recording.metadata(metadata)
    folder = _new_folder(parent, folder_name(event))
    name, writers, files, written = os.path.basename(folder), {}, [], 0
    try:
        for kind in formats:
            writers[kind] = _writer(kind, folder, name, result, valid, hostinfo or {'host': '', 'uuid': ''})
        if NETCDF in writers:
            for key, value in event.model_dump(mode='json', exclude_none=True).items():
                writers[NETCDF].nc.setncattr(f'measurement_{key}', attribute_value(value))
        for _t, data in recording.packets('Writing the packets', progress):
            part = data if everything else _only(data, addresses)
            if part is None:
                continue
            written += 1
            for kind, writer in writers.items():
                writer.add_datapacket(part)
                if kind == XLSX:                # a new file if a sheet is full
                    closed = writer.check_rotation_and_flush()
                    if closed:
                        files.append(closed['_deviceinfo']['filename'])
                elif kind == CSV and written % CHUNK == 0:
                    writer.write_rows()
        if progress is not None:
            progress('Saving the files', 0, 0)
        for writer in writers.values():
            files.append(writer.close()['_deviceinfo']['filename'])
        path = os.path.join(folder, 'measurement.yaml')
        with open(path, 'w', encoding='utf-8') as f:
            yaml.safe_dump(description(event, result, everything), f, sort_keys=False, allow_unicode=True)
        files.append(path)
    except BaseException:
        for writer in writers.values():
            handle = getattr(writer, 'nc', None) or getattr(writer, 'file', None)
            try:
                if handle is not None:
                    handle.close()
            except Exception:                   # closed already
                logger.debug('not closed', exc_info=True)
        shutil.rmtree(folder, ignore_errors=True)       # made above, so there is nothing else in it
        raise
    warnings = [f'{kind}: {message}' + (f' ({n} times)' if n > 1 else '')
                for kind, writer in writers.items() for message, n in writer.errors.items()]
    return Export(folder, files, written, warnings)
