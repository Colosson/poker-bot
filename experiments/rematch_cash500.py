"""Re-score the diagnosed 500-deal practice session with the frozen candidate, using no provider."""
import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path

from cash_strategy.opponent_reads import TableReads
from cash_strategy.studied_jev import family_action_draw
from experiments import postflop_cash500 as historical
from experiments import tuned_validation as validation
from experiments.new_opponents import session_roster
from experiments.short_stack_ab import encoded, save_json, seed_for
from table.engine import Game


OUT = validation.OUT/"revancha500.json"
HERO = historical.HERO


def digest(obj):
    return hashlib.sha256(encoded(obj).encode()).hexdigest()


class AuditTable(Game):
    """Observe actual execution and commitments. No observation changes a policy's input."""

    def start_audit(self, seed):
        self.actions = []
        self.mix_seed = seed

    def deal_signature(self):
        return digest([self.button,[s.cards for s in self.seats],self.board,self._deck])

    def act(self, action):
        view=self.view(observer=self.actor)
        legal=[a["id"] for a in view["legal"]]
        if action not in legal:
            raise ValueError("A policy returned an unadvertised action")
        event=dict(seq=self.seq,seat=self.actor,street=self.street,chosen=action,board=list(self.board),
                   pot=view["pot"],to_call=view["to_call"],stack=view["seats"][self.actor]["stack"],legal=legal)
        if self.actor==HERO:
            event["uniform"]=family_action_draw(view,seed=self.mix_seed)
            event["visible_hash"]=digest(view)
        self.actions.append(event)
        super().act(action)


def new_arm(master):
    g=AuditTable(historical.SEATS,seed_for("cash500-deck",master),stacks=[historical.ENTRY]*6,
                 small_blind=historical.BB//2,big_blind=historical.BB,buy_in_bb=historical.MAX_ENTRY//historical.BB,
                 rake_bps=500,rake_cap_bb=3)
    return dict(game=g,reads=TableReads(6),stats=validation.arm_record(),closing=[historical.ENTRY]*6,
                rebuys=[0]*6,net=0,table_rake=0)


def one_hand(arm,policy,number,master,roster):
    game=arm["game"]
    last=arm["closing"]
    rebuys=[historical.ENTRY if s==0 else 0 for s in last]
    if number>1:
        game.next_hand(stacks=[s+r for s,r in zip(last,rebuys)])
    opening=list(game.start_stacks)
    mix=seed_for("cash500-hero",master,number)
    noise=seed_for("cash500-opponents",master,number)
    game.start_audit(mix)
    signature=game.deal_signature()
    before=arm["stats"]["overall"]["changed"]
    closing=validation.hand(game,HERO,roster,arm["reads"],noise,mix,arm["stats"],policy,placebo=False)
    net=closing[HERO]-opening[HERO]
    arm["closing"]=closing
    arm["net"]+=net
    arm["table_rake"]+=game.rake
    arm["rebuys"]=[a+b for a,b in zip(arm["rebuys"],rebuys)]
    if (arm["net"]!=closing[HERO]-historical.ENTRY-arm["rebuys"][HERO] or
            sum(closing)!=historical.ENTRY*6+sum(arm["rebuys"])-arm["table_rake"]):
        raise ValueError("Persistent funding, table fee or hero cashflow failed to balance")
    return dict(hand=number,opening=opening,closing=closing,rebuys=rebuys,hero_net_cop=net,
                hero_cards=list(game.seats[HERO].cards),button=game.button,board=list(game.board),
                table_rake_cop=game.rake,gross_pot_cop=game.final_pot,actions=game.actions,
                differing_from_baseline_in_this_arms_states=arm["stats"]["overall"]["changed"]-before,
                deal_sha256=signature)


