"""Play one continuous six-handed cash session. All amounts on the table are simulated COP."""
import argparse
import csv
import hashlib
import json
import os
import time
from pathlib import Path

from credentials import enable_jev
from storage.journal import Journal
from strategy.match import strategy_fingerprint
from strategy.match_checkpoint import MatchPaused
from strategy.policy import decide
from table.engine import Game

from .cash_opponents import choose_opponent

ROOT = Path(__file__).resolve().parents[1]
HERO = 0
OPENING = (100000, 200000, 300000, 150000, 250000, 100000)
STYLES = ("jev", "tight_aggressive", "loose_passive", "loose_aggressive", "tight_aggressive", "loose_passive")


def config_for(hands=500, seed=2811202602):
    return dict(hands=hands, seed=seed, currency="COP", seats=len(OPENING), hero=HERO,
                small_blind=5000, big_blind=10000, opening_stacks=list(OPENING),
                rebuy_amounts=list(OPENING), max_buy_in=300000, rake_bps=500, rake_cap=30000,
                styles=list(STYLES), policy_sha256=strategy_fingerprint(),
                simulation_sha256=hashlib.sha256(Path(__file__).read_bytes() +
                    Path(__file__).with_name("cash_opponents.py").read_bytes()).hexdigest())


def choose_rules(view, hand_no):
    return decide(view, "rules")


def action_event(view, choice, decision):
    opt = next(x for x in view["legal"] if x["id"] == choice)
    seat = view["seats"][view["actor"]]
    paid = opt["amount"] - seat["bet"] if choice.startswith("raise_to_") else opt["amount"]
    legal = [x["id"] for x in view["legal"]]
    result = dict(seq=view["seq"], seat=view["actor"], street=view["street"], chosen=choice, paid=paid,
                  can_raise=any(a.startswith("raise_to_") for a in legal), allin=bool(paid and paid == seat["stack"]),
                  pot=view["pot"], to_call=view["to_call"], stack=seat["stack"], legal=legal,
                  board=list(view["board"]), equity=None, pot_odds=None)
    if decision:
        for k in ("equity", "pot_odds", "confidence", "input_tokens", "output_tokens", "latency_ms"):
            result[k] = decision.get(k)
    return result


