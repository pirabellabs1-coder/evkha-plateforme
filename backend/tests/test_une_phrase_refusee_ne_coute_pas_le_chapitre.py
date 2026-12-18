"""Une phrase refusée par un contrôle se corrige ; elle ne coûte pas le chapitre.

Étude `a9a5b565` (18/12/2026). Les chapitres 5 et 13 sont refusés trois fois
de suite par le contrôle de vocabulaire — « hors socle » dans une case de
tableau, un identifiant technique entre parenthèses — et finissent en échec :
trois réécritures complètes payées pour un mot, puis plus de chapitre.

Le correcteur ciblé retire le passage, et le chapitre retouché repasse tous
les contrôles de texte avant d'être accepté (règle 3).
"""
from __future__ import annotations

import copy
from typing import Any

import pytest

from catalog.models import DeliverableType, Offer
from customers.models import Customer
from generation.chapitres import ChapitreInvalideError, produire_chapitre
from generation.models import ChapterStatus, GenerationJob
from generation.services import bootstrap_generation_job
from generation.socle import etablir_socle
from intake.models import IntakeStatus, IntakeSubmission
from integrations.claude import StructuredResult, StubClaudeClient
from orders.models import Order

pytestmark = pytest.mark.django_db

_VARIABLES = {
    "SECTEUR": "joaillerie de créateurs",
    "PAYS": "France",
    "ZONE": "Paris",
    "PROJET": "maison d'édition joaillière",
}
FAUTE = " Ces outils restent hors socle juridique classique."
AUTRE_FAUTE = " Le socle verrouillé ne dit rien de ces outils."


@pytest.fixture
def job_em() -> GenerationJob:
    offer = Offer.objects.create(
        name="EM", slug="em-phrase-refusee", deliverable_type=DeliverableType.MARKET_STUDY,
    )
    customer = Customer.objects.create(email="phrase-refusee@example.com")
    order = Order.objects.create(
        systeme_order_id="order-phrase-refusee", customer=customer, offer=offer
    )
    submission = IntakeSubmission.objects.create(
        order=order, status=IntakeStatus.NORMALIZED, normalized_variables=_VARIABLES
    )
    job = bootstrap_generation_job(submission)
    etablir_socle(job, client=StubClaudeClient(), variables=_VARIABLES)
    return job


def _premier_paragraphe(payload: dict[str, Any]) -> dict[str, Any]:
    return next(b for b in payload["blocs"] if b.get("type") == "paragraphe")


class _Redacteur:
    """Le rédacteur de la doublure, auquel on fait écrire une phrase fautive.

    `remplacements` : ce que le correcteur rend quand on l'appelle ; `None`
    veut dire qu'il ne rend rien d'exploitable.
    """

    def __init__(self, faute: str, remplacements: list[dict[str, str]] | None) -> None:
        self.faute = faute
        self.remplacements = remplacements
        self.redactions = 0
        self.corrections: list[str] = []
        self._doublure = StubClaudeClient()

    def complete_structured(self, **options: Any) -> StructuredResult:
        if options["outil_nom"] == "retoucher_le_chapitre":
            self.corrections.append(options["prompt"])
            charge: dict[str, Any] = {}
            if self.remplacements is not None:
                charge = {"vise_ce_chapitre": True, "remplacements": self.remplacements}
            return StructuredResult(
                payload=charge, input_tokens=900, output_tokens=60, model="stub"
            )
        self.redactions += 1
        resultat = self._doublure.complete_structured(**options)
        payload = copy.deepcopy(dict(resultat.payload))
        _premier_paragraphe(payload)["texte"] += self.faute
        return StructuredResult(
            payload=payload, input_tokens=resultat.input_tokens,
            output_tokens=resultat.output_tokens, model=resultat.model,
        )


def test_le_mot_refuse_est_retire_et_le_chapitre_est_garde(job_em: GenerationJob) -> None:
    client = _Redacteur(FAUTE, [{"avant": FAUTE.strip(), "apres": ""}])

    produire_chapitre(job_em, 4, client=client)

    chapitre = job_em.chapters.get(chapter_number=4)
    assert chapitre.status == ChapterStatus.DONE
    assert "hors socle" not in chapitre.content
    assert client.redactions == 1, "aucune réécriture pour un mot"
    assert "nomme le DISPOSITIF" in client.corrections[0], "le correcteur reçoit le motif"


def test_la_correction_est_comptee_au_chapitre(job_em: GenerationJob) -> None:
    sans_faute = _Redacteur("", None)
    produire_chapitre(job_em, 5, client=sans_faute)
    temoin = job_em.chapters.get(chapter_number=5).input_tokens

    produire_chapitre(job_em, 4, client=_Redacteur(FAUTE, [{"avant": FAUTE.strip(), "apres": ""}]))

    assert job_em.chapters.get(chapter_number=4).input_tokens >= temoin + 900 - 200


