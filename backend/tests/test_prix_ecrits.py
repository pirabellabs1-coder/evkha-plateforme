"""Les prix sont dans la page AVANT que l'application démarre (`prix_ecrits`).

Mesuré le 17/12/2026 sur la production, sans exécuter de JavaScript : l'accueil
portait dix fois « Tarif en cours de chargement… » et aucun montant. Les robots
ne voyaient jamais de prix, et un visiteur à connexion lente lisait la phrase.

Ce fichier verrouille :

1. le prix écrit est celui de la base, et change avec elle ;
2. les catalogues du bloc JSON sont, au champ près, ceux des routes publiques ;
3. une offre absente se dit indisponible, jamais à zéro euro ;
4. rien de ce que la gérante saisit ne peut sortir d'une commande de nginx ;
5. ce que ce module partage avec le front est tenu d'accord avec lui.

L'assemblage par nginx a été joué le 17/12/2026 avec l'image de production
(`nginx:stable-alpine`) sur les pages construites ; ici, on en vérifie les deux
moitiés et leur accord.
"""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import pytest
from django.core.management import call_command
from django.test import Client

from catalog.models import Offer
from organisations import prix_ecrits
from tests.test_boutique import produit_en_ligne

pytestmark = pytest.mark.django_db

FRONT = Path(__file__).resolve().parents[2] / "frontend"
INSECABLE = chr(0xA0)
FINE = chr(0x202F)
TOUS = "livrables,formules,boutique,formations"


def _lire(*chemin: str) -> str:
    return FRONT.joinpath(*chemin).read_text(encoding="utf-8")


def _fragment(catalogues: str = TOUS) -> str:
    reponse = Client().get("/api/public/prix-ecrits/", {"c": catalogues})
    assert reponse.status_code == 200
    return reponse.content.decode()


def _variables(fragment: str) -> dict[str, str]:
    """Ce que nginx retiendrait : une valeur s'arrête au premier guillemet."""
    return dict(re.findall(r'<!--# set var="([a-z0-9_]+)" value="([^"]*)" -->', fragment))


def _bloc(fragment: str) -> dict[str, Any]:
    trouve = re.search(
        r'<script type="application/json" id="catalogues-ecrits">(.*?)</script>', fragment, re.S
    )
    assert trouve, "bloc JSON absent"
    charge: dict[str, Any] = json.loads(trouve.group(1))
    return charge


@pytest.fixture
def _etude(db: object) -> Offer:
    offre, _ = Offer.objects.update_or_create(
        slug="etude-marche",
        defaults={
            "name": "Étude de marché",
            "deliverable_type": "market_study",
            "prix_unitaire_cents": 15100,
            "is_active": True,
        },
    )
    return offre


def test_le_prix_ecrit_est_celui_de_la_base_et_change_avec_elle(_etude: Offer) -> None:
    variables = _variables(_fragment("livrables"))
    assert variables["livrable_type_market_study"] == f"151{INSECABLE}€ TTC"
    assert variables["livrable_slug_etude_marche"] == f"151{INSECABLE}€ TTC"

    Offer.objects.filter(pk=_etude.pk).update(prix_unitaire_cents=149050)

    variables = _variables(_fragment("livrables"))
    assert variables["livrable_type_market_study"] == f"1{FINE}490,50{INSECABLE}€ TTC"


def test_le_bloc_porte_les_catalogues_des_routes_publiques(_etude: Offer) -> None:
    call_command("seed_formules", "--forcer", verbosity=0)
    produit_en_ligne()
    bloc = _bloc(_fragment())

    for nom in ("livrables", "formules", "formations"):
        assert bloc[nom] == Client().get(f"/api/public/{nom}/").json()[nom]
    assert bloc["boutique"] == Client().get("/api/public/boutique/").json()
    assert bloc["livrables"] and bloc["formules"] and bloc["boutique"]["produits"]


def test_un_abonnement_ne_se_lit_jamais_comme_un_prix_unique(_etude: Offer) -> None:
    """Sans JavaScript, l'emplacement est tout ce que le lecteur a."""
    call_command("seed_formules", "--forcer", verbosity=0)
    produit_en_ligne()
    variables = _variables(_fragment())
    chiffrees = {
        nom: valeur
        for nom, valeur in variables.items()
        if "€" in valeur and not nom.endswith("_liste")
    }

    assert {"formules_plancher", "formule_structure", "boutique_plancher"} <= set(chiffrees)
    for nom, valeur in chiffrees.items():
        if nom == "formules_cout":
            attendu = "par livrable"
        else:
            attendu = "par mois" if nom.startswith("formule") else "TTC"
        assert valeur.endswith(f"€ {attendu}"), (nom, valeur)


def test_une_offre_absente_se_dit_indisponible_jamais_a_zero(_etude: Offer) -> None:
    Offer.objects.update(prix_unitaire_cents=0)
    fragment = _fragment("livrables")
    variables = _variables(fragment)

    assert variables["livrables_plancher"] == prix_ecrits.ABSENT
    assert variables["livrables_fourchette"] == prix_ecrits.ABSENT
    assert variables["lu_livrables"] == prix_ecrits.ABSENT
    assert "livrable_type_market_study" not in variables
    assert "€" not in fragment


