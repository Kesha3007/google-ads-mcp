"""Offline smoke tests for the operator installer."""
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import install


class InstallerTests(unittest.TestCase):
    def test_local_pinned_install_and_conflict(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / "source"
            source.mkdir()
            install.git("init", cwd=source)
            install.git("config", "user.name", "Local Test", cwd=source)
            install.git("config", "user.email", "local-test@example.invalid", cwd=source)
            (source / "skills" / "ads").mkdir(parents=True)
            (source / "skills" / "ads" / "SKILL.md").write_text("fixture", encoding="utf-8")
            install.git("add", ".", cwd=source)
            install.git("commit", "-m", "fixture", cwd=source)
            revision = install.git("rev-parse", "HEAD", cwd=source)
            workspace = root / "workspace"
            with patch.object(install, "REPOSITORY", str(source)), patch.object(install, "REVISION", revision):
                install.install(workspace)
                self.assertTrue((workspace / ".agents/skills/google-ads-operator/SKILL.md").is_file())
                vendor = workspace / ".agents/vendor/marketingskills"
                self.assertEqual(install.git("rev-parse", "HEAD", cwd=vendor), revision)
                install.install(workspace)
                (vendor / "unexpected.txt").touch()
                with self.assertRaises(ValueError):
                    install.install(workspace)
                (vendor / "unexpected.txt").unlink()
                skill = workspace / ".agents/skills/google-ads-operator/SKILL.md"
                skill.write_text("user edit", encoding="utf-8")
                with self.assertRaises(ValueError):
                    install.install(workspace)
                self.assertEqual(skill.read_text(encoding="utf-8"), "user edit")


if __name__ == "__main__":
    unittest.main()
