"""
The Metadata window: one entry point for the metadata of redvypr (design note
doc/source/design_items.rst, section "The Metadata window").

All metadata are entries ``address -> key = value, valid from ... until``.
The window has two areas:

**Datastreams & Setup**: everything which describes the data of this redvypr (units of channels, location,
the setup of a device). It is saved in the configuration.

**Library**: entries with a type and a unique name, which are used in several configurations. They are saved
in library files:

* **Items** (``@i:'item' and d:'<type>' and di:'<id>'``): loggers, boards, sensors, stations,
  events, ... with their tree, calibrations and attachments;
* **Item types** (``@i:'itemtype' and d:'<type>'``): the fields of a type;
* **Calibrations** (key ``calibration``): calibration results of sensors.

The libraries, git and the state time are shared by all tabs and are in the bar at the top.
"""

import datetime
import logging
import os
import typing

from PyQt6 import QtCore, QtWidgets

from redvypr.metadata_sources import library_info as redvypr_library_info
from redvypr.widgets.load_progress import LoadProgress

logger = logging.getLogger('redvypr.widgets.metadata_window')

SETUP, LIBRARY = 'Datastreams & Setup', 'Library'
#: The tabs and their tabs
TABS = {'Overview': (), SETUP: ('Setup', 'Datastreams'), LIBRARY: ('Items', 'Item types', 'Calibrations')}
OLD_NAMES = {'generic': 'datastreams'}


