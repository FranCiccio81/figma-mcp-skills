/**
 * Zone de dépôt du CV — le geste de pointeur ne doit pas remplacer le clavier.
 *
 * Une zone de glisser-déposer a un mode de panne silencieux bien connu :
 * sans `preventDefault()` sur `dragover`, le navigateur garde la main et
 * l'événement `drop` ne se déclenche JAMAIS. La zone s'illumine, le curseur
 * change, et au lâcher le navigateur ouvre le PDF dans un onglet. Aucune
 * erreur, aucun import. C'est le premier test de ce fichier.
 *
 * L'autre risque est d'accessibilité. Dessiner une belle zone en masquant
 * l'`<input type="file">` revient à retirer le seul chemin utilisable au
 * clavier et au lecteur d'écran — et déposer un fichier est un geste de
 * pointeur, inutilisable pour qui n'en a pas (WCAG 2.1 AA, 2.1.1 et 2.5.1).
 * L'input reste donc un vrai input : accessible par son nom, focalisable, et
 * son focus visible sur la zone entière.
 */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { NextIntlClientProvider } from "next-intl";
import { beforeEach, describe, expect, it, vi } from "vitest";
import messages from "@/messages/fr.json";

const uploadCvDocument = vi.fn();

vi.mock("@/lib/api/cv", async (importOriginal) => {
  const reel = await importOriginal<typeof import("@/lib/api/cv")>();
  return { ...reel, uploadCvDocument: (file: File) => uploadCvDocument(file) };
});

const { CvImport } = await import("@/components/profile/cv-import");

const libelles = messages.cvImport;

function fichier(nom: string, octets = 1024): File {
  const contenu = new Uint8Array(octets);
  return new File([contenu], nom, { type: "application/octet-stream" });
}

function afficher() {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  return render(
    <QueryClientProvider client={client}>
      <NextIntlClientProvider locale="fr" messages={messages}>
        <CvImport />
      </NextIntlClientProvider>
    </QueryClientProvider>,
  );
}

/** Un `DataTransfer` minimal : jsdom n'en fournit pas. */
function transfert(...fichiers: File[]) {
  return { files: fichiers, items: [], types: ["Files"] };
}

function zone(): HTMLElement {
  // Le parent de l'input porte les gestionnaires de glisser-déposer.
  const input = screen.getByLabelText(libelles.fileLabel);
  const parent = input.parentElement;
  if (!parent) throw new Error("zone de dépôt introuvable");
  return parent;
}

beforeEach(() => {
  uploadCvDocument.mockReset();
  uploadCvDocument.mockResolvedValue({ id: "doc-1", status: "parsing" });
});

