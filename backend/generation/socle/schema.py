"""Schéma typé du socle de données. Toute réponse du modèle est validée ici.

Principe : une réponse invalide déclenche une nouvelle tentative, jamais un
passage en force. C'est la différence de fond avec le moteur actuel, qui
extrait ce qu'il peut de la prose et se tait sur le reste.
"""
from __future__ import annotations

import copy
import re
from collections import Counter
from collections.abc import Mapping, Sequence
from datetime import date
from typing import Any

from pydantic import (
    BaseModel,
    Field,
    TypeAdapter,
    ValidationError,
    field_validator,
    model_validator,
)

from core.numbers import to_base_units

from .referentiel import (
    FamilleUnite,
    Fiabilite,
    Perimetre,
    definition,
    identifiants_obligatoires,
    identifiants_pour,
)

# ── Unités canoniques ────────────────────────────────────────────────────────
# La magnitude (k, M, Md) est traitée SÉPARÉMENT de la devise : c'est ce qui
# évite de redéclarer ici la liste des devises de `core/numbers.py`
# (CLAUDE.md, règle 5 : une seule source par vérité).

_DEVISES = ("EUR", "USD", "GBP", "CHF", "XOF", "XAF", "CAD", "AED", "MAD", "TND")
_MAGNITUDES: dict[str, float] = {"": 1.0, "k": 1e3, "M": 1e6, "Md": 1e9}

#: Unités acceptées hors monétaire.
_UNITES_NON_MONETAIRES: dict[FamilleUnite, tuple[str, ...]] = {
    FamilleUnite.POURCENTAGE: ("%",),
    FamilleUnite.EFFECTIF: ("unite", "millier", "million"),
    FamilleUnite.DUREE: ("jours", "mois", "annees"),
    FamilleUnite.RATIO: ("ratio", "note_sur_5", "note_sur_10"),
}


def unites_monetaires() -> tuple[str, ...]:
    """Toutes les combinaisons magnitude × devise, ex. `MdEUR`, `kEUR`, `USD`."""
    return tuple(
        f"{magnitude}{devise}"
        for devise in _DEVISES
        for magnitude in ("", "k", "M", "Md")
    )


#: Symbole d'affichage d'une devise. Seules celles qui en ont un y figurent :
#: le franc CFA s'écrit « FCFA », pas avec un signe, et inventer un symbole
#: serait pire que garder le code.
_SYMBOLE_DEVISE: dict[str, str] = {
    "EUR": "€", "USD": "$", "GBP": "£", "XOF": "FCFA", "XAF": "FCFA",
}

#: Unités non monétaires telles qu'un lecteur les lit.
_UNITE_LISIBLE: dict[str, str] = {
    "unite": "", "millier": "milliers", "million": "millions",
    "annees": "ans", "note_sur_5": "/5", "note_sur_10": "/10", "ratio": "",
}


#: Le singulier des unités qui s'accordent. En français le pluriel commence à
#: deux : « 1 an », « 1,5 an », « 2 ans ».
#:
#: Étude de marché `8d7c66a6` (10/12/2026) : le socle affichait « 1 ans » au
#: rédacteur, qui l'a recopié — « renouvelé chaque 1 ans », « cycles de 1 ans ».
#: Le relecteur l'a relevé trois fois, et la réécriture ne pouvait rien : la
#: faute venait de cette table, pas du texte. Deux blocs sont restés bloqués
#: pour elle seule. Dérivé de la table du pluriel, jamais listé à part.
def _singulier(lisible: str) -> str:
    return lisible[:-1] if lisible.endswith("s") and lisible.isalpha() else lisible


def unite_lisible(unite: str, valeur: float | None = None) -> str:
    """L'unité telle qu'elle doit APPARAÎTRE dans le document.

    `valeur` : quand elle est donnée, l'unité s'accorde avec elle.

    `MdEUR` → `Md€`, `MEUR` → `M€`, `kEUR` → `k€`, `annees` → `ans`.

    ## Pourquoi cette fonction existe

    Retour de la cliente du 09/08/2026 : « remplacer les unités techniques comme
    MEUR par des formats plus simples : 6,8 Md€, 1,02 Md€, 600 k€ ».

    `MdEUR` est une notation de STOCKAGE : elle sépare la magnitude de la devise
    pour que les conversions soient possibles sans ambiguïté. Elle n'a aucune
    raison d'atteindre le lecteur — pas plus que le nom d'un identifiant.

    Elle vit ICI, à côté des unités qu'elle traduit, et pas dans le rendu Word :
    la ligne du socle injectée dans le prompt en a besoin AUSSI, sinon le modèle
    recopie `MEUR` dans sa prose et aucun rendu ne le rattrape (règle 5).
    """
    decompose = _decomposer_unite_monetaire(unite)
    if decompose is not None:
        magnitude, devise = decompose
        return f"{magnitude}{_SYMBOLE_DEVISE.get(devise, devise)}"
    lisible = _UNITE_LISIBLE.get(unite, unite)
    # Sur le nombre tel qu'il sera ÉCRIT : 1,9999 s'affiche « 2 », donc « 2 ans ».
    if valeur is not None and unite in _UNITE_LISIBLE and round(abs(valeur), 3) < 2:
        return _singulier(lisible)
    return lisible


#: Les échelles qu'un business plan écrit, de la plus grande à la plus petite.
_ECHELLES: tuple[tuple[float, str], ...] = ((1e9, "Md"), (1e6, "M"))


def _nombre_francais(valeur: float) -> str:
    """« 16.5 » → « 16,5 » ; « 320000.0 » → « 320 000 » ; « 1.02 » → « 1,02 ».

    La précision du nombre est CELLE QU'IL PORTE, jamais un arrondi imposé :
    la cliente cite « 1,02 Md€ » parmi les formats qu'elle attend, et une
    version qui forçait une décimale l'aurait écrit « 1,0 Md€ ».
    """
    if valeur == int(valeur):
        return f"{int(valeur):,}".replace(",", " ")
    texte = f"{valeur:,.3f}".rstrip("0").rstrip(".")
    return texte.replace(",", " ").replace(".", ",")


#: Le même formateur, exposé aux figures et aux tableaux de repli : ils
#: écrivaient leurs nombres pour leur compte, en `:g` (« 1.5e+06 ») ou avec
#: une espace sécable (relecture du 26/09/2026, règle 5).
nombre_francais = _nombre_francais

#: L'espace entre un nombre et son unité, comme entre ses groupes de milliers :
#: insécable, pour que « 12 500 € » ne se coupe jamais en fin de ligne.
INSECABLE = "\u00a0"


def _au_centime(nombre: str) -> str:
    """« 12,5 » → « 12,50 » : un montant en euros qui a des centimes les écrit
    tous les deux. Un entier reste entier ; rien n'est arrondi."""
    entier, virgule, decimales = nombre.partition(",")
    return f"{entier},{decimales}0" if virgule and len(decimales) == 1 else nombre


def montant_lisible(valeur: float, unite: str) -> str:
    """La valeur ET son unité telles qu'elles doivent APPARAÎTRE.

    ## Le défaut, mesuré

    `unite_lisible` traduisait déjà `MdEUR` en `Md€`, à la demande de la
    cliente du 09/08/2026 : « remplacer les unités techniques comme MEUR par
    des formats plus simples : 6,8 Md€, 1,02 Md€, 600 k€ ». L'unité a été
    traduite ; **la valeur, elle, n'a jamais été mise à l'échelle**.

    Le socle écrivait donc au modèle `= 16500000000.0 €`, et le modèle
    recopiait consciencieusement. Le business plan 73dde3ab du 17/08/2026
    portait « un secteur qui pèse 16 500 000 000 euros » — cinq fois. Aucun
    document financier n'écrit un nombre à dix chiffres ; il écrit 16,5 Md€.
    Personne ne l'avait signalé parce que le chiffre était JUSTE : seule sa
    forme était illisible, et aucun contrôle ne juge la forme d'un nombre.

    ## Pourquoi on ne convertit pas toujours

    Une conversion qui arrondit change la donnée. « 3 287 400 € » deviendrait
    « 3,3 M€ », et un chapitre qui recalcule à partir de là diverge de celui
    qui a lu la valeur exacte — c'est un défaut d'incohérence fabriqué par le
    confort de lecture.

    On ne convertit donc que si la valeur s'écrit EXACTEMENT à la nouvelle
    échelle avec au plus une décimale. 16,5 Md€ oui ; 3 287 400 € reste tel
    quel. Rien ne se perd, et ce qui reste long est long parce qu'il le doit.

    ## L'espace avant l'unité, et les centimes (30/09/2026)

    Business plan ÉCLORE `28a257bf` : plus de sept cents espaces ORDINAIRES
    entre un nombre et « € » ou « % » — le montant en bout de ligne, « € » au
    début de la suivante —, et un montant à une décimale (« 12,5 € ») à côté
    de montants au centime dans le même tableau.
    Les deux venaient d'ici : l'espace avant l'unité était sécable, et un
    montant en euros à une décimale perdait son zéro de centimes. La cliente :
    « espace insécable avant % et €, arrondi identique pour tous les montants
    d'un même tableau ». L'espace est désormais `INSECABLE`, comme celle des
    milliers ; un montant à l'unité de base s'écrit au centime dès qu'il en a
    (« 12,50 € »), sans rien arrondir — trois décimales restent trois.
    """
    decompose = _decomposer_unite_monetaire(unite)
    if decompose is None:
        lisible = unite_lisible(unite, valeur)
        return f"{_nombre_francais(valeur)}{INSECABLE}{lisible}".rstrip(INSECABLE)

    magnitude, devise = decompose
    symbole = _SYMBOLE_DEVISE.get(devise, devise)
    if magnitude:
        # Déjà exprimée à une échelle (`MdEUR`) : la valeur lui correspond —
        # sauf si elle est PETITE devant elle. 0,0003 MdEUR s'écrivait
        # « 0 Md€ » (trois décimales au plus) : le modèle lisait « SOM = 0 Md€ »
        # dans son prompt, et l'annexe imprimait un faux zéro (29/09/2026,
        # rendu du business plan ÉCLORE). On repasse alors par l'unité de base,
        # et la boucle ci-dessous choisit l'échelle qui ne perd rien.
        if valeur != 0 and (abs(valeur) < 1 or round(valeur, 3) != valeur):
            en_base = valeur_en_unites_de_base(valeur, unite)
            if en_base is not None:
                return montant_lisible(en_base[0], devise)
        return f"{_nombre_francais(valeur)}{INSECABLE}{magnitude}{symbole}"

    for seuil, prefixe in _ECHELLES:
        if abs(valeur) < seuil:
            continue
        reduit = round(valeur / seuil, 1)
        if abs(reduit * seuil - valeur) < 1.0:
            return f"{_nombre_francais(reduit)}{INSECABLE}{prefixe}{symbole}"
    return f"{_au_centime(_nombre_francais(valeur))}{INSECABLE}{symbole}"


