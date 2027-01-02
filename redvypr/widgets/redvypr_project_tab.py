"""The tab "Project" of the main window: what is not saved yet, what is recorded, and the files redvypr uses."""
import logging
import os
import threading
import time

import qtawesome
from PyQt6 import QtCore, QtGui, QtWidgets

from redvypr import item_git, project, project_files
from redvypr.widgets.redvypr_files_widget import WARNING, FilesWidget

logger = logging.getLogger('redvypr.widgets.project')

WRITER_MODULES = {module for module, _subscribe in project.WRITERS.values()}


def count(number: int, text: str) -> str:
    return f'{number} {text}' + ('' if number == 1 else 'es' if text.endswith('s') else 's')


def time_text(t: float) -> str:
    """Only the time if it was today."""
    day = '' if time.localtime(t)[:3] == time.localtime()[:3] else '%Y-%m-%d '
    return time.strftime(day + '%H:%M:%S', time.localtime(t))


class ProjectWidget(QtWidgets.QWidget):
    unsaved_changed = QtCore.pyqtSignal(bool)
    git_read = QtCore.pyqtSignal(dict, str)
    INTERVAL = 1000         # ms between looking for changes
    MOST_ROWS = 7
    GIT_INTERVAL = 15       # s, only while the tab is visible

    def __init__(self, main):
        """main: the redvyprWidget, which saves and opens."""
        super().__init__()
        self.main, self.redvypr = main, main.redvypr
        self.unsaved = False
        self.settings, self.metadata, self.libraries = [], [], {}
        self.git, self.git_problem = {}, ''     # {root: number of changed files}
        self._git_time, self._git_thread = 0, None
        self._changed = True                    # the metadata, they are only compared then
        self._next_look = self._next_compare = 0
        self._files_of = None                   # settings the list of files was made with
        self.rows = {}

        self.title = QtWidgets.QLabel()
        font = self.title.font()
        font.setBold(True)
        font.setPointSizeF(font.pointSizeF() * 1.3)
        self.title.setFont(font)
        self.place = QtWidgets.QLabel()
        self.place.setTextInteractionFlags(QtCore.Qt.TextInteractionFlag.TextSelectableByMouse)
        self.new_button = self._button('New ...', 'fa5s.folder-plus', main.new_project,
                                       'A folder with the configuration, libraries and data, also from the present state')
        self.open_button = self._button('Open ...', 'fa5s.folder-open', main.open_project_dialog)
        self.folder_button = self._button('Open folder', 'fa5s.external-link-alt', self.open_folder)
        self.save_all_button = self._button('Save all', 'fa5s.save', self.save_all, 'The configuration and all libraries')
        top = QtWidgets.QHBoxLayout()
        names = QtWidgets.QVBoxLayout()
        names.addWidget(self.title)
        names.addWidget(self.place)
        top.addLayout(names, 1)
        for button in (self.new_button, self.open_button, self.folder_button, self.save_all_button):
            top.addWidget(button)

        self.grid_widget = QtWidgets.QWidget()
        self.grid = QtWidgets.QGridLayout(self.grid_widget)
        self.grid.setContentsMargins(0, 0, 0, 0)
        self.grid.setHorizontalSpacing(16)
        self.grid.setColumnStretch(1, 1)
        scroll = self.scroll = QtWidgets.QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QtWidgets.QFrame.Shape.NoFrame)
        scroll.setWidget(self.grid_widget)
        scroll.viewport().setAutoFillBackground(False)
        self.grid_widget.setAutoFillBackground(False)

        self.files = FilesWidget(self.redvypr, load=False)
        self.files.title.hide()
        self.files.layout().setContentsMargins(0, 0, 0, 0)
        layout = QtWidgets.QVBoxLayout(self)
        layout.addLayout(top)
        layout.addWidget(scroll)
        layout.addWidget(self.files, 1)

        self.git_read.connect(self._git_was_read)
        self.redvypr.metadata_changed_signal.connect(self._metadata_changed)
        self.redvypr.saved_signal.connect(self._saved)
        self.timer = QtCore.QTimer(self)
        self.timer.timeout.connect(self.look)
        self.timer.start(self.INTERVAL)

    @staticmethod
    def _button(text, icon, function, tip='') -> QtWidgets.QPushButton:
        button = QtWidgets.QPushButton(qtawesome.icon(icon), text)
        button.setToolTip(tip)
        button.clicked.connect(lambda: function())
        return button

    # --- what has changed ---
    def _metadata_changed(self):
        self._changed = True

    def _saved(self):
        self._changed, self._next_look, self._next_compare, self._git_time = True, 0, 0, 0

    def showEvent(self, event):
        super().showEvent(event)
        self.refresh()

    def refresh(self):
        """Everything again."""
        self._saved()
        self._files_of = None
        self.look()

    def look(self):
        """Called by the timer: looks for changes and shows them."""
        start = time.monotonic()
        if start < self._next_look:
            return
        try:
            self.settings = self.redvypr.settings_unsaved()
            self._next_look = time.monotonic() + 20 * (time.monotonic() - start)     # with very many devices
            if start >= self._next_compare and (
                    self._changed or self.redvypr.library_unsaved() != self._library_addresses()):
                self._changed = False
                self.metadata = self.redvypr.metadata_unsaved()
                self.libraries = self.redvypr.libraries_unsaved()
                # some 0.1 s with thousands of items, and devices can change their metadata all the time
                self._next_compare = time.monotonic() + 50 * (time.monotonic() - start)
        except Exception:       # e.g. changed by a thread while it was read
            self._changed = True
            logger.debug('looking for changes', exc_info=True)
        unsaved = bool(self.settings or self.metadata or self.libraries)
        if unsaved != self.unsaved:
            self.unsaved = unsaved
            self.unsaved_changed.emit(unsaved)
        if self.isVisible():
            self.show_state()

    def _library_addresses(self) -> list:
        return sorted(a for addresses in self.libraries.values() for a in addresses)

    # --- git, in a thread: the program git can take some time ---
    def _read_git(self):
        if time.monotonic() - self._git_time < self.GIT_INTERVAL and self._git_time or self._git_thread is not None:
            return
        self._git_time = time.monotonic()
        if not any(item_git.find_repo(p) for p in self.redvypr.metadata_libraries):
            self.git, self.git_problem = {}, ''
            return

        def read():
            found, problem = {}, ''
            try:
                found = {root: len(changes) for root, (_b, changes) in self.redvypr.item_git_status().items()}
            except Exception as e:
                problem = str(e)
            try:
                self.git_read.emit(found, problem)
            except RuntimeError:        # closed meanwhile
                pass
        self._git_thread = threading.Thread(target=read, daemon=True)
        self._git_thread.start()

    def _git_was_read(self, found: dict, problem: str):
        self._git_thread = None
        self.git, self.git_problem = found, problem
        if self.isVisible():
            self.show_state()

    # --- showing ---
    def show_state(self):
        current = self.redvypr.project
        if current:
            self.title.setText(current.name)
            self.place.setText(f'{current.folder}   ({project_files.size_text(self._free(current.folder))} free)')
        else:
            self.title.setText('No project is open')
            self.place.setText('"New ..." makes one, also from the present devices and settings')
        self.folder_button.setEnabled(current is not None)
        self.save_all_button.setEnabled(self.unsaved)
        self._read_git()
        rows = [self._configuration_row(), *self._library_rows(), *self._writer_rows()]
        if [r[0] for r in rows] != list(self.rows):
            self._make_rows(rows)
        for key, _name, text, tip, warn, enabled in rows:
            label, button = self.rows[key]
            label.setText(text)
            label.setToolTip(tip)
            label.setStyleSheet(f'color: {WARNING.name()}' if warn else '')
            if button is not None:
                button.setEnabled(enabled)
        state = list(self.settings), list(self.redvypr.metadata_libraries), \
            [d.name for d in self.redvypr.datasources], self.redvypr.config_saved
        if state != self._files_of:
            self._files_of = state
            self.files.refresh()

    @staticmethod
    def _free(folder: str) -> int:
        import shutil
        try:
            return shutil.disk_usage(folder).free
        except OSError:
            return 0

    def _configuration_row(self) -> tuple:
        """(key, name, text, tooltip, warning, is the button enabled)"""
        current, saved = self.redvypr.project, self.redvypr.config_saved
        changes = list(self.settings)
        if self.metadata:
            changes.append(f'metadata of {count(len(self.metadata), "address")}')
        when = ''
        if saved is not None:
            when = f', last saved {time_text(saved[1])}'
        elif current is not None and os.path.isfile(current.file):
            when = f', last saved {time_text(os.path.getmtime(current.file))}'
        if changes:
            text = 'changed: ' + ', '.join(changes[:4]) + (f' and {len(changes) - 4} more' if len(changes) > 4 else '')
        else:
            text = 'saved' if when else 'no changes'
            when = when.replace(', last saved', '')
        file = saved[0] if saved else current.file if current else ''
        return 'configuration', 'Configuration', text + when, '\n'.join(filter(None, [file, *changes, *self.metadata[:20]])), \
            bool(changes), True

    def _library_rows(self) -> list:
        rows = []
        for path in dict.fromkeys([*self.redvypr.metadata_libraries, *self.libraries]):
            addresses = self.libraries.get(path, [])
            new = path not in self.redvypr.metadata_libraries
            text = count(len(addresses), 'change') + ' not saved' if addresses else 'saved'
            if new:
                text += ', this file will be made' if path else ', no library takes them'
            root = item_git.find_repo(path) if not new else None
            if root is not None:
                changed = next((n for r, n in self.git.items() if os.path.normcase(r) == os.path.normcase(root)), None)
                if self.git_problem:
                    text += ', git: see the tooltip'
                elif changed is not None:
                    text += f', {count(changed, "file")} not committed' if changed else ', committed'
            name = os.path.basename(path) or 'missing' if new else self.redvypr.library_label(path)
            tip = '\n'.join([path, *addresses[:20], *([self.git_problem] if root and self.git_problem else [])])
            rows.append((('library', path, root is not None), f'Library {name}', text, tip, bool(addresses), bool(addresses)))
        for path in self.redvypr.libraries_not_loaded:
            rows.append((('missing', path), f'Library {os.path.basename(path)}', 'could not be loaded', path, True, False))
        return rows

    def _writer_rows(self) -> list:
        from redvypr.measurement_data import files_of_writer
        rows = []
        for devicedict in self.redvypr.devices:
            device = devicedict['device']
            if device.devicemodulename not in WRITER_MODULES:
                continue
            running = device.thread_running()
            text, tip = 'running' if running else 'not running, nothing is recorded', ''
            database = getattr(device.custom_config, 'database', None)
            if getattr(database, 'dbtype', None) == 'sqlite':
                files = [p for p in files_of_writer(database) if os.path.isfile(p)]
                tip = '\n'.join(files)
                if files:
                    text += f', {count(len(files), "file")}, {project_files.size_text(sum(map(os.path.getsize, files)))}'
            rows.append((('writer', device.name), f'Recording {device.name}', text, tip, False, True))
        return rows

    def _make_rows(self, rows: list):
        for i in reversed(range(self.grid.count())):
            widget = self.grid.takeAt(i).widget()
            if widget is not None:
                widget.hide()
                widget.deleteLater()
        self.rows = {}
        for number, (key, name, *_rest) in enumerate(rows):
            title, state, button = QtWidgets.QLabel(name), QtWidgets.QLabel(), None
            font = title.font()
            font.setBold(True)
            title.setFont(font)
            if key == 'configuration':
                button = self._button('Save', 'fa5s.save', self.save_configuration)
            elif key[0] == 'library':
                button = self._button('Save', 'fa5s.save', lambda p=key[1]: self.save_library(p))
                if key[2]:
                    self.grid.addWidget(self._button('Git ...', 'fa5b.git-alt', self.open_git, 'Commit, pull and push'), number, 3)
            elif key[0] == 'writer':
                button = self._button('Show', 'fa5s.arrow-right', lambda n=key[1]: self.show_device(n))
            self.grid.addWidget(title, number, 0)
            self.grid.addWidget(state, number, 1)
            if button is not None:
                self.grid.addWidget(button, number, 2)
            self.rows[key] = state, button
        for row in range(self.grid.rowCount()):
            self.grid.setRowStretch(row, 0)
        self.grid.setRowStretch(len(rows), 1)
        # as high as the rows, with many of them it is scrolled: the rest is for the files
        row = self.save_all_button.sizeHint().height() + self.grid.verticalSpacing()
        self.scroll.setFixedHeight(row * min(len(rows), self.MOST_ROWS) + 4)

    # --- buttons ---
    def save_configuration(self):
        self.main.save_project()
        self.refresh()

    def save_all(self):
        self.main.save_all()
        self.refresh()

    def save_library(self, path: str):
        # a file which does not exist yet is made by saving all
        self.main.save_libraries(path if path in self.redvypr.metadata_libraries else None)
        self.refresh()

    def open_git(self):
        self.files.open_git()

    def open_folder(self):
        QtGui.QDesktopServices.openUrl(QtCore.QUrl.fromLocalFile(self.redvypr.project.folder))

    def show_device(self, name: str):
        for devicedict in self.redvypr.devices:
            if devicedict['device'].name == name:
                widget = devicedict['widget']
                if self.main.devicetabs.indexOf(widget) >= 0:
                    self.main.devicetabs.setCurrentWidget(widget)
                else:               # in a window of its own
                    widget.show()
                    widget.raise_()
