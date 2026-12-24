"""A stand-in for SupportProxy's keydb.py (list/add/setflag/setvideo/remove/setname) for the tests."""
import json
import os
import sys

db = os.environ["FAKE_KEYDB"]
entries = json.load(open(db)) if os.path.exists(db) else {}
a = sys.argv[1:]
if a[:1] == ["list"]:
    for p2, e in entries.items():
        print(f"{e['port1']}/{p2} '{e['name']}' counts=0/0 connections=0 ts=0 flags=none")
elif a[:1] == ["stats"]:
    for p2 in json.load(open(db + ".online")) if os.path.exists(db + ".online") else []:
        e = entries[p2]
        print(f"{e['port1']}/{p2} '{e['name']}' user udp peer=1.2.3.4:5 uptime=125s rx=1 tx=0")
    sys.exit(0)
elif a[:1] == ["add"]:
    if any(a[1] in (e["port1"], p) or a[2] in (e["port1"], p) for p, e in entries.items()):
        sys.exit("Port already in use")
    entries[a[2]] = {"port1": a[1], "name": a[3], "pass": a[4], "video": [], "flags": []}
elif a[:1] == ["setflag"]:
    entries[a[1]]["flags"].append(a[2])
elif a[:1] == ["setvideo"]:
    entries[a[1]]["video"] = a[2:]
elif a[:1] == ["setviewerpass"]:
    entries[a[1]]["viewerpass"] = a[2]
elif a[:1] == ["setname"]:
    entries[a[1]]["name"] = a[2]
elif a[:1] == ["remove"]:
    if a[1] not in entries:
        sys.exit("No entry for port2 " + a[1])
    del entries[a[1]]
else:
    sys.exit("unknown")
json.dump(entries, open(db, "w"))
