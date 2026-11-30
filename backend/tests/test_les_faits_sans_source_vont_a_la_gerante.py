"""Un nom ou une affirmation que le dossier ne contient pas se signale.

Business plan GramGold `e24f20dd` (30/11/2026), la gérante : « l'outil
invente des faits — c'est le plus grave pour un document envoyé à des
banques ». « Formaliser le rôle de Rony » (le porteur s'appelle Mikaël),
« Faisabilité confirmée » pour un fabricant seulement contacté, des
établissements bancaires « consultés ».
"""

from __future__ import annotations

from generation.faits_a_verifier import _plat, faits_a_verifier

#: Le dossier : ce que le porteur a écrit, et ce que les sources ont trouvé.
_CORPUS = _plat(
    "Mikaël, bijoutier-joaillier depuis 1999, porte le projet GramGold (SASU). "
    "Partenaires : Argor-Heraeus, fabrication des jetons, contacté ; Helveticor, "
    "coffre en Suisse ; Noxcod, portail ; Tracely, logiciel métier. "
    "Accompagnement : AssasLab (incubateur de l'Université Paris 2). "
    "Concurrent : Godot & Fils, gamme ÉpargnOr."
)


def _elements(texte: str) -> list[str]:
    return [f.element for f in faits_a_verifier(15, texte, _CORPUS)]


def test_une_personne_inventee_se_signale() -> None:
    texte = (
        "Risque : projet porté par une seule personne. Il faut formaliser le rôle "
        "de Rony et des prestataires clés."
    )
    assert _elements(texte) == ["Rony"]


def test_un_avancement_que_le_dossier_ne_dit_pas_se_signale() -> None:
    texte = (
        "Argor-Heraeus : faisabilité confirmée, devis attendu. "
        "Les établissements consultés financent rarement le stock."
    )
    assert _elements(texte) == ["faisabilité confirmée", "établissements consultés"]


def test_ce_que_le_dossier_dit_ne_se_signale_pas() -> None:
    """Contre-épreuve : le porteur, ses partenaires, un concurrent des sources,
    un mot en tête de phrase ou de cellule, un pays."""
    texte = (
        "Mikaël dirige GramGold. Nous travaillons avec Argor-Heraeus et Helveticor. "
        "Godot & Fils, avec sa gamme ÉpargnOr, est le plus proche. "
        "Chaque jeton est gardé en Suisse. Répartition | Objectifs | Statut. "
        "L'affineur livre au coffre. Les Français aiment l'or."
    )
    assert _elements(texte) == []
