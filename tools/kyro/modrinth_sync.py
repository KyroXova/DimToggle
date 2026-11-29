"""
Modrinth release publisher and description/environment sync for DimToggle.
Uploads release JARs with proper metadata (Minecraft version, ModLoader,
Server-side environment) and syncs the project description.
"""

from __future__ import annotations

import glob
import hashlib
import json
import os
import sys
import time

import requests

MODRINTH_API_BASE = "https://api.modrinth.com/v2"
USER_AGENT = "KyroXova/DimToggle/modrinth-sync (https://github.com/KyroXova/DimToggle)"


def load_mod_properties(path: str = "properties/mod.properties") -> dict[str, str]:
    props: dict[str, str] = {}
    if os.path.exists(path):
        with open(path, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if line and not line.startswith("#") and "=" in line:
                    k, v = line.split("=", 1)
                    props[k.strip()] = v.strip()
    return props


def sync_project_metadata(auth_headers: dict[str, str], project_id: str, description_text: str) -> bool:
    print(f"Updating Modrinth project description and environment for Project ID: {project_id}...")
    url = f"{MODRINTH_API_BASE}/project/{project_id}"
    payload = {
        "body": description_text,
        "environment": "server_only",
        "client_side": "unsupported",
        "server_side": "required",
    }
    try:
        resp = requests.patch(url, json=payload, headers=auth_headers, timeout=60)
        if resp.status_code in (200, 204):
            v3_resp = requests.patch(
                f"https://api.modrinth.com/v3/project/{project_id}",
                json={"environment": "server_only"},
                headers=auth_headers,
                timeout=60,
            )
            if v3_resp.status_code not in (200, 204):
                print(f"Modrinth v3 environment note HTTP {v3_resp.status_code}: {v3_resp.text}")
            print("Modrinth project description and environment updated successfully.")
            return True
        print(f"Modrinth project update HTTP {resp.status_code}: {resp.text}")
        return False
    except requests.RequestException as exc:
        print(f"Failed to update Modrinth project: {exc}")
        return False


def fetch_existing_versions(auth_headers: dict[str, str], project_id: str) -> list[dict]:
    url = f"{MODRINTH_API_BASE}/project/{project_id}/version"
    try:
        resp = requests.get(url, headers=auth_headers, timeout=20)
        if resp.status_code == 200:
            data = resp.json()
            if isinstance(data, list):
                print(f"Retrieved {len(data)} existing version(s) from Modrinth.")
                return data
        print(f"Notice: Modrinth version check returned HTTP {resp.status_code}: {resp.text}")
    except requests.RequestException as exc:
        print(f"Notice: Failed to fetch existing Modrinth versions: {exc}")
    return []


def upload_version(auth_headers: dict[str, str], jar_path: str, metadata: dict) -> bool:
    filename = os.path.basename(jar_path)
    url = f"{MODRINTH_API_BASE}/version"
    try:
        with open(jar_path, "rb") as f:
            files = {
                "data": (None, json.dumps(metadata), "application/json"),
                "file": (filename, f, "application/java-archive"),
            }
            resp = requests.post(url, headers=auth_headers, files=files, timeout=60)
        if resp.status_code in (200, 201):
            created = resp.json()
            print(f"Uploaded {filename} -> Modrinth version {created.get('id')} ({metadata['version_number']})")
            return True
        print(f"Failed to upload {filename} (HTTP {resp.status_code}): {resp.text}")
        return False
    except requests.RequestException as exc:
        print(f"Error uploading {filename}: {exc}")
        return False


def main() -> None:
    token = os.environ.get("MODRINTH_TOKEN", "").strip()
    project_slug_or_id = os.environ.get("MODRINTH_PROJECT_ID", "").strip()

    props = load_mod_properties()
    if not project_slug_or_id:
        project_slug_or_id = props.get("modrinth.project.id", "").strip()

    mod_version = props.get("mod.version", "2.0.1")
    if not token:
        print("Notice: MODRINTH_TOKEN is not configured. Skipping Modrinth sync/upload.")
        sys.exit(0)
    if not project_slug_or_id:
        print("Notice: Modrinth Project ID not found. Set MODRINTH_PROJECT_ID or modrinth.project.id.")
        sys.exit(0)

    auth_headers = {"Authorization": token, "User-Agent": USER_AGENT}
    proj_resp = requests.get(f"{MODRINTH_API_BASE}/project/{project_slug_or_id}", headers=auth_headers, timeout=20)
    if proj_resp.status_code != 200:
        print(f"Failed to resolve Modrinth project '{project_slug_or_id}' (HTTP {proj_resp.status_code}): {proj_resp.text}")
        sys.exit(1)
    project_id = proj_resp.json()["id"]
    print(f"Starting Modrinth release sync for DimToggle {mod_version} (Project ID: {project_id})...")

    desc_path = "Curseforge-desc.md" if os.path.exists("Curseforge-desc.md") else "README.md"
    metadata_ok = True
    if os.path.exists(desc_path):
        with open(desc_path, "r", encoding="utf-8") as f:
            metadata_ok = sync_project_metadata(auth_headers, project_id, f.read().strip())

    existing_versions = fetch_existing_versions(auth_headers, project_id)
    existing_numbers = {str(v.get("version_number", "")).strip().lower() for v in existing_versions}
    existing_filenames = {
        str(file_info.get("filename", "")).strip().lower()
        for v in existing_versions
        for file_info in v.get("files", [])
        if file_info.get("filename")
    }
    existing_sha512s = {
        file_info.get("hashes", {}).get("sha512")
        for v in existing_versions
        for file_info in v.get("files", [])
        if file_info.get("hashes", {}).get("sha512")
    }

    jars = sorted(set(glob.glob("release-jars/*.jar") + glob.glob("build/*/*/libs/*.jar")))
    release_jars = [j for j in jars if not j.endswith("-dev.jar") and not j.endswith("-sources.jar")]
    if not release_jars:
        print("No release JARs found to upload to Modrinth.")
        sys.exit(0)

    release_type = os.environ.get("MODRINTH_RELEASE_TYPE", "release")
    success_count = 0
    fail_count = 0

    for jar_path in release_jars:
        filename = os.path.basename(jar_path)
        name_no_ext = os.path.splitext(filename)[0]
        parts = name_no_ext.split("-")
        if len(parts) >= 4 and parts[0] == "dimtoggle":
            mc = parts[1]
            loader = parts[2]
            file_version = "-".join(parts[3:])
        else:
            print(f"Skipping non-standard jar name: {filename}")
            continue

        version_number = f"{file_version}+{mc}-{loader.lower()}"
        with open(jar_path, "rb") as jf:
            sha512 = hashlib.sha512(jf.read()).hexdigest()

        if (
            filename.lower() in existing_filenames
            or version_number.lower() in existing_numbers
            or sha512 in existing_sha512s
        ):
            print(f"Skipping {filename}: already exists on Modrinth ({version_number}).")
            success_count += 1
            continue

        changelog_path = os.path.join("changelogs", f"changelog_1.0.0_to_{file_version}.md")
        if not os.path.exists(changelog_path):
            changelog_path = os.path.join("changelogs", f"changelog_{file_version}.md")
        if os.path.exists(changelog_path):
            with open(changelog_path, "r", encoding="utf-8") as cf:
                changelog = cf.read().strip()
        else:
            changelog = (
                f"### DimToggle {file_version} for Minecraft {mc} ({loader.capitalize()})\n\n"
                f"- Server-side dimension access and locking utility.\n"
                f"- Environment: Server-side (clients do not need to install).\n"
                f"- Full release notes: https://github.com/KyroXova/DimToggle/releases/tag/v{file_version}"
            )

        metadata = {
            "project_id": project_id,
            "name": f"DimToggle {file_version} [{mc}] [{loader.capitalize()}]",
            "version_number": version_number,
            "changelog": changelog,
            "dependencies": [],
            "game_versions": [mc],
            "version_type": release_type,
            "loaders": [loader.lower()],
            "featured": False,
            "status": "listed",
            "file_parts": ["file"],
            "primary_file": "file",
        }
        if upload_version(auth_headers, jar_path, metadata):
            success_count += 1
            existing_filenames.add(filename.lower())
            existing_numbers.add(version_number.lower())
            existing_sha512s.add(sha512)
        else:
            fail_count += 1
        time.sleep(1)

    print(f"Modrinth upload complete: {success_count} succeeded, {fail_count} failed.")
    if fail_count > 0 or not metadata_ok:
        sys.exit(1)


if __name__ == "__main__":
    main()
