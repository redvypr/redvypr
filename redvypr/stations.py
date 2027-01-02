"""
Stations: named positions (planned CTD casts, moorings, waypoints, ...) as items of the type
'station' in the metadata (see redvypr.items). They are saved in item libraries, usually in a library
made for stations only.
"""
import collections
import copy
import csv
import io
import json
import os
import re
import time
import typing

import pydantic

from redvypr import items as redvypr_items
from redvypr import metadata_sources

STATION_TYPES = ('CTD', 'mooring', 'waypoint', 'sample', 'port')


@redvypr_items.register_item_type
class Station(redvypr_items.Item):
    """A named position. The id is the name shown on a map."""
    ITEMTYPE: typing.ClassVar[str] = 'station'
    REVISION: typing.ClassVar[int] = 1
    HIDDEN_FIELDS: typing.ClassVar[tuple] = redvypr_items.FIELDS_OF_THINGS
    lat: typing.Optional[float] = pydantic.Field(default=None, ge=-90, le=90,
                                                 description='Latitude [degrees, north is positive]')
    lon: typing.Optional[float] = pydantic.Field(default=None, ge=-360, le=360,
                                                 description='Longitude [degrees, east is positive]')
    depth: typing.Optional[float] = pydantic.Field(default=None, description='Water depth [m], positive')
    station_type: typing.Optional[str] = pydantic.Field(default=None, description='e.g. CTD, mooring, waypoint')
    group: typing.Optional[str] = pydantic.Field(default=None, description='e.g. a cruise or a transect')
    sequence: typing.Optional[int] = pydantic.Field(default=None, description='Order in the group')

    @property
    def position(self) -> typing.Optional[tuple]:
        return None if self.lat is None or self.lon is None else (self.lat, self.lon)


def new_station(station_id: str, lat: float, lon: float, **fields) -> Station:
    """A station; the registered type is used (it may have further fields). ItemError, ValidationError."""
    station_id = str(station_id).strip()
    redvypr_items.make_ref(Station.ITEMTYPE, station_id)        # checks the name
    return redvypr_items.get_item_type(Station.ITEMTYPE).model_validate(
        dict(fields, id=station_id, lat=lat, lon=lon))


def in_storage(storage: dict) -> typing.List[Station]:
    """The stations of a metadata storage which have a position, valid now, in the order of their names."""
    storage = {a: entries for a, entries in storage.items()
               if (redvypr_items.parse_item_address(a) or ('',))[0] == Station.ITEMTYPE}
    return [s for s in redvypr_items.list_items(storage, Station.ITEMTYPE)
            if isinstance(s, Station) and s.position is not None]


NO_LIBRARY = 'no library, only in the configuration'


def same_path(a, b) -> bool:
    return bool(a) == bool(b) and os.path.normcase(os.path.abspath(a or '.')) == os.path.normcase(os.path.abspath(b or '.'))


def storage_of_type(redvypr, itemtype: str) -> dict:
    """A copy of the part of the metadata of a redvypr instance which belongs to one item type."""
    for _i in range(5):
        try:
            metadata = redvypr.deviceinfo_all.get('metadata', {})
            return {a: copy.deepcopy(metadata[a]) for a in list(metadata) if f"'{itemtype}'" in a and a in metadata}
        except (RuntimeError, KeyError):        # changed by the distribution thread while copying
            time.sleep(0.001)
    return {}


def of_redvypr(redvypr) -> typing.List[Station]:
    """The stations of a redvypr instance."""
    return in_storage(storage_of_type(redvypr, Station.ITEMTYPE))


def libraries(redvypr, itemtype: str = Station.ITEMTYPE) -> list:
    """The loaded libraries made for stations (or another item type), then the ones which contain some."""
    made_for, others = [], []
    for path in redvypr.metadata_libraries:
        if itemtype in (metadata_sources.library_itemtypes(path) or []):
            made_for.append(path)
        elif any((redvypr_items.parse_item_address(a) or ('',))[0] == itemtype
                 for a in redvypr.library_addresses(path) if f"'{itemtype}'" in a):
            others.append(path)
    return made_for + others


