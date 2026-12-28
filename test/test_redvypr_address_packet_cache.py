"""Shared addresses of packets (RedvyprAddress.of_packet()) and the distribution of packets."""
import copy
import logging
import pickle
import queue
import types

import pytest

from redvypr import packet_statistic
from redvypr.redvypr import send_packets_to_devices
from redvypr.redvypr_address import RedvyprAddress as A

HOST = {'host': 'ship', 'uuid': 'u1', 'addr': '1.2.3.4'}


def packet(device='cam', packetid='img', tag=1, **header):
    return {'x': 1, '_redvypr': {'device': device, 'packetid': packetid, 'host': dict(HOST),
                                 'tag': {'u1': tag}, **header}}


def test_same_header_same_object():
    a = A.of_packet(packet())
    assert a is A.of_packet({**packet(), 'y': 5}) and a == A(packet()) and str(a) == str(A(packet()))


@pytest.mark.parametrize('entry', ['device', 'deviceid', 'publisher', 'packetid', 'sensor', 'sensorid'])
def test_every_entry_counts(entry):
    a, b = packet(**{entry: 'a'}), packet(**{entry: 'b'})
    assert [str(A.of_packet(p)) for p in (a, b)] == [str(A(p)) for p in (a, b)]
    assert A.of_packet(a) != A.of_packet(b)


@pytest.mark.parametrize('part', ['host', 'localhost'])
@pytest.mark.parametrize('entry', ['host', 'uuid', 'addr'])
def test_every_host_entry_counts(part, entry):
    a, b = packet(), packet()
    a['_redvypr'][part] = {**HOST, entry: 'a'}
    b['_redvypr'][part] = {**HOST, entry: 'b'}
    assert [str(A.of_packet(p)) for p in (a, b)] == [str(A(p)) for p in (a, b)]
    assert A.of_packet(a) != A.of_packet(b)


def test_changed_header_gives_new_address():
    p = packet()
    A.of_packet(p)
    p['_redvypr']['packetid'] = 'other'
    p['_redvypr']['host']['host'] = 'land'
    assert str(A.of_packet(p)) == str(A(p)) and A.of_packet(p).host == 'land'


def test_equal_values_of_different_type():
    for value in (1, 1.0, True, '1'):
        assert str(A.of_packet(packet(packetid=value))) == str(A(packet(packetid=value)))


@pytest.mark.parametrize('p', [
    {}, {'x': 1}, {'_redvypr': None}, {'_redvypr': {}}, {'_redvypr': {'host': None, 'device': ''}},
    packet(packetid=['a', 'b']), {'_redvypr': {'device': 'd', 'host': 'text'}},
])
def test_unusual_headers(p):
    assert str(A.of_packet(p)) == str(A(p))


def test_shared_address_is_locked():
    a = A.of_packet(packet())
    text = str(a)
    for change in (lambda: a.add_filter('i', 'eq', 'x'), lambda: a.delete_filter('d'),
                   lambda: a.add_datakey('x'), lambda: a.delete_datakey()):
        with pytest.raises(TypeError, match='shared'):
            change()
    assert str(a) == text


def test_copies_can_be_changed():
    a = A.of_packet(packet())
    for b in (A(a), copy.copy(a), copy.deepcopy(a), pickle.loads(pickle.dumps(a)), A(a, packetid='new')):
        b.add_datakey('y')
        b.delete_filter('d')
        assert b.device is None and b.datakey == 'y'
    assert a.device == 'cam' and a.datakey is None and a.packetid == 'img'


def test_cached_datakeys_are_independent():
    a, b = A("data['x'][0]@d:a"), A("data['x'][0]@d:b")
    a.add_datakey('y')
    assert b({'data': {'x': [7]}, '_redvypr': {}}) == 7 and a({'y': 3}) == 3
    for _ in range(2):
        with pytest.raises(ValueError):
            A('a b')


def device(name, *subscriptions, size=100):
    return {'device': types.SimpleNamespace(name=name, subscribed_addresses=[A(s) for s in subscriptions],
                                            datainqueue=queue.Queue(size)),
            'statistics': packet_statistic.create_data_statistic_dict()}


def test_distribution():
    sender, cam, both, none = (device('cam', '@'), device('a', '@d:cam'), device('b', '@d:gps', '@d:cam', '@'),
                               device('c', '@d:other'))
    full = device('full', '@d:cam', size=1)
    packets = [packet(), packet('gps'), packet(tag=2), packet(packetid='raw')]
    send_packets_to_devices(sender, [sender, cam, both, none, full], packets, logging.getLogger('test'), HOST)

    def received(dev):
        return list(dev['device'].datainqueue.queue)

    assert received(sender) == [] and received(none) == []
    assert received(cam) == [packets[0], packets[3]]
    assert received(both) == [packets[0], packets[1], packets[3]]        # once each, recirculated one not
    assert received(both)[0] is packets[0]
    assert received(full) == [packets[0]] and full['statistics']['packets_dropped'] == 1
    assert both['statistics']['packets_received'] == 3
    assert both['statistics']['packets'] == {str(A(p)): {'received': 1, 'published': 0}
                                             for p in (packets[0], packets[1], packets[3])}
