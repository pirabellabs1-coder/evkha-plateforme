"""Un acteur que le client nomme est cherché nommément, puis compté.

Bêta-testeur, 11/12/2026, étude de marché `8d7c66a6` (4/10) : son brief nommait
dix-sept acteurs et quatre pays, en phrases. La recherche ne partait que d'axes
thématiques ; dix acteurs n'ont jamais été cherchés, et n'apparaissent nulle
part dans le document. Aucune consigne de rédaction ne fait écrire ce que
personne n'a cherché.
"""
from __future__ import annotations

from typing import Any

from catalog.models import DeliverableType
from generation.mesure import mesurer_les_elements_nommes
from generation.research import (
    ENTETE_ACTEURS,
    ElementsNommes,
    collecter_la_recherche,
    elements_nommes,
    requetes_des_elements_nommes,
)
from integrations.search import SearchResponse, SearchResult, StubWebSearchClient, _objet_json

VARIABLES: dict[str, object] = {
    "SECTEUR": "information juridique professionnelle",
    "PAYS": "France",
    "CONCURRENTS": (
        "En France : LexisNexis, Doctrine et Septeo (dont Lexbase). "
        "Parmi les acteurs nationaux : Lovdata Pro en Norvège ; JP Infonet en Suède."
    ),
}


class _Lecteur:
    """Un fournisseur qui sait lire la demande, et qui note ce qu'on lui demande."""

    def __init__(self, lecture: Any) -> None:
        self._lecture = lecture
        self.requetes: list[str] = []
        self.input_tokens = 0
        self.output_tokens = 0
        self.recherches = 0

    def elements_nommes(self, texte: str) -> Any:
        if isinstance(self._lecture, Exception):
            raise self._lecture
        return self._lecture

    def search(self, *, query: str, **_: object) -> SearchResponse:
        self.requetes.append(query)
        adresse = f"https://exemple.org/{len(self.requetes)}"
        return SearchResponse(
            query=query,
            results=(SearchResult(title="t", url=adresse, content="c", score=0.0,
                                  published_date=""),),
        )


LECTURE = {
    "acteurs": ["LexisNexis", "Doctrine", "Lovdata Pro", "JP Infonet", "Dalloz"],
    "lieux": ["France", "Norvège", "Suède"],
}


def test_un_nom_absent_de_la_demande_est_ecarte() -> None:
    """« Dalloz » n'est pas dans le brief : le lecteur l'a ajouté, on ne le suit pas."""
    nommes = elements_nommes(VARIABLES, _Lecteur(LECTURE))
    assert nommes is not None
    assert nommes.acteurs == ("LexisNexis", "Doctrine", "Lovdata Pro", "JP Infonet")
    assert nommes.lieux == ("France", "Norvège", "Suède")


def test_un_fournisseur_qui_ne_lit_pas_ne_pretend_rien() -> None:
    assert elements_nommes(VARIABLES, StubWebSearchClient()) is None


def test_chaque_acteur_nomme_a_sa_requete() -> None:
    client = _Lecteur(LECTURE)
    resultat = collecter_la_recherche(
        DeliverableType.MARKET_STUDY, VARIABLES, client=client, pause_s=0
    )
    for acteur in ("LexisNexis", "Doctrine", "Lovdata Pro", "JP Infonet"):
        assert any(r.startswith(f"{acteur} ") for r in client.requetes), acteur
    assert any("Norvège" in r for r in client.requetes)
    assert any("Suède" in r for r in client.requetes)
    assert f"{ENTETE_ACTEURS} —" in resultat.brief
    assert "LexisNexis ; Doctrine ; Lovdata Pro ; JP Infonet" in resultat.brief
    assert "### AXE acteur_lovdata_pro [chapitres: " in resultat.brief


def test_le_pays_de_l_etude_n_est_pas_cherche_deux_fois() -> None:
    couples = requetes_des_elements_nommes(
        ElementsNommes(lieux=("France", "Suède")),
        {**VARIABLES, "DELIVERABLE_TYPE": DeliverableType.MARKET_STUDY},
    )
    assert [axe.cle for axe, _ in couples] == ["lieu_suede"]


def test_une_lecture_tombee_ne_casse_pas_la_recherche_et_se_dit() -> None:
    client = _Lecteur(RuntimeError("panne"))
    resultat = collecter_la_recherche(
        DeliverableType.MARKET_STUDY, VARIABLES, client=client, pause_s=0
    )
    assert client.requetes, "les axes sont cherchés quand même"
    assert "n'a pas pu être établie" in resultat.brief
    assert any("panne" in erreur for erreur in resultat.erreurs)


def test_sans_lecteur_la_recherche_est_celle_d_avant() -> None:
    """Contre-épreuve : la doublure ne gagne ni requête ni ligne d'en-tête."""
    resultat = collecter_la_recherche(
        DeliverableType.MARKET_STUDY, VARIABLES, client=StubWebSearchClient(), pause_s=0
    )
    assert ENTETE_ACTEURS not in resultat.brief


def test_la_reponse_du_lecteur_se_lit_meme_entouree_de_prose() -> None:
    assert _objet_json('Voici :\n{"acteurs": ["A"], "lieux": []}\nFin.') == {
        "acteurs": ["A"], "lieux": [],
    }


