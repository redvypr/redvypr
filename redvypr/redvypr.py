import ast
import copy
import os
import time
import datetime
import logging
import queue
import sys
import yaml
from pathlib import Path
from PyQt6 import QtWidgets, QtCore, QtGui
import inspect
import threading
import multiprocessing
import socket
import argparse
import importlib.util
import glob
import pathlib
import signal
import uuid
import random
import re
import pydantic
# Pydantic color
from pydantic_extra_types import Color as pydColor
import typing
from pyqtconsole.console import PythonConsole
from pyqtconsole.highlighter import format
import platform
import redvypr
from redvypr.gui_config import GuiConfig
# Import redvypr specific stuff
import redvypr.redvypr_datadict as data_packets
import redvypr.metadata
import redvypr.redvypr_address as redvypr_address
from redvypr.redvypr_address import RedvyprAddress
import redvypr.packet_statistic as redvypr_packet_statistic
import redvypr.metadata as redvypr_metadata
import redvypr.items as redvypr_items
import redvypr.metadata_sources as redvypr_metadata_sources
import redvypr.project as redvypr_project
from redvypr.devices.renamed_devices import resolve_device_name
from redvypr.datasource import DataSourceConfig, DatasourceRegistry
from redvypr.version import version
import redvypr.files as files
from redvypr.device import RedvyprDeviceConfig, RedvyprDeviceBaseConfig, RedvyprDevice, RedvyprDeviceScan, RedvyprDeviceParameter, queuesize
import redvypr.devices as redvyprdevices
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

# Collect all logger
logger_all = [data_packets.logger, redvypr_address.logger, redvypr_packet_statistic.logger]

# Platform informationstr
__platform__ = "redvypr (REaltime Data Vi(Y)ewer and PRocessor (in Python))\n"
__platform__ += "\n\n"
__platform__ += "Version: {:s}\n".format(str(version))
__platform__ += "Python: {:s}\n".format(sys.version)
__platform__ += "Platform system: {:s}\n".format(platform.system())
__platform__ += "Platform release: {:s}\n".format(platform.release())
__platform__ += "Platform version: {:s}\n".format(platform.version())

_logo_file = files.logo_file
_icon_file = files.icon_file

logging.basicConfig(stream=sys.stderr)
logger = logging.getLogger('redvypr')
logger.setLevel(logging.INFO)



# Adding helper function for yaml dumps of complex objects
def yaml_path_representer(dumper, data):
    return dumper.represent_scalar('tag:yaml.org,2002:str', str(data))

# Registriere den Representer für alle Path-Objekte
yaml.add_multi_representer(Path, yaml_path_representer)
# Falls du SafeDumper nutzt:
yaml.SafeDumper.add_multi_representer(Path, yaml_path_representer)

# Register string representation for color
yaml.add_multi_representer(pydColor, yaml_path_representer)
yaml.SafeDumper.add_multi_representer(pydColor, yaml_path_representer)

# Pydantic

class RedvyprConfig(pydantic.BaseModel):
    model_config = pydantic.ConfigDict(extra="allow")
    hostname: typing.Optional[str] = pydantic.Field(default=None)
    gui: typing.Optional[GuiConfig] = pydantic.Field(default=None)
    project: typing.Optional[redvypr_project.ProjectConfig] = pydantic.Field(
        default=None, description='The folder of the configuration is a project (redvypr.project)')
    metadata: typing.Optional[dict] = pydantic.Field(default=None)
    datapath: str=pydantic.Field(default="redvypr_data")
    devices: typing.List[typing.Annotated[typing.Union[RedvyprDeviceConfig], pydantic.Field(discriminator='config_type')]] = pydantic.Field(default=[])
    devicepaths: list = pydantic.Field(default=[])
    loglevel: typing.Literal['INFO','DEBUG','WARNING'] = pydantic.Field(default='INFO')
    gui_home_icon: str = 'redvypr'
    datasources: typing.List[DataSourceConfig] = pydantic.Field(default=[], description='Databases to read '
                                                                'data from (e.g. by the XY plot), used by their name')
    # the former name item_libraries is still read
    metadata_libraries: typing.List[str] = pydantic.Field(
        default=[], validation_alias=pydantic.AliasChoices('metadata_libraries', 'item_libraries'),
        description='Metadata libraries (YAML files, SQLite files or directories with items, item types and '
                    'calibrations), loaded into the metadata when the configuration is applied')
    item_attachments_path: typing.Optional[str] = pydantic.Field(
        default=None, description='Folder of the attachments of items (photos, reports); default: the folder '
                                  '"attachments" next to the first item library')
    item_type_paths: typing.List[str] = pydantic.Field(
        default=[], description='Directories (or files) searched for definitions of item types not known '
                                '(redvypr.item_types), besides the directories of the item libraries')



# https://stackoverflow.com/questions/166506/finding-local-ip-addresses-using-pythons-stdlib
def get_ip():
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        # doesn't even have to be reachable
        s.connect(('10.255.255.255', 1))
        IP = s.getsockname()[0]
    except Exception:
        IP = '127.0.0.1'
    finally:
        s.close()
    return IP


# The hostinfo, to distinguish between different redvypr instances
# redvyprid = str(uuid.uuid1()) # Old

hostinfo_blank = {'host':None, 'tstart': 0,'addr':None, 'uuid':None}

def create_hostinfo(hostname='redvypr'):
    funcname = __name__ + '.create_hostinfo()'
    logger.debug(funcname)
    randstr = '{:03d}'.format(random.randrange(2 ** 8))
    redvyprid = str(uuid.getnode()) + '-' + datetime.datetime.now().strftime('%Y%m%d%H%M%S.%f') + '-' + randstr
    #redvyprid = str(uuid.getnode()) + '-' + randstr
    hostinfo = {'host': hostname, 'tstart': time.time(), 'addr': get_ip(), 'uuid': redvyprid}
    return hostinfo

def send_packets_to_devices(devicedict, devices, data_packets_fan_out, logger_dist, hostinfo):
    funcname = __name__ + '.send_packets_to_devices()'
    device = devicedict['device']
    # The same for all devices: address of the packets and how often they have been here already
    packets = []
    for data_packet in data_packets_fan_out:
        try:
            numtag_packet = data_packet['_redvypr']['tag'][hostinfo['uuid']]
        except:
            numtag_packet = 0
        packets.append((data_packet, str(redvypr_address.RedvyprAddress.of_packet(data_packet)), numtag_packet))

    for devicedict_sub in devices:
        devicesub = devicedict_sub['device']
        if (devicesub == device):  # Not to itself
            continue

        for data_packet, devicename_stat, numtag_packet in packets:
            for addr in devicesub.subscribed_addresses:  # Loop over all subscribed redvypr_addresses
                # This is the main functionality for distribution, comparing a datapacket with a
                # print('Testing packet',redvypr_address.RedvyprAddress(data_packet),numtag_packet,(data_packet in addr))
                if addr.matches_packetfilter(data_packet) and (
                        numtag_packet < 2):  # Check if data packet fits with addr and if its not recirculated again
                    try:
                        # print(funcname + 'data to be sent',data)
                        devicesub.datainqueue.put_nowait(
                            data_packet)  # These are the datainqueues of the subscribing devices
                        devicedict_sub['statistics']['packets_received'] += 1
                        # print(devicedict_sub['statistics']['packets_received'])
                        try:
                            devicedict_sub['statistics']['packets'][devicename_stat]
                        except:
                            devicedict_sub['statistics']['packets'][devicename_stat] = {
                                'received': 0, 'published': 0}
                        devicedict_sub['statistics']['packets'][devicename_stat][
                            'received'] += 1
                        # print('Sent data to',devicename_stat,devicedict_sub['packets_received'])
                        break
                    except:
                        devicedict_sub['statistics']['packets_dropped'] += 1
                        #thread_status = devicesub.get_thread_status()
                        #if thread_status['thread_running']:
                        #    devicedict['statistics']['packets_dropped'] += 1
                        #logger_dist.warning(funcname + ':dataout of :' + devicedict_sub[
                        #    'device'].name, exc_info=True)

def distribute_data(devices, hostinfo, deviceinfo_all, infoqueue, redvyprqueue, redvyprreplyqueue, dt=0.01,
                    library_touched=None):
    """ The heart of redvypr, this functions distributes the queue data onto the subqueues.
    """
    funcname = __name__ + '.distribute_data()'
    if library_touched is None:
        library_touched = set()      # addresses with changed metadata, see Redvypr.library_unsaved()
    logger_dist = logging.getLogger('redvypr.base.distribute_data')
    logger_dist.setLevel(logging.DEBUG)
    dt_info = 5.0  # The time interval information will be sent
    dt_avg = 0  # Averaging of the distribution time needed
    navg = 0
    packets_processed = 0 # For statistics, count packets
    packet_counter = 0 # Global counter of packets received by the redvypr instance
    tinfo = time.time()
    tstop = time.time()
    thread_start = time.time()
    dt_sleep = dt

    # Create a bogus main redvypr device
    devicedict_main = {}
    devicedict_main['statistics'] = redvypr.packet_statistic.device_redvypr_statdict
    devicedict_main['device'] = None
    while True:
        try:
            time.sleep(dt_sleep)
            tstart = time.time()
            FLAG_device_status_changed = False
            devices_changed = []
            devices_removed = []
            # Read data from the main thread
            try:
                tread = time.time()
                redvyprdata = redvyprqueue.get(block=False) # Data from the main thread
            except queue.Empty:
                redvyprdata = None
                #logger_dist.info("Error processing data",exc_info=True)
            except:
                logger_dist.info("Error processing data",exc_info=True)
                redvyprdata = None


            # Process data from the main thread
            if redvyprdata is not None:
                #print("Got data from redvyprqueue",redvyprdata)
                if "_metadata" in redvyprdata.keys() or "_metadata_remove" in redvyprdata.keys():
                    #print("Adding/remove metadata from redvyrqueue")
                    try:
                        status_statistics = redvypr.metadata.do_metadata(
                            redvyprdata, deviceinfo_all)
                        #print("Deviceinfo all",deviceinfo_all)
                        #print("Status statistics",status_statistics)
                    except:
                        #print("Problem")
                        logger_dist.info(funcname + ':Metadata:', exc_info=True)

                    library_touched.update(status_statistics.get('changed_addresses', ()))
                    # Update metadata
                    if status_statistics['metadata_changed']:
                        # Send a deviceinfo update with the changed metadata
                        compacket = data_packets.commandpacket('info',
                                                               host=hostinfo,
                                                               devicename='distribute_data',
                                                               packetid='metadata')
                        compacket['deviceinfo_all'] = copy.deepcopy(deviceinfo_all)
                        redvypr_packet_statistic.treat_datadict(compacket, '',
                                                                hostinfo, 0, tread,
                                                                'distribute_data')
                        infoqueue.put_nowait(compacket)
                        #print("send to devices new metadata ...")
                        send_packets_to_devices(devicedict_main, devices, data_packets_fan_out=[compacket],
                                        logger_dist=logger_dist, hostinfo=hostinfo)
                    # Send the packet back to notify function that it was processed
                    redvyprreplyqueue.put_nowait(redvyprdata)

                elif "type" in redvyprdata.keys():
                    if(redvyprdata['type'] == 'device_removed'):
                        logger_dist.debug(funcname + 'Device removed {}'.format(redvyprdata))
                        FLAG_device_status_changed = True
                        devices_removed.append(redvyprdata['device'])
                        devinfo_rem = deviceinfo_all['device_redvypr'].pop(redvyprdata['device'])
                        devinfo_send = {'type':'deviceinfo_all', 'deviceinfo_all': copy.deepcopy(deviceinfo_all), 'devices_changed': list(set(devices_changed)),
                        'devices_removed': devices_removed,'change':'devrem','device_changed':redvyprdata['device']}
                        infoqueue.put_nowait(devinfo_send)
                        # Send a deviceinfo update with the changed metadata
                        compacket = data_packets.commandpacket('info', host=hostinfo, devicename='distribute_data', packetid='device_removed',
                                                               publisher='')
                        compacket['deviceinfo_all'] = copy.deepcopy(deviceinfo_all)
                        compacket['devices_removed'] = devices_removed
                        redvypr_packet_statistic.treat_datadict(compacket, 'distribute_data', hostinfo, 0, tread,
                                                                'distribute_data')
                        data_packets_fan_out.append(compacket)

            #
            # Loop over all devices and process data
            #
            for devicedict in devices:
                #print("devicedict", devicedict)
                #print("\n\n")
                #print("devicedict statistics", devicedict['statistics'])
                #print("\n\n")
                device = devicedict['device']
                data_all = []
                tread = time.time()
                # Read all packets in a bunch
                while True:
                    try:
                        data = device.dataqueue.get(block=False)
                        if not (isinstance(data, dict)): # If data is not a dictionary, convert it to one
                            data = {'data':data}

                        devicedict['statistics']['packets_published'] += 1  # The total number of packets published by the device
                        packets_processed += 1 # Counter for the statistics
                        packet_counter += 1 # Global counter of packets received by the redvypr instance
                        data_all.append([data,packet_counter])
                    except queue.Empty:
                        break
                    except:
                        logger_dist.info("Error processing data",exc_info=True)
                        return
                        break
                # Process read packets
                for data_list in data_all:
                    data_packets_fan_out = []
                    data = data_list[0]
                    numpacket = data_list[1]
                    # Add additional information, if not present yet
                    redvypr_packet_statistic.treat_datadict(data, device.name, hostinfo, numpacket, tread,devicedict['devicemodulename'])
                    # Get the devicename
                    raddr = redvypr_address.RedvyprAddress.of_packet(data)
                    numtag = data['_redvypr']['tag'][hostinfo['uuid']]
                    #print("Processing",data)
                    if numtag < 2:  # Check if data packet fits with addr and its not recirculated again
                        #
                        # Check for a command packet
                        #
                        [command, comdata] = data_packets.check_for_command(data,
                                                                            add_data=True)

                        status_statistics = {'metadata_changed': False}
                        # Do statistics if it's not a command
                        if command is None:
                            #print("Standard data packet")
                            try:
                                redvypr_packet_statistic.do_data_statistics(
                                    data, devicedict['statistics'], address_data=raddr)
                                # print('Statistic status',status_statistics)
                            except:
                                logger_dist.debug(funcname + ':Statistics:', exc_info=True)
                            try:
                                status_statistics = redvypr.metadata.do_metadata(
                                    data, deviceinfo_all)

                                #print(f"data:{data}")
                                #print(funcname + f' Metadata done: {status_statistics}')
                            except:
                                logger_dist.debug(funcname + ':Metadata:', exc_info=True)
                        elif (command == 'info'):  # info command, typically a deviceinfo_all packet
                            # Metadata of another redvypr instance: {address: [entries]}
                            try:
                                metadata_remote = data['deviceinfo_all']['metadata']
                                for addr_metadata, metadata_tmp in metadata_remote.items():
                                    # Change the publisher to the local device and the uuid if its not existing
                                    raddr_metadata = redvypr_address.RedvyprAddress(addr_metadata,publisher=raddr.publisher)
                                    if raddr_metadata.uuid is None:
                                        raddr_metadata.add_filter(key="uuid",op="eq",value=raddr.uuid)
                                    rstr_tmp = raddr_metadata.to_address_string()
                                    # Only a real change is announced; otherwise two connected
                                    # instances would send their metadata back and forth forever
                                    if deviceinfo_all['metadata'].get(rstr_tmp) != metadata_tmp:
                                        deviceinfo_all['metadata'][rstr_tmp] = copy.deepcopy(metadata_tmp)
                                        status_statistics['metadata_changed'] = True
                                        library_touched.add(rstr_tmp)
                            except Exception:
                                logger_dist.info(funcname + ':Remote metadata:', exc_info=True)
                        elif (command == 'reply'):  # status update
                            device.distribute_data_replyqueue.put_nowait(data)
                        elif command == 'subscribe' or command == 'unsubscribe':  # subscribe/unsubscribe command
                            addresses = comdata['command_data']['data']
                            if not(isinstance(addresses,list)):
                                addresses = [addresses]
                            for addr in addresses:
                                if command == 'subscribe':
                                    device.subscribe_address(address=addr)
                                else:
                                    device.unsubscribe_address(address=addr)
                        elif (command == 'unsubscribe_all'):  # unsubscribe all command
                            device.chooses_subscriptions = True     # see Redvypr.settings_unsaved()
                            device.unsubscribe_all()
                        elif (command == 'device'):  # A command for the device
                            command = 'device.' + comdata
                            print('Got a command',command)
                        elif (command == 'device_status'):  # status update
                            try:
                                devaddr = comdata['data']['deviceaddr']
                                devstatus = comdata['data']['devicestatus']
                            except:
                                devaddr = None
                                devstatus = None

                            devices_changed.append(device.name) # LEGACY ...
                            if(devaddr is not None):
                                try: # Update the device
                                    devicedict['statistics']['device_redvypr'][devaddr]['_redvypr'].update(devstatus)
                                except:
                                    logger_dist.warning('Could not update status ',exc_info=True)

                            # Send an information about the change, that will trigger a pyqt signal in the main thread
                            devinfo_send = {'type': 'deviceinfo_all', 'deviceinfo_all': copy.deepcopy(deviceinfo_all),
                                            'devices_changed': list(set(devices_changed)), 'device_changed':device.name,
                                            'devices_removed': devices_removed, 'change': 'device_status command','comdata':comdata}
                            infoqueue.put_nowait(devinfo_send)

                    #
                    # Collect the individual dictionaries into one global deviceinfo
                    #
                    try:
                        deviceinfo_all['device_redvypr'][device.name].update(devicedict['statistics']['device_redvypr'])
                    except:
                        deviceinfo_all['device_redvypr'][device.name] = devicedict['statistics']['device_redvypr']

                    library_touched.update(status_statistics.get('changed_addresses', ()))
                    # Update metadata
                    if status_statistics['metadata_changed']:
                        # Send a deviceinfo update with the changed metadata
                        compacket = data_packets.commandpacket('info',host=hostinfo, devicename='distribute_data', packetid='metadata')
                        compacket['deviceinfo_all'] = copy.deepcopy(deviceinfo_all)
                        redvypr_packet_statistic.treat_datadict(compacket, '', hostinfo, 0, tread,
                                                                'distribute_data')
                        infoqueue.put_nowait(compacket)
                        data_packets_fan_out.append(compacket)


                    #print('Data ready to send',data)
                    #
                    # And finally: Distribute the data
                    #
                    data_packets_fan_out.append(data)
                    # And now send it to all devices
                    send_packets_to_devices(devicedict, devices, data_packets_fan_out, logger_dist, hostinfo=hostinfo)
                    # Send it into the local dataqueue
                    try:
                        device.dataqueue_local.put_nowait(data)
                    except Exception as e:
                        pass
                    # Fan out the datapacket into the guiqueues of the device
                    for (guiqueue, widget) in devicedict['guiqueues']:  # Put data into the guiqueue, this queue does always exist
                        try:
                            guiqueue.put_nowait(data)
                        except Exception as e:
                            pass
                            # logger.debug(funcname + ':guiqueue of :' + devicedict['device'].name + ' full')

            # Calculate the sleeping time
            tstop = time.time()
            dt_dist = tstop - tstart  # The time for all the looping
            dt_avg += dt_dist
            navg += 1
            # Time to sleep, remove processing time
            dt_sleep = max([dt/4, dt - dt_dist])
            #print("dt_sleep",dt_sleep)
            if ((tstop - tinfo) > dt_info):
                tinfo = tstop
                info_dict = {'type':'dt_avg','dt_avg': dt_avg / navg,'packets_processed': packets_processed,'packets_counter':packet_counter,'thread_start':thread_start}
                #print("sending info",info_dict)
                packets_processed = 0
                # print(info_dict)
                try:
                    infoqueue.put_nowait(info_dict)
                except:
                    pass
        except:
            logger_dist.warning(funcname + 'Could not distribute packets:', exc_info=True)


