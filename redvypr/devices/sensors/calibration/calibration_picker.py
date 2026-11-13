"""
Choosing a calibration out of the metadata of a redvypr instance (libraries, sensor manager): a window with a
search field and filters, like "Assign sensor ..." of the Items window.

The filters follow what the place of the calibration says: the types of calibration a slot suggests
(``slots: {hf0: {calibration: {types: [...]}}}`` of the item type), the sensor in the slot (serial number and item
type) and the unit the slot delivers (``output``). Calibrations that a device cannot use (``allowed_types``) are
never listed.
"""

import typing

from PyQt6 import QtCore, QtWidgets

from redvypr.devices.sensors.calibration import item_calibration as ic

COLUMNS = ['Sensor', 'Type', 'Date', 'Input -> output', 'Id', 'Library']


def _aware_date(cal):
    return ic._aware(getattr(cal, 'date', None))


def entry_fields(ce) -> typing.List[str]:
    """The texts of a calibration entry (the columns of the window)."""
    cal = ce.calibration
    date = _aware_date(cal)
    sn = getattr(cal, 'sn', '') or ''
    model = getattr(cal, 'sensor_model', '') or ''
    sensor = f'{model}/{sn}' if model not in ic.NO_MODEL else sn
    uin = getattr(cal, 'unit_input', '') or ''
    uout = getattr(cal, 'unit', '') or ''
    return [sensor, getattr(cal, 'calibration_type', '') or '', f'{date:%Y-%m-%d}' if date else '',
            f'{uin} -> {uout}', str(getattr(cal, 'calibration_id', '') or ''), ce.source or '']


def fits_output(cal, output: typing.Optional[dict]) -> bool:
    """
    True if the input unit of a calibration fits what a slot delivers (output: {unit, reference: {unit}}):
    directly (V -> mV) or through the reference of the slot (ratio x R_ref = Ohm). Unknown: fits.
    """
    if not output:
        return True
    uin = (getattr(cal, 'unit_input', '') or '').strip()
    if uin in ('', 'NA'):
        return True
    if ic.slot_factor(output.get('unit', ''), uin) is not None:
        return True
    ref = output.get('reference')
    return isinstance(ref, dict) and ic.unit_factor(ref.get('unit') or 'Ohm', uin) is not None


def filter_entries(entries, words: str = '', types=None, sn: typing.Optional[str] = None,
                   itemtype: typing.Optional[str] = None, newest_only: bool = False,
                   output: typing.Optional[dict] = None, allowed_types=None) -> list:
    """
    The calibration entries that pass the filters, newest first. words: every word must be in the texts of the
    entry (case insensitive); types: calibration types; sn / itemtype: the sensor; newest_only: the latest
    calibration per sensor and type; output: only calibrations that fit what the slot delivers;
    allowed_types: calibration types that are never listed if they are not in it.
    """
    needles = [w.lower() for w in (words or '').split()]
    out = []
    for ce in entries:
        cal = ce.calibration
        ctype = getattr(cal, 'calibration_type', '') or ''
        if allowed_types is not None and ctype not in allowed_types:
            continue
        if types and ctype not in types:
            continue
        if sn and getattr(cal, 'sn', None) != sn:
            continue
        if itemtype and not ic.calibration_fits_type(cal, itemtype):
            continue
        if output is not None and not fits_output(cal, output):
            continue
        text = ' '.join(entry_fields(ce)).lower()
        if any(n not in text for n in needles):
            continue
        out.append(ce)
    out.sort(key=lambda ce: _aware_date(ce.calibration).timestamp() if _aware_date(ce.calibration) else 0.0,
             reverse=True)
    if newest_only:
        seen, latest = set(), []
        for ce in out:                          # newest first: the first of a sensor and type is the latest
            cal = ce.calibration
            key = (getattr(cal, 'sn', None), getattr(cal, 'sensor_model', None), getattr(cal, 'calibration_type', None),
                   ic._channel_key(cal))
            if key not in seen:
                seen.add(key)
                latest.append(ce)
        out = latest
    return out


