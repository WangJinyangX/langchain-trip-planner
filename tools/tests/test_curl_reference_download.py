"""Exercise the real POSIX reference fetch with controlled curl responses, without network."""

import hashlib
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
CANONICAL = ROOT / "deploy/images/curl-maintenance/fetch-and-verify.sh"
GOOD = b"synthetic public recipe bytes\n"
BAD = b"incorrect recipe bytes\n"
COMMIT = "c" * 40
BLOB = hashlib.sha1(f"blob {len(GOOD)}\0".encode() + GOOD).hexdigest()
SHA = hashlib.sha256(GOOD).hexdigest()


def shell():
    if found := shutil.which("sh"):
        return found
    if os.name == "nt":
        core = Path(subprocess.check_output(["git", "--exec-path"], text=True).strip())
        candidate = core.parents[2] / "bin/sh.exe"
        if candidate.is_file():
            return str(candidate)
    raise RuntimeError("The POSIX shell is required to test the source acquisition script")


# A function, not an alternate network client: the tested function calls curl
# normally; every argv and response is captured in an isolated test directory.
FAKE_CURL = """
curl() {
  printf 'BEGIN\n' >> calls
  destination=''
  last=''
  while [ "$#" -gt 0 ]; do
    value=$1
    printf '%s\n' "$value" >> calls
    shift
    if [ "$value" = --output ]; then
      destination=$1
      printf '%s\n' "$destination" >> calls
      shift
    fi
    last=$value
  done
  test "$destination" = reference.part || return 99
  case "$last" in
    https://raw.githubusercontent.com/alpinelinux/aports/*/main/curl/APKBUILD)
      code=$PRIMARY_CODE; rc=$PRIMARY_RC; body=$PRIMARY_BODY; leftover=$PRIMARY_LEFTOVER ;;
    https://api.github.com/repos/alpinelinux/aports/git/blobs/*)
      code=$FALLBACK_CODE; rc=$FALLBACK_RC; body=$FALLBACK_BODY; leftover=$FALLBACK_LEFTOVER ;;
    *) return 98 ;;
  esac
  if [ "$body" != none ]; then cp "$body" "$destination"; fi
  if [ "$rc" != 0 ] && [ "$leftover" = no ]; then rm -f -- "$destination"; fi
  printf '%s' "$code"
  return "$rc"
}
"""


