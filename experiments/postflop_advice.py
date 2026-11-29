"""Shared local control and consultation rule for the simulated postflop-only comparison."""
from cash_strategy import studied_jev
from cash_strategy.short_stack import decide_study


def assess(view, *, seed, reads, trials=72, temperature=.35):
    """Evaluate the unmodified local strategy and reveal only observed tendencies of live rivals."""
    plan = decide_study(view, seed=seed, temperature=temperature, trials=trials)
    live = {s["seat"] for s in view["seats"] if s["seat"] != view["hero"] and s["status"] in ("active","all_in")}
    fields = ("hands", "style", "group", "vpip", "pfr", "score")
    plan["observed_rivals"] = [
        {"seat":seat, **{k:reads[seat][k] for k in fields if k in reads[seat]}}
        for seat in sorted(live) if seat in reads
    ]
    uniform = studied_jev.family_action_draw(view, seed=seed)
    mixed = studied_jev.needs_jev(plan, temperature)
    return {"plan":plan, "uniform_draw":uniform,
            "local":studied_jev.local_control(plan, uniform_draw=uniform)["chosen"],
            "mixed":mixed, "eligible":mixed and view["street"] in ("flop", "turn", "river")}
