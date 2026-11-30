"""Aucune réserve de travail dans le livrable ; elles vont à la gérante.

Business plan GramGold `e24f20dd` (30/11/2026) : douze « à confirmer », dont
la plupart recopiés du brief où le porteur avait noté ses propres réserves.
La gérante : « un business plan est écrit par le porteur pour convaincre.
Aucune mention d'incertitude ni aucune note interne ne doit apparaître dans
le livrable. Les points à vérifier doivent sortir dans un fichier séparé. »
"""

from __future__ import annotations

import pytest

from generation.chapitres.typographie import reparer_texte
from generation.reserves import brief_sans_reserves, reserves_du_livrable

#: Recopié du brief réel (lignes du champ APPORT et du parcours du porteur).
_BRIEF = {
    "APPORT": (
        "Apport : environ 101 750 € (à confirmer avec l'avocate et "
        "l'expert-comptable ; environ 200 000 € évoqués). Prêt d'honneur de 20 000 €.\n"
        "Salaire du dirigeant (net annuel) : 0, 18 000, 24 000, 30 000, 36 000 "
        "(à trancher avec l'expert-comptable).\n"
        "Employés : stagiaire en année 1 (4 000 €), alternant à partir de l'année 2."
    ),
    "PARCOURS_PORTEUR": "Bijoutier-joaillier depuis 1999. Tranche d'âge : 40-50 ans (à confirmer).",
    "CA": 169625,
}


def test_le_brief_part_sans_les_reserves_du_porteur() -> None:
    net, reserves = brief_sans_reserves(_BRIEF)

    assert "à confirmer" not in net["APPORT"] and "évoqués" not in net["APPORT"]
    assert "à trancher" not in net["APPORT"]
    assert "200 000" not in net["APPORT"], "une piste évoquée n'est pas un fait"
    # Les valeurs, elles, restent : seule la réserve est retirée.
    assert "environ 101 750 €. Prêt d'honneur de 20 000 €." in net["APPORT"]
    assert "0, 18 000, 24 000, 30 000, 36 000." in net["APPORT"]
    assert "(4 000 €)" in net["APPORT"], "une parenthèse sans réserve reste"
    assert net["PARCOURS_PORTEUR"].endswith("40-50 ans.")
    assert net["CA"] == 169625
    # Rien n'est perdu : chaque réserve, avec sa ligne, va à la gérante.
    assert [r.champ for r in reserves] == ["APPORT", "APPORT", "PARCOURS_PORTEUR"]
    assert reserves[0].ligne.startswith("Apport : environ 101 750 €")


@pytest.mark.parametrize(
    ("avant", "apres"),
    [
        ("J'ai entre 40 et 50 ans, à confirmer précisément. Puis la suite.",
         "J'ai entre 40 et 50 ans. Puis la suite."),
        # Le fait de la parenthèse reste ; seule la réserve part.
        ("Tranche d'âge du porteur (40-50 ans, à confirmer)",
         "Tranche d'âge du porteur (40-50 ans)"),
        ("Un CA de 120 000 € (soit 10 000 € par mois, à confirmer).",
         "Un CA de 120 000 € (soit 10 000 € par mois)."),
        # Une incise fermée par une virgule rend la phrase à ce qui la suit.
        ("Le contrat, à valider avec la banque, prévoit un apport de 50 000 €.",
         "Le contrat prévoit un apport de 50 000 €."),
        ("Nous visons 4 000 conseillers, à confirmer avec le réseau, puis 5 000.",
         "Nous visons 4 000 conseillers puis 5 000."),
        ("Un salaire (à trancher avec l'expert-comptable) nul la première année.",
         "Un salaire nul la première année."),
        # Une note de REGISTRE recopiée au lecteur, sept fois sur GramGold.
        ("Nous visons 85 prescripteurs (décision posée au chapitre 4).",
         "Nous visons 85 prescripteurs."),
        ("Nous visons 85 prescripteurs, décision posée au chapitre 4 et reprise ici "
         "telle quelle. Les conseillers suivent.",
         "Nous visons 85 prescripteurs. Les conseillers suivent."),
    ],
)
def test_la_reserve_sans_ambiguite_se_retire_sans_reecrire(avant: str, apres: str) -> None:
    assert reparer_texte(avant) == apres


