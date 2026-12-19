from __future__ import annotations

from decimal import Decimal

from django.db import models

from catalog.models import DeliverableType
from core.models import UUIDModel
from orders.models import Order


class JobStatus(models.TextChoices):
    PENDING = "pending", "En attente"
    RUNNING = "running", "En cours"
    DONE = "done", "Termine"
    FAILED = "failed", "Echec"
    CANCELLED = "cancelled", "Annule"
    # Lot 2 : un chapitre a epuise ses trois tentatives. L'etude est incomplete
    # et le restera sans geste humain. Distinct de FAILED, qui couvre aussi les
    # arrets propres (budget depasse, CHECK INITIAL bloquant) : ici, une
    # alerte admin est levee et AUCUN e-mail client ne peut partir.
    INTERVENTION_REQUISE = "intervention_requise", "Intervention requise"


class ChapterStatus(models.TextChoices):
    PENDING = "pending", "En attente"
    RUNNING = "running", "En cours"
    DONE = "done", "Termine"
    FAILED = "failed", "Echec"
    SKIPPED = "skipped", "Ignore"


class FactKind(models.TextChoices):
    MARKET_SIZE = "market_size", "Taille de marche"
    GROWTH_RATE = "growth_rate", "Taux de croissance"
    CURRENCY = "currency", "Devise"
    ASSUMPTION = "assumption", "Hypothese"
    SOURCE = "source", "Source"
    COMPETITOR = "competitor", "Concurrent"


class QAStatus(models.TextChoices):
    PENDING = "pending", "En attente"
    RUNNING = "running", "En cours"
    PASSED = "passed", "Validé"
    FAILED = "failed", "Echec partiel"
    # Gate de livraison (brief client juillet 2026) : au moins un check
    # bloquant a echoue apres QA -> le document NE PART PAS chez le client.
    # Livraison possible uniquement par action manuelle admin (redeliver).
    BLOCKED = "blocked", "Bloqué par le gate qualité"


class FactProvenance(models.TextChoices):
    # Fait fourni par le client dans le brief (intake Tally / saisie manuelle).
    # Intangible : ne peut JAMAIS etre ecrase par une valeur generee, et tout
    # ecart detecte dans le contenu genere est bloquant (tolerance zero).
    CLIENT = "client", "Brief client"
    # Fait extrait du contenu genere par le modele. Sert uniquement de repere
    # de coherence inter-chapitres ; ne doit jamais etre presente au client
    # comme "fait verrouille du dossier" (brief juillet 2026 : le pipeline
    # consolidait des chiffres hallucines en dogme).
    GENERATED = "generated", "Extrait de la génération"


class GenerationJob(UUIDModel):
    order = models.OneToOneField(Order, on_delete=models.PROTECT, related_name="generation_job")
    deliverable_type = models.CharField(max_length=32, choices=DeliverableType.choices)
    # 24 caracteres : `intervention_requise` en fait 20 (lot 2).
    status = models.CharField(max_length=24, choices=JobStatus.choices, default=JobStatus.PENDING)
    qa_status = models.CharField(
        max_length=16,
        choices=QAStatus.choices,
        default=QAStatus.PENDING,
        help_text="Statut de la passe QA post-génération (correction automatique des chapitres).",
    )
    budget_eur = models.DecimalField(max_digits=8, decimal_places=4, default=Decimal("2.0000"))
    total_cost_eur = models.DecimalField(max_digits=10, decimal_places=4, default=Decimal("0.0000"))
    context_summary = models.TextField(blank=True)
    phase0_plan = models.TextField(blank=True)
    # Brief de recherche web collecté au démarrage du job (vraies sources
    # datées, titres, URLs, extraits). Réinjecté dans le contexte de chaque
    # chapitre pour ancrer les chiffres et alimenter la section Sources avec
    # de VRAIES références (anti-hallucination §6 cadrage). Vide si la
    # recherche web est désactivée (stub) ou n'a rien remonté.
    research_brief = models.TextField(blank=True)
    #: Ce que la relecture finale a lu dans le document ASSEMBLÉ, et ce qu'elle
    #: a fait réécrire (`generation.controle_final.RapportRelecture`). Vide tant
    #: qu'elle n'a pas tourné — un dossier d'avant le 12/09/2026, ou un dossier
    #: qui n'est pas encore arrivé au bout. C'est cette trace que le tableau de
    #: bord affiche entre l'assemblage et l'envoi : sans elle, l'étape existe
    #: dans le code et nulle part pour celui qui regarde le dossier.
    controle_final = models.JSONField(default=dict, blank=True)
    #: La mémoire de l'étude (`generation.memoire`) guide-t-elle ce dossier ?
    #:
    #: Posé UNE FOIS, à la création du dossier, depuis le réglage
    #: `EVKHA_MEMOIRE_ETUDE`. Faux pour tous les dossiers antérieurs : une étude
    #: déjà produite — ou relancée — garde exactement le chemin qui l'a produite
    #: (engagement du 29/09/2026 : aucune étude existante n'est modifiée).
    memoire_active = models.BooleanField(default=False)
    #: La mémoire construite pour ce dossier (faits, décisions), telle que les
    #: chapitres l'ont reçue. Vide tant qu'elle n'est pas construite, et pour
    #: tout dossier sans `memoire_active`.
    memoire_etude = models.JSONField(default=dict, blank=True)
    #: Où l'argent du dossier est parti, poste par poste, en euros
    #: (`generation.cost.inscrire_au_poste`). Vide pour un dossier antérieur
    #: au 19/12/2026 : son coût n'existe que rangé par chapitre.
    depenses_par_poste = models.JSONField(default=dict, blank=True)
    error_message = models.TextField(blank=True)
    started_at = models.DateTimeField(null=True, blank=True)
    completed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self) -> str:
        return f"{self.deliverable_type} - {self.order_id}"


