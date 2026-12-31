"""
Tab "Overview" of the Metadata window: how many metadata there are, the loaded libraries
(with unsaved changes and git state) and the attachment folder.
"""

import collections
import logging
import os
import threading
import typing

from PyQt6 import QtCore, QtGui, QtWidgets

from redvypr import item_git as ritem_git
from redvypr import items as ritems
from redvypr import item_types as ritem_types
from redvypr import metadata_sources as ms

logger = logging.getLogger('redvypr.widgets.metadata_overview')

ROLE_TARGET = QtCore.Qt.ItemDataRole.UserRole + 1
COLUMNS = ('Name', 'Path', 'Entries', 'Unsaved', 'Git')


def count_metadata(storage: dict) -> dict:
    """
    {'items': {type: number of items}, 'itemtypes': n, 'calibrations': number of calibration
    entries, 'generic': addresses with other metadata}
    """
    items, itemtypes, calibrations, generic = collections.defaultdict(set), set(), 0, 0
    for addr, entries in storage.items():
        entries = [e for e in (entries if isinstance(entries, list) else []) if isinstance(e, dict) and 'key' in e]
        if not entries:
            continue
        calibrations += sum(e['key'] == 'calibration' for e in entries)
        item = ritems.parse_item_address(addr)
        if item:
            items[item[0]].add(item[1])
        elif ritem_types.parse_itemtype_address(addr):
            itemtypes.add(addr)
        elif any(e['key'] != 'calibration' for e in entries):
            generic += 1
    return {'items': {t: len(ids) for t, ids in sorted(items.items())}, 'itemtypes': len(itemtypes),
            'calibrations': calibrations, 'generic': generic}


def open_folder(path: str) -> bool:
    """Opens a folder (of a file: the folder it is in) in the file manager."""
    folder = path if os.path.isdir(path) else os.path.dirname(os.path.abspath(path))
    return QtGui.QDesktopServices.openUrl(QtCore.QUrl.fromLocalFile(folder))


