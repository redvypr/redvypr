"""
Reads lines and points from GeoJSON, Shapefiles and GeoPackages, without any gui. The outlines of areas are lines.

All of them end up in VectorData with longitudes and latitudes (WGS84), whatever the coordinate system of the file is.
"""
import contextlib
import dataclasses
import json
import logging
import os
import sqlite3
import struct
import typing

import numpy as np
import pyproj

from redvypr.metadata_sources import _sqlite_uri

logger = logging.getLogger('redvypr.device.map_vector_files')

ENDINGS = ('*.geojson', '*.json', '*.shp', '*.gpkg')
FILE_FILTER = f'Lines and points ({" ".join(ENDINGS)});;All files (*)'
#: Properties which are used as the name of a feature, the first one which is there
NAMES = ('name', 'title', 'label', 'bezeichnung', 'id')


class VectorError(ValueError):
    """The file cannot be shown, the text is for the user."""


@dataclasses.dataclass
class VectorData:
    lon: np.ndarray                 # corners of all lines, nan between two lines
    lat: np.ndarray
    line_feature: np.ndarray        # number of the feature of each corner
    point_lon: np.ndarray
    point_lat: np.ndarray
    point_feature: np.ndarray       # number of the feature of each point
    properties: list                # a dictionary for each feature
    left_out: int = 0               # features without a geometry which can be shown

    @property
    def fields(self) -> list:
        """The names of all properties."""
        return list(dict.fromkeys(name for properties in self.properties for name in properties))


class _Collector:
    """Collects the geometries in the coordinates of the file."""

    def __init__(self):
        self.lines, self.line_features = [], []
        self.points, self.point_features = [], []
        self.properties = []
        self.left_out = 0

    def begin(self, properties):
        self._before = len(self.lines) + len(self.points)
        self.properties.append({str(k): v for k, v in (properties or {}).items()})

    def end(self):
        """A feature without anything to show is not kept."""
        if len(self.lines) + len(self.points) == self._before:
            self.properties.pop()
            self.left_out += 1

    def line(self, coordinates):
        line = np.array([c[:2] for c in coordinates], dtype=float).reshape(-1, 2)
        if len(line) > 1:
            self.lines.append(line)
            self.line_features.append(len(self.properties) - 1)

    def point(self, coordinates):
        if len(coordinates) > 1:
            self.points.append((float(coordinates[0]), float(coordinates[1])))
            self.point_features.append(len(self.properties) - 1)

    def data(self, crs: typing.Optional[pyproj.CRS]) -> VectorData:
        """crs None: the coordinates are longitudes and latitudes."""
        if not self.lines and not self.points:
            raise VectorError('there are no lines and points in this file')
        gap = np.full((1, 2), np.nan)
        lines = np.concatenate([part for line in self.lines for part in (line, gap)]) if self.lines else np.empty((0, 2))
        numbers = np.repeat(self.line_features, [len(line) + 1 for line in self.lines]).astype(int)
        points = np.array(self.points, dtype=float).reshape(-1, 2)
        if crs is not None and not _is_lon_lat(crs):
            transformer = pyproj.Transformer.from_crs(crs, 'EPSG:4326', always_xy=True)
            lines, points = (np.column_stack(transformer.transform(a[:, 0], a[:, 1])) for a in (lines, points))
        for a in (lines, points):
            with np.errstate(invalid='ignore'):
                a[~((np.abs(a[:, 0]) <= 540) & (np.abs(a[:, 1]) <= 90))] = np.nan       # also inf
        if not np.isfinite(lines).any() and not np.isfinite(points).any():
            raise VectorError('the coordinates are not on the earth, is the coordinate system right?')
        return VectorData(lines[:, 0], lines[:, 1], numbers, points[:, 0], points[:, 1],
                          np.array(self.point_features, dtype=int), self.properties, self.left_out)


def _is_lon_lat(crs) -> bool:
    return crs.is_geographic and crs.to_epsg() == 4326 or 'CRS84' in crs.name


def _crs(text) -> pyproj.CRS:
    try:
        return pyproj.CRS.from_user_input(int(text) if str(text).strip().isdigit() else text)
    except pyproj.exceptions.CRSError as e:
        raise VectorError(f'the coordinate system is not known: {str(e)[:150]}') from None


