"""
Example device that sends data: a (simulated) thermometer.

See the chapter "Writing a device" of the documentation.
"""
import random
import time

import pydantic
from PyQt6 import QtWidgets

from redvypr.device import RedvyprDeviceCustomConfig
from redvypr.metadata import add_metadata2datapacket
from redvypr.redvypr_datadict import (check_for_command,
                                       create_redvypr_dict)
from redvypr.widgets.standard_device_widgets import (
    RedvyprdevicewidgetSimple)

redvypr_devicemodule = True     # redvypr uses this module


# [config]
class DeviceBaseConfig(pydantic.BaseModel):
    publishes: bool = True          # the device sends data
    subscribes: bool = False        # the device does not receive data
    description: str = 'Example: a simulated thermometer'


class DeviceCustomConfig(RedvyprDeviceCustomConfig):
    interval: float = pydantic.Field(
        default=1.0, gt=0, description='Time between two measurements [s]')
    offset: float = pydantic.Field(
        default=0.0, description='Is added to the temperature [degC]')


# [start]
def read_temperature():
    """Replace this by the code that reads your sensor."""
    return 20 + random.random()


def start(device_info, config=None, dataqueue=None,
          datainqueue=None, statusqueue=None):
    config = DeviceCustomConfig.model_validate(config)
    name = device_info['device']
    thread_uuid = device_info['thread_uuid']
    # Metadata are sent once
    dataqueue.put(add_metadata2datapacket(
        {}, address=f'temp @ d:{name!r}',
        metadict={'unit': 'degC', 'description': 'Air temperature'}))
    t_next = time.time()
    while True:
        # Commands of redvypr arrive in the datainqueue
        while not datainqueue.empty():
            data = datainqueue.get()
            if check_for_command(data, thread_uuid=thread_uuid) == 'stop':
                return

        if time.time() >= t_next:
            t_next += config.interval
            packet = create_redvypr_dict(device=name, packetid='temperature')
            packet['temp'] = read_temperature() + config.offset
            dataqueue.put(packet)

        time.sleep(0.05)


# [widget]
class RedvyprDeviceWidget(RedvyprdevicewidgetSimple):
    """The standard widget (start, configure, ...) and the last temperature."""
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.label = QtWidgets.QLabel('No data yet')
        self.layout.addWidget(self.label)
        self.device.new_data.connect(self.show_data)

    def show_data(self, packets):
        for packet in packets:
            if 'temp' in packet:
                self.label.setText('{:.2f} degC'.format(packet['temp']))
