#!/usr/bin/env python3
"""One-shot, guest-local VirtIO-FS reconciler. No remote executable input."""
import argparse
import fcntl
import json
import os
from pathlib import Path
import pwd
import re
import random
import time
import ssl
import stat
import subprocess
import sys
import tempfile
import urllib.error
import urllib.parse
import urllib.request

CONFIG=Path("/etc/pveshare-guest-agent/config.json")
TOKEN=Path("/etc/pveshare-guest-agent/token")
STATE=Path("/var/lib/pveshare-guest-agent")
ID=re.compile(r"[0-9a-f]{32}")
TOKEN_FORMAT=re.compile(r"[0-9a-f]{64}")
VMID=re.compile(r"[1-9][0-9]{0,8}")
ENV={"PATH":"/usr/sbin:/usr/bin:/sbin:/bin","LANG":"C"}
LIMIT=256*1024


class Unsafe(ValueError): pass


def require(test):
    if not test: raise Unsafe("invalid or unsafe configuration")


def private_read(path,limit=LIMIT):
    fd=os.open(path,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
    with os.fdopen(fd,"rb") as f:
        st=os.fstat(f.fileno())
        require(stat.S_ISREG(st.st_mode) and st.st_uid==0 and not st.st_mode&0o077)
        data=f.read(limit+1)
        require(len(data)<=limit)
        return data


def strict_json(raw):
    def pairs(rows):
        d={}
        for key,value in rows:
            require(key not in d)
            d[key]=value
        return d
    return json.loads(raw,object_pairs_hook=pairs,parse_constant=lambda _:(_ for _ in ()).throw(Unsafe("invalid number")))


def atomic(path,value):
    fd,name=tempfile.mkstemp(prefix=".state-",dir=path.parent)
    try:
        with os.fdopen(fd,"w") as f:
            json.dump(value,f);f.flush();os.fsync(f.fileno())
        os.replace(name,path)
    finally:
        if os.path.exists(name): os.unlink(name)


def config():
    c=strict_json(private_read(CONFIG))
    base={"endpoint","vmid","mount_root"}
    require(isinstance(c,dict) and set(c) in (base|{"desktop_user"},base|{"desktop_users"}))
    if "desktop_user" in c:
        legacy=c.pop("desktop_user")
        require(isinstance(legacy,str))
        c["desktop_users"]=[legacy] if legacy else []
    u=urllib.parse.urlsplit(c["endpoint"])
    require(u.scheme=="https" and bool(u.hostname) and not u.username and not u.password
            and not u.path and not u.query and not u.fragment and not any(ch.isspace() for ch in c["endpoint"]))
    require(isinstance(c["vmid"],str) and VMID.fullmatch(c["vmid"]))
    root=Path(c["mount_root"])
    require(root==Path("/mnt") or Path("/mnt") in root.parents)
    require(str(root)==c["mount_root"] and ".." not in root.parts)
    users=c["desktop_users"]
    require(isinstance(users,list) and len(users)<=16 and all(
        isinstance(user,str) and 0<len(user)<=128 and not any(ord(ch)<32 or ord(ch)==127 for ch in user)
        for user in users) and len(set(users))==len(users))
    return c


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self,*args,**kw):
        raise Unsafe("redirect refused")


def request(c,token,route,body=None):
    # Ignore environment proxy settings; never forward a bearer token to a
    # redirect or disable TLS certificate/hostname verification.
    opener=urllib.request.build_opener(urllib.request.ProxyHandler({}),NoRedirect(),
        urllib.request.HTTPSHandler(context=ssl.create_default_context()))
    data=json.dumps(body).encode() if body is not None else None
    req=urllib.request.Request(c["endpoint"]+"/api/v1/agent/"+route,data=data,
        headers={"Authorization":"Bearer "+token,"Content-Type":"application/json"} if data is not None
        else {"Authorization":"Bearer "+token})
    with opener.open(req,timeout=22 if route=="config" else 12) as response:
        require(response.status==200 and response.headers.get_content_type()=="application/json")
        raw=response.read(LIMIT+1);require(len(raw)<=LIMIT)
    return strict_json(raw)


