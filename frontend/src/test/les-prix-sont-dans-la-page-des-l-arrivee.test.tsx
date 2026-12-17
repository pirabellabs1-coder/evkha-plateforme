/** Les prix que le serveur a écrits dans la page s'affichent au PREMIER rendu.
 *
 * Signalé le 17/12/2026 : « les prix ne s'affichent pas sur le site, et ça met
 * en cours de chargement ». La page arrivait sans un seul montant, et une
 * requête sans réponse la laissait dans cet état sans fin.
 *
 * Les verrous :
 * 1. avec le bloc écrit par le serveur, aucun passage par l'attente ;
 * 2. la réponse fraîche remplace ce qui était écrit ; une panne ne l'efface pas ;
 * 3. sans bloc, ou avec un bloc illisible, la page attend comme avant ;
 * 4. une attente sans réponse finit par se dire comme une panne.
 *
 * `React` est importé nommément : `src/test` est hors du `tsconfig`.
 */
import React from "react";
import { act, render, screen } from "@testing-library/react";
import { delay, http, HttpResponse } from "msw";
import { afterEach, describe, expect, it, vi } from "vitest";

import { Accueil } from "../public/Accueil";
import { boutiqueEcrite, ID_DU_BLOC, livrablesEcrits } from "../public/catalogueEcrit";
import { TARIFS } from "../public/contenuSite";
import { ATTENTE_MAX_MS, ecrit, useChargement } from "../public/site";
import { server } from "./server";

const PUBLIC = `${window.location.origin}/api/public`;

const LIVRABLES = [
  { slug: "etude-concurrence", libelle: "Concurrence", type: "competitor_study", prix_cents: 9300 },
  { slug: "etude-marche", libelle: "Marché", type: "market_study", prix_cents: 15100 },
  { slug: "business-plan", libelle: "Plan", type: "business_plan", prix_cents: 18700 },
  { slug: "strategie-business", libelle: "Stratégie", type: "business_strategy", prix_cents: 20300 },
];
const FORMULE = {
  code: "structure",
  libelle: "Structure",
  credits_par_echeance: 2,
  prix_mensuel_cents: 43300,
  prix_credit_supplementaire_cents: 5700,
  cout_par_livrable_cents: 6100,
  devise: "EUR",
  avantages: [],
  mise_en_avant: false,
};

function ecrireDansLaPage(texte: string) {
  const bloc = document.createElement("script");
  bloc.type = "application/json";
  bloc.id = ID_DU_BLOC;
  bloc.textContent = texte;
  document.head.append(bloc);
}

afterEach(() => {
  document.getElementById(ID_DU_BLOC)?.remove();
  vi.useRealTimers();
});

function Temoin({
  charger,
  ecrits,
}: {
  charger: () => Promise<string>;
  ecrits?: () => string | null;
}) {
  const c = useChargement(charger, ecrits);
  return <p data-testid="t">{c.etat === "recu" ? c.donnees : c.etat}</p>;
}

const jamais = () => new Promise<string>(() => undefined);

describe("les prix sont dans la page dès l'arrivée", () => {
  it("l'accueil s'ouvre avec ses prix, avant toute réponse du serveur", () => {
    server.use(
      http.get(`${PUBLIC}/:catalogue/`, async () => {
        await delay("infinite");
        return HttpResponse.json({});
      }),
    );
    ecrireDansLaPage(
      JSON.stringify({
        livrables: LIVRABLES,
        formules: [FORMULE],
        boutique: { produits: [], themes: [], avis: [] },
      }),
    );
    const { container } = render(<Accueil />);

    // Synchrone : le PREMIER rendu, aucun `findBy`.
    expect(container.textContent).not.toContain(TARIFS.attente);
    expect(container.textContent).toMatch(/151\s€/);
    expect(container.textContent).toMatch(/433\s€/);
  });

  it("contre-épreuve : sans bloc, l'accueil attend et n'invente aucun prix", () => {
    server.use(
      http.get(`${PUBLIC}/:catalogue/`, async () => {
        await delay("infinite");
        return HttpResponse.json({});
      }),
    );
    const { container } = render(<Accueil />);
    expect(container.textContent).toContain(TARIFS.attente);
    expect(container.textContent).not.toMatch(/151\s€/);
    // Chaque phrase d'attente porte l'emplacement que le serveur remplira.
    const phrases = [...container.querySelectorAll("*")].filter(
      (e) => e.children.length === 0 && e.textContent === TARIFS.attente,
    );
    expect(phrases.length).toBeGreaterThan(5);
    for (const phrase of phrases) expect(phrase.getAttribute("data-ecrit")).toBeTruthy();
  });

  it.each(["", "{", "null", "[]", '{"livrables":"x","boutique":{}}'])(
    "un bloc illisible (%s) n'est pas un catalogue vide",
    (texte) => {
      ecrireDansLaPage(texte);
      expect(livrablesEcrits()).toBeNull();
      expect(boutiqueEcrite()).toBeNull();
    },
  );
});

describe("useChargement", () => {
  it("la réponse fraîche remplace ce qui était écrit", async () => {
    render(<Temoin charger={() => Promise.resolve("frais")} ecrits={() => "écrit"} />);
    expect(screen.getByTestId("t")).toHaveTextContent("écrit");
    expect(await screen.findByText("frais")).toBeInTheDocument();
  });

  it("une panne n'efface pas ce qui était écrit", async () => {
    const charger = () => Promise.reject(new Error("503"));
    render(<Temoin charger={charger} ecrits={() => "écrit"} />);
    await act(async () => {
      await Promise.resolve();
    });
    expect(screen.getByTestId("t")).toHaveTextContent("écrit");
  });

  it("une attente sans réponse finit par se dire", () => {
    vi.useFakeTimers();
    render(<Temoin charger={jamais} />);
    act(() => void vi.advanceTimersByTime(ATTENTE_MAX_MS - 1));
    expect(screen.getByTestId("t")).toHaveTextContent("attente");
    act(() => void vi.advanceTimersByTime(2));
    expect(screen.getByTestId("t")).toHaveTextContent("panne");
  });

  it("contre-épreuve : une réponse tardive est encore prise", async () => {
    vi.useFakeTimers();
    let repondre: (valeur: string) => void = () => undefined;
    const promesse = new Promise<string>((resoudre) => {
      repondre = resoudre;
    });
    const charger = () => promesse;
    render(<Temoin charger={charger} />);
    act(() => void vi.advanceTimersByTime(ATTENTE_MAX_MS + 1));
    expect(screen.getByTestId("t")).toHaveTextContent("panne");
    await act(async () => {
      repondre("tard");
      await promesse;
    });
    expect(screen.getByTestId("t")).toHaveTextContent("tard");
  });

  it("l'emplacement n'est marqué qu'en attente", () => {
    expect(ecrit("x")).toEqual({ "data-ecrit": "x" });
    expect(ecrit("x", "attente")).toEqual({ "data-ecrit": "x" });
    expect(ecrit("x", "panne")).toEqual({});
    expect(ecrit("x", "absent")).toEqual({});
  });
});
