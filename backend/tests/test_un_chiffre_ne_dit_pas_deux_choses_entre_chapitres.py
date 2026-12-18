"""Un même chiffre ne dit pas deux choses d'un chapitre à l'autre.

Étude `a9a5b565` (18/12/2026). Chapitres 2 et 3 : « 8,2 % par an, un rythme
supérieur à celui du marché mondial (9,5 %) ». Chapitre 7, corrigé sur la note
de son relecteur : « en retrait par rapport au rythme mondial, à 9,5 % ». Les
deux versions sont parties dans le même document : chaque relecteur de bloc ne
lit que son bloc.
"""
from __future__ import annotations

from decimal import Decimal
from typing import Any

import pytest

from generation import coherence_chapitres, controle_final, cost
from generation.controle_final import RapportRelecture

pytestmark = pytest.mark.django_db

FAUX = (
    "Le marché français progresse de 8,2 % par an pour sa composante numérique, "
    "un rythme supérieur à celui du marché mondial de l'édition numérique (9,5 %)."
)
JUSTE = (
    "Le marché numérique français croît à 8,2 % par an, en retrait par rapport au "
    "rythme mondial de l'édition numérique, à 9,5 % par an."
)
CORRIGE = (
    "Le marché français progresse de 8,2 % par an pour sa composante numérique, "
    "un rythme inférieur à celui du marché mondial de l'édition numérique (9,5 %)."
)
SANS_RAPPORT = (
    "Les ordres professionnels restent les premiers prescripteurs de ces outils "
    "auprès des cabinets installés depuis moins de trois ans."
)
SEUL = "Le panier moyen observé atteint 412 € par abonnement annuel chez les indépendants."


class _Reponse:
    input_tokens = 2_000
    output_tokens = 150
    model = "claude-sonnet-5"

    def __init__(self, payload: Any) -> None:
        self.payload = payload


class _Agents:
    """Le relecteur de cohérence et le correcteur, joués dans l'ordre donné."""

    def __init__(self, verdicts: list[Any], remplacements: list[dict[str, str]] | None = None):
        self.verdicts = list(verdicts)
        self.remplacements = remplacements or []
        self.lus: list[str] = []
        self.corriges: list[str] = []

    def complete_structured(self, **options: Any) -> _Reponse:
        if options["outil_nom"] == "retoucher_le_chapitre":
            self.corriges.append(options["prompt"])
            return _Reponse({"vise_ce_chapitre": True, "remplacements": self.remplacements})
        assert options["outil_nom"] == "relever_les_contradictions"
        self.lus.append(options["prompt"])
        verdict = self.verdicts.pop(0) if len(self.verdicts) > 1 else self.verdicts[0]
        if isinstance(verdict, Exception):
            raise verdict
        return _Reponse(verdict)


def _signalement(
    passage: str = FAUX, chapitre: int = 2, *, prouve: bool = True, autre: str = JUSTE,
) -> dict[str, Any]:
    return {"contradictions": [{
        "chapitre": chapitre, "passage": passage, "faux_par_lui_meme": prouve,
        "autre_chapitre": 7, "autre_passage": autre,
        "pourquoi": "8,2 % est inférieur à 9,5 % : « supérieur » est faux.",
        "correction": "Écrire que le rythme français est inférieur au rythme mondial.",
    }]}


RIEN: dict[str, Any] = {"contradictions": []}
REMPLACEMENT = [{
    "avant": "un rythme supérieur à celui du marché mondial",
    "apres": "un rythme inférieur à celui du marché mondial",
}]


