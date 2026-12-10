from __future__ import annotations

import uuid

from django.db import models

from catalog.models import Offer
from core.models import UUIDModel
from customers.models import Customer


class OrderStatus(models.TextChoices):
    RECEIVED = "received", "Recue"
    WAITING_INTAKE = "waiting_intake", "En attente formulaire"
    PROCESSING = "processing", "En traitement"
    DELIVERED = "delivered", "Livree"
    FAILED = "failed", "Echec"
    CANCELLED = "cancelled", "Annulee"


class Order(UUIDModel):
    customer = models.ForeignKey(Customer, on_delete=models.PROTECT, related_name="orders")
    # Lot 4 — rattachement a l'organisation qui paie. Nullable et sans valeur
    # par defaut : les commandes du flux Systeme.io en service n'en ont pas, et
    # en exiger une casserait la production. Quand elle est renseignee, c'est
    # elle qui designe le portefeuille a debiter, sans deduction.
    organisation = models.ForeignKey(
        "organisations.Organisation",
        on_delete=models.PROTECT,
        related_name="commandes",
        null=True,
        blank=True,
    )
    # Le projet du client de l'abonnee pour lequel l'etude est commandee.
    # SET_NULL : retirer une fiche ne doit jamais emporter un document produit.
    projet = models.ForeignKey(
        "organisations.Projet",
        on_delete=models.SET_NULL,
        related_name="commandes",
        null=True,
        blank=True,
    )
    offer = models.ForeignKey(Offer, on_delete=models.PROTECT, related_name="orders")
    systeme_order_id = models.CharField(max_length=140, unique=True)
    # Lien vers l'Order parent (abonnement/crédit) pour les tickets de crédit auto-créés.
    parent_order = models.ForeignKey(
        "self",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="credit_tickets",
    )
    # Format "YYYY-MM" — sert d'idempotency key par mois d'abonnement.
    # Vide pour les Orders one-shot (B2C) et les Orders parents (abonnements).
    period_year_month = models.CharField(max_length=7, blank=True, db_index=True)
    status = models.CharField(
        max_length=32,
        choices=OrderStatus.choices,
        default=OrderStatus.RECEIVED,
    )
    purchased_at = models.DateTimeField(null=True, blank=True)
    raw_payload = models.JSONField(default=dict, blank=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self) -> str:
        return f"{self.systeme_order_id} - {self.offer}"


class SuiteProposee(UUIDModel):
    """Le livrable suivant, proposé une fois au client d'une commande livrée.

    Demande du 01/12/2026 (« prospection et développement commercial ») et
    stratégie commerciale du 19/11/2026 : « Aujourd'hui, rien dans la
    plateforme ne propose le livrable suivant. » `orders.suites` dit quelles
    commandes attendent une proposition ; cette ligne dit qu'on a tranché.

    Rien ne part tout seul : c'est la gérante qui envoie ou écarte, depuis
    l'écran « Transactions ». Une ligne par commande, au plus (`OneToOne`) :
    le même client ne reçoit jamais deux fois la proposition d'une même
    livraison, même sur un double clic.
    """

    commande = models.OneToOneField(
        Order, on_delete=models.CASCADE, related_name="suite_proposee"
    )
    #: Le type proposé (`DeliverableType`), tel que l'aperçu lu le nommait —
    #: aussi pour une proposition écartée.
    livrable_propose = models.CharField(max_length=32, blank=True)
    destinataire = models.EmailField(blank=True)
    envoyee_le = models.DateTimeField(null=True, blank=True)
    ecartee_le = models.DateTimeField(null=True, blank=True)
    #: Le dernier envoi a échoué : la proposition revient dans la liste, et la
    #: ligne est GARDÉE pour que le prochain essai porte le même `jeton`.
    #: Une ligne sans aucune des trois dates est un envoi en cours — ou
    #: interrompu : on ne sait pas si le courriel est parti, on ne le
    #: renvoie donc pas, et son lien de refus fonctionne.
    echouee_le = models.DateTimeField(null=True, blank=True)
    #: Opaque, dans le lien « ne plus recevoir ces suggestions » du courriel.
    #: Créé et ENREGISTRÉ avant l'envoi : un courriel parti porte toujours un
    #: lien qui marche, même si la suite de l'envoi est interrompue.
    jeton = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)

    class Meta:
        ordering = ["-created_at"]
        verbose_name = "suite proposée"
        verbose_name_plural = "suites proposées"

    def __str__(self) -> str:
        if self.envoyee_le:
            etat = "envoyée"
        elif self.ecartee_le:
            etat = "écartée"
        elif self.echouee_le:
            etat = "en échec"
        else:
            etat = "envoi en cours ou interrompu"
        return f"{self.commande_id} · {self.livrable_propose or '—'} · {etat}"


class RefusDesSuggestions(UUIDModel):
    """Une adresse qui ne veut plus recevoir de proposition de livrable suivant.

    Réduite à son empreinte (`audience.adresses.empreinte`), comme
    `audience.Opposition` : on garde de quoi la reconnaître, pas l'adresse.
    Distincte de la désinscription de la newsletter, qui ne s'applique qu'à
    une personne inscrite — un client qui n'a jamais reçu la lettre doit
    pouvoir refuser ces messages-ci aussi.
    """

    empreinte = models.CharField(max_length=64, unique=True)

    class Meta:
        verbose_name = "refus des suggestions"
        verbose_name_plural = "refus des suggestions"
