"""
The list of the layers beside the map: tracks and raster layers in the order in which they are drawn, and below it
what has a fixed place (stations, events, shoreline, graticule). Like the layers of QGIS.
"""
import qtawesome
from PyQt6 import QtCore, QtGui, QtWidgets

from redvypr.devices.plot.map_stations import NO_LIBRARY

CONFIG = QtCore.Qt.ItemDataRole.UserRole
ICONS = {'track': 'fa5s.route', 'raster': 'fa5s.image', 'csv': 'fa5s.table', 'vector': 'fa5s.draw-polygon'}
CHECKED, UNCHECKED = QtCore.Qt.CheckState.Checked, QtCore.Qt.CheckState.Unchecked


class LayerList(QtWidgets.QListWidget):
    dropped = QtCore.pyqtSignal()

    def __init__(self, movable=True):
        super().__init__()
        self.setContextMenuPolicy(QtCore.Qt.ContextMenuPolicy.CustomContextMenu)
        if movable:
            self.setDragDropMode(QtWidgets.QAbstractItemView.DragDropMode.InternalMove)
            self.setDefaultDropAction(QtCore.Qt.DropAction.MoveAction)

    def dropEvent(self, event):
        super().dropEvent(event)
        self.dropped.emit()

    def add(self, text, checked, icon, tip='', movable=True) -> QtWidgets.QListWidgetItem:
        item = QtWidgets.QListWidgetItem(icon, text)
        flags = QtCore.Qt.ItemFlag.ItemIsEnabled | QtCore.Qt.ItemFlag.ItemIsSelectable | QtCore.Qt.ItemFlag.ItemIsUserCheckable
        item.setFlags(flags | QtCore.Qt.ItemFlag.ItemIsDragEnabled if movable else flags)
        item.setCheckState(CHECKED if checked else UNCHECKED)
        item.setToolTip(tip)
        self.addItem(item)
        return item


