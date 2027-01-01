#!/usr/bin/env python3
"""Root-managed guest lifetime marker, independent of the current cluster node.

A marker is a native PVE tag pveshare-id-VMID-RANDOM. Only trust the
top-level configuration, never snapshot/pending sections. VM generation ID
adds a replacement/rollback signal when PVE supplies one.
"""
import argparse
from contextlib import ExitStack
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import stat
import subprocess
import sys
import tempfile
import config_manager as cm

VMID = re.compile(r"[1-9][0-9]{0,8}")
INSTANCE = re.compile(r"[a-f0-9]{64}")
UUID = re.compile(r"[a-fA-F0-9]{8}(?:-[a-fA-F0-9]{4}){3}-[a-fA-F0-9]{12}")
PREFIX = "pveshare-id-"
need = cm.require


def marker(vmid):
    need(cm.matches(VMID, vmid), "invalid-guest-id")
    return PREFIX + vmid + "-" + secrets.token_hex(16)


def current(node, kind, vmid, root=cm.PVE_ROOT):
    need(cm.matches(cm.NODE, node) and kind in ("vm", "lxc") and cm.matches(VMID, vmid),
         "invalid-guest-identity-target")
    path = root / "nodes" / node / ("qemu-server" if kind == "vm" else "lxc") / (vmid+".conf")
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as f:
        s = os.fstat(f.fileno())
        need(stat.S_ISREG(s.st_mode) and s.st_uid == 0 and not s.st_mode & 0o022,
             "unsafe-guest-config")
        raw = f.read(cm.MAX_DOCUMENT+1)
    need(len(raw) <= cm.MAX_DOCUMENT, "guest-config-too-large")
    tags, gen = None, None
    for line in raw.decode("utf-8").splitlines():
        if line.startswith("["):
            break
        if line.startswith("tags:"):
            need(tags is None, "duplicate-guest-tags")
            tags = re.split(r"[;,\s]+", line[5:].strip())
        if line.startswith("vmgenid:"):
            need(gen is None, "duplicate-guest-generation")
            gen = line[8:].strip().lower()
    matches = [t for t in (tags or []) if t.startswith(PREFIX)]
    need(len(matches) == 1 and re.fullmatch(PREFIX+re.escape(vmid)+r"-[a-f0-9]{32}", matches[0]),
         "guest-instance-marker-missing-or-invalid")
    if kind == "vm":
        need(gen is None or gen == "0" or cm.matches(UUID, gen), "invalid-guest-generation")
    return hashlib.sha256(("pveshare-guest-v1:"+kind+":"+vmid+":"+matches[0]+":"+(gen or "")).encode("ascii")).hexdigest()


def lookup(node, kind, vmid):
    try:
        return current(node, kind, vmid)
    except (cm.ConfigError, OSError, ValueError):
        return None


def replace_file(path, data):
    fd, name = tempfile.mkstemp(prefix=".guest-instance-", dir=path.parent)
    tmp = Path(name)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        os.replace(tmp, path)
        need(path.read_bytes() == data, "guest-instance-publication-unverified")
    finally:
        tmp.unlink(missing_ok=True)