def fetch_configuration(c,token,fetch=request,sleep=time.sleep):
    """Retry one transient GET only; never retry rejected identity or bad data."""
    for attempt in range(2):
        try:
            return fetch(c,token,"config")
        except urllib.error.HTTPError as exc:
            status=exc.code
            retry=exc.headers.get("Retry-After","") if exc.headers else ""
            exc.close()
            print("Configuration HTTP status:",status,file=sys.stderr)
            if status not in (429,502,503,504) or attempt:
                raise
            delay=min(5,int(retry)) if retry.isascii() and retry.isdigit() and len(retry)<=3 else 2
        except (urllib.error.URLError,TimeoutError,ConnectionError) as exc:
            if isinstance(getattr(exc,"reason",None),ssl.SSLError) or attempt:
                raise
            print("Transient configuration transport failure",file=sys.stderr)
            delay=2
        sleep(max(1,delay)+random.uniform(0,1))


def local_status():
    """Last report is historical; mountinfo is the current observation."""
    try:
        saved=strict_json(private_read(STATE/"status.json"))
    except FileNotFoundError:
        saved={"attachments":[]}
    table=mount_table()
    boot=Path("/proc/sys/kernel/random/boot_id").read_text().strip()
    paths=saved.get("paths",{})
    observed=[]
    for row in saved.get("attachments",[]):
        aid=row["id"]
        require(isinstance(aid,str) and ID.fullmatch(aid))
        path=paths.get(aid)
        tag="sm"+aid[:12]
        if isinstance(path,str):
            rows=table.get(path,[])
            state="mounted" if matches(rows,tag) else ("conflict" if rows else "not-mounted")
        else:
            # Legacy status does not record paths, so do not claim a match.
            state="unknown" if any(r["type"]=="virtiofs" and r["tag"]==tag
                 for rows in table.values() for r in rows) else "not-mounted"
        observed.append({"id":aid,"state":state,"last_reported_state":row["state"]})
    return {"schema_version":1,"last_report_at":saved.get("observed_at"),
        "last_report_current_boot":saved.get("boot_id")==boot,"attachments":observed}


def decode(s):
    return re.sub(r"\\([0-7]{3})",lambda m:chr(int(m[1],8)),s)


def mount_table():
    rows={}
    with open("/proc/self/mountinfo",encoding="utf8") as f:
        for line in f:
            left,right=line.rstrip("\n").split(" - ",1)
            a,b=left.split(),right.split()
            path=decode(a[4])
            rows.setdefault(path,[]).append({"mid":a[0],"type":b[0],"tag":decode(b[1]),
                "ro":"ro" in a[5].split(",")})
    return rows


def path_for(raw,root):
    require(isinstance(raw,str) and 1<len(raw)<=4096 and not any(ord(c)<32 or ord(c)==127 for c in raw))
    p=Path(raw)
    require(p.is_absolute() and str(p)==raw and ".." not in p.parts and root in p.parents)
    return p


def mkdir_traversable(p):
    # The service umask remains private (077) for credentials/state. Only a
    # newly created, empty mount directory grants traversal, not listing.
    # Never chmod pre-existing paths or an attached filesystem.
    previous=os.umask(0o066)
    try:
        p.mkdir(mode=0o711)
    finally:
        os.umask(previous)


def prepare_path(p,root,table):
    # Only root-owned, non-writable, non-symlink directories. Never traverse
    # an existing mount (including other managed filesystems) or hide files.
    for parent in reversed(p.parents):
        if parent==Path("/"): continue
        require(str(parent) not in table)
        if not parent.exists():
            require(parent==root or root in parent.parents)
            mkdir_traversable(parent)
        st=parent.lstat()
        require(stat.S_ISDIR(st.st_mode) and st.st_uid==0 and not st.st_mode&0o022)
    try:mkdir_traversable(p)
    except FileExistsError:pass
    st=p.lstat()
    require(stat.S_ISDIR(st.st_mode) and st.st_uid==0 and not st.st_mode&0o022)
    require(not any(p in Path(q).parents for q in table) and not any(p.iterdir()))


