"""
Choosing a calibration out of the metadata (calibration_picker) and taking it in the calibration dialog of the
norlog ADC channel ("From metadata ...").
"""
import datetime
import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6 import QtWidgets

from redvypr.devices.norlog import norlog_gateway as ng
from redvypr.devices.sensors.calibration import calibration_picker as cp
from redvypr.devices.sensors.calibration.calibration_models import (
    CalibrationHeatFlow, CalibrationLinearFactor, CalibrationNTC)
from redvypr.devices.sensors.calibration.item_calibration import CalibrationEntry

UTC = datetime.timezone.utc


def d(y, m=1, day=1):
    return datetime.datetime(y, m, day, tzinfo=UTC)


def entries():
    ntc_old = CalibrationNTC(sn='0042', date=d(2025), coeff=[2.8e-4, 1.1e-3], sensor_model='ntc_sensor')
    ntc_new = CalibrationNTC(sn='0042', date=d(2026, 5), coeff=[2.9e-4, 1.2e-3], sensor_model='ntc_sensor')
    ntc_other = CalibrationNTC(sn='0099', date=d(2026), coeff=[2.8e-4, 1.1e-3], sensor_model='ntc_sensor')
    hf = CalibrationHeatFlow(sn='1158', date=d(2026, 2), coeff=0.016, sensor_model='hf_sensor')
    lin_v = CalibrationLinearFactor(sn='LV', date=d(2026), coeff=2.0, unit='K', unit_input='V')
    return [CalibrationEntry(c, 'addr', 'library:inv') for c in (ntc_old, ntc_new, ntc_other, hf, lin_v)]


def sns(es):
    return [e.calibration.sn for e in es]


def test_filter_by_type_sensor_search_and_latest():
    es = entries()
    assert len(cp.filter_entries(es)) == 5
    ntc = cp.filter_entries(es, types=['ntc'])
    assert sns(ntc) == ['0042', '0099', '0042'] and ntc[0].calibration.date == d(2026, 5)       # newest first
    assert sns(cp.filter_entries(es, sn='0042', itemtype='ntc_sensor')) == ['0042', '0042']
    assert sns(cp.filter_entries(es, sn='0042', itemtype='hf_sensor')) == []                    # other type
    assert len(cp.filter_entries(es, sn='0042', newest_only=True)) == 1
    assert sns(cp.filter_entries(es, words='1158 heatflow')) == ['1158']
    assert sns(cp.filter_entries(es, words='nothing')) == []
    # a device that can not use a type never gets it
    assert 'ntc' not in {e.calibration.calibration_type for e in cp.filter_entries(es, allowed_types=('polynom',
                                                                                                      'heatflow'))}


def test_filter_by_the_unit_the_slot_delivers():
    es = entries()
    volts = {'unit': 'V'}
    ratio = {'unit': '1', 'reference': {'field': 'R1', 'unit': 'Ohm'}}
    # volts: heat flux (mV) and the linear factor in V fit, an NTC (Ohm) does not
    assert sorted(sns(cp.filter_entries(es, output=volts))) == ['1158', 'LV']
    # ratio with R_ref in Ohm: only the NTCs (Ohm)
    assert set(sns(cp.filter_entries(es, output=ratio))) == {'0042', '0099'}
    assert cp.fits_output(es[3].calibration, None)


def test_dialog_preselects_the_sensor_of_the_slot_and_returns_the_choice():
    qapp = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    dlg = cp.CalibrationPickerDialog(None, entries(), types=['ntc'], sn='0042', itemtype='ntc_sensor',
                                     output={'unit': '1', 'reference': {'unit': 'Ohm'}})
    assert dlg.table.rowCount() == 2 and dlg.selected().calibration.date == d(2026, 5)
    dlg.only_sensor.setChecked(False)
    assert dlg.table.rowCount() == 3
    dlg.search.setText('0099')
    assert dlg.table.rowCount() == 1 and dlg.selected().calibration.sn == '0099'
    dlg.search.setText('xxx')
    assert dlg.selected() is None
    dlg.close()
    assert qapp is not None


def test_calibration_dialog_takes_an_ntc_with_r_ref_of_the_slot():
    qapp = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    ce = entries()[1]
    dlg = ng.AdcCalibrationDialog(None, 'adc_brd.ntc0', '1', None, 0.5, board_scale=(10002.7, 'R1 of BO-3'),
                                  catalog=lambda: entries())
    assert dlg.take_redvypr_calibration(ce.calibration, 'library:inv', ask_scale=False)
    assert dlg.current_kind() == 'ntc' and float(dlg.scale.text()) == 10002.7
    assert 'R_ref = R1 of BO-3' in dlg.preview.text()
    dlg.close()
    assert qapp is not None


def test_calibration_dialog_takes_a_heat_flux_calibration():
    qapp = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    ce = entries()[3]
    dlg = ng.AdcCalibrationDialog(None, 'adc_brd.hf0', 'V', None, 0.001, catalog=lambda: entries())
    assert dlg.take_redvypr_calibration(ce.calibration, 'library:inv', ask_scale=False)
    assert dlg.current_kind() == 'poly' and dlg.unit.text() == 'W/m2'
    assert abs(float(dlg.coeffs[1].text()) - 16.0) < 1e-9          # 0.016 W m-2 mV-1 -> 16 W m-2 V-1
    dlg.close()
    assert qapp is not None
