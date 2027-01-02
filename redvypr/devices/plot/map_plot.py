"""
Map with shorelines, graticule, raster layers and the tracks of positions, live from datastreams.

The projections and shorelines are in map_geography, the raster layers in map_raster, the list of the layers in map_layers.
"""
import collections
import logging
import os
import time
import typing

import numpy as np
import pydantic
import pyqtgraph
from pydantic_extra_types import Color as pydColor
from PyQt6 import QtCore, QtGui, QtWidgets

from redvypr import geodesy
from redvypr.device import device_start_standard
from redvypr.devices.plot import map_geography as geography
from redvypr.devices.plot import map_raster as raster
from redvypr.devices.plot import map_vector_files as vector_files
from redvypr.devices.plot import map_download_dialog, map_events, map_layers, map_libraries, map_stations
from redvypr.devices.plot import map_tools as tools
from redvypr.devices.plot.map_csv import ConfigMapCsv, CsvDialog, CsvLayer
from redvypr.devices.plot.map_path import PathItems, qcolor
from redvypr.devices.plot.map_vector import ConfigMapVector, VectorDialog, VectorLayer
from redvypr.devices.plot.subscriptions import PlotSubscriptions
from redvypr.live_values import find_positions, position_entry
from redvypr.project import PROJECT_FILE
from redvypr.redvypr_address import RedvyprAddress
from redvypr.redvypr_datadict import RedvyprDatadict, check_for_command
from redvypr.widgets.standard_device_widgets import RedvyprdevicewidgetStartonly

redvypr_devicemodule = True
display_name = 'Map'  # shown in "Add Device"

logger = logging.getLogger('redvypr.device.map_plot')
logger.setLevel(logging.INFO)

TRACK_COLORS = ('red', 'blue', 'darkorange', 'purple', 'green', 'black')
SCALES = (('km', 'Kilometres'), ('nm', 'Nautical miles'), ('both', 'Both'), ('off', 'Off'))
#: Order of what is drawn. The rasters at the bottom of the list of the layers begin at Z_RASTER, all others at Z_TRACK
Z_OCEAN, Z_LAND, Z_RASTER, Z_SHORELINE, Z_GRATICULE, Z_TRACK, Z_POSITION = 0, 10, 20, 40, 50, 60, 70


class ConfigMapTrack(pydantic.BaseModel):
    kind: typing.Literal['track'] = pydantic.Field(default='track')
    visible: bool = pydantic.Field(default=True, description='Show the layer')
    name: str = pydantic.Field(default='Track', description='Name of the track, shown next to the position')
    lat_addr: RedvyprAddress = pydantic.Field(default=RedvyprAddress('lat'), description='Latitude [degrees, north is positive]')
    lon_addr: RedvyprAddress = pydantic.Field(default=RedvyprAddress('lon'), description='Longitude [degrees, east is positive], in the same packet as the latitude')
    heading_addr: RedvyprAddress = pydantic.Field(default=RedvyprAddress(''), description='Optional heading or course [degrees from north, clockwise], in the same packet as the latitude')
    color: pydColor = pydantic.Field(default=pydColor('red'), description='Color of the track')
    linewidth: float = pydantic.Field(default=2.0, ge=0, description='Width of the line, 0: no line')
    pointsize: float = pydantic.Field(default=0.0, ge=0, description='Size of a point at each position, 0: no points')
    markersize: float = pydantic.Field(default=14.0, ge=0, description='Size of the marker at the latest position, 0: no marker')
    show_name: bool = pydantic.Field(default=True, description='Show the name at the latest position')
    buffersize: int = pydantic.Field(default=20000, ge=1, description='Number of positions shown')
    value_addr: RedvyprAddress = pydantic.Field(default=RedvyprAddress(''), description='Optional measured value which colors the track, can be from another device than the position')
    max_dt: float = pydantic.Field(default=10.0, ge=0, description='Largest time between a position and the value of another packet [s]')
    colormap: str = pydantic.Field(default='viridis', description='Colors of the value, a name of a pyqtgraph color map, bathymetry or topography')
    level_auto: bool = pydantic.Field(default=True, description='Fit the colors to the values of the track')
    level_min: float = pydantic.Field(default=0.0, description='Value of the first color, if not automatic')
    level_max: float = pydantic.Field(default=1.0, description='Value of the last color, if not automatic')


class ConfigMapRaster(pydantic.BaseModel):
    kind: typing.Literal['raster'] = pydantic.Field(default='raster')
    name: str = pydantic.Field(default='Layer', description='Name of the layer')
    filename: str = pydantic.Field(default='', json_schema_extra={PROJECT_FILE: 'maps'},
                                   description='GeoTIFF, netCDF grid (GEBCO, EMODnet) or another format of GDAL')
    variable: str = pydantic.Field(default='', description='Variable of a netCDF file with several ones, empty: elevation, depth or the first one')
    band: int = pydantic.Field(default=1, ge=1, description='Band of the file')
    crs: str = pydantic.Field(default='', description='Coordinate system (EPSG code or PROJ text), only for files which do not contain it')
    visible: bool = pydantic.Field(default=True, description='Show the layer')
    show_image: bool = pydantic.Field(default=True, description='Show the values as colors, False: contour lines only')
    opacity: float = pydantic.Field(default=1.0, ge=0, le=1, description='1: opaque, 0: invisible')
    colormap: str = pydantic.Field(default='bathymetry', description='bathymetry, topography (coast at 0) or a name of a pyqtgraph color map')
    level_auto: bool = pydantic.Field(default=True, description='Fit the colors to the values seen on the map')
    level_min: float = pydantic.Field(default=-100.0, description='Value of the first color, if not automatic')
    level_max: float = pydantic.Field(default=0.0, description='Value of the last color, if not automatic')
    valid_min: typing.Optional[float] = pydantic.Field(default=None, description='Smaller values are transparent')
    valid_max: typing.Optional[float] = pydantic.Field(default=None, description='Larger values are transparent, 0: only the water')
    contours: str = pydantic.Field(default='off', description='Contour lines: off, auto, every 10 or a list like -100, -50, -20')
    contour_color: pydColor = pydantic.Field(default=pydColor('#304560'), description='Color of the contour lines')
    contour_width: float = pydantic.Field(default=1.0, gt=0, description='Width of the contour lines')
    contour_labels: bool = pydantic.Field(default=True, description='Values at the contour lines')
    attribution: str = pydantic.Field(default='', description='Source of the data, shown on the map')


class ConfigMapStationLibrary(pydantic.BaseModel):
    path: str = pydantic.Field(default='', description='Library file or folder, empty: stations which are in no library')
    visible: bool = pydantic.Field(default=True, description='Show the stations of this library')
    color: pydColor = pydantic.Field(default=pydColor('#1a7f37'), description='Color of the stations')


class ConfigMapPlot(pydantic.BaseModel):
    type: typing.Literal['Map'] = pydantic.Field(default='Map')
    dt_update: float = pydantic.Field(default=0.5, description='Update time of the map [s]')
    projection: typing.Literal['auto', 'mercator', 'utm', 'laea', 'lcc', 'north_polar', 'south_polar', 'equirectangular', 'robinson', 'mollweide', 'equal_earth', 'custom'] = pydantic.Field(default='auto', description='auto: Robinson for the world, Lambert azimuthal equal area centred at the region for smaller regions')
    projection_custom: str = pydantic.Field(default='EPSG:3035', description='EPSG code or PROJ text for the projection custom')
    lon_min: float = pydantic.Field(default=-180, description='West border of the region')
    lon_max: float = pydantic.Field(default=180, description='East border of the region, a region from 170 to -170 crosses the dateline')
    lat_min: float = pydantic.Field(default=-90, ge=-90, le=90, description='South border of the region')
    lat_max: float = pydantic.Field(default=90, ge=-90, le=90, description='North border of the region')
    shoreline: typing.Literal['auto', 'c', 'l', 'i', 'h', 'f', 'off'] = pydantic.Field(default='auto', description='Resolution of the shoreline (crude, low, intermediate, high, full), auto: depends on the zoom')
    shoreline_folder: str = pydantic.Field(default='', json_schema_extra={PROJECT_FILE: 'maps'},
                                           description='Folder with further GSHHG files (gshhs_i.b, gshhs_h.b, gshhs_f.b)')
    show_graticule: bool = pydantic.Field(default=True, description='Show meridians and parallels')
    color_ocean: pydColor = pydantic.Field(default=pydColor('#cfe3f1'), description='Color of the water')
    color_land: pydColor = pydantic.Field(default=pydColor('#d9d2b8'), description='Color of the land')
    color_shoreline: pydColor = pydantic.Field(default=pydColor('#555555'), description='Color of the shoreline')
    color_graticule: pydColor = pydantic.Field(default=pydColor('#8090a8'), description='Color of the graticule')
    scale: typing.Literal['km', 'nm', 'both', 'off'] = pydantic.Field(default='km', description='Scale bar in kilometres, nautical miles or both')
    follow: str = pydantic.Field(default='', description='Name of the track whose latest position is kept in the view')
    show_colorbar: bool = pydantic.Field(default=True, description='Show the colors of the uppermost raster layer and of the tracks')
    position_format: typing.Literal['decimal', 'minutes', 'seconds'] = pydantic.Field(default='minutes', description='Positions of the cursor as decimal degrees, degrees and minutes or degrees, minutes and seconds')
    measure_speed: float = pydantic.Field(default=10.0, ge=0, description='Speed for the time of travel along a measured distance [knots], 0: do not show it')
    show_stations: bool = pydantic.Field(default=True, description='Show the stations of the metadata')
    show_station_names: bool = pydantic.Field(default=True, description='Show the names of the stations, as far as there is space')
    show_station_state: bool = pydantic.Field(default=True, description='Show which stations have running or finished events')
    show_events: bool = pydantic.Field(default=True, description='Show the events which are not at a station of the map')
    show_measurements: bool = pydantic.Field(default=True, description='Mark the part of a track during a measurement')
    show_event_buttons: bool = pydantic.Field(default=True, description='Show the buttons Event now and Start measurement')
    show_event_names: bool = pydantic.Field(default=True, description='Show the names of these events, as far as there is space')
    station_size: float = pydantic.Field(default=10.0, gt=0, description='Size of the symbols of the stations and events')
    station_library: str = pydantic.Field(default='', description='Active station library: new stations are saved there')
    event_library: str = pydantic.Field(default='', description='Library into which new events are saved, the choice of a device event counts first')
    station_libraries: typing.List[ConfigMapStationLibrary] = pydantic.Field(default_factory=list, description='Appearance of the stations of each library')
    download_folder: str = pydantic.Field(default='', description='Downloaded maps are saved there if there is no project')
    show_layers: bool = pydantic.Field(default=False, description='Show the list of the layers beside the map')
    layers: typing.List[typing.Union[ConfigMapTrack, ConfigMapRaster, ConfigMapCsv, ConfigMapVector]] = pydantic.Field(
        default_factory=list, description='Tracks, raster layers, CSV files and files with lines and points, the last one is on top')

    @pydantic.model_validator(mode='before')
    @classmethod
    def _separate_lists(cls, data):
        """Before 0.9.26 there were two lists, the tracks were above all rasters."""
        if not isinstance(data, dict) or not ('rasters' in data or 'tracks' in data):
            return data
        data = dict(data)
        old = [{'kind': kind, **entry} if isinstance(entry, dict) else entry
               for key, kind in (('rasters', 'raster'), ('tracks', 'track')) for entry in data.pop(key, None) or []]
        return {**data, 'layers': old + list(data.get('layers') or [])}

    @property
    def tracks(self) -> typing.Tuple[ConfigMapTrack, ...]:
        """The tracks among the layers."""
        return tuple(layer for layer in self.layers if layer.kind == 'track')

    @property
    def rasters(self) -> typing.Tuple[ConfigMapRaster, ...]:
        """The raster layers among the layers."""
        return tuple(layer for layer in self.layers if layer.kind == 'raster')

    def add_layer(self, layer):
        """A raster goes above the lowest rasters and below everything else, other layers on top."""
        i = len(self.layers) if layer.kind != 'raster' else self.background_count()
        self.layers.insert(i, layer)

    def background_count(self) -> int:
        """The number of rasters at the bottom. Shoreline and graticule are drawn above them, below all other layers."""
        return next((i for i, layer in enumerate(self.layers) if layer.kind != 'raster'), len(self.layers))


