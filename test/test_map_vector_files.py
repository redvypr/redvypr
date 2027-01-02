"""Reading GeoJSON, Shapefiles and GeoPackages."""
import json
import sqlite3
import struct

import numpy as np
import pyproj
import pytest
import shapefile

from redvypr.devices.plot import map_vector_files as vector


def parts(data):
    """The lines as lists of (lon, lat)."""
    gaps = np.nonzero(np.isnan(data.lon))[0]
    return [list(zip(data.lon[a:b].round(6).tolist(), data.lat[a:b].round(6).tolist()))
            for a, b in zip([0, *(gaps + 1)], gaps)]


def write(path, content):
    path.write_text(content if isinstance(content, str) else json.dumps(content, ensure_ascii=False), encoding='utf-8')
    return str(path)


def feature(kind, coordinates, **properties):
    return {'type': 'Feature', 'properties': properties, 'geometry': {'type': kind, 'coordinates': coordinates}}


def test_geojson(tmp_path):
    ring = [[11, 54], [12, 54], [12, 55], [11, 54]]
    file = write(tmp_path / 'a.geojson', {'type': 'FeatureCollection', 'features': [
        feature('Point', [12, 54.5, 3], name='Börgerende', depth=3.25),
        feature('MultiLineString', [[[11, 54], [12, 55]], [[13, 54], [14, 55], [15, 54]]], name='lines'),
        feature('Polygon', [ring], name='area'),
        feature('MultiPolygon', [[ring], [ring]]),
        {'type': 'Feature', 'properties': None, 'geometry': {'type': 'GeometryCollection', 'geometries': [
            {'type': 'MultiPoint', 'coordinates': [[1, 2], [3, 4]]}]}},
        {'type': 'Feature', 'properties': {}, 'geometry': None}]})
    data = vector.read_vector(file)
    assert data.left_out == 1 and len(data.properties) == 5
    assert data.point_lon.tolist() == [12, 1, 3] and data.point_feature.tolist() == [0, 4, 4]
    assert [len(p) for p in parts(data)] == [2, 3, 4, 4, 4] and parts(data)[0] == [(11, 54), (12, 55)]
    assert sorted(set(data.line_feature.tolist())) == [1, 2, 3]
    assert vector.describe(data.properties[0]) == 'Börgerende, depth 3.25' and data.fields == ['name', 'depth']
    # a geometry alone, and another coordinate system as QGIS writes it
    assert parts(vector.read_vector(write(tmp_path / 'b.json', {'type': 'LineString', 'coordinates': [[1, 2], [3, 4]]}))) == \
        [[(1, 2), (3, 4)]]
    x, y = pyproj.Transformer.from_crs(4326, 25832, always_xy=True).transform(12, 54)
    utm = {'type': 'FeatureCollection', 'crs': {'type': 'name', 'properties': {'name': 'urn:ogc:def:crs:EPSG::25832'}},
           'features': [feature('Point', [x, y])]}
    data = vector.read_vector(write(tmp_path / 'c.geojson', utm))
    assert (data.point_lon[0], data.point_lat[0]) == pytest.approx((12, 54), abs=1e-6)


@pytest.mark.parametrize('content, text', [('{', 'not a GeoJSON'), ('[1]', 'not a GeoJSON'),
                                           ('{"type": "FeatureCollection", "features": []}', 'no lines and points'),
                                           ('{"type": "Point", "coordinates": ["a", 1]}', 'wrong'),
                                           ('{"type": "Point", "coordinates": [600000, 5900000]}', 'not on the earth')])
def test_wrong_geojson(tmp_path, content, text):
    with pytest.raises(vector.VectorError, match=text):
        vector.read_vector(write(tmp_path / 'a.geojson', content))
    with pytest.raises(FileNotFoundError):
        vector.read_vector(str(tmp_path / 'nothing.shp'))