class ChapterGeneration(UUIDModel):
    job = models.ForeignKey(GenerationJob, on_delete=models.CASCADE, related_name="chapters")
    chapter_number = models.PositiveSmallIntegerField()
    chapter_title = models.CharField(max_length=220)
    prompt_key = models.CharField(max_length=160)
    status = models.CharField(
        max_length=16,
        choices=ChapterStatus.choices,
        default=ChapterStatus.PENDING,
    )
    content = models.TextField(blank=True)
    # Lot 2 : sortie STRUCTUREE du chapitre (sections, donnees utilisees,
    # graphiques declares, resume), conforme a generation/chapitres/schema.py.
    # `content` reste rempli — il porte le rendu markdown derive du payload,
    # que la chaine de rendu actuelle sait deja consommer. Vide tant que le
    # chapitre est produit par l'ancien moteur.
    payload = models.JSONField(default=dict, blank=True)
    operational_summary = models.TextField(blank=True)
    input_tokens = models.PositiveIntegerField(default=0)
    output_tokens = models.PositiveIntegerField(default=0)
    cost_eur = models.DecimalField(max_digits=10, decimal_places=4, default=Decimal("0.0000"))
    # Cache de prompt. `ClaudeResult` porte ces deux compteurs depuis le debut et
    # ILS N'ATTEIGNAIENT JAMAIS LA BASE : la console montrait 20 % de succes sur
    # le dossier reel `b561c2d6` et rien n'en restait apres le run. On ne pouvait
    # donc ni mesurer l'economie, ni voir une regression du cache — le cout
    # aurait simplement augmente sans qu'on sache pourquoi.
    #
    # Une ECRITURE de cache coute 25 % de plus qu'un jeton normal, une LECTURE
    # 90 % de moins. Les separer est indispensable : leur somme ne dit rien.
    cache_write_tokens = models.PositiveIntegerField(default=0)
    cache_read_tokens = models.PositiveIntegerField(default=0)
    # Cout des tentatives PERDUES : appels factures par Anthropic dont la reponse
    # a ete rejetee (schema invalide, troncature, conformite). Ils etaient
    # invisibles — six sur le seul chapitre 19 de `b561c2d6`. Compte a part de
    # `cost_eur`, qui reste le cout du travail RETENU : les additionner
    # empecherait de voir ce que la reprise coute vraiment.
    cost_perdu_eur = models.DecimalField(
        max_digits=10, decimal_places=4, default=Decimal("0.0000")
    )
    #: Où en est le chapitre, en mots que le client peut lire en direct :
    #: « redaction », « verification », « ajustement » (une reprise est en
    #: cours), « valide ». Vide tant qu'il n'a pas commencé. Posé par la boucle
    #: de production elle-même (`chapitres/services.py`), jamais déduit par
    #: l'écran — l'écran déduisait, et il affichait « échec » (29/09/2026).
    etape = models.CharField(max_length=16, blank=True, default="")
    retry_count = models.PositiveSmallIntegerField(default=0)
    error_message = models.TextField(blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["job", "chapter_number"],
                name="uniq_chapter_generation_per_job",
            )
        ]
        ordering = ["job", "chapter_number"]

    def __str__(self) -> str:
        return f"Chapitre {self.chapter_number} - {self.chapter_title}"


class SocleStatut(models.TextChoices):
    """Cycle de vie du socle de données (lot 1)."""

    BROUILLON = "brouillon", "Brouillon"
    VALIDE = "valide", "Validé"
    INVALIDE = "invalide", "Invalidé"