def test_contre_epreuve_seuls_les_catalogues_demandes_partent(_etude: Offer) -> None:
    fragment = _fragment("livrables")
    assert set(_bloc(fragment)) == {"livrables"}
    assert "lu_formules" not in _variables(fragment)


@pytest.mark.parametrize("demande", ["", "clients", "livrables,clients", "../livrables"])
def test_un_catalogue_inconnu_est_refuse(demande: str) -> None:
    assert Client().get("/api/public/prix-ecrits/", {"c": demande}).status_code == 400


def test_un_titre_saisi_ne_sort_pas_de_sa_commande() -> None:
    piege = 'Étude "x" --><!--# include virtual="/api/dashboard/" --></script>$uri \\ <b>'
    produit_en_ligne(titre=piege)
    fragment = _fragment("boutique")

    # Une commande ne commence que là où NOUS l'écrivons.
    commandes = re.findall(r"<!--#\s*(\w+)", re.sub(r'value="[^"]*"', "", fragment))
    assert set(commandes) == {"set"}
    assert fragment.count("</script>") == 1
    valeur = _variables(fragment)["boutique_liste"]
    assert not set(valeur) & set('$\\<>"')
    # Contre-épreuve : l'application, elle, reçoit le titre tel que saisi.
    assert _bloc(fragment)["boutique"]["produits"][0]["titre"] == piege


def test_une_longue_liste_tient_dans_ce_que_nginx_accepte() -> None:
    """Au-delà de `ssi_value_length`, nginx rejette la commande."""
    lignes = [f"€€€€ {n} : 89 €" for n in range(2000)]
    limite = re.findall(r"ssi_value_length (\d+)k;", _lire("nginx.conf"))

    assert len(limite) == 3 and len(set(limite)) == 1, limite
    valeur = prix_ecrits._valeur(prix_ecrits._liste(lignes))
    assert 1000 < len(valeur.encode()) < int(limite[0]) * 1024


# ── L'accord avec le front ──────────────────────────────────────────────────


def test_les_constantes_partagees_sont_les_memes() -> None:
    assert f'absent: "{prix_ecrits.ABSENT}"' in _lire("src", "public", "contenuSite.ts")
    assert f'ID_DU_BLOC = "{prix_ecrits.ID_DU_BLOC}"' in _lire(
        "src", "public", "catalogueEcrit.ts"
    )
    catalogues = re.search(r"const CATALOGUES = (\[[^\]]*\]);", _lire("scripts", "prerendre.mjs"))
    assert catalogues
    assert set(json.loads(catalogues.group(1))) == set(prix_ecrits._CATALOGUES)


def test_chaque_emplacement_fixe_des_pages_recoit_une_valeur(_etude: Offer) -> None:
    """Un emplacement que le serveur ne connaît pas dirait « indisponible »
    pour une offre en vente."""
    call_command("seed_formules", "--forcer", verbosity=0)
    produit_en_ligne()
    variables = _variables(_fragment())

    cles: set[str] = set()
    for page in ("Accueil", "NosEtudes", "Partenaires", "Formations", "Boutique"):
        source = _lire("src", "public", f"{page}.tsx")
        cles |= set(re.findall(r'ecrit\(\s*"([a-z_]+)"', source))
        cles |= set(re.findall(r'return "((?:boutique|livrables|formules)_[a-z]+)";', source))

    assert len(cles) >= 7, cles
    assert not {cle for cle in cles if variables.get(cle, prix_ecrits.ABSENT) == prix_ecrits.ABSENT}
    # La formule nommée de l'accueil, par son code.
    code = re.search(r'codeFormule: "([a-z_-]+)"', _lire("src", "public", "contenuAccueil.ts"))
    assert code
    assert f"formule_{prix_ecrits._nom(code.group(1))}" in variables


def test_nginx_assemble_les_pages_publiques_et_survit_a_une_panne() -> None:
    nginx = _lire("nginx.conf").replace("\r\n", "\n")

    def bloc(entete: str) -> str:
        debut = nginx.index(f"    location {entete} {{\n")
        return nginx[debut : nginx.index("\n    }\n", debut)]

    for entete in ("/", "= /", "= /_prix-ecrits"):
        assert "ssi on;" in bloc(entete), entete
    prix = bloc("= /_prix-ecrits")
    assert "/api/public/prix-ecrits/;" in prix
    assert "internal;" in prix
    # Une page d'erreur ne doit jamais être écrite au milieu de l'en-tête.
    assert re.search(r"error_page [\d ]*502[\d ]*504 =200 @sans-prix;", prix)
    assert re.search(r"proxy_read_timeout [1-3]s;", prix)
    # Un prix d'avant ne sert qu'en cas de panne, et un visiteur ne contourne
    # pas la réserve en variant ses en-têtes.
    assert "updating" not in re.sub(r"#.*", "", prix)
    assert "background_update" not in prix
    assert "proxy_ignore_headers Vary;" in prix
    # Les écrans connectés ne passent pas par l'assemblage.
    assert nginx.count("ssi on;") == 3