class CalibrationPickerDialog(QtWidgets.QDialog):
    """Chooses a calibration of the metadata; selected() is its CalibrationEntry."""

    def __init__(self, parent, entries, types=None, sn=None, itemtype=None, output=None, allowed_types=None,
                 title='Calibration from the metadata', hint=''):
        super().__init__(parent)
        self.entries = list(entries)
        self.types, self.sn, self.itemtype = list(types or []), sn, itemtype
        self.output, self.allowed_types = output, allowed_types
        self._shown = []
        self.setWindowTitle(title)
        lay = QtWidgets.QVBoxLayout(self)
        if hint:
            label = QtWidgets.QLabel(hint)
            label.setWordWrap(True)
            lay.addWidget(label)
        self.search = QtWidgets.QLineEdit()
        self.search.setPlaceholderText('filter by serial number, type, id, library, ...')
        lay.addWidget(self.search)
        row = QtWidgets.QHBoxLayout()
        self.only_types = QtWidgets.QCheckBox('type of the slot: ' + ', '.join(self.types) if self.types else
                                              'type of the slot')
        self.only_types.setVisible(bool(self.types))
        self.only_types.setChecked(bool(self.types))
        self.only_sensor = QtWidgets.QCheckBox(f'sensor in the slot: {self.sn}' if self.sn else 'sensor in the slot')
        self.only_sensor.setVisible(bool(self.sn))
        self.only_sensor.setChecked(bool(self.sn))
        self.only_fitting = QtWidgets.QCheckBox('input unit fits the slot')
        self.only_fitting.setVisible(bool(self.output))
        self.only_fitting.setChecked(bool(self.output))
        self.newest = QtWidgets.QCheckBox('latest per sensor')
        for w in (self.only_types, self.only_sensor, self.only_fitting, self.newest):
            row.addWidget(w)
        row.addStretch(1)
        lay.addLayout(row)
        self.table = QtWidgets.QTableWidget(0, len(COLUMNS))
        self.table.setHorizontalHeaderLabels(COLUMNS)
        self.table.setSelectionBehavior(QtWidgets.QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QtWidgets.QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QtWidgets.QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.horizontalHeader().setStretchLastSection(True)
        lay.addWidget(self.table, 1)
        self.detail = QtWidgets.QLabel('')
        self.detail.setWordWrap(True)
        lay.addWidget(self.detail)
        self.buttons = QtWidgets.QDialogButtonBox(QtWidgets.QDialogButtonBox.StandardButton.Ok |
                                                  QtWidgets.QDialogButtonBox.StandardButton.Cancel)
        self.buttons.accepted.connect(self.accept)
        self.buttons.rejected.connect(self.reject)
        lay.addWidget(self.buttons)
        self.search.textChanged.connect(lambda _t: self.fill())
        for w in (self.only_types, self.only_sensor, self.only_fitting, self.newest):
            w.toggled.connect(lambda _on: self.fill())
        self.table.itemSelectionChanged.connect(self.update_detail)
        self.table.itemDoubleClicked.connect(lambda _i: self.accept() if self.selected() else None)
        self.fill()
        self.resize(820, 480)

    def current_filter(self) -> dict:
        return dict(words=self.search.text(),
                    types=self.types if self.only_types.isChecked() else None,
                    sn=self.sn if self.only_sensor.isChecked() else None,
                    itemtype=self.itemtype if self.only_sensor.isChecked() else None,
                    newest_only=self.newest.isChecked(),
                    output=self.output if self.only_fitting.isChecked() else None,
                    allowed_types=self.allowed_types)

    def fill(self):
        self._shown = filter_entries(self.entries, **self.current_filter())
        self.table.setRowCount(len(self._shown))
        for r, ce in enumerate(self._shown):
            for c, text in enumerate(entry_fields(ce)):
                self.table.setItem(r, c, QtWidgets.QTableWidgetItem(text))
        self.table.resizeColumnsToContents()
        if self._shown:
            self.table.selectRow(0)
        self.update_detail()

    def selected(self):
        rows = {i.row() for i in self.table.selectedIndexes()}
        return self._shown[min(rows)] if rows else None

    def update_detail(self):
        ce = self.selected()
        ok = self.buttons.button(QtWidgets.QDialogButtonBox.StandardButton.Ok)
        ok.setEnabled(ce is not None)
        if ce is None:
            self.detail.setText('no calibration matches' if not self._shown else '')
            return
        text = ic.calibration_summary(ce.calibration)
        if not fits_output(ce.calibration, self.output):
            text += f'\nThe input unit {ce.calibration.unit_input} does not fit what the slot delivers ' \
                    f'({self.output.get("unit")}).'
        self.detail.setText(text)
