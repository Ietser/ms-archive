import hashlib
import json
import re
import subprocess
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from internetarchive import upload

CATALOG_PATH = Path("catalog.json")
SKIP_EXTENSIONS = set((".py", ".json", ".sha256", ".md", ".gitignore"))


def compute_hashes(file_path: Path) -> dict:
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


def get_windows_file_info(file_path: Path) -> dict:
    if sys.platform != "win32":
        return {"description": "", "version": ""}

    safe_path = str(file_path).replace("'", "''")
    ps_cmd = (
        f"$v = (Get-Item -LiteralPath '{safe_path}').VersionInfo; "
        f"@{{ description = $v.FileDescription; "
        f"version = $v.FileVersion }} | ConvertTo-Json -Compress"
    )
    try:
        res = subprocess.run(
            list(("powershell", "-NoProfile", "-Command", ps_cmd)),
            capture_output=True,
            text=True,
            timeout=10,
        )
        if res.returncode == 0 and res.stdout.strip():
            data = json.loads(res.stdout.strip())
            return {
                "description": (data.get("description") or "").strip(),
                "version": (data.get("version") or "").strip(),
            }
    except Exception:
        pass
    return {"description": "", "version": ""}


def extract_metadata_from_filename(filename: str) -> dict:
    kb_match = re.search(r"(KB\d{6,8})", filename, re.IGNORECASE)
    arch_match = re.search(
        r"(x86|x64|amd64|ia64|arm64)", filename, re.IGNORECASE
    )
    lang_match = re.search(r"\b([a-z]{2}-[a-z]{2})\b", filename, re.IGNORECASE)

    arch = arch_match.group(1).lower() if arch_match else "unknown"
    if arch == "amd64":
        arch = "x64"

    return {
        "kb": kb_match.group(1).upper() if kb_match else None,
        "architecture": arch,
        "language": lang_match.group(1) if lang_match else "en-US",
    }


def parse_products(product_arg: str) -> list:
    parts = list((p.strip() for p in product_arg.split(",") if p.strip()))
    return parts if parts else list(("Unknown",))


def slugify(text: str) -> str:
    slug = re.sub(r"[^a-zA-Z0-9._-]+", "-", text.lower()).strip("-")
    return slug[:95]


def load_catalog() -> list:
    if CATALOG_PATH.exists():
        return json.loads(CATALOG_PATH.read_text(encoding="utf-8"))
    return list()