#: En deçà, aucune écriture décimale ne montre un chiffre significatif : on dit
#: le seuil plutôt que d'écrire un zéro qui serait faux.
_PLUS_PETIT_POURCENTAGE = 0.001


def pourcentage_lisible(valeur: float, decimales: int = 0) -> str:
    """Un taux tel qu'il doit APPARAÎTRE. Un taux non nul ne s'écrit jamais « 0 % ».

    ## Le défaut, mesuré

    Étude de marché à l'export, relevée par la cliente le 26/10/2026 : « un
    taux de capture de 0,009 % s'affiche "0 %" à deux endroits ».

    Le rendu Word écrivait ses étiquettes de répartition en `f"{part:.0f} %"`.
    Sur 0,009, cela donne « 0 % » — et le document AFFIRME alors que le projet
    ne capte rien, ce qui est faux, et ce qui vide de son sens tout le
    raisonnement qui s'appuie dessus. Un zéro n'est pas un arrondi : c'est une
    autre affirmation.

    C'est exactement le défaut que `montant_lisible` traite déjà pour les
    montants depuis le 29/09/2026 (« SOM = 0 Md€ » pour 480 000 €), sur une
    autre grandeur. La règle 4 demandait de fermer la classe ; elle ne l'était
    qu'à moitié.

    ## Ce que fait la fonction

    `decimales` est la précision VOULUE, celle qui rend une étiquette lisible.
    Elle n'est augmentée que si l'arrondi à ce niveau efface un taux non nul :
    on descend alors jusqu'au premier chiffre significatif. En deçà de
    0,001 %, aucune écriture décimale n'en montre : on écrit « < 0,001 % »,
    qui est vrai, plutôt qu'un zéro qui ne l'est pas.
    """
    if valeur == 0:
        return f"0{INSECABLE}%"
    precision = max(decimales, 0)
    # On descend jusqu'à ce que l'arrondi soit FIDÈLE, pas seulement non nul.
    #
    # La première version s'arrêtait dès que l'arrondi cessait de valoir zéro.
    # 0,009 % devenait donc « 0,01 % » : le premier chiffre significatif — le
    # 9 — disparaissait quand même, arrondi en 1. Relecture du 26/10/2026 : la
    # consigne `5 bis` ordonne au rédacteur d'écrire « 0,009 % », et le rendu
    # Word en écrivait « 0,01 % ». Deux valeurs pour une même grandeur dans un
    # document, sur le chiffre que la cliente venait de signaler.
    #
    # `_nombre_francais` ne rend que trois décimales : chercher plus loin
    # produirait « 0 » à nouveau, par l'autre bout.
    while precision < 3 and (
        round(valeur, precision) == 0
        or abs(round(valeur, precision) - valeur) > abs(valeur) * 0.1
    ):
        precision += 1
    if round(valeur, precision) == 0:
        # « -< 0,001 % » se lit « moins inférieur à ». Un taux négatif minuscule
        # se borne par le haut : il est SUPÉRIEUR à −0,001 %.
        if valeur < 0:
            return f"> -0,001{INSECABLE}%"
        return f"< 0,001{INSECABLE}%"
    return f"{_nombre_francais(round(valeur, precision))}{INSECABLE}%"


def unites_autorisees(famille: FamilleUnite) -> tuple[str, ...]:
    if famille is FamilleUnite.MONETAIRE:
        return unites_monetaires()
    return _UNITES_NON_MONETAIRES[famille]


def famille_de_l_unite(unite: str) -> FamilleUnite | None:
    """Famille d'une unité, ou None si l'unité n'est pas reconnue.

    La question « ces chiffres sont-ils des notes ? » se pose au rendu comme à
    la validation. Elle se répond depuis l'unité elle-même, jamais depuis une
    seconde table : dupliquer la correspondance ferait diverger les deux
    lectures (règle 5).
    """
    for famille, unites in _UNITES_NON_MONETAIRES.items():
        if unite in unites:
            return famille
    return FamilleUnite.MONETAIRE if unite in unites_monetaires() else None


def unites_hint(famille: FamilleUnite) -> str:
    """Formulation courte des unités admises, destinée au prompt.

    La liste monétaire complète fait 40 entrées : l'énumérer en entier
    gonflerait le prompt sans rien apprendre au modèle.
    """
    if famille is FamilleUnite.MONETAIRE:
        return "montant — EUR, kEUR, MEUR, MdEUR (ou USD, GBP, CHF, XOF… même forme)"
    # Séparateur virgule, jamais la barre verticale : celle-ci délimite déjà
    # les colonnes de la ligne de référentiel dans le prompt.
    return ", ".join(_UNITES_NON_MONETAIRES[famille])


def _decomposer_unite_monetaire(unite: str) -> tuple[str, str] | None:
    """`MdEUR` -> (`Md`, `EUR`). None si l'unité n'est pas monétaire."""
    for devise in _DEVISES:
        if unite.endswith(devise):
            magnitude = unite[: -len(devise)]
            if magnitude in _MAGNITUDES:
                return magnitude, devise
    return None


def valeur_en_unites_de_base(valeur: float, unite: str) -> tuple[float, str] | None:
    """Ramène un montant à son unité de base. Retourne (valeur, devise).

    None si l'unité n'est pas monétaire : deux grandeurs non monétaires ne se
    comparent pas de la même façon.
    """
    decomposition = _decomposer_unite_monetaire(unite)
    if decomposition is None:
        return None
    magnitude, devise = decomposition
    # `to_base_units` porte la connaissance des magnitudes du pipeline ;
    # on lui délègue plutôt que de refaire la multiplication ici.
    mots = {"": None, "k": None, "M": "millions", "Md": "milliards"}[magnitude]
    base = to_base_units(valeur, mots) if mots else valeur * _MAGNITUDES[magnitude]
    return base, devise


# ── Blocs du socle ───────────────────────────────────────────────────────────


class Zone(BaseModel):
    """Zone géographique de l'étude. `pays` est la seule donnée obligatoire."""

    model_config = {"extra": "forbid"}

    pays: str = Field(min_length=1)
    region: str = ""
    ville: str = ""


#: Ce qui dit qu'une donnée MANQUE. Source unique : le contrôle des valeurs
#: nulles du livrable (`verification.controles`) l'importe d'ici.
DONNEE_MANQUANTE = re.compile(
    r"(?i)[àa]\s+pr[ée]ciser|[àa]\s+d[ée]finir|[àa]\s+confirmer|non\s+mesur|"
    # « n.c. » est un MOT : sans `\b` devant, « aucune cotisation. C'est »
    # se lisait « n. C » — business plan de test `29d59ae9` (19/11/2026),
    # 18.x, un zéro pourtant dit « nul » accusé d'être une donnée manquante.
    r"non\s+disponible|non\s+renseign|non\s+communiqu|inconnu|\bn\.?\s?c\.?\b"
)


#: « — révisé depuis l'étude précédente, qui retenait X », « — repris à
#: l'identique » : la note qui clôt un libellé. Un tiret encadré d'espaces la
#: sépare du nom ; « mi-temps » ou « e-commerce » n'en sont pas.
_MENTION_DE_REVISION = re.compile(
    r"(?i)\s+[—–-]\s+((?:r[ée]vis[ée]e?s?|repris(?:e|es)?|reprise)\b.*)$", re.DOTALL
)
_REPRIS_A_L_IDENTIQUE = re.compile(r"(?i)[àa] l['’]identique|sans changement|inchang[ée]")