def adopt(aid):
    """Explicit offline adoption of one unbound desired/legacy attachment.
    Never silently rebind a stale identity. No guest configuration is changed.
    All node workers and management ingress must be paused by the operator.
    """
    import attachment_manager as am
    import cluster_catalog as cc
    need(cm.matches(cm.ID, aid), "invalid-attachment-id")
    for unit in ("pveshare-api.service","pveshare-write-broker.socket","pveshare-queue-worker.service"):
        r=subprocess.run(["/usr/bin/systemctl","is-active",unit],stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,timeout=5)
        need(r.returncode==3 and r.stdout.strip()==b"inactive","pause-management-services-before-adoption")
    r=subprocess.run(["/usr/bin/systemctl","list-units","--no-legend","--plain","--state=activating,active,deactivating","pveshare-write-broker@*.service"],stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,timeout=5,check=True)
    need(not r.stdout.strip(),"broker-instance-still-active")
    with ExitStack() as stack:
        for lock in (cm.LOCK_FILE, cm.LOCK_DIRECTORY/"registration.lock", cm.LOCK_DIRECTORY/"attachments.lock"):
            stack.enter_context(cm.local_writer_lock(lock))
        scope = cc.scope()
        path = am.DIRECTORY / (aid+".json")
        legacy = cm.PVE_ROOT/"share-manager"/"attachments"/(aid+".conf")
        record = am.validate(cm.read_json(path)) if path.exists() else None
        old = None
        fields = {}
        if os.path.lexists(legacy):
            with os.fdopen(os.open(legacy,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK),"rb") as f:
                st=os.fstat(f.fileno())
                need(stat.S_ISREG(st.st_mode) and st.st_uid==0 and not st.st_mode&0o022,"unsafe-legacy-attachment")
                old=f.read(cm.MAX_DOCUMENT+1)
            need(len(old)<=cm.MAX_DOCUMENT,"legacy-attachment-too-large")
            for line in old.decode("utf-8").splitlines():
                key, sep, value=line.partition("=")
                if key in ("ATTACHMENT_ID","TYPE","VMID","GUEST_INSTANCE") and sep:
                    need(key not in fields,"duplicate-legacy-identity")
                    fields[key]=value
            need(fields.get("ATTACHMENT_ID")==aid and fields.get("TYPE") in ("vm","lxc") and
                 cm.matches(VMID,fields.get("VMID")),"invalid-legacy-identity")
        need(record is not None or old is not None,"attachment-not-found")
        kind, vmid = (record["type"],record["vmid"]) if record else (fields["TYPE"],fields["VMID"])
        if old is not None:
            need((fields["TYPE"],fields["VMID"])==(kind,vmid),"legacy-identity-conflict")
        need(am.guest_owners().get(vmid)==(scope.node,kind),"guest-owner-not-local")
        identity=current(scope.node,kind,vmid)
        need(not record or record.get("guest_instance") in (None,identity),"stale-attachment-never-rebind")
        need(fields.get("GUEST_INSTANCE") in (None,"''",identity),"stale-legacy-attachment-never-rebind")
        print(f"Adopt attachment {aid} for {kind} {vmid} on {scope.node}. Verify this is the ORIGINAL guest.")
        need(input("All management/worker operations paused; type ADOPT: ")=="ADOPT","adoption-cancelled")
        def recheck():
            need(cc.scope()==scope and am.guest_owners().get(vmid)==(scope.node,kind) and
                 current(scope.node,kind,vmid)==identity,"guest-instance-changed")
        recheck()
        backup=Path(tempfile.mkdtemp(prefix="pveshare-guest-adopt.",dir="/root"))
        if record is not None:
            (backup/"desired.json").write_bytes(path.read_bytes())
        if old is not None:
            (backup/"legacy.conf").write_bytes(old)
        print("Private adoption backup:",backup)
        # Legacy first; a partial write remains fail-closed at the desired gate.
        if old is not None and fields.get("GUEST_INSTANCE")!=identity:
            need(legacy.read_bytes()==old,"legacy-attachment-changed")
            rows=[line for line in old.splitlines() if not line.startswith(b"GUEST_INSTANCE=")]
            replace_file(legacy,b"\n".join(rows)+b"\nGUEST_INSTANCE="+identity.encode()+b"\n")
        recheck()
        if record is not None and record.get("guest_instance") is None:
            need(cm.read_json(path)==record,"attachment-changed")
            updated=am.validate({**record,"guest_instance":identity,"revision":record["revision"]+1})
            replace_file(path,(json.dumps(updated,sort_keys=True,separators=(",",":"))+"\n").encode())
        recheck()
        print("Attachment identity adopted; no mount or guest changes performed.")


def main():
    p=argparse.ArgumentParser(description=__doc__)
    sub=p.add_subparsers(dest="cmd",required=True)
    tag=sub.add_parser("new-tag");tag.add_argument("vmid")
    read=sub.add_parser("read");read.add_argument("node");read.add_argument("kind");read.add_argument("vmid")
    a=sub.add_parser("adopt");a.add_argument("attachment_id")
    args=p.parse_args()
    try:
        need(os.geteuid()==0,"root-required")
        if args.cmd=="new-tag":
            print(marker(args.vmid))
        elif args.cmd=="read":
            import attachment_manager as am
            need(am.guest_owners().get(args.vmid)==(args.node,args.kind),"guest-owner-unverified")
            print(current(args.node,args.kind,args.vmid))
        else:
            adopt(args.attachment_id)
    except (cm.ConfigError,OSError,ValueError,KeyError,EOFError,subprocess.SubprocessError) as e:
        print("Guest identity unavailable or adoption refused:",str(e) if isinstance(e,cm.ConfigError) else "check configuration",file=sys.stderr)
        return 1
    return 0

if __name__=="__main__":
    sys.exit(main())
