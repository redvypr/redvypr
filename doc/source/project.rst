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

*Project*, *Open ...* opens a project, *Save* saves its configuration. On the command line the folder is enough::

    redvypr -c 2027-02_Baltic

Paths
-----

- A path in the folder is saved as ``{project}/data/ctd.sqlite``, others are absolute. The folder can be moved
  or copied to another computer.
- Writers write into ``data``, as long as no other folder is chosen.
- The folder is the working directory of redvypr: other relative paths start there.
- A configuration of a project saved outside of its folder (*File*, *Save*) is an ordinary one, with absolute paths.

Configurations without a project work as before. To make a project of one, load it and use *Project*, *New ...*. The
existing data and libraries stay where they are.

In your own device
------------------

The default of a path in the configuration of a device goes into a folder of the project with

.. code-block:: python

    from redvypr.project import PROJECT_FOLDER

    class DeviceCustomConfig(pydantic.BaseModel):
        datafolder: str = pydantic.Field(default='./', json_schema_extra={PROJECT_FOLDER: 'data'})
