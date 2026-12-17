"""Organisations, portefeuille de crédits et clients finaux (lot 4).

Le cahier des charges (§11 et §15) demande trois choses que le dépôt ne sait
pas faire aujourd'hui :

1. une **organisation** — une agence dont plusieurs collaborateurs partagent un
   même portefeuille de crédits. Le dépôt ne connaît que `Customer`, une
   adresse e-mail isolée ;
2. un **portefeuille** avec un solde et un **journal de mouvements** : débit au
   lancement, remboursement sur échec définitif, dotation manuelle motivée.
   Aujourd'hui un « crédit » est un `Order` pré-créé porteur d'un lien Tally :
   il n'y a ni solde, ni journal, ni remboursement possible ;
3. un **client final** réutilisable, porteur du logo et de la charte. Ces
   informations vivent aujourd'hui dans les variables du formulaire d'une
   commande, donc à ressaisir à chaque étude.

`Customer` n'est pas modifié. Il reste la porte d'entrée du flux Systeme.io en
service, et une organisation le référence. Remplacer `Customer` reviendrait à
toucher `Order`, `intake`, `dashboard` et la facturation existante pour un gain
nul (règle : rien de ce qui fonctionne n'est refait).

## Le solde n'est pas un compteur

Il est **calculé depuis le journal**. Un compteur que l'on incrémente dérive dès
le premier débit interrompu ou la première double écriture, et rien ne permet
alors de savoir lequel des deux chiffres est vrai. Un journal, lui, est
auditable ligne à ligne — ce que le cahier des charges exige explicitement
(« chaque mouvement de crédit est journalisé : date, motif, document concerné,
auteur »). Aux volumes en jeu — quelques dizaines de mouvements par
organisation et par mois — l'agrégat coûte moins qu'un bug de solde.
"""
from __future__ import annotations

import re
import unicodedata
from datetime import timedelta
from typing import Any

from django.contrib.auth.models import User
from django.db import models
from django.db.models import Sum
from django.utils import timezone

from core.models import UUIDModel
from customers.models import Customer


class RoleOrganisation(models.TextChoices):
    """Rôles du §12. Les droits d'administration EVKHA vivent ailleurs."""

    PROPRIETAIRE = "proprietaire", "Propriétaire"
    MEMBRE = "membre", "Membre"
    LECTURE = "lecture", "Lecture seule"


class StatutOrganisation(models.TextChoices):
    ACTIVE = "active", "Active"
    SUSPENDUE = "suspendue", "Suspendue"


class TypeDeCompte(models.TextChoices):
    """Ce que la personne a acheté — et donc ce qu'elle a le droit de voir.

    Deux publics, deux économies, un seul espace client :

    - **abonné** : une formule mensuelle, une dotation de crédits à chaque
      échéance, la possibilité d'en racheter au tarif de sa formule.
    - **à l'unité** : un livrable payé une fois, sur `evkha.fr`. Pas de
      formule, donc pas de tarif de crédit supplémentaire à appliquer, donc
      aucun achat de crédits possible — la restriction n'est pas commerciale,
      elle est arithmétique.

    Le champ commande d'abord des REFUS côté serveur, et seulement ensuite un
    affichage. Masquer « Abonnement » dans un menu n'empêche personne de taper
    l'adresse : un menu n'est pas un contrôle.
    """

    ABONNE = "abonne", "Abonné"
    A_L_UNITE = "a_l_unite", "À l'unité"


class Organisation(UUIDModel):
    """Agence partenaire ou client direct. Porte l'abonnement et les crédits."""

    raison_sociale = models.CharField(max_length=200)
    #: Contact de rattachement, réutilisé pour la facturation et les e-mails.
    #: `PROTECT` : supprimer un client alors qu'une organisation en dépend
    #: laisserait des crédits sans destinataire.
    contact = models.ForeignKey(
        Customer, on_delete=models.PROTECT, related_name="organisations"
    )
    statut = models.CharField(
        max_length=12, choices=StatutOrganisation.choices,
        default=StatutOrganisation.ACTIVE,
    )
    #: Abonné ou acheteur à l'unité. Voir `TypeDeCompte`.
    #:
    #: Le défaut est `ABONNE`, et c'est le bon sens de la migration : toutes les
    #: organisations existantes sont des partenaires. Un compte à l'unité ne
    #: naît que d'un paiement de livrable, qui pose le type explicitement.
    type_de_compte = models.CharField(
        max_length=12, choices=TypeDeCompte.choices, default=TypeDeCompte.ABONNE
    )
    #: Marque blanche : aucune mention d'EVKHA sur les documents produits (§07).
    marque_blanche = models.BooleanField(default=True)
    #: La marque de chaque document vient de la FICHE CLIENT, jamais de
    #: « Ma marque » — et l'écran « Ma marque » disparaît de l'espace.
    #:
    #: Demandé le 30/11/2026 pour l'organisation de la gérante elle-même :
    #: EVKHA est sa propre plateforme, elle ajoute un client avec son logo
    #: et sa charte, puis génère pour ce client. « Ma marque » ne lui sert
    #: à rien et prête à confusion ; elle reste pour tous les autres
    #: abonnés. Désactivé par défaut : l'activer est un geste de
    #: l'administration (`dashboard.actions.basculer_marque_par_client`).
    marque_par_fiche_client = models.BooleanField(default=False)
    #: Formule choisie sur la page partenaires, avant tout paiement.
    #:
    #: Une INTENTION, pas un engagement : elle sert seulement à préselectionner
    #: la bonne carte sur l'écran de souscription, pour que le visiteur n'ait
    #: pas à rechoisir ce qu'il vient de choisir.
    #:
    #: Elle remplace une `DemandeCommerciale` ouverte à l'inscription, qui
    #: atterrissait dans la file « À traiter » de l'administration et n'y
    #: attendait rien de personne : depuis Stripe, le visiteur paie lui-même.
    formule_pressentie = models.ForeignKey(
        "Formule",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
    )
    #: Options du §10.6, activables par organisation.
    validation_socle_par_client = models.BooleanField(default=False)
    controle_qualite_avant_envoi = models.BooleanField(default=False)
    #: Seuil d'alerte de solde bas (§12, notifications).
    seuil_alerte_credits = models.PositiveSmallIntegerField(default=1)

    # ── Profil et charte de l'abonné ─────────────────────────────────────────
    # Décision du 30/07/2026 : l'espace client est celui d'UN abonné, qui gère
    # SES propres études. Ce n'est donc pas une liste de clients finaux mais un
    # profil unique, porté par l'organisation elle-même.
    #
    # La charte reste celle de l'abonné. Depuis le 03/11/2026, `ClientFinal`
    # alimente de nouveau l'espace — mais pour ranger les études PAR CLIENT
    # (une fiche, ses projets, ses dossiers), pas pour habiller les documents
    # aux couleurs de ce client : voir `Projet`.
    secteur = models.CharField(max_length=200, blank=True)
    pays = models.CharField(max_length=120, blank=True)
    region = models.CharField(max_length=120, blank=True)
    ville = models.CharField(max_length=120, blank=True)

    logo_url = models.URLField(blank=True)
    couleur_principale = models.CharField(max_length=7, blank=True)
    couleur_secondaire = models.CharField(max_length=7, blank=True)
    couleur_fond = models.CharField(max_length=7, blank=True)
    mention_confidentialite = models.CharField(max_length=200, blank=True)

    # ── Accord d'accès pour l'assistance ─────────────────────────────────────
    #: Quand l'organisation a autorisé l'équipe EVKHA à entrer dans son espace
    #: pour régler un problème. Vide : aucun accord, et l'ouverture d'une
    #: assistance est refusée (`organisations.accord_assistance`).
    acces_assistance_accorde_le = models.DateTimeField(null=True, blank=True)
    #: L'adresse de la personne qui a coché la case.
    acces_assistance_accorde_par = models.CharField(max_length=254, blank=True)

    class Meta:
        ordering = ["raison_sociale"]
        verbose_name = "organisation"
        verbose_name_plural = "organisations"

    def __str__(self) -> str:
        return self.raison_sociale

    @property
    def active(self) -> bool:
        return self.statut == StatutOrganisation.ACTIVE


