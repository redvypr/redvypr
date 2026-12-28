"""Comparisons of the packet content ("temp > 5") need the value in the packet."""
import pytest

from redvypr.redvypr_address import RedvyprAddress as A
from redvypr.redvypr_datadict import RedvyprDatadict


def packet(**data):
    return {**data, '_redvypr': {'device': 'cam', 'packetid': 'i'}}


# text, packets that match, packets that do not match
CASES = [
    ('@temp>5', [dict(temp=6)], [dict(temp=5), dict(), dict(hum=9)]),
    ('@temp!=5', [dict(temp=6)], [dict(temp=5), dict()]),
    ('@temp==5 and d:cam', [dict(temp=5)], [dict()]),
    ('@temp>5 or d:cam', [dict(temp=6), dict()], []),
    ('@temp>5 or d:gps', [dict(temp=6)], [dict()]),
    ('@1<temp<5', [dict(temp=2)], [dict(temp=7), dict()]),
    ('@5<temp', [dict(temp=6)], [dict()]),
    ('@temp>limit', [dict(temp=6, limit=5)], [dict(temp=6), dict(limit=5), dict()]),
    ("@p['x']>5", [dict(p={'x': 6})], [dict(p={}), dict(p={'y': 6}), dict(p=3), dict()]),
    ('@p[1]>5', [dict(p=[1, 6])], [dict(p=[1]), dict()]),
    ('@temp in [1,2]', [dict(temp=1)], [dict(temp=3), dict()]),
    ('@temp not in [1,2]', [dict(temp=3)], [dict(temp=1), dict()]),
    ('@flag', [dict(flag=1)], [dict(flag=0), dict()]),
    ('@temp*2>5', [dict(temp=3)], [dict(temp=2), dict()]),                  # calculations
    ("@p['x']*2>5", [dict(p={'x': 3})], [dict(p={}), dict()]),
    ('@td>=dt(2000-01-01)', [], [dict()]),
    ('@temp>5 or not temp?:', [dict(temp=6), dict()], [dict(temp=5)]),      # "may be missing"
    ('@not temp>5', [dict(temp=5), dict()], [dict(temp=6)]),                # as "not d:=cam"
]


@pytest.mark.parametrize('kind', [dict, RedvyprDatadict])
@pytest.mark.parametrize('text, hits, misses', CASES)
def test_packets(text, hits, misses, kind):
    a = A(text)
    for data, expected in [(d, True) for d in hits] + [(d, False) for d in misses]:
        p = kind(packet(**data))
        for soft in (True, False):
            assert a.matches_packetfilter(p, soft_missing=soft) is expected, data
            assert a.matches(p, soft_missing=soft) is expected, data
        assert (a(p, strict=False) is not None) is expected, data


def test_metadata_is_still_soft():
    p = {'temp': 6, '_redvypr': {}}
    assert A('@d:cam').matches(p) and A('@temp>5 and d:cam').matches(p)
    assert not A('@temp>5 and d:=cam').matches(p)


@pytest.mark.parametrize('text', ['@temp>5', '@temp>5 and d:cam', '@temp*2>5', '@flag', "@p['x']>5"])
def test_an_address_without_the_value_is_unknown(text):
    """E.g. the subscribed devices: the address of a device does not know the data."""
    for other in ('@d:cam', '@h:ship', 'hum@d:cam'):
        assert A(text).matches(A(other)) and A(text).matches_packetfilter(A(other))
        assert A(text)(A(other), strict=False) is not None


def test_values_that_can_not_be_compared():
    """As before: the condition does not count, the value exists."""
    assert A('@temp>5').matches(packet(temp='text')) and A('@temp>5').matches(packet(temp=[1, 2]))


def test_soft_missing_false_with_not():
    """matches() uses soft_missing for the whole test."""
    p = {'x': 1, '_redvypr': {}}
    assert A('@not d:cam').matches(p, soft_missing=False) and not A('@not d:cam').matches(p)


def test_datakey_missing_in_a_datadict():
    p = packet(a=1)
    for q in (p, RedvyprDatadict(p)):
        assert A('a@d:cam').matches(q) and not A('b@d:cam').matches(q)
    assert A('b')(RedvyprDatadict(p)) is None           # access to the data: as before
