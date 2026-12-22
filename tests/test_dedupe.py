"""Offline tests: python3 -m unittest tests.test_dedupe  (no Spotify login needed)."""

import unittest

import dedupe


def track(tid, name, artist="Artist", isrc=None, ms=200_000, album="Album", explicit=False):
    t = {"type": "track", "uri": f"spotify:track:{tid}", "name": name, "duration_ms": ms,
         "artists": [{"name": artist}], "album": {"name": album}, "explicit": explicit}
    if isrc:
        t["external_ids"] = {"isrc": isrc}
    return {"is_local": False, "item": t}


def local(name):
    return {"is_local": True, "item": {"type": "track", "uri": f"spotify:local:{name}", "name": name}}


class FakeSpotify:
    """Pretends to be a playlist. remove_all=False mimics an API that removes only one copy per call."""

    def __init__(self, entries, remove_all=True):
        self.entries = list(entries)
        self.remove_all = remove_all

    def playlist_items(self, _pid):
        return list(self.entries)

    def remove_uris(self, _pid, uris):
        for u in uris:
            if self.remove_all:
                self.entries = [e for e in self.entries if dedupe.entry_uri(e) != u]
            else:
                for i, e in enumerate(self.entries):
                    if dedupe.entry_uri(e) == u:
                        del self.entries[i]
                        break

    def add_uris(self, _pid, uris, position=None):
        new = [track(u.split(":")[-1], "re-added") for u in uris]
        pos = len(self.entries) if position is None else position
        self.entries[pos:pos] = new


class TitleTests(unittest.TestCase):
    def test_same_song_suffixes_stripped(self):
        base = dedupe.normalize_title("Blinding Lights")
        for v in ["Blinding Lights - Single Version", "Blinding Lights (Remastered 2020)",
                  "Blinding Lights - 2011 Remaster", "Blinding Lights (feat. Someone)",
                  "Blinding Lights (Album Version)", "Blinding Lights [Explicit]",
                  "Blinding Lights - Radio Edit"]:
            self.assertEqual(dedupe.normalize_title(v), base, v)

    def test_different_versions_kept_apart(self):
        base = dedupe.normalize_title("Blinding Lights")
        for v in ["Blinding Lights - Live", "Blinding Lights (Acoustic)", "Blinding Lights - Remix",
                  "Blinding Lights (Sped Up)", "Blinding Lights (Instrumental)",
                  "Love Story (Taylor's Version)", "Blinding Lights - Part 2",
                  "Blinding Lights (Live at Wembley) - Remastered"]:
            self.assertNotEqual(dedupe.normalize_title(v), base, v)


class GroupTests(unittest.TestCase):
    def test_finds_all_kinds(self):
        entries = [
            track("a", "Song A"),                                   # 0 keep
            track("b", "Song B", isrc="US1"),                       # 1 keep
            track("a", "Song A"),                                   # 2 exact dup of 0
            track("c", "Song B - Single", isrc="US1", ms=150_000),  # 3 same ISRC as 1
            track("d", "Song C"),                                   # 4 keep
            track("e", "Song C (Album Version)", ms=203_000),       # 5 same title, close length
            track("f", "Song C - Live", ms=260_000),                # 6 different version
            track("g", "Song A", artist="Other Artist"),            # 7 different artist
            local("my-file"),                                       # 8 ignored
            local("my-file"),                                       # 9 ignored
        ]
        groups = sorted(dedupe.find_duplicate_groups(entries))
        self.assertEqual(groups, [[0, 2], [1, 3], [4, 5]])

    def test_same_title_far_lengths_not_merged(self):
        entries = [track("a", "Intro", ms=60_000), track("b", "Intro", ms=200_000)]
        self.assertEqual(dedupe.find_duplicate_groups(entries), [])

    def test_no_dupes(self):
        self.assertEqual(dedupe.find_duplicate_groups([track("a", "X"), track("b", "Y")]), [])


class ExplicitTests(unittest.TestCase):
    def test_explicit_kept_even_when_clean_is_earlier(self):
        entries = [
            track("clean", "Song"),                                 # 0 clean, earlier
            track("x", "Other"),                                    # 1
            track("expl", "Song", explicit=True, ms=201_000),       # 2 explicit, later
        ]
        self.assertEqual(dedupe.find_duplicate_groups(entries), [[2, 0]])
        _, remove, readd, desired = dedupe.plan(entries)
        self.assertEqual(remove, ["spotify:track:clean"])
        self.assertEqual(readd, [])
        self.assertEqual(desired, ["spotify:track:x", "spotify:track:expl"])

    def test_clean_labelled_titles_match(self):
        entries = [track("a", "Song (Clean)"), track("b", "Song - Edited"), track("c", "Song", explicit=True)]
        self.assertEqual(dedupe.find_duplicate_groups(entries), [[2, 0, 1]])

    def test_earliest_explicit_wins_among_several(self):
        entries = [track("a", "Song"), track("b", "Song", explicit=True), track("b", "Song", explicit=True)]
        self.assertEqual(dedupe.find_duplicate_groups(entries), [[1, 0, 2]])

    def test_apply_explicit_with_exact_copies_and_a_clean_one(self):
        entries = [
            track("clean", "Song"),
            track("expl", "Song", explicit=True),
            track("x", "Other"),
            track("expl", "Song", explicit=True),
        ]
        sp = FakeSpotify(entries, remove_all=False)
        ok, _, final = dedupe.apply(sp, "pid", entries)
        self.assertTrue(ok)
        self.assertEqual(final, ["spotify:track:expl", "spotify:track:x"])

    def test_no_explicit_means_earliest_kept(self):
        entries = [track("a", "Song"), track("b", "Song (Clean)")]
        self.assertEqual(dedupe.find_duplicate_groups(entries), [[0, 1]])


class ApplyTests(unittest.TestCase):
    def entries(self):
        return [
            track("a", "Song A"),
            track("x", "Song X"),
            track("a", "Song A"),
            track("b", "Song B", isrc="US1"),
            local("file"),
            track("c", "Song B - Single", isrc="US1"),
            track("a", "Song A"),
            track("y", "Song Y"),
        ]

    def expected(self):
        return ["spotify:track:a", "spotify:track:x", "spotify:track:b", None, "spotify:track:y"]

    def test_apply_when_api_removes_every_copy(self):
        sp = FakeSpotify(self.entries(), remove_all=True)
        ok, desired, final = dedupe.apply(sp, "pid", self.entries())
        self.assertTrue(ok)
        self.assertEqual(final, self.expected())

    def test_apply_when_api_removes_one_copy_at_a_time(self):
        sp = FakeSpotify(self.entries(), remove_all=False)
        ok, desired, final = dedupe.apply(sp, "pid", self.entries())
        self.assertTrue(ok)
        self.assertEqual(final, self.expected())

    def test_untouched_songs_are_never_removed(self):
        sp = FakeSpotify(self.entries())
        _, remove, _, _ = dedupe.plan(self.entries())
        self.assertNotIn("spotify:track:x", remove)
        self.assertNotIn("spotify:track:y", remove)
        self.assertNotIn("spotify:track:b", remove)  # keeper with a single copy stays put


if __name__ == "__main__":
    unittest.main()
