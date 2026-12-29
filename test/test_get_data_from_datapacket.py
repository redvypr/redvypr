"""Retrieving data and datakeys from a datapacket that redvypr has received."""
import time

import pytest

import redvypr
from redvypr import RedvyprAddress
from redvypr.packet_statistic import treat_datadict
from redvypr.redvypr_datadict import RedvyprDatadict


@pytest.fixture
def datapacket():
    data = {'t1': 3, 'somestring': 'Hello World', 'somelist': [1, 2, 5, 7],
            'somedict': {'test': 'ok', 'number': 3.0}}
    hostinfo = redvypr.create_hostinfo(hostname='someredvypr')
    treat_datadict(data, 'somedevice', hostinfo, 0, time.time(), 'somedevicemodulename')
    return RedvyprDatadict(data)


def test_data_by_key_and_address(datapacket):
    assert datapacket['t1'] == 3
    assert datapacket["somedict['test']"] == 'ok'
    assert datapacket[RedvyprAddress('somelist[2]')] == 5


def test_datakeys_expanded_list(datapacket):
    """The entries can be used as index of the datapacket."""
    keys = datapacket.datakeys(datakeys=RedvyprAddress('somedict'), expand=True, return_type='list')
    assert keys == ["somedict['test']", "somedict['number']"]


def is_packet_entry(entry):
    """The entry '' of the packet: its address and type."""
    return RedvyprAddress(entry[0]).device == 'somedevice' and entry[1] is dict


def test_datakeys_expanded_dict(datapacket):
    """The entry '' of a container describes the container itself."""
    keys = dict(datapacket.datakeys(datakeys=RedvyprAddress('somedict'), expand=True))
    assert is_packet_entry(keys.pop(''))
    assert keys == {'somedict': {'': ('somedict', dict),
                                 'test': ("somedict['test']", str),
                                 'number': ("somedict['number']", float)}}


def test_datakeys_of_one_value(datapacket):
    assert datapacket.datakeys(datakeys='somedict', expand=False) == ['somedict']
    keys = dict(datapacket.datakeys(datakeys='t1', expand=True))
    assert is_packet_entry(keys.pop(''))
    assert keys == {'t1': ('t1', int)}
