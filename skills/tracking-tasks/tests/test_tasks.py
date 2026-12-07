"""Tests for skills/tracking-tasks/scripts/tasks.py.

Covers the internal machinery: YAML subset parser/emitter, config
discovery, author resolution, slug generation, next-number computation,
ID resolution, template fidelity, the CLI skeleton (-h), and the
commands: init/new/list/show/next-id, set-state/set, and
validate/check/links/grep.
"""

# The tasks module is loaded via sys.path below (no installed package).
# pyright: reportMissingImports=false

import datetime
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import tasks  # noqa: E402

TEMPLATES_DIR = Path(__file__).resolve().parents[1] / "templates"


class ProjectFixture(unittest.TestCase):
    """Temp project dir + in-process CLI runner."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.project = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def run_cli(self, *argv):
        """Run tasks.main in-process; returns (code, stdout, stderr)."""
        out, err = io.StringIO(), io.StringIO()
        code = 0
        with redirect_stdout(out), redirect_stderr(err):
            try:
                code = tasks.main([str(a) for a in argv], cwd=self.project)
            except SystemExit as exc:
                code = exc.code if isinstance(exc.code, int) else 1
        return code, out.getvalue(), err.getvalue()


class TestParseYamlSubset(unittest.TestCase):
    def test_plain_scalars(self):
        data = tasks.parse_yaml_subset("a: one\nb: two\n")
        self.assertEqual(data, {"a": "one", "b": "two"})

    def test_empty_value(self):
        self.assertEqual(tasks.parse_yaml_subset("a:\n"), {"a": ""})

    def test_double_quoted_with_escapes(self):
        data = tasks.parse_yaml_subset(r'a: "x: y # z \"q\" n\n"')
        self.assertEqual(data["a"], 'x: y # z "q" n\n')

    def test_single_quoted_no_escapes(self):
        data = tasks.parse_yaml_subset("a: 'it''s \\n literal'")
        self.assertEqual(data["a"], "it's \\n literal")

    def test_colon_and_hash_inside_quotes(self):
        data = tasks.parse_yaml_subset('a: "x: y" # comment')
        self.assertEqual(data["a"], "x: y")

    def test_comment_stripped_outside_quotes(self):
        data = tasks.parse_yaml_subset("a: value  # trailing\n# full line\n")
        self.assertEqual(data, {"a": "value"})

    def test_hash_without_space_is_still_a_comment(self):
        # Subset rule: '#' outside quotes always starts a comment.
        data = tasks.parse_yaml_subset("a: value#cut")
        self.assertEqual(data, {"a": "value"})

    def test_plain_value_may_contain_colon_when_spaced(self):
        data = tasks.parse_yaml_subset("a: 10:30")
        self.assertEqual(data["a"], "10:30")

    def test_inline_list(self):
        data = tasks.parse_yaml_subset("tags: [cli, auth, 'x, y']")
        self.assertEqual(data["tags"], ["cli", "auth", "x, y"])

    def test_empty_inline_list(self):
        self.assertEqual(tasks.parse_yaml_subset("tags: []"), {"tags": []})

    def test_frontmatter_marker_skipped(self):
        data = tasks.parse_yaml_subset("---\na: one\n---\n")
        self.assertEqual(data, {"a": "one"})

    def test_rejects_indented_nesting(self):
        with self.assertRaises(tasks.YamlError):
            tasks.parse_yaml_subset("a:\n  b: c\n")

    def test_rejects_dash_lines(self):
        with self.assertRaises(tasks.YamlError):
            tasks.parse_yaml_subset("a: one\n- b\n")

    def test_rejects_duplicate_keys(self):
        with self.assertRaises(tasks.YamlError):
            tasks.parse_yaml_subset("a: one\na: two\n")

    def test_rejects_unterminated_quote(self):
        with self.assertRaises(tasks.YamlError):
            tasks.parse_yaml_subset('a: "unterminated')

    def test_rejects_bad_escape(self):
        with self.assertRaises(tasks.YamlError):
            tasks.parse_yaml_subset(r'a: "bad \q escape"')


class TestEmitYaml(unittest.TestCase):
    def test_canonical_order_required_then_optional(self):
        fields = {
            "tags": ["cli"],
            "state": "draft",
            "title": "T",
            "type": "task",
            "created": "2024-01-01",
            "updated": "2024-01-01",
            "author": "A",
        }
        emitted = tasks.emit_yaml(fields)
        keys = [line.split(":", 1)[0] for line in emitted.splitlines()]
        self.assertEqual(
            keys,
            [
                "title",
                "type",
                "state",
                "author",
                "created",
                "updated",
                "tags",
            ],
        )

    def test_unknown_keys_after_canonical_sorted(self):
        fields = {"title": "T", "zzz": "1", "aaa": "2"}
        emitted = tasks.emit_yaml(fields)
        keys = [line.split(":", 1)[0] for line in emitted.splitlines()]
        self.assertEqual(keys, ["title", "aaa", "zzz"])

    def test_plain_scalars_unquoted(self):
        self.assertEqual(tasks.emit_yaml({"a": "hello"}), "a: hello\n")

    def test_quoting_triggers(self):
        cases = {
            "a: b": '"a: b"',
            "a#b": '"a#b"',
            "a[b]": '"a[b]"',
            " padded ": '" padded "',
            "": '""',
            "'lead": '"\'lead"',
        }
        for value, rendered in cases.items():
            with self.subTest(value=value):
                self.assertEqual(
                    tasks.emit_yaml({"k": value}), f"k: {rendered}\n"
                )

    def test_double_quote_escaping_round_trip(self):
        value = 'say "hi" \\ end'
        emitted = tasks.emit_yaml({"k": value})
        self.assertEqual(tasks.parse_yaml_subset(emitted)["k"], value)

    def test_tags_emitted_inline(self):
        emitted = tasks.emit_yaml({"tags": ["a", "b c"]})
        self.assertEqual(emitted, "tags: [a, b c]\n")

    def test_tags_items_quoted_when_required(self):
        emitted = tasks.emit_yaml({"tags": ["a:b", "c#d"]})
        self.assertEqual(emitted, 'tags: ["a:b", "c#d"]\n')

    def test_empty_list(self):
        self.assertEqual(tasks.emit_yaml({"tags": []}), "tags: []\n")

    def test_round_trip_tricky_fields(self):
        fields = {
            "title": 'Fix: login "redirect" #2',
            "type": "bug",
            "state": "open",
            "author": "A B",
            "created": "2024-01-01",
            "updated": "2024-02-03",
            "reason": "contains: colon and # hash",
            "tags": ["x", "y: z"],
        }
        self.assertEqual(
            tasks.parse_yaml_subset(tasks.emit_yaml(fields)), fields
        )


class TestTemplates(unittest.TestCase):
    def _read(self, name):
        return (TEMPLATES_DIR / name).read_text(encoding="utf-8")

    def test_all_templates_exist(self):
        for name in ("task.md", "bug.md", "subtask.md"):
            self.assertTrue((TEMPLATES_DIR / name).is_file(), name)

    def test_embedded_templates_match_files(self):
        # _BUNDLED_TEMPLATES is what `init` installs; the templates/
        # files are the readable reference. They must stay identical.
        for name in ("task.md", "bug.md", "subtask.md"):
            with self.subTest(name=name):
                self.assertEqual(
                    tasks._BUNDLED_TEMPLATES[name],
                    self._read(name),
                )

    def test_task_template(self):
        text = self._read("task.md")
        self.assertTrue(text.startswith("---\n"))
        self.assertIn('title: "{{title}}"', text)
        self.assertIn("type: task", text)
        self.assertIn('author: "{{author}}"', text)
        self.assertIn("created: {{date}}", text)
        self.assertIn("updated: {{date}}", text)
        self.assertIn("\n# {{title}}\n", text)
        for section in (
            "## Why",
            "## How",
            "## Definition of Done",
            "## Links",
        ):
            self.assertIn(section, text)
        self.assertNotIn("{{parent}}", text)

    def test_bug_template(self):
        text = self._read("bug.md")
        self.assertTrue(text.startswith("---\n"))
        self.assertIn("type: bug", text)
        for section in (
            "# {{title}}",
            "## Summary",
            "## Steps to Reproduce",
            "## Expected Behavior",
            "## Actual Behavior",
            "## Environment",
            "## Links",
        ):
            self.assertIn(section, text)

    def test_subtask_template(self):
        text = self._read("subtask.md")
        self.assertTrue(text.startswith("---\n"))
        self.assertIn("type: subtask", text)
        self.assertIn('parent: "{{parent}}"', text)
        self.assertIn("## Description", text)
        self.assertIn("## Definition of Done", text)

    def test_frontmatter_is_parseable_after_substitution(self):
        for name in ("task.md", "bug.md", "subtask.md"):
            text = self._read(name)
            front = text.split("---\n", 2)[1]
            filled = (
                front.replace("{{title}}", "T")
                .replace("{{author}}", "A")
                .replace("{{date}}", "2024-01-01")
                .replace("{{parent}}", "001_x.md")
            )
            with self.subTest(name=name):
                self.assertIsInstance(tasks.parse_yaml_subset(filled), dict)


class TestDiscoverConfig(ProjectFixture):
    def test_defaults_when_no_config(self):
        cfg = tasks.discover_config(None, None, self.project)
        self.assertIsNone(cfg.path)
        self.assertEqual(cfg.artifacts_dir, self.project / "tasks")
        self.assertIsNone(cfg.author)

    def test_upward_walk_finds_config(self):
        tasks_dir = self.project / "tasks"
        tasks_dir.mkdir()
        (tasks_dir / "tasks.yaml").write_text("artifacts_dir: issues\n")
        nested = self.project / "sub" / "dir"
        nested.mkdir(parents=True)
        cfg = tasks.discover_config(None, None, nested)
        self.assertEqual(cfg.path, tasks_dir / "tasks.yaml")
        # Resolved relative to the project root (the config's grandparent),
        # not the config file's dir.
        self.assertEqual(cfg.artifacts_dir, self.project / "issues")

    def test_flag_beats_walk(self):
        tasks_dir = self.project / "tasks"
        tasks_dir.mkdir()
        (tasks_dir / "tasks.yaml").write_text("artifacts_dir: walked\n")
        other = self.project / "other"
        other.mkdir()
        flagged = other / "tasks.yaml"
        flagged.write_text("artifacts_dir: flagged\n")
        cfg = tasks.discover_config(str(flagged), None, self.project)
        self.assertEqual(cfg.path, flagged)
        self.assertEqual(cfg.artifacts_dir, other / "flagged")

    def test_missing_flagged_config_is_error(self):
        with self.assertRaises(tasks.TasksError):
            tasks.discover_config(
                str(self.project / "nope.yaml"), None, self.project
            )

    def test_dir_flag_overrides(self):
        tasks_dir = self.project / "tasks"
        tasks_dir.mkdir()
        (tasks_dir / "tasks.yaml").write_text("artifacts_dir: issues\n")
        cfg = tasks.discover_config(None, "elsewhere", self.project)
        self.assertEqual(cfg.artifacts_dir, self.project / "elsewhere")
        absolute = self.project / "abs-dir"
        cfg = tasks.discover_config(None, str(absolute), self.project)
        self.assertEqual(cfg.artifacts_dir, absolute)

    def test_config_author(self):
        tasks_dir = self.project / "tasks"
        tasks_dir.mkdir()
        (tasks_dir / "tasks.yaml").write_text(
            "artifacts_dir: tasks\nauthor: Ada Lovelace\n"
        )
        cfg = tasks.discover_config(None, None, self.project)
        self.assertEqual(cfg.author, "Ada Lovelace")


class TestResolveAuthor(ProjectFixture):
    def test_flag_beats_config(self):
        author = tasks.resolve_author(
            "Flag Author", "Config Author", self.project
        )
        self.assertEqual(author, "Flag Author")

    def test_config_used_when_no_flag(self):
        author = tasks.resolve_author(None, "Config Author", self.project)
        self.assertEqual(author, "Config Author")

    def test_git_fallback(self):
        with mock.patch.object(
            tasks, "_git_config_user_name", return_value="Git Author"
        ):
            author = tasks.resolve_author(None, None, self.project)
        self.assertEqual(author, "Git Author")

    def test_user_env_fallback(self):
        with mock.patch.object(
            tasks, "_git_config_user_name", return_value=None
        ):
            with mock.patch.dict(os.environ, {"USER": "env-user"}):
                author = tasks.resolve_author(None, None, self.project)
        self.assertEqual(author, "env-user")

    def test_all_fail_mentions_author_flag(self):
        with mock.patch.object(
            tasks, "_git_config_user_name", return_value=None
        ):
            with mock.patch.dict(os.environ, {}, clear=True):
                with self.assertRaises(tasks.TasksError) as ctx:
                    tasks.resolve_author(None, None, self.project)
        self.assertIn("--author", str(ctx.exception))


class TestSlugify(unittest.TestCase):
    def test_spec_example(self):
        self.assertEqual(
            tasks.slugify("Fix: Login Redirect!"), "fix-login-redirect"
        )

    def test_runs_collapse_and_edges_stripped(self):
        self.assertEqual(
            tasks.slugify("  --Weird__ title-- "), "weird__-title"
        )

    def test_underscores_and_hyphens_preserved(self):
        self.assertEqual(tasks.slugify("a_b-c d"), "a_b-c-d")

    def test_only_invalid_chars(self):
        self.assertEqual(tasks.slugify("!!!"), "")

    def test_slug_capped_at_30_characters(self):
        slug = tasks.slugify("a" * 50)
        self.assertEqual(slug, "a" * 30)

    def test_exactly_30_chars_unchanged(self):
        title = "a" * 28 + " b"
        self.assertEqual(tasks.slugify(title), "a" * 28 + "-b")

    def test_cap_trims_dangling_separator(self):
        # 29 chars then a space: truncation lands on the collapsed '-',
        # which must be stripped so the slug never ends with '-'.
        slug = tasks.slugify("a" * 29 + " b" + "c" * 20)
        self.assertEqual(slug, "a" * 29)
        self.assertFalse(slug.endswith("-"))


class TestNextNumber(ProjectFixture):
    def test_missing_dir_is_empty(self):
        self.assertEqual(tasks.next_number(self.project / "tasks"), 1)

    def test_empty_dir(self):
        d = self.project / "tasks"
        d.mkdir()
        self.assertEqual(tasks.next_number(d), 1)

    def test_gap_never_backfilled(self):
        d = self.project / "tasks"
        d.mkdir()
        (d / "001_a.md").write_text("")
        (d / "003_c.md").write_text("")
        self.assertEqual(tasks.next_number(d), 4)

    def test_stray_files_ignored(self):
        d = self.project / "tasks"
        d.mkdir()
        (d / "notes.txt").write_text("")
        (d / "99_two-digits.md").write_text("")
        (d / "abc.md").write_text("")
        self.assertEqual(tasks.next_number(d), 1)

    def test_max_999_is_hard_error(self):
        d = self.project / "tasks"
        d.mkdir()
        (d / "999_last.md").write_text("")
        with self.assertRaises(tasks.TasksError):
            tasks.next_number(d)


class TestResolveId(ProjectFixture):
    def setUp(self):
        super().setUp()
        self.tasks_dir = self.project / "tasks"
        self.tasks_dir.mkdir()
        (self.tasks_dir / "001_alpha.md").write_text("a")
        (self.tasks_dir / "002_gamma.md").write_text("g")
        (self.tasks_dir / "003_beta.md").write_text("b")

    def test_exact_filename(self):
        path = tasks.resolve_id(self.tasks_dir, "002_gamma.md")
        self.assertEqual(path.name, "002_gamma.md")

    def test_three_digit_number(self):
        path = tasks.resolve_id(self.tasks_dir, "003")
        self.assertEqual(path.name, "003_beta.md")

    def test_unique_prefix(self):
        path = tasks.resolve_id(self.tasks_dir, "001_al")
        self.assertEqual(path.name, "001_alpha.md")

    def test_ambiguous_prefix_lists_matches(self):
        with self.assertRaises(tasks.TasksError) as ctx:
            tasks.resolve_id(self.tasks_dir, "00")
        message = str(ctx.exception)
        self.assertIn("ambiguous", message)
        for name in ("001_alpha.md", "002_gamma.md", "003_beta.md"):
            self.assertIn(name, message)

    def test_unknown_number(self):
        with self.assertRaises(tasks.TasksError):
            tasks.resolve_id(self.tasks_dir, "099")

    def test_letter_suffix_resolves_by_number(self):
        # 001a/001z are the same task: the suffix is tolerated, the
        # 3-digit number does the resolving.
        for arg in ("001a", "001z"):
            with self.subTest(arg=arg):
                path = tasks.resolve_id(self.tasks_dir, arg)
                self.assertEqual(path.name, "001_alpha.md")

    def test_letter_suffix_without_number_names_three_digits(self):
        with self.assertRaises(tasks.TasksError) as ctx:
            tasks.resolve_id(self.tasks_dir, "082a")
        self.assertIn("no task file with number 082", str(ctx.exception))

    def test_letter_suffix_ambiguous_lists_matches(self):
        (self.tasks_dir / "001_also.md").write_text("a2", encoding="utf-8")
        with self.assertRaises(tasks.TasksError) as ctx:
            tasks.resolve_id(self.tasks_dir, "001a")
        message = str(ctx.exception)
        self.assertIn("ambiguous task number 001", message)
        for name in ("001_alpha.md", "001_also.md"):
            self.assertIn(name, message)

    def test_uppercase_suffix_does_not_resolve(self):
        # Only lowercase suffixes are tolerated; 001A falls through to
        # the filename-prefix branch, where nothing matches.
        with self.assertRaises(tasks.TasksError) as ctx:
            tasks.resolve_id(self.tasks_dir, "001A")
        self.assertIn("no task file matching", str(ctx.exception))

    def test_unknown_prefix(self):
        with self.assertRaises(tasks.TasksError):
            tasks.resolve_id(self.tasks_dir, "zzz")

    def test_missing_dir_suggests_init(self):
        with self.assertRaises(tasks.TasksError) as ctx:
            tasks.resolve_id(self.project / "absent", "001")
        self.assertIn("init", str(ctx.exception))

    def test_installed_entries_are_not_task_ids(self):
        # tasks.py, tasks.yaml, and the templates/ dir live in the
        # artifacts dir but must never resolve as task references.
        for name in ("tasks.py", "tasks.yaml"):
            (self.tasks_dir / name).write_text("x", encoding="utf-8")
        (self.tasks_dir / "templates").mkdir()
        for arg in ("tasks.py", "tasks.yaml", "tasks"):
            with self.subTest(arg=arg):
                with self.assertRaises(tasks.TasksError):
                    tasks.resolve_id(self.tasks_dir, arg)
        # Real task references still resolve alongside the entries.
        self.assertEqual(
            tasks.resolve_id(self.tasks_dir, "001").name, "001_alpha.md"
        )


class TestLetterSuffixIds(ProjectFixture):
    """Letter-suffix ids (``082a``) resolve by the 3-digit number across
    subcommands, not just inside resolve_id."""

    def setUp(self):
        super().setUp()
        self.tasks_dir = self.project / "tasks"
        self.tasks_dir.mkdir()
        self.task = self.tasks_dir / "082_alpha.md"
        self.task.write_text(
            tasks.render_task(_valid_fields(), "## Notes\n"),
            encoding="utf-8",
        )

    def test_show_accepts_suffix(self):
        code, out, err = self.run_cli("show", "082a")
        self.assertEqual(code, 0, err)
        self.assertIn("title: T", out)

    def test_set_state_accepts_suffix(self):
        code, out, err = self.run_cli("set-state", "082a", "in-progress")
        self.assertEqual(code, 0, err)
        self.assertTrue(out.strip().endswith("082_alpha.md"))
        fields, _ = tasks.read_task(self.task)
        self.assertEqual(fields["state"], "in-progress")

    def test_check_accepts_suffix(self):
        for arg in ("082a", "082"):
            with self.subTest(arg=arg):
                code, out, err = self.run_cli("check", arg)
                self.assertEqual(code, 0, err)
                self.assertEqual(out, "")

    def test_suffix_without_number_via_cli(self):
        code, _, err = self.run_cli("show", "083a")
        self.assertEqual(code, 1)
        self.assertIn("no task file with number 083", err)


class TestCliSkeleton(ProjectFixture):
    def test_top_level_help(self):
        code, out, err = self.run_cli("-h")
        self.assertEqual(code, 0)
        self.assertIn("usage:", out)
        self.assertEqual(err, "")

    def test_subcommand_help(self):
        for cmd in (
            "init",
            "new",
            "list",
            "show",
            "set-state",
            "set",
            "validate",
            "links",
            "grep",
            "next-id",
        ):
            with self.subTest(cmd=cmd):
                code, out, _ = self.run_cli(cmd, "-h")
                self.assertEqual(code, 0)
                self.assertIn("usage:", out)

    def test_no_subcommand_is_usage_error(self):
        code, out, err = self.run_cli()
        self.assertEqual(code, 1)
        self.assertEqual(out, "")
        self.assertIn("usage:", err)

    def test_error_goes_to_stderr(self):
        _, out, err = self.run_cli("show", "001_x.md")
        self.assertEqual(out, "")
        self.assertTrue(err.startswith("tasks.py: error:"))


class TestGlobalFlagPlacement(ProjectFixture):
    """Global --dir/--config work on either side of the subcommand.

    Regression: subparser defaults used to clobber a flag value given
    before the subcommand, so ``tasks.py --dir X list`` silently listed
    the default corpus while ``tasks.py list --dir X`` listed X.
    """

    def setUp(self):
        super().setUp()
        # Default corpus at <project>/tasks with one task.
        self.run_cli("init", "--author", "Ada")
        self.run_cli("new", "task", "Default Task")
        # A second, separate corpus at <project>/alt with its own task.
        # The flag goes after the subcommand so setup also works on the
        # pre-fix parser.
        (self.project / "alt").mkdir()
        code, _, err = self.run_cli(
            "new", "task", "Alt Task", "--dir", "alt", "--author", "Ada"
        )
        self.assertEqual((code, err), (0, ""))
        # A config file (outside the discovery walk) that also targets
        # the alt corpus.
        self.alt_config = self.project / "alt" / "tasks.yaml"
        self.alt_config.write_text("artifacts_dir: .\n", encoding="utf-8")

    def _list(self, *argv):
        code, out, err = self.run_cli(*argv)
        self.assertEqual((code, err), (0, ""))
        return out

    def test_dir_flag_before_and_after_subcommand_agree(self):
        before = self._list("--dir", "alt", "list")
        after = self._list("list", "--dir", "alt")
        self.assertEqual(before, after)
        self.assertIn("Alt Task", before)
        self.assertNotIn("Default Task", before)

    def test_config_flag_before_and_after_subcommand_agree(self):
        before = self._list("--config", self.alt_config, "list")
        after = self._list("list", "--config", self.alt_config)
        self.assertEqual(before, after)
        self.assertIn("Alt Task", before)
        self.assertNotIn("Default Task", before)

    def test_flag_after_subcommand_wins(self):
        out = self._list("--dir", "alt", "list", "--dir", "tasks")
        self.assertIn("Default Task", out)
        self.assertNotIn("Alt Task", out)

    def test_no_flags_uses_default_discovery(self):
        out = self._list("list")
        self.assertIn("Default Task", out)
        self.assertNotIn("Alt Task", out)


class TestInit(ProjectFixture):
    def test_creates_config_and_artifacts_dir(self):
        code, out, err = self.run_cli("init")
        self.assertEqual(code, 0)
        self.assertEqual(err, "")
        config = self.project / "tasks" / "tasks.yaml"
        self.assertTrue(config.is_file())
        self.assertTrue((self.project / "tasks").is_dir())
        data = tasks.parse_yaml_subset(config.read_text(encoding="utf-8"))
        self.assertEqual(data, {"artifacts_dir": "tasks"})

    def test_installs_script_and_templates(self):
        code, out, err = self.run_cli("init")
        self.assertEqual((code, err), (0, ""))
        script = self.project / "tasks" / "tasks.py"
        self.assertTrue(script.is_file())
        # Byte-identical copy of the running script, made executable.
        self.assertEqual(
            script.read_bytes(),
            Path(tasks.__file__).read_bytes(),
        )
        self.assertTrue(os.access(script, os.X_OK))
        for name in ("task.md", "bug.md", "subtask.md"):
            installed = self.project / "tasks" / "templates" / name
            self.assertEqual(
                installed.read_bytes(), (TEMPLATES_DIR / name).read_bytes()
            )
        self.assertIn("tasks/tasks.py -h", out)

    def test_second_run_is_noop_success(self):
        self.assertEqual(self.run_cli("init")[0], 0)
        first = (self.project / "tasks" / "tasks.yaml").read_text(
            encoding="utf-8"
        )
        code, out, err = self.run_cli("init")
        self.assertEqual(code, 0)
        self.assertEqual(err, "")
        self.assertEqual(
            (self.project / "tasks" / "tasks.yaml").read_text(
                encoding="utf-8"
            ),
            first,
        )
        self.assertIn("up to date", out)

    def test_rerun_updates_tampered_install(self):
        self.assertEqual(self.run_cli("init")[0], 0)
        script = self.project / "tasks" / "tasks.py"
        tampered = b"# tampered\n" + script.read_bytes()
        script.write_bytes(tampered)
        template = self.project / "tasks" / "templates" / "task.md"
        template.write_text("tampered\n", encoding="utf-8")
        code, out, err = self.run_cli("init")
        self.assertEqual((code, err), (0, ""))
        self.assertEqual(
            script.read_bytes(), Path(tasks.__file__).read_bytes()
        )
        self.assertEqual(
            template.read_bytes(), (TEMPLATES_DIR / "task.md").read_bytes()
        )
        self.assertIn("installed", out)

    def test_installed_copy_runs_standalone(self):
        """The installed script works with no skill dir in the picture:
        init, then new (templates resolve from the installed location)."""
        self.assertEqual(self.run_cli("init", "--author", "Ada")[0], 0)
        script = self.project / "tasks" / "tasks.py"
        env = dict(os.environ, PYTHONPATH="")
        proc = subprocess.run(
            [sys.executable, str(script), "new", "task", "Standalone"],
            cwd=self.project,
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        created = self.project / "tasks" / "001_standalone.md"
        self.assertTrue(created.is_file())
        # Re-init from the installed copy: no self-copy, no error.
        proc = subprocess.run(
            [sys.executable, str(script), "init"],
            cwd=self.project,
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("already the running script", proc.stdout)

    def test_installed_copy_reinit_heals_tampered_templates(self):
        """Re-init from the installed copy restores pristine templates.

        The installed copy's own templates/ dir is the only on-disk
        source there, so healing must come from the script itself —
        e.g. after a formatter rewrites {{date}} to { { date } }.
        """
        self.assertEqual(self.run_cli("init")[0], 0)
        script = self.project / "tasks" / "tasks.py"
        template = self.project / "tasks" / "templates" / "task.md"
        mangled = template.read_text(encoding="utf-8").replace(
            "{{date}}", "{ { date } }"
        )
        template.write_text(mangled, encoding="utf-8")
        env = dict(os.environ, PYTHONPATH="")
        proc = subprocess.run(
            [sys.executable, str(script), "init"],
            cwd=self.project,
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(
            template.read_bytes(), (TEMPLATES_DIR / "task.md").read_bytes()
        )
        self.assertIn("installed", proc.stdout)

    def test_legacy_config_is_moved(self):
        legacy = self.project / ".tasks.yaml"
        legacy.write_text("artifacts_dir: tasks\nauthor: Bob\n")
        code, out, err = self.run_cli("init")
        self.assertEqual((code, err), (0, ""))
        config = self.project / "tasks" / "tasks.yaml"
        self.assertFalse(legacy.exists())
        self.assertEqual(
            config.read_text(encoding="utf-8"),
            "artifacts_dir: tasks\nauthor: Bob\n",
        )
        self.assertIn("moved", out)

    def test_legacy_config_kept_when_new_config_exists(self):
        legacy = self.project / ".tasks.yaml"
        legacy.write_text("author: Old\n", encoding="utf-8")
        tasks_dir = self.project / "tasks"
        tasks_dir.mkdir()
        (tasks_dir / "tasks.yaml").write_text("author: New\n")
        code, out, err = self.run_cli("init")
        self.assertEqual(code, 0)
        self.assertTrue(legacy.exists())
        self.assertEqual(
            (tasks_dir / "tasks.yaml").read_text(encoding="utf-8"),
            "author: New\n",
        )
        self.assertIn("still exists", err)

    def test_author_and_dir_flags(self):
        code, _, _ = self.run_cli(
            "init", "--author", "Ada Lovelace", "--dir", "issues"
        )
        self.assertEqual(code, 0)
        data = tasks.parse_yaml_subset(
            (self.project / "tasks" / "tasks.yaml").read_text(encoding="utf-8")
        )
        self.assertEqual(data["author"], "Ada Lovelace")
        self.assertEqual(data["artifacts_dir"], "issues")
        self.assertTrue((self.project / "issues").is_dir())

    def test_existing_config_not_overwritten(self):
        tasks_dir = self.project / "tasks"
        tasks_dir.mkdir()
        (tasks_dir / "tasks.yaml").write_text(
            "artifacts_dir: custom\n", encoding="utf-8"
        )
        code, _, _ = self.run_cli("init", "--author", "Ada")
        self.assertEqual(code, 0)
        self.assertEqual(
            (tasks_dir / "tasks.yaml").read_text(encoding="utf-8"),
            "artifacts_dir: custom\n",
        )
        self.assertTrue((self.project / "custom").is_dir())

    def test_config_flag_creates_parent_dirs(self):
        nested = self.project / "nested" / "dir" / "tasks.yaml"
        code, _, err = self.run_cli("init", "--config", str(nested))
        self.assertEqual((code, err), (0, ""))
        self.assertTrue(nested.is_file())
        self.assertTrue((self.project / "nested" / "dir" / "tasks").is_dir())


class TestNew(ProjectFixture):
    def setUp(self):
        super().setUp()
        code, _, err = self.run_cli("init", "--author", "Ada")
        self.assertEqual((code, err), (0, ""))

    def _new(self, *argv) -> tuple:
        """Returns (code, created-path-or-placeholder, stderr)."""
        code, out, err = self.run_cli("new", *argv)
        # On failure stdout is empty; the placeholder is never used there.
        return code, Path(out.strip()), err

    def test_new_task_fills_template(self):
        code, path, err = self._new("task", "Fix: Login Redirect!")
        self.assertEqual((code, err), (0, ""))
        self.assertEqual(path.name, "001_fix-login-redirect.md")
        self.assertTrue(path.is_file())
        fields, body = tasks.read_task(path)
        self.assertEqual(fields["title"], "Fix: Login Redirect!")
        self.assertEqual(fields["type"], "task")
        self.assertEqual(fields["state"], "open")
        self.assertEqual(fields["author"], "Ada")
        today = datetime.date.today().isoformat()  # noqa: DTZ011
        self.assertEqual(fields["created"], today)
        self.assertEqual(fields["updated"], today)
        self.assertIn("\n# Fix: Login Redirect!\n", body)
        for section in ("## Why", "## How", "## Definition of Done"):
            self.assertIn(section, body)

    def test_new_fills_formatter_mangled_template(self):
        """`new` still fills placeholders a formatter spaced out.

        Prettier rewrites `{{date}}` in frontmatter to `{ { date } }`;
        substitution must tolerate inner whitespace.
        """
        template = self.project / "tasks" / "templates" / "task.md"
        mangled = template.read_text(encoding="utf-8").replace(
            "{{date}}", "{ { date } }"
        )
        template.write_text(mangled, encoding="utf-8")
        code, path, err = self._new("task", "Spaced Placeholders")
        self.assertEqual((code, err), (0, ""))
        fields, _ = tasks.read_task(path)
        today = datetime.date.today().isoformat()  # noqa: DTZ011
        self.assertEqual(fields["created"], today)
        self.assertEqual(fields["updated"], today)

    def test_global_numbering_across_types(self):
        _, first, _ = self._new("task", "Alpha")
        _, second, _ = self._new("bug", "Beta")
        _, third, _ = self._new("subtask", "Gamma", "--parent", first.name)
        self.assertEqual(
            (first.name, second.name, third.name),
            ("001_alpha.md", "002_beta.md", "003_gamma.md"),
        )
        fields, _ = tasks.read_task(third)
        self.assertEqual(fields["type"], "subtask")
        self.assertEqual(fields["parent"], "001_alpha.md")

    def test_subtask_requires_parent(self):
        code, _, err = self._new("subtask", "Orphan")
        self.assertEqual(code, 1)
        self.assertIn("tasks.py: error:", err)
        self.assertIn("--parent", err)

    def test_subtask_parent_must_exist(self):
        code, _, err = self._new("subtask", "X", "--parent", "099_nope.md")
        self.assertEqual(code, 1)
        self.assertIn("tasks.py: error:", err)

    def test_subtask_parent_cannot_be_subtask(self):
        _, task_path, _ = self._new("task", "Real")
        _, sub_path, _ = self._new(
            "subtask", "Child", "--parent", task_path.name
        )
        code, _, err = self._new(
            "subtask", "Grandchild", "--parent", sub_path.name
        )
        self.assertEqual(code, 1)
        self.assertIn("tasks.py: error:", err)
        self.assertIn("task or bug", err)

    def test_parent_rejected_for_task(self):
        code, _, err = self._new("task", "X", "--parent", "001_a.md")
        self.assertEqual(code, 1)
        self.assertIn("tasks.py: error:", err)

    def test_slug_flag_bypasses_generation(self):
        _, path, _ = self._new("task", "Weird Title!", "--slug", "my-slug")
        self.assertEqual(path.name, "001_my-slug.md")

    def test_slug_collision_is_error(self):
        self._new("task", "First", "--slug", "same")
        # Numbers are unique, so force a filename collision by reusing the
        # number the CLI would otherwise assign (concurrent-new check).
        with mock.patch.object(tasks, "next_number", return_value=1):
            code, _, err = self._new("task", "Second", "--slug", "same")
        self.assertEqual(code, 1)
        self.assertIn("tasks.py: error:", err)
        self.assertIn("collision", err)

    def test_same_slug_different_numbers_is_allowed(self):
        _, first, _ = self._new("task", "First", "--slug", "same")
        _, second, _ = self._new("task", "Second", "--slug", "same")
        self.assertEqual(
            (first.name, second.name), ("001_same.md", "002_same.md")
        )

    def test_invalid_slug_rejected(self):
        code, _, err = self._new("task", "X", "--slug", "bad slug!")
        self.assertEqual(code, 1)
        self.assertIn("tasks.py: error:", err)

    def test_overlong_explicit_slug_rejected(self):
        code, _, err = self._new("task", "X", "--slug", "a" * 31)
        self.assertEqual(code, 1)
        self.assertIn("tasks.py: error:", err)
        self.assertIn("30", err)

    def test_long_title_slug_capped_at_30(self):
        _, path, _ = self._new("task", "word " * 20)
        slug = path.name.removeprefix("001_").removesuffix(".md")
        # 30-char prefix keeps 6 words and ends on the separator
        # after them, which the cap strips: 29 chars.
        self.assertEqual(slug, "word-word-word-word-word-word")
        self.assertLessEqual(len(slug), 30)
        self.assertFalse(slug.endswith("-"))

    def test_unslugifiable_title_requires_slug(self):
        code, _, err = self._new("task", "!!!")
        self.assertEqual(code, 1)
        self.assertIn("--slug", err)

    def test_tags_emitted_as_inline_list(self):
        _, path, _ = self._new("task", "T", "--tags", "cli, auth")
        fields, _ = tasks.read_task(path)
        self.assertEqual(fields["tags"], ["cli", "auth"])
        self.assertIn("tags: [cli, auth]\n", path.read_text(encoding="utf-8"))

    def test_priority_flag(self):
        _, path, _ = self._new("task", "T", "--priority", "high")
        self.assertEqual(tasks.read_task(path)[0]["priority"], "high")

    def test_invalid_priority_rejected(self):
        code, _, err = self._new("task", "T", "--priority", "urgent")
        self.assertEqual(code, 1)
        self.assertIn("invalid choice", err)

    def test_state_flag(self):
        _, path, _ = self._new("task", "T", "--state", "open")
        self.assertEqual(tasks.read_task(path)[0]["state"], "open")

    def test_state_invalid_without_reason_warns(self):
        code, path, err = self._new("task", "T", "--state", "invalid")
        self.assertEqual(code, 0)
        self.assertIn("tasks.py: warning:", err)
        self.assertIn("reason", err)
        fields, _ = tasks.read_task(path)
        self.assertEqual(fields["state"], "invalid")
        self.assertNotIn("reason", fields)

    def test_state_invalid_with_reason_records_it(self):
        _, path, err = self._new(
            "task", "T", "--state", "invalid", "--reason", "wrong premise"
        )
        self.assertEqual(err, "")
        fields, _ = tasks.read_task(path)
        self.assertEqual(fields["reason"], "wrong premise")

    def test_author_flag_beats_config(self):
        _, path, _ = self._new("task", "T", "--author", "Bob")
        self.assertEqual(tasks.read_task(path)[0]["author"], "Bob")

    def test_creates_missing_artifacts_dir(self):
        import shutil

        shutil.rmtree(self.project / "tasks")
        code, path, err = self._new("task", "T")
        self.assertEqual((code, err), (0, ""))
        self.assertTrue(path.is_file())

    def test_numbers_never_reused(self):
        _, first, _ = self._new("task", "A")
        self._new("task", "B")
        first.unlink()
        _, third, _ = self._new("task", "C")
        self.assertEqual(third.name, "003_c.md")

    def test_new_after_999_is_error(self):
        tasks_dir = self.project / "tasks"
        (tasks_dir / "999_last.md").write_text("", encoding="utf-8")
        code, _, err = self._new("task", "Too many")
        self.assertEqual(code, 1)
        self.assertIn("tasks.py: error:", err)
        self.assertIn("999", err)


class TestList(ProjectFixture):
    def setUp(self):
        super().setUp()
        self.run_cli("init", "--author", "Ada")
        self.run_cli("new", "task", "Alpha")
        self.run_cli("new", "bug", "Beta", "--tags", "cli, auth")
        self.run_cli(
            "new",
            "task",
            "Gamma",
            "--state",
            "in-progress",
            "--author",
            "Bob",
            "--tags",
            "cli",
        )

    def _lines(self, *argv):
        code, out, err = self.run_cli("list", *argv)
        self.assertEqual((code, err), (0, ""))
        return out.splitlines()

    def test_lists_all_sorted_by_number(self):
        lines = self._lines()
        self.assertEqual(len(lines), 3)
        self.assertEqual(
            lines,
            [
                "001  open  task  Alpha",
                "002  open  bug  Beta",
                "003  in-progress  task  Gamma",
            ],
        )

    def test_filter_state(self):
        self.assertEqual(
            self._lines("--state", "in-progress"),
            [
                "003  in-progress  task  Gamma",
            ],
        )

    def test_filter_state_repeatable_is_or(self):
        lines = self._lines("--state", "open", "--state", "in-progress")
        self.assertEqual(len(lines), 3)

    def test_filter_state_comma_list(self):
        self.assertEqual(
            self._lines("--state", "open,in-progress"),
            [
                "001  open  task  Alpha",
                "002  open  bug  Beta",
                "003  in-progress  task  Gamma",
            ],
        )
        self.assertEqual(
            self._lines("--state", "draft, in-progress"),
            ["003  in-progress  task  Gamma"],
        )

    def test_filter_comma_list_and_repeat_combine(self):
        lines = self._lines("--state", "draft,open", "--state", "in-progress")
        self.assertEqual(len(lines), 3)

    def test_empty_comma_list_is_error(self):
        code, out, err = self.run_cli("list", "--state", ",")
        self.assertEqual(code, 1)
        self.assertEqual(out, "")
        self.assertIn("tasks.py: error:", err)
        self.assertIn("--state", err)

    def test_filter_type(self):
        self.assertEqual(
            self._lines("--type", "bug"), ["002  open  bug  Beta"]
        )

    def test_filter_type_comma_list(self):
        self.assertEqual(
            self._lines("--type", "bug,task"),
            [
                "001  open  task  Alpha",
                "002  open  bug  Beta",
                "003  in-progress  task  Gamma",
            ],
        )

    def test_filter_tag(self):
        self.assertEqual(
            self._lines("--tag", "auth"), ["002  open  bug  Beta"]
        )

    def test_filter_tag_comma_list(self):
        self.assertEqual(
            self._lines("--tag", "auth,cli"),
            [
                "002  open  bug  Beta",
                "003  in-progress  task  Gamma",
            ],
        )

    def test_filter_author(self):
        self.assertEqual(
            self._lines("--author", "Bob"),
            ["003  in-progress  task  Gamma"],
        )

    def test_filter_author_comma_list(self):
        self.assertEqual(len(self._lines("--author", "Ada,Bob")), 3)

    def test_filters_combine_with_and(self):
        self.assertEqual(
            self._lines("--state", "in-progress", "--tag", "cli"),
            ["003  in-progress  task  Gamma"],
        )
        # AND across flag types: Beta is open but not authored by Bob.
        self.assertEqual(self._lines("--author", "Bob", "--state", "open"), [])

    def test_comma_lists_combine_with_and_across_flags(self):
        self.assertEqual(
            self._lines("--tag", "auth,cli", "--type", "bug"),
            ["002  open  bug  Beta"],
        )

    def test_skips_unparseable_file_with_warning(self):
        tasks_dir = self.project / "tasks"
        tasks_dir.joinpath("009_broken.md").write_text(
            "no frontmatter at all\n", encoding="utf-8"
        )
        code, out, err = self.run_cli("list")
        self.assertEqual(code, 0)
        self.assertEqual(
            out.splitlines(),
            [
                "001  open  task  Alpha",
                "002  open  bug  Beta",
                "003  in-progress  task  Gamma",
            ],
        )
        self.assertIn("tasks.py: warning:", err)
        self.assertIn("009_broken.md", err)

    def test_missing_dir_suggests_init(self):
        import shutil

        shutil.rmtree(self.project / "tasks")
        code, out, err = self.run_cli("list")
        self.assertEqual(code, 1)
        self.assertEqual(out, "")
        self.assertIn("tasks.py: error:", err)
        self.assertIn("init", err)


class TestListTree(ProjectFixture):
    def setUp(self):
        super().setUp()
        self.run_cli("init", "--author", "Ada")
        self.run_cli("new", "task", "Alpha")
        self.run_cli("new", "bug", "Beta")
        self.run_cli("new", "subtask", "Child", "--parent", "001")
        self.run_cli("new", "subtask", "Kid", "--parent", "001")
        self.run_cli("new", "task", "Delta")

    def _lines(self, *argv):
        code, out, err = self.run_cli("list", *argv)
        self.assertEqual((code, err), (0, ""))
        return out.splitlines()

    def test_tree_nests_subtasks_under_parent(self):
        self.assertEqual(
            self._lines("--tree"),
            [
                "001  open  task  Alpha",
                "  003  open  subtask  Child",
                "  004  open  subtask  Kid",
                "002  open  bug  Beta",
                "005  open  task  Delta",
            ],
        )

    def test_flat_listing_is_number_order(self):
        self.assertEqual(
            self._lines(),
            [
                "001  open  task  Alpha",
                "002  open  bug  Beta",
                "003  open  subtask  Child",
                "004  open  subtask  Kid",
                "005  open  task  Delta",
            ],
        )

    def test_tree_hides_subtasks_of_filtered_out_parents(self):
        self.assertEqual(
            self._lines("--type", "task", "--tree"),
            [
                "001  open  task  Alpha",
                "005  open  task  Delta",
            ],
        )

    def test_tree_lists_orphaned_subtask_at_top_level(self):
        # The parent is excluded by the filter, so the subtask is a root
        # rather than being hidden with it.
        self.assertEqual(
            self._lines("--type", "subtask", "--state", "open", "--tree"),
            [
                "003  open  subtask  Child",
                "004  open  subtask  Kid",
            ],
        )

    def test_tree_does_not_nest_under_a_subtask_parent(self):
        # Subtasks cannot have subtasks; a corrupt file must not vanish.
        path = self.project / "tasks" / "006_stray.md"
        fields = {
            "title": "Stray",
            "type": "subtask",
            "state": "open",
            "author": "Ada",
            "created": "2024-01-01",
            "updated": "2024-01-01",
            "parent": "003_child.md",
        }
        path.write_text(tasks.render_task(fields, ""), encoding="utf-8")
        lines = self._lines("--tree")
        self.assertIn("006  open  subtask  Stray", lines)
        self.assertNotIn("    006  open  subtask  Stray", lines)

    def test_tree_respects_comma_filters(self):
        self.assertEqual(
            self._lines("--state", "draft,in-progress", "--tree"), []
        )


class TestShow(ProjectFixture):
    def setUp(self):
        super().setUp()
        self.run_cli("init", "--author", "Ada")
        self.run_cli("new", "task", "Alpha")

    def test_show_by_filename_is_verbatim(self):
        path = self.project / "tasks" / "001_alpha.md"
        code, out, err = self.run_cli("show", "001_alpha.md")
        self.assertEqual((code, err), (0, ""))
        self.assertEqual(out, path.read_text(encoding="utf-8"))

    def test_show_by_number(self):
        path = self.project / "tasks" / "001_alpha.md"
        code, out, _ = self.run_cli("show", "001")
        self.assertEqual(code, 0)
        self.assertEqual(out, path.read_text(encoding="utf-8"))

    def test_unknown_id_is_error(self):
        code, out, err = self.run_cli("show", "099")
        self.assertEqual(code, 1)
        self.assertEqual(out, "")
        self.assertIn("tasks.py: error:", err)

    def test_missing_dir_suggests_init(self):
        import shutil

        shutil.rmtree(self.project / "tasks")
        code, _, err = self.run_cli("show", "001")
        self.assertEqual(code, 1)
        self.assertIn("init", err)


class TestSetState(ProjectFixture):
    def setUp(self):
        super().setUp()
        self.run_cli("init", "--author", "Ada")
        self.run_cli("new", "task", "Alpha")
        self.path = self.project / "tasks" / "001_alpha.md"

    def _read(self):
        return tasks.read_task(self.path)

    def _age_updated(self):
        """Set updated to the past so a refresh is observable."""
        fields, body = self._read()
        fields["updated"] = "2020-01-01"
        self.path.write_text(tasks.render_task(fields, body), encoding="utf-8")

    def test_any_to_any_transitions_allowed(self):
        for state in (
            "open",
            "in-progress",
            "complete",
            "draft",
            "invalid",
            "open",
        ):
            code, _, err = self.run_cli("set-state", "001", state)
            self.assertEqual(code, 0, err)
        self.assertEqual(self._read()[0]["state"], "open")

    def test_updated_refreshed(self):
        self._age_updated()
        code, _, err = self.run_cli("set-state", "001", "open")
        self.assertEqual((code, err), (0, ""))
        fields, _ = self._read()
        today = datetime.date.today().isoformat()  # noqa: DTZ011
        self.assertEqual(fields["updated"], today)
        self.assertEqual(fields["created"], today)

    def test_invalid_without_reason_warns_but_succeeds(self):
        code, _, err = self.run_cli("set-state", "001", "invalid")
        self.assertEqual(code, 0)
        self.assertIn("tasks.py: warning:", err)
        self.assertIn("reason", err)
        self.assertEqual(self._read()[0]["state"], "invalid")

    def test_invalid_with_reason_records_reason(self):
        code, _, err = self.run_cli(
            "set-state", "001", "invalid", "--reason", "superseded"
        )
        self.assertEqual((code, err), (0, ""))
        fields, _ = self._read()
        self.assertEqual(fields["reason"], "superseded")

    def test_reason_set_on_non_invalid_state(self):
        code, _, err = self.run_cli(
            "set-state", "001", "open", "--reason", "extra context"
        )
        self.assertEqual((code, err), (0, ""))
        self.assertEqual(self._read()[0]["reason"], "extra context")

    def test_invalid_state_value_rejected(self):
        code, _, err = self.run_cli("set-state", "001", "bogus")
        self.assertEqual(code, 1)
        self.assertIn("invalid choice", err)

    def test_unknown_id_is_error(self):
        code, _, err = self.run_cli("set-state", "099", "open")
        self.assertEqual(code, 1)
        self.assertIn("tasks.py: error:", err)

    def test_missing_dir_suggests_init(self):
        import shutil

        shutil.rmtree(self.project / "tasks")
        code, _, err = self.run_cli("set-state", "001", "open")
        self.assertEqual(code, 1)
        self.assertIn("init", err)

    def test_body_preserved_byte_for_byte(self):
        with self.path.open("a", encoding="utf-8") as fh:
            fh.write(
                "\nHand-written notes.\n"
                "---\n"
                "tricky: line that looks like frontmatter\n"
                "- DEPENDS ON: 002_other.md\n"
                "## Links\n"
            )
        before_body = tasks.parse_task(
            self.path.read_text(encoding="utf-8"), "x"
        )[1]
        code, _, err = self.run_cli("set-state", "001", "in-progress")
        self.assertEqual((code, err), (0, ""))
        after = self.path.read_text(encoding="utf-8")
        self.assertEqual(tasks.parse_task(after, "x")[1], before_body)

    def test_same_state_mutation_is_byte_identical(self):
        before = self.path.read_text(encoding="utf-8")
        code, _, err = self.run_cli("set-state", "001", "open")
        self.assertEqual((code, err), (0, ""))
        self.assertEqual(self.path.read_text(encoding="utf-8"), before)


class TestClose(ProjectFixture):
    """Closure ergonomics: set-state close hints and the `close`
    subcommand."""

    def setUp(self):
        super().setUp()
        self.run_cli("init", "--author", "Ada")
        self.run_cli("new", "task", "Parent")
        self.run_cli("new", "subtask", "First", "--parent", "001")
        self.run_cli("new", "subtask", "Second", "--parent", "001")
        self.tasks_dir = self.project / "tasks"
        self.parent = self.tasks_dir / "001_parent.md"
        self.first = self.tasks_dir / "002_first.md"
        self.second = self.tasks_dir / "003_second.md"
        self.hint = (
            "note: parent 001_parent.md is now fully closed \u2014 "
            "close it with: tasks.py set-state 001_parent.md complete"
        )

    def _state(self, path):
        fields, _ = tasks.read_task(path)
        return fields["state"]

    def _close_both(self):
        self.run_cli("close", "002")
        self.run_cli("close", "003")

    def test_hint_fires_when_last_live_subtask_closes(self):
        code, out, err = self.run_cli("set-state", "002", "complete")
        self.assertEqual((code, err), (0, ""))
        self.assertEqual(out, f"{self.first}\n")
        code, out, err = self.run_cli("set-state", "003", "complete")
        self.assertEqual(code, 0)
        self.assertEqual(out, f"{self.second}\n")
        self.assertEqual(err, self.hint + "\n")

    def test_hint_not_when_siblings_remain_live(self):
        _, _, err = self.run_cli("set-state", "002", "complete")
        self.assertEqual(err, "")
        self.assertEqual(self._state(self.parent), "open")

    def test_hint_only_on_the_transition(self):
        self._close_both()
        code, _, err = self.run_cli("set-state", "002", "complete")
        self.assertEqual((code, err), (0, ""))

    def test_hint_not_when_parent_already_terminal(self):
        self._close_both()
        self.run_cli("close", "001")
        code, _, err = self.run_cli(
            "set-state", "002", "invalid", "--reason", "dup"
        )
        self.assertEqual((code, err), (0, ""))

    def test_hint_not_when_no_parent(self):
        self.run_cli("new", "task", "Solo")
        code, out, err = self.run_cli("set-state", "004", "complete")
        self.assertEqual((code, err), (0, ""))
        self.assertEqual(out, f"{self.tasks_dir / '004_solo.md'}\n")

    def test_close_leaf_sets_complete_and_ticks_checklist(self):
        code, out, err = self.run_cli("close", "002")
        self.assertEqual((code, err), (0, ""))
        self.assertEqual(out, f"{self.first}\n")
        self.assertEqual(self._state(self.first), "complete")
        _, body = tasks.read_task(self.parent)
        self.assertIn("- [x] 002_first.md", body)

    def test_close_leaf_hints_when_parent_becomes_all_terminal(self):
        self.run_cli("close", "002")
        code, out, err = self.run_cli("close", "003")
        self.assertEqual(code, 0)
        self.assertEqual(out, f"{self.second}\n")
        self.assertEqual(err, self.hint + "\n")

    def test_close_refuses_parent_with_live_subtasks(self):
        before = self.parent.read_bytes()
        code, out, err = self.run_cli("close", "001")
        self.assertEqual((code, out), (1, ""))
        self.assertIn("tasks.py: error:", err)
        self.assertIn("002_first.md", err)
        self.assertIn("003_second.md", err)
        self.assertEqual(self.parent.read_bytes(), before)

    def test_close_parent_after_subtasks_closed(self):
        self._close_both()
        code, out, err = self.run_cli("close", "001")
        self.assertEqual((code, err), (0, ""))
        self.assertEqual(out, f"{self.parent}\n")
        self.assertEqual(self._state(self.parent), "complete")
        self.assertEqual(self.run_cli("validate"), (0, "", ""))

    def test_close_invalid_with_reason_records_reason(self):
        code, _, err = self.run_cli(
            "close", "002", "--state", "invalid", "--reason", "dup"
        )
        self.assertEqual((code, err), (0, ""))
        fields, _ = tasks.read_task(self.first)
        self.assertEqual(fields["state"], "invalid")
        self.assertEqual(fields["reason"], "dup")

    def test_close_invalid_without_reason_warns(self):
        code, _, err = self.run_cli("close", "002", "--state", "invalid")
        self.assertEqual(code, 0)
        self.assertIn("tasks.py: warning:", err)
        self.assertIn("reason", err)
        self.assertEqual(self._state(self.first), "invalid")

    def test_close_reason_with_non_invalid_state_recorded(self):
        code, _, err = self.run_cli("close", "002", "--reason", "done")
        self.assertEqual((code, err), (0, ""))
        fields, _ = tasks.read_task(self.first)
        self.assertEqual(fields["state"], "complete")
        self.assertEqual(fields["reason"], "done")

    def test_close_rejects_non_terminal_state(self):
        code, _, err = self.run_cli("close", "002", "--state", "open")
        self.assertEqual(code, 1)
        self.assertIn("invalid choice", err)
        self.assertEqual(self._state(self.first), "open")

    def test_close_then_check_parent_closed_is_clean(self):
        self._close_both()
        self.run_cli("close", "001")
        code, out, err = self.run_cli("check", "001", "--closed")
        self.assertEqual((code, out, err), (0, "", ""))


class TestSet(ProjectFixture):
    def setUp(self):
        super().setUp()
        self.run_cli("init", "--author", "Ada")
        self.run_cli("new", "task", "Alpha")
        self.path = self.project / "tasks" / "001_alpha.md"

    def _read(self):
        return tasks.read_task(self.path)

    def _age_updated(self):
        fields, body = self._read()
        fields["updated"] = "2020-01-01"
        self.path.write_text(tasks.render_task(fields, body), encoding="utf-8")

    def test_set_title(self):
        code, _, err = self.run_cli("set", "001", "title", "New: Title")
        self.assertEqual((code, err), (0, ""))
        fields, _ = self._read()
        self.assertEqual(fields["title"], "New: Title")
        self.assertIn('title: "New: Title"\n', self.path.read_text())

    def test_set_title_empty_rejected(self):
        code, _, err = self.run_cli("set", "001", "title", "   ")
        self.assertEqual(code, 1)
        self.assertIn("tasks.py: error:", err)
        self.assertIn("non-empty", err)

    def test_set_author(self):
        code, _, _ = self.run_cli("set", "001", "author", "Grace")
        self.assertEqual(code, 0)
        self.assertEqual(self._read()[0]["author"], "Grace")

    def test_set_author_empty_rejected(self):
        code, _, err = self.run_cli("set", "001", "author", "")
        self.assertEqual(code, 1)
        self.assertIn("non-empty", err)

    def test_set_created_rejected(self):
        code, _, err = self.run_cli("set", "001", "created", "2020-01-01")
        self.assertEqual(code, 1)
        self.assertIn("tasks.py: error:", err)
        self.assertIn("created", err)

    def test_unknown_field_rejected_with_list(self):
        code, _, err = self.run_cli("set", "001", "bogus", "x")
        self.assertEqual(code, 1)
        self.assertIn("unknown field", err)
        self.assertIn("title", err)

    def test_set_state_enum_and_warning(self):
        code, _, err = self.run_cli("set", "001", "state", "bogus")
        self.assertEqual(code, 1)
        self.assertIn("state must be one of", err)
        code, _, err = self.run_cli("set", "001", "state", "complete")
        self.assertEqual((code, err), (0, ""))
        code, _, err = self.run_cli("set", "001", "state", "invalid")
        self.assertEqual(code, 0)
        self.assertIn("tasks.py: warning:", err)
        self.assertEqual(self._read()[0]["state"], "invalid")

    def test_set_priority_enum(self):
        code, _, err = self.run_cli("set", "001", "priority", "urgent")
        self.assertEqual(code, 1)
        self.assertIn("priority must be one of", err)
        code, _, err = self.run_cli("set", "001", "priority", "high")
        self.assertEqual((code, err), (0, ""))
        self.assertEqual(self._read()[0]["priority"], "high")

    def test_set_type_enum(self):
        code, _, err = self.run_cli("set", "001", "type", "chore")
        self.assertEqual(code, 1)
        self.assertIn("type must be one of", err)

    def test_set_type_subtask_without_parent_is_error(self):
        code, _, err = self.run_cli("set", "001", "type", "subtask")
        self.assertEqual(code, 1)
        self.assertIn("parent", err)

    def test_set_type_subtask_with_valid_parent(self):
        # A file can carry a parent without being a subtask (e.g. after a
        # bulk edit); `set type subtask` validates the parent and fixes it.
        self.run_cli("new", "task", "Child")
        child = self.project / "tasks" / "002_child.md"
        fields, body = tasks.read_task(child)
        fields["parent"] = "001_alpha.md"
        child.write_text(tasks.render_task(fields, body), encoding="utf-8")
        code, _, err = self.run_cli("set", "002", "type", "subtask")
        self.assertEqual((code, err), (0, ""))
        self.assertEqual(tasks.read_task(child)[0]["type"], "subtask")

    def test_set_type_subtask_with_missing_parent_file(self):
        self.run_cli("new", "task", "Child")
        child = self.project / "tasks" / "002_child.md"
        fields, body = tasks.read_task(child)
        fields["parent"] = "099_nope.md"
        child.write_text(tasks.render_task(fields, body), encoding="utf-8")
        code, _, err = self.run_cli("set", "002", "type", "subtask")
        self.assertEqual(code, 1)
        self.assertIn("parent file not found", err)

    def test_set_type_away_from_subtask_with_parent_is_error(self):
        self.run_cli("new", "subtask", "Child", "--parent", "001_alpha.md")
        code, _, err = self.run_cli("set", "002", "type", "task")
        self.assertEqual(code, 1)
        self.assertIn("parent", err)
        self.assertIn("non-subtask", err)

    def test_set_parent_on_non_subtask_is_error(self):
        code, _, err = self.run_cli("set", "001", "parent", "002_beta.md")
        self.assertEqual(code, 1)
        self.assertIn("subtasks", err)

    def test_set_parent_on_subtask_success(self):
        self.run_cli("new", "bug", "Beta")
        self.run_cli("new", "subtask", "Child", "--parent", "001_alpha.md")
        code, _, err = self.run_cli("set", "003", "parent", "002")
        self.assertEqual((code, err), (0, ""))
        self.assertEqual(self._read_sub()["parent"], "002_beta.md")

    def _read_sub(self):
        fields, _ = tasks.read_task(self.project / "tasks" / "003_child.md")
        return fields

    def test_set_parent_to_subtask_rejected(self):
        self.run_cli("new", "subtask", "Child", "--parent", "001_alpha.md")
        self.run_cli("new", "subtask", "Other", "--parent", "001_alpha.md")
        code, _, err = self.run_cli("set", "002", "parent", "003_other.md")
        self.assertEqual(code, 1)
        self.assertIn("task or bug", err)

    def test_set_parent_nonexistent_rejected(self):
        self.run_cli("new", "subtask", "Child", "--parent", "001_alpha.md")
        code, _, err = self.run_cli("set", "002", "parent", "099_nope.md")
        self.assertEqual(code, 1)
        self.assertIn("tasks.py: error:", err)

    def test_set_tags_comma_separated(self):
        code, _, err = self.run_cli("set", "001", "tags", "cli, auth")
        self.assertEqual((code, err), (0, ""))
        fields, _ = self._read()
        self.assertEqual(fields["tags"], ["cli", "auth"])
        code, _, err = self.run_cli("set", "001", "tags", "")
        self.assertEqual((code, err), (0, ""))
        self.assertEqual(self._read()[0]["tags"], [])

    def test_set_updated_valid_date_not_refreshed(self):
        self._age_updated()
        code, _, err = self.run_cli("set", "001", "updated", "2021-12-31")
        self.assertEqual((code, err), (0, ""))
        self.assertEqual(self._read()[0]["updated"], "2021-12-31")

    def test_set_updated_invalid_rejected(self):
        for bad in ("12/31/2021", "2021-13-40", "2021-02-30", "tomorrow"):
            with self.subTest(bad=bad):
                code, _, err = self.run_cli("set", "001", "updated", bad)
                self.assertEqual(code, 1)
                self.assertIn("tasks.py: error:", err)

    def test_updated_refreshed_on_other_sets(self):
        self._age_updated()
        code, _, err = self.run_cli("set", "001", "priority", "low")
        self.assertEqual((code, err), (0, ""))
        today = datetime.date.today().isoformat()  # noqa: DTZ011
        self.assertEqual(self._read()[0]["updated"], today)

    def test_created_never_modified(self):
        self._age_updated()
        created_before = self._read()[0]["created"]
        for argv in (
            ("set", "001", "title", "X"),
            ("set", "001", "state", "open"),
            ("set", "001", "tags", "a"),
            ("set-state", "001", "complete"),
        ):
            code, _, err = self.run_cli(*argv)
            self.assertEqual(code, 0, err)
        self.assertEqual(self._read()[0]["created"], created_before)

    def test_set_reason(self):
        code, _, err = self.run_cli("set", "001", "reason", "why not")
        self.assertEqual((code, err), (0, ""))
        self.assertEqual(self._read()[0]["reason"], "why not")

    def test_set_reason_empty_rejected(self):
        code, _, err = self.run_cli("set", "001", "reason", "")
        self.assertEqual(code, 1)
        self.assertIn("non-empty", err)

    def test_body_preserved_on_set(self):
        with self.path.open("a", encoding="utf-8") as fh:
            fh.write(
                "\nNotes with: colons and # hashes\n"
                "---\n"
                "RELATED TO: 002_beta.md\n"
            )
        before_body = tasks.parse_task(
            self.path.read_text(encoding="utf-8"), "x"
        )[1]
        code, _, err = self.run_cli("set", "001", "priority", "high")
        self.assertEqual((code, err), (0, ""))
        after = self.path.read_text(encoding="utf-8")
        self.assertEqual(tasks.parse_task(after, "x")[1], before_body)

    def test_key_order_canonical_after_set(self):
        self._age_updated()
        self.run_cli("set", "001", "priority", "high")
        self.run_cli("set", "001", "reason", "because")
        keys = [
            line.split(":", 1)[0]
            for line in self.path.read_text(encoding="utf-8")
            .split("---\n")[1]
            .splitlines()
        ]
        self.assertEqual(
            keys,
            [
                "title",
                "type",
                "state",
                "author",
                "created",
                "updated",
                "reason",
                "priority",
            ],
        )


class TestNextId(ProjectFixture):
    def test_missing_dir_suggests_init(self):
        code, out, err = self.run_cli("next-id")
        self.assertEqual(code, 1)
        self.assertEqual(out, "")
        self.assertIn("tasks.py: error:", err)
        self.assertIn("init", err)

    def test_first_number_is_001(self):
        self.run_cli("init")
        code, out, err = self.run_cli("next-id")
        self.assertEqual((code, err), (0, ""))
        self.assertEqual(out, "001\n")

    def test_increments_after_create(self):
        self.run_cli("init", "--author", "Ada")
        self.run_cli("new", "task", "Alpha")
        code, out, _ = self.run_cli("next-id")
        self.assertEqual(code, 0)
        self.assertEqual(out, "002\n")


def _valid_fields(**overrides):
    """A minimal schema-valid frontmatter."""
    fields = {
        "title": "T",
        "type": "task",
        "state": "draft",
        "author": "Ada",
        "created": "2024-01-01",
        "updated": "2024-01-02",
    }
    fields.update(overrides)
    return fields


class TestValidate(ProjectFixture):
    def setUp(self):
        super().setUp()
        self.tasks_dir = self.project / "tasks"
        self.tasks_dir.mkdir()

    def _write(self, name, fields=None, body="", raw=None):
        path = self.tasks_dir / name
        if raw is not None:
            path.write_text(raw, encoding="utf-8")
        else:
            path.write_text(tasks.render_task(fields, body), encoding="utf-8")
        return path

    def _validate(self, *argv):
        return self.run_cli("validate", *argv)

    def test_valid_corpus_is_clean(self):
        self._write(
            "001_a.md",
            _valid_fields(),
            body="## Subtasks\n- [ ] 003_c.md — T\n\n## Links\n",
        )
        self._write("002_b.md", _valid_fields(type="bug"))
        self._write(
            "003_c.md",
            _valid_fields(type="subtask", parent="001_a.md"),
        )
        code, out, err = self._validate()
        self.assertEqual((code, out, err), (0, "", ""))

    def test_stale_checklist_is_error(self):
        # 003_c exists but the parent's checklist never listed it.
        self._write("001_a.md", _valid_fields(), body="## Links\n")
        self._write(
            "003_c.md",
            _valid_fields(type="subtask", parent="001_a.md"),
        )
        code, out, _ = self._validate("001")
        self.assertEqual(code, 2)
        self.assertIn("checklist is stale", out)
        self.assertIn("missing 003_c.md", out)
        self.assertIn("sync-subtasks", out)

    def test_wrong_tick_is_error(self):
        self._write(
            "001_a.md",
            _valid_fields(),
            body="## Subtasks\n- [x] 003_c.md — T\n\n## Links\n",
        )
        self._write(
            "003_c.md",
            _valid_fields(type="subtask", parent="001_a.md"),
        )
        code, out, _ = self._validate("001")
        self.assertEqual(code, 2)
        self.assertIn("wrong tick: 003_c.md", out)

    def test_missing_tick_is_error(self):
        self._write(
            "001_a.md",
            _valid_fields(),
            body="## Subtasks\n- [ ] 003_c.md — T\n\n## Links\n",
        )
        self._write(
            "003_c.md",
            _valid_fields(type="subtask", parent="001_a.md", state="complete"),
        )
        code, out, _ = self._validate("001")
        self.assertEqual(code, 2)
        self.assertIn("wrong tick: 003_c.md", out)

    def test_checklist_entry_that_is_not_a_subtask_is_error(self):
        self._write(
            "001_a.md",
            _valid_fields(),
            body="## Subtasks\n- [ ] 002_b.md — T\n\n## Links\n",
        )
        self._write("002_b.md", _valid_fields())
        code, out, _ = self._validate("001")
        self.assertEqual(code, 2)
        self.assertIn("not a subtask here: 002_b.md", out)

    def test_empty_checklist_section_is_error(self):
        self._write(
            "001_a.md",
            _valid_fields(),
            body="## Subtasks\n\n## Links\n",
        )
        code, out, _ = self._validate("001")
        self.assertEqual(code, 2)
        self.assertIn("checklist is stale", out)

    def test_missing_required_field(self):
        fields = _valid_fields()
        del fields["author"]
        self._write("001_a.md", fields)
        code, out, _ = self._validate()
        self.assertEqual(code, 2)
        self.assertIn("001_a.md", out)
        self.assertIn("missing required field", out)
        self.assertIn("author", out)

    def test_empty_title_and_author_rejected(self):
        self._write("001_a.md", _valid_fields(title="  "))
        self._write("002_b.md", _valid_fields(author=""))
        code, out, _ = self._validate()
        self.assertEqual(code, 2)
        self.assertIn("title must be a non-empty string", out)
        self.assertIn("author must be a non-empty string", out)

    def test_bad_enums(self):
        self._write("001_a.md", _valid_fields(state="bogus"))
        self._write("002_b.md", _valid_fields(type="chore"))
        self._write("003_c.md", _valid_fields(priority="urgent"))
        code, out, _ = self._validate()
        self.assertEqual(code, 2)
        self.assertIn("'bogus' is not one of", out)
        self.assertIn("'chore' is not one of", out)
        self.assertIn("'urgent' is not one of", out)

    def test_bad_dates(self):
        self._write("001_a.md", _valid_fields(created="2024-13-40"))
        self._write("002_b.md", _valid_fields(updated="31/12/2024"))
        code, out, _ = self._validate()
        self.assertEqual(code, 2)
        self.assertIn("created must be a date", out)
        self.assertIn("updated must be a date", out)

    def test_parent_forbidden_on_non_subtask(self):
        self._write("001_a.md", _valid_fields(parent="002_b.md"))
        self._write("002_b.md", _valid_fields())
        code, out, _ = self._validate()
        self.assertEqual(code, 2)
        self.assertIn("'parent' is forbidden on non-subtask", out)

    def test_subtask_requires_parent(self):
        self._write("001_a.md", _valid_fields(type="subtask"))
        code, out, _ = self._validate()
        self.assertEqual(code, 2)
        self.assertIn("parent", out)

    def test_subtask_parent_must_exist(self):
        self._write(
            "001_a.md", _valid_fields(type="subtask", parent="099_nope.md")
        )
        code, out, _ = self._validate()
        self.assertEqual(code, 2)
        self.assertIn("parent file not found", out)

    def test_subtask_parent_cannot_be_subtask(self):
        self._write("001_a.md", _valid_fields())
        self._write(
            "002_b.md", _valid_fields(type="subtask", parent="001_a.md")
        )
        self._write(
            "003_c.md", _valid_fields(type="subtask", parent="002_b.md")
        )
        code, out, _ = self._validate()
        self.assertEqual(code, 2)
        self.assertIn("parents must be task or bug", out)

    def test_invalid_state_without_reason_warns_but_exits_0(self):
        self._write("001_a.md", _valid_fields(state="invalid"))
        code, out, err = self._validate()
        self.assertEqual(code, 0)
        self.assertIn("warning:", out)
        self.assertIn(tasks.WARNING_INVALID_NO_REASON, out)
        self.assertEqual(err, "")

    def test_unknown_key_warns_but_exits_0(self):
        self._write("001_a.md", _valid_fields(zzz="1"))
        code, out, _ = self._validate()
        self.assertEqual(code, 0)
        self.assertIn("unknown frontmatter key 'zzz'", out)

    def test_stray_files_are_errors(self):
        self._write("001_a.md", _valid_fields())
        (self.tasks_dir / "notes.txt").write_text("x", encoding="utf-8")
        (self.tasks_dir / ".DS_Store").write_text("x", encoding="utf-8")
        code, out, _ = self._validate()
        self.assertEqual(code, 2)
        self.assertIn("notes.txt", out)
        self.assertIn(".DS_Store", out)
        self.assertIn("filename does not match", out)

    def test_installed_entries_are_not_stray_files(self):
        self._write("001_a.md", _valid_fields())
        (self.tasks_dir / "tasks.py").write_text("x", encoding="utf-8")
        (self.tasks_dir / "tasks.yaml").write_text(
            "artifacts_dir: tasks\n", encoding="utf-8"
        )
        templates = self.tasks_dir / "templates"
        templates.mkdir()
        (templates / "task.md").write_text("x", encoding="utf-8")
        code, out, err = self._validate()
        self.assertEqual((code, out, err), (0, "", ""))

    def test_dangling_link_target_is_error(self):
        self._write(
            "001_a.md", _valid_fields(), body="DEPENDS ON: 099_nope.md\n"
        )
        code, out, _ = self._validate()
        self.assertEqual(code, 2)
        self.assertIn("dangling", out)
        self.assertIn("099_nope.md", out)

    def test_existing_link_target_is_clean(self):
        self._write("001_a.md", _valid_fields(), body="RELATED TO: 002_b.md\n")
        self._write("002_b.md", _valid_fields())
        self.assertEqual(self._validate()[0], 0)

    def test_links_after_bullets_are_checked(self):
        self._write(
            "001_a.md", _valid_fields(), body="- DEPENDS ON: 099_nope.md\n"
        )
        code, out, _ = self._validate()
        self.assertEqual(code, 2)
        self.assertIn("dangling", out)

    def test_lowercase_token_is_not_a_link(self):
        self._write(
            "001_a.md", _valid_fields(), body="depends on: 099_nope.md\n"
        )
        code, out, _ = self._validate()
        self.assertEqual((code, out), (0, ""))

    def test_specific_ids_skip_stray_files(self):
        self._write("001_a.md", _valid_fields())
        (self.tasks_dir / "notes.txt").write_text("x", encoding="utf-8")
        code, out, _ = self._validate("001")
        self.assertEqual((code, out), (0, ""))

    def test_unparseable_frontmatter_is_error(self):
        self._write("001_a.md", raw="---\ntitle: [broken\n---\n\nbody\n")
        code, out, _ = self._validate()
        self.assertEqual(code, 2)
        self.assertIn("001_a.md", out)

    def test_bad_filename_pattern_is_error(self):
        path = self.tasks_dir / "01_a.md"  # two digits
        path.write_text(
            tasks.render_task(_valid_fields(), ""), encoding="utf-8"
        )
        code, out, _ = self._validate("01_a.md")
        self.assertEqual(code, 2)
        self.assertIn("filename does not match", out)

    def test_tags_must_be_an_inline_list(self):
        self._write("001_a.md", _valid_fields(tags="cli"))
        code, out, _ = self._validate()
        self.assertEqual(code, 2)
        self.assertIn("tags must be an inline list", out)

    def test_missing_dir_suggests_init(self):
        import shutil

        shutil.rmtree(self.tasks_dir)
        code, out, err = self._validate()
        self.assertEqual(code, 1)
        self.assertEqual(out, "")
        self.assertIn("tasks.py: error:", err)
        self.assertIn("init", err)

    def test_errors_and_warnings_reported_together(self):
        self._write("001_a.md", _valid_fields(state="invalid", zzz="1"))
        self._write("002_b.md", _valid_fields(author=""))
        code, out, _ = self._validate()
        self.assertEqual(code, 2)
        self.assertIn("warning:", out)
        self.assertIn("error:", out)


class TestClosureRules(ProjectFixture):
    """Parent-closure consistency rules in validate."""

    def setUp(self):
        super().setUp()
        self.tasks_dir = self.project / "tasks"
        self.tasks_dir.mkdir()

    def _write(self, name, fields, body=""):
        path = self.tasks_dir / name
        path.write_text(tasks.render_task(fields, body), encoding="utf-8")
        return path

    def _write_family(self, parent_state, sub_states, parent, first=2):
        """Write a parent plus one subtask per state, checklist in sync."""
        lines = ["## Subtasks"]
        for index, state in enumerate(sub_states, start=first):
            name = f"{index:03d}_s{index}.md"
            box = "x" if state in tasks.TERMINAL_STATES else " "
            lines.append(f"- [{box}] {name} — T")
            fields = _valid_fields(type="subtask", state=state, parent=parent)
            if state == "invalid":
                fields["reason"] = "wrong premise"
            self._write(name, fields)
        body = "\n".join(lines) + "\n\n## Links\n"
        parent_fields = _valid_fields(state=parent_state)
        if parent_state == "invalid":
            parent_fields["reason"] = "superseded"
        self._write(parent, parent_fields, body)

    def _validate(self, *argv):
        return self.run_cli("validate", *argv)

    def test_open_parent_with_all_subtasks_complete_errors(self):
        self._write_family("open", ["complete", "complete"], "001_p.md")
        code, out, err = self._validate()
        self.assertEqual((code, err), (2, ""))
        self.assertIn(
            "error: 001_p.md: all subtasks are terminal "
            "but the task is still open",
            out,
        )

    def test_draft_parent_with_complete_invalid_mix_errors(self):
        self._write_family("draft", ["complete", "invalid"], "001_p.md")
        code, out, _ = self._validate()
        self.assertEqual(code, 2)
        self.assertIn(
            "001_p.md: all subtasks are terminal but the task is still "
            "draft",
            out,
        )

    def test_complete_parent_with_live_subtask_errors(self):
        self._write_family("complete", ["complete", "in-progress"], "001_p.md")
        code, out, _ = self._validate()
        self.assertEqual(code, 2)
        self.assertIn(
            "001_p.md: task is complete but has live subtasks: 003_s3.md",
            out,
        )

    def test_live_subtask_silences_parent_not_closed(self):
        self._write_family("open", ["complete", "open"], "001_p.md")
        self.assertEqual(self._validate(), (0, "", ""))

    def test_invalid_parent_with_live_subtask_is_silent(self):
        self._write_family("invalid", ["open"], "001_p.md")
        self.assertEqual(self._validate(), (0, "", ""))

    def test_parent_with_zero_subtasks_is_silent(self):
        self._write("001_p.md", _valid_fields(state="open"), body="## Links\n")
        self.assertEqual(self._validate(), (0, "", ""))

    def test_both_rules_reported_corpus_wide_and_by_id(self):
        self._write_family("open", ["complete"], "001_p.md")
        self._write_family("complete", ["open"], "010_p2.md", first=11)
        code, out, _ = self._validate()
        self.assertEqual(code, 2)
        self.assertIn("001_p.md: all subtasks are terminal", out)
        self.assertIn("010_p2.md: task is complete but has live subtasks", out)
        code, out, _ = self._validate("001")
        self.assertEqual(code, 2)
        self.assertIn("all subtasks are terminal", out)
        self.assertNotIn("010_p2.md", out)
        code, out, _ = self._validate("010")
        self.assertEqual(code, 2)
        self.assertIn("has live subtasks", out)
        self.assertNotIn("001_p.md", out)

    def test_closure_issues_is_pure_and_returns_triples(self):
        self._write_family("open", ["complete"], "001_p.md")
        parent = self.tasks_dir / "001_p.md"
        before = parent.read_bytes()
        fields, _ = tasks.read_task(parent)
        issues = tasks._closure_issues("001_p.md", fields, self.tasks_dir)
        self.assertEqual(parent.read_bytes(), before)
        self.assertEqual(len(issues), 1)
        level, rule, message = issues[0]
        self.assertEqual(level, "error")
        self.assertEqual(rule, "parent-not-closed")
        self.assertIn("001_p.md", message)

    def test_closure_issues_live_subtask_rule_id(self):
        self._write_family("complete", ["open"], "001_p.md")
        fields, _ = tasks.read_task(self.tasks_dir / "001_p.md")
        issues = tasks._closure_issues("001_p.md", fields, self.tasks_dir)
        self.assertEqual(
            [(level, rule) for level, rule, _ in issues],
            [("error", "parent-complete-live-subtask")],
        )

    def test_closure_issues_ignores_non_parents(self):
        self._write_family("open", ["complete"], "001_p.md")
        fields, _ = tasks.read_task(self.tasks_dir / "002_s2.md")
        self.assertEqual(
            tasks._closure_issues("002_s2.md", fields, self.tasks_dir),
            [],
        )


class TestCheck(ProjectFixture):
    """`check <id> [--closed]`: the read-only chain gate."""

    def setUp(self):
        super().setUp()
        self.tasks_dir = self.project / "tasks"
        self.tasks_dir.mkdir()

    def _write(self, name, fields, body=""):
        path = self.tasks_dir / name
        path.write_text(tasks.render_task(fields, body), encoding="utf-8")
        return path

    def _family(self, parent_state="open", sub_states=("open",)):
        """Parent 001 plus one subtask per state; checklist in sync."""
        lines = ["## Subtasks"]
        for index, state in enumerate(sub_states, start=2):
            name = f"{index:03d}_s{index}.md"
            box = "x" if state in tasks.TERMINAL_STATES else " "
            lines.append(f"- [{box}] {name} — T")
            fields = _valid_fields(
                type="subtask", state=state, parent="001_p.md"
            )
            if state == "invalid":
                fields["reason"] = "wrong premise"
            self._write(name, fields)
        body = "\n".join(lines) + "\n\n## Links\n"
        fields = _valid_fields(state=parent_state)
        if parent_state == "invalid":
            fields["reason"] = "superseded"
        self._write("001_p.md", fields, body)

    def _edit_body(self, name, old, new):
        """Hand-edit a task body (introducing drift the CLI won't)."""
        path = self.tasks_dir / name
        fields, body = tasks.read_task(path)
        self._write(name, fields, body.replace(old, new))

    def _snapshot(self):
        return {
            p.name: p.read_bytes()
            for p in sorted(self.tasks_dir.rglob("*"))
            if p.is_file()
        }

    def _check(self, *argv):
        return self.run_cli("check", *argv)

    def test_clean_chain_is_silent(self):
        self._family("open", ["open", "complete"])
        self.assertEqual(self._check("001"), (0, "", ""))
        self.assertEqual(self._check("002"), (0, "", ""))

    def test_drift_in_ancestor_names_file_and_sync_fix(self):
        self._family("open", ["open"])
        self._edit_body("001_p.md", "- [ ] 002_s2.md", "- [x] 002_s2.md")
        code, out, err = self._check("002")
        self.assertEqual((code, err), (2, ""))
        self.assertIn(
            "error: 001_p.md: '## Subtasks' checklist is stale "
            "(wrong tick: 002_s2.md)",
            out,
        )
        self.assertIn("fix: tasks.py sync-subtasks 001_p.md", out)

    def test_parent_not_closed_on_ancestor_has_set_state_fix(self):
        self._family("open", ["complete", "invalid"])
        code, out, _ = self._check("002")
        self.assertEqual(code, 2)
        self.assertIn(
            "error: 001_p.md: all subtasks are terminal but the task "
            "is still open — fix: tasks.py set-state 001_p.md complete",
            out,
        )

    def test_complete_parent_with_live_subtask_has_reopen_fix(self):
        self._family("complete", ["complete", "open"])
        code, out, _ = self._check("001")
        self.assertEqual(code, 2)
        self.assertIn(
            "error: 001_p.md: task is complete but has live subtasks: "
            "003_s3.md — fix: tasks.py set-state 001_p.md in-progress",
            out,
        )

    def test_closed_flag_rejects_open_target(self):
        self._family("open", ["open"])
        code, out, _ = self._check("001", "--closed")
        self.assertEqual(code, 2)
        self.assertIn("001_p.md: state 'open' is not terminal", out)
        self.assertIn("fix: tasks.py set-state 001_p.md complete", out)

    def test_closed_flag_accepts_terminal_targets(self):
        self._family("complete", ["complete"])
        self.assertEqual(self._check("001", "--closed"), (0, "", ""))
        self._family("invalid", ["invalid"])
        self.assertEqual(self._check("001", "--closed"), (0, "", ""))

    def test_unresolvable_id_is_usage_error(self):
        self._family()
        for argv in (("099",), ("099", "--closed")):
            with self.subTest(argv=argv):
                code, out, err = self._check(*argv)
                self.assertEqual((code, out), (1, ""))
                self.assertIn("tasks.py: error:", err)

    def test_missing_artifacts_dir_suggests_init(self):
        self.tasks_dir.rmdir()
        code, out, err = self._check("001")
        self.assertEqual((code, out), (1, ""))
        self.assertIn("init", err)

    def test_chain_from_subtask_walks_up_and_includes_siblings(self):
        self._family("open", ["complete", "open"])
        chain, issues = tasks._chain_files(
            self.tasks_dir, self.tasks_dir / "002_s2.md"
        )
        self.assertEqual(issues, [])
        self.assertEqual(
            [p.name for p in chain],
            ["001_p.md", "002_s2.md", "003_s3.md"],
        )
        self.assertEqual(self._check("002"), (0, "", ""))

    def test_parent_cycle_is_chain_broken(self):
        self._write("001_a.md", _valid_fields(parent="002_b.md"))
        self._write("002_b.md", _valid_fields(parent="001_a.md"))
        code, out, _ = self._check("001")
        self.assertEqual(code, 2)
        self.assertIn("parent link cycle at 001_a.md", out)

    def test_missing_parent_is_chain_broken(self):
        self._write(
            "002_s.md",
            _valid_fields(type="subtask", parent="009_gone.md"),
        )
        code, out, _ = self._check("002")
        self.assertEqual(code, 2)
        self.assertIn("002_s.md: parent file not found: 009_gone.md", out)
        self.assertNotIn("fix:", out)

    def test_unparseable_parent_is_chain_broken(self):
        (self.tasks_dir / "001_p.md").write_text(
            "not frontmatter\n", encoding="utf-8"
        )
        self._write(
            "002_s.md",
            _valid_fields(type="subtask", parent="001_p.md"),
        )
        code, out, _ = self._check("002")
        self.assertEqual(code, 2)
        self.assertIn("001_p.md: missing frontmatter", out)

    def test_unparseable_target_is_a_violation_not_a_usage_error(self):
        (self.tasks_dir / "001_p.md").write_text(
            "not frontmatter\n", encoding="utf-8"
        )
        code, out, _ = self._check("001", "--closed")
        self.assertEqual(code, 2)
        self.assertIn("001_p.md: missing frontmatter", out)

    def test_check_is_read_only(self):
        self._family("open", ["complete"])
        self._edit_body("001_p.md", "- [x] 002_s2.md", "- [ ] 002_s2.md")
        before = self._snapshot()
        code, out, _ = self._check("002")
        self.assertEqual(code, 2)
        self.assertIn("checklist is stale", out)
        self.assertIn("all subtasks are terminal", out)
        self.assertEqual(self._snapshot(), before)

    def test_violations_sorted_by_filename_then_rule(self):
        self._family("complete", ["open"])
        self._edit_body("001_p.md", "- [ ] 002_s2.md", "- [x] 002_s2.md")
        code, out, _ = self._check("002", "--closed")
        self.assertEqual(code, 2)
        self.assertEqual(
            out.strip().split("\n"),
            [
                "error: 001_p.md: task is complete but has live "
                "subtasks: 002_s2.md — fix: tasks.py set-state 001_p.md "
                "in-progress",
                "error: 001_p.md: '## Subtasks' checklist is stale "
                "(wrong tick: 002_s2.md); run `sync-subtasks` to rewrite "
                "it — fix: tasks.py sync-subtasks 001_p.md",
                "error: 002_s2.md: state 'open' is not terminal; "
                "--closed requires one of: complete, invalid — fix: "
                "tasks.py set-state 002_s2.md complete",
            ],
        )

    def test_help_documents_exit_codes(self):
        code, out, _ = self.run_cli("check", "-h")
        self.assertEqual(code, 0)
        self.assertIn("exit codes", out)
        self.assertIn("violations", out)


class TestJsonOutput(ProjectFixture):
    """`--json` on validate/check: stable machine-readable violations.

    The golden tests also pin the text formats byte-for-byte: the JSON
    refactor must not drift the prose output.
    """

    def setUp(self):
        super().setUp()
        self.tasks_dir = self.project / "tasks"
        self.tasks_dir.mkdir()

    def _write(self, name, fields, body=""):
        path = self.tasks_dir / name
        path.write_text(tasks.render_task(fields, body), encoding="utf-8")
        return path

    def _family(self, parent_state="open", sub_states=("open",)):
        """Parent 001 plus one subtask per state; checklist in sync."""
        lines = ["## Subtasks"]
        for index, state in enumerate(sub_states, start=2):
            name = f"{index:03d}_s{index}.md"
            box = "x" if state in tasks.TERMINAL_STATES else " "
            lines.append(f"- [{box}] {name} — T")
            fields = _valid_fields(
                type="subtask", state=state, parent="001_p.md"
            )
            if state == "invalid":
                fields["reason"] = "wrong premise"
            self._write(name, fields)
        body = "\n".join(lines) + "\n\n## Links\n"
        fields = _valid_fields(state=parent_state)
        if parent_state == "invalid":
            fields["reason"] = "superseded"
        self._write("001_p.md", fields, body)

    def _edit_body(self, name, old, new):
        """Hand-edit a task body (introducing drift the CLI won't)."""
        path = self.tasks_dir / name
        fields, body = tasks.read_task(path)
        self._write(name, fields, body.replace(old, new))

    def _dirty_corpus(self):
        """Fixed corpus hitting every validate rule plus one warning."""
        self._write(
            "001_p.md",
            _valid_fields(state="open"),
            body=(
                "## Subtasks\n"
                "- [x] 002_s2.md — T\n"
                "- [ ] 003_s3.md — T\n"
                "\n## Links\n"
            ),
        )
        for name in ("002_s2.md", "003_s3.md"):
            self._write(
                name,
                _valid_fields(
                    type="subtask", state="complete", parent="001_p.md"
                ),
            )
        self._write(
            "010_p2.md",
            _valid_fields(state="complete"),
            body="## Subtasks\n- [ ] 011_s11.md — T\n\n## Links\n",
        )
        self._write(
            "011_s11.md",
            _valid_fields(type="subtask", state="open", parent="010_p2.md"),
        )
        fields = _valid_fields()
        del fields["author"]
        self._write("020_x.md", fields)
        self._write("030_v.md", _valid_fields(state="invalid"))
        (self.tasks_dir / "notes.txt").write_text("x", encoding="utf-8")

    def _assert_modes_agree(self, subcommand, *argv):
        """Text and --json modes agree on violation count and exit code.

        Returns ``(exit code, records)`` for further assertions.
        """
        code_text, out_text, _ = self.run_cli(subcommand, *argv)
        code_json, out_json, _ = self.run_cli(subcommand, *argv, "--json")
        self.assertEqual(code_text, code_json)
        records = json.loads(out_json)
        lines = [line for line in out_text.splitlines() if line]
        self.assertEqual(len(lines), len(records))
        return code_text, records

    def test_validate_json_records_have_exactly_five_keys(self):
        self._dirty_corpus()
        code, out, _ = self.run_cli("validate", "--json")
        self.assertEqual(code, 2)
        records = json.loads(out)
        self.assertEqual(len(records), 6)
        for record in records:
            self.assertEqual(
                set(record),
                {"level", "file", "rule", "message", "fix"},
            )
            self.assertFalse(
                record["message"].startswith(f"{record['file']}: ")
            )
            self.assertIsNone(record["fix"])

    def test_clean_corpus_json_is_empty_array(self):
        self._family("open", ["open"])
        code, out, err = self.run_cli("validate", "--json")
        self.assertEqual((code, out, err), (0, "[]\n", ""))
        code, out, err = self.run_cli("check", "001", "--json")
        self.assertEqual((code, out, err), (0, "[]\n", ""))

    def test_json_flag_before_and_after_id(self):
        self._write("001_a.md", _valid_fields(state="invalid"))
        for argv in (("--json",), ("001", "--json"), ("--json", "001")):
            with self.subTest(argv=argv):
                code, out, _ = self.run_cli("validate", *argv)
                self.assertEqual(code, 0)
                self.assertEqual(len(json.loads(out)), 1)

    def test_warnings_appear_in_json(self):
        # Warning records keep rule 'schema'; level carries severity.
        self._write("001_a.md", _valid_fields(state="invalid"))
        code, out, _ = self.run_cli("validate", "--json")
        self.assertEqual(code, 0)
        self.assertEqual(
            json.loads(out),
            [
                {
                    "level": "warning",
                    "file": "001_a.md",
                    "rule": "schema",
                    "message": tasks.WARNING_INVALID_NO_REASON,
                    "fix": None,
                }
            ],
        )

    def test_validate_text_and_json_agree_on_every_rule(self):
        self._dirty_corpus()
        code, records = self._assert_modes_agree("validate")
        self.assertEqual(code, 2)
        self.assertEqual(
            sorted(record["rule"] for record in records),
            [
                "parent-complete-live-subtask",
                "parent-not-closed",
                "schema",
                "schema",
                "subtasks-drift",
                "unexpected-file",
            ],
        )
        self.assertEqual(
            sorted(record["level"] for record in records),
            ["error"] * 5 + ["warning"],
        )

    def test_check_agrees_on_subtasks_drift(self):
        self._family("open", ["open"])
        self._edit_body("001_p.md", "- [ ] 002_s2.md", "- [x] 002_s2.md")
        code, records = self._assert_modes_agree("check", "002")
        self.assertEqual(code, 2)
        self.assertEqual(
            [(r["file"], r["rule"], r["fix"]) for r in records],
            [
                (
                    "001_p.md",
                    "subtasks-drift",
                    "tasks.py sync-subtasks 001_p.md",
                )
            ],
        )
        self.assertTrue(records[0]["message"].startswith("'## Subtasks'"))

    def test_check_agrees_on_parent_not_closed(self):
        self._family("open", ["complete"])
        code, records = self._assert_modes_agree("check", "002")
        self.assertEqual(code, 2)
        self.assertEqual(
            [(r["rule"], r["fix"]) for r in records],
            [("parent-not-closed", "tasks.py set-state 001_p.md complete")],
        )

    def test_check_agrees_on_parent_complete_live_subtask(self):
        self._family("complete", ["open"])
        code, records = self._assert_modes_agree("check", "002")
        self.assertEqual(code, 2)
        self.assertEqual(
            [(r["rule"], r["fix"]) for r in records],
            [
                (
                    "parent-complete-live-subtask",
                    "tasks.py set-state 001_p.md in-progress",
                )
            ],
        )

    def test_check_agrees_on_target_not_terminal(self):
        self._family("open", ["open"])
        code, records = self._assert_modes_agree("check", "001", "--closed")
        self.assertEqual(code, 2)
        self.assertEqual(
            [(r["file"], r["rule"], r["fix"]) for r in records],
            [
                (
                    "001_p.md",
                    "target-not-terminal",
                    "tasks.py set-state 001_p.md complete",
                )
            ],
        )

    def test_check_agrees_on_chain_broken(self):
        self._write(
            "002_s.md",
            _valid_fields(type="subtask", parent="009_gone.md"),
        )
        code, records = self._assert_modes_agree("check", "002")
        self.assertEqual(code, 2)
        self.assertEqual(
            [(r["rule"], r["file"], r["fix"]) for r in records],
            [("chain-broken", "002_s.md", None)],
        )

    def test_validate_text_output_golden(self):
        self._dirty_corpus()
        code, out, err = self.run_cli("validate")
        self.assertEqual((code, err), (2, ""))
        self.assertEqual(
            out,
            "error: 001_p.md: '## Subtasks' checklist is stale "
            "(wrong tick: 003_s3.md); run `sync-subtasks` to rewrite "
            "it\n"
            "error: 001_p.md: all subtasks are terminal but the task "
            "is still open\n"
            "error: 010_p2.md: task is complete but has live subtasks: "
            "011_s11.md\n"
            "error: 020_x.md: missing required field 'author'\n"
            "warning: 030_v.md: state is 'invalid' but no reason "
            "given\n"
            "error: notes.txt: filename does not match NNN_slug.md\n",
        )

    def test_check_text_output_golden(self):
        self._family("complete", ["complete", "open"])
        self._edit_body("001_p.md", "- [x] 002_s2.md", "- [ ] 002_s2.md")
        code, out, err = self.run_cli("check", "003", "--closed")
        self.assertEqual((code, err), (2, ""))
        self.assertEqual(
            out,
            "error: 001_p.md: task is complete but has live subtasks: "
            "003_s3.md — fix: tasks.py set-state 001_p.md in-progress\n"
            "error: 001_p.md: '## Subtasks' checklist is stale "
            "(wrong tick: 002_s2.md); run `sync-subtasks` to rewrite "
            "it — fix: tasks.py sync-subtasks 001_p.md\n"
            "error: 003_s3.md: state 'open' is not terminal; "
            "--closed requires one of: complete, invalid — fix: "
            "tasks.py set-state 003_s3.md complete\n",
        )

    def test_help_marks_json_schema_stable(self):
        for subcommand in ("validate", "check"):
            with self.subTest(subcommand=subcommand):
                code, out, _ = self.run_cli(subcommand, "-h")
                self.assertEqual(code, 0)
                self.assertIn("--json", out)
                self.assertIn("stable", out)


class TestSubtasksChecklist(ProjectFixture):
    """The parent's `## Subtasks` list is generated by the CLI."""

    def setUp(self):
        super().setUp()
        self.run_cli("init", "--author", "Ada")
        self.run_cli("new", "task", "Alpha")
        self.run_cli("new", "task", "Beta")
        self.parent = self.project / "tasks" / "001_alpha.md"

    def _body(self, path=None):
        return tasks.read_task(path or self.parent)[1]

    def test_new_subtask_lists_itself_on_the_parent(self):
        code, _, err = self.run_cli(
            "new", "subtask", "Child", "--parent", "001"
        )
        self.assertEqual((code, err), (0, ""))
        self.assertIn(
            "## Subtasks\n- [ ] 003_child.md — Child\n", self._body()
        )

    def test_checklist_sits_before_links(self):
        self.run_cli("new", "subtask", "Child", "--parent", "001")
        body = self._body()
        self.assertLess(body.index("## Subtasks"), body.index("## Links"))

    def test_checklist_appended_without_a_links_section(self):
        fields, _ = tasks.read_task(self.parent)
        self.parent.write_text(
            tasks.render_task(fields, "# Alpha\n\n## Why\n"),
            encoding="utf-8",
        )
        self.run_cli("new", "subtask", "Child", "--parent", "001")
        body = self._body()
        self.assertIn("## Subtasks\n- [ ] 003_child.md — Child\n", body)
        self.assertLess(body.index("## Why"), body.index("## Subtasks"))

    def test_checklist_entries_are_in_number_order(self):
        self.run_cli("new", "subtask", "First", "--parent", "001")
        self.run_cli("new", "subtask", "Second", "--parent", "001")
        body = self._body()
        self.assertLess(
            body.index("003_first.md"), body.index("004_second.md")
        )

    def test_completing_subtask_ticks_the_box(self):
        self.run_cli("new", "subtask", "Child", "--parent", "001")
        self.run_cli("set-state", "003", "complete")
        self.assertIn("- [x] 003_child.md — Child", self._body())

    def test_reopening_subtask_clears_the_tick(self):
        self.run_cli("new", "subtask", "Child", "--parent", "001")
        self.run_cli("set-state", "003", "complete")
        self.run_cli("set-state", "003", "open")
        self.assertIn("- [ ] 003_child.md — Child", self._body())

    def test_invalid_subtask_ticks_the_box(self):
        self.run_cli("new", "subtask", "Child", "--parent", "001")
        self.run_cli(
            "set-state", "003", "invalid", "--reason", "wrong premise"
        )
        self.assertIn("- [x] 003_child.md — Child", self._body())

    def test_retitling_subtask_updates_the_parent_line(self):
        self.run_cli("new", "subtask", "Child", "--parent", "001")
        self.run_cli("set", "003", "title", "Renamed child")
        self.assertIn("- [ ] 003_child.md — Renamed child", self._body())

    def test_moving_subtask_moves_the_line(self):
        self.run_cli("new", "subtask", "Child", "--parent", "001")
        self.run_cli("set", "003", "parent", "002_beta.md")
        self.assertNotIn("## Subtasks", self._body())
        self.assertIn(
            "- [ ] 003_child.md — Child",
            self._body(self.project / "tasks" / "002_beta.md"),
        )

    def test_parent_updated_refreshed_by_a_new_subtask(self):
        fields, _ = tasks.read_task(self.parent)
        fields["updated"] = "2020-01-01"
        self.parent.write_text(
            tasks.render_task(fields, "# Alpha\n"), encoding="utf-8"
        )
        self.run_cli("new", "subtask", "Child", "--parent", "001")
        fields, _ = tasks.read_task(self.parent)
        today = datetime.date.today().isoformat()  # noqa: DTZ011
        self.assertEqual(fields["updated"], today)

    def test_parent_without_subtasks_has_no_section(self):
        self.run_cli("set-state", "001", "in-progress")
        self.assertNotIn("## Subtasks", self._body())

    def test_validate_is_clean_after_cli_writes(self):
        self.run_cli("new", "subtask", "Child", "--parent", "001")
        self.run_cli("new", "subtask", "Kid", "--parent", "001")
        self.run_cli("set-state", "003", "complete")
        code, out, err = self.run_cli("validate")
        self.assertEqual((code, out, err), (0, "", ""))

    def test_sync_subtasks_repairs_a_hand_edited_checklist(self):
        self.run_cli("new", "subtask", "Child", "--parent", "001")
        fields, body = tasks.read_task(self.parent)
        broken = body.replace("- [ ] 003_child.md — Child\n", "")
        self.parent.write_text(
            tasks.render_task(fields, broken), encoding="utf-8"
        )
        self.assertEqual(self.run_cli("validate")[0], 2)
        code, out, err = self.run_cli("sync-subtasks", "001")
        self.assertEqual((code, err), (0, ""))
        self.assertIn("001_alpha.md", out)
        self.assertEqual(self.run_cli("validate")[0], 0)

    def test_sync_subtasks_with_no_ids_covers_every_parent(self):
        self.run_cli("new", "subtask", "Child", "--parent", "001")
        self.run_cli("new", "subtask", "Other", "--parent", "002")
        code, out, err = self.run_cli("sync-subtasks")
        self.assertEqual((code, err), (0, ""))
        self.assertEqual(
            out.splitlines(),
            [
                "001_alpha.md: up to date",
                "002_beta.md: up to date",
            ],
        )
        self.assertEqual(self.run_cli("validate")[0], 0)

    def test_sync_subtasks_rejects_a_subtask_id(self):
        self.run_cli("new", "subtask", "Child", "--parent", "001")
        code, _, err = self.run_cli("sync-subtasks", "003")
        self.assertEqual(code, 1)
        self.assertIn("task or bug", err)

    def test_sync_subtasks_removes_a_stale_section(self):
        fields, _ = tasks.read_task(self.parent)
        body = "## Subtasks\n- [ ] 099_gone.md — Gone\n\n## Links\n"
        self.parent.write_text(
            tasks.render_task(fields, body), encoding="utf-8"
        )
        self.run_cli("sync-subtasks", "001")
        self.assertNotIn("## Subtasks", self._body())


class TestTerminalStateTicks(ProjectFixture):
    """Checklist rows tick on terminal states: complete and invalid."""

    def setUp(self):
        super().setUp()
        self.run_cli("init", "--author", "Ada")
        self.run_cli("new", "task", "Alpha")
        self.run_cli("new", "subtask", "Child", "--parent", "001")
        self.parent = self.project / "tasks" / "001_alpha.md"

    def _body(self):
        return tasks.read_task(self.parent)[1]

    def _set_invalid(self):
        self.run_cli(
            "set-state", "002", "invalid", "--reason", "wrong premise"
        )

    def _untick_row(self):
        fields, body = tasks.read_task(self.parent)
        self.parent.write_text(
            tasks.render_task(
                fields,
                body.replace("- [x] 002_child.md", "- [ ] 002_child.md"),
            ),
            encoding="utf-8",
        )

    def test_live_states_stay_unticked(self):
        for state in ("draft", "open", "in-progress"):
            with self.subTest(state=state):
                self.run_cli("set-state", "002", state)
                self.assertIn("- [ ] 002_child.md — Child", self._body())

    def test_terminal_states_are_ticked(self):
        for state in tasks.TERMINAL_STATES:
            with self.subTest(state=state):
                self.run_cli("set-state", "002", state)
                self.assertIn("- [x] 002_child.md — Child", self._body())
                self.run_cli("set-state", "002", "open")

    def test_invalidating_ticks_without_manual_sync(self):
        code, _, err = self.run_cli(
            "set-state", "002", "invalid", "--reason", "wrong premise"
        )
        self.assertEqual(code, 0)
        # The only subtask is now terminal, so set-state hints that the
        # still-open parent can be closed (F4).
        self.assertIn("is now fully closed", err)
        self.assertIn("- [x] 002_child.md — Child", self._body())
        # The subtask is now terminal but the parent is still open, so
        # validate flags the unclosed parent (F2) until it is closed.
        code, out, _ = self.run_cli("validate")
        self.assertEqual(code, 2)
        self.assertIn("all subtasks are terminal", out)
        self.run_cli("set-state", "001", "complete")
        self.assertEqual(self.run_cli("validate")[0], 0)

    def test_unticked_invalid_row_is_drift(self):
        self._set_invalid()
        self._untick_row()
        code, out, _ = self.run_cli("validate")
        self.assertEqual(code, 2)
        self.assertIn("wrong tick", out)
        self.assertIn("002_child.md", out)

    def test_ticked_live_subtask_is_drift(self):
        fields, body = tasks.read_task(self.parent)
        self.parent.write_text(
            tasks.render_task(
                fields,
                body.replace("- [ ] 002_child.md", "- [x] 002_child.md"),
            ),
            encoding="utf-8",
        )
        code, out, _ = self.run_cli("validate")
        self.assertEqual(code, 2)
        self.assertIn("wrong tick", out)

    def test_sync_subtasks_ticks_an_unticked_invalid_row(self):
        self._set_invalid()
        self._untick_row()
        self.assertEqual(self.run_cli("validate")[0], 2)
        code, _, err = self.run_cli("sync-subtasks", "001")
        self.assertEqual((code, err), (0, ""))
        self.assertIn("- [x] 002_child.md — Child", self._body())
        # The checklist is repaired; what remains is the F2 closure
        # violation (terminal subtask, open parent), cleared by closing.
        code, out, _ = self.run_cli("validate")
        self.assertEqual(code, 2)
        self.assertIn("all subtasks are terminal", out)
        self.run_cli("set-state", "001", "complete")
        self.assertEqual(self.run_cli("validate")[0], 0)


class TestLinks(ProjectFixture):
    def setUp(self):
        super().setUp()
        self.tasks_dir = self.project / "tasks"
        self.tasks_dir.mkdir()
        self._write(
            "001_a.md",
            "DEPENDS ON: 002_b.md, 003_c.md\n"
            "RELATED TO: 099_missing.md\n"
            "- DUPLICATES: 004_d.md\n",
        )
        self._write("002_b.md", "RELATED TO: 001_a.md\n")
        self._write("003_c.md")
        self._write("004_d.md", "depends on: 001_a.md\nDEPENDS ON 001_a.md\n")
        self._write("005_e.md")

    def _write(self, name, body=""):
        (self.tasks_dir / name).write_text(
            tasks.render_task(_valid_fields(), body), encoding="utf-8"
        )

    def test_outbound_and_inbound(self):
        code, out, err = self.run_cli("links", "001")
        self.assertEqual((code, err), (0, ""))
        self.assertIn("outbound:", out)
        self.assertIn("inbound:", out)
        self.assertIn("DEPENDS ON: 002_b.md", out)
        self.assertIn("DEPENDS ON: 003_c.md", out)
        self.assertIn("RELATED TO: 099_missing.md (dangling)", out)
        self.assertIn("DUPLICATES: 004_d.md", out)
        self.assertIn("002_b.md (RELATED TO)", out)

    def test_inbound_via_bullet_token(self):
        _, out, _ = self.run_cli("links", "003")
        self.assertIn("001_a.md (DEPENDS ON)", out)

    def test_task_with_no_links(self):
        _, out, _ = self.run_cli("links", "005")
        self.assertIn("outbound:\n  (none)", out)
        self.assertIn("inbound:\n  (none)", out)

    def test_token_match_is_exact(self):
        # 004's lowercase / colon-less lines must not be recognized.
        _, out, _ = self.run_cli("links", "004")
        self.assertIn("(none)", out)
        _, out, _ = self.run_cli("links", "001")
        self.assertNotIn("004_d.md (", out)

    def test_unknown_id_is_error(self):
        code, out, err = self.run_cli("links", "099")
        self.assertEqual(code, 1)
        self.assertEqual(out, "")
        self.assertIn("tasks.py: error:", err)

    def test_missing_dir_suggests_init(self):
        import shutil

        shutil.rmtree(self.tasks_dir)
        code, _, err = self.run_cli("links", "001")
        self.assertEqual(code, 1)
        self.assertIn("init", err)


class TestGrep(ProjectFixture):
    def _fake_rg(self, exit_code=0):
        """A stub `rg` on PATH that echoes its args and exits with a
        fixed code, so passthrough and exit-code propagation are testable
        without a real ripgrep install."""
        bin_dir = self.project / "bin"
        bin_dir.mkdir(exist_ok=True)
        # The stub logs its argv to a file: subprocess output goes to the
        # real fd 1, which redirect_stdout in run_cli cannot capture.
        self.rg_log = self.project / "rg.log"
        script = bin_dir / "rg"
        script.write_text(
            "#!/bin/sh\n"
            f"printf 'rg:%s\\n' \"$*\" >> {self.rg_log}\n"
            f"exit {exit_code}\n",
            encoding="utf-8",
        )
        script.chmod(0o755)
        return mock.patch.dict(os.environ, {"PATH": str(bin_dir)})

    def _rg_log_text(self):
        return self.rg_log.read_text(encoding="utf-8")

    def test_args_passed_through_verbatim(self):
        self.run_cli("init")
        with self._fake_rg(0):
            code, out, err = self.run_cli("grep", "-n", "pattern")
        self.assertEqual((code, out, err), (0, "", ""))
        logged = self._rg_log_text()
        self.assertIn("-n pattern", logged)
        self.assertIn(str(self.project / "tasks"), logged)

    def test_installed_entries_are_excluded(self):
        self.run_cli("init")
        with self._fake_rg(0):
            code, _, _ = self.run_cli("grep", "pattern")
        self.assertEqual(code, 0)
        logged = self._rg_log_text()
        for glob in ("!tasks.py", "!tasks.yaml", "!templates"):
            with self.subTest(glob=glob):
                self.assertIn(glob, logged)

    def test_option_like_args_are_not_eaten_by_argparse(self):
        self.run_cli("init")
        with self._fake_rg(0):
            code, out, _ = self.run_cli("grep", "--files-with-matches", "bug")
        self.assertEqual(code, 0)
        self.assertIn("--files-with-matches bug", self._rg_log_text())

    def test_exit_code_1_propagated(self):
        self.run_cli("init")
        with self._fake_rg(1):
            code, _, _ = self.run_cli("grep", "pattern")
        self.assertEqual(code, 1)

    def test_exit_code_2_propagated(self):
        self.run_cli("init")
        with self._fake_rg(2):
            code, _, _ = self.run_cli("grep", "--bad-flag")
        self.assertEqual(code, 2)

    def test_missing_rg_is_clear_error(self):
        self.run_cli("init")
        empty_bin = self.project / "empty-bin"
        empty_bin.mkdir()
        with mock.patch.dict(os.environ, {"PATH": str(empty_bin)}):
            code, out, err = self.run_cli("grep", "pattern")
        self.assertEqual(code, 1)
        self.assertEqual(out, "")
        self.assertIn("tasks.py: error:", err)
        self.assertIn("rg", err)

    def test_help_is_tasks_help_not_rg_help(self):
        code, out, _ = self.run_cli("grep", "-h")
        self.assertEqual(code, 0)
        self.assertIn("usage:", out)

    def test_missing_dir_suggests_init(self):
        empty_bin = self.project / "bin"
        empty_bin.mkdir()
        with mock.patch.dict(os.environ, {"PATH": str(empty_bin)}):
            code, out, err = self.run_cli("grep", "pattern")
        self.assertEqual(code, 1)
        self.assertEqual(out, "")
        self.assertIn("init", err)


if __name__ == "__main__":
    unittest.main()
