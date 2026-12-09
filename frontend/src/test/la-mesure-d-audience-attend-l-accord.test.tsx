/** La mesure d'audience (Google Analytics) attend l'accord du visiteur.
 *
 * Demande de la gérante du 01/12/2026 : « accès à Google Analytics ». Ce que
 * ces tests verrouillent, c'est ce que la CNIL exige d'un outil de mesure non
 * exempté de consentement :
 *
 * - rien n'est chargé avant le choix (ni script, ni cookie) ;
 * - refuser est aussi simple qu'accepter, et ne charge rien ;
 * - le choix se retire depuis le pied de page, et les cookies `_ga` partent ;
 * - sans identifiant de mesure côté serveur, ni bandeau ni lien ;
 * - l'espace client et l'administration ne sont pas mesurés.
 *
 * À rejouer contre `89a30aa` : `BandeauCookies` et `mesureAudience` n'y
 * existent pas, le fichier échoue dès l'import.
 */
import React from "react";
import { readFileSync } from "node:fs";
import { join } from "node:path";
import { createMemoryHistory, RouterProvider } from "@tanstack/react-router";
import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { http, HttpResponse } from "msw";
import { afterEach, beforeEach, describe, expect, it } from "vitest";

import {
  CLE_DU_CHOIX,
  domainesDuCookie,
  DUREES,
  HORS_DU_SITE,
  remettreAZero,
  TEXTES_DU_BANDEAU,
} from "../public/mesureAudience";
import { creerRouteur } from "../router";
import { server } from "./server";

const ID = "G-TEST12345";
const SCRIPT_GA = `script[src*="googletagmanager.com/gtag/js"]`;

function servirLesReglages(gaId: string) {
  let lectures = 0;
  server.use(
    http.get("*/api/public/reglages/", () => {
      lectures += 1;
      return HttpResponse.json({ google: { actif: false, client_id: "" }, mesure: { ga_id: gaId } });
    }),
  );
  return { get lectures() { return lectures; } };
}

function ouvrir(adresse: string) {
  const routeur = creerRouteur(createMemoryHistory({ initialEntries: [adresse] }));
  render(<RouterProvider router={routeur} />);
  return routeur;
}

const DRAPEAU = `ga-disable-${ID}`;
const drapeau = () => (window as unknown as Record<string, unknown>)[DRAPEAU];
const fileGA = () =>
  ((window as { dataLayer?: IArguments[] }).dataLayer ?? []).map((entree) => [...entree]);

function accordDonne(depuis = 0) {
  window.localStorage.setItem(CLE_DU_CHOIX, JSON.stringify({ choix: "accepte", le: Date.now() - depuis }));
  remettreAZero();
}

const bandeau = () => screen.findByRole("region", { name: TEXTES_DU_BANDEAU.nom });

beforeEach(() => {
  window.localStorage.clear();
  document.querySelectorAll(SCRIPT_GA).forEach((s) => s.remove());
  document.cookie.split(";").forEach((paire) => {
    const nom = paire.split("=")[0].trim();
    if (nom) document.cookie = `${nom}=; expires=Thu, 01 Jan 1970 00:00:00 GMT; path=/`;
  });
  delete (window as { gtag?: unknown }).gtag;
  delete (window as { dataLayer?: unknown }).dataLayer;
  delete (window as unknown as Record<string, unknown>)[DRAPEAU];
  remettreAZero();
});

afterEach(cleanup);

