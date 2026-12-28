"""Runs the devices of the chapter "Writing a device" (examples/writing_a_device)."""
import pathlib
import queue
import time

import pytest
from PyQt6 import QtWidgets

import redvypr
from redvypr.redvypr_address import RedvyprAddress

PATH = pathlib.Path(__file__).parent.parent / 'examples' / 'writing_a_device'


@pytest.fixture(scope='module')
def app():
    yield QtWidgets.QApplication.instance() or QtWidgets.QApplication([])


def wait_for(app, func, timeout=10):
    t_end = time.time() + timeout
    while time.time() < t_end:
        app.processEvents()
        result = func()
        if result:
            return result
        time.sleep(0.01)
    raise TimeoutError


def test_devices(app):
    r = redvypr.Redvypr(hostname='test', config=redvypr.RedvyprConfig(devicepaths=[str(PATH)]))
    modules = {d['name']: d['module'] for d in r.redvypr_device_scan.redvypr_devices_flat}
    config = modules['thermometer'].DeviceCustomConfig(interval=0.05, offset=100)
    thermometer = r.add_device('thermometer', custom_config=config)
    mean = r.add_device('mean_value', custom_config=modules['mean_value'].DeviceCustomConfig(num=3))
    mean.subscribe_address('@d:thermometer')
    receiver = r.add_device('redvypr.devices.test.test_device_receive')     # not started, only its queue is used
    receiver.subscribe_address('@')
    widget = modules['thermometer'].RedvyprDeviceWidget(device=thermometer)
    app.processEvents()
    temps, means = [], []

    def receive():
        try:
            data = receiver.datainqueue.get(block=False)
        except queue.Empty:
            return len(means) >= 2
        if RedvyprAddress('temp @ d:=thermometer and i:temperature').matches(data):
            temps.append(data['temp'])
        if RedvyprAddress('mean @ d:=mean_value and i:mean').matches(data):
            means.append(data)

    try:
        mean.thread_start()
        thermometer.thread_start()
        wait_for(app, receive)
        assert all(120 <= t <= 121 for t in temps)
        assert means[0]['num'] == 3 and means[0]['mean'] == pytest.approx(sum(temps[:3]) / 3)
        wait_for(app, lambda: 'degC' in widget.label.text())
        assert r.get_metadata('temp @ d:thermometer', mode='merge')['unit'] == 'degC'
    finally:
        thermometer.thread_stop()
        mean.thread_stop()
    wait_for(app, lambda: not thermometer.thread_running() and not mean.thread_running())


def test_config_file(app, monkeypatch):
    monkeypatch.chdir(PATH)
    r = redvypr.Redvypr(hostname='test', config=redvypr.merge_configuration(['config.yaml']))
    try:
        devices = {d['device'].name: d['device'] for d in r.devices}
        assert devices['thermometer'].custom_config.offset == -1.5
        assert devices['mean_value'].custom_config.num == 10
        assert '@d:thermometer' in [a.to_address_string().replace("'", '') for a in devices['mean_value'].subscribed_addresses]
        wait_for(app, lambda: all(d.thread_running() for d in devices.values()))
    finally:
        for d in devices.values():
            d.thread_stop()
    wait_for(app, lambda: not any(d.thread_running() for d in devices.values()))
