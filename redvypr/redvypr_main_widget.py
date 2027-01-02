import ast
import copy
import os
import time
import datetime
import logging
import queue
import subprocess
import sys
import yaml
from PyQt6 import QtWidgets, QtCore, QtGui
import qtawesome
import inspect
import uuid
import re
from pyqtconsole.console import PythonConsole
from pyqtconsole.highlighter import format

import redvypr.widgets.redvypr_subscribe_widget
from redvypr.gui_config import THEMES
# Import redvypr specific stuff
from redvypr.widgets.standard_device_widgets import displayDeviceWidget_standard, redvypr_deviceInitWidget, RedvyprdevicewidgetSimple, RedvyprdevicewidgetStartonly
from redvypr.widgets.dict_qtree_widget import Dictqtreewidget
from redvypr.widgets.redvypr_metadata_widget import MetadataWidget
from redvypr.widgets.redvypr_metadata_table import RedvyprMetadataTable
from redvypr.widgets.redvypr_address_widget import RedvyprAddressTable
from redvypr.widgets.redvypr_subscribe_widget import SubscribeWidget
from redvypr.widgets.redvypr_project_tab import ProjectWidget
#from redvypr.gui import datastreamWidget # Do we need this?
import redvypr.gui as gui
from redvypr import project
from redvypr.version import version
import redvypr.files as files
from redvypr.redvypr_address import RedvyprAddress
import redvypr
import faulthandler


logfile = None

if sys.stderr is not None:
    #normal mode
    faulthandler.enable()
else:
    # no-console, log to file
    log_path = os.path.join(os.path.dirname(sys.executable), "faulthandler.log")
    logfile = open(log_path, "w")
    faulthandler.enable(file=logfile)


logging.basicConfig(stream=sys.stderr)
logger = logging.getLogger('redvypr.base.redvypr_main_widget')
logger.setLevel(logging.INFO)

_logo_file = files.logo_file
_icon_file = files.icon_file

class RedvyprSaveFileDialog(QtWidgets.QDialog):
    def __init__(self, parent=None,default_file="",default_name_filters=("YAML Files (*.yaml)", "All Files (*)"),
                 folder=None):
        super().__init__(parent)

        self.setWindowTitle("Save configuration")
        self.resize(600, 400)

        # Hauptlayout für den Dialog
        main_layout = QtWidgets.QVBoxLayout(self)

        # QFileDialog einbetten
        self.file_dialog = QtWidgets.QFileDialog(self)
        self.file_dialog.setAcceptMode(QtWidgets.QFileDialog.AcceptMode.AcceptSave)
        self.file_dialog.setFileMode(QtWidgets.QFileDialog.FileMode.AnyFile)
        if folder:
            self.file_dialog.setDirectory(folder)
        self.file_dialog.selectFile(default_file)
        self.file_dialog.setNameFilters(default_name_filters)
        self.file_dialog.setDefaultSuffix("yaml")
        # WICHTIG: Verhindere den nativen Dialog
        self.file_dialog.setOption(QtWidgets.QFileDialog.Option.DontUseNativeDialog, True)

        # Benutzerdefiniertes Widget hinzufügen
        self.custom_widget = QtWidgets.QWidget(self)
        custom_layout = QtWidgets.QGridLayout(self.custom_widget)

        # Label, Textfeld und Checkbox
        self.label = QtWidgets.QLabel("Device options", self)
        self.autostart_checkbox = QtWidgets.QCheckBox("Autostart", self)
        self.loglevel_combobox = QtWidgets.QComboBox(self)
        self.loglevel_combobox.addItem('INFO')
        self.loglevel_combobox.addItem('DEBUG')
        self.loglevel_combobox.addItem('WARNING')

        self.metadata_checkbox = QtWidgets.QCheckBox("Save metadata", self)
        self.metadata_checkbox.setChecked(True)

        custom_layout.addWidget(self.label,0,0)
        custom_layout.addWidget(self.autostart_checkbox, 1, 0)
        custom_layout.addWidget(self.loglevel_combobox,1, 1)
        custom_layout.addWidget(QtWidgets.QLabel('Debug level'),1,2)
        custom_layout.addWidget(self.metadata_checkbox, 1, 3)

        self.file_dialog.setWindowFlags(self.file_dialog.windowFlags() & ~QtCore.Qt.Dialog)
        main_layout.addWidget(self.custom_widget)
        main_layout.addWidget(self.file_dialog)

        self.file_dialog.accepted.connect(self.on_save_clicked)
        self.file_dialog.rejected.connect(self.on_cancel_clicked)

    def on_save_clicked(self):
        """Benutzer klickt auf 'Speichern'."""
        print("Speichern-Button geklickt")
        self.accept()

    def on_cancel_clicked(self):
        """Benutzer klickt auf 'Abbrechen'."""
        print("Abbrechen-Button geklickt")
        self.reject()

    def selectedFiles(self):
        """Rückgabe der vom Benutzer gewählten Datei."""
        return self.file_dialog.selectedFiles()[0] if self.file_dialog.selectedFiles() else ""

    def get_custom_option(self):
        """Rückgabe der zusätzlichen Optionen."""
        return {'autostart':self.autostart_checkbox.isChecked(),
                'save_metadata': self.metadata_checkbox.isChecked(),
                'loglevel':self.loglevel_combobox.currentText()}


def list_addresses(addresses: list, limit: int = 8) -> str:
    more = f'\n... and {len(addresses) - limit} more' if len(addresses) > limit else ''
    return '\n'.join(addresses[:limit]) + more


class TabGroupButton(QtWidgets.QPushButton):
    def __init__(self,*args,**kwargs):
        super().__init__(*args,**kwargs)

#
#
#
# RedvyprInitWidget
#
#

