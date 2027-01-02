"""
Raster layers of the map plot, without any gui: GeoTIFF, netCDF grids (GEBCO, EMODnet) and all other
formats of rasterio (GDAL), projected to the map, with colors and contour lines.

Only the part of a file seen on the map is read, in the resolution of the screen. rasterio is optional
(pip install redvypr[map]). netCDF is read with rasterio as well and not with netCDF4: the maps are
drawn in a thread and netCDF4 must not be used by several threads at once.
"""
import collections
import logging
import os
import threading
import typing
import warnings

import contourpy
import numpy as np
import pyproj
import pyqtgraph

from redvypr.devices.plot.map_geography import Projection, Region, wrap

logger = logging.getLogger('redvypr.device.map_plot.raster')

ENDINGS = ('*.tif', '*.tiff', '*.nc', '*.nc4', '*.grd', '*.asc', '*.vrt', '*.bag', '*.img')
FILE_FILTER = f'Raster files ({" ".join(ENDINGS)});;All files (*)'
PREFERRED_VARIABLES = ('elevation', 'depth', 'bathymetry', 'topo', 'z', 'altitude', 'height')
#: More values than this are not averaged when reading, every n-th one is taken
MAX_AVERAGE = 4e7
MAX_POINTS = 400000         # of the contour lines

OWN_COLORMAPS = {
    'bathymetry': ([0, .3, .6, .85, 1], ['#08306b', '#2171b5', '#6baed6', '#c6dbef', '#eff6fc']),
    'topography': ([0, .2, .4, .5, .5001, .62, .8, 1],
                   ['#08306b', '#2171b5', '#6baed6', '#e1eef8', '#4f9153', '#d6cd8c', '#94683d', '#ffffff'])}
COLORMAPS = [*OWN_COLORMAPS, 'viridis', 'plasma', 'inferno', 'magma', 'cividis', 'turbo', 'CET-L1', 'CET-D1']


class RasterError(ValueError):
    """The file cannot be shown, the text is for the user."""


def rasterio_module():
    try:
        import rasterio
        import rasterio.windows
        import rasterio.enums
    except ImportError:
        raise RasterError('Raster layers need the package rasterio: pip install redvypr[map]') from None
    return rasterio


def available() -> bool:
    try:
        rasterio_module()
        return True
    except RasterError:
        return False


def _open(name):
    rasterio = rasterio_module()
    try:
        with warnings.catch_warnings():     # files without georeference are reported by RasterSource
            warnings.simplefilter('ignore')
            return rasterio.open(name)
    except rasterio.errors.RasterioError as e:
        raise RasterError(f'Cannot read {os.path.basename(str(name))}: {e}') from None


def variables(filename) -> dict:
    """The grids in a file with several ones (netCDF): name -> name to open it. Empty for other files."""
    with _open(filename) as dataset:
        found = {name.rsplit(':', 1)[-1].strip('/'): name for name in dataset.subdatasets}
    return found


def choose_variable(names) -> str:
    for preferred in PREFERRED_VARIABLES:
        for name in names:
            if name.lower() == preferred:
                return name
    return next(iter(names))