describe("Zone de dépôt du CV", () => {
  it("empêche le navigateur de reprendre la main sur dragover", () => {
    // SANS ce `preventDefault`, `drop` ne se déclenche jamais et le
    // navigateur ouvre le fichier dans un onglet : la zone paraît
    // fonctionner et n'importe rien.
    afficher();
    const evenement = new Event("dragover", { bubbles: true, cancelable: true });

    fireEvent(zone(), evenement);

    expect(evenement.defaultPrevented).toBe(true);
  });

  it("lance l'import quand un fichier accepté est déposé", async () => {
    // `waitFor` et non une assertion directe : la mutation est asynchrone.
    // Sans attente, l'assertion s'exécutait AVANT l'appel et ce test
    // échouait en accusant le composant — les contrôles de refus, eux,
    // sont synchrones et passaient.
    afficher();
    const cv = fichier("cv-camille.docx");

    fireEvent.drop(zone(), { dataTransfer: transfert(cv) });

    await waitFor(() => expect(uploadCvDocument).toHaveBeenCalledWith(cv));
  });

  it("n'importe qu'un seul fichier, même si l'on en dépose plusieurs", async () => {
    // Déposer un dossier entier ne doit pas lancer cinq imports et épuiser
    // le quota de 5 par jour en un geste.
    afficher();
    const premier = fichier("cv.docx");

    fireEvent.drop(zone(), {
      dataTransfer: transfert(premier, fichier("autre.docx"), fichier("tiers.pdf")),
    });

    await waitFor(() => expect(uploadCvDocument).toHaveBeenCalledTimes(1));
    expect(uploadCvDocument).toHaveBeenCalledWith(premier);
  });

  it("signale le survol puis cesse de le signaler", () => {
    afficher();
    expect(screen.getByText(libelles.dropzone.label)).toBeInTheDocument();

    fireEvent.dragEnter(zone(), { dataTransfer: transfert() });
    expect(screen.getByText(libelles.dropzone.release)).toBeInTheDocument();

    fireEvent.dragLeave(zone(), { dataTransfer: transfert() });
    expect(screen.getByText(libelles.dropzone.label)).toBeInTheDocument();
  });

  it("ne clignote pas quand le survol passe sur un enfant de la zone", () => {
    // `dragleave` se déclenche aussi en entrant dans le `<label>` enfant.
    // Un simple booléen éteignait alors l'état actif au milieu du geste.
    afficher();

    fireEvent.dragEnter(zone(), { dataTransfer: transfert() });
    fireEvent.dragEnter(zone(), { dataTransfer: transfert() }); // entrée dans l'enfant
    fireEvent.dragLeave(zone(), { dataTransfer: transfert() }); // sortie de l'enfant

    expect(screen.getByText(libelles.dropzone.release)).toBeInTheDocument();
  });
});

describe("Les contrôles client s'appliquent aussi au dépôt", () => {
  it("refuse une extension non acceptée sans appeler l'API", () => {
    afficher();

    fireEvent.drop(zone(), { dataTransfer: transfert(fichier("cv.txt")) });

    expect(uploadCvDocument).not.toHaveBeenCalled();
    expect(screen.getByText(libelles.errors.unsupportedFormat)).toBeInTheDocument();
  });

  it("refuse un fichier trop volumineux sans appeler l'API", () => {
    // 10 Mo + 1 octet : la borne exacte, pas « un gros fichier ».
    afficher();

    fireEvent.drop(zone(), {
      dataTransfer: transfert(fichier("cv.pdf", 10 * 1024 * 1024 + 1)),
    });

    expect(uploadCvDocument).not.toHaveBeenCalled();
    expect(screen.getByText(libelles.errors.tooLarge)).toBeInTheDocument();
  });
});

describe("La zone reste utilisable sans souris", () => {
  it("expose un vrai input fichier, nommé et focalisable", () => {
    afficher();
    const input = screen.getByLabelText(libelles.fileLabel);

    expect(input).toHaveAttribute("type", "file");
    expect(input).not.toBeDisabled();
    input.focus();
    expect(input).toHaveFocus();
  });

  it("choisir un fichier par l'input lance le même import", async () => {
    afficher();
    const cv = fichier("cv-clavier.pdf");

    fireEvent.change(screen.getByLabelText(libelles.fileLabel), {
      target: { files: [cv] },
    });

    await waitFor(() => expect(uploadCvDocument).toHaveBeenCalledWith(cv));
  });

  it("rend le focus de l'input visible sur la zone entière", () => {
    // `sr-only` sans bascule `peer-focus-visible` rendrait l'input
    // focalisable SANS que rien ne l'indique à l'écran — une cible de
    // tabulation invisible (WCAG 2.1 AA, 2.4.7).
    afficher();
    const input = screen.getByLabelText(libelles.fileLabel);
    const etiquette = zone().querySelector("label");

    expect(input.className).toContain("peer");
    expect(etiquette?.className).toContain("peer-focus-visible:ring-2");
  });

  it("annonce l'envoi en cours à un lecteur d'écran", () => {
    afficher();

    fireEvent.drop(zone(), { dataTransfer: transfert(fichier("cv.docx")) });

    const annonce = screen.getByRole("status");
    expect(annonce).toHaveAttribute("aria-live", "polite");
  });
});
