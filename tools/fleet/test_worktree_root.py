"""model.main_checkout: Claude Code worktrees map to their main checkout."""

from __future__ import annotations

import unittest

from tools.fleet import launch, model


class MainCheckoutTest(unittest.TestCase):
    def test_windows_worktree(self) -> None:
        self.assertEqual(
            model.main_checkout(r"C:\a\repo\.claude\worktrees\x"), r"C:\a\repo"
        )

    def test_posix_worktree_subdir(self) -> None:
        self.assertEqual(
            model.main_checkout("/a/repo/.claude/worktrees/x/sub"), "/a/repo"
        )

    def test_plain_path_unchanged(self) -> None:
        self.assertEqual(model.main_checkout("C:/a/repo"), "C:/a/repo")
        self.assertEqual(
            model.main_checkout("/a/.claude/skills/x"), "/a/.claude/skills/x"
        )


class TabPromptTest(unittest.TestCase):
    def test_prompt_names_the_project_first(self) -> None:
        t = launch.Target(title="epoch harness", cwd="C:/x")
        self.assertEqual(
            launch.tab_prompt(t),
            "claude -n 'epoch harness' ('epoch harness' + [char]10 + '/resume-handoff')",
        )
        prompt = launch.tab_prompt(t, worktree=True)
        self.assertRegex(
            prompt,
            r"^claude -w epoch-harness-\d{4}-\d{6} -n 'epoch harness' "
            r"\('epoch harness' \+ \[char\]10 \+ '/resume-handoff'\)$",
        )

    def test_prompt_quotes_powershell_specials(self) -> None:
        t = launch.Target(title="it's $x", cwd="C:/x")
        self.assertEqual(
            launch.tab_prompt(t),
            "claude -n 'it''s $x' ('it''s $x' + [char]10 + '/resume-handoff')",
        )


if __name__ == "__main__":
    unittest.main()
