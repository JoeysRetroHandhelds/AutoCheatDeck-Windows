"""Tkinter UI: game list, trainer finder, manual trainer launching and self-update.

Nothing runs on a timer: background threads hand work to the window through a queue and wake it
with a Tk event, and the controller is only read while one of the app's windows is focused.
"""

import os
import queue
import shutil
import subprocess
import sys
import threading
import time
import tkinter as tk
from tkinter import messagebox, ttk
from typing import Any, Callable

from . import (__version__, config, defender, diagnostics, fling, launcher, leftovers, library, log, startup, steam,
               steamcfg, updater)
from .winapi import WINDOW_TITLE, HiddenSignal, listen_for_show

FONT = ("Segoe UI", 12)
# Keyboard keys drive the same navigation as the controller. Handhelds such as the ROG Ally send
# these keys from their built-in controls when the controller is in "desktop" mode.
KEYS = {"Up": "up", "Down": "down", "Left": "left", "Right": "right", "Return": "a", "KP_Enter": "a",
        "Escape": "b", "Prior": "lb", "Next": "rb"}
ACCENT = "#2f6fdb"
ACCENT_SOFT = "#dbe7fb"
TITLE_FONT = ("Segoe UI Semibold", 15)


COLUMNS = {"#0": "Game", "store": "Store", "trainer": "Trainer"}


def neighbour(widget, others: list, direction: str):
    """The control next to `widget` on screen in a direction, or None at the edge."""
    x, y = widget.winfo_rootx(), widget.winfo_rooty()
    places = [(other.winfo_rootx() - x, other.winfo_rooty() - y, other) for other in others]
    if direction in ("left", "right"):
        sign = 1 if direction == "right" else -1
        found = [(dx * sign, 0, other) for dx, dy, other in places if dy == 0 and dx * sign > 0]
    elif direction in ("up", "down"):
        sign = 1 if direction == "down" else -1
        found = [(dy * sign, abs(dx), other) for dx, dy, other in places if dy * sign > 0]
    else:
        return None
    return min(found, key=lambda place: place[:2])[2] if found else None


def sort_rows(rows: list, column: str, descending: bool) -> list:
    """Sort (game, trainer mark) rows by a column. Blank trainer cells stay last either way."""
    def text(row) -> str:
        game, mark = row
        return {"#0": game.name, "store": game.source, "trainer": mark}[column].lower()

    by_name = sorted(rows, key=lambda row: row[0].name.lower())
    ordered = sorted(by_name, key=text, reverse=descending)
    return [r for r in ordered if text(r)] + [r for r in ordered if not text(r)]


CONFIRM = ("{}\n\nThis downloads a third-party Windows program from flingtrainer.com for {}. "
           "Only use trainers you trust.")


def launch_trainer(path: str) -> None:
    # ShellExecute (not CreateProcess) so trainers that require admin get their UAC prompt.
    os.startfile(path, "open", "", os.path.dirname(path))


class Dialogs:
    """messagebox, but the controller keeps working while the (native) dialog has focus."""

    def __init__(self, gamepad):
        self._gamepad = gamepad

    def __getattr__(self, name: str):
        show = getattr(messagebox, name)

        def wrapped(*args, **kwargs):
            self._gamepad.hold()
            try:
                return show(*args, **kwargs)
            finally:
                self._gamepad.release()

        return wrapped


