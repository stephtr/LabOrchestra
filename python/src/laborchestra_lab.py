"""The devices of a lab as types, for editors and type checkers.

The server writes them into its workspace as ``typings/laborchestra_lab.pyi``, which an editor (Pylance, pyright) takes instead of this module:
then ``lab.<device>`` and its actions are known. This module is what is left without that file (a script outside a workspace, a workspace
whose devices never started): the plain classes. ``laborchestra.ProcedureLab`` and what ``connect()`` returns are these types.
"""

from laborchestra.lab import AsyncLab, Lab
from laborchestra.procedures import Run as ProcedureLab

__all__ = ["Lab", "AsyncLab", "ProcedureLab"]
