"""Host-side HTTP test client; no extra process or package in the WebApp CT."""
import http.client
import ipaddress
import json
from pathlib import Path
import secrets
import subprocess
import sys
import time


class Client:
    def __init__(self, ct, node, origin):
        # Verify the exact configured endpoint belongs to the selected running CT.
        cfg = dict(line.split("=", 1) for line in
                   Path("/etc/pveshare-api/api.conf").read_text().splitlines()
                   if line and not line.startswith("#"))
        self.host = str(ipaddress.IPv4Address(cfg["PVESHARE_API_CLIENT"]))
        self.source = str(ipaddress.IPv4Address(cfg["PVESHARE_API_BIND"]))
        addresses = subprocess.check_output(
            ["pct", "exec", ct, "--", "ip", "-4", "addr", "show"], text=True)
        assert any(line.strip().startswith("inet " + self.host + "/")
                   for line in addresses.splitlines()), "CT IP differs from API configuration"
        self.node = node
        self.headers = {"X-PVEShare-UI": "1", "Content-Type": "application/json",
                        "Origin": origin}

    def request(self, path, message=None, headers=None):
        conn = http.client.HTTPConnection(self.host, 8080, timeout=90, source_address=(self.source, 0))
        try:
            conn.request("GET" if message is None else "POST", path,
                         body=None if message is None else json.dumps(message),
                         headers=self.headers if headers is None else headers)
            response = conn.getresponse()
            body = response.read(16 * 1024 * 1024 + 1)
            assert len(body) <= 16 * 1024 * 1024, "HTTP response too large"
            return response.status, body
        finally:
            conn.close()

    def call(self, path, message=None):
        status, raw = self.request(path, message)
        data = json.loads(raw)
        assert status == 200 and (path == "/api/v1/dashboard" or data.get("ok") is True), (
            status, data.get("error"))
        return data

    def op(self, command, **fields):
        return self.call("/api/v1/ops", dict(node=self.node, command=command, **fields))

    def submit(self, prepared, attempts=90, interval=2):
        operation = self.op("enqueue", request=prepared["request"],
                            approval_digest=prepared["approval_digest"])["operation"]
        oid = operation["request"]["operation_id"]
        for _ in range(attempts):
            rec = self.op("get-operation", operation_id=oid)["operation"]
            state = rec["state"]
            if state["status"] not in ("queued", "running"):
                print(rec["request"]["operation_type"], state["status"], state.get("result_code"), flush=True)
                assert state["status"] == "succeeded", (oid, state.get("result_code"))
                return rec
            time.sleep(interval)
        raise RuntimeError("Pending or uncertain; inspect operation " + oid)


def smoke(c, mode):
    for _ in range(20):
        try:
            health = c.call("/api/v1/health")
            if health.get("configured") and health.get("write_enabled"):
                break
        except (OSError, http.client.HTTPException, ValueError, AssertionError):
            pass
        time.sleep(1)
    else:
        raise RuntimeError("WebApp did not become configured and write-enabled")
    status, page = c.request("/")
    assert status == 200 and b"Share inventory" in page
    dashboard = c.call("/api/v1/dashboard")
    assert any(n["node"] == c.node and n["current"] for n in dashboard["nodes"]), "No verified current node observation"
    assert isinstance(c.op("catalog")["shares"], list)
    status, _ = c.request("/api/v1/ops", dict(node=c.node, command="catalog"),
                          dict(c.headers, Origin="http://wrong.invalid"))
    assert status == 403
    print("PASS: WebApp, live observation, broker catalog and origin gate")
    if mode == "--write":
        sid = secrets.token_hex(16)
        print("Disposable share ID:", sid, flush=True)
        created = c.op("create-share", share_id=sid, name="pveshare-smoke-"+sid[:8],
                       server="nas.invalid", policy="manual")
        assert created["share"]["revision"] == 1
        assert c.op("set-policy", share_id=sid, expected_revision=1,
                    policy="on-demand")["share"]["revision"] == 2
        c.submit(c.op("prepare-preview", share_id=sid, expected_revision=2), 60, 1)
        print("PASS: desired catalog creation/revision, durable queue and worker preview")


