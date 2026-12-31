"""Copy a reviewed demo into a new directory, without Git history or file metadata."""

import argparse
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PACKAGING = (
    ".dockerignore", ".gitignore", "Dockerfile", "render.yaml", "README.md",
    "docs/README.md", "docs/DEPLOYMENT.md", "deploy/export_demo.py",
)


def source(name: str) -> Path:
    path = ROOT / name
    if not path.is_relative_to(ROOT) or path.resolve() != path or not path.is_file():
        raise SystemExit(f"Expected a regular file with no symlinks: {name}")
    return path


def manifest() -> list[str]:
    """Accept only the literal runtime files listed in both packaging controls."""
    rules = [line for line in source(".dockerignore").read_text().splitlines()
             if line and not line.startswith("#")]
    if not rules or rules[0] != "**":
        raise SystemExit("Expected a deny-by-default .dockerignore")
    runtime = []
    for rule in rules[1:]:
        if not re.fullmatch(
            r"!(?:requirements-demo\.txt|regwatch/(?:agents/)?\w+\.py|ui/\w+\.py|"
            r"ui/static/(?:index\.html|app\.js|styles\.css)|data/policies\.json|"
            r"data/real/sources(?:/(?:afm|amf|bafin|cnmv|eba|esma))?\.json)", rule
        ):
            raise SystemExit(f"Not a literal runtime path: {rule}")
        runtime.append(rule[1:])
    dockerfile = source("Dockerfile").read_text().replace("\\\n", " ")
    copied = [name for line in dockerfile.splitlines() if line.startswith("COPY ")
              for name in line.split()[1:-1]]
    if not runtime or sorted(copied) != sorted(runtime):
        raise SystemExit("Dockerfile COPY sources and .dockerignore disagree")
    return sorted([*PACKAGING, *runtime])


def export(destination: Path) -> None:
    target = destination.parent.resolve() / destination.name
    if target.is_symlink() or target.is_relative_to(ROOT) or any(
        (parent / ".git").exists() for parent in target.parents
    ):
        raise SystemExit("Choose a new directory outside Git checkouts and symlinks")
    files = {name: source(name).read_bytes() for name in manifest()}
    target.mkdir(mode=0o700, exist_ok=False)
    for name, data in files.items():
        path = target / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    print(f"Exported {len(files)} files to {target}. Review before sharing.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("destination", type=Path, help="new directory outside any checkout")
    export(parser.parse_args().destination)