class MembreOrganisation(UUIDModel):
    """Rattachement d'une personne à une organisation, avec son rôle."""

    organisation = models.ForeignKey(
        Organisation, on_delete=models.CASCADE, related_name="membres"
    )
    customer = models.ForeignKey(
        Customer, on_delete=models.CASCADE, related_name="appartenances"
    )
    role = models.CharField(
        max_length=16, choices=RoleOrganisation.choices,
        default=RoleOrganisation.MEMBRE,
    )
    invite_le = models.DateTimeField(null=True, blank=True)
    revoque_le = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["organisation", "customer"]
        constraints = [
            models.UniqueConstraint(
                fields=["organisation", "customer"], name="uniq_membre_par_organisation"
            )
        ]
        verbose_name = "membre d'organisation"
        verbose_name_plural = "membres d'organisation"

    def __str__(self) -> str:
        return f"{self.customer.email} · {self.role}"

    @property
    def actif(self) -> bool:
        return self.revoque_le is None


class ReportCredits(models.TextChoices):
    """Point « à trancher » du §18, tranché : aucun report.

    Réponse de la cliente en entretien : les crédits non consommés ne se
    reportent pas. Les deux autres valeurs existent parce que le cahier des
    charges les nomme et que revenir dessus ne doit pas demander de migration.
    """

    AUCUN = "aucun", "Aucun report"
    INTEGRAL = "integral", "Report intégral"
    PLAFONNE = "plafonne", "Report plafonné"


class Formule(UUIDModel):
    """Offre commerciale : dotation, tarif, options (§11).

    Créée et modifiée depuis l'administration, sans déploiement — c'est une
    exigence de recette (« une formule d'abonnement se crée et se modifie sans
    déploiement »).
    """

    libelle = models.CharField(max_length=140)
    code = models.SlugField(unique=True)
    credits_par_echeance = models.PositiveSmallIntegerField(default=0)
    prix_mensuel_cents = models.PositiveIntegerField(default=0)
    devise = models.CharField(max_length=3, default="EUR")
    report_credits = models.CharField(
        max_length=12, choices=ReportCredits.choices, default=ReportCredits.AUCUN
    )
    #: Utilisé seulement quand `report_credits` vaut « plafonné ».
    plafond_report = models.PositiveSmallIntegerField(default=0)
    #: Régénérations offertes avant facturation en crédits (§11).
    regenerations_offertes = models.PositiveSmallIntegerField(default=1)
    validation_socle_par_client = models.BooleanField(default=False)
    controle_qualite_avant_envoi = models.BooleanField(default=False)
    #: Prix d'un crédit acheté AU-DELÀ de la dotation mensuelle, en centimes.
    #: Il figure sur la page publique (« crédit supplémentaire : 59 € ») et
    #: décroît avec la formule. Stocké et non calculé : ce n'est pas un rapport
    #: entre deux champs, contrairement au coût par livrable inclus — c'est un
    #: tarif commercial décidé formule par formule.
    prix_credit_supplementaire_cents = models.PositiveIntegerField(default=0)
    #: Identifiant du prix chez le prestataire de paiement (Stripe). Vide tant
    #: que la formule n'est pas rattachée à un tarif.
    reference_paiement = models.CharField(max_length=160, blank=True)
    #: Argument commercial propre à la formule, affiché sur la page publique
    #: (« Convention-cadre possible », « Interlocutrice dédiée »). Une liste,
    #: pas un texte libre : la page en fait des puces.
    avantages = models.JSONField(default=list, blank=True)
    #: Ordre d'affichage sur la page publique. À défaut, les formules sortent
    #: par prix croissant — ce qui est l'ordre voulu aujourd'hui, mais qui
    #: cesserait de l'être si une formule annuelle arrivait.
    rang = models.PositiveSmallIntegerField(default=0)
    #: Formule mise en avant (« CHOISIR LA FORMULE PRO » sur la page).
    mise_en_avant = models.BooleanField(default=False)
    active = models.BooleanField(default=True)

    class Meta:
        ordering = ["prix_mensuel_cents", "libelle"]
        verbose_name = "formule"
        verbose_name_plural = "formules"

    def __str__(self) -> str:
        return self.libelle


