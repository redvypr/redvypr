"""
Form for the metadata of the whole setup (Metadata window, area Datastreams & Setup): cruise, location, contact, ...
They are metadata of all data of this computer ('@h:<host>') or of all data ('@'), marked as persistent, so they
also apply after a restart. They are saved in the configuration.
"""
import datetime
import logging
import typing

from PyQt6 import QtCore, QtWidgets

import redvypr.metadata as redvypr_metadata
from redvypr.redvypr_datadict import commandpacket
from redvypr.redvypr_address import RedvyprAddress

logger = logging.getLogger('redvypr.widgets.setup')

#: key -> (label, hint). Not 'description': all datastreams without an own one would get it
FIELDS = {'cruise': ('Cruise or project', 'e.g. EMB300'),
          'location': ('Location', 'e.g. Gotland Basin. A device can have its own one'),
          'platform': ('Platform', 'e.g. the ship or the laboratory'),
          'user': ('Contact', 'name, email'),
          'setup_description': ('Description', 'What is measured, how is it set up')}
SCOPES = {'host': 'the data of this computer', 'all': 'all data, also of other computers'}


def setup_address(redvypr, scope: str = 'host') -> str:
    if scope == 'all':
        return '@'
    return RedvyprAddress(host=redvypr.hostinfo['host']).to_address_string()


def current_entries(redvypr, address: str) -> dict:
    """{key: entry} of the entries at exactly this address which are valid now and have no context."""
    now = datetime.datetime.now(datetime.timezone.utc)
    out = {}
    for entry in redvypr._copy_metadata().get(address, []):
        constraints = entry.get('constraints') or {}
        begin = redvypr_metadata.to_datetime(constraints.get('valid_from'))
        end = redvypr_metadata.to_datetime(constraints.get('valid_until'))
        if (begin is None or begin <= now) and (end is None or now < end) and not redvypr_metadata.get_context(constraints):
            out[entry['key']] = entry
    return out


def write_setup(redvypr, address: str, values: dict, valid_from: typing.Optional[datetime.datetime] = None) -> list:
    """
    Writes the changed values ({key: text}), valid from a time on (default now). An empty text ends the entry, it
    stays in the history. Returns the changed keys.
    """
    valid_from = valid_from or datetime.datetime.now(datetime.timezone.utc)
    known, changed = current_entries(redvypr, address), []
    stored = {address: redvypr._copy_metadata().get(address, [])}
    for key, text in values.items():
        text, entry = text.strip(), known.get(key)
        if text == ('' if entry is None else str(entry['value'])):
            continue
        if text:
            redvypr_metadata.add_metadata_to_entries(
                redvypr_metadata.create_metadata_dict(address, {key: text}, constraints={'persistent': True},
                                                      valid_from=valid_from, hostinfo=redvypr.hostinfo), stored)
        else:
            begin = redvypr_metadata.to_datetime((entry.get('constraints') or {}).get('valid_from'))
            if begin is not None and valid_from <= begin:
                raise ValueError(f'{key} is only valid since {begin:%Y-%m-%d %H:%M:%S} UTC, it cannot end before')
            for e in stored[address]:
                if e == entry:
                    e['constraints']['valid_until'] = valid_from.isoformat()
        changed.append(key)
    if changed:         # an entry can only be shortened by replacing it, in one step like Redvypr.add_item()
        packet = commandpacket(command='reply')
        packet['_metadata_remove'] = {address: {'keys': [], 'mode': 'exact'}}
        packet['_metadata'] = stored
        redvypr.redvyprqueue.put(packet)
        redvypr.redvyprreplyqueue.get()
    return changed


