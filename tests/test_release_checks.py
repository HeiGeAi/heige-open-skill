"""Use only invented examples. No contact details or real credentials in fixtures."""
import os
import importlib.util
from pathlib import Path, PureWindowsPath
import subprocess
import sys
import tempfile
import unittest


SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "preflight.py"


class ReleaseChecks(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.root = self.home / "demo"
        self.root.mkdir()
        self.put("LICENSE", "MIT License\n\nCopyright 2026 HeiGeAi\n")
        self.put("README.md", "# Demo\n")

    def put(self, name, text):
        target = self.root / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text + "\n", encoding="utf-8")

    def scan(self, *args):
        env = dict(os.environ, HOME=str(self.home))
        env.pop("HEIGE_PREFLIGHT_DENYLIST", None)
        result = subprocess.run(
            [sys.executable, str(SCRIPT), str(self.root), *args],
            capture_output=True, text=True, env=env, timeout=15,
        )
        self.assertNotIn("Traceback", result.stderr)
        return result.returncode, result.stdout + result.stderr

    def test_license_ref_precedes_shared_mit_grant(self):
        self.put("LICENSE", (SCRIPT.parents[1] / "LICENSE").read_text(encoding="utf-8"))
        rc, text = self.scan()
        self.assertEqual(rc, 0)
        self.assertIn("LicenseRef-MITNC-1.0", text)
        self.assertNotIn("协议: MIT\n", text)

    def test_unknown_terms_are_not_classified_from_an_embedded_grant(self):
        self.put("LICENSE", "SPDX-License-Identifier: LicenseRef-Example\n"
                 "Permission is hereby granted, free of charge")
        _, text = self.scan()
        self.assertNotIn("协议: MIT\n", text)
        self.assertIn("人工确认", text)

    def test_real_mit_title(self):
        self.assertIn("协议: MIT\n", self.scan()[1])

    def test_source_config_docs_and_extensionless_files_fail_without_echo(self):
        for name, sample in (
            ("src/main.py", "sk-" + "x" * 24),
            ("dist/tool.js", "ghp_" + "x" * 30),
            (".github/actions/test.yml", "test.user" + "@mail.demo.localhost"),
            ("README.md", "another" + "@mail.demo.localhost"),
            ("bin/test", "/Users/" + self.home.name + "/notes"),
            ("src/secret.txt", "-----BEGIN " + "PRIVATE KEY-----"),
        ):
            with self.subTest(name=name):
                self.put(name, "# demo\n" + sample)
                rc, text = self.scan()
                self.assertEqual(rc, 1, text)
                self.assertIn(name + ":2", text)
                self.assertNotIn(sample, text)
                self.put(name, "cleared")

    def test_reserved_domains_git_remotes_and_assets(self):
        self.put("file.txt", "noreply@github.com user@example.org hi@host.invalid "
                 "a@b.test user@users.noreply.github.com git@github.com:org/repo "
                 "icon@2x.png")
        self.assertEqual(self.scan()[0], 0)

    def test_external_terms_match_case_insensitively_and_stay_private(self):
        terms = self.home / "local-only.txt"
        terms.write_text("# team rules\n\nSampleInternalLabel\n", encoding="utf-8")
        self.put("a.ts", "sampleinternallabel")
        rc, text = self.scan("--denylist", str(terms))
        self.assertEqual(rc, 1, text)
        self.assertIn("a.ts:1", text)
        self.assertNotIn("sampleinternallabel", text.lower())

    def test_missing_or_in_repo_rules_fail_closed(self):
        self.put("nested.txt", "placeholder")
        for path in ("missing", "nested.txt"):
            self.assertEqual(self.scan("--denylist", str(self.root / path))[0], 1)

    def test_symlinks_do_not_read_unrelated_documents(self):
        other = self.home / "other.md"
        other.write_text("not-public.demo.co", encoding="utf-8")
        (self.root / "alias.md").symlink_to(other)
        rc, text = self.scan()
        self.assertNotIn("not-public.demo.co", text)
        self.assertIn("alias.md", text)
        self.assertEqual(rc, 1)

    def test_reviewed_public_contact_is_scoped_to_an_exact_file_and_address(self):
        address = "press" + "@mail.demo.localhost"
        self.put("guide.md", address)
        args = ("--public-contact", "guide.md=" + address)
        self.assertEqual(self.scan(*args)[0], 0)
        self.put("guide.md", address + "\nother" + "@mail.demo.localhost")
        self.assertEqual(self.scan(*args)[0], 1)
        self.put("export.md", address)
        self.put("guide.md", address)
        self.assertEqual(self.scan(*args)[0], 1)

    def test_tracked_output_and_untracked_source_are_checked(self):
        def git(*args):
            subprocess.run(["git", *args], cwd=self.root, check=True, capture_output=True)
        git("init")
        self.put("dist/notes", "ghp_" + "x" * 30)
        git("add", "dist/notes")
        self.put(".gitignore", "dist/\nprivate/")
        self.put("private/local", "sk-" + "Z" * 21)
        self.put("tool.py", "sk-" + "a" * 20)
        rc, output = self.scan()
        self.assertEqual(rc, 1)
        self.assertIn("dist/notes:1", output)
        self.assertIn("tool.py:1", output)
        self.assertNotIn("private/local", output)

    def test_only_public_document_links_are_eligible(self):
        spec = importlib.util.spec_from_file_location("gate", SCRIPT)
        gate = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(gate)
        for url in ("http://localhost:8123/", "http://127.0.0.1/", "https://example.com",
                    "https://api.example.com/v1", "http://[::1]", "https://host.internal/",
                    "https://user:sample@host.test/"):
            self.assertFalse(gate.is_doc_link(url))
        self.assertTrue(gate.is_doc_link("https://github.com/HeiGeAi/heige-open-skill"))

    def test_release_paths_use_shared_format_on_windows(self):
        spec = importlib.util.spec_from_file_location("gate", SCRIPT)
        gate = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(gate)
        root = PureWindowsPath("C:/public")
        self.assertEqual(gate.rel(root / "docs" / "faq.md", root), "docs/faq.md")

    def test_unicode_bom_scripts_are_checked_before_binary_filter(self):
        import codecs

        rules = self.home / "demo-terms.txt"
        rules.write_text("SyntheticPrivateLabel\n", encoding="utf-8")
        script = self.root / "demo.ps1"
        for codec, bom in (("utf-16-le", codecs.BOM_UTF16_LE), ("utf-16-be", codecs.BOM_UTF16_BE),
                           ("utf-32-le", codecs.BOM_UTF32_LE), ("utf-32-be", codecs.BOM_UTF32_BE)):
            with self.subTest(codec=codec):
                script.write_bytes(bom + "# demo\r\n# SyntheticPrivateLabel\r\n".encode(codec))
                code, text = self.scan("--denylist", str(rules))
                self.assertEqual(code, 1, text)
                self.assertIn("demo.ps1:2", text)
                self.assertNotIn("SyntheticPrivateLabel", text)
                script.write_bytes(bom + "# 示例\r\n".encode(codec))
                self.assertEqual(self.scan("--denylist", str(rules))[0], 0)
        script.write_bytes(codecs.BOM_UTF16_LE + b"x")
        self.assertEqual(self.scan()[0], 1)
        script.write_bytes(b"\x00\x01\x02SyntheticPrivateLabel")
        self.assertEqual(self.scan("--denylist", str(rules))[0], 0)

    def test_wide_text_documents_use_same_decoding_as_source_scan(self):
        self.put("README.md", "# intro")
        (self.root / "README.md").write_text("# Example\nhttps://fixture.dev/wiki\n", encoding="utf-16")
        (self.root / "LICENSE").write_text("MIT License\n\nCopyright 2026 HeiGeAi\n", encoding="utf-32")
        code, text = self.scan()
        self.assertEqual(code, 0, text)
        self.assertIn("协议: MIT\n", text)
        self.assertIn("fixture.dev", text)
