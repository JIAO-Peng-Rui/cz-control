"""Stream a consistent trial archive without loading telemetry into memory."""

from contextlib import closing
import csv
import io
import json
import os
from pathlib import Path
import sqlite3
import tempfile
from zipfile import ZIP_DEFLATED, ZipFile

from .trial_journal import read_trial_records, utc_now


def export_trial(review,destination,*,overwrite=False):
    """Archive SQLite online-backup snapshots, manifest and full-session CSVs.

    Linked recordings must remain available. Every session is included in full
    so original anchors and downtime are preserved, even across reference changes.
    Hash checks detect accidental journal/anchor modification, not malicious edits.
    """
    destination=Path(destination).resolve()
    if destination.exists() and not overwrite:raise FileExistsError("The export already exists")
    destination.parent.mkdir(parents=True,exist_ok=True)
    sources=[Path(review["path"]).resolve()];sessions=[];seen=set()
    with tempfile.TemporaryDirectory(prefix="cz-trial-export-") as working:
        working=Path(working)
        while sources:
            source=sources.pop(0)
            if source in seen:continue
            if len(seen)>=32:raise ValueError("Too many linked recording sessions to export")
            if source==destination:raise ValueError("An export cannot overwrite a source recording")
            seen.add(source)
            backup=working/f"session-{len(sessions)+1:02d}.sqlite3"
            with closing(sqlite3.connect(source.as_uri()+"?mode=ro",uri=True,timeout=3)) as src:
                with closing(sqlite3.connect(backup)) as dst:src.backup(dst,pages=256,sleep=.01)
            records=read_trial_records(backup)
            record=next((r for r in records if r["trial_id"]==review["trial_id"]),None)
            if record is None:raise ValueError("A linked recording does not contain this trial")
            if len(sessions)==0 and record["hash"]!=review["hash"]:
                raise ValueError("Trial changed during export; refresh the trial before exporting")
            if record["health"].get("fault") or record["health"].get("rejected",0):
                raise ValueError("Recording is incomplete; export was not marked successful")
            with closing(sqlite3.connect(backup)) as db:
                for (raw,) in db.execute("SELECT payload_json FROM events WHERE device='growth' AND kind LIKE 'trial_%' ORDER BY sequence"):
                    event=json.loads(raw)
                    if event["trial_id"]!=review["trial_id"] or not event.get("source"):continue
                    link=event["source"];parent=Path(link["path"]).resolve()
                    parents=read_trial_records(parent)
                    evidence=next((r for r in parents if r["trial_id"]==review["trial_id"]),None)
                    # A source must still end at the exact linked revision.
                    if evidence is None or evidence["hash"]!=link["hash"]:
                        raise ValueError("Linked source changed; reconcile its history before exporting")
                    sources.append(parent)
            sessions.append((source,backup,record))

        fd,temporary=tempfile.mkstemp(prefix=".cz-trial-",suffix=".tmp",dir=destination.parent)
        os.close(fd)
        try:
            with ZipFile(temporary,"w",compression=ZIP_DEFLATED) as archive:
                manifest=dict(schema=1,exported_utc=utc_now(),trial=review,
                    scope="Full source sessions, including preparation, pauses and reference changes; not only regulation-on samples",
                    sessions=[dict(source_path=str(src),archive_file=path.name,trial_hash=record["hash"])
                              for src,path,record in sessions])
                archive.writestr("manifest.json",json.dumps(manifest,indent=2,allow_nan=False)+"\n")
                for source,path,record in sessions:
                    archive.write(path,path.name)
                    with closing(sqlite3.connect(path)) as db:
                        with archive.open(path.stem+"-measurements.csv","w") as binary:
                            with io.TextIOWrapper(binary,encoding="utf-8",newline="") as stream:
                                writer=csv.writer(stream)
                                writer.writerow(("sequence","utc","monotonic_s","elapsed_s","channel","value"))
                                writer.writerows(db.execute("SELECT e.sequence,e.utc,e.monotonic_s,e.elapsed_s,t.channel,t.value "
                                    "FROM events e JOIN trends t ON e.sequence=t.sequence ORDER BY e.sequence,t.channel"))
            with open(temporary,"rb") as stream:os.fsync(stream.fileno())
            if overwrite:os.replace(temporary,destination)
            else:
                os.link(temporary,destination) # atomic no-clobber publication
                os.unlink(temporary)
            return str(destination)
        finally:
            if os.path.exists(temporary):os.unlink(temporary)