class StatutAbonnement(models.TextChoices):
    ACTIF = "actif", "Actif"
    SUSPENDU = "suspendu", "Suspendu"
    RESILIE = "resilie", "Résilié"


class AbonnementOrganisation(UUIDModel):
    """Souscription d'une organisation à une formule, avec ses échéances."""

    organisation = models.ForeignKey(
        Organisation, on_delete=models.CASCADE, related_name="abonnements"
    )
    formule = models.ForeignKey(
        Formule, on_delete=models.PROTECT, related_name="abonnements"
    )
    statut = models.CharField(
        max_length=12, choices=StatutAbonnement.choices, default=StatutAbonnement.ACTIF
    )
    debut_le = models.DateTimeField()
    fin_le = models.DateTimeField(null=True, blank=True)
    #: Dernière période dotée, au format `AAAA-MM`. C'est la clé d'idempotence
    #: de la dotation mensuelle : sans elle, un planificateur relancé deux fois
    #: créditerait deux fois.
    derniere_periode_dotee = models.CharField(max_length=7, blank=True, db_index=True)
    reference_paiement = models.CharField(max_length=160, blank=True)
    #: Le renouvellement est-il encore prévu ?
    #:
    #: Distinct de `statut`, et il faut les deux. Un abonné qui arrête son
    #: abonnement le 6 pour une échéance au 20 reste ACTIF jusqu'au 20 : il a
    #: payé ce mois-ci, il garde ses crédits et son droit de commander. Le
    #: passer RESILIE tout de suite lui reprendrait ce qu'il a réglé.
    #:
    #: C'est donc l'état « arrêté mais pas encore fini », que Stripe appelle
    #: `cancel_at_period_end` et qu'aucun de nos deux champs ne savait dire.
    renouvellement_actif = models.BooleanField(default=True)
    #: Terme de la période en cours, tel que Stripe le calcule.
    #:
    #: Recopié et non déduit : la date d'échéance dépend du jour de
    #: souscription, des essais, des changements de formule en cours de mois et
    #: des reports de prélèvement. La recalculer ici en donnerait une seconde
    #: version, qui contredirait le relevé bancaire (règle 5).
    fin_de_periode_le = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-debut_le"]
        constraints = [
            models.UniqueConstraint(
                fields=["organisation"],
                condition=models.Q(statut="actif"),
                name="uniq_abonnement_actif_par_organisation",
            )
        ]
        verbose_name = "abonnement"
        verbose_name_plural = "abonnements"

    def __str__(self) -> str:
        return f"{self.organisation} · {self.formule} · {self.statut}"


class PortefeuilleCredits(UUIDModel):
    """Portefeuille d'une organisation. Le solde vit dans le journal.

    Aucun champ `solde` : voir l'en-tête du module. Ce modèle n'existe que pour
    donner un point d'ancrage aux mouvements et un verrou de concurrence lors
    d'un débit.
    """

    organisation = models.OneToOneField(
        Organisation, on_delete=models.CASCADE, related_name="portefeuille"
    )

    class Meta:
        verbose_name = "portefeuille de crédits"
        verbose_name_plural = "portefeuilles de crédits"

    def __str__(self) -> str:
        return f"Portefeuille de {self.organisation}"

    @property
    def solde(self) -> int:
        """Somme algébrique du journal. Seule définition du solde."""
        total = self.mouvements.aggregate(total=Sum("quantite"))["total"]
        return int(total or 0)


class TypeMouvement(models.TextChoices):
    """Les cinq natures de mouvement nommées au §11."""

    DOTATION = "dotation", "Dotation d'abonnement"
    ACHAT = "achat", "Achat de crédits additionnels"
    GESTE = "geste", "Geste commercial"
    DEBIT = "debit", "Débit pour une génération"
    REMBOURSEMENT = "remboursement", "Remboursement sur échec"
    EXPIRATION = "expiration", "Expiration en fin de période"


class MouvementCredit(UUIDModel):
    """Une ligne du journal. Immuable par convention : on ajoute, on ne corrige pas.

    `quantite` est **signée** : positive pour une entrée, négative pour un
    débit ou une expiration. C'est ce qui permet de définir le solde comme une
    simple somme, sans avoir à connaître la sémantique de chaque type — un
    nouveau type de mouvement n'oblige donc pas à retoucher le calcul du solde
    (règle 4 : viser la classe, pas le cas).
    """

    portefeuille = models.ForeignKey(
        PortefeuilleCredits, on_delete=models.CASCADE, related_name="mouvements"
    )
    type = models.CharField(max_length=16, choices=TypeMouvement.choices)
    #: L'etude a laquelle ce mouvement est LIE, quand il l'est.
    #:
    #: Vide pour une dotation d'abonnement, un geste commercial ou un achat de
    #: credits : ces credits-la valent pour n'importe quel livrable, et c'est
    #: tout l'interet d'une formule.
    #:
    #: Renseigne sur un achat A L'UNITE et sur le debit qui le consomme. Sans
    #: lui, quelqu'un qui paie 89 EUR pour une etude de concurrence pourrait
    #: commander une strategie a 195 EUR : le credit etant fongible, le prix
    #: affiche sur la page de vente cesserait de vouloir dire quoi que ce soit.
    #:
    #: Le lien n'est pas une cle etrangere vers `Offer` : ce qui compte est le
    #: TYPE DE LIVRABLE, pas l'offre commerciale qui l'a vendu. Une offre
    #: renommee, dupliquee ou desactivee ne doit pas rendre inutilisable un
    #: credit deja paye.
    livrable = models.CharField(max_length=32, blank=True, default="")
    quantite = models.IntegerField()
    motif = models.CharField(max_length=300)
    #: Référence fonctionnelle : identifiant de job, de commande, de facture.
    #: Sert de clé d'idempotence pour les débits (voir la contrainte).
    reference = models.CharField(max_length=140, blank=True, db_index=True)
    #: Auteur d'un mouvement manuel. Vide pour un mouvement automatique.
    auteur = models.CharField(max_length=200, blank=True)

    class Meta:
        ordering = ["-created_at"]
        constraints = [
            models.CheckConstraint(
                condition=~models.Q(quantite=0), name="mouvement_credit_non_nul"
            ),
            # Un débit ne peut pas être passé deux fois pour la même référence.
            # Sans cette contrainte, une relance de tâche facturerait deux fois
            # la même étude — le défaut du double paiement déjà vécu sur ce
            # projet, sous une autre forme.
            models.UniqueConstraint(
                fields=["portefeuille", "type", "reference"],
                condition=models.Q(type__in=["debit", "remboursement"]),
                name="uniq_mouvement_par_reference",
            ),
        ]
        verbose_name = "mouvement de crédit"
        verbose_name_plural = "mouvements de crédit"

    def __str__(self) -> str:
        return f"{self.quantite:+d} · {self.type} · {self.motif[:40]}"