def validate_snapshot(d,c):
    require(isinstance(d,dict) and set(d)=={"schema_version","vmid","complete","attachments"} and
        type(d["schema_version"]) is int and d["schema_version"]==1 and d["vmid"]==c["vmid"] and d["complete"] is True)
    require(isinstance(d["attachments"],list) and len(d["attachments"])<=64)
    items={};root=Path(c["mount_root"])
    for a in d["attachments"]:
        require(isinstance(a,dict) and set(a)=={"id","name","tag","guest_path","device_state","revision","policy","read_only","shortcut"})
        require(isinstance(a["id"],str) and ID.fullmatch(a["id"]) and a["id"] not in items and
            a["tag"]=="sm"+a["id"][:12] and isinstance(a["name"],str) and
            len(a["name"])<=128 and not any(ord(ch)<32 for ch in a["name"]))
        require(a["device_state"] in ("ready","waiting","detached") and a["policy"] in ("automatic","manual","disabled")
            and type(a["read_only"]) is bool and type(a["shortcut"]) is bool and type(a["revision"]) is int and a["revision"]>0)
        # A single invalid path is reported as conflict for that attachment,
        # not silently converted into authoritative deletion.
        items[a["id"]]=a
    return items


def matches(row,tag):
    return len(row)==1 and row[0]["type"]=="virtiofs" and row[0]["tag"]==tag


def run(args,timeout=12):
    return subprocess.run(args,env=ENV,stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,
                          stderr=subprocess.DEVNULL,timeout=timeout).returncode==0


def shortcut(c,a,p):
    if not a["shortcut"]:return
    for username in c["desktop_users"]:
        try:
            user=pwd.getpwnam(username)
            if user.pw_uid==0:continue
            # No root writes into user-controlled home directories. Both
            # commands run with the selected desktop user's privileges.
            env=["env","HOME="+user.pw_dir,"PATH=/usr/bin:/bin","LANG=C"]
            prefix=["/usr/sbin/runuser","-u",user.pw_name,"--",*env]
            r=subprocess.run([*prefix,"xdg-user-dir","DESKTOP"],env=ENV,stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,check=True,timeout=3)
            desktop=Path(r.stdout.decode().strip())
            if not desktop.is_absolute() or Path(user.pw_dir) not in desktop.parents:continue
            name=re.sub(r"[^A-Za-z0-9._-]","_",a["name"])[:80]+"-"+a["id"][:8]
            run([*prefix,"ln","-sT","--",str(p),str(desktop/name)],3)
        except (KeyError,OSError,ValueError,subprocess.SubprocessError):pass


def reconcile(c,items,owned,boot,*,table=mount_table,invoke=run,prepare=prepare_path,
              create_shortcut=shortcut,persist=lambda _:None):
    root=Path(c["mount_root"]);states={}
    paths={}
    for aid,a in items.items():
        try:paths[aid]=path_for(a["guest_path"],root)
        except (Unsafe,TypeError):states[aid]="conflict"
    # No overlapping mount targets. Include all policies, even manual.
    for aid,p in paths.items():
        if any(bid!=aid and (p==q or p in q.parents or q in p.parents) for bid,q in paths.items()):
            states[aid]="conflict"
    for aid,old in list(owned.items()):
        if old.get("boot")!=boot:
            owned.pop(aid);persist(owned);continue
        a=items.get(aid)
        # Only authoritative removal/disable/detach unmounts an owned mount;
        # waiting, conflicts and manual policy leave existing mounts alone.
        if a and aid in states:continue
        if a and a["policy"]!="disabled" and a["device_state"]!="detached":continue
        try:p=path_for(old["path"],root)
        except (Unsafe,TypeError,KeyError):continue
        t=table();row=t.get(str(p),[])
        if not row:
            owned.pop(aid);persist(owned);continue
        if not matches(row,old["tag"]) or row[0]["mid"]!=old["mid"] or any(p in Path(q).parents for q in t):
            if a:states[aid]="conflict"
            continue
        try:
            if invoke(["/usr/bin/umount","--",str(p)]) and str(p) not in table():
                owned.pop(aid);persist(owned)
                if a:states[aid]="unmounted"
            elif a:states[aid]="busy"
        except (OSError,subprocess.SubprocessError):
            if a:states[aid]="busy"
    for aid,a in items.items():
        if aid in states:continue
        p=paths[aid];t=table();row=t.get(str(p),[])
        if a["policy"]!="automatic":
            states[aid]=a["policy"];continue
        if a["device_state"]!="ready":
            states[aid]="waiting";continue
        if aid in owned and owned[aid]["path"]!=str(p):
            states[aid]="conflict";continue
        if row:
            states[aid]="mounted" if matches(row,a["tag"]) and row[0]["ro"]==a["read_only"] else "conflict"
            if states[aid]=="mounted":create_shortcut(c,a,p)
            continue
        if len(owned)>=64 and aid not in owned:
            states[aid]="conflict";continue
        try:
            prepare(p,root,t)
            opts="nosuid,nodev"+(",ro" if a["read_only"] else ",rw")
            if not invoke(["/usr/bin/mount","-t","virtiofs","-o",opts,"--",a["tag"],str(p)]):
                states[aid]="failed";continue
            observed=table().get(str(p),[])
            if not matches(observed,a["tag"]) or observed[0]["ro"]!=a["read_only"]:
                states[aid]="conflict";continue
            owned[aid]={"path":str(p),"tag":a["tag"],"mid":observed[0]["mid"],"boot":boot}
            persist(owned)
            states[aid]="mounted";create_shortcut(c,a,p)
        except Unsafe:states[aid]="conflict"
        except (OSError,subprocess.SubprocessError):states[aid]="failed"
    return [{"id":aid,"state":state} for aid,state in sorted(states.items())]