class RedvyprInitWidget(QtWidgets.QWidget):
    """A PyQt widget for initializing the Redvypr application with configurable attributes."""

    start_application = QtCore.Signal()  # Signal to start the application

    def __init__(self, *args, hostname: str, logo_file: str, **kwargs):
        """Initialize the RedvyprInitWidget.

        Args:
            hostname (str): The default hostname to display.
            logo_file (str): Path to the logo image file.
            *args: Variable length argument list for QWidget.
            **kwargs: Arbitrary keyword arguments for QWidget.
        """
        super().__init__(*args, **kwargs)

        # Load the logo
        self.logo = QtGui.QPixmap(logo_file).scaled(120, 120, QtCore.Qt.KeepAspectRatio)

        # Main Layout
        self.setup_layout = QtWidgets.QVBoxLayout(self)

        # Create a QGridLayout for the input fields and logo
        self.input_grid = QtWidgets.QGridLayout()

        # Bold labels
        self.hostname_label = QtWidgets.QLabel("<b>Hostname:</b>")
        self.location_label = QtWidgets.QLabel("<b>Location:</b>")
        self.description_label = QtWidgets.QLabel("<b>Description:</b>")

        # Input fields
        self.hostname_input = QtWidgets.QLineEdit(hostname)
        self.location_input = QtWidgets.QLineEdit()
        self.description_input = QtWidgets.QLineEdit()

        # Logo label
        self.logo_label = QtWidgets.QLabel()
        self.logo_label.setPixmap(self.logo)
        self.logo_label.setAlignment(QtCore.Qt.AlignTop)

        # Add widgets to the grid layout
        self.input_grid.addWidget(self.logo_label, 0, 0, 3,
                                  1)  # Logo: left column, spans 3 rows

        # Add labels and inputs with minimal spacing
        self.input_grid.addWidget(self.hostname_label, 0, 1,
                                  alignment=QtCore.Qt.AlignRight)
        self.input_grid.addWidget(self.hostname_input, 0, 2)

        self.input_grid.addWidget(self.location_label, 1, 1,
                                  alignment=QtCore.Qt.AlignRight)
        self.input_grid.addWidget(self.location_input, 1, 2)

        self.input_grid.addWidget(self.description_label, 2, 1,
                                  alignment=QtCore.Qt.AlignRight)
        self.input_grid.addWidget(self.description_input, 2, 2)

        # Set column stretch to ensure proper alignment
        self.input_grid.setColumnStretch(0, 0)  # Logo column
        self.input_grid.setColumnStretch(1, 0)  # Label column
        self.input_grid.setColumnStretch(2, 1)  # Input column (takes remaining space)

        if True:
            self.input_grid.addWidget(self.hostname_label, 0, 0)
            self.input_grid.addWidget(self.hostname_input, 0, 1)
            self.input_grid.addWidget(self.location_label, 1, 0)
            self.input_grid.addWidget(self.location_input, 1, 1)
            self.input_grid.addWidget(self.description_label, 2, 0)
            self.input_grid.addWidget(self.description_input, 2, 1)
            self.input_grid.addWidget(self.logo_label, 0, 2, 3, 1)  # Span 3 rows

        # Add the grid layout to the main layout
        self.setup_layout.addLayout(self.input_grid)

        # Extra Attributes Section
        self.extra_group = QtWidgets.QGroupBox("Extra Attributes")
        self.extra_group.setCheckable(True)
        self.extra_group.setChecked(False)
        extra_lay = QtWidgets.QVBoxLayout(self.extra_group)

        # Table for Key-Value pairs
        self.extra_table = QtWidgets.QTableWidget(0, 2)
        self.extra_table.setHorizontalHeaderLabels(["Key", "Value"])
        self.extra_table.horizontalHeader().setSectionResizeMode(QtWidgets.QHeaderView.Stretch)
        extra_lay.addWidget(self.extra_table)

        # Buttons for adding/removing rows
        ex_btns = QtWidgets.QHBoxLayout()
        self.add_extra_btn = QtWidgets.QPushButton(" Add")
        self.remove_extra_btn = QtWidgets.QPushButton(" Remove")
        ex_btns.addWidget(self.add_extra_btn)
        ex_btns.addWidget(self.remove_extra_btn)
        extra_lay.addLayout(ex_btns)
        self.setup_layout.addWidget(self.extra_group)

        # Start Button
        self.start_button = QtWidgets.QPushButton("Start Redvypr (10)")
        self.setup_layout.addWidget(self.start_button)

        # Timer setup
        self.timer = QtCore.QTimer(self)
        self.timer.timeout.connect(self.update_timer)
        self.time_left = 10
        self.timer.start(1000)  # Update every second

        # Connect signals
        self.hostname_input.textChanged.connect(self.stop_timer)
        self.location_input.textChanged.connect(self.stop_timer)
        self.description_input.textChanged.connect(self.stop_timer)
        self.add_extra_btn.clicked.connect(self.add_extra_row)
        self.remove_extra_btn.clicked.connect(self.remove_extra_row)
        self.start_button.clicked.connect(self.on_start_clicked)

    def add_extra_row(self):
        """Add a new empty row to the extra attributes table."""
        row = self.extra_table.rowCount()
        self.extra_table.insertRow(row)

    def remove_extra_row(self):
        """Remove the selected row from the extra attributes table."""
        if self.extra_table.currentRow() >= 0:
            self.extra_table.removeRow(self.extra_table.currentRow())

    def update_timer(self):
        """Update the timer display on the button and trigger auto-start if time is up."""
        self.time_left -= 1
        self.start_button.setText(f"Start Redvypr ({self.time_left})")
        if self.time_left <= 0:
            self.timer.stop()
            self.on_start_clicked()

    def stop_timer(self):
        """Stop the timer if any input is changed."""
        if self.timer.isActive():
            self.timer.stop()
            self.start_button.setText("Start Redvypr")

    def on_start_clicked(self):
        """Handle the start button click (or auto-start)."""
        self.timer.stop()
        print("Starting Redvypr...")
        self.start_application.emit()

    def get_config(self) -> dict:
        """Return the current configuration as a dictionary.

        Returns:
            dict: A dictionary containing all configured attributes, including extra key-value pairs.
        """
        config_init = {
            "hostname": self.hostname_input.text(),
            "location": self.location_input.text(),
            "description": self.description_input.text(),
            "extra_attributes": {}
        }
        for row in range(self.extra_table.rowCount()):
            key_item = self.extra_table.item(row, 0)
            value_item = self.extra_table.item(row, 1)
            if key_item and value_item:
                config_init["extra_attributes"][key_item.text()] = value_item.text()
        return config_init

#
#
#
# redvyprwidget
#
#
#

