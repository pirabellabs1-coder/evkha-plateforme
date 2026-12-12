"""Le moteur écrit des chapitres STRUCTURÉS quand le nouveau moteur est actif.

Le lot 2 produit un `ChapitrePayload` : le chapitre cite les identifiants du
socle et **demande ses graphiques**. C'est ce contrat, et lui seul, qui permet
au rendu Word du lot 3 de placer les bons visuels — un chapitre en markdown ne
dit pas quel graphique il veut ni sur quelles données.

`produire_chapitre` existait, testée, et n'était appelée par rien : le moteur
en service passait par `_generate_chapter`, qui écrit du markdown. Troisième
lot successif écrit et relié à rien.

Ces tests verrouillent aussi une décision qui ne se voit pas dans le résultat :
sur la voie structurée, la réparation QA du markdown n'est PAS appliquée. Elle
réécrit le markdown seul, alors que le rendu Word emploie le `payload` — la
laisser ferait diverger deux versions du même chapitre, et la réparation
n'atteindrait pas le document livré.

Le CHECK inter-bloc, lui, avait été écarté par le même raisonnement, à tort :
il DÉTECTE, et sa réparation suit désormais le moteur actif. Le test qui
l'excluait verrouillait donc un défaut — aucun CHECK ne s'exécutait en
production. Il a été retourné (règle 6).
"""
from __future__ import annotations

from typing import Any

import pytest
from django.test import override_settings

from catalog.models import DeliverableType, Offer
from customers.models import Customer
from generation import runner as moteur
from generation.models import ChapterStatus, GenerationJob
from generation.services import bootstrap_generation_job
from intake.models import IntakeStatus, IntakeSubmission
from orders.models import Order

pytestmark = pytest.mark.django_db


@pytest.fixture
def job() -> GenerationJob:
    offre = Offer.objects.create(
        name="Étude de marché",
        slug="etude-marche-lot2",
        deliverable_type=DeliverableType.MARKET_STUDY,
        gamma_enabled=False,
    )
    client = Customer.objects.create(email="lot2@exemple.fr")
    commande = Order.objects.create(
        systeme_order_id="order_lot2_1", customer=client, offer=offre
    )
    soumission = IntakeSubmission.objects.create(
        order=commande,
        status=IntakeStatus.NORMALIZED,
        normalized_variables={
            "SECTEUR": "restauration",
            "PAYS": "France",
            "ZONE": "Paris",
            "PROJET": "restaurant de quartier",
        },
    )
    return bootstrap_generation_job(soumission)


class _Traces:
    def __init__(self) -> None:
        self.structures: list[int] = []
        self.markdown: list[int] = []
        self.qa: list[Any] = []
        self.checks: list[Any] = []


@pytest.fixture
def traces(monkeypatch: pytest.MonkeyPatch) -> _Traces:
    """Remplace les deux voies et les deux post-traitements, et note les appels."""
    t = _Traces()

    def _structure(job_recu: Any, numero: int, **kwargs: Any) -> Any:
        t.structures.append(numero)
        chapitre = job_recu.chapters.get(chapter_number=numero)
        chapitre.status = ChapterStatus.DONE
        chapitre.payload = {"chapitre": numero, "titre": "T", "resume": "r"}
        chapitre.content = "# markdown de secours"
        chapitre.save(
            update_fields=["status", "payload", "content", "updated_at"]
        )
        return chapitre

    def _markdown(job_recu: Any, chapitre: Any, **kwargs: Any) -> None:
        t.markdown.append(chapitre.chapter_number)
        chapitre.status = ChapterStatus.DONE
        chapitre.content = "# markdown"
        chapitre.save(update_fields=["status", "content", "updated_at"])

    # `produire_chapitre` vit dans `chapitres.services` — la boucle de reprise y
    # a demenage le 05/08/2026, pour que la REPARATION d'un chapitre ait les
    # memes droits a l'erreur que sa premiere ecriture. Le runner delegue.
    from generation.chapitres import services as cycle_de_vie

    monkeypatch.setattr(cycle_de_vie, "produire_chapitre", _structure)
    monkeypatch.setattr(moteur, "_generate_chapter", _markdown)
    monkeypatch.setattr(moteur, "_inline_qa_repair", lambda c: t.qa.append(c))
    monkeypatch.setattr(
        moteur, "_after_chapter_hook", lambda *a, **k: t.checks.append(a)
    )
    monkeypatch.setattr(moteur, "etablir_socle", lambda job, **k: object())
    monkeypatch.setattr(moteur, "socle_verrouille", lambda job: object())
    return t


