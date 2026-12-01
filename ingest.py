import hashlib
import json
import re
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path
from internetarchive import modify_metadata, upload
from requests.exceptions import RequestException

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


def normalize_arch(arch: str) -> str:
    cleaned = arch.strip().lower()
    if cleaned == "amd64":
        return "x64"
    return cleaned


def normalize_version(version: str) -> str:
    cleaned = version.strip()
    if cleaned.lower().startswith("v") and len(cleaned) > 1 and cleaned[1].isdigit():
        return cleaned[1:]
    return cleaned


def extract_metadata_from_filename(filename: str) -> dict:
    kb_match = re.search(r"(KB\d{6,8})", filename, re.IGNORECASE)
    arch_match = re.search(
        r"(x86|x64|amd64|ia64|arm64)", filename, re.IGNORECASE
    )
    lang_match = re.search(r"\b([a-z]{2}-[a-z]{2})\b", filename, re.IGNORECASE)

    arch = normalize_arch(arch_match.group(1)) if arch_match else "unknown"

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


def ensure_git_ready(push: bool = False) -> None:
    if not push:
        return
    unmerged = subprocess.run(
        ["git", "diff", "--name-only", "--diff-filter=U"],
        capture_output=True,
        text=True,
    )
    if unmerged.stdout.strip():
        raise RuntimeError(
            "Git has unresolved merge conflicts in: "
            f"{', '.join(unmerged.stdout.strip().splitlines())}. "
            "Resolve them before running with --push."
        )


def git_commit_and_push(commit_message: str, push: bool = False) -> None:
    ensure_git_ready(push=push)
    subprocess.run(["git", "add", str(CATALOG_PATH)], check=True)

    status = subprocess.run(["git", "diff", "--cached", "--quiet"])
    if status.returncode != 0:
        subprocess.run(["git", "commit", "-m", commit_message], check=True)

    if push:
        pull = subprocess.run(["git", "pull", "--rebase", "--autostash"])
        if pull.returncode != 0:
            subprocess.run(["git", "rebase", "--abort"])
            raise RuntimeError(
                "git pull --rebase hit a conflict and was aborted safely. "
                "Your commit is saved locally; resolve remote changes and run 'git push'."
            )
        subprocess.run(["git", "push"], check=True)


def build_auto_title(
    file_path: Path,
    extracted: dict,
    win_info: dict,
    final_version: str | None,
) -> str:
    base = win_info.get("description") or file_path.stem
    kb = extracted.get("kb")
    if kb and kb.lower() not in base.lower():
        base = f"{base} ({kb})"
    if final_version:
        base = f"{base} (v{final_version})"
    return base


def upload_with_retry(
    item_id: str,
    files: list,
    metadata: dict,
    max_attempts: int = 5,
    base_delay: int = 15,
) -> None:
    for attempt in range(1, max_attempts + 1):
        try:
            responses = upload(
                identifier=item_id,
                files=files,
                metadata=metadata,
                checksum=True,
                retries=10,
                retries_sleep=10,
                verbose=True,
                request_kwargs={"timeout": (30, 300)},
            )
            for r in responses:
                r.raise_for_status()
            return
        except (RequestException, TimeoutError, ConnectionError) as exc:
            if attempt == max_attempts:
                raise
            wait = base_delay * attempt
            print(
                f"Upload stalled/timed out ({exc}). "
                f"Retrying in {wait}s (attempt {attempt + 1}/{max_attempts})...",
                flush=True,
            )
            time.sleep(wait)


def get_entry_files(entry: dict) -> list:
    if isinstance(entry.get("files"), list) and len(entry["files"]) > 0:
        return entry["files"]

    mirror = (entry.get("mirrors") or [{}])[0]
    return [
        {
            "filename": entry.get("filename", ""),
            "title": entry.get("title", ""),
            "kb": entry.get("kb"),
            "version": entry.get("version"),
            "architecture": entry.get("architecture"),
            "language": entry.get("language"),
            "notes": entry.get("notes"),
            "size_bytes": entry.get("size_bytes", 0),
            "hashes": entry.get("hashes", {}),
            "download_url": mirror.get("download_url") or mirror.get("url") or "#",
        }
    ]


def catalog_has_sha256(catalog: list, sha256: str) -> bool:
    for entry in catalog:
        if entry.get("hashes", {}).get("sha256") == sha256:
            return True
        for f in entry.get("files", []):
            if f.get("hashes", {}).get("sha256") == sha256:
                return True
    return False