class ClientFinal(UUIDModel):
    """Entreprise pour laquelle le document est produit, avec sa charte (§9.2).

    La charte appartient au client **du** client : elle change à chaque étude
    pour une même agence. Elle est donc portée ici, réutilisable d'une commande
    à l'autre, et non plus ressaisie dans le formulaire à chaque fois.

    Archivage plutôt que suppression : le cahier des charges demande de pouvoir
    archiver une fiche « sans perte des documents déjà produits ».
    """

    organisation = models.ForeignKey(
        Organisation, on_delete=models.CASCADE, related_name="clients_finaux"
    )
    raison_sociale = models.CharField(max_length=200)
    secteur = models.CharField(max_length=200, blank=True)
    pays = models.CharField(max_length=120, blank=True)
    region = models.CharField(max_length=120, blank=True)
    ville = models.CharField(max_length=120, blank=True)
    contact_email = models.EmailField(blank=True)

    logo_url = models.URLField(blank=True)
    couleur_principale = models.CharField(max_length=7, blank=True)
    couleur_secondaire = models.CharField(max_length=7, blank=True)
    couleur_fond = models.CharField(max_length=7, blank=True)
    mention_confidentialite = models.CharField(max_length=200, blank=True)

    archive_le = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["raison_sociale"]
        constraints = [
            models.UniqueConstraint(
                fields=["organisation", "raison_sociale"],
                name="uniq_client_final_par_organisation",
            )
        ]
        verbose_name = "client final"
        verbose_name_plural = "clients finaux"

    def __str__(self) -> str:
        return self.raison_sociale

    @property
    def archive(self) -> bool:
        return self.archive_le is not None


def cle_de_projet(nom: str) -> str:
    """Le nom réduit EXACTEMENT comme `socle.heritage._projet` le réduit.

    Les deux doivent rester d'accord : `test_un_projet_par_client` le vérifie
    en passant par une vraie commande, pas en relisant ce code.
    """
    sans_accents = "".join(
        c for c in unicodedata.normalize("NFD", nom) if not unicodedata.combining(c)
    )
    return re.sub(r"\s+", " ", sans_accents).strip().casefold()


class Projet(UUIDModel):
    """Une marque ou un projet d'un client de l'abonnée (03/11/2026).

    Une consultante produit, pour une même personne, une étude de marché
    aujourd'hui et un business plan demain. Sans fiche, elle effaçait le
    questionnaire et retapait le projet à chaque étude. Le projet est ce qui
    relie ces dossiers : ses commandes portent `Order.projet`, et les réponses
    déjà données pré-remplissent la suivante (`projets.reponses_connues`).

    Le nom est imposé à la variable `PROJET` de chaque commande. C'est sur elle
    que `generation.socle.heritage` reconnaît « le même dossier » : un projet
    sert donc aussi, sans autre branchement, à reprendre les chiffres de l'étude
    précédente — et c'est pourquoi `cle` est unique dans toute l'organisation,
    pas seulement chez un client (voir `projets.creer_projet`).

    Les réponses ne sont PAS recopiées ici : elles vivent dans les soumissions
    des commandes, et une copie divergerait de ce qui a réellement été envoyé.
    """

    client = models.ForeignKey(
        ClientFinal, on_delete=models.CASCADE, related_name="projets"
    )
    nom = models.CharField(max_length=200)
    #: Le nom réduit comme le compare l'héritage (sans casse, accents ni
    #: espaces superflus). Calculé, jamais saisi.
    cle = models.CharField(max_length=200, editable=False, db_index=True)
    archive_le = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["nom"]
        constraints = [
            models.UniqueConstraint(
                fields=["client", "cle"], name="uniq_projet_par_client"
            )
        ]
        verbose_name = "projet"
        verbose_name_plural = "projets"

    def __str__(self) -> str:
        return self.nom

    @staticmethod
    def cle_pour(nom: str) -> str:
        """La clé d'un nom, coupée à sa colonne. LA règle : sauvegarde,
        unicité, rattachement et commande libre la lisent ici."""
        return cle_de_projet(nom)[: Projet._meta.get_field("cle").max_length]

    def save(self, *args: Any, **kwargs: Any) -> None:
        # Recalculée à CHAQUE enregistrement : un projet créé ou renommé depuis
        # l'administration gardait sinon une clé vide ou périmée, et l'unicité
        # comme le rattachement comparaient un autre nom que celui imposé à
        # `PROJET`. Coupée à la colonne : `casefold` allonge parfois (ß → ss).
        self.cle = Projet.cle_pour(self.nom)
        if "update_fields" in kwargs and kwargs["update_fields"] is not None:
            kwargs["update_fields"] = {*kwargs["update_fields"], "cle"}
        super().save(*args, **kwargs)

    @property
    def archive(self) -> bool:
        return self.archive_le is not None


# ── Accès à l'espace client ──────────────────────────────────────────────────
# Ces deux modèles vivent ici et non dans `authentification.py` : le greffon
# mypy de Django ne résout les gestionnaires (`objects`) que pour les modèles
# déclarés dans le module `models` d'une application. La logique, elle, reste
# dans `authentification.py` — un modèle décrit une forme, pas une politique.


