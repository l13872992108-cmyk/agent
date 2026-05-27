#!/usr/bin/env python3

import json
import subprocess
import tempfile
import unittest
from pathlib import Path


SCRIPT = Path(__file__).with_name("build_isochrones.py")


class BuildIsochronesTest(unittest.TestCase):
    def test_dry_run_generates_manifest(self) -> None:
        payload = {
            "origin": {"name": "新都路地块", "lng": 116.3585, "lat": 40.0445},
            "thresholds_minutes": [30, 45, 60],
            "travel_modes": ["driving", "transit"],
            "anchors": [
                {"name": "上地", "lng": 116.3201, "lat": 40.0418, "sector": "上地"},
                {"name": "中关村", "lng": 116.316, "lat": 39.9834, "sector": "中关村"},
            ],
        }
        with tempfile.TemporaryDirectory() as tempdir:
            config_path = Path(tempdir) / "config.json"
            output_path = Path(tempdir) / "manifest.json"
            config_path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")

            completed = subprocess.run(
                ["python3", str(SCRIPT), "--config", str(config_path), "--dry-run", "--output", str(output_path)],
                capture_output=True,
                text=True,
            )

            self.assertEqual(completed.returncode, 0, msg=completed.stderr)
            manifest = json.loads(output_path.read_text(encoding="utf-8"))
            self.assertEqual(manifest["origin"]["name"], "新都路地块")
            self.assertEqual(manifest["thresholds_minutes"], [30, 45, 60])
            self.assertEqual(manifest["travel_modes"], ["driving", "transit"])
            self.assertEqual(len(manifest["anchors"]), 2)
            self.assertEqual(manifest["status"], "dry-run")

    def test_execute_mode_generates_reachability_output(self) -> None:
        payload = {
            "origin": {"name": "新都路地块", "lng": 116.3585, "lat": 40.0445},
            "thresholds_minutes": [30, 45, 60],
            "travel_modes": ["driving", "transit"],
            "anchors": [
                {"name": "上地", "lng": 116.3201, "lat": 40.0418, "sector": "上地"},
                {"name": "中关村", "lng": 116.3160, "lat": 39.9834, "sector": "中关村"}
            ]
        }
        mock_responses = {
            "driving|上地": {"route": {"paths": [{"duration": "1320", "distance": "9800"}]}},
            "driving|中关村": {"route": {"paths": [{"duration": "2580", "distance": "15400"}]}},
            "transit|上地": {"route": {"transits": [{"duration": "1860", "distance": "9100"}]}},
            "transit|中关村": {"route": {"transits": [{"duration": "3120", "distance": "14100"}]}}
        }
        with tempfile.TemporaryDirectory() as tempdir:
            config_path = Path(tempdir) / "config.json"
            response_path = Path(tempdir) / "mock.json"
            output_path = Path(tempdir) / "result.json"
            config_path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
            response_path.write_text(json.dumps(mock_responses, ensure_ascii=False), encoding="utf-8")

            completed = subprocess.run(
                [
                    "python3",
                    str(SCRIPT),
                    "--config",
                    str(config_path),
                    "--output",
                    str(output_path),
                    "--execute",
                    "--api-key",
                    "demo-key",
                    "--mock-response-file",
                    str(response_path),
                ],
                capture_output=True,
                text=True,
            )

            self.assertEqual(completed.returncode, 0, msg=completed.stderr)
            result = json.loads(output_path.read_text(encoding="utf-8"))
            self.assertEqual(result["status"], "executed")
            self.assertEqual(result["anchor_results"]["driving"]["上地"]["band_minutes"], 30)
            self.assertEqual(result["anchor_results"]["driving"]["中关村"]["band_minutes"], 45)
            self.assertEqual(result["anchor_results"]["transit"]["中关村"]["band_minutes"], 60)
            self.assertEqual(result["summary"]["driving"]["reachable_anchor_count"], 2)


if __name__ == "__main__":
    unittest.main()
