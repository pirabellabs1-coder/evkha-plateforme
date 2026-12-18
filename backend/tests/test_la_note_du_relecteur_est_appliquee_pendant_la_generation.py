"""La note d'un CHECK de bloc se retouche AVANT de réécrire quoi que ce soit.

Mesure du 18/12/2026, douze derniers dossiers de production : dix bloqués par
`check_bloc_non_resolu`. Les notes tiennent en une phrase — « supprimer la
répétition du pourcentage dans "3,5 % (3,5 %)" », « 1 ans → 1 an » — et la
reprise réécrivait tous les chapitres du bloc avec la note entière. Le
relecteur répondait : « le défaut n'a pas été corrigé, seulement reformulé ».

Le correcteur ciblé (`retouche`) n'était branché que sur la relecture finale.
"""
from __future__ import annotations

from decimal import Decimal
from typing import Any

import pytest

from generation import cost
from generation import runner as moteur
from generation.checks_blocs import BLOCS_PAR_IDENTIFIANT, INCIDENT_TYPE_CHECK_BLOC, CheckResult

pytestmark = pytest.mark.django_db

BLOC_J = BLOCS_PAR_IDENTIFIANT["J"]
FAUTIVE = "Le rapport à 3,5 % (3,5 %) du marché européen n'est qu'une lecture après coup."
CORRIGEE = "Le rapport à 3,5 % du marché européen n'est qu'une lecture après coup."
INTACTE = "Les sources sont classées par organisme, puis par année de publication."
NOTE = "Ch. 21.1 : supprimer la répétition du pourcentage dans « 3,5 % (3,5 %) »."
REMPLACEMENT = [{"avant": "à 3,5 % (3,5 %) du marché", "apres": "à 3,5 % du marché"}]


class _Reponse:
    input_tokens = 900
    output_tokens = 60
    model = "claude-sonnet-5"

    def __init__(self, payload: dict[str, Any]) -> None:
        self.payload = payload


class _Correcteur:
    """Répond par chapitre : ce que le correcteur ferait de la note.

    Une liste se lit tour après tour, la dernière réponse se répétant ; une
    exception est levée telle quelle.
    """

    def __init__(self, par_chapitre: dict[int, Any]) -> None:
        self.par_chapitre = par_chapitre
        self.appels: list[int] = []

    def complete_structured(self, **options: Any) -> _Reponse:
        numero = int(options["prompt"].split("## CHAPITRE ")[1].split(" ")[0])
        self.appels.append(numero)
        reponse = self.par_chapitre[numero]
        if isinstance(reponse, list):
            reponse = reponse.pop(0) if len(reponse) > 1 else reponse[0]
        if isinstance(reponse, Exception):
            raise reponse
        return _Reponse(reponse)


HORS_SUJET = {"vise_ce_chapitre": False, "remplacements": []}
A_REFAIRE = {"vise_ce_chapitre": True, "remplacements": []}
RETOUCHE = {"vise_ce_chapitre": True, "remplacements": REMPLACEMENT}
_REPRISE_FINANCABLE = cost.reprise_financable


def _verdict(verdict: str, note: str = "") -> CheckResult:
    return CheckResult(bloc_identifiant="J", verdict=verdict, note_corrective=note)


@pytest.fixture
def job(monkeypatch: pytest.MonkeyPatch) -> Any:
    from catalog.models import DeliverableType, Offer
    from customers.models import Customer
    from generation.services import bootstrap_generation_job
    from intake.models import IntakeStatus, IntakeSubmission
    from orders.models import Order

    offre = Offer.objects.create(
        name="Étude", slug="em-note-appliquee", deliverable_type=DeliverableType.MARKET_STUDY,
    )
    client = Customer.objects.create(email="note-appliquee@exemple.fr")
    commande = Order.objects.create(
        systeme_order_id="cmd-note-appliquee", customer=client, offer=offre
    )
    soumission = IntakeSubmission.objects.create(
        order=commande, status=IntakeStatus.NORMALIZED,
        normalized_variables={"SECTEUR": "information juridique", "PAYS": "France"},
    )
    job = bootstrap_generation_job(soumission)
    for numero, phrase in ((21, FAUTIVE), (22, INTACTE)):
        chapitre = job.chapters.get(chapter_number=numero)
        chapitre.payload = {
            "chapitre": numero, "titre": chapitre.chapter_title,
            "blocs": [{"type": "paragraphe", "texte": phrase}],
            "donnees_utilisees": [],
            "resume": "Ce que le lecteur retient du chapitre, en une phrase.",
        }
        chapitre.content = phrase
        chapitre.status = "done"
        chapitre.save(update_fields=["payload", "content", "status"])
    monkeypatch.setattr(cost, "budget_restant", lambda _job: Decimal("100"))
    monkeypatch.setattr(cost, "reprise_financable", lambda *a, **k: True)
    return job


