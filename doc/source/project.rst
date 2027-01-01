Projects
========

A project is a folder with a configuration and everything that belongs to it, e.g. of a cruise::

    2027-02_Baltic/
      redvypr.yaml        the configuration
      libraries/          metadata libraries
        cruise.yaml       stations, events and measurements
      data/               databases and files of the writers
      maps/               background maps

*Project*, *New ...* creates it. With *Use the present devices, settings and metadata* it gets a copy of the present
configuration. Out of an open project this makes the one for the next cruise: with the same devices, which write into the
new folder, and a new library for the events. redvypr closes and starts again with the project, unless nothing was
loaded before.

Library
  Stations, events and other items.

  - *One file*: ``libraries/cruise.yaml``, the simplest one.
  - *A folder with a file for every item*: ``libraries/cruise``.
  - *New git repository*: the same folder with its history. With the address of an empty repository of a server the
    commits can be pushed there (*Files ...*, *Git ...*, *Push*), and other computers can clone it.
  - *Git repository from a server*: it is cloned into ``libraries``. If it is not made for stations and events, e.g. one
    with sensors, they get their own ``cruise.yaml`` beside it.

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

Nothing is left of a project that could not be created, e.g. because a server was not reachable.

*Project*, *Open ...* opens a project, *Save* saves its configuration. On the command line the folder is enough::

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
- With ``-c`` and ``-a`` the project gets the devices and settings given there. Without ``-c`` a ``redvypr.yaml`` in the
  present folder is not used.

Paths
-----

- A path in the folder is saved as ``{project}/data/ctd.sqlite``, others are absolute. The folder can be moved
  or copied to another computer.
- Writers write into ``data``, as long as no other folder is chosen.
- The folder is the working directory of redvypr: other relative paths start there.
- A configuration of a project saved outside of its folder (*File*, *Save*) is an ordinary one, with absolute paths.

Configurations without a project work as before. To make a project of one, load it and use *Project*, *New ...*. The
existing data and libraries stay where they are.

Files
-----

*Project*, *Files ...* shows everything redvypr uses: the configuration, libraries, databases, maps and the files of the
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

Save the project afterwards.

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
