"""Le modèle de données de la prospection (espace admin).

Un sous-système neuf, demandé le 18/10/2026 : trouver des prospects, juger
s'ils sont susceptibles de prendre un abonnement, préparer des e-mails et leurs
relances, les suivre (ouvertures, réponses, conversions). Rien d'automatique à
l'envoi : chaque message est RELU et VALIDÉ par un humain avant de partir
(exigence de l'utilisateur, et règle de sécurité du système).

Les états portent l'invariant. Un `Message` ne peut passer à ENVOYE que depuis
VALIDE ou PROGRAMME — jamais depuis BROUILLON. L'invariant vit dans
`services.envoyer_message` (une transition d'état ne se contraint pas en base),
et un test échoue si un brouillon pouvait partir.
"""
from __future__ import annotations

import uuid
from datetime import datetime, timedelta

from django.db import models
from django.utils import timezone

from core.models import UUIDModel


class StatutCampagne(models.TextChoices):
    ACTIVE = "active", "Active"
    EN_PAUSE = "en_pause", "En pause"
    TERMINEE = "terminee", "Terminée"


class StatutProspect(models.TextChoices):
    NOUVEAU = "nouveau", "Nouveau"
    QUALIFIE = "qualifie", "Qualifié"
    CONTACTE = "contacte", "Contacté"
    EN_RELANCE = "en_relance", "En relance"
    A_REPONDU = "a_repondu", "A répondu"
    CONVERTI = "converti", "Converti"
    EXCLU = "exclu", "Exclu"
    DESINSCRIT = "desinscrit", "Désinscrit"


class StatutMessage(models.TextChoices):
    BROUILLON = "brouillon", "Brouillon"
    VALIDE = "valide", "Validé"
    PROGRAMME = "programme", "Programmé"
    ENVOYE = "envoye", "Envoyé"
    ECHOUE = "echoue", "Échec"
    ANNULE = "annule", "Annulé"


#: Les seuls états d'où un message PEUT partir. Un brouillon n'en fait jamais
#: partie : c'est la garantie « rien ne part sans validation ».
ETATS_ENVOYABLES = frozenset({StatutMessage.VALIDE, StatutMessage.PROGRAMME})


class TypeEvenement(models.TextChoices):
    ENVOYE = "envoye", "Envoyé"
    DELIVRE = "delivre", "Délivré"
    OUVERT = "ouvert", "Ouvert"
    CLIQUE = "clique", "Cliqué"
    REPONDU = "repondu", "A répondu"
    REBOND = "rebond", "Rebond"
    #: Remise simplement RETARDÉE (boîte pleine, serveur lent) : le fournisseur
    #: réessaie. Type à part depuis l'audit du 19/11/2026 — rangé en REBOND, un
    #: retard gonflait le compteur des rebonds et se lisait comme une adresse
    #: morte. Un retard ne compte pas et ne bloque rien.
    RETARD = "retard", "Remise retardée"
    DESINSCRIT = "desinscrit", "Désinscrit"
    PLAINTE = "plainte", "Plainte"


class MotifInterdiction(models.TextChoices):
    """Pourquoi on n'écrit plus à une ADRESSE (voir `AdresseInterdite`)."""

    DESINSCRIPTION = "desinscription", "Désinscription"
    PLAINTE = "plainte", "Plainte (signalé comme indésirable)"
    REBOND_DEFINITIF = "rebond_definitif", "Adresse rejetée (rebond définitif)"


#: Les motifs qui valent OPPOSITION de la personne : définitive, et attachée à
#: elle. Un rebond définitif n'en est pas une — c'est l'adresse qui est morte,
#: et corriger l'adresse de la fiche lève l'interdiction.
MOTIFS_D_OPPOSITION = frozenset(
    {MotifInterdiction.DESINSCRIPTION, MotifInterdiction.PLAINTE}
)


def normaliser_adresse(adresse: object) -> str:
    """La forme sous laquelle une adresse se COMPARE : minuscules, sans espace.

    Une seule définition (règle 5) : l'opposition, le refus d'envoi et le
    dédoublonnage lisent tous cette clé. Deux fiches « Contact@Cabinet.fr » et
    « contact@cabinet.fr » sont la même boîte aux lettres.
    """
    return "".join(str(adresse or "").split()).lower()


