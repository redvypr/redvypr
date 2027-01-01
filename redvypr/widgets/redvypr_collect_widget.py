"""Dialog for "Collect files": what is copied into the project, and how large it is (redvypr.project_collect)."""
from PyQt6 import QtCore, QtWidgets

from redvypr import project_collect, project_files

ROLE_ENTRY = QtCore.Qt.ItemDataRole.UserRole + 1


class CollectDialog(QtWidgets.QDialog):
    COLUMNS = ('Name', 'Size', 'Used by', 'Place', 'Note')

    def __init__(self, plan: list, free: int, parent=None):
        super().__init__(parent)
        self.free = free
        self.setWindowTitle('Collect files')
        self.resize(1000, 480)
        text = QtWidgets.QLabel('The project uses these files outside of its folder. The chosen ones are copied into it, and '
                                'the project uses the copies from then on. The originals stay as they are.')
        text.setWordWrap(True)
        self.tree = QtWidgets.QTreeWidget()
        self.tree.setHeaderLabels(self.COLUMNS)
        self.tree.setAlternatingRowColors(True)
        bold = self.tree.font()
        bold.setBold(True)
        for kind in project_files.KINDS:
            entries = [e for e in plan if e.kind == kind]
            if not entries:
                continue
            top = QtWidgets.QTreeWidgetItem(self.tree, [kind])
            top.setFont(0, bold)
            for entry in entries:
                copied = entry.possible and entry.what != project_collect.OUTPUT
                item = QtWidgets.QTreeWidgetItem(top, [entry.name, project_files.size_text(entry.size) if copied else '',
                                                       ', '.join(entry.used_by), entry.path, entry.note])
                item.setData(0, ROLE_ENTRY, entry)
                item.setTextAlignment(1, QtCore.Qt.AlignmentFlag.AlignRight | QtCore.Qt.AlignmentFlag.AlignVCenter)
                for column in range(len(self.COLUMNS)):
                    item.setToolTip(column, item.text(column))
                if entry.possible:
                    item.setCheckState(0, QtCore.Qt.CheckState.Checked)
                else:
                    item.setFlags(item.flags() & ~QtCore.Qt.ItemFlag.ItemIsUserCheckable & ~QtCore.Qt.ItemFlag.ItemIsEnabled)
            top.setExpanded(True)
        for column in range(len(self.COLUMNS)):
            self.tree.resizeColumnToContents(column)
        self.tree.setColumnWidth(3, min(self.tree.columnWidth(3), 380))
        self.total = QtWidgets.QLabel()
        buttons = QtWidgets.QDialogButtonBox(QtWidgets.QDialogButtonBox.StandardButton.Cancel)
        self.ok = buttons.addButton('Copy into the project', QtWidgets.QDialogButtonBox.ButtonRole.AcceptRole)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout = QtWidgets.QVBoxLayout(self)
        layout.addWidget(text)
        layout.addWidget(self.tree, 1)
        layout.addWidget(self.total)
        layout.addWidget(buttons)
        self.tree.itemChanged.connect(self.update_total)
        self.update_total()

    def items(self) -> list:
        tops = [self.tree.topLevelItem(i) for i in range(self.tree.topLevelItemCount())]
        return [top.child(i) for top in tops for i in range(top.childCount())]

    def chosen(self) -> list:
        return [item.data(0, ROLE_ENTRY) for item in self.items()
                if item.data(0, ROLE_ENTRY).possible and item.checkState(0) == QtCore.Qt.CheckState.Checked]

    def update_total(self, *_args):
        chosen = self.chosen()
        size, possible = sum(e.size for e in chosen), sum(item.data(0, ROLE_ENTRY).possible for item in self.items())
        text = f'{len(chosen)} of {possible} chosen, {project_files.size_text(size)}. Free on the disk of the project: ' \
               f'{project_files.size_text(self.free)}'
        enough = size <= self.free
        self.total.setText(text + ('' if enough else '. This is not enough.'))
        self.ok.setEnabled(bool(chosen) and enough)
