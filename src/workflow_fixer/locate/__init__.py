"""Finds where something stands in the text of a workflow."""

from workflow_fixer.locate.lines import lines_of
from workflow_fixer.locate.permissions import PermissionsPlace, permissions_place
from workflow_fixer.locate.places import CannotLocate, Place, place_of_uses
from workflow_fixer.locate.steps import (
    Env,
    Script,
    WithPath,
    newline_of,
    script_place,
    step_places,
    with_path_place,
)

__all__ = [
    "CannotLocate",
    "Env",
    "PermissionsPlace",
    "Place",
    "Script",
    "WithPath",
    "lines_of",
    "newline_of",
    "permissions_place",
    "place_of_uses",
    "script_place",
    "step_places",
    "with_path_place",
]