class Campagne(UUIDModel):
    """Un lot de prospection : un secteur, une zone, une offre visée."""

    nom = models.CharField(max_length=200)
    secteur = models.CharField(max_length=200, blank=True)
    zone = models.CharField(max_length=200, blank=True)
    #: L'offre qu'on cherche à vendre, en clair (le catalogue n'est pas figé).
    offre_visee = models.CharField(max_length=200, blank=True)
    statut = models.CharField(
        max_length=16, choices=StatutCampagne.choices, default=StatutCampagne.ACTIVE
    )
    notes = models.TextField(blank=True)
    #: L'humain qui a ouvert la campagne (jamais un envoi automatique).
    cree_par = models.CharField(max_length=200, blank=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self) -> str:
        return self.nom


class Prospect(UUIDModel):
    """Une cible de prospection, et ce qu'on sait d'elle."""

    campagne = models.ForeignKey(
        Campagne, on_delete=models.CASCADE, related_name="prospects", null=True, blank=True
    )
    raison_sociale = models.CharField(max_length=200)
    secteur = models.CharField(max_length=200, blank=True)
    zone = models.CharField(max_length=200, blank=True)
    email = models.EmailField(blank=True)
    nom_contact = models.CharField(max_length=200, blank=True)
    fonction = models.CharField(max_length=200, blank=True)
    site_web = models.URLField(blank=True)
    #: D'où vient le prospect : « recherche IA », « import CSV », « manuel »…
    source = models.CharField(max_length=120, blank=True)
    statut = models.CharField(
        max_length=16, choices=StatutProspect.choices, default=StatutProspect.NOUVEAU
    )
    #: Jugé par l'agent de qualification : 0 à 100, avec sa raison.
    score_adequation = models.PositiveSmallIntegerField(null=True, blank=True)
    raison_score = models.TextField(blank=True)
    #: Opt-out : une fois retiré, aucun message ne part plus (voir services).
    consentement_retire = models.BooleanField(default=False)
    desinscrit_le = models.DateTimeField(null=True, blank=True)
    #: Jeton OPAQUE du lien de désinscription public : il ne porte aucune donnée
    #: personnelle (règle de confidentialité), et n'est pas l'identifiant interne,
    #: donc non énumérable. L'e-mail envoyé y renvoie ; le clic déclenche l'opt-out.
    jeton_desinscription = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    notes = models.TextField(blank=True)

    class Meta:
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["email"]),
            models.Index(fields=["statut"]),
        ]

    def __str__(self) -> str:
        return f"{self.raison_sociale} ({self.email or 'sans e-mail'})"

    @property
    def contactable(self) -> bool:
        """Peut-on lui écrire ? Lu sur LA définition : `services.motif_de_non_contact`.

        Jusqu'à l'audit du 19/11/2026 cette propriété jugeait sur la seule
        fiche (un e-mail, pas de désinscription, pas exclu) pendant que l'envoi
        jugeait autrement : deux avis sur la même question (règle 5). Elle
        interroge la table des adresses interdites — une requête par appel ;
        pour un lot, passer par `services.interdictions`.
        """
        from .services import motif_de_non_contact  # noqa: PLC0415 — `services` importe les modèles

        return motif_de_non_contact(self) is None


class Sequence(UUIDModel):
    """Une étape de la séquence d'une campagne : le premier mail, puis les relances.

    `ordre` 0 est le premier message ; 1, 2, 3… les relances (quatre ou cinq,
    demande de l'utilisateur). `delai_jours` est le délai depuis l'étape
    précédente avant de proposer ce message.
    """

    campagne = models.ForeignKey(
        Campagne, on_delete=models.CASCADE, related_name="sequence"
    )
    ordre = models.PositiveSmallIntegerField()
    delai_jours = models.PositiveSmallIntegerField(default=0)
    objet_gabarit = models.CharField(max_length=300, blank=True)
    corps_gabarit = models.TextField(blank=True)

    class Meta:
        ordering = ["campagne_id", "ordre"]
        constraints = [
            models.UniqueConstraint(
                fields=["campagne", "ordre"], name="uniq_sequence_campagne_ordre"
            )
        ]

    def __str__(self) -> str:
        return f"{self.campagne_id} · étape {self.ordre}"

    @property
    def est_une_relance(self) -> bool:
        return self.ordre > 0


