#!/usr/bin/env python3
"""Run idf.py from Git Bash (which re-injects MSYSTEM into children).

Usage: python -I Tool/idfrun.py build
       python -I Tool/idfrun.py -p COM1923 flash
"""
import os
import sys
import runpy

IDF = r"D:\ESPIDF\Espressif\frameworks\esp-idf-v5.5.1"
TOOLS = r"D:\ESPIDF\Espressif"

os.environ.pop("MSYSTEM", None)
os.environ["IDF_PATH"] = IDF
os.environ["IDF_TOOLS_PATH"] = TOOLS

# Put ninja/cmake on PATH (glob the versioned dirs defensively)
import glob
extra = []
for pat in (TOOLS + r"\tools\ninja\*", TOOLS + r"\tools\cmake\*\bin",
            TOOLS + r"\tools\idf-exe\*", TOOLS + r"\tools\ccache\*",
            TOOLS + r"\tools\idf-git\cmd"):
    for d in glob.glob(pat):
        if os.path.isdir(d):
            extra.append(d)
os.environ["PATH"] = os.pathsep.join(extra) + os.pathsep + os.environ.get("PATH", "")

sys.argv = ["idf.py"] + sys.argv[1:]
sys.path.insert(0, os.path.join(IDF, "tools"))
sys.path.insert(0, os.path.join(IDF, "tools", "idf_py_actions"))
sys.path.insert(0, os.path.join(IDF, "components", "espcoredump"))
sys.path.insert(0, os.path.join(IDF, "components", "partition_table"))
runpy.run_path(os.path.join(IDF, "tools", "idf.py"), run_name="__main__")
