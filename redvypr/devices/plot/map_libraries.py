"""
The menu 'Libraries' of the map: all loaded item libraries, also the ones loaded in the Metadata window. It creates,
loads, saves and unloads them and chooses where new stations and events go. What is in them is shown by
map_stations and map_events.
"""
import logging
import os

from PyQt6 import QtWidgets

from redvypr import events, geodesy, metadata_sources, stations
from redvypr.devices.plot.map_stations import NO_LIBRARY
from redvypr.stations import same_path

logger = logging.getLogger('redvypr.device.map_libraries')
logger.setLevel(logging.INFO)

STATION, EVENT = stations.Station.ITEMTYPE, events.Event.ITEMTYPE
# what a new library is for: (item types, suggested file name)
CONTENTS = {'Stations and events': ([STATION, EVENT], 'stations_events.yaml'),
            'Only stations': ([STATION], 'stations.yaml'),
            'Only events': ([EVENT], 'events.yaml')}


class LibraryTool:
    """The libraries of one map."""

    def __init__(self, mapplot):
        self.map = mapplot
        self.redvypr = mapplot.redvypr
        self.menu = None

    def _changed(self):
        self.map.stations.refresh()
        self.map.events.refresh()
        self.map.stations.update_status()

    def create(self, path, itemtypes):
        """Creates and loads an empty library for these item types, new stations and events go there."""
        free = [e.address for e in events.of_redvypr(self.redvypr) if self.redvypr.library_of(e.address) is None]
        path = self.redvypr.create_metadata_library(path, itemtypes=itemtypes)
        if EVENT in itemtypes:
            if free:            # as in the device 'event'
                self.redvypr.set_entries_library(free, path)
            self.map.events.set_active(path)
        if STATION in itemtypes:
            self.map.stations.set_active(path)
        self._changed()
        return path

    def load(self, path) -> list:
        """Loads a library, new stations and events go there if it is made for them. See StationTool.load_library()."""
        found = self.map.stations.load_library(path)
        loaded = next((p for p in events.libraries(self.redvypr) if same_path(p, path)), None)
        if loaded is not None:
            self.map.events.set_active(loaded)
        self._changed()
        return found

    def unsaved(self) -> dict:
        """{library: number of changes which are not saved} of the libraries with changes."""
        if not self.redvypr.library_unsaved():
            return {}
        numbers = {path: len(self.redvypr.library_unsaved_of(path)) for path in self.redvypr.metadata_libraries}
        return {path: n for path, n in numbers.items() if n}

    def save_all(self) -> bool:
        """Saves all libraries with changes, also the ones without stations and events."""
        paths = list(self.unsaved())
        saved = [path for path in paths if self.map.stations.save_library(path)]
        self.map.show_message(f'{len(saved)} of {len(paths)} libraries saved')
        return len(saved) == len(paths)

    # --- dialogs ---
    def _folder(self) -> str:
        active = self.map.stations.active_library() or self.map.events.active_library()
        return os.path.dirname(active) if active else ''

    def create_dialog(self):
        content, ok = QtWidgets.QInputDialog.getItem(self.map, 'New library', 'The library is for', list(CONTENTS), 0, False)
        if not ok:
            return
        itemtypes, name = CONTENTS[content]
        path, _filter = QtWidgets.QFileDialog.getSaveFileName(
            self.map, 'New library', os.path.join(self._folder(), name), 'YAML (*.yaml)',
            options=QtWidgets.QFileDialog.Option.DontConfirmOverwrite)
        if path:
            try:
                self.create(path if path.lower().endswith(('.yaml', '.yml')) else path + '.yaml', itemtypes)
            except FileExistsError:
                QtWidgets.QMessageBox.warning(self.map, 'New library', f'{path} exists already. Load it, or choose '
                                              'another name.')
            except OSError as e:
                QtWidgets.QMessageBox.critical(self.map, 'New library', str(e))

    def load_dialog(self):
        from redvypr.widgets.redvypr_items_widget import LIBRARY_FILTER
        path, _filter = QtWidgets.QFileDialog.getOpenFileName(self.map, 'Load library', self._folder(), LIBRARY_FILTER)
        if not path:
            return
        try:
            found = self.load(path)
        except Exception as e:
            logger.warning(f'{path} not loaded', exc_info=True)
            QtWidgets.QMessageBox.critical(self.map, 'Load library', f'{path} is not loaded: {e}')
            return
        if found:
            lines = [f'{new.id}: {geodesy.format_distance(distance)}' for _old, new, distance in found]
            more = f'\n... and {len(lines) - 15} more' if len(lines) > 15 else ''
            QtWidgets.QMessageBox.warning(
                self.map, 'Load library', 'These stations are also in another library, at another position. '
                'Names must be unique:\n\n' + '\n'.join(lines[:15]) + more)

    def unload_dialog(self, path):
        from redvypr.widgets.redvypr_items_widget import unload_with_question
        if unload_with_question(self.map, self.redvypr, path):
            self._changed()

    # --- menu ---
    def fill_menu(self, menu):
        if self.redvypr is None:
            return

        def action(target, text, function, enabled=True):
            a = target.addAction(text)
            a.setEnabled(enabled)
            a.triggered.connect(lambda _c=False: function())

        def check(target, text, value, function):
            a = target.addAction(text)
            a.setCheckable(True)
            a.setChecked(value)
            a.triggered.connect(lambda on: function(on))
        sub = self.menu = menu.addMenu('Libraries')
        unsaved = self.unsaved()
        action(sub, 'New library ...', self.create_dialog)
        action(sub, 'Load library ...', self.load_dialog)
        action(sub, 'Save all', self.save_all, bool(unsaved))
        sub.addSeparator()
        for path in self.redvypr.metadata_libraries:
            n = unsaved.get(path)
            library = sub.addMenu(self.redvypr.library_label(path) + (f' ({n} not saved)' if n else ''))
            library.setToolTipsVisible(True)
            library.menuAction().setToolTip(path)
            targets = [(text, tool) for text, tool in (('New stations go here', self.map.stations),
                                                       ('New events go here', self.map.events))
                       if path in tool.possible_libraries()]
            for text, tool in targets:
                check(library, text, same_path(path, tool.target_library()), lambda _on, t=tool, p=path: t.set_active(p))
            if not targets:
                action(library, f'Only for: {", ".join(metadata_sources.library_itemtypes(path) or [])}', lambda: None, False)
            library.addSeparator()
            if path in self.map.stations.libraries() or self.map.stations.names_in(path):
                self._station_actions(library, path, action, check)
                library.addSeparator()
            action(library, 'Save', lambda p=path: self.map.stations.save_library(p), bool(n))
            action(library, 'Unload', lambda p=path: self.unload_dialog(p))
        if self.map.stations.names_in(None):
            self._station_actions(sub.addMenu(NO_LIBRARY), None, action, check)

    def _station_actions(self, menu, path, action, check):
        tool = self.map.stations
        check(menu, 'Show stations', tool.style(path).visible, lambda on: tool.set_library_visible(path, on))
        action(menu, 'Color of the stations ...', lambda: tool.color_dialog(path))
        action(menu, 'Show its region', lambda: tool.show_stations(tool.names_in(path)))
        action(menu, 'Export CSV ...', lambda: tool.export_dialog(tool.names_in(path)))