describe("la mesure d'audience attend l'accord", () => {
  it("rien n'est chargé avant le choix ; le bandeau propose de refuser comme d'accepter", async () => {
    servirLesReglages(ID);
    ouvrir("/politique-de-confidentialite");
    const zone = await bandeau();

    expect(document.querySelector(SCRIPT_GA)).toBeNull();
    expect((window as { dataLayer?: unknown }).dataLayer).toBeUndefined();
    const boutons = zone.querySelectorAll("button");
    expect([...boutons].map((b) => b.textContent)).toEqual(["Refuser", "Accepter"]);
    // Même poids : la même classe, rien qui pousse vers « Accepter ».
    expect(boutons[0].className).toBe(boutons[1].className);
    // Le bandeau ne prend pas le focus : la page reste à la main du visiteur.
    expect(zone.contains(document.activeElement)).toBe(false);
  });

  it("accepter charge Google Analytics avec l'identifiant du serveur, et le choix est gardé", async () => {
    servirLesReglages(ID);
    ouvrir("/politique-de-confidentialite");
    fireEvent.click(within(await bandeau()).getByRole("button", { name: "Accepter" }));

    const script = document.querySelector(SCRIPT_GA) as HTMLScriptElement;
    expect(script.src).toContain(`id=${ID}`);
    expect(screen.queryByRole("region", { name: TEXTES_DU_BANDEAU.nom })).toBeNull();
    expect(JSON.parse(window.localStorage.getItem(CLE_DU_CHOIX)!).choix).toBe("accepte");
  });

  it("refuser ne charge rien et ferme le bandeau", async () => {
    servirLesReglages(ID);
    ouvrir("/politique-de-confidentialite");
    fireEvent.click(within(await bandeau()).getByRole("button", { name: "Refuser" }));

    expect(document.querySelector(SCRIPT_GA)).toBeNull();
    expect(screen.queryByRole("region", { name: TEXTES_DU_BANDEAU.nom })).toBeNull();
    expect(JSON.parse(window.localStorage.getItem(CLE_DU_CHOIX)!).choix).toBe("refuse");
  });

  it("un accord encore valable charge la mesure sans redemander", async () => {
    window.localStorage.setItem(CLE_DU_CHOIX, JSON.stringify({ choix: "accepte", le: Date.now() }));
    remettreAZero();
    servirLesReglages(ID);
    ouvrir("/politique-de-confidentialite");
    await waitFor(() => expect(document.querySelector(SCRIPT_GA)).not.toBeNull());
    expect(screen.queryByRole("region", { name: TEXTES_DU_BANDEAU.nom })).toBeNull();
  });

  it("un refus de plus de six mois est redemandé", async () => {
    const ancien = Date.now() - DUREES.refuse - 1000;
    window.localStorage.setItem(CLE_DU_CHOIX, JSON.stringify({ choix: "refuse", le: ancien }));
    remettreAZero();
    servirLesReglages(ID);
    ouvrir("/politique-de-confidentialite");
    expect(await bandeau()).toBeInTheDocument();
  });

  it("« Gérer les cookies » rouvre le choix ; retirer l'accord efface les cookies _ga", async () => {
    servirLesReglages(ID);
    ouvrir("/politique-de-confidentialite");
    fireEvent.click(within(await bandeau()).getByRole("button", { name: "Accepter" }));
    document.cookie = "_ga=GA1.1.123; path=/";
    document.cookie = "_ga_TEST12345=GS1.1.456; path=/";
    document.cookie = "autre=garde; path=/";

    fireEvent.click(screen.getByRole("button", { name: "Gérer les cookies" }));
    fireEvent.click(within(await bandeau()).getByRole("button", { name: "Refuser" }));

    expect(document.cookie).not.toContain("_ga");
    expect(document.cookie).toContain("autre=garde");
    expect(JSON.parse(window.localStorage.getItem(CLE_DU_CHOIX)!).choix).toBe("refuse");
  });
});

describe("contre-épreuves : là où rien ne doit se montrer", () => {
  it("sans identifiant de mesure : ni bandeau, ni lien « Gérer les cookies », ni script", async () => {
    const compte = servirLesReglages("");
    ouvrir("/politique-de-confidentialite");
    await waitFor(() => expect(compte.lectures).toBe(1));
    await act(async () => {});
    expect(screen.queryByRole("region", { name: TEXTES_DU_BANDEAU.nom })).toBeNull();
    expect(screen.queryByRole("button", { name: "Gérer les cookies" })).toBeNull();
    expect(document.querySelector(SCRIPT_GA)).toBeNull();
  });

  it("l'espace client n'est pas mesuré : ni bandeau ni script, même sans choix fait", async () => {
    servirLesReglages(ID);
    ouvrir("/espace/connexion");
    await screen.findAllByRole("heading");
    // La page de connexion lit elle-même les réglages (bouton Google) : on
    // laisse cette lecture aboutir avant de juger.
    await new Promise((fin) => setTimeout(fin, 50));
    await act(async () => {});
    expect(screen.queryByRole("region", { name: TEXTES_DU_BANDEAU.nom })).toBeNull();
    expect(document.querySelector(SCRIPT_GA)).toBeNull();
  });
});