def _executer(
    job: Any, monkeypatch: pytest.MonkeyPatch, verdicts: list[CheckResult], correcteur: Any,
) -> tuple[list[int], list[str]]:
    """Joue la reprise du bloc J ; rend les chapitres réécrits et les notes rejugées."""
    reecrits: list[int] = []
    rejuges: list[str] = []
    suite = iter(verdicts)

    def _check(*_a: Any, **options: Any) -> CheckResult:
        if options.get("note_precedente"):
            rejuges.append(options["note_precedente"])
        return next(suite)

    monkeypatch.setattr(moteur, "check_bloc", _check)
    monkeypatch.setattr(
        moteur, "regenerate_chapter",
        lambda j, chapitre, **k: reecrits.append(chapitre.chapter_number),
    )
    chapitres = list(
        job.chapters.filter(chapter_number__in=BLOC_J.chapitres).order_by("chapter_number")
    )
    moteur._executer_check_avec_retry(job, BLOC_J, chapitres=chapitres, client=correcteur)
    return reecrits, rejuges


def _texte(job: Any, numero: int) -> str:
    return str(job.chapters.get(chapter_number=numero).payload["blocs"][0]["texte"])


def _incidents_ouverts(job: Any) -> list[dict[str, Any]]:
    from monitoring.models import IncidentStatus, OperationalIncident

    return [
        incident.details
        for incident in OperationalIncident.objects.filter(
            job=job, status=IncidentStatus.OPEN, details__type=INCIDENT_TYPE_CHECK_BLOC,
        )
    ]


def test_la_phrase_reprochee_est_corrigee_sans_reecrire_le_bloc(
    job: Any, monkeypatch: pytest.MonkeyPatch,
) -> None:
    correcteur = _Correcteur({
        21: {"vise_ce_chapitre": True, "remplacements": REMPLACEMENT},
        22: {"vise_ce_chapitre": False, "remplacements": []},
    })

    reecrits, rejuges = _executer(
        job, monkeypatch, [_verdict("fix", NOTE), _verdict("pass")], correcteur,
    )

    assert reecrits == [], "une phrase à corriger ne fait réécrire aucun chapitre"
    assert _texte(job, 21) == CORRIGEE
    assert _texte(job, 22) == INTACTE
    assert rejuges == [NOTE], "le texte retouché est rejugé sur la note qu'il devait lever"
    assert _incidents_ouverts(job) == []