# --- GeoJSON ---
def _geojson_geometry(geometry, out: _Collector):
    kind, coordinates = (geometry or {}).get('type'), (geometry or {}).get('coordinates') or []
    if kind == 'Point':
        out.point(coordinates)
    elif kind == 'MultiPoint':
        for c in coordinates:
            out.point(c)
    elif kind == 'LineString':
        out.line(coordinates)
    elif kind in ('MultiLineString', 'Polygon'):
        for line in coordinates:
            out.line(line)
    elif kind == 'MultiPolygon':
        for polygon in coordinates:
            for ring in polygon:
                out.line(ring)
    elif kind == 'GeometryCollection':
        for part in geometry.get('geometries') or []:
            _geojson_geometry(part, out)


def read_geojson(filename, crs='') -> VectorData:
    try:
        with open(filename, encoding='utf-8-sig') as f:
            content = json.load(f)
    except ValueError as e:         # also UnicodeDecodeError
        raise VectorError(f'this is not a GeoJSON file: {str(e)[:150]}') from None
    if not isinstance(content, dict) or 'type' not in content:
        raise VectorError('this is not a GeoJSON file')
    if content['type'] == 'FeatureCollection':
        features = content.get('features') or []
    else:
        features = [content if content['type'] == 'Feature' else {'geometry': content}]
    # not in the standard any more, but QGIS and GDAL write it for other systems
    named = (content.get('crs') or {}).get('properties', {}).get('name') if isinstance(content.get('crs'), dict) else None
    out = _Collector()
    try:
        for feature in features:
            out.begin(feature.get('properties'))
            _geojson_geometry(feature.get('geometry'), out)
            out.end()
    except (TypeError, ValueError, AttributeError, KeyError, IndexError):
        raise VectorError('the coordinates of this GeoJSON file are wrong') from None
    return out.data(_crs(crs or named) if crs or named else None)


# --- Shapefile ---
def _shape_records(filename):
    """The shapes and their properties. Without .cpg the encoding of the texts is not known."""
    import shapefile
    stem = os.path.splitext(filename)[0]
    encodings = ['utf-8', 'cp1252']
    for ending in ('.cpg', '.CPG'):
        if os.path.isfile(stem + ending):
            with open(stem + ending, encoding='ascii', errors='ignore') as f:
                name = f.read().strip()
            encodings.insert(0, f'cp{name}' if name.isdigit() else name)
            break
    for number, encoding in enumerate(encodings):
        try:
            with shapefile.Reader(filename, encoding=encoding,
                                  encodingErrors='strict' if number < len(encodings) - 1 else 'replace') as reader:
                has_table = reader.dbf is not None
                shapes = reader.shapes()
                records = [r.as_dict() for r in reader.records()] if has_table else [{}] * len(shapes)
                return list(zip(shapes, records))
        except (UnicodeDecodeError, LookupError):
            continue
        except (shapefile.ShapefileException, struct.error, OSError, ValueError, IndexError) as e:
            if 'decode' in str(e) and number < len(encodings) - 1:      # pyshp has an own error for it
                continue
            missing = [e_ for e_ in ('.shx', '.dbf') if not any(os.path.isfile(stem + x) for x in (e_, e_.upper()))]
            raise VectorError(f'the Shapefile cannot be read: {str(e)[:150]}' +
                              (f' ({" and ".join(missing)} missing beside it)' if missing else '')) from None
    raise VectorError('the texts of the Shapefile cannot be read')


def _shapefile_crs(filename) -> typing.Optional[pyproj.CRS]:
    stem = os.path.splitext(filename)[0]
    for ending in ('.prj', '.PRJ'):
        if os.path.isfile(stem + ending):
            with open(stem + ending, encoding='utf-8', errors='replace') as f:
                return _crs(f.read())
    return None


def read_shapefile(filename, crs='') -> VectorData:
    system = _crs(crs) if crs else _shapefile_crs(filename)
    if system is None:
        raise VectorError('the coordinate system is not known, there is no .prj file beside the Shapefile. Choose it in the '
                          'settings, e.g. EPSG:4326 for longitude and latitude')
    out = _Collector()
    for shape, record in _shape_records(filename):
        out.begin(record)
        points, kind = shape.points if shape.shapeType else [], shape.shapeType % 10
        if kind in (1, 8):              # point, points; 11, 21, ... with z or m
            for point in points:
                out.point(point)
        elif kind in (3, 5):            # lines, areas
            parts = [*shape.parts, len(points)]
            for first, last in zip(parts, parts[1:]):
                out.line(points[first:last])
        out.end()
    return out.data(system)


