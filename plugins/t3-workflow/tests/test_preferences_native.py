"""Verify strategy preferences through the native Python API and isolated HOME."""
from contextlib import contextmanager
import json
import os
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch

from home_isolation import isolate_home
from platform_compat import ensure_private_dir
from policy import preferences


class NativePreferences(unittest.TestCase):
    def setUp(self):
        home = isolate_home(self, metrics=None)
        self.assertEqual(Path.home(), home)
        self.path = home / ".config" / "t3-workflow" / "strategy.json"
        self.assertNotIn("T3_WORKFLOW_METRICS", os.environ)

    def strategy_file(self):
        # Seed through the writer so the fixture has the same file permissions as saved preferences.
        preferences.save_preferences({}, scope="global",
                                     revision=preferences.read_preferences({})["revision"], metrics=True)
        if sys.platform == "win32":
            ensure_private_dir(self.path.parent, anchor=self.path.parent.parent, create=True)
        return self.path

    def test_launch_preferences_only_tolerate_the_metrics_field(self):
        path = self.strategy_file()
        valid = dict(v=1, metrics=True, global_layer=dict(tier="standard"), project={}, thread={}, task={})
        for metrics in ("yes", None, 1):
            path.write_text(json.dumps(dict(valid, metrics=metrics)))
            view = preferences.read_launch_preferences({})
            self.assertEqual((view["effective"]["tier"], view["metrics"]), ("standard", False))
            with self.assertRaises(ValueError):
                preferences.read_preferences({})
        for text in (json.dumps({k: v for k, v in valid.items() if k != "metrics"}), json.dumps(valid)):
            path.write_text(text)
            self.assertEqual(preferences.read_launch_preferences({})["effective"]["tier"], "standard")
        for broken in ("{", "[]", json.dumps(dict(valid, metrics="yes", global_layer=dict(tier="bogus"))),
                       json.dumps(dict(valid, metrics="yes", v=2))):
            path.write_text(broken)
            with self.assertRaises(ValueError):
                preferences.read_launch_preferences({})

    def test_preferences_isolation_conflicts_and_opt_in(self):
        keys = dict(project="e"*64, thread="a"*64, task="f"*64)
        read = preferences.read_preferences
        original = read(keys)
        self.assertFalse(preferences.metrics_enabled())
        for scope, tier in zip(preferences.SCOPES, ["deep", "critical", "standard", "auto"]):
            snapshot = preferences.save_preferences(keys, revision=read(keys)["revision"], scope=scope,
                                                    tier=tier, shadow=None, metrics=True if scope=="global" else None)
            self.assertEqual(snapshot["effective"]["tier"], tier)
        self.assertTrue(snapshot["effective"]["shadow"])
        self.assertTrue(preferences.metrics_enabled())
        self.assertEqual(read(dict(keys, task="0"*64))["effective"]["tier"], "standard")
        self.assertEqual(read(dict(project=keys["project"]))["effective"]["tier"], "critical")
        self.assertEqual(read({})["effective"]["tier"], "deep")
        with self.assertRaisesRegex(ValueError, "changed"):
            preferences.save_preferences(keys, revision=original["revision"], scope="task", tier="direct",
                                         shadow=True, metrics=False)
        with patch.dict(os.environ, T3_WORKFLOW_METRICS="0"):
            self.assertFalse(preferences.metrics_enabled())
        self.path.write_text('{"v":2}')
        self.assertFalse(preferences.metrics_enabled())
        with self.assertRaises(ValueError):
            read(keys)

    def test_preferences_tolerate_and_preserve_unknown_keys(self):
        keys = dict(project="e"*64, thread="a"*64, task="f"*64)
        other_project = "b"*64
        path = self.strategy_file()
        initial = {
            "v": 1,
            "metrics": True,
            "futureTop": {"note": "keep"},
            "global_layer": {"tier": "auto", "shadow": True, "futureFlag": "enabled"},
            "project": {
                keys["project"]: {"futureFlag": "custom", "futureNote": "keep me"},
                other_project: {"futureFlag": "other"},
            },
            "thread": {},
            "task": {},
        }
        path.write_text(json.dumps(initial))

        # Read ignores unknown keys without failing and keeps effective/layers clean.
        view = preferences.read_preferences(keys)
        self.assertEqual(view["effective"], {
            "tier": "auto", "shadow": True, "uiDesign": "dual-model", "uiDesignPrompt": ""
        })
        self.assertEqual(view["layers"]["global"], {"tier": "auto", "shadow": True})
        self.assertEqual(view["layers"]["project"], {})
        self.assertTrue(preferences.metrics_enabled())

        # Saving known fields preserves unknown keys in the same layer, other scopes, and top level.
        updated = preferences.save_preferences(
            keys, revision=view["revision"], scope="project", tier="deep", shadow=None, metrics=None,
            ui_design="external-handoff",
        )
        self.assertEqual(updated["effective"], {
            "tier": "deep", "shadow": True, "uiDesign": "external-handoff", "uiDesignPrompt": ""
        })
        self.assertEqual(updated["layers"]["project"], {"tier": "deep", "uiDesign": "external-handoff"})
        on_disk = json.loads(path.read_text())
        self.assertEqual(on_disk["futureTop"], {"note": "keep"})
        self.assertEqual(on_disk["global_layer"]["futureFlag"], "enabled")
        self.assertEqual(on_disk["project"][keys["project"]], {
            "futureFlag": "custom",
            "futureNote": "keep me",
            "tier": "deep",
            "uiDesign": "external-handoff",
        })
        self.assertEqual(on_disk["project"][other_project], {"futureFlag": "other"})

        # Clearing known fields on a scoped layer keeps the entry when unknown keys remain.
        cleared = preferences.save_preferences(
            keys, revision=updated["revision"], scope="project",
            tier=None, shadow=None, metrics=None, ui_design=None, ui_design_prompt=None,
        )
        self.assertEqual(cleared["layers"]["project"], {})
        on_disk = json.loads(path.read_text())
        self.assertEqual(on_disk["project"][keys["project"]], {
            "futureFlag": "custom",
            "futureNote": "keep me",
        })

        # Saving global_layer preserves its unknown keys too.
        g_saved = preferences.save_preferences(
            keys, revision=cleared["revision"], scope="global", tier="standard", shadow=False, metrics=False
        )
        self.assertEqual(g_saved["effective"], {
            "tier": "standard", "shadow": False, "uiDesign": "dual-model", "uiDesignPrompt": ""
        })
        on_disk = json.loads(path.read_text())
        self.assertEqual(on_disk["global_layer"], {
            "futureFlag": "enabled",
            "tier": "standard",
            "shadow": False,
        })

        # Clearing a layer with NO unknown keys still removes the empty scope entry.
        t_saved = preferences.save_preferences(
            keys, revision=g_saved["revision"], scope="task", tier="deep", shadow=None, metrics=None
        )
        t_cleared = preferences.save_preferences(
            keys, revision=t_saved["revision"], scope="task", tier=None, shadow=None, metrics=None
        )
        self.assertNotIn(keys["task"], json.loads(path.read_text())["task"])

        # Concurrent external change to an unknown key still invalidates revision.
        mutated = json.loads(path.read_text())
        mutated["project"][keys["project"]]["futureNote"] = "edited elsewhere"
        path.write_text(json.dumps(mutated))
        with self.assertRaisesRegex(ValueError, "changed"):
            preferences.save_preferences(
                keys, revision=t_cleared["revision"], scope="project", tier="deep", shadow=None, metrics=None
            )

        # Known keys remain strictly validated even when unknown keys are present.
        bad_tier = json.loads(path.read_text())
        bad_tier["project"][keys["project"]]["tier"] = "bogus"
        path.write_text(json.dumps(bad_tier))
        with self.assertRaisesRegex(ValueError, "invalid workflow strategy"):
            preferences.read_preferences(keys)

        bad_shadow = json.loads(path.read_text())
        bad_shadow["project"][keys["project"]]["tier"] = "deep"
        bad_shadow["project"][keys["project"]]["shadow"] = "yes"
        path.write_text(json.dumps(bad_shadow))
        with self.assertRaisesRegex(ValueError, "invalid shadow toggle"):
            preferences.read_preferences(keys)

    def test_ui_design_mode_and_prompt_inheritance_and_validation(self):
        keys = dict(project="e"*64, thread="a"*64, task="f"*64)
        read = preferences.read_preferences
        save = preferences.save_preferences
        initial = read(keys)
        self.assertEqual(initial["effective"]["uiDesign"], "dual-model")
        self.assertEqual(initial["effective"]["uiDesignPrompt"], "")

        # Save tier first, then update uiDesign independently without clobbering tier/shadow.
        s1 = save(keys, revision=initial["revision"], scope="global", tier="deep", shadow=True, metrics=True)
        s2 = save(keys, revision=s1["revision"], scope="global",
                  ui_design="external-handoff", ui_design_prompt="  Use Claude Desktop\r\nwith HIG  ")
        self.assertEqual(s2["effective"]["tier"], "deep")
        self.assertTrue(s2["effective"]["shadow"])
        self.assertEqual(s2["effective"]["uiDesign"], "external-handoff")
        self.assertEqual(s2["effective"]["uiDesignPrompt"], "Use Claude Desktop\nwith HIG")
        self.assertTrue(s2["metrics"])

        # Updating tier/shadow without passing ui_design preserves saved uiDesign & uiDesignPrompt.
        s3 = save(keys, revision=s2["revision"], scope="global", tier="standard", shadow=False, metrics=None)
        self.assertEqual(s3["effective"]["tier"], "standard")
        self.assertEqual(s3["effective"]["uiDesign"], "external-handoff")
        self.assertEqual(s3["effective"]["uiDesignPrompt"], "Use Claude Desktop\nwith HIG")

        # Child scope overrides mode and can explicitly clear an inherited prompt or reset to inherit.
        s4 = save(keys, revision=s3["revision"], scope="project", ui_design="dual-model", ui_design_prompt="")
        self.assertEqual(s4["effective"]["uiDesign"], "dual-model")
        self.assertEqual(s4["effective"]["uiDesignPrompt"], "")
        self.assertIn("uiDesignPrompt", s4["layers"]["project"])
        s5 = save(keys, revision=s4["revision"], scope="project", ui_design=None, ui_design_prompt=None)
        self.assertEqual(s5["effective"]["uiDesign"], "external-handoff")
        self.assertEqual(s5["effective"]["uiDesignPrompt"], "Use Claude Desktop\nwith HIG")
        self.assertEqual(s5["layers"]["project"], {})

        # Copy unbound thread layer into group thread key when absent.
        save(keys, revision=s5["revision"], scope="thread",
             ui_design="dual-model", ui_design_prompt="Thread note")
        new_thread = "b" * 64
        self.assertTrue(preferences.copy_scope_layer_if_absent("thread", keys["thread"], new_thread))
        self.assertFalse(preferences.copy_scope_layer_if_absent("thread", keys["thread"], new_thread))
        copied = read(dict(keys, thread=new_thread, task=""))
        self.assertEqual(copied["effective"]["uiDesign"], "dual-model")
        self.assertEqual(copied["effective"]["uiDesignPrompt"], "Thread note")

        # Validation rejects invalid mode, over-length prompt and control characters.
        cur_rev = read(keys)["revision"]
        with self.assertRaisesRegex(ValueError, "ui design mode"):
            save(keys, revision=cur_rev, scope="project", ui_design="single-model")
        with self.assertRaisesRegex(ValueError, "exceeds"):
            save(keys, revision=cur_rev, scope="project", ui_design_prompt="x" * 1001)
        with self.assertRaisesRegex(ValueError, "control character"):
            save(keys, revision=cur_rev, scope="project", ui_design_prompt="bad\x07bell")
    def _write_strategy(self, keys, **changes):
        data = dict(v=1, metrics=False, global_layer={}, project={}, thread={keys["thread"]: {"tier": "deep"}}, task={})
        path = self.strategy_file()
        path.write_text(json.dumps(dict(data, **changes)))
        return path

    def test_inheritance_skips_invalid_preferences_that_explicit_access_rejects(self):
        keys = dict(project="e"*64, thread="a"*64, task="f"*64)
        path = self._write_strategy(keys)
        revision = preferences.read_preferences(keys)["revision"]
        valid = path.read_bytes()
        payloads = {
            "string metrics": valid.replace(b"false", b'"yes"'),
            "null metrics": valid.replace(b"false", b"null"),
            "integer metrics": valid.replace(b"false", b"1"),
            "missing keys": b'{"v":2}',
            "invalid layer": valid.replace(b"deep", b"unknown"),
            "invalid map": valid.replace(b'"project": {}', b'"project": []'),
            "truncated JSON": valid[:-1],
            "empty file": b"",
            "not UTF-8": b"\xff\xfe\xfa",
            "nested too deeply": b"[" * 200_000,
            "lone surrogate": valid.replace(b'deep"', b'deep", "note": "\\ud800"'),
            "number out of range": valid.replace(b'deep"', b'deep", "note": 1e999'),
        }
        for name, raw in payloads.items():
            with self.subTest(name):
                self.assertNotEqual(raw, valid)
                path.write_bytes(raw)
                self.assertFalse(preferences.copy_scope_layer_if_absent("thread", keys["thread"], "b"*64))
                with self.assertRaises((ValueError, RecursionError)):
                    preferences.read_preferences(keys)
                with self.assertRaises((ValueError, RecursionError)):
                    preferences.save_preferences(keys, revision=revision, scope="global", metrics=False)
                self.assertEqual(path.read_bytes(), raw)
                self.assertEqual({p.name for p in path.parent.iterdir()}, {"strategy.json", "strategy.lock"})

    def test_inheritance_rejects_unsafe_paths_even_with_invalid_content(self):
        keys = dict(thread="a" * 64)
        strategy = self._write_strategy(keys)
        original = preferences.locked_strategy
        target = Path.home() / "elsewhere.json"

        def make_alias(alias, dest, *, is_dir=False):
            try:
                alias.symlink_to(dest, target_is_directory=is_dir)
                return lambda: alias.unlink()
            except OSError as exc:
                if sys.platform != "win32" or getattr(exc, "winerror", None) != 1314:
                    raise
                junction_target = dest if is_dir else dest.parent
                subprocess.run(
                    ["cmd.exe", "/d", "/c", "mklink", "/J", str(alias), str(junction_target)],
                    check=True,
                    capture_output=True,
                    timeout=10,
                )
                return lambda: alias.rmdir()

        def copy():
            return preferences.copy_scope_layer_if_absent("thread", keys["thread"], "b" * 64)

        for metrics in (False, "yes"):
            with self.subTest(metrics=metrics):
                self._write_strategy(keys, metrics=metrics)
                raw = strategy.read_bytes()
                strategy.rename(target)
                remove_alias = make_alias(strategy, target, is_dir=False)
                try:
                    with self.assertRaisesRegex(ValueError, "unsafe strategy path"):
                        copy()
                finally:
                    remove_alias()
                    target.rename(strategy)

                @contextmanager
                def replace_after_lock(*args, **kwargs):
                    with original(*args, **kwargs) as path:
                        strategy.rename(target)
                        cleanup = make_alias(strategy, target, is_dir=False)
                        try:
                            yield path
                        finally:
                            cleanup()
                            target.rename(strategy)

                with patch.object(preferences, "locked_strategy", replace_after_lock):
                    with self.assertRaisesRegex(ValueError, "unsafe strategy path"):
                        copy()
                self.assertEqual(strategy.read_bytes(), raw)

                lock = strategy.with_suffix(".lock")
                lock.rename(lock.with_suffix(".saved"))
                remove_lock_alias = make_alias(lock, target, is_dir=False)
                try:
                    with self.assertRaises((ValueError, OSError)):
                        copy()
                finally:
                    remove_lock_alias()
                    lock.with_suffix(".saved").rename(lock)

                real = strategy.parent.with_name("real")
                strategy.parent.rename(real)
                remove_dir_alias = make_alias(strategy.parent, real, is_dir=True)
                try:
                    with self.assertRaisesRegex(ValueError, "unsafe strategy path"):
                        copy()
                    self.assertEqual((real / strategy.name).read_bytes(), raw)
                finally:
                    remove_dir_alias()
                    real.rename(strategy.parent)
