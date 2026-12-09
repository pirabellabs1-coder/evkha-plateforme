"""Le nom et l'adresse de facturation qu'un paiement Stripe porte.

Une session Checkout les rend sous `customer_details` (nom, adresse — Stripe
les demande, `billing_address_collection`) ; une facture d'abonnement sous
`customer_name` / `customer_address`. Une seule lecture, pour les quatre
chemins de paiement. Fonction pure : ce qui manque reste vide.
"""
from __future__ import annotations

from typing import Any


def client_depuis_stripe(objet: dict[str, Any]) -> dict[str, str]:
    if not isinstance(objet, dict):
        return {}
    details = objet.get("customer_details") or {}
    if not isinstance(details, dict):
        details = {}
    adresse = details.get("address") or objet.get("customer_address") or {}
    if not isinstance(adresse, dict):
        adresse = {}
    nom = str(details.get("name") or objet.get("customer_name") or "").strip()
    lignes = [
        str(adresse.get(cle) or "").strip() for cle in ("line1", "line2")
    ]
    ville = " ".join(
        x for x in (str(adresse.get("postal_code") or "").strip(),
                    str(adresse.get("city") or "").strip()) if x
    )
    resultat = {
        "nom": nom[:200],
        "adresse": "\n".join(x for x in [*lignes, ville] if x)[:500],
        "pays": str(adresse.get("country") or "").strip().upper()[:2],
    }
    return {cle: valeur for cle, valeur in resultat.items() if valeur}
