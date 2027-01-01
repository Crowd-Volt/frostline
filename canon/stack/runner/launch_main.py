#!/usr/bin/python3 -B
"""Starts launch.py, which is beside this file, as a module: Python takes a module's compiled file from the kit (kit/kit_pyc.py), and compiles a
program that it starts by its path at each start."""

import launch

if __name__ == '__main__':
    launch.command()
