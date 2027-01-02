import ast
import os
import re
import logging
import sys
from PyQt6 import QtWidgets, QtCore, QtGui
import multiprocessing
import argparse
import getpass
import signal
import socket
import uuid
# Import redvypr specific stuff
import redvypr
from redvypr.gui_config import THEMES
import redvypr.files as files
from redvypr import merge_configuration
from redvypr import item_git
from redvypr import project
from redvypr.redvypr import merge_metadata
from redvypr.redvypr_main_widget import redvyprMainWidget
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
logger = logging.getLogger('redvypr.base.redvypr_main')
logger.setLevel(logging.INFO)


redvypr_icon_v02_ascii=r"""
                                        .                       
                                       ..                       
        ..                            .,'                       
         ''.                         .,,,.                      
          ',,'.                     .,,,,.                      
           .,,,,..    .'''..........,,,,,,                      
            .,,,,,,..',,,,,,,,,,,,,,,,,,,,.                     
             .,,,,,,,,,,,,,,,,,,,,,,,,,,,,'                     
              ',,,,,,,,,,,,,,,,,,,,,,,,,,,,.  ..                
              .,,,,,,,,,,,,,,,,,,,,,,,,,,,,,'. dW0              
               ',,,,,,,,,,,,,,,,,,,,,,,,,,,,,,. :W.x:           
               .,,,,,,,'....',,,,,,,,,,,,,,,,,,'.. KM:          
               .,,,,,'. lkO;  .,,,,,,,,,,,,,,,,,,. lWX          
               ',,,,,. xMMO.kO .,,,,,,,,,,,,,,,,,,'..;          
               ,,,,,' ,MMk.0MMx ,,,,,,,,,,,,,,,,,,,,'..         
              ',,,,,, :MK kMMMx ,,,,,,,,,,,,,,,,,,,,,,,'        
             .,,,,,,,. kl MMMO .,,,,,,,,,,,,,,,,,,,,,,,,,.      
             .,,,,,,,,.  .dx: .,,,'',,,,,,,,,,,,,,,,,,,,,,'     
            .,,,,,,,,,,,'....',,,,. ,,,,,,,,,,,,,,,,,,,,,,,.    
            ',,,,,,,,,,,,,,,,,,,,,. ,,,,,,,,,,,,,,,,,,,,,,,.    
           .,,,,,,,,,,,,,,,,,,,,,,. .',,,,,,,,,,,,,,,,,,,,'     
           ,,,,,,,,,,,,,,,,,,,,,,,,......',,,,,,,,,,,,,,'.      
          ',,,,,,,,,,,,,,,,,,,,,,,,,,,'..  ...''',,,..          
         ',,,,,,,,,,,,,,,,,,,,,,,,,,,,,,'..      ..,'.          
        .,,,,,,,,,,,,,,,,,,,,,,,,,,,'..            .','.        
       .,,,,,,,,,,,,,,,,,,,,,,,,'..                  .',.       
      .,,,,,,,,,,,,,,,,,,,,,,,'.                       .,.      
    .',,,,,,,,,,,,,,,,,,,,,,.                           ',      
   ',,,,,,,,,,,,,,,,,,,,,,'                             .,'     
 .,,,,,,,,,,,,,,,,,,,,,,,'                              .,''.   
,,,,,,,,,,,,,,,,,,,,,,,,'                               ..   .  
,,,,,,,,,,,,,,,,,,,,,,,,                                .       
,,,,,,,,,,,,,,,,,,,,,,,.                                        
,,,,,,,,,,,,,,,,,,,,,,'
"""

redvypr_figlet=r"""
              _
 _ __ ___  __| |_   ___   _ _ __  _ __
| '__/ _ \/ _` \ \ / / | | | '_ \| '__|
| | |  __/ (_| |\ V /| |_| | |_) | |
|_|  \___|\__,_| \_/  \__, | .__/|_|
                      |___/|_|
                      
"""


# Windows icon fix
# https://stackoverflow.com/questions/1551605/how-to-set-applications-taskbar-icon-in-windows-7/1552105#1552105
import ctypes
myappid = u'redvypr.redvypr.version'  # arbitrary string
try:
    ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(myappid)
except:
    pass

_logo_file = files.logo_file
_icon_file = files.icon_file


def split_quotedstring(qstr, separator=','):
    """ Splits a string
    """
    r = re.compile("'.+?'")  # Single quoted string

    d = qstr[:]
    quoted_list = r.findall(d)
    quoted_dict = {}
    for fstr in quoted_list:
        u1 = uuid.uuid4()
        d = d.replace(fstr, u1.hex, 1)
        quoted_dict[u1.hex] = fstr

    ds = d.split(separator)
    for i, dpart in enumerate(ds):
        for k in quoted_dict.keys():
            dpart = dpart.replace(k, quoted_dict[k])
            ds[i] = dpart

    return ds