class redvyprWidget(QtWidgets.QWidget):
    """This is the main widget of redvypr.

    """

    def __init__(self, width=None, height=None, config=None, hostname='redvypr', loglevel=None, redvypr_device_scan=None):
        super(redvyprWidget, self).__init__()
        self.setGeometry(50, 50, 500, 300)
        # global loglevel
        if loglevel is not None:
            logger.debug('Setting loglevel to global: "{}"'.format(loglevel))
            logger.setLevel(loglevel)
        else:  # config loglevel
            try:
                logger.setLevel(config.loglevel)
            except:
                logger.debug('Could not set loglevel')

        # Lets create the heart of redvypr
        if config is not None:
            config_tmp = config.model_dump(exclude='devices')
            config_tmp_obj = redvypr.RedvyprConfig(**config_tmp)
            config_tmp_obj.project = config.project     # with its folder
        else:
            config_tmp_obj = config

        # folder of the configuration (main window), else the one redvypr was started in
        self.config_folder = os.getcwd()
        self.start_after_close = None       # configuration redvypr starts with after it was closed

        self.__init_params__ = {
            'width': width, 'height': height,
            'config_without_devices': config_tmp_obj,
            'config_full': config,
            'hostname': hostname, 'loglevel': loglevel,
            'redvypr_device_scan': redvypr_device_scan
        }

        # Main-Container: QStackedWidget
        self.stack = QtWidgets.QStackedWidget(self)
        self.main_layout = QtWidgets.QVBoxLayout(self)
        self.main_layout.addWidget(self.stack)

        # 1. Page: Setup
        #self.setup_page = RedvyprInitWidget(hostname=hostname, logo_file=_icon_file)
        #self.setup_page.start_application.connect(self.start_main_application)

        # 2. Page: The redvypr UI
        self.main_app_page = QtWidgets.QWidget()
        self.main_app_layout = QtWidgets.QVBoxLayout(self.main_app_page)
        self.devicetabs = QtWidgets.QTabWidget()
        self.main_app_layout.addWidget(self.devicetabs)

        # Add to layout
        #self.stack.addWidget(self.setup_page)
        self.stack.addWidget(self.main_app_page)

        # Start on first (setup) page
        self.stack.setCurrentIndex(0)

        if width and height:
            self.resize(int(width), int(height))
        if ((width is not None) and (height is not None)):
            self.resize(int(width), int(height))

        # Initialize redvypr
        self.initialize_redvypr(hostname)
        #self.start_main_application() # Not using the init_widget anymore

    def start_main_application(self):
        """Function is called when the user has configured redvypr"""
        # Get values
        config_init = self.setup_page.get_config()
        new_hostname = config_init.pop("hostname")

        # Initialize redvypr
        self.initialize_redvypr(new_hostname)

        # Add the metadata (if existing)
        metadata = {}
        extra_attributes = config_init.pop("extra_attributes")
        for k,content in config_init.items():
            if len(content) > 0:
                metadata[k] = content

        for k, content in extra_attributes.items():
            if len(content) > 0:
                metadata[k] = content

        raddress = RedvyprAddress(host=new_hostname,uuid=self.redvypr.hostinfo["uuid"])

        if len(metadata.keys())>0:
            logger.info(f"Adding global metadata: {metadata}")
            self.redvypr.set_metadata(raddress, metadata=metadata)
        else:
            logger.info(f"No global metadata")

        # Switch to main window
        self.stack.setCurrentIndex(1)

    def initialize_redvypr(self, hostname):
        """ Args:
            width:
            height:
            config: Either a string containing a path of a yaml file, or a list with strings of yaml files
        """
        c = self.__init_params__
        # Configuration comes later after all widgets are initialized
        progress = None
        if getattr(c["config_without_devices"], 'metadata_libraries', None):
            from redvypr.widgets.load_progress import LoadProgress
            progress = LoadProgress(None, 'redvypr: loading libraries', cancel=False)
        try:
            self.redvypr = redvypr.Redvypr(hostname=hostname,
                                           config=c["config_without_devices"],
                                           redvypr_device_scan=c["redvypr_device_scan"],
                                           loglevel=c["loglevel"], library_progress=progress)
        finally:
            if progress is not None:
                progress.close()
        self.redvypr.device_path_changed.connect(self.__populate_devicepathlistWidget)
        self.redvypr.device_added.connect(self._add_device_gui)

        # Fill the layout
        #self.devicetabs = QtWidgets.QTabWidget()
        self.devicetabs.setMovable(True)
        self.devicetabs.setTabsClosable(True)
        self.devicetabs.tabCloseRequested.connect(self.closeTab)
        # Create home tab, here all devices are listed
        self.createHomeWidget()
        tab_index = self.devicetabs.addTab(self.__homeWidget, 'Home')
        # Add an icon
        try:
            iconname = self.redvypr.config.gui_home_icon
            if iconname == 'redvypr':
                home_icon = QtGui.QIcon(_icon_file)
            else:
                home_icon = qtawesome.icon(iconname)
            logger.debug('Found icon for home')
            self.devicetabs.setTabIcon(tab_index, home_icon)
        except:
            device_icon = None

        self.project_widget = ProjectWidget(self)
        self.devicetabs.addTab(self.project_widget, qtawesome.icon('fa5s.folder'), 'Project')
        self.project_widget.unsaved_changed.connect(self._mark_project_tab)
        for index in range(self.devicetabs.count()):        # only devices can be closed
            for side in (QtWidgets.QTabBar.ButtonPosition.LeftSide, QtWidgets.QTabBar.ButtonPosition.RightSide):
                self.devicetabs.tabBar().setTabButton(index, side, None)

        # A timer to gather all the data from the devices
        self.devicereadtimer = QtCore.QTimer()
        self.devicereadtimer.timeout.connect(self.readguiqueue)
        self.devicereadtimer.start(100)
        # Add the devices
        self.redvypr.add_devices_from_config(c["config_full"], rename_if_exists=False)
        # Update hostinformation widgets
        self.__update_hostinfo_widget__()
        self.__populate_devicepathlistWidget()
        # Cross link myself
        self.redvypr.redvypr_widget = self
        # the widgets of the devices can complete their configuration
        self.redvypr.remember_settings()

    def createHomeWidget(self):
        """
        Creates the home widget with the basic information/control/config functionality
        :return:
        """
        self.__homeWidget = QtWidgets.QTabWidget()
        self.home_widget_layout = QtWidgets.QVBoxLayout(self.__homeWidget)
        self.device_table_widget = gui.deviceTableWidget(redvyprWidget=self)
        #font = QtGui.QFont('Arial', 20)
        font = QtGui.QFont('Arial')
        font.setBold(True)
        self.__mainLabel = QtWidgets.QLabel('Host information')
        self.__mainLabel.setFont(font)
        self.__mainLabel.setAlignment(QtCore.Qt.AlignCenter)
        self.home_widget_layout.addWidget(self.__mainLabel)
        # The configuration of the redvypr
        self.create_devicepathwidget()
        self.create_statuswidget_compact()
        # self.devicetabs.addTab(self.__devicepathwidget,'Status')
        self.home_widget_layout.addWidget(self.__statuswidget_compact)

        # Device path
        self.add_device_button = QtWidgets.QPushButton('Add Device')
        self.add_device_button.clicked.connect(self.open_add_device_widget)
        self.add_device_button.setFont(font)
        self.edit_metadata_button = QtWidgets.QPushButton('Metadata')
        self.edit_metadata_button.setToolTip('All metadata: generic entries, items (sensors, boards, ...), '
                                             'item types and calibrations, item libraries and git')
        self.edit_metadata_button.clicked.connect(lambda: self.open_metadata_window())
        self.edit_metadata_button.setFont(font)
        # Add buttons to widget
        self.home_widget_layout.addWidget(self.edit_metadata_button)
        self.home_widget_layout.addWidget(self.add_device_button)
        # Add device table to widget
        self.home_widget_layout.addWidget(self.device_table_widget)


    def open_console(self):
        """ Opens a pyqtconsole console widget

        """
        if True:
            width = 800
            height = 500
            # Console
            self.console = PythonConsole(formats={
                'keyword': format('darkBlue', 'bold')
            })
            self.console.setWindowIcon(QtGui.QIcon(_icon_file))
            self.console.setWindowTitle("redvypr console")
            self.console.push_local_ns('redvypr_widget', self)
            self.console.push_local_ns('redvypr', self.redvypr)
            self.console.resize(width, height)
            self.console.show()
            self.console.eval_queued()

        # self.devicetabs.addTab(self.console,'Console')

    def renamedevice(self, oldname, name):
        """ Renames a devices
        """
        funcname = 'renamedevice()'
        for dev in self.redvypr.devices:
            devname = dev['device'].name
            if (devname == name):  # Found a device with that name already, lets do nothging
                logger.debug(funcname + ': Name already in use. Will not rename')
                return False

        for dev in self.redvypr.devices:
            devname = dev['device'].name
            if devname == oldname:  # Found the device, lets rename it
                dev['device'].change_name(name)
                widget = dev['widget']
                for i in range(self.devicetabs.count()):
                    if self.devicetabs.widget(i) == widget:
                        self.devicetabs.setTabText(i, name)
                        break

                break

        return True

    def readguiqueue(self):
        """This periodically called function reads the guiqueue and calls
        the widgets of the devices update function (if they exist)

        """
        # Update devices
        for devicedict in self.redvypr.devices:
            device = devicedict['device']
            if True:
                # Feed the data into the modules/functions/objects and
                # let them treat the data
                for i, (guiqueue, gui_widget) in enumerate(devicedict['guiqueues']):
                    while True:
                        try:
                            data = guiqueue.get(block=False)
                        except:
                            break

                        # The old school way
                        # Updating the widget, if existing
                        try:
                            gui_widget.update_plot(data)
                        except:
                            pass

                        # Updating the widget, if existing
                        try:
                            gui_widget.update_data(data)
                        except:
                            pass



    def load_config(self):
        """ Loads a configuration file
        """
        funcname = self.__class__.__name__ + '.load_config():'
        logger.debug(funcname)
        conffile, _ = QtWidgets.QFileDialog.getOpenFileName(self, "Load configuration", self.config_folder,
                                                            "Yaml Files (*.yaml);;All Files (*)")
        if conffile and project.is_project(conffile):
            self.open_project(conffile)
        elif conffile:
            self.config_folder = os.path.dirname(os.path.abspath(conffile))
            self.redvypr.apply_config(conffile)

    # --- project (redvypr.project) ---
    def new_project(self):
        """Creates a project, with or without the present devices, and opens it."""
        from redvypr.widgets.redvypr_project_widget import Cloner, NewProjectDialog
        current = self.redvypr.project
        dialog = NewProjectDialog(self, os.path.dirname(current.folder) if current else self.config_folder,
                                  has_content=not self.redvypr.is_empty())
        if not dialog.exec():
            return
        try:
            file = self.redvypr.create_project(dialog.folder(), dialog.name.text().strip(),
                                               use_current=dialog.use_current.isChecked(),
                                               options=dialog.options(), clone=Cloner(self))
        except Exception as e:
            logger.warning('Could not create the project', exc_info=True)
            QtWidgets.QMessageBox.warning(self, 'New project', f'The project was not created: {e}')
            return
        self.open_project(file)

    def open_project_dialog(self):
        current = self.redvypr.project
        file, _ = QtWidgets.QFileDialog.getOpenFileName(
            self, 'Open project', os.path.dirname(current.folder) if current else self.config_folder,
            f'Projects ({project.CONFIG});;Yaml Files (*.yaml)')
        if file:
            self.open_project(file)

    def open_project(self, file: str):
        """Opens a project here if nothing is loaded yet, else redvypr starts again with it."""
        if not project.is_project(file):
            QtWidgets.QMessageBox.information(
                self, 'Open project', f'{file} is a configuration without a project.\n\nLoad it with "File", "Load" and '
                                      'make a project of it with "Project", "New".')
            return
        if self.redvypr.is_empty():
            self.redvypr.apply_config(file)
            self.project_opened()
            return
        box = QtWidgets.QMessageBox
        answer = box.question(self, 'Open project', f'redvypr stops its devices, closes and starts again with the project\n'
                                                    f'{project.config_file(file)}',
                              box.StandardButton.Ok | box.StandardButton.Cancel, box.StandardButton.Ok)
        if answer == box.StandardButton.Ok:
            self.start_after_close = project.config_file(file)
            self.window().close()
            self.start_after_close = None       # still here: closing was cancelled

    def open_files(self):
        """Shows the tab "Project" with all files redvypr uses, returns the widget of the files."""
        self.devicetabs.setCurrentWidget(self.project_widget)
        self.project_widget.refresh()
        return self.project_widget.files

    def _mark_project_tab(self, unsaved: bool):
        self.devicetabs.setTabText(self.devicetabs.indexOf(self.project_widget), 'Project \u25cf' if unsaved else 'Project')

    def save_all(self) -> bool:
        """Saves the changed libraries and the configuration, False if something is not saved."""
        return self.save_libraries() and self.save_project()

    def save_libraries(self, path: str | None = None) -> bool:
        """Saves one library or all with changes."""
        from redvypr.widgets.load_progress import LoadProgress
        if not self.redvypr.library_unsaved():
            return True
        try:
            if path is not None:
                self.redvypr.save_metadata_library(path)
            else:
                with LoadProgress(self, 'Saving libraries', cancel=False) as progress:
                    self.redvypr.save_metadata_libraries(progress=progress)
        except Exception as e:
            logger.warning('Could not save the libraries', exc_info=True)
            QtWidgets.QMessageBox.warning(self, 'Save libraries', f'Not saved: {e}')
            return False
        return True

    def project_opened(self):
        current = self.redvypr.project
        if current is not None:
            self.config_folder = current.folder
            self.window().setWindowTitle(f"{current.name} - {self.redvypr.hostinfo['host']}")
        self.project_widget.refresh()

    def save_project(self) -> bool:
        """Saves the configuration of the project into its file."""
        current = self.redvypr.project
        if current is None:
            return self.save_config()
        try:
            self.redvypr.save_config(current.file)
        except Exception as e:
            logger.warning('Could not save the project', exc_info=True)
            QtWidgets.QMessageBox.warning(self, 'Save project', f'The project was not saved: {e}')
            return False
        return True

    def save_config(self) -> bool:
        """ Saves a configuration file, False if it was cancelled
        """
        funcname = self.__class__.__name__ + '.save_config():'
        logger.debug(funcname)
        tstr = datetime.datetime.now().strftime('%Y-%m-%d_%H%M%S')
        fname_suggestion = 'config_' + self.redvypr.hostinfo[
            'host'] + '_' + tstr + '.yaml'
        if self.redvypr.project is not None:
            fname_suggestion = os.path.basename(self.redvypr.project.file)
        dialog = RedvyprSaveFileDialog(self, default_file=fname_suggestion, folder=self.config_folder)
        if dialog.exec():
            fname_full = dialog.selectedFiles()
            options = dialog.get_custom_option()
            autostart_save = options['autostart']
            loglevel_save = options['loglevel']
            save_metadata = options['save_metadata']  # Check if metadata shall be saved
            if fname_full and not save_metadata:
                save_metadata = self.ask_save_metadata()
                if save_metadata is None:
                    return False
            if fname_full:
                self.config_folder = os.path.dirname(os.path.abspath(fname_full))
                self.redvypr.save_config(fname=fname_full, add_metadata=save_metadata, set_loglevel=loglevel_save,
                                         autostart=autostart_save)
                return True
        return False

    def ask_save_metadata(self) -> bool | None:
        """
        Asks before a configuration is saved without metadata which are saved nowhere else.
        True: save them as well, False: without them, None: cancelled.
        """
        lost = self.redvypr.metadata_lost_without()
        if not lost:
            return False
        box = QtWidgets.QMessageBox
        answer = box.question(self, 'Metadata are not saved',
                              f'"Save metadata" is off, but the metadata of {len(lost)} address(es) are in no file:'
                              f'\n{list_addresses(lost)}\n\nSave them in the configuration as well?',
                              box.StandardButton.Yes | box.StandardButton.No | box.StandardButton.Cancel,
                              box.StandardButton.Yes)
        return {box.StandardButton.Yes: True, box.StandardButton.No: False}.get(answer)

    def open_metadata_window(self, tab=None):
        """
        Opens the Metadata window (Overview, Datastreams & Setup, Library),
        one per redvypr window; tab: the tab to show (default Overview).
        """
        from redvypr.widgets.redvypr_metadata_window import RedvyprMetadataWindow
        win = getattr(self, 'metadata_window', None)
        if win is None:
            win = RedvyprMetadataWindow(redvypr_instance=self.redvypr)
            win.resize(1300, 780)
            self.metadata_window = win
        else:
            win.refresh()
        win.show_tab(tab or 'Overview')
        win.show()
        win.raise_()
        return win

    def open_edit_metadata_widget(self):
        """The Metadata window at the tab Datastreams (former 'Edit Metadata')."""
        return self.open_metadata_window('Datastreams')

    def open_items_widget(self):
        """The Metadata window at the tab Items (former 'Items' window)."""
        return self.open_metadata_window('Items')

    def open_add_device_widget(self):
        """
        Opens a widget to let the user add redvypr devices
        """
        app = QtWidgets.QApplication.instance()
        screen = app.primaryScreen()
        # print('Screen: %s' % screen.name())
        size = screen.size()
        # print('Size: %d x %d' % (size.width(), size.height()))
        rect = screen.availableGeometry()
        # print('Available: %d x %d' % (rect.width(), rect.height()))
        self.add_device_widget = gui.redvyprAddDeviceWidget(redvypr=self.redvypr)
        self.add_device_widget.resize(int(rect.width() * 0.75), int(rect.height() * 0.75))
        self.add_device_widget.show()


    def _add_device_gui(self, devicelist):
        """ Function is called via the redvypr.add_device signal and is adding
        all the gui functionality to the device

        """
        funcname = __name__ + '._add_device_gui():'
        logger.debug(funcname)
        devicedict = devicelist[0]
        ind_devices = devicelist[1]
        devicemodule = devicelist[2]
        # The widget shown in the tab
        device = devicedict['device']
        devicewidget = QtWidgets.QWidget()
        devicewidget.device = device  # Add the device to the devicewidget
        devicelayout = QtWidgets.QVBoxLayout(devicewidget)

        # Search first for a redvyprdevicewidget, if one is found, take it, otherwise use a init/display widget pair
        try:
            redvyprdevicewidget = devicemodule.RedvyprDeviceWidget
        except:
            logger.debug(funcname + 'Widget does not have a RedvyprDeviceWidget using init/display combination')
            redvyprdevicewidget = None

        if redvyprdevicewidget is not None:
            initargs = inspect.signature(redvyprdevicewidget.__init__)
            initargs_parameters = dict(initargs.parameters)
            initargs2 = None
            if (RedvyprdevicewidgetStartonly in redvyprdevicewidget.__mro__):
                initargs2 = inspect.signature(redvypr_deviceInitWidget.__init__)
            if (RedvyprdevicewidgetSimple in redvyprdevicewidget.__mro__):
                initargs2 = inspect.signature(redvypr_deviceInitWidget.__init__)
            if initargs2 is not None:
                logger.debug(funcname + 'adding arguments {}'.format(dict(initargs2.parameters)))
                initargs_parameters.update(dict(initargs2.parameters))

            initdict = {}
            if ('device' in initargs_parameters.keys()):
                initdict['device'] = device
            if ('redvypr' in initargs_parameters.keys()):
                initdict['redvypr'] = self.redvypr


            device.redvyprdevicewidget = redvyprdevicewidget(**initdict)
            devicelayout.addWidget(device.redvyprdevicewidget)

            self.redvypr.devices[ind_devices]['guiqueues'][0][1] = device.redvyprdevicewidget
            self.redvypr.devices[ind_devices]['displaywidget'] = device.redvyprdevicewidget
            self.redvypr.devices[ind_devices]['initwidget'] = device.redvyprdevicewidget
        else: # Use the init/displaywidget, using tabs
            # The tab for the init and device tab
            devicetab = QtWidgets.QTabWidget()
            devicetab.setMovable(True)
            devicelayout.addWidget(devicetab)
            # Now add all the widgets to the device
            #
            # Create the init widget
            try:
                deviceinitwidget_bare = devicemodule.initDeviceWidget
            except:
                logger.debug(funcname + 'Widget does not have a deviceinitwidget using standard one')
                # logger.exception(e)
                deviceinitwidget_bare = redvypr_deviceInitWidget  # Use a standard widget


            # Call the deviceinitwidget with extra arguments
            initargs = inspect.signature(deviceinitwidget_bare.__init__)
            initargs_parameters = dict(initargs.parameters)
            logger.debug(funcname + 'Initargs for initwidget {}'.format( initargs_parameters))
            # Check if the parent is a deviceinitwidget
            #print('Deviceninit MRO',deviceinitwidget_bare.__mro__)
            if redvypr_deviceInitWidget in deviceinitwidget_bare.__mro__:
                logger.debug(funcname + ' Child of deviceinitwidet')
                initargs2 = inspect.signature(redvypr_deviceInitWidget.__init__)
                logger.debug(funcname + 'adding arguments {}'.format(dict(initargs2.parameters)))
                initargs_parameters.update(dict(initargs2.parameters))
            else:
                initargs_parameters = dict(initargs.parameters)

            initdict = {}
            if ('device' in initargs_parameters.keys()):
                initdict['device'] = device

            if ('redvypr' in initargs_parameters.keys()):
                initdict['redvypr'] = self.redvypr

            if ('tabwidget' in initargs_parameters.keys()):
                initdict['tabwidget'] = devicetab

            # https://stackoverflow.com/questions/334655/passing-a-dictionary-to-a-function-as-keyword-parameters
            try:
                deviceinitwidget = deviceinitwidget_bare(**initdict)
            except Exception as e:
                logger.warning(funcname + 'Could not add deviceinitwidget because of:')
                logger.exception(e)
                deviceinitwidget = QtWidgets.QWidget()  # Use a standard widget

            # Connect the connect signal with connect_device()
            try:
                logger.debug(funcname + 'Connect signal connected')
                deviceinitwidget.connect.connect(self.connect_device)
            except Exception as e:
                logger.debug(funcname + 'Widget does not have connect signal:' + str(e))

            device.deviceinitwidget = deviceinitwidget
            #
            # Check if we have a widget to display the data
            # Create the displaywidget
            #
            try:
                devicedisplaywidget = devicemodule.displayDeviceWidget
            except Exception as e:
                logger.debug(funcname + 'No displaywidget found for {:s}'.format(str(devicemodule)))
                ## Using the standard display widget
                # devicedisplaywidget = displayDeviceWidget_standard
                devicedisplaywidget = None

            # Add init widget
            try:
                tablabelinit = str(device.device_parameter.gui_tablabel_init)
            except:
                tablabelinit = 'Init'
            # print('Device hallo hallo',device.config)
            # device.config['redvypr_device']['gui_tablabel_status']

            devicetab.addTab(deviceinitwidget, tablabelinit)

            # Devices can have their specific display objects, if one is
            # found, initialize it, otherwise just the init Widget
            if (devicedisplaywidget is not None):
                initargs = inspect.signature(devicedisplaywidget.__init__)
                initdict = {}
                if ('device' in initargs.parameters.keys()):
                    initdict['device'] = device

                if ('tabwidget' in initargs.parameters.keys()):
                    initdict['tabwidget'] = devicetab

                if ('deviceinitwidget' in initargs.parameters.keys()):
                    initdict['deviceinitwidget'] = deviceinitwidget

                # https://stackoverflow.com/questions/334655/passing-a-dictionary-to-a-function-as-keyword-parameters
                devicedisplaywidget_called = devicedisplaywidget(**initdict)
                # Add the widget to the device
                device.devicedisplaywidget = devicedisplaywidget_called
                # Test if the widget has a tabname
                try:
                    tablabeldisplay = devicedisplaywidget_called.tabname
                except:
                    try:
                        tablabeldisplay = str(device.device_parameter.gui_tablabel_display)
                    except:
                        tablabeldisplay = 'Display'

                # Check if the widget has included itself, otherwise add the displaytab
                # This is useful to have the displaywidget add several tabs
                # by using the tabwidget argument of the initdict
                if (devicetab.indexOf(devicedisplaywidget_called)) < 0:
                    devicetab.addTab(devicedisplaywidget_called, tablabeldisplay)
                    # Append the widget to the processing queue

                # Update the first entry of the guiqueue list with the displaywidget
                self.redvypr.devices[ind_devices]['guiqueues'][0][1] = devicedisplaywidget_called
                self.redvypr.devices[ind_devices]['displaywidget'] = devicedisplaywidget_called
                self.redvypr.devices[ind_devices]['initwidget'] = deviceinitwidget

            else:
                self.redvypr.devices[ind_devices]['initwidget'] = deviceinitwidget
                self.redvypr.devices[ind_devices]['displaywidget'] = None


        self.redvypr.devices[ind_devices]['widget'] = devicewidget  # This is the displaywidget

        #
        # Add the devicelistentry to the widget, this gives the full information to the device
        #
        # 22.11.2022 TODO, this needs to be replaced by functional arguments instead of properties
        self.redvypr.devices[ind_devices]['initwidget'].redvyprdevicelistentry = self.redvypr.devices[ind_devices]
        self.redvypr.devices[ind_devices]['initwidget'].redvypr = self.redvypr
        if (len(self.redvypr.devices[ind_devices]['guiqueues']) > 0):
            if self.redvypr.devices[ind_devices]['guiqueues'][0][1] is not None:
                self.redvypr.devices[ind_devices]['guiqueues'][0][1].redvyprdevicelistentry = self.redvypr.devices[ind_devices]
                self.redvypr.devices[ind_devices]['guiqueues'][0][1].redvypr = self.redvypr


        # Get an icon for the device
        try:
            iconname = device.device_parameter.gui_icon
            device_icon = qtawesome.icon(iconname)
            logger.debug(funcname + 'Found icon for device')
        except:
            device_icon = None

        # Add the widget to the devicetab, or as a sole window or hide
        widgetname = device.name
        widgetloc = device.device_parameter.gui_dock

        if widgetloc == 'Window':
            devicewidget.setParent(None)
            devicewidget.setWindowTitle(widgetname)
            devicewidget.show()
        elif widgetloc == 'Hide':
            devicewidget.setParent(None)
            devicewidget.setWindowTitle(widgetname)
            devicewidget.hide()
        else:
            if device_icon is not None:
                self.devicetabs.addTab(devicewidget, device_icon, widgetname)
            else:
                self.devicetabs.addTab(devicewidget, widgetname)
            #self.devicetabs.setCurrentWidget(devicewidget)

        # All set, now call finalizing functions
        # Finalize the initialization by calling a helper function (if exist)
        try:
            deviceinitwidget.finalize_init()
        except Exception as e:
            pass
            #logger.debug(funcname + ':finalize_init():' + str(e))

        try:
            devicedisplaywidget_called.finalize_init()
        except Exception as e:
            pass
            #logger.debug(funcname + ':finalize_init():' + str(e))

    def connect_device(self, device):
        """ Handles the connect signal from devices, called when the connection between the device shall be changed
        """
        logger.debug('Connect clicked')
        if (type(device) == dict):
            device = device['device']
        self.open_connect_widget(device=device)

    def open_connect_widget(self, device=None):
        funcname = __name__ + '.open_connect_widget()'
        logger.debug(funcname + ':' + str(device))
        self.__subscribe_widget = SubscribeWidget(redvypr=self.redvypr, device=device)
        self.__subscribe_widget.show()

    def __hostname_changed_click(self):
        hostname, ok = QtWidgets.QInputDialog.getText(self, 'redvypr hostname', 'Enter new hostname:')
        if ok:
            self.redvypr.hostinfo['host'] = hostname
            self.__hostname_line.setText(hostname)

    def __update_hostinfo_widget__(self):
        """
        Updates the hostinformation
        Returns:

        """
        funcname = __name__ + '.__update_hostinfo_widget__()'
        pass

    def __update_status_widget__(self):
        """
        Updates the status information
        Returns:

        """


        if self.redvypr.datadistthread.is_alive() == False:
            self.__status_thread.setText(
                'Datadistribution thread is not running! This is bad, consider restarting redvypr.')
            self.__status_thread.setStyleSheet("QLabel { background-color : white; color : red; }")
        else:
            try:
                npackets = self.redvypr.packets_processed
            except:
                npackets = 0
            if (npackets > 0) and (self.redvypr.dt_avg_datadist > 0):
                packets_pstr = npackets / self.redvypr.dt_avg_datadist
            else:
                packets_pstr = 0.0

            trun = time.time() - self.redvypr.t_thread_start
            npackets_total = self.redvypr.packets_counter
            statusstr = 'Running: {:.0f}s, dt: {:0.5f}s (needed {:0.5f}s, {:6.1f} packets/s), Packets processed {:d}'.format(trun, self.redvypr.dt_datadist, self.redvypr.dt_avg_datadist, packets_pstr, npackets_total)
            self.__status_thread.setText(statusstr)

    def create_statuswidget_compact(self):
        """Creates the statuswidget

        """
        self.redvypr.status_update_signal.connect(self.__update_status_widget__)
        self.redvypr.hostconfig_changed_signal.connect(self.__update_hostinfo_widget__)
        self.__statuswidget_compact = QtWidgets.QWidget()
        layout = QtWidgets.QFormLayout(self.__statuswidget_compact)
        self.__status_thread_label = QtWidgets.QLabel('Data distribution thread:')
        # dt
        self.__status_thread = QtWidgets.QLabel('')
        self.__update_status_widget__()
        layout.addRow(self.__status_thread_label,self.__status_thread)#, self.__status_dtneeded)

        # Hostname
        self.__hostname_label = QtWidgets.QLabel('Hostname:')
        self.__hostname_line = QtWidgets.QLabel('')
        self.__hostname_line.setAlignment(QtCore.Qt.AlignRight)
        self.__hostname_line.setTextInteractionFlags(QtCore.Qt.TextSelectableByMouse)
        self.__hostname_line.setText(self.redvypr.hostinfo['host'])
        # UUID
        self.__uuid_label = QtWidgets.QLabel('UUID:')
        self.__uuid_line = QtWidgets.QLabel('')
        self.__uuid_line.setAlignment(QtCore.Qt.AlignRight)
        self.__uuid_line.setTextInteractionFlags(QtCore.Qt.TextSelectableByMouse)
        self.__uuid_line.setText(self.redvypr.hostinfo['uuid'])
        # IP
        self.__ip_label = QtWidgets.QLabel('IP:')
        self.__ip_line = QtWidgets.QLabel('')
        self.__ip_line.setAlignment(QtCore.Qt.AlignRight)
        self.__ip_line.setTextInteractionFlags(QtCore.Qt.TextSelectableByMouse)
        self.__ip_line.setText(self.redvypr.hostinfo['addr'])
        # Change the hostname
        self.__hostinfo_opt_btn = QtWidgets.QPushButton('Edit optional information')
        self.__hostinfo_opt_btn.clicked.connect(self.__hostinfo_opt_changed_click)

        self.__statuswidget_pathbtn = QtWidgets.QPushButton('Edit device path')
        self.__statuswidget_pathbtn.clicked.connect(self.show_devicepathwidget)

        layout.addRow(self.__hostname_label, self.__hostname_line)
        layout.addRow(self.__uuid_label, self.__uuid_line)
        layout.addRow(self.__ip_label, self.__ip_line)
        layout.addRow(self.__ip_label, self.__ip_line)
        #layout.addRow(self.__host_config_label,self.__host_config_btn)
        #self.__host_config_widget_layout.addRow(self.__hostinfo_opt_btn)
        #self.__host_config_widget_layout.addRow(self.__statuswidget_pathbtn)

        logo = QtGui.QPixmap(_logo_file)
        logolabel = QtWidgets.QLabel()
        logolabel.setPixmap(logo)
        # layout.addRow(logolabel)

    def __open_configWidget(self):
        self.__host_config_widget.show()

    def create_statuswidget(self):
        """Creates the statuswidget

        """
        self.redvypr.status_update_signal.connect(self.__update_status_widget__)
        self.redvypr.hostconfig_changed_signal.connect(self.__update_hostinfo_widget__)
        self.__statuswidget = QtWidgets.QWidget()
        layout = QtWidgets.QFormLayout(self.__statuswidget)
        # dt
        self.__status_dt = QtWidgets.QLabel('Distribution time: {:0.5f}s'.format(self.redvypr.dt_datadist))
        self.__status_dtneeded = QtWidgets.QLabel(' (needed {:0.5f}s)'.format(self.redvypr.dt_avg_datadist))

        layout.addRow(self.__status_dt, self.__status_dtneeded)

        # Hostname
        self.__hostname_label = QtWidgets.QLabel('Hostname:')
        self.__hostname_line = QtWidgets.QLabel('')
        self.__hostname_line.setAlignment(QtCore.Qt.AlignRight)
        self.__hostname_line.setTextInteractionFlags(QtCore.Qt.TextSelectableByMouse)
        self.__hostname_line.setText(self.redvypr.hostinfo['host'])
        # UUID
        self.__uuid_label = QtWidgets.QLabel('UUID:')
        self.__uuid_line = QtWidgets.QLabel('')
        self.__uuid_line.setAlignment(QtCore.Qt.AlignRight)
        self.__uuid_line.setTextInteractionFlags(QtCore.Qt.TextSelectableByMouse)
        self.__uuid_line.setText(self.redvypr.hostinfo['uuid'])
        # IP
        self.__ip_label = QtWidgets.QLabel('IP:')
        self.__ip_line = QtWidgets.QLabel('')
        self.__ip_line.setAlignment(QtCore.Qt.AlignRight)
        self.__ip_line.setTextInteractionFlags(QtCore.Qt.TextSelectableByMouse)
        self.__ip_line.setText(self.redvypr.hostinfo['addr'])

        # Location
        try:
            location = self.redvypr.metadata['location'].data
        except:
            location = ''

        self.__loc_label = QtWidgets.QLabel('Location:')
        self.__loc_text = QtWidgets.QLineEdit(location)
        self.__loc_text.textold = self.__loc_text.text()  # the old text to check again
        self.__loc_text.editingFinished.connect(self.__hostinfo_opt_changed_text)

        # Description
        try:
            description = self.redvypr.metadata['description'].data
        except:
            description = ''

        self.__desc_label = QtWidgets.QLabel('Description:')
        self.__desc_text = QtWidgets.QLineEdit(description)
        self.__desc_text.textold = self.__desc_text.text()  # the old text to check again
        self.__desc_text.editingFinished.connect(self.__hostinfo_opt_changed_text)

        # Lon
        try:
            lon = self.redvypr.metadata['lon'].data
        except:
            lon = -9999.0

        # Lon/Lat
        try:
            lat = self.redvypr.metadata['lat'].data
        except:
            lat = -9999.0

        self.__lon_label = QtWidgets.QLabel('Longitude:')
        self.__lat_label = QtWidgets.QLabel('Latitude:')
        self.__lon_text = QtWidgets.QDoubleSpinBox()
        self.__lon_text.setMinimum(-9999)
        self.__lon_text.setMaximum(360)
        self.__lon_text.setSingleStep(0.00001)
        self.__lon_text.setDecimals(5)
        self.__lon_text.setValue(lon)
        self.__lon_text.oldvalue = self.__lon_text.value()
        self.__lon_text.editingFinished.connect(self.__hostinfo_opt_changed_text)

        self.__lat_text = QtWidgets.QDoubleSpinBox()
        self.__lat_text.setMinimum(-9999)
        self.__lat_text.setMaximum(90)
        self.__lat_text.setSingleStep(0.00001)
        self.__lat_text.setDecimals(5)
        self.__lat_text.setValue(lat)
        self.__lat_text.oldvalue = self.__lat_text.value()
        self.__lat_text.editingFinished.connect(self.__hostinfo_opt_changed_text)

        # Change the hostname
        self.__hostinfo_opt_btn = QtWidgets.QPushButton('Edit optional information')
        self.__hostinfo_opt_btn.clicked.connect(self.__hostinfo_opt_changed_click)

        self.__statuswidget_pathbtn = QtWidgets.QPushButton('Edit device path')
        self.__statuswidget_pathbtn.clicked.connect(self.show_devicepathwidget)

        layout.addRow(self.__hostname_label, self.__hostname_line)
        layout.addRow(self.__uuid_label, self.__uuid_line)
        layout.addRow(self.__ip_label, self.__ip_line)
        layout.addRow(self.__desc_label, self.__desc_text)
        layout.addRow(self.__loc_label, self.__loc_text)
        layout.addRow(self.__lon_label, self.__lon_text)
        layout.addRow(self.__lat_label, self.__lat_text)
        layout.addRow(self.__hostinfo_opt_btn)
        layout.addRow(self.__statuswidget_pathbtn)

        logo = QtGui.QPixmap(_logo_file)
        logolabel = QtWidgets.QLabel()
        logolabel.setPixmap(logo)
        # layout.addRow(logolabel)

    def __hostinfo_opt_changed_text(self):
        """
        Called when the textedit was done, updates the hostinformation,
        Returns:

        """
        funcname = __name__ + '.__hostinfo_opt_changed_text()'
        print(funcname)
        FLAG_CHANGE = False
        # Location text
        if self.__loc_text.textold == self.__loc_text.text():
            print('Not really a change of the text')
        else:
            self.__loc_text.textold = self.__loc_text.text()
            self.redvypr.metadata['location'].data = self.__loc_text.text()
            FLAG_CHANGE = True

        # Location text
        if self.__desc_text.textold == self.__desc_text.text():
            print('Not really a change of the description text')
        else:
            self.__desc_text.textold = self.__desc_text.text()
            self.redvypr.metadata['description'].data = self.__desc_text.text()
            FLAG_CHANGE = True

        # Longitude
        if self.__lon_text.oldvalue == self.__lon_text.value():
            print('Not really a change of the longitude')
        else:
            self.__lon_text.oldvalue = self.__lon_text.value()
            self.redvypr.metadata['lon'].data = self.__lon_text.value()
            FLAG_CHANGE = True

        # Latitude
        if self.__lat_text.oldvalue == self.__lat_text.value():
            print('Not really a change of the latitude')
        else:
            self.__lat_text.oldvalue = self.__lat_text.value()
            self.redvypr.metadata['lat'].data = self.__lat_text.value()
            FLAG_CHANGE = True

        if FLAG_CHANGE:
            print('Things have changed, lets send a signal')
            try:
                self.__hostinfo_opt_edit.reload_config()
            except:
                pass
            self.redvypr.hostconfig_changed_signal.emit()

    def __hostinfo_opt_changed_click(self):
        """
        Opens a widget that allow to change the optional hostinformation
        Returns:

        """
        # Optional hostinformation
        self.__hostinfo_opt_edit = gui.configWidget(self.redvypr.metadata, loadsavebutton=False,
                                                    redvypr_instance=self.redvypr)

        self.__hostinfo_opt_edit.show()

    def show_loglevelwidget(self):
        """Show the loglevelwidget

        """
        self.__loglevelwidget = redvypr.logging_utils.loglevelWidget(redvypr=self.redvypr)
        self.__loglevelwidget.show()

    def show_devicepathwidget(self):
        """A widget to show the pathes to search for additional devices

        """
        self.__devicepathwidget.show()

    def create_devicepathwidget(self):
        """A widget to show the pathes to search for additional devices

        """
        self.__devicepathwidget = QtWidgets.QWidget()
        self.__devicepathlab = QtWidgets.QLabel('Devicepathes')  # Button to add a path
        self.__deviceaddpathbtn = QtWidgets.QPushButton('Add')  # Button to add a path
        self.__deviceaddpathbtn.clicked.connect(self.adddevicepath)
        self.__devicerempathbtn = QtWidgets.QPushButton('Remove')  # Button to remove a path
        self.__devicerempathbtn.clicked.connect(self.remdevicepath)
        layout = QtWidgets.QFormLayout(self.__devicepathwidget)
        self.__devicepathlist = QtWidgets.QListWidget()
        layout.addRow(self.__devicepathlab)
        layout.addRow(self.__devicepathlist)
        layout.addRow(self.__deviceaddpathbtn, self.__devicerempathbtn)
        self.__populate_devicepathlistWidget()

    def __populate_devicepathlistWidget(self):
        self.__devicepathlist.clear()
        for d in self.redvypr.device_paths:
            itm = QtWidgets.QListWidgetItem(d)
            self.__devicepathlist.addItem(itm)

    def __property_widget(self, device=None):
        """

        Returns:

        """
        w = QtWidgets.QWidget()
        if (device == None):
            props = self.properties
        else:
            props = device.properties

    def adddevicepath(self):
        """Adds a path to the devicepathlist
        """
        folder = QtWidgets.QFileDialog.getExistingDirectory(self, 'Devicepath', '')
        if folder:
            self.redvypr.adddevicepath(folder)

    def remdevicepath(self):
        """Removes the selected device pathes
        """
        ind = self.__devicepathlist.currentRow()
        rempath = self.__devicepathlist.item(ind).text()
        # Remove from the main widget and redraw the whole list (is done by the signal emitted by redvypr)
        self.redvypr.remdevicepath(rempath)

    def closeDevice(self, device):
        for sendict in self.redvypr.devices:
            if device == sendict['device']:
                currentWidget = sendict['widget']
                currentIndex = self.devicetabs.indexOf(currentWidget)
                self.redvypr.rem_device(device)
                # Close the widgets (init/display)
                currentWidget.close()
                self.devicetabs.removeTab(currentIndex)
                break

    def closeTab(self, currentIndex):
        """ Closing a device tab and removing the device
        """
        funcname = __name__ + '.closeTab()'
        logger.debug('Closing the tab now')
        current_widget = self.devicetabs.widget(currentIndex)
        # Search for the corresponding device
        for sendict in self.redvypr.devices:
            #print("Hello",sendict)
            try:
                device = sendict['device']
                device_widget = sendict['widget'] # The widget that is shown in the tab
            except:
                continue
            if device_widget == current_widget:
                self.redvypr.rem_device(device)
                # Close the widgets (init/display)
                current_widget.close()
                self.devicetabs.removeTab(currentIndex)
                break

    def close_application(self):
        funcname = __name__ + '.close_application():'
        print(funcname + ' Closing ...')
        logger.debug(funcname)
        try:
            self.add_device_widget.close()
        except:
            pass

        if hasattr(self,"redvypr"):
            for sendict in self.redvypr.devices:
                logger.debug(funcname + ' Stopping {:s}'.format(sendict['device'].name))
                sendict['device'].thread_stop()

            time.sleep(1)
            for sendict in self.redvypr.devices:
                try:
                    sendict['device'].thread.kill()
                except:
                    pass

            logger.info('All stopped, sys.exit()')
        if self.start_after_close:
            command, environment = project.start_command(self.start_after_close, self.redvypr.hostinfo['host'])
            logger.info(f'Starting {command}')
            subprocess.Popen(command, env=environment)
        # sys.exit()
        os._exit(1)

    def closeEvent(self, event):
        self.close_application()