class RasterSource:
    """An open raster file. To be used by one thread only."""

    def __init__(self, filename, variable='', band=1, crs=''):
        if not os.path.isfile(filename):
            raise RasterError(f'There is no file {filename}')
        found = variables(filename)
        name = filename
        if found:
            variable = variable or choose_variable(found)
            if variable not in found:
                raise RasterError(f'{os.path.basename(filename)} has no variable {variable}, but {", ".join(found)}')
            name = found[variable]
        self.dataset = dataset = _open(name)
        try:
            self._prepare(filename, band, crs)
        except Exception:
            dataset.close()
            raise

    def _prepare(self, filename, band, crs):
        dataset = self.dataset
        self.width, self.height = dataset.width, dataset.height
        if not 1 <= band <= dataset.count:
            raise RasterError(f'{os.path.basename(filename)} has {dataset.count} band(s), not {band}')
        transform = dataset.transform
        if transform.is_identity or transform.is_degenerate:
            raise RasterError(f'{os.path.basename(filename)} has no georeference')
        self.transform, self.inverse = transform, ~transform
        corners = np.array([(0, 0), (self.width, 0), (0, self.height), (self.width, self.height)], dtype=float)
        xs = (transform.a * corners[:, 0] + transform.b * corners[:, 1] + transform.c).tolist()
        ys = (transform.d * corners[:, 0] + transform.e * corners[:, 1] + transform.f).tolist()
        if crs:
            try:
                self.crs = pyproj.CRS.from_user_input(int(crs) if str(crs).isdigit() else crs)
            except pyproj.exceptions.CRSError as e:
                raise RasterError(f'Coordinate system "{crs}" not understood: {e}') from None
        elif dataset.crs:
            self.crs = pyproj.CRS.from_user_input(dataset.crs.to_wkt())
        elif min(xs) >= -361 and max(xs) <= 361 and min(ys) >= -91 and max(ys) <= 91:
            self.crs = pyproj.CRS.from_epsg(4326)       # looks like degrees
        else:
            raise RasterError(f'{os.path.basename(filename)} does not name its coordinate system, '
                              f'enter it in the settings of the layer')
        self.geographic = self.crs.is_geographic
        self.to_source = pyproj.Transformer.from_crs('EPSG:4326', self.crs, always_xy=True)
        self.x_centre = (min(xs) + max(xs)) / 2
        # Colored picture or values?
        interpretation = [c.name for c in dataset.colorinterp]
        self.palette = None
        if band == 1 and all(c in interpretation for c in ('red', 'green', 'blue')):
            self.bands = [interpretation.index(c) + 1 for c in ('red', 'green', 'blue')]
            self.alpha = interpretation.index('alpha') + 1 if 'alpha' in interpretation else None
            self.kind = 'image'
        else:
            self.bands, self.alpha, self.kind = [band], None, 'values'
            if interpretation[band - 1] == 'palette':
                self.palette = np.zeros((256, 4), dtype=np.uint8)
                for value, color in dataset.colormap(band).items():
                    if 0 <= value < 256:
                        self.palette[value] = color
                self.kind = 'image'
        self.scale, self.offset = dataset.scales[band - 1], dataset.offsets[band - 1]
        self.has_overviews = bool(dataset.overviews(self.bands[0]))
        self.region = self._region(min(xs), max(xs), min(ys), max(ys))

    def _region(self, x0, x1, y0, y1) -> Region:
        if self.geographic:
            return Region.create(x0, min(x1, x0 + 360), y0, y1)
        n = np.linspace(0, 1, 30)
        x = np.concatenate((x0 + n * (x1 - x0), np.full(30, x1), x0 + n * (x1 - x0), np.full(30, x0)))
        y = np.concatenate((np.full(30, y0), y0 + n * (y1 - y0), np.full(30, y1), y0 + n * (y1 - y0)))
        lon, lat = self.to_source.transform(x, y, direction='INVERSE')
        ok = np.isfinite(lon) & np.isfinite(lat)
        if not ok.any():
            raise RasterError('The position of the file is not on the earth, is the coordinate system right?')
        centre = self.to_source.transform((x0 + x1) / 2, (y0 + y1) / 2, direction='INVERSE')[0]
        lon = wrap(lon[ok], centre if np.isfinite(centre) else 0)
        return Region.create(lon.min(), lon.max(), lat[ok].min(), lat[ok].max())

    def close(self):
        self.dataset.close()

    # --- reading ---
    def position(self, lon, lat):
        """Column and row in the file, nan for nan."""
        if self.geographic:
            x, y = wrap(lon, self.x_centre), lat
        else:
            x, y = self.to_source.transform(lon, lat)
        with np.errstate(invalid='ignore', over='ignore'):
            x, y = np.where(np.isfinite(x), x, np.nan), np.where(np.isfinite(y), y, np.nan)
            column = self.inverse.a * x + self.inverse.b * y + self.inverse.c
            row = self.inverse.d * x + self.inverse.e * y + self.inverse.f
        return column, row

    def sample(self, column, row):
        """
        The values at columns and rows (2d arrays). Returns values as a float array with nan, or
        uint8 colors (..., 4) of a picture.
        """
        with np.errstate(invalid='ignore'):
            inside = (column >= 0) & (column <= self.width) & (row >= 0) & (row <= self.height)
        shape = column.shape + ((4,) if self.kind == 'image' else ())
        out = np.zeros(shape, dtype=np.uint8) if self.kind == 'image' else np.full(shape, np.nan, dtype=np.float32)
        groups = [inside]
        if self.geographic and inside.any() and np.ptp(column[inside]) > self.width / 2:
            # The view can contain both ends of a file of the world, read separately in full resolution
            groups = [inside & (column < self.width / 2), inside & (column >= self.width / 2)]
        for group in groups:
            if group.any():
                out[group] = self._sample_part(column[group], row[group], column.shape)
        return out

    def _sample_part(self, column, row, shape):
        rasterio = rasterio_module()
        c0, c1 = max(0, int(column.min()) - 1), min(self.width, int(np.ceil(column.max())) + 1)
        r0, r1 = max(0, int(row.min()) - 1), min(self.height, int(np.ceil(row.max())) + 1)
        window = rasterio.windows.Window(c0, r0, c1 - c0, r1 - r0)
        # Not more values than points on the screen
        size = (min(r1 - r0, 2 * shape[0]), min(c1 - c0, 2 * shape[1]))
        smaller = size != (r1 - r0, c1 - c0)
        average = smaller and self.palette is None and (self.has_overviews or (r1 - r0) * (c1 - c0) <= MAX_AVERAGE)
        resampling = rasterio.enums.Resampling.average if average else rasterio.enums.Resampling.nearest
        # Position in the array read, 0 is the centre of the first value
        j = (column - c0) * size[1] / (c1 - c0) - 0.5
        i = (row - r0) * size[0] / (r1 - r0) - 0.5
        if self.kind == 'image':
            i, j = np.clip(np.rint(i), 0, size[0] - 1).astype(int), np.clip(np.rint(j), 0, size[1] - 1).astype(int)
            data = self.dataset.read(self.bands, window=window, out_shape=(len(self.bands), *size), resampling=resampling)
            mask = self.dataset.read_masks(self.bands[0], window=window, out_shape=size)
            if self.palette is not None:
                colors = self.palette[np.clip(data[0], 0, 255).astype(int)[i, j]]
            else:
                colors = np.empty((len(i), 4), dtype=np.uint8)
                for k in range(3):
                    colors[:, k] = to_bytes(data[k])[i, j]
                colors[:, 3] = 255
                if self.alpha is not None:
                    alpha = self.dataset.read(self.alpha, window=window, out_shape=size)
                    colors[:, 3] = to_bytes(alpha)[i, j]
            colors[mask[i, j] == 0, 3] = 0
            return colors
        data = self.dataset.read(self.bands[0], window=window, out_shape=size, resampling=resampling, masked=True)
        values = np.ma.filled(data.astype(np.float32), np.nan)
        if self.scale != 1 or self.offset != 0:
            values = values * self.scale + self.offset
        return bilinear(values, i, j)


