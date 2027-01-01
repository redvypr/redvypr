"""
Window with the recorded data of a measurement: are its datastreams complete, and the export into files. It uses
redvypr.measurement_data.
"""
import datetime
import logging
import os

import qtawesome
from PyQt6 import QtCore, QtGui, QtWidgets

from redvypr import geodesy
from redvypr import measurement_data as md
from redvypr import project
from redvypr.live_values import format_value
from redvypr.metadata_sources import LoadCancelled
from redvypr.widgets.load_progress import LoadProgress

logger = logging.getLogger('redvypr.measurement_data_widget')
logger.setLevel(logging.INFO)

UTC = datetime.timezone.utc
FORMATS = ((md.NETCDF, 'netCDF', 'All values with their metadata'),
           (md.CSV, 'CSV', 'A table with the datastreams of the measurement, one row per packet'),
           (md.XLSX, 'Excel', 'A sheet for every device, for small amounts of data'))


def _time(t) -> str:
    return '' if t is None else datetime.datetime.fromtimestamp(t, UTC).strftime('%Y-%m-%d %H:%M:%S')


class MeasurementDataWidget(QtWidgets.QWidget):
    COLUMNS = ('Datastream', 'State', 'Packets', 'Interval [s]', 'First [UTC]', 'Last [UTC]', 'Minimum', 'Maximum',
               'Address')

    def __init__(self, redvypr, event, parent=None):
        super().__init__(parent, QtCore.Qt.WindowType.Window)
        self.redvypr, self.event = redvypr, event
        self.result = None
        self.exported = None
        self.setWindowTitle(f'Data of {event.name or event.num}')
        self.header = QtWidgets.QLabel()
        self.table = QtWidgets.QTableWidget(0, len(self.COLUMNS))
        self.table.setHorizontalHeaderLabels(self.COLUMNS)
        self.table.setEditTriggers(QtWidgets.QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QtWidgets.QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.verticalHeader().hide()
        self.table.horizontalHeader().setStretchLastSection(True)
        self.summary = QtWidgets.QLabel()
        self.summary.setTextInteractionFlags(QtCore.Qt.TextInteractionFlag.TextSelectableByMouse)
        self.check_button = QtWidgets.QPushButton(qtawesome.icon('fa5s.sync'), 'Check again')
        self.check_button.clicked.connect(lambda: self.check())
        self.export_box = QtWidgets.QGroupBox('Export')
        form = QtWidgets.QFormLayout(self.export_box)
        row = QtWidgets.QHBoxLayout()
        self.formats = {}
        for kind, name, tip in FORMATS:
            box = self.formats[kind] = QtWidgets.QCheckBox(name)
            box.setToolTip(tip)
            box.toggled.connect(self._update)
            row.addWidget(box)
        row.addStretch(1)
        form.addRow('Files', row)
        self.content = QtWidgets.QComboBox()
        self.content.addItem('Datastreams of the measurement', False)
        self.content.addItem('All data recorded in this time', True)
        self.content.setToolTip('The CSV file always has the datastreams of the measurement only')
        self.content.currentIndexChanged.connect(self._update)
        form.addRow('Content', self.content)
        base = redvypr.project.folder if redvypr.project is not None else os.getcwd()
        self.folder = QtWidgets.QLineEdit(os.path.join(base, project.EXPORTS))
        self.folder.textChanged.connect(self._update)
        browse = QtWidgets.QPushButton('Choose ...')
        browse.clicked.connect(lambda: self.choose_folder())
        row = QtWidgets.QHBoxLayout()
        row.addWidget(self.folder, 1)
        row.addWidget(browse)
        form.addRow('Folder', row)
        self.message = QtWidgets.QLabel()
        for label in (self.header, self.summary, self.message):
            label.setWordWrap(True)
        self.message.setTextInteractionFlags(QtCore.Qt.TextInteractionFlag.TextSelectableByMouse)
        form.addRow(self.message)
        self.export_button = QtWidgets.QPushButton(qtawesome.icon('fa5s.file-export'), 'Export')
        self.export_button.clicked.connect(lambda: self.export())
        self.open_button = QtWidgets.QPushButton(qtawesome.icon('fa5s.folder-open'), 'Open folder')
        self.open_button.clicked.connect(
            lambda: QtGui.QDesktopServices.openUrl(QtCore.QUrl.fromLocalFile(self.exported.folder)))
        row = QtWidgets.QHBoxLayout()
        row.addWidget(self.export_button)
        row.addWidget(self.open_button)
        row.addStretch(1)
        form.addRow(row)
        top = QtWidgets.QHBoxLayout()
        top.addWidget(self.header, 1)
        top.addWidget(self.check_button)
        layout = QtWidgets.QVBoxLayout(self)
        layout.addLayout(top)
        layout.addWidget(self.table, 1)
        layout.addWidget(self.summary)
        layout.addWidget(self.export_box)
        self.resize(1000, 560)
        self.formats[md.NETCDF].setChecked(True)
        self._show_header()
        self._update()

    def _present_event(self):
        """The event as it is now, e.g. ended or with other datastreams since the window was opened."""
        from redvypr import events
        return next((e for e in events.of_redvypr(self.redvypr) if e.id == self.event.id), self.event)

    def _show_header(self):
        event = self.event
        end = event.tend or datetime.datetime.now(UTC)
        seconds = (end - event.tstart).total_seconds()
        duration = f'{seconds:.0f} s' if seconds < 120 else geodesy.format_duration(seconds)
        self.header.setText(f'{event.name or event.num}: {event.tstart.astimezone(UTC):%Y-%m-%d %H:%M:%S} to '
                            + (f'{end.astimezone(UTC):%Y-%m-%d %H:%M:%S} UTC' if event.tend else 'now, it is still running')
                            + f' ({duration})')

    def _recording(self, progress) -> md.Recording:
        return md.Recording(self.event, md.candidates(self.redvypr), progress)

    # --- check ---
    def check(self) -> bool:
        """Reads the data and shows what there is. False if it was cancelled or failed."""
        self.event = self._present_event()
        self._show_header()
        self.result = None
        try:
            with LoadProgress(self, 'Data of the measurement') as progress, self._recording(progress) as recording:
                self.result = md.check(recording, progress)
                searched = recording.searched
        except LoadCancelled:
            self._fill('The check was cancelled.')
            return False
        except Exception as e:
            logger.warning('measurement not checked', exc_info=True)
            self._fill(f'The data could not be checked: {e}')
            return False
        self._fill(self._summary(searched))
        return True

    def _summary(self, searched: int) -> str:
        result = self.result
        if result.packets:
            lines = [f'{result.packets} packets of {", ".join(result.devices)} in {", ".join(result.databases[:5])}'
                     + (f' and {len(result.databases) - 5} more databases' if len(result.databases) > 5 else '') + '.']
            if not result.streams:
                lines.append('The measurement has no datastreams. Choose them in its form (Edit ...), or export all data.')
        elif searched:
            lines = [f'No data of this time in {searched} database{"s" if searched > 1 else ""}.']
        else:
            lines = ['There is no database to search in. Data are found if they were recorded with the SQLite or the '
                     'TimescaleDB writer. Other databases are added with Project, Files ..., Add data.']
        return '\n'.join(lines + result.problems[:5] + md.writer_notes(self.redvypr, self.event))

    def _fill(self, text: str):
        self.summary.setText(text)
        streams = self.result.streams if self.result is not None else []
        self.table.setRowCount(len(streams))
        for row, s in enumerate(streams):
            cells = (s.name, s.state(self.result), str(s.num), '' if s.interval is None else f'{s.interval:.3g}',
                     _time(s.t_first), _time(s.t_last), '' if s.minimum is None else format_value(s.minimum),
                     '' if s.maximum is None else format_value(s.maximum), s.address)
            for column, cell in enumerate(cells):
                item = QtWidgets.QTableWidgetItem(cell)
                item.setToolTip(cell)
                self.table.setItem(row, column, item)
            gaps = [f'{_time(a)} to {_time(b)}' for a, b in s.gaps[:20]]
            if s.num and gaps:
                self.table.item(row, 1).setToolTip('\n'.join(['Without data:'] + gaps + ['...'] * (len(s.gaps) > 20)))
        self.table.resizeColumnsToContents()
        has_streams = any(s.num for s in streams)
        self.content.model().item(0).setEnabled(has_streams)
        if not has_streams and self.result is not None and self.result.packets:
            self.content.setCurrentIndex(1)
        self._update()

    # --- export ---
    def _update(self, *_args):
        packets = self.result is not None and self.result.packets > 0
        has_streams = packets and any(s.num for s in self.result.streams)
        self.formats[md.CSV].setEnabled(has_streams)
        if packets and not has_streams:
            self.formats[md.CSV].setChecked(False)
        self.export_button.setEnabled(bool(packets and self.folder.text().strip() and self.chosen_formats()
                                           and (has_streams or self.content.currentData())))
        self.open_button.setEnabled(self.exported is not None)

    def chosen_formats(self) -> list:
        return [kind for kind, box in self.formats.items() if box.isChecked()]

    def choose_folder(self):
        folder = QtWidgets.QFileDialog.getExistingDirectory(self, 'Folder of the exports', self.folder.text())
        if folder:
            self.folder.setText(os.path.normpath(folder))

    def export(self) -> bool:
        """Writes the files. A running measurement is checked again, it has more data now."""
        if self.event.running and not self.check():
            return False
        try:
            with LoadProgress(self, 'Export') as progress, self._recording(progress) as recording:
                if self.event.running:          # the same period as checked
                    recording.t_end = self.result.t_end
                self.exported = md.export(recording, os.path.abspath(self.folder.text().strip()), self.chosen_formats(),
                                          result=self.result, everything=self.content.currentData(),
                                          metadata=self.redvypr._copy_metadata(), hostinfo=self.redvypr.hostinfo,
                                          progress=progress)
        except LoadCancelled:
            self.message.setText('The export was cancelled, no files are left.')
            return False
        except Exception as e:
            logger.warning('measurement not exported', exc_info=True)
            self.message.setText(f'Not exported: {e}')
            return False
        finally:
            self._update()
        names = ', '.join(os.path.basename(f) for f in self.exported.files)
        self.message.setText('\n'.join([f'{self.exported.packets} packets written into {self.exported.folder}: {names}']
                                       + self.exported.warnings[:5]))
        return True


def show_data(redvypr, event, parent=None) -> MeasurementDataWidget:
    """Opens the window and checks the data."""
    widget = MeasurementDataWidget(redvypr, event, parent)
    widget.setAttribute(QtCore.Qt.WidgetAttribute.WA_DeleteOnClose)
    widget.show()
    QtCore.QTimer.singleShot(0, widget.check)
    return widget
