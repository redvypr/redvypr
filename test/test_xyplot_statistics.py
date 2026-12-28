"""XYplot: packets without the data of a line are skipped, errors are counted."""
import logging

import pytest
from PyQt6 import QtWidgets

from redvypr.devices.plot.XYPlotWidget import ConfigXYplot, LineDataConversionError, XYPlotWidget, configLine
from redvypr.redvypr_address import RedvyprAddress

Y = "rand @ i:'test_device'"


@pytest.fixture(scope='module')
def app():
    yield QtWidgets.QApplication.instance() or QtWidgets.QApplication([])


def packet(t=1.0, packetid='test_device', **data):
    return {'t': t, **data, '_redvypr': {'device': 'test_device', 'packetid': packetid, 't': t}}


def make_line(y=Y, **kwargs):
    return configLine(x_addr=RedvyprAddress('t'), y_addr=RedvyprAddress(y), **kwargs)


def numbers(line):
    return line.statistics.added, line.statistics.skipped, line.statistics.num_errors


@pytest.mark.parametrize('y, good', [
    (Y, dict(rand=.5)), ("rand*2 @ i:'test_device'", dict(rand=.25)), ("v['a']", dict(v={'a': .5})),
    ('v[1]', dict(v=[0, .5])),
])
def test_packet_without_the_data_is_no_error(y, good):
    line = make_line(y)
    assert line.add_data(packet(**good)) is True
    assert line.add_data(packet(sine=1)) is False
    assert numbers(line) == (1, 1, 0) and line.databuffer.ydata == [.5]


def test_other_source_is_not_counted():
    line = make_line()
    assert line.add_data(packet(packetid='other', rand=1)) is False
    assert numbers(line) == (0, 0, 0)


@pytest.mark.parametrize('data, cause', [
    (dict(rand=None), "is None"), (dict(rand='abc'), 'not a number: str'), (dict(rand=[1, 2]), 'different lengths'),
])
def test_errors(data, cause):
    line = make_line()
    for t in (1.0, 2.0):
        with pytest.raises(LineDataConversionError):
            line.add_data(packet(t, **data))
    assert numbers(line) == (0, 0, 2) and line.databuffer.tdata == []
    assert len(line.statistics.errors) == 1 and cause in list(line.statistics.errors)[0]


def test_missing_error_data_is_an_error():
    line = make_line(error_mode='standard', error_addr=RedvyprAddress('std'))
    with pytest.raises(LineDataConversionError):
        line.add_data(packet(rand=1))
    assert 'error (std' in list(line.statistics.errors)[0]


def test_clear_first_keeps_the_data_without_new_data():
    line = make_line(databuffer_add_mode='clear first')
    line.add_data(packet(rand=1))
    line.add_data(packet(sine=1))
    assert line.databuffer.ydata == [1.0]


def test_not_saved_and_not_shared():
    a, b = make_line(), make_line()
    a.add_data(packet(rand=1))
    assert numbers(b) == (0, 0, 0) and 'statistics' not in str(a.model_dump())
    configLine.model_validate(a.model_dump())


def test_plot(app, caplog):
    line = make_line()
    plot = XYPlotWidget(config=ConfigXYplot(lines=[line]))
    line = plot.config.lines[0]
    with caplog.at_level(logging.WARNING, logger='XYplot'):
        for t in range(5):
            plot.update_plot(packet(float(t), sine=1))
        assert not [r for r in caplog.records if r.name == 'XYplot']
        plot.update_plot([packet(float(t), rand=None) for t in range(5)])
        plot.update_plot(packet(9.0, rand='x'))
        plot.update_plot(packet(10.0, rand=1.5))
    assert len([r for r in caplog.records if r.name == 'XYplot']) == 2       # one per cause
    assert numbers(line) == (1, 5, 6)
    plot._update_statistics_action()
    assert '6 errors' in plot.statisticsAction.text()
    plot.show_statistics()
    widget = plot._statistics_widget
    assert [widget.table.item(0, c).text() for c in (1, 2, 3)] == ['1', '5', '6']
    assert '5: y' in widget.table.item(0, 4).text() and widget.timer.isActive()
    widget.reset_button.click()
    assert numbers(line) == (0, 0, 0) and widget.table.item(0, 3).text() == '0'
    plot._update_statistics_action()
    assert 'errors' not in plot.statisticsAction.text()
    # the numbers belong to the address
    plot.update_plot(packet(11.0, rand=1))
    plot.apply_config()
    assert numbers(line) == (1, 0, 0)
    line.y_addr = RedvyprAddress('sine')
    plot.apply_config()
    assert numbers(line) == (0, 0, 0)
    plot.close()
    assert not widget.isVisible() and not widget.timer.isActive()
