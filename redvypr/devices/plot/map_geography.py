"""
Geography of the map plot, without any gui: projections, shorelines (GSHHG) and graticule.

All angles are degrees (WGS84), map coordinates are the units of the projection (mostly metres).
"""
import functools
import logging
import os
import re
import typing
import warnings

import numpy as np
import pyproj

logger = logging.getLogger('redvypr.device.map_plot.geography')

#: name in the configuration -> name shown
PROJECTIONS = {'auto': 'Automatic',
               'mercator': 'Mercator',
               'utm': 'UTM (zone of the region)',
               'laea': 'Lambert azimuthal equal area',
               'lcc': 'Lambert conformal conic',
               'north_polar': 'North polar stereographic',
               'south_polar': 'South polar stereographic',
               'equirectangular': 'Equirectangular',
               'robinson': 'Robinson (world)',
               'mollweide': 'Mollweide (world)',
               'equal_earth': 'Equal Earth (world)',
               'custom': 'Custom (EPSG code or PROJ text)'}

AZIMUTHAL = ('laea', 'stere', 'aeqd', 'ortho', 'gnom', 'ups')
RESOLUTIONS = ('c', 'l', 'i', 'h', 'f')
RESOLUTION_NAMES = {'auto': 'Automatic', 'c': 'Crude', 'l': 'Low', 'i': 'Intermediate', 'h': 'High', 'f': 'Full'}
#: The finest resolution useful for a map of this width [m], from coarse to fine
RESOLUTION_WIDTHS = {'c': np.inf, 'l': 2.5e7, 'i': 4e6, 'h': 8e5, 'f': 1.5e5}
SHORELINE_FOLDER = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'gshhg')
GSHHG_URL = 'https://www.soest.hawaii.edu/pwessel/gshhg/'


def wrap(lon, centre=0.0):
    """Longitudes in the range centre - 180 ... centre + 180."""
    return (np.asarray(lon, dtype=float) - centre + 180.0) % 360.0 - 180.0 + centre


class Region(typing.NamedTuple):
    """A box in longitude and latitude, lon_max can be larger than 180 (across the dateline)."""
    lon_min: float = -180.0
    lon_max: float = 180.0
    lat_min: float = -90.0
    lat_max: float = 90.0

    @classmethod
    def create(cls, lon_min, lon_max, lat_min, lat_max):
        """Checks the limits, "170 ... -170" is a region across the dateline."""
        if lat_max < lat_min:
            lat_min, lat_max = lat_max, lat_min
        lat_min, lat_max = max(-90.0, float(lat_min)), min(90.0, float(lat_max))
        if lat_max - lat_min < 1e-6:
            raise ValueError('The region has no extent in latitude')
        lon_min, lon_max = float(lon_min), float(lon_max)
        while lon_max <= lon_min:
            lon_max += 360.0
        return cls(lon_min, min(lon_max, lon_min + 360.0), lat_min, lat_max)

    @property
    def centre(self):
        return (self.lon_min + self.lon_max) / 2, (self.lat_min + self.lat_max) / 2

    @property
    def width(self):
        return self.lon_max - self.lon_min

    @property
    def height(self):
        return self.lat_max - self.lat_min

    def outline(self, n=60):
        """The border as a closed line."""
        lon = np.linspace(self.lon_min, self.lon_max, n)
        lat = np.linspace(self.lat_min, self.lat_max, n)
        return (np.concatenate((lon, np.full(n, self.lon_max), lon[::-1], np.full(n, self.lon_min))),
                np.concatenate((np.full(n, self.lat_min), lat, np.full(n, self.lat_max), lat[::-1])))


WORLD = Region()


def automatic_projection(region: Region) -> str:
    if region.lat_min >= 60 and (region.width > 90 or region.lat_max > 85):
        return 'north_polar'
    if region.lat_max <= -60 and (region.width > 90 or region.lat_min < -85):
        return 'south_polar'
    if region.width > 180 or region.height > 100:
        return 'robinson'
    return 'laea'