def find_catalog_entry_by_item_id(catalog: list, item_id: str) -> dict | None:
    for entry in catalog:
        if entry.get("id") == slugify(item_id):
            return entry
        for m in entry.get("mirrors", []):
            if m.get("identifier") == item_id:
                return entry
    return None


def unique_preserve(values: list) -> list:
    seen = set()
    out = []
    for v in values:
        if v and v not in seen:
            seen.add(v)
            out.append(v)
    return out


def refresh_catalog_entry_summary(
    entry: dict,
    item_id: str,
    preferred_title: str | None = None,
    shared_notes: str | None = None,
) -> None:
    files = get_entry_files(entry)
    entry["files"] = files

    total_bytes = sum(f.get("size_bytes") or 0 for f in files)
    archs = unique_preserve([f.get("architecture") for f in files if f.get("architecture")])
    langs = unique_preserve([f.get("language") for f in files if f.get("language")])
    kbs = unique_preserve([f.get("kb") for f in files if f.get("kb")])
    versions = unique_preserve([f.get("version") for f in files if f.get("version")])

    entry["size_bytes"] = total_bytes
    entry["architecture"] = ", ".join(archs) if archs else "unknown"
    entry["language"] = ", ".join(langs) if langs else "en-US"
    entry["kb"] = ", ".join(kbs) if kbs else None
    entry["version"] = versions[0] if len(versions) == 1 else None

    if len(files) == 1:
        f0 = files[0]
        entry["filename"] = f0["filename"]
        entry["hashes"] = f0["hashes"]
        entry["title"] = preferred_title or f0.get("title") or f0["filename"]
    else:
        entry["filename"] = f"{len(files)} files"
        entry["hashes"] = files[0].get("hashes", {})
        if preferred_title:
            entry["title"] = preferred_title

    if shared_notes:
        entry["notes"] = shared_notes
    else:
        file_notes = unique_preserve([f.get("notes") for f in files if f.get("notes")])
        if len(file_notes) == 1:
            entry["notes"] = file_notes[0]

    details_url = f"https://archive.org/details/{item_id}"
    primary_dl = (
        files[0].get("download_url")
        if len(files) == 1
        else details_url
    )
    entry["mirrors"] = [
        {
            "host": "archive.org",
            "identifier": item_id,
            "details_url": details_url,
            "download_url": primary_dl,
        }
    ]


def build_item_ia_metadata(
    item_id: str,
    entry: dict,
    fallback_title: str,
) -> dict:
    files = get_entry_files(entry)
    products = entry.get("products", [])
    category = entry.get("category", "software")

    all_subjects = unique_preserve(
        ["Microsoft", category]
        + [f.get("architecture") for f in files]
        + [f.get("language") for f in files]
        + products
        + [f.get("kb") for f in files]
    )

    desc_lines = [
        f"Products: {', '.join(products)}",
        f"Category: {category}",
    ]

    if len(files) == 1:
        f0 = files[0]
        desc_lines.append(f"Original Filename: {f0['filename']}")
        if f0.get("version"):
            desc_lines.append(f"File Version: {f0['version']}")
        if f0.get("language"):
            desc_lines.append(f"Language: {f0['language']}")
        note_text = entry.get("notes") or f0.get("notes")
        if note_text:
            desc_lines.append(f"Notes: {note_text}")
        desc_lines.append(f"SHA-256: {f0['hashes']['sha256']}")
        desc_lines.append(f"SHA-1: {f0['hashes']['sha1']}")
        item_title = entry.get("title") or fallback_title
    else:
        if entry.get("notes"):
            desc_lines.append(f"Notes: {entry['notes']}")

        desc_lines.append(f"\nFiles ({len(files)}):")
        for f in files:
            header = f"- {f['filename']}"
            if f.get("version"):
                header += f" (v{f['version']})"
            if f.get("language"):
                header += f" [{f['language']}]"
            desc_lines.append(header)
            if f.get("notes") and f.get("notes") != entry.get("notes"):
                desc_lines.append(f"  Notes: {f['notes']}")
            desc_lines.append(f"  SHA-256: {f['hashes']['sha256']}")
            desc_lines.append(f"  SHA-1: {f['hashes']['sha1']}")

        item_title = entry.get("title") or fallback_title

    return {
        "mediatype": "software",
        "title": item_title,
        "creator": "Microsoft Corporation",
        "subject": all_subjects,
        "description": "\n".join(desc_lines),
    }