class Redvypr(QtCore.QObject):
    """This is the redvypr heart. Here devices are added/threads
    are started and data is interchanged.

    """
    address: RedvyprAddress
    address_str: str
    device_path_changed = QtCore.pyqtSignal()  # Signal notifying if the device path was changed
    device_added = QtCore.pyqtSignal(list)  # Signal notifying that a device was added
    device_removed = QtCore.pyqtSignal()  # Signal notifying that a device was removed
    devices_connected = QtCore.pyqtSignal(str, str)  # Signal notifying if two devices were connected
    devices_disconnected = QtCore.pyqtSignal(str, str)  # Signal notifying if two devices were connected
    status_update_signal = QtCore.pyqtSignal()  # Signal notifying if the status of redvypr has been changed
    saved_signal = QtCore.pyqtSignal()  # a configuration or a library was saved
    metadata_changed_signal = QtCore.pyqtSignal()  # Signal notifying if the status of redvypr has been changed
    device_status_changed_signal = QtCore.pyqtSignal()  # Signal notifying if datastreams have been added
    hostconfig_changed_signal = QtCore.pyqtSignal()  # Signal notifying if the configuration of the host changed (hostname, hostinfo_opt)
    datasources_changed_signal = QtCore.pyqtSignal()  # Signal notifying that a data source was added, changed or removed

    def __init__(self,config=None,hostname=None,nogui=False,loglevel=None,redvypr_device_scan=None,
                 library_progress=None, autostart=True):
        """

        Parameters
        ----------
        config:
            Configuration
        hostname: str
            The hostname of the redvypr instance
        nogui: bool
            No gui if True
        loglevel: logging.loglevel
            The loglevel
        redvypr_device_scan: RedvyprDeviceScan
            External RedvyprDeviceScan object to allow fine grained devices
        autostart: bool
            False: devices with autostart are not started, e.g. to work with a configuration only
        """
        super(Redvypr, self).__init__()
        self.autostart = autostart
        if loglevel is not None:
            logger.setLevel(loglevel)
            logger.debug('Setting loglevel to global: "{}"'.format(loglevel))
        self.__platform__ = __platform__
        funcname = __name__ + '.__init__()'
        logger.debug(funcname)

        if config is None:
            logger.debug(funcname + 'Creating config')
            config = RedvyprConfig(hostname=hostname)
            logger.debug(funcname + 'Config {}'.format(config))

        # print(__platform__)
        # Overwrite hostname with argument
        if hostname is not None:
            config.hostname = hostname



        # global loglevel
        #print('Loglevel',loglevel)
        if loglevel is not None:
            logger.setLevel(loglevel)
            logger.debug('Setting loglevel to global: "{}"'.format(loglevel))
        else: # config loglevel
            try:
                logger.setLevel(config.loglevel)
            except:
                logger.debug('Could not set loglevel to: "{}"'.format(config.loglevel))

        self.hostinfo = create_hostinfo(hostname=config.hostname)
        self.metadata = config.metadata
        # Appearance of the gui; theme_override: from the command line, not saved
        self.gui_config = config.gui.model_copy() if config.gui else GuiConfig()
        self.theme_override = None

        self.config = config # This is the initial version
        self.project = config.project       # redvypr.project, None: no project is open
        if self.project is not None:
            redvypr_project.enter(self.project)
        # Databases to read from (redvypr.datasource), used by their name
        self.datasource_registry = DatasourceRegistry(config.datasources or [],
                                                      on_change=self.datasources_changed_signal.emit,
                                                      metadata_sources=self._reader_metadata_sources)
        self.metadata_libraries = []        # item library files (redvypr.metadata_sources)
        self.libraries_not_loaded = []      # of the configuration, e.g. a drive is missing: they stay in it
        self._library_targets = {}          # {address: library} chosen for new entries
        # unsaved changes of the libraries, see library_unsaved()
        self._library_saved = {}            # address -> (library, fingerprint) as in the files
        self._library_unsaved = set()       # addresses differing from the files
        self._library_touched = set()       # changed since the last check (filled by distribute_data)
        self._library_members = {}          # library -> addresses in its files
        self.item_type_paths = list(getattr(config, 'item_type_paths', None) or [])  # see redvypr.item_types
        self.item_attachments_path = getattr(config, 'item_attachments_path', None)  # see redvypr.item_attachments
        self.properties = {}  # Properties that are distributed with the device
        self.numdevice = 0
        self.devices = []  # List containing dictionaries with information about all attached devices
        self.device_paths = []  # A list of pathes to be searched for devices
        self.datastreams_dict = {} # Information about all datastreams, this is updated by distribute data
        self.deviceinfo_all = {'device_redvypr':{},'metadata':{}} # Information about all devices, this is updated by distribute data

        self.packets_counter = 0 # Counter for the total number of packets processed
        self.dt_datadist = 0.01  # The time interval of datadistribution
        self.dt_avg_datadist = 0.00  # The time interval of datadistribution
        self.datadistinfoqueue = queue.Queue(maxsize=1000)  # A queue to get informations from the datadistthread
        self.redvyprqueue = queue.Queue()  # A queue to send informations to the datadistthread
        self.redvyprreplyqueue = queue.Queue()  # A queue to send informations to the datadistthread
        # Adding metadata from config, if present
        if config.metadata and len(config.metadata.keys()) > 0:
            for k in config.metadata.keys():
                logger.debug(f'Adding {k} metadata entry')
            # Storage format {address: [entries]} or simple {address: {key: value}}
            # entries of item libraries in an older configuration (copies) are not taken: the
            # libraries are loaded from their files below
            metadata_init = {'_metadata': redvypr_metadata_sources.strip_library_entries(
                redvypr.metadata.normalize_metadata(config.metadata, hostinfo=self.hostinfo),
                config.metadata_libraries)}
            status_statistics = redvypr.metadata.do_metadata(
                metadata_init, self.deviceinfo_all)
            #print("Hallo",self.deviceinfo_all)
            logger.debug(
                f'Added {len(config.metadata.keys())} entries from config to metadata {len(self.deviceinfo_all['metadata'].keys())} local entries.')
            #print("Metadata done")
        # Item library files: into the metadata, entries tagged 'library:<file>'
        self._load_configured_libraries(config.metadata_libraries or [], library_progress)
        self._metadata_in_config = self._metadata_fingerprints(self._config_metadata())     # see metadata_unsaved()


        # Create the RedvyprAddresses
        self.address = RedvyprAddress(host=self.hostinfo["host"],
                                      addr=self.hostinfo["addr"], uuid=self.hostinfo["uuid"])
        self.address_str = str(self.address)
        # Lets start the distribution!
        self.datadistthread = threading.Thread(target=distribute_data, args=(
        self.devices, self.hostinfo, self.deviceinfo_all, self.datadistinfoqueue, self.redvyprqueue, self.redvyprreplyqueue, self.dt_datadist, self._library_touched), daemon=True)
        self.t_thread_start = time.time()
        self.datadistthread.start()

        if redvypr_device_scan is None:
            logger.debug(funcname + ':Searching for devices')
            loglevel_device_scan = logger.getEffectiveLevel()
            #print('Loglevel device scan',loglevel_device_scan,logging.getLevelName(loglevel_device_scan))
            self.redvypr_device_scan = RedvyprDeviceScan(device_path = self.device_paths, redvypr_devices=redvyprdevices, loglevel=loglevel_device_scan)
        else:
            self.redvypr_device_scan = redvypr_device_scan

        logger.debug(funcname + ':Done searching for devices')
        # And now add the devices
        self.add_devices_from_config(config=self.config)
        self.config_saved = None        # (file, time) of the configuration saved last
        self.remember_settings()
        # A timer to check the status of all threads
        self.devicethreadtimer = QtCore.QTimer()
        self.devicethreadtimer.timeout.connect(self.update_status)  # Add to the timer another update
        self.devicethreadtimer.start(250)
        print('LOGLEVEL',loglevel)
        if loglevel is None:
            loglevel = 'INFO'
        self.set_loglevel(loggername='redvypr',loglevel=loglevel)
        # A timer to print the status in the nogui environment
        if (nogui):
            self.statustimer = QtCore.QTimer()
            self.statustimer.timeout.connect(self.print_status)
            self.statustimer.start(5000)

    def apply_config(self, config, use_metadata=True,
                    use_loglevel=False, use_devices=True):
        """
        Applies a redvypr config from a filename
        Returns
        -------

        """
        funcname = __name__ + '.apply_config():'
        redvypr_config = merge_configuration(config)
        was_empty = self.is_empty()
        if redvypr_config.project is not None:
            self._open_project(redvypr_config)
        if redvypr_config.gui:      # a configuration without gui keeps the current one
            self.gui_config = redvypr_config.gui.model_copy()
            self.apply_theme()
        if use_devices:
            self.add_devices_from_config(redvypr_config, rename_if_exists=False)
        changed_before = set(self.metadata_unsaved())
        if use_metadata:
            logger.debug(f"Applying metadata:{redvypr_config.metadata=}")
            self.set_metadata_from_dict(redvypr_metadata_sources.strip_library_entries(
                redvypr.metadata.normalize_metadata(redvypr_config.metadata, hostinfo=self.hostinfo),
                getattr(redvypr_config, 'metadata_libraries', None)))
            logger.debug(funcname + 'Adding metadata done')
        for datasource in redvypr_config.datasources or []:
            self.add_datasource(datasource)
        for path in getattr(redvypr_config, 'metadata_libraries', None) or []:
            try:
                self.load_metadata_library(path)
            except Exception:
                self._library_failed(path)
        if use_metadata:
            for addr, fingerprint in self._metadata_fingerprints(self._config_metadata()).items():
                if addr not in changed_before:
                    self._metadata_in_config[addr] = fingerprint
        if was_empty:       # else it is a mixture which is in no file
            self.remember_settings()

    # --- project (redvypr.project) ---
    def _open_project(self, config: RedvyprConfig):
        """A configuration of a project is applied: it is the project of this instance, if there is none yet."""
        if self.project is not None:
            if self.project.folder != config.project.folder:
                logger.warning(f'{config.project.folder} is added to the open project {self.project.folder}')
            return
        self.project = config.project
        redvypr_project.enter(self.project)
        self.item_type_paths += [p for p in config.item_type_paths if p not in self.item_type_paths]
        self.item_attachments_path = self.item_attachments_path or config.item_attachments_path

    def is_empty(self) -> bool:
        """Nothing was loaded or added yet."""
        return not (self.project or self.devices or self.metadata_libraries or self.datasources
                    or self.metadata_unsaved() or self.library_unsaved())

    def create_project(self, folder: str, name: str | None = None, use_current: bool = True,
                       options: redvypr_project.ProjectOptions | None = None, clone=None) -> str:
        """
        Creates a project: the folder with its configuration and a library for stations and events. use_current:
        with the devices, settings and metadata of this instance, whose own files stay where they are. The
        project is not opened. options: kind of the library, the attachments and the writers, clone(url, target) is
        used for repositories from a server (default item_git.clone). Returns its configuration file. FileExistsError
        if the folder is a project already. If something fails nothing of it is left.
        """
        folder = os.path.abspath(folder)
        name = name or os.path.basename(folder)
        options = options or redvypr_project.ProjectOptions()
        if options.problem():
            raise ValueError(options.problem())
        before = redvypr_project.content_of(folder)
        try:
            redvypr_project.create_folders(folder)
            if clone is None:
                from redvypr.item_git import clone
            return self._create_project(folder, name, use_current, options, clone)
        except BaseException:
            redvypr_project.remove_new(folder, before)
            raise

    def _create_project(self, folder, name, use_current, options, clone) -> str:
        own = redvypr_project.create_libraries(folder, name, options, clone)
        data, libraries = {}, []
        if use_current:
            config, old = self.get_config(), self.project.folder if self.project else None
            for device, device_config in zip(self.devices, config.devices):
                custom_config = redvypr_project.for_new_project(device['device'].custom_config, old, folder)
                if isinstance(custom_config, pydantic.BaseModel):
                    device_config.custom_config = type(device_config.custom_config).model_validate(
                        custom_config.model_dump())
            data = self._config_to_save(config)
            # the stations and events of another project stay there, its other libraries are used further on
            libraries = [p for p in map(os.path.abspath, self.metadata_libraries + self.libraries_not_loaded)
                         if not redvypr_project.is_library_of(p, old)]
            data = redvypr_project.to_absolute(data, os.getcwd())
            self._metadata_in_config = self._metadata_fingerprints(data['metadata'])
        else:
            data = RedvyprConfig(hostname=self.hostinfo['host']).model_dump()
        project = redvypr_project.ProjectConfig(name=name, folder=folder)
        data.update(project=project.model_dump(), metadata_libraries=own + libraries)
        present = {d['devicemodulename'] for d in data['devices']}
        for choice in options.data:
            module, subscribe = redvypr_project.WRITERS[choice]
            if module not in present:
                data['devices'].append(RedvyprDeviceConfig(devicemodulename=module,
                                                           subscriptions=['@'] if subscribe else []).model_dump())
        if options.events == 'database':
            from redvypr.devices.db import sqlite_writer
            writer = next(d for d in data['devices'] if d['devicemodulename'] == redvypr_project.WRITERS['sqlite'][0])
            custom_config = sqlite_writer.DeviceCustomConfig.model_validate(writer.get('custom_config') or {})
            custom_config = custom_config.model_copy(deep=True)     # the default is the same object for all
            redvypr_project.write_into(custom_config.database, os.path.join(folder, *redvypr_project.DATABASE.split('/')))
            writer['custom_config'] = custom_config.model_dump()
        file = os.path.join(folder, redvypr_project.CONFIG)
        with open(file, 'x') as f:
            yaml.dump(redvypr_project.to_save(data, project, file), f)
        logger.info(f'Created the project {name} in {folder}')
        return file

    # --- appearance of the gui ---
    @property
    def theme(self) -> str:
        """The theme that is used: the one of the command line, else the one of the configuration."""
        return self.theme_override or self.gui_config.theme

    def set_theme(self, theme: str):
        """Chooses the theme (kept in the configuration), it replaces the one of the command line."""
        self.gui_config = GuiConfig.model_validate(dict(self.gui_config.model_dump(), theme=theme))
        self.theme_override = None
        self.apply_theme()

    def apply_theme(self):
        app = QtCore.QCoreApplication.instance()
        if isinstance(app, QtGui.QGuiApplication):   # not without a gui
            schemes = {'system': QtCore.Qt.ColorScheme.Unknown, 'light': QtCore.Qt.ColorScheme.Light,
                       'dark': QtCore.Qt.ColorScheme.Dark}
            app.styleHints().setColorScheme(schemes[self.theme])

    # --- data sources (databases to read from, redvypr.datasource) ---
    @property
    def datasources(self) -> list[DataSourceConfig]:
        """The data sources (copy of the list)."""
        return self.datasource_registry.datasources

    def add_datasource(self, datasource: DataSourceConfig | dict):
        """Adds a data source; one with the same name is replaced."""
        return self.datasource_registry.add_datasource(datasource)

    def remove_datasource(self, name: str):
        """Removes the data source name (and closes its reader)."""
        self.datasource_registry.remove_datasource(name)

    def get_datasource(self, name: str) -> DataSourceConfig | None:
        return self.datasource_registry.get_datasource(name)

    def get_datasource_reader(self, name: str, refresh=False):
        """
        Open reader of the data source name (redvypr.datasource.DbReader), shared by all
        users. refresh: reads the datastreams and metadata of the database again.
        Raises redvypr.datasource.DataSourceError if it cannot be opened.
        """
        return self.datasource_registry.get_datasource_reader(name, refresh=refresh)

    def get_config(self):
        """
        Creates a configuration dictionary out of the current state.

        Returns:
            config: configuration dictionary

        """
        funcname = __name__ + '.get_config():'
        logger.debug(funcname)
        # Devices
        devices = []
        for devicedict in self.devices:
            device = devicedict['device']
            device_config_tmp = device.get_config()
            devices.append(device_config_tmp)

        loglevel_tmp = logging.getLevelName(logger.getEffectiveLevel())
        # only what differs from the default
        gui = self.gui_config.model_dump(exclude_defaults=True) or None
        config = RedvyprConfig(hostname=self.hostinfo['host'], metadata=self.metadata, gui=gui, project=self.project,
                               devicepaths=self.device_paths, loglevel=loglevel_tmp,
                               redvyp_version=version, date_created=str(datetime.datetime.utcnow()),
                               devices=devices, datasources=[d.model_copy() for d in self.datasources],
                               metadata_libraries=self.metadata_libraries + self.libraries_not_loaded,
                               item_type_paths=list(self.item_type_paths),
                               item_attachments_path=self.item_attachments_path)

        return config

    def load_config(self, fname, use_metadata=False,
                    use_loglevel=False, use_devices=True):
        funcname = __name__ + '.load_config():'
        logger.debug(funcname)
        self.apply_config(config=[fname], use_metadata=use_metadata, use_loglevel=use_loglevel, use_devices=use_devices)

    def save_config(self, fname=None, autostart: typing.Optional[bool]=None, add_metadata=True, set_loglevel:typing.Optional[typing.Literal["DEBUG","INFO","WARNING"]]=None):
        """Saves the configuration; autostart and set_loglevel are set for all devices, None: as they are."""
        data_save = self._config_to_save(self.get_config(), add_metadata=add_metadata)
        logger.debug(f"Data save:{data_save}")
        if not(fname):
            tstr = datetime.datetime.now().strftime('%Y-%m-%d_%H%M%S')
            fname = 'config_' + self.hostinfo[
                'host'] + '_' + tstr + '.yaml'
        if set_loglevel:
            data_save['loglevel'] = set_loglevel

        for d in data_save['devices']:
            if autostart is not None:
                d['base_config']['autostart'] = autostart
            if set_loglevel:
                d['base_config']['loglevel'] = set_loglevel

        if fname:
            data_save = redvypr_project.to_save(data_save, self.project, fname)
            logger.debug('Saving to file {:s}'.format(fname))
            with open(fname, 'w') as fyaml:
                yaml.dump(data_save, fyaml)
            if add_metadata:
                self._metadata_in_config = self._metadata_fingerprints(data_save['metadata'])
            self.remember_settings()
            self.config_saved = (os.path.abspath(fname), time.time())
            self.saved_signal.emit()

    def _config_to_save(self, config: RedvyprConfig, add_metadata=True) -> dict:
        data = config.model_dump()
        if add_metadata:
            # The stored entries with their history and constraints (get_metadata()
            # would give only the current values); loaded again by normalize_metadata()
            # without the entries of the loaded item libraries: the configuration stores their
            # location (metadata_libraries) and they are loaded from there when it is applied
            data['metadata'] = self._config_metadata()
        return data

    # --- settings which are saved nowhere yet ---
    SETTINGS = {'hostname': 'host name', 'gui': 'theme', 'devicepaths': 'device paths', 'datasources': 'databases',
                'metadata_libraries': 'list of the libraries', 'item_type_paths': 'paths of item types',
                'item_attachments_path': 'folder of the attachments'}

    def _settings_now(self) -> dict:
        """{name of a device or of a setting: text that changes with it}, without the metadata."""
        config = self.get_config()
        out = {('', text): repr(getattr(config, name)) for name, text in self.SETTINGS.items()}
        for device in config.devices:
            settings = device.model_dump()
            subscriptions = settings.pop('subscriptions')
            out['device', device.base_config.name] = repr(settings), subscriptions
        return out

    def remember_settings(self):
        """The present settings are the ones of the configuration file, see settings_unsaved()."""
        self._settings_saved = self._settings_now()

    def settings_unsaved(self) -> list:
        """
        What changed since the configuration was loaded or saved: names of devices, '... (new)', '... (removed)' and
        other settings. The metadata are in metadata_unsaved() and library_unsaved().
        """
        now, saved = self._settings_now(), self._settings_saved
        # some devices, e.g. the SQLite writer, make their subscriptions out of their configuration when they are started
        for device in (d['device'] for d in self.devices):
            key = 'device', device.name
            if getattr(device, 'chooses_subscriptions', False) and key in now and key in saved:
                now[key] = now[key][0], saved[key][1]
        changed = [k[1] + ('' if k in saved else ' (new)') for k in now if now[k] != saved.get(k)]
        return changed + [f'{k[1]} (removed)' for k in saved if k not in now]

    # --- metadata which are saved nowhere yet ---
    def _config_metadata(self) -> dict:
        """The metadata a configuration stores: all without the entries which are in the files of the libraries."""
        return redvypr_metadata_sources.strip_library_entries(
            self._without_saved_entries(self._copy_metadata()), self.metadata_libraries)

    def _metadata_fingerprints(self, storage: dict) -> dict:
        """
        {address: fingerprint} of the metadata made by a user here. Not the ones the devices send (their address
        names the run, they come again) and not the ones of other hosts.
        """
        out = {}
        for addr, entries in storage.items():
            own = []
            for e in entries:
                constraints = e.get('constraints') or {}
                host = (constraints.get('hostinfo') or {}).get('host')
                if host in (None, self.hostinfo['host']) and \
                        (constraints.get('persistent') or RedvyprAddress(addr).uuid is None):
                    own.append(e)
            if own:
                out[addr] = redvypr_metadata_sources.entries_fingerprint(own)
        return out

    def _metadata_changes(self, saved: dict) -> list:
        """The addresses whose metadata are neither in saved ({address: fingerprint}) nor a matter of a library."""
        now = self._metadata_fingerprints(self._config_metadata())
        of_libraries = set(self.library_unsaved()) | set(self._library_saved)
        return sorted(a for a in set(now) | set(saved) if now.get(a) != saved.get(a) and a not in of_libraries)

    def metadata_unsaved(self) -> list:
        """
        The addresses with metadata which changed since the configuration was loaded or saved and which are in no
        library, sorted. The changes of the libraries are in library_unsaved().
        """
        return self._metadata_changes(self._metadata_in_config)

    def metadata_lost_without(self) -> list:
        """The addresses whose metadata are missing or older in a configuration saved with add_metadata=False."""
        old = redvypr.metadata.normalize_metadata(self.metadata or {}, hostinfo=self.hostinfo)
        return self._metadata_changes(self._metadata_fingerprints(old))

    def get_devicemodulename_from_str(self, devicename):
        """
        Tries to find a devicemodulename from devicename
        :param devicename:
        :return:
        """
        devicemodulename = None
        funcname = __name__ + f'.get_devicemodulename_from_str():{devicename=}'
        logger.debug(funcname)
        #print('Devicename',devicename)
        # Renamed devices (deprecated, see devices/renamed_devices.py)
        devicename = resolve_device_name(devicename)
        # Make an exact test first
        for smod in self.redvypr_device_scan.redvypr_devices_flat:
            #print('device:',smod['name'],devicename)
            # The smod['name'] looks like 'redvypr.devices.network.zeromq_device'
            # Check first if devicemodulename has a '.', if not, use split smod['name'] and use the last one
            FLAG_DEVICEMODULENAME_EXACT = False
            if '.' in devicename:
                if (devicename == smod['name']):
                    logger.debug(funcname + ' Found exact fit {}'.format(devicename))
                    FLAG_DEVICEMODULENAME_EXACT = True
                    devicemodulename = smod['name']
                    break
            else:
                smodname = smod['name'].split('.')[-1]
                # print('smodname',smodname)
                if (devicename == smodname):
                    logger.debug(funcname + ' Found exact fit of last entry {}'.format(devicename))
                    FLAG_DEVICEMODULENAME_EXACT = True
                    # device.devicemodulename_orig = device.devicemodulename
                    devicemodulename = smod['name']
                    break

        # Make a test if the string is within the devicemodulename
        if FLAG_DEVICEMODULENAME_EXACT == False:
            logger.debug(funcname + ' Could not add exact fit, searching for substrings')
            for smod in self.redvypr_device_scan.redvypr_devices_flat:
                if (devicename in smod['name']):  # This is a weaker test, can be potentially replaced by regex
                    # device.devicemodulename_orig = device.devicemodulename
                    devicemodulename = smod['name']
                    break

        return devicemodulename

    def add_devices_from_config(self, config, rename_if_exists=True):
        funcname = "add_devices_from_config():"
        logger.debug(funcname)
        # Apply the configuration
        if config is not None:
            #print('Config parameter', config, type(config))
            #print('Devicepaths', type(config), type(config.hostname), config.devicepaths)
            # Add device path if found
            devpath = config.devicepaths
            if (type(devpath) == str):
                devpath = [devpath]

            FLAG_NEW_DEVPATH = False
            for p in devpath:
                if (p not in self.device_paths):
                    self.device_paths.append(p)
                    FLAG_NEW_DEVPATH = True

            if FLAG_NEW_DEVPATH:
                self.redvypr_device_scan.scan_devicepath()
                self.device_path_changed.emit()  # Notify about the changes

            # Adding the devices found in the config ['devices']
            # Check if we have a list or something
            #print('devices',config.devices,iter(config.devices))
            try:
                iter(config.devices)
                hasdevices = True
            except:
                hasdevices = False

            # Add the devices
            if (hasdevices):
                for device in config.devices:
                    logger.debug(funcname + 'Adding device {}'.format(device))
                    #print('Devicemodulename:',device.devicemodulename)
                    devicename = device.devicemodulename
                    devicemodulename = self.get_devicemodulename_from_str(devicename)
                    if devicemodulename is not None:
                        device.devicemodulename = devicemodulename
                        logger.info(funcname + 'Adding device {}'.format(device.devicemodulename))
                        #print('-------')
                        #print('Device',device)
                        #print('-------')
                        subscriptions = device.subscriptions
                        try:
                            dev_added = self.add_device(devicemodulename=device.devicemodulename,
                                                        custom_config=device.custom_config,
                                                        base_config=device.base_config,
                                                        subscriptions=subscriptions,
                                                        rename_if_name_exists=rename_if_exists)
                        except:
                            logger.warning('Could not add device',exc_info=True)

                    else:
                        logger.warning(funcname + ' Could not find devicemodulename {}'.format(devicemodulename))

        # Emit a signal that the configuration has been changed
        self.hostconfig_changed_signal.emit()

    def get_deviceinfo(self,publishes=None,subscribes=None):
        """

        Args:
            publishes:
            subscribes:

        Returns:
            A dictionary containing the deviceinfo of all devices seen by this redvypr instance
        """
        if (publishes == None) and (subscribes == None):
            return copy.deepcopy(self.deviceinfo_all)
        else:
            dinfo = {}
            for d in self.devices:
                dev = d['device']
                FLAG_publishes = (publishes == dev.publishes) or (publishes == None)
                FLAG_subscribes = (subscribes == dev.subscribes) or (subscribes == None)
                if FLAG_publishes and FLAG_subscribes:
                    dinfo[dev.name] = copy.deepcopy(dev.statistics['device_redvypr'])

            return dinfo

    def update_status(self):
        funcname = __name__ + '.update_status():'
        # Check if the distribution thread is running, if not warn the user
        if self.datadistthread.is_alive() == False:
            logger.warning('Datadistribution thread is not running! This is bad, consider restarting redvypr.')
            self.status_update_signal.emit()
            if True:
                logger.info('RESTARTING datadistribution thread ....')
                self.datadistthread.start()

            return

        while True:
            try: # Reading data coming from distribute_data thread
                data = self.datadistinfoqueue.get(block=False)
                raddress = redvypr_address.RedvyprAddress(data)
                #print('Got data with address',raddress)
                try:
                    if "type" in data.keys():
                        if('dt_avg' in data['type']):
                            self.dt_avg_datadist   = data['dt_avg']
                            self.packets_processed = data['packets_processed']
                            self.packets_counter = data['packets_counter']
                            self.t_thread_start = data['thread_start']
                            self.status_update_signal.emit()
                        elif ('deviceinfo_all' in data['type']):
                            data.pop('type')  # Remove the type key
                            # Store the data of the changed devices
                            self.__device_status_changed_data__ = data

                            #print('datastreams changed', data)

                            self.device_status_changed_signal.emit()
                    elif raddress.packetid == 'metadata':
                        logger.debug(funcname + "Got metadata, emitting signal")
                        metadata_new = data["deviceinfo_all"]["metadata"]
                        self.metadata_changed_signal.emit()

                except:
                    logger.info(funcname + 'Error',exc_info=True)

            except Exception as e:
                #logger.exception(e)
                break

    def print_status(self):
        funcname = __name__ + '.print_status():'
        logger.debug(funcname + self.status())

    def status(self):
        """ Creates a statusstr of the devices
        """
        tstr = str(datetime.datetime.now())
        statusstr = "{:s}, {:s}, num devices {:d}".format(tstr, self.hostinfo['host'], len(self.devices))

        for sendict in self.devices:
            status = sendict['device'].get_thread_status()
            #info_dict['uuid'] = self.uuid
            #info_dict['thread_uuid'] = self.thread_uuid
            #info_dict['thread_running'] = running
            if(status['thread_running']):
                runstr = 'running'
            else:
                runstr = 'stopped'

            statusstr += '\n\t' + sendict['device'].name + ':' + runstr + ': data packets sent: {:d}' + ': data packets received: {:d}'.format(
                sendict['packets_published'],sendict['packets_received'])
            # statusstr += ': data packets received: {:d}'.format(sendict['numpacketout'])

        return statusstr

    def device_loglevel(self, device, loglevel=None):
        """ Returns the loglevel of the device
        """
        loglevel = 'NA'
        for d in self.devices:
            if d['devices'] == device:
                if (d['logger'] is not None):
                    loglevel = d['logger'].getEffectiveLevel()
                    break

        return loglevel

    def add_device(self, devicemodulename=None, custom_config=None, base_config=None, subscriptions=[],
                   rename_if_name_exists=True):
        """
        Function adds a device to redvypr

        Args:
            :param devicemodulename:
            :param custom_config: A dictionary with the configuration, this is filled by i.e. a yaml file with the configuration or if clicked in the gui just the name of the device
            :param device_parameter:

        Returns:
            device: the device added


        """
        funcname = self.__class__.__name__ + '.add_device():'
        logger.debug(funcname + ':devicemodule: ' + str(devicemodulename) + ':deviceconfig: ' + str(custom_config))
        devicelist = []
        device_found = False
        devicemodulename = resolve_device_name(devicemodulename)
        # Loop over all modules and check of we find the name
        for smod in self.redvypr_device_scan.redvypr_devices_flat:
            if (devicemodulename == smod['name']):
                logger.debug('Trying to import device {:s}'.format(smod['name']))
                devicemodule = smod['module']
                # Try to get a pydantic base configuration, every device has
                pydantic_base_config = None
                # Create or use a given device parameter object
                if isinstance(base_config, RedvyprDeviceParameter):
                    device_parameter = base_config
                elif isinstance(base_config, RedvyprDeviceBaseConfig):
                    device_parameter = RedvyprDeviceParameter(**base_config.model_dump())
                elif isinstance(base_config, dict):
                    device_parameter = RedvyprDeviceParameter().model_copy(update=base_config)
                else:
                    device_parameter = RedvyprDeviceParameter()
                device_parameter.devicemodulename = devicemodulename
                device_parameter.numdevice = self.numdevice
                try:
                    pydantic_base_config = devicemodule.DeviceBaseConfig()
                    logger.debug(funcname + ':Found pydantic base configuation {:s}'.format(str(devicemodule)))
                    FLAG_HAS_PYDANTICBASE = True
                    FLAG_PYDANTIC = True
                    # Update the device parameter with the parameters of the device
                    device_parameter = device_parameter.model_copy(update=pydantic_base_config.model_dump())
                except Exception as e:
                    # A device without DeviceBaseConfig (e.g. test_device_bare): standard parameters
                    logger.debug(
                        funcname + ':No pydantic base configuration template of device {:s}: {:s}'.format(str(devicemodule), str(e)))
                    FLAG_HAS_PYDANTICBASE = False
                    FLAG_PYDANTIC = False

                # Try to get a pydantic device specific configuration (the configuration only for the device)
                try:
                    pydantic_device_config = devicemodule.DeviceCustomConfig()
                    #print('Device config of module',pydantic_device_config,type(pydantic_device_config))
                    #print('deviceconfig', custom_config, type(custom_config))

                    try:
                        #print('Custom_Config',custom_config)
                        if custom_config is not None:
                            #print('Dump',custom_config.model_dump())
                            pydantic_custom_config = devicemodule.DeviceCustomConfig.model_validate(custom_config.model_dump())
                        else:
                            pydantic_custom_config = devicemodule.DeviceCustomConfig()
                    except:
                        logger.debug('No config found',exc_info=True)
                        pydantic_custom_config = devicemodule.DeviceCustomConfig()

                    logger.debug(funcname + ':Found pydantic configuration {:s}'.format(str(devicemodule)))
                    #redvypr_device_parameter.config = pydantic_device_config
                    FLAG_HAS_PYDANTIC = True
                except Exception as e:
                    logger.debug(
                        funcname + ':No pydantic configuration template of device {:s}: {:s}'.format(str(devicemodule),
                                                                                            str(e)))
                    #logger.exception(e)
                    FLAG_HAS_PYDANTIC = False
                    pydantic_custom_config = None

                if self.project is not None:
                    redvypr_project.use_project_folders(pydantic_custom_config, self.project.folder)

                if(device_parameter.maxdevices > 0):
                    ndevices = 0
                    for d in self.devices:
                        devname = d['device'].devicemodulename
                        if(devname == devicemodulename):
                            ndevices += 1

                    if ndevices >= device_parameter.maxdevices:
                        logger.warning(funcname + ' Could not add {:s}, maximum number of {:d} devices reached'.format(devicemodulename,device_parameter.maxdevices))
                        return

                # If the device does not have a name, add a standard but unique one
                devicenames = self.get_all_devicenames()
                #print('Devicenames',devicenames)
                #print('device_parameter',device_parameter)
                #print('devicemodulename', devicemodulename)
                #print('devicename 0',device_parameter.name,len(device_parameter.name))
                devicename_tmp = device_parameter.name
                #print('Devicename_tmp', devicename_tmp)
                if len(device_parameter.name) == 0:
                    logger.debug(funcname + 'using standard name')
                    devicename_tmp = devicemodulename.split('.')[-1]# + '_' + str(self.numdevice)
                    #print('Devicename_tmp',devicename_tmp)

                # Check if the devicename exists already
                if devicename_tmp in devicenames:
                    if rename_if_name_exists:
                        logger.warning(funcname + ' Devicename {:s} exists already, will add {:d} to the name.'.format(devicename_tmp,self.numdevice))
                        devicename_tmp += '_' + str(self.numdevice)
                    else:
                        raise ValueError('Device {} exists already'.format(devicename_tmp))

                device_parameter.name = devicename_tmp

                # Check for multiprocess options in configuration
                if 'thread' in device_parameter.multiprocess:  # Thread or QThread
                    dataqueue = queue.Queue(maxsize=queuesize)
                    datainqueue = queue.Queue(maxsize=queuesize)
                    comqueue = queue.Queue(maxsize=queuesize)
                    statusqueue = queue.Queue(maxsize=queuesize)
                    guiqueue = queue.Queue(maxsize=queuesize)
                else: # multiprocess
                    dataqueue = multiprocessing.Queue(maxsize=queuesize)
                    datainqueue = multiprocessing.Queue(maxsize=queuesize)
                    comqueue = multiprocessing.Queue(maxsize=queuesize)
                    statusqueue = multiprocessing.Queue(maxsize=queuesize)
                    guiqueue = multiprocessing.Queue(maxsize=queuesize)

                # guiqueues list
                guiqueues = [[guiqueue, None]]
                # Create a dictionary for the statistics and general information about the device
                # This is used extensively in exchanging information about devices between redvypr instances and or other devices
                statistics = redvypr_packet_statistic.create_data_statistic_dict()
                # Device do not necessarily have a statusqueue
                try:
                    numdevices = len(self.devices)
                    # Could also create a UUID based on the hostinfo UUID str
                    device_parameter.uuid = '{:03d}--'.format(numdevices) + str(uuid.uuid1()) + '::' + self.hostinfo['uuid']
                    try:
                        devicemodule.Device
                        HASDEVICE = True
                    except:
                        HASDEVICE = False

                    if (HASDEVICE):  # Module has its own device
                        Device = devicemodule.Device
                        # Check if a startfunction is implemented
                        # TODO: This seems to be bogus, double check
                        try:
                            Device.start
                            startfunction = None
                            logger.debug(
                                funcname + ' Device has a start function')
                        except:
                            logger.debug(
                                funcname + ' Device does not have a start function, will add the standard function')
                            startfunction = devicemodule.start
                    else:
                        Device = RedvyprDevice
                        startfunction = devicemodule.start

                    # Config used at all?
                    #print('Getting config')

                    #print('Done')


                    if FLAG_HAS_PYDANTIC:
                        logger.debug(funcname + ' Using pydantic config')

                    logger.debug(funcname + 'Custom config for device')
                    logger.debug(funcname + 'Config: {:s}'.format(str(pydantic_custom_config)))
                    # Set the loglevel
                    try:
                        level = custom_config['loglevel']
                    except Exception as e:
                        logger.info(funcname + 'Setting loglevel to standard')
                        # Set the loglevel
                        level = logger.getEffectiveLevel()

                    levelname = logging.getLevelName(level)
                    logger.debug(funcname + 'Setting the loglevel to {}'.format(levelname))
                    device_parameter.loglevel = levelname
                    # Creating the device
                    #print('Deviceparameter',device_parameter)
                    device = Device(device_parameter=device_parameter, custom_config=pydantic_custom_config,
                                    redvypr=self, dataqueue=dataqueue,
                                    comqueue=comqueue, datainqueue=datainqueue,
                                    statusqueue=statusqueue, guiqueues=guiqueues,
                                    statistics=statistics, startfunction=startfunction)

                    # Subscribe to info packets from redvypr itself
                    device.subscribe_address(redvypr_address.metadata_address)
                    device.subscription_changed_signal.connect(self.process_subscription_changed)
                    self.numdevice += 1
                    # If the device has a logger
                    devicelogger = device.logger
                except Exception as e:
                    logger.warning(funcname + ' Could not add device because of:')
                    logger.exception(e)


                devicedict = {'device':device, 'guiqueues': guiqueues,
                              'statistics': statistics, 'logger': devicelogger,'comqueue':comqueue}

                # Add the modulename
                devicedict['devicemodulename'] = devicemodulename
                # Add some statistics (LEGACY)
                devicedict['packets_received'] = 0
                devicedict['packets_published'] = 0
                # The displaywcreate_idget, to be filled by redvyprWidget.add_device (optional)
                devicedict['devicedisplaywidget'] = None
                # device = devicedict['device']

                # Check if the device wants a direct start after initialization
                try:
                    autostart = device.autostart
                except:
                    autostart = False

                # Add the device to the device list
                self.devices.append(devicedict)  # Add the device to the devicelist
                ind_device = len(self.devices) - 1

                # Update the statistics of the device itself
                deviceinfo_packet = {'_redvypr':{},'_deviceinfo': {'subscribes': device_parameter.subscribes, 'publishes': device_parameter.publishes, 'devicemodulename': device_parameter.devicemodulename}}
                device.dataqueue.put(deviceinfo_packet)
                # Send a device_status packet to notify that a new device was added (deviceinfo_all) is updated
                datapacket = data_packets.commandpacket(command='device_status')
                device.dataqueue.put(datapacket)
                #print('Autostart autostart',autostart)
                if (autostart) and self.autostart:
                    logger.info(funcname + ': Starting device')
                    self.start_device_thread(device)

                devicelist = [devicedict, ind_device, devicemodule]

                #
                # Subscribe to devices
                #
                try:
                    subscribe_addresses = subscriptions
                except:
                    logger.debug(funcname + ' No subscriptions found')
                    subscribe_addresses = []

                logger.debug(funcname + 'Subscribing to')
                for a in subscribe_addresses:
                    logger.debug(funcname + 'subscribing: {}'.format(a))
                    device.subscribe_address(a)

                logger.debug(funcname + ': Emitting device signal')
                self.device_added.emit(devicelist)
                device_found = True
                break

        if (device_found == False):
            logger.warning(funcname + ': Could not add device (not found): {:s}'.format(str(devicemodulename)))

        return device

    def start_device_thread(self, device):
        """ Functions starts the device thread that is the core of each device
        Args:
           device: Device is either a Device class defined in the device module or a dictionary containing the device class (when called from infodevicewidget in redvypr.py)

        """
        funcname = __name__ + '.start_device_thread():'
        if (type(device) == dict):  # If called from devicewidget
            device = device['device']

        # logger.debug(funcname + 'Starting device: ' + str(device.name))
        logger.debug(funcname + 'Starting device: ' + str(device.name))
        thread = device.thread_start()

    def stop_device_thread(self, device):
        """Functions stops a thread, to process the data (i.e. reading from a device, writing to a file)
        Args:
           device: Device is either a Device class defined in the device module or a dictionary containing the device class (when called from infodevicewidget in redvypr.py)

        """
        funcname = __name__ + '.stop_device_thread()'
        command = data_packets.commandpacket(command='stop', uuid=device.uuid)
        if (type(device) == dict):  # If called from devicewidget
            device = device['device']
        logger.debug(funcname + ':Stopping device: ' + device.name)
        thread_status = device.thread_stop()

        for sendict in self.devices:
            if (sendict['device'] == device):
                if (sendict['device'].thread == None):
                    return
                elif (sendict['device'].thread_running()):
                    try:
                        device.thread_stop()
                        return
                    except:
                        pass
                    try:
                        if (device.datainqueuestop):
                            datainqueuestop = True
                    except:
                        datainqueuestop = False

                    device.thread_stop()

                else:
                    logger.warning(funcname + ': Could not stop thread.')

    def adddevicepath(self, folder):
        """Adds a path to the devicepathlist
        """
        if folder:
            if (folder not in self.device_paths):
                self.device_paths.append(folder)
                #print('scanning')
                #self.redvypr_device_scan.logger.setLevel(logging.DEBUG)
                self.redvypr_device_scan.scan_devicepath()
                self.device_path_changed.emit()  # Notify about the changes

    def remdevicepath(self, folder):
        if (folder not in self.device_paths):
            self.device_paths.remove(folder)
            self.device_path_changed.emit()  # Notify about the changes

    def process_subscription_changed(self):
        """
        Process the subscription changed signals of the devices
        Returns:

        """
        devsender = self.sender()
        logger.debug('Subscribtion changed {}'.format(devsender.name))
        for d in self.devices:
            dev = d['device']
            if dev == devsender:
                continue
            dev.subscription_changed_global(devsender)

    def set_loglevel(self,loglevel='INFO', loggername='redvypr', propagate_down=True):
        """
        Sets the loglevel of the logger and to the children if propate_down==True

        Parameters
        ----------
        loggername
        loglevel
        propagate_down

        Returns
        -------

        """
        try:
            logger_tmp = logging.getLogger(loggername)
        except:
            raise ValueError('Could not find logger')

        logger_tmp.setLevel(loglevel)
        if propagate_down:
            for logger_child in logger_tmp.getChildren():
                self.set_loglevel(loglevel,logger_child.name,propagate_down)

    def get_all_subscriptions(self):
        """

        Returns:
            List containing two lists of equal length, the first with all subscriptions, the second the device address

        """
        all_subscriptions = []
        all_devices = []
        for d in self.devices:
            dev = d['device']
            nsub = len(dev.subscribed_addresses)
            all_subscriptions.extend(dev.subscribed_addresses)
            all_devices.extend([dev.address_str]*nsub)

        return [all_subscriptions,all_devices]

    def get_all_devicenames(self):
        """
        Returns a list with the devicenames
        """
        devicenames = []
        for d in self.devices:
            devicenames.append(d['device'].name)

        return devicenames

    def get_hosts(self):
        """
        Returns: List with all redvypr hosts known to this redvypr host instance

        """
        hosts = []
        for d in self.devices:
            dev = d['device']
            hosts.extend(dev.get_hosts())

        hosts = list(set(hosts))
        hosts.sort()
        return hosts


    def get_device_objects(self, publishes=None, subscribes=True):
        """
        Returns a list of all devices of this redvypr instance. Returns all devices if neither "publishes" or "subscribes" is defined.
        Args:
            publishes: True/False or None
            subscribes: True/False

        Returns: List with redvypr_devices

        """

        devicelist = []
        for d in self.devices:
            dev = d['device']
            if publishes == True:
                if(dev.publishes):
                    devicelist.append(dev)
                    continue
            elif publishes is None:
                devicelist.append(dev)
                continue

            if (subscribes):
                if (dev.subscribes):
                    devicelist.append(dev)
                    continue

        return devicelist

    def get_devices(self, local=None, local_object=True):
        """
        Returns a list of all devices of this redvypr instance.
        Returns: List with devicenames

        """

        devicelist = []
        for d in self.devices:
            dev = d['device']
            if local_object:
                devicelist.append(dev.name)
            else:
                devaddrs = dev.get_deviceaddresses(local=local)
                for devaddr in devaddrs:
                    devicelist.append(devaddr.devicename)

        devicelist = list(set(devicelist))
        devicelist.sort()
        return devicelist

    def get_deviceaddresses(self, local = None, publishes = None, subscribes = None):
        """
        Returns a list of redvypr_addresses of all devices. If local == None all known devices are listed,
        also of all remote devices that are forwarded by a local host device (i.e. iored device).


        Args:
            local [bool/None]: None: all known devices are listed, False: Remote devices are listed, True: local devices are listed

        Returns:
            List of redvypr_address


        """
        raddrs = []
        for dev in self.devices:
            raddrs_tmp = dev['device'].get_deviceaddresses(local)
            raddrs.extend(raddrs_tmp)

        return raddrs

    def get_datakeys(self, local=None):
        """
        Returns a list of all datakeys this host is providing by all its devices
        Returns:
            List of datakeys (str)
        """
        datakeys = []
        for dev in self.devices:
            dkeys = dev['device'].get_datakeys()
            datakeys.extend(dkeys)

        datakeys = list(set(datakeys))
        datakeys.sort()
        return datakeys

    def get_datastreams(self, local=None, expand=False, return_type="address"):
        """

        Args:
            local:

        Returns:

        """
        datastreams = []
        for dev in self.devices:
            raddrs_tmp = dev['device'].get_datastreams(local=local, expand=expand, return_type=return_type)
            datastreams.extend(raddrs_tmp)

        return datastreams

    def get_packetids(self):
        """
        Returns a list of all packetids this host has been seen
        Returns:
            List of packetids (str)
        """
        packetids = []
        for dev in self.devices:
            dkeys = dev['device'].get_packetids()
            packetids.extend(dkeys)

        packetids = list(set(packetids))
        packetids.sort()
        return packetids

    def get_metadata(self, address: None | str | RedvyprAddress = None,
                    mode: typing.Literal["merge", "expanded"] = "expanded",
                    context: dict | None = None,
                    at_time: datetime.datetime | str | None = None,
                    time_range: tuple[
                                     datetime.datetime | str, datetime.datetime | str] | None = None
                     ):
        """
        Retrieves and filters active metadata for a given address based on
        chronological and logical context constraints.

        Parameters
        ----------
        address : str or RedvyprAddress, optional
            The query address filter. If None, defaults to "@" (matches everything).
        mode : {'expanded', 'merge', 'all'}, default 'expanded'
            Determines the output schema format.
            'all' returns the complete historical list of matching entries (ignores time).
            'expanded'/'merge' filter by time and return a transformed dictionary.
        context : dict, optional
            A dictionary of key-value pairs representing the current runtime context.
        at_time : datetime.datetime or str, optional
            A specific UTC timestamp to query the metadata state for ("time travel").
            Mutually exclusive with 'time_range'. Ignored if mode='all'.
        time_range : tuple of (start, end), optional
            A time window (start_time, end_time) to fetch historical data. Matches any
            entry that was valid at some point during this window. Ignored if mode='all'.

        Returns
        -------
        metadata_return : dict or list
            A transformed dictionary or the full raw history list (if mode='all').
        """
        funcname = __name__ + '.get_metadata():'
        logger.debug(funcname)
        metadata = redvypr.metadata.get_metadata({'metadata': self._copy_metadata()},
                                                 address=address,
                                                 mode=mode,
                                                 context=context,
                                                 at_time=at_time,
                                                 time_range=time_range)
        return metadata


    def _copy_metadata(self):
        """
        Copy of the metadata storage {address: [entries]}. Only the metadata is copied
        (the distribution thread changes it), not the whole deviceinfo_all with the
        statistics of all devices.
        """
        for _ in range(5):
            try:
                return copy.deepcopy(self.deviceinfo_all.get('metadata', {}))
            except RuntimeError:    # changed by the distribution thread while copying
                time.sleep(0.001)
        return copy.deepcopy(self.get_deviceinfo().get('metadata', {}))

    # --- items (sensors, boards, ... in the metadata, see redvypr.items) ---
    def add_item(self, item: 'redvypr_items.Item', valid_from=None, fields: dict | None = None) -> bool:
        """
        Writes an item (see :mod:`redvypr.items`) into the metadata, valid from
        valid_from (default now). fields: only these keys, default the whole
        item (then fields it does not have any more end at valid_from).
        Returns True if the metadata changed.
        """
        if valid_from is None:
            valid_from = datetime.datetime.now(datetime.timezone.utc)
        address = item.address
        entries = copy.deepcopy(self._copy_metadata().get(address, []))
        work = {address: entries}
        changed = redvypr_items.add_item(work, item, valid_from=valid_from, hostinfo=self.hostinfo,
                                         fields=fields)
        if not changed:
            return False
        # replace the entries of the item address in one step (remove, then add)
        datapacket = redvypr.data_packets.commandpacket(command='reply')
        datapacket['_metadata_remove'] = {address: {'keys': [], 'mode': 'exact'}}
        datapacket['_metadata'] = {address: work[address]}
        self.redvyprqueue.put(datapacket)
        self.redvyprreplyqueue.get()
        self._save_databases(self._libraries_of([address]))
        return True

    def add_items(self, items: list, valid_from=None, library: str | None = None) -> list:
        """
        Like add_item() for many items in one step. library: a loaded library into which the ones
        are saved that are not in the metadata yet. Returns the references of the changed items.
        """
        if valid_from is None:
            valid_from = datetime.datetime.now(datetime.timezone.utc)
        storage = self._copy_metadata()
        work, changed = {}, []
        for item in items:
            address = item.address
            if library is not None and address not in storage and address not in work:
                self.set_library_target(address, library)
            work.setdefault(address, storage.get(address, []))
            if redvypr_items.add_item(work, item, valid_from=valid_from, hostinfo=self.hostinfo):
                changed.append(item.ref)
        addresses = [redvypr_items.item_address(*redvypr_items.parse_ref(ref)) for ref in changed]
        if addresses:
            datapacket = redvypr.data_packets.commandpacket(command='reply')
            datapacket['_metadata_remove'] = {a: {'keys': [], 'mode': 'exact'} for a in addresses}
            datapacket['_metadata'] = {a: work[a] for a in addresses}
            self.redvyprqueue.put(datapacket)
            self.redvyprreplyqueue.get()
            self._save_databases(self._libraries_of(addresses))
        return changed

    def remove_item(self, ref: str) -> int:
        """
        Removes an item ('<itemtype>/<id>') with its whole history from the metadata of
        this instance (all its addresses, also of the older form). A library file it
        came from loses it at the next save. Normally an item gets 'status: retired'
        instead; removing is meant for mistakes. Returns the number of removed addresses.
        """
        itemtype, item_id = redvypr_items.parse_ref(ref)
        addresses = redvypr_items.item_keys(self._copy_metadata()).get((itemtype, item_id), [])
        if not addresses:
            return 0
        libraries = self._libraries_of(addresses)
        datapacket = redvypr.data_packets.commandpacket(command='reply')
        datapacket['_metadata_remove'] = {a: {'keys': [], 'mode': 'exact'} for a in addresses}
        self.redvyprqueue.put(datapacket)
        self.redvyprreplyqueue.get()
        self._save_databases(libraries)
        return len(addresses)

    def save_calibration_assignments(self, assignments, valid_from=None, owner: str | None = None) -> list:
        """
        Writes the calibration assignments of a configuration (redvypr.devices.sensors.calibration.
        calibration_assignments) into the metadata as the state from valid_from on (default now):
        changed ones start, ones of the same owner (e.g. the device name) that are not in the list
        end. Returns the changed addresses.
        """
        from redvypr.devices.sensors.calibration import calibration_assignments as cass
        work = self._copy_metadata()
        changed = cass.store_assignments(work, assignments, valid_from=valid_from, hostinfo=self.hostinfo,
                                         owner=owner)
        if changed:
            datapacket = redvypr.data_packets.commandpacket(command='reply')
            datapacket['_metadata_remove'] = {a: {'keys': [], 'mode': 'exact'} for a in changed}
            datapacket['_metadata'] = {a: work[a] for a in changed}
            self.redvyprqueue.put(datapacket)
            self.redvyprreplyqueue.get()
        return changed

    def get_calibration_assignments(self, at_time=None, owner: str | None = None) -> list:
        """The calibration assignments valid at a time (default now); owner: only those of that owner."""
        from redvypr.devices.sensors.calibration import calibration_assignments as cass
        return cass.assignments_from_storage(self._copy_metadata(), at_time=at_time, owner=owner)

    def get_item(self, ref: str, at_time=None, builtin: bool = True):
        """An item ('<itemtype>/<id>') at a time (default now), None if unknown (builtin: also built-in items)."""
        return redvypr_items.get_item(self._copy_metadata(), ref, at_time=at_time, builtin=builtin)

    def list_items(self, itemtype: str | None = None, at_time=None) -> list:
        """All items existing at a time (default now), optionally of one type."""
        return redvypr_items.list_items(self._copy_metadata(), itemtype=itemtype, at_time=at_time)

    def get_items(self, address, at_time=None) -> dict:
        """The items ({role: item}) of a datastream at a time, see redvypr.items.get_items()."""
        return redvypr_items.get_items(self._copy_metadata(), address, at_time=at_time)

    def get_channel_slot(self, address, at_time=None):
        """(owner item, slot, slot spec) of a channel in the item tree of its device, see items.channel_slot()."""
        return redvypr_items.channel_slot(self._copy_metadata(), address, at_time=at_time)

    def get_item_history(self, ref: str) -> list:
        """All stored entries of an item."""
        return redvypr_items.get_item_history(self._copy_metadata(), ref)

    def load_metadata_library(self, path: str, progress=None) -> int:
        """
        Loads an item library (YAML file, SQLite file or directory) into the metadata; its
        entries carry the source 'library:<name>'. Loading the same library again adds nothing.
        progress: callback progress(text, done, total) (e.g. widgets.load_progress.LoadProgress);
        it may raise LoadCancelled: everything is read before the metadata change, so nothing is
        changed then. Returns the number of addresses in the library.
        """
        storage = redvypr_metadata_sources.load_metadata_library(path, type_paths=self.item_type_paths,
                                                             progress=progress, name=self.library_name(path))
        return self._add_library_storage(path, storage, progress)

    def _load_configured_libraries(self, paths: list, progress=None):
        """
        Loads the libraries of the configuration at the start, reported in the log (and to
        progress(text, done, total), e.g. a progress dialog).
        """
        for number, path in enumerate(paths, 1):
            what = f'item library {number}/{len(paths)} {path}'
            logger.info(f'Loading {what} ...')
            start = last = time.monotonic()

            def report(text, done=0, total=0):
                nonlocal last
                if total and time.monotonic() - last >= 1:
                    last = time.monotonic()
                    logger.info(f'  {done} / {total} files')
                if progress is not None:
                    progress(f'Library {number}/{len(paths)}: {text}', done, total)
            try:
                storage = redvypr_metadata_sources.load_metadata_library(
                    path, type_paths=self.item_type_paths, progress=report, name=self.library_name(path))
                self._remember_library(path, storage)
                redvypr.metadata.do_metadata({'_metadata': storage}, self.deviceinfo_all,
                                             auto_add_packetfilter=False)
                self.metadata_libraries.append(path)
                logger.info(f'Loaded {what}: {len(storage)} entries in {time.monotonic() - start:.1f} s')
                if self.library_duplicates_text():
                    logger.warning(self.library_duplicates_text())
            except Exception:
                self._library_failed(path)

    def _library_failed(self, path: str):
        logger.warning(f'could not load the item library {path}', exc_info=True)
        if path not in self.libraries_not_loaded and path not in self.metadata_libraries:
            self.libraries_not_loaded.append(path)

    # --- which library an entry belongs to ---
    def library_names(self, extra: str | None = None) -> dict:
        """{path: name in the source tags} of the loaded libraries (and of extra)."""
        libraries = list(self.metadata_libraries)
        if extra is not None and extra not in libraries:
            libraries.append(extra)
        return redvypr_metadata_sources.library_names(libraries)

    def library_name(self, path: str) -> str:
        return self.library_names(extra=path)[path]

    def library_label(self, path: str) -> str:
        """Name of a library to show: 'name' of its marker, else library_name()."""
        return redvypr_metadata_sources.library_info(path)[0] or self.library_name(path)

    def _without_saved_entries(self, storage: dict) -> dict:
        """
        A metadata storage without the library entries which are in the files of the loaded
        libraries exactly like this, also the ones made in this instance and saved since then.
        """
        unsaved = set(self.library_unsaved())
        out = dict(storage)
        for addr, (_kind, entries) in redvypr_metadata_sources.library_entries(storage).items():
            path, fingerprint = self._library_saved.get(addr, (None, None))
            if addr in unsaved or fingerprint is None or path not in self.metadata_libraries:
                continue
            out[addr] = [e for e in storage[addr] if not any(e is x for x in entries)]
        return out

    def _library_target_paths(self) -> dict:
        targets = {addr: path for addr, (path, _f) in self._library_saved.items()}
        targets.update(self._library_targets)
        return targets

    def set_library_target(self, address: str, path: str | None):
        """The library a new entry is saved into (None: by the rules of assign_library_entries())."""
        if path is None:
            self._library_targets.pop(address, None)
        else:
            self._library_targets[address] = path

    def library_duplicates(self) -> dict:
        """
        {address: [libraries]} of the entries that are in several loaded libraries (e.g. in a
        library and in a copy of it), in the order of loading. Changes of such an entry are
        saved into the first one, the others keep theirs.
        """
        found = {}
        for path in self.metadata_libraries:
            for addr in self._library_members.get(path, ()):
                found.setdefault(addr, []).append(path)
        return {addr: paths for addr, paths in found.items() if len(paths) > 1}

    def library_duplicates_text(self) -> str:
        """A warning about the entries in several libraries, '' without any."""
        groups = {}
        for paths in self.library_duplicates().values():
            groups[tuple(paths)] = groups.get(tuple(paths), 0) + 1
        return '; '.join(f'{n} entries are in {" and in ".join(paths)}: changes are saved into {paths[0]} only'
                         for paths, n in groups.items())

    def _own_entries(self, path: str, entries: list) -> list:
        """The entries of an address without those coming from other libraries only."""
        names = self.library_names(extra=path)
        own = f'library:{names[path]}'
        others = {f'library:{n}' for n in names.values()} - {own}
        out = []
        for e in entries:
            sources = {str(s).split(' (', 1)[0]
                       for s in redvypr_metadata_sources.sources_of(e.get('constraints'))}
            if own in sources or not sources & others:
                out.append(e)
        return out or list(entries)

    def _assign_entries(self, storage: dict, libraries: list, defaults=None, names=None) -> dict:
        """assign_library_entries(); an entry of several libraries goes to the first one."""
        assigned = redvypr_metadata_sources.assign_library_entries(
            storage, libraries, defaults, names=names, targets=self._library_target_paths())
        for addr, paths in self.library_duplicates().items():
            if addr in storage:
                for addresses in assigned.values():
                    if addr in addresses:
                        addresses.remove(addr)
                assigned.setdefault(paths[0], []).append(addr)
        return assigned

    def _library_content(self, path: str, storage: dict, assigned: dict, duplicates: dict) -> tuple:
        """
        (storage, addresses) to write into a library: the assigned ones; of the entries in
        several libraries the first one gets its own values and the changes, the others keep
        what their files hold.
        """
        addresses = set(assigned.get(path, []))
        here = [a for a, paths in duplicates.items() if path in paths and a in storage]
        if not here:
            return storage, addresses
        content = dict(storage)
        files = None
        for addr in here:
            if duplicates[addr][0] == path:
                content[addr] = self._own_entries(path, storage[addr])
            else:
                if files is None:
                    files = redvypr_metadata_sources.read_library_storage(path)
                if addr not in files:
                    continue
                content[addr] = files[addr]
            addresses.add(addr)
        return content, addresses

    def set_entries_library(self, addresses: list, path: str):
        """
        Assigns entries to another loaded library (saved there by save_metadata_libraries(),
        which removes them from the old one); see redvypr.item_copy.move_to_library().
        """
        tag = f'library:{self.library_name(path)}'
        others = {f'library:{n}' for n in self.library_names().values()}
        storage = self._copy_metadata()
        new = {}
        databases = self._libraries_of(addresses) | {path}
        for addr in addresses:
            entries = copy.deepcopy(storage.get(addr) or [])
            for e in entries:
                constraints = e.setdefault('constraints', {})
                sources = [str(s) for s in redvypr_metadata_sources.sources_of(constraints)
                           if str(s).split(' (', 1)[0] not in others]
                constraints['source'] = sources + [tag] if sources else tag
            new[addr] = entries
        for members in self._library_members.values():
            members.difference_update(new)
        for addr in new:
            self._library_targets[addr] = path
            self._library_saved[addr] = (path, None)        # not in the file yet
        datapacket = redvypr.data_packets.commandpacket(command='reply')
        datapacket['_metadata_remove'] = {addr: {'keys': [], 'mode': 'exact'} for addr in new}
        datapacket['_metadata'] = new
        self.redvyprqueue.put(datapacket)
        self.redvyprreplyqueue.get()
        self._library_touched.update(new)
        self._save_databases(databases)

    def _libraries_of(self, addresses) -> set:
        """The databases among the libraries these entries are in, or will be saved into."""
        databases = {p for p in self.metadata_libraries if redvypr_metadata_sources.is_database(p)}
        if not databases:
            return set()
        found = {a: self.library_of(a) for a in addresses}
        if None in found.values():
            assigned = self.entry_libraries()
            found = {a: path or assigned.get(a) for a, path in found.items()}
        return databases & set(found.values())

    def _save_databases(self, paths):
        """
        Saves libraries in databases, they are always up to date. If it is not possible the changes stay unsaved, like
        the ones of other libraries.
        """
        for path in paths:
            if path in self.metadata_libraries and redvypr_metadata_sources.is_database(path):
                try:
                    self.save_metadata_library(path)
                except Exception:
                    logger.warning(f'The changes are not saved into {path}', exc_info=True)

    def library_addresses(self, path: str) -> list:
        """The addresses in the files of a loaded library (as of the last loading or saving)."""
        return sorted(self._library_members.get(path, ()))

    def library_of(self, address: str) -> str | None:
        """The library an entry belongs to: loaded from, chosen or saved into; None if not known."""
        for path in self.metadata_libraries:      # in several: the first one
            if address in self._library_members.get(path, ()):
                return path
        entries = self.deviceinfo_all.get('metadata', {}).get(address) or []
        owner = redvypr_metadata_sources.library_owner([e for e in list(entries) if isinstance(e, dict)])
        if owner is not None:
            return next((p for p, n in self.library_names().items() if n == owner), None)
        return self._library_target_paths().get(address)

    def entry_libraries(self) -> dict:
        """{address: library} of all items, item types and calibrations (where they are saved)."""
        assigned = self._assign_entries(self._copy_metadata(), self.metadata_libraries,
                                        self.library_default_files())
        return {addr: path for path, addrs in assigned.items() for addr in addrs}

    def default_library(self, itemtype: str) -> str | None:
        """The library a new item of this type goes into (None without libraries)."""
        if not self.metadata_libraries:
            return None
        probe = redvypr_items.item_address(itemtype or 'item', '__new__')
        storage = self._copy_metadata()
        storage[probe] = [{'key': 'name', 'value': '', 'constraints': {}}]
        assigned = redvypr_metadata_sources.assign_library_entries(
            storage, self.metadata_libraries, self.library_default_files(), targets=self._library_target_paths())
        return next((path for path, addrs in assigned.items() if probe in addrs), self.metadata_libraries[0])

    def _remember_library(self, path: str, storage: dict, addresses=None):
        """The entries of these addresses (default all) of a storage are now in the file path."""
        order = {p: n for n, p in enumerate(self.metadata_libraries)}
        for addr, (_kind, entries) in redvypr_metadata_sources.library_entries(storage).items():
            if addresses is None or addr in addresses:
                self._library_members.setdefault(path, set()).add(addr)
                saved = self._library_saved.get(addr)
                if saved and order.get(saved[0], len(order)) < order.get(path, len(order)):
                    continue        # also in an earlier library, which counts
                self._library_saved[addr] = (path, redvypr_metadata_sources.entries_fingerprint(entries))
                self._library_touched.add(addr)

    def _forget_library(self, path: str):
        """Drops the remembered state of a library (before it is remembered again)."""
        self._library_members.pop(path, None)
        for addr in [a for a, (p, _f) in self._library_saved.items() if p == path]:
            del self._library_saved[addr]
            self._library_touched.add(addr)

    def library_unsaved(self) -> list:
        """
        Addresses of items, item types and calibrations differing from the loaded libraries
        (new, changed or removed), sorted. Empty without a library. Only the addresses changed
        since the last call are compared.
        """
        touched = list(self._library_touched)
        self._library_touched.difference_update(touched)
        storage = self.deviceinfo_all.get('metadata', {})
        duplicates = self.library_duplicates() if touched else {}
        for addr in touched:
            saved = self._library_saved.get(addr)
            try:
                entries = list(storage.get(addr) or [])
                if addr in duplicates:
                    entries = self._own_entries(duplicates[addr][0], entries)
                found = redvypr_metadata_sources.library_entries({addr: entries}).get(addr)
                current = redvypr_metadata_sources.entries_fingerprint(found[1]) if found else None
            except RuntimeError:        # changed while reading: next time
                self._library_touched.add(addr)
                continue
            if current == (saved[1] if saved else None):
                self._library_unsaved.discard(addr)
            else:
                self._library_unsaved.add(addr)
        if not self.metadata_libraries:
            return []
        made_for = [redvypr_metadata_sources.library_itemtypes(path) for path in self.metadata_libraries]
        if None in made_for:
            return sorted(self._library_unsaved)
        # Only libraries for certain item types: other new entries stay in the configuration
        types = {t for some in made_for for t in some}
        return sorted(a for a in self._library_unsaved if a in self._library_saved
                      or (redvypr_items.parse_item_address(a) or ('',))[0] in types)

    def library_state(self, storage: dict | None = None) -> dict:
        """
        {library path: (number of addresses saved into it, of these unsaved, including the
        ones removed from it)}.
        """
        storage = self._copy_metadata() if storage is None else storage
        libraries = list(self.metadata_libraries)
        unsaved = set(self.library_unsaved())
        assigned = self._assign_entries(storage, libraries)
        out = {}
        for path in libraries:
            addresses = set(assigned.get(path, []))
            removed = {a for a in unsaved if a not in storage and self._library_saved.get(a, (None,))[0] == path}
            out[path] = (len(addresses), len(unsaved & (addresses | removed)))
        return out

    def _add_library_storage(self, path: str, storage: dict, progress=None) -> int:
        # the state of the file, taken from the file itself (not from the merged metadata)
        self._remember_library(path, storage)
        if progress is not None:
            progress('Adding to the metadata', 0, 0)
        datapacket = redvypr.data_packets.commandpacket(command='reply')
        datapacket['_metadata'] = storage
        self.redvyprqueue.put(datapacket)
        self.redvyprreplyqueue.get()
        if path not in self.metadata_libraries:
            self.metadata_libraries.append(path)
        if path in self.libraries_not_loaded:
            self.libraries_not_loaded.remove(path)
        if self.library_duplicates_text():
            logger.warning(self.library_duplicates_text())
        return len(storage)

    def save_metadata_library(self, path: str | None = None) -> int:
        """
        Writes the items and calibrations belonging to a library file (default: the
        first loaded one): those loaded from it and the new ones assigned to it
        (redvypr.metadata_sources.assign_library_entries()). A file not loaded yet
        ("save as") gets the new ones and is added to the libraries.
        Returns the number of addresses written.
        """
        if path is None:
            if not self.metadata_libraries:
                raise ValueError('no item library loaded, give a file name')
            path = self.metadata_libraries[0]
        storage = self._copy_metadata()
        libraries = list(self.metadata_libraries)
        if path not in libraries:
            libraries.insert(0, path)      # save as: the new entries go here
        assigned = self._assign_entries(storage, libraries, names=self.library_names(extra=path))
        content, addresses = self._library_content(path, storage, assigned, self.library_duplicates())
        n = redvypr_metadata_sources.save_metadata_library(path, content, addresses=addresses)
        self._forget_library(path)
        self._remember_library(path, content, addresses=addresses)
        if path not in self.metadata_libraries:
            self.metadata_libraries.append(path)
        self.saved_signal.emit()
        return n

    def item_type_search_paths(self) -> list:
        """
        Where definitions of unknown item types are searched: item_type_paths (with
        subdirectories), then next to the libraries (metadata_sources.type_search_paths()).
        """
        paths = list(self.item_type_paths)
        for lib in self.metadata_libraries:
            for p in redvypr_metadata_sources.type_search_paths(lib):
                if p not in paths:
                    paths.append(p)
        return paths

    def resolve_item_types(self) -> list:
        """
        Registers the item types defined in the metadata and searches the definitions of
        the types of the items not known yet (redvypr.item_types.resolve_types()).
        Returns the names registered.
        """
        import redvypr.item_types as ritem_types
        storage = self._copy_metadata()
        names = ritem_types.register_from_storage(storage)
        return names + ritem_types.resolve_types(storage, self.item_type_search_paths())

    def item_type_files(self) -> list:
        """
        Files where item type definitions can be saved: the files the known definitions
        come from, YAML files with a section item_types in the search paths, and the
        loaded libraries holding types. Sorted, without duplicates.
        """
        import redvypr.item_types as ritem_types
        files = set(p for n, p in ritem_types.TYPE_SOURCES.items() if p and n in ritem_types.DATA_TYPES)
        for f in ritem_types.type_files(self.item_type_search_paths()):
            if ritem_types.definitions_in_file(f):
                files.add(f)
        for lib in self.metadata_libraries:
            if not redvypr_metadata_sources.is_sqlite_library(lib) and os.path.isfile(lib):
                if ritem_types.definitions_in_file(os.path.abspath(lib)):
                    files.add(lib)
        return sorted(os.path.abspath(f) for f in files)

    def save_item_type(self, defn, path: str, valid_from=None) -> str:
        """
        Saves an item type definition (redvypr.item_types.TypeDefinition) into a file
        (new values from valid_from, default now; other contents of the file stay) and
        registers it. A loaded library is loaded again, so the metadata of this instance
        has the new definition as well. Returns the path.
        """
        import redvypr.item_types as ritem_types
        # check first: the model must be buildable
        base = ritem_types._python_type(defn.name) or (
            redvypr_items.ITEM_TYPES.get(defn.base) if defn.base else None) or redvypr_items.Item
        ritem_types.build_model(defn, base)
        ritem_types.write_definition(path, defn, valid_from=valid_from)
        ritem_types.register_definitions({defn.name: defn}, sources={defn.name: os.path.abspath(path)})
        loaded = [lib for lib in self.metadata_libraries if os.path.abspath(lib) == os.path.abspath(path)]
        if loaded:
            self.load_metadata_library(loaded[0])
        return path

    def item_attachments_folder(self, item=None, library: str | None = None) -> str:
        """
        Folder of the attachments of an item (or of the items of a library): configured; else
        the folder of the inventory of its library (metadata_sources.find_attachments_folder()).
        Without item and library, or if that library names no inventory: the folder of the
        first library naming one, else the existing folder 'attachments' inside the first
        library (a directory) or beside it, else beside it. An item without files there, but with
        files in the folder 'attachments' inside or beside its own library, has that one.
        """
        if self.item_attachments_path:
            return os.path.abspath(self.item_attachments_path)
        folder = self._item_attachments_folder(item, library)
        own = self.library_of(item.address) if item is not None and library is None else None
        if own is None or redvypr_metadata_sources.inventory_id(own) is not None:
            return folder
        name = redvypr_metadata_sources.ATTACHMENTS_FOLDER
        for other in (os.path.join(os.path.abspath(own), name), os.path.join(os.path.dirname(os.path.abspath(own)), name)):
            if os.path.isdir(os.path.join(other, item.itemtype, item.id)) and \
                    not os.path.isdir(os.path.join(folder, item.itemtype, item.id)):
                return other
        return folder

    def _item_attachments_folder(self, item=None, library: str | None = None) -> str:
        library = self._attachments_library(item, library)
        found = self._inventory_attachments(library)[0]
        if found:
            return found
        name = redvypr_metadata_sources.ATTACHMENTS_FOLDER
        first = library or (self.metadata_libraries[0] if self.metadata_libraries else None)
        if first is None:
            return os.path.join(os.getcwd(), name)
        first = os.path.abspath(first)
        inside = os.path.join(first, name)
        if os.path.isdir(inside):
            return inside
        return os.path.join(os.path.dirname(first), name)

    def _attachments_library(self, item=None, library: str | None = None) -> str | None:
        """The library deciding about the attachments: the given one or that of the item, if
        it names an inventory."""
        if library is None and item is not None:
            library = self.library_of(item.address) or self.default_library(item.itemtype)
        if library is not None and redvypr_metadata_sources.inventory_id(library) is None:
            return None
        return library

    def _inventory_attachments(self, library: str | None = None) -> tuple:
        """(folder, problem) of the library, default the first naming an inventory; (None, None)
        without one."""
        for library in ([library] if library else self.metadata_libraries):
            inventory = redvypr_metadata_sources.inventory_id(library)
            if inventory is None:
                continue
            try:
                folder = redvypr_metadata_sources.find_attachments_folder(library, inventory)
            except ValueError as e:
                return None, str(e)
            if folder:
                return folder, None
            return None, (f'no folder with the attachments of the inventory {inventory} found near {library} '
                          f'(file {redvypr_metadata_sources.ATTACHMENTS_MARKER}); is its repository cloned?')
        return None, None

    def item_attachments_problem(self, item=None, library: str | None = None) -> str | None:
        """Why no file should be attached now (the folder of the inventory is missing), else None."""
        if self.item_attachments_path:
            return None
        return self._inventory_attachments(self._attachments_library(item, library))[1]

    def item_attachments_folders(self) -> list:
        """[(folder, problem or None)] of the loaded libraries, every folder once."""
        out = []
        for library in self.metadata_libraries or [None]:
            entry = (self.item_attachments_folder(library=library), self.item_attachments_problem(library=library))
            if entry not in out:
                out.append(entry)
        return out

    def item_git_paths(self) -> list:
        """
        The files and directories of the items that belong into git: the item libraries, the
        attachment folder, the files of the item types defined as data and the default files
        of new entries (e.g. calibrations.yaml). See redvypr.item_git.
        """
        import redvypr.item_types as ritem_types
        # data do not belong into git
        paths = [os.path.abspath(p) for p in self.metadata_libraries if not redvypr_metadata_sources.is_database(p)]
        paths += [folder for folder, _problem in self.item_attachments_folders()]
        for name, src in ritem_types.TYPE_SOURCES.items():
            if src and name in ritem_types.DATA_TYPES:
                paths.append(os.path.abspath(src))
        paths += [os.path.abspath(p) for p in self.library_default_files().values()]
        out = []
        for p in paths:
            if p not in out:
                out.append(p)
        return out

    def item_git_status(self, prefer=None) -> dict:
        """
        {repository root: (backend, [FileChange])}: the changes of the item files
        (item_git_paths()) per git repository; files outside repositories are left out.
        """
        import redvypr.item_git as ritem_git
        out = {}
        for root, (backend, paths) in ritem_git.group_by_repo(self.item_git_paths(), prefer=prefer).items():
            out[root] = (backend, backend.status(paths))
        return out

    def _save_before_git(self, progress=None):
        """Saves the libraries; a Cancel of the progress dialog does not stop the writing."""
        def show(*args):
            try:
                progress(*args)
            except redvypr_metadata_sources.LoadCancelled:
                pass
        self.save_metadata_libraries(progress=None if progress is None else show)

    def item_git_commit(self, message: str, prefer=None, progress=None) -> dict:
        """
        Saves the item libraries and commits the changes of the item files in every git
        repository they are in. Returns {repository root: commit id or None (nothing to commit)}.
        """
        import redvypr.item_git as ritem_git
        self._save_before_git(progress)
        out = {}
        for root, (backend, paths) in ritem_git.group_by_repo(self.item_git_paths(), prefer=prefer).items():
            out[root] = backend.commit(paths, message)
        return out

    def create_metadata_library(self, path: str, itemtypes=None, name: str | None = None,
                                description: str | None = None) -> str:
        """
        Creates an empty library (YAML file, or a folder without a suffix) and loads it. itemtypes:
        only new items of these types are saved into it. FileExistsError if it exists already.
        Returns its path.
        """
        path = os.path.abspath(path)
        redvypr_metadata_sources.create_metadata_library(path, itemtypes=itemtypes, name=name, description=description)
        self.load_metadata_library(path)
        return path

    def move_metadata_library(self, path: str, new_path: str):
        """
        Uses new_path, a copy of the loaded library path with the same content, instead of it from now on. Nothing is
        read or written. The entries get the name of the copy as their source if it has another one.
        """
        if path not in self.metadata_libraries:
            raise ValueError(f'the library {path} is not loaded')
        libraries = [new_path if p == path else p for p in self.metadata_libraries]
        old_names, names = self.library_names(), redvypr_metadata_sources.library_names(libraries)
        renamed = {f'library:{old_names[old]}': f'library:{names[new]}'
                   for old, new in zip(self.metadata_libraries, libraries) if old_names[old] != names[new]}
        self.metadata_libraries[:] = libraries
        if path in self._library_members:
            self._library_members[new_path] = self._library_members.pop(path)
        for address, (library, fingerprint) in list(self._library_saved.items()):
            if library == path:
                self._library_saved[address] = (new_path, fingerprint)
        for address, library in list(self._library_targets.items()):
            if library == path:
                self._library_targets[address] = new_path
        if not renamed:
            return
        changed = {}
        for address, entries in self._copy_metadata().items():
            different = False
            for entry in entries:
                sources = redvypr_metadata_sources.sources_of(entry.get('constraints'))
                new = [renamed.get(s, s) for s in sources]
                if new != sources:
                    entry['constraints']['source'] = new if len(new) > 1 else new[0]
                    different = True
            if different:
                changed[address] = entries
        if changed:
            datapacket = redvypr.data_packets.commandpacket(command='reply')
            datapacket['_metadata_remove'] = {a: {'keys': [], 'mode': 'exact'} for a in changed}
            datapacket['_metadata'] = changed
            self.redvyprqueue.put(datapacket)
            self.redvyprreplyqueue.get()

    def library_unsaved_of(self, path: str) -> list:
        """The addresses of a library which are changed, new or removed since it was saved."""
        return self.libraries_unsaved().get(path, [])

    def libraries_unsaved(self) -> dict:
        """
        {path: changed, new or removed addresses} of the libraries with changes. Entries no loaded library takes are at
        the file save_metadata_libraries() makes for them, or at '' if no file takes them (they are in the configuration).
        """
        unsaved = self.library_unsaved()
        if not unsaved:
            return {}
        storage = self._copy_metadata()
        assigned = self._assign_entries(storage, self.metadata_libraries, self.library_default_files())
        library = {a: path for path, addresses in assigned.items() for a in addresses}
        out = {}
        for address in unsaved:
            path = library.get(address) if address in storage else self._library_saved.get(address, (None,))[0]
            out.setdefault(path or '', []).append(address)
        return out

    def unload_metadata_library(self, path: str, discard: bool = False) -> int:
        """
        Takes a library and its entries out of the metadata of this instance, the file stays as it
        is. ValueError if it has changes which are not saved, unless discard. Entries which are in
        another loaded library as well stay as they are there. Returns the number of addresses
        removed.
        """
        if path not in self.metadata_libraries:
            raise ValueError(f'the library {path} is not loaded')
        unsaved = self.library_unsaved_of(path)
        if unsaved and not discard:
            raise ValueError(f'{len(unsaved)} changes of {self.library_label(path)} are not saved')
        storage = self._copy_metadata()
        assigned = self._assign_entries(storage, self.metadata_libraries).get(path, [])
        members = set(self._library_members.get(path, ()))
        addresses = {a for a in members | set(assigned) if a in storage}
        others, files = {}, {}
        for addr, paths in self.library_duplicates().items():
            if path not in paths:
                continue
            other = next(p for p in paths if p != path)
            # The values of its file (this library may have replaced them in the metadata) ...
            if other not in files:
                files[other] = redvypr_metadata_sources.load_metadata_library(
                    other, type_paths=self.item_type_paths, name=self.library_name(other))
            entries = files[other].get(addr, [])
            if paths[0] != path:        # ... and the changes made here, which belong to it
                changes = [copy.deepcopy(e) for e in storage.get(addr, [])
                           if not redvypr_metadata_sources.sources_of(e.get('constraints'))]
                if changes:
                    merged = {addr: entries}
                    redvypr.metadata.add_metadata_to_entries({addr: changes}, merged)
                    entries = merged[addr]
            if entries:
                others[addr] = (other, entries)
        self.metadata_libraries.remove(path)
        self._forget_library(path)
        for addr in [a for a, p in self._library_targets.items() if p == path]:
            del self._library_targets[addr]
        for addr, (other, entries) in others.items():
            if addr not in self._library_saved:
                self._remember_library(other, {addr: entries})
        if addresses:
            datapacket = redvypr.data_packets.commandpacket(command='reply')
            datapacket['_metadata_remove'] = {a: {'keys': [], 'mode': 'exact'} for a in addresses}
            datapacket['_metadata'] = {a: entries for a, (_other, entries) in others.items()}
            self.redvyprqueue.put(datapacket)
            self.redvyprreplyqueue.get()
        self._library_touched.update(addresses)
        return len(addresses - set(others))

    def reload_metadata_library(self, path: str, progress=None) -> int:
        """
        Loads a library again after its files changed (e.g. a git pull): the library is read
        first (progress, LoadCancelled: nothing changed), then the entries loaded from it are
        removed from the metadata and the new ones added, so entries deleted in the files are
        gone as well. Entries of this instance not saved yet are lost: save the libraries first.
        Returns the number of addresses loaded.
        """
        storage = redvypr_metadata_sources.load_metadata_library(path, type_paths=self.item_type_paths,
                                                             progress=progress, name=self.library_name(path))
        if progress is not None:
            progress('Replacing the old entries', 0, 0)
        name = self.library_name(path)
        remove = {}
        for addr, (_kind, entries) in redvypr_metadata_sources.library_entries(self._copy_metadata()).items():
            if redvypr_metadata_sources.library_owner(entries) == name:
                remove[addr] = {'keys': [], 'mode': 'exact'}
        self._forget_library(path)
        if remove:
            datapacket = redvypr.data_packets.commandpacket(command='reply')
            datapacket['_metadata_remove'] = remove
            self.redvyprqueue.put(datapacket)
            self.redvyprreplyqueue.get()
        return self._add_library_storage(path, storage, progress)

    def item_git_fetch(self, ask_credentials=None, prefer=None, monitor=None) -> dict:
        """
        Fetches every git repository of the item files. Changes neither files nor libraries,
        so it may run in another thread. monitor: redvypr.item_git.Monitor.
        Returns {repository root: None or the GitError}.
        """
        return self._item_git_network(lambda b: b.fetch(ask_credentials), prefer, monitor)

    def _item_git_network(self, func, prefer, monitor) -> dict:
        import redvypr.item_git as ritem_git
        out = {}
        for root, (backend, _paths) in ritem_git.group_by_repo(self.item_git_paths(), prefer=prefer).items():
            backend.monitor = monitor
            if monitor is not None:
                monitor.report(f'--- {os.path.basename(root)} ({backend.name}): {backend.remote_url() or "no remote"}')
            try:
                if monitor is not None and monitor.cancelled:
                    raise ritem_git.GitError('cancelled')
                out[root] = func(backend)
            except ritem_git.GitError as e:
                out[root] = e
            finally:
                backend.monitor = None
        return out

    def item_git_pull(self, ask_credentials=None, prefer=None, progress=None, fetched=None) -> dict:
        """
        Saves the libraries, then pulls every git repository of the item files
        (redvypr.item_git: needs committed files) and loads the libraries in a repository
        again if it changed. Returns {repository root: SyncResult or the GitError}.
        """
        import redvypr.item_git as ritem_git
        self._save_before_git(progress)
        out = {}
        for root, (backend, _paths) in ritem_git.group_by_repo(self.item_git_paths(), prefer=prefer).items():
            if fetched is not None and isinstance(fetched.get(root), Exception):
                out[root] = fetched[root]
                continue
            try:
                res = backend.pull(ask_credentials=ask_credentials, fetch=fetched is None)
            except ritem_git.GitError as e:
                out[root] = e
                continue
            out[root] = res
            if res.changed:
                for lib in list(self.metadata_libraries):
                    if ritem_git.find_repo(lib) == root:
                        self.reload_metadata_library(lib, progress=progress)
        return out

    def item_git_push(self, ask_credentials=None, prefer=None, monitor=None) -> dict:
        """
        Pushes every git repository of the item files (may run in another thread).
        Returns {repository root: SyncResult or the GitError}.
        """
        return self._item_git_network(lambda b: b.push(ask_credentials=ask_credentials), prefer, monitor)

    def item_git_export_bundle(self, root: str, path: str, prefer=None) -> str:
        """
        Saves the libraries and writes the branch of the repository root (with the item files)
        into a bundle file for a computer without network (redvypr.item_git). Returns the path.
        """
        import redvypr.item_git as ritem_git
        self.save_metadata_libraries()
        backend = ritem_git.backend_for(root, prefer=prefer)
        if backend is None:
            raise ritem_git.GitError(f'{root} is not a git repository')
        libs = [lib for lib in self.metadata_libraries if ritem_git.find_repo(lib) == backend.root]
        return backend.create_bundle(path, libraries=libs)

    def item_git_import_bundle(self, root: str, path: str, prefer=None, progress=None):
        """
        Brings the commits of a bundle into the repository root like a pull (needs committed
        files) and loads its libraries again if it changed. Returns the SyncResult.
        """
        import redvypr.item_git as ritem_git
        self._save_before_git(progress)
        backend = ritem_git.backend_for(root, prefer=prefer)
        if backend is None:
            raise ritem_git.GitError(f'{root} is not a git repository')
        res = backend.import_bundle(path)
        if res.changed:
            for lib in list(self.metadata_libraries):
                if ritem_git.find_repo(lib) == backend.root:
                    self.reload_metadata_library(lib, progress=progress)
        return res

    def item_git_clone_bundle(self, path: str, target: str, remote_url=None, prefer=None, progress=None) -> list:
        """
        A new repository in target from a bundle (field computer); its libraries (YAML files and
        library directories directly in it) are loaded. Returns the paths of the libraries.
        """
        import redvypr.item_git as ritem_git
        backend = ritem_git.clone_bundle(path, target, remote_url=remote_url, prefer=prefer)
        # the libraries in the order of the computer the bundle came from (new items go into the
        # first library of their kind), then the others found in the repository
        named = ritem_git.read_bundle_info(path).get('libraries', '')
        libs = [os.path.join(backend.root, *p.strip().split('/')) for p in named.split(',') if p.strip()]
        return self.load_libraries_of(backend.root, [p for p in libs if os.path.exists(p)], progress=progress)

    def load_libraries_of(self, folder: str, first=(), progress=None) -> list:
        """Loads the libraries of a repository: the ones in first and libraries_in() its folder."""
        libs = list(first)
        for p in redvypr_metadata_sources.libraries_in(folder):
            if os.path.normcase(p) not in [os.path.normcase(x) for x in libs]:
                libs.append(p)
        for lib in libs:
            self.load_metadata_library(lib, progress=progress)
        return libs

    def library_default_files(self) -> dict:
        """
        {kind: path} of the files for new entries of a kind no library holds yet, next to the
        first YAML library (redvypr.metadata_sources.DEFAULT_LIBRARY_FILES, e.g. calibrations.yaml).
        """
        yaml_libs = [p for p in self.metadata_libraries if not redvypr_metadata_sources.is_sqlite_library(p)
                     and not redvypr_metadata_sources.is_directory_library(p)
                     and redvypr_metadata_sources.library_itemtypes(p) is None]
        if not yaml_libs:
            return {}
        folder = os.path.dirname(os.path.abspath(yaml_libs[0]))
        return {kind: os.path.join(folder, name)
                for kind, name in redvypr_metadata_sources.DEFAULT_LIBRARY_FILES.items()}

    def save_metadata_libraries(self, progress=None) -> dict:
        """
        Saves every loaded library file (save_metadata_library()); new entries of a kind no library
        holds yet go into its default file (library_default_files(), e.g. calibrations.yaml next
        to the first library; an existing file is loaded first, so its contents stay).
        progress: callable(text, done, total). The numbers of files written and removed per
        library are in self.last_save ({path: {'written': n, 'removed': n}}).
        Returns {path: number of addresses}.
        """
        if progress is not None:
            progress('Collecting the entries', 0, 0)
        defaults = self.library_default_files()
        storage = self._copy_metadata()
        assigned = self._assign_entries(storage, self.metadata_libraries, defaults)
        for path, addrs in assigned.items():
            if addrs and path not in self.metadata_libraries:
                if os.path.exists(path):
                    self.load_metadata_library(path)
                else:
                    self.metadata_libraries.append(path)
        storage = self._copy_metadata()
        assigned = self._assign_entries(storage, self.metadata_libraries, defaults)
        duplicates = self.library_duplicates()      # before the libraries are forgotten one by one
        saved = {}
        self.last_save = {}
        for path in list(self.metadata_libraries):
            self.last_save[path] = {}
            content, addresses = self._library_content(path, storage, assigned, duplicates)
            saved[path] = redvypr_metadata_sources.save_metadata_library(path, content, addresses=addresses,
                                                                     progress=progress, stats=self.last_save[path])
            self._forget_library(path)
            self._remember_library(path, content, addresses=addresses)
        self.saved_signal.emit()
        return saved

    def _reader_metadata_sources(self):
        """Further metadata of the database readers: this instance with its item libraries."""
        return [('instance', self._copy_metadata())]

    def set_metadata_from_dict(self, metadata: dict) -> None:
        """
        Adds metadata of several addresses, e.g. from a configuration.

        Parameters
        ----------
        metadata : dict
            Storage format {address: [entries]} (as saved by save_config(), with
            history and constraints) or simple format {address: {key: value}}.
        """
        funcname = f"{__name__}.set_metadata_from_dict():"
        if not metadata:
            return
        datapacket = redvypr.data_packets.commandpacket(command='reply')
        datapacket['_metadata'] = redvypr.metadata.normalize_metadata(metadata, hostinfo=self.hostinfo)
        self.redvyprqueue.put(datapacket)
        self.redvyprreplyqueue.get()
        logger.debug(f"{funcname} {len(datapacket['_metadata'])} addresses sent")

    def get_metadata_commandpacket(self, device=''):
        funcname = __name__ + 'get_metadata_commandpacket():'
        logger.debug(funcname)
        deviceinfo_all = self.get_deviceinfo()
        compacket = data_packets.commandpacket('info', host=self.hostinfo, devicename=device, packetid='metadata')
        compacket['deviceinfo_all'] = copy.deepcopy(deviceinfo_all)
        tread = time.time()
        redvypr_packet_statistic.treat_datadict(compacket, '', self.hostinfo, 0, tread,
                                                'distribute_data')
        return compacket

    def rem_metadata(self, address: str | RedvyprAddress, metadata_keys: list | None = None, constraint_entries: list | None = None, mode="exact", values: list | None = None):
        """
        Removes metadata with their history, or only certain entries of it (constraint_entries, values). An
        entry before a removed one keeps its end, it does not become valid again.

        Parameters
        ----------
        address
        metadata_keys: the keys to remove, None or an empty list: all entries of the address
        constraint_entries: only entries which have all constraints of one of these dictionaries, e.g.
            [{'valid_from': '2026-05-01T00:00:00Z'}]; None as value: the entry does not have the constraint
        mode: "exact": only this address, "matches": all stored addresses which match it
        values: only entries with one of these values
        """
        funcname = __name__ + '.rem_metadata():'
        logger.debug(funcname)
        # wrong times are an error here, not in the distribution thread
        constraint_entries = [{k: redvypr_metadata.to_isotime(v) if k in redvypr_metadata.TIME_KEYS else v
                               for k, v in c.items()} for c in constraint_entries or []]
        address_str = str(address)
        if address_str not in self.deviceinfo_all.get('metadata', {}):      # not written like the stored one
            address_str = str(redvypr.RedvyprAddress(address))
        datapacket = redvypr.data_packets.commandpacket(command='reply') # Arbitrary
        datapacket['_metadata_remove'] = {}
        datapacket['_metadata_remove'][address_str] = {'keys':metadata_keys,'constraints':constraint_entries,'mode':mode,
                                                       'values': values}
        self.redvyprqueue.put(datapacket)
        # Wait for the response
        data = self.redvyprreplyqueue.get()
        logger.debug(funcname + 'Metadata remove sent')

    #
    # Refurbished metadata api
    #
    def add_metadata(
            self,
            address: str | RedvyprAddress,
            metadata: dict,
            constraints: dict | None = None,
            valid_from: datetime.datetime | str | None = None,
            valid_until: datetime.datetime | str | None = None,
            persistent: bool = False
    ) -> None:
        """
        Adds metadata to a specific address with optional context or time constraints.

        Parameters
        ----------
        address : str or RedvyprAddress
            The target network address or pattern to attach the metadata to.
        metadata : dict
            A dictionary of key-value pairs representing the metadata to add.
        constraints : dict, optional
            Logical context conditions (e.g., ``{'protocol': 'HTTP'}``) that must
            be met for this metadata to be considered active.
        valid_from : datetime.datetime or str, optional
            The UTC starting timestamp for the metadata validity. If None, it
            defaults to the host instance startup time (`self.hostinfo.tstart`).
        valid_until : datetime.datetime or str, optional
            The UTC ending timestamp for the metadata validity. If None, the
            metadata remains valid indefinitely until explicitly overwritten or removed.
        persistent : bool, default False
            Marks the entries as persistent (e.g. the location or the user of a host): they are
            found without the filters naming the run and the address of the host that wrote them
            (uuid, addr), so they apply to the data after a restart too; the host name, the device
            and the channel stay filters. See redvypr.metadata.scope_address() for the address of
            a datastream, its device, its host or all data.

        Returns
        -------
        None

        Notes
        -----
        This method flattens the metadata dictionary into a standardized list of
        independent key-value-constraint objects before transmitting them to the
        backend queue. This prevents state conflicts and ensures chronological mapping.
        """
        funcname = f"{__name__}.add_metadata():"
        logger.debug(funcname)


        if persistent:
            constraints = dict(constraints or {}, persistent=True)
        metadata_dict = redvypr_metadata.create_metadata_dict(address=address,
                                              metadata=metadata,
                                              constraints=constraints,
                                              valid_from=valid_from,
                                              valid_until=valid_until,
                                              hostinfo=self.hostinfo)

        datapacket = redvypr.data_packets.commandpacket(command='reply')
        datapacket['_metadata'] = metadata_dict

        # 3. Transmit packet
        #print(f"Adding metadata:{datapacket}")
        self.redvyprqueue.put(datapacket)
        data = self.redvyprreplyqueue.get()
        logger.debug(f"{funcname} Metadata sent successfully")

    def get_known_devices(self):
        """ List all known devices that can be loaded by redvypr
        
        Returns:
        --------
        list
            A list of known devices
        """
        funcname = self.__class__.__name__ + '.get_known_devices():'
        logger.debug(funcname)
        devices = []
        for d in self.redvypr_device_scan.redvypr_devices_flat:
            devices.append(d['name'])

        return devices

    def rem_device(self,device):
        """
        Removes a device, after the removal a signal for device change is sent
        Args:
            device: redvypr_device

        Returns:

        """
        funcname = self.__class__.__name__ + '.rem_device():'
        logger.debug(funcname +'Removing device:{}'.format(device.name))
        FLAG_REMOVED = False
        # Search for the device in sendict
        for sendict in self.devices:
            if(sendict['device'] == device):
                #print('Sendict',sendict)
                if (sendict['device'].thread == None):
                    logger.debug(funcname + 'Thread is not running, doing nothing')
                    pass
                elif (sendict['device'].thread_running()):
                    logger.debug(funcname + 'Sending stop command')
                    device.thread_stop()

                device.stop_and_cleanup()
                self.devices.remove(sendict)
                FLAG_REMOVED = True
                self.device_removed.emit()
                device_changed_dict = {'type':'device_removed','device':device.name,'uuid':device.uuid}
                self.redvyprqueue.put(device_changed_dict)
                break

        return FLAG_REMOVED


