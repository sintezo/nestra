"""Offline inspection of real ARCHITECT document shapes with synthetic evidence."""
from contextlib import redirect_stderr, redirect_stdout
from copy import deepcopy
from hashlib import sha256
from io import StringIO
import json
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_nestra_architect as fixtures
import nestra_architect as a

ROOT = Path(__file__).resolve().parents[1]


def documents(case):
    # Compose the existing isolated project without inheriting its mission tests.
    project = fixtures.Project()
    case.addCleanup(project.doCleanups)
    project.setUp()
    blueprint = project.blueprint
    blueprint["milestones"][0]["tasks"][0]["check"].append("PRIVATE_CHECK_ARG")
    blueprint["decisions"][0]["experiment"]["argv"].append("PRIVATE_PROBE_ARG")

    def proof(repo, base, spec, *, recheck=None):
        return dict(id=spec["id"], base_sha=base, spec_sha256=a.digest(spec), rc=0,
                    output_sha256=a.digest(["PRIVATE_PROOF", ""]), excerpt="PRIVATE_PROOF")

    with patch.object(a, "_invoke", return_value=("PRIVATE_NEGOTIATION", 8765432)):
        original = project.draft
        project.draft = a.prepare(project.repo, original["goal"], original["scope"],
                                  original["limits"], research="PRIVATE_RESEARCH", blueprint=blueprint)
    with patch.object(a, "_experiment", proof):
        reviewed = project.review()
    draft_path = project.root / "draft.json"
    draft_path.write_text(json.dumps(project.draft))
    return draft_path, project.path


def cli(*args):
    out, err = StringIO(), StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = a.main(list(map(str, args)))
    return code, out.getvalue(), err.getvalue()