# --- GeoPackage ---
class _Wkb:
    """Well known binary, the geometries in a GeoPackage."""

    def __init__(self, blob, position, out: _Collector):
        self.blob, self.position, self.out = blob, position, out

    def take(self, code):
        value, = struct.unpack_from(self.order + code, self.blob, self.position)
        self.position += struct.calcsize(code)
        return value

    def coordinates(self, n, size):
        a = np.frombuffer(self.blob, self.order + 'f8', n * size, self.position).reshape(n, size)
        self.position += 8 * n * size
        return a

    def geometry(self):
        self.order = '<' if self.blob[self.position] else '>'
        self.position += 1
        kind = self.take('I')
        size = 2 + bool(kind & 0x80000000) + bool(kind & 0x40000000)        # z and m of other programs
        kind &= 0x0fffffff
        size += {0: 0, 1: 1, 2: 1, 3: 2}.get(kind // 1000, 0)
        kind %= 1000
        if kind == 1:
            point = self.coordinates(1, size)[0]
            if np.isfinite(point[:2]).all():        # nan: empty
                self.out.point(point)
        elif kind == 2:
            self.out.line(self.coordinates(self.take('I'), size))
        elif kind == 3:
            for _ring in range(self.take('I')):
                self.out.line(self.coordinates(self.take('I'), size))
        elif kind in (4, 5, 6, 7):
            for _part in range(self.take('I')):
                self.geometry()
        else:
            raise ValueError(f'geometry {kind}')       # curves


@contextlib.contextmanager
def _geopackage(filename):
    if not os.path.isfile(filename):
        raise FileNotFoundError(filename)
    connection = sqlite3.connect(_sqlite_uri(os.path.abspath(filename)), uri=True)
    try:
        connection.execute('SELECT count(*) FROM gpkg_contents')
        yield connection
    except sqlite3.Error as e:
        raise VectorError(f'this is not a GeoPackage which can be read: {e}') from None
    finally:
        connection.close()


def layers_of(filename) -> list:
    """The names of the layers with lines and points in a GeoPackage, [] for all other files."""
    if kind_of(filename) != 'gpkg':
        return []
    with _geopackage(filename) as connection:
        return [row[0] for row in connection.execute(
            "SELECT c.table_name FROM gpkg_contents c JOIN gpkg_geometry_columns g ON c.table_name = g.table_name "
            "WHERE c.data_type = 'features' ORDER BY c.rowid")]


def _quoted(name) -> str:
    return '"' + name.replace('"', '""') + '"'


def read_geopackage(filename, layer='', crs='') -> VectorData:
    names = layers_of(filename)
    if not names:
        raise VectorError('there is no layer with lines and points in this GeoPackage')
    if layer and layer not in names:
        raise VectorError(f'there is no layer "{layer}", only {", ".join(names)}')
    layer = layer or names[0]
    out = _Collector()
    with _geopackage(filename) as connection:
        column, srs = connection.execute('SELECT column_name, srs_id FROM gpkg_geometry_columns WHERE table_name = ?',
                                         (layer,)).fetchone()
        if crs:
            system = _crs(crs)
        else:
            row = connection.execute('SELECT organization, organization_coordsys_id, definition FROM gpkg_spatial_ref_sys '
                                     'WHERE srs_id = ?', (srs,)).fetchone()
            if row is None or srs in (0, -1):
                raise VectorError('the coordinate system is not known, choose it in the settings, e.g. EPSG:4326')
            system = _crs(f'EPSG:{row[1]}' if str(row[0]).upper() == 'EPSG' else row[2])
        cursor = connection.execute(f'SELECT * FROM {_quoted(layer)}')
        columns = [d[0] for d in cursor.description]
        number = columns.index(column)
        for row in cursor:
            out.begin({c: v for c, v in zip(columns, row) if c != column and not isinstance(v, bytes)})
            blob, before = row[number], (len(out.lines), len(out.points))
            if blob and blob[:2] == b'GP' and not blob[3] & 16:         # 16: empty
                envelope = {0: 0, 1: 32, 2: 48, 3: 48, 4: 64}.get(blob[3] >> 1 & 7, 0)
                try:
                    _Wkb(blob, 8 + envelope, out).geometry()
                except (ValueError, struct.error, IndexError):
                    for values, n in zip((out.lines, out.line_features, out.points, out.point_features),
                                         (before[0], before[0], before[1], before[1])):
                        del values[n:]
            out.end()
    return out.data(system)


# --- all ---
def kind_of(filename) -> str:
    ending = os.path.splitext(str(filename))[1].lower()
    return {'.shp': 'shp', '.gpkg': 'gpkg'}.get(ending, 'geojson')


def read_vector(filename, layer='', crs='') -> VectorData:
    """Reads a file. VectorError with the reason if this is not possible, OSError."""
    if not os.path.isfile(filename):
        raise FileNotFoundError(filename)
    kind = kind_of(filename)
    if kind == 'gpkg':
        return read_geopackage(filename, layer, crs)
    return (read_shapefile if kind == 'shp' else read_geojson)(filename, crs)


def coordinate_system(filename, layer='') -> typing.Optional[str]:
    """The name of the coordinate system in a file, None if it is not known. VectorError, OSError."""
    kind = kind_of(filename)
    if kind == 'shp':
        system = _shapefile_crs(filename)
        return None if system is None else system.name
    if kind == 'gpkg':
        with _geopackage(filename) as connection:
            row = connection.execute(
                'SELECT s.srs_name, s.srs_id FROM gpkg_geometry_columns g JOIN gpkg_spatial_ref_sys s ON g.srs_id = s.srs_id '
                'WHERE g.table_name = ?', (layer or (layers_of(filename) or [''])[0],)).fetchone()
        return None if row is None or row[1] in (0, -1) else row[0]
    return 'from the file'


def name_field(fields) -> str:
    """The property with the names, '' if there is none."""
    known = {f.lower(): f for f in reversed(fields)}
    return next((known[n] for n in NAMES if n in known), '')


def describe(properties: dict, name='', most=4) -> str:
    """The name and the first values of a feature, for the text at the mouse."""
    name = name or name_field(list(properties))
    texts = [str(properties[name])] if properties.get(name) not in (None, '') else []
    for key, value in properties.items():
        if key == name or value in (None, '') or isinstance(value, (dict, list)) or key.startswith(('marker-', 'stroke', 'fill')):
            continue
        if len(texts) == most:
            break
        texts.append(f'{key} {value:.6g}' if isinstance(value, float) else f'{key} {str(value)[:60]}')
    return ', '.join(texts)


# --- drawing ---
def thin_out(x, y, connect, box, cell) -> np.ndarray:
    """
    Numbers of the corners needed to draw lines in box (x0, x1, y0, y1) with an error below cell, the size of a pixel. Of
    corners in the same pixel, and of those beside the box, only the first and the last ones stay.
    """
    if not len(x):
        return np.empty(0, dtype=int)
    x0, x1, y0, y1 = box
    ok = np.isfinite(x) & np.isfinite(y)
    column = np.zeros(len(x), dtype=np.int64)
    row = np.zeros(len(x), dtype=np.int64)
    column[ok] = np.floor((np.clip(x[ok], x0, x1) - x0) / cell[0])
    row[ok] = np.floor((np.clip(y[ok], y0, y1) - y0) / cell[1])
    # Lines between corners on the same side of the box do not cross it: each side is a single cell
    with np.errstate(invalid='ignore'):
        sides = (x < x0).astype(np.int64) - (x > x1), (y < y0).astype(np.int64) - (y > y1)
    outside = (sides[0] != 0) | (sides[1] != 0)
    column[outside], row[outside] = -10 - sides[0][outside], -10 - sides[1][outside]
    border = np.ones(len(x) + 1, dtype=bool)
    border[1:-1] = (np.diff(column) != 0) | (np.diff(row) != 0) | ~connect[:-1]
    return np.nonzero((border[1:] | border[:-1]) & ok)[0]


def connections(connect, chosen) -> np.ndarray:
    """connect for the chosen corners: True if there is no gap up to the next one."""
    gaps = np.concatenate([[0], np.cumsum(~connect)])
    out = np.zeros(len(chosen), dtype=bool)
    out[:-1] = gaps[chosen[1:]] == gaps[chosen[:-1]]
    return out
