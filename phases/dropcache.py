#!/usr/bin/env python3
"""dropcache.py DIR SECONDS: while a model loads, drop the page cache of its weight files (phase 30).

On a GB10 the page cache of a 56 GiB checkpoint and the GPU copy of the weights share one RAM.
POSIX_FADV_DONTNEED drops only clean pages that no process maps, so a shard still being read stays.
"""
import glob, os, sys, time
d, secs = sys.argv[1], float(sys.argv[2])
end = time.time() + secs
files = sorted(glob.glob(os.path.join(d, "*.safetensors")))
while time.time() < end:
    for f in files:
        try:
            fd = os.open(f, os.O_RDONLY)
            os.posix_fadvise(fd, 0, 0, os.POSIX_FADV_DONTNEED)
            os.close(fd)
        except OSError:
            pass
    time.sleep(2)
