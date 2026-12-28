"""The calibration devices can be added in the GUI, started and stopped."""
import os
import time

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

import pytest
from PyQt6 import QtWidgets

from redvypr.redvypr_main_widget import redvyprWidget


@pytest.fixture(scope='module')
def gui():
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    widget = redvyprWidget(hostname='calibration_test')
    yield app, widget


def wait_for(app, condition, timeout=20):
    end = time.time() + timeout
    while time.time() < end and not condition():
        app.processEvents()
        time.sleep(0.01)
    return condition()


@pytest.mark.parametrize('module, has_thread', [('calibration', True), ('calibration_autocal_test', True),
                                                ('sensor_calibration_manager', False)])
def test_add_start_stop(gui, module, has_thread):
    app, widget = gui
    names_before = len(widget.redvypr.devices)
    device = widget.redvypr.add_device('redvypr.devices.sensors.calibration.' + module)
    assert device is not None and len(widget.redvypr.devices) == names_before + 1
    if has_thread:
        device.thread_start()
        assert wait_for(app, lambda: device.get_thread_status()['thread_running'])
        device.thread_stop()
        assert wait_for(app, lambda: not device.get_thread_status()['thread_running'])