@pytest.fixture
def job(monkeypatch: pytest.MonkeyPatch) -> Any:
    from catalog.models import DeliverableType, Offer
    from customers.models import Customer
    from generation.services import bootstrap_generation_job
    from intake.models import IntakeStatus, IntakeSubmission
    from orders.models import Order

    offre = Offer.objects.create(
        name="Étude", slug="em-coherence", deliverable_type=DeliverableType.MARKET_STUDY,
    )
    client = Customer.objects.create(email="coherence@exemple.fr")
    commande = Order.objects.create(
        systeme_order_id="cmd-coherence", customer=client, offer=offre
    )
    soumission = IntakeSubmission.objects.create(
        order=commande, status=IntakeStatus.NORMALIZED,
        normalized_variables={"SECTEUR": "information juridique", "PAYS": "France"},
    )
    job = bootstrap_generation_job(soumission)
    for numero, phrases in ((2, [FAUX, SANS_RAPPORT]), (7, [JUSTE]), (9, [SEUL])):
        chapitre = job.chapters.get(chapter_number=numero)
        chapitre.payload = {
            "chapitre": numero, "titre": chapitre.chapter_title,
            "blocs": [{"type": "paragraphe", "texte": phrase} for phrase in phrases],
            "donnees_utilisees": [],
            "resume": "Ce que le lecteur retient du chapitre, en une phrase.",
        }
        chapitre.content = "\n\n".join(phrases)
        chapitre.status = "done"
        chapitre.save(update_fields=["payload", "content", "status"])
    monkeypatch.setattr(cost, "budget_restant", lambda _job: Decimal("2"))
    return job


def _texte(job: Any, numero: int) -> str:
    return str(job.chapters.get(chapter_number=numero).payload["blocs"][0]["texte"])


def _confronter(job: Any, agents: Any) -> dict[str, Any]:
    rapport = RapportRelecture()
    controle_final._confronter_les_chapitres(job, rapport, client=agents)
    return rapport.coherence


# ── 1. Ce qui est confronté ─────────────────────────────────────────────────


def test_seules_les_phrases_d_un_chiffre_partage_sont_confrontees(job: Any) -> None:
    passages = coherence_chapitres.passages_a_confronter(job)

    assert passages == {2: [FAUX], 7: [JUSTE]}, (
        "ni la phrase sans chiffre, ni le chiffre qu'un seul chapitre porte"
    )


def test_sans_chiffre_partage_personne_n_est_appele(job: Any) -> None:
    job.chapters.filter(chapter_number=7).update(status="pending")
    agents = _Agents([RIEN])

    coherence = _confronter(job, agents)

    assert agents.lus == []
    assert coherence["juge"] is False, "règle 1 : rien à comparer n'est pas un succès"
    assert "rien à confronter" in coherence["motif_d_arret"]


# ── 2. La contradiction est corrigée, puis rejugée ──────────────────────────


def test_le_passage_faux_est_corrige_dans_son_chapitre_et_rejuge(job: Any) -> None:
    agents = _Agents([_signalement(), RIEN], REMPLACEMENT)

    coherence = _confronter(job, agents)

    assert _texte(job, 2) == CORRIGE
    assert _texte(job, 7) == JUSTE, "le chapitre juste n'est pas touché"
    assert coherence["chapitres_retouches"] == [2]
    assert coherence["restantes"] == [] and coherence["juge"] is True
    assert len(agents.lus) == 2, "le texte retouché est relu : la retouche ne se donne pas raison"
    assert CORRIGE in agents.lus[1]
    assert "inférieur à 9,5 %" in agents.corriges[0], "le correcteur reçoit le pourquoi"
    assert JUSTE in agents.corriges[0], "et le passage de l'autre chapitre"


def test_ce_que_le_rejeu_refuse_reste_ecrit_au_dossier(job: Any) -> None:
    agents = _Agents([_signalement(), _signalement(CORRIGE)], REMPLACEMENT)

    coherence = _confronter(job, agents)

    assert coherence["chapitres_retouches"] == [2]
    assert len(coherence["restantes"]) == 1 and "ch. 2" in coherence["restantes"][0]


def test_sans_retouche_appliquee_la_contradiction_reste_signalee(job: Any) -> None:
    agents = _Agents([_signalement()], [])

    coherence = _confronter(job, agents)

    assert _texte(job, 2) == FAUX
    assert coherence["trouvees"] == 1 and coherence["chapitres_retouches"] == []
    assert len(coherence["restantes"]) == 1
    assert len(agents.lus) == 1, "rien n'a changé : pas de rejeu à payer"


# ── 3. Ce qui ne se juge pas ne passe pas pour jugé ─────────────────────────


@pytest.mark.parametrize("verdict", [{}, {"contradictions": "aucune"}, RuntimeError("réseau")])
def test_un_relecteur_muet_n_a_rien_valide(job: Any, verdict: Any) -> None:
    coherence = _confronter(job, _Agents([verdict]))

    assert coherence["juge"] is False, "règle 1 : sans verdict, pas de succès"
    assert coherence["motif_d_arret"]


