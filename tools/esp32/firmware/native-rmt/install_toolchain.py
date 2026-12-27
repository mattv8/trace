"""Install the pinned PlatformIO packages for the native RMT fixture."""

from pathlib import Path
from urllib.parse import urlsplit

from platformio.package.manager.platform import PlatformPackageManager
from platformio.package.manager.tool import ToolPackageManager
from platformio.package.meta import PackageSpec
from platformio.registry.mirror import RegistryFileMirrorIterator
from requests.exceptions import RequestException


def install(package_id: str, digest: str, url: str) -> None:
    _, _, owner, kind, name, version, _ = urlsplit(url).path.split("/")
    manager = PlatformPackageManager() if kind == "platform" else ToolPackageManager()
    spec = PackageSpec(owner=owner, id=int(package_id), name=name)
    for mirror, _ in RegistryFileMirrorIterator(url):
        if not mirror.startswith("https://"):
            continue
        try:
            package = manager.install_from_uri(mirror, spec, digest)
        except RequestException:
            print(f"Download failed for {name}; trying another mirror")
            continue
        if str(package.metadata.version) != version:
            raise ValueError(f"Unexpected version for {name}")
        manager.call_pkg_script(package, "postinstall")
        return
    raise RuntimeError(f"No HTTPS mirror available for {name}")


if __name__ == "__main__":
    for line in Path(__file__).with_name("platformio-ci.lock").read_text().splitlines():
        install(*line.split())
