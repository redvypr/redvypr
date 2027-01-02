Projects
========

A project is a folder with a configuration and everything that belongs to it, e.g. of a measuring campaign, an experiment or a station::

    2027-02_Baltic/
      redvypr.yaml        the configuration
      libraries/          metadata libraries
        project.yaml       stations and other items
      data/               databases and files of the writers
        project.sqlite     the data, events and measurements
      maps/               background maps
      exports/            measurements exported as files, made by the first export

*Project*, *New ...* creates it. With *Use the present devices, settings and metadata* it gets a copy of the present
configuration. Out of an open project this makes the one for the next campaign: with the same devices, which write into the
new folder, and a new library for the events. redvypr closes and starts again with the project, unless nothing was
loaded before.

Library
  Stations and other items, also the events if they are not in the database.

  - *One file*: ``libraries/project.yaml``, the simplest one.
  - *A folder with a file for every item*: ``libraries/project``.
  - *New git repository*: the same folder with its history. With the address of an empty repository of a server the
    commits can be pushed there (*Files ...*, *Git ...*, *Push*), and other computers can clone it.
  - *Git repository from a server*: it is cloned into ``libraries``. If it is not made for stations and events, e.g. one
    with sensors, they get their own ``project.yaml`` beside it.

Attachments
  Photos and files of the items.

  - *In the project, without git*: ``libraries/attachments``.
  - *Together with the library*: in its folder or repository. Every photo stays in the history, so it grows.
  - *New git repository of their own*: better with many photos.
  - *Git repository from a server*: the one belonging to a library from a server.

Record data as
  Adds the devices that write them into ``data``, if there are none of this kind yet. They subscribe to all data, and
  have to be started. The columns of *CSV* and the server of *TimescaleDB* have to be set in the device first. Data are
  not put into git, the files are too large for that.

Events and measurements
  - *In the SQLite database, together with the data*: one file, ``data/project.sqlite``, see `One database`_. This is the
    suggestion if *SQLite* is chosen.
  - *In the library*: with the stations, e.g. in its git repository.

Nothing is left of a project that could not be created, e.g. because a server was not reachable.

*Project*, *Open ...* opens a project, *Save* saves its configuration, *Save all* the libraries as well. On the command line the folder is enough::

    redvypr -c 2027-02_Baltic

New projects can be made there as well, redvypr starts with them afterwards::

    redvypr --new_project 2027-02_Baltic
    redvypr --new_project 2027-02_Baltic --library git --attachments git --data sqlite,netcdf
    redvypr --new_project 2027-02_Baltic --library https://server/group/cruise.git --data none
    redvypr --new_project 2027-08_Baltic -c 2027-02_Baltic

- ``--library``: ``file`` (default), ``folder``, ``git`` or the address of a repository to clone.
- ``--attachments``: ``folder`` (default), ``library``, ``git`` or the address of a repository to clone.
- ``--library_remote`` and ``--attachments_remote``: the server a new repository is pushed to.
- ``--data``: ``sqlite``, ``netcdf``, ``csv``, ``xlsx``, ``raw`` and ``timescaledb``, separated by commas, or ``none``.
  The default is ``sqlite``, with ``-c`` or ``-a`` it is ``none``.
- ``--events``: ``database`` or ``library``. The default is ``database`` if ``sqlite`` is one of the data.
- With ``-c`` and ``-a`` the project gets the devices and settings given there. Without ``-c`` a ``redvypr.yaml`` in the
  present folder is not used.

One database
------------

Events and measurements belong to the data, sensors and calibrations do not: they are used for years and are better in a
library with a history, e.g. a git repository. So a project can have one SQLite file for everything that is recorded:

- The SQLite writer writes directly into ``data/project.sqlite`` and continues it after every start. There are no new files
  every hour.
- Events and measurements are saved into the same file at the moment they are made, changed or removed. *Save* is not
  needed, and the writer does not have to run.
- Stations, sensors, calibrations and other items stay in the libraries. The writer puts a copy of them into the database
  as well, so the data can be understood with this file alone.

It is set once for a project, all maps and the device ``event`` use it. In an existing project choose *Database ...* in the
list of the events (device ``event`` or map, *Events*, *List*). It asks for the file, which writer writes into it,
and whether the existing events are moved there. If the writer is running it uses the new file after its next start.

Good to know:

- Everything is in one file, which grows with the data. Make copies of it, best while nothing is recorded: during the
  recording the latest data are in the files ``project.sqlite-wal`` and ``-shm`` beside it, and a copy made with the file
  manager can be damaged. ``sqlite3 project.sqlite ".backup copy.sqlite"`` is possible at any time.
- Changes of events have no history as in git.
- Photos and files of events are not in the database but in the folder of the attachments.
- The file should be on a drive of the computer. SQLite is not made for several computers writing into one file on a
  network drive.

In Python:

.. code-block:: python

    from redvypr import events

    events.use_database(redvypr, 'data/project.sqlite', writer=events.sqlite_writers(redvypr)[0])

Paths
-----

- A path in the folder is saved as ``{project}/data/ctd.sqlite``, others are absolute. The folder can be moved
  or copied to another computer.
- Writers write into ``data``, as long as no other folder is chosen.
- The folder is the working directory of redvypr: other relative paths start there.
- A configuration of a project saved outside of its folder (*File*, *Save*) is an ordinary one, with absolute paths.

Configurations without a project work as before. To make a project of one, load it and use *Project*, *New ...*. The
existing data and libraries stay where they are.

The tab "Project"
-----------------

Shows beside *Home* whether everything is saved. A dot in its name means that something is not. It works without a project
as well.

- **Configuration**: the devices, settings and metadata which changed since it was loaded or saved. *Save* writes it.
- **Libraries**: the number of changes that are not saved, each with *Save*. For a library in a git repository also the files
  that are not committed, *Git ...* has commit, pull and push.