class TestCore(unittest.TestCase):
    def setUp(self):
        self.draft, self.reviewed = documents(self)

    def test_renderer_only_receives_detached_presentation_fields(self):
        result = a.inspect(json.loads(self.reviewed.read_text()), "library")
        original = deepcopy(result)
        with patch.object(a, "inspect", return_value=result), patch.object(a, "outline", wraps=a.outline) as render:
            code, out, err = cli("inspect", "--file", self.reviewed, "--outline", "--task", "library")
        self.assertEqual((code, err), (0, ""))
        render.assert_called_once()
        graph, blueprint, affected = render.call_args.args
        self.assertEqual(set(graph), {"coverage", "critical_path", "critical_s", "serial_s", "waves",
                                      "groups", "dependencies", "slack_s", "gates", "shared_writes"})
        self.assertEqual(set(blueprint), {"milestones", "decisions"})
        for group in blueprint["milestones"]:
            self.assertEqual(set(group), {"id", "title", "tasks"})
            for task in group["tasks"]:
                self.assertEqual(set(task), {"id", "title", "est_s", "covers", "decisions"})
        for decision in blueprint["decisions"]:
            self.assertEqual(set(decision), {"id", "selected", "why", "revisit", "experiment"})
            self.assertEqual(set(decision["experiment"]), {"id", "expected"})
        self.assertEqual(affected, {"tasks": ["library", "cli"], "requirements": ["unique", "unicode"]})
        self.assertIn("Change impact", out)

        # A renderer editing its inputs must not alter a subsequent full inspection.
        graph["waves"][0].clear()
        blueprint["milestones"][0]["tasks"][0]["covers"].clear()
        affected["tasks"].clear()
        self.assertEqual(result, original)

    def test_parallel_tasks_without_experiment(self):
        draft = json.loads(self.draft.read_text())
        blueprint = draft["blueprint"]
        blueprint["decisions"][0].update(critical=False, experiment=None)
        tasks = blueprint["milestones"][0]["tasks"]
        tasks.append(dict(tasks[0], id="other", est_s=20))
        self.draft.write_text(json.dumps(draft))
        code, out, err = cli("inspect", "--file", self.draft, "--outline", "--task", "other")
        self.assertEqual((code, err), (0, ""))
        self.assertIn("Check order  library and other share editable paths.", out)
        self.assertIn("slack 40 s", out)
        self.assertIn("order · dict", out)
        self.assertNotIn("Probe ", out)
        self.assertIn("Change impact\n  Tasks  other, cli\n  Requirements  unique, unicode", out)

    def test_validated_outlines(self):
        blueprint = self.draft.with_name("blueprint.json")
        blueprint.write_text(json.dumps(json.loads(self.draft.read_text())["blueprint"]))
        for path, status in ((self.draft, "Draft"), (self.reviewed, "Reviewed")):
            raw = path.read_text()
            data = json.loads(raw)
            markers = ["PRIVATE_CHECK_ARG", "PRIVATE_PROBE_ARG", "PRIVATE_NEGOTIATION",
                       "PRIVATE_RESEARCH", "8765432"]
            if status == "Reviewed":
                markers.extend(["PRIVATE_PROOF", "SIGN_OFF", "CHALLENGE_VERDICT"])
            for marker in markers:
                self.assertIn(marker, raw)
            for task in (None, "library", "cli"):
                with self.subTest(status=status, task=task):
                    result = a.inspect(data, task)
                    self.assertEqual(result["reviewed"], status == "Reviewed")
                    args = ["--task", task] if task else []
                    code, expected, err = cli("analyze", "--blueprint", blueprint, "--outline", *args)
                    self.assertEqual((code, err), (0, ""))
                    with patch.object(a, "inspect", wraps=a.inspect) as inspect:
                        code, out, err = cli("inspect", "--file", path, "--outline", *args)
                    inspect.assert_called_once_with(data, task)
                    self.assertEqual((code, err), (0, ""))
                    self.assertTrue(out.startswith(status), out)
                    self.assertIn("Review does not mean approval", out)
                    self.assertIn("Omit --outline to view the full JSON before consent", out)
                    self.assertTrue(out.endswith(expected), out)
                    for section in ("Critical path  library → cli", "Wave 1", "Wave 2",
                                    "Requires library · covers unicode · uses order",
                                    "Check task + integration-tool + system + acceptance-unicode",
                                    "Architecture", "order · dict", "Probe runtime", "Reconsider if"):
                        self.assertIn(section, out)
                    if task:
                        tasks, requirements = (("library, cli", "unique, unicode") if task == "library"
                                               else ("cli", "unicode"))
                        self.assertIn(f"Change impact\n  Tasks  {tasks}\n  Requirements  {requirements}\n", out)
                    else:
                        self.assertNotIn("Change impact", out)
                    for private in (*markers, result["sha256"], result["base_sha"],
                                    str(result["planning"]["tokens"]), "python3", "tokens", "sha256"):
                        self.assertNotIn(private, out)

    def test_invalid_inputs_never_render(self):
        draft = json.loads(self.draft.read_text())
        plan = json.loads(self.reviewed.read_text())
        tampered = deepcopy(plan)
        tampered["architect"]["graph"]["critical_s"] += 1
        stale = deepcopy(plan)
        stale["architect"]["proofs"][0]["excerpt"] = "changed after review"
        invalid = deepcopy(draft)
        invalid["blueprint"]["milestones"][0]["depends_on"] = ["tool"]
        path = self.draft.with_name("invalid.json")
        for data, args, reason in (
            (draft["blueprint"], [], "expected fields"),
            (invalid, [], "dependency cycle"),
            (tampered, [], "compiled plan mismatch"),
            (stale, [], "review does not match blueprint"),
            (draft, ["--task", "missing"], "unknown task"),
            (plan, ["--task", "missing"], "unknown task"),
        ):
            with self.subTest(reason=reason, reviewed="architect" in data), patch.object(a, "outline") as render:
                path.write_text(json.dumps(data))
                code, out, err = cli("inspect", "--file", path, "--outline", *args)
                render.assert_not_called()
                self.assertEqual((code, out), (1, ""))
                self.assertIn(reason, err)


