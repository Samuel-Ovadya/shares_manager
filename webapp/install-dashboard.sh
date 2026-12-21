#!/usr/bin/env bash
# Install the dashboard only in the previously bootstrapped CT. No node API deployment.
set -Eeuo pipefail
[[ $EUID == 0 && -t 0 && $# == 1 && $1 =~ ^[1-9][0-9]{2,8}$ ]] || { echo 'Usage: bash install-dashboard.sh CTID (interactive PVE root)'; exit 1; }
ct=$1
cd -- "$(dirname -- "${BASH_SOURCE[0]}")"
sha256sum -c SHA256SUMS
bash install-webapp-lxc.sh --verify "$ct"
pct exec "$ct" -- /bin/sh -ec '
  command -v supervise-daemon >/dev/null
  for p in /opt/pveshare-web/dashboard /etc/init.d/pveshare-web /etc/conf.d/pveshare-web; do
    test ! -e "$p" && test ! -L "$p"
  done
  test ! -e /etc/runlevels/default/pveshare-web
'
echo "Install only the WebApp in CT $ct, port 8080. No authentication inside WebApp."
echo "Choose loopback for a local smoke test; choose all interfaces only if ingress is restricted to your trusted reverse proxy/admin network."
read -rp 'Bind address [127.0.0.1 or 0.0.0.0] (default 0.0.0.0): ' bind
bind=${bind:-0.0.0.0}
[[ $bind == 127.0.0.1 || $bind == 0.0.0.0 ]] || exit 1
read -rp 'Confirm restricted ingress and install the persistent CT service. Type INSTALL: ' confirm
[[ $confirm == INSTALL ]] || exit 1
tmp=$(mktemp)
created=0 service=0 conf=0 enabled=0 started=0 success=0
cleanup(){
  rc=$?
  trap - EXIT
  set +e
  rm -f "$tmp"
  if ((success==0)); then
    if ((started)); then
      pct exec "$ct" -- rc-service pveshare-web stop || {
        echo "Cleanup stopped: inspect CT service manually."; exit 1; }
    fi
    if ((enabled)); then pct exec "$ct" -- rc-update del pveshare-web default; fi
    if ((service)); then pct exec "$ct" -- rm -f /etc/init.d/pveshare-web; fi
    if ((conf)); then pct exec "$ct" -- rm -f /etc/conf.d/pveshare-web; fi
    if ((created)); then pct exec "$ct" -- rm -rf /opt/pveshare-web/dashboard; fi
  fi
  exit "$rc"
}
trap cleanup EXIT
pct exec "$ct" -- mkdir -m 0755 /opt/pveshare-web/dashboard
created=1
pct exec "$ct" -- mkdir -m 0755 /opt/pveshare-web/dashboard/public
for f in server.mjs node-client.mjs public/index.html public/app.js public/style.css; do
  pct push "$ct" "$f" "/opt/pveshare-web/dashboard/$f" --perms 0644
done
pct push "$ct" pveshare-web.openrc /etc/init.d/pveshare-web --perms 0755
service=1
printf 'PVESHARE_WEB_BIND=%s\nPVESHARE_WEB_PORT=8080\n' "$bind" > "$tmp"
pct push "$ct" "$tmp" /etc/conf.d/pveshare-web --perms 0644
conf=1
pct exec "$ct" -- /bin/sh -ec '
  chown -R root:root /opt/pveshare-web/dashboard
  chown root:root /etc/init.d/pveshare-web /etc/conf.d/pveshare-web
  su -s /bin/sh -c "test ! -w /opt/pveshare-web/dashboard && node --check /opt/pveshare-web/dashboard/server.mjs" pveshare-web
'
started=1
pct exec "$ct" -- rc-service pveshare-web start
# Verify application routes inside CT; no remote probes or fixture data.
pct exec "$ct" -- su -s /bin/sh -c 'node --input-type=module -e "
for(let i=0;i<20;i++){
  try {
    const health=await fetch(\"http://127.0.0.1:8080/api/v1/health\");
    const body=await health.json();
    if(!health.ok||body.ok!==true||body.read_only!==true)throw Error();
    const ui=await fetch(\"http://127.0.0.1:8080/\");
    if(!ui.ok||!(await ui.text()).includes(\"Share inventory\"))throw Error();
    if(!body.configured){
      const r=await fetch(\"http://127.0.0.1:8080/api/v1/dashboard\",{headers:{\"X-PVEShare-UI\":\"1\"}});
      if(r.status!==503||(await r.json()).error!==\"node-source-not-configured\")throw Error();
    }
    console.log(\"PASS: WebApp health and dashboard served; node source configured =\",body.configured); process.exit(0);
  }catch{await new Promise(r=>setTimeout(r,500));}
} process.exit(1)"' pveshare-web
pct exec "$ct" -- rc-update add pveshare-web default
enabled=1
success=1
echo "PASS: dashboard installed and running inside CT $ct on TCP 8080 (container boot service enabled)."
echo "No host service, networking, node API, certificates or guest changes."
