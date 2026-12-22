"""Offline tests for dashboard_data.py and drive_sync.py: python3 -m unittest tests.test_dashboard_data"""

import json
import os
import tempfile
import unittest
from unittest import mock

import dashboard_data
import drive_sync


def _report(at="2026-11-04T20:00:00"):
    song = {"rank": 1, "name": "Song A", "artists": "Artist, Guest", "points": 3, "plays": 3, "skips": 0,
            "skip_rate": 0.0, "length_s": 200, "added_at": "2026-10-30T10:00:00Z", "last_played": at,
            "flagged": False, "in_playlist": True, "uri": "spotify:track:a"}
    return {"generated_at": at, "songs": [song], "played_elsewhere": []}


class DashboardDataTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        with open(os.path.join(self.dir, "report.json"), "w") as f:
            json.dump(_report(), f)
        with open(os.path.join(self.dir, "events.jsonl"), "w") as f:
            f.write(json.dumps({"time": "2026-11-04T19:00:00", "type": "play", "uri": "spotify:track:a",
                                "name": "Song A", "artists": "Artist, Guest", "listened_s": 190}) + "\n")
        with open(os.path.join(self.dir, "outside.jsonl"), "w") as f:
            f.write(json.dumps({"time": "2026-11-04T19:05:00", "type": "skip", "uri": "spotify:track:b",
                                "name": "Song B", "artists": "Other", "listened_s": 3}) + "\n")

    def test_listening_is_compact_and_keeps_both_logs(self):
        with open(dashboard_data.build(self.dir)["listening"]) as f:
            listening = json.load(f)
        self.assertEqual(listening["cols"], ["time", "where", "type", "artist", "listened_s"])
        self.assertEqual(listening["rows"], [["2026-11-04T19:00:00", "playlist", "play", "Artist", 190],
                                             ["2026-11-04T19:05:00", "outside", "skip", "Other", 3]])

    def test_one_ranking_saved_per_day_and_today_ends_the_history(self):
        self.assertIsNotNone(dashboard_data.save_daily_ranking(_report(), self.dir))
        self.assertIsNone(dashboard_data.save_daily_ranking(_report("2026-11-04T23:00:00"), self.dir))
        with open(dashboard_data.build(self.dir)["rankings"]) as f:
            rankings = json.load(f)
        self.assertEqual(rankings["snapshots"], ["2026-11-04T20:00:00", "2026-11-04T20:00:00"])
        self.assertEqual(rankings["rows"], [[0, "spotify:track:a", 1], [1, "spotify:track:a", 1]])

    def test_sync_uploads_only_what_changed(self):
        with open(os.path.join(self.dir, "drive_files.json"), "w") as f:
            json.dump({"songs": "id-songs", "listening": "id-listening"}, f)
        sent = []
        with mock.patch.multiple(drive_sync, DATA=self.dir,
                                 FILES_PATH=os.path.join(self.dir, "drive_files.json"),
                                 STATE_PATH=os.path.join(self.dir, "drive_uploaded.json")):
            first = drive_sync.sync(upload=lambda fid, body, tok: sent.append(fid), token=lambda: "t")
            second = drive_sync.sync(upload=lambda fid, body, tok: sent.append(fid), token=lambda: "t")
        self.assertEqual(first, ["listening", "songs"])  # files with no Drive id aren't sent
        self.assertEqual(second, [])
        self.assertEqual(sorted(sent), ["id-listening", "id-songs"])


    def test_report_is_rebuilt_only_after_new_listening_or_an_hour(self):
        report = os.path.join(self.dir, "report.json")
        events = os.path.join(self.dir, "events.jsonl")
        with mock.patch.object(drive_sync, "DATA", self.dir):
            os.utime(events, (1000, 1000))
            os.utime(os.path.join(self.dir, "outside.jsonl"), (1000, 1000))
            os.utime(report, (2000, 2000))
            self.assertFalse(drive_sync.report_is_stale(now=2000 + 600))
            self.assertTrue(drive_sync.report_is_stale(now=2000 + 3601))
            os.utime(events, (2500, 2500))  # a play or skip since the report
            self.assertTrue(drive_sync.report_is_stale(now=2600))


    def test_genres_come_from_the_settings_file(self):
        path = os.path.join(self.dir, "genres.json")
        self.assertEqual(dashboard_data.load_genres(path), {})  # no file: everyone is "Other"
        with open(path, "w") as f:
            json.dump({"Pop": ["Artist"], "Indie": ["Other Band"]}, f)
        self.assertEqual(dashboard_data.genre_rows(dashboard_data.load_genres(path)),
                         [{"artist": "Artist", "genre": "Pop"}, {"artist": "Other Band", "genre": "Indie"}])

    def test_example_genres_file_is_valid(self):
        example = dashboard_data.load_genres(os.path.join(dashboard_data.HERE, "genres.example.json"))
        self.assertTrue(example)
        self.assertTrue(all(isinstance(a, list) and all(isinstance(x, str) for x in a) for a in example.values()))

if __name__ == "__main__":
    unittest.main()
