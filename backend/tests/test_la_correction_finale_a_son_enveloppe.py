"""La correction finale dépense sur son enveloppe, pas sur ce que la rédaction a laissé.

Quatre rejeux du même brief, les 11 et 12/12/2026 (`ea8270b1`, `43f32a49`,
`3253093a`, `5b788e2e`) : chacun est arrivé à la relecture finale le plafond de
9,50 € déjà atteint. Les quatre rapports disent « budget du dossier épuisé »,
`chapitres_reecrits: []`. La relecture sait corriger en trois passes ; elle n'a
rien corrigé, et les quatre documents sont restés bloqués.
"""
from __future__ import annotations

from decimal import Decimal
from typing import Any

import pytest

from catalog.models import DeliverableType
from generation import controle_final, cost
from generation.verification.rapport import RapportControle

pytestmark = pytest.mark.django_db


@pytest.fixture
def job() -> Any:
    from catalog.models import Offer
    from customers.models import Customer
    from generation.services import bootstrap_generation_job
    from intake.models import IntakeStatus, IntakeSubmission
    from orders.models import Order

    offre = Offer.objects.create(
        name="Étude", slug="em-enveloppe", deliverable_type=DeliverableType.MARKET_STUDY,
    )
    client = Customer.objects.create(email="enveloppe@exemple.fr")
    commande = Order.objects.create(
        systeme_order_id="cmd-enveloppe", customer=client, offer=offre
    )
    soumission = IntakeSubmission.objects.create(
        order=commande, status=IntakeStatus.NORMALIZED,
        normalized_variables={"SECTEUR": "information juridique", "PAYS": "France"},
    )
    return bootstrap_generation_job(soumission)


def _depenser(monkeypatch: pytest.MonkeyPatch, montant: str) -> None:
    monkeypatch.setattr(cost, "current_job_cost_eur", lambda job: Decimal(montant))


def test_hors_correction_le_plafond_est_celui_de_la_redaction(job: Any) -> None:
    """Contre-épreuve : la rédaction ne peut pas entamer l'enveloppe."""
    assert cost.plafond_de_depense(job) == Decimal("10.0000")


def test_pendant_la_correction_l_enveloppe_s_ajoute(job: Any) -> None:
    with cost.enveloppe_de_correction(job):
        assert cost.plafond_de_depense(job) == Decimal("12.5000")
    assert cost.plafond_de_depense(job) == Decimal("10.0000")


def test_l_enveloppe_d_un_dossier_ne_sert_pas_a_un_autre(job: Any) -> None:
    from generation.models import GenerationJob

    autre = GenerationJob(deliverable_type=job.deliverable_type, budget_eur=Decimal("10"))
    with cost.enveloppe_de_correction(job):
        assert cost.plafond_de_depense(autre) == Decimal("10.0000")


def test_le_frein_d_urgence_ne_s_elargit_pas(job: Any, settings: Any) -> None:
    settings.EVKHA_PLAFOND_DEPENSE_EUR = "5"
    with cost.enveloppe_de_correction(job):
        assert cost.plafond_de_depense(job) == Decimal("5")


def test_chaque_livrable_a_son_enveloppe() -> None:
    assert set(cost.ENVELOPPE_DE_CORRECTION) == set(cost.PLAFOND_PAR_LIVRABLE)
    assert all(montant > 0 for montant in cost.ENVELOPPE_DE_CORRECTION.values())


class _Livrable:
    controle = RapportControle()


def test_un_dossier_arrive_au_plafond_est_quand_meme_corrige(
    job: Any, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """LE cas des quatre rejeux : 9,57 € dépensés sur 9,50 € — rejoué ici à
    10,07 € sur le plafond de 10,00 € du 19/12/2026.

    Sur le code d'avant : aucune réécriture, « budget du dossier épuisé ».
    """
    from documents import livrable_word
    from generation import checks_blocs
    from generation import runner as moteur
    from generation.gate import GateFailure

    _depenser(monkeypatch, "10.07")
    reecrits: list[int] = []
    plafonds: list[Decimal] = []
    note = GateFailure(
        check="check_bloc_non_resolu", chapter_number=17,
        detail="CHECK non valide. Note du relecteur : ch. 17, inverser la comparaison.",
    )
    lectures = [(note,), ()]

    def _reecrire(j: Any, chapitre: Any, **options: Any) -> None:
        plafonds.append(cost.plafond_de_depense(j))
        reecrits.append(chapitre.chapter_number)

    monkeypatch.setattr(livrable_word, "assembler_livrable_word", lambda j, **k: _Livrable())
    monkeypatch.setattr(livrable_word, "chaine_word_active", lambda j: True)
    monkeypatch.setattr(moteur, "regenerate_chapter", _reecrire)
    monkeypatch.setattr(
        controle_final, "_echecs_du_gate",
        lambda j: lectures.pop(0) if len(lectures) > 1 else lectures[0],
    )
    monkeypatch.setattr(checks_blocs, "rejouer_les_checks_ouverts", lambda j, **k: 0)

    rapport = controle_final.relire_et_corriger(job)

    assert reecrits == [17], rapport.motif_d_arret
    assert plafonds == [Decimal("12.5000")]
    assert rapport.motif_d_arret != "budget du dossier épuisé"


def test_l_enveloppe_epuisee_arrete_la_correction(
    job: Any, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Contre-épreuve : l'enveloppe est un plafond, pas un chèque en blanc."""
    from documents import livrable_word
    from generation import runner as moteur
    from generation.gate import GateFailure

    _depenser(monkeypatch, "12.10")
    reecrits: list[int] = []
    note = GateFailure(
        check="check_bloc_non_resolu", chapter_number=3, detail="Note du relecteur : ch. 3.",
    )
    monkeypatch.setattr(livrable_word, "assembler_livrable_word", lambda j, **k: _Livrable())
    monkeypatch.setattr(livrable_word, "chaine_word_active", lambda j: True)
    monkeypatch.setattr(
        moteur, "regenerate_chapter", lambda j, c, **k: reecrits.append(c.chapter_number)
    )
    monkeypatch.setattr(controle_final, "_echecs_du_gate", lambda j: (note,))

    rapport = controle_final.relire_et_corriger(job)

    assert reecrits == []
    assert rapport.motif_d_arret == "budget du dossier épuisé"