class DeviceBaseConfig(pydantic.BaseModel):
    publishes: bool = False
    subscribes: bool = True
    description: str = 'Map with live tracks of positions, shorelines, GeoTIFF and bathymetry'
    gui_icon: str = 'ph.map-trifold'


class DeviceCustomConfig(ConfigMapPlot):
    show_layers: bool = pydantic.Field(default=True, description='Show the list of the layers beside the map')


# Use the standard start function as the start function
start = device_start_standard


class MapAxis(pyqtgraph.AxisItem):
    """Border of the map with the longitudes or latitudes of the graticule."""

    def __init__(self, orientation):
        super().__init__(orientation)
        self.setTicks([[]])
        self.setStyle(tickLength=-5)

    def set_marks(self, marks):
        self.setTicks([marks])


def packet_times(data, n) -> list:
    """
    The times of n values of a packet. It is the time redvypr has received the packet: the clocks of
    several devices can be different. A list of times in the packet gives the distances between them.
    """
    received = float(data['_redvypr']['t'])
    times = data.get('t')
    if n > 1 and isinstance(times, (list, tuple, np.ndarray)) and len(times) == n:
        try:
            times = np.asarray(times, dtype=float)
            if np.isfinite(times).all():
                return (received + times - times[-1]).tolist()
        except (ValueError, TypeError):
            pass
    return [received] * n


class Track(PathItems):
    """The positions of one track, their measured values and the items which show them."""
    TIME, VALUE, DISTANCE = 0, 1, 2     # entries of a sample

    def __init__(self, config: ConfigMapTrack):
        super().__init__()
        self.config = config
        self.positions = collections.deque(maxlen=config.buffersize)    # (lon, lat)
        # For each position: time, value and the time between both [s]
        self.samples = collections.deque(maxlen=config.buffersize)
        self._open = collections.deque(maxlen=config.buffersize)        # samples a value can still arrive for
        self._values = collections.deque(maxlen=100000)                 # (time, value) not yet used
        self.last_value = None
        self.unit = ''
        self.heading = None
        self.rejected = 0
        self.changed = True
        self.key = None
        self.value_key = None
        self.marker = pyqtgraph.ScatterPlotItem()
        self.label = pyqtgraph.TextItem(anchor=(0, 1))
        self.set_order(Z_TRACK, 0)
        self.apply_config()

    def set_order(self, z, number):
        """The latest position is always above all layers."""
        self.set_path_order(z)
        self.marker.setZValue(Z_POSITION + number * 0.01)
        self.label.setZValue(Z_POSITION + 1 + number * 0.01)

    @property
    def items(self):
        return self.line, self.colored, self.points, self.marker, self.label

    @property
    def value_name(self) -> str:
        return f'{self.config.value_addr.datakey}' + (f' [{self.unit}]' if self.unit else '')

    @staticmethod
    def key_of(config) -> tuple:
        return str(config.lat_addr), str(config.lon_addr)

    def apply_config(self):
        config = self.config
        key = self.key_of(config)
        if self.key not in (None, key):        # other datastreams: another track
            self.clear()
        self.key = key
        value_key = str(config.value_addr) if config.value_addr.datakey else ''
        if self.value_key not in (None, value_key):
            self.clear_values()
        self.value_key = value_key
        if self.positions.maxlen != config.buffersize:
            self.positions = collections.deque(self.positions, maxlen=config.buffersize)
            self.samples = collections.deque(self.samples, maxlen=config.buffersize)
            self._open = collections.deque(self._open, maxlen=config.buffersize)
        self.set_path_color()
        self.changed = True

    def clear(self):
        self.positions.clear()
        self.samples.clear()
        self._open.clear()
        self._values.clear()
        self.last_value = None
        self.heading = None
        self.changed = True

    def clear_values(self):
        """The positions stay, they get the values that arrive from now on."""
        for sample in self.samples:
            sample[self.VALUE], sample[self.DISTANCE] = np.nan, np.inf
        self._open.clear()
        self._values.clear()
        self.last_value, self.unit = None, ''
        self.changed = True

    # --- data ---
    def _read_value(self, data, rdata):
        """The values of a packet as a list of numbers, None if it has none."""
        address = self.config.value_addr
        if not address.datakey or not address.matches_packetfilter(data):
            return None
        try:
            value = rdata[address]
        except (KeyError, IndexError, TypeError):
            return None
        if value is None:
            return None
        try:
            return np.atleast_1d(np.asarray(value, dtype=float)).ravel().tolist()
        except (ValueError, TypeError):
            raise ValueError(f'the value {address.datakey} is not a number') from None

    def add_data(self, data) -> bool:
        """
        Adds the positions and values of a packet, False if it has no position. Raises ValueError if they
        cannot be used.
        """
        config = self.config
        has_position = (config.lat_addr.datakey and config.lon_addr.datakey
                        and config.lat_addr.matches_packetfilter(data) and config.lon_addr.matches_packetfilter(data))
        if not has_position and not (config.value_addr.datakey and config.value_addr.matches_packetfilter(data)):
            return False
        rdata = RedvyprDatadict(data)
        values, error = None, None
        try:
            values = self._read_value(data, rdata)
        except ValueError as e:         # the position can be used nevertheless
            error = e
        added, used = self._add_positions(data, rdata, values) if has_position else (False, False)
        if values and not used:
            entries = [entry for entry in zip(packet_times(data, len(values)), values) if np.isfinite(entry[1])]
            self._values.extend(entries)
            self.changed = self.changed or bool(entries)
        if values:
            finite = [v for v in values if np.isfinite(v)]
            self.last_value = finite[-1] if finite else self.last_value
        if error is not None:
            raise error
        return added

    def _add_positions(self, data, rdata, packet_values) -> tuple:
        """Returns if there are positions and if they have used the values of the same packet."""
        config = self.config
        try:
            lat, lon = rdata[config.lat_addr], rdata[config.lon_addr]
        except (KeyError, IndexError, TypeError):
            return False, False
        if lat is None or lon is None:
            return False, False
        try:
            lat, lon = (np.atleast_1d(np.asarray(v, dtype=float)).ravel() for v in (lat, lon))
        except (ValueError, TypeError):
            raise ValueError('latitude or longitude are no numbers') from None
        if len(lat) != len(lon):
            raise ValueError(f'{len(lat)} latitudes, but {len(lon)} longitudes')
        # nan: the receiver has no position, a gap in the track
        with np.errstate(invalid='ignore'):
            wrong = (np.abs(lat) > 90) | (np.abs(lon) > 360) | np.isinf(lat) | np.isinf(lon)
        used = packet_values is not None and len(packet_values) == len(lat)
        values = packet_values if used else [np.nan] * len(lat)
        for x, y, bad, t, value in zip(lon.tolist(), lat.tolist(), wrong, packet_times(data, len(lat)), values):
            if bad:
                continue
            if x != x or y != y:
                x = y = np.nan
                if self.positions and self.positions[-1][0] != self.positions[-1][0]:
                    continue
            self.positions.append((x, y))
            sample = [t, value, 0.0 if value == value else np.inf]
            self.samples.append(sample)
            if config.value_addr.datakey and value != value:
                self._open.append(sample)
        self.heading = None
        if config.heading_addr.datakey and config.heading_addr.matches_packetfilter(data):
            try:
                heading = float(np.atleast_1d(rdata[config.heading_addr])[-1])
                self.heading = heading if np.isfinite(heading) else None
            except (KeyError, IndexError, TypeError, ValueError):
                pass
        self.changed = True
        if wrong.any():
            raise ValueError(f'lat {lat[wrong][0]}, lon {lon[wrong][0]} is not a position in degrees')
        return True, used

    def match_values(self):
        """
        Gives each position the value nearest in time, if it is not farther away than max_dt. A position
        is finished when later values cannot be nearer, so that it keeps its value when the values
        (which can be much more than the positions) are forgotten.
        """
        if not self._values or not self._open:
            return
        max_dt = self.config.max_dt
        times, values = np.array(self._values, dtype=float).T
        order = np.argsort(times, kind='stable')
        times, values = times[order], values[order]
        wanted = np.array([sample[self.TIME] for sample in self._open])
        after = np.clip(np.searchsorted(times, wanted), 0, len(times) - 1)
        before = np.maximum(after - 1, 0)
        nearest = np.where(np.abs(times[before] - wanted) <= np.abs(times[after] - wanted), before, after)
        distance = np.abs(times[nearest] - wanted)
        latest = times[-1]
        still_open = []
        for sample, i, dt in zip(self._open, nearest.tolist(), distance.tolist()):
            if dt <= max_dt and dt < sample[self.DISTANCE]:
                sample[self.VALUE], sample[self.DISTANCE] = float(values[i]), dt
            if latest - sample[self.TIME] < min(max_dt, sample[self.DISTANCE]):
                still_open.append(sample)
        self._open = collections.deque(still_open, maxlen=self._open.maxlen)
        # Needed for the positions to come: the last max_dt seconds
        while len(self._values) > 1 and self._values[0][0] < latest - max_dt:
            self._values.popleft()

    @property
    def values(self) -> np.ndarray:
        """The value of each position, nan: none."""
        return np.array([sample[self.VALUE] for sample in self.samples], dtype=float)

    @property
    def last_position(self):
        """The latest valid position (lon, lat)."""
        for lon, lat in reversed(self.positions):
            if lon == lon:
                return lon, lat
        return None

    def _colors(self) -> np.ndarray:
        return self.value_colors(self.values)

    def redraw(self, projection):
        self.changed = False
        config = self.config
        if not config.visible:          # it goes on collecting positions
            self.levels = None
            for item in self.items:
                item.setVisible(False)
            return
        values = None
        if config.value_addr.datakey:
            self.match_values()
            values = self.values
        lon, lat = np.asarray(self.positions, dtype=float).reshape(-1, 2).T
        self.draw_path(projection, lon, lat, values)
        position = self.last_position
        px, py = projection.forward(*position) if position is not None else (np.array([np.nan]),) * 2
        there = bool(np.isfinite(px[0]))
        self.marker.setVisible(there and config.markersize > 0)
        text = config.name if config.show_name else ''
        if config.value_addr.datakey and self.last_value is not None:
            text = f'{text}: {self.last_value:.4g} {self.unit}'.strip(' :') if text else ''
        self.label.setText(text, color=qcolor(config.color))
        self.label.setVisible(there and bool(text))
        if there:
            angle = None if self.heading is None else geography.screen_angle(projection, *position, self.heading)
            self.marker.setData([px[0]], [py[0]], size=config.markersize * (1 if angle is None else 1.6),
                                symbol='o' if angle is None else arrow_symbol(angle),
                                brush=pyqtgraph.mkBrush(qcolor(config.color)), pen=pyqtgraph.mkPen('w', width=1.5))
            self.label.setPos(px[0], py[0])