class SetupWidget(QtWidgets.QWidget):
    """The form. Values which are not saved yet are kept while the metadata change."""
    saved = QtCore.pyqtSignal(list)         # changed keys

    def __init__(self, redvypr_instance, parent=None):
        super().__init__(parent)
        self.redvypr = redvypr_instance
        self._loaded = {}
        layout = QtWidgets.QVBoxLayout(self)
        form = QtWidgets.QFormLayout()
        self.scope = QtWidgets.QComboBox()
        for scope, text in SCOPES.items():
            self.scope.addItem(text, scope)
        self.scope.setToolTip('Other computers: connected redvypr instances whose data arrive here')
        self.scope.currentIndexChanged.connect(lambda _i: self.load())
        form.addRow('Applies to', self.scope)
        self.edits = {}
        for key, (label, hint) in FIELDS.items():
            if key == 'setup_description':
                edit = self.edits[key] = QtWidgets.QPlainTextEdit(placeholderText=hint)
                edit.setMaximumHeight(120)
            else:
                edit = self.edits[key] = QtWidgets.QLineEdit(placeholderText=hint)
            edit.setToolTip(f'Metadata key: {key}')
            edit.textChanged.connect(self._edited)
            form.addRow(label, edit)
        self.use_time = QtWidgets.QCheckBox('Valid from')
        self.use_time.setToolTip('Off: the changes are valid from now on')
        self.valid_from = QtWidgets.QDateTimeEdit(QtCore.QDateTime.currentDateTimeUtc())
        self.valid_from.setTimeZone(QtCore.QTimeZone.utc())
        self.valid_from.setDisplayFormat('yyyy-MM-dd HH:mm:ss UTC')
        self.valid_from.setEnabled(False)
        self.use_time.toggled.connect(self.valid_from.setEnabled)
        form.addRow(self.use_time, self.valid_from)
        layout.addLayout(form)
        row = QtWidgets.QHBoxLayout()
        self.message = QtWidgets.QLabel(wordWrap=True)
        row.addWidget(self.message, 1)
        self.btn_reset = QtWidgets.QPushButton('Reset')
        self.btn_reset.clicked.connect(self.load)
        self.btn_apply = QtWidgets.QPushButton('Apply')
        self.btn_apply.clicked.connect(self.apply)
        row.addWidget(self.btn_reset)
        row.addWidget(self.btn_apply)
        layout.addLayout(row)
        layout.addStretch(1)
        self.load()

    @property
    def address(self) -> str:
        return setup_address(self.redvypr, self.scope.currentData())

    @staticmethod
    def _text(edit) -> str:
        return edit.toPlainText() if isinstance(edit, QtWidgets.QPlainTextEdit) else edit.text()

    def values(self) -> dict:
        return {key: self._text(edit) for key, edit in self.edits.items()}

    @property
    def edited(self) -> bool:
        return any(text.strip() != self._loaded.get(key, '') for key, text in self.values().items())

    def load(self, *_args):
        """The values of the metadata, edited ones are dropped."""
        entries = current_entries(self.redvypr, self.address)
        self._loaded = {key: str(entries[key]['value']) if key in entries else '' for key in self.edits}
        for key, edit in self.edits.items():
            (edit.setPlainText if isinstance(edit, QtWidgets.QPlainTextEdit) else edit.setText)(self._loaded[key])
        self.message.setText('')
        self._edited()

    def refresh(self):
        if not self.edited:
            self.load()

    def _edited(self, *_args):
        self.btn_apply.setEnabled(self.edited)
        self.btn_reset.setEnabled(self.edited)

    def apply(self, *_args) -> list:
        t = datetime.datetime.fromtimestamp(self.valid_from.dateTime().toMSecsSinceEpoch() / 1000, datetime.timezone.utc) \
            if self.use_time.isChecked() else None
        try:
            changed = write_setup(self.redvypr, self.address, self.values(), t)
        except Exception as e:
            logger.debug('setup not written', exc_info=True)
            self.message.setStyleSheet('color: red')
            self.message.setText(str(e))
            return []
        self.load()
        self.message.setStyleSheet('')
        self.message.setText('Changed: ' + ', '.join(FIELDS[k][0] for k in changed) + '. Save the configuration to keep it.')
        self.saved.emit(changed)
        return changed