def check_historical(actual,archived):
    fields=("hand","opening","closing","rebuys","hero_net_cop","hero_cards","button","board","table_rake_cop","gross_pot_cop")
    if any(actual[f]!=archived[f] for f in fields) or len(actual["actions"])!=len(archived["actions"]):
        raise ValueError("Historical settlement or action count mismatch")
    action_fields=("seq","seat","street","chosen","board","pot","to_call","stack","legal")
    for a,b in zip(actual["actions"],archived["actions"]):
        if any(a[f]!=b[f] for f in action_fields):
            raise ValueError("Historical action, price or menu failed to reproduce")


def stats(arm):
    own=arm["stats"]["overall"]
    deposits=historical.ENTRY+arm["rebuys"][HERO]
    return dict(hands=own["hands"],hero_turns=own["turns"],starting_cop=historical.ENTRY,
                ending_cop=arm["closing"][HERO],total_invested_cop=deposits,rebuys=arm["rebuys"][HERO]//historical.ENTRY,
                net_cop=arm["net"],bb100=100*arm["net"]/(historical.BB*own["hands"]),table_rake_cop=arm["table_rake"],
                vpip_pct=own["vpip"]/own["hands"]*100,pfr_pct=own["pfr"]/own["hands"]*100,
                own_state_decisions_changed=own["changed"],own_state_hands_with_changes=own["hands_with_changed_action"],
                own_state_change_reasons=dict(arm["stats"]["reasons"]))


