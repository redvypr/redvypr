"""The device datafilter sends averages until it is stopped."""
import queue
import threading

import pytest

from redvypr.devices.processing import datafilter
from redvypr.redvypr_address import RedvyprAddress
from redvypr.redvypr_datadict import commandpacket
from redvypr.utils.databuffer import DatapacketAvg


def test_datafilter():
    assert datafilter.DeviceBaseConfig().subscribes
    config = datafilter.DeviceCustomConfig(filters=[
        datafilter.AverageFilterConfig(datastream='temp @ d:cam', avg_interval=2)])
    datain, dataout = queue.Queue(), queue.Queue()
    for i in range(6):
        datain.put({'t': float(i), 'temp': float(i), '_redvypr': {'device': 'cam', 'packetid': 'cam'}})
    datain.put(commandpacket(command='stop', device_uuid='', thread_uuid='x'))
    thread = threading.Thread(target=datafilter.start, daemon=True,
                              args=({'thread_uuid': 'x'}, config.model_dump(), dataout, datain, None))
    thread.start()
    thread.join(10)
    assert not thread.is_alive()
    packets = [dataout.get() for _ in range(dataout.qsize())]
    assert [RedvyprAddress('temp_avg_n2')(p) for p in packets] == [[1.0], [2.0], [3.0], [4.0]]


@pytest.mark.parametrize('datakey, interval, name', [
    ('temp', 10, 'temp_avg_n10'), ('temp', 2.5, 'temp_avg_n2_5'), ("data['a'][0]", 3, 'data_a_0_avg_n3')])
def test_datakeys(datakey, interval, name):
    avg = DatapacketAvg(address=datakey + ' @ d:cam', avg_interval=interval)
    assert avg.datakey_save == name
    assert all(a.datakey for a in avg.get_return_addresses().values())
