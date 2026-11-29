import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from internetarchive import upload

CATALOG_PATH = Path("catalog.json")


def compute_hashes(file_path: Path) -> dict:
    """Calculate SHA-256, SHA-1, and MD5 in a single pass."""
    sha256 = hashlib.sha256()
    sha1 = hashlib.sha1()
    md5 = hashlib.md5()

    with file_path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            sha256.update(chunk)
            sha1.update(chunk)
            md5.update(chunk)

    return {
        "sha256": sha256.hexdigest(),
        "sha1": sha1.hexdigest(),
        "md5": md5.hexdigest(),
    }


def extract_metadata_from_filename(filename: str) -> dict:
    """Auto-detect KB number, architecture, and language from common MS filenames."""
    kb_match = re.search(r"(KB\d{6,8})", filename, re.IGNORECASE)
    arch_match = re.search(r"(x86|x64|amd64|ia64|arm64)", filename, re.IGNORECASE)
    lang_match = re.search(r"\b([a-z]{2}-[a-z]{2})\b", filename, re.IGNORECASE)

    arch = arch_match.group(1).lower() if arch_match else "unknown"
    if arch == "amd64":
        arch = "x64"

    return {
        "kb": kb_match.group(1).upper() if kb_match else None,
        "architecture": arch,
        "language": lang_match.group(1) if lang_match else "en-US",
    }


def slugify(text: str) -> str:
    """Create a valid Archive.org item identifier."""
    slug = re.sub(r"[^a-zA-Z0-9._-]+", "-", text.lower()).strip("-")
    return slug[:95]  # Archive.org identifiers max out at 100 chars


def load_catalog() -> list:
    if CATALOG_PATH.exists():
        return json.loads(CATALOG_PATH.read_text(encoding="utf-8"))
    return []


def save_catalog(entries: list) -> None:
    CATALOG_PATH.write_text(
        json.dumps(entries, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )


def git_commit_and_push(message: str, push: bool = False) -> None:
    subprocess.run(["git", "add", str(CATALOG_PATH)], check=True)
    subprocess.run(["git", "commit", "-m", message], check=True)
    if push:
        subprocess.run(["git", "push"], check=True)


def ingest_file(
    file_path: Path,
    category: str,
    product: str,
    title: str,
    identifier: str | None = None,
    git_push: bool = False,
) -> None:
    if not file_path.is_file():
        raise FileNotFoundError(f"File not found: {file_path}")

    print(f"[1/4] Hashing {file_path.name}...")
    hashes = compute_hashes(file_path)
    size_bytes = file_path.stat().st_size
    extracted = extract_metadata_from_filename(file_path.name)

    # Check if exact SHA-256 is already in catalog.json
    catalog = load_catalog()
    if any(item["hashes"]["sha256"] == hashes["sha256"] for item in catalog):
        print(f"Skipping: {file_path.name} (SHA-256 already exists in catalog.json)")
        return

    item_id = identifier or slugify(f"ms-{category}-{file_path.stem}")
    ia_metadata = {
        "mediatype": "software",
        "title": title,
        "creator": "Microsoft Corporation",
        "subject": ["Microsoft", category, product, extracted["architecture"]],
        "description": (
            f"Product: {product}\n"
            f"Category: {category}\n"
            f"Original Filename: {file_path.name}\n"
            f"SHA-256: {hashes['sha256']}\n"
            f"SHA-1: {hashes['sha1']}"
        ),
    }
    if extracted["kb"]:
        ia_metadata["subject"].append(extracted["kb"])

    print(f"[2/4] Uploading to Archive.org item '{item_id}'...")
    # Create a temporary .sha256 sidecar file to upload alongside the binary
    with tempfile.TemporaryDirectory() as tmpdir:
        sidecar_path = Path(tmpdir) / f"{file_path.name}.sha256"
        sidecar_path.write_text(f"{hashes['sha256']} *{file_path.name}\n", encoding="utf-8")

        responses = upload(
            identifier=item_id,
            files=[str(file_path), str(sidecar_path)],
            metadata=ia_metadata,
            checksum=True,
            retries=5,
            verbose=True,
        )
        for r in responses:
            r.raise_for_status()

    print("[3/4] Updating catalog.json...")
    details_url = "https://archive.org" + "/details/" + item_id
    download_url = "https://archive.org" + "/download/" + item_id + "/" + file_path.name
    entry = {
        "id": slugify(f"{item_id}-{file_path.stem}"),
        "category": category,
        "product": product,
        "title": title,
        "filename": file_path.name,
        "kb": extracted["kb"],
        "architecture": extracted["architecture"],
        "language": extracted["language"],
        "added_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "size_bytes": size_bytes,
        "hashes": hashes,
        "mirrors": [
            {
                "host": "archive.org",
                "identifier": item_id,
                "details_url": details_url,
                "download_url": download_url,
            }
        ],
    }
    catalog.append(entry)
    save_catalog(catalog)

    print("[4/4] Committing metadata to Git...")
    if (Path(".git")).exists():
        git_commit_and_push(f"Add {file_path.name} ({item_id})", push=git_push)
    else:
        print("Note: No .git folder found in current directory; skipped Git commit.")

    print(f"Done! Live URL: {download_url}")


if __name__ == "__main__":
    if len(sys.argv) < 5:
        print(
            "Usage:\n"
            "  python ingest.py <file_path> <category> <product> <title> [custom_ia_identifier] [--push]\n\n"
            "Example:\n"
            '  python ingest.py ./windows6.1-KB976932-X64.exe update "Windows 7" "Windows 7 SP1 x64" ms-win7-sp1 --push'
        )
        sys.exit(1)

    args = [a for a in sys.argv[1:] if a != "--push"]
    should_push = "--push" in sys.argv[1:]

    ingest_file(
        file_path=Path(args[0]),
        category=args[1],
        product=args[2],
        title=args[3],
        identifier=args[4] if len(args) > 4 else None,
        git_push=should_push,
    )
