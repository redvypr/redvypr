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


def instance(monkeypatch, *args):
    """The redvypr instance started by the command line."""
    created = []

    class Redvypr(redvypr.Redvypr):
        def __init__(self, *a, **k):
            super().__init__(*a, **k)
            created.append(self)
            raise Stop
    QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    monkeypatch.setattr(redvypr, 'Redvypr', Redvypr)
    monkeypatch.setattr(redvypr_main.QtCore, 'QCoreApplication', lambda argv: None)
    monkeypatch.setattr(sys, 'argv', ['redvypr', '-ng', '-hn', 'lab', *args])
    with pytest.raises(Stop):
        redvypr_main.redvypr_main()
    return created[0]


def test_metadata(monkeypatch, tmp_path):
    fname = tmp_path / 'config.yaml'
    fname.write_text("metadata:\n  '@h:lab':\n    room: A1\n  '@d:cam':\n    owner: me\n")
    r = instance(monkeypatch, '-c', str(fname), '-m', 'location:sea,lat:10.2', '-m', 'start:12:30')
    metadata = r.get_metadata('@h:lab', mode='merge')
    assert metadata['location'] == 'sea'
    assert metadata['lat'] == 10.2
    assert metadata['start'] == '12:30'
    assert metadata['room'] == 'A1'
    assert r.get_metadata('@d:cam', mode='merge')['owner'] == 'me'


def test_metadata_with_saved_file(monkeypatch, tmp_path):
    """A file of save_config() has lists of entries."""
    fname = str(tmp_path / 'config.yaml')
    instance(monkeypatch, '-m', 'location:sea,room:A1').save_config(fname=fname)
    monkeypatch.undo()
    r = instance(monkeypatch, '-c', fname, '-m', 'location:lab', '-a', 'test_device')
    metadata = r.get_metadata('@h:lab', mode='merge')
    assert (metadata['location'], metadata['room']) == ('lab', 'A1')


def test_merge_configuration():
    first = dict(hostname='x', datapath='mydata', metadata_libraries=['a.yaml'], item_type_paths=['t'], loglevel='DEBUG',
                 metadata={'@d:cam': {'owner': 'me', 'room': 'A1'}}, devices=[{'config_type': 'device'}])
    second = redvypr.RedvyprConfig(devices=[redvypr.RedvyprDeviceConfig()], devicepaths=['p'])
    third = dict(datapath='other', metadata_libraries=['a.yaml', 'b.yaml'], metadata={'@d:cam': {'room': 'B2'}})
    config = redvypr.merge_configuration([first, second])
    assert (config.hostname, config.datapath, config.loglevel) == ('x', 'mydata', 'DEBUG')
    assert config.metadata == first['metadata']
    assert len(config.devices) == 2 and config.devicepaths == ['p']
    config = redvypr.merge_configuration([first, second, third])
    assert (config.hostname, config.datapath) == ('x', 'other')
    assert config.metadata_libraries == ['a.yaml', 'b.yaml'] and config.item_type_paths == ['t']
    assert config.metadata == {'@d:cam': {'owner': 'me', 'room': 'B2'}}
    assert first['metadata']['@d:cam']['room'] == 'A1'
    assert redvypr.merge_configuration([]) == redvypr.RedvyprConfig(devices=[], devicepaths=[], datasources=[])