def shape(path, kind, records, draw, encoding='utf-8', epsg=4326):
    with shapefile.Writer(str(path), shapeType=kind, encoding=encoding) as w:
        w.field('NAME', 'C', 40)
        w.field('DEPTH', 'N', 10, 2)
        for name, depth in records:
            draw(w)
            w.record(name, depth)
    if epsg:
        path.with_suffix('.prj').write_text(pyproj.CRS.from_epsg(epsg).to_wkt('WKT1_ESRI'))
    return str(path)


def test_shapefile(tmp_path):
    file = shape(tmp_path / 'lines.shp', shapefile.POLYLINE, [('Öland', 5.5)],
                 lambda w: w.line([[[11, 54], [12, 55]], [[13, 54], [14, 55]]]), encoding='cp1252')
    data = vector.read_vector(file)         # no .cpg: found by trying
    assert parts(data) == [[(11, 54), (12, 55)], [(13, 54), (14, 55)]]
    assert data.properties == [{'NAME': 'Öland', 'DEPTH': 5.5}] and vector.coordinate_system(file) == 'WGS 84'
    x, y = pyproj.Transformer.from_crs(4326, 25832, always_xy=True).transform(12, 54)
    points = shape(tmp_path / 'points.shp', shapefile.POINTZ, [('A', 1), ('B', 2)], lambda w: w.pointz(x, y, 7), epsg=25832)
    data = vector.read_vector(points)
    assert len(data.point_lon) == 2 and (data.point_lon[1], data.point_lat[1]) == pytest.approx((12, 54), abs=1e-5)
    # without .prj redvypr does not guess
    (tmp_path / 'points.prj').unlink()
    assert vector.coordinate_system(points) is None
    with pytest.raises(vector.VectorError, match='no .prj'):
        vector.read_vector(points)
    assert vector.read_vector(points, crs='25832').point_lat[0] == pytest.approx(54, abs=1e-5)
    with pytest.raises(vector.VectorError, match='not known'):
        vector.read_vector(points, crs='nonsense')
    area = shape(tmp_path / 'area.shp', shapefile.POLYGON, [('P', 0)], lambda w: w.poly([[[1, 1], [1, 2], [2, 2], [1, 1]]]))
    assert len(parts(vector.read_vector(area))[0]) == 4
    (tmp_path / 'broken.shp').write_bytes(b'x' * 200)
    with pytest.raises(vector.VectorError, match='cannot be read'):
        vector.read_vector(str(tmp_path / 'broken.shp'), crs='4326')


def geopackage(path, layers):
    """layers: {name: (srs, [(name, blob)])}"""
    db = sqlite3.connect(path)
    db.executescript('''CREATE TABLE gpkg_spatial_ref_sys (srs_name, srs_id INTEGER, organization, organization_coordsys_id, definition);
        CREATE TABLE gpkg_contents (table_name, data_type, srs_id);
        CREATE TABLE gpkg_geometry_columns (table_name, column_name, srs_id);
        INSERT INTO gpkg_spatial_ref_sys VALUES ('WGS 84', 4326, 'EPSG', 4326, ''), ('UTM 32', 25832, 'EPSG', 25832, ''),
        ('undefined', 0, 'NONE', 0, 'undefined');''')
    for name, (srs, rows) in layers.items():
        db.execute("INSERT INTO gpkg_contents VALUES (?, 'features', ?)", (name, srs))
        db.execute("INSERT INTO gpkg_geometry_columns VALUES (?, 'geom', ?)", (name, srs))
        db.execute(f'CREATE TABLE "{name}" (fid INTEGER PRIMARY KEY, geom BLOB, name TEXT)')
        db.executemany(f'INSERT INTO "{name}" (name, geom) VALUES (?, ?)', rows)
    db.commit()
    db.close()
    return str(path)