class CompteClient(UUIDModel):
    """Lien entre un identifiant de connexion et un contact commercial.

    `User` porte le mot de passe et son hachage — assuré par
    `django.contrib.auth`, jamais réimplémenté. `Customer` porte l'identité
    commerciale et les commandes. Les garder séparés évite de réécrire tout ce
    qui dépend déjà de `Customer`.
    """

    user = models.OneToOneField(
        User, on_delete=models.CASCADE, related_name="compte_client"
    )
    customer = models.OneToOneField(
        Customer, on_delete=models.CASCADE, related_name="compte"
    )
    actif = models.BooleanField(default=True)
    derniere_connexion = models.DateTimeField(null=True, blank=True)
    #: La référence du paiement qui a FAIT NAÎTRE ce compte, ou vide.
    #:
    #: Audit du 19/11/2026. La page de retour de paiement ouvrait une session
    #: sur le compte portant l'adresse de la session Stripe — adresse que le
    #: payeur saisit librement. Payer l'étude la moins chère avec l'adresse
    #: d'une abonnée rendait donc un jeton sur SON espace. Un retour de
    #: paiement n'ouvre plus de session que sur le compte que CE paiement a
    #: créé : cette référence est la seule preuve qui le dise sans se tromper
    #: (`authentification.ouvrir_la_session_d_un_achat`).
    ne_de_l_achat = models.CharField(max_length=255, blank=True, default="")

    class Meta:
        verbose_name = "compte client"
        verbose_name_plural = "comptes client"

    def __str__(self) -> str:
        return self.customer.email


class CategorieFichier(models.TextChoices):
    LOGO = "logo", "Logo"
    DOCUMENT = "document", "Document complémentaire"
    #: Le logo d'un client de l'abonnée (fiche client). Catégorie à part : le
    #: logo de « Ma marque » est unique et remplacé à chaque dépôt, et ce
    #: remplacement effacerait les logos des clients s'ils la partageaient.
    LOGO_CLIENT = "logo_client", "Logo d'un client"
    #: La photo du porteur de projet, déposée dans le champ dédié d'une
    #: commande de business plan. Catégorie à part : une image glissée parmi
    #: les documents n'est qu'un fichier « non lu », et le rendu devait deviner
    #: si c'était une photo (`generation.portrait`). Ici la cliente le DIT.
    PHOTO = "photo", "Photo du porteur de projet"


def _chemin_piece_jointe(instance: PieceJointe, nom: str) -> str:
    """Range les fichiers par organisation.

    Le nom est repris tel quel — Django l'assainit et ajoute un suffixe en cas
    de collision. Le cloisonnement par répertoire n'est PAS une mesure de
    sécurité : l'accès est contrôlé par l'API, pas par le chemin.
    """
    return f"pieces-jointes/{instance.organisation_id}/{nom}"


class PieceJointe(UUIDModel):
    """Fichier téléversé depuis l'espace client (logo, tableaux, études).

    Les questionnaires demandaient jusqu'ici une **URL**, ce qui supposait que
    le client héberge déjà ses fichiers quelque part. Il les dépose désormais
    directement.

    Le contrôle de format vit dans `fichiers.py` et lit les **octets**, jamais
    l'extension ni l'en-tête déclaré.
    """

    organisation = models.ForeignKey(
        Organisation, on_delete=models.CASCADE, related_name="pieces_jointes"
    )
    #: Commande à laquelle le fichier se rattache. Vide pour un logo, qui
    #: appartient à l'organisation et sert à toutes ses commandes.
    commande = models.ForeignKey(
        "orders.Order", on_delete=models.CASCADE, null=True, blank=True,
        related_name="pieces_jointes",
    )
    categorie = models.CharField(
        max_length=12, choices=CategorieFichier.choices,
        default=CategorieFichier.DOCUMENT,
    )
    fichier = models.FileField(upload_to=_chemin_piece_jointe)
    nom_original = models.CharField(max_length=200)
    type_mime = models.CharField(max_length=120, blank=True)
    taille_octets = models.PositiveIntegerField(default=0)
    #: Auteur du dépôt. `SET_NULL` : le départ d'un collaborateur ne doit pas
    #: effacer une pièce jointe rattachée à une étude livrée.
    depose_par = models.ForeignKey(
        Customer, on_delete=models.SET_NULL, null=True, blank=True,
        related_name="pieces_deposees",
    )

    class Meta:
        ordering = ["-created_at"]
        verbose_name = "pièce jointe"
        verbose_name_plural = "pièces jointes"

    def __str__(self) -> str:
        return f"{self.nom_original} ({self.categorie})"


class TypeDemande(models.TextChoices):
    """Ce qu'un client peut demander depuis son espace."""

    CHANGEMENT_FORMULE = "changement_formule", "Changement de formule"
    CREDITS_ADDITIONNELS = "credits_additionnels", "Achat de crédits additionnels"
    RESILIATION = "resiliation", "Résiliation"


class StatutDemande(models.TextChoices):
    OUVERTE = "ouverte", "Ouverte"
    TRAITEE = "traitee", "Traitée"
    REFUSEE = "refusee", "Refusée"


class DemandeCommerciale(UUIDModel):
    """Demande de changement de formule ou d'achat de crédits (§9.6).

    Le prestataire de paiement n'est pas encore branché : encaisser n'est donc
    pas possible aujourd'hui. Plutôt qu'un bouton qui ne fait rien — ou pire,
    qui laisse croire qu'un paiement est passé —, la demande est **enregistrée**
    et EVKHA la traite. Le client voit sa demande, son statut et sa date.

    Quand Stripe sera branché, ce modèle reste utile : il porte la trace de
    l'intention, ce qu'un webhook de paiement ne dit pas.
    """

    organisation = models.ForeignKey(
        Organisation, on_delete=models.CASCADE, related_name="demandes"
    )
    #: Auteur de la demande. `SET_NULL` : le départ d'un collaborateur ne doit
    #: pas effacer une demande en cours de traitement.
    demandeur = models.ForeignKey(
        Customer, on_delete=models.SET_NULL, null=True, blank=True,
        related_name="demandes",
    )
    type = models.CharField(max_length=24, choices=TypeDemande.choices)
    statut = models.CharField(
        max_length=12, choices=StatutDemande.choices, default=StatutDemande.OUVERTE
    )
    #: Formule visée, pour un changement. Vide pour un achat de crédits.
    formule_visee = models.ForeignKey(
        Formule, on_delete=models.SET_NULL, null=True, blank=True,
        related_name="demandes",
    )
    #: Nombre de crédits demandés, pour un achat.
    quantite = models.PositiveSmallIntegerField(default=0)
    message = models.TextField(blank=True)
    traitee_le = models.DateTimeField(null=True, blank=True)
    reponse = models.TextField(blank=True)

    class Meta:
        ordering = ["-created_at"]
        constraints = [
            # Une seule demande ouverte du même type par organisation : sans
            # cela, un double clic en ouvre deux et EVKHA traite deux fois.
            models.UniqueConstraint(
                fields=["organisation", "type"],
                condition=models.Q(statut="ouverte"),
                name="uniq_demande_ouverte_par_type",
            )
        ]
        verbose_name = "demande commerciale"
        verbose_name_plural = "demandes commerciales"

    def __str__(self) -> str:
        return f"{self.organisation} · {self.type} · {self.statut}"


