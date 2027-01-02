"""Dialog for a new project (redvypr.project)."""
import os
import threading

from PyQt6 import QtCore, QtWidgets

from redvypr import item_git, project

LIBRARY_CHOICES = (('file', 'One file (YAML)'), ('folder', 'A folder with a file for every item'),
                   ('git', 'New git repository'), ('server', 'Git repository from a server'))
ATTACHMENT_CHOICES = (('folder', 'In the project, without git'), ('library', 'Together with the library'),
                      ('git', 'New git repository of their own'), ('server', 'Git repository from a server'))
DATA_CHOICES = (('sqlite', 'SQLite', 'A database, for the plots and for exports'),
                ('netcdf', 'netCDF', 'netCDF4 files'),
                ('csv', 'CSV', 'Text files. The columns have to be chosen in the device before it can be started'),
                ('xlsx', 'Excel', 'Excel files'),
                ('raw', 'Raw', 'The packets as they are, to replay them'),
                ('timescaledb', 'TimescaleDB', 'A database server, its address has to be entered in the device'))

EVENT_CHOICES = (('database', 'In the SQLite database, together with the data'), ('library', 'In the library'))


class RepositoryChoice(QtWidgets.QWidget):
    """A choice and, if it is a git repository, its address."""
    changed = QtCore.pyqtSignal()

    def __init__(self, choices, parent=None):
        super().__init__(parent)
        self.box = QtWidgets.QComboBox()
        for key, text in choices:
            self.box.addItem(text, key)
        self.address = QtWidgets.QLineEdit()
        layout = QtWidgets.QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self.box)
        layout.addWidget(self.address)
        self.box.currentIndexChanged.connect(self.update_address)
        self.box.currentIndexChanged.connect(lambda _index: self.changed.emit())
        self.address.textChanged.connect(lambda _text: self.changed.emit())
        self.update_address()

    def choice(self) -> str:
        return self.box.currentData()

    def choose(self, key: str):
        self.box.setCurrentIndex(self.box.findData(key))

    def url(self) -> str:
        return self.address.text().strip() if self.choice() in ('git', 'server') else ''

    def update_address(self):
        self.address.setVisible(self.choice() in ('git', 'server'))
        self.address.setPlaceholderText('https://server/group/name.git' if self.choice() == 'server' else
                                        'address of an empty repository to push to (optional)')

    def enable(self, key: str, enabled: bool):
        self.box.model().item(self.box.findData(key)).setEnabled(enabled)
        if not enabled and self.choice() == key:
            self.box.setCurrentIndex(0)