def to_bytes(data):
    """Colors with more than 8 bit."""
    if data.dtype == np.uint8:
        return data
    if data.dtype.kind == 'f':
        return (np.clip(np.nan_to_num(data), 0, 1) * 255).astype(np.uint8)
    return (np.clip(data, 0, None) / np.iinfo(data.dtype).max * 255).astype(np.uint8)


def bilinear(values, i, j):
    """Values between the points of a grid, next to gaps (nan) the nearest value."""
    i, j = np.clip(i, 0, values.shape[0] - 1), np.clip(j, 0, values.shape[1] - 1)
    i0, j0 = np.floor(i).astype(int), np.floor(j).astype(int)
    i1, j1 = np.minimum(i0 + 1, values.shape[0] - 1), np.minimum(j0 + 1, values.shape[1] - 1)
    fi, fj = (i - i0).astype(np.float32), (j - j0).astype(np.float32)
    result = ((values[i0, j0] * (1 - fj) + values[i0, j1] * fj) * (1 - fi)
              + (values[i1, j0] * (1 - fj) + values[i1, j1] * fj) * fi)
    gap = np.isnan(result)
    if gap.any():
        result[gap] = values[np.rint(i[gap]).astype(int), np.rint(j[gap]).astype(int)]
    return result


# --- contour lines ---
def nice_step(extent, n=8) -> float:
    if not extent > 0:
        return 1.0
    raw = extent / n
    power = 10.0 ** np.floor(np.log10(raw))
    return float(next(f for f in (1, 2, 5, 10) if f * power >= raw * (1 - 1e-9)) * power)


