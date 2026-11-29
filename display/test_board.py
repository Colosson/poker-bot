import unittest
from io import BytesIO

from PIL import Image, ImageDraw

from display.board import CARDS, SIZE, read, render, targets
from table.engine import Game


class OpticalBoard(unittest.TestCase):
    def test_png_round_trip_of_every_street_and_occupancy(self):
        for n in range(2, 7):
            game = Game(n, 19)
            while True:
                view = game.view(observer=game.actor if game.actor is not None else 0)
                image = render(view)
                with BytesIO() as buffer:
                    image.save(buffer, format="PNG")
                    buffer.seek(0)
                    self.assertEqual(read(Image.open(buffer)), view)
                choices = targets(view)
                self.assertEqual(set(choices), {"next"} if game.done else {a["id"] for a in view["legal"]})
                self.assertEqual(len(set(choices.values())), len(choices))
                if game.done:
                    break
                game.act("check" if "check" in choices else "call")

    def test_all_52_card_faces_are_legible(self):
        game = Game(2, 8)
        for idx in range(0, 52, 2):
            game.seats[0].cards = list(CARDS[idx:idx+2])
            view = game.view()
            self.assertEqual(read(render(view)), view)

    def test_rgba_and_retina_crop(self):
        view = Game(6, 50).view()
        image = render(view).convert("RGBA")
        retina = image.resize((SIZE[0]*2, SIZE[1]*2), Image.Resampling.NEAREST)
        self.assertEqual(read(retina), view)
        self.assertEqual(read(image), view)

    def test_cash_profile_and_net_settlement_are_read_from_pixels(self):
        game = Game(2, 11, small_blind=50, big_blind=100, buy_in_bb=60, rake_bps=425, rake_cap_bb=1.75)
        for action in ("call", "check", "raise_to_350", "fold"):
            self.assertEqual(read(render(game.view())), game.view())
            game.act(action)
        end = game.view()
        self.assertEqual((end["rake_bps"], end["rake_cap"], end["buy_in"], end["rake"]), (425, 175, 6000, 8))
        self.assertEqual(read(render(end)), end)

    def test_previous_zero_rake_capture_schema_is_readable(self):
        previous = Game(2, 18).view()
        for key in ("small_blind_amount", "big_blind_amount", "rake_bps", "rake_cap", "rake"):
            del previous[key]
        self.assertEqual(read(render(previous)), previous)

    def test_fold_and_side_pot_with_refund(self):
        game = Game(3, 5, stacks=[10, 40, 100])
        game.act("fold")
        game.act("raise_to_40")
        end = game.act("fold")
        self.assertEqual(read(render(end)), end)
        self.assertGreater(sum(end["refunds"]), 0)

    def test_reject_a_crop_or_covered_number_card_or_button(self):
        view = Game(2, 33).view()
        source = render(view)
        regions = [(24, 12, 75, 37), (51, 177, 158, 198), (440, 379, 461, 404),
                   (23, 590, 87, 610)]
        for rect in regions:
            damaged = source.copy()
            ImageDraw.Draw(damaged).rectangle(rect, fill="white")
            with self.assertRaises(ValueError):
                read(damaged)
        with self.assertRaises(ValueError):
            read(source.crop((1, 0, *SIZE)))
        alpha = source.convert("RGBA")
        alpha.putpixel((0, 0), (0, 0, 0, 0))
        with self.assertRaises(ValueError):
            read(alpha)


if __name__ == "__main__":
    unittest.main()
