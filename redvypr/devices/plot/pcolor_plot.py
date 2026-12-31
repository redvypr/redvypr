"""
Color plot of a datastream with one dimensional data (channels, e.g. a spectrum) over time:
time on the x-axis, channel index on the y-axis.
"""
import collections
import logging
import typing

import numpy as np
import pydantic
import pyqtgraph
from PyQt6 import QtCore, QtWidgets

from redvypr.device import device_start_standard
from redvypr.devices.plot.subscriptions import PlotSubscriptions
from redvypr.redvypr_address import RedvyprAddress
from redvypr.redvypr_datadict import RedvyprDatadict, check_for_command
from redvypr.widgets.standard_device_widgets import RedvyprdevicewidgetStartonly

redvypr_devicemodule = True
display_name = 'Pcolor plot'  # shown in "Add Device"

logger = logging.getLogger('redvypr.device.pcolor_plot')
logger.setLevel(logging.INFO)

COLORMAPS = ['viridis', 'plasma', 'inferno', 'magma', 'cividis', 'turbo', 'CET-L1', 'CET-D1']


class ConfigPcolorPlot(pydantic.BaseModel):
    location: list = pydantic.Field(default=[])
    type: typing.Literal['PcolorPlot'] = pydantic.Field(default='PcolorPlot')
    buffersize: int = pydantic.Field(default=200, ge=2, description='Number of time steps shown')
    dt_update: float = pydantic.Field(default=0.25, description='Update time of the plot [s]')
    datastream: RedvyprAddress = pydantic.Field(default=RedvyprAddress(''))
    datastreamformat: str = pydantic.Field(default='k,i,d,h', description='The string format of the datastream')
    colormap: str = pydantic.Field(default='viridis', description='Name of the pyqtgraph color map')
    collevel_auto: bool = pydantic.Field(default=True, description='If true colorlevels will be set automatically')
    collevel_min: typing.Optional[float] = pydantic.Field(default=None, description='Minimum color level')
    collevel_max: typing.Optional[float] = pydantic.Field(default=None, description='Maximum color level')


class DeviceBaseConfig(pydantic.BaseModel):
    publishes: bool = False
    subscribes: bool = True
    description: str = 'Color plot of channel data over time'
    gui_icon: str = 'ph.chart-line-fill'


class DeviceCustomConfig(ConfigPcolorPlot):
    pass


# Use the standard start function as the start function
start = device_start_standard


def time_edges(t) -> np.ndarray:
    """Borders of the columns: half way between the times."""
    t = np.asarray(t, dtype=float)
    if len(t) == 1:
        return np.array([t[0] - 0.5, t[0] + 0.5])
    middle = (t[1:] + t[:-1]) / 2
    return np.concatenate(([2 * t[0] - middle[0]], middle, [2 * t[-1] - middle[-1]]))


