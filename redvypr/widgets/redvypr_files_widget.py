"""Window with all files redvypr uses, to add libraries, databases and background maps (redvypr.project_files)."""
import logging
import os

import qtawesome
from PyQt6 import QtCore, QtGui, QtWidgets

from redvypr import project, project_files
from redvypr.metadata_sources import LoadCancelled
from redvypr.widgets.load_progress import LoadProgress
from redvypr.widgets.redvypr_metadata_overview import open_folder

logger = logging.getLogger('redvypr.widgets.files')

COLUMNS = ('Name', 'Used by', 'Place', 'Size', 'State')
ROLE_ENTRY = QtCore.Qt.ItemDataRole.UserRole + 1
LIBRARY_FILTER = 'Libraries (*.yaml *.yml *.sqlite *.sqlite3 *.db);;All files (*)'
DATABASE_FILTER = 'SQLite databases (*.sqlite *.sqlite3 *.db);;All files (*)'
WARNING = QtGui.QColor('#e05545')


class NewLibraryDialog(QtWidgets.QDialog):
    TYPES = (('everything', None), ('stations and events', list(project.LIBRARY_TYPES)))

    def __init__(self, folder: str, parent=None):
        super().__init__(parent)
        self.setWindowTitle('New library')
        self.setMinimumWidth(520)
        self.name = QtWidgets.QLineEdit()
        self.folder = QtWidgets.QLineEdit(folder)
        choose = QtWidgets.QPushButton('Choose ...')
        choose.clicked.connect(self.choose)
        row = QtWidgets.QHBoxLayout()
        row.addWidget(self.folder)
        row.addWidget(choose)
        self.types = QtWidgets.QComboBox()
        self.types.addItems([text for text, _types in self.TYPES])
        buttons = QtWidgets.QDialogButtonBox(QtWidgets.QDialogButtonBox.StandardButton.Ok |
                                             QtWidgets.QDialogButtonBox.StandardButton.Cancel)
        self.ok = buttons.button(QtWidgets.QDialogButtonBox.StandardButton.Ok)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        form = QtWidgets.QFormLayout(self)
        form.addRow('Name', self.name)
        form.addRow('Folder', row)
        form.addRow('For', self.types)
        form.addRow(buttons)
        self.name.textChanged.connect(self.check)
        self.folder.textChanged.connect(self.check)
        self.check()

    def choose(self):
        folder = QtWidgets.QFileDialog.getExistingDirectory(self, 'Folder of the library', self.folder.text())
        if folder:
            self.folder.setText(folder)

    def path(self) -> str:
        return os.path.join(self.folder.text().strip(), self.name.text().strip() + '.yaml')

    def check(self):
        name = self.name.text().strip()
        self.ok.setEnabled(bool(name) and not set(name) & set('/\\:*?"<>|') and os.path.isdir(self.folder.text().strip())
                           and not os.path.exists(self.path()))

    def itemtypes(self):
        return self.TYPES[self.types.currentIndex()][1]


