"""Prepare an independent IDHK Bench source distribution from the checked-out tree."""

import argparse
import os
import shutil
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
OVERLAY = HERE / "overlay"


def prepare(destination: Path) -> None:
    destination = destination.resolve()
    if destination.is_relative_to(ROOT):
        raise ValueError("Choose a new directory outside the source checkout")
    destination.mkdir()
    try:
        shutil.copytree(
            ROOT / "bench",
            destination / "bench",
            ignore=shutil.ignore_patterns("__pycache__", "*.pyc", ".pytest_cache"),
        )
        for name in ("pyproject.toml", "README.md", "LICENSE", "easy-install.py", "uv.lock"):
            shutil.copy2(ROOT / name, destination / name)

        # Never let git apply discover a parent repository or use an inherited worktree.
        env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
        env["GIT_CEILING_DIRECTORIES"] = str(destination.parent)
        subprocess.run(
            ["git", "apply", str(HERE / "integration.patch")],
            cwd=destination,
            env=env,
            check=True,
        )
        for source in OVERLAY.rglob("*.py"):
            target = destination / source.relative_to(OVERLAY)
            if target.exists():
                raise FileExistsError(f"Upstream now provides {target.relative_to(destination)}")
            shutil.copy2(source, target)
    except BaseException:
        shutil.rmtree(destination)
        raise


def verify(destination: Path) -> None:
    tests = sorted(str(p.relative_to(OVERLAY)) for p in OVERLAY.rglob("test_*.py"))
    tests.extend([
        "bench/tests/test_utils.py::TestUtils::test_resolve_deps_overwrite_skips_prompt",
        "bench/tests/test_utils.py::TestUtils::test_node_install_command",
        "bench/tests/test_init.py::TestBenchInit::test_python_requirements_without_apps",
        "bench/tests/test_init.py::TestBenchInit::test_macos_python_requirements_pkg_config_path",
    ])
    subprocess.run([sys.executable, "-m", "pytest", "-q", *tests], cwd=destination, check=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("destination", type=Path, help="New directory outside this checkout")
    parser.add_argument("--test", action="store_true", help="Run regressions after preparing")
    args = parser.parse_args()
    prepare(args.destination)
    if args.test:
        verify(args.destination)