def lifecycle_record(c, sid, name, server):
    records = c.op("catalog")["shares"]
    record = next((r for r in records if r["id"] == sid), None)
    assert record is not None, "Desired share is absent"
    assert record["name"] == name and record["server"] == server, "SMB endpoint mismatch"
    assert record["distribution"] == "selected-nodes" and record["nodes"] == {
        c.node: {"mount_policy": "on-demand"}}, "Not a local on-demand test share"
    return record


def check_reuse(c, sid, name, server):
    record = lifecycle_record(c, sid, name, server)
    dashboard = c.call("/api/v1/dashboard")
    assert dashboard["mode"] == "standalone", "Reuse test requires standalone mode"
    node = next(n for n in dashboard["nodes"] if n["node"] == c.node)
    assert node["current"] and node["complete_for_absence"] and node["catalog_matches"], (
        "No complete, current matching catalog observation")
    row = next(r for r in node["shares"] if r["id"] == sid)
    assert row["registration"] == "absent" and row["service_enabled"] is not True, (
        "Share is still registered or startup-enabled")
    assert row["desired_revision"] == record["revision"], "Catalog revision changed"
    for attachment in node["attachments"]:
        if attachment["share_id"] == sid:
            assert (attachment["registration"] == "not-observed" and not attachment["configured"]
                    and attachment["desired_attached"] is False and attachment["startup_enabled"] is False
                    and not attachment["service_enabled"]), "Share still has an active or desired attachment"
    return record


def lifecycle(c, phase, sid, name, server, typ, guest, path):
    if phase == "create":
        r = c.op("create-share", share_id=sid, name=name, server=server, policy="on-demand")
        assert r["share"]["id"] == sid
        print("Created disposable desired share", sid)
        return
    if phase == "reuse":
        record = check_reuse(c, sid, name, server)
        print("Reusing decommissioned desired share", sid, "revision", record["revision"], flush=True)
        return
    assert phase == "cycle"
    aid = secrets.token_hex(16)
    print("Disposable attachment ID:", aid, flush=True)
    rev = lifecycle_record(c, sid, name, server)["revision"]
    ar = 1

    def share(action):
        return c.submit(c.op("prepare-action", share_id=sid, expected_revision=rev, action=action))

    def attachment(action):
        return c.submit(c.op("prepare-attachment-action", attachment_id=aid, expected_revision=ar, action=action))

    def policy(value):
        nonlocal rev
        rev = c.op("set-policy", share_id=sid, expected_revision=rev, policy=value)["share"]["revision"]
        preview = c.submit(c.op("prepare-preview", share_id=sid, expected_revision=rev))
        c.submit(c.op("prepare-startup-apply", share_id=sid, expected_revision=rev,
                      preview_id=preview["request"]["operation_id"]))

    def attachment_policy(desired, startup):
        nonlocal ar
        ar = c.op("set-attachment-policy", attachment_id=aid, expected_revision=ar,
                  desired_attached=desired, startup_enabled=startup)["attachment"]["revision"]

    share("share-register")
    share("share-mount")
    policy("always")
    r = c.op("create-attachment", attachment_id=aid, share_id=sid, guest_type=typ,
             vmid=guest, guest_path=path, subdir="")
    assert r["attachment"]["id"] == aid
    attachment("attachment-register")
    attachment_policy(True, False)
    attachment("attachment-attach")
    attachment_policy(True, True)
    attachment("attachment-enable-startup")
    attachment_policy(True, False)
    attachment("attachment-disable-startup")
    attachment_policy(False, False)
    attachment("attachment-detach")
    attachment("attachment-remove")
    policy("on-demand")
    share("share-unmount")
    share("share-remove")
    print("PASS: register/mount/startup, guest register/attach/startup/detach/remove, unmount and local share removal. Desired records and queue evidence retained.")


if __name__ == "__main__":
    ct, node, origin, phase, *args = sys.argv[1:]
    client = Client(ct, node, origin)
    if phase == "smoke":
        smoke(client, *args)
    else:
        lifecycle(client, phase, *args)