def run(source=historical.OUT,output=OUT):
    design_start=validation.fingerprint(True)
    report=json.loads((source/"cash500.json").read_bytes())
    raw=(source/report["hand_log"]).read_bytes()
    if hashlib.sha256(raw).hexdigest()!=report["hand_log_sha256"] or report["status"]!="complete":
        raise ValueError("Historical log digest or status mismatch")
    settings=report["settings"]
    master=settings["master_seed"]
    state=historical.settings(master,report["hands_per_arm"])
    if any(state[k]!=v for k,v in settings.items() if k!="opponents_for_evaluation"):
        raise ValueError("Historical settings or source hash changed")
    roster=session_roster(seed_for("cash500-roster",master),hero=HERO)
    identity={str(s):dict(individual_id=r.individual_id,family=r.family) for s,r in roster.items()}
    if identity!=settings["opponents_for_evaluation"]:
        raise ValueError("Historical roster identity mismatch")
    control,candidate=new_arm(master),new_arm(master)
    paired=Counter()
    tracking=[]
    first=None
    deal_hashes=[]
    for number,line in enumerate(raw.splitlines(),1):
        record=json.loads(line)
        a=one_hand(control,"control",number,master,roster)
        b=one_hand(candidate,"candidate",number,master,roster)
        check_historical(a,record["control"])
        check_historical(a,record["jev"])  # Their nine historical model answers changed no executed choice.
        if a["deal_sha256"]!=b["deal_sha256"] or a["hero_cards"]!=b["hero_cards"]:
            raise ValueError("The candidate did not receive the same shuffled deck as the baseline")
        overlap=min(len(a["board"]),len(b["board"]))
        if a["board"][:overlap]!=b["board"][:overlap] or a["button"]!=b["button"]:
            raise ValueError("Different shared boards or buttons")
        deal_hashes.append(a["deal_sha256"])
        events_a={(e["seq"],e["visible_hash"]):e for e in a["actions"] if e["seat"]==HERO}
        events_b={(e["seq"],e["visible_hash"]):e for e in b["actions"] if e["seat"]==HERO}
        shared=events_a.keys()&events_b.keys()
        for key in shared:
            if events_a[key]["uniform"]!=events_b[key]["uniform"]:
                raise ValueError("Different uniform variates on an identical visible turn")
        paired["identical_visible_hero_turns"]+=len(shared)
        paired["changed_on_identical_visible_hero_turns"]+=sum(events_a[k]["chosen"]!=events_b[k]["chosen"] for k in shared)
        actions_a=[(e["seq"],e["seat"],e["chosen"]) for e in a["actions"]]
        actions_b=[(e["seq"],e["seat"],e["chosen"]) for e in b["actions"]]
        changed=actions_a!=actions_b
        if changed and first is None:
            i=next(i for i,(x,y) in enumerate(zip(actions_a,actions_b)) if x!=y)
            x,y=a["actions"][i],b["actions"][i]
            if (x["seat"]!=HERO or x["visible_hash"]!=y["visible_hash"] or
                    x["uniform"]!=y["uniform"] or a["opening"]!=b["opening"]):
                raise ValueError("First divergence cannot be traced to the policy on a common decision")
            first=dict(hand=number,seq=x["seq"],street=x["street"],hole=a["hero_cards"],board=x["board"],
                       pot_cop=x["pot"],to_call_cop=x["to_call"],original=x["chosen"],candidate=y["chosen"],
                       common_uniform=x["uniform"],original_hand_net=a["hero_net_cop"],candidate_hand_net=b["hero_net_cop"])
        paired["different_action_trajectory_hands"]+=changed
        paired["different_opening_stack_vector_hands"]+=a["opening"]!=b["opening"]
        paired["different_hero_net_hands"]+=a["hero_net_cop"]!=b["hero_net_cop"]
        tracking.append(dict(hand=number,control_net_cop=a["hero_net_cop"],candidate_net_cop=b["hero_net_cop"],
                    control_cumulative_net_cop=control["net"],candidate_cumulative_net_cop=candidate["net"],
                    control_closing_cop=control["closing"][HERO],candidate_closing_cop=candidate["closing"][HERO],
                    control_rebuy_cop=a["rebuys"][HERO],candidate_rebuy_cop=b["rebuys"][HERO],
                    different_action_trajectory=changed,same_starting_stacks=a["opening"]==b["opening"],
                    candidate_changed_vs_baseline_own_state=b["differing_from_baseline_in_this_arms_states"]))
    base,alt=stats(control),stats(candidate)
    if base["net_cop"]!=-795584 or base["hands"]!=500 or design_start!=validation.fingerprint(True):
        raise ValueError("Session reconciliation or frozen candidate fingerprint failed")
    for key in ("ending_cop","total_invested_cop","rebuys","net_cop","bb100"):
        if base[key]!=report["control"]["hero"][key]:
            raise ValueError("Reconstructed control differs from the published cashflow")
    delta=alt["net_cop"]-base["net_cop"]
    result=dict(kind="retrospective_single_session_paired_rematch",historical_master_seed=master,
                source_sha256=hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
                historical_handlog_sha256=report["hand_log_sha256"],candidate_fingerprint=design_start,
                complete_deck_commitment_sha256=digest(deal_hashes),matched_full_decks=len(deal_hashes),
                matched_known_opponent_identities=len(identity),control=base,candidate=alt,
                delta_candidate_minus_control_cop=delta,delta_bb100=100*delta/(len(tracking)*historical.BB),
                first_action_divergence=first,paired_checks=dict(paired),tracking=tracking,api_calls=0,cost_usd=0,
                scope="Retrospective descriptive replay of the one diagnosed session; its outcomes helped design the candidate. "
                      "The historical records and independent validation outputs are read-only. Newly shuffled cards, all six "
                      "private hands, historical player identities and mix/noise seeds are identical by hand number. "
                      "Every action came from a legal menu and controls reproduced every public action and settlement. "
                      "The historical protocol reuses the same uniform only when its draw key is the same; new menus on "
                      "divergent trajectories can change the uniform. Each arm keeps its own stacks, opponent observations "
                      "and rebuys, so post-divergence differences are path-dependent. No querying or independent-sample CI.")
    save_json(output,result)
    return result


if __name__=="__main__":
    cli=argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--source",type=Path,default=historical.OUT)
    cli.add_argument("--output",type=Path,default=OUT)
    args=cli.parse_args()
    res=run(args.source,args.output)
    print(json.dumps({k:res[k] for k in ("control","candidate","delta_candidate_minus_control_cop","first_action_divergence",
                                        "paired_checks")},indent=2))
