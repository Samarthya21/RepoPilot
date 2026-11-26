"""Pytest configuration and global fixtures."""

import os
import sys

# Ensure Windows pywin32 DLL directories are registered before test collection
import app.core.win_fix