class DonneeSocle(BaseModel):
    """Un chiffre de référence, adressable par son identifiant."""

    model_config = {"extra": "forbid"}

    id: str = Field(min_length=1)
    libelle: str = Field(min_length=1)
    valeur: float
    unite: str = Field(min_length=1)
    annee: int = Field(ge=1990, le=2100)
    perimetre: Perimetre
    source: str = ""
    fiabilite: Fiabilite
    #: Identifiants dont cette donnée découle. Vide pour une donnée primaire.
    #: Hypothèse validée le 29/07/2026 : les chiffres dérivés (ratios, seuils,
    #: scénarios) sont autorisés mais doivent déclarer leur filiation, sans quoi
    #: la passe de vérification du lot 4 ne peut pas les distinguer d'une
    #: hallucination.
    derivee_de: list[str] = Field(default_factory=list)

    @model_validator(mode="before")
    @classmethod
    def _un_denombrement_s_ecrit_en_unites(cls, valeurs: Any) -> Any:
        """Ramène un effectif exprimé en `millier`/`million` à son compte réel.

        ## Le défaut, mesuré sur un business plan livré

        13/08/2026, retour de la cliente : « le document écrit à de très
        nombreuses reprises 50 000 milliers de cibles, puis interprète cela
        comme 50 000 000, et calcule 102 / 50 000 000 = 0,000204 % ». Répété
        DOUZE fois, pages 11, 12, 15, 20, 22, 38, 41, 43, 46.

        Il n'y a pas cinquante millions de créateurs d'entreprise en France. Le
        modèle voulait dire 50 000 cibles ; il a choisi l'unité `millier` en
        gardant le compte entier, et l'affichage a multiplié par mille.

        ## Pourquoi convertir plutôt que refuser

        L'unité `millier` pour un DÉNOMBREMENT est un piège que nous avons
        tendu : « 50 000 » est aussi lisible que « 50 milliers », et proposer
        les deux écritures invite exactement cette confusion. Un refus ferait
        perdre un chapitre là où la valeur réelle est connue sans ambiguïté —
        le compte est le nombre, quelle que soit l'échelle choisie pour le dire.

        Un effectif se stocke donc TOUJOURS en unités absolues. Les magnitudes
        restent acceptées à l'entrée pour ne pas casser les socles existants,
        et sont converties ici, une fois pour toutes.
        """
        if not isinstance(valeurs, dict):
            return valeurs
        unite = str(valeurs.get("unite", "")).strip()
        facteur = {"millier": 1_000.0, "million": 1_000_000.0}.get(unite)
        if facteur is None:
            return valeurs
        try:
            valeurs["valeur"] = float(valeurs.get("valeur", 0)) * facteur
        except (TypeError, ValueError):
            return valeurs
        valeurs["unite"] = "unite"
        return valeurs

    @model_validator(mode="before")
    @classmethod
    def _la_revision_se_dit_dans_la_source(cls, valeurs: Any) -> Any:
        """Une mention de révision quitte le libellé ; reprise à l'identique, elle sort.

        Business plan de test `29d59ae9` (19/11/2026) : le libellé d'une donnée
        héritée, imprimé tel quel à l'annexe des chiffres et dans un tableau,
        finissait par « — révisé depuis le livrable business_plan déjà
        produit, repris à l'identique ». Une note de travail, contradictoire
        (« révisé », « à l'identique »), qui portait le code interne du
        livrable. Le libellé dit ce que le chiffre mesure ; l'écart à une étude
        précédente se dit dans la source (`heritage._bloc`).

        Réparation déterministe, à la lecture : elle vaut aussi pour les socles
        déjà enregistrés, que chaque rendu relit par ce modèle.
        """
        if not isinstance(valeurs, dict):
            return valeurs
        libelle = str(valeurs.get("libelle", ""))
        trouve = _MENTION_DE_REVISION.search(libelle)
        if trouve is None or trouve.start() == 0:
            return valeurs
        mention = trouve.group(1).strip(" .;")
        source = str(valeurs.get("source") or "").strip()
        if _REPRIS_A_L_IDENTIQUE.search(mention):
            valeurs["libelle"] = libelle[: trouve.start()].rstrip(" ,;")
        elif source:
            # Jamais dans une source VIDE : une note de révision n'est pas une
            # source, et une donnée observée sans source doit rester refusée
            # (`_controler_source`, relecture du diff du 21/11/2026).
            mention = re.sub(r"\b(?:le |du )?livrable \w+_\w+", "l'étude précédente", mention)
            valeurs["libelle"] = libelle[: trouve.start()].rstrip(" ,;")
            valeurs["source"] = f"{source} ; {mention}"
        return valeurs

    @model_validator(mode="after")
    def _controler_source(self) -> DonneeSocle:
        if self.fiabilite is Fiabilite.OBSERVEE and not self.source.strip():
            msg = (
                f"`{self.id}` est déclarée observée mais n'a pas de source. "
                "Une donnée observée sans source est une estimation qui s'ignore."
            )
            raise ValueError(msg)
        if self.id in self.derivee_de:
            msg = f"`{self.id}` ne peut pas dériver d'elle-même."
            raise ValueError(msg)
        return self


class SegmentClientele(BaseModel):
    model_config = {"extra": "forbid"}

    nom: str = Field(min_length=1)
    description: str = ""
    besoin_dominant: str = ""
    part_estimee: float | None = Field(default=None, ge=0, le=100)


class Critere(BaseModel):
    """Un axe de notation, défini UNE FOIS pour toute l'étude.

    ## Pourquoi la définition des bornes est obligatoire

    La cliente a demandé « une échelle de notation reproductible de 1 à 5 ».
    Reproductible veut dire qu'un lecteur qui reprend la grille retrouve les
    mêmes notes. Une note sans barème n'est pas une mesure, c'est une opinion
    chiffrée — exactement le « chiffre inventé » que le socle entier existe
    pour empêcher.

    `note_1` et `note_5` sont donc exigés, et un socle qui note sans définir
    est refusé. C'est un coût de reprise assumé : une grille absente rend
    ininterprétables les quarante notes qui en dépendent.
    """

    model_config = {"extra": "forbid"}

    #: Code court cité par les figures (`prix`, `couverture_service`).
    code: str = Field(min_length=1)
    intitule: str = Field(min_length=1)
    #: Ce que vaut la note la plus basse, puis la plus haute. Le barème.
    note_1: str = Field(min_length=1)
    note_5: str = Field(min_length=1)

    @field_validator("code", mode="before")
    @classmethod
    def _normaliser_code(cls, v: Any) -> str:
        """Le modèle produit parfois des codes avec majuscules ou espaces.

        Lot 85 : plutôt que rejeter le socle entier (et gaspiller 3 tentatives),
        on normalise automatiquement en snake_case ASCII.
        """
        import re as _re  # noqa: PLC0415
        import unicodedata as _ud  # noqa: PLC0415

        s = str(v).strip().lower()
        s = _ud.normalize("NFKD", s).encode("ascii", "ignore").decode()
        s = _re.sub(r"[^a-z0-9]+", "_", s).strip("_")
        if not s or not s[0].isalpha():
            s = "c_" + s
        return s[:40]


class NoteConcurrent(BaseModel):
    """La note d'un acteur sur UN critère. Bornes tenues par le contrat."""

    model_config = {"extra": "forbid"}

    #: `code` d'un critère de `Socle.grille_notation`.
    critere: str = Field(min_length=1)
    note: int = Field(ge=1, le=5)

    @field_validator("critere", mode="before")
    @classmethod
    def _normaliser_critere(cls, v: Any) -> str:
        return Critere._normaliser_code(v)


#: Ce qui distingue une ENTREPRISE d'un TYPE d'acteur : un domaine.
#:
#: Au niveau du MODULE, et pas dans le corps du modele : pydantic traite un
#: attribut de classe prefixe d'un souligne comme un attribut prive, et la
#: recherche rendait alors faux sur « ey.com » comme sur « non communique ».
#: Un controle qui repond toujours non ne controle rien (regle 1) — celui-ci
#: a ete pris en defaut par sa propre contre-epreuve avant d'exister.
_DOMAINE_WEB = re.compile(r"[a-z0-9][a-z0-9-]+\.(?:[a-z]{2,})", re.IGNORECASE)