def document_sha(data):
    canonical = json.dumps(data, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return sha256(canonical.encode()).hexdigest()


def snapshot(root):
    # Include the isolated HOME, review receipts, project and empty directories.
    # Ignore access times, which may change on a read.
    return {p.relative_to(root): (p.stat().st_mtime_ns, p.read_bytes() if p.is_file() else None)
            for p in (root, *root.rglob("*"))}


class InspectionCase(unittest.TestCase):
    def setUp(self):
        self.draft, self.reviewed = documents(self)
        self.root = self.draft.parent
        self.blueprint = self.root / "blueprint.json"
        self.blueprint.write_text(json.dumps(json.loads(self.draft.read_text())["blueprint"]))
        tampered = json.loads(self.reviewed.read_text())
        tampered["architect"]["graph"]["critical_s"] += 1
        self.tampered = self.root / "tampered.json"
        self.tampered.write_text(json.dumps(tampered))

    def failures(self):
        return (
            (self.blueprint, [], "expected fields schema base_sha goal scope limits blueprint research negotiations"),
            (self.tampered, [], "compiled plan mismatch"),
            (self.draft, ["--task", "missing"], "unknown task"),
            (self.reviewed, ["--task", "missing"], "unknown task"),
        )

    def read_only(self, invoke, *args):
        before = snapshot(self.root)
        result = invoke(*args)
        self.assertEqual(snapshot(self.root), before)
        return result


class TestCompat(InspectionCase):
    def test_default_json_and_optional_impact(self):
        draft = json.loads(self.draft.read_text())
        plan = json.loads(self.reviewed.read_text())
        bundle = plan["architect"]
        for path, data, reviewed in ((self.draft, draft, False), (self.reviewed, plan, True)):
            calls = draft["negotiations"] + (bundle["reviews"] if reviewed else [])
            base = {key: draft[key] for key in ("base_sha", "limits", "scope", "goal", "blueprint")}
            base.update(sha256=document_sha(data), reviewed=reviewed, graph=bundle["graph"],
                        gates=plan["criteria"], planning=dict(calls=len(calls), reported=len(calls),
                                                             tokens=sum(call["tokens"] for call in calls)))
            if reviewed:
                base.update(proofs=bundle["proofs"], reviews=bundle["reviews"])
            for args in ([], ["--task", "library"]):
                with self.subTest(path=path.name, args=args):
                    code, out, err = self.read_only(cli, "inspect", "--file", path, *args)
                    self.assertEqual((code, err), (0, ""))
                    expected = base.copy()
                    if args:
                        expected["impact"] = dict(tasks=["library", "cli"], requirements=["unique", "unicode"],
                                                  groups=["core", "tool"], critical=True)
                    self.assertEqual(json.loads(out), expected)

    def test_analyze_json_and_outline(self):
        graph = json.loads(self.reviewed.read_text())["architect"]["graph"]
        blueprint = json.loads(self.blueprint.read_text())
        for args in ([], ["--task", "cli"]):
            with self.subTest(args=args):
                expected = dict(graph, approved=False)
                if args:
                    expected["impact"] = dict(tasks=["cli"], requirements=["unicode"], groups=["tool"], critical=True)
                command = ("analyze", "--blueprint", self.blueprint, *args)
                code, out, err = self.read_only(cli, *command)
                self.assertEqual((code, err), (0, ""))
                self.assertEqual(json.loads(out), expected)
                body = a.outline(graph, blueprint, expected.get("impact")) + "\n"
                self.assertEqual(self.read_only(cli, *command, "--outline"), (0, body, ""))
                for path in (self.draft, self.reviewed):
                    code, out, err = self.read_only(cli, "inspect", "--file", path, "--outline", *args)
                    self.assertEqual((code, err), (0, ""))
                    self.assertEqual(out.partition("\n\n")[2], body)

    def test_inspection_preserves_unapproved_review(self):
        plan = json.loads(self.reviewed.read_text())
        receipt = a.receipt(self.root / "project", a.digest(plan))
        self.assertIs(json.loads(receipt.read_text())["approved"], False)
        with patch.object(a.nr, "approve_plan") as approve, patch.object(a, "authorize") as authorize:
            for args in ([], ["--outline"]):
                code, out, err = self.read_only(cli, "inspect", "--file", self.reviewed, *args)
                self.assertEqual((code, err), (0, ""))
                if args:
                    self.assertTrue(out.startswith("Reviewed · Review does not mean approval."))
                else:
                    self.assertIs(json.loads(out)["reviewed"], True)
            approve.assert_not_called()
            authorize.assert_not_called()
        self.assertIs(json.loads(receipt.read_text())["approved"], False)

    def test_same_errors_with_or_without_outline(self):
        for path, args, reason in self.failures():
            with self.subTest(path=path.name, reason=reason):
                command = ("inspect", "--file", path, *args)
                original = self.read_only(cli, *command)
                self.assertEqual(original, (1, "", f"architect: {reason}\n"))
                self.assertEqual(self.read_only(cli, *command, "--outline"), original)

    def test_usage_documentation(self):
        guide = (ROOT / "docs/architect.md").read_text(encoding="utf-8")
        for phrase in ("nestra architect inspect --file PATH --outline", "draft or reviewed plan",
                       'nestra architect inspect --file "$D/draft.json" --outline\n',
                       'nestra architect inspect --file "$D/reviewed.json" --outline --task library',
                       "--task ID", "downstream impact", "bare blueprint", "architect analyze --blueprint",
                       "`Draft` or `Reviewed`", "Review does not mean approval",
                       "Omit `--outline` to view the full JSON before consent"):
            self.assertIn(phrase, guide)


class TestCLI(InspectionCase):
    def owner_cli(self, *args):
        # Keep both the caller's working directory and HOME inside the snapshot.
        def invoke():
            result = subprocess.run(
                ["python3", "-B", ROOT / "skill/scripts/nestra_ui.py", "architect", *args],
                cwd=self.root, capture_output=True, text=True, timeout=10, check=False,
            )
            return result.returncode, result.stdout, result.stderr

        return self.read_only(invoke)

    def test_owner_inspects_draft_and_reviewed_plan(self):
        for path, status in ((self.draft, "Draft"), (self.reviewed, "Reviewed")):
            for args in ([], ["--task", "library"]):
                with self.subTest(status=status, args=args):
                    command = ("inspect", "--file", path.name)
                    code, out, err = self.owner_cli(*command, "--outline", *args)
                    self.assertEqual((code, err), (0, ""))
                    self.assertTrue(out.startswith(f"{status} · Review does not mean approval.\n"), out)
                    self.assertIn("Omit --outline to view the full JSON before consent.", out)
                    for part in ("Critical path  library → cli (150 s)", "Wave 1", "Wave 2",
                                 "Requires library · covers unicode · uses order",
                                 "Check task + integration-tool + system + acceptance-unicode",
                                 "Architecture", "order · dict", "Probe runtime"):
                        self.assertIn(part, out)
                    if args:
                        self.assertIn("Change impact\n  Tasks  library, cli\n  Requirements  unique, unicode\n", out)
                    else:
                        self.assertNotIn("Change impact", out)

                    # Follow the printed guidance through the same public entry point.
                    code, raw, err = self.owner_cli(*command, *args)
                    self.assertEqual((code, err), (0, ""))
                    full = json.loads(raw)
                    self.assertEqual(raw, json.dumps(full, indent=2, ensure_ascii=False) + "\n")
                    self.assertEqual(full["reviewed"], status == "Reviewed")
                    self.assertEqual(full["sha256"], document_sha(json.loads(path.read_text())))
                    if args:
                        self.assertEqual(full["impact"]["tasks"], ["library", "cli"])
                        self.assertEqual(full["impact"]["requirements"], ["unique", "unicode"])
                    else:
                        self.assertNotIn("impact", full)
                    for private in (full["sha256"], full["base_sha"], str(full["planning"]["tokens"]),
                                    "PRIVATE_", "8765432", "python3", "SIGN_OFF", "CHALLENGE_VERDICT",
                                    "sha256", "tokens", "argv"):
                        self.assertNotIn(private, out)

    def test_owner_compares_blueprint_and_reviewed_leaf_task(self):
        command = ("analyze", "--blueprint", self.blueprint.name, "--task", "cli")
        code, raw, err = self.owner_cli(*command)
        self.assertEqual((code, err), (0, ""))
        graph = json.loads(self.reviewed.read_text())["architect"]["graph"]
        impact = dict(tasks=["cli"], requirements=["unicode"], groups=["tool"], critical=True)
        self.assertEqual(json.loads(raw), dict(graph, approved=False, impact=impact))

        code, body, err = self.owner_cli(*command, "--outline")
        self.assertEqual((code, err), (0, ""))
        self.assertIn("Critical path  library → cli", body)
        self.assertTrue(body.endswith("Change impact\n  Tasks  cli\n  Requirements  unicode\n"), body)
        header = ("Reviewed · Review does not mean approval.\n"
                  f"7 gates · {a.check_counts(json.loads(self.blueprint.read_text()))['distinct_commands']} distinct check commands.\n"
                  "Omit --outline to view the full JSON before consent.\n\n")
        self.assertEqual(self.owner_cli("inspect", "--file", self.reviewed.name, "--outline", "--task", "cli"),
                         (0, header + body, ""))

    def test_file_errors_match_default_inspection(self):
        malformed = self.root / "unfinished draft.json"
        malformed.write_text('{"blueprint":')
        for path in (malformed, self.root / "missing.json"):
            with self.subTest(path=path.name):
                command = ("inspect", "--file", path.name)
                original = self.owner_cli(*command)
                self.assertEqual(original[:2], (1, ""))
                self.assertTrue(original[2].strip())
                self.assertNotIn("Traceback", original[2])
                self.assertEqual(self.owner_cli(*command, "--outline"), original)

    def test_owner_errors_have_no_stdout(self):
        for path, args, reason in self.failures():
            for flags in ([], ["--outline"]):
                with self.subTest(path=path.name, flags=flags, reason=reason):
                    result = self.owner_cli("inspect", "--file", path.name, *flags, *args)
                    self.assertEqual(result, (1, "", f"architect: {reason}\n"))


if __name__ == "__main__":
    unittest.main()
