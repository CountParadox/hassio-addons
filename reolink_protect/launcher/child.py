"""Start the bridge with its arguments read from stdin.

Passing them here instead of on the command line keeps the adoption token and
both passwords out of the process list.
"""

import json
import os
import sys

sys.argv = ["unifi-cam-proxy", *json.load(sys.stdin)]
null = os.open(os.devnull, os.O_RDONLY)
os.dup2(null, 0)
os.close(null)

from unifi.main import main  # noqa: E402

main()
