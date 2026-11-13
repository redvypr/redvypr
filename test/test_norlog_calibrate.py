"""
norlog_calibrate: ADC data of a norlog converted with items and calibrations, published in an own datastream.
"""
import datetime
import queue

import numpy as np

from redvypr import items
from redvypr.devices.norlog import norlog_calibrate as nc
from redvypr.devices.norlog import norlog_items
from redvypr.devices.sensors.calibration.calibration_models import CalibrationLinearFactor
from redvypr.redvypr_datadict import create_redvypr_dict

import test_item_calibration as tic

UTC = datetime.timezone.utc
T1, T2 = tic.T1, tic.T2


def packet(t, **channels):
    data = dict(channels)
    return create_redvypr_dict(data=data, device='norlog_X', deviceid='AA', packetid='adc_brd', tu=t.timestamp())


def hf_cal():
    # 62.5 uV per W/m2: input in mV
    return CalibrationLinearFactor(sn='HF-1', coeff=1 / 0.0625, unit='W/m2', unit_input='mV',
                                   date=datetime.datetime(2026, 10, 1, tzinfo=UTC), sensor_model='hf_sensor')


def storage():
    s = tic.setup_storage()
    items.add_item(s, items.Item(itemtype='hf_sensor', id='HF-1', parent='breakout_board_v01/BO-3', slot='hf0'),
                   valid_from=tic.T0)
    return s


def test_converts_channels_into_units_in_an_own_packet():
    conv = nc.Converter(storage(), calibrations=[tic.ntc_cal(), hf_cal()])
    x = 10000.0 / 10002.7                    # 10 kOhm
    out = conv.convert(packet(T1, ntc0=x, ntc0_raw=1234, hf0=0.000625, hf0_cal=9.0, t_source='node', hf1=1.0))
    meta, data = out
    assert data['_redvypr']['packetid'] == 'adc_brd_conv' and data['_redvypr']['deviceid'] == 'AA'
    assert data['_redvypr']['device'] == 'norlog_X' and data['_redvypr']['t'] == T1.timestamp()
    assert abs(data['ntc0'] - 25.0) < 1e-9
    assert abs(data['hf0'] - 10.0) < 1e-9                 # 0.625 mV / 62.5 uV per W/m2
    # only channels with a sensor and a calibration, none of the raw / device-calibrated fields
    assert sorted(k for k in data if not k.startswith('_')) == ['hf0', 'ntc0']
    assert meta['_redvypr']['packetid'] == 'adc_brd_conv'
    units = {k.split(' @')[0]: v[0]['value'] for k, v in meta['_metadata'].items()}
    assert units == {'ntc0': 'degC', 'hf0': 'W/m2'}
    assert type(data['ntc0']) is float
    # the units are sent once
    again = conv.convert(packet(T1 + datetime.timedelta(seconds=1), ntc0=x))
    assert len(again) == 1 and abs(again[0]['ntc0'] - 25.0) < 1e-9


def test_nothing_published_without_sensor_or_calibration():
    conv = nc.Converter(storage(), calibrations=[])
    assert conv.convert(packet(T1, ntc0=1.0, hf0=1.0)) == []
    conv = nc.Converter(storage(), calibrations=[tic.ntc_cal()])
    assert conv.convert(packet(T1, hf1=1.0, text='x')) == []
    assert conv.convert({'ntc0': 1.0}) == []                 # no header


def test_follows_the_state_at_the_time_of_the_packet():
    s = storage()
    ntc = items.get_item(s, 'ntc_sensor/0042', at_time=T1)
    items.add_item(s, ntc, valid_from=T2, fields={'parent': items.parent_value(ntc.parent, 'ntc1')})
    conv = nc.Converter(s, calibrations=[tic.ntc_cal()])
    x = 10000.0 / 10002.7
    t_after = T2 + datetime.timedelta(minutes=1)
    # replay in any order: before the move the NTC is at ntc0, afterwards at ntc1
    assert conv.convert(packet(t_after, ntc0=x)) == []
    after = conv.convert(packet(t_after, ntc1=x))
    assert abs(after[-1]['ntc1'] - 25.0) < 1e-9
    before = conv.convert(packet(T1, ntc0=x, ntc1=x))
    assert 'ntc0' in before[-1] and 'ntc1' not in before[-1]


def test_start_converts_the_packets_of_the_queue():
    inq, outq = queue.Queue(), queue.Queue()
    config = nc.DeviceCustomConfig().model_dump()
    config['library_metadata'] = storage()
    x = 10000.0 / 10002.7
    inq.put(packet(T1, ntc0=x))
    inq.put({'_redvypr_command': {'command': 'stop', 'thread_uuid': 'u'}})
    # without calibrations in the metadata nothing is published, and the device stops at the command
    nc.start({'thread_uuid': 'u'}, config, outq, inq, queue.Queue())
    assert outq.empty()


def test_device_in_redvypr_takes_items_and_calibrations_of_the_metadata():
    import redvypr
    r = redvypr.Redvypr(hostname='nc_test')
    dev = r.add_device(devicemodulename=r.get_devicemodulename_from_str('norlog_calibrate'))
    assert dev is not None
    r.add_item(norlog_items.NorlogV02(id='N-1', deviceid='AA'), valid_from=tic.T0)
    r.add_item(items.Item(itemtype='hf_sensor', id='HF-1', parent='norlog_v02/N-1', slot='hf0'), valid_from=tic.T0)
    got = dev.item_metadata()
    refs = {k for k in items.item_keys(got)}
    assert ('norlog_v02', 'N-1') in refs and ('hf_sensor', 'HF-1') in refs
    assert dev.custom_config.inputs == ["@i:'adc_brd'", "@i:'adc_hfm'"]
    dev.update_subscriptions()
    conv = nc.Converter(got, calibrations=[hf_cal()])
    out = conv.convert(packet(T1, hf0=0.000625))
    # no setup profile in this instance: the value is not scaled from V to mV
    assert abs(out[-1]['hf0'] - 0.01) < 1e-12