class SujetSignalement(models.TextChoices):
    """De quoi parle un signalement.

    Le sujet n'est PAS une gravité. Il sert à orienter la lecture — un document
    raté ne se traite pas comme une question de facturation — et il est choisi
    par la personne qui signale, qui est la seule à savoir de quoi elle parle.
    """

    DOCUMENT = "document", "Un document produit ne va pas"
    GENERATION = "generation", "Une génération a échoué ou reste bloquée"
    FACTURATION = "facturation", "Facturation, crédits ou abonnement"
    ACCES = "acces", "Connexion ou accès à l'espace"
    AUTRE = "autre", "Autre chose"


class StatutSignalement(models.TextChoices):
    NOUVEAU = "nouveau", "Nouveau"
    EN_COURS = "en_cours", "En cours de traitement"
    TRAITE = "traite", "Traité"


class Signalement(UUIDModel):
    """Un problème remonté par un client depuis son espace (§9.10).

    ## Pourquoi un modèle de plus, à côté de `DemandeCommerciale`

    `DemandeCommerciale` porte une intention commerciale — changer de formule,
    acheter des crédits, résilier — et une contrainte l'accompagne : *une seule
    demande ouverte par type et par organisation*, pour qu'un double clic
    n'ouvre pas deux dossiers à traiter. C'est juste pour du commerce ; c'est
    faux pour un problème. Quelqu'un dont deux études ont échoué doit pouvoir
    signaler les deux, et ses verbes ne sont pas « accorder » et « refuser »
    mais « prendre en charge » et « traiter ». Réutiliser le modèle aurait
    imposé sa contrainte au premier client qui rencontre deux ennuis.

    ## Ce que le signalement porte, et pourquoi

    Le **livrable concerné** est facultatif et pointe vers `GenerationJob` :
    c'est ce qui permet à EVKHA d'ouvrir le dossier plutôt que de le chercher.
    `SET_NULL` et non `CASCADE` : un dossier purgé ne doit pas effacer le
    signalement, qui reste la trace de ce qui s'est passé.

    Le statut ne remonte jamais tout seul. `traite_le` est posée quand on
    atteint « traité » et effacée si l'on rouvre — sans quoi la date dirait
    qu'un dossier rouvert est réglé.
    """

    organisation = models.ForeignKey(
        Organisation, on_delete=models.CASCADE, related_name="signalements"
    )
    #: Qui a signalé. `SET_NULL`, comme pour une demande : le départ d'un
    #: collaborateur ne doit pas effacer un problème en cours de traitement.
    auteur = models.ForeignKey(
        Customer,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="signalements",
    )
    sujet = models.CharField(
        max_length=16, choices=SujetSignalement.choices, default=SujetSignalement.AUTRE
    )
    message = models.TextField()
    #: Le dossier visé, quand il y en a un.
    livrable = models.ForeignKey(
        "generation.GenerationJob",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="signalements",
    )
    statut = models.CharField(
        max_length=12,
        choices=StatutSignalement.choices,
        default=StatutSignalement.NOUVEAU,
    )
    #: Ce qu'EVKHA répond. Visible par le client dans son espace : un statut qui
    #: passe à « traité » sans un mot n'apprend rien à qui attend.
    reponse = models.TextField(blank=True)
    traite_le = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at"]
        indexes = [models.Index(fields=["statut", "-created_at"])]
        verbose_name = "signalement"
        verbose_name_plural = "signalements"

    def __str__(self) -> str:
        return f"{self.organisation} · {self.sujet} · {self.statut}"


class JetonAcces(UUIDModel):
    """Jeton de session de l'espace client.

    Seul le **condensat** est conservé : une fuite de la base ne livre aucun
    jeton utilisable, exactement comme pour un mot de passe.
    """

    compte = models.ForeignKey(
        CompteClient, on_delete=models.CASCADE, related_name="jetons"
    )
    condensat = models.CharField(max_length=64, unique=True, db_index=True)
    expire_le = models.DateTimeField()
    revoque_le = models.DateTimeField(null=True, blank=True)
    #: Trace d'usage : permet de repérer un jeton encore actif après un départ.
    derniere_utilisation = models.DateTimeField(null=True, blank=True)
    #: Session ouverte par EVKHA pour porter secours, et non par la personne
    #: elle-même. Le drapeau vit sur le JETON et non sur le compte : la même
    #: personne peut être connectée pendant qu'on l'assiste, et ce qui est
    #: interdit l'est à la session d'assistance, pas au compte.
    #:
    #: Il ne sert qu'à REFUSER. Aucune vue ne l'utilise pour ouvrir quoi que ce
    #: soit — voir `vues_espace.espace(interdit_en_assistance=...)`.
    assistance = models.BooleanField(default=False)
    #: Qui a ouvert cette assistance, en clair. La console d'administration est
    #: protégée par un jeton PARTAGÉ : elle ne connaît pas de nom d'agent. On
    #: écrit donc ce qu'on sait — « console d'administration » — plutôt qu'un
    #: identifiant inventé qui donnerait une fausse impression de traçabilité
    #: nominative.
    ouvert_par = models.CharField(max_length=120, blank=True)

    class Meta:
        ordering = ["-created_at"]
        verbose_name = "jeton d'accès"
        verbose_name_plural = "jetons d'accès"

    def __str__(self) -> str:
        return f"Jeton de {self.compte} (expire le {self.expire_le:%d/%m/%Y})"

    @property
    def valide(self) -> bool:
        return self.revoque_le is None and self.expire_le > timezone.now()


