"""The bar of a device with start/stop, state and further buttons."""
import os
import time

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

import pytest
from PyQt6 import QtWidgets

from redvypr.redvypr_main_widget import redvyprMainWidget


@pytest.fixture(scope='module')
def app():
    yield QtWidgets.QApplication.instance() or QtWidgets.QApplication([])


def wait(app, condition, timeout=20):
    end = time.time() + timeout
    while not condition() and time.time() < end:
        app.processEvents()
        time.sleep(0.05)
    return condition()


@pytest.mark.parametrize('module', ['redvypr.devices.plot.table', 'redvypr.devices.fileio.file_reader'])
def test_start_and_stop(app, module):
    window = redvyprMainWidget(width=800, height=600, hostname='bar')
    r = window.redvypr_widget.redvypr
    r.add_device(devicemodulename=module)
    device = r.devices[-1]['device']
    widget = device.redvyprdevicewidget
    assert widget.startbutton.text() == 'Start' and 'stopped' in widget.bar.statuslabel.text()
    assert [a.text() for a in widget.startbutton.menu().actions()] == ['Kill process']
    assert widget.configure_button.isEnabled()
    if module.endswith('table'):        # the file reader needs files to run
        widget.startbutton.click()
        assert wait(app, lambda: widget.startbutton.text() == 'Stop')
        assert 'running' in widget.bar.statuslabel.text() and not widget.configure_button.isEnabled()
        widget.startbutton.click()
        assert wait(app, lambda: widget.startbutton.text() == 'Start')
        assert widget.configure_button.isEnabled()