def check_contours(text: str):
    """
    'off', 'auto', 'every 10' or the levels '-100, -50, -20'. Returns None, 'auto', a step as a float
    or a list. Raises ValueError.
    """
    text = str(text).strip().lower()
    if text in ('', 'off'):
        return None
    if text == 'auto':
        return 'auto'
    try:
        if text.startswith('every'):
            step = float(text[5:])
            if not (np.isfinite(step) and step > 0):
                raise ValueError
            return step
        levels = sorted({float(v) for v in text.replace(';', ',').split(',') if v.strip()})
        if not levels or not np.isfinite(levels).all():
            raise ValueError
        return levels
    except ValueError:
        raise ValueError(f'Contour lines "{text}": off, auto, every 10 or a list like -100, -50, -20') from None


def contour_levels(text, low, high) -> list:
    """The levels between two values, at most 100."""
    wanted = check_contours(text)
    if wanted is None or not (np.isfinite(low) and np.isfinite(high)) or high <= low:
        return []
    if isinstance(wanted, list):
        return [v for v in wanted if low <= v <= high]
    step = nice_step(high - low) if wanted == 'auto' else wanted
    while (high - low) / step > 100:
        step *= 10
    return (np.arange(np.ceil(low / step), np.floor(high / step) + 1) * step).tolist()