describe("ce que la mesure n'emporte pas", () => {
  it.each([
    "/definir-mot-de-passe?id=1&jeton=secret",
    "/confirmer-adresse?jeton=secret",
    "/boutique/retour?session=cs_secret",
    "/formations/retour?session=cs_secret",
  ])("même avec un accord, %s ne charge rien : son adresse porte un secret", async (adresse) => {
    accordDonne();
    const compte = servirLesReglages(ID);
    ouvrir(adresse);
    await screen.findAllByRole("heading");
    await new Promise((fin) => setTimeout(fin, 50));
    await act(async () => {});
    expect(document.querySelector(SCRIPT_GA)).toBeNull();
    expect((window as { dataLayer?: unknown }).dataLayer).toBeUndefined();
    void compte;
  });

  it("la liste des adresses hors mesure est celle des écrans de l'application dans nginx", () => {
    const conf = readFileSync(join(process.cwd(), "nginx.conf"), "utf-8");
    const bloc = conf.match(/# ecrans-de-l-application\s*\n\s*location ~ \^\/\(([^)]+)\)/);
    expect(bloc, "bloc ecrans-de-l-application introuvable dans nginx.conf").not.toBeNull();
    const ecrans = bloc![1].split("|").map((nom) => `/${nom}`);
    const retours = [...conf.matchAll(/location = (\/[a-z-]+\/retour) \{/g)].map((m) => m[1]);
    expect(retours.length).toBeGreaterThan(0);
    expect([...HORS_DU_SITE].sort()).toEqual([...ecrans, ...retours].sort());
  });

  it("entrer dans l'espace client coupe l'envoi AVANT le changement d'adresse ; revenir le rouvre", async () => {
    servirLesReglages(ID);
    ouvrir("/politique-de-confidentialite");
    fireEvent.click(within(await bandeau()).getByRole("button", { name: "Accepter" }));
    expect(drapeau()).toBe(false);

    // Le suivi d'historique de Google enveloppe `pushState` APRÈS nous (son
    // script se charge ensuite) et envoie la page vue une fois l'adresse
    // changée : on note ce que vaut le drapeau à cet instant.
    const depart = window.location.pathname;
    const notres = window.history.pushState;
    let vu: unknown = "jamais appelé";
    window.history.pushState = function (this: History, ...args: Parameters<History["pushState"]>) {
      const retour = notres.apply(this, args);
      vu = drapeau();
      return retour;
    };
    try {
      window.history.pushState({}, "", "/espace/commander?jeton=x");
      expect(vu).toBe(true);
      window.history.pushState({}, "", "/etudes");
      expect(vu).toBe(false);
    } finally {
      window.history.pushState = notres;
      window.history.replaceState({}, "", depart);
    }
  });

  it("retirer l'accord coupe l'envoi ; le redonner dans la même visite le rouvre sans second script", async () => {
    servirLesReglages(ID);
    ouvrir("/politique-de-confidentialite");
    fireEvent.click(within(await bandeau()).getByRole("button", { name: "Accepter" }));

    fireEvent.click(screen.getByRole("button", { name: "Gérer les cookies" }));
    fireEvent.click(within(await bandeau()).getByRole("button", { name: "Refuser" }));
    expect(drapeau()).toBe(true);
    expect(fileGA().at(-1)).toEqual(["consent", "update", { analytics_storage: "denied" }]);

    fireEvent.click(screen.getByRole("button", { name: "Gérer les cookies" }));
    fireEvent.click(within(await bandeau()).getByRole("button", { name: "Accepter" }));
    expect(drapeau()).toBe(false);
    expect(fileGA().at(-1)).toEqual(["consent", "update", { analytics_storage: "granted" }]);
    expect(document.querySelectorAll(SCRIPT_GA)).toHaveLength(1);
  });

  it("gtag reçoit le consentement avant la configuration, et un cookie de 13 mois limité à l'hôte", async () => {
    servirLesReglages(ID);
    ouvrir("/politique-de-confidentialite");
    fireEvent.click(within(await bandeau()).getByRole("button", { name: "Accepter" }));
    const file = (window as { dataLayer?: unknown[] }).dataLayer!;
    // Des objets `arguments`, pas des tableaux : c'est ce que gtag.js lit.
    expect(Object.prototype.toString.call(file[0])).toBe("[object Arguments]");
    const ordres = fileGA().map((entree) => entree[0]);
    expect(ordres.indexOf("consent")).toBeLessThan(ordres.indexOf("config"));
    const config = fileGA().find((entree) => entree[0] === "config")!;
    expect(config[1]).toBe(ID);
    expect(config[2]).toMatchObject({
      cookie_domain: "none",
      cookie_update: false,
      cookie_expires: Math.round(DUREES.accepte / 1000),
      allow_google_signals: false,
    });
  });

  it("un accord de plus de 13 mois est redemandé, et ses cookies _ga effacés", async () => {
    accordDonne(DUREES.accepte + 1000);
    document.cookie = "_ga=GA1.1.ancien; path=/";
    servirLesReglages(ID);
    ouvrir("/politique-de-confidentialite");
    expect(await bandeau()).toBeInTheDocument();
    expect(document.querySelector(SCRIPT_GA)).toBeNull();
    expect(document.cookie).not.toContain("_ga");
  });

  it("les cookies sont effacés sur l'hôte et ses parents, jamais sur le suffixe public", () => {
    expect(domainesDuCookie("evkha.fr")).toEqual(["", ".evkha.fr"]);
    expect(domainesDuCookie("app2.evkha.fr")).toEqual(["", ".app2.evkha.fr", ".evkha.fr"]);
    expect(domainesDuCookie("localhost")).toEqual([""]);
  });

  it("un stockage interdit ne fait rien charger : on redemande", async () => {
    const lire = window.localStorage.getItem;
    Storage.prototype.getItem = () => {
      throw new Error("stockage interdit");
    };
    try {
      remettreAZero();
      servirLesReglages(ID);
      ouvrir("/politique-de-confidentialite");
      expect(await bandeau()).toBeInTheDocument();
      expect(document.querySelector(SCRIPT_GA)).toBeNull();
    } finally {
      Storage.prototype.getItem = lire;
    }
  });
});