class RedvyprMetadataWindow(QtWidgets.QWidget):
    """Metadata of a redvypr instance: Overview, Datastreams & Setup, Library (see TABS)."""

    def __init__(self, redvypr_instance, parent=None, tab: typing.Optional[str] = None):
        super().__init__(parent)
        self.redvypr = redvypr_instance
        self.setWindowTitle('Metadata')
        self.git_widget = None

        # --- bar: libraries, save, git, state time
        self.btn_libraries = QtWidgets.QToolButton()
        self.btn_libraries.setText('Libraries')
        self.btn_libraries.setToolTip('Item libraries: files and directories holding items, item types and '
                                      'calibrations')
        self.btn_libraries.setPopupMode(QtWidgets.QToolButton.ToolButtonPopupMode.InstantPopup)
        self.libraries_menu = QtWidgets.QMenu(self)
        self.libraries_menu.aboutToShow.connect(self._fill_libraries_menu)
        self.btn_libraries.setMenu(self.libraries_menu)
        self.btn_save = QtWidgets.QPushButton('Save libraries')
        self.btn_save.setToolTip('Every item, item type and calibration into the library it came from, new ones '
                                 'into the first library of their kind')
        self.btn_save.clicked.connect(lambda: self.save_libraries())
        self._unsaved_timer = QtCore.QTimer(self)
        self._unsaved_timer.timeout.connect(lambda: self.show_unsaved())
        self._unsaved_timer.start(1000)
        self.btn_git = QtWidgets.QPushButton('Git ...')
        self.btn_git.setToolTip('The item libraries in git: commit, pull, push, bundles')
        self.btn_git.clicked.connect(lambda: self.open_git())
        self.use_now = QtWidgets.QCheckBox('now')
        self.use_now.setChecked(True)
        self.at_time = QtWidgets.QDateTimeEdit()
        self.at_time.setDisplayFormat('yyyy-MM-dd HH:mm:ss UTC')
        self.at_time.setTimeZone(QtCore.QTimeZone.utc())
        self.at_time.setDateTime(QtCore.QDateTime.currentDateTimeUtc())
        self.at_time.setEnabled(False)
        self.use_now.toggled.connect(self._time_changed)
        self.at_time.dateTimeChanged.connect(lambda _dt: self._time_changed())
        bar = QtWidgets.QHBoxLayout()
        bar.addWidget(self.btn_libraries)
        bar.addWidget(self.btn_save)
        bar.addWidget(self.btn_git)
        bar.addStretch(1)
        bar.addWidget(QtWidgets.QLabel('State at'))
        bar.addWidget(self.at_time)
        bar.addWidget(self.use_now)

        # --- tabs
        from redvypr.widgets.redvypr_metadata_table import RedvyprMetadataTable
        from redvypr.widgets.redvypr_items_widget import RedvyprItemsWidget
        from redvypr.widgets.redvypr_item_types_widget import RedvyprItemTypesWidget
        self.generic = RedvyprMetadataTable(redvypr_instance=self.redvypr, library_filter=True)
        self.btn_query = QtWidgets.QPushButton('Query ...')
        self.btn_query.setToolTip('The metadata of an address at a time or as a timeline')
        self.btn_query.clicked.connect(lambda: self.open_query())
        self.btn_add = QtWidgets.QPushButton('Add metadata ...')
        self.btn_add.setToolTip('Metadata for a datastream, its device, its host or all data, valid from a time '
                                'on, e.g. location or user; "persistent": it applies to the data after a restart '
                                'too')
        self.btn_add.clicked.connect(lambda: self.add_entry())
        generic_tab = QtWidgets.QWidget()
        gl = QtWidgets.QVBoxLayout(generic_tab)
        gl.setContentsMargins(0, 0, 0, 0)
        gl.addWidget(self.generic, 1)
        gq = QtWidgets.QHBoxLayout()
        gq.addStretch(1)
        gq.addWidget(self.btn_add)
        gq.addWidget(self.btn_query)
        gl.addLayout(gq)
        self.items = RedvyprItemsWidget(redvypr_instance=self.redvypr, embedded=True)
        self.types = RedvyprItemTypesWidget(redvypr_instance=self.redvypr)
        self.types.types_changed.connect(self._types_changed)
        self.types.items_requested.connect(self.show_items_of_type)
        self.items.type_requested.connect(self.show_type)
        self.items.tree.itemSelectionChanged.connect(self._item_selected)
        self.calibrations = self._make_calibrations_tab()
        from redvypr.widgets.redvypr_metadata_overview import RedvyprMetadataOverview
        self.generic_tab = generic_tab
        self.overview = RedvyprMetadataOverview(redvypr_instance=self.redvypr)
        self.overview.target_requested.connect(self.open_target)
        self.overview.load_requested.connect(lambda folder: self.load_library(folder=folder))
        self.tabs = QtWidgets.QTabWidget()
        from redvypr.widgets.redvypr_setup_widget import SetupWidget
        self.setup = SetupWidget(redvypr_instance=self.redvypr)
        widgets = {'Overview': self.overview, 'Setup': self.setup, 'Datastreams': generic_tab, 'Items': self.items, 'Item types': self.types,
                   'Calibrations': self.calibrations}
        hints = {SETUP: 'Describes the data of this redvypr. Saved in the configuration.',
                 LIBRARY: 'Can be used in several configurations. Saved in library files; as long as an entry is in no '
                          'file, it is saved in the configuration.'}
        self.areas = {}         # name -> its tabs
        for area, names in TABS.items():
            if not names:
                self.tabs.addTab(widgets[area], area)
                continue
            inner = self.areas[area] = QtWidgets.QTabWidget()
            for name in names:
                inner.addTab(widgets[name], name)
            inner.currentChanged.connect(lambda _i: self._tab_changed())
            page = QtWidgets.QWidget()
            page_layout = QtWidgets.QVBoxLayout(page)
            hint = QtWidgets.QLabel(hints[area], wordWrap=True)
            hint.setStyleSheet('color: gray')
            page_layout.addWidget(hint)
            page_layout.addWidget(inner, 1)
            self.tabs.addTab(page, area.replace('&', '&&'))
        self.tabs.currentChanged.connect(lambda _i: self._tab_changed())

        self.status = QtWidgets.QLabel('')
        self.status.setWordWrap(True)
        self.status.setTextInteractionFlags(QtCore.Qt.TextInteractionFlag.TextSelectableByMouse)
        lay = QtWidgets.QVBoxLayout(self)
        lay.addLayout(bar)
        lay.addWidget(self.tabs, 1)
        lay.addWidget(self.status)
        if tab:
            self.show_tab(tab)
        else:
            self.overview.refresh()
        self.update_status()

    def _make_calibrations_tab(self):
        """The tab Calibrations (all calibrations of the metadata); see RedvyprCalibrationsWidget."""
        try:
            from redvypr.widgets.redvypr_calibrations_widget import RedvyprCalibrationsWidget
            w = RedvyprCalibrationsWidget(redvypr_instance=self.redvypr)
            w.item_requested.connect(self.show_item)
            return w
        except ImportError:
            w = QtWidgets.QLabel('Calibrations: not available')
            w.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
            return w

    # --- tabs ---
    def show_tab(self, name: str):
        """Shows a tab by the name of an area or a tab of it ('Datastreams', 'Items', ...), see TABS."""
        wanted = OLD_NAMES.get(name.lower(), name.lower())
        for i, (area, names) in enumerate(TABS.items()):
            if area.lower() == wanted:
                self.tabs.setCurrentIndex(i)
                return self.current_tab()[1]
            for j, inner in enumerate(names):
                if inner.lower() == wanted:
                    self.areas[area].setCurrentIndex(j)
                    self.tabs.setCurrentIndex(i)
                    return self.current_tab()[1]
        raise ValueError(f'no tab {name!r}, one of {TABS}')

    def current_tab(self) -> tuple:
        """(name, widget) of the tab which is seen, inside of its area."""
        area = list(TABS)[self.tabs.currentIndex()]
        if area not in self.areas:
            return area, self.tabs.currentWidget()
        inner = self.areas[area]
        return TABS[area][inner.currentIndex()], inner.currentWidget()

    def open_target(self, target: str, itemtype=None):
        """A number of the overview was clicked."""
        if target == 'items':
            if itemtype is None:
                self.show_tab('Items')
                self.items.type_filter.setCurrentIndex(0)
            else:
                self.show_items_of_type(itemtype)
        else:
            self.show_tab({'itemtypes': 'Item types', 'calibrations': 'Calibrations', 'generic': 'Datastreams',
                           'library': LIBRARY}[target])

    def show_item(self, ref: str):
        """Shows an item in the tab Items."""
        self.show_tab('Items')
        self.items.refresh()
        it = self.redvypr.get_item(ref, at_time=self.time())
        self.items.current_ref = ref
        self.items.set_item(it)
        self._select_in_tree(ref)
        return it

    def show_type(self, name: str) -> bool:
        """Shows an item type in the tab Item types."""
        self.show_tab('Item types')
        return self.types.select_type(name)

    def show_items_of_type(self, name: str):
        """The tab Items with the items of a type (type filter)."""
        self.show_tab('Items')
        self.items.refresh()
        i = self.items.type_filter.findData(name)
        if i >= 0:
            self.items.type_filter.setCurrentIndex(i)
        return i >= 0

    def _select_in_tree(self, ref):
        from redvypr.widgets.redvypr_items_widget import ROLE_REF

        def walk(node):
            if node.data(0, ROLE_REF) == ref:
                return node
            for i in range(node.childCount()):
                found = walk(node.child(i))
                if found is not None:
                    return found
            return None
        for i in range(self.items.tree.topLevelItemCount()):
            node = walk(self.items.tree.topLevelItem(i))
            if node is not None:
                self.items.tree.blockSignals(True)
                self.items.tree.setCurrentItem(node)
                self.items.tree.blockSignals(False)
                return node
        return None

    def _tab_changed(self):
        _name, w = self.current_tab()
        if hasattr(w, 'refresh'):
            try:
                w.refresh()
            except Exception:
                logger.debug('refresh of a tab failed', exc_info=True)
        if w is self.generic_tab:
            self.generic.refresh_and_clear_filters()

    def _item_selected(self):
        ref = self.items.current_ref
        self.types.set_item(self.redvypr.get_item(ref, at_time=self.time()) if ref else None)

    def _types_changed(self):
        self.items.refresh()
        if self.items.current_ref:
            self.items.set_item(self.redvypr.get_item(self.items.current_ref, at_time=self.time()))

    # --- time ---
    def time(self) -> typing.Optional[datetime.datetime]:
        if self.use_now.isChecked():
            return None
        return datetime.datetime.fromtimestamp(self.at_time.dateTime().toMSecsSinceEpoch() / 1000,
                                               tz=datetime.timezone.utc)

    def set_time(self, at_time=None):
        """The state time of all tabs (None: now)."""
        if at_time is None:
            self.use_now.setChecked(True)
        else:
            self.at_time.setDateTime(QtCore.QDateTime.fromMSecsSinceEpoch(int(at_time.timestamp() * 1000),
                                                                         QtCore.QTimeZone.utc()))
            self.use_now.setChecked(False)

    def _time_changed(self):
        self.at_time.setEnabled(not self.use_now.isChecked())
        self.items.set_time(self.time())
        if hasattr(self.calibrations, 'set_time'):
            self.calibrations.set_time(self.time())

    # --- libraries ---
    def _fill_libraries_menu(self):
        m = self.libraries_menu
        m.clear()
        m.addAction('Load library file ...', lambda: self.load_library())
        m.addAction('Load library folder ...', lambda: self.load_library(folder=True))
        m.addAction('Save library as ...', lambda: self.items.save_library())
        m.addAction('Copy library to ...', lambda: self.items.copy_library())
        m.addSeparator()
        libs = list(self.redvypr.metadata_libraries)
        if not libs:
            a = m.addAction('(no library loaded)')
            a.setEnabled(False)
        for lib in libs:
            sub = m.addMenu(os.path.basename(os.path.normpath(lib)) + ('/' if os.path.isdir(lib) else ''))
            sub.menuAction().setToolTip(lib)
            a = sub.addAction(lib)
            a.setEnabled(False)
            sub.addAction('Unload', lambda lib=lib: self.unload_library(lib))

    def load_library(self, path=None, folder=False):
        """Loads a library with a progress dialog that also covers building the tabs."""
        path = path or self.items.choose_library(folder)
        if not path:
            return
        name = os.path.basename(os.path.normpath(path))
        with LoadProgress(self, f'Loading {name}') as progress:
            n = self.items.load_library(path=path, progress=progress)
            if n is not None:
                progress('Building the tabs', 0, 0)
                self.refresh()
                self.items.set_status(f'{n} items loaded from {path} in {progress.elapsed:.1f} s, '
                                      f'attachments: {self.items.attachments_text()}')
        self.update_status(self.items.status.text())
        return n

    def unload_library(self, path):
        from redvypr.widgets.redvypr_items_widget import unload_with_question
        if unload_with_question(self, self.redvypr, path):
            self.refresh()
            self.update_status(f'{path} unloaded')

    def show_unsaved(self):
        from redvypr.widgets.redvypr_items_widget import show_unsaved
        show_unsaved(self.btn_save, self.redvypr)

    def save_libraries(self):
        from redvypr.widgets.redvypr_items_widget import save_with_progress
        saved, message = save_with_progress(self, self.redvypr, self.btn_save)
        self.update_status(message)
        if self.tabs.currentWidget() is self.overview:
            self.overview.refresh()
        return saved

    def open_git(self, prefer=None):
        from redvypr.widgets.redvypr_item_git_widget import RedvyprItemGitWidget
        if self.git_widget is None:
            self.git_widget = RedvyprItemGitWidget(redvypr_instance=self.redvypr, prefer=prefer)
            self.git_widget.libraries_changed.connect(self.refresh)
            self.git_widget.resize(900, 600)
        else:
            self.git_widget.refresh()
        self.git_widget.show()
        self.git_widget.raise_()
        return self.git_widget

    def add_entry(self, values: typing.Optional[dict] = None):
        """
        Metadata for a datastream, device, host or all data: the dialog asks for the datastream
        (preset: the row selected in the table), scope, key, value, validity and whether it is
        persistent; values (address, key, value, valid_from, valid_until, persistent) add the
        entry without the dialog. Returns the values or None if cancelled.
        """
        if values is None:
            from redvypr.widgets.redvypr_metadata_entry_dialog import MetadataEntryDialog
            preset = None
            try:
                row = self.generic.proxy_model.mapToSource(self.generic.table_view.currentIndex()).row()
                preset = str(self.generic.base_model._raw_data[row].get('source_address', '')) or None
            except Exception:
                preset = None
            dlg = MetadataEntryDialog(self.redvypr, self, datastream=preset)
            if not dlg.exec():
                return None
            values = dlg.values()
        self.redvypr.add_metadata(values['address'], {values['key']: values['value']},
                                  valid_from=values.get('valid_from'), valid_until=values.get('valid_until'),
                                  persistent=bool(values.get('persistent', True)))
        self.generic.refresh_and_clear_filters()
        self.update_status(f"metadata added: {values['address']} {values['key']}")
        return values

    def open_query(self):
        from redvypr.widgets.redvypr_metadata_widget import MetadataWidget
        self.query_widget = MetadataWidget(redvypr=self.redvypr)
        self.query_widget.show()
        return self.query_widget

    # --- view ---
    def refresh(self):
        for w in (self.overview, self.setup, self.items, self.types, self.calibrations):
            if hasattr(w, 'refresh'):
                try:
                    w.refresh()
                except Exception:
                    logger.debug('refresh failed', exc_info=True)
        self.update_status()

    def update_status(self, prefix: str = ''):
        """Status line: the loaded libraries (and a message)."""
        libs = [redvypr_library_info(p)[0] or self.redvypr.library_name(p) + ('/' if os.path.isdir(p) else '')
                for p in self.redvypr.metadata_libraries]
        text = 'Libraries: ' + (', '.join(libs) if libs else 'none loaded')
        self.status.setText(f'{prefix} | {text}' if prefix else text)