class _ConfigLoader(yaml.SafeLoader):
    """Safe loader which also reads tuples (dashboards saved them into configurations)."""


_ConfigLoader.add_constructor('tag:yaml.org,2002:python/tuple',
                              lambda loader, node: loader.construct_sequence(node))


def load_config_file(fname):
    funcname = __name__ + '.load_config_file()'
    fname = redvypr_project.config_file(fname)
    if (os.path.exists(fname)):
        try:
            with open(fname) as fconfig:
                config_tmp = yaml.load(fconfig, Loader=_ConfigLoader)
        except Exception:
            logger.warning(funcname + f'Could not load the yaml file {fname}', exc_info=True)
            return None

        config_tmp = redvypr.RedvyprConfig(**redvypr_project.read(config_tmp, fname))
        return config_tmp
    else:
        logger.warning(funcname + 'Yaml file: ' + str(fname) + ' does not exist!')
        return None


def merge_metadata(metadata, metadata_new):
    """
    Merges the metadata of two configurations {address: {key: value}} or {address: [entries]},
    returns a new dictionary. For the same key of an address metadata_new is used.
    """
    result = dict(metadata or {})
    for address, new in (metadata_new or {}).items():
        old = result.get(address)
        if old is None:
            result[address] = new
        elif isinstance(old, dict) and isinstance(new, dict):
            result[address] = {**old, **new}
        else:  # at least one has the storage format
            result.pop(address)
            for md in (old, new):
                for addr_entries, entries in redvypr.metadata.normalize_metadata({address: md}).items():
                    result[addr_entries] = list(result.get(addr_entries, [])) + entries
    return result


