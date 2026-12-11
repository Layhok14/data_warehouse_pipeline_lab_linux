import json, os
p = os.path.expanduser("~/.docker/config.json")
with open(p) as f:
    d = json.load(f)
d.pop("credsStore", None)
with open(p, "w") as f:
    json.dump(d, f, indent=2)