@override_settings(EVKHA_SOCLE_ENABLED=True)
def test_les_chapitres_passent_par_la_voie_structuree(
    job: GenerationJob, traces: _Traces
) -> None:
    """LE test du défaut : sans le correctif, tout passait par le markdown."""
    moteur.run_generation_job(job)

    assert traces.structures, "aucun chapitre structuré produit"
    assert traces.markdown == [], "la voie markdown ne doit pas être empruntée"


@override_settings(EVKHA_SOCLE_ENABLED=True)
def test_la_reparation_markdown_n_est_pas_appliquee(
    job: GenerationJob, traces: _Traces
) -> None:
    """Décision assumée, invisible dans le résultat, donc verrouillée ici.

    `_inline_qa_repair` réécrit le MARKDOWN seul, alors que le rendu Word
    emploie le `payload` : l'appliquer ferait diverger deux versions du même
    chapitre (règle 5) et la réparation n'atteindrait pas le document livré
    (règle 3).
    """
    moteur.run_generation_job(job)

    assert traces.qa == [], "la QA markdown ne doit pas toucher un chapitre structuré"


@override_settings(EVKHA_SOCLE_ENABLED=True)
def test_le_check_inter_bloc_s_execute_sur_la_voie_structuree(
    job: GenerationJob, traces: _Traces
) -> None:
    """Ce test affirmait l'inverse, et verrouillait le défaut (règle 6).

    Il exigeait `traces.checks == []`, au motif que le CHECK réécrit le
    markdown comme la QA. C'est faux, et l'amalgame coûtait cher : le CHECK
    DÉTECTE — il lit le markdown, rendu fidèlement depuis le payload — et sa
    réparation passe par `regenerate_chapter`, qui suit le moteur actif.

    Tant qu'il passait, AUCUN CHECK ne pouvait s'exécuter en production, où
    `EVKHA_SOCLE_ENABLED=true`. Le gate cherchait alors des incidents
    `check_bloc_non_resolu` qui ne pouvaient pas exister et concluait au succès
    (règle 1), le CHECK INITIAL bloquant ne se déclenchait jamais, et la fiche
    projet cessait d'être enrichie entre les blocs.
    """
    moteur.run_generation_job(job)

    assert traces.checks, "le CHECK inter-bloc doit s'exécuter sur la voie structurée"
    # Le hook reçoit (job, chapitre) : il doit voir la fiche projet, dont le
    # CHECK INITIAL est le gate amont du manuel.
    numeros = [appel[1].chapter_number for appel in traces.checks]
    assert 0 in numeros, "la fiche projet doit passer au CHECK INITIAL"


@override_settings(EVKHA_SOCLE_ENABLED=False)
def test_sans_le_drapeau_l_ancienne_voie_reste_seule(
    job: GenerationJob, traces: _Traces
) -> None:
    """Contre-épreuve : le repli du §16 doit rester praticable, QA comprise."""
    moteur.run_generation_job(job)

    assert traces.markdown, "l'ancien moteur doit continuer de produire"
    assert traces.structures == []
    assert traces.qa, "la QA markdown reste appliquée sur l'ancienne voie"


@override_settings(EVKHA_SOCLE_ENABLED=True)
def test_le_socle_est_relu_une_seule_fois_pour_tout_le_run(
    job: GenerationJob, monkeypatch: pytest.MonkeyPatch, traces: _Traces
) -> None:
    """Il est identique pour tous les chapitres ; le relire à chaque tour
    multiplierait les requêtes sans rien changer."""
    lectures: list[Any] = []

    def _lire(job_recu: Any) -> Any:
        lectures.append(job_recu)
        return object()

    monkeypatch.setattr(moteur, "socle_verrouille", _lire)

    moteur.run_generation_job(job)

    assert len(lectures) == 1, f"socle relu {len(lectures)} fois"
    assert len(traces.structures) > 1, "plusieurs chapitres doivent avoir été écrits"