class App:
    def __init__(self, root: tk.Tk, background: bool = False):
        self.root = root
        self.hidden = False
        self._hidden_signal = HiddenSignal()  # a second launch waits on it
        self._hidden_signal.set(background)
        self.cfg = config.Config()
        log.get().info("AutoCheatDeck %s starting (frozen=%s)", __version__, getattr(sys, "frozen", False))
        self.games: list[steam.Game] = []
        self._steam_trainer_games: set[str] = set()  # Steam games whose launch option starts their trainer
        self.by_id: dict[str, steam.Game] = {}
        self._events: queue.Queue[Callable[[], None]] = queue.Queue()
        # Updates only apply to the packaged app; None when running from source.
        self.app_dir = config.app_dir() if getattr(sys, "frozen", False) else None
        self._updating = False
        self._steam_toggling = False
        self._downloading: set[str] = set()  # games with a trainer download in progress
        self._finding = False  # get_trainer is looking one up
        self._newest: dict[str, str] = {}  # newest trainer title per game, from the last update check
        self._checking = False  # check_all_trainers is running
        self._steam_moved: list[str] = []  # games whose Steam option runs a copy that isn't there any more

        # Fixed title: a second launch finds this window by it and brings it to the front.
        root.title(WINDOW_TITLE)
        # Tk sizes in pixels but fonts in points; scale pixel sizes so high-DPI screens match.
        self.scale = max(1.0, root.winfo_fpixels("1i") / 96)
        root.geometry("{}x{}".format(self.px(1000), self.px(640)))
        root.minsize(self.px(760), self.px(480))
        # Handheld screens (e.g. 1920x1080 at 150% = 1280x720 usable) are barely bigger than the
        # window: fill them instead of leaving a sliver of desktop around it.
        self._fill_screen = (root.winfo_screenwidth() / self.scale <= 1440
                             or root.winfo_screenheight() / self.scale <= 900)
        if self._fill_screen and not background:  # zooming shows the window: not while starting hidden
            root.state("zoomed")
        root.option_add("*Font", FONT)
        style = ttk.Style(root)
        # "clam" lets the focused control be highlighted clearly, which controller navigation needs.
        style.theme_use("clam")
        style.configure(".", font=FONT)
        style.map("TButton", background=[("focus", ACCENT_SOFT), ("active", ACCENT_SOFT)],
                  bordercolor=[("focus", ACCENT)], lightcolor=[("focus", ACCENT)], darkcolor=[("focus", ACCENT)])
        style.map("TCheckbutton", background=[("focus", ACCENT_SOFT)])
        style.configure("TCheckbutton", indicatorsize=self.px(14))
        style.map("Treeview", background=[("selected", "focus", ACCENT), ("selected", "#9fb8e6")],
                  foreground=[("selected", "white")])
        style.configure("Treeview", rowheight=self.px(34), font=FONT)
        style.configure("Treeview.Heading", font=FONT)
        style.configure("TButton", padding=(12, 8))
        style.configure("Title.TLabel", font=TITLE_FONT)

        self._build()
        self.refresh_games()

        from .gamepad import Gamepad

        self.gamepad = Gamepad(on_press=lambda name: self.post(lambda: self.on_pad(name)),
                               on_change=lambda: self.post(self._refresh_controller_status))
        self.msg = Dialogs(self.gamepad)
        for key in KEYS:
            root.bind_all("<{}>".format(key), self._on_key)
        # Read the controller only while one of our windows is focused. (Tk's <Activate> never fires
        # here; FocusIn/FocusOut do. Focus moving between our own widgets is a FocusOut followed by
        # a FocusIn, so whether the app lost focus is decided once things settle.)
        root.bind_all("<FocusIn>", lambda _: self._settle_focus())
        root.bind_all("<FocusOut>", lambda _: root.after_idle(self._check_focus))
        self._refresh_controller_status()

        # A portable folder can move; keep the startup entry pointing at this copy.
        if self.app_dir:
            try:
                startup.refresh(sys.executable)
            except OSError:
                log.get().exception("startup: could not refresh the sign-in launcher")
        from .tray import Tray

        self.tray = Tray(on_show=lambda: self.post(self.show_window), on_quit=lambda: self.post(self.quit))
        listen_for_show(lambda: self.post(self._shown_by_another_launch))
        if background:
            self._set_hidden(True)  # started with Windows: live in the tray until asked for

        if self.app_dir:
            updater.cleanup(self.app_dir)
        self._leftovers_checked = bool(self.cfg.data.get("widgetRemoved"))
        if not background:
            self._remove_widget_leftovers()
        self._refresh_update_controls()
        if self.cfg.data.get("checkUpdates", True):
            self.check_app_update(quiet=True)

        root.protocol("WM_DELETE_WINDOW", self.hide_to_tray)
        root.bind("<<Wake>>", lambda _: self._drain_events())
        root.after(0, self._drain_events)  # anything posted before the main loop started

    # ---------- plumbing ----------

    def px(self, value: float) -> int:
        return int(value * self.scale)

    def post(self, fn: Callable[[], None]) -> None:
        """Run fn on the Tk thread (safe to call from any thread): queue it and wake the window."""
        self._events.put(fn)
        try:
            self.root.event_generate("<<Wake>>", when="tail")
        except (RuntimeError, tk.TclError):
            pass  # main loop not running yet (drained once it starts) or the window is gone

    def _drain_events(self) -> None:
        while True:
            try:
                event = self._events.get_nowait()
            except queue.Empty:
                break
            try:
                event()
            except Exception as e:  # one failing event must not stop the others
                log.get().exception("UI event failed")
                self.set_status("Error: {}".format(e))

    def run_bg(self, work: Callable[[], Any], done: Callable[[Any], None], status: str = "",
               failed: Callable[[], None] | None = None,
               on_error: Callable[[Exception], None] | None = None) -> None:
        """Run work() on a thread, then done(result) on the Tk thread. On an exception: failed(),
        then on_error(e) if given, else an error dialog."""
        if status:
            self.set_status(status)

        def runner() -> None:
            try:
                result = work()
            except Exception as e:  # report every background failure in the UI
                error = e
                if failed:
                    self.post(failed)
                self.post(lambda: (on_error or self._bg_failed)(error))
                return
            self.post(lambda: done(result))

        threading.Thread(target=runner, daemon=True).start()

    def _bg_failed(self, error: Exception) -> None:
        log.get().error("background task failed: %s", error, exc_info=error)
        self.set_status("")
        if self.hidden:
            # A dialog from a hidden window can't be seen, and until it's closed nothing else
            # runs: keep it in the log.
            return
        self.msg.showerror("AutoCheatDeck", str(error), parent=self.root)

    def set_status(self, text: str) -> None:
        self.status.configure(text=text)

    def _set_hidden(self, hidden: bool) -> None:
        self.hidden = hidden
        self._hidden_signal.set(hidden)  # a second launch waiting on the window can exit now
        if hidden:
            self.root.withdraw()
            self.gamepad.set_active(False)  # withdrawing sends no FocusOut

    def _shown_by_another_launch(self) -> None:
        log.get().info("another launch (e.g. from Steam) asked to show the window")
        self.show_window()

    def hide_to_tray(self) -> None:
        self._set_hidden(True)
        if not self.cfg.data.get("trayNoticeShown"):
            self.cfg.data["trayNoticeShown"] = True
            self.cfg.save()
            self.tray.notify("Still running in the tray. Right-click the tray icon to quit.")

    def show_window(self) -> None:
        log.get().info("window shown")
        self._set_hidden(False)
        if self._fill_screen and self.root.state() != "zoomed":
            self.root.state("zoomed")
        self.root.deiconify()
        self.root.lift()
        self.root.focus_force()
        self.tree.focus_set()
        self._remove_widget_leftovers()
        self._offer_steam_repair()

    def quit(self) -> None:
        self._hidden_signal.set(True)
        self.gamepad.stop()
        self.tray.stop()
        self.root.destroy()

    # ---------- layout ----------

    def _build(self) -> None:
        top = ttk.Frame(self.root, padding=(12, 10))
        top.pack(fill="x")
        ttk.Label(top, text="AutoCheatDeck", style="Title.TLabel").pack(side="left")
        self.search = tk.StringVar()
        self.search.trace_add("write", lambda *_: self._fill_list())
        ttk.Label(top, text="Filter:").pack(side="left", padx=(24, 6))
        self.filter_entry = ttk.Entry(top, textvariable=self.search, width=17)
        self.filter_entry.pack(side="left")
        self.only_trainers = tk.BooleanVar(value=bool(self.cfg.data.get("onlyWithTrainer")))
        ttk.Checkbutton(top, text="With trainer", variable=self.only_trainers,
                        command=self._toggle_only_trainers).pack(side="left", padx=(8, 0))
        ttk.Button(top, text="Refresh", command=self.refresh_games).pack(side="left", padx=6)
        ttk.Button(top, text="Add game", command=self.add_game).pack(side="left")

        body = ttk.PanedWindow(self.root, orient="horizontal")
        body.pack(fill="both", expand=True, padx=12)

        left = ttk.Frame(body)
        self.tree = ttk.Treeview(left, columns=("store", "trainer"), show="tree headings", selectmode="browse")
        self._sort: tuple[str, bool] | None = None  # (column, descending); None = most recently played
        for column in COLUMNS:
            self.tree.heading(column, command=lambda c=column: self._sort_by(c))
        self._show_sort()
        self.tree.column("#0", width=self.px(300))
        self.tree.column("store", width=self.px(80), anchor="center", stretch=False)
        self.tree.column("trainer", width=self.px(130), anchor="center", stretch=False)
        scroll = ttk.Scrollbar(left, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=scroll.set)
        self.tree.pack(side="left", fill="both", expand=True)
        scroll.pack(side="right", fill="y")
        self.tree.bind("<<TreeviewSelect>>", lambda _: self._show_selected(force=False))
        body.add(left, weight=3)

        self.detail = ttk.Frame(body, padding=(16, 4))
        body.add(self.detail, weight=2)
        # ttk.PanedWindow ignores weights for the first layout; place the divider once it has a real size.
        body.bind("<Map>", lambda _: self.root.after(50, lambda: body.sashpos(0, int(body.winfo_width() * 0.6))))

        bottom = ttk.Frame(self.root, padding=(12, 8))
        bottom.pack(fill="x")
        self.startup_on = tk.BooleanVar(value=startup.is_enabled())
        ttk.Checkbutton(bottom, text="Start with Windows (in tray)", variable=self.startup_on,
                        command=self._toggle_startup).pack(side="left")
        ttk.Button(bottom, text="Send logs", command=self.send_logs).pack(side="right")
        ttk.Button(bottom, text="Check all trainers", command=self.check_all_trainers).pack(side="right", padx=6)

        updates = ttk.Frame(self.root, padding=(12, 0, 12, 8))
        updates.pack(fill="x")
        self.update_frame = ttk.Frame(updates)
        self.update_frame.pack(side="right")

        self.status = ttk.Label(self.root, text="", padding=(12, 0, 12, 8), foreground="#555")
        self.status.pack(fill="x")
        self.controller_hint = ttk.Label(self.root, text="", foreground="#777", padding=(12, 0, 12, 8))
        self.controller_hint.pack(fill="x")

    def _clear_detail(self) -> None:
        for child in self.detail.winfo_children():
            child.destroy()

    # ---------- games ----------

    def refresh_games(self) -> None:
        manual = list(self.cfg.data.get("manualGames", []))
        seen = dict(self.cfg.data.get("lastPlayed", {}))
        self.run_bg(lambda: library.all_games(manual, seen), self._games_loaded, "Reading game libraries...")

    def _games_loaded(self, games: list[steam.Game]) -> None:
        first_load = not self.games
        self.games = games
        self.by_id = {g.appid: g for g in games}
        if self.app_dir:
            self._load_steam_launch()  # which Steam games start their trainer (a file read, off the UI thread)
        # Trainers installed before game versions were recorded: take the current version as theirs.
        changed = False
        for game in games:
            entry = self.cfg.game(game.appid)
            if entry and game.build and not entry.get("gameBuild"):
                entry["gameBuild"] = game.build
                changed = True
        if changed:
            self.cfg.save()
        self.set_status("{} games found, most recently played first".format(len(games))
                        if games else "No games found. Use Add game to add one by hand.")
        self._fill_list()
        if first_load:
            # Start on the list so a controller works straight away, but only when the window is
            # showing: asking for focus while hidden (tray start) would bring the app to the front.
            # show_window() focuses the list when it appears.
            if not self.hidden:
                self.tree.focus_set()

    def _fill_list(self) -> None:
        # A game that was just added by hand gets selected once it appears.
        selected = getattr(self, "_select_after_load", None) or self.selected_appid()
        self._select_after_load = None
        needle = self.search.get().strip().lower()
        self.tree.delete(*self.tree.get_children())
        rows = [(game, self._trainer_mark(game)) for game in self.games
                if needle in game.name.lower() and (not self.only_trainers.get() or self.cfg.game(game.appid))]
        if self._sort:
            column, descending = self._sort
            rows = sort_rows(rows, column, descending)
        for game, mark in rows:
            self.tree.insert("", "end", iid=game.appid, text=game.name, values=(game.source, mark))
        if not (selected and self.tree.exists(selected)):
            children = self.tree.get_children()
            selected = children[0] if children else None
        if selected:
            self.tree.selection_set(selected)
            self.tree.focus(selected)
            self.tree.see(selected)
        self._show_selected()

    def _toggle_only_trainers(self) -> None:
        self.cfg.data["onlyWithTrainer"] = self.only_trainers.get()
        self.cfg.save()
        self._fill_list()

    def _trainer_mark(self, game: steam.Game) -> str:
        entry = self.cfg.game(game.appid)
        if entry and os.path.isfile(entry.get("path", "")):
            if self._has_newer(game.appid, entry):
                return "Update"
            return "Game updated" if library.game_updated(entry, game) else "Ready"
        return "Missing" if defender.trainer_missing(entry) else ""

    def _has_newer(self, appid: str, entry: dict) -> bool:
        return self._newest.get(appid, entry["title"]) != entry["title"]

    def _sort_by(self, column: str) -> None:
        """Click a heading: ascending, then descending, then back to most recently played."""
        if not self._sort or self._sort[0] != column:
            self._sort = (column, False)
        elif not self._sort[1]:
            self._sort = (column, True)
        else:
            self._sort = None
        self._show_sort()
        self._fill_list()

    def _show_sort(self) -> None:
        for column, title in COLUMNS.items():
            arrow = ""
            if self._sort and self._sort[0] == column:
                arrow = " ▼" if self._sort[1] else " ▲"
            self.tree.heading(column, text=title + arrow)

    def selected_appid(self) -> str | None:
        selection = self.tree.selection()
        return selection[0] if selection else None

    def _show_selected(self, force: bool = True) -> None:
        appid = self.selected_appid()
        # The list re-announces an unchanged selection on some keys (e.g. Right); rebuilding then
        # would destroy the button that just received focus.
        if not force and appid == getattr(self, "_shown_appid", None):
            return
        self._shown_appid = appid
        had_focus = self.root.focus_get() in self._focusables(self.detail)
        self._clear_detail()
        if had_focus:
            self.tree.focus_set()
        game = self.by_id.get(appid or "")
        if not game:
            hint = "Select a game" if self.tree.get_children() or not self.games else "No games match the filter"
            ttk.Label(self.detail, text=hint, foreground="#777").pack(anchor="w", pady=20)
            return
        ttk.Label(self.detail, text=game.name, style="Title.TLabel", wraplength=self.px(360)).pack(
            anchor="w", pady=(8, 2))
        ttk.Label(self.detail, text=game.install_dir, foreground="#777", wraplength=self.px(360)).pack(anchor="w")

        entry = self.cfg.game(game.appid)
        has_trainer = bool(entry and os.path.isfile(entry.get("path", "")))
        if has_trainer:
            ttk.Label(self.detail, text=entry["title"], wraplength=self.px(360)).pack(anchor="w", pady=(16, 8))
            newer = self._has_newer(game.appid, entry)
            if newer:
                ttk.Label(self.detail, text="Newer: {}".format(self._newest[game.appid]), foreground="#b35900",
                          wraplength=self.px(360)).pack(anchor="w", pady=(0, 8))
            elif library.game_updated(entry, game):
                ttk.Label(self.detail, foreground="#b35900", wraplength=self.px(360),
                          text="The game was updated since this trainer was installed. If cheats stop working, "
                               "check for a trainer update.").pack(
                    anchor="w", pady=(0, 8))
            buttons = [("Play with trainer", lambda: self.play_with_trainer(game, entry["path"]))] \
                if game.source == "Steam" else []
            buttons += [
                ("Launch trainer", lambda: self._launch_now(game.appid, entry["path"])),
                ("Get update" if newer else "Check for update", lambda: self.check_trainer_update(game.appid)),
                ("Other trainers", self.find_trainer),
                ("Open folder", lambda: os.startfile(os.path.dirname(entry["path"]))),
            ]
            if self._older_exe(game.appid, entry):
                buttons.append(("Previous version", lambda: self.restore_older(game)))
            buttons.append(("Remove trainer", lambda: self.remove_trainer(game.appid)))
            if game.source == "Steam" and self.app_dir:
                buttons.append(("Copy Steam option", lambda: self.copy_steam_launch(game)))
        elif defender.trainer_missing(entry):
            ttk.Label(self.detail, text=entry.get("title", ""), wraplength=self.px(360)).pack(anchor="w", pady=(16, 4))
            ttk.Label(self.detail, text=defender.MISSING, foreground="#b35900", wraplength=self.px(360)).pack(
                anchor="w", pady=(0, 8))
            buttons = [
                ("Open Windows Security", defender.open_protection_history),
                ("Download again", lambda: self.redownload_trainer(game.appid)),
                ("Remove trainer", lambda: self.remove_trainer(game.appid)),
            ]
            if self._older_exe(game.appid, entry):
                buttons.append(("Previous version", lambda: self.restore_older(game)))
        else:
            ttk.Label(self.detail, text="No trainer yet", foreground="#777").pack(anchor="w", pady=(16, 8))
            buttons = [("Get trainer", self.get_trainer), ("Search FLiNG yourself", self.find_trainer)]
        if game.source == "Manual":
            buttons.append(("Remove this game from the list", lambda: self.remove_manual_game(game)))
        # Two to a row: with everything showing, one column is taller than the window.
        grid = ttk.Frame(self.detail)
        grid.pack(fill="x")
        grid.columnconfigure((0, 1), weight=1, uniform="buttons")
        for index, (label, command) in enumerate(buttons):
            alone = index == len(buttons) - 1 and index % 2 == 0
            ttk.Button(grid, text=label, command=command).grid(
                row=index // 2, column=index % 2, columnspan=2 if alone else 1, sticky="ew", padx=2, pady=3)
        # Still shown without a trainer while the option is on, so it can always be turned off.
        if game.source == "Steam" and self.app_dir and (has_trainer or game.appid in self._steam_trainer_games):
            self._steam_launch_controls(game)

    def _steam_launch_controls(self, game: steam.Game) -> None:
        on = tk.BooleanVar(value=game.appid in self._steam_trainer_games)
        ttk.Checkbutton(self.detail, text="Start the trainer when I play this game in Steam", variable=on,
                        command=lambda: self.toggle_steam_launch(game, on)).pack(anchor="w", pady=(12, 0))

    def copy_steam_launch(self, game: steam.Game) -> None:
        self.root.clipboard_clear()
        self.root.clipboard_append(launcher.launch_option(sys.executable, game.appid))
        self.set_status("Copied. In Steam: right-click {} > Properties > Launch Options, and paste.".format(game.name))

    def _load_steam_launch(self) -> None:
        def done(found: dict[str, str]) -> None:
            self._steam_trainer_games = set(found)
            self._steam_moved = [appid for appid, exe in found.items() if not os.path.isfile(exe)]
            self._show_selected()
            self._offer_steam_repair()

        self.run_bg(steamcfg.games_with_trainer, done,
                    on_error=lambda e: log.get().warning("steam launch options: %s", e))

    def _offer_steam_repair(self) -> None:
        """After the app's folder was moved, Steam can't start the games that run it: offer to fix them."""
        if not self._steam_moved or self.hidden or self._steam_toggling:
            return
        appids, self._steam_moved = self._steam_moved, []  # asked once per start
        names = "\n".join(self.by_id[a].name if a in self.by_id else a for a in appids[:8])
        if len(appids) > 8:
            names += "\n..."
        if not self.msg.askyesno(
                "AutoCheatDeck", "AutoCheatDeck was moved, so Steam can't start these games any more:\n\n{}\n\n"
                "Point Steam at this copy? Steam will close and open again if it's running.".format(names),
                parent=self.root):
            return
        self._steam_toggling = True

        def finished() -> None:
            self._steam_toggling = False

        def done(_: None) -> None:
            finished()
            log.get().info("steam launch options pointed at this copy: %s", ", ".join(appids))
            self.set_status("Steam starts those games again.")

        self.run_bg(lambda: steamcfg.set_trainer_with_game(appids, True, sys.executable), done,
                    "Updating Steam's launch options...", failed=finished)

    def toggle_steam_launch(self, game: steam.Game, var: tk.BooleanVar) -> None:
        want = var.get()
        var.set(not want)  # until it's done
        if self._steam_toggling:  # one Steam restart at a time
            self.set_status("Still updating Steam's launch options...")
            return
        if steamcfg.steam_running() and not self.msg.askyesno(
                "AutoCheatDeck", "Steam saves launch options only while it's closed, so it will close and open "
                "again. Continue?", parent=self.root):
            return

        self._steam_toggling = True

        def finished() -> None:
            self._steam_toggling = False

        def done(_: None) -> None:
            finished()
            (self._steam_trainer_games.add if want else self._steam_trainer_games.discard)(game.appid)
            var.set(want)
            log.get().info("steam launch option for %s: %s", game.appid, "on" if want else "off")
            self.set_status("{}: the trainer now {} with the game.".format(
                game.name, "starts" if want else "no longer starts"))

        self.run_bg(lambda: steamcfg.set_trainer_with_game([game.appid], want, sys.executable), done,
                    "Updating {}'s Steam launch options...".format(game.name), failed=finished)

    def _record_played(self, appids: set[str], when: int) -> None:
        played = self.cfg.data.setdefault("lastPlayed", {})
        for appid in appids:
            played[appid] = when
        self.cfg.save()

    def add_game(self) -> None:
        from tkinter import filedialog, simpledialog

        exe = filedialog.askopenfilename(parent=self.root, title="Pick the game's .exe",
                                         filetypes=[("Programs", "*.exe"), ("All files", "*.*")])
        if not exe:
            return
        folder = os.path.dirname(exe)
        default = os.path.splitext(os.path.basename(exe))[0]
        name = simpledialog.askstring("Add game", "Name to show (used to search FLiNG):", initialvalue=default,
                                      parent=self.root)
        if not name:
            return
        appid = library.manual_id(folder)
        manual = [e for e in self.cfg.data.get("manualGames", []) if e["id"] != appid]
        manual.append({"id": appid, "name": name.strip(), "dir": folder})
        self.cfg.data["manualGames"] = manual
        self.cfg.data["onlyWithTrainer"] = False  # or the new game would be left out of the list
        self.only_trainers.set(False)
        self.cfg.save()
        self._select_after_load = appid
        self.refresh_games()

    def remove_manual_game(self, game: steam.Game) -> None:
        if not self.msg.askyesno("AutoCheatDeck", "Remove {} from the list? Its trainer is removed too.".format(
                game.name), parent=self.root):
            return
        folder = os.path.join(config.trainers_dir(), game.appid)
        if os.path.isdir(folder):
            shutil.rmtree(folder + ".removing", ignore_errors=True)
            try:
                os.rename(folder, folder + ".removing")
            except OSError:
                self.msg.showerror("AutoCheatDeck", "Close the trainer before removing the game.", parent=self.root)
                return
            shutil.rmtree(folder + ".removing", ignore_errors=True)
        shutil.rmtree(fling.older_dir(folder), ignore_errors=True)
        self.cfg.data["manualGames"] = [e for e in self.cfg.data.get("manualGames", []) if e["id"] != game.appid]
        self.cfg.data["games"].pop(game.appid, None)
        self.cfg.save()
        self.refresh_games()

    # ---------- trainers ----------

    def play_with_trainer(self, game: steam.Game, path: str) -> None:
        """Start the trainer, then the game through Steam. The trainer goes first so its administrator
        prompt isn't hidden behind the game; it waits for the game by itself."""
        # With the Steam launch option on, Steam starts the trainer.
        if game.appid not in self._steam_trainer_games and not self._launch_now(game.appid, path):
            return
        try:
            steam.play(game.appid)
        except (OSError, ValueError) as e:
            log.get().exception("could not start %s through Steam", game.appid)
            self.msg.showerror("AutoCheatDeck", "Couldn't start the game through Steam: {}".format(e),
                               parent=self.root)
            return
        log.get().info("asked Steam to start %s", game.appid)
        self.set_status("Starting {} with its trainer...".format(game.name))

    def _launch_now(self, appid: str, path: str) -> bool:
        """Start a trainer. False (after telling the user) if it didn't start."""
        try:
            launch_trainer(path)
        except Exception as e:  # report every launch failure in the UI
            log.get().exception("could not start trainer %s", path)
            self.msg.showerror("AutoCheatDeck", defender.BLOCKED if defender.blocked(e) else str(e),
                               parent=self.root)
            return False
        log.get().info("started trainer %s", path)
        game = self.by_id.get(appid)
        self.set_status("Started trainer for {}".format(game.name if game else appid))
        # Only Steam records play times; launching a trainer counts as playing for the others.
        self._record_played({appid}, int(time.time()))
        return True

    def get_trainer(self) -> None:
        """Find the selected game's newest trainer and offer it; show the list when it isn't clear
        which trainer is the right one."""
        game = self.by_id.get(self.selected_appid() or "")
        if not game or self._finding:
            return
        self._finding = True

        def finished() -> None:
            self._finding = False

        def work() -> tuple[list[dict], dict | None, dict | None]:
            results = fling.search(game.name)
            page = fling.exact_match(game.name, results)
            versions = fling.list_versions(page["url"])["versions"] if page else []
            return results, page, versions[0] if versions else None

        def done(found: tuple[list[dict], dict | None, dict | None]) -> None:
            finished()
            self.set_status("")
            if self.hidden:  # closed to the tray meanwhile: a dialog couldn't be seen
                return
            results, page, version = found
            if page and version:
                answer = self.msg.askyesnocancel("Download trainer?", CONFIRM.format(
                    version["title"], game.name) + "\n\nYes: download it\nNo: choose another trainer or version",
                    parent=self.root)
                if answer is None:
                    return
                if answer:
                    self.install_trainer(game, page, version)
                    return
            TrainerFinder(self, game, results)

        self.run_bg(work, done, "Looking for {}'s trainer...".format(game.name), failed=finished)

    def find_trainer(self) -> None:
        game = self.by_id.get(self.selected_appid() or "")
        if game:
            TrainerFinder(self, game)

    def install_trainer(self, game: steam.Game, page: dict, version: dict) -> None:
        target = os.path.join(config.trainers_dir(), game.appid)
        if game.appid in self._downloading:
            self.set_status("Already downloading a trainer for {}".format(game.name))
            return
        self._downloading.add(game.appid)
        old = self.cfg.game(game.appid) or {}
        # Keep the trainer being replaced, unless it's gone or this is the same version again.
        keep = os.path.isfile(old.get("path", "")) and old.get("title") != version["title"]
        previous = {k: v for k, v in old.items() if k != "previous"} if keep else old.get("previous")

        def done(result: dict) -> None:
            self._downloading.discard(game.appid)
            if old.get("pageUrl") != page["url"]:
                self._newest.pop(game.appid, None)  # that was about the other page's trainer
            self.cfg.set_game(game.appid, {
                "title": version["title"],
                "pageUrl": page["url"],
                "path": result["path"],
                "sha256": result["sha256"],
                "gameBuild": game.build,  # the game version this trainer was installed for
                **({"previous": previous} if previous else {}),
            })
            self.set_status("Installed {}".format(version["title"]))
            self._fill_list()
            if not self.cfg.data.get("defenderNoticeShown"):
                self.cfg.data["defenderNoticeShown"] = True
                self.cfg.save()
                self.msg.showinfo(
                    "AutoCheatDeck",
                    "Windows Defender often flags game trainers because they modify game memory.\n\n"
                    "If the trainer disappears or won't start, check Windows Security > Protection history. "
                    "Only allow trainers you trust.\n\n"
                    "Use trainers in single-player games only: in an online game with anti-cheat, a trainer "
                    "can get your account banned.",
                    parent=self.root,
                )

        self.run_bg(lambda: fling.download(version["url"], page["url"], target, keep), done,
                    "Downloading {}...".format(version["title"]),
                    failed=lambda: self._downloading.discard(game.appid))

    def check_all_trainers(self) -> None:
        """Look up every installed trainer's newest version and mark the games that have a newer one."""
        if self._checking:
            return
        todo = [(game, entry) for game in self.games
                if (entry := self.cfg.game(game.appid)) and entry.get("pageUrl")]
        if not todo:
            self.set_status("No trainers to check yet.")
            return
        self._checking = True

        def work() -> tuple[dict[str, str], int]:
            newest, failed = {}, 0
            for number, (game, entry) in enumerate(todo, 1):  # one at a time, to go easy on the site
                text = "Checking trainers: {} of {} ({})".format(number, len(todo), game.name)
                self.post(lambda text=text: self.set_status(text))
                try:
                    newest[game.appid] = fling.list_versions(entry["pageUrl"])["versions"][0]["title"]
                except Exception as e:  # one page failing must not stop the rest
                    log.get().warning("trainer check failed for %s: %r", game.appid, e)
                    failed += 1
            return newest, failed

        def done(result: tuple[dict[str, str], int]) -> None:
            self._checking = False
            newest, failed = result
            checked = {game.appid: entry["pageUrl"] for game, entry in todo}
            newest = {appid: title for appid, title in newest.items()  # leave out trainers changed meanwhile
                      if (self.cfg.game(appid) or {}).get("pageUrl") == checked[appid]}
            self._newest.update(newest)
            self._fill_list()
            count = sum(1 for appid in newest
                        if (entry := self.cfg.game(appid)) and self._has_newer(appid, entry))
            text = "{} with an update, marked Update in the list.".format(count) if count else "No updates found."
            if failed:
                text += " {} couldn't be checked.".format(failed)
            self.set_status(text)

        def stopped() -> None:
            self._checking = False

        self.run_bg(work, done, failed=stopped)

    def check_trainer_update(self, appid: str) -> None:
        entry = self.cfg.game(appid)
        game = self.by_id.get(appid)
        if not entry or not game:
            return

        def done(detail: dict) -> None:
            self.set_status("")
            if not detail["versions"]:  # that's not "up to date": the page changed or lost its files
                self.msg.showerror("AutoCheatDeck", "Couldn't check: no downloads were found on this trainer's "
                                   "FLiNG page.", parent=self.root)
                return
            latest = detail["versions"][0]
            self._newest[appid] = latest["title"]
            if latest["title"] == entry["title"]:
                # Nothing newer: accept this game version for the current trainer (clears the warning).
                if library.game_updated(entry, game):
                    self.cfg.set_game(appid, dict(entry, gameBuild=game.build))
                    self._fill_list()
                self.msg.showinfo("AutoCheatDeck", "Trainer is up to date.", parent=self.root)
            elif self.msg.askyesno("AutoCheatDeck", "Newer trainer available:\n\n{}\n\nDownload it?".format(
                    latest["title"]), parent=self.root):
                self.install_trainer(game, {"url": entry["pageUrl"]}, latest)
            else:
                self._fill_list()  # now marked Update

        self.run_bg(lambda: fling.list_versions(entry["pageUrl"]), done, "Checking trainer...")

    def redownload_trainer(self, appid: str) -> None:
        """Download the same trainer version again (or the newest, if that one is gone)."""
        entry = self.cfg.game(appid)
        game = self.by_id.get(appid)
        if not entry or not game or not entry.get("pageUrl"):
            self.find_trainer()
            return

        def done(detail: dict) -> None:
            self.set_status("")
            same = [v for v in detail["versions"] if v["title"] == entry.get("title")]
            version = same[0] if same else (detail["versions"][0] if detail["versions"] else None)
            if version is None:
                self.msg.showerror("AutoCheatDeck", "That trainer page has no downloads now.", parent=self.root)
                return
            self.install_trainer(game, {"url": entry["pageUrl"]}, version)

        self.run_bg(lambda: fling.list_versions(entry["pageUrl"]), done, "Looking up the trainer...")

    def _older_exe(self, appid: str, entry: dict | None) -> str | None:
        """The kept previous trainer's exe, if there is one."""
        path = ((entry or {}).get("previous") or {}).get("path", "")
        target = os.path.join(config.trainers_dir(), appid)
        if not path.startswith(target + os.sep):
            return None
        kept = fling.older_dir(target) + path[len(target):]
        return kept if os.path.isfile(kept) else None

    def restore_older(self, game: steam.Game) -> None:
        """Swap the current trainer with the one it replaced (doing it again swaps them back)."""
        entry = self.cfg.game(game.appid)
        if not self._older_exe(game.appid, entry) or game.appid in self._downloading:
            return
        try:
            fling.swap_older(os.path.join(config.trainers_dir(), game.appid))
        except (OSError, ValueError) as e:
            self.msg.showerror("AutoCheatDeck", str(e), parent=self.root)
            return
        current = {k: v for k, v in entry.items() if k != "previous"}
        self.cfg.set_game(game.appid, dict(entry["previous"], previous=current))
        if current.get("pageUrl") != entry["previous"].get("pageUrl"):
            self._newest.pop(game.appid, None)
        self.set_status("Now using {}".format(entry["previous"]["title"]))
        self._fill_list()

    def remove_trainer(self, appid: str) -> None:
        if not self.msg.askyesno("AutoCheatDeck", "Remove this game's trainer?", parent=self.root):
            return
        folder = os.path.join(config.trainers_dir(), appid)
        if os.path.isdir(folder):
            # Renaming fails while the trainer is running, so nothing is half-deleted.
            doomed = folder + ".removing"
            shutil.rmtree(doomed, ignore_errors=True)
            try:
                os.rename(folder, doomed)
            except OSError:
                self.msg.showerror("AutoCheatDeck", "Close the trainer before removing it.", parent=self.root)
                return
            shutil.rmtree(doomed, ignore_errors=True)
        shutil.rmtree(fling.older_dir(folder), ignore_errors=True)
        self.cfg.set_game(appid, None)
        self._fill_list()
        if appid in self._steam_trainer_games:
            self.set_status("Trainer removed. Steam still starts this game through AutoCheatDeck: untick the box to "
                            "stop that.")

    def _toggle_startup(self) -> None:
        if not self.startup_on.get():
            try:
                startup.disable()
            except OSError as e:
                self.msg.showerror("AutoCheatDeck", str(e), parent=self.root)
            self.startup_on.set(startup.is_enabled())
            return
        if not self.app_dir:
            self.startup_on.set(False)
            self.msg.showinfo("AutoCheatDeck", "Start with Windows only works from the packaged app.",
                              parent=self.root)
            return

        def done(mode: str) -> None:
            self.set_status("")
            self.startup_on.set(startup.is_enabled())
            log.get().info("startup: enabled via %s", mode)
            if mode == "run":
                self.msg.showinfo(
                    "AutoCheatDeck",
                    "AutoCheatDeck will start with Windows on the desktop.\n\nThe Xbox full screen "
                    "experience only runs startup tasks, which needs one administrator approval. Untick "
                    "and tick Start with Windows again to approve it.",
                    parent=self.root,
                )

        self.run_bg(lambda: startup.enable(sys.executable), done, "Setting up Start with Windows...",
                    failed=lambda: self.startup_on.set(startup.is_enabled()))

    # ---------- controller ----------

    def _settle_focus(self) -> None:
        """Tk can report FocusIn just before Windows finishes bringing the window to the front, so
        check now and a few times over the next second (then stop: nothing keeps running)."""
        for delay in (0, 150, 400, 1000):
            self.root.after(delay, self._check_focus)

    def _check_focus(self) -> None:
        # Tk's focus_get() keeps naming its last widget after another app takes over, so ask
        # Windows which process owns the foreground window (one call, only on focus events).
        from .gamepad import foreground_window

        self.gamepad.set_active(not self.hidden and foreground_window()[0])

    def _refresh_controller_status(self) -> None:
        if not self.gamepad.available:
            state = "Controller support unavailable"
        elif self.gamepad.connected:
            state = "Controller connected"
        else:
            state = "No controller detected (on a ROG Ally, switch Control mode to Gamepad)"
        self.controller_hint.configure(
            text="{}.  A / Enter select   B / Esc back   Y get trainer   X launch trainer   "
                 "LB/RB page".format(state))

    def _on_key(self, event) -> str | None:
        name = KEYS.get(event.keysym)
        widget = event.widget
        if not name or not isinstance(widget, tk.Misc):
            return None
        if isinstance(widget, (ttk.Treeview, tk.Listbox)) and name in ("up", "down", "lb", "rb"):
            return None  # the list's own arrow keys already move the selection
        if isinstance(widget, (ttk.Entry, ttk.Spinbox)) and name in ("left", "right"):
            return None  # moving the text cursor
        self.on_pad(name)
        return "break"

    def _focusables(self, container: tk.Misc) -> list:
        found = []
        for child in container.winfo_children():
            if isinstance(child, (ttk.Button, ttk.Checkbutton)) and child.instate(["!disabled"]):
                found.append(child)
            found.extend(self._focusables(child))
        return found

    def on_pad(self, name: str) -> None:
        widget = self.root.focus_get()
        top = widget.winfo_toplevel() if widget else self.root
        if isinstance(top, TrainerFinder):
            top.on_pad(name, widget)
            return
        if widget is self.filter_entry and name == "a":
            self.tree.focus_set()
            return
        detail = self._focusables(self.detail)
        if name in ("lb", "rb") or (widget is self.tree and name in ("up", "down")):
            self.tree.focus_set()
            key = {"up": "<Up>", "down": "<Down>", "lb": "<Prior>", "rb": "<Next>"}[name]
            self.tree.event_generate(key)
            focused = self.tree.focus()
            if focused:
                self.tree.selection_set(focused)
                self.tree.see(focused)
        elif name == "y":
            if self.cfg.game(self.selected_appid() or ""):
                self.find_trainer()
            else:
                self.get_trainer()
        elif name == "x":
            appid = self.selected_appid() or ""
            entry = self.cfg.game(appid)
            if entry and os.path.isfile(entry.get("path", "")):
                self._launch_now(appid, entry["path"])
        elif widget is self.tree or widget is None:
            if name in ("right", "a") and detail:
                detail[0].focus_set()
            elif widget is None:
                self.tree.focus_set()
        elif widget in detail:
            target = neighbour(widget, detail, name)
            if name == "a":
                widget.invoke()
            elif target:
                target.focus_set()
            elif name in ("left", "b", "up"):
                self.tree.focus_set()
            elif name == "right":
                bottom = self._focusables(self.update_frame)
                if bottom:
                    bottom[-1].focus_set()
        else:
            # Filter box, settings row and update buttons: plain focus traversal.
            if name in ("down", "right"):
                widget.tk_focusNext().focus_set()
            elif name in ("up", "left"):
                widget.tk_focusPrev().focus_set()
            elif name == "a" and isinstance(widget, (ttk.Button, ttk.Checkbutton)):
                widget.invoke()
            elif name == "b":
                self.tree.focus_set()

    # ---------- Game Bar widget leftovers ----------

    def _remove_widget_leftovers(self) -> None:
        """Once: remove what the Game Bar widget of 2.1.x left behind (2.2.0 dropped it). Runs when
        the window first shows, since the machine-wide part asks for administrator approval."""
        if self._leftovers_checked or not self.app_dir:
            return
        self._leftovers_checked = True

        def work() -> tuple[list[str], bool]:
            return leftovers.remove_user_parts(), leftovers.needs_admin()

        def done(result: tuple[list[str], bool]) -> None:
            removed, admin = result
            if removed:
                log.get().info("widget leftovers removed: %s", ", ".join(removed))
            if not admin:
                finished(True)
                return
            if not self.msg.askyesno(
                    "AutoCheatDeck",
                    "AutoCheatDeck no longer has a Game Bar widget or cheat overlay: launch the trainer and "
                    "use its own window instead.\n\nThe old widget has been removed. Also remove its "
                    "certificate and network exemption from Windows? This needs one administrator approval.",
                    parent=self.root):
                return  # asked again next start
            self.run_bg(leftovers.remove_admin_parts, finished, "Removing the old widget's certificate...",
                        on_error=lambda e: log.get().warning("widget leftovers: %s", e))

        def finished(ok: bool) -> None:
            self.set_status("")
            if ok:
                self.cfg.data["widgetRemoved"] = True
                self.cfg.data.pop("widgetSetup", None)
                self.cfg.save()
                log.get().info("widget leftovers: all removed")

        self.run_bg(work, done, on_error=lambda e: log.get().warning("widget leftovers: %s", e))

    # ---------- send logs ----------

    def send_logs(self) -> None:
        """Save the logs (user name blanked out) as a zip on the Desktop, show it, and offer a
        pre-filled GitHub issue to attach it to."""
        info = diagnostics.system_info(__version__, {
            "scale": self.scale,
            "screen": "{}x{}".format(self.root.winfo_screenwidth(), self.root.winfo_screenheight()),
            "controller": self.gamepad.connected if self.gamepad.available else "unavailable",
        })
        log.get().info("send logs: AutoCheatDeck %s", __version__)
        try:
            path = diagnostics.build_zip(diagnostics.default_destination(), config.data_dir(), info)
        except OSError as e:
            self.msg.showerror("AutoCheatDeck", "Couldn't save the logs: {}".format(e), parent=self.root)
            return
        subprocess.Popen(["explorer.exe", "/select,", path])
        if self.msg.askyesno(
                "AutoCheatDeck",
                "Saved {}\n\nYour Windows user name is blanked out of it. Open a GitHub issue to describe "
                "the problem and attach the zip? (You can also send the zip another way.)".format(
                    os.path.basename(path)), parent=self.root):
            import webbrowser

            webbrowser.open(diagnostics.issue_url(info))

    # ---------- app updates ----------

    def _refresh_update_controls(self, info: dict | None = None) -> None:
        for child in self.update_frame.winfo_children():
            child.destroy()
        if self.app_dir and updater.has_backup(self.app_dir):
            ttk.Button(self.update_frame, text="Restore previous version", command=self.rollback).pack(
                side="right", padx=(6, 0))
        if info and info["available"]:
            ttk.Button(self.update_frame, text="Install update {}".format(info["latest"]),
                       command=lambda: self.install_update(info)).pack(side="right")
        else:
            ttk.Button(self.update_frame, text="Check for updates",
                       command=lambda: self.check_app_update(quiet=False)).pack(side="right")
        ttk.Label(self.update_frame, text="v{}".format(__version__), foreground="#777").pack(side="right", padx=8)

    def check_app_update(self, quiet: bool) -> None:
        def done(info: dict) -> None:
            self.set_status("")
            self._refresh_update_controls(info)
            if not quiet and not info["available"]:
                self.msg.showinfo("AutoCheatDeck", "AutoCheatDeck is up to date.", parent=self.root)

        if quiet:
            def work() -> dict:
                try:
                    return updater.check(__version__)
                except Exception:  # offline at startup is fine
                    return {"available": False}

            self.run_bg(work, done)
        else:
            self.run_bg(lambda: updater.check(__version__), done, "Checking for updates...")

    def install_update(self, info: dict) -> None:
        if not self.app_dir:
            self.msg.showinfo("AutoCheatDeck", "Running from source; updates only apply to the packaged app.",
                              parent=self.root)
            return
        notes = (info.get("notes") or "").strip()
        if not self.msg.askyesno("AutoCheatDeck", "Install {}?\n\n{}\n\nAutoCheatDeck will restart.".format(
                info["latest"], notes[:600]), parent=self.root):
            return

        if self._updating:
            return
        self._updating = True

        def done(_: str) -> None:
            updater.start_finisher(self.app_dir, os.getpid())
            self.quit()

        def failed() -> None:
            self._updating = False

        self.run_bg(lambda: updater.stage_update(self.app_dir, __version__, info.get("release")), done,
                    "Downloading update...", failed=failed)

    def rollback(self) -> None:
        if self._updating:
            return
        if not self.msg.askyesno("AutoCheatDeck", "Go back to the previous version? AutoCheatDeck will restart.",
                                 parent=self.root):
            return
        self._updating = True

        def done(_: None) -> None:
            updater.start_finisher(self.app_dir, os.getpid())
            self.quit()

        def failed() -> None:
            self._updating = False

        self.run_bg(lambda: updater.stage_rollback(self.app_dir), done, "Preparing the previous version...",
                    failed=failed)


class TrainerFinder(tk.Toplevel):
    """Search FLiNG, pick a trainer page, pick a version, confirm."""

    def __init__(self, app: App, game: steam.Game, results: list[dict] | None = None):
        """`results`: search results already at hand, so the game's name isn't searched again."""
        super().__init__(app.root)
        self.app = app
        self.game = game
        self.page: dict | None = None
        self.items: list[dict] = []
        self._request = 0  # only the latest search / version lookup may update the list
        self.title("Find trainer - {}".format(game.name))
        self.geometry("{}x{}".format(app.px(720), app.px(520)))
        self.transient(app.root)

        bar = ttk.Frame(self, padding=12)
        bar.pack(fill="x")
        self.query = tk.StringVar(value=game.name)
        self.entry = ttk.Entry(bar, textvariable=self.query)
        self.entry.pack(side="left", fill="x", expand=True)
        ttk.Button(bar, text="Search", command=self.search).pack(side="left", padx=(8, 0))

        self.heading = ttk.Label(self, text="", padding=(12, 0))
        self.heading.pack(fill="x")
        self.listbox = tk.Listbox(self, activestyle="dotbox", font=FONT)
        self.listbox.pack(fill="both", expand=True, padx=12, pady=8)
        self.listbox.bind("<Double-Button-1>", lambda _: self.choose())

        buttons = ttk.Frame(self, padding=(12, 0, 12, 12))
        buttons.pack(fill="x")
        self.back = ttk.Button(buttons, text="Back", command=self.search)
        ttk.Button(buttons, text="Select", command=self.choose).pack(side="right")
        ttk.Button(buttons, text="Cancel", command=self.close).pack(side="right", padx=8)

        if results is None:
            self.search()
        else:
            self._show_results(results)

    def close(self) -> None:
        self.destroy()
        self.app.tree.focus_set()

    def go_back(self) -> None:
        if self.page is not None:
            self.search()
        else:
            self.close()

    def on_pad(self, name: str, widget) -> None:
        if name == "b":
            self.go_back()
        elif name == "a":
            if isinstance(widget, ttk.Button):
                widget.invoke()
            elif widget is self.entry:
                self.search()
            else:
                self.choose()
        elif name in ("up", "down", "lb", "rb"):
            self.listbox.focus_set()
            key = {"up": "<Up>", "down": "<Down>", "lb": "<Prior>", "rb": "<Next>"}[name]
            self.listbox.event_generate(key)
        elif name in ("left", "right") and widget is not None:
            (widget.tk_focusNext() if name == "right" else widget.tk_focusPrev()).focus_set()

    def _latest(self, *handlers: Callable[[Any], None]) -> list[Callable[[Any], None]]:
        """Wrap one request's handlers so they are dropped if the window closed or a newer request
        started."""
        self._request += 1
        request = self._request

        def wrap(handler: Callable[[Any], None]) -> Callable[[Any], None]:
            def wrapped(value: Any) -> None:
                if request == self._request and self.winfo_exists():
                    handler(value)

            return wrapped

        return [wrap(handler) for handler in handlers]

    def _failed(self, error: Exception, heading: str) -> None:
        """A lookup failed: say so in the window (not "Searching..." forever), then show the error."""
        self.page = None
        self.back.pack_forget()
        self.heading.configure(text=heading)
        self.app._bg_failed(error)

    def _show(self, heading: str, items: list[dict], empty: str) -> None:
        self.items = items
        self.heading.configure(text=heading)
        self.listbox.delete(0, "end")
        for item in items:
            self.listbox.insert("end", item["title"])
        if not items:
            self.listbox.insert("end", empty)
        else:
            self.listbox.selection_set(0)
        self.listbox.focus_set()

    def _show_results(self, results: list[dict]) -> None:
        self._show("Pick the trainer for your game:", results, "No trainers found")

    def search(self) -> None:
        self.page = None
        self.back.pack_forget()
        query = self.query.get().strip()
        if not query:
            return
        self.heading.configure(text="Searching FLiNG...")
        self.items = []
        self.listbox.delete(0, "end")
        show, failed = self._latest(
            self._show_results,
            lambda error: self._failed(error, "The search failed. Press Search to try again."))
        self.app.run_bg(lambda: fling.search(query), show, on_error=failed)

    def choose(self) -> None:
        selection = self.listbox.curselection()
        if not selection or not self.items:
            return
        item = self.items[selection[0]]
        if self.page is None:
            self.page = item
            self.back.pack(side="left")
            self.heading.configure(text="Loading versions...")
            results, self.items = self.items, []

            def shown(detail: dict) -> None:
                updated = " (updated {})".format(detail["lastUpdated"]) if detail["lastUpdated"] else ""
                self._show("Pick a version" + updated + ":", detail["versions"], "No downloads on this page")

            def failed(error: Exception) -> None:
                self.items = results  # still listed: pick one to try again
                self._failed(error, "Couldn't load that trainer's versions. Select it to try again.")

            show, on_error = self._latest(shown, failed)
            self.app.run_bg(lambda: fling.list_versions(item["url"]), show, on_error=on_error)
            return
        if self.app.msg.askyesno(
            "Download trainer?",
            CONFIRM.format(item["title"], self.game.name),
            parent=self,
        ):
            self.app.install_trainer(self.game, self.page, item)
            self.destroy()
            self.app.tree.focus_set()
