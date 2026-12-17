"""Émettre une facture, la rendre en PDF, la remettre au client.

Point d'entrée : `emettre(encaissement)`. Appelé après chaque encaissement
(`facturation.signaux`) et à la main depuis l'administration pour un paiement
antérieur à l'activation. Idempotent : un encaissement a au plus une facture.

## Ce que l'émission refuse, et pourquoi (relecture du 09/12/2026)

- Facturation inactive : les réglages ne sont pas validés.
- Vente non identifiée : deviner la catégorie, c'est deviner la TVA — une
  formation inconnue aurait été facturée au régime des études.
- Client établi hors de France facturé avec TVA française : une prestation à
  un professionnel étranger relève d'un autre régime (art. 259 du CGI). On
  n'émet pas d'office ; la gérante décide (`forcer`).
"""
from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from django.core import signing
from django.db import transaction
from django.urls import reverse
from django.utils import timezone
from django.utils.html import escape

from organisations.models import Encaissement

from .models import (
    MENTIONS_TVA,
    TAUX_TVA_PB,
    CompteurFactures,
    Facture,
    RegimeTva,
    ReglagesFacturation,
)

_log = logging.getLogger(__name__)

_MODELE = (Path(__file__).parent / "modele_facture.html").read_text(encoding="utf-8")


class FacturationInactive(RuntimeError):
    """Les réglages ne sont pas validés : aucune facture n'est émise."""


class EmissionRefusee(RuntimeError):
    """Une facture qu'on ne doit pas émettre d'office. `code` dit pourquoi."""

    def __init__(self, message: str, code: str) -> None:
        super().__init__(message)
        self.code = code


def reglages() -> ReglagesFacturation:
    existant = ReglagesFacturation.objects.order_by("created_at").first()
    return existant or ReglagesFacturation.objects.create()


_SIRET = re.compile(r"\d{14}")
_TVA_FR = re.compile(r"FR[0-9A-Z]{2}\d{9}")
_EMAIL = re.compile(r"[^@\s]+@[^@\s]+\.[^@\s]+")


def manques(r: ReglagesFacturation) -> list[str]:
    """Ce qui empêche d'activer la facturation. Vide : on peut activer."""
    absents = []
    for champ, nom in (
        ("raison_sociale", "la raison sociale"),
        ("adresse", "l'adresse"),
    ):
        if not str(getattr(r, champ) or "").strip():
            absents.append(nom)
    if not _SIRET.fullmatch(re.sub(r"\s", "", r.siret or "")):
        absents.append("un SIRET de 14 chiffres")
    if not _EMAIL.fullmatch((r.email or "").strip()):
        absents.append("une adresse e-mail valable")
    if not r.regime_etudes:
        absents.append("le régime de TVA des études et abonnements")
    if not r.regime_formations:
        absents.append("le régime de TVA des formations")
    tva = re.sub(r"\s", "", r.numero_tva or "").upper()
    if RegimeTva.TVA_20 in (r.regime_etudes, r.regime_formations) and not _TVA_FR.fullmatch(tva):
        absents.append("un numéro de TVA intracommunautaire (FR + 11 caractères)")
    return absents


# --- Ce qui a été vendu -----------------------------------------------------


@dataclass(frozen=True)
class Vente:
    designation: str
    est_une_formation: bool


def ce_qui_a_ete_vendu(encaissement: Encaissement) -> Vente | None:
    """Lu par ce que l'encaissement désigne. None : vente non identifiée.

    La formation est reconnue par son ACHAT (même référence de paiement)
    avant son slug : une formation renommée ou retirée reste une formation."""
    from catalog.models import AchatFormation, Formation, Offer, ProduitBoutique  # noqa: PLC0415
    from organisations.models import Formule  # noqa: PLC0415

    code = encaissement.formule_code
    achat = (
        AchatFormation.objects.filter(reference_paiement=encaissement.reference_facture)
        .select_related("formation")
        .first()
    )
    if achat is not None:
        return Vente(f"Formation — {achat.formation.titre}", True)
    if code.startswith("credits:"):
        quantite = code.split(":", 1)[1]
        return Vente(f"Crédits supplémentaires EVKHA × {quantite}", False)
    if encaissement.reference_abonnement or Formule.objects.filter(code=code).exists():
        formule = Formule.objects.filter(code=code).first()
        return Vente(f"Abonnement EVKHA — formule {formule.libelle if formule else code}", False)
    if formation := Formation.objects.filter(slug=code).first():
        return Vente(f"Formation — {formation.titre}", True)
    if produit := ProduitBoutique.objects.filter(slug=code).first():
        return Vente(f"Étude — {produit.titre}", False)
    if offre := Offer.objects.filter(slug=code).first():
        return Vente(f"Étude sur mesure — {offre.name}", False)
    return None


