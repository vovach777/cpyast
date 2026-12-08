#!/usr/bin/env python3
"""Thin launcher. The compiler itself is the cpyast package (single-file bundle is M3)."""

import sys

from cpyast.cli import main

if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
