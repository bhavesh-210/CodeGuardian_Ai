"""Publish the CodeGuardian web app as a Hugging Face Space (Docker).

    .venv/bin/python -m pip install huggingface_hub
    .venv/bin/hf auth login                      # paste a token with "write" access (huggingface.co/settings/tokens)
    .venv/bin/python deploy/huggingface/deploy.py <your-hf-username>[/<space-name>]

Uploads the committed code (git HEAD) plus this folder's README as the Space card. Then, in the Space's
Settings -> Variables and secrets, add the secrets GEMINI_API_KEY and CG_ACCESS_CODE yourself.
"""
import io
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path

from huggingface_hub import HfApi

ROOT = Path(__file__).resolve().parents[2]


def main() -> None:
    if len(sys.argv) != 2:
        raise SystemExit(__doc__)
    repo_id = sys.argv[1] if "/" in sys.argv[1] else f"{sys.argv[1]}/codeguardian"
    with tempfile.TemporaryDirectory() as tmp:
        archive = subprocess.run(["git", "archive", "--format=tar", "HEAD"], cwd=ROOT, check=True,
                                 capture_output=True).stdout
        tarfile.open(fileobj=io.BytesIO(archive)).extractall(tmp)
        (Path(tmp) / "README.md").write_text((Path(__file__).parent / "README.md").read_text())
        api = HfApi()
        api.create_repo(repo_id, repo_type="space", space_sdk="docker", exist_ok=True)
        api.upload_folder(repo_id=repo_id, repo_type="space", folder_path=tmp,
                          ignore_patterns=["eval/cases/bugsinpy/*", "submission/*", ".env", "*.mp4"],
                          commit_message="Deploy CodeGuardian web app")
    print(f"Uploaded. Building now: https://huggingface.co/spaces/{repo_id}")
    print("Next: Settings -> Variables and secrets -> add secrets GEMINI_API_KEY and CG_ACCESS_CODE.")
    print(f"App link (after the build, about 3 minutes): https://{repo_id.replace('/', '-').lower()}.hf.space")


if __name__ == "__main__":
    main()
