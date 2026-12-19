"""Une phrase fautive se retouche ; une correction qui dégrade s'annule.

Rejeu `770e44df` (12/12/2026). La relecture finale a réécrit six chapitres, a
épuisé son enveloppe, et a laissé deux blocs sur trois phrases (« Huit risques »
au-dessus d'un tableau de dix, « 3,5 % (3,5 %) »). 24 anomalies avant, 26
après : deux des notes venaient de ses propres réécritures. Et la note du CHECK
INITIAL, sur la fiche projet, n'était rejugée par personne.
"""
from __future__ import annotations

from decimal import Decimal
from typing import Any

import pytest

from generation import controle_final, cost, retouche
from generation.verification.rapport import RapportControle

pytestmark = pytest.mark.django_db

PHRASE = "Huit risques couvrent ce marché, du plus probable au plus lourd."
PAYLOAD = {
    "chapitre": 12, "titre": "Les risques",
    "blocs": [
        {"type": "paragraphe", "texte": PHRASE},
        {"type": "paragraphe", "texte": "Le premier tient au prix des abonnements."},
    ],
    "donnees_utilisees": [],
    "resume": "Dix risques sont classés, avec la parade retenue pour chacun.",
}
NOTE = (
    "Ch.12 : remplacer « Huit risques couvrent ce marché » "
    "par « Dix risques couvrent ce marché »."
)


#: Un client que ces tests n'appellent pas : le juge est doublé.
_SANS_APPEL: Any = object()


class _Resultat:
    input_tokens = 900
    output_tokens = 60
    model = "claude-sonnet-5"

    def __init__(self, remplacements: Any) -> None:
        self.payload = {"remplacements": remplacements}


class _Correcteur:
    def __init__(self, remplacements: Any) -> None:
        self.remplacements = remplacements
        self.prompts: list[str] = []

    def complete_structured(self, **options: Any) -> _Resultat:
        self.prompts.append(options["prompt"])
        return _Resultat(self.remplacements)


@pytest.fixture
def job() -> Any:
    from catalog.models import DeliverableType, Offer
    from customers.models import Customer
    from generation.services import bootstrap_generation_job
    from intake.models import IntakeStatus, IntakeSubmission
    from orders.models import Order

    offre = Offer.objects.create(
        name="Étude", slug="em-retouche", deliverable_type=DeliverableType.MARKET_STUDY,
    )
    client = Customer.objects.create(email="retouche@exemple.fr")
    commande = Order.objects.create(
        systeme_order_id="cmd-retouche", customer=client, offer=offre
    )
    soumission = IntakeSubmission.objects.create(
        order=commande, status=IntakeStatus.NORMALIZED,
        normalized_variables={"SECTEUR": "information juridique", "PAYS": "France"},
    )
    return bootstrap_generation_job(soumission)


def _chapitre(job: Any, numero: int = 12) -> Any:
    chapitre = job.chapters.get(chapter_number=numero)
    chapitre.payload = {**PAYLOAD, "chapitre": numero}
    chapitre.content = PHRASE
    chapitre.save(update_fields=["payload", "content"])
    return chapitre


BON = [{"avant": "Huit risques couvrent ce marché", "apres": "Dix risques couvrent ce marché"}]


# ── 1. La retouche ──────────────────────────────────────────────────────────


def test_la_phrase_reprochee_est_remplacee_et_rien_d_autre(job: Any) -> None:
    chapitre = _chapitre(job)
    correcteur = _Correcteur(BON)

    assert retouche.retoucher_chapitre(job, chapitre, [NOTE], client=correcteur) == 1

    chapitre.refresh_from_db()
    textes = [bloc["texte"] for bloc in chapitre.payload["blocs"]]
    assert textes == [
        "Dix risques couvrent ce marché, du plus probable au plus lourd.",
        "Le premier tient au prix des abonnements.",
    ]
    assert "Dix risques couvrent ce marché" in chapitre.content
    assert PHRASE in correcteur.prompts[0] and NOTE in correcteur.prompts[0]


def test_la_retouche_est_comptee_au_dossier(job: Any) -> None:
    chapitre = _chapitre(job)
    avant = cost.current_job_cost_eur(job)

    retouche.retoucher_chapitre(job, chapitre, [NOTE], client=_Correcteur(BON))

    assert cost.current_job_cost_eur(job) > avant


