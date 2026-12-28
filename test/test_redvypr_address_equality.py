"""Comparison of RedvyprAddress, round trip of filters as text, and code that relies on it."""
import copy
import pickle
import types

import pytest

from redvypr.redvypr_address import RedvyprAddress as A


@pytest.mark.parametrize('a, b', [
    ('x@d:cam', "x @ d:'cam'"),
    ('@d:c and i:t', '@i:t and d:c'),
    ('@d:a or d:b', '@d:b or d:a'),
    ('@d:[a,b]', '@d:[b,a]'),
    ("['f'][1]@d:c", 'f[1]@d:c'),
    ("data['x']", 'data["x"]'),
    ('', None),
    ('@temp>5 and d:c', '@d:c and temp>5'),
])
def test_equal(a, b):
    assert A(a) == A(b)
    assert A(a).key() == A(b).key()


@pytest.mark.parametrize('a, b', [
    ('@d:cam', '@d:cam and h:ship'),       # missing is only equal to missing
    ('@d:a and i:b', '@d:a or i:b'),
    ('x@d:cam', 'y@d:cam'),
    ('x@d:cam', '@d:cam'),
    ('@i:42', "@i:'42'"),
    ('@not d:a', '@d:a'),
    ('@temp>5', '@temp>=5'),
    ('@i:~/a/', '@i:~/a/i'),
    ('@d?:', '@i?:'),
])
def test_not_equal(a, b):
    assert A(a) != A(b)
    assert A(a).key() != A(b).key()


def test_equality_with_other_types():
    assert A('@d:cam') != "@d:'cam'"
    assert A('@d:cam') is not None and A('@d:cam') != None  # noqa: E711


def test_header_address_equals_text():
    pkt = {'_redvypr': {'device': 'cam', 'packetid': 'img', 'host': {'host': 'ship'}}}
    assert A(pkt) == A('@h:ship and i:img and d:cam')


def test_copy_pickle():
    a = A('x[0]@d:cam and i:~/^a/i')
    assert a == A(str(a)) == copy.deepcopy(a) == pickle.loads(pickle.dumps(a))


def test_not_hashable():
    """An address can be changed: the text (key()) is the key of a dict, not the object."""
    a = A('@d:cam')
    with pytest.raises(TypeError):
        {a: 1}
    with pytest.raises(TypeError):
        {a}
    colors = {a.key(): 'red'}
    a.add_filter('i', 'eq', 'img')
    assert colors[A('@d:cam').key()] == 'red' and a.key() not in colors


@pytest.mark.parametrize('text, key', [
    ('', '@'),
    ('@', '@'),
    ('x', 'x'),
    ('!@d:c', "! @ d:'c'"),
    ('@i:img and d:cam', "@d:'cam' and i:'img'"),
    ("['f'][1]@d:c", "f[1] @ d:'c'"),
    ('data["x"]', "data['x']"),
    ('@temp>5 and i:t and h:s and d:c', "@d:'c' and i:'t' and h:'s' and temp > 5"),
    ('@i:[b,a] and d:c', "@d:'c' and i:['a', 'b']"),
    ('@(d:b or d:a) and i:t', "@i:'t' and (d:'a' or d:'b')"),
    ('@d:c and d:c', "@d:'c'"),
    ('@not (i:b and d:a)', "@not (d:'a' and i:'b')"),
    ('@i:~/a/mi', '@i:~/a/im'),
    ('x[::-1]@d:c', "x[::-1] @ d:'c'"),
])
def test_key(text, key):
    assert A(text).key() == key
    assert A(key).key() == key and A(key) == A(text)      # the key is an address again
    assert A(text).to_address_string() == A(A(text)).to_address_string()


def test_key_of_a_packet_has_the_order_of_its_address():
    pkt = {'_redvypr': {'host': {'host': 'ship', 'uuid': 'u1', 'addr': '1.2.3.4'}, 'sensorid': 7, 'sensor': 's',
                        'packetid': 'img', 'publisher': 'p', 'deviceid': 'A1', 'device': 'cam'}}
    assert A(pkt).key() == str(A(pkt))


def test_datadict_with_addresses():
    from redvypr.redvypr_datadict import RedvyprDatadict, RedvyprMetadata
    data = RedvyprDatadict({'a': [1, 2], 'b': 3})
    for _ in range(2):          # the second call is answered by the cache
        assert data.datakeys(A('b@d:c')) == data.datakeys([A('b')]) == ['b']
        assert data.datakeys(A('@d:c')) == [None]
        assert sorted(data.datakeys()) == ['a', 'b']
    meta = RedvyprMetadata(address={'@i:t and d:c': 1, A('x@d:c').key(): 2})
    assert meta.address == {"@i:'t' and d:'c'": 1, "x @ d:'c'": 2}
    with pytest.raises(ValueError):
        RedvyprMetadata(address={'@d:(': 1})


