"""La boîte de la prospection : relever les réponses des prospects.

Demande du 01/12/2026 : une adresse dédiée (`EVKHA_PROSPECTION_EMAIL`), d'où
partent les e-mails de prospection et où arrivent les réponses, que les
agents lisent pour proposer la suite.

## Ce que fait un relevé

1. Il se connecte en IMAP, certificat VÉRIFIÉ (`imaplib` ne le vérifie pas
   par défaut : le mot de passe partirait vers n'importe quel serveur qui se
   ferait passer pour IONOS), en lecture seule (`BODY.PEEK` : les messages
   restent « non lus » dans la messagerie de la gérante).
2. Il lit les courriels des `FENETRE_JOURS` derniers jours, dans la boîte de
   réception ET le dossier des indésirables (une réponse classée en spam
   reste une réponse). L'en-tête d'abord : un courriel déjà connu n'est pas
   retéléchargé, un courriel trop lourd ne l'est qu'en en-têtes.
3. Chaque courriel inconnu devient une `Reponse`, avec le texte écrit par la
   personne (la citation de notre message retirée). UN courriel illisible ou
   piégé (octet nul, adresse démesurée) est compté et sauté : il ne bloque
   jamais les suivants.
4. Il est rattaché au prospect dont l'adresse a ÉCRIT. Une vraie réponse
   arrête les relances de TOUTES les fiches à cette adresse — sauf si le
   serveur de réception dit que l'expéditeur est usurpé
   (`Authentication-Results`) : un tiers ne doit pas pouvoir faire taire la
   prospection d'un autre en forgeant son adresse.

Rien n'est envoyé, rien n'est payé : la lecture de la réponse par l'agent et
la proposition de suite sont un geste à part (`agents.proposer_la_suite`).
"""
from __future__ import annotations

import email
import hashlib
import imaplib
import logging
import re
import ssl
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from email.message import EmailMessage
from email.policy import default as politique
from email.utils import getaddresses, parsedate_to_datetime

from bs4 import BeautifulSoup
from django.conf import settings
from django.core.cache import cache
from django.db import IntegrityError, transaction
from django.utils import timezone

from . import services
from .models import Message, Prospect, Reponse, StatutMessage, StatutProspect, normaliser_adresse

_log = logging.getLogger(__name__)

#: On relit les derniers jours à chaque passage : un courriel arrivé pendant
#: une panne est rattrapé au passage suivant, et l'identifiant évite les doublons.
FENETRE_JOURS = 7
#: Borne d'un passage, par dossier.
COURRIELS_PAR_RELEVE = 200
#: Au-delà, seuls les en-têtes sont lus : une pièce jointe de 40 Mo ne passe
#: pas en mémoire de l'ouvrier.
TAILLE_MAX_OCTETS = 1_000_000
TEXTE_MAX = 20_000
DELAI_RESEAU_S = 30
DOSSIERS = ("INBOX", "Spam")
CLE_ETAT = "prospection.boite.etat"
CLE_VERROU = "prospection.boite.verrou"

#: Un Message-ID tel que la RFC 5322 l'écrit : ASCII imprimable, sans espace
#: ni chevron intérieur. Seul un identifiant de cette forme est recopié dans
#: nos en-têtes de réponse (`services._adresses_de_la_boite`) : un identifiant
#: décodé qui porterait un retour à la ligne y injecterait un en-tête.
_ID_RFC = re.compile(r"<[!-;=?-~]{1,250}>")


def id_recopiable(identifiant: str) -> bool:
    return bool(_ID_RFC.fullmatch(identifiant))


def configuree() -> bool:
    return bool(_reglage("EVKHA_PROSPECTION_IMAP_PASSWORD") and adresse_de_la_boite())


def _reglage(nom: str) -> str:
    return str(getattr(settings, nom, "") or "").strip()


def adresse_de_la_boite() -> str:
    return normaliser_adresse(_reglage("EVKHA_PROSPECTION_EMAIL"))


