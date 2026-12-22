import sys
import types
import unittest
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

    def test_search_leaves_out_the_sidebar(self):
        results = fling.parse_search(read_fixture("fling_search_2026_12.html"))
        self.assertEqual([r["title"] for r in results], ["Mount & Blade II: Bannerlord Trainer"])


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
        fake.cfg.game.return_value = {"title": "T", "path": __file__} if installed else None
        with mock.patch.object(app, "ttk"):
            app.App._show_selected(fake)
        return fake._steam_launch_controls

    def test_box_stays_while_the_option_is_on(self):
        self.controls(installed=False, option_on=True).assert_called_once_with(GAME, False)
        self.controls(installed=True, option_on=False).assert_called_once_with(GAME, True)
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