def save_catalog(entries: list) -> None:
    CATALOG_PATH.write_text(
        json.dumps(entries, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )


def git_commit_and_push(message: str, push: bool = False) -> None:
    if not Path(".git").exists():
        print("Note: No .git folder found; skipped Git commit.", flush=True)
        return
    subprocess.run(list(("git", "add", str(CATALOG_PATH))), check=True)
    subprocess.run(list(("git", "commit", "-m", message)), check=True)
    if push:
        subprocess.run(list(("git", "pull", "--rebase")), check=True)
        subprocess.run(list(("git", "push")), check=True)


def build_auto_title(file_path: Path, extracted: dict, win_info: dict) -> str:
    base = win_info.get("description") or file_path.stem
    kb = extracted.get("kb")
    if kb and kb.lower() not in base.lower():
        base = f"{base} ({kb})"
    ver = win_info.get("version")
    if ver:
        base = f"{base} (v{ver})"
    return base


def process_single_file(
    file_path: Path,
    category: str,
    products: list,
    title: str,
    item_id: str,
    catalog: list,
) -> bool:
    print(f"\n[1/3] Hashing & inspecting {file_path.name}...", flush=True)
    hashes = compute_hashes(file_path)

    if any(item["hashes"]["sha256"] == hashes["sha256"] for item in catalog):
        print(f"Skipping: {file_path.name} (already in catalog)", flush=True)
        return False

    size_bytes = file_path.stat().st_size
    extracted = extract_metadata_from_filename(file_path.name)
    win_info = get_windows_file_info(file_path)

    final_title = (
        build_auto_title(file_path, extracted, win_info)
        if title.lower() == "auto"
        else title
    )

    subjects = list(("Microsoft", category, extracted["architecture"]))
    subjects.extend(products)
    if extracted["kb"]:
        subjects.append(extracted["kb"])

    products_str = ", ".join(products)
    desc_lines = list((
        f"Products: {products_str}",
        f"Category: {category}",
        f"Original Filename: {file_path.name}",
    ))
    if win_info.get("version"):
        desc_lines.append(f"File Version: {win_info.get('version')}")
    desc_lines.append(f"SHA-256: {hashes['sha256']}")
    desc_lines.append(f"SHA-1: {hashes['sha1']}")

    ia_metadata = {
        "mediatype": "software",
        "title": final_title,
        "creator": "Microsoft Corporation",
        "subject": subjects,
        "description": "\n".join(desc_lines),
    }

    print(
        f"[2/3] Uploading '{final_title}' to Archive.org ({item_id})...",
        flush=True,
    )
    with tempfile.TemporaryDirectory() as tmpdir:
        sidecar_path = Path(tmpdir) / f"{file_path.name}.sha256"
        sidecar_path.write_text(
            f"{hashes['sha256']} *{file_path.name}\n", encoding="utf-8"
        )

        responses = upload(
            identifier=item_id,
            files=list((str(file_path), str(sidecar_path))),
            metadata=ia_metadata,
            checksum=True,
            retries=3,
            verbose=True,
        )
        for r in responses:
            r.raise_for_status()

    print("[3/3] Adding entry to catalog.json...", flush=True)
    details_url = "https://archive.org" + "/details/" + item_id
    download_url = (
        "https://archive.org" + "/download/" + item_id + "/" + file_path.name
    )

    mirror_obj = {
        "host": "archive.org",
        "identifier": item_id,
        "details_url": details_url,
        "download_url": download_url,
    }

    entry = {
        "id": slugify(f"{item_id}-{file_path.stem}"),
        "category": category,
        "product": products_str,
        "products": products,
        "title": final_title,
        "filename": file_path.name,
        "kb": extracted["kb"],
        "version": win_info.get("version") or None,
        "architecture": extracted["architecture"],
        "language": extracted["language"],
        "added_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "size_bytes": size_bytes,
        "hashes": hashes,
        "mirrors": list((mirror_obj,)),
    }
    catalog.append(entry)
    save_catalog(catalog)
    return True


def ingest_target(
    target_path: Path,
    category: str,
    product_arg: str,
    title: str,
    identifier: str | None = None,
    git_push: bool = False,
) -> None:
    if not target_path.exists():
        raise FileNotFoundError(f"Path not found: {target_path}")

    products = parse_products(product_arg)
    catalog = load_catalog()
    added_count = 0

    if target_path.is_dir():
        files = sorted(
            f for f in target_path.iterdir()
            if f.is_file() and f.suffix.lower() not in SKIP_EXTENSIONS
        )
        if not files:
            print(f"No valid files in folder: {target_path}", flush=True)
            return

        item_id = identifier or slugify(f"ms-{category}-{target_path.name}")
        print(
            f"Batch mode: {len(files)} files -> Archive.org '{item_id}'",
            flush=True,
        )

        for idx, f in enumerate(files, start=1):
            print(f"\n--- File {idx} of {len(files)} ---", flush=True)
            if process_single_file(
                f, category, products, title, item_id, catalog
            ):
                added_count += 1

        if added_count > 0:
            git_commit_and_push(
                f"Batch add {added_count} files ({item_id})", push=git_push
            )
    else:
        item_id = identifier or slugify(f"ms-{category}-{target_path.stem}")
        if process_single_file(
            target_path, category, products, title, item_id, catalog
        ):
            added_count = 1
            git_commit_and_push(
                f"Add {target_path.name} ({item_id})", push=git_push
            )

    print(f"\nAll done! Added {added_count} item(s).", flush=True)


if __name__ == "__main__":
    if len(sys.argv) < 5:
        print(
            "Usage:\n"
            "  python ingest.py <file_or_folder> <category> "
            '"<product1, product2>" <title_or_auto> [ia_id] [--push]'
        )
        sys.exit(1)

    args = [a for a in sys.argv[1:] if a != "--push"]
    should_push = "--push" in sys.argv[1:]

    ingest_target(
        target_path=Path(args.pop(0)),
        category=args.pop(0),
        product_arg=args.pop(0),
        title=args.pop(0),
        identifier=args.pop(0) if len(args) > 0 else None,
        git_push=should_push,
    )
