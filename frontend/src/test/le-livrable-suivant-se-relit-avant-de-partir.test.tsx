/** Le livrable suivant : la gérante relit le courriel AVANT de pouvoir l'envoyer.
 *
 * La charge servie a la forme que `dashboard.supervision.suites_a_proposer`
 * écrit. Ce que ces tests tiennent :
 *
 * 1. le bouton d'envoi n'existe que dans l'aperçu ouvert ;
 * 2. l'aperçu montre le courriel mot pour mot (objet, phrases, refus) ;
 * 3. envoyer et écarter appellent la bonne adresse, une fois, avec
 *    l'empreinte de l'aperçu affiché ;
 * 4. un refus du serveur se dit, et une lecture en panne ne se dit jamais
 *    « rien à proposer » ;
 * 5. un envoi interrompu se montre, et se remet en liste d'un clic.
 *
 * `React` est importé nommément : `src/test` est hors du `tsconfig`, le JSX y
 * est compilé en `React.createElement` classique.
 */
import React from "react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { http, HttpResponse } from "msw";
import { afterEach, describe, expect, it } from "vitest";

import { SuitesAProposer } from "../admin/pages/SuitesAProposer";
import { server } from "./server";

const BASE = `${window.location.origin}/api/dashboard/supervision/suites/`;

const SUITE = {
  id: "11111111-1111-1111-1111-111111111111",
  organisation: "",
  projet: "Café Lumière",
  contact: "marie@exemple.fr",
  livre: "market_study",
  livre_libelle: "Étude de marché",
  livre_le: "2026-12-01T09:00:00+00:00",
  propose: "business_plan",
  propose_libelle: "Business plan",
  apercu: {
    sujet: "La suite de votre projet : business plan",
    titre: "Après votre étude de marché, business plan ?",
    phrases: [
      "Nous vous avons remis votre étude de marché pour « Café Lumière » le 1 décembre 2026.",
      "L'étape suivante serait souvent : business plan.",
    ],
    bouton: "Commander l'étape suivante",
    pied: "Vous ne souhaitez plus recevoir ce type de proposition ?",
    empreinte: "empreinte-de-l-apercu-lu",
  },
};

function servir(suites: object[]) {
  server.use(http.get(BASE, () => HttpResponse.json({ suites, delai_jours: 7 })));
}

function monter() {
  const requetes = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={requetes}>
      <SuitesAProposer />
    </QueryClientProvider>,
  );
}

afterEach(() => cleanup());

