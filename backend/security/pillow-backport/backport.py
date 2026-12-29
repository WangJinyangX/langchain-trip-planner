"""Build and install only Pillow's ImageMath extension. See README.md for provenance."""
import argparse
from base64 import urlsafe_b64encode
import csv
import hashlib
from importlib.metadata import distribution
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import sys
import sysconfig
import tempfile


def compile_extension(output):
    source = Path(__file__).resolve().parent / "src/_imagingmath.c"
    include = sysconfig.get_path("include")
    if sys.platform == "win32":
        cc = os.environ.get("CC", "cl")
        library = Path(sys.base_prefix) / "libs" / f"python{sys.version_info.major}{sys.version_info.minor}.lib"
        if Path(cc).stem.lower() == "cl":
            command = [cc, "/LD", "/O2", "/MD", "/I" + include, source, "/link", library, "/OUT:" + str(output)]
        else:
            command = [cc, "-shared", "-O2", "-Wl,--no-insert-timestamp,--dynamicbase,--nxcompat",
                       "-I" + include, source, library, "-o", output]
    else:
        cc = shlex.split(os.environ.get("CC") or sysconfig.get_config_var("CC"))
        linker = ["-bundle", "-undefined", "dynamic_lookup"] if sys.platform == "darwin" else [
            "-shared", "-Wl,-z,relro,-z,now"]
        command = [*cc, *linker, "-O2", "-fPIC", "-fstack-protector-strong", "-D_FORTIFY_SOURCE=2",
                   "-I" + include, source, "-o", output, "-lm"]
    subprocess.run(command, cwd=output.parent, check=True)


def install(extension):
    package = distribution("pillow")
    if package.version != "13.0.0":
        raise RuntimeError("Reassess the ImageMath backport for Pillow " + package.version)
    relative = "PIL/_imagingmath" + sysconfig.get_config_var("EXT_SUFFIX")
    target = Path(package.locate_file(relative))
    record = Path(package.locate_file("pillow-13.0.0.dist-info/RECORD"))
    with record.open(encoding="utf-8", newline="") as stream:
        rows = list(csv.reader(stream))
    [entry] = [row for row in rows if row[0] == relative]
    receipt = "pillow-13.0.0.dist-info/IMAGEMATH"
    rows = [row for row in rows if row[0] != receipt]
    digest = hashlib.sha256(extension.read_bytes()).digest()
    entry[1:] = ["sha256=" + urlsafe_b64encode(digest).decode().rstrip("="), str(extension.stat().st_size)]
    notice = f"f1d7ae17507a9131ee5f7599dd045a6ef4d40e08 {digest.hex()}\n".encode()
    notice_hash = urlsafe_b64encode(hashlib.sha256(notice).digest()).decode().rstrip("=")
    rows.append([receipt, "sha256=" + notice_hash, str(len(notice))])
    # Keep the upstream codecs and metadata. Replace the binary even if pip reused 13.0.0.
    with tempfile.TemporaryDirectory(dir=target.parent) as work:
        binary = Path(work) / target.name
        shutil.copyfile(extension, binary)
        with (Path(work) / "RECORD").open("w", encoding="utf-8", newline="") as stream:
            csv.writer(stream).writerows(rows)
        binary.replace(target)
        record.with_name("IMAGEMATH").write_bytes(notice)
        (Path(work) / "RECORD").replace(record)
    print("Pillow 13.0.0 ImageMath backport (f1d7ae1) sha256", digest.hex())


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    action = parser.add_mutually_exclusive_group()
    action.add_argument("--compile", action="store_true")
    action.add_argument("--docker-build", action="store_true")
    args = parser.parse_args()
    extension = Path(__file__).resolve().with_name("extension")
    if args.compile:
        compile_extension(extension)
    elif args.docker_build:
        # The release target uses the pinned Linux/amd64 CPython build stage.
        if hashlib.sha256(extension.read_bytes()).hexdigest() != "c77772b0f575f8b1f72aaa8e4e38b1e6cb68cf3f6a8bbe065370ebb27c56ff58":
            raise RuntimeError("Unexpected ImageMath compiler output")
        install(extension)
    else:
        with tempfile.TemporaryDirectory() as work:
            output = Path(work) / ("_imagingmath" + sysconfig.get_config_var("EXT_SUFFIX"))
            compile_extension(output)
            install(output)