def create_library(redvypr, path: str, name=None) -> str:
    """Creates and loads an empty library for stations only."""
    return redvypr.create_metadata_library(path, itemtypes=[Station.ITEMTYPE], name=name)


def conflicts(old: typing.Iterable[Station], new: typing.Iterable[Station], least=1.0) -> list:
    """[(old, new, distance)] of the stations of the same name whose positions differ by more than least [m]."""
    from redvypr import geodesy
    known = {s.id: s for s in old}
    out = []
    for station in new:
        other = known.get(station.id)
        if other is not None:
            distance = geodesy.distance_course(*other.position, *station.position)[0]
            if distance > least:
                out.append((other, station, distance))
    return out


# --- CSV ----------------------------------------------------------------------------

#: Names of the columns of a CSV file, compared without capitals, units and special characters
COLUMN_NAMES = {
    'id': ('id', 'station', 'name', 'stationname', 'stationid', 'stationsname', 'stat', 'site', 'point', 'punkt',
           'waypoint', 'label', 'bezeichnung'),
    'lat': ('lat', 'latitude', 'breite', 'geogrbreite', 'latdeg', 'latdec', 'y'),
    'lon': ('lon', 'long', 'longitude', 'laenge', 'länge', 'geogrlänge', 'lng', 'londeg', 'londec', 'x'),
    'position': ('position', 'pos', 'coordinates', 'koordinaten', 'latlon'),
    'depth': ('depth', 'waterdepth', 'tiefe', 'wassertiefe', 'bottomdepth', 'solltiefe'),
    'station_type': ('type', 'stationtype', 'typ', 'art', 'kind', 'device', 'gear', 'gerät'),
    'group': ('group', 'gruppe', 'transect', 'transekt', 'section', 'cruise', 'fahrt', 'area', 'gebiet'),
    'sequence': ('sequence', 'order', 'nr', 'no', 'number', 'nummer', 'reihenfolge', 'seq'),
    'name': ('longname', 'title', 'fullname', 'langname'),
    'comment': ('comment', 'comments', 'kommentar', 'remark', 'remarks', 'bemerkung', 'note', 'notes', 'notiz'),
}
EXPORT_COLUMNS = ('id', 'lat', 'lon', 'depth', 'station_type', 'group', 'sequence', 'name', 'comment')
#: Fields of every item which are taken from a column of the same name
TEXT_FIELDS = ('description', 'location', 'owner', 'custodian', 'status')
DELIMITERS = {',': 'comma', ';': 'semicolon', '\t': 'tab', '|': '|', ' ': 'space'}


class CsvTable(typing.NamedTuple):
    """The cells of a CSV file."""
    header: typing.List[str]
    rows: typing.List[typing.Tuple[int, typing.List[str]]]      # line number, cells
    delimiter: str
    has_header: bool


class CsvStation(typing.NamedTuple):
    """A line of a CSV file: the station, or the reason why it is none."""
    line: int
    name: str
    station: typing.Optional[Station]
    error: str = ''


def read_text(path, size: typing.Optional[int] = None) -> str:
    """
    Text of a file in UTF-8 (also with BOM), UTF-16 or, if this fails, Windows-1252. size: only the whole lines of the
    first bytes.
    """
    with open(path, 'rb') as f:
        data = f.read(size)
        if size is not None and f.read(1) and b'\n' in data:
            data = data[:data.rindex(b'\n')]
    if data[:2] in (b'\xff\xfe', b'\xfe\xff'):
        return data.decode('utf-16', errors='strict' if size is None else 'ignore')
    try:
        return data.decode('utf-8-sig')
    except UnicodeDecodeError:
        return data.decode('cp1252', errors='replace')


