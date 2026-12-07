"""Check the staged DSH market archive without extracting or installing it."""

import argparse
from hashlib import file_digest
import json
from pathlib import Path, PurePosixPath
import re
import tarfile


PACKAGE_LIMIT = 8 * 1024 * 1024
GITHUB_REPOSITORY = re.compile(r"https://github\.com/[\w-]+/[\w.-]+", re.ASCII)
SEMVER = re.compile(
    r"(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)"
    r"(?:-(?:0|[1-9][0-9]*|[0-9]*[A-Za-z-][0-9A-Za-z-]*)"
    r"(?:\.(?:0|[1-9][0-9]*|[0-9]*[A-Za-z-][0-9A-Za-z-]*))*)?"
    r"(?:\+[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*)?"
)
PRIVATE_PATH = re.compile(rb"[A-Z]:[\\/]+(?:Users|Documents and Settings)[\\/]|/(?:Users|home)/[^/\s]+/", re.I)
PRIVATE_FILE = re.compile(
    r"(?:^|/)(?:\.env(?:\.[^/]+)?|\.git|\.npmrc|id_rsa|id_ed25519)(?:/|$)"
    r"|\.(?:db|sqlite3?|pem|pfx|key)(?:-(?:wal|shm|journal))?$",
    re.I,
)
TEXT_EXTENSIONS = {".css", ".html", ".js", ".json", ".md", ".mjs", ".ps1", ".py", ".txt", ".yaml", ".yml"}


def repository_url(value):
    if isinstance(value, dict):
        value = value.get("url")
    if not isinstance(value, str):
        return ""
    url = value.removeprefix("git+").removesuffix(".git").rstrip("/")
    return url if GITHUB_REPOSITORY.fullmatch(url) else ""


def check_package(path, *, repository=None, version=None):
    size = path.stat().st_size
    if size > PACKAGE_LIMIT:
        raise ValueError(f"Package is {size} bytes. The market limit is {PACKAGE_LIMIT} bytes.")

    with tarfile.open(path, "r:gz") as archive:
        files = {}
        unpacked = 0
        errors = []
        seen = set()
        for item in archive:
            parts = item.name.split("/")
            if (parts[0] != "package" or any(part in {"", ".", ".."} for part in parts)
                    or "\\" in item.name or ":" in item.name):
                raise ValueError("Package contains a path outside the npm package layout.")
            if item.name.casefold() in seen:
                raise ValueError("Package contains conflicting paths.")
            seen.add(item.name.casefold())
            if item.isdir():
                continue
            if len(parts) < 2 or not item.isfile():
                raise ValueError("Package contains a link or special file.")
            unpacked += item.size
            if item.size > PACKAGE_LIMIT or unpacked > 64 * 1024 * 1024:
                raise ValueError("Package exceeds the market unpacked size limits.")
            leaf = PurePosixPath(item.name)
            if PRIVATE_FILE.search(item.name):
                errors.append(f"Remove sensitive file type from {leaf.name}.")
            elif leaf.suffix.lower() in TEXT_EXTENSIONS and PRIVATE_PATH.search(archive.extractfile(item).read()):
                errors.append(f"Remove developer-local paths from {leaf.name}.")
            files["/".join(parts[1:])] = item

        if "package.json" not in files:
            raise ValueError("Root package.json is missing.")
        pkg = json.load(archive.extractfile(files["package.json"]))
        if not isinstance(pkg, dict):
            raise ValueError("Root package.json must be an object.")
        dsh = pkg.get("dsh", {})
        exports = pkg.get("exports", {})
        client = dsh.get("client", {})
        required_entries = {
            "main": pkg.get("main"),
            'exports["."]': exports.get("."),
            'exports["./client"]': exports.get("./client"),
            "dsh.bundle.patch": dsh.get("bundle", {}).get("patch"),
        }
        for field, location in required_entries.items():
            if not isinstance(location, str) or location.removeprefix("./") not in files:
                errors.append(f"{field} must name a file in the package.")
        if required_entries["main"] != required_entries['exports["."]']:
            errors.append('main and exports["."] must point to the same entry.')
        inject = client.get("inject")
        if client.get("platform") != "web" or not isinstance(inject, list) or "dsh-desktop-workbenches" not in inject:
            errors.append("The web client must inject dsh-desktop-workbenches.")
        if not isinstance(pkg.get("name"), str) or not pkg["name"].strip():
            errors.append("The npm package name is missing.")
        actual_version = pkg.get("version")
        if not isinstance(actual_version, str) or not SEMVER.fullmatch(actual_version):
            errors.append("The package version must be complete SemVer.")
        if version and actual_version != version:
            errors.append("The package version differs from the intended release version.")
        if (not pkg.get("license") or pkg["license"] == "UNLICENSED"
                or not any(PurePosixPath(name).name == name and name.upper() in {"LICENSE", "LICENSE.MD", "LICENSE.TXT"}
                           for name in files)):
            errors.append("Declare the distribution license and include its text at the package root.")
        actual_repository = repository_url(pkg.get("repository"))
        if not actual_repository or (repository and actual_repository.lower() != repository.lower()):
            errors.append("package.json repository must point to the catalog entry's GitHub repository.")
        if errors:
            raise ValueError("\n".join(errors))

    with path.open("rb") as stream:
        digest = file_digest(stream, "sha256").hexdigest()
    return {"package": pkg["name"], "version": actual_version, "repository": actual_repository,
            "bytes": size, "files": len(files), "sha256": digest}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument("--repository", required=True, help="GitHub URL from the catalog entry")
    parser.add_argument("--version", help="Expected npm version")
    args = parser.parse_args()
    expected_repository = repository_url(args.repository)
    if not expected_repository:
        parser.error("--repository must be a GitHub repository URL")
    try:
        result = check_package(args.archive, repository=expected_repository, version=args.version)
    except (OSError, ValueError, tarfile.TarError, AttributeError) as error:
        parser.exit(1, f"Market archive check failed: {error}\n")
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
