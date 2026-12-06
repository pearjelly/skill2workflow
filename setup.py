"""Validate the release workspace before setuptools collects wheel or sdist data."""
from runpy import run_path

from setuptools import setup

run_path("scripts/workspace_assets.py")["verify"]()
setup()
