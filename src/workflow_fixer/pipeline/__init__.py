"""Runs the rules on workflows and returns the findings."""

from workflow_fixer.pipeline.runner import scan, scan_files

__all__ = ["scan", "scan_files"]
