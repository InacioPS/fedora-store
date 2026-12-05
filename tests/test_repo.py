"""Tests for the external DNF/privileged boundary in repo.py."""

import subprocess
import unittest
from unittest.mock import patch

from fedora_store import repo


def completed(args, returncode=0, stdout="", stderr=""):
    return subprocess.CompletedProcess(args, returncode, stdout, stderr)


class RepoBoundaryTests(unittest.TestCase):
    def test_transaction_plan_success_returns_trimmed_tail(self):
        calls = []
        stdout = "\n".join(
            ["Checking repositories"] * 20
            + ["Pacote  Arquitetura  Versão  Repositório  Tamanho"]
            + ["Instalando:"]
            + [f" pkg{i} x86_64 1-1.fc45 fedora 1 k" for i in range(200)]
            + ["Sumário da Transação:"]
            + ["Instalando: 200 pacotes"]
            + ["O tamanho total do download é 2.0 MiB."]
        )
        stderr = "Repositórios carregados.\nOperação abortada.\n"

        def fake(args, timeout=180, **kwargs):
            calls.append((args, timeout))
            return completed(args, 0, stdout, stderr)

        with patch.object(repo, "subprocess_", fake):
            text = repo.transaction_plan("install", ["pkg1"])

        self.assertEqual(calls[0][0][:4], ["dnf", "-C", "install", "--assumeno"])
        self.assertNotIn("Checking repositories", text)
        self.assertNotIn("Operação abortada", text)
        self.assertIn("Instalando:", text)
        self.assertIn("O tamanho total do download é 2.0 MiB.", text)
        self.assertLessEqual(len(text), 12000)

    def test_transaction_plan_failure_without_markers_raises(self):
        calls = []

        def fake(args, timeout=180, **kwargs):
            calls.append(args)
            return completed(args, 1, "ruído", "Erro: dependência conflitante")

        with patch.object(repo, "subprocess_", fake):
            with self.assertRaises(RuntimeError) as context:
                repo.transaction_plan("remove", ["broken"])

        self.assertEqual(len(calls), 1)
        self.assertIn("conflitante", str(context.exception))

    def test_transaction_plan_empty_output_on_error_raises_returncode(self):
        with patch.object(repo, "subprocess_", lambda *a, **k: completed(a[0], 2, "", "")):
            with self.assertRaisesRegex(RuntimeError, "dnf retornou 2"):
                repo.transaction_plan("upgrade", ["pkg"])

    def test_transaction_plan_noop_returns_empty_string(self):
        output = "Nothing to do.\n"
        with patch.object(repo, "subprocess_", lambda *a, **k: completed(a[0], 0, output, "")):
            self.assertEqual(repo.transaction_plan("install", ["pkg"]), "")

    def test_parse_transaction_plan_handles_success_noise_and_notes(self):
        text = """
Checking repositories
Waiting for process lock
Package Arch Version Repository Size
Installing:
 vim-enhanced x86_64 2:9.1.0-1.fc45 fedora 2.1 M

Transaction Summary:
Installing: 1 packages

Total download size: 2.1 M.
Installed size: 4.0 M.
Operation aborted.
"""
        plan = repo.parse_transaction_plan(text)
        self.assertEqual(len(plan.sections), 1)
        self.assertEqual(plan.sections[0].key, "install")
        self.assertEqual(plan.sections[0].rows[0].name, "vim-enhanced")
        self.assertEqual(plan.sections[0].rows[0].size_bytes, 2100000)
        self.assertTrue(any("Total download size" in note for note in plan.notes))

    def test_run_privileged_stops_on_first_real_failure(self):
        calls = []

        def fake(args, timeout=1800, **kwargs):
            calls.append(args)
            return completed(args, 1, "ok", "conflito de transação")

        with patch.object(repo, "subprocess_", fake):
            result = repo.run_privileged([["pkexec", "dnf", "install", "a"], ["pkexec", "dnf", "install", "b"]])

        self.assertEqual(len(calls), 1)
        self.assertEqual(result.succeeded, 0)
        self.assertEqual(result.errors, ["conflito de transação"])

    def test_run_privileged_auth_cancelled_does_not_continue(self):
        calls = []

        def fake(args, timeout=1800, **kwargs):
            calls.append(args)
            return completed(args, 126, "", "cancelado")

        with patch.object(repo, "subprocess_", fake):
            result = repo.run_privileged([["pkexec", "dnf", "remove", "a"], ["pkexec", "dnf", "remove", "b"]])

        self.assertEqual(len(calls), 1)
        self.assertTrue(result.auth_cancelled)
        self.assertFalse(result.auth_failed)
        self.assertEqual(result.errors, [])

    def test_run_privileged_auth_failed_does_not_continue(self):
        calls = []

        def fake(args, timeout=1800, **kwargs):
            calls.append(args)
            return completed(args, 127, "", "não autorizado")

        with patch.object(repo, "subprocess_", fake):
            result = repo.run_privileged([["pkexec", "dnf", "upgrade", "a"], ["pkexec", "dnf", "upgrade", "b"]])

        self.assertEqual(len(calls), 1)
        self.assertTrue(result.auth_failed)
        self.assertFalse(result.auth_cancelled)

    def test_run_privileged_exception_stops_and_reports(self):
        calls = []

        def fake(args, timeout=1800, **kwargs):
            calls.append(args)
            raise RuntimeError("pkexec ausente")

        with patch.object(repo, "subprocess_", fake):
            result = repo.run_privileged([["pkexec", "dnf", "install", "a"], ["pkexec", "dnf", "install", "b"]])

        self.assertEqual(len(calls), 1)
        self.assertEqual(result.succeeded, 0)
        self.assertEqual(result.errors, ["pkexec ausente"])

    def test_search_enriches_results_with_repository(self):
        """dnf search omits repository; list --json must attach it for source chips."""
        search_out = (
            "Campos correspondentes: name (exata)\n"
            " equibop.x86_64\tCustom Discord client\n"
            " equibop.aarch64\tCustom Discord client\n"
        )
        list_json = (
            '[{"name":"equibop","arch":"aarch64","evr":"3.3.4-1.fc45","repository":"terra"},'
            '{"name":"equibop","arch":"x86_64","evr":"3.3.4-1.fc45","repository":"terra"},'
            '{"name":"equibop","arch":"src","evr":"3.3.4-1.fc45","repository":"terra-source"}]'
        )
        calls = []

        def fake(args, timeout=180, **kwargs):
            calls.append(list(args))
            if "search" in args:
                return completed(args, 0, search_out, "")
            return completed(args, 0, list_json, "")

        with patch.object(repo, "subprocess_", fake):
            rows = repo.search("equibop")

        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["name"], "equibop")
        self.assertEqual(rows[0]["repository"], "terra")
        self.assertEqual(rows[0]["arch"], "x86_64")
        self.assertEqual(rows[0]["evr"], "3.3.4-1.fc45")
        self.assertTrue(any("list" in c and "--json" in c for c in calls))

    def test_search_without_list_fallback_keeps_name_and_summary(self):
        search_out = " equibop.x86_64\tCustom Discord client\n"

        def fake(args, timeout=180, **kwargs):
            if "search" in args:
                return completed(args, 0, search_out, "")
            return completed(args, 1, "", "fail")

        with patch.object(repo, "subprocess_", fake):
            rows = repo.search("equibop")

        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["name"], "equibop")
        self.assertNotIn("repository", rows[0])

    def test_search_emits_one_row_per_origin_label(self):
        """Fedora+COPR+Terra must not collapse to one origin (chip filters)."""
        search_out = " cliphist.x86_64\tWayland clipboard manager\n"
        list_json = (
            '[{"name":"cliphist","arch":"x86_64","evr":"0.7.0-2.fc45","repository":"fedora"},'
            '{"name":"cliphist","arch":"x86_64","evr":"0.7.0-2.fc45",'
            '"repository":"copr:copr.fedorainfracloud.org:lionheartp:Hyprland"},'
            '{"name":"cliphist","arch":"aarch64","evr":"0.7.0-1.fc45","repository":"terra"},'
            '{"name":"cliphist","arch":"src","evr":"0.7.0-2.fc45","repository":"fedora-source"}]'
        )

        def fake(args, timeout=180, **kwargs):
            if "search" in args:
                return completed(args, 0, search_out, "")
            return completed(args, 0, list_json, "")

        with patch.object(repo, "subprocess_", fake):
            rows = repo.search("cliphist")

        labels = sorted(repo.repo_label(r.get("repository", "")) for r in rows)
        self.assertEqual(labels, ["COPR", "Fedora", "Terra"])
        copr_row = next(r for r in rows if repo.repo_label(r.get("repository", "")) == "COPR")
        self.assertEqual(copr_row["arch"], "x86_64")
        # src rows are skipped
        self.assertTrue(all(r.get("arch") != "src" for r in rows))


class FlathubSearchTests(unittest.TestCase):
    def test_flathub_search_matches_name_summary_and_dedups(self):
        from fedora_store import repo as r
        catalog = [
            {"app_id": "org.example.Foo", "name": "Visual Studio Code", "summary": "Editor"},
            {"app_id": "org.example.Bar", "name": "Other", "summary": "Visual studio code compatible"},
            {"app_id": "org.example.Foo", "name": "Visual Studio Code dup", "summary": "Editor"},
        ]
        with patch.object(r, "_flathub_search_api", return_value=[]),              patch.object(r, "flathub_catalog", return_value=catalog),              patch.object(r, "_flathub_metadata", side_effect=lambda ids, limit, locale: [{"app_id": i} for i in ids[:limit]]):
            rows = r.flathub_search("visual studio code", limit=10)
        self.assertEqual([x["app_id"] for x in rows], ["org.example.Foo", "org.example.Bar"])


if __name__ == "__main__":
    unittest.main()