def sync_ia_item_metadata(
    item_id: str,
    entry: dict,
    fallback_title: str,
) -> None:
    ia_metadata = build_item_ia_metadata(item_id, entry, fallback_title)
    print(
        f"Updating Archive.org metadata for '{item_id}'...",
        flush=True,
    )
    res = modify_metadata(identifier=item_id, metadata=ia_metadata)
    res.raise_for_status()


def process_single_file(
    file_path: Path,
    category: str,
    products: list,
    title: str,
    item_id: str,
    catalog: list,
    item_title_override: str | None = None,
    notes: str | None = None,
    arch_override: str | None = None,
    lang_override: str | None = None,
    ver_override: str | None = None,
) -> bool:
    print(f"\n[1/3] Hashing & inspecting {file_path.name}...", flush=True)
    hashes = compute_hashes(file_path)

    if catalog_has_sha256(catalog, hashes["sha256"]):
        print(f"Skipping: {file_path.name} (already in catalog)", flush=True)
        return False

    size_bytes = file_path.stat().st_size
    extracted = extract_metadata_from_filename(file_path.name)
    win_info = get_windows_file_info(file_path)

    final_arch = (
        normalize_arch(arch_override)
        if arch_override
        else extracted["architecture"]
    )
    final_lang = lang_override.strip() if lang_override else extracted["language"]
    final_version = (
        normalize_version(ver_override)
        if ver_override
        else (win_info.get("version") or None)
    )

    file_title = (
        build_auto_title(file_path, extracted, win_info, final_version)
        if title.lower() == "auto"
        else title
    )

    subjects = unique_preserve(
        ["Microsoft", category, final_arch, final_lang]
        + products
        + ([extracted["kb"]] if extracted["kb"] else [])
    )

    products_str = ", ".join(products)
    desc_lines = [
        f"Products: {products_str}",
        f"Category: {category}",
        f"Original Filename: {file_path.name}",
    ]
    if final_version:
        desc_lines.append(f"File Version: {final_version}")
    if final_lang:
        desc_lines.append(f"Language: {final_lang}")
    if notes:
        desc_lines.append(f"Notes: {notes}")
    desc_lines.append(f"SHA-256: {hashes['sha256']}")
    desc_lines.append(f"SHA-1: {hashes['sha1']}")

    initial_ia_metadata = {
        "mediatype": "software",
        "title": item_title_override or file_title,
        "creator": "Microsoft Corporation",
        "subject": subjects,
        "description": "\n".join(desc_lines),
    }

    print(
        f"[2/3] Uploading '{file_path.name}' to Archive.org ({item_id})...",
        flush=True,
    )
    with tempfile.TemporaryDirectory() as tmpdir:
        sidecar_path = Path(tmpdir) / f"{file_path.name}.sha256"
        sidecar_path.write_text(
            f"{hashes['sha256']} *{file_path.name}\n", encoding="utf-8"
        )

        upload_with_retry(
            item_id=item_id,
            files=list((str(file_path), str(sidecar_path))),
            metadata=initial_ia_metadata,
        )

    print("[3/3] Updating entry in catalog.json...", flush=True)
    download_url = f"https://archive.org/download/{item_id}/{file_path.name}"

    file_record = {
        "filename": file_path.name,
        "title": file_title,
        "kb": extracted["kb"],
        "version": final_version,
        "architecture": final_arch,
        "language": final_lang,
        "notes": notes or None,
        "size_bytes": size_bytes,
        "hashes": hashes,
        "download_url": download_url,
    }

    existing_entry = find_catalog_entry_by_item_id(catalog, item_id)
    if existing_entry is not None:
        existing_files = get_entry_files(existing_entry)
        existing_files.append(file_record)
        existing_entry["files"] = existing_files
        existing_entry["products"] = unique_preserve(
            existing_entry.get("products", []) + products
        )
        existing_entry["product"] = ", ".join(existing_entry["products"])
        refresh_catalog_entry_summary(
            existing_entry,
            item_id=item_id,
            preferred_title=item_title_override or existing_entry.get("title"),
            shared_notes=notes,
        )
    else:
        new_entry = {
            "id": slugify(item_id),
            "category": category,
            "product": products_str,
            "products": products,
            "title": item_title_override or file_title,
            "filename": file_path.name,
            "kb": extracted["kb"],
            "version": final_version,
            "architecture": final_arch,
            "language": final_lang,
            "notes": notes or None,
            "added_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "size_bytes": size_bytes,
            "hashes": hashes,
            "files": [file_record],
            "mirrors": [
                {
                    "host": "archive.org",
                    "identifier": item_id,
                    "details_url": f"https://archive.org/details/{item_id}",
                    "download_url": download_url,
                }
            ],
        }
        catalog.append(new_entry)

    save_catalog(catalog)
    return True


