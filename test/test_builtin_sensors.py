"""
Every sensor that comes with generic_sensor: the data and metadata it creates from its example
data. A safety net for changes of the sensor classes.
"""
import datetime
import queue
import struct
import time

import pytest

import redvypr
from redvypr.devices.sensors.generic_sensor import generic_sensor
from redvypr.devices.sensors.generic_sensor import sensor_definitions as sd
from redvypr.redvypr_datadict import commandpacket, create_redvypr_dict

S4LB_data = b'B\x00' + struct.pack('<L', 2048) + struct.pack('<h', 100) + b'\n'

# sensor: raw data, packetid, data, units
EXPECTED = {
    'S4LB': (S4LB_data, 'S4LB',
             {'counter32': 2.0, 'adc16': 100 * 3.0 / 2 ** 15},
             {'counter32': 's', 'adc16': 'V'}),
    'NMEA0183_RMC': (sd.nmea_rmc_test1, 'RMC_raw_source_GP',
                     {'lat': 52.509833, 'lon': 13.373167, 'speed': 10.0, 'course': 90.0,
                      't': datetime.datetime(2006, 10, 13, 16, 26, 14, 220000,
                                             tzinfo=datetime.timezone.utc).timestamp()},
                     {'lat': 'degN', 'lon': 'degE'}),
    'tar_b2': (sd.tar_b2_test1, 'TAR_B2_FC0FE7FFFE155D8C',
               {'mac': 'FC0FE7FFFE155D8C', 'counter': 36533.125, 'np': 83117}, {'TAR': 'Ohm'}),
    'HF': (sd.HF_test1, 'HF_FC0FE7FFFE1567E3',
           {'np': 108, 'HF_V': -0.000072, 'NTC_R': [2774.364, 2782.398, 2766.746]},
           {'HF_V': 'Volt', 'NTC_R': 'Ohm'}),
    'HFS': (sd.HFS_test1, 'HFS_FC0FE7FFFE153BDC',
            {'np': 45649, 'HF_Wm2': 2.151728, 'T_degC': [29.609, 29.561, 29.631]},
            {'HF_Wm2': 'W m-2', 'T_degC': 'degC'}),
}


def sensor_of(name):
    return next(s for s in sd.predefined_sensors if s.name == name)


def raw_packet(data):
    packet = create_redvypr_dict(device='raw', packetid='raw', hostinfo=redvypr.create_hostinfo(hostname='test'))
    packet['_redvypr']['publisher'] = 'source'
    packet['data'] = data
    packet['t'] = time.time()
    return packet


def units_of(metadata_packet):
    units = {}
    for entries in metadata_packet['_metadata'].values():
        for entry in entries:
            if isinstance(entry.get('value'), dict) and 'unit' in entry['value']:
                units[entry['key']] = entry['value']['unit']
    return units


@pytest.mark.parametrize('hemispheres, lat, lon', [(b'N,01322.3900,E', 1, 1), (b'S,01322.3900,W', -1, -1)])
def test_nmea_signs(hemispheres, lat, lon):
    """North and east are positive."""
    data = sd.nmea_rmc_test1.replace(b'N,01322.3900,E', hemispheres)
    packet = sensor_of('NMEA0183_RMC').datapacket_process(raw_packet(data))[0]
    assert packet['lat'] == pytest.approx(lat * 52.509833) and packet['lon'] == pytest.approx(lon * 13.373167)


def test_all_builtin_sensors_are_tested():
    assert sorted(s.name for s in sd.predefined_sensors) == sorted(EXPECTED)


@pytest.mark.parametrize('name', sorted(EXPECTED))
def test_data(name):
    data, packetid, values, _ = EXPECTED[name]
    packets = sensor_of(name).datapacket_process(raw_packet(data))
    assert len(packets) == 1
    packet = packets[0]
    assert packet['_redvypr']['device'] == name and packet['_redvypr']['packetid'] == packetid
    for key, value in values.items():
        assert packet[key] == (value if isinstance(value, str) else pytest.approx(value, rel=1e-9 if key == 't' else 1e-6)), key


@pytest.mark.parametrize('name', sorted(EXPECTED))
def test_units(name):
    units = units_of(sensor_of(name).create_metadata_datapacket())
    for key, unit in EXPECTED[name][3].items():
        assert units.get(key) == unit, (key, units)


@pytest.mark.parametrize('name', sorted(EXPECTED))
def test_device_thread(name):
    """The thread of generic_sensor: metadata first, then the data."""
    config = generic_sensor.DeviceCustomConfig(sensors=[sensor_of(name).model_copy()])
    device_info = {'device': 'gs', 'hostinfo': redvypr.create_hostinfo(hostname='test'), 'thread_uuid': 'x'}
    datain, dataout = queue.Queue(), queue.Queue()
    datain.put(raw_packet(EXPECTED[name][0]))
    datain.put(commandpacket(command='stop', thread_uuid='x'))
    generic_sensor.start(device_info, config.model_dump(), dataout, datain)
    packets = [dataout.get() for _ in range(dataout.qsize())]
    assert '_metadata' in packets[0]
    assert packets[-1]['_redvypr']['packetid'] == EXPECTED[name][1]


