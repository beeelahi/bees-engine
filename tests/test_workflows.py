"""Every tool a workflow downloads with curl or wget must be checked against a pinned SHA-256
before it runs, and never piped straight into a shell or tar."""
import os
import re
import unittest

WF = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", ".github", "workflows")
DOWNLOAD = re.compile(r"\b(curl|wget)\b")
PINNED = re.compile(r"\b[0-9a-f]{64}\b.*sha256sum -c")


class WorkflowDownloadTest(unittest.TestCase):
    def test_downloads_are_checksum_verified(self):
        names = sorted(n for n in os.listdir(WF) if n.endswith((".yml", ".yaml")))
        self.assertTrue(names)
        for name in names:
            with open(os.path.join(WF, name), encoding="utf-8") as f:
                lines = [ln for ln in f.read().splitlines() if not ln.strip().startswith("#")]
            downloads = [ln for ln in lines if DOWNLOAD.search(ln)]
            for ln in downloads:
                self.assertNotIn("|", ln, f"{name}: download piped without a checksum: {ln.strip()}")
            if downloads:
                self.assertTrue(any(PINNED.search(ln) for ln in lines),
                                f"{name}: downloads a file but never checks a pinned SHA-256")

    def test_pattern_catches_the_old_form(self):
        old = "curl -sSfL https://example.invalid/x.tar.gz | tar -xz x"
        self.assertTrue(DOWNLOAD.search(old))
        self.assertIn("|", old)


if __name__ == "__main__":
    unittest.main()