- **Recording**: whether the writers are running, and the size of the files of the SQLite writers.

*Save all* saves the libraries and the configuration. It does not commit. When redvypr is closed it asks about everything
that is not saved, also about changed settings of devices.

Files
-----

The lower part of the tab, also *Project*, *Files ...*, shows everything redvypr uses: the configuration, libraries, databases, maps and the files of the
devices, who uses them, where they are and whether something is missing. It works without a project as well.

*Locate ...* sets another path for a file, e.g. one that was moved. *Remove* takes it out of redvypr, the file stays.
A library that could not be loaded stays in the configuration until it is removed here.

Files outside of the project can be added in two ways:

- **Copy into the project**: it belongs to the project. Later changes of the original do not arrive here.
- **Link**: the file is used where it is, e.g. a library on a network drive or a large map.

*Add library*
  - *File ...* and *Folder ...*: an existing library. A copy takes the attachments of the items along, not the history
    of a git repository.
  - *From a git server ...*: the address of a repository, e.g. ``https://server/group/sensors.git``. It is cloned into
    ``libraries`` and its libraries are loaded. *Git ...* has commit, pull and push. For a
    private repository the login saved by git is used; without the git program redvypr asks for a user name and an access
    token. Do not write them into the address.
  - *From a git bundle ...*: the same from a file, for a computer without network.
  - *New library ...*: an empty one.

*Add data*
  A SQLite database of redvypr or a database server. It can be plotted then (*Data sources* of the XY plot). A
  database that is being written can be copied as well.

*Add map ...*
  A raster file (GeoTIFF, netCDF grid) as a layer of a map, which needs a device *Map* or a map in a dashboard.

*Collect files ...*
  Copies everything the project uses from outside into its folder, see below.

Save the project afterwards.

Collect files
-------------

Makes a project complete, e.g. for the archive or for another computer. A list shows all files the project uses outside of
its folder, with their sizes, the sum of the chosen ones and the free space. *Copy into the project* copies them, and the
project uses the copies from then on. The originals stay as they are. Save the project afterwards.

- **Libraries** with the attachments of their items and the definitions of their item types. Changes have to be saved
  before. A copy of a library in a git repository is not connected to it any more: later changes do not get there.
- **Databases** and the files the devices read. A file that is used several times is copied once.
- **Maps** with the files that belong to them (``.ovr``, ``.tfw`` ...), and further shorelines.
- **Writers** with another folder write into ``data`` from then on. What SQLite writers have recorded elsewhere is in the
  list as well, files of the other writers are not. Stop a writer before: while it is running it cannot be chosen.

Not copied are databases on a server, missing files and folders with device modules, the list shows them in grey. If two
files have the same name, one of them gets a number. If something fails or is cancelled, the copies are deleted and the
project is as before. Devices that are running read the originals until they are started again.

In Python:

.. code-block:: python

    from redvypr.project_collect import collect, make_plan

    plan = make_plan(redvypr)
    collect(redvypr, [entry for entry in plan if entry.possible])

Measurements
------------

*Data ...* in the list of the events (device ``event`` or map, *Events*, *List*) shows what was recorded during a
measurement, or another event with a start and an end. It works without a project as well.

**Check.** For every datastream of the measurement: the number of packets, the usual interval between them, the first and
the last one, the smallest and the largest value, and the state:

- *starts ... late*, *gap of ...*, *ends ... early*: time without data. A gap is longer than five usual intervals and
  than 5 seconds. Its times are shown when the mouse is over the state.
- *... without a value*: packets with the datastream but without a number in it.
- *... sources*: the address fits to several devices or computers.
- *complete*: nothing of this.

The times are the ones at which redvypr received the packets, like the start and the end of the measurement.

The data are searched in the *data sources*, the files of the SQLite writers, the TimescaleDB of its writer, the databases
of a replay and the SQLite files in the folder ``data``. A packet which is in several of them counts once. Files of the
other writers (netCDF, CSV, Excel, raw) are not read. By default the SQLite writer copies its data to the file every two
minutes only: shortly after a measurement the end can be missing, the window says so.

**Export.** Writes a new folder, e.g. ``exports/2027-02-14_103000_CTD_12``, with the same file writers as the devices:

- *netCDF*: all values with their metadata, the measurement is in the attributes of the file.
- *CSV*: a column for each datastream of the measurement, a row for each packet.
- *Excel*: a sheet for each device. It is made in the memory, so it is for small amounts of data.
- ``measurement.yaml`` is always written: the measurement with its contacts, and the result of the check.

*Content* chooses between the datastreams of the measurement and all data recorded in this time. Of a datastream like
``data['x']`` netCDF and Excel get the whole entry ``data``. Units and other metadata are the ones valid during the
measurement, not the present ones. An export never overwrites an older one, and one that was cancelled leaves nothing.

In Python, see ``redvypr.measurement_data``:

.. code-block:: python

    from redvypr.measurement_data import Recording, candidates, check, export

    with Recording(event, candidates(redvypr)) as recording:
        result = check(recording)
        export(recording, 'exports', ['netcdf', 'csv'], result=result)

In your own device
------------------

The default of a path in the configuration of a device goes into a folder of the project with

.. code-block:: python

    from redvypr.project import PROJECT_FOLDER

    class DeviceCustomConfig(pydantic.BaseModel):
        datafolder: str = pydantic.Field(default='./', json_schema_extra={PROJECT_FOLDER: 'data'})

``PROJECT_FILE`` marks files the device reads, a path or a list of paths. They are listed in the window *Files*:

.. code-block:: python

    files: list = pydantic.Field(default=[], json_schema_extra={PROJECT_FILE: 'data'})
