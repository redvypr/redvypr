"""Dialogs to copy items (or a library) into another library and to move them (redvypr.item_copy)."""
import os

from PyQt6 import QtWidgets


class CopyDialog(QtWidgets.QDialog):
    """Target of a copy: a new or existing library folder or file that is not loaded."""

    def __init__(self, parent=None, title='Copy to', text='', libraries=(), mounted=True):
        """libraries: [(path, name)] to choose the library to copy (Copy library to ...)."""
        super().__init__(parent)
        self.setWindowTitle(title)
        lay = QtWidgets.QFormLayout(self)
        if text:
            lay.addRow(QtWidgets.QLabel(text))
        self.source = None
        if libraries:
            self.source = QtWidgets.QComboBox()
            for path, name in libraries:
                self.source.addItem(name, path)
            lay.addRow('Library', self.source)
        self.target = QtWidgets.QLineEdit()
        self.target.setPlaceholderText('folder, .sqlite or .yaml file (not a loaded library)')
        self.target.setMinimumWidth(420)
        folder = QtWidgets.QPushButton('Folder ...')
        file = QtWidgets.QPushButton('File ...')
        folder.clicked.connect(self.choose_folder)
        file.clicked.connect(self.choose_file)
        row = QtWidgets.QHBoxLayout()
        for w in (self.target, folder, file):
            row.addWidget(w)
        lay.addRow('To', row)
        self.attachments = QtWidgets.QCheckBox('copy the attached files (photos, documents)')
        self.attachments.setChecked(True)
        lay.addRow('', self.attachments)
        self.mounted = QtWidgets.QCheckBox('with the items mounted on them')
        self.mounted.setChecked(True)
        self.mounted.setVisible(mounted)
        lay.addRow('', self.mounted)
        self.buttons = QtWidgets.QDialogButtonBox(QtWidgets.QDialogButtonBox.StandardButton.Ok |
                                                  QtWidgets.QDialogButtonBox.StandardButton.Cancel)
        self.buttons.accepted.connect(self.accept)
        self.buttons.rejected.connect(self.reject)
        lay.addRow(self.buttons)
        ok = self.buttons.button(QtWidgets.QDialogButtonBox.StandardButton.Ok)
        ok.setEnabled(False)
        self.target.textChanged.connect(lambda t: ok.setEnabled(bool(t.strip())))

    def choose_folder(self):
        path = QtWidgets.QFileDialog.getExistingDirectory(self, 'Library folder (empty or existing)')
        if path:
            self.target.setText(os.path.normpath(path))

    def choose_file(self):
        path, _ = QtWidgets.QFileDialog.getSaveFileName(
            self, 'Library file', '', 'SQLite (*.sqlite);;YAML (*.yaml)',
            options=QtWidgets.QFileDialog.Option.DontConfirmOverwrite)     # entries are added
        if path:
            self.target.setText(os.path.normpath(path))

    def values(self) -> dict:
        out = {'target': self.target.text().strip(), 'attachments': self.attachments.isChecked()}
        if self.source is None:
            out['mounted'] = self.mounted.isChecked()
        else:
            out['library'] = self.source.currentData()
        return out


class MoveDialog(QtWidgets.QDialog):
    """Loaded library to move items into."""

    def __init__(self, parent=None, text='', libraries=()):
        super().__init__(parent)
        self.setWindowTitle('Move to library')
        lay = QtWidgets.QFormLayout(self)
        label = QtWidgets.QLabel(text + '\nCalibrations move along. All libraries are saved afterwards.')
        label.setWordWrap(True)
        lay.addRow(label)
        self.library = QtWidgets.QComboBox()
        for path, name in libraries:
            self.library.addItem(name, path)
        lay.addRow('Library', self.library)
        self.attachments = QtWidgets.QCheckBox('move the attached files to the folder of that library')
        self.attachments.setChecked(True)
        self.mounted = QtWidgets.QCheckBox('with the items mounted on them')
        self.mounted.setChecked(True)
        lay.addRow('', self.attachments)
        lay.addRow('', self.mounted)
        buttons = QtWidgets.QDialogButtonBox(QtWidgets.QDialogButtonBox.StandardButton.Ok |
                                             QtWidgets.QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        lay.addRow(buttons)

    def values(self) -> dict:
        return {'library': self.library.currentData(), 'attachments': self.attachments.isChecked(),
                'mounted': self.mounted.isChecked()}