def test_changed_address_is_compared_anew():
    a, b = A('@d:cam'), A('@d:cam')
    assert a == b and a.key() == b.key()
    a.add_filter('i', 'eq', 'img')
    assert a != b and a == A('@d:cam and i:img')
    a.delete_filter('i')
    assert a == b
    a.add_datakey('x')
    assert a == A('x@d:cam')


def test_unhashable_filter_values():
    a, b = A('@'), A('@')
    for x in (a, b):
        x.add_filter('i', 'eq', ['a', 1])
        x.add_filter('data', 'in', ['a', 'b'])
    assert a == b and a.key() == b.key()


@pytest.mark.parametrize('pattern, hit, miss', [
    ('^a/b$', 'a/b', 'ab'),
    (r'^\d+/x$', '12/x', 'a/x'),
    (r'^a\\/b$', 'a\\/b', 'a/b'),
    ('^d:[ab]$', 'd:a', 'd:c'),
    ("^it's$", "it's", 'its'),
])
def test_regex_round_trip(pattern, hit, miss):
    a = A('@')
    a.add_filter('i', 'regex', pattern)
    b = A(str(a))
    assert b == a and str(b) == str(a)
    for x in (a, b):
        assert x.matches_packetfilter({'_redvypr': {'packetid': hit}})
        assert not x.matches_packetfilter({'_redvypr': {'packetid': miss}})


@pytest.mark.parametrize('values', [
    ['a,b', 'c]d'], ["O'B", 'x,y'], ['a"b', "c'd"], ['a\\', 'b'], ['d:x', 'i:[1]'], [1, '1', 2.5], ['', 'a'], ['solo'],
])
def test_list_round_trip(values):
    a = A('x')
    a.add_filter('i', 'in', values)
    a.add_filter('d', 'eq', 'cam')
    b = A(str(a))
    assert b == a and str(b) == str(a)
    assert b.packetid == a.packetid


@pytest.mark.parametrize('text, values', [
    ('@i:[a,b,3]', ['a', 'b', 3]),
    ("@i:[ a , 'b' ]", ['a', 'b']),
    ("@i:[O'Brien,b]", ["O'Brien", 'b']),       # bare words with a quote as before
    ("@i:[O'B,x] and d:['y',z]", ["O'B", 'x']),
])
def test_list_as_before(text, values):
    assert A(text).packetid == values


def _device(*addresses):
    from redvypr.device import RedvyprDevice
    signal = types.SimpleNamespace(count=0)
    signal.emit = lambda: setattr(signal, 'count', signal.count + 1)
    logger = types.SimpleNamespace(debug=lambda *a, **k: None, warnings=[])
    logger.warning = lambda *a, **k: logger.warnings.append(a)
    dev = types.SimpleNamespace(subscribed_addresses=[A(a) for a in addresses], logger=logger,
                                subscription_changed_signal=signal)
    return dev, lambda address: RedvyprDevice.unsubscribe_address(dev, address)


@pytest.mark.parametrize('address', ['@i:img and d:cam', A("@d:'cam' and i:'img'")])
def test_unsubscribe_by_value(address):
    dev, unsubscribe = _device('@d:other', '@d:cam and i:img')
    unsubscribe(address)
    assert dev.subscribed_addresses == [A('@d:other')]
    assert dev.subscription_changed_signal.count == 1 and not dev.logger.warnings


def test_unsubscribe_unknown_address():
    dev, unsubscribe = _device('@d:other')
    unsubscribe('@d:cam')
    assert len(dev.subscribed_addresses) == 1 and dev.logger.warnings


def test_average_buffer():
    from redvypr.utils.databuffer import DatapacketAvg
    buf = DatapacketAvg(address='temp@d:cam', avg_interval=2)

    def packet(device='cam', **data):
        return {'t': 1.0, '_redvypr': {'device': device}, **data}

    assert buf.append(packet(temp=1.0)) is None
    for wrong in (packet(device='gps', temp=9.0), packet(hum=9.0)):
        with pytest.raises(ValueError):
            buf.append(wrong)
    assert buf.append(packet(temp=2.0)) is None
    result = buf.append(packet(temp=3.0))
    assert result[buf.datakey_save] == [2.0]


def test_binary_sensor_checks_its_datastream():
    from redvypr.devices.sensors.generic_sensor.sensor_definitions import BinarySensor
    sensor = BinarySensor(name='s', regex_split=rb'\$(?P<val>[0-9.]+)\n', str_format={'val': 'float'},
                          autofindcalibration=False, datastream=A('data@d:cam'))
    packet = {'t': 1.0, 'data': b'$2.5\n', '_redvypr': {'device': 'cam'}}
    assert [p['val'] for p in sensor.datapacket_process(packet)] == [2.5]
    assert sensor.datapacket_process({**packet, '_redvypr': {'device': 'gps'}}) is None
    assert sensor.datapacket_process({'t': 1.0, 'x': 1, '_redvypr': {'device': 'cam'}}) is None
