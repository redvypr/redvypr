"""The "Add Device" widget: flat table, tree, filter."""
import os

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

import pytest
from PyQt6 import QtWidgets

import redvypr.devices
from redvypr import gui
from redvypr.device import RedvyprDeviceScan


@pytest.fixture(scope='module')
def app():
    return QtWidgets.QApplication.instance() or QtWidgets.QApplication([])


class Instance:
    def __init__(self):
        self.redvypr_device_scan = RedvyprDeviceScan(scan=False)
        self.redvypr_device_scan.scan_redvypr(redvypr.devices)
        self.added = []

    def add_device(self, devicemodulename, base_config):
        self.added.append(devicemodulename.split('.')[-1])


def rows(widget, item=None):
    """Names of the visible devices"""
    item = widget.devicetree.invisibleRootItem() if item is None else item
    names = []
    for i in range(item.childCount()):
        child = item.child(i)
        if not child.isHidden():
            names += ([child.text(0)] if child.devdict else []) + rows(widget, child)
    return names


@pytest.mark.parametrize('tree', [False, True])
def test_filter(app, tree):
    w = gui.redvyprAddDeviceWidget(redvypr=Instance())
    w.tree_button.setChecked(tree)
    everything = rows(w)
    assert 'XY plot' in everything and 'serial' in everything
    w.filter_edit.setText('PLOT')
    assert set(rows(w)) == {'XY plot', 'Table', 'Pcolor plot', 'Map', 'Dashboard', 'Raw data display'}
    w.filter_edit.setText('raw writer')
    assert rows(w) == ['Raw data writer']
    assert w.devicetree.currentItem().text(0) == 'Raw data writer' and w.addbtn.isEnabled()
    w.filter_edit.setText('no such device')
    assert rows(w) == [] and not w.addbtn.isEnabled()
    w.add_device_click()  # nothing selected: nothing happens
    assert w.redvypr.added == []
    w.filter_edit.clear()
    assert rows(w) == everything


def test_add(app):
    w = gui.redvyprAddDeviceWidget(redvypr=Instance())
    w.add_device_click()  # nothing selected
    w.filter_edit.setText('xy')
    w.tree_button.setChecked(True)  # the selection survives the change of the mode
    assert w.devicetree.currentItem().text(2) == 'xy_plot'
    w.filter_edit.returnPressed.emit()
    assert w.redvypr.added == ['xy_plot']
