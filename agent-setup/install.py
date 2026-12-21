"""Install the optional operator in a private local agent workspace."""
from pathlib import Path
import argparse
import shutil
import subprocess
import tempfile

REPOSITORY = "https://github.com/Kesha3007/marketingskills.git"
REVISION = "2b404cd682c02b008efc637e0eb2867c07b10a61"
SKILL_SOURCE = Path(__file__).resolve().parent.parent / ".agents" / "skills" / "google-ads-operator"


def git(*args, cwd):
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


def snapshot(folder):
    return {p.relative_to(folder).as_posix(): p.read_bytes() for p in folder.rglob("*") if p.is_file()}


def install(workspace):
    workspace = Path(workspace).resolve()
    workspace.mkdir(parents=True, exist_ok=True)
    skill = workspace / ".agents" / "skills" / "google-ads-operator"
    vendor = workspace / ".agents" / "vendor" / "marketingskills"
    if not (SKILL_SOURCE / "SKILL.md").is_file():
        raise ValueError("Router skill is missing from this checkout")
    if skill.exists() and (not skill.is_dir() or snapshot(skill) != snapshot(SKILL_SOURCE)):
        raise ValueError(f"Refusing to replace a different installed skill: {skill}")

    if vendor.exists():
        if not (vendor / ".git").is_dir():
            raise ValueError(f"Refusing to replace a non-Git vendor directory: {vendor}")
        if git("rev-parse", "HEAD", cwd=vendor) != REVISION or git("status", "--porcelain", "--untracked-files=all", cwd=vendor):
            raise ValueError(f"Vendor checkout differs from the clean pinned revision: {vendor}")
    else:
        vendor.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=vendor.parent) as staging:
            checkout = Path(staging) / "checkout"
            checkout.mkdir()
            git("init", cwd=checkout)
            git("fetch", "--depth=1", REPOSITORY, REVISION, cwd=checkout)
            git("checkout", "--detach", "FETCH_HEAD", cwd=checkout)
            if git("rev-parse", "HEAD", cwd=checkout) != REVISION:
                raise ValueError("Unexpected marketing repository revision")
            if not (checkout / "skills" / "ads" / "SKILL.md").is_file():
                raise ValueError("Pinned marketing library is missing its ads skill")
            checkout.rename(vendor)

    if not skill.exists():
        skill.parent.mkdir(parents=True, exist_ok=True)
        shutil.copytree(SKILL_SOURCE, skill)
    print(f"Router: {skill}")
    print(f"Marketing library: {vendor} @ {REVISION}")
    print("No Google Ads access or campaigns changed. Restart Codex in the workspace.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workspace", required=True, type=Path)
    options = parser.parse_args()
    try:
        install(options.workspace)
    except (OSError, ValueError, subprocess.CalledProcessError) as exc:
        parser.exit(1, f"Setup failed: {exc}\n")
