"""Filter "d:=cam" (the packet must have the entry) and RedvyprAddress.is_exact."""
import copy
import pickle

import pytest

from redvypr.redvypr_address import FilterNoMatch, RedvyprAddress as A

CAM = {'x': 1, '_redvypr': {'device': 'cam', 'packetid': 5}}
GPS = {'x': 1, '_redvypr': {'device': 'gps', 'packetid': 5}}
MISSING = {'x': 1, '_redvypr': {'packetid': 5}}


@pytest.mark.parametrize('text, cam, gps, missing', [
    ('@d:cam', True, False, True),                  # as before
    ('@d:=cam', True, False, False),
    ("@d:='cam'", True, False, False),
    ('@not d:cam', False, True, False),             # as before
    ('@not d:=cam', False, True, True),
    ('@d:[cam,x]', True, False, True),              # as before
    ('@d:=[cam,x]', True, False, False),
    ("@d:=['cam', 'a]b']", True, False, False),
    ('@d:=cam and i:=5', True, False, False),
    ('@d:=cam or i:=5', True, True, True),
    ('@(d:=cam or d:=x) and i:5', True, False, False),
    ('@di:=7', False, False, False),
    ('@d:~/^c/', True, False, False),               # a regular expression always needs the entry
    ('@d:=~/^c/', True, False, False),
    ('@d?: and d:cam', True, False, False),         # the long form
])
def test_packets(text, cam, gps, missing):
    a = A(text)
    for packet, expected in ((CAM, cam), (GPS, gps), (MISSING, missing)):
        assert a.matches_packetfilter(packet) is expected
        assert a.matches(packet) is expected
        if expected:
            assert a(packet) == packet
        else:
            assert a(packet, strict=False) is None
            with pytest.raises(FilterNoMatch):
                a(packet)


def test_soft_missing_does_not_change_it():
    assert not A('@d:=cam').matches_packetfilter(MISSING, soft_missing=True)
    assert not A('@d:cam').matches_packetfilter(MISSING, soft_missing=False)


@pytest.mark.parametrize('text', ['@d:cam', '@d:=cam', '@d:=[cam,x]', '@d:=cam and i:=5'])
def test_an_entry_missing_in_an_address_is_unknown(text):
    a = A(text)
    for other, expected in ((A('@h:ship'), True), (A('@d:cam'), True), (A('@d:gps'), False)):
        assert a.matches(other) is expected
        assert a.matches_packetfilter(other) is expected
        assert (a(other, strict=False) is not None) is expected
    assert (a('@h:ship', strict=False) is not None) is True


@pytest.mark.parametrize('text, key', [
    ('x@d:=cam', "x @ d:='cam'"),
    ('@i:=42 and d:=[b,a]', "@d:=['a', 'b'] and i:=42"),
    ('@d:=cam and i:5', "@d:='cam' and i:5"),
    ('@d:=~/a/', '@d:~/a/'),
    ("@d:='=x'", "@d:='=x'"),
    ("@d:'=x'", "@d:'=x'"),
])
def test_text(text, key):
    a = A(text)
    assert a.key() == key and A(key) == a
    assert A(a.to_address_string()) == a == copy.deepcopy(a) == pickle.loads(pickle.dumps(a))


def test_other_methods():
    a = A('x@d:=cam and i:5')
    assert a != A('x@d:cam and i:5')
    assert a.device == 'cam' and a.to_address_string('d') == "@d:='cam'"
    assert a.to_redvypr_dict() == A('x@d:cam and i:5').to_redvypr_dict()
    a.delete_filter('d')
    assert a == A('x@i:5')
    a.add_filter('d', 'eq', 'cam', must_exist=True)
    a.add_filter('s', 'in', ['a', 'b'], must_exist=True)
    assert a == A('x@i:5 and d:=cam and s:=[a,b]')
    for args in (('d', 'regex', 'a'), ('d', 'exists'), ('temp', 'eq', 5)):
        with pytest.raises(ValueError):
            A('@').add_filter(*args, must_exist=True)


@pytest.mark.parametrize('text', ['@d:=', '@d:= cam', '@d:==cam'])
def test_errors(text):
    with pytest.raises(ValueError, match='='):
        A(text)


@pytest.mark.parametrize('text', [
    'temp', 'temp[0]', "data['x'][-1]@d:cam", '@d:cam', '@d:cam and i:42', "x @ h:'ship' and d:'cam' and i:'img'",
    '@(d:cam and i:5) and h:s', '@d:cam and d:cam',
])
def test_exact(text):
    assert A(text).is_exact


@pytest.mark.parametrize('text', [
    '', '@', '@d:cam or i:5', '@not d:cam', '@d:[a,b]', '@d:[a]', '@d:~/a/', '@d:=cam', '@d?:', '@temp>5', '@temp==5',
    '@d:cam and temp>5', '@d:a and d:b', '!@d:cam', 'x[::2]@d:cam', 'x+1@d:cam', '@d:cam and (i:1 or i:2)',
])
def test_not_exact(text):
    assert not A(text).is_exact


def test_packet_address_is_exact():
    assert A(CAM).is_exact and A.of_packet(CAM).is_exact
    assert not A({'_redvypr': {'packetid': ['a']}}).is_exact