class Message(UUIDModel):
    """Un e-mail préparé pour un prospect, à une étape de la séquence.

    Il naît BROUILLON. Il ne part qu'une fois VALIDÉ par un humain
    (`services.valider_message`), puis ENVOYÉ (`services.envoyer_message`), qui
    REFUSE tout message encore en brouillon, annulé, ou dont le prospect s'est
    désinscrit. L'envoi n'est jamais un effet de bord d'une création.
    """

    prospect = models.ForeignKey(
        Prospect, on_delete=models.CASCADE, related_name="messages"
    )
    campagne = models.ForeignKey(
        Campagne, on_delete=models.CASCADE, related_name="messages", null=True, blank=True
    )
    sequence = models.ForeignKey(
        Sequence, on_delete=models.SET_NULL, related_name="messages", null=True, blank=True
    )
    #: L'étape de la séquence (0 = premier message), écrite par l'agent qui la
    #: CONNAÎT au moment de rédiger. Sans elle, l'étape d'un message sans
    #: `sequence` se déduisait d'un rang, et une nouvelle rédaction après
    #: annulation faisait d'un premier mail une « Relance 5 » (04/11/2026).
    etape = models.PositiveSmallIntegerField(null=True, blank=True)
    objet = models.CharField(max_length=300)
    corps = models.TextField()
    statut = models.CharField(
        max_length=16, choices=StatutMessage.choices, default=StatutMessage.BROUILLON
    )
    #: Qui a validé, et quand : une validation est un acte humain, horodaté.
    valide_par = models.CharField(max_length=200, blank=True)
    valide_le = models.DateTimeField(null=True, blank=True)
    programme_pour = models.DateTimeField(null=True, blank=True)
    envoye_le = models.DateTimeField(null=True, blank=True)
    provider_message_id = models.CharField(max_length=200, blank=True)
    error_message = models.TextField(blank=True)
    #: L'adresse (normalisée) à laquelle le message est RÉELLEMENT parti, écrite
    #: à l'envoi. Une fiche se corrige (audit du 19/11/2026) : sans cette trace,
    #: un rebond ou une plainte arrivés après la correction auraient frappé la
    #: NOUVELLE adresse de la fiche, pas celle qui a rebondi.
    destinataire = models.CharField(max_length=254, blank=True, default="")
    #: La réponse du prospect à laquelle CE message répond (proposé par
    #: `agents.proposer_la_suite`). Un tel message n'est pas une relance : il
    #: part à quelqu'un qui a répondu, hors de la séquence (`file`, `services`).
    en_reponse_a = models.ForeignKey(
        "Reponse",
        on_delete=models.SET_NULL,
        related_name="suites",
        null=True,
        blank=True,
    )

    class Meta:
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["statut"]),
            models.Index(fields=["provider_message_id"]),
        ]

    def __str__(self) -> str:
        return f"{self.objet} → {self.prospect_id} ({self.statut})"

    @property
    def envoyable(self) -> bool:
        """L'état autorise-t-il l'envoi ? (le prospect est jugé par le service.)"""
        return self.statut in ETATS_ENVOYABLES


class AdresseInterdite(UUIDModel):
    """La table d'opposition PAR ADRESSE : à qui on n'écrit plus, et pourquoi.

    Le défaut (audit du 19/11/2026) : l'opposition vivait sur la FICHE
    (`Prospect.consentement_retire`). Un cabinet désinscrit dans la campagne A
    était recréé par la campagne B avec `consentement_retire=False`, et ses
    messages partaient. L'opposition suit donc l'adresse, pas la fiche.

    Aucune clé étrangère vers `Prospect`, à dessein : la ligne SURVIT à la
    suppression de la fiche (et de sa campagne). Une opposition qui disparaît
    avec la fiche qui la portait n'en est pas une.

    `adresse` est la clé normalisée (`normaliser_adresse`), unique. Une seule
    ligne par adresse ; une opposition (désinscription, plainte) prime sur un
    simple rebond — voir `services.interdire_adresse`.
    """

    adresse = models.CharField(max_length=254, unique=True)
    motif = models.CharField(
        max_length=20,
        choices=MotifInterdiction.choices,
        default=MotifInterdiction.DESINSCRIPTION,
    )

    class Meta:
        ordering = ["-created_at"]

    def __str__(self) -> str:
        return f"{self.adresse} ({self.motif})"

    @property
    def est_une_opposition(self) -> bool:
        return self.motif in MOTIFS_D_OPPOSITION


