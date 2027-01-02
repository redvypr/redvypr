"""
Downloads free maps of a region: depths, heights, coasts and sea marks, without any gui.

The servers refuse large regions at once, so grids are fetched in parts and put together in one GeoTIFF with overviews.
A file is only there under its name when it is complete. Beside it is a text with its source and license.
"""
import dataclasses
import datetime
import http.client
import json
import math
import os
import re
import shutil
import ssl
import threading
import typing
import urllib.error
import urllib.parse
import urllib.request
import zipfile

import numpy as np

from redvypr.devices.plot import map_raster as raster
from redvypr.devices.plot.map_geography import Region

USER_AGENT = 'map-download/1.0'
EMODNET_URL = 'https://ows.emodnet-bathymetry.eu/wcs'
ETOPO_URL = 'https://coastwatch.pfeg.noaa.gov/erddap/griddap/ETOPO_2022_v1_15s.nc'
COPERNICUS_URL = 'https://copernicus-dem-30m.s3.amazonaws.com'
OVERPASS_URL = 'https://overpass-api.de/api/interpreter'
GSHHG_URL = 'https://www.soest.hawaii.edu/pwessel/gshhg/gshhg-bin-2.3.7.zip'

CHUNK = 64 * 1024
TIMEOUT = 60                # seconds without any data
WAITS = (2, 8)              # seconds before the next trials
SNAP = 60                   # regions are enlarged to full minutes
MB = 1e6


class DownloadError(ValueError):
    """The text is for the user."""


class Cancelled(Exception):
    pass


class Progress:
    """Passes on what is done and whether the user wants to stop. Bytes, total is an estimate at first."""

    def __init__(self, report: typing.Optional[typing.Callable] = None):
        self.report = report
        self.stopped = threading.Event()
        self.done, self.total = 0, 0

    def cancel(self):
        self.stopped.set()

    def add(self, n):
        if self.stopped.is_set():
            raise Cancelled()
        self.done += n
        if self.report is not None:
            self.report(self.done, max(self.total, self.done))

    def wait(self, seconds):
        if self.stopped.wait(seconds):
            raise Cancelled()


# --- http ---
def _context():
    context = ssl.create_default_context()
    try:                        # python of macOS has no certificates
        import certifi
        context.load_verify_locations(certifi.where())
    except (ImportError, OSError):
        pass
    return context


def _reason(error, host) -> str:
    if isinstance(error, urllib.error.HTTPError):
        if error.code in (429, 503, 504):
            return f'{host} is busy, try it again later'
        return f'{host} answers with an error ({error.code} {error.reason})'
    return f'{host} cannot be reached: {getattr(error, "reason", error) or type(error).__name__}'


def _request(url, progress: Progress, data=None, start=0, write=None, missing_ok=False):
    """
    The content of an address, tried again after errors which can be temporary. write: gets (bytes, position, size of all)
    instead. None for a file which does not exist, if missing_ok.
    """
    host = urllib.parse.urlsplit(url).hostname
    for wait in (*WAITS, None):
        received, before = [], progress.done
        try:
            headers = {'User-Agent': USER_AGENT, **({'Range': f'bytes={start}-'} if start else {})}
            request = urllib.request.Request(url, data=data, headers=headers)
            with urllib.request.urlopen(request, timeout=TIMEOUT, context=_context()) as answer:
                position = start if answer.status == 206 else 0
                size = answer.headers.get('Content-Length')
                size = None if size is None else position + int(size)
                while chunk := answer.read(CHUNK):
                    if write is not None:
                        write(chunk, position, size)
                    else:
                        received.append(chunk)
                    position += len(chunk)
                    progress.add(len(chunk))
                if size is not None and position < size:
                    raise http.client.IncompleteRead(b'', size - position)
            return b''.join(received)
        except urllib.error.HTTPError as e:
            if e.code == 404 and missing_ok:
                return None
            if wait is None or e.code < 500 and e.code != 429:
                raise DownloadError(_reason(e, host)) from None
        except (OSError, http.client.HTTPException) as e:       # URLError and timeouts are OSError
            if write is not None:       # what is there is not loaded again
                raise DownloadError(_reason(e, host) + '. Start it again, it goes on where it has stopped') from None
            if wait is None:
                raise DownloadError(_reason(e, host)) from None
        progress.done = before
        progress.wait(wait)


