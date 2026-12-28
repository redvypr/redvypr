"""The sensors that come with generic_sensor and the display of their data."""
import os
import time

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

import pytest
from PyQt6 import QtWidgets

import redvypr
from redvypr.devices.sensors.generic_sensor import generic_sensor, sensor_definitions
from redvypr.redvypr import Redvypr
from redvypr.redvypr_datadict import create_redvypr_dict


def raw_packet(data):
    packet = create_redvypr_dict(device='rawdata', hostinfo=redvypr.create_hostinfo(hostname='test'))
    packet['data'] = data
    packet['t'] = time.time()
    return packet


def test_tar_sensor():
    sensor = sensor_definitions.tar_b2.model_copy()
    packet = sensor.datapacket_process(raw_packet(sensor_definitions.tar_b2_test1))[0]
    assert packet['mac'] == 'FC0FE7FFFE155D8C' and packet['np'] == 83117
    assert len(packet['TAR']) == 32 and packet['TAR'][0] == 3498.870


@pytest.fixture(scope='module')
def app():
    return QtWidgets.QApplication.instance() or QtWidgets.QApplication([])


def test_sensor_widget(app):
    instance = Redvypr(hostname='generic_sensor_test')
    device = instance.add_device('redvypr.devices.sensors.generic_sensor.generic_sensor')
    sensor = sensor_definitions.tar_b2.model_copy()
    widget = generic_sensor.SensorWidget(sensor=sensor, redvypr_device=device)
    widget.update_data(sensor.datapacket_process(raw_packet(sensor_definitions.tar_b2_test1))[0])
    assert widget.packetids == ['TAR_B2_FC0FE7FFFE155D8C']
    widget.packetid_changed(0, 0)
    buttons = [widget.datatable.cellWidget(i, 3) for i in range(widget.datatable.rowCount())]
    buttons = [b for b in buttons if b is not None]
    assert buttons
    buttons[0].click()
    assert buttons[0].__xyplot__ is not None
    buttons[0].__xyplot__.close()


def test_old_configuration(caplog):
    """Calibrations within a sensor, as saved by older versions, are ignored."""
    old = sensor_definitions.tar_b2.model_dump()
    old.update(autofindcalibration=True, calibrations={'@': {'calibration_type': 'linearfactor'}})
    sensor = sensor_definitions.BinarySensor.model_validate(old)
    assert 'calibration assignments' in caplog.text
    assert sensor.datapacket_process(raw_packet(sensor_definitions.tar_b2_test1))[0]['np'] == 83117
