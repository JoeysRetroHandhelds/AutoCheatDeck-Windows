import sys
import types
import unittest
import urllib.error
from unittest import mock

from autocheatdeck import fling, steam
from tests.test_core import read_fixture

WINDOWS = sys.platform == "win32"
if WINDOWS:
    import tkinter as tk

    from autocheatdeck import app

GAME = steam.Game("1", "Test Game", "C:\\Games\\Test", build="2")
RESULT = {"title": "Test Trainer", "url": "https://flingtrainer.com/trainer/test-trainer/"}


class ParseTest(unittest.TestCase):
    def test_downloads_in_either_attribute_order(self):
        old = fling.parse_trainer_page(read_fixture("fling_trainer.html"))
        self.assertEqual(len(old["versions"]), 9)
        new = fling.parse_trainer_page(read_fixture("fling_trainer_2026_12.html"))
        self.assertEqual([v["title"] for v in new["versions"]], [
            "Cyberpunk.2077.v2.0-v2.5.x.Plus.49.Trainer-FLiNG",
            "Cyberpunk.2077.v2.0-v2.5.Plus.46.Trainer.Updated-FLiNG"])
        self.assertEqual(new["versions"][0]["url"], "https://flingtrainer.com/downloads/cO_oxS1mtuXQYyyJR7iJMQ,,")

    def test_page_is_found_when_the_search_misses_it(self):
        def fetch(url):
            if "?s=" in url:
                return "<html></html>"
            if url.endswith("/trainer/the-last-of-us-part-i-trainer/"):
                return read_fixture("fling_trainer.html")
            raise urllib.error.HTTPError(url, 404, "Not Found", None, None)

        with mock.patch.object(fling, "_fetch_text", side_effect=fetch):
            found = fling.search("The Last of Us\u2122 Part I")
            self.assertEqual(fling.exact_match("The Last of Us\u2122 Part I", found), found[0])
            self.assertEqual(fling.search("No Such Game"), [])

    def test_search_leaves_out_the_sidebar(self):
        results = fling.parse_search(read_fixture("fling_search_2026_12.html"))
        self.assertEqual([r["title"] for r in results], ["Mount & Blade II: Bannerlord Trainer"])


class ExactMatchTest(unittest.TestCase):
    def match(self, name: str, *titles: str) -> str | None:
        found = fling.exact_match(name, [{"title": t, "url": t} for t in titles])
        return found["title"] if found else None

    def test_clear_matches(self):
        self.assertEqual(self.match("DOOM Eternal\u2122", "DOOM Trainer", "DOOM Eternal Trainer"),
                         "DOOM Eternal Trainer")
        self.assertEqual(self.match("Cyberpunk 2077: Ultimate Edition", "Cyberpunk 2077 Trainer"),
                         "Cyberpunk 2077 Trainer")
        self.assertEqual(self.match("Control Ultimate Edition", "Control Trainer", "Control Ultimate Edition Trainer"),
                         "Control Ultimate Edition Trainer")
        self.assertEqual(self.match("Mount & Blade II: Bannerlord", "Mount and Blade II Bannerlord Trainer"),
                         "Mount and Blade II Bannerlord Trainer")

    def test_unclear_ones_are_left_to_the_user(self):
        self.assertIsNone(self.match("ELDEN RING", "Elden Ring Shadow of the Erdtree Trainer"))
        self.assertIsNone(self.match("DOOM: The Dark Ages", "DOOM Trainer"))  # a subtitle is another game
        self.assertIsNone(self.match("Skyrim Special Edition", "Skyrim Trainer"))  # a separate build
        self.assertIsNone(self.match("Hades", "Hades Trainer", "HADES Trainer"))
        self.assertIsNone(self.match("\u539f\u795e", "Hades Trainer"))
        self.assertIsNone(self.match("\u2122", "Trainer"))


@unittest.skipUnless(WINDOWS, "needs Windows")
class GetTrainerTest(unittest.TestCase):
    RESULTS = [{"title": "Test Game Trainer", "url": RESULT["url"]}, RESULT]
    VERSIONS = {"versions": [{"title": "new", "url": "n"}, {"title": "old", "url": "o"}], "lastUpdated": None}

    def run_it(self, answer, name="Test Game", hidden=False):
        game = steam.Game("1", name, "C:\\x")
        fake = mock.Mock(by_id={"1": game}, _finding=False, hidden=hidden)
        fake.selected_appid.return_value = "1"
        fake.msg.askyesnocancel.return_value = answer
        fake.run_bg = lambda work, done, status="", failed=None: done(work())
        with mock.patch.object(fling, "search", return_value=self.RESULTS), \
                mock.patch.object(fling, "list_versions", return_value=self.VERSIONS), \
                mock.patch.object(app, "TrainerFinder") as finder:
            app.App.get_trainer(fake)
        self.assertFalse(fake._finding)
        return fake, finder

    def test_yes_installs_the_newest(self):
        fake, finder = self.run_it(True)
        self.assertEqual(fake.install_trainer.call_args.args[1:], (self.RESULTS[0], self.VERSIONS["versions"][0]))
        finder.assert_not_called()

    def test_no_shows_the_list_and_cancel_does_nothing(self):
        fake, finder = self.run_it(False)
        fake.install_trainer.assert_not_called()
        self.assertEqual(finder.call_args.args[2], self.RESULTS)
        fake, finder = self.run_it(None)
        fake.install_trainer.assert_not_called()
        finder.assert_not_called()

    def test_unclear_match_shows_the_list_without_asking(self):
        fake, finder = self.run_it(True, name="Something Else")
        fake.msg.askyesnocancel.assert_not_called()
        finder.assert_called_once()

    def test_nothing_opens_while_in_the_tray(self):
        fake, finder = self.run_it(True, hidden=True)
        fake.msg.askyesnocancel.assert_not_called()
        finder.assert_not_called()


