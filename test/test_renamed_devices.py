"""Devices with a new module name have to be found by their old names."""
import os

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

import pytest

import redvypr.devices
from redvypr.device import RedvyprDeviceScan
from redvypr.devices.renamed_devices import RENAMED_DEVICES, resolve_device_name
from redvypr.redvypr import Redvypr


@pytest.fixture(scope='module')
def modules():
    scan = RedvyprDeviceScan(scan=False)
    scan.scan_redvypr(redvypr.devices)
    return {d['name']: d['module'] for d in scan.redvypr_devices_flat}


@pytest.mark.parametrize('old,new', RENAMED_DEVICES.items())
def test_old_names(modules, old, new):
    assert new in modules and old not in modules
    assert modules[new].display_name
    assert resolve_device_name(old) == new
    assert resolve_device_name(old.split('.')[-1]) == new


def test_current_names_unchanged(modules):
    for name in modules:
        assert resolve_device_name(name) == name
        assert resolve_device_name(name.split('.')[-1]) == name.split('.')[-1]


@pytest.mark.parametrize('old,new', RENAMED_DEVICES.items())
def test_redvypr_finds_old_names(modules, old, new):
    from types import SimpleNamespace
    scan = SimpleNamespace(redvypr_devices_flat=[{'name': n} for n in modules])
    instance = SimpleNamespace(redvypr_device_scan=scan)
    for name in (old, old.split('.')[-1]):
        assert Redvypr.get_devicemodulename_from_str(instance, name) == new
