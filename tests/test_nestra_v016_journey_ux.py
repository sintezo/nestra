"""v0.16.0 tests for multimodal `--image` parity, `ux-journey` CHALLENGE lens, and UNVERIFIED verdicts."""

from __future__ import annotations

import io
import json
import os
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

SCRIPT_DIR = Path(__file__).resolve().parents[1] / "skill" / "scripts"
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import nestra_common as nc
import nestra_run as nr
import run_astra
import run_neon


_TINY_PNG = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
    b"\x08\x02\x00\x00\x00\x90wS\xde\x00\x00\x00\x0cIDATx\x9cc\xf8\xcf\xc0"
    b"\x00\x00\x03\x01\x01\x00\x18\xdd\x8d\xb0\x00\x00\x00\x00IEND\xaeB`\x82"
)


class JourneyOwnerActionTests(unittest.TestCase):
    def test_only_exact_climb_actions_are_allowed_in_mixed_journeys(self):
        import runpy
        script = SCRIPT_DIR.parents[1] / "apps/NestraMobile/scripts/live_simulator_server.py"
        check = runpy.run_path(str(script))["check_journey_actions"]
        history = [[200, "/api/v1/interventions/propose-one"]]
        check(history, {}, 0)
        meta = {"threads": {"chat": {"draft_id": "draft-1", "run_key": "run-1"}},
                "actions": [{"run_key": "run-1", "action": action}
                            for action in ("pause", "resume", "finish", "keep")]}
        requests = history + [[201, "/api/v1/drafts/draft-1/approve"],
                              [200, "/api/v1/runs/run-1/actions/start"],
                              [200, "/api/v1/runs/run-1/climb"]] + [
                                  [200, "/api/v1/runs/run-1/actions/climb"]] * 4
        check(requests, meta, 1)
        for route in ["drafts/draft-10/approve", "runs/run-1/actions/start",
                      "runs/run-1/actions/answer", "runs/run-1/actions/resume"]:
            with self.assertRaises(SystemExit):
                check(requests + [[200, "/api/v1/" + route]], meta, 1)
        with self.assertRaises(SystemExit):
            check(requests, {**meta, "actions": meta["actions"][::-1]}, 1)
        with self.assertRaises(SystemExit):
            check(history + [[201, "/api/v1/drafts/draft-1/approve"]], {}, 0)


class MultimodalImageParityTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="nestra-v016-test-"))
        self.ws = self.tmp / "ws"
        self.ws.mkdir()
        self.img_dir = self.tmp / "evidence"
        self.img_dir.mkdir()
        self.img1 = self.img_dir / "storyboard_onboarding_light.png"
        self.img2 = self.img_dir / "storyboard_onboarding_dark.png"
        self.img1.write_bytes(_TINY_PNG)
        self.img2.write_bytes(_TINY_PNG)

    def tearDown(self) -> None:
        import shutil
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_ux_journey_lens_registered_in_both_bridges(self) -> None:
        self.assertIn("ux-journey", nc.CHALLENGE_LENSES)
        lens_text = nc.CHALLENGE_LENSES["ux-journey"]
        self.assertIn("UNVERIFIED", lens_text)
        self.assertIn("FIX_REQUIRED", lens_text)
        self.assertIn("advisory", lens_text.lower())

        args_neon = run_neon.parse_args(["--task", "review", "--lens", "ux-journey", "--image", str(self.img1)])
        args_astra = run_astra.parse_args(["--task", "review", "--lens", "ux-journey", "--image", str(self.img1)])
        self.assertEqual(args_neon.lens, "ux-journey")
        self.assertEqual(args_astra.lens, "ux-journey")
        self.assertEqual(args_neon.image, [str(self.img1)])

    def test_validate_image_paths_fail_closed(self) -> None:
        resolved = nc.validate_image_paths([str(self.img1), str(self.img1), str(self.img2)])
        self.assertEqual(resolved, [str(self.img1.resolve()), str(self.img2.resolve())])

        with self.assertRaises(ValueError):
            nc.validate_image_paths([str(self.tmp / "missing.png")])

        bad_ext = self.img_dir / "notes.txt"
        bad_ext.write_text("not an image", encoding="utf-8")
        with self.assertRaises(ValueError):
            nc.validate_image_paths([str(bad_ext)])

        empty_png = self.img_dir / "empty.png"
        empty_png.write_bytes(b"")
        with self.assertRaises(ValueError):
            nc.validate_image_paths([str(empty_png)])

    def test_run_neon_attaches_add_dir_and_multimodal_prompt(self) -> None:
        fake_agy = self.tmp / "fake_agy.py"
        capture_file = self.tmp / "captured.json"
        fake_agy.write_text(
            f"#!{sys.executable}\n"
            "import json, sys\n"
            "payload = sys.stdin.read()\n"
            f"open({str(capture_file)!r}, 'w', encoding='utf-8').write(json.dumps({{'argv': sys.argv[1:], 'stdin': payload}}))\n"
            "print(json.dumps({'event': 'result', 'result': {'status': 'SUCCESS', 'response': 'CHALLENGE_VERDICT: APPROVE'}}), flush=True)\n",
            encoding="utf-8",
        )
        fake_agy.chmod(0o755)

        env = dict(os.environ)
        env.pop("NESTRA_DEPTH", None)
        env["NESTRA_AGY_BIN"] = str(fake_agy)
        proc = subprocess.run(
            [
                sys.executable,
                str(SCRIPT_DIR / "run_neon.py"),
                "--workspace",
                str(self.ws),
                "--nestra-mode",
                "CHALLENGE",
                "--lens",
                "ux-journey",
                "--image",
                str(self.img1),
                "--image",
                str(self.img2),
                "--task",
                "Inspect the journey storyboards.",
            ],
            env=env,
            capture_output=True,
            text=True,
            timeout=30,
        )
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        captured = json.loads(capture_file.read_text(encoding="utf-8"))
        argv = captured["argv"]
        # External image directory added exactly once despite two images in that directory.
        add_dirs = [argv[i + 1] for i in range(len(argv) - 1) if argv[i] == "--add-dir"]
        self.assertEqual(add_dirs, [str(self.img_dir.resolve())])
        user_msg = json.loads(captured["stdin"])["message"]["content"]
        self.assertIn("ATTACHED VISUAL EVIDENCE", user_msg)
        self.assertIn(str(self.img1.resolve()), user_msg)
        self.assertIn(str(self.img2.resolve()), user_msg)
        self.assertIn("CHALLENGE_VERDICT: UNVERIFIED", user_msg)


class JourneyChallengeGateTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="nestra-v016-gate-"))
        self.state_dir = self.tmp / "state"
        self.ev_dir = self.state_dir / "evidence"
        self.ev_dir.mkdir(parents=True)

    def tearDown(self) -> None:
        import shutil
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_discover_visual_evidence_prioritizes_storyboards_and_refuses_symlinks(self) -> None:
        outside = self.tmp / "secret.png"
        outside.write_bytes(_TINY_PNG)
        (self.ev_dir / "storyboard_00_escape.png").symlink_to(outside)

        sb = self.ev_dir / "storyboard_01_onboarding_light.png"
        sb.write_bytes(_TINY_PNG)
        shot = self.ev_dir / "living_eyes_01_command.png"
        shot.write_bytes(_TINY_PNG)
        (self.ev_dir / "journey_manifest.json").write_text(
            json.dumps({
                "git_sha": "abc1234",
                "device": "iPhone 17 Pro",
                "scopes": ["read", "chat", "decide"],
                "journeys": [{
                    "id": "onboarding_pairing",
                    "appearance": "light",
                    "storyboard": sb.name,
                    "steps": [{
                        "step": 1,
                        "screen": "Onboarding",
                        "action": "Launch unpaired",
                        "mean_luma": 235,
                        "delta_luma": 0,
                        "appearance_jump_hint": False,
                    }, {
                        "step": 2,
                        "screen": "QR Scanner",
                        "action": "Tap Scan Mac QR",
                        "mean_luma": 18,
                        "delta_luma": -217,
                        "appearance_jump_hint": True,
                    }],
                }],
            }),
            encoding="utf-8",
        )

        images, summary = nr._discover_visual_challenge_evidence(self.state_dir)
        self.assertEqual(images, [str(sb.resolve()), str(shot.resolve())])
        self.assertIn("ADVISORY appearance_jump_hint", summary)
        self.assertIn("onboarding_pairing", summary)

    def test_unverified_and_blocked_verdicts_fail_closed(self) -> None:
        res_unv = nr.BoundedResult(0, "Could not inspect PNGs.\nCHALLENGE_VERDICT: UNVERIFIED\n", "", 1.0, False, False, None)
        parsed_unv = nr._challenge_verdict(res_unv, "/tmp/ev.txt", 1.0)
        self.assertFalse(parsed_unv["ok"])
        self.assertTrue(parsed_unv["unverified"])
        self.assertEqual(parsed_unv["reason"], "challenge_unverified_rc_0")

        res_blk = nr.BoundedResult(0, "Theme jump P1.\nCHALLENGE_VERDICT: BLOCKED\n", "", 1.0, False, False, None)
        parsed_blk = nr._challenge_verdict(res_blk, "/tmp/ev.txt", 1.0)
        self.assertFalse(parsed_blk["ok"])
        self.assertFalse(parsed_blk["unverified"])
        self.assertEqual(parsed_blk["reason"], "challenge_fix_required_rc_0")

        res_ok = nr.BoundedResult(0, "All flows cohesive.\nCHALLENGE_VERDICT: APPROVE\n", "", 1.0, False, False, None)
        parsed_ok = nr._challenge_verdict(res_ok, "/tmp/ev.txt", 1.0)
        self.assertTrue(parsed_ok["ok"])


if __name__ == "__main__":
    unittest.main()