def _nos_adresses() -> set[str]:
    """Nos propres adresses : leurs courriels (copies cachées, envois) ne
    sont pas des réponses de prospects."""
    return {
        normaliser_adresse(_reglage(nom))
        for nom in ("EVKHA_PROSPECTION_EMAIL", "EVKHA_SENDER_EMAIL", "EVKHA_COPIE_COURRIEL")
    } - {""}


# --- Lire un courriel -------------------------------------------------------


@dataclass(frozen=True)
class Courriel:
    #: Le Message-ID s'il est de forme RFC, sinon une empreinte du brut.
    identifiant: str
    expediteur: str
    nom_expediteur: str
    objet: str
    texte: str
    recu_le: datetime
    automatique: bool
    #: Vrai : le serveur de réception a authentifié l'expéditeur ; faux : il
    #: l'a déclaré usurpé ; None : il ne dit rien.
    authentifie: bool | None


#: Les lignes qui ouvrent la citation de notre message dans une réponse :
#: « Le lun. 1 déc. 2026 à 10:00, EVKHA <…> a écrit : », « On … wrote: »,
#: « -----Message d'origine----- », « De : … » (Outlook).
_DEBUT_DE_CITATION = re.compile(
    r"^\s*(?:"
    r"le .{0,160}a écrit\s*:"
    r"|on .{0,160}wrote\s*:"
    r"|-{2,}\s*(?:message d'origine|original message|message transféré)"
    r"|(?:de|from)\s*:\s.+@"
    r"|_{10,}"
    r")\s*$",
    re.IGNORECASE,
)


def texte_ecrit(brut: str) -> str:
    """Le texte écrit par la personne : la citation de notre message retirée.

    On coupe à la première ligne qui ouvre une citation, et on ôte les lignes
    citées (« > … »). Si la coupure ne laisse rien (réponse écrite SOUS la
    citation), on garde le texte entier : mieux vaut trop que rien.
    """
    lignes = brut.replace("\r\n", "\n").split("\n")
    gardees: list[str] = []
    for ligne in lignes:
        if _DEBUT_DE_CITATION.match(ligne):
            break
        if ligne.lstrip().startswith(">"):
            continue
        gardees.append(ligne.rstrip())
    propre = re.sub(r"\n{3,}", "\n\n", "\n".join(gardees)).strip()
    if not propre:
        propre = re.sub(r"\n{3,}", "\n\n", brut).strip()
    return propre[:TEXTE_MAX]


def _sans_nul(valeur: str) -> str:
    """PostgreSQL refuse l'octet nul dans un texte : un seul courriel qui en
    porte faisait échouer le relevé entier (relecture du 01/12/2026)."""
    return valeur.replace("\x00", "")


def _corps_texte(courriel: EmailMessage) -> str:
    partie = courriel.get_body(preferencelist=("plain", "html"))
    if partie is None:
        return ""
    try:
        contenu = partie.get_content()
    except (LookupError, UnicodeDecodeError, AssertionError):
        charge = partie.get_payload(decode=True)
        contenu = charge.decode("utf-8", "replace") if isinstance(charge, bytes) else ""
    if not isinstance(contenu, str):
        return ""
    if partie.get_content_subtype() == "html":
        contenu = BeautifulSoup(contenu, "html.parser").get_text("\n")
    return contenu


#: Les objets des répondeurs qui ne posent aucun en-tête normalisé.
_OBJET_AUTOMATIQUE = re.compile(
    r"^\s*(?:"
    r"r[ée]ponse automatique|absence|absent|out of (?:the )?office|automatic reply"
    r"|auto(?:matic)?[ -]?(?:reply|response)|autoreply|accus[ée] de r[ée]ception"
    r"|undeliver|non remis|delivery status notification|mail delivery (?:failed|subsystem)"
    r"|returned mail|[ée]chec de (?:la )?(?:remise|distribution)"
    r")",
    re.IGNORECASE,
)