def fetch_file(url, path, progress: Progress):
    """A large file, goes on with what is already there from an interrupted download."""
    part = path + '.part'
    start = os.path.getsize(part) if os.path.isfile(part) else 0
    progress.done = start
    with open(part, 'ab') as f:
        def write(chunk, position, size):
            if position != f.tell():        # the server sends all of it again
                f.seek(position)
                f.truncate()
                progress.done = position
            progress.total = size or progress.total
            f.write(chunk)
        try:
            _request(url, progress, start=start, write=write)
        except DownloadError as e:
            if '416' not in str(e):         # nothing more to send: it was complete
                raise
    os.replace(part, path)


# --- regions ---
def _snap(region: Region) -> Region:
    """Enlarged to full minutes, with longitudes from -180 to 180."""
    shift = 360 * math.floor((region.lon_min + 180) / 360)
    west, east = region.lon_min - shift, region.lon_max - shift
    west, south = (math.floor(round(v * SNAP, 6)) / SNAP for v in (west, region.lat_min))
    east, north = (math.ceil(round(v * SNAP, 6)) / SNAP for v in (east, region.lat_max))
    return Region(west, east, max(south, -90.0), min(north, 90.0))


def _parts(region: Region, step) -> list:
    """The region in parts of step degrees."""
    def edges(low, high):
        inner = [v for v in np.arange(math.ceil(low / step) * step, high, step).tolist() if low < v < high]
        return list(zip([low, *inner], [*inner, high]))
    return [Region(w, e, s, n) for s, n in edges(region.lat_min, region.lat_max) for w, e in edges(region.lon_min, region.lon_max)]


def _number(value, letters) -> str:
    return f'{abs(value):.2f}'.rstrip('0').rstrip('.') + letters[value < 0]


def region_name(region: Region) -> str:
    return (f'{_number(region.lat_min, "NS")}-{_number(region.lat_max, "NS")}_'
            f'{_number(region.lon_min, "EW")}-{_number(region.lon_max, "EW")}')


class _Grid:
    """A GeoTIFF which is written in parts. rows and columns per degree, offset of the pixels in parts of a pixel."""

    def __init__(self, path, region: Region, rows, columns, offset=0.0):
        import rasterio.transform
        rasterio = raster.rasterio_module()
        self.path, self.region, self.rows, self.columns = path, region, rows, columns
        self.width, self.height = round(region.width * columns), round(region.height * rows)
        transform = rasterio.transform.from_origin(region.lon_min - offset / columns, region.lat_max + offset / rows,
                                                   1 / columns, 1 / rows)
        self.values = 0
        self.file = rasterio.open(path + '.part', 'w', driver='GTiff', width=self.width, height=self.height, count=1,
                                  dtype='float32', crs='EPSG:4326', transform=transform, nodata=float('nan'), tiled=True,
                                  compress='deflate', predictor=3, bigtiff='if_safer', SPARSE_OK=True)

    def write(self, part: Region, z):
        """z: rows from north to south, its north west corner is the one of the part."""
        from rasterio.windows import Window
        row, column = round((self.region.lat_max - part.lat_max) * self.rows), round((part.lon_min - self.region.lon_min) * self.columns)
        z = np.asarray(z, dtype=np.float32)
        z = z[max(0, -row):self.height - row, max(0, -column):self.width - column]
        row, column = max(0, row), max(0, column)
        if z.size:
            self.values += int(np.isfinite(z).sum())
            self.file.write(z, 1, window=Window(column, row, z.shape[1], z.shape[0]))

    def finish(self):
        rasterio = raster.rasterio_module()
        self.file.close()
        factors = [f for f in (2, 4, 8, 16, 32) if max(self.width, self.height) / f > 128]
        if factors:
            with rasterio.open(self.path + '.part', 'r+') as f:
                f.build_overviews(factors, rasterio.enums.Resampling.average)
        os.replace(self.path + '.part', self.path)

    def discard(self):
        self.file.close()
        if os.path.exists(self.path + '.part'):
            os.remove(self.path + '.part')