#
#
# The main widget
#
#
class redvyprMainWidget(QtWidgets.QMainWindow):
    def __init__(self, width=None,height=None,config=None,hostname=None,loglevel=None,redvypr_device_scan=None, theme=None,
                 config_folder=None):
        super(redvyprMainWidget, self).__init__()
        # self.setGeometry(0, 0, width, height)

        # self.setWindowTitle("redvypr")
        self.setWindowTitle(hostname)
        # Add the icon
        # self.setWindowIcon(QtGui.QIcon(_icon_file))

        self.redvypr_widget = redvyprWidget(config=config,
                                            hostname=hostname,
                                            redvypr_device_scan=redvypr_device_scan,
                                            loglevel=loglevel)
        self.setCentralWidget(self.redvypr_widget)
        if config_folder:      # where the dialogs for configurations begin
            self.redvypr_widget.config_folder = config_folder
        self.redvypr_widget.project_opened()
        self.redvypr_widget.redvypr.theme_override = theme
        self.redvypr_widget.redvypr.apply_theme()
        quitAction = QtGui.QAction("&Quit", self)
        quitAction.setShortcut("Ctrl+Q")
        quitAction.setStatusTip('Close the program')
        quitAction.triggered.connect(self.close_application)

        loadcfgAction = QtGui.QAction("&Load", self)
        loadcfgAction.setShortcut("Ctrl+O")
        loadcfgAction.setStatusTip('Load a configuration file')
        loadcfgAction.triggered.connect(self.load_config)

        savecfgAction = QtGui.QAction("&Save", self)
        savecfgAction.setShortcut("Ctrl+S")
        savecfgAction.setStatusTip('Saves a configuration file')
        savecfgAction.triggered.connect(self.save_config)

        pathAction = QtGui.QAction("&Devicepath", self)
        pathAction.setShortcut("Ctrl+L")
        pathAction.setStatusTip('Edit the device path')
        pathAction.triggered.connect(self.redvypr_widget.show_devicepathwidget)

        deviceAction = QtGui.QAction("&Add device", self)
        deviceAction.setShortcut("Ctrl+A")
        deviceAction.setStatusTip('Add a device')
        deviceAction.triggered.connect(self.open_add_device_widget)

        devcurAction = QtGui.QAction("&Go to home tab", self)
        devcurAction.setShortcut("Ctrl+H")
        devcurAction.setStatusTip('Go to the home tab')
        devcurAction.triggered.connect(self.goto_home_tab)

        loglevelAction = QtGui.QAction("&Loglevel", self)
        loglevelAction.setStatusTip('Change the logging level')
        loglevelAction.triggered.connect(self.redvypr_widget.show_loglevelwidget)

        self.statusBar()

        mainMenu = self.menuBar()
        fileMenu = mainMenu.addMenu('&File')
        fileMenu.addAction(loadcfgAction)
        fileMenu.addAction(savecfgAction)
        fileMenu.addAction(quitAction)

        projectMenu = self.project_menu = mainMenu.addMenu('&Project')
        for text, tip, function in (
                ('&New ...', 'A folder with the configuration, libraries and data of e.g. a measuring campaign', self.redvypr_widget.new_project),
                ('&Open ...', 'Open another project', self.redvypr_widget.open_project_dialog),
                ('&Files ...', 'The tab "Project": what is not saved yet, all files redvypr uses', self.redvypr_widget.open_files),
                ('&Save', 'Save the configuration of the project', self.redvypr_widget.save_project),
                ('Save &all', 'Save the configuration and the libraries', self.redvypr_widget.save_all),
                ('Open f&older', 'Show the folder of the project', self.open_project_folder)):
            action = projectMenu.addAction(text)
            action.setStatusTip(tip)
            action.triggered.connect(lambda _checked=False, f=function: f())
        projectMenu.aboutToShow.connect(self.update_project_actions)

        deviceMenu = mainMenu.addMenu('&Devices')
        deviceMenu.addAction(devcurAction)
        deviceMenu.addAction(deviceAction)

        settingsMenu = mainMenu.addMenu('&Settings')
        settingsMenu.addAction(pathAction)
        settingsMenu.addAction(loglevelAction)
        themeMenu = settingsMenu.addMenu('&Theme')
        themeMenu.setToolTipsVisible(True)
        self.theme_actions = QtGui.QActionGroup(self)
        for theme_name in THEMES:
            action = QtGui.QAction(theme_name.capitalize(), self, checkable=True)
            action.setData(theme_name)
            action.setToolTip('Color theme, kept when the configuration is saved')
            self.theme_actions.addAction(action)
            themeMenu.addAction(action)
        self.theme_actions.triggered.connect(lambda a: self.redvypr_widget.redvypr.set_theme(a.data()))
        themeMenu.aboutToShow.connect(self.update_theme_actions)
        self.update_theme_actions()

        # Help and About menu
        toolMenu = mainMenu.addMenu('&Tools')
        datastreamAction = QtGui.QAction("&Show Datastreams ", self)
        datastreamAction.setStatusTip('Opens a window displaying all datastreams of all devices')
        datastreamAction.triggered.connect(self.show_datastreams)
        deviceinfoAction = QtGui.QAction("&Show deviceinfos", self)
        deviceinfoAction.setStatusTip('Opens a window that displays deviceinfos (metadata)')
        deviceinfoAction.triggered.connect(self.show_deviceinfos)
        metadataAction = QtGui.QAction("&Metadata ...", self)
        metadataAction.setStatusTip('All metadata: generic, items, item types, calibrations')
        metadataAction.triggered.connect(lambda: self.redvypr_widget.open_metadata_window())
        itemsAction = QtGui.QAction("&Query metadata ...", self)
        itemsAction.setStatusTip('The metadata of an address at a time or as a timeline')
        itemsAction.triggered.connect(self.show_metadata)
        consoleAction = QtGui.QAction("&Open console", self)
        consoleAction.triggered.connect(self.open_console)
        consoleAction.setShortcut("Ctrl+N")
        #IPAction = QtGui.QAction("&Network interfaces", self)
        #IPAction.triggered.connect(self.open_ipwidget)
        #toolMenu.addAction(toolAction)
        #toolMenu.addAction(IPAction)
        toolMenu.addAction(datastreamAction)
        toolMenu.addAction(deviceinfoAction)
        toolMenu.addAction(metadataAction)
        toolMenu.addAction(itemsAction)
        toolMenu.addAction(consoleAction)

        # Help and About menu
        helpAction = QtGui.QAction("&About", self)
        helpAction.setStatusTip('Information about the software version')
        helpAction.triggered.connect(self.about)

        helpMenu = mainMenu.addMenu('&Help')
        helpMenu.addAction(helpAction)

        self.resize(width, height)
        self.show()
        # After the window got its frame: Windows places new windows cascaded, the bottom may end up
        # under the taskbar
        QtCore.QTimer.singleShot(0, self.fit_on_screen)

    def fit_on_screen(self):
        """Shrink the window to the available area of its screen (without taskbar) if needed and center it."""
        screen = self.screen() or QtWidgets.QApplication.primaryScreen()
        if screen is None or self.isMaximized() or self.isFullScreen():
            return
        avail = screen.availableGeometry()
        frame = self.frameGeometry()
        extra_w = frame.width() - self.width()       # window frame and title bar
        extra_h = frame.height() - self.height()
        w = min(self.width(), avail.width() - extra_w)
        h = min(self.height(), avail.height() - extra_h)
        if (w, h) != (self.width(), self.height()):
            self.resize(w, h)
        x = avail.x() + (avail.width() - w - extra_w) // 2
        y = avail.y() + (avail.height() - h - extra_h) // 2
        self.move(max(avail.x(), x), max(avail.y(), y))

    def show_datastreams(self):
        self.datastream_widget = RedvyprAddressTable(redvypr_obj=self.redvypr_widget.redvypr)
        self.datastream_widget.show()

    def show_metadata(self):
        deviceinfo_all = self.redvypr_widget.redvypr.get_deviceinfo()
        metadata = deviceinfo_all['metadata']
        #print("Metadata",metadata)
        self.metadata_widget = MetadataWidget(redvypr=self.redvypr_widget.redvypr)
        self.metadata_widget.show()
    def show_deviceinfos(self):
        deviceinfo_all = self.redvypr_widget.redvypr.get_deviceinfo()
        metadata = deviceinfo_all['metadata']
        self.metadata_widget = Dictqtreewidget(data=deviceinfo_all, dataname='deviceinfos')
        self.metadata_widget.show()

    def open_console(self):
        self.redvypr_widget.open_console()

    def open_ipwidget(self):
        self.redvypr_widget.open_ipwidget()

    def goto_home_tab(self):
        self.redvypr_widget.devicetabs.setCurrentWidget(self.redvypr_widget.__homeWidget)

    def about(self):
        """
        Opens an "about" widget showing basic information.
        """
        self._about_widget = QtWidgets.QWidget()
        layout = QtWidgets.QVBoxLayout(self._about_widget)
        label1 = QtWidgets.QTextEdit()
        label1.setReadOnly(True)
        label1.setText(self.redvypr_widget.redvypr.__platform__)
        font = label1.document().defaultFont()
        fontMetrics = QtGui.QFontMetrics(font)
        textSize = fontMetrics.size(0, label1.toPlainText())
        w = textSize.width() + 10
        h = textSize.height() + 20
        label1.setMinimumSize(w, h)
        label1.setMaximumSize(w, h)
        label1.resize(w, h)
        label1.setReadOnly(True)

        layout.addWidget(label1)
        icon = QtGui.QPixmap(_logo_file)
        iconlabel = QtWidgets.QLabel()
        iconlabel.setPixmap(icon)
        layout.addWidget(iconlabel)
        self._about_widget.show()

    def show_deviceselect(self):
        #self.__deviceselect__ = redvypr.widgets.redvyprAddressWidget.datastreamWidget(
        #    redvypr=self.redvypr_widget.redvypr)

        self.__deviceselect__ = redvypr.widgets.redvyprAddressWidget.datastreamQTreeWidget(
            redvypr=self.redvypr_widget.redvypr)
        self.__deviceselect__.show()

    def open_add_device_widget(self):
        self.redvypr_widget.open_add_device_widget()

    def update_project_actions(self):
        for action in self.project_menu.actions()[3:]:
            action.setEnabled(self.redvypr_widget.redvypr.project is not None)

    def open_project_folder(self):
        QtGui.QDesktopServices.openUrl(QtCore.QUrl.fromLocalFile(self.redvypr_widget.redvypr.project.folder))

    def update_theme_actions(self):
        for action in self.theme_actions.actions():
            action.setChecked(action.data() == self.redvypr_widget.redvypr.theme)

    def load_config(self):
        self.redvypr_widget.load_config()

    def save_config(self):
        self.redvypr_widget.save_config()

    def confirm_unsaved_libraries(self) -> bool:
        """Asks what to do with unsaved changes of the libraries; False: do not close."""
        from redvypr.widgets.load_progress import LoadProgress
        instance = self.redvypr_widget.redvypr
        unsaved = instance.library_unsaved()
        if not unsaved:
            return True
        box = QtWidgets.QMessageBox
        answer = box.question(self, 'Unsaved libraries',
                              f'{len(unsaved)} change(s) of items, item types or calibrations are not saved '
                              'into a library. Save them now?',
                              box.StandardButton.Save | box.StandardButton.Discard | box.StandardButton.Cancel,
                              box.StandardButton.Save)
        if answer == box.StandardButton.Discard:
            return True
        if answer != box.StandardButton.Save:
            return False
        try:
            with LoadProgress(self, 'Saving libraries', cancel=False) as progress:
                instance.save_metadata_libraries(progress=progress)
        except Exception as e:
            box.warning(self, 'Unsaved libraries', f'Not saved, redvypr stays open: {e}')
            return False
        return True

    def confirm_unsaved_metadata(self) -> bool:
        """
        Asks what to do with settings and metadata which are in no configuration and no library; False: do not close.
        """
        instance = self.redvypr_widget.redvypr
        settings, unsaved = instance.settings_unsaved(), instance.metadata_unsaved()
        if not settings and not unsaved:
            return True
        box = QtWidgets.QMessageBox
        changes = [f'Settings:\n{list_addresses(settings)}'] if settings else []
        if unsaved:
            changes.append(f'Metadata of {len(unsaved)} address(es):\n{list_addresses(unsaved)}')
        answer = box.question(self, 'Unsaved configuration', 'Changed since the configuration was loaded or saved:\n\n'
                              + '\n\n'.join(changes) + '\n\nSave the configuration now?',
                              box.StandardButton.Save | box.StandardButton.Discard | box.StandardButton.Cancel,
                              box.StandardButton.Save)
        if answer == box.StandardButton.Save:
            return bool(self.redvypr_widget.save_project())
        return answer == box.StandardButton.Discard

    def close_application(self):
        if not self.confirm_unsaved_libraries() or not self.confirm_unsaved_metadata():
            return False
        self.redvypr_widget.close_application()

        sys.exit()

    def closeEvent(self, event):
        if self.close_application() is False:
            event.ignore()