class Projection:
    """
    A map projection fitted to a region. The part of the world which can be shown is either a box in
    longitude and latitude (domain) or, for azimuthal projections, a circle around the centre.
    """

    def __init__(self, name='auto', region: Region = WORLD, custom=''):
        self.region = region
        self.name = automatic_projection(region) if name == 'auto' else name
        lon0, lat0 = region.centre
        lon0 = float(wrap(lon0))
        self.limit = None           # largest distance to the centre [degrees], azimuthal only
        self.domain = Region(lon0 - 180, lon0 + 180, -90, 90)
        if self.name == 'custom':
            definition = self._custom(custom)
        elif self.name == 'mercator':
            definition = f'+proj=merc +lon_0={lon0}'
            self.domain = self.domain._replace(lat_min=-85, lat_max=85)
        elif self.name == 'utm':
            zone = min(60, int((lon0 + 180) // 6) + 1)
            definition = f'+proj=utm +zone={zone}' + (' +south' if lat0 < 0 else '')
            lon0 = zone * 6 - 183
            self.domain = Region(lon0 - 40, lon0 + 40, -88, 88)
        elif self.name == 'laea':
            definition = f'+proj=laea +lon_0={lon0} +lat_0={lat0}'
            self.limit = 120.0
        elif self.name == 'lcc':
            # not defined for a cone symmetric to the equator
            lat0 = lat0 if abs(lat0) > 5 else (5 if lat0 >= 0 else -5)
            height = min(region.height, 60)
            lat1, lat2 = lat0 - height / 3, lat0 + height / 3
            if lat1 * lat2 <= 0:
                lat1 = lat2 = lat0
            lat1, lat2 = np.clip([lat1, lat2], -80, 80)
            definition = f'+proj=lcc +lon_0={lon0} +lat_0={lat0} +lat_1={lat1} +lat_2={lat2}'
            self.domain = self.domain._replace(**({'lat_min': -30} if lat0 > 0 else {'lat_max': 30}))
        elif self.name in ('north_polar', 'south_polar'):
            pole = 90 if self.name == 'north_polar' else -90
            lon0 = 0.0 if region.width >= 359 else lon0
            definition = f'+proj=stere +lat_0={pole} +lat_ts={pole / 90 * 70} +lon_0={lon0}'
            lat0, self.limit = pole, 80.0
        elif self.name in ('equirectangular', 'robinson', 'mollweide', 'equal_earth'):
            proj = {'equirectangular': 'eqc', 'robinson': 'robin', 'mollweide': 'moll', 'equal_earth': 'eqearth'}
            definition = f'+proj={proj[self.name]} +lon_0={lon0}'
        else:
            raise ValueError(f'Unknown projection {self.name}')
        if self.name != 'custom':
            self.lon0, self.lat0 = float(lon0), float(lat0)
            definition += ' +datum=WGS84 +units=m +type=crs'
        self.crs = pyproj.CRS.from_user_input(definition)
        self.transformer = pyproj.Transformer.from_crs('EPSG:4326', self.crs, always_xy=True)
        if self.limit is not None:
            self._prepare_circle()
        x, y = self.outline()
        ok = np.isfinite(x) & np.isfinite(y)
        if ok.sum() < 3:
            raise ValueError(f'The projection {definition} cannot be drawn')
        self.bounds = float(x[ok].min()), float(x[ok].max()), float(y[ok].min()), float(y[ok].max())
        self.unit = 111e3 if self.crs.is_geographic else 1.0        # metres per map unit, roughly

    def _custom(self, custom):
        definition = str(custom).strip()
        if definition.isdigit():
            definition = 'EPSG:' + definition
        try:
            crs = pyproj.CRS.from_user_input(definition)
        except pyproj.exceptions.CRSError as e:
            raise ValueError(f'Projection "{custom}" not understood: {e}') from None
        with warnings.catch_warnings():     # the parameters are used to find the drawable part only
            warnings.simplefilter('ignore', UserWarning)
            parameters = crs.to_dict()
        self.lon0 = float(parameters.get('lon_0', 0) or 0)
        self.lat0 = float(parameters.get('lat_0', 0) or 0)
        proj = parameters.get('proj')
        area = crs.area_of_use
        self.domain = Region(self.lon0 - 180, self.lon0 + 180, -90, 90)
        if proj in AZIMUTHAL:
            self.limit = {'ortho': 89.0, 'gnom': 60.0, 'stere': 80.0, 'ups': 80.0}.get(proj, 120.0)
        elif proj == 'utm':
            self.lon0 = float(parameters['zone']) * 6 - 183
            self.domain = Region(self.lon0 - 40, self.lon0 + 40, -88, 88)
        elif proj == 'merc' or proj == 'webmerc':
            self.domain = self.domain._replace(lat_min=-85, lat_max=85)
        elif proj in ('lcc', 'aea', 'eqdc'):
            north = float(parameters.get('lat_1', self.lat0)) >= 0
            self.domain = self.domain._replace(**({'lat_min': -30} if north else {'lat_max': 30}))
        elif not crs.is_geographic and proj not in ('robin', 'moll', 'eqearth', 'eqc', 'sinu', 'cea', 'wintri'):
            if area is not None and proj is None:
                box = Region.create(area.west, area.east, area.south, area.north)
                self.lon0 = float(box.centre[0])
                self.domain = Region(max(box.lon_min - 10, self.lon0 - 180), min(box.lon_max + 10, self.lon0 + 180),
                                     max(box.lat_min - 10, -88), min(box.lat_max + 10, 88))
            else:
                self.domain = Region(self.lon0 - 40, self.lon0 + 40, -88, 88)
        return crs

    # --- circle of the azimuthal projections ---
    def _prepare_circle(self):
        self._origin = self.transformer.transform(self.lon0, self.lat0)
        angles = np.linspace(0, 2 * np.pi, 181)
        lon, lat = self._from_centre(angles, self.limit)
        x, y = self.transformer.transform(lon, lat)
        self._circle = np.asarray(x), np.asarray(y)

    def _from_centre(self, azimuth, distance):
        """Points in a direction and distance [degrees] of the centre, on the sphere."""
        phi0, c = np.radians(self.lat0), np.radians(distance)
        lat = np.arcsin(np.clip(np.sin(phi0) * np.cos(c) + np.cos(phi0) * np.sin(c) * np.cos(azimuth), -1, 1))
        dlon = np.arctan2(np.sin(c) * np.sin(azimuth),
                          np.cos(phi0) * np.cos(c) - np.sin(phi0) * np.sin(c) * np.cos(azimuth))
        return self.lon0 + np.degrees(dlon), np.degrees(lat)

    def _to_centre(self, lon, lat):
        """Azimuth [rad] and distance [degrees] of points as seen from the centre."""
        phi0, phi, dlon = np.radians(self.lat0), np.radians(lat), np.radians(np.asarray(lon) - self.lon0)
        north = np.cos(phi0) * np.sin(phi) - np.sin(phi0) * np.cos(phi) * np.cos(dlon)
        east = np.cos(phi) * np.sin(dlon)
        cosine = np.sin(phi0) * np.sin(phi) + np.cos(phi0) * np.cos(phi) * np.cos(dlon)
        return np.arctan2(east, north), np.degrees(np.arctan2(np.hypot(east, north), cosine))

    def distance(self, lon, lat) -> float:
        """Distance of a position to the centre of the projection [degrees]."""
        return float(self._to_centre(lon, lat)[1])

    def visible(self, lon, lat):
        """True for points which can be shown."""
        lon, lat = np.asarray(lon, dtype=float), np.asarray(lat, dtype=float)
        with np.errstate(invalid='ignore'):
            if self.limit is not None:
                return self._to_centre(lon, lat)[1] <= self.limit
            lon = wrap(lon, self.lon0)
            d = self.domain
            return (lon >= d.lon_min) & (lon <= d.lon_max) & (lat >= d.lat_min) & (lat <= d.lat_max)

    # --- transformations ---
    def _project(self, lon, lat):
        lon = np.asarray(lon, dtype=float)
        if self.limit is None:      # the border at 180 degrees shall not jump to the other side
            lon = np.clip(lon, self.lon0 - 180 + 1e-9, self.lon0 + 180 - 1e-9)
        x, y = self.transformer.transform(lon, np.asarray(lat, dtype=float))
        x, y = np.array(x, dtype=float, ndmin=1), np.array(y, dtype=float, ndmin=1)
        bad = ~(np.isfinite(x) & np.isfinite(y))
        x[bad] = y[bad] = np.nan
        return x, y

    def forward(self, lon, lat):
        """Map coordinates, nan for points outside of the map."""
        lon, lat = np.atleast_1d(np.asarray(lon, dtype=float)), np.atleast_1d(np.asarray(lat, dtype=float))
        ok = self.visible(lon, lat) & np.isfinite(lon) & np.isfinite(lat)
        x, y = np.full(lon.shape, np.nan), np.full(lon.shape, np.nan)
        if ok.any():
            x[ok], y[ok] = self._project(wrap(lon[ok], self.lon0), lat[ok])
        return x, y

    def inverse(self, x, y):
        """Longitude and latitude, nan for points outside of the map."""
        x, y = np.atleast_1d(np.asarray(x, dtype=float)), np.atleast_1d(np.asarray(y, dtype=float))
        lon, lat = self.transformer.transform(x, y, direction='INVERSE')
        lon, lat = np.array(lon, dtype=float), np.array(lat, dtype=float)
        lon[~np.isfinite(lon)] = lat[~np.isfinite(lat)] = np.nan
        # Outside of the map some projections return a valid position, but not of this point
        x1, y1 = self.forward(lon, lat)
        size = max(self.bounds[1] - self.bounds[0], self.bounds[3] - self.bounds[2]) if hasattr(self, 'bounds') \
            else 1.0
        with np.errstate(invalid='ignore'):
            bad = ~(np.hypot(x1 - x, y1 - y) < 1e-4 * size)
        lon[bad] = lat[bad] = np.nan
        return lon, lat

    def outline(self):
        """The border of the map."""
        if self.limit is not None:
            return self._circle
        lon, lat = self.domain.outline()
        return self._project(lon, lat)

    def region_bounds(self, region: Region):
        """The rectangle of the map (x0, x1, y0, y1) which shows a region."""
        lon, lat = np.meshgrid(np.linspace(region.lon_min, region.lon_max, 41),
                               np.linspace(region.lat_min, region.lat_max, 41))
        if region.width >= 359.9:       # both borders are the same meridian
            lon = np.meshgrid(np.linspace(self.lon0 - 180 + 1e-6, self.lon0 + 180 - 1e-6, 41), lat[:, 0])[0]
        elif not self.visible(lon, lat).any():
            return self.bounds
        x, y = self.forward(lon.ravel(), lat.ravel())
        ok = np.isfinite(x)
        if not ok.any() or np.ptp(x[ok]) == 0 or np.ptp(y[ok]) == 0:
            return self.bounds
        return float(x[ok].min()), float(x[ok].max()), float(y[ok].min()), float(y[ok].max())

    def view_region(self, x0, x1, y0, y1) -> typing.Optional[Region]:
        """The region which contains everything seen in a rectangle of the map."""
        gx, gy = np.meshgrid(np.linspace(x0, x1, 25), np.linspace(y0, y1, 25))
        lon, lat = self.inverse(gx.ravel(), gy.ravel())
        ok = np.isfinite(lon)
        if not ok.any():
            return None
        d = self.domain
        margin = (lat[ok].max() - lat[ok].min()) / 12
        lat_min, lat_max = max(d.lat_min, lat[ok].min() - margin), min(d.lat_max, lat[ok].max() + margin)
        for pole in (90.0, -90.0):
            px, py = self.forward(self.lon0, pole)
            if np.isfinite(px[0]) and x0 <= px[0] <= x1 and y0 <= py[0] <= y1:
                lat_min, lat_max = min(lat_min, pole), max(lat_max, pole)
                if self.limit is not None:
                    return Region(self.lon0 - 180, self.lon0 + 180, float(lat_min), float(lat_max))
        # The largest gap between the longitudes is what is not seen
        lons = np.sort(wrap(lon[ok], self.lon0))
        if self.limit is not None:
            gaps = np.diff(np.append(lons, lons[0] + 360))
            i = int(np.argmax(gaps))
            lon_min, lon_max = lons[(i + 1) % len(lons)], lons[i]
            if lon_max < lon_min:
                lon_max += 360
        else:
            lon_min, lon_max = lons[0], lons[-1]
        margin = (lon_max - lon_min) / 12
        lon_min, lon_max = lon_min - margin, lon_max + margin
        if self.limit is None:
            lon_min, lon_max = max(lon_min, d.lon_min), min(lon_max, d.lon_max)
        elif lon_max - lon_min >= 360:
            lon_min, lon_max = self.lon0 - 180, self.lon0 + 180
        if lon_max <= lon_min or lat_max <= lat_min:
            return None
        return Region(float(lon_min), float(lon_max), float(lat_min), float(lat_max))

    # --- lines and areas ---
    def line(self, lon, lat):
        """
        Projects a line. Returns x, y, connect: connect[i] is False if the line is interrupted between
        the points i and i + 1 (gap in the data or the line leaves the map on the other side).
        """
        lon, lat = np.asarray(lon, dtype=float), np.asarray(lat, dtype=float)
        x, y = self.forward(lon, lat)
        connect = np.zeros(len(x), dtype=bool)
        if len(x) > 1:
            ok = np.isfinite(x)
            with np.errstate(invalid='ignore'):
                jump = np.abs(np.diff(wrap(lon, self.lon0))) > 180
            connect[:-1] = ok[1:] & ok[:-1] & ~(jump & (self.limit is None))
        return x, y, connect

    def area(self, lon, lat, box: typing.Optional[Region] = None) -> list:
        """
        Cuts a closed polygon (longitudes without jumps) at the border of the map. Returns a list of
        (lon, lat, draw), draw[i] is False for the parts of the outline that come from the cut and not
        from the polygon. Areas have to be filled with the odd-even rule. They are projected together
        (see shoreline_areas), one by one would be slow for thousands of islands.
        """
        if self.limit is not None and box is None:
            return self._area_circle(lon, lat)
        box = self.domain if box is None else box
        lon, lat = close_at_pole(lon, lat)
        lon_min, lon_max = lon.min(), lon.max()
        first = int(np.floor((box.lon_min - lon_max) / 360)) + 1
        last = int(np.ceil((box.lon_max - lon_min) / 360)) - 1
        parts = []
        for k in range(first, last + 1):
            clon, clat = clip_box(lon + 360 * k, lat, box)
            if len(clon) > 2:
                clon, clat = densify(clon, clat)
                parts.append((clon, clat, ~on_border(clon, clat, box)))
        return parts

    def _area_circle(self, lon, lat):
        turn = polar_turn(lon)
        if turn:                    # around a pole: the last edge goes on, not back around the pole
            clon, clat = densify(np.append(lon, lon[0] + turn), np.append(lat, lat[0]), close=False)
        else:
            clon, clat = densify(lon, lat)
        azimuth, distance = self._to_centre(clon, clat)
        outside = distance > self.limit
        if not outside.any() and np.ptp(lat) < 20 and np.ptp(lon) < 20:
            return [(clon, clat, np.ones(len(clon), dtype=bool))]
        closed = close_at_pole(lon, lat)
        border = self._from_centre(np.linspace(0, 2 * np.pi, 181), self.limit)
        circle = (*border, np.zeros(181, dtype=bool))
        if outside.all():
            return [circle] if contains(*closed, self.lon0, self.lat0) else []
        # Points outside are moved to the border of the map
        clon[outside], clat[outside] = self._from_centre(azimuth[outside], self.limit)
        parts = [(clon, clat, ~(outside & np.roll(outside, -1)))]
        # The point opposite of the centre is inside: the area is the outside of this line
        if contains(*closed, self.lon0 + 180, float(np.clip(-self.lat0, -89.9, 89.9))):
            parts.append(circle)
        return parts


# --- polygons in longitude and latitude ---
def unwrap(lon):
    """Longitudes without jumps at the dateline."""
    lon = np.asarray(lon, dtype=float)
    return lon[0] + np.concatenate(([0.0], np.cumsum((np.diff(lon) + 180) % 360 - 180)))


def polar_turn(lon) -> float:
    """360 or -360 for a polygon around a pole, otherwise 0."""
    return 360.0 * round((lon[-1] - lon[0] + (lon[0] - lon[-1] + 180) % 360 - 180) / 360)


def close_at_pole(lon, lat):
    """A polygon around a pole (Antarctica) becomes a closed one by adding the pole."""
    turn = polar_turn(lon)
    if not turn:
        return lon, lat
    pole = 90.0 if np.mean(lat) > 0 else -90.0
    return (np.concatenate((lon, [lon[0] + turn, lon[0] + turn, lon[0]])),
            np.concatenate((lat, [lat[0], pole, pole])))


def clip_box(lon, lat, box: Region):
    """The part of a polygon in a box (Sutherland-Hodgman)."""
    for axis, limit, sign in ((0, box.lon_min, 1), (0, box.lon_max, -1), (1, box.lat_min, 1), (1, box.lat_max, -1)):
        if len(lon) == 0:
            break
        values = (lon if axis == 0 else lat) - limit
        inside = values * sign >= 0
        if inside.all():
            continue
        if not inside.any():
            return lon[:0], lat[:0]
        following = np.roll(inside, -1)
        crossing = np.nonzero(inside != following)[0]
        after = (crossing + 1) % len(lon)
        f = values[crossing] / (values[crossing] - values[after])
        clon = lon[crossing] + f * (lon[after] - lon[crossing])
        clat = lat[crossing] + f * (lat[after] - lat[crossing])
        if axis == 0:
            clon[:] = limit
        else:
            clat[:] = limit
        kept = np.nonzero(inside)[0]
        order = np.argsort(np.concatenate((kept, crossing + 0.5)), kind='stable')
        lon = np.concatenate((lon[kept], clon))[order]
        lat = np.concatenate((lat[kept], clat))[order]
    return lon, lat


def densify(lon, lat, step=1.0, close=True):
    """Adds points to long edges, which are curved in most projections. Returns a new, closed line."""
    if close and (lon[0] != lon[-1] or lat[0] != lat[-1]):
        lon, lat = np.append(lon, lon[0]), np.append(lat, lat[0])
    n = np.maximum(1, np.ceil(np.maximum(np.abs(np.diff(lon)), np.abs(np.diff(lat))) / step)).astype(int)
    if n.max() == 1:
        return np.array(lon), np.array(lat)
    start = np.repeat(np.arange(len(n)), n)
    f = (np.arange(n.sum()) - np.repeat(np.cumsum(n) - n, n)) / n[start]
    return (np.append(lon[start] + f * (lon[start + 1] - lon[start]), lon[-1]),
            np.append(lat[start] + f * (lat[start + 1] - lat[start]), lat[-1]))


def on_border(lon, lat, box: Region, eps=1e-9):
    """True for each edge i -> i + 1 which runs along the border of the box."""
    result = np.zeros(len(lon), dtype=bool)
    for values, limit in ((lon, box.lon_min), (lon, box.lon_max), (lat, box.lat_min), (lat, box.lat_max)):
        there = np.abs(values - limit) < eps
        result |= there & np.roll(there, -1)
    return result


def contains(lon, lat, plon, plat) -> bool:
    """True if the point is in the polygon (longitudes without jumps)."""
    lon2, lat2 = np.roll(lon, -1), np.roll(lat, -1)
    cross = (lat > plat) != (lat2 > plat)
    if not cross.any():
        return False
    at = lon[cross] + (plat - lat[cross]) / (lat2[cross] - lat[cross]) * (lon2[cross] - lon[cross])
    first, last = int(np.floor((lon.min() - plon) / 360)), int(np.ceil((lon.max() - plon) / 360))
    return any(np.count_nonzero(at > plon + 360 * k) % 2 == 1 for k in range(first, last + 1))


# --- shorelines ---
class Shoreline:
    """
    A file of the GSHHG shorelines in the native binary format (gshhs_[clihf].b): for each polygon a
    header of 11 integers and the points in millionths of a degree, all big-endian int32.
    Level 1: land, 2: lakes, 3: islands in lakes, 4: ponds on these islands, 5: Antarctica (border
    of the ice), 6: Antarctica (grounding line).
    """

    def __init__(self, filename):
        self.filename = filename
        self.data = np.memmap(filename, dtype='>i4', mode='r')
        starts, i, size = [], 0, len(self.data)
        while i + 11 <= size:
            n = int(self.data[i + 1])
            if n < 0 or i + 11 + 2 * n > size:
                raise ValueError(f'{filename} is not a (complete) GSHHG file')
            starts.append(i)
            i += 11 + 2 * n
        if i != size or not starts:
            raise ValueError(f'{filename} is not a (complete) GSHHG file')
        self.starts = np.array(starts)
        header = np.asarray(self.data[self.starts[:, None] + np.arange(11)], dtype=np.int64)
        self.n = header[:, 1]
        self.level = header[:, 2] & 255
        self.west, self.east, self.south, self.north = (header[:, 3:7] * 1e-6).T
        first, last = self.starts + 11, self.starts + 9 + 2 * self.n
        self.closed = (self.data[first] == self.data[last]) & (self.data[first + 1] == self.data[last + 1])
        if self.level.min() < 1 or self.level.max() > 6:
            raise ValueError(f'{filename} is not a GSHHG file of version 2')

    def __len__(self):
        return len(self.starts)

    def polygon(self, i):
        """Longitudes (without jumps) and latitudes, first and last point are different."""
        start = self.starts[i] + 11
        points = np.asarray(self.data[start:start + 2 * self.n[i]], dtype=float).reshape(-1, 2) * 1e-6
        if len(points) > 1 and (points[0] == points[-1]).all():
            points = points[:-1]
        return unwrap(points[:, 0]), points[:, 1]

    def small_polygons(self, numbers, centres):
        """
        The points of many small polygons at once: lon, lat (one after the other, each closed) and the
        number of points of each. The longitudes are next to the centres.
        """
        n = self.n[numbers]
        offsets = np.arange(n.sum()) - np.repeat(np.cumsum(n) - n, n)
        index = np.repeat(self.starts[numbers] + 11, n) + 2 * offsets
        lon = wrap(self.data[index] * 1e-6, np.repeat(centres, n))
        return lon, self.data[index + 1] * 1e-6, n

    def select(self, box: typing.Optional[Region] = None, min_size=0.0, grounding_line=False):
        """Numbers of the polygons touching a box and larger than min_size degrees."""
        chosen = (self.level != (5 if grounding_line else 6)) & (self.n > 3)        # 3: only two different points
        width = self.east - self.west
        chosen &= (self.north - self.south >= min_size) | (width >= min_size)
        if box is not None:
            chosen &= (self.north >= box.lat_min) & (self.south <= box.lat_max)
            offset = (self.west - box.lon_min) % 360      # west border seen from the box
            chosen &= (offset <= box.width) | (offset + width >= 360) | (width >= 359)
        return np.nonzero(chosen)[0]


@functools.lru_cache(maxsize=8)
def _shoreline(filename, _mtime):
    return Shoreline(filename)


def shoreline_files(folder='') -> dict:
    """Resolution -> file. Files of the folder of the user come first, then the ones of redvypr."""
    files = {}
    for directory in (SHORELINE_FOLDER, folder):
        if not directory or not os.path.isdir(directory):
            continue
        for path, _folders, names in os.walk(directory):
            for name in names:
                match = re.fullmatch(r'gshhs_([clihf])\.b', name)
                if match:
                    files[match.group(1)] = os.path.join(path, name)
    return files


def load_shoreline(filename) -> Shoreline:
    return _shoreline(filename, os.path.getmtime(filename))


def choose_resolution(width, available, wanted='auto') -> typing.Optional[str]:
    """The resolution for a map of a width [m]: the best one that is there and not finer than useful."""
    available = [r for r in RESOLUTIONS if r in available]
    if not available:
        return None
    if wanted != 'auto':
        finest = wanted
    else:
        finest = [r for r in RESOLUTIONS if width <= RESOLUTION_WIDTHS[r]][-1]
    coarser = [r for r in available if RESOLUTIONS.index(r) <= RESOLUTIONS.index(finest)]
    return coarser[-1] if coarser else available[0]


def shoreline_areas(projection: Projection, shoreline: Shoreline, box: typing.Optional[Region] = None,
                    min_size=0.0) -> dict:
    """The projected shorelines, level (1 to 4, Antarctica is land) -> x, y, connect area, connect line."""
    if box is not None:         # the same box with the longitudes of the map
        shift = float(wrap(box.centre[0], projection.lon0)) - box.centre[0]
        box = box._replace(lon_min=box.lon_min + shift, lon_max=box.lon_max + shift)
        if projection.limit is None:
            box = box._replace(lon_min=max(box.lon_min, projection.domain.lon_min),
                               lon_max=min(box.lon_max, projection.domain.lon_max))
    numbers = shoreline.select(box if box is not None or projection.limit is not None else projection.domain,
                               min_size)
    levels = np.where(shoreline.level[numbers] >= 5, 1, shoreline.level[numbers])
    # Most polygons are small and completely on the map, they do not have to be cut
    west, east = shoreline.west[numbers], shoreline.east[numbers]
    south, north = shoreline.south[numbers], shoreline.north[numbers]
    small = (east - west < 2) & (north - south < 2) & shoreline.closed[numbers]
    if box is None and projection.limit is not None:
        centres = (west + east) / 2
        distance = projection._to_centre(centres, (south + north) / 2)[1]
        invisible = small & (distance > projection.limit + 3)
        small &= distance < projection.limit - 3
    else:
        inside = projection.domain if box is None else box
        invisible = np.zeros(len(numbers), dtype=bool)
        centres = wrap((west + east) / 2, inside.centre[0])
        half = (east - west) / 2
        small &= (centres - half > inside.lon_min) & (centres + half < inside.lon_max)
        small &= (south > inside.lat_min) & (north < inside.lat_max)
    areas = {}
    for level in sorted(set(levels.tolist())):
        parts = [part for i in numbers[(levels == level) & ~small & ~invisible]
                 for part in projection.area(*shoreline.polygon(i), box=box)]
        lons, lats, draws = ([part[i] for part in parts] for i in range(3))
        sizes = [len(lon) for lon in lons]
        chosen = (levels == level) & small
        if chosen.any():
            lon, lat, n = shoreline.small_polygons(numbers[chosen], centres[chosen])
            lons, lats, draws = lons + [lon], lats + [lat], draws + [np.ones(len(lon), dtype=bool)]
            sizes = np.concatenate((sizes, n)).astype(int)
        if not lons:
            continue
        x, y = projection._project(np.concatenate(lons), np.concatenate(lats))
        fill = np.ones(len(x), dtype=bool)
        fill[np.cumsum(sizes) - 1] = False
        bad = np.isnan(x)
        if bad.any():
            x[bad] = y[bad] = 0
            fill &= ~bad
            fill[:-1] &= ~bad[1:]
        areas[level] = x, y, fill, fill & np.concatenate(draws)
    return areas


# --- graticule ---
STEPS = (1 / 60, 2 / 60, 5 / 60, 10 / 60, 15 / 60, 20 / 60, 30 / 60, 1, 2, 5, 10, 15, 30, 45, 90)
SMALL_STEPS = (1e-5, 2e-5, 5e-5, 1e-4, 2e-4, 5e-4, 1e-3, 2e-3, 5e-3)


def graticule_step(extent, n=6) -> float:
    """Distance of the lines for about n lines."""
    for step in SMALL_STEPS + STEPS:
        if extent / step <= n:
            return step
    return STEPS[-1]


def graticule_values(low, high, step):
    return np.arange(np.ceil(low / step - 1e-9), np.floor(high / step + 1e-9) + 1) * step


def graticule(projection: Projection, region: Region, n=6):
    """Meridians and parallels in a region: values of lon, values of lat, (x, y, connect) of the lines."""
    lons = graticule_values(region.lon_min, region.lon_max, graticule_step(region.width, n))
    lats = graticule_values(region.lat_min, region.lat_max, graticule_step(region.height, n))
    if region.width >= 360 and len(lons) > 1 and lons[-1] - lons[0] >= 360:
        lons = lons[:-1]
    d = projection.domain
    along_lat = np.linspace(max(region.lat_min, d.lat_min), min(region.lat_max, d.lat_max), 91)
    along_lon = np.linspace(region.lon_min, region.lon_max, 181)
    lines = [projection.line(np.full(91, lon), along_lat) for lon in lons]
    lines += [projection.line(along_lon, np.full(181, lat)) for lat in lats if abs(lat) < 90]
    if not lines:
        empty = np.empty(0)
        return lons, lats, (empty, empty, empty.astype(bool))
    return lons, lats, tuple(np.concatenate([line[i] for line in lines]) for i in range(3))


def crossings(projection: Projection, x, y, values, coordinate) -> list:
    """
    Where a line of map points (border of the view) meets meridians (coordinate 'lon') or parallels
    ('lat'): list of (index in the line as a float, value).
    """
    lon, lat = projection.inverse(x, y)
    found = []
    for value in values:
        d = lat - value if coordinate == 'lat' else (lon - value + 180) % 360 - 180
        with np.errstate(invalid='ignore'):
            change = (d[:-1] * d[1:] <= 0) & (np.abs(d[1:] - d[:-1]) < 90) & (d[1:] != d[:-1])
        for i in np.nonzero(change)[0]:
            position = i + d[i] / (d[i] - d[i + 1])
            if not any(abs(position - other) < 1e-6 and v == value for other, v in found):
                found.append((float(position), float(value)))
    return found


def format_angle(value, letters, minutes=True, decimals=3) -> str:
    """54.5, 'NS' -> 54°30'N"""
    letter = letters[0] if value > 1e-9 else letters[1] if value < -1e-9 else ''
    value = abs(value)
    if not minutes:
        return f'{value:.{decimals}f}°{letter}'
    total = value * 60
    if abs(total - round(total)) < 1e-6:
        degrees, rest = divmod(int(round(total)), 60)
        return f'{degrees}°{rest:02d}\'{letter}' if rest else f'{degrees}°{letter}'
    degrees = int(value)
    return f'{degrees}°{(value - degrees) * 60:06.3f}\'{letter}'


def format_lon(value, **kwargs):
    value = float(wrap(value))
    return format_angle(value, 'EW', **kwargs) if abs(abs(value) - 180) > 1e-9 else '180°'


def format_lat(value, **kwargs):
    return format_angle(float(value), 'NS', **kwargs)


GEOD = pyproj.Geod(ellps='WGS84')


def screen_angle(projection: Projection, lon, lat, heading) -> typing.Optional[float]:
    """Direction of a heading (0: north, 90: east) on the map, in degrees clockwise from up."""
    lon2, lat2, _back = GEOD.fwd(lon, lat, heading, 100.0)
    x, y = projection.forward([lon, lon2], [lat, lat2])
    if not np.isfinite(x).all() or (x[0] == x[1] and y[0] == y[1]):
        return None
    return float(np.degrees(np.arctan2(x[1] - x[0], y[1] - y[0])))
