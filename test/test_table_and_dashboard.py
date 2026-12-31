"""Table of datastreams and the dashboard."""
import os
import time

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

import pytest
import yaml
from PyQt6 import QtCore, QtWidgets

import redvypr
from redvypr.redvypr_main_widget import redvyprMainWidget


@pytest.fixture(scope='module')
def app():
    yield QtWidgets.QApplication.instance() or QtWidgets.QApplication([])


def packet(device, **data):
    out = {'_redvypr': {'device': device, 'packetid': device, 'publisher': device, 't': time.time(),
                        'numpacket': 1, 'host': {'host': 'h', 'uuid': 'u', 'addr': 'a'}}}
    out.update(data)
    return out


def add(instance, module):
    instance.add_device(devicemodulename=module)
    return instance.devices[-1]['device']


@pytest.fixture
def window(app):
    return redvyprMainWidget(width=800, height=600, hostname='plots')


def cells(table):
    return {table.item(r, 0).text(): [table.item(r, c).text() for c in range(table.columnCount())]
            for r in range(table.rowCount())}


def test_table(app, window):
    r = window.redvypr_widget.redvypr
    device = add(r, 'redvypr.devices.plot.table')
    widget = device.redvyprdevicewidget.tablewidget
    r.set_metadata("@d:'a'", metadata={'unit': 'K'}) if False else r.set_metadata_from_dict({"x @ d:'a'": {'unit': 'K'}})
    # without a selection: everything, of several devices in one table
    widget.update_plot(packet('a', x=1.5, v=[1, 2], t=0.0))
    widget.update_plot(packet('b', x=3))
    rows = [(row.datakey, row.device) for row in widget.rows.values()]
    assert rows == [('x', 'a'), ('v[0]', 'a'), ('v[1]', 'a'), ('t', 'a'), ('x', 'b')]
    assert widget.table.item(0, 1).text() == '1.5' and widget.table.item(0, 2).text() == 'K'
    assert widget.table.item(3, 1).text().startswith('1970-01-01')
    assert widget.table.item(4, 2).text() == ''
    # selected datastreams, a key missing in a packet gives no row
    widget.set_datastreams(["x @ d:'a'", 'v', 'missing', "@d:'b'"])
    subscribed = [str(x) for x in device.subscribed_addresses]
    widget.set_history(2)
    for value in (1.0, 2.0, 3.0, 4.0):
        widget.update_plot(packet('a', x=value, v=[5], y=1))
    widget.update_plot(packet('b', y=7))
    assert [(row.datakey, row.device) for row in widget.rows.values()] == [('x', 'a'), ('v[0]', 'a'), ('y', 'b')]
    assert cells(widget.table)['x'][5:] == ['3', '2'] and cells(widget.table)['x'][1] == '4'
    widget.set_format(list(widget.rows.values())[:1], '{:.3f}')
    assert widget.table.item(0, 1).text() == '4.000'
    widget.table.selectAll()
    texts = [a.text() for a in widget.context_menu().actions()]
    assert {'Add datastream ...', 'Remove', 'Format ...', 'Show all data'} <= set(texts)
    widget.remove_rows([row for row in widget.rows.values() if row.datakey.startswith('v')])
    assert 'v' not in [str(a.datakey) for a in widget.config.datastreams]
    assert len(device.subscribed_addresses) == len(subscribed) - 1


def test_dashboard_save_and_load(app, window, tmp_path):
    r = window.redvypr_widget.redvypr
    dashboard = add(r, 'redvypr.devices.plot.dashboard')
    widget = dashboard.redvyprdevicewidget
    assert widget.plot_widgets == {} and not widget.hint.isHidden()
    for plottype in ('XY-Plot', 'Datatable', 'PColorPlot', 'Datatable'):
        assert widget.add_plot(plottype)
    assert list(widget.plot_widgets) == ['XY plot 1', 'Table 1', 'Color plot 1', 'Table 2']
    # a table leaves the subscriptions of the other plots alone
    line = widget.plot_widgets['XY plot 1'].config.lines[0]
    widget.plot_widgets['Table 1'].set_datastreams(['x'])
    assert line.y_addr in dashboard.subscribed_addresses
    widget.update_plot(packet('a', x=1))
    assert widget.plot_widgets['Table 1'].table.rowCount() == 1
    widget.dockarea.docks['Table 2'].close()
    assert 'Table 2' not in widget.plot_widgets and 'Table 2' not in dashboard.custom_config.plots
    assert widget.rename('Table 1', 'Values') and not widget.rename('Values', 'XY plot 1')
    path = str(tmp_path / 'config.yaml')
    r.save_config(fname=path)
    assert '!!python/tuple' not in open(path).read()
    loaded = redvyprMainWidget(width=800, height=600, hostname='plots2',
                               config=redvypr.redvypr.merge_configuration([path]))
    device = [d['device'] for d in loaded.redvypr_widget.redvypr.devices][-1]
    assert sorted(device.redvyprdevicewidget.plot_widgets) == ['Color plot 1', 'Values', 'XY plot 1']
    assert [str(a.datakey) for a in device.custom_config.plots['Values'].config.datastreams] == ['x']


def test_configuration_with_tuples_loads(tmp_path):
    """Dashboards saved tuples before."""
    path = tmp_path / 'old.yaml'
    path.write_text(yaml.dump({'hostname': 'old', 'metadata': {'a': ('b', 'c')}}))
    assert '!!python/tuple' in path.read_text()
    config = redvypr.redvypr.load_config_file(str(path))
    assert config.hostname == 'old' and config.metadata == {'a': ['b', 'c']}
    path.write_text('a: !!python/object/apply:os.getcwd []\n')
    assert redvypr.redvypr.load_config_file(str(path)) is None
