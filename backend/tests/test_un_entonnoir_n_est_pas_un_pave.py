"""Une marche d'entonnoir a l'épaisseur de son texte, pas celle de l'image.

La hauteur de l'image était fixée à trois marches au moins : deux marches se
partageaient la place de trois. Dessiné le 17/12/2026, « marché accessible,
marché visé » sortait en pavé sombre de plus de 200 pixels sur toute la largeur
— le reproche qu'Evangéline faisait aux barres de l'étude `a6947890` (« des
gros pavés noirs »).

Les mesures se font sur les PIXELS de l'image rendue : c'est ce que le lecteur
voit, pas la constante qui l'a produite (règle 3).
"""
from __future__ import annotations

import io
from itertools import pairwise
from typing import Any

import matplotlib.image as mpimg
import numpy as np
import pytest

from generation.rendu_word.graphiques import LARGEUR_PX, rendre
from generation.rendu_word.palette import Palette, construire_palette

TITRE_LONG = (
    "De la taille du marché accessible en France au marché visé par un nouvel "
    "entrant sur ce segment en 2026"
)
MARCHES = ["Marché européen", "Marché français", "Marché total", "Accessible", "Visé"]


def _palette() -> Palette:
    return construire_palette(primaire="#3A142B", secondaire="#B88B4E")


def _image(noms: list[str], titre: str = "") -> Any:
    png = rendre(
        _palette(), "entonnoir",
        {
            "etapes": [(nom, 10.0 ** (len(noms) - rang)) for rang, nom in enumerate(noms)],
            "unite": " M€",
            "valeurs_affichees": ["1,5 M€"] * len(noms),
        },
        titre=titre,
    )
    return np.round(mpimg.imread(io.BytesIO(png))[..., :3] * 255).astype(int)


def _marches(image: Any) -> list[tuple[int, int]]:
    """(début, fin) de chaque marche, lus à 36 % de la largeur.

    Toutes les marches y passent (la plus étroite commence à 33 %), et les
    libellés courts de ces essais, centrés, n'y arrivent pas.
    """
    colonne = image[:, int(LARGEUR_PX * 0.36)]
    fond = image[1, 1]
    pleine = np.abs(colonne - fond).sum(axis=1) > 12
    # Une ligne de TITRE croise la colonne par des lettres de quelques pixels.
    bornes = np.flatnonzero(np.diff(np.concatenate([[0], pleine.astype(int), [0]])))
    segments = [(int(a), int(b)) for a, b in zip(bornes[::2], bornes[1::2], strict=True)]
    return [(a, b) for a, b in segments if b - a > 50]


@pytest.mark.parametrize("titre", ["", TITRE_LONG])
def test_deux_marches_ne_font_pas_deux_paves(titre: str) -> None:
    marches = _marches(_image(MARCHES[:2], titre))

    assert len(marches) == 2, marches
    for debut, fin in marches:
        assert fin - debut <= 110, f"marche de {fin - debut} pixels"


def test_l_epaisseur_ne_depend_pas_du_nombre_de_marches() -> None:
    epaisseurs = [
        fin - debut
        for nombre in (2, 3, 5)
        for debut, fin in _marches(_image(MARCHES[:nombre]))
    ]

    assert len(epaisseurs) == 2 + 3 + 5
    assert max(epaisseurs) - min(epaisseurs) <= 6, epaisseurs


def test_les_marches_se_suivent() -> None:
    """Un vide aussi haut que la marche défaisait l'entonnoir en barres éparses."""
    marches = _marches(_image(MARCHES))

    for (_, fin), (debut, _) in pairwise(marches):
        assert 0 < debut - fin <= 30, marches


def test_contre_epreuve_un_libelle_sur_trois_lignes_tient_dans_sa_marche() -> None:
    """Plus mince, jamais plus mince que son texte."""
    noms = ["Marché accessible", "Marché que le projet\npeut raisonnablement\natteindre seul"]
    image = _image(noms)
    debut, fin = _marches(image)[-1]
    # Le texte sombre, au centre de la marche claire.
    centre = image[:, int(LARGEUR_PX * 0.36):int(LARGEUR_PX * 0.64)]
    encre = np.flatnonzero((centre[debut:fin].sum(axis=2) < 200).any(axis=1)) + debut

    assert len(encre), "le libellé doit se voir"
    assert encre[0] - debut >= 8, "le texte touche le haut de la marche"
    assert fin - encre[-1] >= 8, "le texte touche le bas de la marche"


def test_contre_epreuve_le_titre_ne_mange_pas_les_marches() -> None:
    sans = [fin - debut for debut, fin in _marches(_image(MARCHES[:3]))]
    avec = [fin - debut for debut, fin in _marches(_image(MARCHES[:3], TITRE_LONG))]

    assert len(avec) == len(sans) == 3
    assert min(avec) >= 0.85 * min(sans), (sans, avec)


def test_contre_epreuve_la_derniere_marche_garde_sa_largeur() -> None:
    image = _image(MARCHES)
    debut, _fin = _marches(image)[-1]
    ligne = image[debut + 6]
    largeur = int((np.abs(ligne - image[1, 1]).sum(axis=1) > 12).sum())

    assert largeur >= 0.3 * LARGEUR_PX