class EtatAutomatisation(models.TextChoices):
    """Où en est la dernière tentative de la prospection quotidienne."""

    EN_COURS = "en_cours", "En cours"
    REUSSIE = "reussie", "Réussie"
    #: La recherche a abouti, mais des prospects n'ont pas pu être qualifiés
    #: ou rédigés : `derniere_erreur` dit pourquoi.
    PARTIELLE = "partielle", "Terminée avec des échecs"
    ECHOUEE = "echouee", "Échec"
    #: Restée « en cours » bien au-delà de sa durée : le processus a été tué
    #: (déploiement, mémoire). Jamais écrit en base — c'est une LECTURE, voir
    #: `ReglageAutomatisation.etat_affiche`.
    INTERROMPUE = "interrompue", "Interrompue"


#: Au-delà, une tentative encore « en cours » ne l'est plus : elle est morte.
DUREE_MAX_D_UNE_TENTATIVE = timedelta(hours=2)


class ReglageAutomatisation(UUIDModel):
    """Les réglages de la prospection AUTOMATIQUE quotidienne (un seul jeu).

    Par défaut DÉSACTIVÉE : rien ne tourne — donc rien ne se dépense — tant que
    l'utilisatrice ne l'active pas. Quand elle est active, une tâche quotidienne
    cherche `prospects_par_jour` prospects pour la campagne visée, les qualifie
    et PRÉPARE les e-mails — jamais d'envoi, la validation humaine reste requise.
    """

    active = models.BooleanField(default=False)
    #: Combien de prospects préparer par jour (borné pour éviter tout emballement).
    prospects_par_jour = models.PositiveSmallIntegerField(default=20)
    #: La campagne pour laquelle prospecter (son secteur/zone guident la recherche).
    campagne = models.ForeignKey(
        Campagne, on_delete=models.SET_NULL, related_name="automatisations",
        null=True, blank=True,
    )
    #: Jours de la semaine autorisés : CSV d'entiers 0=lundi … 6=dimanche.
    #: Vide = tous les jours.
    jours = models.CharField(max_length=20, blank=True, default="0,1,2,3,4")
    #: La dernière exécution ALLÉE AU BOUT (réussie ou partielle).
    derniere_execution = models.DateTimeField(null=True, blank=True)
    cree_par = models.CharField(max_length=200, blank=True)
    #: La dernière TENTATIVE, inscrite AVANT de lancer quoi que ce soit (audit
    #: du 19/11/2026). `derniere_execution` n'était écrite qu'à la fin : une
    #: panne — ou un déploiement en cours de route — ne laissait aucune trace,
    #: la tâche horaire rejouait donc la recherche toutes les heures en
    #: repayant ce qui précédait, et l'écran affichait « Activée ✓ » sans rien
    #: dire. C'est la tentative, pas le succès, qui vaut « déjà fait ce jour ».
    derniere_tentative = models.DateTimeField(null=True, blank=True)
    dernier_etat = models.CharField(
        max_length=16, choices=EtatAutomatisation.choices, blank=True, default=""
    )
    #: Ce que la tentative a produit : proposées, créées, qualifiées, rédigées…
    dernier_bilan = models.JSONField(default=dict, blank=True)
    derniere_erreur = models.TextField(blank=True, default="")

    def __str__(self) -> str:
        return f"Automatisation ({'active' if self.active else 'inactive'})"

    def etat_affiche(self, maintenant: datetime | None = None) -> str:
        """L'état à MONTRER : « en cours » depuis trop longtemps se lit « interrompue ».

        Un processus tué ne peut pas écrire qu'il est mort. Sans cette lecture,
        l'écran dirait « en cours » pour toujours.
        """
        if (
            self.dernier_etat == EtatAutomatisation.EN_COURS
            and self.derniere_tentative is not None
            and (maintenant or timezone.now()) - self.derniere_tentative
            > DUREE_MAX_D_UNE_TENTATIVE
        ):
            return EtatAutomatisation.INTERROMPUE
        return self.dernier_etat

    @classmethod
    def charger(cls) -> ReglageAutomatisation:
        """Le jeu de réglages unique — créé (inactif) au premier accès."""
        reglage = cls.objects.order_by("created_at").first()
        if reglage is None:
            reglage = cls.objects.create()
        return reglage

    def jours_autorises(self) -> set[int]:
        """Les jours (0-6) où tourner ; tous si `jours` est vide."""
        if not self.jours.strip():
            return set(range(7))
        return {int(j) for j in self.jours.split(",") if j.strip().isdigit()}


