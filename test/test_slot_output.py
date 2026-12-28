"""
The output of a slot (item type, key 'output'): what the slot delivers to the calibration of the sensor in it.
Ratio (unit '1') with a reference R_ref = field R1 of the board; the standard NTC calibration (input Ohm) works.
"""
import datetime

from redvypr import items
from redvypr.devices.norlog import norlog_items
from redvypr.devices.sensors.calibration import item_calibration as ic
from redvypr.devices.sensors.calibration.calibration_models import CalibrationLinearFactor, CalibrationNTC

import test_item_calibration as tic

T1 = tic.T1
X = 10000.0 / 10002.7                    # ratio of an NTC of 10 kOhm against R1 = 10002.7 Ohm


def found_of(storage, channel='ntc0'):
    return items.get_items(storage, f"{channel} @ i:'adc_brd' and di:'AA'", at_time=T1)


def test_breakout_slots_declare_calibration_and_output():
    slots = norlog_items.BreakoutBoardV01.SLOTS
    assert slots['ntc0']['calibration']['types'] == ['ntc']
    assert slots['ntc0']['output'] == {'unit': '1', 'reference': {'field': 'R1', 'nominal': 10000}}
    assert slots['hf0']['output'] == {'unit': 'V'} and 'heatflow' in slots['hf0']['calibration']['types']


def test_standard_ntc_calibration_gets_ohm_from_the_ratio_and_r1():
    s = tic.setup_storage()
    f = found_of(s)
    owner, slot, spec = ic.slot_of(f)
    assert owner.ref == 'breakout_board_v01/BO-3' and slot == 'ntc0' and ic.slot_output(spec)['unit'] == '1'
    res = ic.apply_calibration(s, 'ntc0 @ i:\'adc_brd\' and di:\'AA\'', X, at_time=T1, calibrations=[tic.ntc_cal()])
    assert res.ok and abs(res.value - 25.0) < 1e-9
    assert res.scale == 10002.7 and res.scale_source == 'R1 of breakout_board_v01/BO-3'
    # kOhm input: R_ref converted
    cal = tic.ntc_cal()
    cal = CalibrationNTC(sn=cal.sn, date=cal.date, coeff=cal.coeff, unit_input='kOhm')
    res = ic.apply_calibration(s, "ntc0 @ i:'adc_brd' and di:'AA'", X, at_time=T1, calibrations=[cal])
    assert abs(res.scale - 10.0027) < 1e-12


def test_a_calibration_on_the_ratio_does_not_use_r_ref():
    s = tic.setup_storage()
    cal = CalibrationLinearFactor(sn='0042', coeff=2.0, unit='K', unit_input='1', date=tic.T0)
    res = ic.apply_calibration(s, "ntc0 @ i:'adc_brd' and di:'AA'", 0.5, at_time=T1, calibrations=[cal])
    assert res.value == 1.0 and res.scale == 1.0 and res.ok


def test_units_that_do_not_fit_are_reported():
    s = tic.setup_storage()
    cal = CalibrationLinearFactor(sn='0042', coeff=2.0, unit='K', unit_input='V', date=tic.T0)
    res = ic.apply_calibration(s, "ntc0 @ i:'adc_brd' and di:'AA'", 0.5, at_time=T1, calibrations=[cal])
    assert res.value is None
    assert 'does not fit the input unit V' in res.problems[-1]


def test_slot_factor_rules():
    assert ic.slot_factor('V', 'mV') == 1000.0
    assert ic.slot_factor('V', 'V') == 1.0
    assert ic.slot_factor('V', 'NA') == 1.0
    assert ic.slot_factor('1', '1') == 1.0
    assert ic.slot_factor('1', 'Ohm') is None and ic.slot_factor('V', '1') is None
    assert ic.slot_factor('V', 'Ohm') is None


def test_no_r1_uses_the_nominal_value_and_says_so():
    s = tic.setup_storage(r1=None)
    res = ic.apply_calibration(s, "ntc0 @ i:'adc_brd' and di:'AA'", 1.0, at_time=T1, calibrations=[tic.ntc_cal()])
    assert abs(res.value - 25.0) < 1e-9 and res.scale_source == 'nominal 10000' and not res.ok
    assert res.problems == ['no R1 of the board, nominal 10000 used']


def test_heat_flux_slot_delivers_volts_to_a_millivolt_calibration():
    s = tic.setup_storage()
    items.add_item(s, items.Item(itemtype='hf_sensor', id='HF-1', parent='breakout_board_v01/BO-3', slot='hf0'),
                   valid_from=tic.T0)
    cal = CalibrationLinearFactor(sn='HF-1', coeff=16.0, unit='W/m2', unit_input='mV', date=tic.T0,
                                  sensor_model='hf_sensor')
    res = ic.apply_calibration(s, "hf0 @ i:'adc_brd' and di:'AA'", 0.000625, at_time=T1, calibrations=[cal])
    assert res.ok and abs(res.value - 10.0) < 1e-9 and res.scale_source == 'V -> mV x1000'


def test_channel_slot_without_a_sensor():
    s = tic.setup_storage()
    owner, slot, spec = items.channel_slot(s, "hf1 @ i:'adc_brd' and di:'AA'", at_time=T1)
    assert owner.ref == 'breakout_board_v01/BO-3' and slot == 'hf1'
    assert spec['calibration']['types'] == ['hf_sensor', 'heatflow', 'linearfactor', 'polynom']
    assert items.channel_slot(s, "temp @ i:'adc_brd' and di:'AA'", at_time=T1)[0] is None
    assert items.channel_slot(s, "hf1 @ i:'adc_brd' and di:'ZZ'", at_time=T1)[0] is None
