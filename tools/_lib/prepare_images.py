#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Stage verified DMGs from Apple's byte ranges, a local IPSW or plaintext.

Run make image-tools first. Encrypted members need Apple key service access and
either macOS aea + ipsw or Linux python3-cryptography + liblzfse1. --from-dir is offline.
"""

import argparse
from dataclasses import dataclass
import hashlib
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import tomllib
from types import SimpleNamespace
import zipfile

import release_apfs as release
from board import digest, require
from paths import BUILD, ROOT, SOURCES_LOCK, kernel_src_pins, upstream_repo
from stack import U, read


@dataclass(frozen=True)
class Image:
    component: str
    member: str
    size: int
    sha256: str

    @property
    def name(self):
        return self.member.removesuffix(".aea")

    def verify(self, path):
        require(not path.is_symlink() and path.is_file(), f"need a regular file at {path}")
        require(path.stat().st_size == self.size, f"size mismatch for {path}")
        require(digest(path) == self.sha256, f"SHA-256 mismatch for {path}")


def images(pins):
    components = (("os", "OS"), ("systemos", "Cryptex1,SystemOS"), ("appos", "Cryptex1,AppOS"))
    volumes = pins["volumes"]
    return [Image(component, volumes[key]["member"], volumes[key]["plaintext_bytes"],
                  volumes[key]["plaintext_sha256"]) for key, component in components]


def unixnu(pins):
    pin = kernel_src_pins()["UniXNU/UniXNU"]
    profile = f"profiles/os/macos-27.3-{release.TEMPLATE}/profile.toml"
    git = ("git", "--no-optional-locks", "-C", U)
    require((U / ".git").is_dir() and read(*git, "rev-parse", "HEAD") == pin
            and not read(*git, "status", "--porcelain", "--", "scripts/unixnu", profile),
            "need pinned, clean UniXNU sources, run tools/fetch.py --images")
    # DeviceClass is k114cap. mac17j in the Apple lock names the kernelcache.
    config = tomllib.loads((U / profile).read_text())["ipsw"]
    require(config["device_class"] == pins["board_config"],
            "UniXNU IPSW identity mismatch")
    config.update(build=pins["build"], version=pins["version"], url=pins["url"])
    sys.path.insert(0, str(U / "scripts"))
    try:
        from unixnu import ipsw
    finally:
        sys.path.pop(0)
    require(Path(ipsw.__file__).resolve() == U / "scripts/unixnu/ipsw.py", "wrong UniXNU module")
    return ipsw, config


def check_remote(source, pins, selected):
    lock = pins["ipsw"]
    require(source.remote and source.stream.size == lock["bytes"], "remote IPSW size mismatch")
    raw = source.zip.read("BuildManifest.plist")
    require(hashlib.sha256(raw).hexdigest() == lock["manifest_sha256"], "unexpected BuildManifest")
    sizes = {v["member"]: v["member_bytes"] for v in pins["volumes"].values()}
    for image in selected:
        member, size, _ = source.info(image.component)
        require(member == image.member and size == sizes.get(member),
                f"remote member mismatch for {image.component}")


def linux_helper(stage, pins, selected):
    """Use the pinned OnePlus input tool without changing the APFS checkout or its lock."""
    ref = "yzddmr6/onepluspad-2pro-macos"
    (rev,) = tomllib.loads(SOURCES_LOCK.read_text())["upstream"][ref]["required_commits"]
    repo = upstream_repo(ref.split("/")[1])
    dest = stage / "oneplus"
    for name in ("tools/fetch-inputs.py", "tools/apple_aea.py", "pins/apple.lock.toml"):
        path = dest / name
        path.parent.mkdir(exist_ok=True, parents=True)
        path.write_bytes(subprocess.check_output(["git", "-C", repo, "show", f"{rev}:{name}"]))
    lock = tomllib.loads((dest / "pins/apple.lock.toml").read_text())
    source = lock["source"][release.BUILD]
    require(all(source[key] == pins["ipsw"][key] for key in ("build", "url", "bytes"))
            and source["identity"] == pins["ipsw"]["board_config"], "OnePlus IPSW mismatch")
    for image in selected:
        (volume,) = [v for v in pins["volumes"].values() if v["member"] == image.member]
        (row,) = [r for r in lock["member"] if r["file"] == image.member]
        expected = dict(source=release.BUILD, component=image.component, path=image.member,
                        bytes=volume["member_bytes"], sha256=volume["member_sha256"],
                        plain=image.name, plain_bytes=image.size, plain_sha256=image.sha256)
        require(all(row.get(k) == v for k, v in expected.items()) and row.get("fcs_key_sha256"),
                f"OnePlus input mismatch for {image.component}")
    probe = subprocess.run([sys.executable, "-BI", "-c",
                            "import cryptography, ctypes; ctypes.CDLL('liblzfse.so.1')"],
                           stderr=subprocess.DEVNULL)
    require(probe.returncode == 0, "Linux image tools need python3-cryptography and liblzfse1")
    return dest / "tools/fetch-inputs.py"


def extract(archive, stamp, pins, missing, stage, *, plan=False):
    encrypted = [i for i in missing if i.member.endswith(".aea")]
    helper = None
    if not plan and encrypted and sys.platform == "linux":
        helper = linux_helper(stage, pins, encrypted)
    elif not plan and encrypted:
        require(sys.platform == "darwin" and os.access("/usr/bin/aea", os.X_OK) and shutil.which("ipsw"),
                "encrypted images need macOS /usr/bin/aea and brew install blacktop/tap/ipsw")
    api, config = unixnu(pins["ipsw"])
    config["sha256"] = {v["member"]: v["member_sha256"] for v in pins["volumes"].values()}
    ctx = SimpleNamespace(board={"ipsw": config}, out_root=stage)
    try:
        source = api.Ipsw(ctx, spec=str(archive))
        with source.stream, source.zip:
            if stamp is None:
                check_remote(source, pins, missing)
                if "UNIXNU_IPSW_JOBS" not in os.environ:
                    source.jobs = 6
            else:
                current = os.fstat(source.stream.fileno())
                require(os.path.samestat(current, stamp) and current.st_ctime_ns == stamp.st_ctime_ns,
                        "IPSW changed after verification")
            require(source.member("KernelCache") == pins["kernelcache"]["member"], "kernelcache member mismatch")
            if plan:
                members = ["BuildManifest.plist", *(i.member for i in missing)]
                members.extend(source.member(c) for c in config["fetch"])
                sizes = {m: source.zip.getinfo(m).compress_size for m in members}
                for member, size in sizes.items():
                    print(f"{size:>13,}  {member}")
                print(f"{config['build']} selected {sum(sizes.values()):,} / {source.stream.size:,} compressed bytes")
                return
            for image in missing:
                require(source.member(image.component) == image.member, f"member mismatch for {image.component}")
            for image in missing:
                if helper and image in encrypted:
                    # UniXNU verifies the same archive on both platforms. OnePlus
                    # finds that member in the private cache and produces its DMG.
                    require(source.extract(image.component) == source.cache / image.member,
                            "unexpected archive path")
                    result = subprocess.run([sys.executable, "-BI", helper, "fetch", "--cache",
                                             source.cache.parent, "--only", image.member],
                                            stderr=subprocess.DEVNULL)
                    require(result.returncode == 0,
                            f"OnePlus extraction failed for {image.component}, check Apple service access")
                    path = source.cache / image.name
                else:
                    path = source.disk_image(image.component)
                require(path == source.cache / image.name, f"unexpected path for {image.component}")
                image.verify(path)
                path.rename(stage / image.name)
                if image.member.endswith(".aea"):
                    (source.cache / image.member).unlink()
    except api.Error:
        # Do not forward key-tool stderr or command arguments.
        raise ValueError("UniXNU IPSW extraction failed, check the manifest and AEA key service") from None


def prepare(pins, target, *, ipsw=None, from_dir=None, remote=False):
    if remote:
        archive, stamp = pins["ipsw"]["url"], None
    elif from_dir is None:
        spec = ipsw or os.getenv("UNIXNU_IPSW") or BUILD / "ipsw" / pins["ipsw"]["filename"]
        require("://" not in str(spec), "a local IPSW is required")
        archive = Path(spec).expanduser().resolve()
        require(archive.is_file() and os.path.expandvars(str(archive)) == str(archive),
                f"need a local IPSW at {archive}")
        stamp = archive.stat()
        require(stamp.st_size == pins["ipsw"]["bytes"], "IPSW size mismatch")
        print("Checking IPSW SHA-256", flush=True)
        require(digest(archive) == pins["ipsw"]["sha256"], "IPSW SHA-256 mismatch")
    require(target.resolve() == target.absolute(), f"refusing linked output directory {target}")
    missing = []
    for image in images(pins):
        path = target / image.name
        if path.exists() or path.is_symlink():
            image.verify(path)
            if from_dir is not None and from_dir != target:
                image.verify(from_dir / image.name)
        else:
            missing.append(image)
    if not missing:
        return

    target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=target.parent) as tmp:
        stage = Path(tmp)
        if from_dir is None:
            extract(archive, stamp, pins, missing, stage)
        else:
            for image in missing:
                src = from_dir / image.name
                require(not src.is_symlink() and src.is_file() and src.stat().st_size == image.size,
                        f"missing or wrong-sized plaintext DMG {src}")
                shutil.copyfile(src, stage / image.name)
                image.verify(stage / image.name)

        # Keep unrelated kernel and trust caches. Link only complete files and
        # never overwrite existing images, even if a destination just appeared.
        target.mkdir(mode=0o700, exist_ok=True)
        require(target.resolve() == target.absolute(), f"refusing linked output directory {target}")
        for image in missing:
            (stage / image.name).chmod(0o600)
            (target / image.name).hardlink_to(stage / image.name)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group()
    source.add_argument("--remote", action="store_true", help="only fetch missing image members from Apple")
    source.add_argument("--plan", action="store_true", help="read Apple ZIP directory and manifest only")
    source.add_argument("--ipsw", help="local archive (default UNIXNU_IPSW or .build/ipsw/)")
    source.add_argument("--from-dir", type=Path, help="directory containing all three plaintext DMGs")
    args = parser.parse_args(argv)
    try:
        pins = release.PINS
        target = release.IPSW
        if args.plan:
            extract(pins["ipsw"]["url"], None, pins, images(pins), target.parent, plan=True)
            return
        prepare(pins, target, ipsw=args.ipsw, from_dir=args.from_dir, remote=args.remote)
    except (OSError, ValueError, KeyError, subprocess.CalledProcessError, zipfile.BadZipFile) as exc:
        parser.error(str(exc))
    print(f"Verified all three plaintext images in {target}")


if __name__ == "__main__":
    main()