class RedvyprMetadataOverview(QtWidgets.QWidget):
    """Counts, libraries and attachment folder of a redvypr instance."""

    # target: ('items', type or None), ('itemtypes', None), ('calibrations', None), ('generic', None), ('library', None)
    target_requested = QtCore.pyqtSignal(str, object)
    load_requested = QtCore.pyqtSignal(bool)      # True: a folder
    _git_read = QtCore.pyqtSignal(int, object)

    def __init__(self, redvypr_instance, parent=None):
        super().__init__(parent)
        self.redvypr = redvypr_instance
        self._git_run = 0
        self.git_done = True

        self.hint = QtWidgets.QLabel('No library loaded. Start with "Load library folder ..." below: items, '
                                     'item types and calibrations are kept in libraries.')
        self.hint.setWordWrap(True)
        self.hint.setStyleSheet('font-weight: bold;')

        self.counts = QtWidgets.QTreeWidget()
        self.counts.setHeaderLabels(['Metadata (click to open)', 'Number'])
        self.counts.header().setStretchLastSection(False)
        self.counts.header().setSectionResizeMode(0, QtWidgets.QHeaderView.ResizeMode.Stretch)
        self.counts.itemClicked.connect(self._open_target)
        self.counts.itemActivated.connect(self._open_target)

        self.libraries = QtWidgets.QTableWidget(0, len(COLUMNS))
        self.libraries.setHorizontalHeaderLabels(COLUMNS)
        self.libraries.setEditTriggers(QtWidgets.QAbstractItemView.EditTrigger.NoEditTriggers)
        self.libraries.setSelectionBehavior(QtWidgets.QAbstractItemView.SelectionBehavior.SelectRows)
        self.libraries.setSelectionMode(QtWidgets.QAbstractItemView.SelectionMode.SingleSelection)
        self.libraries.verticalHeader().hide()
        self.libraries.horizontalHeader().setStretchLastSection(True)

        self.btn_load_folder = QtWidgets.QPushButton('Load library folder ...')
        self.btn_load_file = QtWidgets.QPushButton('Load library file ...')
        self.btn_open_library = QtWidgets.QPushButton('Open folder')
        self.btn_load_folder.clicked.connect(lambda: self.load_requested.emit(True))
        self.btn_load_file.clicked.connect(lambda: self.load_requested.emit(False))
        self.btn_open_library.clicked.connect(lambda: self.open_library_folder())

        self.attachments = QtWidgets.QLabel('')
        self.attachments.setWordWrap(True)
        self.attachments.setTextInteractionFlags(QtCore.Qt.TextInteractionFlag.TextSelectableByMouse)
        self.btn_open_attachments = QtWidgets.QPushButton('Open folder')
        self.btn_open_attachments.clicked.connect(lambda: self.open_attachments_folder())
        self._git_read.connect(self._show_git)

        lay = QtWidgets.QVBoxLayout(self)
        lay.addWidget(self.hint)
        lay.addWidget(self.counts, 3)
        lay.addWidget(QtWidgets.QLabel('Libraries'))
        lay.addWidget(self.libraries, 2)
        buttons = QtWidgets.QHBoxLayout()
        for b in (self.btn_load_folder, self.btn_load_file, self.btn_open_library):
            buttons.addWidget(b)
        buttons.addStretch(1)
        lay.addLayout(buttons)
        lay.addWidget(QtWidgets.QLabel('Attachments'))
        att = QtWidgets.QHBoxLayout()
        att.addWidget(self.attachments, 1)
        att.addWidget(self.btn_open_attachments)
        lay.addLayout(att)

    # --- view ---
    def refresh(self):
        storage = self.redvypr._copy_metadata()
        self._show_counts(count_metadata(storage))
        self._show_libraries(storage)
        self._show_attachments()
        self._read_git()

    def _show_counts(self, counts):
        expanded = self.counts.topLevelItemCount() == 0 or self.counts.topLevelItem(1).child(0).isExpanded()
        self.counts.clear()

        def row(parent, text, number, target, arg=None):
            node = QtWidgets.QTreeWidgetItem(parent, [text, str(number)])
            node.setData(0, ROLE_TARGET, (target, arg))
            return node
        row(self.counts, 'Datastreams & Setup (addresses with metadata)', counts['generic'], 'generic')
        library = row(self.counts, 'Library', '', 'library')
        library.setExpanded(True)
        top = row(library, 'Items', sum(counts['items'].values()), 'items')
        for itemtype, n in counts['items'].items():
            row(top, itemtype, n, 'items', itemtype)
        top.setExpanded(expanded)
        row(library, 'Item types defined in the libraries', counts['itemtypes'], 'itemtypes')
        row(library, 'Calibrations', counts['calibrations'], 'calibrations')
        self.counts.resizeColumnToContents(1)

    def _show_libraries(self, storage):
        libs = list(self.redvypr.metadata_libraries)
        state = self.redvypr.library_state(storage)
        self.hint.setVisible(not libs)
        self.libraries.setRowCount(len(libs))
        for r, lib in enumerate(libs):
            entries, unsaved = state.get(lib, (0, 0))
            name, description = ms.library_info(lib)
            if name is None:
                name = self.redvypr.library_name(lib) + ('/' if os.path.isdir(lib) else '')
            tooltip = os.path.abspath(lib) if not description else f'{description}\n{os.path.abspath(lib)}'
            for c, text in enumerate((name, os.path.abspath(lib), str(entries), str(unsaved), '...')):
                cell = QtWidgets.QTableWidgetItem(text)
                cell.setToolTip(tooltip)
                if c == 3 and unsaved:
                    cell.setBackground(QtGui.QColor('#e8a33d'))
                    cell.setForeground(QtGui.QColor('black'))
                self.libraries.setItem(r, c, cell)
        self.libraries.resizeColumnsToContents()
        self.btn_open_library.setEnabled(bool(libs))

    def _show_attachments(self):
        if not self.redvypr.metadata_libraries and not self.redvypr.item_attachments_path:
            self.attachments.setText('(no library loaded)')
            self.attachments.setStyleSheet('')
            self.btn_open_attachments.setEnabled(False)
            return
        folders = self.redvypr.item_attachments_folders()
        lines = [problem or (folder if os.path.isdir(folder) else f'{folder} (made with the first attached file)')
                 for folder, problem in folders]
        self.attachments.setText('\n'.join(lines))
        self.attachments.setStyleSheet('color: red' if any(p for _f, p in folders) else '')
        self.btn_open_attachments.setEnabled(any(os.path.isdir(f) and not p for f, p in folders))

    def open_attachments_folder(self):
        """The attachment folder of the selected library, else the first existing one."""
        row = self.libraries.currentRow()
        if 0 <= row < len(self.redvypr.metadata_libraries):
            folder = self.redvypr.item_attachments_folder(library=self.redvypr.metadata_libraries[row])
            if os.path.isdir(folder):
                return open_folder(folder)
        found = [f for f, p in self.redvypr.item_attachments_folders() if not p and os.path.isdir(f)]
        return open_folder(found[0]) if found else False

    def open_library_folder(self):
        row = max(self.libraries.currentRow(), 0)
        if row < len(self.redvypr.metadata_libraries):
            return open_folder(self.redvypr.metadata_libraries[row])
        return False

    def _open_target(self, node, _column=0):
        self.target_requested.emit(*node.data(0, ROLE_TARGET))

    # --- git (in a thread, reading the state of many files takes a moment) ---
    def _read_git(self):
        self._git_run += 1
        run, libs = self._git_run, list(self.redvypr.metadata_libraries)
        if not libs:
            self.git_done = True
            return
        self.git_done = False
        paths = self.redvypr.item_git_paths()

        def work():
            out = {}
            try:
                repos = ritem_git.group_by_repo(paths)
                for lib in libs:
                    root = ritem_git.find_repo(lib)
                    if root not in repos:
                        out[lib] = 'not in git'
                        continue
                    backend, repo_paths = repos[root]
                    changed = len(backend.status(repo_paths))
                    out[lib] = f'{backend.branch()}, {changed} changed'
            except Exception as e:
                logger.debug('git state not read', exc_info=True)
                out = {lib: out.get(lib, f'unknown: {e}') for lib in libs}
            try:
                self._git_read.emit(run, out)
            except RuntimeError:        # the widget is gone
                pass

        threading.Thread(target=work, daemon=True, name='metadata overview git').start()

    def _show_git(self, run: int, state: dict):
        if run != self._git_run:
            return
        for r, lib in enumerate(self.redvypr.metadata_libraries[:self.libraries.rowCount()]):
            self.libraries.item(r, 4).setText(state.get(lib, ''))
        self.libraries.resizeColumnsToContents()
        self.git_done = True