class Concurrent(BaseModel):
    """Un acteur de la base consolidée concurrents.

    Les champs suivent le POINT DE CONTRÔLE « BASE CONSOLIDÉE CONCURRENTS » du
    cahier des charges Étude de la concurrence, qui en impose neuf. Le modèle
    n'en portait que quatre — nom, type, positionnement, source — et le chapitre
    6 (estimation des chiffres d'affaires et parts de marché) était donc
    impossible par construction : il exige un CA par acteur, sa méthode
    d'estimation et son niveau de fiabilité, qu'aucun champ ne pouvait recevoir.

    `methode_estimation` est le champ porteur : c'est lui qui rend l'étape
    d'estimation exécutable pour un acteur dont le CA n'est pas publié.
    """

    model_config = {"extra": "forbid"}

    nom: str = Field(min_length=1)
    type: str = "direct"  # direct | indirect
    emplacement: str = ""
    structure: str = ""
    positionnement: str = ""
    site_web: str = ""
    #: Montant + année, ou la mention « non publié ». Jamais un chiffre nu.
    ca_connu: str = ""
    #: D'où vient le CA ci-dessus. Vide si non publié.
    ca_source: str = ""
    #: Comment estimer le CA quand il n'est pas publié : trafic, volume, prix
    #: moyen, nombre de points de vente... C'est l'entrée du chapitre 6.
    methode_estimation: str = ""
    fiabilite: str = ""
    source: str = ""
    #: Notes de cet acteur, une par critère de `Socle.grille_notation`.
    #:
    #: C'est CE champ qui alimente les radars et les cartes de positionnement.
    #: Sans lui, `donnees_graphiques` n'a aucune coordonnée à placer : le
    #: dossier `5892daa5` (10/08/2026) a perdu onze figures sur quinze pour
    #: cette seule raison, et s'est fait bloquer au plancher de figures avec
    #: quatre visuels pour dix-sept attendus.
    #:
    #: ## Pourquoi une LISTE et non un dictionnaire
    #:
    #: La première version portait `dict[str, int]`. Le schéma d'outil la rend
    #: en `additionalProperties`, c'est-à-dire un objet sans forme annoncée — et
    #: le modèle ne l'a pas remplie. Mesuré sur `6a44baff` (10/08/2026) : les
    #: QUATRE critères de la grille étaient produits, corrects et définis, et
    #: pas un seul acteur n'était noté. Le socle a été refusé trois fois, et
    #: l'étude est morte avant son premier chapitre.
    #:
    #: Une liste d'objets nommés se voit dans le schéma, donc se remplit.
    notes: list[NoteConcurrent] = Field(default_factory=list)

    @model_validator(mode="after")
    def _controler_notes(self) -> Concurrent:
        vus = Counter(note.critere for note in self.notes)
        doublons = sorted(code for code, n in vus.items() if n > 1)
        if doublons:
            msg = f"{self.nom} : {', '.join(doublons)} noté(s) plusieurs fois."
            raise ValueError(msg)
        return self

    @property
    def est_identifie(self) -> bool:
        """Cet acteur est-il une entreprise qu'un lecteur peut aller voir ?

        ## Le défaut mesuré

        Étude de concurrence `3a4df56c`, 17/08/2026. Sur onze « concurrents »,
        SIX sont des catégories de marché : « Agence IA générique (Lyon) »,
        « Cabinet de conseil IA packagé pour PME (Nantes) », « Consultant
        indépendant IA/no-code »… Leur colonne source le dit sans détour —
        « non communiqué (recherche par catégorie) » — et le chapitre Sources
        l'écrit noir sur blanc : « faute de nom individuel vérifiable ».

        Ils reçoivent pourtant tout ce qu'on donne à une entreprise observée :

            | Agence IA générique (Lyon) | 130 000 | 0,015 % |
            | Agence IA générique (Lyon) | 95 000 | 130 000 | +37 % |

        Un chiffre d'affaires, une croissance, une part de marché. Sur une
        entreprise qui n'existe pas. La cliente : « en réalité, l'étude ne
        compare pas 11 concurrents identifiés ».

        ## Ce que cette propriété permet, et ce qu'elle n'interdit pas

        Un type d'acteur a sa place dans une étude de concurrence : il décrit
        une zone du marché. Ce qu'il ne peut pas porter, c'est une donnée
        OBSERVÉE — on n'observe pas une catégorie. Voir `_bloc_concurrents`,
        qui cesse de lui demander une estimation de chiffre d'affaires.
        """
        return bool(_DOMAINE_WEB.search(self.site_web or ""))

    @property
    def domaine(self) -> str:
        """Le domaine RACINE de cet acteur, ou la chaîne vide.

        Sert à reconnaître deux OFFRES d'une même entreprise
        (`offres_du_meme_groupe`), et c'est pour cela qu'il faut la RACINE.

        La première version rendait la première correspondance trouvée. Elle
        lisait donc « www.ey » dans « https://www.ey.com/fr_fr/… » et « ey.com »
        dans « ey.com, page conseil » — deux clés différentes pour un même
        cabinet, écrit de deux façons dans la même base. Le regroupement aurait
        échoué exactement sur le cas qui l'a fait écrire. Sa contre-épreuve l'a
        montrée avant la production, cette fois-ci.

        On prend donc l'hôte, puis ses deux derniers segments :
        « www2.deloitte.com/fr » → « deloitte.com ».

        Sauf quand ces deux segments ne sont qu'un SUFFIXE de pays (« com.hk »,
        « co.jp », « com.tw ») : il n'y a alors aucun nom dedans, et on remonte
        d'un segment. Business plan de test `ac010864` (16/11/2026) :
        `citysuper.com.hk`, `mymarket.com.hk` et `terroirs.com.hk` rendaient
        tous « com.hk », et la consigne ordonnait au rédacteur de compter ces
        trois entreprises de Hong Kong pour UN concurrent — « City'Super
        (groupe com.hk) » dans le document. C'est aussi l'origine du « même
        groupe com.sg » relevé le 06/11 sur `6616a393`.
        """
        trouve = _DOMAINE_WEB.search(self.site_web or "")
        if not trouve:
            return ""
        # L'hôte s'arrête au premier séparateur : chemin, espace, virgule.
        hote = re.split(r"[/\s,;)]", self.site_web[trouve.start():], maxsplit=1)[0]
        segments = [s for s in hote.lower().strip(".").split(".") if s]
        if len(segments) < 2:
            return ""
        # La liste des terminaisons a UNE source (règle 5) : le contrôle des
        # adresses. Import tardif — ce module-là lit le socle.
        from ..checks_post_rendu import _est_un_suffixe  # noqa: PLC0415

        garde = 2
        while garde < len(segments) and _est_un_suffixe(".".join(segments[-garde:])):
            garde += 1
        racine = ".".join(segments[-garde:])
        # Un hôte qui n'est QUE suffixe (« com.hk » seul) ne désigne personne.
        return "" if _est_un_suffixe(racine) else racine

    @property
    def codes_notes(self) -> set[str]:
        return {note.critere for note in self.notes}

    def note_sur(self, code: str) -> int | None:
        # Les codes sont NORMALISÉS à la validation (lot 85c) ; celui qu'une
        # figure cite vient d'un autre appel du modèle et peut être « Prix ».
        # Comparer à l'identique abandonnait le radar pour « identifiants
        # absents » (relecture du 26/09/2026).
        cherche = Critere._normaliser_code(code)
        for note in self.notes:
            if note.critere == cherche:
                return note.note
        return None


def offres_du_meme_groupe(
    concurrents: Sequence[Concurrent],
) -> list[tuple[str, list[str]]]:
    """Les acteurs qui sont en réalité plusieurs offres d'une même entreprise.

    ## Le défaut, mesuré

    Étude de concurrence `3a4df56c`, 17/08/2026. La base compte onze
    « concurrents », dont deux sont :

        EY France - Conseil en Intelligence Artificielle
        EY France - Conseil en Intelligent Automation

    Deux offres d'un même cabinet, comptées comme deux concurrents distincts,
    notées séparément, et dont les parts de marché — 0,065 % et 0,071 % — sont
    additionnées comme si elles venaient de deux entreprises.

    Le document SAVAIT. Dans sa colonne chiffre d'affaires, il écrit lui-même :
    « Non publié (même entité juridique qu'EY Conseil en IA) ». L'information
    était là, personne ne la lisait.

    ## Le discriminant

    Le domaine. Deux acteurs qui renvoient à `ey.com` sont le même cabinet,
    quelle que soit la façon dont leurs offres s'intitulent. Comparer les NOMS
    ne marcherait pas : « EY France - Conseil en IA » et « EY France -
    Intelligent Automation » n'ont en commun que deux mots, autant que deux
    vrais concurrents français du même secteur.

    Rend une liste `(domaine, [noms])`, uniquement pour les domaines portés par
    au moins deux acteurs. Vide quand la base est saine.
    """
    par_domaine: dict[str, list[str]] = {}
    for acteur in concurrents:
        if acteur.type == "projet" or not acteur.domaine:
            continue
        par_domaine.setdefault(acteur.domaine, []).append(acteur.nom)
    return [
        (domaine, noms)
        for domaine, noms in sorted(par_domaine.items())
        if len(noms) > 1
    ]


class Tendance(BaseModel):
    model_config = {"extra": "forbid"}

    intitule: str = Field(min_length=1)
    horizon: str = ""
    description: str = ""
    source: str = ""


class Risque(BaseModel):
    model_config = {"extra": "forbid"}

    intitule: str = Field(min_length=1)
    probabilite: int | None = Field(default=None, ge=1, le=5)
    impact: int | None = Field(default=None, ge=1, le=5)
    description: str = ""