def _automatique(courriel: EmailMessage, expediteur: str, objet: str) -> bool:
    """Absence, accusé de réception, rejet du serveur.

    Trois familles d'indices, pas une liste de répondeurs : les en-têtes
    normalisés (RFC 3834, Exchange), la forme du message (un rapport de
    remise, RFC 3462), et l'objet ou l'adresse des automates courants.
    """
    auto = str(courriel.get("Auto-Submitted", "")).strip().lower()
    if auto and auto != "no":
        return True
    for entete in ("X-Autoreply", "X-Autorespond", "X-Auto-Response-Suppress"):
        if courriel.get(entete):
            return True
    if str(courriel.get("Precedence", "")).strip().lower() in (
        "auto_reply", "bulk", "junk", "list",
    ):
        return True
    if courriel.get_content_type() == "multipart/report":
        return True
    if _OBJET_AUTOMATIQUE.match(objet):
        return True
    local = expediteur.split("@", 1)[0]
    return local in ("mailer-daemon", "postmaster", "noreply", "no-reply", "ne-pas-repondre")


def _authentification(courriel: EmailMessage) -> bool | None:
    """Ce que dit le PREMIER `Authentication-Results` (celui du serveur de
    réception ; les suivants peuvent avoir été écrits par l'expéditeur)."""
    resultats = courriel.get_all("Authentication-Results") or []
    if not resultats:
        return None
    premier = str(resultats[0]).lower()
    if "dmarc=fail" in premier:
        return False
    if any(f"{m}=pass" in premier for m in ("dmarc", "dkim", "spf")):
        return True
    if "spf=fail" in premier:
        return False
    return None


def lire(brut: bytes) -> Courriel | None:
    """Un courriel brut (RFC 5322) mis en forme, ou None s'il est inexploitable."""
    courriel = email.message_from_bytes(brut, policy=politique)
    if not isinstance(courriel, EmailMessage):
        return None
    adresses = getaddresses([str(courriel.get("From", ""))])
    if not adresses:
        return None
    nom, adresse = adresses[0]
    expediteur = normaliser_adresse(adresse)
    # `Reponse.expediteur` tient en 254 signes, comme toute adresse valide.
    if not expediteur or "@" not in expediteur or len(expediteur) > 254:
        return None
    brut_id = str(courriel.get("Message-ID", "")).strip()
    identifiant = (
        brut_id
        if id_recopiable(brut_id)
        else "sha256:" + hashlib.sha256(brut_id.encode() or brut).hexdigest()
    )
    try:
        recu_le = parsedate_to_datetime(str(courriel.get("Date", "")))
    except (TypeError, ValueError, IndexError):
        recu_le = timezone.now()
    if recu_le.tzinfo is None:
        recu_le = recu_le.replace(tzinfo=UTC)
    objet = _sans_nul(" ".join(str(courriel.get("Subject", "")).split()))[:300]
    return Courriel(
        identifiant=identifiant,
        expediteur=expediteur,
        nom_expediteur=_sans_nul(str(nom or ""))[:200],
        objet=objet,
        texte=texte_ecrit(_sans_nul(_corps_texte(courriel))),
        recu_le=recu_le,
        automatique=_automatique(courriel, expediteur, objet),
        authentifie=_authentification(courriel),
    )


# --- Rattacher --------------------------------------------------------------


def _prospect_et_message(expediteur: str) -> tuple[Prospect | None, Message | None]:
    """Le prospect qui a écrit, et le dernier message que nous lui avons envoyé.

    Par l'adresse où un message est PARTI d'abord (c'est à elle qu'on répond),
    puis par celle des fiches (comparées comme le fait l'opposition :
    `services._fiches_a_ces_adresses`). Plusieurs fiches : celle qui a reçu
    notre dernier message.
    """
    dernier = (
        Message.objects.filter(statut=StatutMessage.ENVOYE, destinataire=expediteur)
        .select_related("prospect")
        .order_by("-envoye_le")
        .first()
    )
    if dernier is not None:
        return dernier.prospect, dernier
    fiches = services._fiches_a_ces_adresses({expediteur})
    if not fiches:
        return None, None
    prospect = max(fiches, key=lambda p: p.updated_at)
    message = prospect.messages.filter(statut=StatutMessage.ENVOYE).order_by("-envoye_le").first()
    return prospect, message


