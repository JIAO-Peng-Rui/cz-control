"""Publish a completed temporary export in its destination directory."""

import os


def publish_export(temporary, destination, *, overwrite):
    # Windows requires write access for the final flush. The PDF/ZIP writer
    # has already closed the file, so reopen without truncating its contents.
    with open(temporary, "r+b") as stream:
        os.fsync(stream.fileno())
    if overwrite:
        os.replace(temporary, destination)
    elif os.name == "nt":
        # Windows rename fails if the destination appeared during the export.
        # It also works on volumes without hard-link support.
        os.rename(temporary, destination)
    else:
        os.link(temporary, destination)
        os.unlink(temporary)