def _read_tiff(content):
    """(values, longitude of the west border, latitude of the north border)"""
    raster.rasterio_module()
    from rasterio.errors import RasterioError
    from rasterio.io import MemoryFile
    try:
        with MemoryFile(content) as memory, memory.open() as f:
            return f.read(1), f.transform.c, f.transform.f
    except RasterioError:
        raise DownloadError('The server has not sent a map but: ' + re.sub(r'(<[^>]*>|\s)+', ' ', content[:600].decode(
            'utf-8', 'replace')).strip()[:200]) from None


# --- datasets ---
@dataclasses.dataclass
class Result:
    path: str                       # file, or folder of the shorelines
    settings: dict = dataclasses.field(default_factory=dict)        # of the layer
    existed: bool = False


class Dataset:
    key = name = resolution = about = license = attribution = notice = page = ''
    kind = 'raster'                 # of the layer, 'shoreline' without
    coverage = Region()
    most = 100.0                    # square degrees at once
    density = 1.0                   # bytes of the download for a square degree, estimated
    ending = '.tif'
    settings = {}

    def region(self, region: typing.Optional[Region]) -> Region:
        """What is downloaded for a region. DownloadError with the reason if this is not possible."""
        region = _snap(region)
        if region.lon_max > 180:
            raise DownloadError('The region crosses 180°, choose one side of it')
        c = self.coverage
        region = Region(max(region.lon_min, c.lon_min), min(region.lon_max, c.lon_max),
                        max(region.lat_min, c.lat_min), min(region.lat_max, c.lat_max))
        if region.width <= 0 or region.height <= 0:
            raise DownloadError('There is no data of this region')
        if region.width * region.height > self.most:
            raise DownloadError(f'The region is too large: {region.width * region.height:.0f} square degrees, not more than '
                                f'{self.most:g} are possible')
        return region

    def size(self, region: Region) -> float:
        """Estimated bytes of the download."""
        region = self.region(region)
        return region.width * region.height * self.density

    def target(self, region, folder) -> str:
        return os.path.join(folder, f'{self.key}_{region_name(self.region(region))}{self.ending}')

    def exists(self, region, folder) -> bool:
        return os.path.isfile(self.target(region, folder))

    def download(self, region, folder, progress: typing.Optional[Progress] = None, again=False) -> Result:
        """Downloads the region into the folder. A file which is already there is used, unless again."""
        progress = progress or Progress()
        path = self.target(region, folder)
        result = Result(path, {**self.settings, 'attribution': self.attribution})
        if not again and self.exists(region, folder):
            result.existed = True
            return result
        if self.kind == 'raster':
            raster.rasterio_module()
        os.makedirs(folder, exist_ok=True)
        size = self.size(region)
        if shutil.disk_usage(folder).free < 3 * size + 100 * MB:
            raise DownloadError(f'There is not enough space in {folder}')
        progress.done, progress.total = 0, size
        region = self.region(region)
        try:
            self.fetch(region, path, progress)
        except OSError as e:
            raise DownloadError(f'The file cannot be written: {e}') from None
        self.write_source(path, region)
        return result

    def fetch(self, region: Region, path, progress):
        raise NotImplementedError

    def write_source(self, path, region):
        today = datetime.datetime.now(datetime.timezone.utc).strftime('%Y-%m-%d')
        with open(path + '.source.txt', 'w', encoding='utf-8') as f:
            f.write(f'Data:        {self.name}\nDescription: {self.about}\nSource:      {self.page}\nLicense:     {self.license}\n'
                    f'Attribution: {self.attribution}\nDownloaded:  {today}\n')
            if region is not None:
                f.write(f'Region:      {region_name(region).replace("_", " ")}\n')
            f.write(''.join(f'{text}.\n' for text in (self.notice, 'Not to be used for navigation') if text))

    def _grid(self, region, path, progress, rows, columns, step, read, offset=0.0):
        """Puts the parts together. read(part) -> values from north to south, west and north border, or None."""
        grid = _Grid(path, region, rows, columns, offset)
        try:
            for part in _parts(region, step):
                found = read(part)
                if found is not None:
                    z, west, north = found
                    grid.write(part._replace(lon_min=west, lat_max=north), z)
                progress.add(0)
            if not grid.values:
                raise DownloadError('There are no values in this region')
            grid.finish()
        except BaseException:
            grid.discard()
            raise