class FilesWidget(QtWidgets.QWidget):
    def __init__(self, redvypr_instance, parent=None, load=True):
        """load=False: the list is empty until refresh() is called."""
        super().__init__(parent)
        self.redvypr = redvypr_instance
        self.git_widget = None
        self.setWindowTitle('Files')
        self.title = QtWidgets.QLabel()
        self.title.setTextInteractionFlags(QtCore.Qt.TextInteractionFlag.TextSelectableByMouse)
        self.tree = QtWidgets.QTreeWidget()
        self.tree.setHeaderLabels(COLUMNS)
        self.tree.setAlternatingRowColors(True)
        self.tree.setContextMenuPolicy(QtCore.Qt.ContextMenuPolicy.CustomContextMenu)
        self.tree.customContextMenuRequested.connect(self.context_menu)
        self.tree.itemSelectionChanged.connect(self.update_buttons)
        self.message = QtWidgets.QLabel()
        self.message.setWordWrap(True)

        def button(text, icon, function=None, tip=''):
            b = QtWidgets.QPushButton(qtawesome.icon(icon), text)
            b.setToolTip(tip)
            if function is not None:
                b.clicked.connect(lambda: function())
            return b
        self.library_button = button('Add library', 'fa5s.book')
        self.library_menu = QtWidgets.QMenu(self)
        for text, function in (('File ...', self.add_library_file), ('Folder ...', self.add_library_folder),
                               ('From a git server ...', self.add_git), ('From a git bundle ...', self.add_bundle),
                               ('New library ...', self.new_library)):
            self.library_menu.addAction(text).triggered.connect(lambda _c=False, f=function: f())
        self.library_button.setMenu(self.library_menu)
        self.data_button = button('Add data', 'fa5s.database')
        self.data_menu = QtWidgets.QMenu(self)
        self.data_menu.addAction('SQLite database ...').triggered.connect(lambda: self.add_database())
        self.data_menu.addAction('Database server ...').triggered.connect(lambda: self.add_server())
        self.data_button.setMenu(self.data_menu)
        self.map_button = button('Add map ...', 'fa5s.map', self.add_map, 'GeoTIFF, netCDF grid, GeoJSON, Shapefile or '
                                                                          'GeoPackage as a layer of a map')
        self.locate_button = button('Locate ...', 'fa5s.search', self.locate, 'Another path for the selected file')
        self.remove_button = button('Remove', 'fa5s.minus', self.remove, 'redvypr does not use it any more, the file stays')
        self.folder_button = button('Open folder', 'fa5s.folder-open', self.open_folder)
        self.collect_button = button('Collect files ...', 'fa5s.box', self.collect, 'Copies what is outside of the project '
                                                                                  'into it')
        self.git_button = button('Git ...', 'fa5b.git-alt', self.open_git, 'Commit, pull and push of the libraries')
        self.refresh_button = button('Refresh', 'fa5s.sync', self.refresh)
        add, edit = QtWidgets.QHBoxLayout(), QtWidgets.QHBoxLayout()
        for b in (self.library_button, self.data_button, self.map_button):
            add.addWidget(b)
        add.addStretch()
        add.addWidget(self.collect_button)
        add.addWidget(self.git_button)
        add.addWidget(self.refresh_button)
        for b in (self.locate_button, self.remove_button, self.folder_button):
            edit.addWidget(b)
        edit.addStretch()
        layout = QtWidgets.QVBoxLayout(self)
        layout.addWidget(self.title)
        layout.addLayout(add)
        layout.addWidget(self.tree, 1)
        layout.addLayout(edit)
        layout.addWidget(self.message)
        if load:
            self.refresh()

    # --- list ---
    def refresh(self):
        selected = self.selected()
        current = self.redvypr.project
        self.title.setText(f'Project {current.name}: {current.folder}' if current else
                           'No project is open. New files are linked, they stay where they are.')
        scrolled = self.tree.verticalScrollBar().value()
        self.tree.clear()
        entries = project_files.list_files(self.redvypr)
        bold = self.tree.font()
        bold.setBold(True)
        for kind in project_files.KINDS:
            of_kind = [e for e in entries if e.kind == kind]
            if not of_kind and kind in (project_files.CONFIGURATION, project_files.OTHER):
                continue
            top = QtWidgets.QTreeWidgetItem(self.tree, [kind])
            top.setFont(0, bold)
            top.setFirstColumnSpanned(False)
            for entry in of_kind:
                size = '' if entry.output or not entry.path else project_files.size_text(project_files.size_of(entry.path))
                item = QtWidgets.QTreeWidgetItem(top, [entry.name, entry.used_by, self.place_of(entry), size, entry.state])
                item.setData(0, ROLE_ENTRY, entry)
                item.setToolTip(2, entry.path or entry.place)
                if entry.missing:
                    for column in range(len(COLUMNS)):
                        item.setForeground(column, WARNING)
                if selected is not None and (entry.kind, entry.path, entry.used_by) == (
                        selected.kind, selected.path, selected.used_by):
                    self.tree.setCurrentItem(item)
            top.setExpanded(True)
        for column in range(len(COLUMNS)):
            self.tree.resizeColumnToContents(column)
        self.tree.verticalScrollBar().setValue(scrolled)
        self.collect_button.setEnabled(current is not None)
        self.map_button.setEnabled(bool(project_files.maps_of(self.redvypr)))
        self.map_button.setToolTip('A raster file as a layer of a map' if self.map_button.isEnabled() else
                                   'Add a device "Map" first')
        self.update_buttons()

    def place_of(self, entry) -> str:
        """Within the project the path from its folder on."""
        current = self.redvypr.project
        relative = project.inside(entry.path, current.folder) if current and entry.path else None
        return entry.place or relative or entry.path

    def selected(self):
        item = self.tree.currentItem()
        return item.data(0, ROLE_ENTRY) if item is not None else None

    def update_buttons(self):
        entry = self.selected()
        self.locate_button.setEnabled(entry is not None and entry.set_path is not None)
        self.remove_button.setEnabled(entry is not None and entry.remove is not None)
        self.folder_button.setEnabled(entry is not None and bool(entry.path))

    def context_menu(self, position):
        item = self.tree.itemAt(position)
        if item is None or item.data(0, ROLE_ENTRY) is None:
            return
        self.tree.setCurrentItem(item)
        menu = QtWidgets.QMenu(self)
        for b, function in ((self.locate_button, self.locate), (self.remove_button, self.remove),
                            (self.folder_button, self.open_folder)):
            action = menu.addAction(b.icon(), b.text())
            action.setEnabled(b.isEnabled())
            action.triggered.connect(lambda _c=False, f=function: f())
        menu.popup(self.tree.viewport().mapToGlobal(position))

    def say(self, text: str, warning: bool = False):
        self.message.setStyleSheet(f'color: {WARNING.name()}' if warning else '')
        self.message.setText(text)

    def run(self, what: str, function, done: str = ''):
        """function(progress=...) with a progress dialog; what goes wrong is shown in the window. Returns its result."""
        result = None
        try:
            with LoadProgress(self, what) as progress:
                result = function(progress=progress)
            unsaved = ' Save the project to keep it.' if self.redvypr.project else ' Save the configuration to keep it.'
            self.say((done or f'{what}: done.') + unsaved)
        except LoadCancelled:
            self.say(f'{what}: cancelled')
        except Exception as e:
            logger.warning(f'{what} failed', exc_info=True)
            self.say(f'{what}: {e}', warning=True)
        self.refresh()
        return result

    # --- adding ---
    def ask_copy(self, paths: list, prefer_copy: bool):
        """True: copy into the project, False: link, None: cancelled. Only asked if it is outside of the project."""
        if not any(project_files.is_outside(self.redvypr, p) for p in paths):
            return False
        sizes = [project_files.size_of(p) for p in paths]
        size = '' if None in sizes else f' ({project_files.size_text(sum(sizes))})'
        box = QtWidgets.QMessageBox(self)
        box.setWindowTitle('Copy or link')
        box.setText('\n'.join(paths))
        box.setInformativeText('A copy belongs to the project: the folder can be moved, changes stay here.\n'
                               'A link uses the file where it is, together with others.')
        copy = box.addButton(f'Copy into the project{size}', QtWidgets.QMessageBox.ButtonRole.AcceptRole)
        link = box.addButton('Link', QtWidgets.QMessageBox.ButtonRole.AcceptRole)
        box.addButton(QtWidgets.QMessageBox.StandardButton.Cancel)
        box.setDefaultButton(copy if prefer_copy else link)
        box.exec()
        return {copy: True, link: False}.get(box.clickedButton())

    def _folder(self, name: str) -> str:
        return os.path.join(self.redvypr.project.folder, name) if self.redvypr.project else ''

    def add_library(self, paths: list):
        copy = self.ask_copy(paths, prefer_copy=True) if paths else None
        if copy is None:
            return

        def add(progress):
            for path in paths:
                project_files.add_library(self.redvypr, path, copy=copy, progress=progress)
        self.run('Add library', add, f'{", ".join(map(os.path.basename, paths))} loaded.')

    def add_library_file(self):
        paths, _ = QtWidgets.QFileDialog.getOpenFileNames(self, 'Add library', self._folder(project.LIBRARIES), LIBRARY_FILTER)
        self.add_library(paths)

    def add_library_folder(self):
        path = QtWidgets.QFileDialog.getExistingDirectory(self, 'Folder of a library', self._folder(project.LIBRARIES))
        self.add_library([path] if path else [])

    def new_library(self):
        dialog = NewLibraryDialog(self._folder(project.LIBRARIES) or os.getcwd(), self)
        if dialog.exec():
            self.run('New library', lambda progress: self.redvypr.create_metadata_library(
                dialog.path(), itemtypes=dialog.itemtypes(), name=dialog.name.text().strip()))

    def open_git(self):
        from redvypr.widgets.redvypr_item_git_widget import RedvyprItemGitWidget
        if self.git_widget is None:
            self.git_widget = RedvyprItemGitWidget(redvypr_instance=self.redvypr)
            self.git_widget.libraries_changed.connect(self.refresh)
            self.git_widget.resize(900, 600)
        else:
            self.git_widget.refresh()
        self.git_widget.show()
        self.git_widget.raise_()
        return self.git_widget

    def add_git(self):
        self.open_git().clone_url()

    def add_bundle(self):
        path, _ = QtWidgets.QFileDialog.getOpenFileName(self, 'Library from a git bundle', '', 'git bundle (*.bundle)')
        if not path:
            return
        if self.redvypr.project:
            target = os.path.join(self._folder(project.LIBRARIES), os.path.splitext(os.path.basename(path))[0])
        else:
            target = QtWidgets.QFileDialog.getExistingDirectory(self, 'Empty folder for the repository')
        if target:
            self.run('Library from a git bundle', lambda progress: self.redvypr.item_git_clone_bundle(
                path, target, progress=progress), f'Repository {target} made, its libraries are loaded.')

    def add_database(self):
        paths, _ = QtWidgets.QFileDialog.getOpenFileNames(self, 'Add database', self._folder(project.DATA), DATABASE_FILTER)
        copy = self.ask_copy(paths, prefer_copy=True) if paths else None
        if copy is None:
            return

        def add(progress):
            for path in paths:
                project_files.add_database(self.redvypr, path, copy=copy, progress=progress)
        self.run('Add database', add)

    def add_server(self):
        from redvypr.datasource import DataSourceConfig
        from redvypr.widgets.datasource_widgets import DataSourceEditDialog
        dialog = DataSourceEditDialog(DataSourceConfig(name='server', dbtype='timescaledb'), self,
                                      names_used=[d.name for d in self.redvypr.datasources])
        if dialog.exec():
            self.run('Add database', lambda progress: self.redvypr.add_datasource(dialog.get_config()))

    def add_map(self):
        from redvypr.devices.plot import map_raster, map_vector_files
        maps = project_files.maps_of(self.redvypr)
        if not maps:
            return
        paths, _ = QtWidgets.QFileDialog.getOpenFileNames(self, 'Add map', self._folder(project.MAPS),
                                                          f'Maps ({" ".join([*map_raster.ENDINGS, *map_vector_files.ENDINGS])});;All files (*)')
        if not paths:
            return
        chosen = maps[0]
        if len(maps) > 1:
            names = [m[0] for m in maps]
            name, ok = QtWidgets.QInputDialog.getItem(self, 'Add map', 'Show it in', names, 0, False)
            if not ok:
                return
            chosen = maps[names.index(name)]
        copy = self.ask_copy(paths, prefer_copy=False)
        if copy is None:
            return

        def add(progress):
            for path in paths:
                project_files.add_map(path, chosen[1], chosen[2], self.redvypr, copy=copy, progress=progress)
        self.run('Add map', add, f'Added to {chosen[0]}.')

    def collect(self):
        """Copies what the project uses from outside into it, after a dialog with the sizes."""
        from redvypr import project_collect
        from redvypr.widgets.redvypr_collect_widget import CollectDialog
        try:
            with LoadProgress(self, 'Collect files') as progress:
                plan = project_collect.make_plan(self.redvypr, progress)
        except LoadCancelled:
            return
        except Exception as e:
            logger.warning('no list of the files', exc_info=True)
            self.say(f'Collect files: {e}', warning=True)
            return
        if not plan:
            self.say('Everything the project uses is in its folder already.')
            return
        dialog = CollectDialog(plan, project_collect.free_space(self.redvypr), self)
        if not dialog.exec():
            return
        result = self.run('Collect files', lambda progress: project_collect.collect(self.redvypr, dialog.chosen(), progress),
                          'The project uses its own files now, the originals are still there.')
        if result is not None and result.restart:
            self.say(f'{self.message.text()} Start again to use the copies: {", ".join(result.restart)}.')

    # --- the selected one ---
    def locate(self):
        entry = self.selected()
        if entry is None or entry.set_path is None:
            return
        start = entry.path if os.path.exists(entry.path) else os.path.dirname(entry.path)
        if os.path.isdir(entry.path) or not os.path.splitext(entry.path)[1]:
            path = QtWidgets.QFileDialog.getExistingDirectory(self, f'Where is {entry.name}?', start)
        else:
            path, _ = QtWidgets.QFileDialog.getOpenFileName(self, f'Where is {os.path.basename(entry.path)}?', start)
        if path:
            self.run('New path', lambda progress: entry.set_path(os.path.abspath(path)))

    def remove(self):
        entry = self.selected()
        if entry is not None and entry.remove is not None:
            self.run('Remove', lambda progress: entry.remove(), f'{entry.name} is not used any more, the file stays.')

    def open_folder(self):
        entry = self.selected()
        if entry is not None and entry.path and not open_folder(entry.path):
            self.say(f'{entry.path} does not exist', warning=True)
