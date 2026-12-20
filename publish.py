"""Publish the exact approved cosmetic filter data from public OCI, never private source."""
import hashlib
import json
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

PACKAGE = "ghcr.io/lunary-lab-oss/atlas-browser-filters"
FILES = {"mobile-app-nags.txt", "subscriptions.json", "release-manifest.json"}
DIGEST = re.compile(r"sha256:[a-f0-9]{64}")
VERSION = re.compile(r"v(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)")
HEADER = "! Title: Atlas mobile app nags\n! Expires: 1 day\n"
ALLOWED_DOMAINS = {"reddit.com", "instagram.com"}

def version_key(version):
    match = VERSION.fullmatch(version)
    if not match:
        raise ValueError("invalid semver")
    return tuple(map(int, match.groups()))

def validate(root, version):
    if {p.name for p in root.iterdir()} != FILES or any(p.is_symlink() or not p.is_file() or p.stat().st_size > 65536 for p in root.iterdir()):
        raise ValueError("invalid OCI asset set")
    manifest = json.loads((root / "release-manifest.json").read_text())
    if set(manifest) != {"schema_version","version","sha256"} or manifest["schema_version"] != 1 or manifest["version"] != version:
        raise ValueError("release manifest mismatch")
    if set(manifest["sha256"]) != FILES - {"release-manifest.json"}:
        raise ValueError("unexpected manifest assets")
    for name, sha in manifest["sha256"].items():
        if hashlib.sha256((root / name).read_bytes()).hexdigest() != sha:
            raise ValueError("asset hash mismatch")
    content = (root / "mobile-app-nags.txt").read_bytes()
    text = content.decode("utf-8")
    if not text.startswith(HEADER) or not text.endswith("\n"):
        raise ValueError("unexpected filter header")
    rules = text[len(HEADER):].splitlines()
    if not rules or len(rules) != len(set(rules)):
        raise ValueError("empty or duplicate rules")
    for rule in rules:
        domain, sep, selector = rule.partition("##")
        if domain not in ALLOWED_DOMAINS or not sep or not selector or not selector.startswith(("#",".",":is(")):
            raise ValueError("unapproved filter domain or selector")
        if any(s in selector for s in ("+js(", ":style(", ":remove(", "url(", "http", "\\", "@", "!")) or any(ord(c) < 32 for c in selector):
            raise ValueError("unsupported cosmetic filter")
    return content

def oras(*args):
    return subprocess.run(["oras", *args], check=True, text=True, capture_output=True, timeout=180).stdout

def publish(output):
    with tempfile.TemporaryDirectory() as work:
        work = Path(work)
        auth = work / "empty.json"
        auth.write_text('{"auths":{}}')
        tags = oras("repo", "tags", "--registry-config", str(auth), PACKAGE).splitlines()
        versions = [t for t in tags if VERSION.fullmatch(t)]
        if not versions:
            raise ValueError("no published release")
        version = max(versions, key=version_key)
        desc = json.loads(oras("manifest", "fetch", "--registry-config", str(auth), "--descriptor", f"{PACKAGE}:{version}"))
        digest = desc["digest"]
        if not DIGEST.fullmatch(digest):
            raise ValueError("invalid digest")
        marker = output / "release.json"
        if marker.exists():
            previous = json.loads(marker.read_text())
            if version_key(version) < version_key(previous["version"]):
                raise ValueError("refusing rollback")
            if version == previous["version"] and digest != previous["digest"]:
                raise ValueError("refusing mutable release tag")
        artifact = work / "artifact"
        oras("pull", "--registry-config", str(auth), "--output", str(artifact), f"{PACKAGE}@{digest}")
        content = validate(artifact, version)
        output.mkdir(exist_ok=True)
        (output / "mobile-app-nags.txt").write_bytes(content)
        marker.write_text(json.dumps({"version":version,"digest":digest,"sha256":hashlib.sha256(content).hexdigest()}, sort_keys=True) + "\n")

if __name__ == "__main__":
    publish(Path(sys.argv[1]))