class CurlReferenceDownloadTests(unittest.TestCase):
    def run_fetch(self, *, preexisting=False, blob=BLOB, **responses):
        text = CANONICAL.read_text(encoding="utf-8")
        # Run the exact deployed function, including its cleanup and verification.
        body = "fetch_reference() (\n" + text.split("fetch_reference() (\n", 1)[1].split("\n)\nsrc=", 1)[0] + "\n)\n"
        environment = {**os.environ, "OFFICIAL_RECIPE_COMMIT": COMMIT, "OFFICIAL_RECIPE_BLOB": blob,
                       "OFFICIAL_RECIPE_SHA256": SHA, "PRIMARY_CODE": "200", "PRIMARY_RC": "0",
                       "PRIMARY_BODY": "good", "PRIMARY_LEFTOVER": "no", "FALLBACK_CODE": "200",
                       "FALLBACK_RC": "0", "FALLBACK_BODY": "good", "FALLBACK_LEFTOVER": "no", **responses}
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            (folder / "good").write_bytes(GOOD)
            (folder / "bad").write_bytes(BAD)
            part = folder / "reference.part"
            if preexisting:
                part.write_bytes(b"preexisting partial evidence")
            run = subprocess.run([shell(), "-c", "set -eu\n" + FAKE_CURL + body + "fetch_reference reference.part\n"],
                                 cwd=folder, env=environment, capture_output=True, timeout=30)
            trace = folder / "calls"
            calls = [chunk.splitlines() for chunk in trace.read_text(encoding="utf-8").split("BEGIN\n")[1:]] if trace.exists() else []
            for i, argv in enumerate(calls):
                self.assertEqual(argv[0], "--disable")
                self.assertIn("--remove-on-error", argv)
                self.assertEqual(argv[argv.index("--proto") + 1], "=https")
                self.assertNotIn("--user", argv)
                self.assertNotIn("--netrc", argv)
                self.assertFalse(any(token.lower().startswith("authorization:") for token in argv))
                if i == 0:
                    self.assertEqual(argv[-1], f"https://raw.githubusercontent.com/alpinelinux/aports/{COMMIT}/main/curl/APKBUILD")
                    self.assertEqual(argv[argv.index("--proto-redir") + 1], "=https")
                else:
                    self.assertEqual(argv[-1], f"https://api.github.com/repos/alpinelinux/aports/git/blobs/{blob}")
                    self.assertIn("Accept: application/vnd.github.raw+json", argv)
                    self.assertNotIn("--location", argv)
            return run.returncode, len(calls), part.read_bytes() if part.exists() else None

    def test_primary_exact_and_transient_fallback(self):
        self.assertEqual(self.run_fetch(), (0, 1, GOOD))
        for code in ("502", "503", "504"):
            with self.subTest(code=code):
                self.assertEqual(self.run_fetch(PRIMARY_CODE=code, PRIMARY_RC="22", PRIMARY_BODY="bad"), (0, 2, GOOD))

    def test_primary_wrong_bytes_or_wrong_blob_never_falls_back(self):
        self.assertEqual(self.run_fetch(PRIMARY_BODY="bad"), (1, 1, None))
        self.assertEqual(self.run_fetch(blob="d" * 40), (1, 1, None))

    def test_no_fallback_on_rate_limit_auth_not_found_tls_or_unexpected_status(self):
        for code in ("401", "403", "404", "429", "500", "503 injected"):
            with self.subTest(code=code):
                self.assertEqual(self.run_fetch(PRIMARY_CODE=code, PRIMARY_RC="22"), (1, 1, None))
        for rc in ("6", "28", "60"):
            with self.subTest(rc=rc):
                self.assertEqual(self.run_fetch(PRIMARY_CODE="000", PRIMARY_RC=rc), (1, 1, None))
        self.assertEqual(self.run_fetch(PRIMARY_CODE="206"), (1, 1, None))

    def test_fallback_requires_exact_success_and_removes_partial(self):
        initial = dict(PRIMARY_CODE="503", PRIMARY_RC="22")
        self.assertEqual(self.run_fetch(**initial, FALLBACK_BODY="bad"), (1, 2, None))
        self.assertEqual(self.run_fetch(**initial, FALLBACK_CODE="302"), (1, 2, None))
        self.assertEqual(self.run_fetch(**initial, FALLBACK_CODE="429", FALLBACK_RC="22"), (1, 2, None))
        self.assertEqual(self.run_fetch(**initial, FALLBACK_CODE="503", FALLBACK_RC="22", FALLBACK_LEFTOVER="yes"), (1, 2, None))
        self.assertEqual(self.run_fetch(**initial, PRIMARY_LEFTOVER="yes"), (1, 1, None))

    def test_preexisting_partial_is_never_overwritten_or_deleted(self):
        self.assertEqual(self.run_fetch(preexisting=True), (1, 0, b"preexisting partial evidence"))

    def test_mirrored_scripts_are_exact_and_parse_in_posix_shell(self):
        original = CANONICAL.read_bytes()
        for file in (CANONICAL, ROOT / "frontend/security/curl-maintenance/fetch-and-verify.sh",
                     ROOT / "business-backend/security/curl-maintenance/fetch-and-verify.sh"):
            self.assertEqual(file.read_bytes(), original)
            subprocess.run([shell(), "-n"], input=original, check=True, capture_output=True, timeout=30)


if __name__ == "__main__":
    unittest.main()