def play(config, journal, session, choose_hero, progress=None):
    journal.append(session, 0, 0, "cash_config", config)
    cached = {e["hand"]:e["payload"] for e in journal.events(session) if e["kind"]=="cash_hand"}
    if sorted(cached) != list(range(1, len(cached)+1)):
        raise ValueError("El registro contiene manos discontinuas")
    bb = config["big_blind"]
    game = Game(config["seats"],config["seed"],stacks=config["opening_stacks"],small_blind=config["small_blind"],
                big_blind=bb,buy_in_bb=config["max_buy_in"]//bb,rake_bps=config["rake_bps"],rake_cap_bb=config["rake_cap"]/bb)
    opening = list(config["opening_stacks"])
    rebuys = [0] * config["seats"]
    hands = []
    for hand in range(1,config["hands"]+1):
        if hand > 1:
            closing = hands[-1]["closing"]
            rebuys = [amount if stack == 0 else 0 for stack,amount in zip(closing,config["rebuy_amounts"])]
            opening = [stack+rebuy for stack,rebuy in zip(closing,rebuys)]
            game.next_hand(stacks=opening)
        cards = game.view(observer=HERO)["seats"][HERO]["cards"]
        actions = []
        while not game.done:
            view = game.view(observer=game.actor)
            actor = game.actor
            if hand in cached:
                event = cached[hand]["actions"][view["seq"]]
                if (event["seat"],event["street"],event["pot"]) != (actor,view["street"],view["pot"]):
                    raise ValueError("La reconstrucción difiere del registro de la sesión")
                action = event["chosen"]
            else:
                decision = choose_hero(view, hand_no=hand) if actor==HERO else None
                action = decision["chosen"] if decision else choose_opponent(view,config["seed"],config["styles"][actor])
                event = action_event(view,action,decision)
            game.act(action)
            actions.append(event)
        end = game.view(observer=HERO)
        closing = [s["stack"] for s in end["seats"]]
        if sum(opening) != sum(closing)+end["rake"]:
            raise ValueError("Las fichas de la mesa no cuadran")
        item = dict(hand=hand,button=end["button"],opening=opening,closing=closing,rebuys=rebuys,
                    net=closing[HERO]-opening[HERO],rake=end["rake"],gross_pot=end["final_pot"],
                    showdown=end["street"]=="showdown",hero_showdown=end["street"]=="showdown" and end["seats"][HERO]["status"]!="folded",
                    hero_payout=end["payouts"][HERO],hero_cards=cards,board=end["board"],actions=actions)
        if hand in cached:
            if item != cached[hand]:
                raise ValueError("El cierre de la mano difiere del registro guardado")
        else:
            journal.append(session,hand,0,"cash_hand",item)
            if progress and (hand%25==0 or hand==config["hands"]):
                progress(hand)
        hands.append(item)
    if sum(h["net"] for h in hands) != hands[-1]["closing"][HERO]-OPENING[HERO]-sum(h["rebuys"][HERO] for h in hands):
        raise ValueError("El saldo del héroe no cuadra con sus entradas")
    return hands


def aggregate(hands):
    net = sum(h["net"] for h in hands)
    actions = [a for h in hands for a in h["actions"] if a["seat"]==HERO]
    return dict(hands=len(hands), net_cop=net, bb100=100*net/(10000*len(hands)), rebuys=sum(bool(h["rebuys"][HERO]) for h in hands),
                raises=sum(a["chosen"].startswith("raise_to_") for a in actions), opportunities=sum(a["can_raise"] for a in actions),
                decisions=len(actions), ending_stack=hands[-1]["closing"][HERO])


def write_csv(directory,hands):
    path=directory/"manos.csv"
    with path.open("w",newline="",encoding="utf-8") as file:
        w=csv.writer(file)
        w.writerow(("mano","boton_asiento_desde_1","stack_inicial_COP","recarga_antes_COP","stack_final_COP","neto_mano_COP",
                    "neto_acumulado_COP","rake_mesa_COP","cartas_jev","comunitarias","jev_showdown","acciones_jev"))
        net=0
        for h in hands:
            net+=h["net"]
            w.writerow((h["hand"],h["button"]+1,h["opening"][HERO],h["rebuys"][HERO],h["closing"][HERO],h["net"],net,
                        h["rake"]," ".join(h["hero_cards"])," ".join(h["board"]),int(h["hero_showdown"]),
                        " | ".join(a["street"]+" "+a["chosen"] for a in h["actions"] if a["seat"]==HERO)))


def run(directory, mode, cap, count, seed):
    directory.mkdir(parents=True,exist_ok=True)
    cfg=config_for(count,seed)
    journal=Journal(directory/"sesion.sqlite3")
    name="cash/"+directory.name+"/"+mode
    if mode=="rules":
        hands=play(cfg,journal,name,choose_rules)
        control=aggregate(hands)
        (directory/"control.json").write_text(json.dumps(control,indent=2)+"\n")
        print(json.dumps(control),flush=True)
        return
    if not 0<cap<=0.10:
        raise ValueError("Fija el presupuesto autorizado, como máximo 0.10 USD")
    from .cash_jev import CashJev
    enable_jev()
    if not os.environ.get("TYPESAFE_API_KEY"):
        raise ValueError("Falta la clave local de TypeSafe")
    with CashJev(directory/"jev.sqlite3",cfg,max_usd=cap,max_calls=3000,trials=72,timeout=15,retry_transient=True) as jev:
        def progress(hand):
            usage=jev.summary()
            print(f"{hand}/{count} manos · {usage['calls_attempted']} consultas · USD {usage['known_cost_usd']:.5f}",flush=True)
        def hero(view,hand_no):
            for attempt in range(3):
                try:
                    return jev.decide(view,hand_no=hand_no)
                except MatchPaused as err:
                    if str(err)!="provider_fallback" or attempt==2:
                        raise
                    time.sleep(2**attempt)
        hands=play(cfg,journal,name,hero,progress)
        measured=jev.summary()
    usage=dict(calls=measured["calls_attempted"],input_tokens=measured["input_tokens"],output_tokens=measured["output_tokens"],
               known_usd=measured["known_cost_usd"],committed_usd=measured["committed_upper_usd"],unknown_usage=measured["unknown_usage"],
               max_usd=measured["max_usd"],successes=measured["successful_decisions"])
    stats=aggregate(hands)
    if usage["successes"] != stats["decisions"]:
        raise ValueError("El número de decisiones aplicadas no coincide con el de Jev")
    summary=dict(config=cfg,usage=usage,result=stats)
    if (directory/"control.json").exists():
        summary["control"]=json.loads((directory/"control.json").read_text())
    journal.append(name,0,0,"cash_result",summary)
    (directory/"resultado.json").write_text(json.dumps(summary,indent=2)+"\n")
    write_csv(directory,hands)
    from .cash_report import write_report
    write_report(directory,{**cfg,"control":summary.get("control")},hands,usage)
    print(json.dumps(summary),flush=True)


def publish(directory):
    from .archive import _StudyQueue, _connection
    from storage.sync import sync
    name="cash/"+directory.name+"/jev"
    local=Journal(directory/"sesion.sqlite3")
    events=local.events(name)
    if not any(e["kind"]=="cash_result" for e in events):
        raise ValueError("Falta el cierre de la sesión")
    main=Journal(ROOT/"runs"/"poker.sqlite3")
    for event in events:
        main.append(name,event["hand"],event["seq"],event["kind"],event["payload"])
    queue=_StudyQueue(main,name)
    if queue.pending():
        sync(queue,*_connection())
    confirmed=queue.confirmed(events)
    if confirmed != len(events):
        raise RuntimeError(f"Confirmados {confirmed} de {len(events)} eventos")
    print(f"Dokploy confirmó {confirmed} registros de la sesión. Las decisiones están dentro de cada mano.")


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("rules","jev","publish"))
    parser.add_argument("directory", type=Path)
    parser.add_argument("--max-usd",type=float,default=0)
    parser.add_argument("--hands",type=int,default=500)
    parser.add_argument("--seed",type=int,default=2811202602)
    a=parser.parse_args()
    if not 1<=a.hands<=500:
        parser.error("Indica entre una y 500 manos")
    if a.mode=="publish":
        publish(a.directory)
    else:
        run(a.directory,a.mode,a.max_usd,a.hands,a.seed)