def arrow_symbol(angle) -> QtGui.QPainterPath:
    """Arrow in a direction, degrees clockwise from up."""
    path = QtGui.QPainterPath()
    path.addPolygon(QtGui.QPolygonF([QtCore.QPointF(*p) for p in ((0, -.5), (.32, .45), (0, .25), (-.32, .45))]))
    path.closeSubpath()
    return QtGui.QTransform().rotate(angle).map(path)


class TrackDialog(QtWidgets.QDialog):
    """Datastreams and appearance of a track."""

    def __init__(self, config: ConfigMapTrack, redvypr=None, device=None, parent=None, title='Track'):
        super().__init__(parent)
        self.setWindowTitle(title)
        self.config, self.redvypr, self.device = config, redvypr, device
        layout = QtWidgets.QFormLayout(self)
        self.found = QtWidgets.QComboBox()
        self.found.addItem('Choose ...', None)
        for name, lat, lon in find_positions(redvypr.get_datastreams() if redvypr is not None else []):
            self.found.addItem(f'{name}: {RedvyprAddress(lat).datakey}, {RedvyprAddress(lon).datakey}', (name, lat, lon))
        self.found.activated.connect(self._found_chosen)
        layout.addRow('Positions received' if self.found.count() > 1 else 'No positions received yet', self.found)
        self.found.setEnabled(self.found.count() > 1)
        self.name = QtWidgets.QLineEdit(config.name)
        layout.addRow('Name', self.name)
        self.addresses = {}
        for key, label in (('lat_addr', 'Latitude'), ('lon_addr', 'Longitude'), ('heading_addr', 'Heading (optional)'),
                           ('value_addr', 'Color by value (optional)')):
            edit = QtWidgets.QLineEdit(str(getattr(config, key)) if getattr(config, key).datakey else '')
            edit.setMinimumWidth(350)
            button = QtWidgets.QPushButton('...')
            button.clicked.connect(lambda _c=False, e=edit, t=label: self._choose(e, t))
            row = QtWidgets.QHBoxLayout()
            row.addWidget(edit, 1)
            row.addWidget(button)
            layout.addRow(label, row)
            self.addresses[key] = edit
        self.addresses['value_addr'].setToolTip('A measured value, also of another device than the position')
        self.colormap = QtWidgets.QComboBox()
        self.colormap.addItems(raster.COLORMAPS + [c for c in [config.colormap] if c not in raster.COLORMAPS])
        self.colormap.setCurrentText(config.colormap)
        self.level_auto = QtWidgets.QCheckBox('fit to the values', checked=config.level_auto)
        self.levels = [QtWidgets.QDoubleSpinBox(minimum=-1e9, maximum=1e9, decimals=3, value=v)
                       for v in (config.level_min, config.level_max)]
        self.max_dt = QtWidgets.QDoubleSpinBox(minimum=0, maximum=1e6, decimals=1, value=config.max_dt, suffix=' s')
        self.max_dt.setToolTip('A position gets the value nearest in time, but not one farther away than this')
        row = QtWidgets.QHBoxLayout()
        row.addWidget(self.level_auto)
        for spin in self.levels:
            row.addWidget(spin)
        layout.addRow('Color map', self.colormap)
        layout.addRow('Color range', row)
        layout.addRow('Largest time to the value', self.max_dt)
        self.addresses['value_addr'].textChanged.connect(self._enable_values)
        self.level_auto.toggled.connect(self._enable_values)
        self._enable_values()
        self.color = pyqtgraph.ColorButton(color=qcolor(config.color))
        layout.addRow('Color', self.color)
        self.numbers = {}
        for key, label in (('linewidth', 'Width of the line'), ('pointsize', 'Size of the points'),
                           ('markersize', 'Size of the marker')):
            spin = QtWidgets.QDoubleSpinBox(maximum=100, decimals=1, value=getattr(config, key))
            layout.addRow(label, spin)
            self.numbers[key] = spin
        self.buffersize = QtWidgets.QSpinBox(minimum=1, maximum=10_000_000, value=config.buffersize)
        layout.addRow('Number of positions', self.buffersize)
        self.show_name = QtWidgets.QCheckBox(checked=config.show_name)
        layout.addRow('Show the name', self.show_name)
        self.message = QtWidgets.QLabel()
        self.message.setStyleSheet('color: red')
        layout.addRow(self.message)
        buttons = QtWidgets.QDialogButtonBox(QtWidgets.QDialogButtonBox.StandardButton.Ok |
                                             QtWidgets.QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addRow(buttons)

    def _enable_values(self, *_args):
        colored = bool(self.addresses['value_addr'].text().strip())
        for widget in (self.colormap, self.level_auto, self.max_dt):
            widget.setEnabled(colored)
        for spin in self.levels:
            spin.setEnabled(colored and not self.level_auto.isChecked())

    def _found_chosen(self, _index):
        chosen = self.found.currentData()
        if chosen is not None:
            self.name.setText(chosen[0])
            self.addresses['lat_addr'].setText(chosen[1])
            self.addresses['lon_addr'].setText(chosen[2])

    def _choose(self, edit, title):
        from redvypr.widgets.redvypr_address_widget import RedvyprAddressWidget
        self.address_widget = RedvyprAddressWidget(redvypr=self.redvypr, device=self.device)
        self.address_widget.setWindowTitle(title)
        self.address_widget.setWindowModality(QtCore.Qt.WindowModality.ApplicationModal)
        self.address_widget.apply.connect(lambda d: edit.setText(str(d['datastream_address'])))
        self.address_widget.show()

    def accept(self):
        addresses = {}
        for key, edit in self.addresses.items():
            try:
                addresses[key] = RedvyprAddress(edit.text().strip())
            except Exception as e:
                self.message.setText(f'{edit.text()}: {e}')
                return
        if not (addresses['lat_addr'].datakey and addresses['lon_addr'].datakey):
            self.message.setText('Latitude and longitude are needed')
            return
        for key, address in addresses.items():
            setattr(self.config, key, address)
        self.config.name = self.name.text().strip() or 'Track'
        self.config.color = pydColor(self.color.color().name())
        for key, spin in self.numbers.items():
            setattr(self.config, key, spin.value())
        self.config.buffersize = self.buffersize.value()
        self.config.colormap, self.config.max_dt = self.colormap.currentText(), self.max_dt.value()
        self.config.level_auto = self.level_auto.isChecked()
        self.config.level_min, self.config.level_max = sorted(spin.value() for spin in self.levels)
        self.config.show_name = self.show_name.isChecked()
        super().accept()


class RasterLayer:
    """The items of a raster layer: picture, contour lines and their values."""

    def __init__(self, config: ConfigMapRaster, plotwidget):
        self.config = config
        self.plotwidget = plotwidget
        self.image = pyqtgraph.ImageItem(axisOrder='row-major')
        self.lines = QtWidgets.QGraphicsPathItem()
        self.labels = []
        self.rendered = None        # raster.Rendered
        self.requested = None       # the latest raster.Request
        self.shown = None           # the request of rendered
        self.error = ''
        for item in (self.image, self.lines):
            plotwidget.addItem(item, ignoreBounds=True)

    @property
    def source(self) -> tuple:
        config = self.config
        return config.filename, config.variable, config.band, config.crs

    @property
    def style(self) -> raster.Style:
        config = self.config
        return raster.Style(config.colormap, config.level_auto, config.level_min, config.level_max, config.valid_min,
                            config.valid_max, config.contours)

    @property
    def settled(self) -> bool:
        """The latest request has been shown."""
        return self.requested is self.shown

    def set_order(self, z):
        self.image.setZValue(z)
        self.lines.setZValue(z + 0.002)
        for label in self.labels:
            label.setZValue(z + 0.004)

    def needs(self, projection, view: raster.View) -> typing.Optional[raster.Request]:
        """The request for a view of the map, None if what has been requested is sufficient."""
        old = self.requested
        if old is not None and old.source == self.source and old.projection is projection:
            # The range requested before is larger than the view
            before = old.view
            scale = ((before.x1 - before.x0) / before.width) / ((view.x1 - view.x0) / view.width)
            if (before.x0 <= view.x0 and before.x1 >= view.x1 and before.y0 <= view.y0 and before.y1 >= view.y1
                    and 0.7 < scale < 1.3):
                if old.style == self.style:
                    return None
                return old._replace(style=self.style)
        dx, dy = (view.x1 - view.x0) * 0.15, (view.y1 - view.y0) * 0.15
        larger = raster.View(view.x0 - dx, view.x1 + dx, view.y0 - dy, view.y1 + dy,
                             int(view.width * 1.3), int(view.height * 1.3))
        return raster.Request(self.source, projection, larger, self.style)

    def show(self, rendered: raster.Rendered):
        self.rendered = rendered
        self.error = ''
        view = rendered.view
        self.image.setImage(rendered.image, autoLevels=False, levels=(0, 255))
        self.image.setRect(QtCore.QRectF(view.x0, view.y0, view.x1 - view.x0, view.y1 - view.y0))
        x, y, connect, _labels = rendered.lines
        self.lines.setPath(pyqtgraph.arrayToQPath(x, y, connect, finiteCheck=False) if len(x) else QtGui.QPainterPath())
        self.update_appearance()

    def clear(self):
        self.rendered = None
        self.update_appearance()

    def update_appearance(self):
        config = self.config
        there = config.visible and self.rendered is not None
        self.image.setVisible(there and config.show_image)
        self.image.setOpacity(config.opacity)
        self.lines.setVisible(there)
        color = qcolor(config.contour_color)
        self.lines.setPen(pyqtgraph.mkPen(color, width=config.contour_width))
        labels = self.rendered.lines[3] if there and config.contour_labels else []
        while len(self.labels) > len(labels):
            self.plotwidget.removeItem(self.labels.pop())
        while len(self.labels) < len(labels):
            label = pyqtgraph.TextItem(anchor=(0.5, 0.5), fill=(255, 255, 255, 150))
            font = label.textItem.font()
            font.setPointSizeF(max(6.0, font.pointSizeF() * 0.85))
            label.setFont(font)
            label.setZValue(self.image.zValue() + 0.004)
            self.labels.append(label)
            self.plotwidget.addItem(label, ignoreBounds=True)
        for label, (x, y, level) in zip(self.labels, labels):
            label.setText(f'{level:g}', color=color)
            label.setPos(x, y)

    def value_at(self, x, y) -> typing.Optional[float]:
        rendered = self.rendered
        if rendered is None or rendered.values is None or not self.config.visible:
            return None
        view = rendered.view
        j = int(np.floor((x - view.x0) / (view.x1 - view.x0) * view.width))
        i = int(np.floor((y - view.y0) / (view.y1 - view.y0) * view.height))
        if not (0 <= i < view.height and 0 <= j < view.width) or not np.isfinite(rendered.values[i, j]):
            return None
        return float(rendered.values[i, j])

    def remove(self):
        for item in (self.image, self.lines, *self.labels):
            self.plotwidget.removeItem(item)
        self.labels = []


class ColorBar(QtWidgets.QWidget):
    """The colors of a raster layer with their values."""

    def __init__(self):
        super().__init__()
        self.colormap, self.levels, self.title = None, None, ''
        self.setFixedWidth(70 + self.fontMetrics().height())
        self.setVisible(False)

    def set_colors(self, colormap, levels, title=''):
        self.colormap, self.levels, self.title = colormap, levels, title
        self.setToolTip(title)
        self.setVisible(True)
        self.update()

    def ticks(self) -> list:
        """(position from 0 to 1, text) of the values."""
        low, high = self.levels
        found = []
        for value in raster.contour_levels('auto', low, high):
            position = float(raster.color_position(self.colormap, np.array(value), low, high))
            if 0 <= position <= 1:
                found.append((position, f'{value:g}'))
        return found

    def paintEvent(self, _event):
        if self.levels is None:
            return
        painter = QtGui.QPainter(self)
        margin, width = self.fontMetrics().height(), 16
        area = QtCore.QRect(4, margin, width, max(1, self.height() - 2 * margin))
        table = np.ascontiguousarray(raster.lookup_table(self.colormap)[::-1][:, None, :])
        image = QtGui.QImage(table.tobytes(), 1, len(table), 3, QtGui.QImage.Format.Format_RGB888)
        painter.drawImage(area, image)
        painter.setPen(self.palette().color(QtGui.QPalette.ColorRole.WindowText))
        painter.drawRect(area)
        last = None
        for position, text in self.ticks():
            y = round(area.bottom() - position * area.height())
            if last is not None and abs(last - y) < margin:
                continue
            last = y
            painter.drawLine(area.right(), y, area.right() + 4, y)
            painter.drawText(area.right() + 7, y + self.fontMetrics().ascent() // 2, text)
        if self.title:
            painter.translate(self.width() - self.fontMetrics().descent() - 1, self.height() / 2)
            painter.rotate(-90)
            title = self.fontMetrics().elidedText(self.title, QtCore.Qt.TextElideMode.ElideRight, area.height())
            painter.drawText(-self.fontMetrics().horizontalAdvance(title) // 2, 0, title)


class RasterDialog(QtWidgets.QDialog):
    """File and appearance of a raster layer."""

    def __init__(self, config: ConfigMapRaster, parent=None, title='Layer'):
        super().__init__(parent)
        self.setWindowTitle(title)
        self.config = config
        layout = QtWidgets.QFormLayout(self)
        self.name = QtWidgets.QLineEdit(config.name)
        layout.addRow('Name', self.name)
        layout.addRow('File', QtWidgets.QLabel(config.filename, wordWrap=True))
        self.variable = QtWidgets.QComboBox()
        try:
            names = list(raster.variables(config.filename))
        except raster.RasterError as e:
            names = []
            logger.warning(str(e))
        self.variable.addItems(names)
        if names:
            self.variable.setCurrentText(config.variable or raster.choose_variable(names))
            layout.addRow('Variable', self.variable)
        self.band = QtWidgets.QSpinBox(minimum=1, maximum=100000, value=config.band)
        layout.addRow('Band', self.band)
        self.crs = QtWidgets.QLineEdit(config.crs, placeholderText='from the file')
        self.crs.setToolTip('EPSG code or PROJ text, only for files which do not contain their coordinate system')
        layout.addRow('Coordinate system', self.crs)
        self.show_image = QtWidgets.QCheckBox(checked=config.show_image)
        layout.addRow('Show colors', self.show_image)
        self.colormap = QtWidgets.QComboBox()
        self.colormap.addItems(raster.COLORMAPS + [c for c in [config.colormap] if c not in raster.COLORMAPS])
        self.colormap.setCurrentText(config.colormap)
        layout.addRow('Color map', self.colormap)
        self.level_auto = QtWidgets.QCheckBox('fit to the values on the map', checked=config.level_auto)
        layout.addRow('Color range', self.level_auto)
        self.levels = [QtWidgets.QDoubleSpinBox(minimum=-1e9, maximum=1e9, decimals=3, value=v)
                       for v in (config.level_min, config.level_max)]
        row = QtWidgets.QHBoxLayout()
        for spin in self.levels:
            row.addWidget(spin)
            spin.setEnabled(not config.level_auto)
            self.level_auto.toggled.connect(lambda auto, s=spin: s.setEnabled(not auto))
        layout.addRow('From, to', row)
        self.valid = [QtWidgets.QLineEdit('' if v is None else f'{v:g}', placeholderText='no limit')
                      for v in (config.valid_min, config.valid_max)]
        row = QtWidgets.QHBoxLayout()
        for edit in self.valid:
            row.addWidget(edit)
        water = QtWidgets.QPushButton('Water only')
        water.setToolTip('Values above 0 are transparent')
        water.clicked.connect(lambda: (self.valid[0].setText(''), self.valid[1].setText('0')))
        row.addWidget(water)
        layout.addRow('Show values from, to', row)
        self.opacity = QtWidgets.QSpinBox(minimum=0, maximum=100, value=round(config.opacity * 100), suffix=' %')
        layout.addRow('Opacity', self.opacity)
        self.contours = QtWidgets.QComboBox(editable=True)
        self.contours.addItems(['off', 'auto', 'every 10', '-100, -50, -20, -10'])
        self.contours.setCurrentText(config.contours)
        layout.addRow('Contour lines', self.contours)
        self.contour_color = pyqtgraph.ColorButton(color=qcolor(config.contour_color))
        layout.addRow('Color of the lines', self.contour_color)
        self.contour_width = QtWidgets.QDoubleSpinBox(minimum=0.1, maximum=20, decimals=1, value=config.contour_width)
        layout.addRow('Width of the lines', self.contour_width)
        self.contour_labels = QtWidgets.QCheckBox(checked=config.contour_labels)
        layout.addRow('Values at the lines', self.contour_labels)
        self.message = QtWidgets.QLabel(wordWrap=True)
        self.message.setStyleSheet('color: red')
        layout.addRow(self.message)
        buttons = QtWidgets.QDialogButtonBox(QtWidgets.QDialogButtonBox.StandardButton.Ok |
                                             QtWidgets.QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addRow(buttons)

    def accept(self):
        config = self.config
        variable = self.variable.currentText()
        try:
            raster.check_contours(self.contours.currentText())
            valid = [float(edit.text()) if edit.text().strip() else None for edit in self.valid]
            # Can the file be shown?
            raster.RasterSource(config.filename, variable, self.band.value(), self.crs.text().strip()).close()
        except ValueError as e:
            self.message.setText(str(e))
            return
        config.name = self.name.text().strip() or 'Layer'
        config.variable, config.band, config.crs = variable, self.band.value(), self.crs.text().strip()
        config.show_image, config.colormap = self.show_image.isChecked(), self.colormap.currentText()
        config.level_auto = self.level_auto.isChecked()
        config.level_min, config.level_max = sorted(spin.value() for spin in self.levels)
        config.valid_min, config.valid_max = valid
        config.opacity = self.opacity.value() / 100
        config.contours = self.contours.currentText().strip()
        config.contour_color = pydColor(self.contour_color.color().name())
        config.contour_width = self.contour_width.value()
        config.contour_labels = self.contour_labels.isChecked()
        super().accept()


class RegionDialog(QtWidgets.QDialog):
    def __init__(self, region, parent=None):
        super().__init__(parent)
        self.setWindowTitle('Region of the map')
        layout = QtWidgets.QFormLayout(self)
        self.edits = []
        for label, value, limit in (('West', region.lon_min, 360), ('East', region.lon_max, 360),
                                    ('South', region.lat_min, 90), ('North', region.lat_max, 90)):
            spin = QtWidgets.QDoubleSpinBox(minimum=-limit, maximum=limit, decimals=4, value=value, suffix=' °')
            layout.addRow(label, spin)
            self.edits.append(spin)
        layout.addRow(QtWidgets.QLabel('West and south are negative. 170 to -170 crosses the dateline.'))
        buttons = QtWidgets.QDialogButtonBox(QtWidgets.QDialogButtonBox.StandardButton.Ok |
                                             QtWidgets.QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addRow(buttons)

    def values(self):
        return [spin.value() for spin in self.edits]


class MapPlotWidget(QtWidgets.QWidget):
    raster_done = QtCore.pyqtSignal(object, object, object)     # RasterLayer, request, result (from the thread)
    file_read = QtCore.pyqtSignal(object, object, object)        # FileLayer, its source, result (from the thread)

    def __init__(self, config=None, redvypr_device=None):
        super().__init__()
        self.config = config if config is not None else ConfigMapPlot()
        self.device = redvypr_device
        self.redvypr = None if redvypr_device is None else redvypr_device.redvypr
        self._subscriptions = PlotSubscriptions(redvypr_device)
        self.projection = None
        self.tracks = []            # Track, in the order of config.tracks
        self.rasters = []           # RasterLayer, in the order of config.rasters
        self.loader = raster.RasterLoader(self._raster_rendered)
        self.raster_done.connect(self.show_raster)
        self.file_layers = []       # CsvLayer and VectorLayer, in the order of config.layers
        self._name_boxes = None     # where names of stations and events are
        self.file_read.connect(self._file_was_read)
        self.download_dialog = None
        self.warned = set()
        self._units_updated = self._panel_updated = 0.0
        self._projection_key = None
        self._bounds = None         # the part of the map to be shown, until the user moves or zooms
        self._shoreline_key = None
        self._shoreline_region = None
        self.shoreline_resolution = None
        self.create_widgets()
        self.redraw_timer = QtCore.QTimer(self)
        self.redraw_timer.timeout.connect(self.redraw_if_changed)
        # The background is drawn again when zooming and moving has ended
        self.view_timer = QtCore.QTimer(self, singleShot=True, interval=150)
        self.view_timer.timeout.connect(self.update_background)
        self.plotwidget.sigRangeChanged.connect(lambda *_args: self.view_timer.start())
        self.plotwidget.sigRangeChanged.connect(lambda *_args: self.scale_bar.update_scale())
        # The size is not known before the window is shown, and the ratio of the axes is fixed
        self.plotwidget.plotItem.vb.sigResized.connect(self._resized)
        self.plotwidget.plotItem.vb.sigRangeChangedManually.connect(self._moved_by_user)
        self.applyConfig()

    def create_widgets(self):
        layout = QtWidgets.QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self.axes = {side: MapAxis(side) for side in ('left', 'bottom')}
        self.viewbox = tools.MapViewBox()
        self.plotwidget = pyqtgraph.PlotWidget(axisItems=self.axes, viewBox=self.viewbox)
        self.plotwidget.setAspectLocked(True)
        self.plotwidget.hideButtons()
        self.plotwidget.disableAutoRange()
        self.ocean = QtWidgets.QGraphicsPathItem()
        self.ocean.setZValue(Z_OCEAN)
        self.graticule = QtWidgets.QGraphicsPathItem()
        self.graticule.setZValue(Z_GRATICULE)
        self.areas, self.shorelines = [], []
        for level in range(1, 5):           # land, lakes, islands in lakes, ponds on these islands
            area, line = QtWidgets.QGraphicsPathItem(), QtWidgets.QGraphicsPathItem()
            area.setPen(pyqtgraph.mkPen(None))
            area.setZValue(Z_LAND + level)
            line.setZValue(Z_SHORELINE)
            self.areas.append(area)
            self.shorelines.append(line)
        for item in (self.ocean, self.graticule, *self.areas, *self.shorelines):
            self.plotwidget.addItem(item, ignoreBounds=True)
        self.colorbar = ColorBar()
        row = QtWidgets.QHBoxLayout()
        row.setSpacing(0)
        row.addWidget(self.plotwidget, 1)
        row.addWidget(self.colorbar)
        self.track_colorbars = []       # one for each track with colors
        self.colorbar_layout = row
        self.splitter = QtWidgets.QSplitter()
        left = QtWidgets.QWidget()
        row.setContentsMargins(0, 0, 0, 0)
        left.setLayout(row)
        self.splitter.addWidget(left)
        layout.addWidget(self.splitter, 1)
        self.cursor_tool = tools.Cursor(self)
        self.measure = tools.MeasureTool(self)
        self.scale_bar = tools.ScaleBar(self)
        self.sources = tools.Sources(self)
        self.stations = map_stations.StationTool(self)
        self.events = map_events.EventTool(self)
        self.libraries = map_libraries.LibraryTool(self)
        self.stations.changed = self.events.redraw
        layout.addWidget(self.measure)
        layout.addWidget(self.stations.move_bar)
        row = QtWidgets.QHBoxLayout()
        self.status = QtWidgets.QLabel(' ')
        row.addWidget(self.status, 1)
        row.addWidget(self.stations.status)
        row.addWidget(self.events.buttons)
        self.layers_button = QtWidgets.QToolButton(text='Layers', checkable=True)
        self.layers_button.setToolTip('Show the list of the layers')
        self.layers_button.clicked.connect(self.set_layers_shown)
        row.addWidget(self.layers_button)
        layout.addLayout(row)
        self.panel = map_layers.LayerPanel(self)
        self.splitter.addWidget(self.panel)
        self.splitter.setStretchFactor(0, 1)
        self.splitter.setCollapsible(0, False)
        self.splitter.setSizes([10000, 240])
        self.plotwidget.scene().sigMouseMoved.connect(self.mouse_moved)
        self.plotwidget.scene().sigMouseClicked.connect(self.mouse_clicked)
        self.shortcuts = []
        for key, function in (('Esc', self.measure.finish), ('Backspace', self.measure.undo)):
            shortcut = QtGui.QShortcut(QtGui.QKeySequence(key), self, activated=function,
                                       context=QtCore.Qt.ShortcutContext.WidgetWithChildrenShortcut)
            shortcut.setEnabled(False)      # only while measuring
            self.shortcuts.append(shortcut)
        self.menu = self.plotwidget.plotItem.vb.menu
        self.menu.clear()
        self.menu.aboutToShow.connect(self.fill_menu)
        self.fill_menu()

    # --- menu ---
    def fill_menu(self):
        menu = self.menu
        menu.clear()
        self.fill_position_menu(menu)
        self.stations.fill_menu(menu)
        self.events.fill_menu(menu)
        self.libraries.fill_menu(menu)
        menu.addSeparator()
        self.panel.fill_add_menu(menu.addMenu('Add layer'))
        show = menu.addAction('Layers')
        show.setCheckable(True)
        show.setChecked(self.config.show_layers)
        show.triggered.connect(self.set_layers_shown)
        self.follow_menu = menu.addMenu('Follow')
        self.follow_menu.setEnabled(bool(self.config.tracks))
        self._choices(self.follow_menu, [('', 'Off')] + [(t.name, t.name) for t in self.config.tracks],
                      self.config.follow, self.set_follow)
        menu.addSeparator()
        region = menu.addMenu('Region')
        region.addAction('Show region').triggered.connect(lambda _c=False: self.show_region())
        region.addAction('Show all tracks').triggered.connect(lambda _c=False: self.show_tracks())
        region.addAction('Use current view as region').triggered.connect(lambda _c=False: self.use_view())
        region.addAction('World').triggered.connect(lambda _c=False: self.set_region(*geography.WORLD))
        region.addAction('Set region ...').triggered.connect(self.region_dialog)
        projections = menu.addMenu('Projection')
        self._choices(projections, [(k, v) for k, v in geography.PROJECTIONS.items() if k != 'custom'],
                      self.config.projection, self.set_projection)
        custom = projections.addAction(geography.PROJECTIONS['custom'] + ' ...')
        custom.setCheckable(True)
        custom.setChecked(self.config.projection == 'custom')
        custom.triggered.connect(self.custom_projection_dialog)
        shoreline = menu.addMenu('Shoreline')
        available = geography.shoreline_files(self.config.shoreline_folder)
        names = [(r, name) for r, name in geography.RESOLUTION_NAMES.items() if r == 'auto' or r in available]
        self._choices(shoreline, names + [('off', 'Off')], self.config.shoreline, self.set_shoreline)
        shoreline.addSeparator()
        shoreline.addAction('Folder with higher resolutions ...').triggered.connect(self.shoreline_folder_dialog)
        shoreline.addAction('Download page (GSHHG, "binary files")').triggered.connect(
            lambda _c=False: QtGui.QDesktopServices.openUrl(QtCore.QUrl(geography.GSHHG_URL)))
        self._choices(menu.addMenu('Scale'), SCALES, self.config.scale, self.set_scale)
        graticule = menu.addAction('Graticule')
        graticule.setCheckable(True)
        graticule.setChecked(self.config.show_graticule)
        graticule.triggered.connect(self.set_graticule)
        menu.addAction('All settings ...').triggered.connect(self.settings_dialog)

    def fill_position_menu(self, menu):
        """Measuring, the cursor and the position where the menu was opened."""
        here = None if self.viewbox.menu_position is None else self.position_at(*self.viewbox.menu_position)
        if self.measure.active:
            menu.addAction('Finish measuring').triggered.connect(lambda _c=False: self.measure.finish())
        else:
            menu.addAction('Measure distance').triggered.connect(lambda _c=False: self.measure.begin())
        self.here_menu = menu.addMenu('This position')
        self.here_menu.setEnabled(here is not None)
        if here is not None:
            for style in geodesy.POSITION_FORMATS:
                text = geodesy.format_position(*here, style)
                self.here_menu.addAction(f'Copy {text}').triggered.connect(
                    lambda _c=False, t=text: QtWidgets.QApplication.clipboard().setText(t))
            self.here_menu.addSeparator()
            self.here_menu.addAction('Set cursor').triggered.connect(lambda _c=False: self.cursor_tool.set(*here))
            self.here_menu.addAction('Measure from here').triggered.connect(
                lambda _c=False: self.measure.begin(self.tool_point(*self.viewbox.menu_position)))
        self.cursor_menu = menu.addMenu('Cursor')
        there = self.cursor_tool.position is not None
        for text, function in (
                ('Copy position', lambda: QtWidgets.QApplication.clipboard().setText(
                    geodesy.format_position(*self.cursor_tool.position, self.config.position_format))),
                ('Remove', self.cursor_tool.remove)):
            action = self.cursor_menu.addAction(text)
            action.setEnabled(there)
            action.triggered.connect(lambda _c=False, f=function: f())
        self._choices(self.cursor_menu.addMenu('Format'), geodesy.POSITION_FORMATS.items(),
                      self.config.position_format, self.set_position_format)

    @staticmethod
    def _choices(menu, choices, current, function):
        for key, name in choices:
            action = menu.addAction(name)
            action.setCheckable(True)
            action.setChecked(key == current)
            action.triggered.connect(lambda _c=False, key=key: function(key))

    # --- configuration ---
    def applyConfig(self):
        config = self.config
        try:
            region = geography.Region.create(config.lon_min, config.lon_max, config.lat_min, config.lat_max)
            key = (config.projection, region, config.projection_custom if config.projection == 'custom' else '')
            if key != self._projection_key:
                self.projection = geography.Projection(config.projection, region, config.projection_custom)
        except ValueError as e:
            self.show_message(str(e))
            logger.warning(str(e))
            if self.projection is None:
                self.projection = geography.Projection()
                key = None
            else:
                key = self._projection_key
        # Tracks: the ones that stay keep their positions
        old = {id(track.config): track for track in self.tracks}
        self.tracks = []
        for trackconfig in config.tracks:
            track = old.pop(id(trackconfig), None)
            if track is None:       # the configuration was replaced by a changed copy
                same = [i for i, t in old.items() if t.key == Track.key_of(trackconfig)
                        and not any(t.config is c for c in config.tracks)]
                if same:
                    track = old.pop(same[0])
                    track.config = trackconfig
            if track is None:
                track = Track(trackconfig)
                for item in track.items:
                    self.plotwidget.addItem(item, ignoreBounds=True)
            else:
                track.apply_config()
            self.tracks.append(track)
        for track in old.values():
            for item in track.items:
                self.plotwidget.removeItem(item)
        self._update_rasters()
        self._update_file_layers()
        self._update_order()
        addresses = []
        for track in config.tracks:
            addresses += [a for a in (track.lat_addr, track.lon_addr, track.heading_addr, track.value_addr) if a.datakey]
        self._subscriptions.set(addresses)
        # Appearance
        ocean, land = qcolor(config.color_ocean), qcolor(config.color_land)
        self.ocean.setBrush(pyqtgraph.mkBrush(ocean))
        self.ocean.setPen(pyqtgraph.mkPen(qcolor(config.color_graticule)))
        for i, (area, line) in enumerate(zip(self.areas, self.shorelines)):
            area.setBrush(pyqtgraph.mkBrush(ocean if i % 2 else land))
            line.setPen(pyqtgraph.mkPen(qcolor(config.color_shoreline)))
        self.graticule.setPen(pyqtgraph.mkPen(qcolor(config.color_graticule)))
        self.plotwidget.setBackground('w')
        self._shoreline_key = None
        if key != self._projection_key or key is None:
            self._projection_key = key
            x, y = self.projection.outline()
            self.ocean.setPath(pyqtgraph.arrayToQPath(x, y, finiteCheck=True))
            for track in self.tracks + self.file_layers:
                track.changed = True
            self.viewbox.menu_position = None
            self.measure.redraw()
            self.show_region()
        if self.measure.speed.value() != config.measure_speed:
            self.measure.speed.setValue(config.measure_speed)
        self.scale_bar.update_scale()
        self.sources.update_text()
        self.cursor_tool.redraw()
        self.stations.redraw()
        self.redraw_timer.start(max(50, int(config.dt_update * 1000)))
        self.update_background()
        self.redraw_if_changed()
        self.update_panel()

    def unsubscribe(self):
        """Removes the subscriptions of this plot (it is closed)."""
        self.redraw_timer.stop()
        self.view_timer.stop()
        self.stations.stop()
        self.events.stop()
        self._subscriptions.clear()
        self.loader.stop()
        self._stop_downloads()

    def closeEvent(self, event):
        self.loader.stop()
        self._stop_downloads()
        super().closeEvent(event)

    def set_projection(self, name: str, custom: str = ''):
        if name == 'custom' and custom:
            try:                # keep the old one if it is wrong
                geography.Projection('custom', self.projection.region, custom)
            except ValueError as e:
                self.show_message(str(e))
                return
            self.config.projection_custom = custom
        self.config.projection = name
        self.applyConfig()

    def set_region(self, lon_min, lon_max, lat_min, lat_max):
        try:
            region = geography.Region.create(lon_min, lon_max, lat_min, lat_max)
        except ValueError as e:
            self.show_message(str(e))
            return
        self.config.lon_min, self.config.lon_max, self.config.lat_min, self.config.lat_max = map(float, region)
        if self._projection_key is not None and self._projection_key[1] == region:
            self.show_region()
        self.applyConfig()

    def set_shoreline(self, resolution: str):
        self.config.shoreline = resolution
        self.applyConfig()

    def set_graticule(self, show: bool):
        self.config.show_graticule = bool(show)
        self.applyConfig()

    def set_scale(self, units: str):
        self.config.scale = units
        self.scale_bar.update_scale()
        self.sources.update_text()

    def set_follow(self, name: str):
        self.config.follow = name
        self.follow_track()

    def add_track(self, lat_addr, lon_addr, name='', **settings) -> ConfigMapTrack:
        names = [track.name for track in self.config.tracks]
        if not name:
            n = len(names) + 1
            while f'Track {n}' in names:
                n += 1
            name = f'Track {n}'
        settings.setdefault('color', self.next_color())
        track = ConfigMapTrack(name=name, lat_addr=RedvyprAddress(lat_addr), lon_addr=RedvyprAddress(lon_addr), **settings)
        self.config.add_layer(track)
        self.applyConfig()
        return track

    def next_color(self):
        used = [qcolor(layer.color).name() for layer in self.config.layers if layer.kind != 'raster']
        free = [c for c in TRACK_COLORS if qcolor(pydColor(c)).name() not in used]
        return pydColor(free[0] if free else TRACK_COLORS[len(used) % len(TRACK_COLORS)])

    # --- layers ---
    def _update_order(self):
        """The order of the layers in the configuration."""
        items = {id(layer.config): layer for layer in self.tracks + self.rasters + self.file_layers}
        background = self.config.background_count()
        for i, config in enumerate(self.config.layers):
            z = (Z_RASTER if i < background else Z_TRACK) + i * 0.01
            layer = items[id(config)]
            if config.kind == 'track':
                layer.set_order(z, i)
            else:
                layer.set_order(z)

    def set_layers(self, layers: list):
        """The layers in another order, or without some of them."""
        self.config.layers = list(layers)
        if self.config.follow not in [''] + [t.name for t in self.config.tracks]:
            self.config.follow = ''
        self.applyConfig()

    def remove_layer(self, config):
        self.set_layers([c for c in self.config.layers if c is not config])

    def move_layer(self, config, by: int):
        """1: one up, -1: one down."""
        layers = list(self.config.layers)
        i = next(i for i, c in enumerate(layers) if c is config)
        layers.insert(max(0, i + by), layers.pop(i))
        self.set_layers(layers)

    def set_layer_visible(self, config, visible: bool):
        config.visible = bool(visible)
        self.applyConfig()

    def show_layer(self, config):
        """Moves the view to a layer."""
        if config.kind in self.FILE_LAYERS:
            layer = next(layer for layer in self.file_layers if layer.config is config)
            lon, lat = layer.positions() if layer.data is not None else ([], [])
            self.show_coordinates(lon, lat, f'The positions of {config.name} are')
            return
        if config.kind == 'raster':
            self.show_raster_region(config)
        else:
            self.show_tracks([track for track in self.tracks if track.config is config])

    def layer_dialog(self, config):
        {'track': self.track_dialog, 'raster': self.raster_dialog, 'csv': self.csv_dialog, 'vector': self.vector_dialog}[config.kind](config)

    def set_layers_shown(self, shown: bool):
        self.config.show_layers = bool(shown)
        self.update_panel()

    def update_panel(self):
        self.panel.setVisible(self.config.show_layers)
        self.layers_button.setChecked(self.config.show_layers)
        self.panel.refresh()

    def clear_tracks(self, trackconfig=None):
        for track in self.tracks:
            if trackconfig is None or track.config is trackconfig:
                track.clear()
        self.redraw_if_changed()

    # --- downloads ---
    def show_downloads(self):
        """The window with the maps which can be downloaded, it stays until the map is closed."""
        if self.download_dialog is None:
            self.download_dialog = map_download_dialog.DownloadDialog(self)
        elif not self.download_dialog.isVisible() and not self.download_dialog.running:
            self.download_dialog.use_view()
        self.download_dialog.show()
        self.download_dialog.raise_()

    def _stop_downloads(self):
        if self.download_dialog is not None:
            self.download_dialog.cancel()

    def add_download(self, dataset, result):
        """Shows what has been downloaded. A layer of the same file is only made visible."""
        if dataset.kind == 'shoreline':
            self.config.shoreline_folder = result.path
            self.config.shoreline = 'auto'
            self.applyConfig()
            return
        path = os.path.normcase(os.path.abspath(result.path))
        for config in self.config.layers:
            if config.kind == dataset.kind and os.path.normcase(os.path.abspath(config.filename)) == path:
                config.visible = True
                self.applyConfig()
                if config.kind == 'vector':
                    self.read_file_again(config)
                return
        add = self.add_raster if dataset.kind == 'raster' else self.add_vector
        add(result.path, dataset.name, **result.settings)

    # --- layers which are read from a file as a whole: CSV, lines and points ---
    FILE_LAYERS = {'csv': CsvLayer, 'vector': VectorLayer}

    def _update_file_layers(self):
        old = {id(layer.config): layer for layer in self.file_layers}
        self.file_layers = []
        for config in self.config.layers:
            if config.kind not in self.FILE_LAYERS:
                continue
            layer = old.pop(id(config), None)
            if layer is None:       # the configuration was replaced by a changed copy
                same = [i for i, l in old.items() if l.config.kind == config.kind and l.source == config.source
                        and not any(l.config is c for c in self.config.layers)]
                if same:
                    layer = old.pop(same[0])
                    layer.config = config
                else:
                    layer = self.FILE_LAYERS[config.kind](config, self)
            layer.apply_config()
            self.file_layers.append(layer)
        for layer in old.values():
            layer.remove()

    def _file_was_read(self, layer, source, result):
        if layer not in self.file_layers or source != layer.source:
            return
        layer.set_result(result)
        if layer.error:
            self.show_message(f'{layer.config.name}: {layer.error}')
            self.warn_once(f'{layer.config.name}: {layer.error}')
        self.panel.refresh()
        self.redraw_if_changed()

    def draw_file_names(self, boxes=None):
        """The names of these layers where they do not cover others. boxes: new places of the names of stations and events."""
        if boxes is not None:
            self._name_boxes = boxes
        boxes = self._name_boxes
        for layer in reversed(self.file_layers):
            boxes = layer.draw_names(boxes)

    def add_csv(self, filename, name='', **settings) -> ConfigMapCsv:
        settings.setdefault('color', self.next_color())
        config = ConfigMapCsv(filename=str(filename), name=name or os.path.splitext(os.path.basename(filename))[0], **settings)
        self.config.add_layer(config)
        self.applyConfig()
        return config

    def add_csv_dialog(self):
        last = [c.filename for c in self.config.layers if c.kind == 'csv']
        filename, _filter = QtWidgets.QFileDialog.getOpenFileName(
            self, 'Add CSV file', os.path.dirname(last[-1]) if last else '', 'Tables (*.csv *.txt *.tsv *.dat);;All files (*)')
        if filename:
            config = ConfigMapCsv(filename=filename, name=os.path.splitext(os.path.basename(filename))[0], color=self.next_color())
            if CsvDialog(config, self, 'Add CSV file').exec():
                self.config.add_layer(config)
                self.applyConfig()

    def csv_dialog(self, config):
        if CsvDialog(config, self, f'Layer {config.name}').exec():
            self.applyConfig()

    def add_vector(self, filename, name='', **settings) -> ConfigMapVector:
        """Lines and points: GeoJSON, Shapefile, GeoPackage."""
        settings.setdefault('color', self.next_color())
        config = ConfigMapVector(filename=str(filename), name=name or os.path.splitext(os.path.basename(filename))[0], **settings)
        self.config.add_layer(config)
        self.applyConfig()
        return config

    def add_vector_dialog(self):
        last = [c.filename for c in self.config.layers if c.kind == 'vector']
        filename, _filter = QtWidgets.QFileDialog.getOpenFileName(
            self, 'Add lines and points', os.path.dirname(last[-1]) if last else '', vector_files.FILE_FILTER)
        if filename:
            config = ConfigMapVector(filename=filename, name=os.path.splitext(os.path.basename(filename))[0], color=self.next_color())
            if VectorDialog(config, self, 'Add lines and points', new=True).exec():
                self.config.add_layer(config)
                self.applyConfig()

    def vector_dialog(self, config):
        if VectorDialog(config, self, f'Layer {config.name}').exec():
            self.applyConfig()

    def read_file_again(self, config):
        for layer in self.file_layers:
            if layer.config is config:
                layer.read()

    # --- raster layers ---
    def _update_rasters(self):
        """The raster layers of the configuration, the ones that stay keep their picture."""
        old = {id(layer.config): layer for layer in self.rasters}
        self.rasters = []
        for config in self.config.rasters:
            layer = old.pop(id(config), None)
            if layer is None:       # the configuration was replaced by a changed copy
                same = [i for i, l in old.items() if l.source[0] == config.filename
                        and not any(l.config is c for c in self.config.rasters)]
                if same:
                    layer = old.pop(same[0])
                    layer.config = config
                else:
                    layer = RasterLayer(config, self.plotwidget)
            if layer.requested is not None and (layer.requested.source != layer.source or layer.error):
                layer.requested, layer.error = None, ''      # try again
                layer.clear()
            layer.update_appearance()
            self.rasters.append(layer)
        for layer in old.values():
            self.loader.cancel(layer)
            layer.remove()
        self.update_colorbar()

    def add_raster(self, filename, name='', **settings) -> ConfigMapRaster:
        config = ConfigMapRaster(filename=str(filename), name=name or os.path.splitext(os.path.basename(filename))[0],
                                 **settings)
        self.config.add_layer(config)
        self.applyConfig()
        return config

    def show_raster_region(self, config: ConfigMapRaster):
        """
        Shows the whole file. It becomes the region of the map if it is outside of the projection, or
        so far away from the centre that an automatic projection would distort it.
        """
        for layer in self.rasters:
            if layer.config is config:
                try:
                    region = layer.rendered.region if layer.rendered is not None else None
                    if region is None:
                        source = raster.RasterSource(*layer.source)
                        region = source.region
                        source.close()
                except raster.RasterError as e:
                    self.show_message(str(e))
                    return
                bounds = self.projection.region_bounds(region)
                far = (self.config.projection == 'auto' and self.projection.limit is not None
                       and self.projection.distance(*region.centre) > 30)
                if (bounds == self.projection.bounds or far) and region.width < 359:
                    self.set_region(*region)
                else:
                    self.show_bounds(*bounds)

    def update_rasters(self):
        """Requests the part of the layers which is seen now."""
        (x0, x1), (y0, y1) = self.plotwidget.viewRange()
        size = self.plotwidget.plotItem.vb.boundingRect()
        width, height = int(size.width()), int(size.height())
        if width < 10 or height < 10:
            return
        factor = min(1.0, 2000 / max(width, height))
        view = raster.View(x0, x1, y0, y1, max(10, int(width * factor)), max(10, int(height * factor)))
        for layer in self.rasters:
            if not layer.config.visible or layer.error:
                continue
            request = layer.needs(self.projection, view)
            if request is not None:
                layer.requested = request
                self.loader.request(layer, request)

    def _raster_rendered(self, layer, request, result):
        """Called in the thread of the loader."""
        try:
            self.raster_done.emit(layer, request, result)
        except RuntimeError:        # the widget has been deleted
            pass

    def show_raster(self, layer, request, result):
        if layer not in self.rasters or request.projection is not self.projection or request.source != layer.source:
            return
        if isinstance(result, Exception):
            layer.error = str(result)
            layer.clear()
            self.show_message(f'{layer.config.name}: {result}')
            self.warn_once(f'{layer.config.name}: {result}')
        else:
            layer.show(result)
            layer.shown = request
        self.update_colorbar()
        self.panel.refresh()
        self.cursor_tool.redraw()       # it shows the values of the layers

    def update_track_colorbars(self):
        shown = [layer for layer in self.tracks + self.file_layers if layer.levels is not None and self.config.show_colorbar]
        while len(self.track_colorbars) < len(shown):
            self.track_colorbars.append(ColorBar())
            self.colorbar_layout.addWidget(self.track_colorbars[-1])
        for bar, layer in zip(self.track_colorbars, shown):
            title = f'{layer.config.name}: {layer.value_name}'
            if (bar.colormap, bar.levels, bar.title) != (layer.config.colormap, layer.levels, title) or bar.isHidden():
                bar.set_colors(layer.config.colormap, layer.levels, title)
        for bar in self.track_colorbars[len(shown):]:
            bar.setVisible(False)

    def update_units(self):
        """The units are part of the metadata, which can arrive later than the data."""
        for track in self.tracks:
            if track.unit or self.redvypr is None or not track.config.value_addr.datakey or track.last_value is None:
                continue
            try:
                track.unit = str(self.redvypr.get_metadata(track.config.value_addr, mode='merge').get('unit') or '')
            except Exception:
                logger.debug('no unit', exc_info=True)

    def update_colorbar(self):
        for layer in reversed(self.rasters):
            rendered, config = layer.rendered, layer.config
            if config.visible and config.show_image and rendered is not None and rendered.levels is not None:
                if self.config.show_colorbar:
                    self.colorbar.set_colors(config.colormap, rendered.levels, config.name)
                    return
        self.colorbar.setVisible(False)

    # --- dialogs ---
    def add_raster_dialog(self):
        if not raster.available():
            QtWidgets.QMessageBox.information(self, 'Raster layers', 'Raster layers need the package rasterio:\n\n'
                                              'pip install redvypr[map]')
            return
        folder = os.path.dirname(self.config.rasters[-1].filename) if self.config.rasters else ''
        filename, _filter = QtWidgets.QFileDialog.getOpenFileName(self, 'Add raster layer', folder, raster.FILE_FILTER)
        if filename:
            config = ConfigMapRaster(filename=filename, name=os.path.splitext(os.path.basename(filename))[0])
            if RasterDialog(config, self, 'Add raster layer').exec():
                self.config.add_layer(config)
                self.applyConfig()

    def raster_dialog(self, config: ConfigMapRaster):
        if RasterDialog(config, self, f'Layer {config.name}').exec():
            self.applyConfig()

    def add_track_dialog(self):
        config = ConfigMapTrack(name=f'Track {len(self.config.tracks) + 1}', color=self.next_color(),
                                lat_addr=RedvyprAddress(''), lon_addr=RedvyprAddress(''))
        dialog = TrackDialog(config, self.redvypr, self.device, self, 'Add track')
        if dialog.exec():
            self.config.add_layer(config)
            self.applyConfig()

    def track_dialog(self, track: ConfigMapTrack):
        old = track.name
        if TrackDialog(track, self.redvypr, self.device, self, f'Track {track.name}').exec():
            if self.config.follow == old:
                self.config.follow = track.name
            self.applyConfig()

    def region_dialog(self):
        dialog = RegionDialog(self.projection.region, self)
        if dialog.exec():
            self.set_region(*dialog.values())

    def custom_projection_dialog(self):
        text, ok = QtWidgets.QInputDialog.getText(self, 'Projection', 'EPSG code (e.g. 3035) or PROJ text',
                                                  text=self.config.projection_custom)
        if ok and text.strip():
            self.set_projection('custom', text.strip())

    def shoreline_folder_dialog(self):
        folder = QtWidgets.QFileDialog.getExistingDirectory(self, 'Folder with the files gshhs_i.b, gshhs_h.b, gshhs_f.b',
                                                            self.config.shoreline_folder)
        if folder:
            self.config.shoreline_folder = folder
            found = geography.shoreline_files(folder)
            self.applyConfig()
            if not any(path.startswith(folder) for path in found.values()):
                self.show_message(f'No files gshhs_?.b in {folder}')

    def settings_dialog(self):
        from redvypr.widgets.pydantic_config_widget import pydanticConfigWidget
        self.config_widget = pydanticConfigWidget(self.config, configname='map', redvypr=self.redvypr)
        self.config_widget.config_changed_flag.connect(self.applyConfig)
        self.config_widget.show()

    # --- view ---
    def show_message(self, text: str):
        self.status.setText(text)

    def position_at(self, x, y):
        """(lat, lon) of a point of the map, None outside of the earth."""
        lon, lat = self.projection.inverse(x, y)
        if not np.isfinite(lon[0]):
            return None
        return float(lat[0]), float(geography.wrap(lon[0]))

    def layer_values(self, x, y) -> list:
        """The values of the raster layers at a point of the map as text, the uppermost one first."""
        values = [(layer.config.name, layer.value_at(x, y)) for layer in reversed(self.rasters)]
        return [f'{name}: {value:.4g}' for name, value in values if value is not None]

    def mouse_moved(self, position):
        if not self.viewbox.sceneBoundingRect().contains(position):
            return
        point = self.viewbox.mapSceneToView(position)
        here = self.position_at(point.x(), point.y())
        if self.measure.active:
            self.measure.mouse_moved(None if here is None else self.tool_point(point.x(), point.y()))
        if here is None:
            self.status.setText(' ')
            return
        lat, lon = here
        text = f'{geography.format_lat(lat)}  {geography.format_lon(lon)}    ({lat:.5f}, {lon:.5f})'
        found = [t for t in (self.stations.text_at(point.x(), point.y()), self.events.text_at(point.x(), point.y()),
                             *(layer.text_at(point.x(), point.y()) for layer in reversed(self.file_layers))) if t]
        self.status.setText('    '.join(found + [text]
                                        + self.layer_values(point.x(), point.y())))

    # --- tools ---
    def mouse_clicked(self, event):
        if event.button() != QtCore.Qt.MouseButton.LeftButton or \
                not self.viewbox.sceneBoundingRect().contains(event.scenePos()):
            return
        if not self.measure.active:
            point = self.viewbox.mapSceneToView(event.scenePos())
            if (self.events.double_clicked if event.double() else self.events.clicked)(point.x(), point.y()):
                event.accept()
            return
        event.accept()
        if event.double():              # the first click of it has added the last point
            self.measure.finish()
            return
        point = self.viewbox.mapSceneToView(event.scenePos())
        found = self.tool_point(point.x(), point.y())
        if found is not None:
            self.measure.add(found)

    def ships(self) -> list:
        """(name, (lat, lon), age of the position [s]) of the tracks with a position."""
        return [(name, tuple(entry['value']), entry['age']) for name, entry in self.position_entries().items()]

    def position_entries(self) -> dict:
        """{name of the track: its latest position as it is saved with an event}."""
        out, now = {}, time.time()
        for track in self.tracks:
            for (lon, lat), sample in zip(reversed(track.positions), reversed(track.samples)):
                if lon == lon:
                    out[track.config.name] = position_entry((lat, lon), sample[track.TIME], track.config.lat_addr,
                                                            track.config.lon_addr, now)
                    break
        return out

    def snap_targets(self) -> list:
        """(name, function returning (lat, lon) or None) of the things a measured point is taken from."""
        def of_track(track):
            position = track.last_position
            return None if position is None else (position[1], position[0])
        targets = [(track.config.name, lambda t=track: of_track(t)) for track in self.tracks if track.config.visible]
        return targets + [('Cursor', lambda: self.cursor_tool.position)]

    def tool_point(self, x, y):
        """The point for a tool at a point of the map: a ship, station or cursor nearby, else the position itself."""
        width, height = self.viewbox.viewPixelSize()
        nearest, found = tools.SNAP_DISTANCE, None
        station, distance = self.stations.nearest(x, y)
        if station is not None:
            nearest, found = distance, tools.Point(*station.position, station.id, self.stations.follow(station.id))
        for name, function in self.snap_targets():
            position = function()
            if position is None:
                continue
            px, py = (float(v[0]) for v in self.projection.forward(position[1], position[0]))
            distance = np.hypot((px - x) / width, (py - y) / height)
            if distance <= nearest:     # not for nan
                nearest, found = distance, tools.Point(*position, name, function)
        if found is None:
            position = self.position_at(x, y)
            found = None if position is None else tools.Point(*position)
        return found

    def tool_changed(self):
        for shortcut in self.shortcuts:
            shortcut.setEnabled(self.measure.active)
        self.plotwidget.setCursor(QtCore.Qt.CursorShape.CrossCursor if self.measure.active
                                  else QtCore.Qt.CursorShape.ArrowCursor)

    def set_position_format(self, style: str):
        self.config.position_format = style
        self.applyConfig()

    def show_bounds(self, x0, x1, y0, y1, padding=0.03):
        self._bounds = (x0, x1, y0, y1, padding)
        self.plotwidget.setRange(xRange=(x0, x1), yRange=(y0, y1), padding=padding)
        self.view_timer.start()

    def show_positions(self, positions, what='The positions are'):
        """Moves the view to these positions [(lat, lon)], the zoom stays for a single place."""
        self.show_coordinates([p[1] for p in positions], [p[0] for p in positions], what)

    def show_coordinates(self, lon, lat, what='The positions are'):
        x, y = self.projection.forward(lon, lat) if len(lon) else (np.empty(0), np.empty(0))
        inside = np.isfinite(x) & np.isfinite(y)
        if not inside.any():
            self.show_message(f'{what} outside of the map, choose another projection or region')
            return
        x, y = x[inside], y[inside]
        (x0, x1), (y0, y1) = self.plotwidget.viewRange()
        single = np.ptp(x) == 0 == np.ptp(y)
        if single:
            dx, dy = (x1 - x0) / 2, (y1 - y0) / 2
        else:
            dx = dy = 1000 / self.projection.unit
        self.show_bounds(x.min() - dx, x.max() + dx, y.min() - dy, y.max() + dy, padding=0 if single else 0.1)

    def _resized(self, *_args):
        self.scale_bar.update_scale()
        self.sources.update_text()
        if self._bounds is not None:
            self.show_bounds(*self._bounds)

    def _moved_by_user(self, *_args):
        self._bounds = None

    def show_region(self):
        self.show_bounds(*self.projection.region_bounds(self.projection.region))

    def show_tracks(self, tracks=None):
        """Moves the view to these tracks, default all which are shown."""
        tracks = [t for t in self.tracks if t.config.visible] if tracks is None else tracks
        found = [projected for track in tracks if track.positions
                 for projected in [np.asarray(self.projection.forward(*np.asarray(track.positions).T))]]
        if found:
            x, y = np.concatenate(found, axis=1)
            ok = np.isfinite(x)
            if ok.any():
                x, y = x[ok], y[ok]
                least = 200 / self.projection.unit      # a single position: some 100 m around it
                dx, dy = max(least - np.ptp(x), 0) / 2, max(least - np.ptp(y), 0) / 2
                self.show_bounds(x.min() - dx, x.max() + dx, y.min() - dy, y.max() + dy, padding=0.1)
                return True
        self.show_message('There are no positions in this map')
        return False

    def view_region(self):
        (x0, x1), (y0, y1) = self.plotwidget.viewRange()
        return self.projection.view_region(x0, x1, y0, y1)

    def use_view(self):
        """The region seen now becomes the region of the configuration, the projection is fitted to it."""
        region = self.view_region()
        if region is not None:
            lat = [round(v, 5) for v in region[2:]]
            self.set_region(round(region[0], 5), round(region[1], 5), *lat)

    def follow_track(self):
        """Moves the view if the latest position of the track is near its border or outside."""
        for track in self.tracks:
            if self.config.follow and track.config.name == self.config.follow and track.last_position is not None:
                x, y = (float(v[0]) for v in self.projection.forward(*track.last_position))
                (x0, x1), (y0, y1) = self.plotwidget.viewRange()
                if np.isfinite(x) and not (abs(x - (x0 + x1) / 2) < 0.4 * (x1 - x0)
                                           and abs(y - (y0 + y1) / 2) < 0.4 * (y1 - y0)):
                    self.show_bounds(x - (x1 - x0) / 2, x + (x1 - x0) / 2, y - (y1 - y0) / 2, y + (y1 - y0) / 2,
                                     padding=0)
                return

    # --- background ---
    def update_background(self):
        """Raster layers, shoreline and graticule for the current view."""
        self.update_rasters()
        self.stations.draw_names()
        self.events.draw_names()        # and the names of the layers from files
        for layer in self.file_layers:
            layer.update_view()
        region = self.view_region()
        if region is None:
            return
        self.update_shoreline(region)
        self.update_graticule(region)

    def update_shoreline(self, region):
        (x0, x1), _y = self.plotwidget.viewRange()
        config = self.config
        files = {} if config.shoreline == 'off' else geography.shoreline_files(config.shoreline_folder)
        resolution = geography.choose_resolution((x1 - x0) * self.projection.unit, files, config.shoreline)
        self.shoreline_resolution = resolution
        seen = self._shoreline_region
        inside = resolution in ('c', 'l', None) or (
            seen is not None and seen.lat_min <= region.lat_min and seen.lat_max >= region.lat_max
            and seen.width <= 8 * region.width
            and (seen.width >= 360 or (region.lon_min - seen.lon_min) % 360 + region.width <= seen.width))
        if (resolution, files.get(resolution)) == self._shoreline_key and inside:
            return
        areas, box = {}, None
        if resolution is not None:
            if resolution not in ('c', 'l'):    # the finer ones only around the view
                d = self.projection.domain
                dlon, dlat = region.width / 2, region.height / 2
                lons = (region.lon_min - dlon, region.lon_max + dlon)
                if self.projection.limit is None:
                    lons = max(lons[0], d.lon_min), min(lons[1], d.lon_max)
                elif lons[1] - lons[0] >= 360:
                    lons = d.lon_min, d.lon_max
                box = geography.Region(*lons, max(region.lat_min - dlat, d.lat_min), min(region.lat_max + dlat, d.lat_max))
            try:
                areas = geography.shoreline_areas(self.projection, geography.load_shoreline(files[resolution]), box)
            except (OSError, ValueError) as e:
                self.warn_once(f'Shoreline: {e}')
                self.show_message(f'Shoreline: {e}')
        for level, (area, line) in enumerate(zip(self.areas, self.shorelines), start=1):
            if level in areas:
                x, y, fill, draw = areas[level]
                path = pyqtgraph.arrayToQPath(x, y, fill, finiteCheck=False)
                path.setFillRule(QtCore.Qt.FillRule.OddEvenFill)
                area.setPath(path)
                line.setPath(pyqtgraph.arrayToQPath(x, y, draw, finiteCheck=False))
            else:
                area.setPath(QtGui.QPainterPath())
                line.setPath(QtGui.QPainterPath())
        self._shoreline_key = (resolution, files.get(resolution))
        self._shoreline_region = box

    def update_graticule(self, region):
        lons, lats, (x, y, connect) = geography.graticule(self.projection, region)
        ok = np.isfinite(x)
        if self.config.show_graticule and ok.any():
            self.graticule.setPath(pyqtgraph.arrayToQPath(np.where(ok, x, 0), np.where(ok, y, 0), connect,
                                                          finiteCheck=False))
        else:
            self.graticule.setPath(QtGui.QPainterPath())
        (x0, x1), (y0, y1) = self.plotwidget.viewRange()
        n = 200
        along_x, along_y = np.linspace(x0, x1, n), np.linspace(y0, y1, n)
        step = min([1.0] + [float(np.diff(v).min()) for v in (lons, lats) if len(v) > 1])
        settings = {'minutes': step >= 1 / 60 - 1e-9, 'decimals': max(0, int(np.ceil(-np.log10(step) - 1e-9)))}
        marks = [(np.interp(i, np.arange(n), along_x), geography.format_lon(v, **settings))
                 for i, v in geography.crossings(self.projection, along_x, np.full(n, y0), lons, 'lon')]
        self.axes['bottom'].set_marks(marks)
        marks = [(np.interp(i, np.arange(n), along_y), geography.format_lat(v, **settings))
                 for i, v in geography.crossings(self.projection, np.full(n, x0), along_y, lats, 'lat')]
        self.axes['left'].set_marks(marks)

    # --- data ---
    def warn_once(self, message: str):
        if message not in self.warned:
            self.warned.add(message)
            logger.warning(message)

    def update_data(self, data):
        if check_for_command(data) is not None:
            return
        for track in self.tracks:
            try:
                track.add_data(data)
            except ValueError as e:
                if track.rejected == 0:
                    logger.warning(f'{track.config.name}: {e} (reported once)')
                track.rejected += 1

    update_plot = update_data       # name used by the dashboard

    def redraw_if_changed(self):
        changed = [track for track in self.tracks if track.changed]
        if changed and time.monotonic() - self._units_updated > 5:
            self._units_updated = time.monotonic()
            self.update_units()
        for track in changed:
            track.redraw(self.projection)
        new_layers = [layer for layer in self.file_layers if layer.changed]
        for layer in new_layers:
            layer.redraw()
        if new_layers:
            self.draw_file_names()
        if self.stations.update() or changed:
            self.measure.refresh()
        self.events.update()
        if time.monotonic() - self._panel_updated > 2:      # e.g. other libraries
            self._panel_updated = time.monotonic()
            self.panel.refresh()
        self.events.mark_tracks(bool(changed))
        self.update_track_colorbars()
        if changed and self.config.follow:
            self.follow_track()


class RedvyprDeviceWidget(RedvyprdevicewidgetStartonly):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.mapplot = MapPlotWidget(redvypr_device=self.device, config=self.device.custom_config)
        self.layout.addWidget(self.mapplot)
        self.device.config_changed_signal.connect(self.config_changed)

    def config_changed(self):
        self.mapplot.config = self.device.custom_config
        self.mapplot.applyConfig()

    def update_data(self, data):
        try:
            self.mapplot.update_data(data)
        except Exception:
            logger.info('Could not update data', exc_info=True)
