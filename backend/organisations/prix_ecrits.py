"""Les prix, écrits DANS la page avant qu'elle parte.

## Pourquoi

Les pages publiques sont écrites à la construction du front, sans interroger
le serveur : un montant figé là serait faux au premier changement de tarif.
Elles portaient donc, à la place de chaque prix, « Tarif en cours de
chargement… ». Mesuré le 17/12/2026 : dix fois sur l'accueil, zéro montant.
Un robot, un aperçu de lien, un assistant qui lit la page ne voyaient JAMAIS
de prix ; une personne à connexion lente lisait la phrase le temps que
l'application arrive, et indéfiniment si elle n'arrivait pas.

## Comment

nginx assemble la page au moment de l'envoyer (« SSI », `frontend/nginx.conf`).
Il demande ICI les prix, lus en base, et les pose aux emplacements que le
pré-rendu a marqués (`frontend/scripts/prerendre.mjs`, `data-ecrit`).

La réponse porte deux choses :

  - une VARIABLE par emplacement (`livrable_type_market_study` → « 149 € ») ;
  - les catalogues complets dans un bloc JSON, que l'application lit pour
    s'ouvrir avec ses prix (`frontend/src/public/catalogueEcrit.ts`).

Les catalogues sont ceux des routes publiques, par les MÊMES fonctions : le
prix écrit dans la page et le prix affiché par l'application ne peuvent pas
diverger (règle 5).

## Si cette route ne répond pas

nginx n'écrit rien, la phrase d'attente reste, et l'application demande les
prix comme avant. Une panne de l'API ne ferme pas le site.
"""
from __future__ import annotations

import json
import re
from collections.abc import Callable
from typing import Any

from django.http import HttpRequest, HttpResponse
from django.views.decorators.http import require_safe

from . import vues_boutique, vues_formations, vues_publiques

#: Ce qu'un emplacement dit quand l'offre n'est pas en vente. La même phrase
#: que `contenuSite.TARIFS.absent` : `test_prix_ecrits` compare les deux.
ABSENT = "Indisponible pour le moment"

#: L'identifiant du bloc JSON, lu par `frontend/src/public/catalogueEcrit.ts`.
#: Le même test les compare.
ID_DU_BLOC = "catalogues-ecrits"

#: Une énumération (`boutique_liste`) s'arrête au-delà. nginx refuse une
#: valeur plus longue que `ssi_value_length`, en OCTETS — et la page perdrait
#: alors TOUS ses prix. On compte donc en octets : « € » en pèse trois.
LONGUEUR_MAX = 6000


def euros(cents: int) -> str:
    """« 149 € », « 64,50 € », « 1 490 € » — au caractère près ce qu'écrit
    `donnees.euros` dans le navigateur (`Intl`, fr-FR) : une espace fine
    insécable sépare les milliers, une insécable précède le signe. Écrits
    autrement, les prix changeraient de largeur à l'ouverture de la page."""
    entier, centimes = divmod(cents, 100)
    montant = f"{entier:,}".replace(",", chr(0x202F))
    if centimes:
        montant += f",{centimes:02d}"
    return f"{montant}{chr(0xA0)}€"


def _montant(cents: int, devise: str) -> str:
    if devise.upper() in ("", "EUR"):
        return euros(cents)
    return euros(cents).replace("€", devise.upper())


def _lisibles(montants: list[int]) -> list[int]:
    """Une offre à zéro (brouillon, saisie incomplète) n'a pas de prix."""
    return [m for m in montants if m > 0]


# La MENTION part avec le montant. L'application l'écrit à côté du prix, dans un
# élément qui n'existe pas tant que le prix est attendu : sans elle, une
# personne sans JavaScript ou un assistant lisait « Formule pour les structures,
# 433 € », un abonnement pris pour un achat (relecture du 17/12/2026).


def _plancher(montants: list[int], mention: str) -> str:
    lisibles = _lisibles(montants)
    return f"dès {euros(min(lisibles))} {mention}" if lisibles else ABSENT


def _fourchette(montants: list[int], mention: str) -> str:
    lisibles = _lisibles(montants)
    if not lisibles:
        return ABSENT
    bas, haut = min(lisibles), max(lisibles)
    etendue = euros(bas) if bas == haut else f"de {euros(bas)} à {euros(haut)}"
    return f"{etendue} {mention}"


def _liste(lignes: list[str]) -> str:
    """Les lignes, séparées par un point médian, tant qu'elles tiennent."""
    texte = ""
    for ligne in lignes:
        suite = f"{texte} · {ligne}" if texte else ligne
        if len(suite.encode()) > LONGUEUR_MAX:
            break
        texte = suite
    return texte or ABSENT


# ── Les variables de chaque catalogue ───────────────────────────────────────


def _variables_des_livrables(livrables: list[dict[str, Any]]) -> dict[str, str]:
    montants = [livrable["prix_cents"] for livrable in livrables]
    variables = {
        "livrables_plancher": _plancher(montants, "TTC"),
        "livrables_fourchette": _fourchette(montants, "TTC"),
        "livrables_liste": _liste(
            [f"{x['libelle']} : {euros(x['prix_cents'])} TTC" for x in livrables]
        ),
    }
    for livrable in livrables:
        prix = f"{euros(livrable['prix_cents'])} TTC"
        variables[f"livrable_slug_{livrable['slug']}"] = prix
        # Deux offres d'un même type : la première, comme `find` dans
        # `Accueil.prixDuLivrable`.
        variables.setdefault(f"livrable_type_{livrable['type']}", prix)
    return variables