class Conversation(UUIDModel):
    """Une discussion avec l'assistant de prospection, GARDÉE en mémoire.

    L'écran ne retient rien ; la vérité vit ici. On rouvre une discussion et on
    la continue — l'assistant relit tout l'historique à chaque tour.
    """

    campagne = models.ForeignKey(
        Campagne, on_delete=models.SET_NULL, related_name="conversations",
        null=True, blank=True,
    )
    titre = models.CharField(max_length=200, blank=True)
    cree_par = models.CharField(max_length=200, blank=True)

    class Meta:
        ordering = ["-updated_at"]

    def __str__(self) -> str:
        return self.titre or f"Discussion {self.pk}"


class MessageConversation(UUIDModel):
    """Un tour de la discussion : qui a parlé (role) et ce qui a été dit."""

    conversation = models.ForeignKey(
        Conversation, on_delete=models.CASCADE, related_name="messages"
    )
    #: « user » (l'humain) ou « assistant » — mêmes rôles que le modèle attend.
    role = models.CharField(max_length=12)
    contenu = models.TextField()

    class Meta:
        ordering = ["created_at"]

    def __str__(self) -> str:
        return f"{self.role}: {self.contenu[:40]}"


class Evenement(UUIDModel):
    """Un événement sur un message : ouvert, cliqué, a répondu, désinscrit…

    Alimenté par les webhooks Brevo. Les métriques (taux d'ouverture, de
    réponse, de conversion) se calculent à partir de ces lignes — jamais
    stockées à part, pour qu'un recompte donne toujours le même chiffre.
    """

    message = models.ForeignKey(
        Message, on_delete=models.CASCADE, related_name="evenements"
    )
    type = models.CharField(max_length=16, choices=TypeEvenement.choices)
    horodatage = models.DateTimeField()
    #: La charge brute du webhook, pour l'audit : on ne jette pas la source.
    charge = models.JSONField(default=dict, blank=True)

    class Meta:
        ordering = ["-horodatage"]
        indexes = [models.Index(fields=["message", "type"])]

    def __str__(self) -> str:
        return f"{self.message_id} · {self.type}"


class CategorieReponse(models.TextChoices):
    """Ce que dit la réponse, jugé par l'agent (`agents.proposer_la_suite`)."""

    INTERESSE = "interesse", "Intéressé"
    QUESTION = "question", "Pose une question"
    PLUS_TARD = "plus_tard", "Pas maintenant"
    PAS_INTERESSE = "pas_interesse", "Pas intéressé"
    DESINSCRIPTION = "desinscription", "Demande à ne plus recevoir"
    AUTRE = "autre", "Autre"


class Reponse(UUIDModel):
    """Un courriel reçu dans la boîte de la prospection (`prospection.boite`).

    Relevé tel quel, rattaché au prospect par l'adresse de l'expéditeur. Les
    réponses AUTOMATIQUES (absence, accusé de réception, rejet du serveur) sont
    gardées mais n'arrêtent rien et ne se proposent pas à l'agent : un
    « je suis en congés » n'est pas une réponse.
    """

    #: L'en-tête Message-ID du courriel : une réponse relevée deux fois ne
    #: s'enregistre qu'une fois.
    id_courriel = models.CharField(max_length=300, unique=True)
    prospect = models.ForeignKey(
        Prospect, on_delete=models.SET_NULL, related_name="reponses", null=True, blank=True
    )
    #: Le dernier message parti à ce prospect quand la réponse est arrivée.
    message = models.ForeignKey(
        Message, on_delete=models.SET_NULL, related_name="reponses", null=True, blank=True
    )
    expediteur = models.CharField(max_length=254)
    nom_expediteur = models.CharField(max_length=200, blank=True)
    objet = models.CharField(max_length=300, blank=True)
    #: Le texte écrit par la personne, sans la citation de notre message.
    texte = models.TextField(blank=True)
    recue_le = models.DateTimeField()
    automatique = models.BooleanField(default=False)
    #: Ce que le serveur de réception dit de l'expéditeur (SPF/DKIM/DMARC) :
    #: vrai authentifié, faux usurpé, vide inconnu. Une réponse déclarée
    #: usurpée n'a AUCUN effet automatique (`boite.enregistrer`).
    authentifiee = models.BooleanField(null=True, blank=True)
    categorie = models.CharField(max_length=16, choices=CategorieReponse.choices, blank=True)
    resume = models.TextField(blank=True)
    analysee_le = models.DateTimeField(null=True, blank=True)
    #: Lue par un humain : elle quitte la liste « à traiter ».
    traitee_le = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-recue_le"]
        indexes = [models.Index(fields=["traitee_le"])]

    def __str__(self) -> str:
        return f"{self.expediteur} · {self.objet[:40]}"
