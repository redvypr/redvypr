"""The window to download maps of a region (map_download) and to show them as layers."""
import logging
import os
import threading

from PyQt6 import QtCore, QtWidgets

from redvypr.devices.plot import map_download as download
from redvypr.devices.plot.map_geography import Region
from redvypr.project import MAPS

logger = logging.getLogger('redvypr.device.map_download')

FOLDER = 'downloads'            # in the folder maps of the project
CHECKED = QtCore.Qt.CheckState.Checked
NAME, RESOLUTION, SIZE, STATE = range(4)


def size_text(size) -> str:
    return f'{size / 1e6:.1f} MB' if size < 10e6 else f'{size / 1e6:.0f} MB'


class DownloadDialog(QtWidgets.QDialog):
    """Datasets with check boxes, the region and the progress. The download goes on when the window is closed."""
    progressed = QtCore.pyqtSignal(object, float, float)        # dataset, bytes, all
    finished_one = QtCore.pyqtSignal(object, object)            # dataset, Result or exception
    ended = QtCore.pyqtSignal()

    def __init__(self, mapplot, datasets=download.DATASETS):
        super().__init__(mapplot)
        self.map, self.datasets = mapplot, datasets
        self.running = False
        self.progress = None
        self.setWindowTitle('Download maps')
        layout = QtWidgets.QVBoxLayout(self)
        self.table = QtWidgets.QTreeWidget()
        self.table.setRootIsDecorated(False)
        self.table.setHeaderLabels(['Data', 'Resolution', 'Download', 'State'])
        self.items = {}
        for dataset in datasets:
            item = self.items[dataset.key] = QtWidgets.QTreeWidgetItem([dataset.name, dataset.resolution, '', ''])
            item.setFlags(item.flags() | QtCore.Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(NAME, QtCore.Qt.CheckState.Unchecked)
            self.table.addTopLevelItem(item)
        self.table.currentItemChanged.connect(self._describe)
        self.table.itemChanged.connect(self._update_button)
        layout.addWidget(self.table, 1)
        self.description = QtWidgets.QLabel(wordWrap=True, openExternalLinks=True)
        self.description.setMinimumHeight(5 * self.fontMetrics().height())
        self.description.setAlignment(QtCore.Qt.AlignmentFlag.AlignTop)
        layout.addWidget(self.description)
        row = QtWidgets.QHBoxLayout()
        self.borders = {}
        for name, limit in (('West', 360), ('East', 540), ('South', 90), ('North', 90)):
            spin = self.borders[name] = QtWidgets.QDoubleSpinBox(minimum=-limit, maximum=limit, decimals=2, singleStep=0.1, suffix='°')
            spin.valueChanged.connect(self._region_changed)
            row.addWidget(QtWidgets.QLabel(name))
            row.addWidget(spin)
        self.view_button = QtWidgets.QPushButton('View of the map')
        self.view_button.clicked.connect(self.use_view)
        row.addWidget(self.view_button)
        layout.addLayout(row)
        self.again = QtWidgets.QCheckBox('Download again what is already there')
        self.again.toggled.connect(self._region_changed)
        layout.addWidget(self.again)
        self.place = QtWidgets.QLabel(wordWrap=True)
        layout.addWidget(self.place)
        note = QtWidgets.QLabel('The maps are not made for navigation.')
        layout.addWidget(note)
        row = QtWidgets.QHBoxLayout()
        self.bar = QtWidgets.QProgressBar(maximum=1000)
        self.bar.setVisible(False)
        row.addWidget(self.bar, 1)
        row.addStretch()
        self.start_button = QtWidgets.QPushButton('Download')
        self.start_button.clicked.connect(self.start)
        self.cancel_button = QtWidgets.QPushButton('Cancel', enabled=False)
        self.cancel_button.clicked.connect(self.cancel)
        close = QtWidgets.QPushButton('Close')
        close.setToolTip('A running download goes on')
        close.clicked.connect(self.close)
        for button in (self.start_button, self.cancel_button, close):
            button.setAutoDefault(False)
            row.addWidget(button)
        layout.addLayout(row)
        self.progressed.connect(self._show_progress)
        self.finished_one.connect(self._one_finished)
        self.ended.connect(self._all_finished)
        self.resize(720, 460)
        self.use_view()
        self.table.setCurrentItem(self.table.topLevelItem(0))
        for column, width in ((NAME, 230), (RESOLUTION, 90), (SIZE, 90)):
            self.table.setColumnWidth(column, width)

    # --- region ---
    def use_view(self):
        region = self.map.view_region() or self.map.projection.region
        for name, value in zip(self.borders, (region.lon_min, region.lon_max, region.lat_min, region.lat_max)):
            self.borders[name].blockSignals(True)
            self.borders[name].setValue(value)
            self.borders[name].blockSignals(False)
        self._region_changed()

    def region(self) -> Region:
        west, east, south, north = (spin.value() for spin in self.borders.values())
        if east <= west or north <= south:
            raise download.DownloadError('East has to be larger than West and North larger than South')
        return Region(west, east, south, north)

    def folder(self) -> str:
        """Where the maps are saved, '' if this is not known yet."""
        project = getattr(self.map.redvypr, 'project', None)
        return os.path.join(project.folder, MAPS, FOLDER) if project is not None else self.map.config.download_folder

    def _region_changed(self, *_args):
        """Size of each download for the region."""
        if self.running:
            return
        folder = self.folder()
        self.place.setText(f'Saved in {folder}' if folder else 'There is no project: the folder is asked for')
        self.table.blockSignals(True)
        for dataset in self.datasets:
            size = state = ''
            try:
                region = dataset.region(self.region())
                size = f'about {size_text(dataset.size(region))}'
                if folder and dataset.exists(region, folder):
                    state = 'already there'
                    size = size if self.again.isChecked() else ''
            except download.DownloadError as e:
                state = str(e)
            self._set(dataset, size, state)
        self.table.blockSignals(False)
        self._update_button()

    def _set(self, dataset, size=None, state=None):
        item = self.items[dataset.key]
        for column, text in ((SIZE, size), (STATE, state)):
            if text is not None:
                item.setText(column, text)
                item.setToolTip(column, text)

    def _describe(self, *_args):
        dataset = self.datasets[max(0, self.table.indexOfTopLevelItem(self.table.currentItem()))]
        self.description.setText(f'<b>{dataset.name}</b>: {dataset.about}.<br>License: {dataset.license}<br>'
                                 f'Source: <a href="{dataset.page}">{dataset.page}</a>')

    def chosen(self) -> list:
        return [d for d in self.datasets if self.items[d.key].checkState(NAME) == CHECKED]

    def _update_button(self, *_args):
        self.start_button.setEnabled(not self.running and bool(self.chosen()))

    # --- download ---
    def start(self):
        chosen = self.chosen()
        try:
            region = self.region()
        except download.DownloadError:
            return                      # it is shown in the table
        folder = self.folder()
        if not folder:
            folder = QtWidgets.QFileDialog.getExistingDirectory(self, 'Save the maps in')
            if not folder:
                return
            self.map.config.download_folder = folder
            self._region_changed()
        again = self.again.isChecked()
        progress = self.progress = download.Progress()
        self.running = True
        self.failed = 0
        for widget in (*self.borders.values(), self.view_button, self.again):
            widget.setEnabled(False)
        self.cancel_button.setEnabled(True)
        self.bar.setVisible(True)
        for dataset in chosen:
            self._set(dataset, state='waiting')

        def work():
            for dataset in chosen:
                last = [0.0]

                def report(done, total):
                    if done - last[0] > total / 200 or done < last[0]:
                        last[0] = done
                        self.progressed.emit(dataset, float(done), float(total))
                progress.report = report
                try:
                    self.progressed.emit(dataset, 0.0, 0.0)
                    result = dataset.download(region, folder, progress, again)
                except Exception as e:
                    if not isinstance(e, (ValueError, download.Cancelled)):
                        logger.warning(f'{dataset.name} not downloaded', exc_info=True)
                    result = e
                self.finished_one.emit(dataset, result)
                if progress.stopped.is_set():
                    break
            self.ended.emit()

        def guarded():
            try:
                work()
            except RuntimeError:        # the map has been closed
                pass
        self._update_button()
        threading.Thread(target=guarded, daemon=True, name='map_download').start()

    def cancel(self):
        if self.progress is not None:
            self.progress.cancel()
        self.cancel_button.setEnabled(False)

    def _show_progress(self, dataset, done, total):
        if not self.running:
            return
        self.bar.setMaximum(1000 if total else 0)       # 0: it is busy
        self.bar.setValue(int(1000 * done / total) if total else 0)
        text = f'{size_text(done)} of {size_text(total)}' if total else 'asking the server'
        if total and done >= total:
            self.bar.setMaximum(0)
            text = f'{size_text(done)}, working'
        self._set(dataset, state=text)
        if not self.isVisible():
            self.map.show_message(f'Download {dataset.name}: {text}')

    def _one_finished(self, dataset, result):
        if isinstance(result, download.Cancelled):
            self._set(dataset, state='cancelled')
        elif isinstance(result, Exception):
            self.failed += 1
            self._set(dataset, state=str(result) or type(result).__name__)
            if not self.isVisible():
                self.map.show_message(f'{dataset.name}: {result}')
        else:
            self._set(dataset, state='already there, shown' if result.existed else 'shown')
            self.items[dataset.key].setCheckState(NAME, QtCore.Qt.CheckState.Unchecked)
            self.map.add_download(dataset, result)
            if not self.isVisible():
                self.map.show_message(f'{dataset.name} is shown')

    def _all_finished(self):
        self.running = False
        for dataset in self.datasets:
            if self.items[dataset.key].text(STATE) == 'waiting':
                self._set(dataset, state='cancelled')
        for widget in (*self.borders.values(), self.view_button, self.again):
            widget.setEnabled(True)
        self.cancel_button.setEnabled(False)
        self.bar.setVisible(False)
        self._update_button()