class Emodnet(Dataset):
    key, name, resolution = 'emodnet', 'EMODnet Bathymetry', '115 m'
    about = 'Depths of the European seas, from surveys and gaps filled with GEBCO'
    license = 'CC BY 4.0'
    attribution = 'EMODnet Bathymetry Consortium (CC BY 4.0)'
    page = 'https://emodnet.ec.europa.eu/en/bathymetry'
    coverage = Region(-70.5, 43.0, 11.0, 90.0)
    density = 960 ** 2 * 4 * 1.5        # the server adds a border to each part
    settings = {'colormap': 'bathymetry', 'valid_max': 0.0}

    def fetch(self, region, path, progress):
        def read(part):
            query = urllib.parse.urlencode([
                ('service', 'WCS'), ('version', '2.0.1'), ('request', 'GetCoverage'), ('coverageId', 'emodnet__mean'),
                ('format', 'image/tiff'), ('subset', f'Lat({part.lat_min:.8f},{part.lat_max:.8f})'),
                ('subset', f'Long({part.lon_min:.8f},{part.lon_max:.8f})')])
            z, west, north = _read_tiff(_request(f'{EMODNET_URL}?{query}', progress))
            return np.where(np.abs(z) < 12000, z, np.nan), west, north
        self._grid(region, path, progress, 960, 960, 2, read)


class Etopo(Dataset):
    key, name, resolution = 'etopo2022', 'ETOPO 2022', '450 m'
    about = 'Depths and heights of the whole earth'
    license = 'May be used and redistributed for free'
    attribution = 'ETOPO 2022, NOAA'
    page = 'https://coastwatch.pfeg.noaa.gov/erddap/griddap/ETOPO_2022_v1_15s.html'
    most = 1600.0
    density = 240 ** 2 * 4.1
    settings = {'colormap': 'topography'}

    def fetch(self, region, path, progress):
        import netCDF4

        def read(part):
            half = 1 / 480
            query = ''.join(f'[({low + half:.8f}):1:({high - half:.8f})]' for low, high in (
                (part.lat_min, part.lat_max), (part.lon_min, part.lon_max)))
            content = _request(f'{ETOPO_URL}?{urllib.parse.quote("z" + query)}', progress)
            try:
                with netCDF4.Dataset('etopo', memory=content) as f:
                    lat, lon = f['latitude'][:], f['longitude'][:]
                    z = np.ma.filled(f['z'][:].astype(float), np.nan)
            except (OSError, IndexError, KeyError):
                raise DownloadError('The server has not sent a map') from None
            return (z if lat[0] > lat[-1] else z[::-1]), float(lon.min()) - half, float(lat.max()) + half
        self._grid(region, path, progress, 240, 240, 10, read)