def test_un_passage_introuvable_dans_son_chapitre_est_ecarte(job: Any) -> None:
    """Le relecteur reformule ou se trompe de chapitre : le motif ne se retrouverait pas."""
    agents = _Agents([_signalement("Le marché français croît plus vite que le monde."),], [])

    coherence = _confronter(job, agents)

    assert coherence["trouvees"] == 0 and agents.corriges == []
    assert coherence["ecartees"] == 1, "un signalement jeté se compte : ce n'est pas « rien »"


def test_un_passage_rendu_avec_d_autres_espaces_est_reconnu(job: Any) -> None:
    """Le relecteur rend une espace ordinaire là où le chapitre porte une insécable."""
    insecable = FAUX.replace("8,2 %", "8,2\u00a0%").replace("(9,5 %)", "(9,5\u202f%)")
    chapitre = job.chapters.get(chapter_number=2)
    chapitre.payload["blocs"][0]["texte"] = insecable
    chapitre.save(update_fields=["payload"])

    coherence = _confronter(job, _Agents([_signalement(FAUX)], []))

    assert coherence["trouvees"] == 1 and coherence["ecartees"] == 0


def test_le_passage_prete_a_un_autre_chapitre_doit_s_y_trouver(job: Any) -> None:
    agents = _Agents(
        [_signalement(autre="Le chapitre 7 dirait autre chose, que personne n'a écrit."), RIEN],
        REMPLACEMENT,
    )

    _confronter(job, agents)

    assert "que personne n'a écrit" not in agents.corriges[0]


def test_sans_fautif_prouve_la_contradiction_est_signalee_pas_corrigee(job: Any) -> None:
    """`a9a5b565` : le chapitre tardif était le JUSTE. L'aligner aurait recopié l'erreur."""
    agents = _Agents([_signalement(JUSTE, 7, prouve=False)], REMPLACEMENT)

    coherence = _confronter(job, agents)

    assert agents.corriges == [] and _texte(job, 7) == JUSTE
    assert coherence["trouvees"] == 1 and len(coherence["restantes"]) == 1
    assert "non corrigées" in coherence["motif_d_arret"]


def test_un_rejeu_illisible_garde_les_contradictions_du_depart(job: Any) -> None:
    agents = _Agents([_signalement(), {}], REMPLACEMENT)

    coherence = _confronter(job, agents)

    assert coherence["chapitres_retouches"] == [2]
    assert len(coherence["restantes"]) == 1, "non rejugé n'est pas levé"
    assert "non rejugé" in coherence["motif_d_arret"]


def test_une_retouche_qui_degrade_le_chapitre_est_annulee(
    job: Any, monkeypatch: pytest.MonkeyPatch,
) -> None:
    mesures = iter([{2: 0}, {2: 1}])
    monkeypatch.setattr(controle_final, "_defauts_par_chapitre", lambda _job: next(mesures))
    rapport = RapportRelecture()

    controle_final._confronter_les_chapitres(
        job, rapport, client=_Agents([_signalement()], REMPLACEMENT),
    )

    assert _texte(job, 2) == FAUX, "la version d'avant est remise"
    assert rapport.corrections_refusees == [2]
    assert rapport.coherence["chapitres_retouches"] == []
    assert len(rapport.coherence["restantes"]) == 1