def blob(wkb, envelope=False, empty=False):
    return b'GP' + bytes([0, 1 | (2 if envelope else 0) | (16 if empty else 0)]) + struct.pack('<i', 4326) + \
        (b'\0' * 32 if envelope else b'') + wkb


def wkb(kind, coordinates, order='<'):
    head = bytes([order == '<']) + struct.pack(order + 'I', kind)
    a = np.array(coordinates, dtype=order + 'f8')
    return head + (struct.pack(order + 'I', len(a)) if kind % 1000 != 1 else b'') + a.tobytes()


def test_geopackage(tmp_path):
    multi = bytes([1]) + struct.pack('<II', 5, 2) + wkb(2, [[1, 2], [3, 4]]) + wkb(2, [[5, 6], [7, 8]], '>')
    polygon = bytes([1]) + struct.pack('<II', 3, 1) + struct.pack('<I', 4) + np.array([0, 0, 0, 1, 1, 1, 0, 0], '<f8').tobytes()
    curve = bytes([1]) + struct.pack('<II', 7, 2) + wkb(2, [[1, 2], [3, 4]]) + wkb(8, [[1, 2], [3, 4], [5, 6]])
    file = geopackage(tmp_path / 'a #1.gpkg', {
        'my lines': (4326, [('multi', blob(multi, True)), ('3d', blob(wkb(1002, [[1, 2, 9], [3, 4, 9]]))), ('area', blob(polygon)),
                            ('empty', blob(b'', empty=True)), ('none', None), ('curve', blob(curve)), ('cut', blob(multi[:30]))]),
        'points': (4326, [('p', blob(wkb(1, [10, 54])))]), 'lost': (0, [('p', blob(wkb(1, [10, 54])))])})
    assert vector.layers_of(file) == ['my lines', 'points', 'lost'] and vector.layers_of('a.shp') == []
    data = vector.read_vector(file)
    assert parts(data) == [[(1, 2), (3, 4)], [(5, 6), (7, 8)], [(1, 2), (3, 4)], [(0, 0), (0, 1), (1, 1), (0, 0)]]
    assert [p['name'] for p in data.properties] == ['multi', '3d', 'area'] and data.left_out == 4
    data = vector.read_vector(file, 'points')
    assert data.point_lon.tolist() == [10] and data.properties == [{'fid': 1, 'name': 'p'}]
    assert vector.coordinate_system(file, 'points') == 'WGS 84' and vector.coordinate_system(file, 'lost') is None
    with pytest.raises(vector.VectorError, match='not known'):
        vector.read_vector(file, 'lost')
    with pytest.raises(vector.VectorError, match='no layer "x"'):
        vector.read_vector(file, 'x')
    (tmp_path / 'b.gpkg').write_bytes(b'nothing')
    with pytest.raises(vector.VectorError, match='not a GeoPackage'):
        vector.read_vector(str(tmp_path / 'b.gpkg'))


def test_thin_out():
    t = np.linspace(0, 40, 200001)
    x, y = np.r_[t, np.nan, 5, 6], np.r_[np.sin(t) * 10, np.nan, 5, 6]
    connect = np.r_[np.ones(200000, bool), False, False, True, False]
    chosen = vector.thin_out(x, y, connect, (0, 20, -10, 10), (0.05, 0.05))
    linked = vector.connections(connect, chosen)
    assert len(chosen) < 12000 and linked.sum() == len(chosen) - 2 and not linked[-1] and linked[-2]
    inside = t < 20
    assert np.abs(np.interp(t[inside], x[chosen][:-2], y[chosen][:-2]) - y[:-3][inside]).max() < 0.05
    # a line which goes around the box stays outside
    x, y = np.array([-5., -5, -5, 25, 25]), np.array([0., 15, 30, 30, 0])
    chosen = vector.thin_out(x, y, np.array([1, 1, 1, 1, 0], bool), (0, 20, -10, 10), (1, 1))
    assert chosen.tolist() == [0, 1, 2, 3, 4]
