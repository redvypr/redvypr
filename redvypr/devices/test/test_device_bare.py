"""

The most simple test device

"""


import datetime
import logging
import queue
from PyQt6 import QtWidgets, QtCore, QtGui
import time
import numpy as np
import logging
import sys
import threading
import copy
from redvypr.device import RedvyprDeviceCustomConfig, RedvyprDevice
import redvypr.redvypr_datadict
from redvypr.redvypr_datadict import check_for_command
import pydantic


logging.basicConfig(stream=sys.stderr)
logger = logging.getLogger('test_device_bare')
logger.setLevel(logging.DEBUG)

redvypr_devicemodule = True
description: str = 'The most basic redvypr device'
def start(device_info, config=None, dataqueue=None, datainqueue=None, statusqueue=None):
    funcname = __name__ + '.start():'
    logger.debug(funcname)
    print('Config',config)
    counter = 0
    t_next = time.time()
    while True:
        try:
            # Wait for a message, but not longer than until the next packet is due. Sleeping
            # instead would let messages pile up and delay the stop command.
            data = datainqueue.get(timeout=max(0, t_next - time.time()))
        except queue.Empty:
            data = None
        if data is not None:
            command = check_for_command(data, thread_uuid=device_info['thread_uuid'])
            if command == 'stop':
                logger.debug('Command is for me: {:s}'.format(str(command)))
                break

        if time.time() >= t_next:
            t_next = time.time() + 1.0
            data = redvypr.data_packets.create_redvypr_dict(device = device_info['device'])
            data['data'] = float(np.random.rand()-0.5)
            data['sometext'] = 'Hallo {}'.format(counter)
            dataqueue.put(data)
            counter += 1
