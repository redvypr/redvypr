"""The sensors that come with generic_sensor and the display of their data."""
import os
import queue
import time

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

import pytest
import yaml
from PyQt6 import QtWidgets

import redvypr
from redvypr.devices.sensors.calibration.calibration_assignments import CalibrationAssignment
from redvypr.devices.sensors.calibration.calibration_models import CalibrationLinearFactor
from redvypr.devices.sensors.generic_sensor import generic_sensor, sensor_definitions
from redvypr.redvypr import Redvypr
from redvypr.redvypr_datadict import commandpacket, create_redvypr_dict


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


def run_device(assignments):
    """The packets the thread of generic_sensor publishes for one TAR packet."""
    calibration = CalibrationLinearFactor(coeff=2.0, sn='1', channel='np')
    config = generic_sensor.DeviceCustomConfig(
        sensors=[sensor_definitions.tar_b2.model_copy()], calibrations=[calibration],
        calibration_assignments=assignments)
    device_info = {'device': 'gs', 'hostinfo': redvypr.create_hostinfo(hostname='test'), 'thread_uuid': 'x'}
    datain, dataout = queue.Queue(), queue.Queue()
    datain.put(raw_packet(sensor_definitions.tar_b2_test1))
    datain.put(commandpacket(command='stop', thread_uuid='x'))
    generic_sensor.start(device_info, config.model_dump(), dataout, datain)
    packets = [dataout.get() for _ in range(dataout.qsize())]
    return [p for p in packets if 'np' in p]


@pytest.mark.parametrize('address', ["np @ d:'tar_b2'", "np @ d:'tar_b2' and p:'gs'", "np @ h:'test'"])
def test_assignment_of_an_own_sensor(address):
    packets = run_device([CalibrationAssignment(filter=address, sn='1', result='np_cal')])
    assert len(packets) == 1
    assert packets[0]['np'] == 83117 and packets[0]['np_cal'] == 2 * 83117
    assert not packets[0]['_redvypr'].get('publisher')  # added by redvypr when publishing


def test_assignment_replaces_the_raw_data_and_converts_arrays():
    packets = run_device([CalibrationAssignment(filter="np @ d:'tar_b2'", sn='1'),
                          CalibrationAssignment(filter="TAR @ d:'tar_b2'", sn='1', result='TAR_cal')])
    assert packets[0]['np'] == 2 * 83117
    assert list(packets[0]['TAR_cal']) == [2 * v for v in packets[0]['TAR']]


def test_assignment_of_another_sensor():
    packets = run_device([CalibrationAssignment(filter="np @ d:'other'", sn='1', result='np_cal')])
    assert packets[0]['np'] == 83117 and 'np_cal' not in packets[0]


def test_calibration_files(app, tmp_path):
    """A file with several calibrations: all are added and removed with the file."""
    calibrations = [CalibrationLinearFactor(coeff=c, sn=sn, channel='np') for c, sn in [(2.0, '1'), (3.0, '2')]]
    path = str(tmp_path / 'calibrations.yaml')
    with open(path, 'w') as f:
        f.write('...\n'.join(yaml.safe_dump(c.model_dump(mode='json')) for c in calibrations))
    device = Redvypr(hostname='calfile_test').add_device('redvypr.devices.sensors.generic_sensor.generic_sensor')
    device.add_calibration_file(path)
    assert [(c.sn, c.coeff) for c in device.custom_config.calibrations] == [('1', 2.0), ('2', 3.0)]
    device.add_calibration_file(path)          # again: read again, nothing doubled
    assert len(device.custom_config.calibrations) == 2
    assert device.rem_calibration_file(path)
    assert device.custom_config.calibrations == [] and device.custom_config.calibration_files == []
