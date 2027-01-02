"""Dialog which lets the events go into a SQLite database, usually together with the data (redvypr.events.use_database)."""
import logging
import os

from PyQt6 import QtCore, QtWidgets

from redvypr import events, project
from redvypr import metadata_sources as ms
from redvypr.stations import same_path

logger = logging.getLogger('redvypr.event_database_widget')
TITLE = 'Events in the database'


class EventDatabaseDialog(QtWidgets.QDialog):
    def __init__(self, redvypr, parent=None):
        super().__init__(parent)
        self.redvypr = redvypr
        self.setWindowTitle(TITLE)
        self.setMinimumWidth(640)
        text = QtWidgets.QLabel('New events and measurements are saved into a SQLite database, at once and also while '
                                'nothing is recorded. Stations, sensors and calibrations stay in their libraries.')
        text.setWordWrap(True)
        self.path = QtWidgets.QLineEdit(events.database_path(redvypr) or '')
        choose = QtWidgets.QPushButton('Choose ...')
        choose.clicked.connect(self.choose)
        row = QtWidgets.QHBoxLayout()
        row.addWidget(self.path)
        row.addWidget(choose)
        self.writer = QtWidgets.QComboBox()
        self.writer.setToolTip('The writer continues this file after every start, without a new file every hour')
        for device in events.sqlite_writers(redvypr):
            self.writer.addItem(f'by {device.name}', device)
        if not self.writer.count():
            self.writer.addItem('by a new SQLite writer', 'new')
        self.writer.addItem('no, only the events', None)
        self.move = QtWidgets.QCheckBox('Move the existing events into the database, out of their libraries')
        self.move.setChecked(True)
        self.info = QtWidgets.QLabel()
        self.info.setWordWrap(True)
        self.buttons = QtWidgets.QDialogButtonBox(QtWidgets.QDialogButtonBox.StandardButton.Ok |
                                                  QtWidgets.QDialogButtonBox.StandardButton.Cancel)
        self.buttons.accepted.connect(self.accept)
        self.buttons.rejected.connect(self.reject)
        form = QtWidgets.QFormLayout()
        form.addRow('Database', row)
        form.addRow('Data into the same file', self.writer)
        form.addRow('', self.move)
        layout = QtWidgets.QVBoxLayout(self)
        layout.addWidget(text)
        layout.addLayout(form)
        layout.addWidget(self.info)
        layout.addWidget(self.buttons)
        self.path.textChanged.connect(self.update_info)
        self.update_info()

    def choose(self):
        path, _filter = QtWidgets.QFileDialog.getSaveFileName(
            self, TITLE, self.path.text() or 'events.sqlite', 'SQLite (*.sqlite *.sqlite3 *.db)',
            options=QtWidgets.QFileDialog.Option.DontConfirmOverwrite)
        if path:
            self.path.setText(path if ms.is_sqlite_library(path) else path + '.sqlite')

    def update_info(self):
        path = self.path.text().strip()
        found = events.of_redvypr(self.redvypr)
        elsewhere = [e for e in found if not same_path(self.redvypr.library_of(e.address) or '', path)] if path else found
        self.move.setText(f'Move the existing events ({len(elsewhere)}) into the database, out of their libraries')
        self.move.setVisible(bool(elsewhere))
        valid = ms.is_sqlite_library(path)
        self.buttons.button(QtWidgets.QDialogButtonBox.StandardButton.Ok).setEnabled(valid)
        self.info.setText('' if valid else f'The name of the file ends with {", ".join(ms.SQLITE_SUFFIXES)}.')

    def accept(self):
        writer = self.writer.currentData(QtCore.Qt.ItemDataRole.UserRole)
        try:
            if writer == 'new':
                before = events.sqlite_writers(self.redvypr)
                self.redvypr.add_device(devicemodulename=project.WRITERS['sqlite'][0])
                writer = next(d for d in events.sqlite_writers(self.redvypr) if d not in before)
            restart = events.use_database(self.redvypr, os.path.abspath(self.path.text().strip()),
                                          move=not self.move.isHidden() and self.move.isChecked(), writer=writer)
        except Exception as e:
            logger.warning('the events are not in the database', exc_info=True)
            QtWidgets.QMessageBox.critical(self, TITLE, str(e))
            return
        if restart:
            QtWidgets.QMessageBox.information(self, TITLE, f'{writer.name} is running and writes into its present file '
                                              'until it is started again.')
        super().accept()