def contours(x, y, z, levels, max_labels=40):
    """Contour lines: x, y, connect of all lines and labels (x, y, level) on the longest ones."""
    empty = np.empty(0)
    if not levels:
        return empty, empty, empty.astype(bool), []
    generator = contourpy.contour_generator(x, y, np.ma.masked_invalid(z))
    lines, points = [], 0
    for level in levels:
        for line in generator.lines(level):
            if len(line) > 3 and points < MAX_POINTS:
                points += len(line)
                lines.append((level, line))
    if not lines:
        return empty, empty, empty.astype(bool), []
    joined = np.concatenate([line for _level, line in lines])
    connect = np.ones(len(joined), dtype=bool)
    connect[np.cumsum([len(line) for _level, line in lines]) - 1] = False
    labels = []
    least = 0.08 * (x[-1] - x[0])
    for level, line in sorted(lines, key=lambda entry: -len(entry[1])):
        if len(labels) >= max_labels:
            break
        # the point of the line farthest away from the other labels
        candidates = line[::max(1, len(line) // 20)]
        if labels:
            others = np.array([label[:2] for label in labels])
            distance = np.hypot(*(candidates[:, None, :] - others[None]).transpose(2, 0, 1)).min(axis=1)
            best = int(np.argmax(distance))
            if distance[best] < least:
                continue
        else:
            best = len(candidates) // 2
        labels.append((float(candidates[best][0]), float(candidates[best][1]), level))
    return joined[:, 0], joined[:, 1], connect, labels


# --- colors ---
def lookup_table(name) -> np.ndarray:
    if name in OWN_COLORMAPS:
        colormap = pyqtgraph.ColorMap(*OWN_COLORMAPS[name])
    else:
        colormap = pyqtgraph.colormap.get(name)
    return colormap.getLookupTable(0.0, 1.0, 512, alpha=False).astype(np.uint8)


def color_position(name, values, low, high):
    """Position of values in the colormap (0 to 1). The coast is always in the middle of topography."""
    if name == 'topography' and low < 0 < high:
        return np.where(values < 0, 0.5 - 0.5 * values / low, 0.5001 + 0.4999 * values / high)
    if name == 'topography':
        return 0.5 * (values - low) / (high - low) if high <= 0 else 0.5001 + 0.4999 * (values - low) / (high - low)
    return (values - low) / (high - low)


def colorize(z, name, low, high) -> np.ndarray:
    table = lookup_table(name)
    missing = np.isnan(z)
    position = np.clip(color_position(name, np.where(missing, low, z), low, high), 0, 1)
    image = np.empty((*z.shape, 4), dtype=np.uint8)
    image[..., :3] = table[(position * (len(table) - 1)).astype(int)]
    image[..., 3] = np.where(missing, 0, 255)
    return image


# --- rendering ---
class View(typing.NamedTuple):
    """A rectangle of the map with a number of points."""
    x0: float
    x1: float
    y0: float
    y1: float
    width: int
    height: int

    def centres(self):
        dx, dy = (self.x1 - self.x0) / self.width, (self.y1 - self.y0) / self.height
        return (self.x0 + dx * (np.arange(self.width) + 0.5), self.y0 + dy * (np.arange(self.height) + 0.5))


class Style(typing.NamedTuple):
    colormap: str = 'bathymetry'
    level_auto: bool = True
    level_min: float = -100.0
    level_max: float = 0.0
    valid_min: typing.Optional[float] = None
    valid_max: typing.Optional[float] = None
    contours: str = 'off'


class Rendered(typing.NamedTuple):
    view: View
    image: np.ndarray                       # colors (rows from south to north, columns, 4)
    values: typing.Optional[np.ndarray]     # None for pictures
    levels: typing.Optional[tuple]          # of the colors
    lines: tuple                            # x, y, connect, labels of the contour lines
    region: Region                          # of the whole file


TILE = 8        # screen points


def sample_view(source: RasterSource, projection: Projection, view: View) -> np.ndarray:
    """
    The values of a file at all points of a view. The position in the file is computed for every 8th
    point and interpolated between them. Where this is wrong at the centre of a tile (dateline, poles,
    border of the map), all points of the tile are computed.
    """
    def position(i, j):
        x = view.x0 + (j + 0.5) * (view.x1 - view.x0) / view.width
        y = view.y0 + (i + 0.5) * (view.y1 - view.y0) / view.height
        lon, lat = projection.inverse(x.ravel(), y.ravel())
        column, row = source.position(lon, lat)
        return column.reshape(x.shape), row.reshape(x.shape)

    ni, nj = -(-view.height // TILE), -(-view.width // TILE)
    nodes = position(*np.meshgrid(np.arange(ni + 1.) * TILE, np.arange(nj + 1.) * TILE, indexing='ij'))
    centres = position(*np.meshgrid((np.arange(ni) + .5) * TILE, (np.arange(nj) + .5) * TILE, indexing='ij'))
    good = np.ones((ni, nj), dtype=bool)
    f = np.arange(TILE) / TILE
    weights = [np.outer(a, b) for a in (1 - f, f) for b in (1 - f, f)]
    result = []
    for node, centre in zip(nodes, centres):
        corners = [node[:-1, :-1], node[:-1, 1:], node[1:, :-1], node[1:, 1:]]
        with np.errstate(invalid='ignore'):
            size = np.max(corners, axis=0) - np.min(corners, axis=0)        # of the tile in the file
            good &= np.abs(np.mean(corners, axis=0) - centre) < np.maximum(0.05, 0.03 * size / TILE)
        full = sum(corner[:, None, :, None] * weight[None, :, None, :] for corner, weight in zip(corners, weights))
        result.append(full.reshape(ni * TILE, nj * TILE)[:view.height, :view.width])
    outside = np.isnan(centres[0]) & np.all([np.isnan(c) for c in corners], axis=0)
    exact = np.repeat(np.repeat(~good & ~outside, TILE, axis=0), TILE, axis=1)[:view.height, :view.width]
    if exact.any():
        i, j = np.nonzero(exact)
        for full, values in zip(result, position(i.astype(float), j.astype(float))):
            full[exact] = values
    return source.sample(*result)


def render(sampled: np.ndarray, view: View, style: Style, region: Region) -> Rendered:
    nothing = (np.empty(0), np.empty(0), np.empty(0, dtype=bool), [])
    if sampled.ndim == 3:
        return Rendered(view, sampled, None, None, nothing, region)
    shown = sampled
    if style.valid_min is not None or style.valid_max is not None:
        low = -np.inf if style.valid_min is None else style.valid_min
        high = np.inf if style.valid_max is None else style.valid_max
        with np.errstate(invalid='ignore'):
            shown = np.where((sampled >= low) & (sampled <= high), sampled, np.nan)
    finite = shown[np.isfinite(shown)]
    if len(finite) == 0:
        return Rendered(view, np.zeros((*shown.shape, 4), dtype=np.uint8), shown, None, nothing, region)
    if style.level_auto:
        low, high = (float(v) for v in np.percentile(finite[::max(1, len(finite) // 100000)], (1, 99)))
    else:
        low, high = sorted((style.level_min, style.level_max))
    if high <= low:
        low, high = low - 0.5, high + 0.5
    # The lines are computed from all values, a line at the limit of the valid ones is complete
    x, y = view.centres()
    levels = contour_levels(style.contours, float(finite.min()), float(finite.max()))
    lines = contours(x[::2], y[::2], sampled[::2, ::2], levels)
    return Rendered(view, colorize(shown, style.colormap, low, high), shown, (low, high), lines, region)


class Request(typing.NamedTuple):
    source: tuple           # arguments of RasterSource
    projection: Projection
    view: View
    style: Style


class RasterLoader:
    """
    Renders the layers in one thread, so that large files do not stop the gui. Only the latest request
    of each layer counts. done(key, request, result) is called in the thread, result is Rendered or an
    exception.
    """
    MAX_OPEN = 8

    def __init__(self, done):
        self.done = done
        self._requests = collections.OrderedDict()
        self._condition = threading.Condition()
        self._thread = None
        self._stopped = False

    def request(self, key, request: Request):
        with self._condition:
            self._requests.pop(key, None)
            self._requests[key] = request
            if self._thread is None or self._stopped:
                self._stopped = False
                self._thread = threading.Thread(target=self._run, name='map raster', daemon=True)
                self._thread.start()
            self._condition.notify()

    def cancel(self, key):
        with self._condition:
            self._requests.pop(key, None)

    def stop(self):
        with self._condition:
            self._stopped = True
            self._requests.clear()
            self._condition.notify()

    def _run(self):
        me = threading.current_thread()
        sources, samples = collections.OrderedDict(), {}
        try:
            while True:
                with self._condition:
                    while not self._requests and not self._stopped and self._thread is me:
                        self._condition.wait()
                    if self._stopped or self._thread is not me:
                        return
                    key, request = self._requests.popitem(last=False)
                try:
                    result = self._render(key, request, sources, samples)
                except RasterError as e:
                    result = e
                except Exception as e:
                    logger.warning(f'{request.source[0]}: {e}', exc_info=True)
                    result = RasterError(f'{os.path.basename(str(request.source[0]))}: {e}')
                self.done(key, request, result)
        finally:
            for source, _time in sources.values():
                source.close()

    def _render(self, key, request, sources, samples):
        filename = request.source[0]
        changed = os.path.getmtime(filename) if os.path.isfile(filename) else None
        source, opened = sources.pop(request.source, (None, None))
        if source is not None and opened != changed:
            source.close()
            source = None
        if source is None:
            source = RasterSource(*request.source)
        sources[request.source] = source, changed
        while len(sources) > self.MAX_OPEN:
            sources.popitem(last=False)[1][0].close()
        # Other colors or contour lines: the file is not read again
        what = (request.source, changed, id(request.projection), request.view)
        if key not in samples or samples[key][0] != what:
            samples[key] = what, sample_view(source, request.projection, request.view), request.projection
            for old in list(samples)[:-self.MAX_OPEN]:
                del samples[old]
        return render(samples[key][1], request.view, request.style, source.region)
