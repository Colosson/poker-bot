"""Offline validation of the actual optical decision/click path on the in-memory host."""

import json
import random
from collections import Counter
from pathlib import Path

from PIL import Image, ImageDraw

from display.board import SIZE, read, targets
from practice import FrameHost, action_at, collect_decision, execute_turn
from table.engine import Game


ROOT = Path(__file__).resolve().parents[1]


def check(condition, explanation):
    if not condition:
        raise AssertionError(explanation)


class AuditHost(FrameHost):
    def __init__(self):
        self.clicks = 0

    def click(self, point, version):
        point = super().click(point, version)
        self.clicks += 1
        return point


def button_hits(observed, oracle):
    hits = targets(observed)
    expected = {"next"} if oracle["done"] else {a["id"] for a in oracle["legal"]}
    check(set(hits) == expected, "The optical button set disagrees with the table")
    for name, point in hits.items():
        check(action_at(oracle, point) == name, "An optical target hits a different action")
    return len(hits)


def occupancy_check(n):
    seed = 42000 + n
    game = Game(n, seed)
    host = AuditHost()
    rng = random.Random(seed)
    streets, choices = Counter(), Counter()
    decisions = hits = 0
    while decisions < 200:
        if game.done:
            game.next_hand()
        elif game.actor != 0:
            # Script the other seats from the dealer's menu, without giving their cards
            # or an engine state to the agent. Vary pressure and keep postflop reachable.
            ids = [a["id"] for a in game.view()["legal"]]
            passive = "check" if "check" in ids else "call"
            game.act(rng.choice(ids) if rng.random() < .23 else passive)
        else:
            oracle = game.view()
            host.show(oracle)
            # Production entry point: its policy receives read(host.capture()).
            result = collect_decision(host, game, "rules", 0, 0, 0, 32, 4)
            check(not result["read_error"], result["read_error"])
            observed = result["observed"]
            check(observed == oracle, "Optical state differs from independent dealer oracle")
            check(observed["hero"] == observed["actor"] == 0, "Not a hero decision")
            check(all(not s["cards"] for s in observed["seats"] if s["seat"] != 0),
                  "Opponent cards leaked before showdown")
            hits += button_hits(observed, oracle)
            check(result["chosen"] == result["executed"] and
                  result["executed"] in {a["id"] for a in oracle["legal"]},
                  "Incorrect or illegal action received by table")
            check(game.seq == oracle["seq"] + 1, "Execution did not advance exactly once")
            decisions += 1
            streets[oracle["street"]] += 1
            choices[result["executed"].split("_to_")[0]] += 1
    check(host.clicks == decisions, "Duplicate or missing click")
    return {"seed": seed, "decisions": decisions, "hands_touched": game.hand,
            "verified_button_centers": hits, "streets": dict(streets), "actions": dict(choices)}


def side_pots():
    payouts = {2: [60, 60, 0], 0: [0, 120, 0], 5: [0, 0, 120]}
    for seed, expected in payouts.items():
        game, host = Game(3, seed, stacks=[20, 50, 100]), AuditHost()
        for scripted in ("raise_to_20", "raise_to_50", "call"):
            oracle = game.view(observer=game.actor)
            host.show(oracle)
            observed = read(host.capture())
            button_hits(observed, oracle)
            click = execute_turn(host, observed, scripted)
            game.act(action_at(oracle, click))
        host.show(game.view())
        result = read(host.capture())
        check(result["done"] and result["payouts"] == expected and result["final_pot"] == 120,
              "Wrong optical distribution of main and side pots")
        check(sum(s["stack"] for s in result["seats"]) == 170, "Lost chips at showdown")
    return len(payouts)


def reject_without_click(host, attempt):
    before = host.clicks
    try:
        attempt()
    except ValueError:
        check(host.clicks == before, "Unexpected click on rejected input")
        return
    raise AssertionError("Expected rejection")


def invalid_inputs():
    game, host = Game(2, 14), AuditHost()
    oracle = game.view()
    host.show(oracle)
    observed = read(host.capture())
    for rect in ((0, 0, 70, 37), (440, 379, 461, 404), (23, 590, 87, 610)):
        host.show(oracle)
        ImageDraw.Draw(host.frame).rectangle(rect, fill="white")
        reject_without_click(host, lambda: execute_turn(host, observed, "call"))
    host.frame = Image.new("RGB", SIZE, "white")  # Foreign application at matching resolution.
    reject_without_click(host, lambda: execute_turn(host, observed, "call"))
    for point in ((-10, -1), (SIZE[0] + 10, SIZE[1] + 1), (50, 50)):
        reject_without_click(host, lambda: action_at(oracle, point))

    # A legal opponent view and a changed turn are distinct from an unreadable frame.
    game.act("call")
    host.show(game.view())
    reject_without_click(host, lambda: execute_turn(host, observed, "call"))
    before = game.seq
    paused = collect_decision(host, game, "rules", 0, 0, 0, 16, 4)
    check(bool(paused["read_error"]) and paused["executed"] is None and host.clicks == 0
          and before == game.seq, "Acted on the opponent's turn")
    # Window-side guard, for a version change between the second read and click.
    reject_without_click(host, lambda: host.click(targets(observed)["call"],
                                                 (observed["hand"], observed["seq"])))
    return {"covered_frames": 3, "foreign_frame": 1, "outside_controls": 3,
            "stale_optical_turn": 1, "stale_host_version": 1, "opponent_turn": 1}


def main():
    occupancy = {n: occupancy_check(n) for n in range(2, 7)}
    report = {
        "surface": "FrameHost", "policy": "rules", "decisions": 1000,
        "occupancies": occupancy, "side_pot_showdowns": side_pots(),
        "rejected_cases": invalid_inputs(), "native_window_tested": False,
    }
    destination = ROOT / "runs" / "visual-validation.json"
    destination.parent.mkdir(exist_ok=True)
    destination.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(f"{report['decisions']} optical decisions verified. {destination}")


if __name__ == "__main__":
    main()