# S4LB as older versions saved it in a configuration
OLD_S4LB = {
    'name': 'S4LB', 'sensortype': 'binsensor', 'datastream': 'data@', 'regex_split': sd.s4l_split,
    'binary_format': {'counter32': '<L', 'adc16': '<h'}, 'str_format': {}, 'datakey_metadata': {},
    'calibrations_raw': {
        'adc16': {'calibration_type': 'linearfactor', 'coeff': 3.0 / 2 ** 15, 'unit': 'V', 'unit_input': 'counts'},
        'counter32': {'calibration_type': 'linearfactor', 'coeff': 1 / 1024, 'unit': 's', 'unit_input': 'counts'}},
}


def test_old_binary_configuration():
    config = generic_sensor.DeviceCustomConfig.model_validate({'sensors': [OLD_S4LB]})
    sensor = config.sensors[0]
    assert sensor.fields == sd.S4LB.fields
    assert units_of(sensor.create_metadata_datapacket()) == {'counter32': 's', 'adc16': 'V'}


def test_old_text_configuration():
    sensor = sd.Sensor(name='s', str_format={'val': 'float', 'n': 'int'},
                       datakey_metadata={'val': {'unit': 'K', 'sensor': 'PT100'}})
    assert sensor.fields['val'].type == 'float' and sensor.fields['val'].unit == 'K'
    assert sensor.fields['n'].type == 'int'
    assert sensor.fields['val'].metadata('val') == {'val': {'sensor': 'PT100', 'unit': 'K'}}


def test_old_polynomial_is_ignored_with_a_warning(caplog):
    old = dict(OLD_S4LB, calibrations_raw={'adc16': {'calibration_type': 'polynom', 'coeff': [1, 0]}})
    sensor = sd.Sensor.model_validate(old)
    assert sensor.fields['adc16'].scale is None
    assert 'calibration assignment' in caplog.text


def test_scale_keeps_the_raw_value_with_result():
    sensor = sd.Sensor(name='s', regex_split=rb'\$(?P<v>[0-9]+);(?P<a>[0-9,]+)\n', fields={
        'v': {'type': 'int', 'scale': 0.5, 'unit': 'V', 'result': 'v_V'},
        'a': {'type': 'array', 'scale': 2}}, datastream=sd.RedvyprAddress('data@'))
    packet = sensor.datapacket_process(raw_packet(b'$10;1,2\n'))[0]
    assert packet['v'] == 10 and packet['v_V'] == 5.0 and packet['a'] == [2.0, 4.0]
    assert units_of(sensor.create_metadata_datapacket()) == {'v_V': 'V'}


def test_configuration_round_trip():
    for sensor in sd.predefined_sensors:
        config = generic_sensor.DeviceCustomConfig(sensors=[sensor.model_copy()])
        back = generic_sensor.DeviceCustomConfig.model_validate(config.model_dump())
        assert back.sensors[0].fields == sensor.fields


@pytest.mark.parametrize('field', ['flaot', {'type': 'int', 'result': 'x'}])
def test_wrong_field(field):
    with pytest.raises(ValueError):
        sd.Sensor(fields={'x': field})


def old_nmea_configuration(expressions):
    fields = {k: v for k, v in sd.nmea_rmc_fields.items() if k != 't'}
    fields.update(lat={'unit': 'degN'}, lon={'unit': 'degE'})
    return dict(name='NMEA0183_RMC', regex_split=sd.nmea_rmc_split, datastream='data@', fields=fields,
                packetid_format=sd.nmea_rmc_packetid_format, calibration_python_str=expressions)


def test_old_nmea_configuration():
    """The former expressions are replaced by computed fields, the wrong sign of the longitude included."""
    expressions = {name: expression for expression, name in zip(sd._OLD_EXPRESSIONS, ['lat', 'x', 'lon', 't'])
                   if name != 'x'}
    sensor = sd.Sensor.model_validate(old_nmea_configuration(expressions))
    assert sensor.fields == sd.NMEARMC.fields


def test_other_python_expressions_are_not_run(caplog):
    sensor = sd.Sensor.model_validate(old_nmea_configuration({'x': 'open("evaluated", "w")'}))
    packet = sensor.datapacket_process(raw_packet(sd.nmea_rmc_test1))[0]
    assert 'x' not in packet and 'not supported' in caplog.text


def test_nmea_without_position():
    packet = sensor_of('NMEA0183_RMC').datapacket_process(raw_packet(sd.nmea_rmc_test2))[0]
    assert 'lat' not in packet and 'lon' not in packet
    assert packet['t'] == datetime.datetime(2024, 7, 31, 9, 4, 13, tzinfo=datetime.timezone.utc).timestamp()
