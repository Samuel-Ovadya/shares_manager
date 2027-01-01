"""Run with python3 test_cli.py v2/pve_share_manager.sh as an unprivileged Linux user."""
import fcntl, json, os, subprocess, sys, tempfile, time
from pathlib import Path

source = Path(sys.argv[1]).read_bytes()
if os.geteuid()==0:
    sys.exit("Run unprivileged with a trusted copy of the script")
subprocess.run(['bash','-n',sys.argv[1]],check=True)
mocks = r'''
CONFIG_DIR=$PWD/shares
CREDENTIALS_DIR=$PWD/creds
ATTACHMENTS_DIR=$PWD/attachments
SYSTEMD_DIR=$PWD/system
LOCK_DIR=$PWD/locks
MOUNT_BASE=$PWD/mnt
require_root() { :; }
if [[ $BARRIER == 1 ]]; then
        touch "ready.$$"
        for ((i=0;i<150;i++)); do
            local -a peers=(ready.*)
            (( ${#peers[@]} >= 2 )) && break
            sleep 0.02
        done
    fi

initialize_directories() { :; }
install_dependencies() { :; }
mount_preflight_modes() { printf "%s %s\n" "$FILE_MODE" "$DIR_MODE"; }
systemctl() {
    echo "$*" >> calls
    if [[ $LOCK_CHECK == 1 ]]; then
        case "$1" in
            enable|disable|start|stop|daemon-reload)
                if flock -n "$LOCK_DIR/registration.lock" true; then
                    echo "registration lock missing at $1" >> calls; return 1
                fi
                if ! flock -n "$LOCK_DIR/attachments.lock" true; then
                    echo "callback lock blocked at $1" >> calls; return 1
                fi
                echo "lock-check $1" >> calls ;;
        esac
    fi
    case "$1" in
        start)
            if [[ $CALLBACK == 1 && $2 == share-manager@*.service ]]; then
                local callback_id="${2#share-manager@}"
                bash cli --json mount "${callback_id%.service}" || return 1
            fi ;;
        is-active) [[ $ACTIVE == 1 ]] && return 0; return 3 ;;
        is-enabled) [[ $BUS_DOWN ]] && return 1; if [[ $POLICY_ENABLED == 1 ]]; then echo enabled; return 0; fi; echo disabled; return 1 ;;
        daemon-reload) return "${RELOAD:-0}" ;;
    esac
}
mountpoint() { return "${MP:-32}"; }
mount() { [[ -z ${MOUNT_DIAG:-} ]] || printf "%s\n" "$MOUNT_DIAG" >&2; return 1; }
umount() { echo umount >> calls; return 1; }
fuser() { return 1; }
findmnt() { if [[ $* == *FSTYPE ]]; then echo cifs; else echo //nas/Media; fi; }
pct() { echo "pct $*" >> calls; if [[ $1 == config ]]; then cat guest; elif [[ $1 == status ]]; then echo "status: ${GUEST_STATUS:-running}"; elif [[ ${SET:-0} == 0 && ${APPLY:-0} == 1 ]]; then
    if [[ $3 == --delete ]]; then : > guest; else echo "${3#--}: $4" > guest; fi
    else return "${SET:-0}"; fi; }
qm() { pct "$@"; }
pvesh() { echo "pvesh $*" >> calls; }
'''
script = source.decode().replace('open("/proc/self/mountinfo"','open("mountinfo"').replace('/etc/pve/local/','pve/local/').replace('/etc/pve/.vmlist','pve/.vmlist').replace('/etc/pve/.members','pve/.members').replace('/etc/pve/mapping/directory.cfg','pve/mapping/directory.cfg').replace('\nmain "$@"',mocks+'\nmain "$@"')
failures = []
def check(title, ok):
    print(('PASS ' if ok else 'GAP  ')+title)
    if not ok:
        failures.append(title)