def ventiler(ttc_cents: int, taux_pb: int) -> tuple[int, int]:
    """(HT, TVA) d'un montant TTC, en entiers : HT + TVA = TTC au centime."""
    if taux_pb <= 0:
        return ttc_cents, 0
    diviseur = 10000 + taux_pb
    ht = (ttc_cents * 10000 + diviseur // 2) // diviseur
    return ht, ttc_cents - ht


def _numero(annee: int) -> str:
    compteur, _ = CompteurFactures.objects.select_for_update().get_or_create(annee=annee)
    compteur.dernier += 1
    compteur.save(update_fields=["dernier"])
    return f"F-{annee}-{compteur.dernier:05d}"


def _client(encaissement: Encaissement) -> dict[str, str]:
    """Le nom et l'adresse saisis au paiement, l'organisation à défaut."""
    organisation = encaissement.organisation
    saisi = encaissement.client_facturation or {}
    contact = getattr(organisation, "contact", None)
    return {
        "nom": str(saisi.get("nom") or organisation.raison_sociale),
        "adresse": str(saisi.get("adresse") or ""),
        "pays": str(saisi.get("pays") or ""),
        "email": str(getattr(contact, "email", "") or ""),
    }


# --- Émettre ----------------------------------------------------------------


def emettre(encaissement: Encaissement, *, forcer: bool = False) -> Facture:
    """La facture de cet encaissement : celle qui existe, ou une nouvelle.

    Lève `FacturationInactive` (réglages non validés) ou `EmissionRefusee`
    (vente non identifiée, client hors de France sans `forcer`)."""
    existante = Facture.objects.filter(encaissement=encaissement).first()
    if existante is not None:
        return existante
    r = reglages()
    if not r.active or manques(r):
        msg = "La facturation n'est pas activée : réglages à valider dans l'administration."
        raise FacturationInactive(msg)
    vente = ce_qui_a_ete_vendu(encaissement)
    if vente is None:
        msg = (
            f"Vente non identifiée (« {encaissement.formule_code} ») : la catégorie, donc la "
            "TVA, ne peut pas être déduite. Facture à établir à la main."
        )
        raise EmissionRefusee(msg, "vente_inconnue")
    regime = r.regime_formations if vente.est_une_formation else r.regime_etudes
    client = _client(encaissement)
    if client["pays"] and client["pays"] != "FR" and regime == RegimeTva.TVA_20 and not forcer:
        msg = (
            f"Client établi hors de France ({client['pays']}) : la TVA française ne "
            "s'applique pas forcément (art. 259 du CGI). Vérifiez avant d'émettre."
        )
        raise EmissionRefusee(msg, "client_hors_france")
    taux = TAUX_TVA_PB[regime]
    ht, tva = ventiler(encaissement.montant_cents, taux)
    with transaction.atomic():
        # Relu sous verrou : deux émissions simultanées du même paiement n'en
        # font qu'une, et la seconde ne consomme pas de numéro.
        Encaissement.objects.select_for_update().get(pk=encaissement.pk)
        existante = Facture.objects.filter(encaissement=encaissement).first()
        if existante is not None:
            return existante
        maintenant = timezone.now()
        numero = _numero(timezone.localtime(maintenant).year)
        # L'heure est lue APRÈS le verrou du compteur : les numéros et les
        # dates d'émission avancent ensemble.
        maintenant = timezone.now()
        return Facture.objects.create(
            numero=numero,
            encaissement=encaissement,
            organisation=encaissement.organisation,
            emise_le=maintenant,
            payee_le=encaissement.paye_le,
            vendeur={
                "raison_sociale": r.raison_sociale,
                "forme_juridique": r.forme_juridique,
                "adresse": r.adresse,
                "siret": r.siret,
                "rcs": r.rcs,
                "numero_tva": r.numero_tva,
                "email": r.email,
            },
            client=client,
            lignes=[{
                "designation": vente.designation,
                "quantite": 1,
                "prix_unitaire_ht_cents": ht,
                "prix_unitaire_ttc_cents": encaissement.montant_cents,
                "remise_ttc_cents": encaissement.remise_cents,
            }],
            regime_tva=regime,
            taux_tva_pb=taux,
            total_ht_cents=ht,
            total_tva_cents=tva,
            total_ttc_cents=encaissement.montant_cents,
            devise=encaissement.devise,
            mention_tva=MENTIONS_TVA[regime],
            mentions=r.mentions,
        )


# --- Rendre -----------------------------------------------------------------


def _euros(cents: int, devise: str = "EUR") -> str:
    signe = "€" if devise.upper() == "EUR" else escape(devise.upper()[:3])
    entier, reste = divmod(abs(int(cents)), 100)
    milliers = f"{entier:,}".replace(",", " ")
    return f"{'-' if cents < 0 else ''}{milliers},{reste:02d} {signe}"


def _date(moment: datetime) -> str:
    return timezone.localtime(moment).strftime("%d/%m/%Y")


def _texte(valeur: object) -> str:
    return escape(str(valeur or ""))


def _lignes_html(texte: object) -> str:
    return "<br>".join(_texte(x) for x in str(texte or "").splitlines() if x.strip())


def _remise_html(ligne: dict[str, Any], devise: str) -> str:
    """La réduction accordée, sous la désignation ; rien s'il n'y en a pas.

    Une facture émise avant le 17/12/2026 n'a pas cette clé : elle se rend
    exactement comme avant."""
    remise = int(ligne.get("remise_ttc_cents") or 0)
    if remise <= 0:
        return ""
    # Pas de « prix avant remise » recalculé par addition : un avoir imputé
    # par le prestataire sur la même échéance le rendrait faux.
    return f"<br><small>Remise déduite (code promo) : {_euros(remise, devise)} TTC.</small>"


def html_de(facture: Facture) -> str:
    """La facture en HTML imprimable, depuis sa copie figée
    (gabarit : `facturation/modele_facture.html`)."""
    v: dict[str, Any] = facture.vendeur
    c: dict[str, Any] = facture.client
    devise = facture.devise
    taux = f"{facture.taux_tva_pb / 100:g}"
    lignes = "".join(
        "<tr><td>{d}</td><td class=n>{q}</td><td class=n>{pu}</td>"
        "<td class=n>{t}&nbsp;%</td><td class=n>{ttc}</td></tr>".format(
            d=_texte(ligne.get("designation")) + _remise_html(ligne, devise),
            q=int(ligne.get("quantite", 1)),
            pu=_euros(int(ligne.get("prix_unitaire_ht_cents", facture.total_ht_cents)), devise),
            t=taux,
            ttc=_euros(int(ligne.get("prix_unitaire_ttc_cents", 0)), devise),
        )
        for ligne in facture.lignes
    )
    adresse_client = _lignes_html(c.get("adresse"))
    pays = str(c.get("pays") or "")
    mentions = [facture.mention_tva, *facture.mentions.splitlines()]
    return _MODELE.format(
        numero=_texte(facture.numero),
        vendeur_nom=_texte(v.get("raison_sociale")),
        vendeur_forme=_texte(v.get("forme_juridique")),
        vendeur_adresse=_lignes_html(v.get("adresse")),
        siret=_texte(v.get("siret")),
        rcs=f"{_texte(v.get('rcs'))}<br>" if v.get("rcs") else "",
        tva_vendeur=f"N° TVA : {_texte(v.get('numero_tva'))}<br>" if v.get("numero_tva") else "",
        vendeur_email=_texte(v.get("email")),
        client_nom=_texte(c.get("nom")),
        client_adresse=f"<br>{adresse_client}" if adresse_client else "",
        client_pays=f"<br>{_texte(pays)}" if pays and pays != "FR" else "",
        emise_le=_date(facture.emise_le),
        payee_le=_date(facture.payee_le),
        lignes=lignes,
        total_ht=_euros(facture.total_ht_cents, devise),
        ligne_tva=(
            f"<tr><td>TVA {taux} %</td><td class=n>{_euros(facture.total_tva_cents, devise)}"
            "</td></tr>"
            if facture.taux_tva_pb
            else ""
        ),
        total_ttc=_euros(facture.total_ttc_cents, devise),
        mentions="".join(f"<p>{_texte(x)}</p>" for x in mentions if x),
    )


def pdf_de(facture: Facture) -> bytes:
    """Le PDF de la facture : rendu UNE fois, puis gardé.

    Gardé, parce qu'une facture émise ne change plus : une évolution du
    gabarit ne doit pas redessiner les factures passées, et un lien ouvert en
    boucle ne doit pas relancer le moteur de rendu à chaque fois."""
    if facture.pdf:
        return bytes(facture.pdf)
    from weasyprint import HTML  # noqa: PLC0415 — lourd, chargé à la demande

    contenu = bytes(HTML(string=html_de(facture)).write_pdf())
    Facture.objects.filter(pk=facture.pk, pdf__isnull=True).update(pdf=contenu)
    return contenu


# --- Remettre au client -----------------------------------------------------

_SEL = "facturation.lien"
#: Le lien du courriel vaut trente jours ; la facture reste ensuite dans
#: l'espace client.
DUREE_LIEN_S = 30 * 24 * 3600


def jeton_de(facture: Facture) -> str:
    return signing.dumps(str(facture.pk), salt=_SEL)


def facture_du_jeton(jeton: str) -> Facture | None:
    try:
        cle = signing.loads(jeton, salt=_SEL, max_age=DUREE_LIEN_S)
    except signing.BadSignature:
        return None
    return Facture.objects.filter(pk=str(cle)).first()


def nom_de_fichier(facture: Facture) -> str:
    return f"Facture-{facture.numero}.pdf"


def lien_de(facture: Facture) -> str:
    """Adresse ABSOLUE, terminée par le nom du fichier : un prestataire qui
    filtre les pièces jointes par extension y lit « .pdf »."""
    from django.conf import settings  # noqa: PLC0415

    base = str(getattr(settings, "EVKHA_BASE_URL", "")).rstrip("/")
    return base + reverse(
        "facture-publique", kwargs={"jeton": jeton_de(facture), "nom": nom_de_fichier(facture)}
    )


def envoyer(facture: Facture, *, renvoi: bool = False) -> bool:
    """Le courriel « votre facture » au client, PDF joint (tiré par le
    prestataire depuis le lien signé). Un échec est noté, il n'annule rien.

    Le premier envoi est PRIS avant l'appel (mise à jour conditionnelle) : la
    tâche et un clic simultané dans l'administration n'envoient pas deux fois.
    """
    from integrations.brevo import EmailAttachment, get_transactional_email_client  # noqa: PLC0415

    destinataire = str(facture.client.get("email") or "")
    if not destinataire:
        Facture.objects.filter(pk=facture.pk).update(erreur_envoi="Client sans adresse e-mail.")
        return False
    if not renvoi:
        pris = Facture.objects.filter(pk=facture.pk, envoyee_le__isnull=True).update(
            envoyee_le=timezone.now()
        )
        if not pris:
            return False
    lien = lien_de(facture)
    corps = (
        "<p>Bonjour,</p>"
        f"<p>Merci pour votre achat. Votre facture n° <b>{escape(facture.numero)}</b> "
        f"d'un montant de {_euros(facture.total_ttc_cents, facture.devise)} "
        "est jointe à ce message.</p>"
        f'<p><a href="{escape(lien)}">Télécharger la facture</a> — elle reste aussi disponible '
        "dans votre espace client.</p><p>L'équipe EVKHA</p>"
    )
    try:
        pdf_de(facture)  # rendu AVANT l'envoi : le prestataire le télécharge aussitôt
        get_transactional_email_client().send_delivery_email(
            recipient_email=destinataire,
            subject=f"Votre facture EVKHA n° {facture.numero}",
            html_body=corps,
            attachments=(EmailAttachment(url=lien, filename=nom_de_fichier(facture)),),
            copie_cachee=True,
        )
    except Exception as erreur:  # noqa: BLE001 — la facture existe, l'envoi se reprend
        _log.warning("Facture %s non envoyée", facture.numero, exc_info=True)
        Facture.objects.filter(pk=facture.pk).update(
            envoyee_le=None, erreur_envoi=f"{type(erreur).__name__}: {erreur}"[:300]
        )
        return False
    Facture.objects.filter(pk=facture.pk).update(envoyee_le=timezone.now(), erreur_envoi="")
    return True