@pytest.mark.parametrize("remplacements", [
    None,
    [],
    [{"avant": "Une phrase que le chapitre ne contient pas.", "apres": ""}],
])
def test_sans_correction_appliquee_le_chapitre_est_refuse_comme_avant(
    job_em: GenerationJob, remplacements: list[dict[str, str]] | None,
) -> None:
    client = _Redacteur(FAUTE, remplacements)

    with pytest.raises(ChapitreInvalideError):
        produire_chapitre(job_em, 4, client=client)

    assert job_em.chapters.get(chapter_number=4).status == ChapterStatus.FAILED


def test_une_correction_qui_laisse_une_faute_ne_fait_pas_passer_le_chapitre(
    job_em: GenerationJob,
) -> None:
    """Le chapitre retouché repasse les contrôles : la retouche ne se donne pas raison."""
    client = _Redacteur(FAUTE, [{"avant": FAUTE.strip(), "apres": AUTRE_FAUTE.strip()}])

    with pytest.raises(ChapitreInvalideError):
        produire_chapitre(job_em, 4, client=client)


def test_contre_epreuve_un_chapitre_propre_n_appelle_pas_le_correcteur(
    job_em: GenerationJob,
) -> None:
    client = _Redacteur("", None)

    produire_chapitre(job_em, 4, client=client)

    assert client.corrections == []
    assert job_em.chapters.get(chapter_number=4).status == ChapterStatus.DONE


# ── Avec la mémoire : le chapitre retouché repasse par elle (règle 3) ───────


@pytest.fixture
def job_bp_avec_memoire() -> GenerationJob:
    offer = Offer.objects.create(
        name="BP", slug="bp-phrase-refusee", deliverable_type=DeliverableType.BUSINESS_PLAN,
    )
    customer = Customer.objects.create(email="phrase-refusee-bp@example.com")
    order = Order.objects.create(
        systeme_order_id="order-phrase-refusee-bp", customer=customer, offer=offer
    )
    submission = IntakeSubmission.objects.create(
        order=order, status=IntakeStatus.NORMALIZED, normalized_variables=_VARIABLES
    )
    job = bootstrap_generation_job(submission)
    etablir_socle(job, client=StubClaudeClient(), variables=_VARIABLES)
    job.memoire_active = True
    job.save(update_fields=["memoire_active"])
    return job


def test_avec_la_memoire_un_repere_ecrit_par_la_retouche_part_en_valeur(
    job_bp_avec_memoire: GenerationJob,
) -> None:
    """Un motif de relecture dit « cite {{repère}} », et le correcteur le recopie.

    Sans repasser par la mémoire, le repère restait en clair : le contrôle de
    vocabulaire le refusait (un identifiant technique), et le chapitre repartait
    en réécriture pour une retouche pourtant juste.
    """
    from generation.memoire.services import memoire_du_job

    memoire = memoire_du_job(job_bp_avec_memoire)
    assert memoire is not None and memoire.faits, "sans mémoire, ce test ne juge rien"
    repere = next(iter(memoire.faits))
    client = _Redacteur(
        FAUTE, [{"avant": FAUTE.strip(), "apres": f"Ce point renvoie à {{{{{repere}}}}}."}],
    )

    produire_chapitre(job_bp_avec_memoire, 4, client=client)

    chapitre = job_bp_avec_memoire.chapters.get(chapter_number=4)
    assert chapitre.status == ChapterStatus.DONE and client.redactions == 1
    texte = str(chapitre.payload["blocs"])
    assert "Ce point renvoie à" in texte
    assert "{{" not in texte and repere not in texte, "le lecteur lit la valeur, pas le repère"


def test_avec_la_memoire_un_repere_inconnu_fait_refuser_la_retouche(
    job_bp_avec_memoire: GenerationJob,
) -> None:
    client = _Redacteur(
        FAUTE, [{"avant": FAUTE.strip(), "apres": "Ce point renvoie à {{repere_inconnu}}."}],
    )

    with pytest.raises(ChapitreInvalideError):
        produire_chapitre(job_bp_avec_memoire, 4, client=client)


def test_contre_epreuve_avec_la_memoire_la_retouche_simple_garde_le_chapitre(
    job_bp_avec_memoire: GenerationJob,
) -> None:
    client = _Redacteur(FAUTE, [{"avant": FAUTE.strip(), "apres": ""}])

    produire_chapitre(job_bp_avec_memoire, 4, client=client)

    chapitre = job_bp_avec_memoire.chapters.get(chapter_number=4)
    assert chapitre.status == ChapterStatus.DONE and client.redactions == 1
    assert "hors socle" not in chapitre.content

