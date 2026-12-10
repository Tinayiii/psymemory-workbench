"""Export public workbench source and pack an immutable release candidate."""

import argparse
import hashlib
import io
import json
from pathlib import Path, PurePosixPath
import shutil
import subprocess
import tarfile
from zipfile import ZipFile


ROOT = Path(__file__).resolve().parents[1]
PLUGIN = "integrations/dsh/"
REPOSITORY = "https://github.com/Tinayiii/psymemory-workbench"
ROOT_NOTICES = {"LICENSE", "THIRD_PARTY_NOTICES.md"}
PUBLIC_CATALOG = PLUGIN + "release/schema-catalog.original.zh.yaml"
PRIVATE_REFERENCE = "docs/references/schema_therapy_reference_zh.md"
INSTALL_FILES = ("requirements.txt", "INSTALL.md")


def git(source, *arguments):
    return subprocess.check_output(["git", "-C", str(source), *arguments])


def resolve_commit(source, revision):
    return git(source, "rev-parse", "--verify", revision + "^{commit}").decode().strip()


def archive_files(source, commit):
    with ZipFile(io.BytesIO(git(source, "archive", "--format=zip", commit))) as archive:
        for item in archive.infolist():
            path = PurePosixPath(item.filename)
            if item.is_dir():
                continue
            if (path.is_absolute() or ".." in path.parts or "\\" in item.filename or ":" in item.filename
                    or (item.external_attr >> 16) & 0o170000 == 0o120000):
                raise ValueError("Release source contains an unsafe path or symbolic link.")
            yield item.filename, archive.read(item)


def write_files(output, files):
    if output.exists():
        raise ValueError("Use a new output directory for each export or candidate.")
    output.mkdir(parents=True)
    for name, body in sorted(files.items()):
        destination = output / name
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(body)


def validate_manifest(package, repository):
    if package.get("name") != "psy-memory-dsh-workbench":
        raise ValueError("Unexpected workbench package name.")
    if package.get("license") != "MIT":
        raise ValueError("The approved release license must be MIT.")
    actual = package.get("repository", {})
    if isinstance(actual, dict):
        actual = actual.get("url", "")
    if actual.removeprefix("git+").removesuffix(".git").rstrip("/") != repository:
        raise ValueError("Package repository differs from the intended public repository.")