@pytest.mark.parametrize("remplacements", [
    [],
    [{"avant": "Neuf risques pèsent sur ce marché", "apres": "Dix risques"}],  # absent du chapitre
    [{"avant": "Huit", "apres": "Dix"}],  # trop court pour désigner un passage
    [{"avant": PHRASE, "apres": ""}, {"avant": "Le premier tient au prix des abonnements.",
                                      "apres": ""}],  # viderait les champs
    "n'importe quoi",
])
def test_une_retouche_qui_ne_s_applique_pas_ne_pretend_rien(
    job: Any, remplacements: Any,
) -> None:
    """Contre-épreuve (règle 2) : zéro appliqué, chapitre intact."""
    chapitre = _chapitre(job)

    assert retouche.retoucher_chapitre(
        job, chapitre, [NOTE], client=_Correcteur(remplacements)
    ) == 0

    chapitre.refresh_from_db()
    assert chapitre.payload["blocs"][0]["texte"] == PHRASE


def test_la_structure_du_chapitre_ne_se_retouche_pas(job: Any) -> None:
    payload, appliques = retouche.appliquer(
        {**PAYLOAD, "blocs": [{"type": "paragraphe", "texte": "paragraphe paragraphe"}]},
        [{"avant": "paragraphe", "apres": "tableau___"}],
    )
    assert appliques == 1
    assert payload["blocs"][0] == {"type": "paragraphe", "texte": "tableau___ tableau___"}


def test_un_chapitre_sans_structure_n_appelle_personne(job: Any) -> None:
    correcteur = _Correcteur(BON)
    chapitre = job.chapters.get(chapter_number=12)

    assert retouche.retoucher_chapitre(job, chapitre, [NOTE], client=correcteur) == 0
    assert correcteur.prompts == []


# ── 2. Dans la relecture finale ─────────────────────────────────────────────


class _Livrable:
    controle = RapportControle()


def _monter(monkeypatch: pytest.MonkeyPatch, lectures: list[tuple[Any, ...]]) -> list[int]:
    from documents import livrable_word
    from generation import checks_blocs
    from generation import runner as moteur

    reecrits: list[int] = []
    monkeypatch.setattr(livrable_word, "assembler_livrable_word", lambda j, **k: _Livrable())
    monkeypatch.setattr(livrable_word, "chaine_word_active", lambda j: True)
    monkeypatch.setattr(
        moteur, "regenerate_chapter", lambda j, c, **k: reecrits.append(c.chapter_number)
    )
    monkeypatch.setattr(
        controle_final, "_echecs_du_gate",
        lambda j: lectures.pop(0) if len(lectures) > 1 else lectures[0],
    )
    monkeypatch.setattr(checks_blocs, "rejouer_les_checks_ouverts", lambda j, **k: 0)
    return reecrits


def _note(chapitre: int, texte: str = NOTE) -> Any:
    from generation.gate import GateFailure

    return GateFailure(check="check_bloc_non_resolu", chapter_number=chapitre, detail=texte)


