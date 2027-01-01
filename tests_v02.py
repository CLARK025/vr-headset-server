"""Tests for the isolated v0.2 own-app session simulation."""
import json
import subprocess
import sys
import unittest
from pathlib import Path
from simulator_v02 import Simulation


class OwnAppSimulation(unittest.TestCase):
    def setUp(self):
        self.s = Simulation(["one","two"])

    def test_group_pause_resume_return(self):
        self.s.command("start",["one","two"])
        self.s.command("pause",["one","two"])
        self.assertEqual(self.s.players["one"].scene,"paused")
        self.s.command("resume",["one"])
        self.assertEqual(self.s.players["one"].scene,"game")
        self.assertEqual(self.s.players["two"].scene,"paused")
        self.s.command("return_to_lobby",["one","two"])
        self.assertTrue(all(x.scene=="lobby" for x in self.s.players.values()))

    def test_warning_is_individual_and_plain_text(self):
        self.s.command("warn",["two"],{"message":"Пожалуйста, соблюдайте правила"})
        self.assertFalse(self.s.players["one"].last_warning)
        self.assertIn("правила",self.s.players["two"].last_warning)
        with self.assertRaises(ValueError):
            self.s.command("warn",["two"],{"message":"x\n"})

    def test_height_request_requires_individual_confirmation(self):
        self.s.command("calibrate_height",["one","two"],{"height_cm":145})
        self.assertIsNone(self.s.players["one"].avatar_height_cm)
        self.s.players["one"].confirm_height_locally(True)
        self.s.players["two"].confirm_height_locally(False)
        self.assertEqual(self.s.players["one"].avatar_height_cm,145)
        self.assertIsNone(self.s.players["two"].avatar_height_cm)
        self.assertTrue(all(x.pending_height_cm is None for x in self.s.players.values()))

    def test_height_range_integrity(self):
        for height in [-1,221,True,79,"145",float("inf")]:
            with self.assertRaises(ValueError):
                self.s.command("calibrate_height",["one"],{"height_cm":height})
        self.assertIsNone(self.s.players["one"].pending_height_cm)
        self.s.command("calibrate_height",["one"],{"height_cm":80})
        self.s.players["one"].confirm_height_locally(True)
        self.assertEqual(self.s.players["one"].avatar_height_cm,80)

    def test_group_atomic_and_no_active_game_calibration(self):
        self.s.command("start",["two"])
        with self.assertRaises(ValueError):
            self.s.command("calibrate_height",["one","two"],{"height_cm":150})
        self.assertIsNone(self.s.players["one"].pending_height_cm)
        with self.assertRaises(ValueError):
            self.s.command("pause",["one","two"])
        self.assertEqual(self.s.players["two"].scene,"game")

    def test_local_stop_cannot_be_overridden(self):
        self.s.command("start",["one","two"])
        self.s.players["one"].stop_locally()
        self.assertFalse(self.s.players["one"].opted_in)
        with self.assertRaises(ValueError):
            self.s.command("start",["one"])
        self.assertEqual(self.s.players["one"].scene,"lobby")
        self.assertEqual(self.s.players["two"].scene,"game")

    def test_pending_height_cancelled_on_lobby_return(self):
        self.s.command("calibrate_height",["one"],{"height_cm":160})
        self.s.command("return_to_lobby",["one"])
        with self.assertRaises(ValueError):
            self.s.players["one"].confirm_height_locally(True)

    def test_unknown_commands_rejected(self):
        with self.assertRaises(ValueError):
            self.s.command("launch_package",["one"],{"package":"other.app"})
        self.assertEqual(self.s.players["one"].scene,"lobby")

    def test_cli_entrypoint(self):
        commands = [
            {"action":"calibrate_height","devices":["one","two"],"payload":{"height_cm":145}},
            {"local":"confirm_height","player":"one","accept":True},
            {"local":"confirm_height","player":"two","accept":False},
            {"action":"start","devices":["one","two"]},
            {"action":"pause","devices":["one"]},
            {"action":"return_to_lobby","devices":["one","two"]},
        ]
        run=subprocess.run([sys.executable,str(Path(__file__).with_name("simulator_v02.py")),"--players","one","two"],
                           input="\n".join(map(json.dumps,commands))+"\n",text=True,capture_output=True,check=True)
        snapshots=[json.loads(line) for line in run.stdout.splitlines()]
        self.assertTrue(snapshots[0]["simulated"])
        self.assertTrue(all(item["ok"] for item in snapshots[1:]))
        self.assertEqual(snapshots[-1]["state"][0]["avatar_height_cm"],145)
        self.assertEqual(snapshots[-1]["state"][1]["avatar_height_cm"],None)
        self.assertTrue(all(x["scene"]=="lobby" for x in snapshots[-1]["state"]))


if __name__=="__main__":
    unittest.main(verbosity=2)
