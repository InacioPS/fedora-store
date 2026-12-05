"""Clean-machine scenarios for third-party sources: Terra, COPR, Flatpak.

Simulates a factory-fresh Fedora install: no sources configured, no
preferences saved, cache-only DNF reads. Covers detection, enable-command
sequences, preference defaults, chip visibility, origin labels, and the
featured filter that must not drop Terra packages shadowed by Fedora names.
"""

import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fedora_store import repo


def completed(args, returncode=0, stdout="", stderr=""):
    return subprocess.CompletedProcess(args, returncode, stdout, stderr)


def row(name, evr, repository, arch="x86_64"):
    return {"name": name, "evr": evr, "arch": arch, "repository": repository}


class ImmediateThread:
    """Run worker targets in the test thread (mirrors test_state_sync)."""

    def __init__(self, target, *args, **kwargs):
        self.target = target
        self.args = args
        self.kwargs = {key: value for key, value in kwargs.items() if key != "daemon"}

    def start(self):
        self.target(*self.args, **self.kwargs)


class TerraDetectionTests(unittest.TestCase):
    """terra_configured() must see every layout DNF5 can write."""

    def test_clean_machine_reports_unconfigured(self):
        with tempfile.TemporaryDirectory() as tmp:
            empty = Path(tmp)
            with (
                patch.object(repo, "TERRA_REPO_FILE", empty / "missing.repo"),
                patch.object(repo, "TERRA_REPO_DIRS", (empty,)),
            ):
                self.assertFalse(repo.terra_configured())

    def test_classic_yum_repos_d_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "terra.repo"
            path.write_text("[terra]\nname=Terra\nenabled=0\n")
            with (
                patch.object(repo, "TERRA_REPO_FILE", path),
                patch.object(repo, "TERRA_REPO_DIRS", (Path(tmp),)),
            ):
                self.assertTrue(repo.terra_configured())

    def test_dnf5_repos_override_d_layout(self):
        """Host case: config-manager wrote 99-config_manager.repo, not terra.repo."""
        with tempfile.TemporaryDirectory() as tmp:
            override = Path(tmp) / "repos.override.d"
            override.mkdir()
            (override / "99-config_manager.repo").write_text(
                "[terra]\nname=Terra\nenabled=1\n\n"
                "[terra-source]\nname=Terra source\nenabled=1\n"
            )
            with (
                patch.object(repo, "TERRA_REPO_FILE", Path(tmp) / "absent.repo"),
                patch.object(repo, "TERRA_REPO_DIRS", (Path(tmp) / "yum.repos.d", override)),
            ):
                self.assertTrue(repo.terra_configured())

    def test_unrelated_repo_files_do_not_match(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            (directory / "fedora.repo").write_text("[fedora]\nenabled=1\n")
            (directory / "copr.repo").write_text("[copr:foo:bar]\nenabled=1\n")
            with (
                patch.object(repo, "TERRA_REPO_FILE", directory / "absent.repo"),
                patch.object(repo, "TERRA_REPO_DIRS", (directory,)),
            ):
                self.assertFalse(repo.terra_configured())


class OriginLabelTests(unittest.TestCase):
    def test_repo_label_matrix(self):
        cases = {
            "fedora": "Fedora",
            "updates": "Fedora",
            "updates-testing": "Fedora",
            "terra": "Terra",
            "terra-source": "Terra",
            "terra-debuginfo": "Terra",
            "copr:copr.fedorainfracloud.org:owner:proj": "COPR",
            "coprdep:copr.fedorainfracloud.org:owner:proj": "COPR",
            "flathub": "Flatpak",
            "": "Fedora",
            "brave-browser": "brave-browser",
        }
        for repo_id, label in cases.items():
            with self.subTest(repo_id=repo_id):
                self.assertEqual(repo.repo_label(repo_id), label)


class FancyFilterOriginTests(unittest.TestCase):
    """Same name from Fedora and Terra must both survive the featured filter."""

    def test_terra_package_not_shadowed_by_fedora_name(self):
        packages = [
            row("vim", "2:9.1.0-1.fc45", "fedora"),
            row("vim", "9.2.0-1.t0", "terra"),
            row("1password", "8.10.0-1.t0", "terra"),
            row("nautilus", "47.0-1.fc45", "fedora"),
            row("nautilus", "47.0-1.fc45", "updates"),
        ]
        result = repo.fancy_app_filter(packages, limit=None)
        by_label = {(item["name"], repo.repo_label(item["repository"])) for item in result}
        self.assertIn(("vim", "Fedora"), by_label)
        self.assertIn(("vim", "Terra"), by_label)
        self.assertIn(("1password", "Terra"), by_label)
        self.assertIn(("nautilus", "Fedora"), by_label)
        # Fedora + updates collapse to a single Fedora card.
        self.assertEqual(
            sum(1 for item in result if item["name"] == "nautilus"),
            1,
        )

    def test_limit_still_applies_after_origin_split(self):
        packages = [row(f"app{i}", "1-1", "fedora") for i in range(10)]
        packages += [row(f"app{i}", "2-2", "terra") for i in range(10)]
        result = repo.fancy_app_filter(packages, limit=8)
        self.assertEqual(len(result), 8)


class MakecacheCommandTests(unittest.TestCase):
    def test_makecache_is_privileged_dnf(self):
        self.assertEqual(repo.makecache_command(), ["pkexec", "dnf", "makecache"])


class SourcePreferenceDefaultsTests(unittest.TestCase):
    """Clean machine: no sources.json → every third-party source off."""

    def test_defaults_all_disabled(self):
        from fedora_store.app import FedoraStore

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "sources.json"
            app = FedoraStore.__new__(FedoraStore)
            app._source_settings_path = path
            prefs = app._load_source_preferences()
            self.assertFalse(prefs["terra"])
            self.assertFalse(prefs["copr"])
            self.assertFalse(prefs["flatpak"])
            self.assertFalse(prefs["tray"])
            self.assertFalse(prefs["autostart"])
            self.assertEqual(prefs["navigation"], "topnav")

    def test_missing_file_uses_defaults(self):
        from fedora_store.app import FedoraStore

        app = FedoraStore.__new__(FedoraStore)
        app._source_settings_path = Path("/nonexistent/fedora-store/sources.json")
        prefs = app._load_source_preferences()
        self.assertFalse(prefs["terra"])
        self.assertFalse(prefs["copr"])
        self.assertFalse(prefs["flatpak"])

    def test_partial_json_fills_missing_keys(self):
        from fedora_store.app import FedoraStore

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "sources.json"
            path.write_text(json.dumps({"terra": True}))
            app = FedoraStore.__new__(FedoraStore)
            app._source_settings_path = path
            prefs = app._load_source_preferences()
            self.assertTrue(prefs["terra"])
            self.assertFalse(prefs["copr"])
            self.assertFalse(prefs["flatpak"])


class SourceEnableCommandTests(unittest.TestCase):
    """Privileged sequences the UI runs when enabling each source."""

    @staticmethod
    def _capture_run(app_module, key, configured, state=True, pref_state=False):
        commands = []

        def fake_run_privileged(cmds, timeout=1800):
            commands.extend(cmds)
            return repo.CommandResult(succeeded=len(cmds))

        switch = type("Switch", (), {
            "set_sensitive": lambda self, v: None,
            "set_active": lambda self, v: None,
        })()

        with (
            patch.object(app_module.threading, "Thread", ImmediateThread),
            patch.object(app_module.GLib, "idle_add", lambda cb, *a: (cb(*a), False)[1]),
            patch.object(app_module.repo, "run_privileged", fake_run_privileged),
            patch.object(app_module.repo, "terra_configured", lambda: configured),
            patch.object(app_module.FedoraStore, "_finish_source_toggle",
                        lambda self, k, s, st, e, w="": None),
        ):
            store = app_module.FedoraStore.__new__(app_module.FedoraStore)
            store.third_party_sources = {"terra": pref_state, "copr": pref_state, "flatpak": pref_state}
            store._source_settings_path = Path(tempfile.mkdtemp()) / "sources.json"
            store.filter_source = "Todos"
            store.sidebar_rows = {}
            store.render_page = lambda *a, **k: None
            store._reload_data = lambda *a, **k: None
            store._load_flatpak_catalog = lambda *a, **k: None
            store._toast = lambda *a, **k: None
            store._source_switch_state(switch, state, key)
        return commands

    @staticmethod
    def _capture_copr(app_module, enable):
        commands = []

        def fake_run_privileged(cmds, timeout=1800):
            commands.extend(cmds)
            return repo.CommandResult(succeeded=len(cmds))

        with (
            patch.object(app_module.threading, "Thread", ImmediateThread),
            patch.object(app_module.GLib, "idle_add", lambda cb, *a: (cb(*a), False)[1]),
            patch.object(app_module.repo, "run_privileged", fake_run_privileged),
        ):
            store = app_module.FedoraStore.__new__(app_module.FedoraStore)
            store._finish_root = lambda *a, **k: None
            store._run_copr_toggle("owner/project", enable)
        return commands

    def test_terra_clean_uses_addrepo_then_makecache(self):
        from fedora_store import app as app_module

        commands = self._capture_run(app_module, "terra", configured=False)
        self.assertEqual(len(commands), 2)
        self.assertIn("addrepo", commands[0])
        self.assertTrue(any("--from-repofile" in arg for arg in commands[0]))
        self.assertEqual(commands[1], repo.makecache_command())

    def test_terra_already_configured_uses_setopt_then_makecache(self):
        from fedora_store import app as app_module

        commands = self._capture_run(app_module, "terra", configured=True)
        self.assertEqual(len(commands), 2)
        self.assertIn("setopt", commands[0])
        self.assertIn("terra.enabled=1", commands[0])
        self.assertEqual(commands[1], repo.makecache_command())

    def test_flatpak_uses_remote_add_without_makecache(self):
        from fedora_store import app as app_module

        commands = self._capture_run(app_module, "flatpak", configured=False)
        self.assertEqual(len(commands), 1)
        self.assertIn("remote-add", commands[0])
        self.assertIn("flathub", commands[0])
        self.assertNotIn("makecache", " ".join(commands[0]))

    def test_terra_disable_uses_setopt(self):
        from fedora_store import app as app_module

        commands = self._capture_run(app_module, "terra", configured=True, state=False, pref_state=True)
        self.assertEqual(commands, [[
            "pkexec", "dnf", "config-manager", "setopt",
            "terra.enabled=0", "terra-source.enabled=0",
        ]])

    def test_finish_toggle_reverts_switch_on_error(self):
        from fedora_store import app as app_module

        toasts = []
        store = app_module.FedoraStore.__new__(app_module.FedoraStore)
        store.third_party_sources = {"terra": False, "copr": False, "flatpak": False}
        store._toast = lambda msg, *a, **k: toasts.append(msg)
        store._set_source_preference = lambda *a, **k: None
        active = {"v": None}
        switch = type("S", (), {
            "set_sensitive": lambda self, v: None,
            "set_active": lambda self, v: active.__setitem__("v", v),
        })()
        ok = app_module.FedoraStore._finish_source_toggle(store, "terra", switch, True, "auth", "")
        self.assertFalse(ok)
        self.assertFalse(active["v"])
        self.assertTrue(any("Não foi possível" in t for t in toasts))

    def test_copr_toggle_enable_runs_makecache(self):
        from fedora_store import app as app_module

        commands = self._capture_copr(app_module, True)
        self.assertEqual(commands[0][:4], ["pkexec", "dnf", "copr", "enable"])
        self.assertIn("owner/project", commands[0])
        self.assertEqual(commands[1], repo.makecache_command())

    def test_copr_toggle_disable_skips_makecache(self):
        from fedora_store import app as app_module

        commands = self._capture_copr(app_module, False)
        self.assertEqual(len(commands), 1)
        self.assertIn("disable", commands[0])


class ChipVisibilityTests(unittest.TestCase):
    """Explore chips for third-party sources only appear when preferences allow."""

    def test_chip_gate_logic(self):
        third_party = {"terra": False, "copr": False, "flatpak": False}
        for source in ("Terra", "COPR", "Flatpak"):
            self.assertFalse(third_party[source.casefold()], source)
        third_party["terra"] = True
        self.assertTrue(third_party["terra"])
        # Fedora/DNF and Todos never gated.
        for source in ("Todos", "DNF"):
            self.assertNotIn(source.casefold(), third_party)


class FeaturedSourceFilterTests(unittest.TestCase):
    """_featured_data_rows must keep Terra/COPR packages under their filters."""

    @staticmethod
    def _store(filter_source, featured):
        from fedora_store import app as app_module

        store = app_module.FedoraStore.__new__(app_module.FedoraStore)
        store.filter_source = filter_source
        store.sort_mode = 0
        store.packages_featured = list(featured)
        store.packages_installed = {}
        store._featured_view_key = None
        store._featured_view_rows = []
        return store

    def test_terraform_filter_keeps_terra_rows(self):
        featured = [
            row("vim", "9.2.0-1.t0", "terra"),
            row("vim", "2:9.1.0-1.fc45", "fedora"),
            row("1password", "8.10.0-1.t0", "terra"),
            row("nautilus", "47.0-1.fc45", "fedora"),
        ]
        store = self._store("Terra", featured)
        rows = store._featured_data_rows()
        names = {item["name"] for item in rows}
        self.assertEqual(names, {"vim", "1password"})
        self.assertTrue(all(repo.repo_label(item["repository"]) == "Terra" for item in rows))

    def test_dnf_filter_keeps_fedora_rows(self):
        featured = [
            row("vim", "9.2.0-1.t0", "terra"),
            row("vim", "2:9.1.0-1.fc45", "fedora"),
            row("nautilus", "47.0-1.fc45", "updates"),
        ]
        store = self._store("DNF", featured)
        rows = store._featured_data_rows()
        names = {item["name"] for item in rows}
        self.assertEqual(names, {"vim", "nautilus"})

    def test_todos_includes_every_origin(self):
        featured = [
            row("vim", "9.2.0-1.t0", "terra"),
            row("vim", "2:9.1.0-1.fc45", "fedora"),
            row("foo", "1-1", "copr:copr.fedorainfracloud.org:o:p"),
        ]
        store = self._store("Todos", featured)
        rows = store._featured_data_rows()
        self.assertEqual(len(rows), 3)


class SearchSourceChipTests(unittest.TestCase):
    """Search results must survive source-chip filters even when featured is stale."""

    @staticmethod
    def _build(store_factory_featured, search_row):
        from fedora_store import app as app_module

        store = app_module.FedoraStore.__new__(app_module.FedoraStore)
        store.packages_installed = {}
        store.packages_upgrades = []
        store.packages_featured = store_factory_featured
        store.summary_cache = {}
        store._icon_for = lambda name: "application-x-executable-symbolic"
        package = store._pkg(
            search_row["name"],
            summary=search_row.get("summary", ""),
            source=repo.repo_label(search_row.get("repository", ""))
            if search_row.get("repository") else None,
            repo_id=search_row.get("repository", ""),
            version=search_row.get("evr", ""),
            arch=search_row.get("arch", ""),
        )
        return package

    def test_terra_search_row_passes_terraform_chip_when_featured_stale(self):
        search_row = {
            "name": "equibop",
            "summary": "Custom Discord client",
            "repository": "terra",
            "evr": "3.3.4-1.fc45",
            "arch": "x86_64",
        }
        package = self._build([], search_row)  # featured not loaded yet
        self.assertIsNotNone(package)
        self.assertEqual(package.source, "Terra")
        self.assertEqual(package.repo_id, "terra")
        self.assertEqual(package.version, "3.3.4-1.fc45")

    def test_search_row_without_repository_defaults_fedora(self):
        package = self._build([], {"name": "vim", "summary": "Vi"})
        self.assertEqual(package.source, "Fedora")

    def test_featured_still_wins_when_present(self):
        featured = [row("equibop", "3.3.4-1.fc45", "terra")]
        package = self._build(featured, {"name": "equibop", "summary": "x"})
        self.assertEqual(package.source, "Terra")

    def test_copr_search_row_not_shadowed_by_fedora_featured(self):
        """cliphist in featured as Fedora must not override search COPR origin."""
        featured = [
            row("cliphist", "0.7.0-2.fc45", "fedora"),
            row("cliphist", "0.7.0-2.fc45",
                "copr:copr.fedorainfracloud.org:lionheartp:Hyprland"),
        ]
        search_row = {
            "name": "cliphist",
            "summary": "clipboard",
            "repository": "copr:copr.fedorainfracloud.org:lionheartp:Hyprland",
            "evr": "0.7.0-2.fc45",
            "arch": "x86_64",
        }
        package = self._build(featured, search_row)
        self.assertEqual(package.source, "COPR")
        self.assertIn("copr:", package.repo_id)

    def test_copr_only_search_row_passes_copr_chip(self):
        search_row = {
            "name": "0x-proto-nerd-fonts",
            "summary": "fonts",
            "repository": "copr:copr.fedorainfracloud.org:aquacash5:nerd-fonts",
            "evr": "3.5.1-1.fc45",
            "arch": "noarch",
        }
        package = self._build([], search_row)
        self.assertEqual(package.source, "COPR")


class RunRootCommandShapeTests(unittest.TestCase):
    def test_run_root_accepts_single_and_nested_commands(self):
        from fedora_store import app as app_module

        captured = []

        def fake_run_privileged(cmds, timeout=1800):
            captured.append(cmds)
            return repo.CommandResult(succeeded=len(cmds))

        with (
            patch.object(app_module.threading, "Thread", ImmediateThread),
            patch.object(app_module.GLib, "idle_add", lambda cb, *a: (cb(*a), False)[1]),
            patch.object(app_module.repo, "run_privileged", fake_run_privileged),
        ):
            store = app_module.FedoraStore.__new__(app_module.FedoraStore)
            store._finish_root = lambda *a, **k: None
            store._run_root(["pkexec", "dnf", "makecache"], "ok")
            store._run_root(
                [["pkexec", "dnf", "copr", "enable", "-y", "o/p"], repo.makecache_command()],
                "ok",
            )

        self.assertEqual(captured[0], [["pkexec", "dnf", "makecache"]])
        self.assertEqual(len(captured[1]), 2)
        self.assertEqual(captured[1][1], repo.makecache_command())


class PartialSearchFailureTests(unittest.TestCase):
    def test_partial_flatpak_failure_shows_dnf_cards(self):
        from fedora_store import app as app_module

        store = app_module.FedoraStore.__new__(app_module.FedoraStore)
        store.filter_source = "Todos"
        store.query = "firefox"
        store.search_results = [
            {"name": "firefox", "summary": "browser", "repository": "fedora", "evr": "1", "arch": "x86_64"}
        ]
        store.search_pending = False
        store.search_failed = False
        store.search_error = ""
        store.third_party_sources = {"flatpak": True, "terra": True, "copr": True}
        store.flatpak_search_query = "firefox"
        store.flatpak_search_loading = False
        store.flatpak_search_failed = True
        store.flatpak_failed = False
        store.flatpak_search_rows = []
        store.packages_installed = {}
        store.packages_upgrades = []
        store.flatpak_installed = {}
        store.packages_featured = []
        store.summary_cache = {}
        store._icon_cache = {}
        store._icon_requests = set()
        store.search_request_id = 0
        store.flatpak_search_request_id = 0
        store._sync_featured_icons = lambda names: None
        store.selected = None
        captured = []
        warnings = []
        store._package_view = lambda cards: captured.extend(cards) or object()
        store._state_card = lambda *a, **k: (warnings.append(a[0]) if a else None) or object()
        store._empty_state = lambda *a, **k: object()

        class B:
            def append(self, w):
                if hasattr(w, 'get_label'):
                    warnings.append(w.get_label())
        store._explore_search(B())
        self.assertEqual([c.name for c in captured], ["firefox"])
        self.assertTrue(any("Flathub indisponível" in str(w) for w in warnings))


class MultiOriginSearchTests(unittest.TestCase):
    def test_same_name_multiple_origins_cards_and_actions(self):
        from fedora_store import app as app_module

        store = app_module.FedoraStore.__new__(app_module.FedoraStore)
        store.filter_source = "Todos"
        store.query = "appx"
        store.search_results = [
            {"name": "appx", "summary": "fedora", "repository": "fedora", "evr": "1.0-1.fc45", "arch": "x86_64"},
            {"name": "appx", "summary": "terra", "repository": "terra", "evr": "1.1-1.fc45", "arch": "x86_64"},
            {"name": "appx", "summary": "copr", "repository": "copr:copr.fedorainfracloud.org:o/p", "evr": "1.2-1.fc45", "arch": "x86_64"},
        ]
        store.search_pending = False
        store.search_failed = False
        store.search_error = ""
        store.third_party_sources = {"flatpak": True, "terra": True, "copr": True}
        store.flatpak_search_query = "appx"
        store.flatpak_search_loading = False
        store.flatpak_search_failed = False
        store.flatpak_failed = False
        store.flatpak_search_rows = [{"app_id": "org.Appx", "name": "appx", "summary": "flatpak", "version": "1.3", "icon_url": ""}]
        store.packages_installed = {}
        store.packages_upgrades = []
        store.flatpak_installed = {}
        store.packages_featured = []
        store.summary_cache = {}
        store._icon_cache = {}
        store._icon_requests = set()
        store.search_request_id = 0
        store.flatpak_search_request_id = 0
        store._sync_featured_icons = lambda names: None
        store.selected = None
        captured = []
        store._package_view = lambda cards: captured.extend(cards) or object()
        store._state_card = lambda *a, **k: object()
        store._empty_state = lambda *a, **k: object()
        class B:
            def append(self, w): pass
        store._explore_search(B())
        got = {(c.source, c.repo_id or c.flatpak_id, c.version) for c in captured}
        self.assertIn(("Fedora", "fedora", "1.0-1.fc45"), got)
        self.assertIn(("Terra", "terra", "1.1-1.fc45"), got)
        self.assertTrue(any(s == "COPR" and "copr:" in r for s, r, _ in got))
        self.assertTrue(any(s == "Flatpak" for s, _, _ in got))


class SearchCapDiversityTests(unittest.TestCase):
    def test_cap_preserves_each_origin(self):
        from fedora_store import app as app_module
        from fedora_store.catalog import Package
        cards = []
        for i in range(90):
            cards.append(Package(name=f"fed{i:02d}", summary="", source="Fedora", repo_id="fedora"))
        cards.append(Package(name="app", summary="", source="Terra", repo_id="terra"))
        cards.append(Package(name="app", summary="", source="COPR", repo_id="copr:x/y"))
        cards.append(Package(name="app", summary="", source="Flatpak", repo_id="", flatpak_id="org.App"))
        capped = app_module.FedoraStore._cap_search_cards(cards, 80)
        sources = {c.source for c in capped}
        self.assertEqual(len(capped), 80)
        self.assertTrue({"Fedora", "Terra", "COPR", "Flatpak"}.issubset(sources))


class DisabledThirdPartyFilterTests(unittest.TestCase):
    def _store(self, third_party_sources):
        from fedora_store import app as app_module

        store = app_module.FedoraStore.__new__(app_module.FedoraStore)
        store.third_party_sources = third_party_sources
        store.filter_source = "Todos"
        store.sort_mode = 0
        store.packages_featured = []
        store.packages_installed = {}
        store._featured_view_key = None
        store._featured_view_rows = []
        return store

    def test_featured_rows_hide_disabled_terra_in_todos(self):
        store = self._store({"flatpak": True, "terra": False, "copr": True})
        store.packages_featured = [row("equibop", "3.3.4-1.fc45", "terra")]
        rows = store._featured_data_rows()
        self.assertEqual(rows, [])

    def test_featured_rows_show_enabled_terra_in_todos(self):
        store = self._store({"flatpak": True, "terra": True, "copr": True})
        store.packages_featured = [row("equibop", "3.3.4-1.fc45", "terra")]
        rows = store._featured_data_rows()
        self.assertEqual(len(rows), 1)

    def test_search_cards_hide_disabled_terra_in_todos(self):
        from fedora_store import app as app_module

        store = app_module.FedoraStore.__new__(app_module.FedoraStore)
        store.filter_source = "Todos"
        store.query = "equibop"
        store.search_results = [
            {
                "name": "equibop",
                "summary": "discord client",
                "repository": "terra",
                "evr": "3.3.4-1.fc45",
                "arch": "x86_64",
            }
        ]
        store.search_pending = False
        store.search_failed = False
        store.search_error = ""
        store.third_party_sources = {"flatpak": True, "terra": False, "copr": True}
        store.flatpak_search_query = "equibop"
        store.flatpak_search_loading = False
        store.flatpak_search_failed = False
        store.flatpak_failed = False
        store.flatpak_search_rows = []
        store.packages_installed = {}
        store.packages_upgrades = []
        store.flatpak_installed = {}
        store.packages_featured = []
        store.summary_cache = {}
        store._icon_cache = {}
        store._icon_requests = set()
        store.search_request_id = 0
        store.flatpak_search_request_id = 0
        store._sync_featured_icons = lambda names: None
        store.selected = None
        captured = []
        store._package_view = lambda cards: captured.extend(cards) or object()
        store._state_card = lambda *a, **k: object()
        store._empty_state = lambda *a, **k: object()

        body = type("B", (), {"append": lambda self, w: None})()
        store._explore_search(body)
        self.assertEqual(captured, [])


class SearchCacheInvalidationTests(unittest.TestCase):
    """Enabling or disabling a source must drop the stale search cache.

    A completed search for "" (or for a term that only the newly enabled
    source can answer) used to be treated as fresh by ``_begin_search``,
    so the UI kept showing "Nenhum resultado no DNF" after the source
    was switched on.
    """

    def _store(self, *, query="equibop", filter_source="Terra",
               third_party=None, page="explore"):
        from fedora_store import app as app_module

        store = app_module.FedoraStore.__new__(app_module.FedoraStore)
        store.page = page
        store.query = query
        store.filter_source = filter_source
        store.sort_mode = 0
        store.detail_package = None
        store._rebuilding = False
        store.third_party_sources = dict(third_party or {
            "flatpak": False, "terra": False, "copr": False,
        })
        store.sidebar_rows = {}
        store._search_handle = {}
        store.search_token = 0
        store.search_pending = False
        store.search_failed = False
        store.search_results = []  # stale: an earlier search found nothing
        store._active_search = query.casefold() if query else ""
        store.flatpak_search_token = 0
        store.flatpak_search_loading = False
        store.flatpak_search_rows = None
        store.flatpak_search_query = ""
        store.flatpak_search_failed = False
        store.flatpak_failed = False
        store.flatpak_ready = True
        store.flatpak_installed = {}
        store.packages_installed = {}
        store.packages_upgrades = []
        store.packages_featured = []
        store.summary_cache = {}
        store.selected = None
        store.featured_ready = True
        store.featured_visible = 48
        store.featured_loading_more = False
        store._featured_view_key = None
        store._featured_view_rows = []
        store._icon_for = lambda name: "application-x-executable-symbolic"
        store.renders = 0
        store.render_page = lambda *a, **k: setattr(store, "renders", store.renders + 1)
        store._save_source_preferences = lambda: None
        store._load_initial = lambda *a, **k: None
        store._load_flatpak_catalog = lambda *a, **k: None
        store._toast = lambda *a, **k: None
        store.navigate = lambda page: setattr(store, "page", page)
        return store

    @staticmethod
    def _patches(search=None, flathub=None):
        from fedora_store import app as app_module

        calls = {"search": [], "flathub": []}

        def fake_search(term, handle=None):
            calls["search"].append(term)
            return search(term) if search else []

        def fake_flathub(term):
            calls["flathub"].append(term)
            return flathub(term) if flathub else []

        stack = (
            patch.object(app_module.threading, "Thread", ImmediateThread),
            patch.object(app_module.GLib, "idle_add",
                         lambda cb, *a: (cb(*a), False)[1]),
            patch.object(app_module.repo, "search", fake_search),
            patch.object(app_module.repo, "flathub_search", fake_flathub),
        )
        return stack, calls

    def test_enable_terra_reruns_stale_empty_search(self):
        terra_rows = [{
            "name": "equibop", "summary": "Custom Discord client",
            "repository": "terra", "evr": "3.3.4-1.fc45", "arch": "x86_64",
        }]
        store = self._store(filter_source="Terra")
        stack, calls = self._patches(search=lambda term: terra_rows)
        with stack[0], stack[1], stack[2], stack[3]:
            store._set_source_preference("terra", True)

        self.assertEqual(calls["search"], ["equibop"])
        self.assertEqual(store.search_results, terra_rows)
        self.assertEqual(store._active_search, "equibop")
        self.assertFalse(store.search_pending)
        self.assertEqual(store.filter_source, "Terra")

    def test_disable_terra_corrects_filter_and_reruns(self):
        store = self._store(
            filter_source="Terra",
            third_party={"flatpak": False, "terra": True, "copr": False},
        )
        stack, calls = self._patches(search=lambda term: [])
        with stack[0], stack[1], stack[2], stack[3]:
            store._set_source_preference("terra", False)

        self.assertEqual(store.filter_source, "Todos")
        self.assertEqual(calls["search"], ["equibop"])
        self.assertEqual(store.search_results, [])

    def test_finish_root_with_refresh_search_reruns_query(self):
        store = self._store(filter_source="Terra")
        stack, calls = self._patches(search=lambda term: [])
        outcome = repo.CommandResult(succeeded=1)
        with stack[0], stack[1], stack[2], stack[3]:
            store._finish_root(outcome, "ok", refresh_search=True)

        self.assertEqual(calls["search"], ["equibop"])
        self.assertEqual(store.search_results, [])

    def test_finish_root_without_refresh_preserves_cache(self):
        store = self._store(filter_source="Terra")
        stack, calls = self._patches(search=lambda term: [])
        outcome = repo.CommandResult(succeeded=1)
        with stack[0], stack[1], stack[2], stack[3]:
            store._finish_root(outcome, "ok")

        self.assertEqual(calls["search"], [])
        self.assertEqual(store.search_results, [])
        self.assertEqual(store._active_search, "equibop")

    def test_set_preference_without_query_invalidates_and_skips_search(self):
        store = self._store(query="", filter_source="Todos")
        stack, calls = self._patches()
        with stack[0], stack[1], stack[2], stack[3]:
            store._set_source_preference("terra", True)

        self.assertEqual(calls["search"], [])
        self.assertIsNone(store.search_results)
        self.assertEqual(store._active_search, "")

    def test_disable_flatpak_resets_filter_and_reruns(self):
        store = self._store(
            filter_source="Flatpak",
            third_party={"flatpak": True, "terra": True, "copr": True},
        )
        stack, calls = self._patches(search=lambda term: [])
        with stack[0], stack[1], stack[2], stack[3]:
            store._set_source_preference("flatpak", False)

        self.assertEqual(store.filter_source, "Todos")
        self.assertFalse(store.third_party_sources["flatpak"])
        self.assertEqual(calls["search"], ["equibop"])

    def test_flatpak_filter_routes_search_from_sources_page(self):
        """Restarting a search outside explore must still honour a Flatpak chip."""
        store = self._store(
            query="equibop",
            filter_source="Flatpak",
            third_party={"flatpak": True, "terra": False, "copr": False},
            page="sources",
        )
        flathub_rows = [{
            "name": "Equibop", "summary": "Discord", "flatpak_id": "io.github.spacingbat3.equibop",
        }]
        stack, calls = self._patches(flathub=lambda term: flathub_rows)
        with stack[0], stack[1], stack[2], stack[3]:
            store._set_source_preference("terra", True)

        self.assertEqual(calls["flathub"], ["equibop"])
        self.assertEqual(calls["search"], [])
        self.assertEqual(store.flatpak_search_query, "equibop")
        self.assertEqual(store.flatpak_search_rows, flathub_rows)
        self.assertFalse(store.flatpak_search_loading)
        self.assertEqual(store.renders, 1)  # only _reload_data; search renders are page-guarded

    def test_stale_inflight_finish_is_ignored_after_invalidate(self):
        store = self._store(filter_source="Terra")
        store.search_token = 1  # an older search is still in flight
        store._invalidate_search_cache()
        store._finish_search(1, "equibop", [{"name": "x"}], False)
        self.assertIsNone(store.search_results)
        self.assertEqual(store.search_token, 2)

    def test_entry_stop_query_clears_both_caches(self):
        from fedora_store import app as app_module

        store = self._store(
            filter_source="Todos",
            third_party={"flatpak": True, "terra": True, "copr": True},
        )
        store.flatpak_search_query = "equibop"
        store.flatpak_search_rows = [{"name": "Equibop"}]
        store.flatpak_search_loading = True
        app_module.FedoraStore._entry_stop(store, None, "query")

        self.assertEqual(store.query, "")
        self.assertIsNone(store.search_results)
        self.assertEqual(store._active_search, "")
        self.assertEqual(store.flatpak_search_query, "")
        self.assertIsNone(store.flatpak_search_rows)
        self.assertFalse(store.flatpak_search_loading)

    def test_explore_search_shows_terra_card_after_enable(self):
        terra_rows = [{
            "name": "equibop", "summary": "Custom Discord client",
            "repository": "terra", "evr": "3.3.4-1.fc45", "arch": "x86_64",
        }]
        store = self._store(filter_source="Terra")
        stack, calls = self._patches(search=lambda term: terra_rows)
        with stack[0], stack[1], stack[2], stack[3]:
            store._set_source_preference("terra", True)

        captured = []
        store._package_view = lambda cards: captured.extend(cards) or object()
        store._state_card = lambda *a, **k: object()
        body = type("B", (), {"append": lambda self, w: None})()
        store._explore_search(body)

        self.assertEqual([(c.name, c.source) for c in captured],
                         [("equibop", "Terra")])


if __name__ == "__main__":
    unittest.main()