class Encaissement(UUIDModel):
    """Un paiement RÉELLEMENT encaissé, tel que le prestataire le rapporte.

    Le tableau de bord ne savait afficher qu'un revenu *contractuel* — la somme
    des abonnements actifs — et le disait honnêtement : « aucun prestataire de
    paiement n'étant branché, les encaissements réels ne sont pas connus ».
    C'était vrai jusqu'au 07/08/2026. Stripe est désormais branché, et un
    paiement a été encaissé pour de bon : le webhook appliquait l'échéance et
    n'en gardait aucune trace, si bien que la somme réellement perçue restait
    introuvable côté plateforme.

    Une ligne par facture payée. C'est la seule source d'un chiffre d'affaires
    réalisé : le revenu contractuel dit ce qui DEVRAIT rentrer, celui-ci dit ce
    qui est rentré. Les confondre ferait passer un impayé pour une recette.
    """

    organisation = models.ForeignKey(
        Organisation, on_delete=models.CASCADE, related_name="encaissements"
    )
    #: Formule au moment du paiement. Conservée par valeur : une formule
    #: renommée ou dont le tarif change ne doit pas réécrire l'histoire
    #: comptable.
    formule_code = models.CharField(max_length=64, blank=True)
    montant_cents = models.PositiveIntegerField()
    #: Code promo déjà DÉDUIT de `montant_cents`. La facture doit dire la
    #: réduction accordée (art. L441-9 du code de commerce).
    remise_cents = models.PositiveIntegerField(default=0)
    devise = models.CharField(max_length=3, default="EUR")
    #: Identifiant de la facture chez le prestataire. UNIQUE, et c'est
    #: essentiel : Stripe rejoue ses événements pendant trois jours en cas
    #: d'erreur. Sans cette contrainte, un même paiement compterait deux fois
    #: et gonflerait le chiffre d'affaires sans que rien ne le signale.
    reference_facture = models.CharField(max_length=160, unique=True)
    reference_abonnement = models.CharField(max_length=160, blank=True)
    paye_le = models.DateTimeField()
    #: Nom et adresse de facturation saisis au paiement (Stripe les demande),
    #: recopiés dans la facture (`facturation`). Vide pour un paiement ancien.
    client_facturation = models.JSONField(default=dict, blank=True)

    class Meta:
        ordering = ["-paye_le"]
        verbose_name = "encaissement"
        verbose_name_plural = "encaissements"
        indexes = [models.Index(fields=["paye_le"])]

    def __str__(self) -> str:
        return f"{self.montant_cents / 100:.2f} {self.devise} — {self.organisation}"


class EtatTentative(models.TextChoices):
    """Où en est une tentative de paiement."""

    OUVERTE = "ouverte", "Ouverte — en attente de paiement"
    PAYEE = "payee", "Payée"
    ABANDONNEE = "abandonnee", "Abandonnée"


class ObjetTentative(models.TextChoices):
    ABONNEMENT = "abonnement", "Souscription à une formule"
    CREDITS = "credits", "Achat de crédits supplémentaires"
    #: Achat d'une étude à l'unité, depuis la page publique ou depuis l'espace
    #: d'un client qui en rachète une seconde.
    LIVRABLE = "livrable", "Achat d'une étude à l'unité"
    #: Achat d'une etude DEJA REDIGEE dans la boutique. Distinct de LIVRABLE :
    #: celui-ci ouvre une production sur le projet du client, celui-la remet un
    #: fichier ecrit il y a des mois. Les confondre dans le suivi commercial
    #: melerait deux paniers qui ne se relancent pas de la meme facon.
    PRODUIT = "produit", "Achat d'une étude en boutique"
    #: Achat d'une formation en ligne. Ni production, ni fichier remis : il
    #: ouvre la lecture d'un programme dans l'espace de l'acheteur.
    FORMATION = "formation", "Achat d'une formation"