class Copernicus(Dataset):
    key, name, resolution = 'copernicus30', 'Copernicus DEM GLO-30', '30 m'
    about = 'Heights of the land of the whole earth, with buildings and trees. The sea and land below its level are transparent'
    license = 'Licence for the use of the Copernicus WorldDEM-30: free of charge, with the attribution'
    # this text is required by the license, and the disclaimer if the data are passed on
    attribution = ('produced using Copernicus WorldDEM-30 © DLR e.V. 2010-2014 and © Airbus Defence and Space GmbH 2014-2018 '
                   'provided under COPERNICUS by the European Union and ESA; all rights reserved')
    notice = ('The organisations in charge of the Copernicus programme by law or by delegation do not incur any liability for '
              'any use of the Copernicus WorldDEM-30')
    page = 'https://registry.opendata.aws/copernicus-dem/'
    most = 16.0
    density = 20 * MB
    settings = {'colormap': 'topography', 'valid_min': 0.01}        # the sea has the height 0 and stays transparent

    def size(self, region):
        region = self.region(region)        # whole tiles are loaded
        return self.density * len(self.tiles(region))

    @staticmethod
    def tiles(region) -> list:
        """(latitude, longitude) of the south west corners of the tiles of a degree."""
        return [(lat, lon) for lat in range(math.floor(region.lat_min), math.ceil(region.lat_max))
                for lon in range(math.floor(region.lon_min), math.ceil(region.lon_max))]

    @staticmethod
    def columns(region) -> int:
        """Pixels per degree of longitude, there are fewer towards the poles."""
        lat = 0 if region.lat_min < 0 < region.lat_max else min(abs(region.lat_min), abs(region.lat_max))
        for limit, columns in ((85, 360), (80, 720), (70, 1200), (60, 1800), (50, 2400)):
            if lat >= limit:
                return columns
        return 3600

    def fetch(self, region, path, progress):
        rasterio = raster.rasterio_module()
        from rasterio.io import MemoryFile
        columns = self.columns(region)
        grid = _Grid(path, region, 3600, columns, offset=0.5)       # the values are at the corners, not in the middle
        try:
            for lat, lon in self.tiles(region):
                name = (f'Copernicus_DSM_COG_10_{"NS"[lat < 0]}{abs(lat):02d}_00_{"EW"[lon < 0]}{abs(lon):03d}_00_DEM')
                content = _request(f'{COPERNICUS_URL}/{name}/{name}.tif', progress, missing_ok=True)
                if content is None:         # only water
                    continue
                try:
                    with MemoryFile(content) as memory, memory.open() as f:
                        z = f.read(1, out_shape=(3600, columns), resampling=rasterio.enums.Resampling.bilinear)
                except rasterio.errors.RasterioError:
                    raise DownloadError('The server has not sent a map') from None
                grid.write(Region(lon, lon + 1, lat, lat + 1), z)
            if not grid.values:
                raise DownloadError('There is only water in this region')
            grid.finish()
        except BaseException:
            grid.discard()
            raise


class _OpenStreetMap(Dataset):
    kind, ending = 'vector', '.geojson'
    license = 'Open Database License (ODbL) 1.0'
    attribution = '© OpenStreetMap contributors'
    page = 'https://www.openstreetmap.org/copyright'
    most = 25.0
    query, nothing = '', ''

    def fetch(self, region, path, progress):
        box = f'{region.lat_min:.5f},{region.lon_min:.5f},{region.lat_max:.5f},{region.lon_max:.5f}'
        data = urllib.parse.urlencode({'data': f'[out:json][timeout:180];{self.query.replace("BOX", box)}'}).encode()
        try:
            content = json.loads(_request(OVERPASS_URL, progress, data=data))
            elements = content['elements']
        except (ValueError, KeyError, TypeError) as e:
            if isinstance(e, DownloadError):
                raise
            raise DownloadError('The server of OpenStreetMap has not sent a map, try it again later') from None
        if 'error' in content.get('remark', ''):        # not complete
            raise DownloadError(f'OpenStreetMap: {content["remark"][:200]}. Try a smaller region')
        features = [f for f in map(self.feature, elements) if f is not None]
        if not features:
            raise DownloadError(self.nothing)
        try:
            with open(path + '.part', 'w', encoding='utf-8') as f:
                json.dump({'type': 'FeatureCollection', 'features': features}, f, ensure_ascii=False, separators=(',', ':'))
            os.replace(path + '.part', path)
        finally:
            if os.path.exists(path + '.part'):
                os.remove(path + '.part')

    def feature(self, element) -> typing.Optional[dict]:
        raise NotImplementedError


class OsmCoast(_OpenStreetMap):
    key, name, resolution = 'osm_coast', 'Coastline of OpenStreetMap', 'very fine'
    about = 'Lines of the coast with harbours and piers. The areas of the land stay the ones of the shoreline GSHHG'
    density = 1.7 * MB
    settings = {'color': '#303030', 'linewidth': 1.0}
    query = 'way["natural"="coastline"](BOX);out tags geom;'
    nothing = 'There is no coast in this region'

    def feature(self, element):
        line = [[p['lon'], p['lat']] for p in element.get('geometry') or [] if p]
        name = element.get('tags', {}).get('name')
        return None if len(line) < 2 else {'type': 'Feature', 'properties': {'name': name} if name else {},
                                           'geometry': {'type': 'LineString', 'coordinates': line}}