def _split(lines, delimiter) -> list:
    """[(line number, cells)] without empty lines and comments (#)."""
    out = []
    reader = csv.reader(lines, delimiter=delimiter, skipinitialspace=True)
    for cells in reader:
        cells = [c.strip() for c in cells]
        if delimiter == ' ':
            cells = [c for c in cells if c]
        if any(cells) and not cells[0].startswith('#'):
            out.append((reader.line_num, cells))
    return out


def _plain(name: str) -> str:
    """A column name without unit in brackets, capitals and special characters."""
    return re.sub(r'[\W_]', '', re.sub(r'[\[(].*', '', name)).lower()


def guess_columns(header) -> dict:
    """{field: column number} of the columns whose names are known."""
    plain = [_plain(h) for h in header]
    found = {}
    for field, names in COLUMN_NAMES.items():
        for name in names:
            if name in plain and plain.index(name) not in found.values():
                found[field] = plain.index(name)
                break
    if 'id' not in found and 'sequence' in found and not any(_plain(h) in COLUMN_NAMES['id'] for h in header):
        found['id'] = found.pop('sequence')     # only numbers: they are the names
    if 'name' not in found and 'name' in plain and plain.index('name') not in found.values():
        found['name'] = plain.index('name')     # besides a column station or id: the long name
    if 'lat' in found and 'lon' in found:
        found.pop('position', None)
    return found


def _is_angle(text, axis) -> bool:
    from redvypr import geodesy
    try:
        geodesy.parse_angle(text, axis)
        return True
    except ValueError:
        return False


def read_csv(text: str, delimiter: typing.Optional[str] = None, has_header: typing.Optional[bool] = None) -> CsvTable:
    """
    The table of a CSV file. Delimiter (one of DELIMITERS) and header are found out if they are
    None. ValueError if there is nothing in it.
    """
    lines = text.splitlines()
    if delimiter is None:
        def quality(candidate):
            rows = _split(lines[:200], candidate)
            widths = collections.Counter(len(cells) for _n, cells in rows)
            width, count = max(widths.items(), key=lambda w: (w[1], w[0])) if widths else (1, 0)
            known = len(guess_columns(rows[0][1])) if rows else 0
            # not the comma in 54,5;12,3
            with_position = sum(sum(_is_angle(c, 'lon') for c in cells) > 1 for _n, cells in rows)
            return width > 1, known, with_position, count / max(len(rows), 1), candidate != ' ', width
        delimiter = max(DELIMITERS, key=quality)
    rows = _split(lines, delimiter)
    if not rows:
        raise ValueError('The file contains no lines with data')
    first = rows[0][1]
    if has_header is None:
        has_header = bool(guess_columns(first)) or not any(_is_angle(c, 'lat') for c in first)
    width = max(len(cells) for _n, cells in rows)
    header = first if has_header else []
    header = [name or f'column {i + 1}' for i, name in enumerate(header + [''] * (width - len(header)))]
    rows = [(n, cells + [''] * (width - len(cells))) for n, cells in rows[has_header:]]
    return CsvTable(header, rows, delimiter, has_header)


def default_columns(table: CsvTable) -> dict:
    """guess_columns() of the header; without one name, latitude and longitude in this order."""
    if table.has_header:
        return guess_columns(table.header)
    cells = [row[1] for row in table.rows]
    first = 0 if cells and all(_is_angle(c[0], 'lat') for c in cells) and len(cells[0]) < 3 else 1
    found = {'lat': first, 'lon': first + 1, 'depth': first + 2} if len(table.header) > first + 1 else {}
    if found and first:
        found['id'] = 0
    return {k: i for k, i in found.items() if i < len(table.header)}


def _split_position(text: str) -> tuple:
    """Latitude and longitude of one text: 54 30.5 N 12 15 E, 54.5, 12.25 or 54.5 12.25."""
    match = re.match(r'^(.*?[NSns])[\s,;/]*(.+)$', text) or re.match(r'^([^,;/]+)[,;/]\s*(.+)$', text) \
        or re.match(r'^(\S+)\s+(\S+)$', text)
    if match is None:
        raise ValueError(f'"{text}" is not a latitude and longitude')
    return match.groups()