# ── La mesure : qui manque au document ───────────────────────────────────────

BRIEF = (
    "SOURCES WEB COLLECTÉES — 3 sources.\n"
    f"{ENTETE_ACTEURS} — chacun apparaît dans le document, avec ce que ses "
    "sources établissent : LexisNexis ; Thomson Reuters/Westlaw ; Lovdata Pro.\n"
    "PAYS ET ZONES QUE LE CLIENT NOMME — chacun est traité : France ; Suède.\n\n"
    "### AXE x [chapitres: tous] — q\n"
)


def test_la_mesure_nomme_les_acteurs_et_lieux_que_le_document_tait() -> None:
    sections = [(1, "Marché", "LexisNexis et Westlaw dominent en France.")]
    mesure = mesurer_les_elements_nommes(BRIEF, sections)
    assert mesure == {
        "acteurs_nommes": 3, "acteurs_absents": ["Lovdata Pro"],
        "lieux_nommes": 2, "lieux_absents": ["Suède"],
    }


def test_la_mesure_ne_juge_pas_un_dossier_sans_liste() -> None:
    """Règle 1 : pas de liste, pas de verdict — et surtout pas « zéro absent »."""
    assert mesurer_les_elements_nommes("SOURCES WEB COLLECTÉES.\n", []) is None


def test_la_mesure_transmet_ce_qu_elle_a_compte() -> None:
    """Écrit ne veut pas dire transmis : le champ existait, la route le taisait."""
    from generation.mesure import Mesure

    compte = {"acteurs_nommes": 1, "acteurs_absents": ["X"], "lieux_nommes": 0,
              "lieux_absents": []}
    assert Mesure(elements_nommes=compte).en_dict()["elements_nommes"] == compte
    assert Mesure().en_dict()["elements_nommes"] is None


# ── La fiche du besoin : une seule lecture de la demande ─────────────────────

DEMANDE = {
    **VARIABLES,
    "DEMANDES_SPECIFIQUES": (
        "Étude exploratoire, sans présumer des conclusions. "
        "Comparer les modèles de prix des acteurs nationaux."
    ),
}
LECTURE_COMPLETE = {
    **LECTURE,
    "nature": "lecture",
    "demandes": [
        "Comparer les modèles de prix des acteurs nationaux",
        "Chiffrer le lancement d'une offre en Belgique",
    ],
    "non_fourni": ["prix", "objectif chiffré", "un associé"],
}


def test_la_fiche_ne_garde_que_ce_que_la_demande_porte() -> None:
    """Une demande reformulée ou inventée tombe ; un manque hors liste aussi."""
    nommes = elements_nommes(DEMANDE, _Lecteur(LECTURE_COMPLETE))

    assert nommes is not None
    assert nommes.nature == "lecture"
    assert nommes.demandes == ("Comparer les modèles de prix des acteurs nationaux",)
    assert nommes.non_fourni == ("prix", "objectif chiffré")


def test_une_nature_inconnue_n_est_pas_devinee() -> None:
    nommes = elements_nommes(DEMANDE, _Lecteur({**LECTURE_COMPLETE, "nature": "mixte"}))

    assert nommes is not None and nommes.nature == ""


def test_la_fiche_est_en_tete_du_brief_de_chaque_chapitre() -> None:
    from generation.research import ENTETE_BESOIN, brief_pour_chapitre, lignes_nommees_du_brief

    resultat = collecter_la_recherche(
        DeliverableType.MARKET_STUDY, DEMANDE, client=_Lecteur(LECTURE_COMPLETE), pause_s=0
    )
    fiche = lignes_nommees_du_brief(resultat.brief)

    assert fiche.startswith(ENTETE_BESOIN)
    assert "LECTURE DE MARCHÉ" in fiche and "jamais « l'objectif »" in fiche
    assert "« Comparer les modèles de prix des acteurs nationaux »" in fiche
    assert "prix ; objectif chiffré" in fiche
    for numero in (1, 9, 17, 22):
        recu = brief_pour_chapitre(resultat.brief, numero, DeliverableType.MARKET_STUDY)
        assert fiche.splitlines()[1] in recu, numero


def test_un_extrait_de_source_n_est_pas_pris_pour_la_fiche() -> None:
    """Contre-épreuve : la fiche se lit dans l'en-tête, pas dans les sources."""
    from generation.research import ENTETE_NATURE, lignes_nommees_du_brief

    brief = (
        "SOURCES WEB COLLECTÉES — 1 source.\n\n"
        "### AXE x [chapitres: tous] — q\n"
        f"{ENTETE_NATURE} : un extrait qui commence comme la fiche.\n"
    )
    assert lignes_nommees_du_brief(brief) == ""


def test_chaque_relecteur_juge_sur_la_fiche() -> None:
    from generation.checks_blocs import _SYSTEM_PROMPT_CHECK

    assert "LA FICHE « BESOIN DU CLIENT »" in _SYSTEM_PROMPT_CHECK
    assert "Ne lui oppose pas une autre interpretation" in _SYSTEM_PROMPT_CHECK