@unittest.skipUnless(WINDOWS, "needs Windows")
class NeighbourTest(unittest.TestCase):
    def test_moves_by_position(self):
        # a b
        # c d
        #  e   (full width)
        a, b, c, d, e = (mock.Mock(**{"winfo_rootx.return_value": x, "winfo_rooty.return_value": y})
                         for x, y in ((0, 0), (9, 0), (0, 5), (9, 5), (0, 10)))
        moves = {(a, "right"): b, (a, "down"): c, (a, "left"): None, (a, "up"): None, (b, "down"): d,
                 (b, "left"): a, (b, "right"): None, (d, "down"): e, (e, "up"): c, (e, "down"): None, (a, "b"): None}
        for (widget, direction), expected in moves.items():
            self.assertIs(app.neighbour(widget, [a, b, c, d, e], direction), expected)


@unittest.skipUnless(WINDOWS, "needs Windows")
class PlayTest(unittest.TestCase):
    def play(self, option_on=False, trainer_starts=True):
        fake = mock.Mock(_steam_trainer_games={"1"} if option_on else set())
        fake._launch_now.return_value = trainer_starts
        with mock.patch.object(steam.os, "startfile") as startfile:
            app.App.play_with_trainer(fake, GAME, "t.exe")
        return fake._launch_now, startfile

    def test_starts_both(self):
        launch, startfile = self.play()
        launch.assert_called_once_with("1", "t.exe")
        startfile.assert_called_once_with("steam://rungameid/1")

    def test_steam_option_already_starts_the_trainer(self):
        launch, startfile = self.play(option_on=True)
        launch.assert_not_called()
        startfile.assert_called_once()

    def test_game_is_not_started_without_its_trainer(self):
        _, startfile = self.play(trainer_starts=False)
        startfile.assert_not_called()


@unittest.skipUnless(WINDOWS, "needs Windows")
class UpdateCheckTest(unittest.TestCase):
    def test_no_downloads_is_not_up_to_date(self):
        entry = {"title": "Old", "pageUrl": RESULT["url"], "gameBuild": "1"}
        fake = mock.Mock(by_id={"1": GAME}, root=None)
        fake.cfg.game.return_value = entry
        fake.run_bg = lambda work, done, status="": done({"versions": [], "lastUpdated": None})
        app.App.check_trainer_update(fake, "1")
        fake.msg.showerror.assert_called_once()
        fake.msg.showinfo.assert_not_called()
        fake.cfg.set_game.assert_not_called()  # the "Game updated" warning stays


@unittest.skipUnless(WINDOWS, "needs Windows")
class SteamOptionTest(unittest.TestCase):
    def controls(self, installed: bool, option_on: bool) -> mock.Mock:
        fake = mock.Mock(by_id={"1": GAME}, _shown_appid=None, app_dir="C:\\App",
                         _steam_trainer_games={"1"} if option_on else set())
        fake.selected_appid.return_value = "1"
        fake._focusables.return_value = []
        fake._has_newer.return_value = False
        fake.cfg.game.return_value = {"title": "T", "path": __file__} if installed else None
        with mock.patch.object(app, "ttk"):
            app.App._show_selected(fake)
        return fake._steam_launch_controls

    def test_box_stays_while_the_option_is_on(self):
        self.controls(installed=False, option_on=True).assert_called_once_with(GAME)
        self.controls(installed=True, option_on=False).assert_called_once_with(GAME)
        self.controls(installed=False, option_on=False).assert_not_called()


@unittest.skipUnless(WINDOWS, "needs Windows")
class FailedLookupTest(unittest.TestCase):
    def setUp(self):
        self.root = tk.Tk()
        self.root.withdraw()
        self.addCleanup(self.root.destroy)
        self.errors = []

        def run_bg(work, done, status="", failed=None, on_error=None):
            try:
                result = work()
            except Exception as e:
                on_error(e)
                return
            done(result)

        self.app = types.SimpleNamespace(root=self.root, px=int, run_bg=run_bg, _bg_failed=self.errors.append)

    def finder(self):
        # Never shown: a real window would steal the focus.
        with mock.patch.object(app.TrainerFinder, "transient", lambda w, _: w.withdraw()):
            return app.TrainerFinder(self.app, GAME)

    def test_failed_search_says_so(self):
        with mock.patch.object(fling, "search", side_effect=OSError("offline")):
            finder = self.finder()
        self.assertIn("failed", finder.heading.cget("text"))
        self.assertEqual(len(self.errors), 1)

    def test_failed_versions_can_be_tried_again(self):
        with mock.patch.object(fling, "search", return_value=[RESULT]):
            finder = self.finder()
        with mock.patch.object(fling, "list_versions", side_effect=OSError("offline")):
            finder.choose()
        self.assertIn("Couldn't load", finder.heading.cget("text"))
        versions = {"versions": [{"title": "v1", "url": "u"}], "lastUpdated": None}
        with mock.patch.object(fling, "list_versions", return_value=versions):
            finder.choose()
        self.assertEqual(finder.listbox.get(0, "end"), ("v1",))


if __name__ == "__main__":
    unittest.main()
