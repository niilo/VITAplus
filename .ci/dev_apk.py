"""Check Android package identity and built-in Vulkan shaders."""

from pathlib import Path
import re
import zipfile

PACKAGE = "org.vita3k.emulator.debug"
# DEV_KEYSTORE matches the installed VITAdev app, confirmed on 2026-10-22.
CERTIFICATE_SHA256 = "c6520e3f27f5d1c54469c86111e693d938f04cb1209bb30e8c51c420117155b8"
RELEASE_CERTIFICATE_SHA256 = "04c7cfc63ab68d91d23a34108516066b737c87e5528f7bff621afa3fea38522a"
RELEASE_PACKAGE = "org.vita3k.emulator"


def verify_builtin_shaders(archive, folder=Path(__file__).resolve().parents[1] / "vita3k/shaders-builtin/vulkan"):
    # Start with the sources so a missing binary in the checkout also fails verification.
    sources = [path for path in folder.iterdir() if path.suffix in {".comp", ".frag", ".vert"}]
    if not sources:
        raise ValueError("No built-in Vulkan shader sources found")
    for source in sources:
        binary = source.with_name(source.name + ".spv")
        if not binary.is_file():
            raise ValueError(f"Missing compiled Vulkan shader {binary.name}")
        data = binary.read_bytes()
        if len(data) < 20 or len(data) % 4 or data[:4] != b"\x03\x02\x23\x07":
            raise ValueError(f"Invalid SPIR-V header or length in {binary.name}")
        asset = "assets/shaders-builtin/vulkan/" + binary.name
        if asset not in archive.namelist() or archive.read(asset) != data:
            raise ValueError(f"Missing or changed Vulkan shader in APK {binary.name}")


def apk_identity(badging, certificates):
    package = re.search(r"^package: name='([^']+)' versionCode='(\d+)'", badging, re.M)
    fingerprints = re.findall(r"^Signer #\d+ certificate SHA-256 digest: ([0-9a-fA-F:]+)$", certificates, re.M)
    if package is None or len(fingerprints) != 1:
        raise ValueError("APK package, version code or signing certificate is missing or ambiguous")
    return {
        "package_id": package[1],
        "version_code": int(package[2]),
        "certificate_sha256": fingerprints[0].replace(":", "").lower(),
    }


def verify_dev_identity(identity, previous=None):
    if identity["package_id"] != PACKAGE:
        raise ValueError("VITAdev must use org.vita3k.emulator.debug. A different ID installs a separate app")
    if identity["certificate_sha256"] != CERTIFICATE_SHA256:
        raise ValueError("APK does not use the existing VITAdev signing key. Restore that key before building")
    if identity["version_code"] < 1:
        raise ValueError("APK version code must be positive")
    if previous is not None:
        if any(identity[field] != previous[field] for field in ("package_id", "certificate_sha256")):
            raise ValueError("APK cannot update the previous APK: package or certificate differs")
        if identity["version_code"] < previous["version_code"]:
            raise ValueError("APK version code is older than the previous APK")


ISOLATED_PACKAGE = "org.vita3k.emulator.debug.visualtest"
ISOLATED_CERTIFICATE_SHA256 = RELEASE_CERTIFICATE_SHA256


def verify_release_identity(identity):
    if identity["package_id"] != RELEASE_PACKAGE or identity["certificate_sha256"] != RELEASE_CERTIFICATE_SHA256 or identity["version_code"] < 1:
        raise ValueError("Release APK must use the existing VITA+ package and signing key")


def verify_isolated_identity(identity, previous=None):
    if identity["package_id"] != ISOLATED_PACKAGE:
        raise ValueError("The separate visual test must use its dedicated package ID")
    if identity["certificate_sha256"] != ISOLATED_CERTIFICATE_SHA256:
        raise ValueError("The separate visual test must use the existing CI signing key")
    if identity["version_code"] < 1:
        raise ValueError("APK version code must be positive")
    if previous is not None:
        if any(identity[field] != previous[field] for field in ("package_id", "certificate_sha256")):
            raise ValueError("The previous APK belongs to a different test app or signing key")
        if identity["version_code"] < previous["version_code"]:
            raise ValueError("APK version code is older than the previous test APK")


if __name__ == "__main__":
    import argparse
    import os
    import subprocess

    parser = argparse.ArgumentParser(description="Verify a development or stable Android artifact")
    parser.add_argument("apk", type=Path)
    parser.add_argument("channel", choices=("dev", "release"))
    arguments = parser.parse_args()
    sdk = Path(os.environ.get("ANDROID_HOME") or os.environ["ANDROID_SDK_ROOT"])
    tools = sdk / "build-tools" / "36.0.0"
    badging = subprocess.check_output([str(tools / "aapt"), "dump", "badging", str(arguments.apk)], text=True)
    certificates = subprocess.check_output([str(tools / "apksigner"), "verify", "--print-certs", str(arguments.apk)], text=True)
    identity = apk_identity(badging, certificates)
    if arguments.channel == "dev":
        verify_dev_identity(identity)
    else:
        verify_release_identity(identity)
    with zipfile.ZipFile(arguments.apk) as archive:
        verify_builtin_shaders(archive)
    print(f"Verified {identity['package_id']}, version code {identity['version_code']}, certificate SHA-256 {identity['certificate_sha256']}")