def _variables_des_formules(formules: list[dict[str, Any]]) -> dict[str, str]:
    vendables = [f for f in formules if f["prix_mensuel_cents"] > 0]
    variables = {
        "formules_plancher": _plancher([f["prix_mensuel_cents"] for f in vendables], "par mois"),
        "formules_cout": _fourchette(
            [f["cout_par_livrable_cents"] for f in vendables], "par livrable"
        ),
        "formules_liste": _liste(
            [f"{f['libelle']} : {euros(f['prix_mensuel_cents'])} par mois" for f in vendables]
        ),
    }
    for formule in vendables:
        variables[f"formule_{formule['code']}"] = (
            f"{euros(formule['prix_mensuel_cents'])} par mois"
        )
    return variables


def _variables_de_la_boutique(boutique: dict[str, Any]) -> dict[str, str]:
    produits = boutique["produits"]
    return {
        "boutique_plancher": _plancher([p["prix_cents"] for p in produits], "TTC"),
        "boutique_liste": _liste(
            [f"{p['titre']} : {_montant(p['prix_cents'], p['devise'])}" for p in produits]
        ),
    }


def _variables_des_formations(formations: list[dict[str, Any]]) -> dict[str, str]:
    # Les conditions de `contenuFormations.formationEnLigne`.
    return {
        f"formation_{f['slug']}": f"{euros(f['prix_cents'])} TTC"
        for f in formations
        if f["prix_cents"] > 0 and f["devise"] == "EUR"
    }


#: Un catalogue : ce qui le lit, et ce qui en tire les variables.
_CATALOGUES: dict[str, tuple[Callable[[], Any], Callable[[Any], dict[str, str]]]] = {
    "livrables": (vues_publiques.catalogue_des_livrables, _variables_des_livrables),
    "formules": (vues_publiques.catalogue_des_formules, _variables_des_formules),
    "boutique": (vues_boutique.catalogue_en_vente, _variables_de_la_boutique),
    "formations": (vues_formations.catalogue_en_ligne, _variables_des_formations),
}


# ── Écrire pour nginx ───────────────────────────────────────────────────────


def _nom(cle: str) -> str:
    """Le nom d'une variable. nginx n'admet que lettres, chiffres et `_` dans
    une condition : un identifiant à tirets y serait coupé au premier. Le
    pré-rendu fait la même conversion (`prerendre.mjs`)."""
    return re.sub(r"[^a-z0-9_]", "_", cle.lower())


def _valeur(texte: str) -> str:
    """Un texte qui ne peut pas sortir de la valeur où nginx le lit.

    Les libellés viennent de la base. Un guillemet fermerait la valeur, un
    `$` y appellerait une variable de nginx, une barre oblique inverse
    échapperait la suite. Les chevrons sont encodés par nginx à l'écriture
    (`echo`) ; les retirer ici évite de ne tenir qu'à ce réglage. Aucun n'a sa
    place dans un prix.

    Chaque remplaçant pèse UN octet : la longueur comptée par `_liste` ne peut
    pas grandir ici.
    """
    for interdit, remplacant in (("\\", " "), ('"', "'"), ("$", " "), ("<", " "), (">", " ")):
        texte = texte.replace(interdit, remplacant)
    return "".join(
        c if c.isprintable() or c in (chr(0xA0), chr(0x202F)) else " " for c in texte
    )


def _json_pour_script(donnees: Any) -> str:
    """Du JSON qui ne peut ni refermer sa balise, ni ouvrir une commande
    d'assemblage (`<!--#`) : aucun chevron n'y figure."""
    return (
        json.dumps(donnees, ensure_ascii=False)
        .replace("<", "\\u003c")
        .replace(">", "\\u003e")
        .replace("&", "\\u0026")
    )


def composer(noms: list[str]) -> str:
    """Le fragment pour les catalogues demandés."""
    catalogues: dict[str, Any] = {}
    variables: dict[str, str] = {}
    for nom in noms:
        lire, en_variables = _CATALOGUES[nom]
        catalogues[nom] = lire()
        variables.update(en_variables(catalogues[nom]))
    poses = "".join(
        f'<!--# set var="{_nom(nom)}" value="{_valeur(valeur)}" -->'
        for nom, valeur in variables.items()
    )
    # Un emplacement dont l'offre n'est PAS dans ces variables n'est ni en
    # attente ni en panne : le serveur a répondu, elle n'est pas en vente. La
    # page écrit alors `lu_<catalogue>` au lieu de la phrase d'attente.
    lus = "".join(f'<!--# set var="lu_{nom}" value="{ABSENT}" -->' for nom in noms)
    return (
        f"{lus}{poses}"
        f'<script type="application/json" id="{ID_DU_BLOC}">'
        f"{_json_pour_script(catalogues)}</script>"
    )


@require_safe
def prix_ecrits(request: HttpRequest) -> HttpResponse:
    """Le fragment qu'nginx insère (`?c=livrables,formules`).

    Rien de confidentiel : ce sont les catalogues des routes publiques.
    """
    demandes = [nom for nom in request.GET.get("c", "").split(",") if nom]
    inconnus = [nom for nom in demandes if nom not in _CATALOGUES]
    if not demandes or inconnus:
        return HttpResponse("Catalogue inconnu.", status=400, content_type="text/plain")
    return HttpResponse(
        composer(sorted(set(demandes))), content_type="text/html; charset=utf-8"
    )