class NewProjectDialog(QtWidgets.QDialog):
    """Name, place and options of a new project; folder() is the folder that will be created."""

    def __init__(self, parent=None, folder='', has_content=True):
        super().__init__(parent)
        self.setWindowTitle('New project')
        self.setMinimumWidth(620)
        self.name = QtWidgets.QLineEdit()
        self.name.setPlaceholderText('e.g. 2027-02_Baltic')
        self.place = QtWidgets.QLineEdit(folder or os.getcwd())
        choose = QtWidgets.QPushButton('Choose ...')
        choose.clicked.connect(self.choose)
        place = QtWidgets.QHBoxLayout()
        place.addWidget(self.place)
        place.addWidget(choose)
        self.use_current = QtWidgets.QCheckBox('Use the present devices, settings and metadata')
        self.use_current.setChecked(has_content)
        self.use_current.setEnabled(has_content)
        self.library = RepositoryChoice(LIBRARY_CHOICES)
        self.library.setToolTip('Stations, events and other items')
        self.attachments = RepositoryChoice(ATTACHMENT_CHOICES)
        self.attachments.setToolTip('Photos and files of the items. They stay in the history of a repository, with many '
                                    'of them one of their own is better.')
        data = QtWidgets.QGridLayout()
        self.data = {}
        for i, (key, text, tip) in enumerate(DATA_CHOICES):
            self.data[key] = QtWidgets.QCheckBox(text)
            self.data[key].setToolTip(f'{tip}.\nAdds the device that writes them, if there is none yet')
            data.addWidget(self.data[key], i // 3, i % 3)
        self.events = QtWidgets.QComboBox()
        for key, text in EVENT_CHOICES:
            self.events.addItem(text, key)
        self.events.setToolTip('In the database they are saved at once. Stations, sensors and calibrations stay in the '
                               'library.')
        self.data['sqlite'].toggled.connect(
            lambda on: self.events.setCurrentIndex(self.events.findData('database' if on else 'library')))
        self.events.currentIndexChanged.connect(
            lambda _i: self.events.currentData() == 'database' and self.data['sqlite'].setChecked(True))
        self.data['sqlite'].setChecked(not has_content)
        self.events.setCurrentIndex(self.events.findData('library' if has_content else 'database'))
        self.info = QtWidgets.QLabel()
        self.info.setWordWrap(True)
        self.buttons = QtWidgets.QDialogButtonBox(QtWidgets.QDialogButtonBox.StandardButton.Ok |
                                                  QtWidgets.QDialogButtonBox.StandardButton.Cancel)
        self.ok = self.buttons.button(QtWidgets.QDialogButtonBox.StandardButton.Ok)
        self.ok.setText('Create')
        self.buttons.accepted.connect(self.accept)
        self.buttons.rejected.connect(self.reject)
        form = QtWidgets.QFormLayout(self)
        form.addRow('Name', self.name)
        form.addRow('Create in', place)
        form.addRow('', self.use_current)
        form.addRow('Library', self.library)
        form.addRow('Attachments', self.attachments)
        form.addRow('Record data as', data)
        form.addRow('Events and measurements', self.events)
        form.addRow(self.info)
        form.addRow(self.buttons)
        self.name.textChanged.connect(self.update_info)
        self.place.textChanged.connect(self.update_info)
        self.use_current.toggled.connect(lambda checked: self.data['sqlite'].setChecked(not checked))
        self.library.changed.connect(self.library_changed)
        self.attachments.changed.connect(self.update_info)
        self.library_changed()

    def library_changed(self):
        library = self.library.choice()
        self.attachments.enable('library', library in ('folder', 'git'))
        self.attachments.enable('server', library == 'server')
        self.update_info()

    def choose(self):
        folder = QtWidgets.QFileDialog.getExistingDirectory(self, 'Folder for the project', self.place.text())
        if folder:
            self.place.setText(folder)

    def folder(self) -> str:
        return os.path.abspath(os.path.join(self.place.text().strip(), self.name.text().strip()))

    def options(self) -> project.ProjectOptions:
        return project.ProjectOptions(library=self.library.choice(), library_url=self.library.url(),
                                      attachments=self.attachments.choice(), attachments_url=self.attachments.url(),
                                      data=[key for key, box in self.data.items() if box.isChecked()],
                                      events=self.events.currentData())

    def problem(self) -> str:
        name = self.name.text().strip()
        if not name:
            return 'Give the project a name.'
        if set(name) & set('/\\:*?"<>|') or name.endswith('.'):
            return 'The name is also the name of the folder, these characters are not possible: / \\ : * ? " < > |'
        if not os.path.isdir(self.place.text().strip()):
            return f'The folder {self.place.text()} does not exist.'
        if os.path.isfile(self.folder()):
            return f'{self.folder()} is a file.'
        if os.path.exists(os.path.join(self.folder(), project.CONFIG)):
            return f'{self.folder()} is a project already, or has a {project.CONFIG}.'
        return self.options().problem()

    def update_info(self):
        problem = self.problem()
        self.ok.setEnabled(not problem)
        self.info.setText(problem or f'{self.folder()}\nwith {project.CONFIG} and the folders '
                                     f'{", ".join(project.FOLDERS)}. Databases and files of the writers go to '
                                     f'{project.DATA}, stations and attachments to {project.LIBRARIES}.')


class Cloner(QtCore.QObject):
    """clone(url, target) of redvypr.item_git with a progress dialog, the window keeps working meanwhile."""
    _reported = QtCore.pyqtSignal(str, object, bool)
    _asked = QtCore.pyqtSignal(str, object)
    _finished = QtCore.pyqtSignal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self._asked.connect(self._answer)

    def _answer(self, host: str, answer: dict):
        from redvypr.widgets.redvypr_item_git_widget import CredentialsDialog
        try:
            answer['value'] = CredentialsDialog.ask(host, self.parent())
        finally:
            answer['event'].set()

    def _ask(self, host: str):
        answer = {'value': None, 'event': threading.Event()}
        self._asked.emit(host, answer)
        answer['event'].wait()
        return answer['value']

    def __call__(self, url: str, target: str):
        result = {}
        monitor = item_git.Monitor(report=self._reported.emit)

        def work():
            try:
                result['value'] = item_git.clone(url, target, ask_credentials=self._ask, monitor=monitor)
            except Exception as e:
                result['error'] = e
            finally:
                self._finished.emit()
        dialog = QtWidgets.QProgressDialog(f'Getting {url}', 'Cancel', 0, 0, self.parent())
        dialog.setWindowTitle('New project')
        dialog.setWindowModality(QtCore.Qt.WindowModality.WindowModal)
        dialog.setMinimumWidth(460)
        dialog.setAutoReset(False)
        if not item_git.git_program_available():
            dialog.setCancelButton(None)            # not possible with dulwich
        dialog.canceled.connect(monitor.cancel)

        def report(text, percent, _done):
            dialog.setLabelText(f'Getting {url}\n{text}')
            dialog.setRange(0, 0 if percent is None else 100)
            dialog.setValue(percent or 0)
        self._reported.connect(report)
        loop = QtCore.QEventLoop()
        self._finished.connect(loop.quit)
        thread = threading.Thread(target=work, daemon=True, name='clone')
        dialog.show()
        try:
            thread.start()
            loop.exec()
            thread.join()
        finally:
            self._reported.disconnect(report)
            self._finished.disconnect(loop.quit)
            dialog.canceled.disconnect(monitor.cancel)
            dialog.close()
            dialog.deleteLater()
        if 'error' in result:
            raise result['error']
        return result['value']
