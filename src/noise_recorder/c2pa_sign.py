"""C2PA Content Credentials for recordings (WAV audio, MOV video).

Each recording is signed straight after capture with a local signing certificate. The
certificate is issued by a local root CA that this module creates on first use, in
<config dir>/c2pa/ (private keys mode 0600, never inside a run folder). Verifiers therefore
report the signature as valid but the signer as untrusted (`signingCredential.untrusted`):
a trusted signer needs a certificate from a CA on the C2PA Trust List, which in turn needs
the product to pass the C2PA Conformance Program. What the signature does prove is that
the file has not changed since it was signed; the embedded RFC 3161 timestamp proves when.

Tested 2026-11-28 with c2pa-python 0.39 (c2pa-rs 0.92): a 10 s MOV and a 10 s WAV read
back "Valid" (bmffHash/dataHash match, claim signature valid, timestamp validated); one
flipped byte in the video data read back "Invalid" (assertion.bmffHash.mismatch).
"""

from __future__ import annotations

import hashlib
import json
import subprocess
from datetime import datetime, timezone
from pathlib import Path

from . import __version__
from .config import CONFIG_DIR

KEY_DIR = CONFIG_DIR / "c2pa"
DIGITAL_CAPTURE = "http://cv.iptc.org/newscodes/digitalsourcetype/digitalCapture"
MIME = {".wav": "audio/wav", ".mov": "video/quicktime", ".mp4": "video/mp4", ".flac": "audio/flac"}

_LEAF_EXT = """[ext]
basicConstraints=critical,CA:FALSE
keyUsage=critical,digitalSignature
extendedKeyUsage=emailProtection
subjectKeyIdentifier=hash
authorityKeyIdentifier=keyid
"""
_CA_EXT = """[ext]
basicConstraints=critical,CA:TRUE
keyUsage=critical,keyCertSign,cRLSign
subjectKeyIdentifier=hash
"""


def _openssl(*args: str) -> None:
    subprocess.run(["openssl", *args], check=True, capture_output=True)


def ensure_keys(name: str = "") -> dict:
    """Create the local root CA and signing certificate if they do not exist yet."""
    KEY_DIR.mkdir(parents=True, exist_ok=True)
    KEY_DIR.chmod(0o700)
    chain, pk8 = KEY_DIR / "chain.pem", KEY_DIR / "signer.pk8"
    if not (chain.exists() and pk8.exists()):
        who = (name.strip() or "Nuisance Noise Recorder user")[:40]  # X.509 CN is at most 64 chars
        (KEY_DIR / "ca.cnf").write_text(_CA_EXT)
        (KEY_DIR / "leaf.cnf").write_text(_LEAF_EXT)
        k = lambda n: str(KEY_DIR / n)  # noqa: E731
        _openssl("ecparam", "-name", "prime256v1", "-genkey", "-noout", "-out", k("ca.key"))
        _openssl("req", "-new", "-x509", "-key", k("ca.key"), "-out", k("ca.pem"), "-days", "7300",
                 "-subj", f"/CN={who} root/O=Nuisance Noise Recorder (local)",
                 "-extensions", "ext", "-config", k("ca.cnf"))
        _openssl("ecparam", "-name", "prime256v1", "-genkey", "-noout", "-out", k("signer.key"))
        _openssl("pkcs8", "-topk8", "-nocrypt", "-in", k("signer.key"), "-out", k("signer.pk8"))
        _openssl("req", "-new", "-key", k("signer.key"), "-out", k("signer.csr"),
                 "-subj", f"/CN={who} signer/O=Nuisance Noise Recorder (local)")
        _openssl("x509", "-req", "-in", k("signer.csr"), "-CA", k("ca.pem"), "-CAkey", k("ca.key"),
                 "-CAcreateserial", "-out", k("signer.pem"), "-days", "3650",
                 "-extfile", k("leaf.cnf"), "-extensions", "ext")
        chain.write_text((KEY_DIR / "signer.pem").read_text() + (KEY_DIR / "ca.pem").read_text())
        for p in KEY_DIR.glob("*.key"):
            p.chmod(0o600)
        pk8.chmod(0o600)
    ca_der = subprocess.run(["openssl", "x509", "-in", str(KEY_DIR / "ca.pem"), "-outform", "DER"],
                            check=True, capture_output=True).stdout
    return {"chain": chain, "key": pk8, "ca_pem": KEY_DIR / "ca.pem",
            "ca_sha256": hashlib.sha256(ca_der).hexdigest()}


def _sha256(p: Path) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


def sign(src: Path, dst: Path, capture: dict, cfg: dict) -> dict:
    """Write a C2PA-signed copy of `src` to `dst`; return a summary of the read-back validation."""
    import c2pa  # optional heavy import, only when signing

    src, dst = Path(src), Path(dst)
    keys = ensure_keys(cfg.get("operator", ""))
    manifest = {
        "claim_generator_info": [{"name": "Nuisance Noise Recorder", "version": __version__}],
        "title": dst.name,
        "assertions": [
            {"label": "c2pa.actions.v2", "data": {"actions": [{
                "action": "c2pa.created", "digitalSourceType": DIGITAL_CAPTURE,
                "when": capture.get("start_utc") or datetime.now(timezone.utc).isoformat()}]}},
            {"label": "org.nuisance-noise-recorder.capture",
             "data": {**capture, "unsigned_original": src.name, "unsigned_original_sha256": _sha256(src)}},
        ],
    }
    tsa = (cfg.get("c2pa_tsa_url") or "").encode() or None
    info = c2pa.C2paSignerInfo(c2pa.C2paSigningAlg.ES256, keys["chain"].read_bytes(),
                               keys["key"].read_bytes(), tsa)
    signer = c2pa.Signer.from_info(info)
    builder = c2pa.Builder(json.dumps(manifest))
    with open(src, "rb") as s, open(dst, "w+b") as d:
        builder.sign(signer, MIME[src.suffix.lower()], s, d)
    return check(dst) | {"local_root_ca_sha256": keys["ca_sha256"]}


def check(path: Path) -> dict:
    """Validate a C2PA file: overall state plus the success/failure codes."""
    import c2pa

    r = c2pa.Reader(str(path))
    res = r.get_validation_results().get("activeManifest", {})
    return {"file": Path(path).name, "state": r.get_validation_state(),
            "success": sorted({x["code"] for x in res.get("success", [])}),
            "failure": sorted({x["code"] for x in res.get("failure", [])}),
            "note": "signingCredential.untrusted is expected: the signer is a local certificate, "
                    "not one from a CA on the C2PA Trust List."}