class Socle(BaseModel):
    """Racine du socle. Immuable une fois validée (cf. `socle/services.py`)."""

    model_config = {"extra": "forbid"}

    secteur: str = Field(min_length=1)
    zone: Zone
    date_socle: date
    donnees: list[DonneeSocle] = Field(default_factory=list)
    segments_clientele: list[SegmentClientele] = Field(default_factory=list)
    concurrents: list[Concurrent] = Field(default_factory=list)
    tendances: list[Tendance] = Field(default_factory=list)
    risques: list[Risque] = Field(default_factory=list)
    #: Barème commun aux notes portées par les concurrents. Déclaré une fois,
    #: cité par code : c'est la source unique du sens des notes (règle 5).
    grille_notation: list[Critere] = Field(default_factory=list)

    # Champ de travail, non produit par le modèle : renseigné par le validateur
    # pour que les contrôles croisés connaissent le référentiel applicable.
    deliverable_type: str = Field(default="", exclude=True)

    def donnee(self, identifiant: str) -> DonneeSocle | None:
        for item in self.donnees:
            if item.id == identifiant:
                return item
        return None

    @property
    def identifiants(self) -> set[str]:
        return {item.id for item in self.donnees}

    @property
    def identifiants_citables(self) -> set[str]:
        """Tout ce qu'un chapitre a le DROIT de citer : données ET critères.

        ## Ce qui a rendu cette propriété nécessaire

        Le 10/08/2026, quelques heures après avoir donné au modèle une grille de
        notation et lui avoir dit d'en citer les codes comme identifiants de
        figure, le dossier `d326557e` est mort au chapitre 1 :

            `offre` ne figure pas dans le socle verrouillé.
            `service` ne figure pas dans le socle verrouillé.

        Le modèle avait obéi. La validation, elle, ne connaissait que
        `socle.donnees` — et j'avais créé DEUX SOURCES pour « ce qui peut être
        cité » le jour même où je tranchais un conflit de règle 5 sur l'échelle
        de notation. Vue d'un côté, pas de l'autre.

        Une seule propriété répond désormais à la question, et les deux
        contrôles l'interrogent. Un code de critère est une chose que le socle
        porte : le citer n'est pas inventer.
        """
        return (
            self.identifiants
            | {c.code for c in self.grille_notation}
            # Les SÉLECTEURS d'acteurs et les NOMS des acteurs.
            #
            # 13/08/2026, étude concurrentielle en cours : le chapitre 7 est
            # mort sur « `directs` ne figure pas dans le socle verrouillé ;
            # `indirects` ne figure pas ; `projet` ne figure pas ».
            #
            # Le modèle avait obéi — c'est NOTRE consigne de figures qui lui
            # dit « ajoute `directs` ou `indirects` à tes identifiants, ou
            # cite leurs NOMS exacts ». Le contrôle, lui, ne connaissait que
            # les données et les critères. Exactement le défaut décrit
            # ci-dessus pour les codes de grille, trois jours plus tard, sur le
            # vocabulaire ajouté entre-temps.
            #
            # Un sélecteur désigne des acteurs QUE LE SOCLE PORTE : l'employer
            # n'est pas inventer, c'est nommer un groupe au lieu d'une liste.
            | set(SELECTEURS_D_ACTEURS)
            | {a.nom for a in self.concurrents}
        )

    def critere(self, code: str) -> Critere | None:
        cherche = Critere._normaliser_code(code)
        for item in self.grille_notation:
            if item.code == cherche:
                return item
        return None

    def notes_sur(
        self, codes: Sequence[str], *, acteurs: Sequence[str] | None = None
    ) -> list[tuple[str, list[float]]]:
        """Les concurrents notés sur TOUS ces critères, dans l'ordre demandé.

        Un acteur noté sur trois critères et muet sur le quatrième est écarté :
        le placer avec une coordonnée manquante produirait une figure fausse
        dont chaque note est juste — le défaut que `_harmoniser` évite déjà sur
        les unités.

        `acteurs` restreint la sélection à des NOMS précis. Sans lui, toute
        figure d'acteurs rendait la même liste : quatre radars de chapitres
        différents — les 8 directs, puis les 3 indirects — produisaient
        exactement la même image, et le radar « indirects » affichait des
        directs. Signalé par la cliente le 11/08/2026 sur une étude notée
        8,5/10 ; le défaut vient du résolveur écrit le matin même, qui n'avait
        aucun moyen de savoir QUELS acteurs le chapitre demandait.
        """
        # `acteurs is None` = aucune restriction ; une liste VIDE en est une,
        # et elle ne retient personne. La nuance porte tout le correctif :
        # rendre tout le monde à un chapitre qui a désigné quelqu'un produit
        # la figure au titre menteur.
        voulus = (
            None if acteurs is None else {nom.casefold() for nom in acteurs}
        )
        retenus: list[tuple[str, list[float]]] = []
        for acteur in self.concurrents:
            if voulus is not None and acteur.nom.casefold() not in voulus:
                continue
            valeurs = [acteur.note_sur(code) for code in codes]
            if all(valeur is not None for valeur in valeurs):
                retenus.append(
                    (acteur.nom, [float(valeur) for valeur in valeurs if valeur])
                )
        return retenus

    def acteurs_du_type(self, type_: str) -> list[str]:
        """Les noms des concurrents `direct` ou `indirect`.

        C'est ce qui permet à un chapitre de demander « le radar des trois
        indirects » sans recopier leurs noms — et donc d'obtenir une figure
        qui porte réellement ce que son titre annonce.
        """
        return [a.nom for a in self.concurrents if a.type == type_]


#: Les groupes d'acteurs qu'un chapitre peut désigner dans une figure, au lieu
#: d'en recopier les noms.
#:
#: Définis ICI et importés par le rendu : deux tables auraient divergé au
#: premier groupe ajouté, et c'est précisément ce qui est arrivé le 13/08/2026
#: avec `projet`, ajouté au vocabulaire sans l'être à la table (règle 5).
SELECTEURS_D_ACTEURS: dict[str, str] = {
    "directs": "direct",
    "concurrents_directs": "direct",
    "indirects": "indirect",
    "concurrents_indirects": "indirect",
    "projet": "projet",
    "entreprise_etudiee": "projet",
}


class SocleInvalideError(ValueError):
    """Le socle produit ne respecte pas le référentiel. Motifs consultables."""

    def __init__(self, motifs: list[str]) -> None:
        self.motifs = motifs
        super().__init__(" ; ".join(motifs))


def valider_socle(socle: Socle, deliverable_type: str) -> list[str]:
    """Contrôles croisés que Pydantic seul ne peut pas faire.

    Retourne la liste des motifs de rejet. Liste vide = socle recevable.
    Ces contrôles portent sur les relations ENTRE données, là où le schéma
    Pydantic ne voit qu'un champ à la fois.
    """
    motifs: list[str] = []
    connus = identifiants_pour(deliverable_type)

    if not connus:
        return [f"Aucun référentiel défini pour le livrable « {deliverable_type} »."]

    # 1. Tout identifiant appartient au référentiel fermé.
    for item in socle.donnees:
        if item.id not in connus:
            motifs.append(
                f"`{item.id}` est hors référentiel. Identifiants admis : "
                f"{', '.join(sorted(connus))}."
            )

    # 2. Aucun doublon : un identifiant ne porte qu'une valeur.
    vus: set[str] = set()
    for item in socle.donnees:
        if item.id in vus:
            motifs.append(f"`{item.id}` apparaît plusieurs fois. Une donnée, une valeur.")
        vus.add(item.id)

    # 3. Les données obligatoires sont présentes.
    manquantes = identifiants_obligatoires(deliverable_type) - socle.identifiants
    for identifiant in sorted(manquantes):
        motifs.append(f"`{identifiant}` est obligatoire et absent du socle.")

    # 4. Périmètre et unité conformes à la définition.
    for item in socle.donnees:
        attendue = definition(deliverable_type, item.id)
        if attendue is None:
            continue  # déjà signalé au point 1
        if item.perimetre not in attendue.admis:
            permis = " ou ".join(f"« {p} »" for p in attendue.admis)
            motifs.append(
                f"`{item.id}` : périmètre « {item.perimetre} » alors que le "
                f"référentiel admet {permis}."
            )
        admises = unites_autorisees(attendue.famille_unite)
        if item.unite not in admises:
            motifs.append(
                f"`{item.id}` : unité « {item.unite} » incompatible avec une "
                f"grandeur {attendue.famille_unite}. Unités admises : "
                f"{', '.join(admises[:8])}…"
            )

    # 5. Toute filiation déclarée pointe vers une donnée présente.
    for item in socle.donnees:
        for parent in item.derivee_de:
            if parent not in socle.identifiants:
                motifs.append(
                    f"`{item.id}` déclare dériver de `{parent}`, absent du socle."
                )

    # 6. Une donnée qui MANQUE ne s'écrit pas 0. Corpus du 14/09/2026 : trois
    # stratégies portaient « Coût d'acquisition d'un abonné — non mesuré à ce
    # jour | 0 EUR », un business plan « Masse salariale | 0 € | à préciser » ;
    # le livrable affichait un zéro, et le contrôle des valeurs nulles le
    # signalait trop tard, sur le document. Une donnée inconnue se TAIT.
    for item in _zeros_qui_manquent(socle):
        motifs.append(
            f"`{item.id}` vaut 0 alors que son libellé dit que la donnée manque "
            f"(« {item.libelle[:80]} »). Une donnée inconnue ne s'écrit pas 0 : "
            "retire-la du socle, ou donne sa valeur estimée avec sa méthode."
        )

    motifs.extend(_controler_emboitement_marche(socle))
    motifs.extend(_controler_territoire_de_l_entonnoir(socle))
    motifs.extend(_controler_equilibre_financier(socle))
    motifs.extend(_controler_grille_notation(socle))
    return motifs


def _zeros_qui_manquent(socle: Socle) -> list[DonneeSocle]:
    return [
        item for item in socle.donnees
        if item.valeur == 0 and DONNEE_MANQUANTE.search(f"{item.libelle} {item.source}")
    ]


def retirer_les_zeros_qui_manquent(socle: Socle, deliverable_type: str) -> list[str]:
    """En dernier recours, retire les données facultatives inconnues écrites 0.

    Même arbitrage que `reparer_la_grille` : le refus fait corriger le modèle
    aux premières tentatives ; à la dernière, retirer une donnée FACULTATIVE
    qui n'a pas de valeur vaut mieux que perdre l'étude. Une donnée
    obligatoire reste, et le refus avec elle.
    """
    obligatoires = identifiants_obligatoires(deliverable_type)
    retires = [item.id for item in _zeros_qui_manquent(socle) if item.id not in obligatoires]
    socle.donnees = [item for item in socle.donnees if item.id not in retires]
    return retires


def reparer_les_filiations(socle: Socle) -> list[str]:
    """Retire les filiations qui pointent vers une donnée absente.

    ## Le défaut, mesuré

    17/08/2026, étude de concurrence `8cc1be56` : « Socle non recevable après
    3 tentative(s) : `marche_regional_taille` déclare dériver de
    `ca_moyen_concurrent`, absent du socle. » Zéro chapitre, zéro centime, et
    un livrable perdu avant d'exister.

    Les deux données sont FACULTATIVES au référentiel. Le modèle a produit la
    première en annotant sa provenance, sans fournir la seconde — et il a
    refait le même geste aux trois tentatives.

    ## Pourquoi réparer plutôt que refuser

    `derivee_de` est une annotation de PROVENANCE, pas une valeur. Quand elle
    pointe vers rien, c'est l'annotation qui est fausse, pas le chiffre : le
    refuser revient à jeter tout un socle pour une note de bas de page.

    Retirer le lien laisse la donnée debout, avec sa source propre, et sans
    prétendre à une filiation invérifiable — une affirmation fausse en moins.
    C'est le même arbitrage que `reparer_la_grille`, et pour la même raison :
    à la dernière tentative, le refus ne fait plus corriger le modèle, il tue
    l'étude.
    """
    orphelines: list[str] = []
    presents = socle.identifiants
    for item in socle.donnees:
        absentes = [parent for parent in item.derivee_de if parent not in presents]
        if not absentes:
            continue
        item.derivee_de = [p for p in item.derivee_de if p in presents]
        orphelines.extend(f"{item.id} ← {parent}" for parent in absentes)
    return orphelines