def test_l_etape_ne_prend_qu_une_part_de_l_enveloppe(
    job: Any, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Les motifs du gate, qui bloquent la livraison, passent après et gardent de quoi."""
    monkeypatch.setattr(controle_final, "PART_DE_LA_COHERENCE", Decimal("0.000001"))
    agents = _Agents([_signalement(), RIEN], REMPLACEMENT)

    coherence = _confronter(job, agents)

    assert len(agents.lus) == 1 and agents.corriges == []
    assert _texte(job, 2) == FAUX and len(coherence["restantes"]) == 1


def test_la_relecture_finale_confronte_les_chapitres(
    job: Any, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Le branchement : sans lui, le contrôle existe et ne tourne jamais (règle 8)."""
    import documents.livrable_word as livrable_word

    def _pas_d_assemblage(*_a: Any, **_k: Any) -> Any:
        raise RuntimeError("assemblage hors sujet de ce test")

    monkeypatch.setattr(livrable_word, "chaine_word_active", lambda _job: True)
    monkeypatch.setattr(controle_final, "_mesurer", _pas_d_assemblage)
    agents = _Agents([_signalement(), RIEN], REMPLACEMENT)

    rapport = controle_final._relire_et_corriger(job, client=agents, max_passes=1)

    assert rapport.coherence["chapitres_retouches"] == [2]
    assert _texte(job, 2) == CORRIGE


def test_le_meme_montant_ecrit_en_deux_unites_est_rapproche(job: Any) -> None:
    for numero, phrase in (
        (2, "Le marché français de l'édition professionnelle pèse 1,2 Md€ en 2025 selon le SNE."),
        (7, "Avec 1 200 M€, l'édition professionnelle reste le premier segment du marché."),
    ):
        chapitre = job.chapters.get(chapter_number=numero)
        chapitre.payload["blocs"] = [{"type": "paragraphe", "texte": phrase}]
        chapitre.save(update_fields=["payload"])

    passages = coherence_chapitres.passages_a_confronter(job)

    assert set(passages) == {2, 7}


def test_un_chiffre_precis_passe_avant_un_pourcentage_rond(
    job: Any, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Sinon « 10 % » et « 50 % », partagés par hasard, prennent les places du relevé."""
    rond = "La remise de lancement est fixée à 10 % pendant les trois premiers mois d'activité."
    for numero in (2, 7, 9):
        chapitre = job.chapters.get(chapter_number=numero)
        chapitre.payload["blocs"].insert(0, {"type": "paragraphe", "texte": rond})
        chapitre.save(update_fields=["payload"])
    monkeypatch.setattr(coherence_chapitres, "MAX_PASSAGES", 2)

    releve = coherence_chapitres._relever(job)

    assert releve.passages == {2: [FAUX], 7: [JUSTE]}
    assert releve.tronque is True, "ce qui n'a pas été lu est dit"


def test_sans_budget_le_controle_ne_depense_rien(
    job: Any, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(cost, "budget_restant", lambda _job: Decimal("0.10"))
    agents = _Agents([_signalement()], REMPLACEMENT)

    coherence = _confronter(job, agents)

    assert agents.lus == [] and coherence["juge"] is False
    assert coherence["motif_d_arret"] == "budget du dossier épuisé"


def test_le_controle_est_compte_au_dossier(job: Any) -> None:
    avant = cost.current_job_cost_eur(job)

    _confronter(job, _Agents([RIEN]))

    assert cost.current_job_cost_eur(job) > avant


# ── 4. Contre-épreuves ──────────────────────────────────────────────────────


def test_contre_epreuve_un_document_coherent_n_est_pas_touche(job: Any) -> None:
    agents = _Agents([RIEN], REMPLACEMENT)

    coherence = _confronter(job, agents)

    assert agents.corriges == [] and _texte(job, 2) == FAUX
    assert coherence == {
        "juge": True, "passages_lus": 2, "tronque": False, "trouvees": 0, "ecartees": 0,
        "chapitres_retouches": [], "restantes": [],
        "motif_d_arret": "aucune contradiction relevée",
    }


def test_contre_epreuve_la_retouche_de_coherence_ne_prend_pas_celle_du_gate(job: Any) -> None:
    """Inscrit dans `chapitres_retouches`, le chapitre serait RÉÉCRIT au premier motif du gate."""
    rapport = RapportRelecture()

    controle_final._confronter_les_chapitres(
        job, rapport, client=_Agents([_signalement(), RIEN], REMPLACEMENT),
    )

    assert rapport.chapitres_retouches == []
    assert rapport.a_corrige, "le document a changé : il se réassemble"
    assert rapport.as_details()["coherence"]["chapitres_retouches"] == [2]


def test_un_rejeu_qui_n_a_plus_rien_a_confronter_n_a_rien_leve(job: Any) -> None:
    """La retouche retire le chiffre partagé : personne ne relit, rien n'est « levé »."""
    agents = _Agents(
        [_signalement(), RIEN],
        [{"avant": FAUX, "apres": "Le marché français progresse moins vite que le monde."}],
    )

    coherence = _confronter(job, agents)

    assert len(agents.lus) == 1
    assert len(coherence["restantes"]) == 1 and "non rejugé" in coherence["motif_d_arret"]