describe("le livrable suivant se relit avant de partir", () => {
  it("n'offre l'envoi qu'une fois l'aperçu ouvert, et l'aperçu est le courriel", async () => {
    servir([SUITE]);
    monter();

    const ligne = (await screen.findByText("marie@exemple.fr")).closest("tr") as HTMLElement;
    expect(within(ligne).getByText("Business plan")).toBeTruthy();
    expect(screen.queryByRole("button", { name: /^Envoyer/ })).toBeNull();

    const relire = within(ligne).getByRole("button", { name: "Relire le courriel" });
    expect(relire.getAttribute("aria-expanded")).toBe("false");
    fireEvent.click(relire);
    expect(relire.getAttribute("aria-expanded")).toBe("true");

    const apercu = document.getElementById(`apercu-${SUITE.id}`) as HTMLElement;
    expect(apercu).toBeTruthy();
    expect(within(apercu).getByText(SUITE.apercu.sujet)).toBeTruthy();
    for (const phrase of SUITE.apercu.phrases) {
      expect(within(apercu).getByText(phrase)).toBeTruthy();
    }
    expect(within(apercu).getByText(/Ne plus recevoir ces propositions/)).toBeTruthy();
    expect(
      within(apercu).getByRole("button", { name: "Envoyer à marie@exemple.fr" }),
    ).toBeTruthy();
  });

  it("envoie une fois, à la bonne adresse, puis relit la liste", async () => {
    servir([SUITE]);
    const appels: string[] = [];
    const corps: unknown[] = [];
    server.use(
      http.post(`${BASE}:id/envoyer/`, async ({ params, request }) => {
        appels.push(String(params.id));
        corps.push(await request.json());
        servir([]);
        return HttpResponse.json({ envoyee_le: "2026-12-09T10:00:00+00:00" });
      }),
    );
    monter();

    fireEvent.click(await screen.findByRole("button", { name: "Relire le courriel" }));
    fireEvent.click(screen.getByRole("button", { name: "Envoyer à marie@exemple.fr" }));

    expect(await screen.findByText("Proposition envoyée.")).toBeTruthy();
    expect(await screen.findByText("Rien à proposer pour l'instant")).toBeTruthy();
    expect(appels).toEqual([SUITE.id]);
    // L'empreinte de l'aperçu affiché part avec le clic : le serveur refuse
    // l'envoi si le message a changé depuis.
    expect(corps).toEqual([{ empreinte: SUITE.apercu.empreinte }]);
  });

  it("écarte sans ouvrir l'aperçu ni rien envoyer", async () => {
    servir([SUITE]);
    const appels: string[] = [];
    const corps: unknown[] = [];
    server.use(
      http.post(`${BASE}:id/ecarter/`, async ({ params, request }) => {
        appels.push(String(params.id));
        corps.push(await request.json());
        servir([]);
        return HttpResponse.json({ ecartee: true });
      }),
      http.post(`${BASE}:id/envoyer/`, () => {
        appels.push("ENVOI");
        return HttpResponse.json({});
      }),
    );
    monter();

    fireEvent.click(await screen.findByRole("button", { name: "Écarter" }));

    expect(await screen.findByText(/Proposition écartée/)).toBeTruthy();
    expect(appels).toEqual([SUITE.id]);
    expect(corps).toEqual([{ empreinte: SUITE.apercu.empreinte }]);
  });

  it("montre un envoi interrompu et le remet en liste", async () => {
    const interrompue = {
      id: "22222222-2222-2222-2222-222222222222",
      contact: "paul@exemple.fr",
      organisation: "",
      propose_libelle: "Business plan",
      depuis: "2026-12-10T08:00:00+00:00",
    };
    server.use(
      http.get(BASE, () =>
        HttpResponse.json({ suites: [], delai_jours: 7, interrompues: [interrompue] }),
      ),
    );
    const appels: string[] = [];
    server.use(
      http.post(`${BASE}:id/reprendre/`, ({ params }) => {
        appels.push(String(params.id));
        servir([SUITE]);
        return HttpResponse.json({ reprise: true });
      }),
    );
    monter();

    expect(await screen.findByText("Envois interrompus")).toBeTruthy();
    fireEvent.click(
      screen.getByRole("button", { name: "Remettre dans la liste : paul@exemple.fr" }),
    );

    expect(await screen.findByText("Proposition remise dans la liste.")).toBeTruthy();
    expect(appels).toEqual([interrompue.id]);
    expect(screen.queryByText("Envois interrompus")).toBeNull();
  });

  it("dit le refus du serveur", async () => {
    servir([SUITE]);
    server.use(
      http.post(`${BASE}:id/envoyer/`, () =>
        HttpResponse.json(
          { error: "Cette proposition n'est plus d'actualité." },
          { status: 409 },
        ),
      ),
    );
    monter();

    fireEvent.click(await screen.findByRole("button", { name: "Relire le courriel" }));
    fireEvent.click(screen.getByRole("button", { name: "Envoyer à marie@exemple.fr" }));

    expect(await screen.findByText("Proposition non traitée")).toBeTruthy();
    expect(screen.getByText(/plus d'actualité/)).toBeTruthy();
  });

  it("une lecture en panne ne se dit jamais « rien à proposer »", async () => {
    server.use(http.get(BASE, () => HttpResponse.json({ error: "panne" }, { status: 500 })));
    monter();

    expect(await screen.findByText(/propositions de livrable suivant/)).toBeTruthy();
    expect(screen.queryByText("Rien à proposer pour l'instant")).toBeNull();
  });
});
