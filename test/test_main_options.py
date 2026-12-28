"""Options of --add_device and the autostart in a saved configuration."""
import sys

import pytest
import yaml
from PyQt6 import QtWidgets

import redvypr
import redvypr.redvypr_main as redvypr_main


class Stop(Exception):
    pass


def device_config(monkeypatch, options):
    """The configuration of the device given by the command line."""
    configs = []

    def merge(config):
        configs.extend(config)
        raise Stop
    monkeypatch.setattr(redvypr_main, 'merge_configuration', merge)
    monkeypatch.setattr(sys, 'argv', ['redvypr', '-ng', '-a', 'test_device,' + options])
    with pytest.raises(Stop):
        redvypr_main.redvypr_main()
    return configs[-1].devices[0]


@pytest.mark.parametrize('option, address', [
    ('subscribe:@', '@'),
    ('subscribe:@d:cam', '@d:cam'),
    ('subscribe:temp @ d:cam and i:x', 'temp @ d:cam and i:x'),
    ("subscribe:'@d:[a,b]'", '@d:[a,b]'),
    ("subscribe:@d:'cam'", "@d:'cam'"),
])
def test_subscribe(monkeypatch, option, address):
    device = device_config(monkeypatch, 's,' + option + ',delay_s:0.4')
    assert device.subscriptions == [address]
    assert device.base_config.autostart
    assert device.custom_config.delay_s == 0.4


def test_loglevel(monkeypatch):
    assert device_config(monkeypatch, 'loglevel:debug').base_config.loglevel == 'DEBUG'
    assert device_config(monkeypatch, 'loglevel:nonsense').base_config.loglevel == 'INFO'


def test_autostart(tmp_path):
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    r = redvypr.Redvypr(hostname='test')
    r.add_device('redvypr.devices.test.test_device', base_config={'autostart': False})
    fname = str(tmp_path / 'config.yaml')

    def saved(**kwargs):
        r.save_config(fname=fname, **kwargs)
        with open(fname) as f:
            return yaml.safe_load(f)['devices'][0]['base_config']['autostart']
    assert saved() is False
    assert saved(autostart=True) is True
    assert saved(autostart=True, set_loglevel='INFO') is True
    r.devices[0]['device'].device_parameter.autostart = True
    assert saved() is True              # kept
    assert saved(autostart=False) is False
