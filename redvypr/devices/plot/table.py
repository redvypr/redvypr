"""A table of the latest values of datastreams (see TablePlotWidget)."""
import logging

import pydantic

from redvypr.device import device_start_standard
from redvypr.devices.plot import TablePlotWidget
from redvypr.widgets.standard_device_widgets import RedvyprdevicewidgetSimple

redvypr_devicemodule = True
display_name = 'Table'  # shown in "Add Device"

logger = logging.getLogger('redvypr.device.tableplot')
logger.setLevel(logging.INFO)


class DeviceBaseConfig(pydantic.BaseModel):
    publishes: bool = False
    subscribes: bool = True
    description: str = 'Latest values of datastreams in a table'
    gui_icon: str = 'ph.table'


class DeviceCustomConfig(TablePlotWidget.ConfigTablePlot):
    pass


# Use the standard start function as the start function
start = device_start_standard


class RedvyprDeviceWidget(RedvyprdevicewidgetSimple):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.tablewidget = TablePlotWidget.TablePlotWidget(config=self.device.custom_config,
                                                           redvypr_device=self.device)
        self.layout.addWidget(self.tablewidget)
        self.device.config_changed_signal.connect(self.config_changed)

    def config_changed(self):
        self.tablewidget.config = self.device.custom_config
        self.tablewidget.apply_config()

    def update_data(self, data, force_update=False):
        try:
            self.tablewidget.update_plot(data)
        except Exception:
            logger.info('Could not update data', exc_info=True)
