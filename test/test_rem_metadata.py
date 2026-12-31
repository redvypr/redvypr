"""Redvypr.rem_metadata(): some keys, all entries of an address, matching addresses."""
import os

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

import pytest
from PyQt6 import QtWidgets

import redvypr

CTD, ADCP = "@d:'ctd'", "@d:'adcp'"


@pytest.fixture
def r():
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    r = redvypr.Redvypr(hostname='rem', nogui=True)
    r.add_metadata(CTD, {'location': 'Winch', 'owner': 'IOW'})
    r.add_metadata(ADCP, {'location': 'Hull'})
    yield r
    assert app is not None


def test_one_key(r):
    r.rem_metadata(CTD, metadata_keys=['owner'])
    assert r.get_metadata() == {CTD: {'location': 'Winch'}, ADCP: {'location': 'Hull'}}


@pytest.mark.parametrize('kwargs', [{}, {'metadata_keys': None}, {'metadata_keys': []}])
def test_all_entries_of_the_address(r, kwargs):
    r.rem_metadata(CTD, **kwargs)
    assert r.get_metadata() == {ADCP: {'location': 'Hull'}}


def test_unknown_address(r):
    r.rem_metadata("@d:'other'")
    assert set(r.get_metadata()) == {CTD, ADCP}


def test_matching_addresses(r):
    r.rem_metadata('@', metadata_keys=['location'], mode='matches')
    assert r.get_metadata() == {CTD: {'owner': 'IOW'}}