def arreter_la_sequence(prospect: Prospect) -> None:
    """Une vraie réponse arrête les relances. Un prospect déjà classé plus loin
    (converti, exclu, désinscrit) le reste."""
    if prospect.statut in (
        StatutProspect.A_REPONDU,
        StatutProspect.CONVERTI,
        StatutProspect.EXCLU,
        StatutProspect.DESINSCRIT,
    ) or prospect.consentement_retire:
        return
    services.classer_prospect(prospect, StatutProspect.A_REPONDU)


def enregistrer(courriel: Courriel) -> Reponse | None:
    """Enregistre un courriel relevé. None s'il l'était déjà, ou s'il vient
    d'une de nos adresses (copie de nos propres envois)."""
    if courriel.expediteur in _nos_adresses():
        return None
    if Reponse.objects.filter(id_courriel=courriel.identifiant).exists():
        return None
    prospect, message = _prospect_et_message(courriel.expediteur)
    try:
        with transaction.atomic():
            reponse = Reponse.objects.create(
                id_courriel=courriel.identifiant,
                prospect=prospect,
                message=message,
                expediteur=courriel.expediteur,
                nom_expediteur=courriel.nom_expediteur,
                objet=courriel.objet,
                texte=courriel.texte,
                recue_le=courriel.recu_le,
                automatique=courriel.automatique,
                authentifiee=courriel.authentifie,
                # Une réponse automatique n'attend aucun geste.
                traitee_le=timezone.now() if courriel.automatique else None,
            )
            if (
                prospect is not None
                and not courriel.automatique
                and courriel.authentifie is not False
            ):
                # TOUTES les fiches à cette adresse : la personne a répondu,
                # quelle que soit la campagne qui lui écrit encore.
                for fiche in {prospect, *services._fiches_a_ces_adresses({courriel.expediteur})}:
                    arreter_la_sequence(fiche)
    except IntegrityError:
        # Deux relevés simultanés : l'autre l'a enregistrée.
        return None
    return reponse


# --- Relever ----------------------------------------------------------------


def _connexion() -> imaplib.IMAP4_SSL:
    hote = _reglage("EVKHA_PROSPECTION_IMAP_HOST") or "imap.ionos.fr"
    port = int(getattr(settings, "EVKHA_PROSPECTION_IMAP_PORT", 993) or 993)
    contexte = ssl.create_default_context()
    contexte.minimum_version = ssl.TLSVersion.TLSv1_2
    boite = imaplib.IMAP4_SSL(hote, port, ssl_context=contexte, timeout=DELAI_RESEAU_S)
    utilisateur = _reglage("EVKHA_PROSPECTION_IMAP_USER") or adresse_de_la_boite()
    # Le mot de passe tel que saisi : un espace en bout peut en faire partie.
    boite.login(utilisateur, str(getattr(settings, "EVKHA_PROSPECTION_IMAP_PASSWORD", "")))
    return boite


_MOIS_IMAP = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")
_TAILLE = re.compile(rb"RFC822\.SIZE (\d+)")


def _identifiant_d_en_tete(entete: bytes) -> str:
    message = email.message_from_bytes(entete, policy=politique)
    brut = str(message.get("Message-ID", "")).strip()
    return brut if id_recopiable(brut) else ""


