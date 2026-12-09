"""Les factures d'EVKHA, émises par la plateforme à chaque paiement encaissé.

Demande de la gérante (07/12/2026) : « la mise en place d'un système de
facture dès une commande réalisée » — produit ICI, pas par le prestataire de
paiement.

## Trois règles, et d'où elles viennent

- **Rien n'est émis tant que les réglages ne sont pas validés.** Le régime de
  TVA n'était connu de personne le jour de la construction : une facture qui
  affiche une TVA fausse est pire que pas de facture. `ReglagesFacturation`
  porte l'identité du vendeur et le régime de chaque catégorie ; l'émission
  refuse tant que la gérante ne les a pas validés (`active`).
- **Une numérotation continue, sans trou ni doublon** (art. 242 nonies A de
  l'annexe II du CGI). Le numéro est pris sur `CompteurFactures`, verrouillé,
  dans la MÊME transaction que la facture : une facture qui échoue rend son
  numéro avec elle.
- **Une facture émise ne change plus.** Vendeur, client, lignes et montants
  sont recopiés dans la facture au moment de l'émission. Un tarif, une raison
  sociale ou un régime modifiés ensuite ne réécrivent pas une facture passée ;
  le PDF est recomposé depuis cette copie, à l'identique.
"""
from __future__ import annotations

from django.db import models

from core.models import UUIDModel
from organisations.models import Encaissement, Organisation


class RegimeTva(models.TextChoices):
    #: Prix affichés TTC, TVA à 20 % incluse.
    TVA_20 = "tva_20", "TVA 20 % incluse dans le prix"
    #: Micro-entreprise sous le seuil : aucune TVA facturée.
    FRANCHISE = "franchise", "Franchise en base (TVA non applicable, art. 293 B du CGI)"
    #: Formation professionnelle exonérée (organisme déclaré).
    EXONERATION_FORMATION = (
        "exoneration_formation",
        "Exonération formation professionnelle (art. 261-4-4° a du CGI)",
    )


#: La mention légale portée par la facture, régime par régime. Écrite UNE fois.
MENTIONS_TVA: dict[str, str] = {
    RegimeTva.TVA_20: "",
    RegimeTva.FRANCHISE: "TVA non applicable, art. 293 B du CGI.",
    RegimeTva.EXONERATION_FORMATION: "Exonération de TVA, art. 261-4-4° a du CGI.",
}

#: Le taux, en points de base (2000 = 20 %).
TAUX_TVA_PB: dict[str, int] = {
    RegimeTva.TVA_20: 2000,
    RegimeTva.FRANCHISE: 0,
    RegimeTva.EXONERATION_FORMATION: 0,
}


class ReglagesFacturation(UUIDModel):
    """L'identité du vendeur et les régimes de TVA. Une seule ligne.

    Les valeurs initiales viennent des mentions légales du site : elles sont
    proposées, pas validées. Seule la gérante active la facturation."""

    raison_sociale = models.CharField(max_length=200, default="EVKHA BUSINESS & FORMATIONS")
    forme_juridique = models.CharField(max_length=120, default="Entrepreneur individuel (EI)")
    adresse = models.TextField(default="41 rue Jacquemars Giélée\n59800 Lille")
    siret = models.CharField(max_length=20, default="751 737 610 00020")
    numero_tva = models.CharField(max_length=20, blank=True, default="FR90751737610")
    #: Immatriculation (RCS) : relevée dans les mentions légales du site.
    rcs = models.CharField(max_length=120, blank=True, default="RCS Lille Métropole 751 737 610")
    email = models.EmailField(default="contact@evkha.fr")
    #: Vide tant que personne n'a choisi : l'activation est alors refusée.
    regime_etudes = models.CharField(max_length=24, choices=RegimeTva.choices, blank=True)
    regime_formations = models.CharField(max_length=24, choices=RegimeTva.choices, blank=True)
    #: Mentions de bas de facture (pénalités de retard pour un client
    #: professionnel, etc.), modifiables.
    mentions = models.TextField(
        blank=True,
        default=(
            "Facture acquittée : réglée en ligne par carte bancaire à la date indiquée.\n"
            "Pour un client professionnel : en cas de retard de paiement, pénalités au taux "
            "de trois fois l'intérêt légal et indemnité forfaitaire de 40 € pour frais de "
            "recouvrement (art. L441-10 du Code de commerce). Pas d'escompte pour paiement "
            "anticipé."
        ),
    )
    active = models.BooleanField(default=False)
    active_le = models.DateTimeField(null=True, blank=True)

    class Meta:
        verbose_name = "réglages de facturation"
        verbose_name_plural = "réglages de facturation"

    def __str__(self) -> str:
        return f"Facturation {'active' if self.active else 'inactive'}"


class CompteurFactures(models.Model):
    """Le dernier numéro attribué, par année. Verrouillé à chaque émission."""

    annee = models.PositiveSmallIntegerField(primary_key=True)
    dernier = models.PositiveIntegerField(default=0)

    class Meta:
        verbose_name = "compteur de factures"


class Facture(UUIDModel):
    """Une facture émise. Ce qu'elle dit est figé à l'émission."""

    numero = models.CharField(max_length=24, unique=True)
    #: Un paiement, une facture : un webhook rejoué n'en émet pas une seconde.
    encaissement = models.OneToOneField(
        Encaissement, on_delete=models.PROTECT, related_name="facture"
    )
    organisation = models.ForeignKey(
        Organisation, on_delete=models.PROTECT, related_name="factures"
    )
    emise_le = models.DateTimeField()
    payee_le = models.DateTimeField()
    #: Identité du vendeur et du client, telles qu'à l'émission.
    vendeur = models.JSONField()
    client = models.JSONField()
    #: [{"designation", "quantite", "prix_unitaire_ttc_cents"}]
    lignes = models.JSONField()
    regime_tva = models.CharField(max_length=24, choices=RegimeTva.choices)
    taux_tva_pb = models.PositiveIntegerField()
    total_ht_cents = models.PositiveIntegerField()
    total_tva_cents = models.PositiveIntegerField()
    total_ttc_cents = models.PositiveIntegerField()
    devise = models.CharField(max_length=3, default="EUR")
    mention_tva = models.CharField(max_length=200, blank=True)
    mentions = models.TextField(blank=True)
    #: Le courriel au client : quand il est parti, ou pourquoi il n'est pas parti.
    envoyee_le = models.DateTimeField(null=True, blank=True)
    erreur_envoi = models.CharField(max_length=300, blank=True)
    #: Le PDF, rendu une fois puis gardé (`services.pdf_de`).
    pdf = models.BinaryField(null=True, blank=True, editable=False)

    class Meta:
        ordering = ["-emise_le"]
        verbose_name = "facture"
        verbose_name_plural = "factures"

    def __str__(self) -> str:
        return self.numero