class SocleDonnees(UUIDModel):
    """Socle de données verrouillé d'une étude.

    Produit par un premier appel dédié, AVANT toute rédaction. Une fois
    `VALIDE`, il n'est jamais recalculé pendant la génération : les chapitres
    n'ont le droit que de l'exploiter.

    Se substitue à terme à `CoherenceFact`, qui déduit les faits du texte
    après l'avoir écrit. Les deux coexistent le temps de la bascule, pilotée
    par le réglage `EVKHA_SOCLE_ENABLED`.
    """

    job = models.OneToOneField(
        GenerationJob, on_delete=models.CASCADE, related_name="socle"
    )
    version = models.PositiveSmallIntegerField(
        default=1,
        help_text="Incrémentée à chaque régénération explicite du socle.",
    )
    statut = models.CharField(
        max_length=16, choices=SocleStatut.choices, default=SocleStatut.BROUILLON
    )
    contenu = models.JSONField(
        default=dict,
        blank=True,
        help_text=(
            "Socle sérialisé, conforme à generation/socle/schema.py. "
            "Modifiable ici : c'est le point de correction manuelle avant que "
            "l'étude ne se construise sur ces chiffres."
        ),
    )
    motifs_rejet = models.JSONField(
        default=list,
        blank=True,
        help_text="Motifs du dernier refus de validation. Vide si le socle est valide.",
    )
    tentatives = models.PositiveSmallIntegerField(
        default=0, help_text="Nombre d'appels au modèle consommés pour produire ce socle."
    )
    corrige_manuellement = models.BooleanField(
        default=False,
        help_text="Vrai si un humain a modifié le contenu après la génération.",
    )
    valide_at = models.DateTimeField(null=True, blank=True)
    input_tokens = models.PositiveIntegerField(default=0)
    output_tokens = models.PositiveIntegerField(default=0)
    cost_eur = models.DecimalField(max_digits=10, decimal_places=4, default=Decimal("0.0000"))

    class Meta:
        ordering = ["-created_at"]
        verbose_name = "Socle de données"
        verbose_name_plural = "Socles de données"

    def __str__(self) -> str:
        nb = len(self.contenu.get("donnees", [])) if isinstance(self.contenu, dict) else 0
        return f"Socle v{self.version} ({self.statut}) — {nb} donnée(s)"

    @property
    def est_verrouille(self) -> bool:
        return self.statut == SocleStatut.VALIDE


class CoherenceFact(UUIDModel):
    job = models.ForeignKey(GenerationJob, on_delete=models.CASCADE, related_name="coherence_facts")
    kind = models.CharField(max_length=32, choices=FactKind.choices)
    key = models.CharField(max_length=120)
    # Texte, et non 500 signes : une réponse libre du client (« apport ») fait
    # souvent davantage, et la troncature coupait la phrase qui portait le
    # montant — « 1600e ont déjà été investis », en fin de réponse. Le gate
    # comparait alors le document à une référence amputée (BP `256e63d8`,
    # corpus du 14/09/2026 ; règle 3 appliquée aux données).
    value = models.TextField()
    source_chapter_number = models.PositiveSmallIntegerField(null=True, blank=True)
    is_locked = models.BooleanField(default=True)
    provenance = models.CharField(
        max_length=16,
        choices=FactProvenance.choices,
        default=FactProvenance.GENERATED,
        help_text=(
            "Origine du fait : brief client (intangible, priorite absolue) "
            "ou extraction du contenu genere (repere de coherence)."
        ),
    )

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["job", "kind", "key"],
                name="uniq_coherence_fact_per_job_kind_key",
            )
        ]
        ordering = ["job", "kind", "key"]

    def __str__(self) -> str:
        return f"{self.kind}:{self.key}"


class StatutLecture(models.TextChoices):
    LU = "lu", "Lu en entier"
    TRONQUE = "tronque", "Lu en partie"
    ILLISIBLE = "illisible", "Illisible"
    NON_LU = "non_lu", "Format non lu"


class DocumentClientLu(UUIDModel):
    """Un document déposé par le client, tel que la génération l'a lu.

    Dossier `f7f2fad9` (08/09/2026) : la cliente avait joint son prévisionnel
    et une étude de marché régionale. Aucun livrable ne lisait les pièces
    jointes ; le modèle a comblé le vide avec un marché national « estimé à
    900 millions d'euros », sans source, et un objectif qui était en fait le
    chiffre d'affaires actuel. Ce modèle est la trace de ce qui a été lu, et de
    ce qui ne l'a PAS été — un document écarté se voit, il ne disparaît pas.

    Le texte vit ici pour qu'une relance relise exactement la même matière que
    le premier passage. Il s'efface avec la pièce jointe (`organisations/purge`)
    : la rétention de douze mois vaut pour le contenu, pas seulement pour le
    fichier. La ligne, elle, reste — elle dit ce qui a été lu.
    """

    job = models.ForeignKey(
        GenerationJob, on_delete=models.CASCADE, related_name="documents_client"
    )
    piece = models.ForeignKey(
        "organisations.PieceJointe", on_delete=models.SET_NULL,
        null=True, blank=True, related_name="+",
    )
    ordre = models.PositiveSmallIntegerField(default=0)
    nom = models.CharField(max_length=200)
    depose_le = models.DateTimeField(null=True, blank=True)
    statut = models.CharField(max_length=12, choices=StatutLecture.choices)
    #: Ce que l'extraction a produit, et ce qui en a été gardé pour le modèle.
    caracteres_extraits = models.PositiveIntegerField(default=0)
    caracteres_retenus = models.PositiveIntegerField(default=0)
    #: Pourquoi un document n'est pas lu, ou pas en entier. Lu par un humain.
    motif = models.CharField(max_length=300, blank=True)
    texte = models.TextField(blank=True)
    #: La pièce jointe a été supprimée : son texte est parti avec elle.
    texte_efface_le = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["job", "ordre"]

    def __str__(self) -> str:
        return f"{self.nom} ({self.statut})"
