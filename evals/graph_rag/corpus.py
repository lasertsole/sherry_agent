"""Synthetic corpus and gold-annotated QA items for the graph-RAG evals.

This module is the single source of truth for the deterministic retrieval and
answer-correctness harnesses. The corpus keeps the original three fixture
documents (``zenith`` / ``deeppath`` / ``atlas9``) and the multi-hop bench's
aerospace/metals chain, then adds look-alike distractor entities (Titan
Alloys vs Titan Software, Kepler-7 vs Kepler Press, Meridian Bank vs Kestrel
Bank, Atlas-9 vs Atlas Metals) and cross-theme bridges.

Each :class:`QAItem` carries ``gold_passages`` (corpus filenames that must be
retrieved) and ``gold_entities``. For multi-hop questions ``gold_entities``
doubles as the bridge-token list used by ``multihop_bench.py``; the bench keeps
its own QUESTIONS table untouched so its existing behaviour is unchanged.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

Category = Literal["single_hop", "multi_hop", "definition", "factual"]


@dataclass(frozen=True)
class QAItem:
    """One eval question with deterministic gold annotations."""

    question: str
    reference: str
    gold_passages: list[str]
    gold_entities: list[str]
    category: Category
    hops: int


CORPUS: dict[str, str] = {
    # --- original suite fixtures (semantics preserved) ---
    "zenith.txt": (
        "Zenith Dynamics is a robotics company founded by Mira Chen in 2019, headquartered in Shenzhen. "
        "Mira Chen started Zenith Dynamics after leaving DeepPath Labs, where she led the manipulation team. "
        "The company's flagship product, the Atlas-9 warehouse robot, ships to 40 logistics sites worldwide. "
        "Founder Mira Chen remains CEO of Zenith Dynamics today."
    ),
    "deeppath.txt": (
        "DeepPath Labs is an AI research startup co-founded by Rafael Osei and Lin Xiu in 2016, based in Hangzhou. "
        "The lab is known for the GraspNet benchmark and for pioneering compliant manipulation controllers. "
        "Rafael Osei currently serves as chief scientist of DeepPath Labs."
    ),
    "atlas9.txt": (
        "The Atlas-9 warehouse robot, developed by Zenith Dynamics together with Harbin Institute of Technology, "
        "carries a payload of 500 kg and runs 14 hours on a single charge. "
        "It uses a compliant manipulation controller licensed from DeepPath Labs."
    ),
    # --- multihop_bench aerospace / metals / finance chain ---
    "nova.txt": (
        "Nova Aerospace is a launch-services company based in Trondheim. "
        "Nova Aerospace operates the Kepler-7 launch pad, a polar-orbit facility "
        "on the Norwegian coast. Nova Aerospace was founded in 2009 and employs "
        "260 engineers."
    ),
    "kepler.txt": (
        "The Kepler-7 launch pad uses beryllium clamps machined by Titan Alloys. "
        "The pad's cryogenic lines were refurbished in 2021. Kepler-7 supports up "
        "to twelve launches per year and serves three satellite operators."
    ),
    "titan.txt": (
        "Titan Alloys is a specialty metals supplier in Bergen. Titan Alloys is a "
        "wholly owned subsidiary of Fenwick Holdings. Titan Alloys also sells "
        "titanium plate to shipyards and machine shops."
    ),
    "fenwick.txt": (
        "Fenwick Holdings is a private investment group in Zurich. Fenwick Holdings "
        "acquired Titan Alloys in 2019. The group also holds a minority stake in "
        "Meridian Bank and funds industrial research at Vela University."
    ),
    "vela.txt": (
        "Vela University's materials laboratory licensed a spin-transfer coating "
        "process to Fenwick Holdings in 2018. The coating reduces wear on "
        "beryllium tooling. Vela University publishes its results openly."
    ),
    "meridian.txt": (
        "Meridian Bank is an investment bank in Geneva. Meridian Bank co-invests "
        "with Fenwick Holdings in industrial firms and advises on cross-border "
        "acquisitions."
    ),
    "sable_motors.txt": (
        "Sable Motors manufactures electric buses in Poland. Sable Motors buys "
        "battery packs from Volta Cells and sells fleets to Nordic Rail."
    ),
    "volta_cells.txt": (
        "Volta Cells produces lithium battery packs in Gdansk. Volta Cells "
        "supplies Sable Motors and Nordic Rail with traction batteries."
    ),
    "nordic_rail.txt": (
        "Nordic Rail operates freight trains across Scandinavia. Nordic Rail "
        "leases electric locomotives from Sable Motors and hauls timber."
    ),
    # --- look-alike distractors from the bench ---
    "titan_software.txt": (
        "Titan Software builds payroll systems for small businesses. Titan Software "
        "has no connection to metals, mining or aerospace."
    ),
    "kepler_press.txt": (
        "Kepler Press publishes astronomy textbooks. Kepler Press is based in "
        "Vienna and distributes through university bookshops."
    ),
    "aurora_media.txt": (
        "Aurora Media is a publishing house in Lisbon. Aurora Media prints trade "
        "magazines for the maritime industry and runs an astronomy book imprint."
    ),
    "kestrel_bank.txt": (
        "Kestrel Bank is a retail bank in Sweden. Kestrel Bank serves private "
        "customers and small firms in the Baltic region."
    ),
    "polaris_bank.txt": (
        "Polaris Bank is a commercial bank in Oslo. Polaris Bank finances shipping "
        "companies and offshore service vessels."
    ),
    "helios_energy.txt": (
        "Helios Energy operates solar farms in Spain. Helios Energy sells "
        "electricity to regional utilities and invests in battery storage."
    ),
    "orion_foods.txt": (
        "Orion Foods is a grocery chain in Portugal. Orion Foods sources olive oil "
        "from Alentejo farms and runs 90 stores."
    ),
    "quill_labs.txt": (
        "Quill Labs develops laboratory automation software in Boston. Quill Labs "
        "serves university chemistry departments and hospital labs."
    ),
    "terra_grain.txt": (
        "Terra Grain exports wheat from Ukraine. Terra Grain ships through Baltic "
        "ports and leases silos from local cooperatives."
    ),
    "cinder_steel.txt": (
        "Cinder Steel operates a rolling mill in Sweden. Cinder Steel buys scrap "
        "metal from Baltic recyclers and sells rebar to builders."
    ),
    "vera_pharma.txt": (
        "Vera Pharma develops antivirals in Basel. Vera Pharma licenses compounds "
        "from university labs and runs phase-two trials."
    ),
    # --- additional bridge documents and same-name distractors ---
    "atlas_metals.txt": (
        "Atlas Metals is a copper smelter in Chile. Atlas Metals is unrelated to "
        "the Atlas-9 warehouse robot and to any robotics company."
    ),
    "nova_media.txt": (
        "Nova Media is a streaming service in Toronto. Nova Media has no connection "
        "to launch services or to the Kepler-7 launch pad."
    ),
    "titan_mining.txt": (
        "Titan Mining operates an open-pit iron mine in Australia. Titan Mining is "
        "not affiliated with Titan Alloys or Titan Software."
    ),
    "zenith_capital.txt": (
        "Zenith Capital is a venture fund in London. Zenith Capital invests in "
        "logistics startups but is not related to Zenith Dynamics."
    ),
    "meridian_air.txt": (
        "Meridian Air is a regional airline in Nairobi. Meridian Air has no link to "
        "Meridian Bank or to Fenwick Holdings."
    ),
    "vela_systems.txt": (
        "Vela Systems sells weather balloons in Colorado. Vela Systems is unrelated "
        "to Vela University and to materials research."
    ),
    "beryllium_supply.txt": (
        "Beryllium clamps are machined from beryllium plate for cryogenic launch "
        "pads. The clamps used at Kepler-7 are supplied through Titan Alloys."
    ),
    "polar_orbit.txt": (
        "A polar-orbit facility needs reinforced cryogenic lines and beryllium "
        "clamps. Kepler-7 is the polar-orbit facility operated by Nova Aerospace."
    ),
    "graspnet_bench.txt": (
        "GraspNet is a benchmark for robotic grasping. DeepPath Labs published "
        "GraspNet in 2018 alongside its compliant manipulation controller."
    ),
    "manipulation_review.txt": (
        "The Manipulation Review is a trade newsletter covering compliant "
        "controllers. It regularly cites DeepPath Labs and Zenith Dynamics."
    ),
    "mira_chen.txt": (
        "Mira Chen is a robotics engineer. She founded Zenith Dynamics in 2019 "
        "after leading the manipulation team at DeepPath Labs."
    ),
    "atlas_logistics.txt": (
        "The Atlas-9 warehouse robot is deployed at 40 logistics sites worldwide. "
        "Each site runs the robot for 14 hours on a single charge."
    ),
    "shenzhen_robotics.txt": (
        "The Shenzhen robotics cluster includes Zenith Dynamics. The cluster "
        "supplies components to the Atlas-9 warehouse robot programme."
    ),
    "coating_process.txt": (
        "The spin-transfer coating process reduces wear on beryllium tooling. Vela "
        "University licensed the process to Fenwick Holdings in 2018."
    ),
    "fenwick_ventures.txt": (
        "Fenwick Holdings funds industrial research at Vela University and holds "
        "minority stakes in Meridian Bank. It acquired Titan Alloys in 2019."
    ),
    "nordic_banking.txt": (
        "Nordic banking regulators oversee Kestrel Bank and Polaris Bank. Meridian "
        "Bank is a Swiss investment bank outside that regulatory perimeter."
    ),
    "volta_grid.txt": (
        "Volta Cells supplies traction batteries to Nordic Rail and Sable Motors. "
        "Its Gdansk plant also packs cells for Helios Energy storage."
    ),
    "helios_storage.txt": (
        "Helios Energy invests in battery storage. Its storage cabinets use packs "
        "from Volta Cells and are installed across Spain."
    ),
    "aurora_astronomy.txt": (
        "Aurora Media runs an astronomy book imprint. The imprint distributes "
        "through Kepler Press, which publishes astronomy textbooks in Vienna."
    ),
    "vera_trials.txt": (
        "Vera Pharma licenses antiviral compounds from university labs. Its "
        "phase-two trials are registered in Basel and run across Europe."
    ),
    "orion_olive.txt": (
        "Orion Foods sources olive oil from Alentejo farms. The grocery chain runs "
        "90 stores in Portugal and competes with Terra Grain imports."
    ),
    "terra_silos.txt": (
        "Terra Grain leases silos from Baltic cooperatives. Its wheat exports pass "
        "through the same ports used by Nordic Rail freight trains."
    ),
    "quill_chemistry.txt": (
        "Quill Labs sells laboratory automation to university chemistry departments. "
        "Its software is also used by hospital labs and by Vera Pharma."
    ),
    "cinder_rebar.txt": (
        "Cinder Steel sells rebar to builders. The rolling mill buys scrap metal "
        "from Baltic recyclers and competes with Titan Alloys plate."
    ),
    "harbin_robotics.txt": (
        "Harbin Institute of Technology co-developed the Atlas-9 warehouse robot "
        "with Zenith Dynamics. Its control group studies compliant manipulation."
    ),
    "trondheim_launch.txt": (
        "Trondheim hosts Nova Aerospace and its polar-orbit launch operations. "
        "The Kepler-7 pad is the company's main facility on the Norwegian coast."
    ),
    "zurich_holdings.txt": (
        "Zurich is home to Fenwick Holdings. The private investment group acquired "
        "Titan Alloys in 2019 and holds a stake in Meridian Bank."
    ),
    "baltic_recyclers.txt": (
        "Baltic recyclers supply scrap metal to Cinder Steel. The cooperatives also "
        "lease silos to Terra Grain near the port."
    ),
    "alentejo_farms.txt": (
        "Alentejo farms supply olive oil to Orion Foods. The farms export through "
        "the same Baltic ports used by Terra Grain."
    ),
}


QA_PAIRS: list[QAItem] = [
    QAItem(
        question="Who founded Zenith Dynamics?",
        reference="Zenith Dynamics was founded by Mira Chen in 2019.",
        gold_passages=["zenith.txt", "mira_chen.txt"],
        gold_entities=["Mira Chen", "Zenith Dynamics"],
        category="single_hop",
        hops=1,
    ),
    QAItem(
        question="What product does Zenith Dynamics make and where is it deployed?",
        reference="The Atlas-9 warehouse robot, deployed at 40 logistics sites worldwide.",
        gold_passages=["zenith.txt", "atlas9.txt", "atlas_logistics.txt"],
        gold_entities=["Atlas-9", "Zenith Dynamics"],
        category="factual",
        hops=1,
    ),
    QAItem(
        question="Where did Mira Chen work before founding Zenith Dynamics?",
        reference="At DeepPath Labs, where she led the manipulation team.",
        gold_passages=["zenith.txt", "deeppath.txt", "mira_chen.txt"],
        gold_entities=["Mira Chen", "DeepPath Labs"],
        category="multi_hop",
        hops=2,
    ),
    QAItem(
        question="What is the payload capacity of the Atlas-9 robot?",
        reference="500 kg.",
        gold_passages=["atlas9.txt"],
        gold_entities=["Atlas-9"],
        category="factual",
        hops=1,
    ),
    QAItem(
        question="What is the GraspNet benchmark?",
        reference="GraspNet is a benchmark for robotic grasping published by DeepPath Labs.",
        gold_passages=["deeppath.txt", "graspnet_bench.txt"],
        gold_entities=["GraspNet", "DeepPath Labs"],
        category="definition",
        hops=1,
    ),
    QAItem(
        question="What is a compliant manipulation controller?",
        reference="A compliant manipulation controller is a controller pioneered by DeepPath Labs and licensed to Zenith Dynamics.",
        gold_passages=["deeppath.txt", "atlas9.txt", "graspnet_bench.txt"],
        gold_entities=["compliant manipulation controller", "DeepPath Labs"],
        category="definition",
        hops=1,
    ),
    QAItem(
        question="Who is the chief scientist of DeepPath Labs?",
        reference="Rafael Osei is the chief scientist of DeepPath Labs.",
        gold_passages=["deeppath.txt"],
        gold_entities=["Rafael Osei", "DeepPath Labs"],
        category="factual",
        hops=1,
    ),
    QAItem(
        question="How is Nova Aerospace connected to Fenwick Holdings?",
        reference=(
            "Nova Aerospace operates the Kepler-7 launch pad; the pad uses beryllium "
            "clamps machined by Titan Alloys; Titan Alloys is owned by Fenwick Holdings."
        ),
        gold_passages=["nova.txt", "kepler.txt", "titan.txt", "fenwick.txt"],
        gold_entities=["kepler", "titan alloys"],
        category="multi_hop",
        hops=3,
    ),
    QAItem(
        question="How is Vela University connected to Nova Aerospace?",
        reference=(
            "Vela University licensed a coating process to Fenwick Holdings; Fenwick "
            "owns Titan Alloys; Titan Alloys machines clamps for the Kepler-7 launch "
            "pad; Nova Aerospace operates Kepler-7."
        ),
        gold_passages=["vela.txt", "fenwick.txt", "titan.txt", "kepler.txt", "nova.txt"],
        gold_entities=["fenwick", "titan alloys", "kepler"],
        category="multi_hop",
        hops=4,
    ),
    QAItem(
        question="How is Sable Motors connected to Nordic Rail?",
        reference="Sable Motors buys battery packs from Volta Cells; Volta Cells supplies Nordic Rail.",
        gold_passages=["sable_motors.txt", "volta_cells.txt", "nordic_rail.txt"],
        gold_entities=["volta"],
        category="multi_hop",
        hops=2,
    ),
    QAItem(
        question="Who owns Titan Alloys?",
        reference="Fenwick Holdings owns Titan Alloys.",
        gold_passages=["titan.txt", "fenwick.txt"],
        gold_entities=["Fenwick Holdings", "Titan Alloys"],
        category="factual",
        hops=0,
    ),
    QAItem(
        question="What does Nova Aerospace operate?",
        reference="Nova Aerospace operates the Kepler-7 launch pad.",
        gold_passages=["nova.txt"],
        gold_entities=["Kepler-7", "Nova Aerospace"],
        category="factual",
        hops=0,
    ),
    QAItem(
        question="Which company machines the beryllium clamps for Kepler-7, Titan Alloys or Titan Software?",
        reference="Titan Alloys machines the beryllium clamps; Titan Software builds payroll systems and is unrelated.",
        gold_passages=["kepler.txt", "titan.txt", "titan_software.txt", "beryllium_supply.txt"],
        gold_entities=["Titan Alloys", "Titan Software"],
        category="single_hop",
        hops=1,
    ),
    QAItem(
        question="Which bank co-invests with Fenwick Holdings, Meridian Bank or Kestrel Bank?",
        reference="Meridian Bank co-invests with Fenwick Holdings; Kestrel Bank is a Swedish retail bank.",
        gold_passages=["fenwick.txt", "meridian.txt", "kestrel_bank.txt", "nordic_banking.txt"],
        gold_entities=["Meridian Bank", "Kestrel Bank"],
        category="single_hop",
        hops=1,
    ),
]


def bridge_entities(item: QAItem) -> list[str]:
    """Return the bridge tokens of a multi-hop item, empty for other categories.

    ``gold_entities`` is the unified annotation source: multi-hop items store
    their bridge tokens there, mirroring ``multihop_bench.QUESTIONS`` without
    importing (or changing) the bench module.
    """
    return list(item.gold_entities) if item.category == "multi_hop" else []


__all__ = ["CORPUS", "QAItem", "QA_PAIRS", "bridge_entities"]
