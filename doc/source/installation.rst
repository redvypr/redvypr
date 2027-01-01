Installation
============

redvypr needs Python 3.12 or newer and runs on Linux and Windows. It is recommended to install it into its
own `virtual environment <https://docs.python.org/3/library/venv.html>`_. The required packages,
e.g. PyQt6, are installed automatically.

The released version is installed from `PyPI <https://pypi.org/project/redvypr/>`_::

   pip install redvypr

The current development version is installed from the repository::

   git clone https://github.com/redvypr/redvypr.git
   cd redvypr
   pip install -e .

Start redvypr with::

   redvypr


Command line interface
----------------------

.. code-block:: none

   -c, --config FILE       configuration (yaml) file
   -hn, --hostname NAME    hostname of this redvypr instance
   -a, --add_device NAME   add a device, can be used several times
   -p, --add_path PATH     path with additional device modules
   -m, --metadata          metadata of this instance, can be used several times
   -l, --list_devices      list all known devices and exit
   -ng, --nogui            start without the graphical user interface
   -v, --verbose           more output
   --new_project FOLDER    create a project and start with it, see :doc:`project`
   --library KIND          library of the new project: file, folder, git or the address of a repository
   --attachments KIND      attachments of its items: folder, library, git or the address of a repository
   --data KINDS            devices recording its data: sqlite, netcdf, csv, xlsx, raw, timescaledb, none

Options of a device follow its name, separated by commas: ``s`` starts it automatically, ``name:``
sets the name, ``subscribe:`` subscribes an address (in quotes ``'...'`` if it has a comma), other names are
settings of the device. This starts a test device with the name ``test1``::

   redvypr -hn someredvypr -a test_device,s,name:test1