@pytest.mark.parametrize(
    "texte",
    [
        "Le risque évoqué plus haut reste faible.",
        "Les points à vérifier avant de signer un bail sont listés.",
        "Le chiffre d'affaires (hors taxes) atteint 169 625 €.",
        "Un salaire (net annuel) de 18 000 €.",
        "Le chapitre 9 présente le modèle économique.",
        # Une catégorie de l'affaire, pas une réserve du rédacteur.
        "Les commandes à confirmer par le client sont suivies chaque jour.",
        "Les questions à trancher par l'assemblée sont listées en annexe.",
    ],
)
def test_ce_qui_n_est_pas_une_reserve_ne_bouge_pas(texte: str) -> None:
    """Contre-épreuve : un mot voisin, un conseil au lecteur, une précision."""
    assert reserves_du_livrable(texte) == []
    assert "(" not in texte or "(" in reparer_texte(texte)


def test_ce_qui_ne_se_repare_pas_seul_est_cite_au_gate() -> None:
    texte = (
        "Notre marge est solide. Les coûts de frappe restent à confirmer par "
        "devis. Les données indisponibles sur ce marché limitent l'analyse."
    )
    assert reserves_du_livrable(texte) == [
        "Les coûts de frappe restent à confirmer par devis.",
        "Les données indisponibles sur ce marché limitent l'analyse.",
    ]


@pytest.mark.django_db
def test_le_gate_bloque_une_reserve_restee_dans_un_chapitre() -> None:
    from generation.gate import _check_reserves_de_travail

    class _Chapitre:
        chapter_number = 2
        content = "Je dirige le projet. Mon âge reste à confirmer."

    class _Qs:
        def filter(self, **_: object) -> list[_Chapitre]:
            return [_Chapitre()]

    class _Job:
        chapters = _Qs()

    echecs = _check_reserves_de_travail(_Job())  # type: ignore[arg-type]

    assert [e.check for e in echecs] == ["reserve_de_travail"]
    assert "Mon âge reste à confirmer." in echecs[0].detail


def test_le_brief_garde_ce_qui_suit_une_incise_et_les_mots_voisins() -> None:
    """Relecture du 30/11/2026 : l'incise courait jusqu'au point, et « piste »
    retirait une piste cyclable."""
    net, _ = brief_sans_reserves({
        "STOCK": "Stock : 200 g, à vérifier chaque mois, puis réassort de 500 g.",
        "LIEU": "Emplacement (près de la piste cyclable) : rue X.",
    })
    assert net["STOCK"] == "Stock : 200 g puis réassort de 500 g."
    assert net["LIEU"] == "Emplacement (près de la piste cyclable) : rue X."


def test_un_identifiant_ne_recoit_aucune_espace() -> None:
    """`donnees_ids` passe par `reparer_texte(prose=False)` : « lingot_1kg »
    ne doit pas devenir « lingot_1 kg », introuvable au rendu."""
    for identifiant in ("lingot_1kg", "prix_or_10g", "ca_2026_100000"):
        assert reparer_texte(identifiant, prose=False) == identifiant


@pytest.mark.django_db
def test_la_fiche_projet_n_est_pas_jugee() -> None:
    """Elle ne part jamais chez le client : une réserve y est à sa place
    (régénération GramGold `35104cfa`, bloquée à tort le 30/11/2026)."""
    from generation.gate import _check_reserves_de_travail

    class _Fiche:
        chapter_number = 0
        content = "Rémunération du dirigeant : à trancher avec l'expert-comptable."

    class _Qs:
        def filter(self, **_: object) -> list[_Fiche]:
            return [_Fiche()]

    class _Job:
        chapters = _Qs()

    assert _check_reserves_de_travail(_Job()) == []  # type: ignore[arg-type]