def ask_credentials(host):
    """User name and access token of a git server, asked on the console."""
    if not sys.stdin or not sys.stdin.isatty():
        return None
    print(f'{host} needs a user name and a personal access token')
    user = input('User name: ').strip()
    token = getpass.getpass('Access token: ') if user else ''
    return (user, token) if user and token else None


def project_options(args):
    """The options of a new project from the command line, ValueError if they do not fit."""
    names = {'--library': args.library, '--library_remote': args.library_remote, '--attachments': args.attachments,
             '--attachments_remote': args.attachments_remote, '--data': args.data, '--events': args.events}
    if args.new_project is None:
        given = [name for name, value in names.items() if value is not None]
        if given:
            raise ValueError(f'{", ".join(given)} only together with --new_project')
        return None
    library, library_url = project.option_of(args.library or 'file', ('file', 'folder', 'git'))
    attachments, attachments_url = project.option_of(args.attachments or 'folder', ('folder', 'library', 'git'))
    for what, choice, remote in (('library', library, args.library_remote),
                                 ('attachments', attachments, args.attachments_remote)):
        if remote and choice != 'git':
            raise ValueError(f'--{what}_remote only together with --{what} git')
    # with the devices of another configuration only what is asked for
    data = args.data if args.data is not None else ('' if args.config or args.add_device else 'sqlite')
    data = [d.strip() for d in data.split(',') if d.strip() and d.strip() != 'none']
    unknown = [d for d in data if d not in project.WRITERS]
    if unknown:
        raise ValueError(f'--data: {", ".join(unknown)} is none of {", ".join(project.WRITERS)}, none')
    options = project.ProjectOptions(library=library, library_url=library_url or args.library_remote or '',
                                     attachments=attachments,
                                     attachments_url=attachments_url or args.attachments_remote or '', data=data,
                                     events=args.events or ('database' if 'sqlite' in data else 'library'))
    if options.problem():
        raise ValueError(options.problem())
    return options


def new_project(folder, config, hostname, options):
    """Creates a project with the devices and settings of config, returns its configuration file."""
    creator = redvypr.Redvypr(config=config, hostname=hostname, nogui=True, autostart=False)
    try:
        missing = len(config.devices) - len(creator.devices)
        if missing:
            raise ValueError(f'{missing} devices of the configuration could not be loaded')
        return creator.create_project(folder, options=options, clone=lambda url, target: item_git.clone(
            url, target, ask_credentials=ask_credentials))
    finally:
        creator.statustimer.stop()
        creator.devicethreadtimer.stop()


