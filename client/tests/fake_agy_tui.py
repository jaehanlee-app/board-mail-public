#!/usr/bin/env python3
"""Minimal interactive agy stand-in for PTY tests."""
import os
from pathlib import Path
import sys
import time
import tty

mode = os.environ.get("FAKE_AGY_MODE", "reply")

def screen(text):
    sys.stdout.write("\x1b[2J\x1b[H" + text + "\r\n")
    sys.stdout.flush()

assert sys.argv[1] == "--server" and sys.argv[2] == "-r"
tty.setraw(sys.stdin.fileno())
if mode == "onboarding":
    screen("Choose your color scheme")
    time.sleep(60)
if mode == "busy":
    screen("Generating esc to cancel")
    time.sleep(float(os.environ.get("FAKE_AGY_BUSY_SECONDS", "1")))
screen(">\r\n? for shortcuts")
while True:
    line = bytearray()
    while True:
        char = os.read(sys.stdin.fileno(), 1)
        if char == b"\r":
            break
        if not char:
            sys.exit()
        line.extend(char)
    with Path("prompts").open("a", encoding="utf-8") as log:
        log.write(line.decode() + "\n")
    screen("Generating esc to cancel")
    time.sleep(1)
    if mode in ("reply", "busy"):
        Path("reply-signal").write_text(line.decode(), encoding="utf-8")
    screen(">\r\n? for shortcuts")