with tempfile.TemporaryDirectory() as tmp:
    root = Path(tmp)
    for d in 'shares creds attachments system locks mnt'.split():
        (root/d).mkdir()
    (root/'cli').write_text(script)
    (root/'guest_identity.py').write_text("""import json, sys, hashlib
from pathlib import Path
def lookup(node, kind, vmid):
    try:
        row=json.loads(Path('pve/.vmlist').read_text())['ids'][vmid]
        if row['node']==node and row['type']==('qemu' if kind=='vm' else 'lxc'):
            return hashlib.sha256((kind+':'+vmid).encode()).hexdigest()
    except (OSError, KeyError, ValueError):
        pass
    return None
if __name__=='__main__':
    result=lookup(*sys.argv[2:])
    if result is None:
        sys.exit(1)
    print(result)
""")
    (root/'pve').mkdir()
    owners=root/'pve'/'.vmlist'
    local_node='test-node'
    (root/'pve'/'.members').write_text(json.dumps({'nodelist':{local_node:{'local':1}}}))
    def set_owners(remote=False):
        owners.write_text(json.dumps({'ids':{
            '101':{'node':'remote-node' if remote else local_node,'type':'lxc'},
            '102':{'node':local_node,'type':'qemu'},
            '104':{'node':local_node,'type':'lxc'}}}))
    set_owners()
    (root/'mountinfo').write_text('1 0 0:1 / / rw - ext4 /dev/root rw\n')
    for tool in ['pct','qm','systemctl','pvesh']:
        f=root/tool
        f.write_text("""#!/bin/bash
echo "${0##*/} $*" >> calls
case "$1" in
    config) cat guest ;;
    status) echo "status: ${GUEST_STATUS:-running}" ;;
    exec) cat runtime ;;
    get) cat mapping ;;
    guest) cat agent ;;
    is-enabled) [[ $UNIT ]] || exit 4; echo "$UNIT"; [[ $UNIT != not-found ]] || exit 4 ;;
    is-active) echo "${ACTIVE_STATE:-inactive}"; exit 3 ;;
    *) exit 1 ;;
esac
""")
        f.chmod(0o700)
    guest = root/'guest'
    guest.touch()
    calls = root/'calls'
    def cli(*args, **env):
        calls.write_text('')
        result = subprocess.run(['bash','cli','--json',*args],cwd=root,
            env=dict(PATH=str(root)+':/usr/bin:/bin',TMPDIR=tmp,LC_ALL='C',**env),
            input='fake-test-value\n',text=True,capture_output=True,timeout=6)
        try:
            obj=json.loads(result.stdout)
        except ValueError:
            return dict(raw=result.stdout,code=result.returncode)
        assert obj['exit_code']==result.returncode, result
        return obj
    def add(name, host='nas', *args, **env):
        return cli('shares','--name',name,'--dsm-ip',host,'--username','audit','--password-stdin',*args,**env)
    def inventory():
        return cli('list')['shares']
    if "--startup-slice" in sys.argv:
        assert add("Media")["ok"]
        sid=inventory()[0]["id"]
        assert cli("attachment","--share",sid,"--type","vm","--vmid","102")["ok"]
        d=cli("status",ACTIVE_STATE="activating",UNIT="enabled")
        check("Transitional startup service is observable without warning",d["ok"] and not d["errors"] and d["attachments"][0]["service_active"]=="activating")
        sys.exit(bool(failures))
    if "--attachment-slice" in sys.argv:
        assert add("Media")["ok"]
        row=inventory()[0]
        sid,path=row["id"],row["mount_point"]
        result=cli("attachment","--share",sid,"--type","lxc","--vmid","101","--guest-path","/mnt/data")
        assert result["ok"],result
        aid=result["resource"]["id"]
        (root/"mountinfo").write_text(f"1 0 0:1 / / rw - ext4 /dev/root rw\n2 1 0:4 / {path} rw - cifs //nas/Media rw\n")
        check("Guard refuses running CT attach",not cli("attach",aid,"--require-stopped",MP="0",GUEST_STATUS="running",APPLY="1")["ok"] and "pct set" not in calls.read_text())
        check("Guard allows stopped CT attach",cli("attach",aid,"--require-stopped",MP="0",GUEST_STATUS="stopped",APPLY="1")["ok"])
        observed=cli("status",GUEST_STATUS="stopped")
        check("Stopped CT reports configured device, absent runtime",observed["attachments"][0]["configured"] and observed["attachments"][0]["runtime"]=="absent" and "pct exec" not in calls.read_text())
        check("Guard refuses running CT detach",not cli("detach",aid,"--require-stopped",GUEST_STATUS="running",APPLY="1")["ok"] and "pct set" not in calls.read_text())
        check("Guard allows stopped CT detach",cli("detach",aid,"--require-stopped",GUEST_STATUS="stopped",APPLY="1")["ok"])
        sys.exit(bool(failures))
    check('Empty inventory',inventory()==[])
    check('Combined status flags accepted in either order',all(cli('status',*flags)['ok'] for flags in [('--probe-vms','--check-connectivity'),('--check-connectivity','--probe-vms')]))
    a=add('Media')
    check('Register without mounting or enabling',a['ok'] and calls.read_text().strip()=='daemon-reload')
    check('Registration returns structured share identity',a['resource']=={'type':'share','id':inventory()[0]['id']})
    row=inventory()[0]
    sid=row['id']
    path=row['mount_point']
    check('Credentials private and absent from output',(root/'creds'/sid).stat().st_mode & 0o777 == 0o600 and 'fake-test-value' not in str((a,row)))
    denied=cli('mount',sid,MOUNT_DIAG='mount error(13): Permission denied')
    check('Explicit CIFS access denied is typed',not denied['ok'] and denied['result_code']=='access-denied' and denied['resource']['id']==sid)
    failure=cli('mount',sid,MOUNT_DIAG='arbitrary helper output fake-test-value')
    check('Unknown mount failure is not authentication proof',not failure['ok'] and failure['result_code']=='mount-failed' and 'fake-test-value' not in failure['output'])
    credential=root/'creds'/sid
    credential.rename(credential.with_suffix('.saved'))
    missing=cli('mount',sid)
    check('Missing credential is distinct from access denied',not missing['ok'] and missing['result_code']=='credential-missing')
    credential.with_suffix('.saved').rename(credential)
    check('Bulk mount failure is not attributed to one share','result_code' not in cli('mount', MOUNT_DIAG='mount error(13): Permission denied'))
    check('Unavailable systemd represented as unknown',row['service_enabled'] is None)
    (root/'mountinfo').write_text(f'22 1 0:44 / {path} rw - ext4 /dev/local rw\n')
    check('Foreign filesystem never reported as expected share',inventory()[0]['mounted'] is not True)
    (root/'mountinfo').write_text('')
    check('Inspection failure cannot confirm unmounted',not cli('unmount',sid,MP='1')['ok'])
    check('Busy noninteractive unmount fails safely',not cli('unmount',sid,MP='0')['ok'] and calls.read_text().strip()=='umount')
    opts=['attachment','--share',sid,'--type','lxc','--vmid','101','--guest-path','/mnt/data']
    check('Reject parent traversal',not cli(*opts,'--subdir','../outside')['ok'])
    reg=cli(*opts)
    check('Register attachment without guest mutation',reg['ok'] and not calls.read_text())
    check('Registration returns structured attachment identity',reg['resource']['type']=='attachment')
    record=next((root/'attachments').glob('*.conf'))
    aid=record.stem
    check('Attachment resource matches record',reg['resource']['id']==aid)
    set_owners(remote=True)
    remote=cli('status')['attachments'][0]
    check('Remote guest is not probed or reported as absent',remote['ownership']=='remote' and remote['owner_node']=='remote-node' and remote['configured'] is None and remote['runtime']=='unknown' and remote['service_enabled'] is None and 'pct ' not in calls.read_text() and 'share-attachment@' not in calls.read_text())
    check('Remote attachment mutations are refused before changes',all(not cli(action,aid)['ok'] and not calls.read_text() for action in ('attach','detach','enable-attachment','disable-attachment','remove-attachment')))
    check('Remote attachment registration refused',not cli(*opts,'--subdir','remote')['ok'] and not calls.read_text())
    owners.unlink()
    unknown=cli('status')['attachments'][0]
    check('Unavailable ownership is explicit and prevents probes',unknown['ownership']=='unknown' and unknown['owner_node'] is None and 'pct ' not in calls.read_text())
    check('Unknown ownership blocks mutation',not cli('attach',aid)['ok'] and not calls.read_text())
    set_owners()
    check('Local ownership restored after migration',cli('status')['attachments'][0]['ownership']=='local')
    # Hold the common local infrastructure lock. Mount/unmount must both wait
    # for the same lock used by attachment core operations.
    for operation in ('mount','unmount'):
        calls.write_text('')
        with (root/'locks'/'attachments.lock').open('a') as lock:
            fcntl.flock(lock,fcntl.LOCK_EX)
            worker=subprocess.Popen(['bash','cli','--json',operation,sid],cwd=root,
                env=dict(PATH=str(root)+':/usr/bin:/bin',TMPDIR=tmp,LC_ALL='C',MP='0'),
                stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True)
            time.sleep(0.25)
            waiting=worker.poll() is None and not calls.read_text()
            fcntl.flock(lock,fcntl.LOCK_UN)
            output,_=worker.communicate(timeout=6)
        check(operation+' waits for common infrastructure lock',waiting and json.loads(output)['resource']['id']==sid)

    # Service mutations retain the registration lock but leave the core lock
    # available to synchronous systemd callbacks. The start mock actually
    # invokes the CLI mount command in a separate Bash process.
    result=cli('shares','--name',sid,'--enable',MP='0',LOCK_CHECK='1',CALLBACK='1')
    check('Share enable holds registration lock across systemd callback',
          result['ok'] and 'lock-check enable' in calls.read_text() and 'lock-check start' in calls.read_text())
    result=cli('shares','--name',sid,'--disable',ACTIVE='1',LOCK_CHECK='1',POLICY_ENABLED='1')
    check('Share disable holds registration lock without blocking stop callback',
          result['ok'] and 'lock-check stop' in calls.read_text() and 'lock-check disable' in calls.read_text())
    # A competing attachment startup operation must not even rewrite units
    # until the registration lock is released.
    calls.write_text('')
    with (root/'locks'/'registration.lock').open('a') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX)
        worker=subprocess.Popen(['bash','cli','--json','enable-attachment',aid],cwd=root,
            env=dict(PATH=str(root)+':/usr/bin:/bin',TMPDIR=tmp,LC_ALL='C',MP='0',APPLY='1',LOCK_CHECK='1'),
            stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True)
        time.sleep(0.25)
        waiting=worker.poll() is None and not calls.read_text()
        fcntl.flock(lock,fcntl.LOCK_UN)
        output,_=worker.communicate(timeout=6)
    check('Attachment startup waits for registration lock and permits callback',
          waiting and json.loads(output)['ok'] and 'lock-check start' in calls.read_text()
          and 'lock-check daemon-reload' in calls.read_text())
    result=cli('disable-attachment',aid,ACTIVE='1',APPLY='1',LOCK_CHECK='1',POLICY_ENABLED='1')
    check('Attachment disable holds registration lock and permits callback',
          result['ok'] and 'lock-check stop' in calls.read_text() and 'lock-check disable' in calls.read_text())
    check('Reject identical registration',not cli(*opts)['ok'])
    check('Prevent referenced share removal',not cli('remove',sid,'--yes')['ok'])
    check('Attach to free slot',cli('attach',aid,MP='0',APPLY='1')['ok'] and 'pct set 101 --mp0 ' in calls.read_text())
    base='1 0 0:1 / / rw - ext4 /dev/root rw\n'
    (root/'mountinfo').write_text(base+f'2 1 0:4 / {path} rw - cifs //nas/Media rw\n')
    (root/'runtime').write_text(base+'2 1 0:4 / /mnt/data rw - cifs //nas/Media rw\n')
    observed=cli('status',UNIT='enabled')
    check('Exact host and guest identity',observed['shares'][0]['mounted'] and observed['attachments'][0]['runtime']=='matching')
    (root/'runtime').write_text(base)
    observed=cli('status',UNIT='disabled')
    check('Manual unmount and disabled startup remain visible',observed['attachments'][0]['runtime']=='absent' and observed['attachments'][0]['configured'] and observed['shares'][0]['service_enabled'] is False)
    (root/'runtime').unlink()
    guest.write_text('')
    data=cli('attachments')
    check('Structured attachment inventory',isinstance(data.get('attachments'),list))
    check('Empty guest config overrides recorded attachment',data['attachments'][0]['configured'] is False and data['attachments'][0]['runtime']=='unknown' and 'pct config' in calls.read_text())
    guest.write_text(f'mp0: {path}-other,mp=/mnt/data2\n')
    check('Reject prefix-only LXC identity',not cli('attach',aid,MP='0')['ok'])
    check('Refuse mismatched LXC detach',not cli('detach',aid)['ok'] and 'pct set' not in calls.read_text())
    guest.write_text(f'mp0: {path},mp=/mnt/data\n')
    check('Failed guest edit retains attachment',not cli('detach',aid,SET='1')['ok'] and 'ATTACHED=1' in record.read_text())
    check('Detect unchanged guest after successful command',not cli('detach',aid)['ok'])
    check('Verified detach',cli('detach',aid,APPLY='1')['ok'] and 'ATTACHED=0' in record.read_text())
    guest.write_text(f'mp0: {path},mp=/mnt/data\\n')
    check('Recheck detached record before reporting success',not cli('detach',aid)['ok'] or 'pct config' in calls.read_text())
    guest.write_text('')
    check('Successful command with unchanged attach target fails',not cli('attach',aid,MP='0')['ok'])
    # Exercise the nested detach -> disable -> remove call chain. A leaked
    # RETURN trap previously closed stdout after the inner function returned.
    cleanup_opts=['attachment','--share',sid,'--type','lxc','--vmid','104','--guest-path','/mnt/cleanup']
    check('Register cleanup test attachment',cli(*cleanup_opts)['ok'])
    cleanup_record=next(f for f in (root/'attachments').glob('*.conf') if f!=record)
    cleanup_id=cleanup_record.stem
    cleanup_unit=root/'system'/f'share-attachment@{cleanup_id}.service'
    cleanup_unit.touch()
    check('Attach cleanup test guest',cli('attach',cleanup_id,MP='0',APPLY='1')['ok'])
    result=cli('disable-attachment',cleanup_id,APPLY='1')
    check('Disable attachment preserves stdout and reports success',result['ok'] and 'Startup disabled' in result.get('output','') and 'ATTACHED=0' in cleanup_record.read_text())
    result=cli('remove-attachment',cleanup_id,LOCK_CHECK='1')
    check('Remove attachment preserves stdout and confirms deletion',result['ok'] and 'configuration removed' in result.get('output','') and not cleanup_record.exists() and not cleanup_unit.exists())
    guest.write_text('')
    vmopts=['attachment','--share',sid,'--type','vm','--vmid','102','--guest-path','/mnt/files']
    check('Register VM guest path',cli(*vmopts)['ok'])
    vmfile=next(f for f in (root/'attachments').glob('*.conf') if f!=record)
    tag='sm'+vmfile.stem[:12]
    guest.write_text(f'virtiofs2: dirid={tag},cache=auto\n')
    node=cli('status')['node']
    def vm(*args):
        return next(x for x in cli('status',*args)['attachments'] if x['type']=='vm')
    def mapping(target):
        (root/'mapping').write_text(json.dumps([dict(id=tag,map=[dict(node=node,path=target)])]))
    mapping(path+'-old')
    check('Wrong VirtIO-FS mapping detected',vm()['mapping_matches'] is False)
    mapping(path)
    item=vm()
    check('VM agent opt-in and observed slot',item['attached'] and item['observed_slot']=='2' and 'qm guest exec' not in calls.read_text())
    check('Unavailable agent leaves runtime unknown',vm('--probe-vms')['runtime']=='unknown')
    def agent(table, truncated=False):
        (root/'agent').write_text(json.dumps({'exitcode':0,'out-data':table,'out-truncated':truncated}))
    agent(base+f'3 1 0:8 / /mnt/files rw - virtiofs {tag} rw\n')
    check('VM runtime verified by exact tag and path',vm('--probe-vms')['runtime']=='matching')
    agent(base, True)
    check('Truncated guest response cannot imply absence',vm('--probe-vms')['runtime']=='unknown')
    agent(base)
    check('Manual VM unmount detected',vm('--probe-vms')['runtime']=='absent')
    agent(base+f'3 1 0:8 / /mnt/files rw - virtiofs {tag} rw\n')
    item=vm('--probe-vms')
    check('Runtime inspection reports observed paths',item['observed_guest_paths']==['/mnt/files'])
    vmfile.write_text(vmfile.read_text().replace('GUEST_PATH=/mnt/files',"GUEST_PATH=''"))
    check('Empty registered path is discovered from exact tag',vm('--probe-vms')['runtime']=='matching' and vm('--probe-vms')['observed_guest_paths']==['/mnt/files'])
    agent(base+f'3 1 0:8 / /mnt/files rw - virtiofs {tag}other rw\n')
    check('Similar tag does not match',vm('--probe-vms')['runtime']=='absent' and vm('--probe-vms')['observed_guest_paths']==[])
    agent(base+f'3 1 0:8 / /mnt/files rw - virtiofs {tag} rw\n')
    obj=cli('status','--probe-vms',UNIT='not-found')
    check('Missing systemd unit is observed rather than a probe failure',all(x['service_enabled'] is False and x['unit_file_state']=='not-found' for x in obj['shares']+obj['attachments']) and not any('systemctl' in e for e in obj['errors']))
    direct=root/'pve'/'local'/'qemu-server'
    direct.mkdir(parents=True)
    (direct/'102.conf').write_text(f'agent: 1\nvirtiofs2: dirid={tag},cache=auto\n\n[PENDING]\nvirtiofs3: dirid={tag}\n')
    dirmap=root/'pve'/'mapping'
    dirmap.mkdir(parents=True)
    (dirmap/'directory.cfg').write_text(f'{tag}\n        map node={node},path={path}\n        description Test share\n')
    item=vm('--probe-vms')
    check('Direct current config and mapping exclude pending section',item['attached'] and item['observed_slot']=='2' and 'qm config' not in calls.read_text() and 'pvesh get' not in calls.read_text())
    (dirmap/'directory.cfg').write_text('unexpected format\n')
    check('Unrecognized direct mapping falls back to API',vm()['mapping_matches'] and 'pvesh get /cluster/mapping/dir ' in calls.read_text())
    # Two independent attachments on the same VM must share a single read-only guest probe.
    check('Register second VM attachment for inspection',cli('attachment','--share',sid,'--type','vm','--vmid','102','--guest-path','/mnt/second')['ok'])
    second=next(f for f in (root/'attachments').glob('*.conf') if f not in (record,vmfile))
    secondtag='sm'+second.stem[:12]
    (direct/'102.conf').write_text(f'agent: 1\nvirtiofs2: dirid={tag}\nvirtiofs3: dirid={secondtag}\n')
    (dirmap/'directory.cfg').write_text(f'{tag}\n        map node={node},path={path}\n{secondtag}\n        map node={node},path={path}\n')
    agent(base+f'3 1 0:8 / /mnt/files rw - virtiofs {tag} rw\n4 1 0:9 / /mnt/second rw - virtiofs {secondtag} rw\n')
    rows=[x for x in cli('status','--probe-vms')['attachments'] if x['type']=='vm']
    check('One guest probe for two VM attachments',len(rows)==2 and all(x['runtime']=='matching' and x['mapping_matches'] for x in rows) and calls.read_text().count('qm guest exec')==1)
    (dirmap/'directory.cfg').write_text('invalid data\n')
    (root/'mapping').write_text(json.dumps([dict(id=t,map=[dict(node=node,path=path)]) for t in (tag,secondtag)]))
    rows=[x for x in cli('status')['attachments'] if x['type']=='vm']
    check('One mapping API inventory for two attachments',all(x['mapping_matches'] for x in rows) and calls.read_text().count('pvesh get')==1)
    second.unlink()
    (dirmap/'directory.cfg').unlink()
    (direct/'102.conf').unlink()
    vmfile.unlink()
    other=root/'attachments'/('b'*32+'.conf')
    other.write_text('ATTACHMENT_ID='+'b'*32+'\nTYPE=vm\nVMID=102\nSHARE_ID=elsewhere\nSLOT=1\nHOST_PATH=/test\nDIRID=smtest\nATTACHED=1\n')
    guest.write_text('virtiofs1: dirid=smtest2,cache=auto\n')
    check('Preserve unrelated VM device with longer mapping ID',not cli('detach',other.stem)['ok'] and 'pct set' not in calls.read_text())
    cli('remove',sid,'--yes')
    other.write_text(other.read_text().replace('elsewhere','different'))
    record.unlink()
    check('Unknown unit policy blocks removal',not cli('remove',sid,'--yes',BUS_DOWN='1')['ok'] and (root/'shares'/(sid+'.conf')).exists())
    check('Remove selected share',cli('remove',sid,'--yes')['ok'] and not (root/'shares'/(sid+'.conf')).exists())
    check('Share removal checks correct service with unrelated attachment',f'is-active --quiet share-manager@{sid}.service' in calls.read_text())
    add('Media')
    sid=inventory()[0]['id']
    explicit='a'*32
    result=add('Cluster','nas','--id',explicit)
    check('Explicit cluster share ID preserved',result['ok'] and result['resource']=={'type':'share','id':explicit} and any(x['id']==explicit for x in inventory()))
    check('Explicit ID requires strict syntax and full definition',not add('Bad','nas','--id','../escape')['ok'] and not cli('shares','--name','Bad','--id','c'*32)['ok'])
    check('Reject same endpoint under a different explicit ID',not add('Cluster','nas','--id','d'*32,'--overwrite')['ok'])
    check('Reject reusing explicit ID for another endpoint',not add('Cluster','nas2','--id',explicit,'--overwrite')['ok'])
    check('Explicit same-ID overwrite allowed',add('Cluster','nas','--id',explicit,'--overwrite')['ok'])
    attachment_id='e'*32
    explicit_opts=['attachment','--share',explicit,'--type','lxc','--vmid','104','--guest-path','/mnt/cluster']
    result=cli(*explicit_opts,'--id',attachment_id)
    check('Explicit attachment ID preserved',result['ok'] and result['resource']=={'type':'attachment','id':attachment_id})
    check('Explicit attachment ID collision refused',not cli(*explicit_opts,'--subdir','other','--id',attachment_id)['ok'])
    check('Explicit attachment removal retains share',cli('remove-attachment',attachment_id)['ok'] and (root/'shares'/(explicit+'.conf')).exists())
    check('Explicit share removal',cli('remove',explicit,'--yes')['ok'])

    add(sid,'nas','--overwrite')
    check('UUID overwrite retains SMB name',inventory()[0]['name']=='Media')
    add('Docs')
    add('Docs','nas2')
    check('Reject ambiguous display names','ambiguous' in cli('unmount','Docs')['output'])
    check('Failed unit installation leaves no unreported registration',not add('Partial',RELOAD='1')['ok'] and all(s['name']!='Partial' for s in inventory()))
    race_env=dict(PATH=str(root)+':/usr/bin:/bin',TMPDIR=tmp,LC_ALL='C',BARRIER='1')
    workers=[subprocess.Popen(['bash','cli','shares','--name','Race','--dsm-ip','nas','--username','audit','--password-stdin'],cwd=root,env=race_env,stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True) for _ in range(2)]
    for w in workers:
        w.stdin.write('fake-test-value\n')
        w.stdin.flush()
    for w in workers:
        w.communicate(timeout=8)
    assert all(w.returncode in (0,1) for w in workers)
    assert len(list(root.glob('ready.*')))==2
    check('Concurrent registration creates one logical share',sum(x['name']=='Race' for x in inventory())==1)
    spaced=str(root/'mnt'/'with spaces')
    check('Escaped fields round trip',add('Spaces','nas','--mount-point',spaced)['ok'] and any(x['mount_point']==spaced for x in inventory()))
    check('Shared mount target rejected',not add('Duplicate','nas','--mount-point',spaced)['ok'])
    legacy=root/'attachments'/'legacy.conf'
    selected=next(x for x in inventory() if x['id']==sid)
    legacy.write_text(f"TYPE=lxc\nVMID=104\nSLOT=0\nHOST_PATH={selected['mount_point']}/dir\nSHARE_ID={sid}\nGUEST_PATH=/mnt/files\n")
    check('Migration requires explicit apply',not cli('migrate-attachments')['ok'] and legacy.exists())
    check('Explicit migration preserves subdirectory',cli('migrate-attachments','--apply')['ok'] and not legacy.exists() and any(a['subdir']=='dir' for a in cli('status')['attachments']))
    (root/'shares'/'zz.conf').write_text('SHARE_ID=zz\nSHARE_NAME=Last\nUSERNAME=test\nDSM_IP=nas\nMOUNT_POINT=/mnt/last\n')
    (root/'shares'/'broken.conf').write_text('SHARE_ID=broken\n')
    (root/'shares'/'invalid.conf').write_text("touch rejected\n")
    obj=cli('list')
    check('Invalid file reported without execution',not (root/'rejected').exists() and any('invalid.conf' in e for e in obj['errors']))
    check('Incomplete record cannot borrow another share identity',not any(x['id']=='broken' and x.get('mount_point') for x in obj.get('shares',[])))
    legacy=root/'attachments'/'old.conf'
    legacy.write_text('TYPE=lxc\nVMID=104\nSLOT=0\nHOST_PATH=/test\nSHARE_ID=old\nGUEST_PATH=/mnt/files\n')
    obj=cli('status')
    check('List leaves legacy data untouched',legacy.exists())
    check('Single JSON document with legacy records','raw' not in obj)
print(len(failures),'gaps')
sys.exit(bool(failures))