def test_seul_le_chapitre_vise_est_reecrit_quand_la_retouche_ne_suffit_pas(
    job: Any, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Le correcteur rend une liste vide : la note demande de refaire le chapitre 21."""
    correcteur = _Correcteur({
        21: {"vise_ce_chapitre": True, "remplacements": []},
        22: {"vise_ce_chapitre": False, "remplacements": []},
    })

    reecrits, _ = _executer(
        job, monkeypatch, [_verdict("fix", NOTE), _verdict("pass")], correcteur,
    )

    assert reecrits == [21], "le chapitre 22, que la note ne vise pas, reste tel quel"


def test_une_retouche_refusee_par_le_relecteur_laisse_sa_derniere_note(
    job: Any, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Rien n'est déclaré corrigé par la retouche : le rejeu juge (règle 3)."""
    suivante = "Ch. 21.1 : le pourcentage est correct, mais la phrase n'a plus de verbe."
    correcteur = _Correcteur({
        21: {"vise_ce_chapitre": True, "remplacements": REMPLACEMENT},
        22: {"vise_ce_chapitre": False, "remplacements": []},
    })

    reecrits, rejuges = _executer(
        job, monkeypatch,
        [_verdict("fix", NOTE), _verdict("fix", suivante), _verdict("fix", suivante)],
        correcteur,
    )

    assert rejuges[0] == NOTE
    assert reecrits == [21], "le correcteur relit la NOUVELLE note : elle vise le 21, pas le 22"
    (details,) = _incidents_ouverts(job)
    assert details["note_corrective"] == suivante, "le gate lit la note la plus récente"
    assert details["retouche"]["tours"][0] == {
        "retouches": [21], "a_refaire": [], "hors_sujet": [22],
    }, "l'incident dit ce que le correcteur a fait"


def test_sans_budget_la_retouche_n_est_pas_tentee(
    job: Any, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(cost, "budget_restant", lambda _job: Decimal("0.01"))
    monkeypatch.setattr(cost, "reprise_financable", lambda *a, **k: False)
    correcteur = _Correcteur({})

    reecrits, _ = _executer(job, monkeypatch, [_verdict("fix", NOTE)], correcteur)

    assert correcteur.appels == [] and reecrits == []
    (details,) = _incidents_ouverts(job)
    assert details["note_corrective"] == NOTE, "la relecture finale reprendra cette note"
    assert details["retouche"] == {"tours": [], "arret": "budget"}


def test_contre_epreuve_un_bloc_valide_n_appelle_pas_le_correcteur(
    job: Any, monkeypatch: pytest.MonkeyPatch,
) -> None:
    correcteur = _Correcteur({})

    reecrits, _ = _executer(job, monkeypatch, [_verdict("pass")], correcteur)

    assert correcteur.appels == [] and reecrits == []
    assert _texte(job, 21) == FAUTIVE



def test_un_bloc_que_personne_ne_dit_vise_reste_signale(
    job: Any, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Le correcteur n'a pas de droit de veto silencieux (règle 1)."""
    correcteur = _Correcteur({21: HORS_SUJET, 22: HORS_SUJET})

    reecrits, _ = _executer(job, monkeypatch, [_verdict("fix", NOTE)], correcteur)

    assert reecrits == []
    (details,) = _incidents_ouverts(job)
    assert details["note_corrective"] == NOTE


def test_une_note_sur_deux_chapitres_retouche_l_un_et_reecrit_l_autre(
    job: Any, monkeypatch: pytest.MonkeyPatch,
) -> None:
    reste = "Ch. 22 : la section 22.3 est à refaire, elle ne classe plus les sources."
    correcteur = _Correcteur({21: [RETOUCHE, HORS_SUJET], 22: [A_REFAIRE]})

    reecrits, rejuges = _executer(
        job, monkeypatch,
        [_verdict("fix", NOTE + " " + reste), _verdict("fix", reste), _verdict("pass")],
        correcteur,
    )

    assert reecrits == [22]
    assert _texte(job, 21) == CORRIGEE, "la retouche du 21 n'est pas effacée"
    assert rejuges[-1] == reste, "la réécriture répond à la note la plus récente"
    assert _incidents_ouverts(job) == []


def test_un_rejeu_muet_garde_le_defaut_nomme_et_ne_reecrit_rien(
    job: Any, monkeypatch: pytest.MonkeyPatch,
) -> None:
    muet = CheckResult(bloc_identifiant="J", verdict="fix", non_juge=True, raw_response="{")
    correcteur = _Correcteur({21: RETOUCHE, 22: HORS_SUJET})

    reecrits, _ = _executer(job, monkeypatch, [_verdict("fix", NOTE), muet], correcteur)

    assert reecrits == []
    (details,) = _incidents_ouverts(job)
    assert details["note_corrective"] == NOTE


def test_une_retouche_en_panne_passe_la_main_a_la_reecriture(
    job: Any, monkeypatch: pytest.MonkeyPatch,
) -> None:
    correcteur = _Correcteur({21: RuntimeError("réseau"), 22: HORS_SUJET})

    reecrits, _ = _executer(
        job, monkeypatch, [_verdict("fix", NOTE), _verdict("pass")], correcteur,
    )

    assert reecrits == [21]


def test_un_rejeu_en_panne_laisse_le_bloc_signale_et_la_generation_en_vie(
    job: Any, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Texte retouché, jamais rejugé : le défaut reste ouvert, rien n'est tué."""
    correcteur: Any = _Correcteur({21: RETOUCHE, 22: HORS_SUJET})
    appels = iter([_verdict("fix", NOTE)])

    def _check(*_a: Any, **_k: Any) -> CheckResult:
        try:
            return next(appels)
        except StopIteration:
            raise RuntimeError("réseau") from None

    monkeypatch.setattr(moteur, "check_bloc", _check)
    monkeypatch.setattr(moteur, "regenerate_chapter", lambda *a, **k: pytest.fail("réécrit"))
    chapitres = list(
        job.chapters.filter(chapter_number__in=BLOC_J.chapitres).order_by("chapter_number")
    )

    moteur._executer_check_avec_retry(job, BLOC_J, chapitres=chapitres, client=correcteur)

    (details,) = _incidents_ouverts(job)
    assert details["note_corrective"] == NOTE


def test_la_retouche_passe_la_ou_une_reecriture_n_est_pas_financee(
    job: Any, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Étude à 0,30 € le chapitre, 21 chapitres à écrire, 7 € restants.

    Une réécriture du bloc réserverait 0,45 € × 23 = 10,35 € : refusée. La
    retouche réserve 0,35 € × 21 + 0,40 € = 7,75 € : elle passe.
    """
    a_ecrire = job.chapters.exclude(status="done").count()
    monkeypatch.setattr(cost, "cout_estime_d_un_chapitre", lambda _job: Decimal("0.45"))
    monkeypatch.setattr(
        cost, "budget_restant", lambda _job: Decimal("0.35") * a_ecrire + Decimal("0.45"),
    )
    monkeypatch.setattr(cost, "reprise_financable", _REPRISE_FINANCABLE)
    assert not cost.reprise_financable(job, reprises=2)
    correcteur = _Correcteur({21: RETOUCHE, 22: HORS_SUJET})

    reecrits, _ = _executer(
        job, monkeypatch, [_verdict("fix", NOTE), _verdict("pass")], correcteur,
    )

    assert reecrits == [] and _texte(job, 21) == CORRIGEE
    assert _incidents_ouverts(job) == []


def test_contre_epreuve_la_retouche_ne_prend_pas_sur_les_chapitres_a_ecrire(
    job: Any, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """De quoi écrire la suite, mais pas la suite ET la retouche : on n'y touche pas."""
    a_ecrire = job.chapters.exclude(status="done").count()
    monkeypatch.setattr(cost, "cout_estime_d_un_chapitre", lambda _job: Decimal("0.45"))
    monkeypatch.setattr(cost, "budget_restant", lambda _job: Decimal("0.30") * a_ecrire)
    monkeypatch.setattr(cost, "reprise_financable", _REPRISE_FINANCABLE)
    correcteur = _Correcteur({})

    reecrits, _ = _executer(job, monkeypatch, [_verdict("fix", NOTE)], correcteur)

    assert correcteur.appels == [] and reecrits == []
    (details,) = _incidents_ouverts(job)
    assert details["note_corrective"] == NOTE


def test_la_retouche_du_premier_bloc_se_paie_sur_la_correction(
    job: Any, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Étude `a9a5b565`, bloc A : 7,00 € restants, vingt et un chapitres à écrire.

    Réservés sur le seul plafond de rédaction (0,33 € × 21 + 0,40 € = 7,33 €),
    ils interdisaient la retouche pour trente-trois centimes. La retouche est
    de la correction : elle compte la part de l'enveloppe qui lui revient.
    """
    monkeypatch.setattr(cost, "cout_estime_d_un_chapitre", lambda _job: Decimal("0.42"))
    monkeypatch.setattr(cost, "budget_restant", lambda _job: Decimal("7.00"))
    monkeypatch.setattr(cost, "reprise_financable", _REPRISE_FINANCABLE)
    assert job.chapters.exclude(status="done").count() == 21
    correcteur = _Correcteur({21: RETOUCHE, 22: HORS_SUJET})

    reecrits, _ = _executer(
        job, monkeypatch, [_verdict("fix", NOTE), _verdict("pass")], correcteur,
    )

    assert reecrits == [] and _texte(job, 21) == CORRIGEE
    assert _incidents_ouverts(job) == []


@pytest.mark.parametrize(("solde", "attendu"), [
    ("7.00", True),    # il manque un chapitre : l'enveloppe en écrit deux
    ("6.80", False),   # il en manque deux : plus de marge pour une estimation fausse
    ("0.25", False),   # sous la provision : on ne dépense pas ce qu'on n'a pas
])
def test_la_retouche_garde_un_chapitre_de_marge_sur_le_rattrapage(
    job: Any, monkeypatch: pytest.MonkeyPatch, solde: str, attendu: bool,
) -> None:
    """La retouche et le rattrapage gagent la MÊME moitié d'enveloppe (règle 5).

    La garde admettait trois chapitres hors plafond quand le rattrapage n'en
    écrit que deux : le troisième rendait un dossier `failed`, sans document.
    """
    monkeypatch.setattr(cost, "cout_estime_d_un_chapitre", lambda _job: Decimal("0.42"))
    monkeypatch.setattr(cost, "budget_restant", lambda _job: Decimal(solde))
    assert job.chapters.exclude(status="done").count() == 21
    assert cost.enveloppe_couvre_les_chapitres(job, 2), "sinon ce test ne juge rien"
    assert not cost.enveloppe_couvre_les_chapitres(job, 3)

    assert cost.retouche_financable(job, retouches=1) is attendu


def test_sans_chapitre_a_ecrire_la_retouche_ne_demande_que_sa_provision(
    job: Any, monkeypatch: pytest.MonkeyPatch,
) -> None:
    job.chapters.update(status="done")
    monkeypatch.setattr(cost, "budget_restant", lambda _job: Decimal("0.30"))

    assert cost.retouche_financable(job, retouches=1) is True
