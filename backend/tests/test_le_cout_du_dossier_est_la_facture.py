"""Le coût d'un dossier est ce qu'Anthropic facture, et on sait où il part.

Mesure du 19/12/2026, sur les 26 dossiers produits depuis le 02/11. Dix études
de marché de suite ont fini « budget du dossier épuisé » ; en cherchant sur
quoi, trois trous sont apparus dans le grand livre :

1. les appels STRUCTURÉS — socle, chapitres, retouches — ne comptaient ni les
   lectures ni les écritures du cache. Or le dossier entier part dans le
   système caché : 0,30 € médian oublié sur l'étude de marché, 0,60 € sur
   l'étude de la concurrence, 1,28 € sur le business plan ;
2. la vérification du socle et le contrôle de couverture des demandes, deux
   appels payants, n'étaient inscrits nulle part ;
3. rien ne disait à quel POSTE l'argent partait : le coût n'existait que rangé
   par chapitre, où rédaction, CHECK, retouches et relecture se mêlent.

Un plafond qui porte sur un total sous-compté ne plafonne pas la facture.
"""
from __future__ import annotations

import sys
import types
from decimal import Decimal
from typing import Any

import pytest

from generation import cost
from generation.models import GenerationJob, SocleDonnees
from integrations.claude import AnthropicClaudeClient

pytestmark = pytest.mark.django_db


# ── 1. Le cache est facturé, donc compté ────────────────────────────────────


def _sdk(monkeypatch: pytest.MonkeyPatch, **usage: int) -> None:
    """Un faux SDK dont la réponse porte l'usage donné."""
    message = types.SimpleNamespace(
        content=[types.SimpleNamespace(type="tool_use", name="outil", input={"a": 1})],
        stop_reason="tool_use",
        usage=types.SimpleNamespace(**usage),
    )
    faux = types.ModuleType("anthropic")
    faux.Anthropic = lambda **_: types.SimpleNamespace(  # type: ignore[attr-defined]
        messages=types.SimpleNamespace(create=lambda **_k: message)
    )
    monkeypatch.setitem(sys.modules, "anthropic", faux)


def _appel_structure() -> Any:
    return AnthropicClaudeClient(api_key="fake").complete_structured(
        system="sys", prompt="p", outil_nom="outil", outil_description="d",
        schema={"type": "object"},
    )