def export_source(source, revision, output, repository):
    from build_dsh_app_zip import compact_app_file
    from build_dsh_windows_runtime import product_path
    from check_dsh_market_package import PRIVATE_FILE

    commit = resolve_commit(source, revision)
    originals = dict(archive_files(source, commit))
    package = json.loads(originals[PLUGIN + "package.json"])
    validate_manifest(package, repository)
    public_catalog = json.loads(originals[PUBLIC_CATALOG])
    private_catalog = json.loads(originals["data/schema_catalog.zh.yaml"])
    public_ids = {row["schema_id"] for row in public_catalog["schemas"]}
    if len(public_ids) != 18 or public_ids != {row["schema_id"] for row in private_catalog["schemas"]}:
        raise ValueError("The public catalog must preserve the 18 existing schema identities.")
    if (public_catalog.get("source_kind") != "psymemory-original-v1"
            or public_catalog.get("derived_from", {}).get("preservation") == "full_schema_sections"):
        raise ValueError("The public catalog must use the approved original-summary format.")
    files = {}
    fingerprints = {}
    plugin_files = {"package.json", "cordis.patch.yml", "README.md", "scripts/check-package.mjs",
                    "scripts/install-runtime.ps1", "CHANGELOG.md"}
    build_files = {"scripts/build_dsh_release.py", "scripts/check_dsh_market_package.py"}
    for name, body in originals.items():
        if name == PRIVATE_REFERENCE:
            continue
        destination = None
        if name.startswith(PLUGIN):
            relative = name.removeprefix(PLUGIN)
            if relative == "release/PUBLIC-README.md":
                continue
            if relative.startswith("release/examples/"):
                destination = relative.removeprefix("release/")
            elif relative in {"release/" + path for path in INSTALL_FILES}:
                destination = relative.removeprefix("release/")
            elif relative in plugin_files or relative.startswith(("dsh/", "lib/", "test/")):
                destination = relative
        elif name in ROOT_NOTICES or name in build_files:
            destination = name
        elif product_path(name):
            if name == "data/schema_catalog.zh.yaml":
                body = originals[PUBLIC_CATALOG]
            compacted = compact_app_file(name, body)
            if compacted is None:
                continue
            compacted_name, body = compacted
            destination = "app/" + compacted_name
        if destination is not None:
            if PRIVATE_FILE.search(destination):
                raise ValueError(f"Remove the sensitive file type from public source: {destination}")
            files[destination] = body
            source_name = PUBLIC_CATALOG if name == "data/schema_catalog.zh.yaml" else name
            fingerprints[destination] = {"source": source_name,
                "source_sha256": hashlib.sha256(originals[source_name]).hexdigest()}

    package.pop("private", None)
    registration = b"ctx.desktopWorkbenches.register({"
    client = files["lib/client.js"]
    if client.count(registration) != 1:
        raise ValueError("Expected one workbench registration for the public repository identity.")
    files["lib/client.js"] = client.replace(
        registration, registration + b"\n        repository: " + json.dumps(repository).encode("utf-8") + b",", 1)
    if PLUGIN + "release/PUBLIC-README.md" in originals:
        files["README.md"] = originals[PLUGIN + "release/PUBLIC-README.md"]
        fingerprints["README.md"] = {
            "source": PLUGIN + "release/PUBLIC-README.md",
            "source_sha256": hashlib.sha256(files["README.md"]).hexdigest(),
        }
    package["files"] = ["cordis.patch.yml", "dsh", "lib", "app", "README.md", "LICENSE",
                        "THIRD_PARTY_NOTICES.md", "build-info.json", "examples", "scripts/install-runtime.ps1",
                        *INSTALL_FILES]
    package["scripts"]["pack:release"] = "python scripts/build_dsh_release.py pack"
    files["package.json"] = (json.dumps(package, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    files["build-info.json"] = (json.dumps({"source_commit": commit, "version": package["version"],
        "repository": repository, "image_policy": "lossless stickers; original-size WebP illustrations at quality 92"},
        indent=2) + "\n").encode("utf-8")
    files[".gitignore"] = b"node_modules/\n.venv/\n.env\n.env.*\n*.db\n*.sqlite*\n*.tgz\nbuild-output/\n"
    required = {"package.json", "LICENSE", "THIRD_PARTY_NOTICES.md", "cordis.patch.yml",
                "dsh/index.js", "dsh/runtime.js", "lib/client.js", "app/scripts/serve_dsh_demo.py",
                *INSTALL_FILES}
    if not required.issubset(files):
        raise ValueError("Export is missing required source, package entries or notices.")
    write_files(output, files)
    for name, record in fingerprints.items():
        record["export_sha256"] = hashlib.sha256(files[name]).hexdigest()
    receipt = {"source_commit": commit, "version": package["version"], "repository": repository,
               "files": fingerprints}
    output.with_name(output.name + "-export.json").write_text(json.dumps(receipt, indent=2) + "\n", encoding="utf-8")
    return {"source_commit": commit, "version": package["version"], "files": len(files)}


def pack_candidate(source, revision, output, repository):
    from check_dsh_market_package import check_package

    commit = resolve_commit(source, revision)
    files = dict(archive_files(source, commit))
    package = json.loads(files["package.json"])
    validate_manifest(package, repository)
    if package.get("private"):
        raise ValueError("The public release manifest is still marked private.")
    metadata = json.loads(files["build-info.json"])
    if metadata.get("version") != package["version"] or metadata.get("repository") != repository:
        raise ValueError("Source metadata differs from the release manifest.")
    if any(name not in files or name not in package.get("files", []) for name in INSTALL_FILES):
        raise ValueError("Include requirements.txt and INSTALL.md in the release source and package files.")
    metadata["release_commit"] = commit
    files["build-info.json"] = (json.dumps(metadata, indent=2) + "\n").encode("utf-8")
    executable = shutil.which("pnpm")
    if executable is None:
        raise ValueError("Install pnpm before creating a release candidate.")
    write_files(output / "source", files)
    subprocess.run([executable, "pack", "--pack-destination", str(output.resolve())],
                   cwd=output / "source", check=True, capture_output=True, text=True, encoding="utf-8")
    archives = list(output.glob("*.tgz"))
    if len(archives) != 1:
        raise ValueError("Expected exactly one TGZ from pnpm pack.")
    receipt = check_package(archives[0], repository=repository, version=package["version"])
    with tarfile.open(archives[0], "r:gz") as archive:
        for name in INSTALL_FILES:
            entry = archive.extractfile("package/" + name)
            if entry is None or entry.read() != files[name]:
                raise ValueError(f"Packaged {name} differs from the fixed release commit.")
    receipt.update(metadata)
    receipt["archive"] = archives[0].name
    checksums = [f"{receipt['sha256']}  {archives[0].name}"]
    receipt["installation_files"] = {}
    for name in INSTALL_FILES:
        (output / name).write_bytes(files[name])
        digest = hashlib.sha256(files[name]).hexdigest()
        receipt["installation_files"][name] = digest
        checksums.append(f"{digest}  {name}")
    (output / "build-info.json").write_text(json.dumps(receipt, indent=2) + "\n", encoding="utf-8")
    (output / "SHA256SUMS").write_text("\n".join(checksums) + "\n", encoding="ascii")
    return receipt


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("export", "pack"))
    parser.add_argument("output", type=Path, help="New directory outside the source checkout")
    parser.add_argument("--source", type=Path, default=ROOT)
    parser.add_argument("--commit", required=True, help="Immutable source or public release commit")
    parser.add_argument("--repository", default=REPOSITORY)
    options = parser.parse_args()
    source = options.source.resolve()
    output = options.output.resolve()
    if output.is_relative_to(source) or output.exists():
        parser.error("Use a new output directory outside the source checkout.")
    action = export_source if options.action == "export" else pack_candidate
    print(json.dumps(action(source, options.commit, output, options.repository), indent=2))


if __name__ == "__main__":
    main()
