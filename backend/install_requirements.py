"""Install the exact Agent lock; the new storage driver uses system libpq."""
import argparse
import importlib.metadata
from pathlib import Path
import subprocess
import sys


def require_clean_storage_dependencies():
    # Retain the explicit unpatched serializer prohibition. A clean Agent
    # environment must not silently carry the retired vector backend or
    # unofficial bundled libpq implementation from an old environment.
    forbidden=("orjson","chromadb","langchain-chroma","onnxruntime","psycopg-binary","psycopg-c")
    for name in forbidden:
        try:
            importlib.metadata.distribution(name)
        except importlib.metadata.PackageNotFoundError:
            continue
        raise SystemExit("Use a clean Agent virtual environment; unexpected distribution: "+name)


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--retries",type=int,default=5)
    parser.add_argument("--timeout",type=int,default=120)
    parser.add_argument("--docker-build", action="store_true", help="Use the mounted ImageMath compiler stage")
    options=parser.parse_args()
    require_clean_storage_dependencies()
    pip=[sys.executable,"-m","pip"]
    network=["--retries",str(options.retries),"--timeout",str(options.timeout)]
    requirements=Path(__file__).resolve().with_name("requirements.txt")
    subprocess.run(pip+["install",*network,"-r",str(requirements)],check=True)
    # pip considers the old official wheel up to date even on an in-place upgrade.
    backport = requirements.parent / "security/pillow-backport/backport.py"
    args = ["--docker-build"] if options.docker_build else []
    subprocess.run([sys.executable, str(backport), *args], check=True)
    require_clean_storage_dependencies()
    subprocess.run(pip+["check"],check=True)


if __name__=="__main__":
    main()
