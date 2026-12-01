"""Rebuild a policy-ready `view` from a PPPoker table capture.

Until the recognizer is calibrated against the real PPPoker client layout,
`read_pppoker` raises :class:`CalibrationRequired`. The calibration samples
come from `python3 -m pppoker.advisor --calibrate` and this module is the
single seam that must learn the client's table.

The view returned must match the schema consumed by the policies in
``strategy/`` and ``cash_strategy/`` (see ``table.engine.Game.view``):

* ``hand``, ``seq``          int; ``done`` bool; ``street`` str (preflop/flop/
  turn/river); ``actor`` int; ``hero`` int; ``button`` int.
* ``board``                  list[str] of public cards (2-char card codes).
* ``pot``                    int (chips committed this hand); ``to_call`` int.
* ``big_blind_amount``       int; ``small_blind_amount`` int.
* ``rake_bps``, ``rake_cap`` int (may be 0).
* ``legal``                  list of action dicts, each ``{"id", "label",
                             "amount"}``; ``id`` in fold/check/call/raise_to_N.
* ``seats``                  list of seat dicts. Every seat: ``seat`` (index),
                             ``status`` (active/all_in/folded/out), ``stack``,
                             ``bet``, ``committed``. The hero seat also has
                             ``cards`` (its two private cards).
* ``preflop_history``        optional list of ``{"seat", "chosen"}``.
* ``pressure_history``       optional list of ``{"street", "seat", "chosen"}``.
* ``opponent_reads``         optional dict seat -> read (may be empty).

Coordinates for clicking come from ``pppoker_targets`` (calibrated separately),
because the simulator's ``display.board.targets`` refer to its own 1000x640
canvas, not to the PPPoker client.
"""

from .scout import ScoutError

__all__ = ["CalibrationRequired", "read_pppoker", "pppoker_targets"]


class CalibrationRequired(NotImplementedError):
    """The PPPoker recognizer has not been calibrated for this table layout."""


def read_pppoker(image, *, table=None):
    """Recognize a PPPoker table capture into a policy-ready view dict.

    ``image`` is a PIL Image of the table window. ``table`` is an optional
    calibration profile (dict) describing button coordinates and regions.

    Raises CalibrationRequired until calibrated; returns the view on success.
    """
    raise CalibrationRequired(
        "El lector de PPPoker aún no está calibrado. Ejecuta "
        "`python3 -m pppoker.advisor --calibrate CARPETA` con la mesa visible y "
        "envía las capturas para ajustar el reconocedor."
    )


def pppoker_targets(view, *, table):
    """Map action ids to PPPoker window coordinates for the current table.

    Returns ``{action_id: (x, y)}`` in window-relative logical points. Unlike
    the simulator's ``display.board.targets``, these coordinates come from a
    calibration profile, not from a fixed canvas.
    """
    if not table or not table.get("targets"):
        raise CalibrationRequired(
            "Falta el perfil de calibración con las coordenadas de los botones."
        )
    return dict(table["targets"])