def test_un_appel_structure_compte_le_cache_qu_anthropic_facture(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Un chapitre : 15 000 jetons frais, 140 000 relus au cache, 10 000 écrits.

    Lecture à 10 %, écriture une heure à 200 % : 15 000 + 14 000 + 20 000.
    Le résultat rendait 15 000 — moins d'un tiers de ce qui est facturé.
    """
    _sdk(
        monkeypatch, input_tokens=15_000, output_tokens=4_000,
        cache_read_input_tokens=140_000, cache_creation_input_tokens=10_000,
    )

    resultat = _appel_structure()

    assert resultat.input_tokens == 49_000
    assert resultat.output_tokens == 4_000
    # Les compteurs bruts restent lisibles à part, pour le taux de succès.
    assert resultat.cache_read_input_tokens == 140_000
    assert resultat.cache_creation_input_tokens == 10_000


def test_sans_cache_le_compte_ne_change_pas(monkeypatch: pytest.MonkeyPatch) -> None:
    """Contre-épreuve : un appel qui ne touche pas le cache coûte ce qu'il lit."""
    _sdk(monkeypatch, input_tokens=15_000, output_tokens=4_000)

    resultat = _appel_structure()

    assert resultat.input_tokens == 15_000
    assert resultat.output_tokens == 4_000


# ── 2. Les deux appels que rien ne comptait ─────────────────────────────────


class _Reponse:
    input_tokens = 30_000
    output_tokens = 2_000
    model = "claude-sonnet-5"
    stop_reason = "end_turn"

    def __init__(self, payload: dict[str, Any]) -> None:
        self.payload = payload


class _Client:
    def __init__(self, payload: dict[str, Any]) -> None:
        self._payload = payload

    def complete_structured(self, **_options: Any) -> _Reponse:
        return _Reponse(self._payload)


COUT_DE_L_APPEL = cost.estimate_call_cost_eur(30_000, 2_000, "claude-sonnet-5")


@pytest.fixture
def job() -> GenerationJob:
    from catalog.models import DeliverableType, Offer
    from customers.models import Customer
    from generation.services import bootstrap_generation_job
    from intake.models import IntakeStatus, IntakeSubmission
    from orders.models import Order

    offre = Offer.objects.create(
        name="Étude", slug="em-cout-facture", deliverable_type=DeliverableType.MARKET_STUDY,
    )
    client = Customer.objects.create(email="cout-facture@exemple.fr")
    commande = Order.objects.create(
        systeme_order_id="cmd-cout-facture", customer=client, offer=offre
    )
    soumission = IntakeSubmission.objects.create(
        order=commande, status=IntakeStatus.NORMALIZED,
        normalized_variables={
            "SECTEUR": "information juridique", "PAYS": "France",
            "QUESTIONS": "Quelles langues sont parlées dans chaque pays visé ?",
        },
    )
    return bootstrap_generation_job(soumission)


def test_la_couverture_des_demandes_est_comptee(
    job: GenerationJob, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Le contrôle relit l'étude entière ; son appel ne figurait nulle part."""
    from generation import couverture, tasks
    from generation.couverture import Candidat

    monkeypatch.setattr(
        couverture, "candidats_du_brief",
        lambda _variables: [Candidat(numero=1, champ="QUESTIONS", texte="Quelles langues ?")],
    )
    dernier = job.chapters.order_by("-chapter_number").first()
    assert dernier is not None
    avant = cost.current_job_cost_eur(job)

    rapport = couverture.controler_la_couverture(
        client=_Client({"demandes": [{"n": 1, "statut": "oui", "manque": ""}], "contexte": []}),
        variables={}, document="Les langues parlées, pays par pays.",
    )
    tasks._compter_la_couverture(job, rapport)

    assert rapport.passe_executee
    assert cost.current_job_cost_eur(job) - avant == COUT_DE_L_APPEL
    job.refresh_from_db()
    assert job.total_cost_eur == COUT_DE_L_APPEL
    assert job.depenses_par_poste == {cost.POSTE_COUVERTURE: str(COUT_DE_L_APPEL)}


def test_une_couverture_dont_la_reponse_est_refusee_est_payee_quand_meme(
    job: GenerationJob, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Une réponse que le schéma refuse a été facturée comme une autre."""
    from generation import couverture
    from generation.couverture import Candidat

    monkeypatch.setattr(
        couverture, "candidats_du_brief",
        lambda _variables: [Candidat(numero=1, champ="QUESTIONS", texte="Quelles langues ?")],
    )

    rapport = couverture.controler_la_couverture(
        client=_Client({"hors_schema": True}), variables={}, document="Texte.",
    )

    assert not rapport.passe_executee
    assert (rapport.input_tokens, rapport.output_tokens) == (30_000, 2_000)


def test_la_verification_du_socle_rend_ce_qu_elle_a_consomme() -> None:
    from generation.socle import verification
    from generation.socle.referentiel import Fiabilite

    socle = _socle_avec_une_observee()
    observee = next(d for d in socle.donnees if d.fiabilite == Fiabilite.OBSERVEE)

    rapport = verification.verifier_le_socle(
        socle,
        client=_Client(
            {"verdicts": [{"identifiant": observee.id, "statut": "confirmee", "motif": ""}]}
        ),
        brief_recherche="### AXE taille_marche [chapitres: tous]\n- Source — extrait.",
    )

    assert (rapport.input_tokens, rapport.output_tokens) == (30_000, 2_000)
    assert rapport.modele == "claude-sonnet-5"


def _socle_avec_une_observee() -> Any:
    """Le socle de la doublure : il porte des données observées à vérifier."""
    from catalog.models import DeliverableType
    from generation.socle.builder import produire_socle
    from integrations.claude import StubClaudeClient

    socle, _consommation, _tentatives = produire_socle(
        client=StubClaudeClient(),
        deliverable_type=DeliverableType.MARKET_STUDY,
        variables={"SECTEUR": "information juridique", "PAYS": "France"},
        brief_recherche="",
        documents_client="",
        chiffres_herites="",
    )
    return socle


# ── 3. La somme des postes est le coût du dossier ───────────────────────────


@pytest.mark.parametrize("livrable", ["competitor_study", "market_study"])
def test_chaque_euro_du_dossier_a_un_poste(livrable: str) -> None:
    """La chaîne entière, sur la doublure : aucun coût inscrit sans poste.

    Verrouille la CLASSE : un appel ajouté demain, compté au total mais rangé
    nulle part, laisse ici un écart — et un appel compté nulle part ne peut
    plus se cacher derrière un total qui n'a jamais été détaillé.
    """
    from generation.repetition import jouer_a_blanc

    rapport = jouer_a_blanc(livrable)
    job = GenerationJob.objects.get(pk=rapport.job_id)

    postes = job.depenses_par_poste
    assert cost.depense_non_ventilee(job) == Decimal("0"), postes
    assert Decimal(postes[cost.POSTE_SOCLE]) > 0
    assert Decimal(postes[cost.POSTE_REDACTION]) > 0
    # La vérification du socle est un appel payé : elle a son poste, non nul.
    assert Decimal(postes[cost.POSTE_VERIFICATION_DU_SOCLE]) > 0
    socle = SocleDonnees.objects.get(job=job)
    assert socle.cost_eur == Decimal(postes[cost.POSTE_SOCLE]) + Decimal(
        postes[cost.POSTE_VERIFICATION_DU_SOCLE]
    )


def test_un_dossier_d_avant_la_ventilation_dit_ce_qu_il_ne_sait_pas(
    job: GenerationJob,
) -> None:
    """Contre-épreuve : pas de poste ne veut pas dire pas de dépense (règle 1)."""
    chapitre = job.chapters.order_by("chapter_number").first()
    assert chapitre is not None
    chapitre.cost_eur = Decimal("1.2500")
    chapitre.save(update_fields=["cost_eur"])

    assert job.depenses_par_poste == {}
    assert cost.depense_non_ventilee(job) == Decimal("1.2500")


def test_la_relecture_finale_range_ses_depenses_a_part(job: GenerationJob) -> None:
    """Le même poste, sous l'enveloppe de correction : rangé à part."""
    chapitre = job.chapters.order_by("chapter_number").first()
    assert chapitre is not None

    cost.record_additional_cost(
        chapter=chapitre, input_tokens=1_000, output_tokens=100,
        model="claude-sonnet-5", poste=cost.POSTE_RETOUCHE,
    )
    with cost.enveloppe_de_correction(job):
        cost.record_additional_cost(
            chapter=chapitre, input_tokens=1_000, output_tokens=100,
            model="claude-sonnet-5", poste=cost.POSTE_RETOUCHE,
        )

    job.refresh_from_db()
    un_appel = str(cost.estimate_call_cost_eur(1_000, 100, "claude-sonnet-5"))
    assert job.depenses_par_poste == {
        cost.POSTE_RETOUCHE: un_appel,
        cost.PREFIXE_RELECTURE_FINALE + cost.POSTE_RETOUCHE: un_appel,
    }
    assert cost.depense_non_ventilee(job) == Decimal("0")


# ── 4. Une inscription n'en efface pas une autre ────────────────────────────


def test_une_copie_perimee_du_chapitre_n_efface_pas_ce_qui_est_inscrit(
    job: GenerationJob,
) -> None:
    """Deux copies du même chapitre, chargées avant toute inscription.

    Le CHECK INITIAL tenait la fiche projet depuis AVANT sa rédaction : son
    coût, ajouté à une copie qui valait encore zéro puis enregistré, effaçait
    celui de la rédaction. Trouvé par le rapprochement des postes.
    """
    from generation.models import ChapterGeneration

    premier = job.chapters.order_by("chapter_number").first()
    assert premier is not None
    copie_du_redacteur = ChapterGeneration.objects.get(pk=premier.pk)
    copie_du_check = ChapterGeneration.objects.get(pk=premier.pk)

    cost.record_chapter_cost(
        chapter=copie_du_redacteur, input_tokens=40_000, output_tokens=6_000,
        model="claude-sonnet-5",
    )
    cost.record_additional_cost(
        chapter=copie_du_check, input_tokens=5_000, output_tokens=500,
        model="claude-sonnet-5", poste=cost.POSTE_CHECK_DE_BLOC,
    )
    cost.record_tentative_perdue(
        chapter=ChapterGeneration.objects.get(pk=premier.pk),
        input_tokens=1_000, output_tokens=100, model="claude-sonnet-5",
    )

    attendu = cost.estimate_call_cost_eur(40_000, 6_000, "claude-sonnet-5") + (
        cost.estimate_call_cost_eur(5_000, 500, "claude-sonnet-5")
    )
    premier.refresh_from_db()
    assert premier.cost_eur == attendu
    assert premier.input_tokens == 45_000
    # La copie de l'appelant est remise à jour : ce qu'il lit est ce qui est écrit.
    assert copie_du_check.cost_eur == attendu
    assert cost.depense_non_ventilee(job) == Decimal("0")


def test_une_ventilation_abimee_ne_fait_pas_tomber_l_inscription(
    job: GenerationJob,
) -> None:
    """Une valeur illisible repart de zéro ; le coût, lui, est inscrit."""
    GenerationJob.objects.filter(pk=job.pk).update(
        depenses_par_poste={cost.POSTE_RETOUCHE: None, "autre": "pas un nombre"}
    )
    chapitre = job.chapters.order_by("chapter_number").first()
    assert chapitre is not None

    cost.record_additional_cost(
        chapter=chapitre, input_tokens=1_000, output_tokens=100,
        model="claude-sonnet-5", poste=cost.POSTE_RETOUCHE,
    )

    un_appel = cost.estimate_call_cost_eur(1_000, 100, "claude-sonnet-5")
    job.refresh_from_db()
    assert job.depenses_par_poste[cost.POSTE_RETOUCHE] == str(un_appel)
    assert cost.current_job_cost_eur(job) == un_appel
    assert cost.depense_non_ventilee(job) == Decimal("0")


# ── 5. Un socle refusé a été payé ───────────────────────────────────────────


def test_les_tentatives_d_un_socle_refuse_sont_comptees(
    job: GenerationJob, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Trois tentatives refusées, puis un socle reçu à la relance.

    Le premier coût ne figurait nulle part ; le second le remplaçait.
    """
    from generation.socle import services
    from generation.socle.builder import SocleGenerationError

    def refuse(**_options: Any) -> Any:
        raise SocleGenerationError(
            ["zone absente du référentiel"], 3,
            {"input_tokens": 90_000, "output_tokens": 30_000},
        )

    monkeypatch.setattr(services, "produire_socle", refuse)
    with pytest.raises(SocleGenerationError):
        services.etablir_socle(job, client=object(), variables={})

    perdu = cost.estimate_call_cost_eur(90_000, 30_000)
    assert cost.current_job_cost_eur(job) == perdu
    job.refresh_from_db()
    assert job.depenses_par_poste == {cost.POSTE_SOCLE: str(perdu)}

    # La relance : un socle recevable, dont le coût S'AJOUTE au premier.
    monkeypatch.undo()
    from integrations.claude import StubClaudeClient

    services.etablir_socle(
        job, client=StubClaudeClient(),
        variables={"SECTEUR": "information juridique", "PAYS": "France"},
    )

    socle = SocleDonnees.objects.get(job=job)
    assert socle.cost_eur > perdu
    assert cost.current_job_cost_eur(job) == socle.cost_eur
    assert cost.depense_non_ventilee(job) == Decimal("0")