class LayerPanel(QtWidgets.QWidget):
    def __init__(self, mapplot):
        super().__init__()
        self.map = mapplot
        self._state = None
        self._filling = False
        self.entries = []               # (function for the check box, function filling the menu) of the fixed list
        self.shoreline = 'auto'         # when it is switched on again
        self.add_button = QtWidgets.QPushButton(qtawesome.icon('fa5s.plus'), 'Add layer')
        menu = QtWidgets.QMenu(self.add_button)
        self.fill_add_menu(menu)
        self.add_button.setMenu(menu)
        self.list = LayerList()
        self.list.setToolTip('The upper ones cover the lower ones, drag them to change the order')
        self.list.itemChanged.connect(self._checked)
        self.list.dropped.connect(lambda: self._later(self._dropped))
        self.list.itemDoubleClicked.connect(lambda item: self.map.layer_dialog(self.layer_of(item)))
        self.list.customContextMenuRequested.connect(self._show_menu)
        self.list.currentRowChanged.connect(self._update_buttons)
        self.buttons = {}
        row = QtWidgets.QHBoxLayout()
        row.addWidget(self.add_button, 1)
        for name, icon, tip, function in (
                ('Settings', 'fa5s.cog', 'Settings of the layer (double click)', lambda c: self.map.layer_dialog(c)),
                ('Up', 'fa5s.arrow-up', 'One up', lambda c: self.map.move_layer(c, 1)),
                ('Down', 'fa5s.arrow-down', 'One down', lambda c: self.map.move_layer(c, -1)),
                ('Remove', 'fa5s.trash-alt', 'Remove the layer from the map, files stay', self.remove)):
            button = self.buttons[name] = QtWidgets.QToolButton()
            button.setIcon(qtawesome.icon(icon))
            button.setToolTip(tip)
            button.clicked.connect(lambda _c=False, f=function: f(self.current()))
            row.addWidget(button)
        self.fixed = LayerList(movable=False)
        self.fixed.setToolTip('Above or below the layers, they have a fixed place')
        self.fixed.itemChanged.connect(self._fixed_checked)
        self.fixed.customContextMenuRequested.connect(self._show_fixed_menu)
        self.fixed.setSizeAdjustPolicy(QtWidgets.QAbstractScrollArea.SizeAdjustPolicy.AdjustToContents)
        layout = QtWidgets.QVBoxLayout(self)
        layout.setContentsMargins(4, 0, 4, 0)
        layout.addLayout(row)
        layout.addWidget(self.list, 1)
        layout.addWidget(QtWidgets.QLabel('Map'))
        layout.addWidget(self.fixed)
        self.setMinimumWidth(190)

    # --- content ---
    def _problem(self, config) -> str:
        layer = next((x for x in self.map.rasters + self.map.file_layers if x.config is config), None)
        return layer.error if layer is not None else ''

    def _tip(self, config) -> str:
        if config.kind == 'track':
            return f'{config.lat_addr}, {config.lon_addr}'
        layer = next((x for x in self.map.file_layers if x.config is config and x.data is not None and x.data.left_out), None)
        left_out = f'\n{layer.data.left_out} {layer.LEFT_OUT}' if layer is not None else ''
        return config.filename + left_out

    def _fixed_entries(self) -> list:
        """[(name, shown, color or icon, function(shown), function(menu) or None)]"""
        mapplot, config = self.map, self.map.config
        entries = []
        if mapplot.redvypr is not None:
            tool = mapplot.stations
            paths = [(p, tool.label(p)) for p in tool.libraries()] + ([(None, NO_LIBRARY)] if tool.names_in(None) else [])
            for path, label in paths:
                style = tool.style(path)
                entries.append((f'Stations: {label}', config.show_stations and style.visible, str(style.color.as_hex()),
                                lambda on, p=path: self._show_stations(p, on),
                                lambda menu, p=path: mapplot.libraries.fill_station_menu(menu, p)))
            entries.append(('Events', config.show_events, 'fa5s.bolt', lambda on: mapplot.events._set('show_events', on), None))
            entries.append(('Measurements on the tracks', config.show_measurements, 'fa5s.highlighter',
                            lambda on: mapplot.events._set('show_measurements', on), None))
        entries.append(('Graticule', config.show_graticule, 'fa5s.border-all', mapplot.set_graticule, None))
        entries.append(('Shoreline and land', config.shoreline != 'off', 'fa5s.water', self._show_shoreline, None))
        return entries

    def _show_stations(self, path, shown):
        tool, config = self.map.stations, self.map.config
        if shown and not config.show_stations:      # all were hidden: only this one comes back
            for other in tool.libraries() + [None]:
                tool.style(other, create=True).visible = False
            config.show_stations = True
        tool.set_library_visible(path, shown)
        self.refresh()

    def _show_shoreline(self, shown):
        if not shown:
            self.shoreline = self.map.config.shoreline
        self.map.set_shoreline(self.shoreline if shown else 'off')

    def refresh(self):
        """Shows the layers as they are in the configuration, if something has changed."""
        if self.isHidden():
            return
        layers, fixed = list(reversed(self.map.config.layers)), self._fixed_entries()
        state = [(id(c), c.kind, c.name, c.visible, str(getattr(c, 'color', '')), self._tip(c), self._problem(c)) for c in layers], \
            [entry[:3] for entry in fixed]
        if state == self._state:
            return
        self._state = state
        current = self.current()
        self._filling = True
        try:
            self.list.clear()
            for config, entry in zip(layers, state[0]):
                problem = entry[-1]
                icon = qtawesome.icon('fa5s.exclamation-triangle', color='darkorange') if problem else \
                    self._icon(ICONS[config.kind], getattr(config, 'color', None))
                item = self.list.add(config.name, config.visible, icon, problem or entry[-2])
                item.setData(CONFIG, id(config))
                if config is current:
                    self.list.setCurrentItem(item)
            self.entries = [(entry[3], entry[4]) for entry in fixed]
            self.fixed.clear()
            for name, shown, icon, _function, _menu in fixed:
                self.fixed.add(name, shown, self._color_icon(icon) if icon.startswith('#') else self._icon(icon), movable=False)
            height = sum(self.fixed.sizeHintForRow(i) for i in range(self.fixed.count())) + 2 * self.fixed.frameWidth() + 2
            self.fixed.setMaximumHeight(height)
            self.fixed.setMinimumHeight(min(height, 110))
        finally:
            self._filling = False
        self._update_buttons()

    @staticmethod
    def _icon(name, color=None):
        color = None if color is None else QtGui.QColor(*color.as_rgb_tuple(alpha=False))
        background = QtWidgets.QApplication.palette().base().color()
        if color is None or abs(QtGui.qGray(color.rgb()) - QtGui.qGray(background.rgb())) < 25 > color.hslSaturation():
            return qtawesome.icon(name)         # a grey which would not be seen
        return qtawesome.icon(name, color=color)

    @staticmethod
    def _color_icon(color):
        pixmap = QtGui.QPixmap(14, 14)
        pixmap.fill(QtGui.QColor(color))
        return QtGui.QIcon(pixmap)

    def layer_of(self, item):
        """The configuration of a row."""
        return None if item is None else next((c for c in self.map.config.layers if id(c) == item.data(CONFIG)), None)

    def current(self):
        return self.layer_of(self.list.currentItem())

    def _update_buttons(self, *_args):
        row = self.list.currentRow()
        for name, button in self.buttons.items():
            button.setEnabled(row >= 0 and not (name == 'Up' and row == 0)
                              and not (name == 'Down' and row == self.list.count() - 1))

    # --- changes by the user ---
    def _later(self, function):
        """After the list has finished its event, it is filled again then."""
        timer = QtCore.QTimer(self, singleShot=True)        # ends with this widget
        timer.timeout.connect(function)
        timer.timeout.connect(timer.deleteLater)
        timer.start(0)

    def _checked(self, item):
        config = self.layer_of(item)
        if not self._filling and config is not None:
            shown = item.checkState() == CHECKED
            if shown != config.visible:
                self._later(lambda: self.map.set_layer_visible(config, shown))

    def _fixed_checked(self, item):
        if not self._filling:
            function, shown = self.entries[self.fixed.row(item)][0], item.checkState() == CHECKED

            def change():
                function(shown)
                self.refresh()
            self._later(change)

    def _dropped(self):
        order = [self.layer_of(self.list.item(i)) for i in range(self.list.count())]
        layers = [c for c in reversed(order) if c is not None]
        self._state = None
        if {id(c) for c in layers} == {id(c) for c in self.map.config.layers}:
            self.map.set_layers(layers)
        else:
            self.refresh()

    def remove(self, config):
        if QtWidgets.QMessageBox.question(self, 'Remove layer', f'Remove {config.name} from the map?'
                                          + ('' if config.kind == 'track' else ' The file stays.')) == \
                QtWidgets.QMessageBox.StandardButton.Yes:
            self.map.remove_layer(config)

    # --- menus ---
    def fill_add_menu(self, menu):
        for text, function in self._kinds():
            menu.addAction(text).triggered.connect(lambda _c=False, f=function: f())

    def _kinds(self) -> list:
        kinds = [('Track (live position) ...', self.map.add_track_dialog),
                 ('GeoTIFF or netCDF grid ...', self.map.add_raster_dialog),
                 ('CSV file ...', self.map.add_csv_dialog),
                 ('Lines and points (GeoJSON, Shapefile, GeoPackage) ...', self.map.add_vector_dialog),
                 ('Download ...', self.map.show_downloads)]
        if self.map.redvypr is not None:
            kinds.append(('Library of stations ...', self.map.libraries.load_dialog))
        return kinds

    def menu_of(self, config) -> QtWidgets.QMenu:
        """The menu of a layer."""
        menu, mapplot = QtWidgets.QMenu(self), self.map
        menu.addAction('Settings ...').triggered.connect(lambda: mapplot.layer_dialog(config))
        menu.addAction('Zoom to layer').triggered.connect(lambda: mapplot.show_layer(config))
        if config.kind == 'track':
            follow = menu.addAction('Follow')
            follow.setCheckable(True)
            follow.setChecked(mapplot.config.follow == config.name)
            follow.triggered.connect(lambda on: mapplot.set_follow(config.name if on else ''))
            menu.addAction('Clear').triggered.connect(lambda: mapplot.clear_tracks(config))
            menu.addAction('Clear all tracks').triggered.connect(lambda: mapplot.clear_tracks())
        if config.kind in self.map.FILE_LAYERS:
            menu.addAction('Read the file again').triggered.connect(lambda: mapplot.read_file_again(config))
        menu.addSeparator()
        menu.addAction('Remove ...').triggered.connect(lambda: self.remove(config))
        return menu

    def _show_menu(self, position):
        config = self.layer_of(self.list.itemAt(position))
        menu = self.menu_of(config) if config is not None else QtWidgets.QMenu(self)
        if config is None:
            self.fill_add_menu(menu)
        menu.exec(self.list.viewport().mapToGlobal(position))

    def _show_fixed_menu(self, position):
        item = self.fixed.itemAt(position)
        fill = None if item is None else self.entries[self.fixed.row(item)][1]
        if fill is not None:
            menu = QtWidgets.QMenu(self)
            fill(menu)
            menu.exec(self.fixed.viewport().mapToGlobal(position))
            self.refresh()