def reparer_la_grille(socle: Socle) -> list[str]:
    """Rend la grille recevable en retirant ce qui ne compare rien.

    ## Pourquoi une réparation, et pas seulement un refus

    Le refus est juste : un critère que personne ne note n'a pas d'axe. Mais
    appliqué à la dernière tentative, il tue l'étude AVANT son premier
    chapitre — mesuré sur `6a44baff` (10/08/2026), mort à 0 € et 0 chapitre
    parce que le modèle avait produit quatre critères impeccables sans noter
    un seul acteur.

    Ce dépôt a déjà tranché ce genre d'arbitrage trois fois aujourd'hui, dans
    le même sens : la typographie se répare, une ligne de tableau trop courte
    se complète, un résumé trop long se raccourcit. Un défaut de FORME ne doit
    pas coûter un livrable.

    Le refus garde donc tout son rôle sur les premières tentatives — c'est lui
    qui fait corriger le modèle. En dernier recours, on retire les critères
    orphelins : l'étude perd des figures, avec un motif nommé au rendu, au lieu
    de ne pas exister.

    Retourne ce qui a été retiré, pour que le journal le dise.
    """
    codes = {critere.code for critere in socle.grille_notation}
    utiles = {
        code for code in codes
        if sum(1 for a in socle.concurrents if code in a.codes_notes) >= 2
    }
    retires = sorted(codes - utiles)
    if not retires:
        return []

    socle.grille_notation = [c for c in socle.grille_notation if c.code in utiles]
    for acteur in socle.concurrents:
        acteur.notes = [n for n in acteur.notes if n.critere in utiles]
    return retires


def _controler_grille_notation(socle: Socle) -> list[str]:
    """Une note n'a de sens que rattachée à un barème déclaré.

    ## Ce qui a rendu ce contrôle nécessaire

    Le dossier `5892daa5` (étude concurrentielle, 10/08/2026) a été bloqué au
    plancher de figures : quatre visuels pour dix-sept attendus, onze abandons
    sur quinze pour « le socle ne porte pas deux [grandeurs] notées » ou « un
    radar exige au moins trois axes ». Le socle décrivait ses onze concurrents
    en texte libre — positionnement, structure, méthode d'estimation — et pas
    une note. Les radars et les cartes de positionnement n'avaient aucune
    coordonnée à placer.

    ## Trois motifs, et pourquoi chacun bloque

    Une note dont le critère n'existe pas est une coordonnée sans axe. Une
    grille sans aucune note est une promesse non tenue, et le lecteur y verrait
    un barème qui ne sert à rien. Un critère noté sur un seul acteur ne compare
    rien : c'est la règle 1 — un contrôle, ou ici une figure, qui n'a rien à
    comparer n'est pas un succès.
    """
    if not socle.grille_notation and not any(a.notes for a in socle.concurrents):
        return []  # Livrable sans notation : rien à contrôler, pas un défaut.

    motifs: list[str] = []
    codes = {critere.code for critere in socle.grille_notation}

    comptes = Counter(critere.code for critere in socle.grille_notation)
    for code in sorted(code for code, n in comptes.items() if n > 1):
        motifs.append(f"Le critère `{code}` est déclaré plusieurs fois dans la grille.")

    for acteur in socle.concurrents:
        inconnus = sorted(acteur.codes_notes - codes)
        if inconnus:
            motifs.append(
                f"{acteur.nom} est noté sur {', '.join(f'`{c}`' for c in inconnus)}, "
                "absent de `grille_notation`. Une note sans critère déclaré ne "
                "peut pas être placée sur une figure ni relue par le client."
            )

    for critere in socle.grille_notation:
        notes = sum(1 for a in socle.concurrents if critere.code in a.codes_notes)
        if notes < 2:
            motifs.append(
                f"Le critère `{critere.code}` ne note que {notes} acteur(s) : "
                "un axe qui ne compare rien n'a pas sa place dans la grille. "
                "Note-le sur tous les concurrents, ou retire-le."
            )

    return motifs


def _controler_equilibre_financier(socle: Socle) -> list[str]:
    """Cohérences arithmétiques d'un prévisionnel. Trois règles, pas plus.

    Les identifiants contrôlés n'existent que dans le référentiel du business
    plan : sur une étude de marché, ces contrôles ne trouvent rien et se
    taisent — comme l'emboîtement TAM/SAM/SOM se tait sur une étude
    concurrentielle.

    La parcimonie est volontaire (leçon des runs 1-3 : chaque règle trop
    stricte a tué des études). Ne sont refusées que des impossibilités
    arithmétiques qu'un lecteur constaterait — pas des choix de scénario :

    - un premier exercice en perte est LÉGITIME (`resultat_net_an1` négatif) ;
    - un chiffre d'affaires qui ne croît pas est un scénario, pas une faute ;
    - la seule vraie exigence d'équilibre porte sur le plan de financement.
    """
    motifs: list[str] = []

    def montant(identifiant: str) -> tuple[float, str] | None:
        item = socle.donnee(identifiant)
        if item is None:
            return None
        return valeur_en_unites_de_base(item.valeur, item.unite)

    # 1. Le plan de financement couvre l'investissement. Tolérance de 2 % :
    #    les arrondis d'un montage réel ne sont pas une incohérence.
    investissement = montant("investissement_total")
    if investissement is not None:
        ressources = [
            r for r in (montant("apport"), montant("emprunt"), montant("autres_ressources"))
            if r is not None
        ]
        devises = {r[1] for r in ressources} | {investissement[1]}
        if ressources and len(devises) == 1:
            total = sum(r[0] for r in ressources)
            if total < investissement[0] * 0.98:
                motifs.append(
                    f"Le plan de financement ne couvre pas l'investissement : "
                    f"{total:,.0f} {investissement[1]} de ressources (`apport` + "
                    f"emprunt + autres) pour {investissement[0]:,.0f} "
                    f"{investissement[1]} d'emplois. Ajuste l'un ou l'autre, ou "
                    f"déclare la ressource manquante dans `autres_ressources`."
                )

    # 2. Un résultat net ne dépasse jamais le chiffre d'affaires du même
    #    exercice. Quand cela arrive, c'est presque toujours une erreur
    #    d'échelle (k€ contre €) — exactement ce qu'un contrôle attrape mieux
    #    qu'un lecteur.
    for annee in (1, 2, 3):
        ca = montant(f"ca_previsionnel_an{annee}")
        resultat = montant(f"resultat_net_an{annee}")
        if ca is None or resultat is None or ca[1] != resultat[1]:
            continue
        if resultat[0] > ca[0]:
            motifs.append(
                f"`resultat_net_an{annee}` ({resultat[0]:,.0f} {resultat[1]}) "
                f"dépasse `ca_previsionnel_an{annee}` ({ca[0]:,.0f} {ca[1]}) : "
                f"un résultat ne peut pas excéder le chiffre d'affaires. "
                f"Vérifie les échelles."
            )

    # 3. Le seuil de rentabilité reste dans l'ordre de grandeur du
    #    prévisionnel. Au-delà du chiffre d'affaires de l'exercice 3, ce n'est
    #    presque jamais un scénario assumé : c'est une confusion d'unités.
    seuil = montant("seuil_rentabilite")
    ca3 = montant("ca_previsionnel_an3")
    if seuil is not None and ca3 is not None and seuil[1] == ca3[1] and seuil[0] > ca3[0]:
        motifs.append(
            f"`seuil_rentabilite` ({seuil[0]:,.0f} {seuil[1]}) dépasse "
            f"`ca_previsionnel_an3` ({ca3[0]:,.0f} {ca3[1]}) : l'activité "
            f"n'atteindrait jamais son point mort sur l'horizon du plan. "
            f"Vérifie les échelles, ou assume ce scénario dans le libellé."
        )

    # 4. Les hypothèses commerciales doivent construire le chiffre d'affaires.
    #    clientèle × panier moyen doit approcher le CA prévisionnel de
    #    l'exercice 1. Tolérance de 30 % : la fréquence d'achat, la montée en
    #    charge et les arrondis expliquent un écart modéré. Au-delà, le lecteur
    #    ne peut pas reconstituer le CA depuis les hypothèses — c'est le défaut
    #    qu'Evangéline a relevé sur FriendzyPet.
    # Pour une place de marché, ce produit construit le VOLUME de ventes, pas
    # le chiffre d'affaires (commission) : on le compare au volume quand le
    # socle le porte (business plan `8ead345f`, 13/11/2026).
    ca1 = montant("volume_de_ventes_an1") or montant("ca_previsionnel_an1")
    panier = montant("panier_moyen")
    clientele = montant("taille_clientele_cible")
    if ca1 is not None and panier is not None and clientele is not None:
        ca_reconstitue = clientele[0] * panier[0]
        if ca1[0] > 0 and ca_reconstitue > 0:
            ratio = ca_reconstitue / ca1[0]
            if ratio < 0.3 or ratio > 3.0:
                motifs.append(
                    f"Les hypotheses commerciales ne construisent pas le CA : "
                    f"`taille_clientele_cible` ({clientele[0]:,.0f}) "
                    f"x `panier_moyen` ({panier[0]:,.0f} {panier[1]}) "
                    f"= {ca_reconstitue:,.0f} {panier[1]}, "
                    f"mais `ca_previsionnel_an1` = {ca1[0]:,.0f} {ca1[1]}. "
                    f"Le lecteur ne peut pas reconstituer le chiffre d'affaires "
                    f"depuis les hypotheses presentees dans le document."
                )

    return motifs


