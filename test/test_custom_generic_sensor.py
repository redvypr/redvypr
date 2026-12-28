"""A binary sensor that is defined by the user: a regular expression splits the raw data."""
import time

import redvypr
from redvypr import RedvyprAddress
from redvypr.devices.sensors.generic_sensor.sensor_definitions import BinarySensor
from redvypr.redvypr_datadict import create_redvypr_dict

# HF (Heatflow)
HF_test = b'$FC0FE7FFFE1567E3,HF,00054411.3125,13603,0.000037,2780.217,2786.642,2774.316\n'
HF_split = rb'\$(?P<MAC>.+),HF,(?P<counter>[0-9.]+),(?P<np>[0-9]+),(?P<HF_V>[-,\+]*[0-9.]+),(?P<NTC_R>.*)\n'


def raw_packet(data):
    packet = create_redvypr_dict(device='rawdata', hostinfo=redvypr.create_hostinfo(hostname='test'))
    packet['data'] = data
    packet['t'] = time.time()
    return packet


def test_custom_sensor():
    sensor = BinarySensor(
        name='HF', regex_split=HF_split, datastream=RedvyprAddress('data'), packetid_format='HF_{MAC}',
        str_format={'MAC': 'str', 'counter': 'float', 'np': 'int', 'HF_V': 'float', 'NTC_R': 'array'},
        datakey_metadata={'HF_V': {'unit': 'Volt'}})
    packets = sensor.datapacket_process(raw_packet(HF_test))
    assert len(packets) == 1
    packet = packets[0]
    assert packet['MAC'] == 'FC0FE7FFFE1567E3' and packet['np'] == 13603
    assert packet['counter'] == 54411.3125 and packet['HF_V'] == 0.000037
    assert list(packet['NTC_R']) == [2780.217, 2786.642, 2774.316]
    address = RedvyprAddress(packet)
    assert address.device == 'HF' and address.packetid == 'HF_FC0FE7FFFE1567E3'


def test_other_data_is_ignored():
    sensor = BinarySensor(name='HF', regex_split=HF_split, datastream=RedvyprAddress('data'))
    assert not sensor.datapacket_process(raw_packet(b'something else\n'))