def test_la_relecture_retouche_au_lieu_de_reecrire(
    job: Any, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """LE cas du bloc G de `770e44df`. Sur le code d'avant : chapitre réécrit."""
    _chapitre(job)
    reecrits = _monter(monkeypatch, [(_note(12),), ()])

    rapport = controle_final.relire_et_corriger(job, client=_Correcteur(BON))

    assert reecrits == []
    assert rapport.chapitres_retouches == [12]
    assert rapport.a_corrige
    assert "Dix risques" in job.chapters.get(chapter_number=12).payload["blocs"][0]["texte"]


def test_une_retouche_impossible_laisse_la_place_a_la_reecriture(
    job: Any, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Contre-épreuve : la liste vide du correcteur veut dire « réécris »."""
    _chapitre(job)
    reecrits = _monter(monkeypatch, [(_note(12),), ()])

    rapport = controle_final.relire_et_corriger(job, client=_Correcteur([]))

    assert reecrits == [12]
    assert rapport.chapitres_reecrits == [12] and rapport.chapitres_retouches == []


def test_un_chapitre_deja_retouche_dont_la_note_revient_est_reecrit(
    job: Any, monkeypatch: pytest.MonkeyPatch,
) -> None:
    _chapitre(job)
    reecrits = _monter(monkeypatch, [(_note(12),), (_note(12, "autre note"),), ()])

    controle_final.relire_et_corriger(job, client=_Correcteur(BON))

    assert reecrits == [12]


def test_un_motif_qui_survit_a_la_retouche_fait_reecrire_le_chapitre(
    job: Any, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Étude de la concurrence `a5478349` (19/12/2026), chapitre 6.

    La retouche s'applique, le MÊME motif revient à la passe suivante. Sur le
    code d'avant : « les motifs restants ont déjà été tentés à l'identique »,
    aucune réécriture, document bloqué avec son budget de correction intact.
    """
    _chapitre(job)
    reecrits = _monter(monkeypatch, [(_note(12),), (_note(12),), ()])

    rapport = controle_final.relire_et_corriger(job, client=_Correcteur(BON))

    assert reecrits == [12], rapport.motif_d_arret
    assert rapport.chapitres_retouches == [12] and rapport.chapitres_reecrits == [12]


def test_un_motif_qui_survit_a_la_reecriture_n_est_pas_retente(
    job: Any, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Contre-épreuve : une réécriture épuise sa consigne, on ne paie pas deux fois."""
    _chapitre(job)
    reecrits = _monter(monkeypatch, [(_note(12),), (_note(12),), (_note(12),)])

    rapport = controle_final.relire_et_corriger(job, client=_Correcteur([]))

    assert reecrits == [12]
    assert rapport.motif_d_arret == "les motifs restants ont déjà été tentés à l'identique"


def test_il_reste_de_quoi_retoucher_quand_il_ne_reste_plus_de_quoi_reecrire(
    job: Any, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`770e44df` : arrêt à 0,66 € du plafond, devant trois phrases."""
    _chapitre(job)
    reecrits = _monter(monkeypatch, [(_note(12),), ()])
    monkeypatch.setattr(cost, "current_job_cost_eur", lambda j: Decimal("11.34"))

    rapport = controle_final.relire_et_corriger(job, client=_Correcteur(BON))

    assert rapport.chapitres_retouches == [12] and reecrits == []


def test_une_correction_qui_degrade_est_annulee(
    job: Any, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """24 anomalies avant, 26 après : le chapitre d'avant est remis."""
    _chapitre(job)
    _monter(monkeypatch, [(_note(12),), ()])
    mesures = [{12: 1}, {12: 3}]
    monkeypatch.setattr(controle_final, "_defauts_par_chapitre", lambda j: mesures.pop(0))

    rapport = controle_final.relire_et_corriger(job, client=_Correcteur(BON))

    assert rapport.corrections_refusees == [12]
    assert rapport.chapitres_retouches == []
    assert job.chapters.get(chapter_number=12).payload["blocs"][0]["texte"] == PHRASE


def test_une_correction_qui_ne_degrade_pas_est_gardee(
    job: Any, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Contre-épreuve : même compte, ou gate illisible — on garde."""
    _chapitre(job)
    _monter(monkeypatch, [(_note(12),), ()])
    mesures: list[Any] = [{12: 2}, None]
    monkeypatch.setattr(controle_final, "_defauts_par_chapitre", lambda j: mesures.pop(0))

    rapport = controle_final.relire_et_corriger(job, client=_Correcteur(BON))

    assert rapport.corrections_refusees == [] and rapport.chapitres_retouches == [12]


# ── 3. La fiche projet ──────────────────────────────────────────────────────


def _incident_initial(job: Any) -> Any:
    from generation.checks_blocs import INCIDENT_TYPE_CHECK_BLOC
    from monitoring.models import IncidentSeverity, OperationalIncident

    return OperationalIncident.objects.create(
        title="CHECK INITIAL non resolu", severity=IncidentSeverity.HIGH, job=job,
        order=job.order,
        details={
            "type": INCIDENT_TYPE_CHECK_BLOC, "bloc": "INITIAL", "check": "INITIAL",
            "chapitres": [], "note_corrective": "Ch. 0 : nommer les acteurs fournis.",
        },
    )


def test_la_note_de_la_fiche_est_levee_par_une_retouche_puis_rejugee(
    job: Any, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Sur le code d'avant : la fiche n'était ni corrigée ni rejugée à la fin."""
    from generation import checks_blocs

    _chapitre(job, 0)
    _incident_initial(job)
    rejeux: list[list[int]] = []
    _monter(monkeypatch, [()])

    def _rejouer(j: Any, **options: Any) -> int:
        rejeux.append(sorted(options["chapitres_reecrits"]))
        return 0

    monkeypatch.setattr(checks_blocs, "rejouer_les_checks_ouverts", _rejouer)

    rapport = controle_final.relire_et_corriger(job, client=_Correcteur(BON))

    assert rapport.chapitres_retouches == [0]
    assert rejeux == [[0]]


def test_le_rejeu_juge_la_fiche_et_ferme_son_incident(
    job: Any, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from generation import checks_blocs
    from monitoring.models import IncidentStatus

    incident = _incident_initial(job)
    juges: list[list[int]] = []

    class _Verdict:
        est_ok = True
        non_juge = False
        note_corrective = ""

    def _juger(j: Any, bloc: Any, chapitres: Any, **options: Any) -> _Verdict:
        juges.append([c.chapter_number for c in chapitres])
        return _Verdict()

    monkeypatch.setattr(checks_blocs, "check_bloc", _juger)

    assert checks_blocs.rejouer_les_checks_ouverts(
        job, client=_SANS_APPEL, chapitres_reecrits=[0]
    ) == 1
    incident.refresh_from_db()
    assert juges == [[0]] and incident.status == IncidentStatus.RESOLVED


def test_la_fiche_n_est_pas_rejugee_quand_seul_un_chapitre_a_change(
    job: Any, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Contre-épreuve : on ne paie pas un relecteur pour le même verdict."""
    from generation import checks_blocs

    _incident_initial(job)
    monkeypatch.setattr(
        checks_blocs, "check_bloc", lambda *a, **k: pytest.fail("rejugée à tort")
    )

    assert checks_blocs.rejouer_les_checks_ouverts(
        job, client=_SANS_APPEL, chapitres_reecrits=[12]
    ) == 0


# ── 4. Une note ne fait pas réécrire le chapitre qu'elle ne vise pas ─────────
#
# Reprise `f104f4d0` (13/12/2026) : sept chapitres réécrits sur des notes qui en
# nommaient d'autres, enveloppe épuisée, 31 anomalies avant et 31 après.


class _Juge:
    """Un correcteur qui répond chapitre par chapitre, comme le vrai."""

    def __init__(self, reponses: dict[int, list[dict[str, Any]]], defaut: dict[str, Any]) -> None:
        self.reponses = {n: list(r) for n, r in reponses.items()}
        self.defaut = defaut
        self.vus: list[int] = []

    def complete_structured(self, **options: Any) -> _Resultat:
        numero = int(options["prompt"].split("## CHAPITRE ")[1].split(" ")[0])
        self.vus.append(numero)
        file = self.reponses.get(numero) or []
        resultat = _Resultat([])
        resultat.payload = file.pop(0) if file else self.defaut
        return resultat


HORS_SUJET = {"vise_ce_chapitre": False, "remplacements": []}
RETOUCHE = {"vise_ce_chapitre": True, "remplacements": BON}
A_REECRIRE = {"vise_ce_chapitre": True, "remplacements": []}


def test_un_chapitre_que_la_note_ne_vise_pas_n_est_pas_reecrit(
    job: Any, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Le bloc G : la note nomme le chapitre 13, le gate l'attache aussi au 12."""
    _chapitre(job, 12)
    _chapitre(job, 13)
    reecrits = _monter(monkeypatch, [(_note(12), _note(13)), ()])

    rapport = controle_final.relire_et_corriger(
        job, client=_Juge({12: [HORS_SUJET], 13: [RETOUCHE]}, A_REECRIRE)
    )

    assert reecrits == []
    assert rapport.chapitres_retouches == [13] and rapport.chapitres_reecrits == []
    assert job.chapters.get(chapter_number=12).payload["blocs"][0]["texte"] == PHRASE


def test_un_chapitre_hors_sujet_repasse_devant_le_juge_quand_la_note_change(
    job: Any, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Le 12 est hors sujet, le bloc est rejugé, sa note est reformulée.

    Avec une retouche « tentée » inscrite avant de connaître son issue, le 12
    partait droit en réécriture à la deuxième passe, sans revoir le juge.
    """
    _chapitre(job, 12)
    _chapitre(job, 13)
    reecrits = _monter(monkeypatch, [
        (_note(12), _note(13)),
        (_note(12, "note reformulée du bloc"), _note(13, "note reformulée du bloc")),
        (),
    ])
    juge = _Juge({13: [RETOUCHE]}, HORS_SUJET)

    controle_final.relire_et_corriger(job, client=juge)

    assert reecrits == [13]
    assert juge.vus.count(12) == 2


def test_une_retouche_annulee_n_ouvre_pas_une_reecriture(
    job: Any, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Contre-épreuve : la retouche dégrade, elle est annulée, on s'arrête là."""
    _chapitre(job)
    reecrits = _monter(monkeypatch, [(_note(12),)])
    mesures = [{12: 1}, {12: 3}]
    monkeypatch.setattr(
        controle_final, "_defauts_par_chapitre",
        lambda j: mesures.pop(0) if mesures else {12: 1},
    )

    rapport = controle_final.relire_et_corriger(job, client=_Correcteur(BON))

    assert rapport.corrections_refusees == [12] and reecrits == []


@pytest.mark.parametrize("reponse", [
    A_REECRIRE,
    {"remplacements": []},  # champ absent : on ne dispense pas sur un silence
    {"vise_ce_chapitre": "non", "remplacements": []},
])
def test_un_chapitre_vise_sans_retouche_possible_reste_reecrit(
    job: Any, monkeypatch: pytest.MonkeyPatch, reponse: dict[str, Any],
) -> None:
    """Contre-épreuve : seul un `false` explicite épargne le chapitre."""
    _chapitre(job, 12)
    reecrits = _monter(monkeypatch, [(_note(12),), ()])

    controle_final.relire_et_corriger(job, client=_Juge({}, reponse))

    assert reecrits == [12]


def test_une_retouche_appliquee_compte_meme_declaree_hors_sujet(
    job: Any, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Contre-épreuve : ce qui a été corrigé est rejugé, quoi que dise le drapeau."""
    _chapitre(job, 12)
    _monter(monkeypatch, [(_note(12),), ()])

    rapport = controle_final.relire_et_corriger(
        job, client=_Juge({}, {"vise_ce_chapitre": False, "remplacements": BON})
    )

    assert rapport.chapitres_retouches == [12]


def test_les_chapitres_hors_sujet_ne_prennent_la_place_de_personne(
    job: Any, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Sur le code d'avant : huit réécritures à tort, et le dixième attendait."""
    for numero in range(1, 11):
        _chapitre(job, numero)
    reecrits = _monter(monkeypatch, [tuple(_note(n) for n in range(1, 11)), ()])

    rapport = controle_final.relire_et_corriger(
        job, client=_Juge({10: [RETOUCHE]}, HORS_SUJET)
    )

    assert reecrits == [] and rapport.chapitres_retouches == [10]


def _epuiser_apres_la_premiere_correction(monkeypatch: pytest.MonkeyPatch, juge: _Juge) -> None:
    """Le solde tombe à zéro dès qu'un chapitre a été corrigé."""
    monkeypatch.setattr(
        cost, "budget_restant", lambda j: Decimal("0") if juge.vus else Decimal("5")
    )


def test_le_compte_laisse_est_celui_d_apres_la_derniere_correction(
    job: Any, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """La trace disait 31 restantes : le compte datait d'avant cinq corrections."""
    _chapitre(job, 12)
    _chapitre(job, 13)
    _monter(monkeypatch, [(_note(12), _note(13)), (_note(13),)])
    juge = _Juge({}, RETOUCHE)
    _epuiser_apres_la_premiere_correction(monkeypatch, juge)

    rapport = controle_final.relire_et_corriger(job, client=juge)

    assert rapport.motif_d_arret == "budget du dossier épuisé"
    assert rapport.chapitres_retouches == [12]
    assert (rapport.anomalies_au_depart, rapport.anomalies_restantes) == (2, 1)


def test_une_mesure_de_sortie_impossible_est_dite(
    job: Any, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Contre-épreuve (règle 1) : sans mesure, on ne laisse pas croire à une mesure."""
    from documents import livrable_word

    _chapitre(job, 12)
    _chapitre(job, 13)
    _monter(monkeypatch, [(_note(12), _note(13)), (_note(13),)])
    juge = _Juge({}, RETOUCHE)
    _epuiser_apres_la_premiere_correction(monkeypatch, juge)
    assemblages = [_Livrable()]

    def _assembler(j: Any, **options: Any) -> Any:
        if assemblages:
            return assemblages.pop(0)
        raise RuntimeError("assemblage en panne")

    monkeypatch.setattr(livrable_word, "assembler_livrable_word", _assembler)

    rapport = controle_final.relire_et_corriger(job, client=juge)

    assert rapport.anomalies_restantes == 2
    assert any("mesure de sortie impossible" in ligne for ligne in rapport.restantes)


# ── 5. Un bloc jamais jugé est jugé avant d'être corrigé ────────────────────


def _incident_de_bloc(job: Any, **details: Any) -> Any:
    from generation.checks_blocs import INCIDENT_TYPE_CHECK_BLOC
    from monitoring.models import IncidentSeverity, OperationalIncident

    return OperationalIncident.objects.create(
        title="CHECK FINAL (bloc J)", severity=IncidentSeverity.MEDIUM, job=job,
        order=job.order,
        details={
            "type": INCIDENT_TYPE_CHECK_BLOC, "bloc": "J", "check": "FINAL",
            "chapitres": [21, 22],
            "note_corrective": "Le CHECK de ce bloc n'a pas pu etre execute.",
            **details,
        },
    )


def _rejeux(monkeypatch: pytest.MonkeyPatch) -> list[list[int]]:
    from generation import checks_blocs

    rejeux: list[list[int]] = []

    def _rejouer(j: Any, **options: Any) -> int:
        rejeux.append(sorted(options["chapitres_reecrits"]))
        return 0

    monkeypatch.setattr(checks_blocs, "rejouer_les_checks_ouverts", _rejouer)
    return rejeux


def test_un_bloc_jamais_juge_est_juge_avant_toute_correction(
    job: Any, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Sur le code d'avant : « CHECK non exécuté » partait comme consigne de réécriture."""
    _incident_de_bloc(job, jamais_juge=True)
    _monter(monkeypatch, [()])
    rejeux = _rejeux(monkeypatch)

    controle_final.relire_et_corriger(job, client=_Juge({}, A_REECRIRE))

    assert rejeux == [[21, 22]]


def test_un_bloc_deja_juge_n_est_pas_rejuge_sans_correction(
    job: Any, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Contre-épreuve : on ne paie pas un relecteur pour le même verdict."""
    _incident_de_bloc(job)
    _monter(monkeypatch, [()])
    rejeux = _rejeux(monkeypatch)

    controle_final.relire_et_corriger(job, client=_Juge({}, A_REECRIRE))

    assert rejeux == []


def test_le_plafond_marque_le_bloc_comme_jamais_juge(job: Any) -> None:
    from generation import runner as moteur
    from generation.checks_blocs import INCIDENT_TYPE_CHECK_BLOC
    from monitoring.models import OperationalIncident

    moteur._signaler_le_controle_non_execute(job, job.chapters.get(chapter_number=22))

    incident = OperationalIncident.objects.get(job=job, details__type=INCIDENT_TYPE_CHECK_BLOC)
    assert incident.details["jamais_juge"] is True


@pytest.mark.parametrize(("jamais_juge", "attendue"), [
    (True, ""),
    (False, "Le CHECK de ce bloc n'a pas pu etre execute."),
])
def test_le_relecteur_ne_recoit_pas_pour_note_d_avant_une_absence_de_jugement(
    job: Any, monkeypatch: pytest.MonkeyPatch, jamais_juge: bool, attendue: str,
) -> None:
    from generation import checks_blocs

    incident = _incident_de_bloc(job, **({"jamais_juge": True} if jamais_juge else {}))
    recues: list[str] = []

    class _Verdict:
        est_ok = False
        non_juge = False
        note_corrective = "Ch. 22 : aligner le total."

    def _juger(j: Any, bloc: Any, chapitres: Any, **options: Any) -> _Verdict:
        recues.append(options["note_precedente"])
        return _Verdict()

    monkeypatch.setattr(checks_blocs, "check_bloc", _juger)

    checks_blocs.rejouer_les_checks_ouverts(job, client=_SANS_APPEL, chapitres_reecrits=[22])

    incident.refresh_from_db()
    assert recues == [attendue]
    assert incident.details["jamais_juge"] is False
    assert incident.details["note_corrective"] == "Ch. 22 : aligner le total."
