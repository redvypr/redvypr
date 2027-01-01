"""Dialog for a new project (redvypr.project)."""
import os

from PyQt6 import QtWidgets

from redvypr import project


class NewProjectDialog(QtWidgets.QDialog):
    """Name and place of a new project; folder() is the folder that will be created."""

    def __init__(self, parent=None, folder='', has_content=True):
        super().__init__(parent)
        self.setWindowTitle('New project')
        self.setMinimumWidth(560)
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
        form.addRow(self.info)
        form.addRow(self.buttons)
        self.name.textChanged.connect(self.update_info)
        self.place.textChanged.connect(self.update_info)
        self.update_info()

    def choose(self):
        folder = QtWidgets.QFileDialog.getExistingDirectory(self, 'Folder for the project', self.place.text())
        if folder:
            self.place.setText(folder)

    def folder(self) -> str:
        return os.path.abspath(os.path.join(self.place.text().strip(), self.name.text().strip()))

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
        return ''

    def update_info(self):
        problem = self.problem()
        self.ok.setEnabled(not problem)
        self.info.setText(problem or f'{self.folder()}\nwith {project.CONFIG} and the folders '
                                     f'{", ".join(project.FOLDERS)}. Databases and files of the writers go to '
                                     f'{project.DATA}, stations and events to {project.CRUISE}.')
