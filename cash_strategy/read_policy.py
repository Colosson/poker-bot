"""Conservative adjustments for mixed choices based on observed opponents."""
from . import knobs
from .short_stack import decide_study, sample


def decide_with_reads(view, *, seed, temperature=.35, trials=72):
    plan = decide_study(view, seed=seed, temperature=temperature, trials=trials)
    seats = {s["seat"] for s in view["seats"] if s["seat"]!=view["hero"] and s["status"] in ("active","all_in")}
    readings = [{**read,"seat":int(seat)} for seat,read in view.get("opponent_reads",{}).items()
                if int(seat) in seats]
    plan["observed_rivals"] = sorted(readings,key=lambda r:r["seat"])
    plan["read_adjustment"] = None
    max_depth = knobs.deep_patches().get("reads_max_depth_bb", 60)
    if len(plan["action_weights"])<2 or plan["effective_bb"]>max_depth or not readings:
        return plan
    aggressive = [a["seat"] for a in view.get("preflop_history",[]) if a["chosen"].startswith("raise_to_")]
    # Preflop defense uses the raiser; a postflop HU spot uses the one remaining rival.
    if plan["context"] in ("facing_open","facing_reraise") and aggressive:
        read = next((r for r in readings if r["seat"]==aggressive[-1]),None)
        if not read:return plan
        if read["style"] in ("calling_station","tight_passive","loose_passive"):
            factors,reason = {"fold":1.35,"raise":.78,"call":.94},"passive_player_raised"
        elif read["style"]=="erratic_aggressive":
            factors,reason = {"call":1.16,"raise":1.08,"fold":.95},"wide_aggressor"
        else:return plan
    elif plan["context"]=="postflop" and len(seats)==1 and readings[0]["style"] in ("calling_station","loose_passive"):
        value = plan["eligible_equity"] >= .60
        factors,reason = {"raise":1.28 if value else .68}, ("value_vs_caller" if value else "less_bluff_vs_caller")
    else:
        return plan
    weights = {a:p*factors.get("raise" if a.startswith("raise_to_") else a,1.)
               for a,p in plan["action_weights"].items()}
    total=sum(weights.values())
    plan["action_weights"]={a:w/total for a,w in weights.items()}
    plan["chosen"]=sample(plan["action_weights"],view,seed)
    plan["read_adjustment"]=reason
    return plan