#: De la plus large à la plus étroite. Un entonnoir de marché ne peut pas
#: S'ÉLARGIR en descendant : un SAM ne vit jamais sur un territoire plus vaste
#: que son TAM.
_LARGEUR_DU_PERIMETRE: dict[Perimetre, int] = {
    Perimetre.MONDE: 4,
    Perimetre.CONTINENT: 3,
    Perimetre.NATIONAL: 2,
    Perimetre.REGIONAL: 1,
    Perimetre.ENTREPRISE: 0,
}


def _controler_territoire_de_l_entonnoir(socle: Socle) -> list[str]:
    """TAM, SAM et SOM parlent-ils du même territoire, et de la même année ?

    ## Le défaut, mesuré

    Étude de marché à l'export, relevée par la cliente le 26/10/2026 : « pour
    un projet qui vend à l'export, le TAM retenu était le marché français du
    e-commerce alimentaire, et le SAM était constitué des exportations. Le SAM
    n'est donc pas un sous-ensemble du TAM. Le ratio SAM = 23,5 % du TAM n'a
    pas de sens, et il est pourtant répété partout. »

    ## Pourquoi `_controler_emboitement_marche` ne l'a pas vu

    Il compare des MONTANTS : TAM ≥ SAM ≥ SOM, dans la même devise. Un SAM à
    l'export qui pèse moins que le marché intérieur français satisfait cette
    inégalité sans difficulté. Les deux nombres étaient ordonnés ; ils ne
    parlaient simplement pas du même monde.

    L'erreur est donc INVISIBLE à un contrôle de valeurs, et c'est ce qui la
    rend dangereuse : elle produit un ratio arithmétiquement impeccable et
    sémantiquement vide, que tous les chapitres suivants reprennent.

    ## Ce qui est refusé

    Deux impossibilités, pas des préférences :

    - un étage de l'entonnoir sur un territoire PLUS LARGE que celui du dessus
      (un SAM mondial sous un TAM national) ;
    - deux étages mesurés à plus d'un an d'écart — le ratio qu'on en tire
      mélange alors deux états du marché.

    Un écart d'UN an reste admis : une publication nationale et une publication
    sectorielle ne sortent jamais le même mois, et refuser cela tuerait des
    études pour un décalage que le lecteur ne verrait même pas.
    """
    motifs: list[str] = []
    etages = [(nom, socle.donnee(nom)) for nom in ("tam", "sam", "som")]
    presents = [(nom, item) for nom, item in etages if item is not None]

    for (nom_grand, grand), (nom_petit, petit) in zip(presents, presents[1:], strict=False):
        largeur_grand = _LARGEUR_DU_PERIMETRE.get(grand.perimetre)
        largeur_petit = _LARGEUR_DU_PERIMETRE.get(petit.perimetre)
        if largeur_grand is None or largeur_petit is None:
            continue
        if largeur_petit > largeur_grand:
            motifs.append(
                f"`{nom_petit}` est défini sur un périmètre « {petit.perimetre} » "
                f"plus large que celui de `{nom_grand}` (« {grand.perimetre} »). "
                f"Un entonnoir ne s'élargit pas en descendant : le "
                f"{nom_petit.upper()} est une PART du {nom_grand.upper()}, donc "
                f"il vit sur le même territoire ou sur un territoire plus "
                f"étroit. Si le projet vend hors de sa zone, c'est le "
                f"{nom_grand.upper()} qu'il faut redéfinir sur la zone de vente "
                f"réelle — pas le {nom_petit.upper()} qu'il faut rétrécir."
            )

    # L'année ne se compare QUE sur le couple TAM/SAM, et c'est une correction.
    #
    # La première version comparait les trois étages. Relecture du 26/10/2026 :
    # le TAM et le SAM sont des MESURES de marché — leur année est celle de la
    # publication, 2024 ou 2025 — quand le SOM est une PROJECTION du projet,
    # dont l'année 1 peut être en N+1. Un socle parfaitement correct portait
    # donc trois ans d'écart, et le motif le refusait.
    #
    # Pire : `tam`, `sam` et `som` sont OBLIGATOIRES au référentiel, donc
    # `ecarter_les_donnees_facultatives_en_cause` ne peut pas les retirer. Le
    # motif survivait aux trois tentatives et le dossier mourait à zéro
    # chapitre — le scénario `cb59cede` du 29/09/2026, que ce fichier raconte
    # déjà deux fois. Et la répétition à blanc ne l'aurait pas vu : le stub
    # date toutes ses données de la même année.
    #
    # Le ratio qui motivait ce contrôle est SAM/TAM. Il ne concerne pas le SOM.
    mesures = {nom: item.annee for nom, item in presents if nom in ("tam", "sam")}
    if len(mesures) == 2 and abs(mesures["tam"] - mesures["sam"]) > 1:
        detail = ", ".join(f"`{nom}` {annee}" for nom, annee in mesures.items())
        motifs.append(
            f"`tam` et `sam` sont mesurés à plus d'un an d'écart ({detail}). "
            f"Le ratio SAM/TAM qu'on en tire mélange deux états du marché : "
            f"aligne-les sur la même année, ou sur deux années consécutives."
        )
    return motifs


def _controler_emboitement_marche(socle: Socle) -> list[str]:
    """TAM ≥ SAM ≥ SOM, et marché mondial ≠ marché continental.

    Ce contrôle existe parce que les deux défauts qu'il attrape ont été
    réellement constatés sur le pipeline actuel : « TAM, SAM et SOM
    incohérents » (run 010e3bf2) et la confusion mondial/continental, qui a
    imposé une consigne de rédaction dédiée dans le prompt du chapitre 1.
    """
    motifs: list[str] = []

    def montant(identifiant: str) -> tuple[float, str] | None:
        item = socle.donnee(identifiant)
        if item is None:
            return None
        return valeur_en_unites_de_base(item.valeur, item.unite)

    couples = (("tam", "sam"), ("sam", "som"))
    for grand, petit in couples:
        a, b = montant(grand), montant(petit)
        if a is None or b is None:
            continue
        if a[1] != b[1]:
            motifs.append(
                f"`{grand}` et `{petit}` sont exprimés dans deux devises "
                f"différentes ({a[1]} et {b[1]}) : ils ne sont pas comparables."
            )
            continue
        if b[0] > a[0]:
            motifs.append(
                f"`{petit}` ({b[0]:,.0f} {b[1]}) dépasse `{grand}` "
                f"({a[0]:,.0f} {a[1]}). L'emboîtement TAM ≥ SAM ≥ SOM est rompu."
            )

    # Business plan et stratégie : pas de TAM, mais un marché national et, depuis
    # le 18/11/2026, le marché accessible que le client déclare. Les deux vivent
    # sur le même pays (`referentiel._marche_accessible`) : l'accessible est une
    # PART du national.
    #
    # Dans l'étude de marché, le TAM peut couvrir plusieurs pays, et son SAM
    # dépasser le marché d'un seul d'entre eux : la première version ne
    # contrôlait donc rien dès qu'un `tam` existait. Essai `ea8270b1`
    # (11/12/2026) : `marche_national_taille` 1,2 Md€ (France, tous supports)
    # et `sam` 1,38 Md€, « français et numérique », obtenu en prenant 20 % du
    # marché européen. Les deux sont déclarés sur le MÊME pays et la partie
    # dépasse le tout ; le relecteur l'a relevé dans trois blocs sans qu'aucune
    # réécriture puisse le lever, puisque les deux nombres viennent du socle.
    # C'est le périmètre DÉCLARÉ du SAM qui décide, pas la présence d'un TAM.
    national, accessible = montant("marche_national_taille"), montant("sam")
    sam = socle.donnee("sam")
    sur_le_pays = sam is not None and sam.perimetre in (
        Perimetre.NATIONAL, Perimetre.REGIONAL
    )
    if (
        (socle.donnee("tam") is None or sur_le_pays) and national and accessible
        and national[1] == accessible[1] and accessible[0] > national[0]
    ):
        motifs.append(
            f"`sam` ({accessible[0]:,.0f} {accessible[1]}) dépasse "
            f"`marche_national_taille` ({national[0]:,.0f} {national[1]}). Le "
            "marché accessible au projet est une part du marché national, sur "
            "le même pays : il ne peut pas le dépasser. Si le SAM vient d'une "
            "part appliquée à un marché plus vaste, repars du marché national "
            "que tu as SOURCÉ ; si le projet vend réellement sur plusieurs "
            "pays, déclare le `perimetre` du SAM sur cette zone."
        )

    mondial, continental = montant("marche_mondial_taille"), montant("marche_continental_taille")
    if mondial and continental and mondial[1] == continental[1]:
        if continental[0] > mondial[0]:
            motifs.append(
                "`marche_continental_taille` dépasse `marche_mondial_taille` : "
                "un continent ne peut pas être plus grand que le monde."
            )
        elif continental[0] == mondial[0]:
            motifs.append(
                "`marche_continental_taille` est identique à "
                "`marche_mondial_taille`. Ce sont deux périmètres distincts : "
                "c'est la confusion que le socle doit précisément empêcher."
            )
    return motifs


