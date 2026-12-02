#!/usr/bin/env python3
"""Make kernel/module.c check_version() always accept vendor modules.

We rebuild the stock 4.14.186 kernel with our own toolchain and KSU patches,
so the generated symbol CRCs differ from the ones baked into MIUI's vendor
.ko files.  With CONFIG_MODVERSIONS=y the module loader then rejects them and
the phone hangs at the boot logo.  Keep the vermagic string (including
"modversions") untouched and only bypass the CRC comparison at runtime.
"""
import os
import sys

path = sys.argv[1] if len(sys.argv) > 1 else "kernel/module.c"
if not os.path.isfile(path):
    raise SystemExit("missing " + path)

src = open(path, "r", encoding="utf-8", errors="surrogateescape").read()
if "// KAI_CRC_BYPASS" in src:
    print("ALREADY PATCHED " + path)
    raise SystemExit(0)

lines = src.split("\n")
start = None
for i, line in enumerate(lines):
    if line.startswith("static int check_version("):
        start = i
        break
if start is None:
    raise SystemExit("check_version() not found in " + path)

brace = None
for j in range(start, min(start + 12, len(lines))):
    if lines[j].strip() == "{":
        brace = j
        break
if brace is None:
    raise SystemExit("opening brace of check_version() not found")

lines.insert(brace + 1, "\t// KAI_CRC_BYPASS")
lines.insert(brace + 2, "\treturn 1;")
open(path, "w", encoding="utf-8", errors="surrogateescape", newline="\n").write("\n".join(lines))
print("PATCHED %s at line %d" % (path, brace + 2))
