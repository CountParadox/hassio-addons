"""The one change to the vendored bridge: quote values that come from Protect.

The stream name and address Protect sends end up in a shell command. Quoting
them changes nothing for normal values and stops anything odd being run.
Fails the build if upstream's code no longer matches.

Usage: apply.py <folder that holds the unifi package>
"""

import sys
from pathlib import Path

CHANGES = [
    (
        'f" streamName={stream_name} -f flv - | {hevc_filter}{sys.executable} -u -m"',
        'f" streamName={shlex.quote(str(stream_name))} -f flv - |"\n'
        '                f" {hevc_filter}{sys.executable} -u -m"',
    ),
    (
        'f"{bind_args} {destination[0]} {destination[1]}"',
        'f"{bind_args} {shlex.quote(destination[0])} {destination[1]}"',
    ),
]

target = Path(sys.argv[1]) / "unifi" / "cams" / "base.py"
source = target.read_text()
for old, new in CHANGES:
    if source.count(old) != 1:
        sys.exit(f"Patch doesn't fit {target}: {old}")
    source = source.replace(old, new)
target.write_text(source)
