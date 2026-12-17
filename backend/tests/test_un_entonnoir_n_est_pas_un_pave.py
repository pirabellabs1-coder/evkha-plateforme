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


# ── Une marche ne paie pas le libellé de sa voisine (relecture du 17/12/2026) ─


def _image_de(etapes: list[tuple[str, str]]) -> Any:
    png = rendre(
        _palette(), "entonnoir",
        {
            "etapes": [(nom, 10.0 ** (len(etapes) - k)) for k, (nom, _) in enumerate(etapes)],
            "valeurs_affichees": [montant for _, montant in etapes],
        },
    )
    return np.round(mpimg.imread(io.BytesIO(png))[..., :3] * 255).astype(int)


def test_un_long_libelle_n_epaissit_que_sa_marche() -> None:
    """Deux marches d'une ligne passaient de 87 à 314 pixels quand la troisième
    en comptait sept."""
    long = "\n".join(["Part que le porteur du projet peut"] * 7)
    image = _image_de([("Marché national", "4 Md€"), ("Accessible", "90 M€"), (long, "1 M€")])
    marches = _marches(image)
    epaisseurs = [fin - debut for debut, fin in marches]

    assert max(epaisseurs[:2]) <= 110, epaisseurs
    assert epaisseurs[-1] > 2 * epaisseurs[0], epaisseurs


@pytest.mark.parametrize(
    ("nom", "montant"),
    [
        ("Accompagnement-socioprofessionnel-personnalisé-intergénérationnel", "1 234,57 Md€"),
        ("Anticonstitutionnellementanticonstitutionnellementanticonstitutionnellement", "9 M€"),
        ("MMMMMMMMMMM MMMMMMMMMMMMMMMM MMMMM", "1 234 567 clients"),
        ("Marché atteignable par le projet", "1 234 567 890 clients par an"),
    ],
)
def test_le_texte_reste_dans_la_derniere_marche(nom: str, montant: str) -> None:
    """Le montant s'ajoutait à la dernière ligne sans être compté : le texte
    sortait de la marche la plus étroite, sur le fond de la page."""
    image = _image_de([("Marché national", "4 Md€"), ("Accessible", "90 M€"), (nom, montant)])
    fond = image[1, 1]
    # Les deux dernières bandes de l'image : tout ce qui n'est pas le fond,
    # hors de la marche, est de l'encre qui déborde. La marche est un bloc
    # plein : sa largeur se lit sur sa première ligne de pixels.
    pleine = np.abs(image - fond).sum(axis=2) > 12
    derniere_ligne = np.flatnonzero(pleine.any(axis=1))[-1]
    bloc = np.flatnonzero(pleine[derniere_ligne - 3])
    gauche, droite = bloc[0], bloc[-1]
    haut = derniere_ligne
    while haut > 0 and pleine[haut, gauche + 4]:
        haut -= 1
    marche = pleine[haut + 2 : derniere_ligne - 1]

    assert droite - gauche < 0.4 * LARGEUR_PX, "ce n'est pas la dernière marche"
    assert not marche[:, : gauche - 1].any(), "le texte déborde à gauche"
    assert not marche[:, droite + 2 :].any(), "le texte déborde à droite"


def test_les_dollars_restent_des_dollars(monkeypatch: pytest.MonkeyPatch) -> None:
    """Deux `$` ouvrent la notation mathématique : ils disparaissaient."""
    from matplotlib.axes import Axes

    dessines: list[Any] = []
    original = Axes.text

    def espion(self: Any, *args: Any, **kwargs: Any) -> Any:
        dessines.append(original(self, *args, **kwargs))
        return dessines[-1]

    monkeypatch.setattr(Axes, "text", espion)
    _image_de([("Marché $ mondial", "4 Md$"), ("", "90 M$")])

    textes = [texte for texte in dessines if "$" in texte.get_text()]
    assert len(textes) >= 2
    assert not any(texte.get_parse_math() for texte in textes)
    # Une marche sans nom ne garde que son montant, sans point médian orphelin.
    assert dessines[-1].get_text().startswith("90")


def test_contre_epreuve_un_montant_ne_se_coupe_pas() -> None:
    from generation.rendu_word.graphiques import _plier_a_la_largeur

    insecable = chr(0xA0)
    montant = f"·{insecable}1{insecable}234{insecable}567{insecable}€"
    lignes = _plier_a_la_largeur(f"Marché atteignable {montant}", 20, lambda t: float(len(t)))

    assert lignes == ["Marché atteignable", montant]


def test_contre_epreuve_rien_ne_se_perd_en_pliant() -> None:
    from generation.rendu_word.graphiques import _plier_a_la_largeur

    texte = "Un mot-composé-vraiment-interminable puis anticonstitutionnellement et la fin"
    for largeur in (3, 8, 15, 40, 200):
        lignes = _plier_a_la_largeur(texte, largeur, lambda t: float(len(t)))
        assert "".join(lignes).replace(" ", "") == texte.replace(" ", "")
        assert max(map(len, lignes)) <= largeur