def merge_configuration(redvypr_config=None):
    """
    Merges a list of configurations. Devices, paths, data sources, metadata and libraries of all
    configurations are used; for other settings the last configuration that defines them.
    :param redvypr_config:
    :return:
    """
    funcname = "merge_configuration():"
    parsed_devices = []
    logger.debug(funcname)

    if (redvypr_config is not None):
        logger.debug(funcname + 'Configuration: ' + str(redvypr_config))
        if (type(redvypr_config) == str):
            redvypr_config = [redvypr_config]
    else:
        return False

    config_tmp = redvypr.RedvyprConfig()
    devices_all = []
    devicepath_all = []
    datasources_all = {}
    settings = {}
    for iconf, configraw in enumerate(redvypr_config):
        #print('Configraw',configraw)
        #print('iconf', iconf,type(configraw))
        if isinstance(configraw, redvypr.RedvyprConfig):
            logger.info(funcname + ' Found redvypr config')
            config_tmp = configraw
        elif (type(configraw) == str):
            logger.info(funcname + 'Opening yaml file: ' + str(configraw))
            config_tmp = load_config_file(configraw)
            if not(config_tmp): # If None, dont care
                continue
        elif (type(configraw) == dict):
            logger.debug(funcname + 'Opening dictionary')
            config_tmp = redvypr.RedvyprConfig(**configraw)
        else:
            logger.warning(funcname + 'Unknown type of configuration {:s}'.format(type(configraw)))
            continue

        # Merge the configuration into one big dictionary
        devices_all.extend(config_tmp.devices)
        devicepath_all.extend(config_tmp.devicepaths)
        for datasource in config_tmp.datasources:   # by name, a later one replaces an earlier one
            datasources_all[datasource.name] = datasource
        for key in config_tmp.model_fields_set - {'devices', 'devicepaths', 'datasources'}:
            value = getattr(config_tmp, key)
            if value is None:
                continue
            if key == 'metadata':
                value = merge_metadata(settings.get(key), value)
            elif key in ('metadata_libraries', 'item_type_paths'):
                old = settings.get(key, [])
                value = old + [v for v in value if v not in old]
            settings[key] = value
    config_tmp2 = redvypr.RedvyprConfig(devices=devices_all, devicepaths=devicepath_all,
                                        datasources=list(datasources_all.values()))
    config = config_tmp2.model_copy(update=settings)
    #print(f'Merged config:{config}')
    return config
