"""The dialog to choose a redvypr address: table, tree, filter and the address line."""
import os
import time

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

import pytest
from PyQt6 import QtCore, QtWidgets

from redvypr.redvypr_address import RedvyprAddress
from redvypr.redvypr_main_widget import redvyprWidget
from redvypr.widgets.redvypr_address_widget import (RedvyprAddressEditWidget, RedvyprAddressWidget,
                                                    RedvyprMultipleAddressesWidget)


@pytest.fixture(scope='module')
def gui():
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    widget = redvyprWidget(hostname='address_test')
    device = widget.redvypr.add_device('redvypr.devices.test.test_device')
    device.thread_start()
    end = time.time() + 30
    while time.time() < end and not any('sine' in str(a) for a in widget.redvypr.get_datastreams()):
        app.processEvents()
        time.sleep(0.01)
    yield app, widget.redvypr
    device.thread_stop()


def rows(tree_widget):
    proxy = tree_widget.table_proxy
    return [proxy.index(r, 0).data() for r in range(proxy.rowCount())]


def test_table_filter_and_double_click(gui):
    app, redvypr = gui
    widget = RedvyprAddressWidget(redvypr=redvypr)
    nav = widget.navigation_component
    assert nav.view_stack.currentWidget() is nav.table
    assert 'sine' in rows(nav) and 'count' in rows(nav)
    nav.text_filter.setText('RAND test_device')
    assert rows(nav) and all('rand' in name for name in rows(nav))
    applied = []
    widget.apply.connect(applied.append)
    nav.table.activated.emit(nav.table_proxy.index(0, 0))
    address = applied[0]['datastream_address']
    assert address.datakey == rows(nav)[0] and address.packetid == 'test_device'
    assert address.device == 'test_device' and address.host == 'address_test'
    assert applied[0]['datastream_str'] == address.to_address_string()
    nav.text_filter.setText('nothing_like_this')
    assert rows(nav) == []
    nav.text_filter.setText('')
    nav.tree_radio.setChecked(True)
    assert nav.view_stack.currentWidget() is nav.device_tree


def test_include_and_typed_address(gui):
    app, redvypr = gui
    editor = RedvyprAddressEditWidget()
    editor.setAddress(RedvyprAddress("x @ d:'a' and i:'b' and h:'c' and p:'d'"))
    assert editor.redvypr_address.device == 'a' and not editor.redvypr_address.publisher
    editor.include_checks['d'].setChecked(False)
    editor.include_checks['h'].setChecked(False)
    assert editor.submitaddr.text() == RedvyprAddress("x @ i:'b'").to_address_string()
    editor.submitaddr.textEdited.emit("y @ d:'z'")
    assert editor.redvypr_address.datakey == 'y' and editor.configwidget_apply.isEnabled()
    editor.submitaddr.textEdited.emit('y @ d:')
    assert not editor.configwidget_apply.isEnabled()


def test_given_address_is_kept(gui):
    editor = RedvyprAddressEditWidget("x @ p:'d' or p:'e'")
    assert editor.redvypr_address.to_address_string() == RedvyprAddress("x @ p:'d' or p:'e'").to_address_string()
    assert editor.submitaddr.text() == editor.redvypr_address.to_address_string()


@pytest.mark.parametrize('tree', [False, True])
def test_multiple_addresses(gui, tree):
    app, redvypr = gui
    widget = RedvyprMultipleAddressesWidget(redvypr=redvypr)
    nav = widget.navigation_component
    nav.tree_radio.setChecked(tree)
    added = []
    nav.addressSelected.connect(added.append)
    if tree:
        nav.apply_button.click()
        assert added == [[]]
    else:
        nav.text_filter.setText('sine')
        nav.table.selectRow(0)
        nav.apply_button.click()
        assert [a.datakey for a in added[0]] == [rows(nav)[0]]
