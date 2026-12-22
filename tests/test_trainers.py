import json
import os
import sys
import tempfile
import unittest
from unittest import mock

from autocheatdeck import config, fling, steam
from tests.test_core import FakeResponse

WINDOWS = sys.platform == "win32"
if WINDOWS:
    from autocheatdeck import app

GAME = steam.Game("1", "Test Game", "C:\\Games\\Test", build="2")
PAGE = "https://flingtrainer.com/trainer/test-trainer/"


@unittest.skipUnless(WINDOWS, "needs Windows")
class TrainerFilesTest(unittest.TestCase):
    """The real config and file handling in a temporary data folder; only the window is faked."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.data = os.path.join(self.tmp.name, "data")
        os.makedirs(self.data)
        patch = mock.patch.object(config, "data_dir", return_value=self.data)
        patch.start()
        self.addCleanup(patch.stop)
        self.cfg = config.Config()
        self.app = self.fake_app()

    def fake_app(self):
        fake = mock.Mock(cfg=self.cfg, by_id={"1": GAME}, games=[GAME], root=None, _downloading=set(), _newest={},
                         _checking=False, _steam_trainer_games=set())
        fake.run_bg = lambda work, done, status="", failed=None: done(work())
        for name in ("_older_exe", "_has_newer", "install_trainer", "restore_older", "remove_trainer",
                     "_trainer_mark", "check_all_trainers"):
            setattr(fake, name, getattr(app.App, name).__get__(fake))
        return fake

    def install(self, title: str, page: str = PAGE):
        response = FakeResponse(b"MZ" + title.encode(), "https://flingtrainer.com/f/{}.exe".format(title))
        with mock.patch.object(fling, "_get", return_value=response):
            self.app.install_trainer(GAME, {"url": page}, {"title": title, "url": "https://flingtrainer.com/x"})

    def current(self) -> tuple[str, bytes]:
        entry = self.cfg.game("1")
        with open(entry["path"], "rb") as f:
            return entry["title"], f.read()

    def test_previous_version_goes_back_and_forth(self):
        self.install("v1")
        self.assertIsNone(self.app._older_exe("1", self.cfg.game("1")))
        self.install("v2")
        self.assertEqual(self.current(), ("v2", b"MZv2"))
        self.app.restore_older(GAME)
        self.assertEqual(self.current(), ("v1", b"MZv1"))
        self.app.restore_older(GAME)
        self.assertEqual(self.current(), ("v2", b"MZv2"))
        self.app.msg.showerror.assert_not_called()

    def test_downloading_the_same_version_again_keeps_the_previous_one(self):
        self.install("v1")
        self.install("v2")
        os.remove(self.cfg.game("1")["path"])  # taken by Windows Security
        self.install("v2")
        self.app.restore_older(GAME)
        self.assertEqual(self.current(), ("v1", b"MZv1"))

    def test_only_one_previous_version_is_kept(self):
        for title in ("v1", "v2", "v3"):
            self.install(title)
        self.assertEqual(sorted(os.listdir(os.path.join(self.data, "trainers"))), ["1", "1.older"])
        self.assertEqual(self.cfg.game("1")["previous"]["title"], "v2")
        self.assertNotIn("previous", self.cfg.game("1")["previous"])

    def test_failed_swap_changes_nothing(self):
        self.install("v1")
        self.install("v2")
        with mock.patch.object(fling.os, "rename", side_effect=PermissionError("in use")):
            self.app.restore_older(GAME)
        self.app.msg.showerror.assert_called_once()
        self.assertEqual(self.current(), ("v2", b"MZv2"))

    def test_remove_takes_the_previous_one_too(self):
        self.install("v1")
        self.install("v2")
        self.app.remove_trainer("1")
        self.assertEqual(os.listdir(os.path.join(self.data, "trainers")), [])
        self.assertIsNone(self.cfg.game("1"))

    def test_trainers_are_found_after_the_folder_moves(self):
        self.install("v1")
        self.install("v2")
        moved = os.path.join(self.tmp.name, "Moved Here", "data")
        os.makedirs(os.path.dirname(moved))
        os.rename(self.data, moved)
        with mock.patch.object(config, "data_dir", return_value=moved):
            self.cfg = config.Config()
            self.app = self.fake_app()
            self.assertEqual(self.current(), ("v2", b"MZv2"))
            self.assertTrue(self.cfg.game("1")["path"].startswith(moved))
            self.app.restore_older(GAME)
            self.assertEqual(self.current(), ("v1", b"MZv1"))

    def test_other_paths_are_left_alone(self):
        path = os.path.join(self.data, "config.json")
        with open(path, "w", encoding="utf-8") as f:
            json.dump({"games": {"1": {"path": "D:\\Mine\\T.exe"}, "2": "broken"}}, f)
        self.assertEqual(config.Config().game("1")["path"], "D:\\Mine\\T.exe")

    def check(self, *versions: str, error: Exception | None = None):
        page = {"versions": [{"title": v, "url": "u"} for v in versions], "lastUpdated": None}
        with mock.patch.object(fling, "list_versions", return_value=page, side_effect=error):
            self.app.check_all_trainers()
        self.assertFalse(self.app._checking)
        return self.app.set_status.call_args.args[0]

    def test_check_all_marks_updates(self):
        self.assertIn("No trainers", self.check("v2"))
        self.install("v1")
        self.assertIn("No updates", self.check("v1"))
        self.assertEqual(self.app._trainer_mark(GAME), "Ready")
        self.assertIn("1 with an update", self.check("v2", "v1"))
        self.assertEqual(self.app._trainer_mark(GAME), "Update")
        self.install("v2")
        self.assertEqual(self.app._trainer_mark(GAME), "Ready")

    def test_mark_goes_when_switching_to_another_page(self):
        self.install("v1")
        self.check("v2", "v1")
        self.install("Other", page="https://flingtrainer.com/trainer/other-trainer/")
        self.assertEqual(self.app._trainer_mark(GAME), "Ready")

    def test_check_all_reports_failures(self):
        self.install("v1")
        self.assertIn("1 couldn't be checked", self.check("v1", error=OSError("offline")))
        self.assertIn("1 couldn't be checked", self.check())  # a page without downloads isn't "up to date"
        self.assertEqual(self.app._trainer_mark(GAME), "Ready")


@unittest.skipUnless(WINDOWS, "needs Windows")
class SteamRepairTest(unittest.TestCase):
    def offer(self, hidden=False, answer=True):
        fake = mock.Mock(_steam_moved=["1", "2"], hidden=hidden, _steam_toggling=False, by_id={"1": GAME})
        fake.msg.askyesno.return_value = answer
        fake.run_bg = lambda work, done, status="", failed=None: done(work())
        with mock.patch.object(app.steamcfg, "set_trainer_with_game") as change:
            app.App._offer_steam_repair(fake)
        return fake, change

    def test_repairs_all_at_once_after_a_yes(self):
        fake, change = self.offer()
        change.assert_called_once_with(["1", "2"], True, sys.executable)
        self.assertEqual((fake._steam_moved, fake._steam_toggling), ([], False))

    def test_no_and_tray(self):
        _, change = self.offer(answer=False)
        change.assert_not_called()
        fake, change = self.offer(hidden=True)
        fake.msg.askyesno.assert_not_called()
        self.assertEqual(fake._steam_moved, ["1", "2"])  # asked once the window shows


if __name__ == "__main__":
    unittest.main()
