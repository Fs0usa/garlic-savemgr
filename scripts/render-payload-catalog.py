#!/usr/bin/env python3
"""Write payloads.json so Payload Manager can list, version and update PManager."""
import argparse
import hashlib
import json
import re
from datetime import date
from pathlib import Path

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("--repository", required=True, help="owner/name")
parser.add_argument("--version", required=True, help="release tag, e.g. v2.0.9.12")
parser.add_argument("--artifact", type=Path, required=True, help="the built ELF")
parser.add_argument("--output", type=Path, default=Path("payloads.json"))
args = parser.parse_args()

if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", args.repository):
    parser.error("--repository must have the form owner/name")
if not re.fullmatch(r"v?[0-9A-Za-z.+-]+", args.version):
    parser.error("--version contains invalid characters")
binary = args.artifact.read_bytes()
if binary[:4] != b"\x7fELF":
    parser.error(f"not an ELF file: {args.artifact}")

base = f"https://github.com/{args.repository}"
catalog = {
    "name": "PManager",
    "icons_url": "icons.json",
    "payloads": [{
        "id": "pmanager",
        "name": "PManager",
        "filename": "pmanager.elf",
        "url": f"{base}/releases/download/{args.version}/pmanager.elf",
        "description": "PS5 save manager with backups and a home page for your payloads. Web UI on port 8082.",
        "version": args.version,
        "last_update": date.today().isoformat(),
        "category": "Save Management",
        "checksum": hashlib.sha256(binary).hexdigest(),
        "author": "Fs0usa, based on Garlic SaveMgr by earthonion",
        "icon_key": "pmanager",
        "source": base,
    }],
}
args.output.write_text(json.dumps(catalog, indent=2) + "\n", encoding="utf-8")
