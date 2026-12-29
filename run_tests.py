#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Yarumin
"""Quiet one-command test runner: summary only unless failures occur."""
import subprocess, sys
result=subprocess.run([sys.executable,"-m","unittest","discover","-s","tests"],text=True,capture_output=True)
lines=(result.stdout+result.stderr).strip().splitlines()
print("\n".join(lines[-4:]) if result.returncode==0 else "\n".join(lines[-60:]))
raise SystemExit(result.returncode)
