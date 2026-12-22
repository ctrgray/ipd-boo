"""Check local retention and portable launchers without executing pipeline code."""

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
from walkthroughs import detect_caller, new_walkthrough, prune_walkthroughs, write_launcher


class WalkthroughTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.skill = self.root / "skill ' $name"
        self.scratch = self.skill / ".scratch"
        self.helper = self.skill / "scripts" / "walkthroughs.py"
        self.helper.parent.mkdir(parents=True)
        shutil.copyfile(Path(__file__).resolve().parents[2] / "scripts" / "walkthroughs.py", self.helper)
        self.project = self.root / "project ' $value"
        self.project.mkdir()
        patcher = mock.patch("walkthroughs.SCRATCH_ROOT", self.scratch)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_new_command_recreates_local_scratch_and_bounds_unfinished_walkthroughs(self):
        folders = []
        for _ in range(5):
            result = self.command("new", "example")
            folder = Path(result.stdout.strip())
            self.assertEqual(folder.parent, self.scratch)
            self.assertTrue(folder.is_dir())
            folders.append(folder)
        self.assertEqual(set(self.scratch.iterdir()), set(folders[-3:]))
        self.assertFalse((self.scratch / ".archive").exists())
        shutil.rmtree(self.scratch)
        self.assertTrue(new_walkthrough().is_dir())
        with self.assertRaises(ValueError):
            new_walkthrough("../outside")

    def test_prune_deletes_whole_old_examples_including_formerly_pinned_ones(self):
        examples = [self.example(f"example-{n}", n) for n in range(5)]
        (examples[0] / ".pin").touch()
        (examples[0] / "nested").mkdir()
        (examples[0] / "nested" / "data.txt").write_text("temporary data")
        (examples[0] / "todos").mkdir()
        (examples[0] / "todos" / "run.md").write_text("- [ ] pending")
        deleted = prune_walkthroughs()
        self.assertEqual(set(deleted), set(examples[:2]))
        self.assertEqual(set(self.scratch.iterdir()), set(examples[2:]))
        self.assertFalse((self.scratch / ".archive").exists())
        self.assertEqual(prune_walkthroughs(), [])

    def test_driver_edits_count_as_recent_work(self):
        examples = [self.example(f"example-{n}", n) for n in range(4)]
        os.utime(examples[0] / "demo.py", (10, 10))
        self.assertEqual(prune_walkthroughs(), [examples[1]])
        self.assertTrue(examples[0].is_dir())

    def test_cleanup_leaves_unmanaged_folders_and_symlink_targets_untouched(self):
        for n in range(4):
            self.example(f"example-{n}", n)
        outside = self.root / "original"
        outside.mkdir()
        (outside / ".walkthrough").touch()
        (outside / "original.py").write_text("preserve me")
        (self.scratch / "alias").symlink_to(outside, target_is_directory=True)
        (self.scratch / "notes").mkdir()
        self.assertEqual([folder.name for folder in prune_walkthroughs()], ["example-0"])
        self.assertEqual((outside / "original.py").read_text(), "preserve me")
        self.assertTrue((self.scratch / "alias").is_symlink())
        self.assertTrue((self.scratch / "notes").is_dir())

    def test_symlinked_scratch_root_is_rejected(self):
        outside = self.root / "outside"
        outside.mkdir()
        self.scratch.symlink_to(outside, target_is_directory=True)
        with self.assertRaises(ValueError):
            new_walkthrough()
        self.assertEqual(list(outside.iterdir()), [])

    def test_existing_target_is_not_copied_executed_or_deleted(self):
        target = self.project / "original ' $value.py"
        source = "raise AssertionError('Preparation must not execute the target')\n"
        target.write_text(source)
        environment = self.recording_python()
        for name, breakpoint in (("entry", []), ("line", ["--break-at", "1"])):
            folder = new_walkthrough(name)
            (folder / "project_context.md").write_text("Synthetic context")
            result = self.command(
                "prepare",
                str(target),
                "--project-dir",
                str(self.project),
                "--existing",
                "--output-dir",
                str(folder),
                *breakpoint,
                "--script-arg=--name",
                "--script-arg=two words",
            )
            launcher = Path(result.stdout.strip())
            self.assertEqual(launcher, folder / "run.sh")
            self.assertEqual(list(folder.glob("*.py")), [])
            subprocess.run(["bash", "-n", str(launcher)], check=True)
            result = subprocess.run([str(launcher)], env=environment, check=True, capture_output=True, text=True)
            handoff = json.loads(result.stdout)
            self.assertNotIn("--start-at", handoff["argv"])
            self.assertEqual(handoff["argv"][-3:], [str(target), "--name", "two words"])
            self.assertEqual(handoff["cwd"], str(self.project))
            if breakpoint:
                self.assertEqual(handoff["argv"][2:4], breakpoint)
        for _ in range(3):
            new_walkthrough()
        self.assertFalse(folder.exists())
        self.assertEqual(target.read_text(), source)

    def test_existing_prepare_allocates_local_output_when_omitted(self):
        target = self.project / "original.py"
        target.write_text("raise AssertionError('Must not execute')\n")
        result = self.command("prepare", str(target), "--existing", "--project-dir", str(self.project))
        launcher = Path(result.stdout.strip())
        self.assertEqual(launcher.parent.parent, self.scratch)
        self.assertTrue(launcher.is_file())
        self.assertFalse((launcher.parent / "original.py").exists())

    def test_prepare_refreshes_old_walkthrough_and_never_prunes_its_returned_launcher(self):
        folders = [self.example(f"example-{n}", n) for n in range(4)]
        driver = folders[0] / "demo.py"
        driver.write_text("raise AssertionError('Must not execute')\n")
        os.utime(driver, (0, 0))
        result = self.command("prepare", str(driver), "--project-dir", str(self.project))
        launcher = Path(result.stdout.strip())
        self.assertEqual(launcher, folders[0] / "run.sh")
        self.assertTrue(launcher.is_file())
        self.assertFalse(folders[1].exists())
        self.assertEqual(len(list(self.scratch.iterdir())), 3)

    def test_prepare_rejects_external_output_without_cleaning_original_sources(self):
        target = self.project / "original.py"
        target.write_text("value = 1\n")
        for output in (self.project, self.root / "external-output"):
            with self.assertRaises(ValueError):
                write_launcher(target, self.project, existing=True, output_dir=output)
        with self.assertRaises(ValueError):
            write_launcher(target, self.project)
        self.assertEqual(target.read_text(), "value = 1\n")
        self.assertFalse((self.root / "external-output").exists())
        local = self.example("local", 1)
        with self.assertRaises(ValueError):
            write_launcher(local / "demo.py", self.project, existing=True)
        self.assertTrue((local / "demo.py").is_file())

    def test_whole_skill_can_move_and_launchers_keep_environment_and_option_order(self):
        example = new_walkthrough("example ' $name")
        driver = example / "driver ' $value.py"
        driver.write_text("raise AssertionError('Must not execute')\n")
        (example / "project_context.md").write_text("Synthetic context")
        write_launcher(driver, self.project, debugger_args=["--model", "synthetic-model"])
        debugger = self.skill / "terminal" / "debugger.py"
        debugger.parent.mkdir()
        debugger.write_text("# Synthetic stand-in; the recording interpreter must not execute this.\n")
        relocated = self.root / "moved skill ' $destination"
        self.skill.rename(relocated)
        folder = relocated / ".scratch" / example.name
        launcher = folder / "run.sh"
        subprocess.run(["bash", "-n", str(launcher)], check=True)
        result = subprocess.run(
            [str(launcher), "--check-debugger-skip"], cwd=self.root, env=self.recording_python(), check=True, capture_output=True, text=True
        )
        handoff = json.loads(result.stdout)
        self.assertEqual(handoff["cwd"], str(self.project))
        self.assertEqual(handoff["active"], "preserved")
        self.assertEqual(Path(handoff["argv"][1]).resolve(), relocated / "terminal" / "debugger.py")
        self.assertEqual(handoff["argv"][2:6], ["--model", "synthetic-model", "--start-at", "DEBUG_START"])
        self.assertEqual(handoff["argv"][-2:], ["--check-debugger-skip", str(folder / driver.name)])
        folder_index = handoff["argv"].index("--walkthrough-dir")
        self.assertEqual(handoff["argv"][folder_index + 1], str(folder))
        context_index = handoff["argv"].index("--project-context")
        self.assertEqual(handoff["argv"][context_index + 1], str(folder / "project_context.md"))

    def test_backend_is_baked_into_the_launcher_and_the_caller_is_detected(self):
        example = new_walkthrough("backend")
        driver = example / "demo.py"
        driver.write_text("# DEBUG_START\nvalue = 1\n")
        text = write_launcher(driver, self.project, backend="claude").read_text()
        self.assertIn("--backend claude", text)
        self.assertNotIn("--backend", write_launcher(driver, self.project).read_text())
        with self.assertRaises(ValueError):
            write_launcher(driver, self.project, backend="gemini")
        self.assertEqual(detect_caller({"CLAUDECODE": "1"}), "claude")
        self.assertEqual(detect_caller({"CODEX_THREAD_ID": "t"}), "codex")
        self.assertEqual(detect_caller({"PATH": "/usr/bin"}), "auto")

    def command(self, *arguments):
        # Keep the run independent of whichever agent happens to be running the tests.
        env = {name: value for name, value in os.environ.items() if name != "CLAUDECODE" and not name.startswith("CODEX_")}
        return subprocess.run([sys.executable, "-B", str(self.helper), *arguments], check=True, capture_output=True, text=True, env=env)

    def example(self, name, stamp):
        folder = self.scratch / name
        folder.mkdir(parents=True)
        for filename, text in ((".walkthrough", ""), ("demo.py", "# DEBUG_START\nvalue = 1\n")):
            path = folder / filename
            path.write_text(text)
            os.utime(path, (stamp, stamp))
        return folder

    def recording_python(self):
        executable = self.root / "python"
        executable.write_text(
            f"#!{sys.executable}\n"
            "import json, os, sys\n"
            "print(json.dumps({'argv': sys.argv[1:], 'cwd': os.getcwd(), 'active': os.environ['ACTIVE_ENV']}))\n"
        )
        executable.chmod(0o755)
        return dict(os.environ, PATH=str(self.root) + os.pathsep + os.environ.get("PATH", ""), ACTIVE_ENV="preserved")