def _courriels_bruts(boite: imaplib.IMAP4_SSL, depuis: datetime) -> Iterator[bytes]:
    """Les courriels INCONNUS des dossiers relevés, un à un (jamais tous en
    mémoire). L'en-tête d'abord : un courriel déjà enregistré n'est pas
    retéléchargé ; un courriel trop lourd ne l'est qu'en en-têtes."""
    # Le mois en anglais, quelle que soit la langue du serveur (`%b` suit la
    # locale, et IMAP n'accepte que « Dec », pas « déc. »).
    jour = f"{depuis.day:02d}-{_MOIS_IMAP[depuis.month - 1]}-{depuis.year}"
    for dossier in DOSSIERS:
        statut, _ = boite.select(dossier, readonly=True)
        if statut != "OK":
            continue  # pas de dossier « Spam » sur ce serveur
        statut, donnees = boite.uid("search", "SINCE", jour)
        if statut != "OK" or not donnees or not donnees[0]:
            continue
        for uid in donnees[0].split()[-COURRIELS_PAR_RELEVE:]:
            statut, contenu = boite.uid(
                "fetch", uid, "(RFC822.SIZE BODY.PEEK[HEADER.FIELDS (MESSAGE-ID)])"
            )
            if statut != "OK" or not contenu or not isinstance(contenu[0], tuple):
                continue
            entete, corps_entete = contenu[0]
            identifiant = _identifiant_d_en_tete(corps_entete)
            if identifiant and Reponse.objects.filter(id_courriel=identifiant).exists():
                continue
            taille = _TAILLE.search(entete)
            lourd = taille is not None and int(taille.group(1)) > TAILLE_MAX_OCTETS
            partie = "(BODY.PEEK[HEADER])" if lourd else "(BODY.PEEK[])"
            statut, contenu = boite.uid("fetch", uid, partie)
            if statut != "OK":
                continue
            for morceau in contenu or []:
                if isinstance(morceau, tuple) and isinstance(morceau[1], bytes):
                    yield morceau[1]


def relever(*, maintenant: datetime | None = None) -> dict[str, object]:
    """Un relevé complet. Rend son bilan, gardé aussi pour l'écran (`etat`)."""
    maintenant = maintenant or timezone.now()
    if not configuree():
        return {"configuree": False}
    # Un relevé à la fois : le bouton « Relever maintenant » et le passage
    # des cinq minutes ne font pas deux fois le même travail.
    if not cache.add(CLE_VERROU, maintenant.isoformat(), timeout=600):
        return {"configuree": True, "deja_en_cours": True}
    try:
        bilan = _relever(maintenant)
    finally:
        cache.delete(CLE_VERROU)
    cache.set(CLE_ETAT, bilan, None)
    return bilan


def _relever(maintenant: datetime) -> dict[str, object]:
    lus = nouvelles = rattachees = en_erreur = 0
    erreur = ""
    try:
        boite = _connexion()
    except (imaplib.IMAP4.error, OSError) as exc:
        erreur = _message_d_erreur(exc)
    else:
        try:
            # IMAP compte en JOURS (dates sans heure) : un jour de marge.
            for brut in _courriels_bruts(boite, maintenant - timedelta(days=FENETRE_JOURS + 1)):
                try:
                    courriel = lire(brut)
                    if courriel is None:
                        continue
                    lus += 1
                    reponse = enregistrer(courriel)
                except Exception:  # noqa: BLE001 — un courriel piégé ne bloque pas les suivants
                    en_erreur += 1
                    _log.exception("Courriel de la boîte de prospection non enregistré")
                    continue
                if reponse is None:
                    continue
                nouvelles += 1
                rattachees += reponse.prospect_id is not None
        except (imaplib.IMAP4.error, OSError) as exc:
            erreur = _message_d_erreur(exc)
        finally:
            try:
                boite.logout()
            except (imaplib.IMAP4.error, OSError):
                pass
    if erreur:
        _log.warning("Relevé de la boîte de prospection interrompu : %s", erreur)
    return {
        "configuree": True,
        "le": maintenant.isoformat(),
        "lus": lus,
        "nouvelles": nouvelles,
        "rattachees": rattachees,
        "en_erreur": en_erreur,
        "erreur": erreur,
    }


def _message_d_erreur(exc: BaseException) -> str:
    """La nature de la panne et la réponse du serveur, jamais le mot de passe
    (IMAP ne le renvoie pas dans ses refus)."""
    return f"{type(exc).__name__}: {str(exc)[:200]}"


def etat() -> dict[str, object]:
    """Ce que l'écran affiche : la boîte est-elle réglée, et le dernier relevé."""
    try:
        dernier = cache.get(CLE_ETAT) or {}
    except Exception:  # noqa: BLE001 — un cache indisponible ne fait pas tomber l'écran
        _log.warning("État de la boîte illisible (cache indisponible)", exc_info=True)
        dernier = {}
    return {
        "configuree": configuree(),
        "adresse": adresse_de_la_boite(),
        "dernier_releve": dernier if isinstance(dernier, dict) else {},
    }
