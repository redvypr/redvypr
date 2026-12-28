"""
Example device that receives data, processes them and sends the result: mean of N values.

See the chapter "Writing a device" of the documentation.
"""
import pydantic

from redvypr.device import RedvyprDeviceCustomConfig
from redvypr.redvypr_address import RedvyprAddress
from redvypr.redvypr_datadict import check_for_command, create_redvypr_dict

redvypr_devicemodule = True


class DeviceBaseConfig(pydantic.BaseModel):
    publishes: bool = True
    subscribes: bool = True
    description: str = 'Example: mean value of a datastream'


class DeviceCustomConfig(RedvyprDeviceCustomConfig):
    datastream: RedvyprAddress = pydantic.Field(
        default=RedvyprAddress('temp @ d:thermometer'),
        description='The values to be averaged')
    num: int = pydantic.Field(default=5, gt=0, description='Number of values')


# [start]
def start(device_info, config=None, dataqueue=None,
          datainqueue=None, statusqueue=None):
    config = DeviceCustomConfig.model_validate(config)
    name = device_info['device']
    thread_uuid = device_info['thread_uuid']
    values = []
    while True:
        data = datainqueue.get()    # waits for the next packet
        if check_for_command(data, thread_uuid=thread_uuid) == 'stop':
            return

        if config.datastream.matches(data):     # the data are in the packet
            values.append(config.datastream(data))
            if len(values) == config.num:
                packet = create_redvypr_dict(device=name, packetid='mean')
                packet['mean'] = sum(values) / len(values)
                packet['num'] = len(values)
                dataqueue.put(packet)
                values = []