class TentativePaiement(UUIDModel):
    """Une session de paiement ouverte, aboutie ou non.

    Rien n'était enregistré : on demandait une adresse à Stripe, on la donnait
    au client, et s'il abandonnait, personne ne le savait jamais. Un panier
    abandonné est pourtant l'information commerciale la plus utile de la
    plateforme — quelqu'un a voulu payer et s'est arrêté en chemin.

    La tentative naît à l'ouverture du paiement, pas à son aboutissement.
    C'est tout l'intérêt : une tentative qui reste `OUVERTE` est exactement ce
    qu'on cherche à voir.

    Elle ne remplace pas `Encaissement`, qui est la comptabilité : ici on suit
    une INTENTION, là on constate une recette. Les confondre ferait figurer des
    paniers abandonnés dans le chiffre d'affaires.
    """

    #: NULLE pour un achat de boutique ouvert depuis la page publique : le
    #: compte n'existe pas encore, il naitra de l'encaissement. C'est
    #: precisement ce panier-la qu'on veut voir quand il est abandonne — sans
    #: ce champ nullable, l'abandon le plus frequent serait le seul invisible.
    organisation = models.ForeignKey(
        Organisation,
        on_delete=models.CASCADE,
        related_name="tentatives_paiement",
        null=True,
        blank=True,
    )
    #: L'adresse saisie avant le paiement, quand il n'y a pas encore
    #: d'organisation. C'est le seul point de contact pour relancer.
    email = models.EmailField(blank=True)
    #: L'etude de boutique visee, pour un achat de boutique. `SET_NULL` : le
    #: retrait d'un produit ne doit pas effacer l'historique commercial.
    produit = models.ForeignKey(
        "catalog.ProduitBoutique",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="tentatives",
    )
    #: La formation visee, pour un achat de formation. `SET_NULL` comme pour
    #: `produit` — par symetrie : une formation ne se supprime de toute facon
    #: pas (ses autres cles sont en `PROTECT`).
    formation = models.ForeignKey(
        "catalog.Formation",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="tentatives",
    )
    objet = models.CharField(max_length=16, choices=ObjetTentative.choices)
    etat = models.CharField(
        max_length=16, choices=EtatTentative.choices, default=EtatTentative.OUVERTE
    )
    #: Formule visée pour une souscription. Nul pour un achat de crédits.
    formule = models.ForeignKey(
        "Formule", on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    #: Nombre de crédits pour un achat. Zéro pour une souscription.
    quantite = models.PositiveSmallIntegerField(default=0)
    #: Le prix du panier à l'ouverture. Il ne bouge plus : c'est à lui que le
    #: montant payé est comparé (`paiement.achats.exiger_ce_qui_a_ete_ouvert`).
    montant_cents = models.PositiveIntegerField(default=0)
    #: Le code promo saisi sur la page de paiement, connu une fois payé.
    remise_cents = models.PositiveIntegerField(default=0)
    devise = models.CharField(max_length=3, default="EUR")
    #: Identifiant de la session Checkout. UNIQUE : le webhook la retrouve par
    #: là, et deux lignes pour une session rendraient l'état ambigu.
    reference_session = models.CharField(max_length=200, unique=True)
    payee_le = models.DateTimeField(null=True, blank=True)
    #: Dernière relance envoyée. Sert à ne pas harceler : l'écran d'admin le
    #: montre, et c'est un humain qui décide de renvoyer.
    relancee_le = models.DateTimeField(null=True, blank=True)
    relances = models.PositiveSmallIntegerField(default=0)

    class Meta:
        ordering = ["-created_at"]
        verbose_name = "tentative de paiement"
        verbose_name_plural = "tentatives de paiement"
        indexes = [models.Index(fields=["etat", "-created_at"])]

    def __str__(self) -> str:
        qui = self.organisation or self.email or "visiteur"
        return f"{self.get_objet_display()} — {qui} ({self.etat})"

    @property
    def adresse_de_relance(self) -> str:
        """L'adresse a qui ecrire, quel que soit le chemin d'achat.

        Le contact de l'organisation d'abord — c'est lui qui recevra le reste —
        et a defaut l'adresse saisie avant le paiement. Une tentative de
        boutique n'a que la seconde.
        """
        contact = getattr(self.organisation, "contact", None)
        if contact is not None and contact.email:
            return str(contact.email)
        return str(self.email or "")

    @property
    def abandonnee(self) -> bool:
        """Ouverte depuis plus d'une journée : Stripe a expiré la session.

        Calculé plutôt que stocké. Stripe n'envoie `checkout.session.expired`
        que si l'on s'y abonne, et compter sur un événement facultatif pour
        savoir si un panier est abandonné ferait dépendre une information
        commerciale d'un réglage que personne ne verrait s'il sautait.
        """
        if self.etat != EtatTentative.OUVERTE:
            return False
        return (timezone.now() - self.created_at) > timedelta(hours=24)


class StatutAnnonce(models.TextChoices):
    BROUILLON = "brouillon", "Brouillon"
    ENVOYEE = "envoyee", "Envoyée"


class Annonce(UUIDModel):
    """Un message qu'EVKHA adresse à tous ses clients, d'un seul geste.

    ## Le besoin

    « Le business plan arrive le mois prochain », « l'étude de concurrence est
    disponible ». Ce sont des nouvelles que la cliente veut annoncer elle-même,
    quand elle le décide, sans passer par un développeur — exactement comme le
    catalogue de la boutique.

    ## Deux canaux, un seul texte

    Le message part par **courriel** ET s'affiche **dans l'espace client** à la
    connexion suivante. C'est le même texte, écrit une fois : deux champs
    séparés auraient fini par ne plus dire la même chose, et le client aurait
    lu deux versions de la même annonce (règle 5).

    Le courriel touche ceux qui ne se connectent pas ; l'affichage dans
    l'espace touche ceux qui ne lisent pas leurs courriels. Aucun des deux ne
    suffit seul.

    ## Le statut n'est pas décoratif

    Une annonce se rédige, se relit, puis s'envoie. Tant qu'elle est en
    brouillon, elle n'apparaît nulle part et aucun courriel n'est parti :
    `envoyer` est un geste distinct, irréversible, et il est le seul à écrire
    `envoyee_le`.
    """

    titre = models.CharField(max_length=160)
    #: Le corps du message, écrit par la cliente. Affiché tel quel, sauts de
    #: ligne compris.
    message = models.TextField()
    #: Le bouton de l'annonce. Vide, aucun bouton n'est affiché — toutes les
    #: nouvelles ne mènent pas quelque part.
    lien_libelle = models.CharField(max_length=60, blank=True)
    #: Chemin INTERNE à l'espace client. Une adresse complète permettrait
    #: d'envoyer les clients n'importe où depuis un champ de formulaire.
    lien_cible = models.CharField(max_length=200, blank=True)

    statut = models.CharField(
        max_length=20, choices=StatutAnnonce.choices, default=StatutAnnonce.BROUILLON
    )
    envoyee_le = models.DateTimeField(null=True, blank=True)
    #: Nombre de courriels réellement partis. Conservé parce que c'est la seule
    #: trace : un envoi ne se rejoue pas pour être recompté.
    courriels_envoyes = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ["-created_at"]
        verbose_name = "annonce"
        verbose_name_plural = "annonces"

    def __str__(self) -> str:
        return self.titre

    @property
    def est_envoyee(self) -> bool:
        return self.statut == StatutAnnonce.ENVOYEE


class AnnonceVue(UUIDModel):
    """Trace qu'un membre a vu — et fermé — une annonce.

    C'est ce qui empêche la fenêtre de revenir à chaque page. Sans elle, il
    faudrait la garder dans le navigateur : elle réapparaîtrait sur un autre
    appareil, et disparaîtrait au premier vidage de cache.

    Par MEMBRE et non par organisation : deux collaborateurs d'une même agence
    se connectent séparément, et celui qui n'a pas lu l'annonce doit la voir.
    """

    annonce = models.ForeignKey(Annonce, on_delete=models.CASCADE, related_name="vues")
    membre = models.ForeignKey(
        MembreOrganisation, on_delete=models.CASCADE, related_name="annonces_vues"
    )

    class Meta:
        # Le verrou vit dans la base : deux onglets qui ferment la fenêtre en
        # même temps passeraient tous deux un contrôle écrit en Python.
        constraints = [
            models.UniqueConstraint(
                fields=["annonce", "membre"], name="annonce_vue_unique_par_membre"
            )
        ]
        verbose_name = "annonce vue"
        verbose_name_plural = "annonces vues"

    def __str__(self) -> str:
        return f"{self.membre_id} a vu {self.annonce_id}"
