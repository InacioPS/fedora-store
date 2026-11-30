"""Regression tests for live package/state updates after operations."""

import subprocess
import unittest
from unittest.mock import patch

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gtk  # noqa: E402

from fedora_store import app as app_module  # noqa: E402
from fedora_store.catalog import Package  # noqa: E402
from fedora_store.repo import CommandResult, run_privileged, transaction_plan  # noqa: E402


class ImmediateThread:
    """Run worker targets in the test thread so idle callbacks can be observed."""

    def __init__(self, target, *args, **kwargs):
        self.target = target
        self.args = args
        self.kwargs = {key: value for key, value in kwargs.items() if key != "daemon"}

    def start(self):
        self.target(*self.args, **self.kwargs)


def run_idle(callback, *args):
    callback(*args)
    return False


def walk(widget):
    yield widget
    child = widget.get_first_child()
    while child is not None:
        yield from walk(child)
        child = child.get_next_sibling()


def row(name: str, evr: str, repository: str = "fedora") -> dict:
    return {"name": name, "evr": evr, "repository": repository, "arch": "x86_64"}


class StateSyncTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if not Gtk.init_check():
            raise unittest.SkipTest("GTK4 display unavailable")
        Adw.init()

    def setUp(self):
        self.app = app_module.FedoraStore(background=False)
        root = Gtk.Box()
        self.app.root = root
        self.app.toast_overlay = Adw.ToastOverlay()
        self.app.toast_overlay.set_child(root)
        self.app._topbar_compact = False
        self.app._build_shell(root)
        self.app.ready = True
        self.app.featured_ready = True
        self.state = {
            "installed": [],
            "upgrades": [],
            "repos": [{"id": "fedora"}],
            "featured": [],
            "flatpak_rows": [],
            "flatpak_installed": {},
            "commands": [],
            "result": None,
            "installed_error": None,
        }
        self.toasts = []
        self.toast_actions = []

        def record_toast(message, action_label="", action_name=""):
            self.toasts.append(message)
            if action_name:
                self.toast_actions.append((action_label, action_name))

        patchers = [
            patch.object(app_module.threading, "Thread", ImmediateThread),
            patch.object(app_module.GLib, "idle_add", run_idle),
            patch.object(app_module.repo, "installed", self._installed_rows),
            patch.object(app_module.repo, "upgrades", lambda: list(self.state["upgrades"])),
            patch.object(app_module.repo, "refresh_upgrades", lambda: list(self.state["upgrades"])),
            patch.object(app_module.repo, "repos", lambda: list(self.state["repos"])),
            patch.object(app_module.repo, "info_rows", lambda name: []),
            patch.object(app_module.repo, "transaction_plan", lambda operation, names: ""),
            patch.object(app_module.repo, "flathub_catalog",
                         lambda: list(self.state["flatpak_rows"])),
            patch.object(app_module.repo, "flatpak_installed",
                         lambda: dict(self.state["flatpak_installed"])),
            patch.object(app_module.repo, "run_privileged", self._run_privileged),
            patch.object(self.app, "_toast", record_toast),
        ]
        for patcher in patchers:
            patcher.start()
            self.addCleanup(patcher.stop)

    def _installed_rows(self):
        if self.state["installed_error"]:
            raise RuntimeError(self.state["installed_error"])
        return list(self.state["installed"])

    def _run_privileged(self, commands, timeout=1800):
        self.state["commands"].extend(commands)
        if self.state["result"] is not None:
            return self.state["result"]
        return CommandResult(succeeded=len(commands))

    def load(self, *, installed=None, upgrades=None, featured=None):
        if installed is not None:
            self.state["installed"] = installed
        if upgrades is not None:
            self.state["upgrades"] = upgrades
        if featured is not None:
            self.state["featured"] = featured
            self.app.packages_featured = list(featured)
        self.app._apply_core(
            list(self.state["installed"]), list(self.state["upgrades"]), list(self.state["repos"]),
        )

    def labels(self):
        return [
            widget.get_label() for widget in walk(self.app.main_box)
            if isinstance(widget, Gtk.Label) and widget.get_label()
        ]

    def button_labels(self):
        return [
            widget.get_label() for widget in walk(self.app.main_box)
            if isinstance(widget, Gtk.Button) and widget.get_label()
        ]

    def test_update_all_clears_upgrades_and_badge_without_restart(self):
        self.load(
            installed=[row("old", "1-1"), row("keep", "1-1")],
            upgrades=[row("old", "2-2", "updates"), row("keep", "2-2", "updates")],
        )
        self.assertEqual(self.app._updates_count(), 2)
        package = self.app._pkg("old")
        self.assertTrue(package.updatable)

        self.state["upgrades"] = []
        self.app._perform_apply([package])

        self.assertEqual(self.app.packages_upgrades, [])
        self.assertEqual(self.app._updates_count(), 0)
        self.assertEqual(self.app.updates_badge.get_text(), "0")
        self.assertIn("upgrade", " ".join(self.state["commands"][0]))
        self.app.page = "updates"
        self.app.render_page()
        self.assertIn("Tudo em dia", self.labels())
        self.assertNotIn("Atualizar", self.button_labels())

    def test_install_changes_action_to_remove_in_detail_and_catalog(self):
        self.load(featured=[row("new", "3-3")])
        package = self.app._pkg("new")
        self.app.detail_package = package
        self.assertEqual(self.app._operation(package), "Instalar")
        self.app.render_page()
        self.assertIn("Instalar", self.button_labels())

        self.state["installed"] = [row("new", "3-3", "copr:teste/pacote")]
        package.arch = "noarch"
        self.app._perform_apply([package])

        self.assertIn("install", " ".join(self.state["commands"][0]))
        self.assertTrue(package.installed)
        self.assertEqual(package.source, "COPR")
        self.assertEqual(package.arch, "x86_64")
        self.assertEqual(self.app._operation(package), "Remover")
        self.assertIn("Remover", self.button_labels())
        self.app.detail_package = None
        self.app.render_page()
        self.assertIn("Remover", self.button_labels())

    def test_remove_changes_action_to_install_and_leaves_installed_page(self):
        self.load(installed=[row("old", "1-1")])
        package = self.app._pkg("old")
        self.app.detail_package = package
        self.assertEqual(self.app._operation(package), "Remover")

        self.state["installed"] = []
        self.app._perform_apply([package])

        self.assertIn("remove", " ".join(self.state["commands"][0]))
        self.assertFalse(package.installed)
        self.assertEqual(self.app._operation(package), "Instalar")
        self.assertIn("Instalar", self.button_labels())
        self.app.detail_package = None
        self.app.page = "installed"
        self.app.render_page()
        self.assertNotIn("old", self.labels())

    def test_failed_state_read_keeps_last_known_state_and_informs(self):
        self.load(installed=[row("keep", "1-1")])
        package = self.app._pkg("keep")
        self.state["installed_error"] = "dnf indisponível"

        self.app._perform_apply([package])

        self.assertIn("keep", self.app.packages_installed)
        self.assertTrue(package.installed)
        self.assertTrue(any("atualizar o estado" in toast.casefold() for toast in self.toasts))
        self.assertIn(("Tentar novamente", "app.retry-state"), self.toast_actions)

    def test_partial_privileged_failure_still_refreshes_state(self):
        self.load(featured=[row("new", "3-3")])
        package = self.app._pkg("new")
        self.app.detail_package = package
        self.state["installed"] = [row("new", "3-3")]
        self.state["result"] = CommandResult(errors=["conflito"], succeeded=1)

        self.app._perform_apply([package])

        self.assertTrue(package.installed)
        self.assertEqual(self.app._operation(package), "Remover")
        self.assertTrue(any("concluída(s), mas houve falhas" in toast for toast in self.toasts))

    def test_auth_cancellation_does_not_change_state(self):
        self.load(featured=[row("new", "3-3")])
        package = self.app._pkg("new")
        self.state["result"] = CommandResult(auth_cancelled=True)

        self.app._perform_apply([package])

        self.assertNotIn("new", self.app.packages_installed)
        self.assertEqual(self.app._operation(package), "Instalar")
        self.assertTrue(any("Autenticação cancelada" in toast for toast in self.toasts))

    def test_cancel_button_does_not_run_privileged_command(self):
        self.load(featured=[row("new", "3-3")])
        package = self.app._pkg("new")
        callbacks = []

        class FakeDialog:
            def connect(self, *_args):
                return 0

            def set_body(self, *_args):
                pass

            def set_extra_child(self, *_args):
                pass

        def confirm(title, message, label, callback, *, dangerous=False):
            callbacks.append(callback)
            return FakeDialog()

        with patch.object(self.app, "_confirm", confirm):
            self.app._apply([package])
            self.assertEqual(len(callbacks), 1)
            self.app._on_confirm_response(None, "cancel", callbacks[0])
            self.assertEqual(self.state["commands"], [])
            self.app._on_confirm_response(None, "confirm", callbacks[0])

        self.assertTrue(self.state["commands"])
        self.assertEqual(self.app._operation(package), "Instalar")

    def test_flatpak_install_and_removal_refresh_detail_action(self):
        app_row = {
            "name": "App", "summary": "resumo", "description": "descrição",
            "flatpak_id": "org.test.App", "version": "1.0", "icon": "",
        }
        self.state["flatpak_rows"] = [app_row]
        self.load()
        package = Package(
            name="App", summary="resumo", source="Flatpak", repo_id="flathub",
            version="1.0", flatpak_id="org.test.App",
        )
        self.app.detail_package = package
        self.assertEqual(self.app._operation(package), "Instalar")

        self.state["flatpak_installed"] = {"org.test.App": {"version": "1.0"}}
        self.app._perform_flatpak(package)
        self.assertIn("flatpak install", " ".join(self.state["commands"][-1]))
        self.assertEqual(self.app._operation(package), "Remover")
        self.assertIn("Remover", self.button_labels())

        self.state["flatpak_installed"] = {}
        self.app._perform_flatpak(package)
        self.assertIn("flatpak uninstall", " ".join(self.state["commands"][-1]))
        self.assertEqual(self.app._operation(package), "Instalar")
        self.assertIn("Instalar", self.button_labels())
    def test_plan_worker_failure_reaches_the_dialog(self):
        self.load(featured=[row("new", "1-1")])
        package = self.app._pkg("new")
        children = []

        class FakeDialog:
            def connect(self, *_args):
                return 0

            def set_body(self, *_args):
                pass

            def set_extra_child(self, widget):
                children.append(widget)

        def confirm(title, message, label, callback, *, dangerous=False):
            return FakeDialog()

        with patch.object(self.app, "_confirm", confirm), \
                patch.object(app_module.repo, "transaction_plan",
                             side_effect=RuntimeError("dnf travado")):
            self.app._apply([package])

        self.assertTrue(children)
        texts = [
            widget.get_text() for widget in walk(children[-1])
            if isinstance(widget, Gtk.Label) and widget.get_text()
        ]
        self.assertTrue(any("dnf travado" in text for text in texts))

    def test_transaction_plan_surfaces_dnf_errors(self):
        def fake_subprocess(args, timeout=180):
            return subprocess.CompletedProcess(args, 1, "", "Erro: dependência conflitante")

        with patch.object(app_module.repo, "subprocess_", fake_subprocess):
            with self.assertRaises(RuntimeError) as context:
                transaction_plan("install", ["new"])

        self.assertIn("conflitante", str(context.exception))

    def test_flatpak_success_does_not_refetch_the_catalog(self):
        package = Package(
            name="App", summary="resumo", source="Flatpak", repo_id="flathub",
            version="2.0", flatpak_id="org.test.App",
        )
        self.app.detail_package = package
        self.app.flatpak_ready = True
        calls = []

        def unexpected_catalog():
            calls.append(1)
            raise AssertionError("catálogo não deveria ser recarregado")

        with patch.object(app_module.repo, "flathub_catalog", unexpected_catalog):
            self.app._perform_flatpak(package)

        self.assertEqual(calls, [])
        self.assertEqual(self.app.flatpak_installed["org.test.App"]["version"], "2.0")
        self.assertEqual(self.app._operation(package), "Remover")

    def test_run_privileged_stops_after_a_hard_failure(self):
        calls = []

        def fake_subprocess(args, timeout=1800):
            calls.append(args)
            return subprocess.CompletedProcess(args, 1, "", "conflito")

        with patch.object(app_module.repo, "subprocess_", fake_subprocess):
            outcome = run_privileged([["dnf", "a"], ["dnf", "b"]])

        self.assertEqual(len(calls), 1)
        self.assertEqual(outcome.errors, ["conflito"])
        self.assertEqual(outcome.succeeded, 0)


if __name__ == "__main__":
    unittest.main()