# ── Dernier recours : ce qui se sauve au lieu de tout perdre ─────────────────
#
# 29/09/2026, business plan `cb59cede` : « Socle non recevable après 3
# tentative(s) : `taille_clientele_cible` : périmètre « regional » alors que le
# référentiel impose « national ». » Zéro chapitre sur vingt-deux, plus d'une
# heure d'attente, et la cliente devant un échec. La donnée en cause était
# FACULTATIVE : le dossier est mort pour un chiffre dont il pouvait se passer.
#
# C'est la classe (règle 4), pas le cas : le socle était tout-ou-rien. Les
# réparations de dernier recours déjà écrites (`reparer_les_filiations`,
# `retirer_les_zeros_qui_manquent`, `reparer_la_grille`) traitaient chacune UN
# défaut de forme, découvert par un dossier perdu. Celles-ci ferment la
# classe : à la dernière tentative, un défaut qui ne touche qu'une donnée
# facultative, un élément de liste ou une note écarte cet élément, jamais le
# socle. Seule une donnée OBLIGATOIRE absente ou fautive arrête encore un
# dossier — sans elle, aucun chapitre n'aurait de fondement.
#
# Aux premières tentatives, rien de tout cela ne s'applique : le refus fait
# corriger le modèle, et une donnée corrigée vaut mieux qu'une donnée retirée.

#: Un identifiant de donnée, tel que les motifs de `valider_socle` le citent.
_IDENTIFIANT_CITE = re.compile(r"`([a-z0-9_]+)`")

#: Les listes du socle, et le modèle qui juge chacun de leurs éléments.
_LISTES_DU_SOCLE: dict[str, type[BaseModel]] = {
    "donnees": DonneeSocle,
    "segments_clientele": SegmentClientele,
    "concurrents": Concurrent,
    "tendances": Tendance,
    "risques": Risque,
    "grille_notation": Critere,
}


def _premier_motif(erreur: ValidationError) -> str:
    item = erreur.errors()[0]
    lieu = ".".join(str(p) for p in item["loc"])
    return f"{lieu} : {item['msg']}" if lieu else str(item["msg"])


def _notes_recevables(notes: Any, nom: str, ecartes: list[str]) -> list[Any]:
    """Les notes d'un acteur qui tiennent seules ; un critère noté deux fois garde la première."""
    if not isinstance(notes, list):
        if notes is not None:
            ecartes.append(f"{nom} : notes illisibles, écartées")
        return []
    retenues: list[Any] = []
    vus: set[str] = set()
    for note in notes:
        try:
            lue = NoteConcurrent.model_validate(copy.deepcopy(note))
        except ValidationError as erreur:
            ecartes.append(f"{nom} : note écartée ({_premier_motif(erreur)})")
            continue
        if lue.critere in vus:
            ecartes.append(f"{nom} : `{lue.critere}` noté deux fois, seconde note écartée")
            continue
        vus.add(lue.critere)
        retenues.append(note)
    return retenues


def charge_toleree(
    charge: Mapping[str, Any],
    *,
    secteur: str,
    pays: str,
    aujourd_hui: date,
) -> tuple[dict[str, Any], list[str]]:
    """Ce qui est recevable dans une charge que la validation refuse EN BLOC.

    Pydantic juge le socle d'un seul tenant : une note à 6 sur un acteur, une
    année 1985 sur une donnée, une clé de trop à la racine, et les cent autres
    éléments partent avec. Ici chaque élément de liste est jugé SEUL ; celui qui
    ne tient pas est écarté avec son motif, les autres restent.

    La racine se reprend du brief quand le modèle l'a omise — le secteur et le
    pays SONT des réponses de la cliente, rien n'est deviné — et la date du
    socle est celle du jour où il est établi.

    Ne répare aucun contenu : une donnée écartée est absente, et si elle était
    obligatoire, `valider_socle` le dira.
    """
    ecartes: list[str] = []
    propre: dict[str, Any] = {}
    for cle, valeur in charge.items():
        if cle not in Socle.model_fields or cle == "deliverable_type":
            ecartes.append(f"champ « {cle} » inconnu du contrat, écarté")
            continue
        propre[cle] = valeur

    if not str(propre.get("secteur") or "").strip() and secteur.strip():
        propre["secteur"] = secteur.strip()
        ecartes.append("secteur absent, repris du brief")

    zone_brute = propre.get("zone")
    zone = dict(zone_brute) if isinstance(zone_brute, Mapping) else {}
    zone = {cle: valeur for cle, valeur in zone.items() if cle in Zone.model_fields}
    if not str(zone.get("pays") or "").strip() and pays.strip():
        zone["pays"] = pays.strip()
        ecartes.append("pays absent, repris du brief")
    propre["zone"] = zone

    try:
        TypeAdapter(date).validate_python(propre.get("date_socle"))
    except ValidationError:
        propre["date_socle"] = aujourd_hui.isoformat()
        ecartes.append("date du socle illisible, remplacée par celle du jour")

    for cle, modele in _LISTES_DU_SOCLE.items():
        elements = propre.get(cle)
        if elements is None:
            continue
        if not isinstance(elements, list):
            ecartes.append(f"{cle} n'est pas une liste, écarté")
            propre.pop(cle)
            continue
        retenus: list[Any] = []
        for rang, element in enumerate(elements):
            candidat = copy.deepcopy(element)
            if modele is Concurrent and isinstance(candidat, dict):
                nom = str(candidat.get("nom") or f"acteur {rang + 1}")
                candidat["notes"] = _notes_recevables(candidat.get("notes"), nom, ecartes)
            try:
                # Sur une COPIE : un validateur « before » réécrit l'entrée
                # (`_un_denombrement_s_ecrit_en_unites`), et la validation du
                # socle entier la relira.
                modele.model_validate(copy.deepcopy(candidat))
            except ValidationError as erreur:
                ecartes.append(f"{cle}[{rang}] écarté ({_premier_motif(erreur)})")
                continue
            retenus.append(candidat)
        propre[cle] = retenus

    return propre, ecartes


def accorder_notes_et_grille(socle: Socle) -> list[str]:
    """Un critère déclaré deux fois garde sa première définition ; une note sans critère part.

    Deux motifs de `_controler_grille_notation` que rien ne réparait : ils
    tuaient le socle à la dernière tentative pour une note qu'aucune figure ne
    pouvait placer. Une note sans barème n'est pas une mesure ; la retirer ne
    retire rien au lecteur.
    """
    retires: list[str] = []
    vus: set[str] = set()
    grille: list[Critere] = []
    for critere in socle.grille_notation:
        if critere.code in vus:
            retires.append(f"critère `{critere.code}` déclaré deux fois")
            continue
        vus.add(critere.code)
        grille.append(critere)
    socle.grille_notation = grille
    notes_avant = sum(len(a.notes) for a in socle.concurrents)
    for acteur in socle.concurrents:
        orphelines = sorted(acteur.codes_notes - vus)
        if orphelines:
            acteur.notes = [n for n in acteur.notes if n.critere in vus]
            retires.extend(f"{acteur.nom} ← `{code}`" for code in orphelines)
    if not grille and notes_avant:
        # Toutes les coordonnées de positionnement partent : les figures qui
        # les citaient seront abandonnées avec un motif. Dit à part, pour que
        # le journal ne le noie pas parmi des notes isolées.
        retires.insert(0, f"GRILLE VIDE : les {notes_avant} notes des acteurs sont retirées")
    return retires


def ecarter_les_donnees_facultatives_en_cause(
    socle: Socle, deliverable_type: str, motifs: Sequence[str]
) -> list[str]:
    """Retire les données FACULTATIVES que les motifs de refus mettent en cause.

    Chaque motif de `valider_socle` cite entre accents graves les données qu'il
    accuse. Celles qui sont facultatives sont retirées : leur absence se dit,
    une valeur fausse se lit. Une donnée obligatoire n'est jamais retirée — son
    motif reste, et le refus avec lui. Un doublon garde sa première occurrence.

    Retourne ce qui a été retiré, pour le journal.
    """
    obligatoires = identifiants_obligatoires(deliverable_type)
    en_cause: set[str] = set()
    for motif in motifs:
        cites = set(_IDENTIFIANT_CITE.findall(motif)) & socle.identifiants
        # Un motif qui met en cause une donnée OBLIGATOIRE ne se sauve pas en
        # retirant l'autre côté : l'erreur peut être sur l'obligatoire — un
        # résultat « supérieur au CA » est le plus souvent un CA à la mauvaise
        # échelle. Retirer le résultat installerait ce CA faux comme référence
        # de tout le document (revue du 29/09/2026).
        if cites & obligatoires:
            continue
        en_cause |= cites
    gardees: list[DonneeSocle] = []
    premieres: dict[str, DonneeSocle] = {}
    doublons: list[str] = []
    for item in socle.donnees:
        if item.id in en_cause:
            continue
        premiere = premieres.get(item.id)
        if premiere is None:
            premieres[item.id] = item
            gardees.append(item)
            continue
        # Un doublon d'obligatoire ne se fond que s'il est la MÊME donnée. Deux
        # valeurs différentes : laquelle est juste, personne ne le sait ici —
        # le motif reste, et le refus avec lui.
        if _meme_donnee(item, premiere):
            doublons.append(f"{item.id} (doublon identique)")
            continue
        gardees.append(item)
    socle.donnees = gardees
    return sorted(en_cause) + doublons


def _meme_donnee(a: DonneeSocle, b: DonneeSocle) -> bool:
    return (a.valeur, a.unite, a.annee, a.perimetre) == (b.valeur, b.unite, b.annee, b.perimetre)