#
#
# Main function called from os
#
#
#
def redvypr_main():
    if True:
        print(redvypr_icon_v02_ascii)
        print(redvypr_figlet)

    redvypr_help = 'redvypr'
    config_help_verbose = 'verbosity, if argument is called at least once loglevel=DEBUG, otherwise loglevel=INFO'
    config_help = 'Using a yaml config file or the folder of a project'
    config_help_nogui = 'start redvypr without a gui'
    config_help_path = 'add path to search for redvypr modules'
    config_help_hostname = 'hostname of redvypr, overwrites the hostname in a possible configuration '
    add_device_example = '\t-a "test_device,s,[mp / th],loglevel:[DEBUG / INFO / WARNING],name:test_1,subscribe:@d:other_device"'
    add_device_example_2 = ', also device specific configuration can be set similarly: -a test_device,delay_s:0.4'
    config_help_add = 'add device, can be called multiple times, optional options/configuration can be added by comma separated input:' + add_device_example + add_device_example_2
    config_help_list = 'lists all known devices'
    config_optional = 'optional information about the redvypr instance, multiple calls possible or separated by ",". Given as a key:data pair: --metadata location:lab --metadata lat:10.2,lon:30.4. The data is tried to be converted to an int, if that is not working as a float, if that is neither working at is passed as string'
    parser = argparse.ArgumentParser()
    parser.add_argument('--verbose', '-v', action='count', help=config_help_verbose)
    parser.add_argument('--config', '-c', help=config_help)
    parser.add_argument('--nogui', '-ng', help=config_help_nogui, action='store_true')
    parser.add_argument('--add_path', '-p', help=config_help_path)
    parser.add_argument('--hostname', '-hn', help=config_help_hostname)
    parser.add_argument('--metadata', '-m', help=config_optional, action='append')
    parser.add_argument('--add_device', '-a', help=config_help_add, action='append')
    parser.add_argument('--list_devices', '-l', help=config_help_list, action='store_true')
    parser.add_argument('--theme', choices=THEMES,
                        help='color theme of the gui for this start, instead of gui.theme of the configuration')
    new = parser.add_argument_group('new project', 'creates a project and starts redvypr with it')
    new.add_argument('--new_project', metavar='FOLDER', help='folder of the new project. With --config and --add_device '
                     'it gets their devices and settings')
    new.add_argument('--library', metavar='KIND', help='library for stations, events and other items: file (default), '
                     'folder, git (a new repository) or the address of a repository to clone')
    new.add_argument('--library_remote', metavar='ADDRESS', help='server a new repository is pushed to')
    new.add_argument('--attachments', metavar='KIND', help='files of the items: folder (default), library (in its folder '
                     'or repository), git (a new repository) or the address of a repository to clone')
    new.add_argument('--attachments_remote', metavar='ADDRESS', help='server a new repository is pushed to')
    new.add_argument('--data', metavar='KINDS', help='devices that record all data, separated by commas: '
                     f'{", ".join(project.WRITERS)} or none (default: sqlite, with --config or --add_device none). '
                     'The columns of csv and the server of timescaledb have to be set afterwards')
    new.add_argument('--events', choices=('database', 'library'), help='where events and measurements are saved: in the '
                     'SQLite database together with the data (default with sqlite), or in the library')
    parser.set_defaults(nogui=False)
    args = parser.parse_args()
    try:
        options_new_project = project_options(args)
    except ValueError as e:
        parser.error(str(e))
    folder_new_project = os.path.abspath(args.new_project) if args.new_project else None
    if folder_new_project and project.is_project(folder_new_project):
        parser.error(f'{folder_new_project} is a project already, open it with -c')

    # Check if list devices only
    if (args.list_devices):
        # Set the nogui flag
        args.nogui = True

    logging_level = logging.INFO
    if (args.verbose == None):
        logging_level = logging.INFO
        loglevel_redvypr=None
    elif (args.verbose >= 1):
        print('Debug logging level')
        logging_level = logging.DEBUG
        loglevel_redvypr = 'DEBUG'

    logger.setLevel(logging_level)

    # Check if we have a redvypr.yaml, TODO, add also default path
    config_all = [] # Make a config all, the list can have several dictionaries that will be all processed by the redvypr initialization
    # not together with a project or with itself
    if os.path.exists('redvypr.yaml') and not folder_new_project and not (args.config and (
            project.is_project(args.config) or project.config_file(args.config) == os.path.abspath('redvypr.yaml'))):
        config_all.append('redvypr.yaml')

    # Adding device module pathes
    if (args.add_path is not None):
        # print('devicepath',args.add_path)
        modpath = os.path.abspath(args.add_path)
        # print('devicepath',args.add_path,modpath)
        # print('Modpath',modpath)
        config_add = redvypr.RedvyprConfig(devicepaths=[modpath])
        config_all.append(config_add)

    # Add the configuration
    config = args.config
    config_file = project.config_file(config) if config else None     # before a project changes the working directory
    if (config is not None):
        config_all.append(config)

    # Add device
    if (args.add_device is not None):
        devices_add = []
        #print('devices!', args.add_device)
        for d in args.add_device:
            deviceconfig = redvypr.RedvyprDeviceConfig().model_dump()
            deviceconfig['custom_config'] = {} # Change the None manually to a dictionary
            #deviceconfig = {'base_config':{},'config':{},'subscriptions':[]}
            #deviceconfig['base_config'] = {'autostart':False,'loglevel':logging_level,'multiprocess':'qthread'}
            if(',' in d):
                logger.debug('Found options')
                #devicemodulename = d.split(',')[0]
                #options = d.split(',')[1:]
                # Split the string, using csv reader to have quoted strings conserved
                options_all = split_quotedstring(d)
                #print('options all',options_all)
                devicemodulename = options_all[0]
                options = options_all[1:]
                #print('options', options,type(options))
                for indo,option in enumerate(options):
                    #print('Option',option,len(option),indo)
                    if(option == 's'):
                        print('Autostart')
                        deviceconfig['base_config']['autostart'] = True
                    elif (option == 'mp' or option == 'multiprocess') and (':' not in option):
                        deviceconfig['base_config']['multiprocess'] = 'multiprocess'
                    elif (option == 'th' or option == 'thread') and (':' not in option):
                        deviceconfig['base_config']['multiprocess'] = 'qthread'
                    elif (':' in option):
                        key, data = option.split(':', 1)  # an address has further colons
                        if key.lower() == 'subscribe' and len(data) > 1 and data[0] == data[-1] == "'":
                            data = data[1:-1]  # quotes are needed for addresses with a comma
                        #print('data before',data,key)
                        if (data[0] == "'") and (data[-1] == "'"):
                            try:
                                data = ast.literal_eval(data[1:-1])
                            except Exception as e:
                                logger.info('Error parsing options:', exc_info=True)
                        else:
                            try:
                                data = int(data)
                            except:
                                try:
                                    data = float(data)
                                except:
                                    pass

                        #print('Data', data)
                        #print('type Data', type(data))
                        #print('Data', data)
                        #print('key', key)
                        if(key == 'name'):
                            deviceconfig['base_config'][key] = data
                        elif (key == 'loglevel') or (key == 'll'):
                            try:
                                loglevel_tmp = data.upper()
                                getattr(logging, loglevel_tmp)  # test if it exists
                            except Exception as e:
                                print(e)
                                loglevel_tmp = 'INFO'

                            print('Setting device {:s} to loglevel {:s}'.format(devicemodulename,loglevel_tmp))
                            deviceconfig['base_config']['loglevel'] = loglevel_tmp
                        elif (key.lower() == 'subscribe'):
                            print('Add subscription {}'.format(str(data)))
                            deviceconfig['subscriptions'].append(data)
                        else:
                            print('Adding key',key,data)
                            deviceconfig['custom_config'][key] = data
            else:
                devicemodulename = d

            deviceconfig['devicemodulename'] = devicemodulename
            devconfig = redvypr.RedvyprDeviceConfig(**deviceconfig)
            devices_add.append(devconfig)
            logger.info('Adding device {}'.format(d))

        config_devices = redvypr.RedvyprConfig(devices=devices_add)
        #print('Devices to add')
        #print('D',config_devices)
        #print('Done')
        config_all.append(config_devices)

    # Add hostname
    if (args.hostname is not None):
        hostname = args.hostname
    else:
        #hostname = 'redvypr'
        socket_hostname = socket.gethostname()
        hostname = f'redvypr_{socket_hostname}'

    # Metadata of this instance
    metadata_tmp = {}
    if (args.metadata is not None):
        metadata = args.metadata
        for i in metadata:
            for info in i.split(','):
                #print('Info',info)
                if(':' in info):
                    key, data = info.split(':', 1)
                    try:
                        data = int(data)
                    except:
                        try:
                            data = float(data)
                        except:
                            pass

                    metadata_tmp[key] = data
                else:
                    logger.warning('Not a key:data pair in metadata, skipping {:s}'.format(info))

    #print('Config all',config_all)
    config = merge_configuration(config_all)
    if metadata_tmp:  # added to the metadata of the configuration
        address = redvypr.RedvyprAddress(host=hostname).to_address_string()
        config.metadata = merge_metadata(config.metadata, {address: metadata_tmp})
    #print('Config',config)

    #config_all.append({'hostinfo_opt':hostinfo_opt})
    #print('Hostinfo', hostinfo)
    #print('Hostinfo opt', hostinfo_opt)

    logger.debug('Configuration:\n {:s}\n'.format(str(config_all)))
    QtCore.QLocale.setDefault(QtCore.QLocale(QtCore.QLocale.English, QtCore.QLocale.UnitedStates))
    app = QtCore.QCoreApplication(sys.argv) if args.nogui else QtWidgets.QApplication(sys.argv)
    if folder_new_project:
        try:
            config_file = new_project(folder_new_project, config, hostname, options_new_project)
        except Exception as e:
            logger.debug('The project was not created', exc_info=True)
            sys.exit(f'The project was not created: {e}')
        print(f'Created the project {folder_new_project}')
        config = merge_configuration(config_file)

    # GUI oder command line?
    if (args.nogui):
        def handleIntSignal(signum, frame):
            '''Ask app to close if Ctrl+C is pressed.'''
            print('Received CTRL-C: Closing now')
            sys.exit()

        signal.signal(signal.SIGINT, handleIntSignal)
        redvypr_obj = redvypr.Redvypr(config=config, hostname=hostname, nogui=True, loglevel=loglevel_redvypr)
        # Check if the devices shall be listed only
        if (args.list_devices):
            devices = redvypr_obj.get_known_devices()
            print('Known devices')
            for d in devices:
                print(d)

            sys.exit()
        sys.exit(app.exec_())
    else:
        app.setWindowIcon(QtGui.QIcon(_icon_file))
        screen = app.primaryScreen()
        # print('Screen: %s' % screen.name())
        size = screen.size()
        # print('Size: %d x %d' % (size.width(), size.height()))
        rect = screen.availableGeometry()
        width = int(rect.width() * 4 / 5)
        height = int(rect.height() * 2 / 3)

        logger.debug(
            'Available screen size: {:d} x {:d} using {:d} x {:d}'.format(rect.width(), rect.height(), width, height))
        ex = redvyprMainWidget(width=width, height=height, config=config, hostname=hostname, loglevel=loglevel_redvypr,
                               theme=args.theme,
                               config_folder=os.path.dirname(config_file) if config_file else None)

        sys.exit(app.exec_())


if __name__ == '__main__':
    # https://stackoverflow.com/questions/46335842/python-multiprocessing-throws-error-with-argparse-and-pyinstaller
    #
    multiprocessing.freeze_support()
    redvypr_main()