class PcolorPlotWidget(QtWidgets.QWidget):
    def __init__(self, config=None, redvypr_device=None):
        super().__init__()
        self.config = config if config is not None else ConfigPcolorPlot()
        self.device = redvypr_device
        self.redvypr = None if redvypr_device is None else redvypr_device.redvypr
        self._subscriptions = PlotSubscriptions(redvypr_device)
        self.buffer = collections.deque()       # (time, 1d array), oldest first
        self.warned = set()
        self._changed = False
        self._datastream = None
        self.layout = QtWidgets.QVBoxLayout(self)
        self.create_widgets()
        self.redraw_timer = QtCore.QTimer(self)
        self.redraw_timer.timeout.connect(self.redraw_if_changed)
        self.applyConfig()

    def create_widgets(self):
        self.graphiclayout = pyqtgraph.GraphicsLayoutWidget()
        self.plotwidget = self.graphiclayout.addPlot()
        self.plotwidget.setAxisItems({'bottom': pyqtgraph.DateAxisItem(orientation='bottom', utcOffset=0)})
        self.plotwidget.setLabel('left', 'Channel')
        self.mesh = pyqtgraph.PColorMeshItem()
        self.mesh.setVisible(False)
        self.plotwidget.addItem(self.mesh)
        self.colorbar = pyqtgraph.ColorBarItem(rounding=0.001, colorMapMenu=False)
        self.colorbar.setImageItem(self.mesh)
        self.colorbar.sigLevelsChangeFinished.connect(self.levels_dragged)
        self.graphiclayout.addItem(self.colorbar)
        self.layout.addWidget(self.graphiclayout)

        menu = self.plotwidget.vb.menu
        menu.clear()
        menu.addAction('Datastream ...').triggered.connect(self.datastream_dialog)
        levels = menu.addMenu('Color levels')
        self.auto_action = levels.addAction('Automatic')
        self.auto_action.setCheckable(True)
        self.auto_action.triggered.connect(self.set_auto_levels)
        levels.addAction('Fixed ...').triggered.connect(self.levels_dialog)
        colormaps = menu.addMenu('Colormap')
        self.colormap_actions = {}
        for name in COLORMAPS:
            action = colormaps.addAction(name)
            action.setCheckable(True)
            action.triggered.connect(lambda _c=False, name=name: self.set_colormap(name))
            self.colormap_actions[name] = action
        menu.addAction('Buffer size ...').triggered.connect(self.buffersize_dialog)
        menu.addAction('Clear buffer').triggered.connect(self.clear_buffer)
        menu.addAction('All settings ...').triggered.connect(self.settings_dialog)

    # --- configuration ---
    def applyConfig(self):
        address = self.config.datastream
        if self._datastream != str(address):
            self._datastream = str(address)
            self.buffer.clear()
            self.warned = set()
        self._subscriptions.set([address] if address.datakey else [])
        title = address.to_address_string(self.config.datastreamformat) if address.datakey else \
            'Right click: choose a datastream'
        self.plotwidget.setTitle(title)
        self.set_colormap(self.config.colormap)
        self.auto_action.setChecked(self.config.collevel_auto)
        while len(self.buffer) > self.config.buffersize:
            self.buffer.popleft()
        self.redraw_timer.start(max(50, int(self.config.dt_update * 1000)))
        self.redraw()

    def unsubscribe(self):
        """Removes the subscriptions of this plot (it is closed)."""
        self.redraw_timer.stop()
        self._subscriptions.clear()

    def set_datastream(self, address):
        self.config.datastream = RedvyprAddress(address)
        self.applyConfig()

    def set_colormap(self, name: str):
        try:
            colormap = pyqtgraph.colormap.get(name)
        except Exception:
            logger.warning(f'Unknown colormap {name}')
            return
        self.config.colormap = name
        self.colorbar.setColorMap(colormap)
        for key, action in self.colormap_actions.items():
            action.setChecked(key == name)

    def set_levels(self, low: float, high: float):
        self.config.collevel_auto = False
        self.config.collevel_min, self.config.collevel_max = sorted((float(low), float(high)))
        self.auto_action.setChecked(False)
        self.redraw()

    def set_auto_levels(self, auto: bool = True):
        self.config.collevel_auto = bool(auto)
        if not auto:        # keep what is shown now
            self.set_levels(*self.colorbar.levels())
        self.auto_action.setChecked(self.config.collevel_auto)
        self.redraw()

    def levels_dragged(self):
        self.set_levels(*self.colorbar.levels())

    def datastream_dialog(self):
        from redvypr.widgets.redvypr_address_widget import RedvyprAddressWidget
        self.address_widget = RedvyprAddressWidget(redvypr=self.redvypr, device=self.device)
        self.address_widget.setWindowTitle('Datastream of the color plot')
        self.address_widget.apply.connect(lambda d: self.set_datastream(d['datastream_address']))
        self.address_widget.show()

    def levels_dialog(self):
        low, high = self.colorbar.levels()
        text, ok = QtWidgets.QInputDialog.getText(self, 'Color levels', 'Minimum, maximum',
                                                  text=f'{low:g}, {high:g}')
        if ok:
            try:
                self.set_levels(*(float(v) for v in text.split(',')))
            except (ValueError, TypeError):
                logger.warning(f'Color levels have to be two numbers: {text}')

    def buffersize_dialog(self):
        size, ok = QtWidgets.QInputDialog.getInt(self, 'Buffer', 'Number of time steps shown',
                                                 self.config.buffersize, 2, 100000)
        if ok:
            self.config.buffersize = size
            self.applyConfig()

    def settings_dialog(self):
        from redvypr.widgets.pydantic_config_widget import pydanticConfigWidget
        self.config_widget = pydanticConfigWidget(self.config, configname='color plot', redvypr=self.redvypr)
        self.config_widget.config_changed_flag.connect(self.applyConfig)
        self.config_widget.show()

    # --- data ---
    def warn_once(self, message: str):
        if message not in self.warned:
            self.warned.add(message)
            logger.warning(f'{self.config.datastream}: {message}')

    def update_data(self, data):
        address = self.config.datastream
        if not address.datakey or check_for_command(data) is not None or not address.matches_packetfilter(data):
            return
        rdata = RedvyprDatadict(data)
        try:
            value = rdata[address]
        except (KeyError, IndexError, TypeError):
            return
        if value is None:
            return
        try:
            values = np.atleast_1d(np.asarray(value, dtype=float))
        except (ValueError, TypeError):
            self.warn_once('not numbers, not shown')
            return
        if values.ndim != 1 or len(values) == 0:
            self.warn_once(f'data of shape {values.shape} is not one row of channels, not shown')
            return
        t = data.get('t')
        if not isinstance(t, (int, float)):
            t = data['_redvypr']['t']
        if self.buffer and len(self.buffer[-1][1]) != len(values):
            logger.info(f'{address}: number of channels changed to {len(values)}, buffer restarted')
            self.buffer.clear()
        self.buffer.append((float(t), values))
        while len(self.buffer) > self.config.buffersize:
            self.buffer.popleft()
        self._changed = True

    def clear_buffer(self):
        self.buffer.clear()
        self.redraw()

    def redraw_if_changed(self):
        if self._changed:
            self.redraw()

    def redraw(self):
        self._changed = False
        if not self.buffer:
            self.mesh.setVisible(False)
            return
        rows = sorted(self.buffer, key=lambda entry: entry[0])
        t = [entry[0] for entry in rows]
        z = np.asarray([entry[1] for entry in rows])        # time x channel
        finite = z[np.isfinite(z)]
        if len(finite) == 0:
            self.mesh.setVisible(False)
            return
        if self.config.collevel_auto or self.config.collevel_min is None or self.config.collevel_max is None:
            low, high = float(finite.min()), float(finite.max())
        else:
            low, high = self.config.collevel_min, self.config.collevel_max
        if high <= low:
            low, high = low - 0.5, high + 0.5
        x = np.tile(time_edges(t)[:, None], (1, z.shape[1] + 1))
        y = np.tile(np.arange(z.shape[1] + 1) - 0.5, (len(t) + 1, 1))
        self.mesh.setData(x, y, z, autoLevels=False)
        self.colorbar.setLevels((low, high))
        self.mesh.setVisible(True)


class RedvyprDeviceWidget(RedvyprdevicewidgetStartonly):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.pcolorplot = PcolorPlotWidget(redvypr_device=self.device, config=self.device.custom_config)
        self.layout.addWidget(self.pcolorplot)
        self.device.config_changed_signal.connect(self.config_changed)

    def config_changed(self):
        self.pcolorplot.config = self.device.custom_config
        self.pcolorplot.applyConfig()

    def update_data(self, data):
        try:
            self.pcolorplot.update_data(data)
        except Exception:
            logger.info('Could not update data', exc_info=True)