class OsmSeamarks(_OpenStreetMap):
    key, name, resolution = 'osm_seamarks', 'Sea marks of OpenStreetMap', 'points'
    about = 'Buoys, beacons, lights, wrecks, rocks. Not complete and not checked'
    density = 0.9 * MB
    settings = {'color': '#5070a0', 'pointsize': 5.0}
    query = '(node["seamark:type"](BOX);way["seamark:type"](BOX););out tags center;'
    nothing = 'There are no sea marks in this region'
    COLORS = {'red': '#d01010', 'green': '#00a040', 'yellow': '#f0c800', 'black': '#101010', 'white': '#ffffff',
              'orange': '#ff8000', 'blue': '#2050d0', 'grey': '#909090', 'brown': '#805020'}
    TYPES = {'wreck': '#8030a0', 'rock': '#707070', 'obstruction': '#8030a0'}

    def feature(self, element):
        place, tags = element if 'lat' in element else element.get('center'), element.get('tags', {})
        kind = tags.get('seamark:type')
        if not place or not kind:
            return None

        def tag(name):
            return tags.get(f'seamark:{kind}:{name}')
        light = [tags.get(f'seamark:light:{n}') or tags.get(f'seamark:light:1:{n}') for n in ('character', 'group', 'colour', 'period')]
        light = ' '.join(filter(None, [(light[0] or '') + (f'({light[1]})' if light[1] else ''), light[2],
                                       f'{light[3]} s' if light[3] else ''])).strip()
        properties = {'name': tags.get('seamark:name') or tags.get('name'), 'type': kind.replace('_', ' '),
                      'category': (tag('category') or '').replace('_', ' '), 'colour': tag('colour'), 'light': light,
                      'depth': tag('depth') or tags.get('depth'),
                      'marker-color': self.COLORS.get((tag('colour') or '').split(';')[0]) or self.TYPES.get(kind)}
        return {'type': 'Feature', 'properties': {k: v for k, v in properties.items() if v},
                'geometry': {'type': 'Point', 'coordinates': [place['lon'], place['lat']]}}


class Gshhg(Dataset):
    key, name, resolution = 'gshhg', 'GSHHG shoreline', 'up to 100 m'
    about = 'Shorelines and areas of the land of the whole earth in all resolutions, replaces the coarse ones of the map'
    license = 'GNU Lesser General Public License'
    attribution = 'GSHHG, Wessel and Smith 1996'
    page = 'https://www.soest.hawaii.edu/pwessel/gshhg/'
    kind = 'shoreline'
    FILES = ('gshhs_i.b', 'gshhs_h.b', 'gshhs_f.b')

    def region(self, region=None):
        return Region()                 # always the whole earth

    def size(self, region=None):
        return 119 * MB

    def target(self, region, folder):
        return os.path.join(folder, 'gshhg')

    def exists(self, region, folder):
        return all(os.path.isfile(os.path.join(self.target(region, folder), name)) for name in self.FILES)

    def fetch(self, _region, path, progress):
        os.makedirs(path, exist_ok=True)
        archive = os.path.join(path, 'gshhg.zip')
        if not os.path.isfile(archive):
            fetch_file(GSHHG_URL, archive, progress)
        try:
            with zipfile.ZipFile(archive) as z:
                found = {os.path.basename(n): n for n in z.namelist()}
                if not set(self.FILES) <= set(found):
                    raise DownloadError('The shorelines are not in the file of the server')
                for name in self.FILES:         # by their own name, whatever the path in the archive is
                    target = os.path.join(path, name)
                    with z.open(found[name]) as source, open(target + '.part', 'wb') as f:
                        shutil.copyfileobj(source, f)
                    os.replace(target + '.part', target)
        except zipfile.BadZipFile:
            raise DownloadError('The file of the shorelines is damaged, start the download again') from None
        finally:
            os.remove(archive)

    def write_source(self, path, region):
        super().write_source(os.path.join(path, 'gshhg'), None)


DATASETS = (Emodnet(), Etopo(), Copernicus(), OsmCoast(), OsmSeamarks(), Gshhg())
