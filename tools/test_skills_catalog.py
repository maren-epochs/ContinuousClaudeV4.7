"""tools/skills_catalog.py: only what the built-in skill listing does not describe."""

from __future__ import annotations

import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path

from tools._testing import load_module

sc = load_module("skills_catalog", Path(__file__).with_name("skills_catalog.py"))


def _skill(root: Path, rel: str, front: str) -> None:
    p = root / rel / "SKILL.md"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(f"---\n{front}\n---\n\nbody\n", encoding="utf-8")


class CatalogTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(self.tmp.name) / ".claude"
        _skill(
            self.home,
            "skills/fleet",
            'name: fleet\ndescription: Fleet control - "fleet"',
        )
        _skill(
            self.home,
            "skills/review",
            'name: review\ndescription: Code review - "review"',
        )
        _skill(
            self.home,
            "skills/premortem",
            "name: premortem\ndescription: >\n  Failure analysis before work.\n"
            "  Second sentence.\ndisable-model-invocation: true",
        )
        _skill(
            self.home,
            "skills/synced/abc/poker",
            "name: poker\ndescription: 'Mental game. Use on ''tilt'''",
        )
        _skill(
            self.home,
            "plugins/synced/abc/zoominfo~g2/skills/a",
            "name: a\ndescription: x",
        )
        _skill(
            self.home,
            "plugins/synced/abc/zoominfo~g2/skills/b",
            "name: b\ndescription: x",
        )
        _skill(
            self.home,
            "plugins/synced/abc/poker~g2/skills/poker",
            "name: poker\ndescription: x",
        )
        _skill(
            self.home,
            "plugins/cache/official/stripe/1.2.0/skills/docs",
            "name: docs\ndescription: x",
        )

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def _settings(self, data: dict[str, object]) -> None:
        (self.home / "settings.json").write_text(json.dumps(data), encoding="utf-8")

    def test_listed_skills_left_out(self) -> None:
        text = sc.build(self.home)
        self.assertNotIn("/fleet", text)
        self.assertNotIn("/poker", text)
        self.assertNotIn("zoominfo", text)  # plugins load while sync is on
        self.assertIn(
            "- /premortem: Failure analysis before work (Read the file)\n", text
        )

    def test_overrides_and_plugins_off(self) -> None:
        self._settings(
            {
                "skillOverrides": {"review": "name-only", "fleet": "off"},
                "syncClaudeAiPlugins": False,
            }
        )
        text = sc.build(self.home)
        self.assertIn("- /review: Code review\n", text)
        self.assertIn("- /fleet: Fleet control (Read the file)\n", text)
        self.assertIn("- zoominfo (2): [a, b]\n", text)
        self.assertNotIn("- poker (1)", text)  # same skill as the claude.ai one
        self.assertNotIn("stripe", text)  # cache plugins load where enabled

    def test_plugins_remembered_after_sync_removes_them(self) -> None:
        sc.build(self.home)  # sync on: files present, list cached
        import shutil

        shutil.rmtree(self.home / "plugins" / "synced")
        self._settings({"syncClaudeAiPlugins": False})
        self.assertIn("- zoominfo (2): [a, b]\n", sc.build(self.home))

    def test_project_skills(self) -> None:
        proj = Path(self.tmp.name) / "bruce"
        _skill(proj, ".claude/skills/coach", "name: coach\ndescription: Poker coaching")
        tdir = self.home / "projects" / "C--bruce"
        tdir.mkdir(parents=True)
        rec = '{"type":"user","cwd":' + json.dumps(str(proj)) + "}\n"
        (tdir / "s.jsonl").write_text(rec, encoding="utf-8")
        self.assertIn("- /coach: Poker coaching (project bruce:", sc.build(self.home))

    def test_long_description_capped(self) -> None:
        self.assertEqual(
            sc.short(" ".join(["w"] * 30)), " ".join(["w"] * sc.MAX_WORDS) + "..."
        )

    def test_write_only_when_changed(self) -> None:
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            sc.main(["--home", str(self.home)])
            sc.main(["--home", str(self.home)])
        first, second = out.getvalue().splitlines()
        self.assertTrue(first.startswith("wrote"))
        self.assertTrue(second.startswith("unchanged"))


if __name__ == "__main__":
    unittest.main()