def load_owned(c):
    try:d=strict_json(private_read(STATE/"mounts.json"))
    except FileNotFoundError:return {}
    require(isinstance(d,dict) and set(d)=={"schema_version","vmid","endpoint","mounts"}
        and d["schema_version"]==1 and d["vmid"]==c["vmid"] and d["endpoint"]==c["endpoint"])
    d=d["mounts"]
    require(isinstance(d,dict) and len(d)<=64)
    for aid,row in d.items():
        require(ID.fullmatch(aid) and isinstance(row,dict) and set(row)=={"path","tag","mid","boot"}
            and all(isinstance(v,str) for v in row.values()) and row["tag"]=="sm"+aid[:12] and row["mid"].isdigit())
    return d


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("command",choices=["sync","status"])
    args=parser.parse_args()
    if os.geteuid()!=0:raise Unsafe("root required")
    st=STATE.lstat()
    require(stat.S_ISDIR(st.st_mode) and st.st_uid==0 and not st.st_mode&0o077)
    if args.command=="status":
        print(json.dumps(local_status(),indent=2));return 0
    with os.fdopen(os.open(STATE/"lock",os.O_RDWR|os.O_CREAT|os.O_NOFOLLOW,0o600),"w") as lock:
        try:fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError:return 0
        c=config();token=private_read(TOKEN,128).decode().strip()
        require(TOKEN_FORMAT.fullmatch(token))
        try:
            items=validate_snapshot(fetch_configuration(c,token),c)
        except (OSError,ValueError,TypeError,KeyError,urllib.error.URLError):
            print("Configuration unavailable; existing mounts preserved",file=sys.stderr);return 1
        boot=Path("/proc/sys/kernel/random/boot_id").read_text().strip()
        owned=load_owned(c)
        def persist(d):
            atomic(STATE/"mounts.json",{"schema_version":1,"vmid":c["vmid"],"endpoint":c["endpoint"],"mounts":d})
        states=reconcile(c,items,owned,boot,persist=persist)
        report={"schema_version":1,"attachments":states}
        atomic(STATE/"status.json",{**report,"observed_at":int(time.time()),"boot_id":boot,
            "paths":{aid:a["guest_path"] for aid,a in items.items()}})
        try:request(c,token,"status",report)
        except (OSError,ValueError,TypeError,KeyError,urllib.error.URLError):
            print("Status reporting unavailable",file=sys.stderr)
        print("Reconciled",len(states),"attachments")
        return 0


if __name__=="__main__":
    try:sys.exit(main())
    except (Unsafe,OSError,ValueError,KeyError,TypeError,subprocess.SubprocessError):
        print("Guest agent failed safely; inspect configuration and journal",file=sys.stderr)
        sys.exit(1)