def from_table(table: CsvTable, columns: dict, defaults: typing.Optional[dict] = None, prefix='',
               extra=True) -> typing.List[CsvStation]:
    """
    The stations of a table. columns: {field: column number}, see COLUMN_NAMES. defaults: values of
    fields which are empty (e.g. the group). prefix: is put before each name. extra: other columns with a
    header become further fields of the station.
    """
    from redvypr import geodesy
    used, out, names = set(columns.values()), [], {}
    known = set(redvypr_items.get_item_type(Station.ITEMTYPE).model_fields)
    others = {}
    if extra and table.has_header:
        for i, name in enumerate(table.header):
            key = re.sub(r'\W+', '_', name.strip()).strip('_').lower()
            if i not in used and key and not key[0].isdigit():
                key = key + '_csv' if key in known and key not in TEXT_FIELDS else key
                others.setdefault(key, i)
    for number, (line, cells) in enumerate(table.rows, start=1):
        values = {field: cells[i] for field, i in columns.items()}
        name = prefix + (values.pop('id', '') or f'{number}')
        try:
            if 'position' in values:
                values['lat'], values['lon'] = _split_position(values.pop('position'))
            lat, lon = (geodesy.parse_angle(values.pop(axis, ''), axis) for axis in ('lat', 'lon'))
            fields = {k: v for k, v in (defaults or {}).items() if v not in (None, '')}
            fields.update({key: cells[i] for key, i in others.items() if cells[i]})
            fields.update({k: v for k, v in values.items() if v})
            if 'depth' in fields:
                fields['depth'] = abs(_number(fields['depth'], 'depth'))
            if 'sequence' in fields:
                fields['sequence'] = round(_number(fields['sequence'], 'order'))
            if name in names:
                raise ValueError(f'the name is also in line {names[name]}')
            station = new_station(name, lat, lon, **fields)
        except pydantic.ValidationError as e:
            out.append(CsvStation(line, name, None, '; '.join(str(error['msg']) for error in e.errors())))
        except (ValueError, redvypr_items.ItemError) as e:
            out.append(CsvStation(line, name, None, str(e)))
        else:
            names[name] = line
            out.append(CsvStation(line, name, station))
    return out


def _number(text, what) -> float:
    match = re.fullmatch(r'([+-]?\d+(?:[.,]\d+)?)\s*(?:m)?', str(text).strip())
    if match is None:
        raise ValueError(f'{what} "{text}" is not a number')
    return float(match.group(1).replace(',', '.'))


def compare(old: typing.Optional[Station], new: Station) -> tuple:
    """
    What a read station changes: ('new', station), ('same', station) or ('changed', station), the station
    with the fields of the old one which the new one does not have.
    """
    if old is None:
        return 'new', new
    mine, theirs = redvypr_items.item_fields(old), redvypr_items.item_fields(new)
    if all(mine.get(k) == v for k, v in theirs.items()):
        return 'same', old
    return 'changed', new_station(new.id, **{**{k: v for k, v in mine.items() if k != 'type_revision'},
                                             **{k: v for k, v in theirs.items() if k != 'type_revision'}})


def to_csv(found: typing.Iterable[Station], delimiter=',') -> str:
    """CSV of stations: decimal degrees, further fields at the end."""
    rows = []
    for s in found:
        fields = {k: v for k, v in redvypr_items.item_fields(s).items() if k != 'type_revision'}
        rows.append({'id': s.id, **{k: v if isinstance(v, (str, int, float)) else json.dumps(v) for k, v in fields.items()}})
    more = sorted({k for row in rows for k in row} - set(EXPORT_COLUMNS))
    out = io.StringIO()
    writer = csv.DictWriter(out, [*EXPORT_COLUMNS, *more], delimiter=delimiter, lineterminator='\n', restval='')
    writer.writeheader()
    writer.writerows(rows)
    return out.getvalue()