def ingest_target(
    target_path: Path,
    category: str,
    product_arg: str,
    title: str,
    identifier: str | None = None,
    git_push: bool = False,
    notes: str | None = None,
    arch_override: str | None = None,
    lang_override: str | None = None,
    ver_override: str | None = None,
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
        batch_title = (
            f"{', '.join(products)} ({target_path.name})"
            if title.lower() == "auto"
            else title
        )
        print(
            f"Batch mode: {len(files)} files -> Archive.org '{item_id}' "
            f"(1 catalog entry)",
            flush=True,
        )

        for idx, f in enumerate(files, start=1):
            print(f"\n--- File {idx} of {len(files)} ---", flush=True)
            if process_single_file(
                f,
                category,
                products,
                title,
                item_id,
                catalog,
                item_title_override=batch_title,
                notes=notes,
                arch_override=arch_override,
                lang_override=lang_override,
                ver_override=ver_override,
            ):
                added_count += 1

        if added_count > 0:
            entry = find_catalog_entry_by_item_id(catalog, item_id)
            if entry:
                sync_ia_item_metadata(item_id, entry, batch_title)
            git_commit_and_push(
                f"Batch add {added_count} files ({item_id})", push=git_push
            )
    else:
        item_id = identifier or slugify(f"ms-{category}-{target_path.stem}")
        item_title_override = None if title.lower() == "auto" else title
        if process_single_file(
            target_path,
            category,
            products,
            title,
            item_id,
            catalog,
            item_title_override=item_title_override,
            notes=notes,
            arch_override=arch_override,
            lang_override=lang_override,
            ver_override=ver_override,
        ):
            added_count = 1
            entry = find_catalog_entry_by_item_id(catalog, item_id)
            if entry:
                sync_ia_item_metadata(item_id, entry, target_path.stem)
            git_commit_and_push(
                f"Add {target_path.name} ({item_id})", push=git_push
            )

    print(f"\nAll done! Added {added_count} file(s).", flush=True)


def parse_cli_args(raw_args: list) -> tuple:
    positional = []
    should_push = False
    notes = None
    arch = None
    lang = None
    ver = None

    i = 0
    while i < len(raw_args):
        arg = raw_args[i]
        if arg == "--push":
            should_push = True
        elif arg == "--notes":
            if i + 1 >= len(raw_args):
                raise ValueError("--notes requires a text value")
            notes = raw_args[i + 1].strip() or None
            i += 1
        elif arg.startswith("--notes="):
            notes = arg.split("=", 1)[1].strip() or None
        elif arg == "--arch":
            if i + 1 >= len(raw_args):
                raise ValueError("--arch requires a value")
            arch = raw_args[i + 1].strip() or None
            i += 1
        elif arg.startswith("--arch="):
            arch = arg.split("=", 1)[1].strip() or None
        elif arg == "--lang":
            if i + 1 >= len(raw_args):
                raise ValueError("--lang requires a value")
            lang = raw_args[i + 1].strip() or None
            i += 1
        elif arg.startswith("--lang="):
            lang = arg.split("=", 1)[1].strip() or None
        elif arg == "--ver":
            if i + 1 >= len(raw_args):
                raise ValueError("--ver requires a value")
            ver = raw_args[i + 1].strip() or None
            i += 1
        elif arg.startswith("--ver="):
            ver = arg.split("=", 1)[1].strip() or None
        else:
            positional.append(arg)
        i += 1

    return positional, should_push, notes, arch, lang, ver


if __name__ == "__main__":
    try:
        args, should_push, notes, arch, lang, ver = parse_cli_args(sys.argv[1:])
    except ValueError as err:
        print(f"Error: {err}")
        sys.exit(1)

    if len(args) < 4:
        print(
            "Usage:\n"
            "  python ingest.py <file_or_folder> <category> "
            '"<product1, product2>" <title_or_auto> [ia_id] '
            '[--arch x86|x64|arm64|ia64] [--lang en-US] [--ver 1.0.0.0] '
            '[--notes "Your note"] [--push]'
        )
        sys.exit(1)

    ingest_target(
        target_path=Path(args.pop(0)),
        category=args.pop(0),
        product_arg=args.pop(0),
        title=args.pop(0),
        identifier=args.pop(0) if len(args) > 0 else None,
        git_push=should_push,
        notes=notes,
        arch_override=arch,
        lang_override=lang,
        ver_override=ver,
    )