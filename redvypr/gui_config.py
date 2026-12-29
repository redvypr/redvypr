"""Appearance of the gui, the entry ``gui`` of a redvypr configuration."""
import typing

import pydantic

#: Color themes of the gui; system: the setting of the operating system
THEMES = ('system', 'light', 'dark')


class GuiConfig(pydantic.BaseModel):
    model_config = pydantic.ConfigDict(extra="allow")
    theme: typing.Literal['system', 'light', 'dark'] = 'system'