@override_settings(EVKHA_SOCLE_ENABLED=True)
def test_un_type_de_livrable_non_declare_reste_sur_l_ancienne_voie(
    job: GenerationJob, traces: _Traces, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Contre-épreuve : le nouveau moteur ne couvre pas tout, et doit le savoir.

    Sans ce garde-fou, un livrable non déclaré dans la configuration du lot 2
    échouerait au lieu de continuer d'être produit par l'ancienne chaîne.
    """
    monkeypatch.setattr(moteur, "est_declare", lambda code: False)

    moteur.run_generation_job(job)

    assert traces.structures == []
    assert traces.markdown, "l'ancienne voie prend le relais"


@override_settings(EVKHA_SOCLE_ENABLED=True)
def test_le_lancement_repartit_les_demandes_avant_le_premier_chapitre(
    job: GenerationJob, traces: _Traces, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Le BRANCHEMENT, pas la fonction (règle 8) : étude `a6947890`, 48 demandes
    sur 54 sans chapitre qui en ait la charge. Voir `generation.repartition`."""
    from generation.repartition import CLE

    vues: list[bool] = []
    from generation.chapitres import services as cycle_de_vie

    produire = cycle_de_vie.produire_chapitre

    def _apres_repartition(job_recu: Any, numero: int, **kwargs: Any) -> Any:
        vues.append(CLE in (job_recu.memoire_etude or {}))
        return produire(job_recu, numero, **kwargs)

    monkeypatch.setattr(cycle_de_vie, "produire_chapitre", _apres_repartition)
    moteur.run_generation_job(job)
    job.refresh_from_db()

    assert traces.structures
    assert vues and all(vues), "un chapitre a été écrit avant la répartition"
    assert job.memoire_etude[CLE]["executee"] is True
    assert job.memoire_etude[CLE]["demandes"]


def _plafond_au_check_du_chapitre(
    monkeypatch: pytest.MonkeyPatch, numero: int
) -> None:
    """Le CHECK du bloc qui finit au chapitre `numero` franchit le plafond."""
    from generation.cost import CostBudgetExceededError

    def _check(job_recu: Any, chapitre: Any, **kwargs: Any) -> None:
        if chapitre.chapter_number == numero:
            raise CostBudgetExceededError("Plafond de depense atteint (test)")

    monkeypatch.setattr(moteur, "_after_chapter_hook", _check)


@override_settings(EVKHA_SOCLE_ENABLED=True)
def test_un_plafond_franchi_apres_le_dernier_chapitre_ne_fait_pas_echouer(
    job: GenerationJob, traces: _Traces, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Étude `5438a832` (02/11/2026) : 23 chapitres écrits, la reprise d'un CHECK
    franchit 8 €, et le dossier finissait `failed` — sans relecture ni envoi."""
    dernier = max(job.chapters.values_list("chapter_number", flat=True))
    _plafond_au_check_du_chapitre(monkeypatch, dernier)

    moteur.run_generation_job(job)
    job.refresh_from_db()

    assert job.status == "done"
    assert not job.chapters.exclude(status=ChapterStatus.DONE).exists()


@override_settings(EVKHA_SOCLE_ENABLED=True)
def test_un_plafond_franchi_avant_la_fin_arrete_toujours_l_etude(
    job: GenerationJob, traces: _Traces, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Contre-épreuve : s'il reste des chapitres à écrire, le plafond arrête."""
    from generation.cost import CostBudgetExceededError

    _plafond_au_check_du_chapitre(monkeypatch, 5)

    with pytest.raises(CostBudgetExceededError):
        moteur.run_generation_job(job)
    job.refresh_from_db()

    assert job.status == "failed"
    assert 6 not in traces.structures


@override_settings(EVKHA_SOCLE_ENABLED=True)
def test_un_payload_perime_ne_fait_pas_sortir_la_boucle(
    job: GenerationJob, traces: _Traces, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Relecture du 03/11/2026 : après `regenerer_socle`, des chapitres PENDING
    gardent le payload d'un socle invalidé. « Rendables » ne veut pas dire
    « écrits par ce run » : le plafond au chapitre 5 arrête toujours l'étude."""
    from generation.cost import CostBudgetExceededError

    job.chapters.filter(chapter_number__gt=5).update(
        payload={"chapitre": 0, "titre": "ancien socle", "resume": "périmé"}
    )
    _plafond_au_check_du_chapitre(monkeypatch, 5)

    with pytest.raises(CostBudgetExceededError):
        moteur.run_generation_job(job)
    job.refresh_from_db()

    assert job.status == "failed"


@override_settings(EVKHA_SOCLE_ENABLED=True)
def test_le_controle_saute_par_le_plafond_laisse_un_incident(
    job: GenerationJob, traces: _Traces, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Le plafond tombe pendant l'écriture du DERNIER chapitre : le CHECK de son
    bloc n'a pas lieu, et ce silence se lisait comme un succès (règle 1)."""
    from generation.chapitres import services as cycle_de_vie
    from generation.cost import CostBudgetExceededError
    from monitoring.models import OperationalIncident

    dernier = max(job.chapters.values_list("chapter_number", flat=True))
    produire = cycle_de_vie.produire_chapitre

    def _depasse_au_dernier(job_recu: Any, numero: int, **kwargs: Any) -> Any:
        chapitre = produire(job_recu, numero, **kwargs)
        if numero == dernier:
            raise CostBudgetExceededError("Plafond de depense atteint (test)")
        return chapitre

    monkeypatch.setattr(cycle_de_vie, "produire_chapitre", _depasse_au_dernier)
    moteur.run_generation_job(job)
    job.refresh_from_db()

    assert job.status == "done"
    titres = list(OperationalIncident.objects.filter(job=job).values_list("title", flat=True))
    assert any("non execute" in t for t in titres), titres


def test_un_check_interrompu_par_le_plafond_ouvre_son_incident(
    job: GenerationJob, monkeypatch: pytest.MonkeyPatch
) -> None:
    """La reprise d'un CHECK franchit le plafond : le défaut constaté reste un
    incident `check_bloc`, que le gate et la relecture finale lisent — le
    dossier peut désormais finir, et sans lui le défaut partait sans trace."""
    from generation.checks_blocs import BLOCS_PAR_IDENTIFIANT, CheckResult
    from generation.cost import CostBudgetExceededError
    from monitoring.models import OperationalIncident

    bloc = BLOCS_PAR_IDENTIFIANT["A"]
    refus = CheckResult(bloc_identifiant="A", verdict="fix", note_corrective="Ch. 2 : x")
    monkeypatch.setattr(moteur, "check_bloc", lambda *a, **k: refus)

    def _plafond(*a: Any, **k: Any) -> None:
        raise CostBudgetExceededError("Plafond de depense atteint (test)")

    monkeypatch.setattr(moteur, "regenerate_chapter", _plafond)
    chapitres = list(job.chapters.filter(chapter_number__in=bloc.chapitres))

    with pytest.raises(CostBudgetExceededError):
        moteur._executer_check_avec_retry(job, bloc, chapitres=chapitres, client=None)  # type: ignore[arg-type]

    incident = OperationalIncident.objects.get(job=job)
    assert "interrompu par le plafond" in incident.title
    assert incident.details["note_corrective"] == "Ch. 2 : x"


@override_settings(EVKHA_SOCLE_ENABLED=True)
def test_un_plafond_a_un_chapitre_de_la_fin_ne_fait_plus_echouer(
    job: GenerationJob, traces: _Traces, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Étude `f104f4d0` (12/12/2026) : plafond au chapitre 21 sur 22, dossier
    `failed` à 9,69 €, aucun document. Le chapitre manquant devient un trou
    nommé que la relecture finale écrit sur son enveloppe."""
    from generation.runner import MOTIF_NON_ECRIT_PLAFOND

    dernier = max(job.chapters.values_list("chapter_number", flat=True))
    _plafond_au_check_du_chapitre(monkeypatch, dernier - 1)

    moteur.run_generation_job(job)
    job.refresh_from_db()

    assert job.status == "done"
    assert dernier not in traces.structures
    manquant = job.chapters.get(chapter_number=dernier)
    assert manquant.status == ChapterStatus.FAILED
    assert manquant.error_message == MOTIF_NON_ECRIT_PLAFOND


@override_settings(EVKHA_SOCLE_ENABLED=True)
def test_un_payload_perime_ne_part_pas_a_la_place_du_chapitre_non_ecrit(
    job: GenerationJob, traces: _Traces, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Le chapitre non écrit garde le payload d'un socle invalidé : en ÉCHEC,
    le rendu ne l'assemble pas. « Lisible » l'aurait fait partir tel quel."""
    dernier = max(job.chapters.values_list("chapter_number", flat=True))
    job.chapters.filter(chapter_number=dernier).update(
        payload={"chapitre": 0, "titre": "ancien socle", "resume": "périmé"}
    )
    _plafond_au_check_du_chapitre(monkeypatch, dernier - 1)

    moteur.run_generation_job(job)

    assert job.chapters.get(chapter_number=dernier).status == ChapterStatus.FAILED


@override_settings(EVKHA_SOCLE_ENABLED=True)
def test_le_check_du_bloc_non_ecrit_laisse_un_incident(
    job: GenerationJob, traces: _Traces, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Le bloc que fermait le chapitre non écrit n'a pas été contrôlé : ce
    silence ne doit pas se lire comme un succès (règle 1)."""
    from monitoring.models import OperationalIncident

    dernier = max(job.chapters.values_list("chapter_number", flat=True))
    _plafond_au_check_du_chapitre(monkeypatch, dernier - 1)

    moteur.run_generation_job(job)

    titres = list(OperationalIncident.objects.filter(job=job).values_list("title", flat=True))
    assert any("non execute" in t for t in titres), titres


def test_l_enveloppe_ne_couvre_pas_un_document_a_moitie_ecrit(job: GenerationJob) -> None:
    """Contre-épreuve de la borne : un chapitre, oui ; dix-sept, non ; zéro, non."""
    from generation.cost import enveloppe_couvre_les_chapitres

    assert enveloppe_couvre_les_chapitres(job, 1)
    assert not enveloppe_couvre_les_chapitres(job, 17)
    assert not enveloppe_couvre_les_chapitres(job, 0)


def _bloc_refuse(monkeypatch: pytest.MonkeyPatch, *, surplus: bool) -> list[int]:
    """Un CHECK de bloc refusé ; rend la liste des chapitres réécrits."""
    from generation.checks_blocs import CheckResult

    refus = CheckResult(bloc_identifiant="A", verdict="fix", note_corrective="Ch. 2 : x")
    monkeypatch.setattr(moteur, "check_bloc", lambda *a, **k: refus)
    monkeypatch.setattr(
        "generation.cost.reprise_financable", lambda _job, **_k: surplus
    )
    reecrits: list[int] = []

    def _reecrire(_job: Any, chapitre: Any, **_k: Any) -> None:
        reecrits.append(chapitre.chapter_number)

    monkeypatch.setattr(moteur, "regenerate_chapter", _reecrire)
    return reecrits


def test_sans_surplus_un_bloc_refuse_n_est_pas_reecrit(
    job: GenerationJob, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Étude `f104f4d0` : deux blocs réécrits sans réserve pour la suite. Sans
    surplus, la note reste un incident ouvert pour la relecture finale."""
    from generation.checks_blocs import BLOCS_PAR_IDENTIFIANT
    from monitoring.models import OperationalIncident

    bloc = BLOCS_PAR_IDENTIFIANT["A"]
    reecrits = _bloc_refuse(monkeypatch, surplus=False)
    job.chapters.filter(chapter_number__in=bloc.chapitres).update(status=ChapterStatus.DONE)
    chapitres = list(job.chapters.filter(chapter_number__in=bloc.chapitres))

    moteur._executer_check_avec_retry(job, bloc, chapitres=chapitres, client=None)  # type: ignore[arg-type]

    assert reecrits == []
    incident = OperationalIncident.objects.get(job=job)
    assert "non repris" in incident.title
    assert incident.details["type"] == "check_bloc_non_resolu"
    assert incident.details["note_corrective"] == "Ch. 2 : x"


def test_avec_surplus_un_bloc_refuse_est_reecrit(
    job: GenerationJob, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Contre-épreuve : quand le budget le permet, rien ne change."""
    from generation.checks_blocs import BLOCS_PAR_IDENTIFIANT

    bloc = BLOCS_PAR_IDENTIFIANT["A"]
    reecrits = _bloc_refuse(monkeypatch, surplus=True)
    job.chapters.filter(chapter_number__in=bloc.chapitres).update(status=ChapterStatus.DONE)
    chapitres = list(job.chapters.filter(chapter_number__in=bloc.chapitres))

    moteur._executer_check_avec_retry(job, bloc, chapitres=chapitres, client=None)  # type: ignore[arg-type]

    assert reecrits == list(bloc.chapitres)


def test_la_reserve_compte_chaque_chapitre_que_la_reprise_reecrit(
    job: GenerationJob, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Trois chapitres réécrits réservent trois fois ce qu'en réserve un seul."""
    from decimal import Decimal

    from generation import cost

    monkeypatch.setattr(cost, "cout_estime_d_un_chapitre", lambda _job: Decimal("1"))
    a_ecrire = job.chapters.exclude(status=ChapterStatus.DONE).count()
    monkeypatch.setattr(cost, "budget_restant", lambda _job: Decimal(a_ecrire + 2))

    assert cost.reprise_financable(job)
    assert cost.reprise_financable(job, reprises=2)
    assert not cost.reprise_financable(job, reprises=3)

