import json
import os
import re
import time
from pathlib import Path
from urllib.parse import quote, unquote

import requests
from playwright.sync_api import sync_playwright

# Configuration
WEBHOOK = os.environ.get("DISCORD_WEBHOOK", "").strip()
MARQUES = [
    "Nike",
    "Nike Running",
    "Tommy Hilfiger",
    "Ralph Lauren",
    "Eden Park",
]
BUDGET_MAX = 30
PAUSE_ENVOI = 1
FICHIER_VUS = Path("annonces_deja_vues.json")


def charger_vues():
    if not FICHIER_VUS.exists():
        return set()
    try:
        contenu = json.loads(FICHIER_VUS.read_text(encoding="utf-8"))
        return set(contenu) if isinstance(contenu, list) else set()
    except (ValueError, OSError):
        print("Impossible de lire le fichier des annonces vues : démarrage sans historique.")
        return set()


annonces_vues = charger_vues()


def sauvegarder_vues():
    FICHIER_VUS.write_text(
        json.dumps(sorted(annonces_vues), ensure_ascii=False, indent=2),
        encoding="utf-8",
    )


def extraire_titre(texte, url):
    lignes = [ligne.strip() for ligne in texte.splitlines() if ligne.strip()]
    for ligne in lignes:
        if not re.search(r"\d[\d\s,.]*\s*€", ligne) and 3 < len(ligne) < 200:
            return ligne
    slug = url.split("/")[-1].split("?")[0]
    slug = re.sub(r"^\d+-", "", slug)
    return unquote(slug).replace("-", " ").strip() or "Annonce Vinted"


def extraire_prix(texte):
    match = re.search(r"(\d[\d\s\u202f]*(?:[,.]\d{1,2})?)\s*€", texte)
    if not match:
        return None, None
    prix_affiche = match.group(0).strip()
    prix_normalise = (
        match.group(1).replace(" ", "").replace("\u202f", "").replace(",", ".")
    )
    try:
        return prix_affiche, float(prix_normalise)
    except ValueError:
        return None, None


def envoyer_discord(titre, prix, url, image, marque):
    embed = {
        "title": titre[:256],
        "url": url,
        "description": (
            f"**Marque recherchée :** {marque}\n"
            f"**Prix :** {prix}\n"
            f"**Budget maximum :** {BUDGET_MAX} €"
        ),
        "color": 0x09B1BA,
        "footer": {"text": "Bot Vinted fait maison"},
    }
    if image and image.startswith("https://"):
        embed["image"] = {"url": image}

    try:
        reponse = requests.post(WEBHOOK, json={"embeds": [embed]}, timeout=20)
        if reponse.status_code == 429:
            attente = float(reponse.headers.get("Retry-After", 5))
            print(f"Discord demande une pause de {attente} secondes.")
            time.sleep(attente)
            reponse = requests.post(WEBHOOK, json={"embeds": [embed]}, timeout=20)
        if reponse.status_code not in (200, 204):
            print("Erreur Discord :", reponse.status_code, reponse.text[:300])
            return False
        print(f"Envoyé : {marque} | {titre} | {prix}")
        return True
    except requests.RequestException as erreur:
        print("Erreur Discord :", erreur)
        return False


def recuperer_annonces(page):
    return page.locator('a[href*="/items/"]').evaluate_all("""
    liens => {
        const annonces = new Map();
        liens.forEach(lien => {
            let bloc = lien;
            for (let i = 0; i < 8 && bloc; i++) {
                const texte = (bloc.innerText || "").trim();
                if (texte.length > 10 && texte.length < 1500 && bloc.querySelector("img")) break;
                bloc = bloc.parentElement;
            }
            if (!bloc) bloc = lien.parentElement;
            const image = bloc ? bloc.querySelector("img") : null;
            const urlImage = image ? (image.getAttribute("src") || image.getAttribute("data-src") || "") : "";
            const url = lien.href.split("?")[0];
            if (!annonces.has(url)) {
                annonces.set(url, {
                    url,
                    texte: bloc ? (bloc.innerText || "").trim() : "",
                    image: urlImage
                });
            }
        });
        return Array.from(annonces.values());
    }
    """)


def traiter_marque(page, marque):
    url_recherche = "https://www.vinted.fr/catalog?search_text=" + quote(marque)
    print("\nRecherche :", marque)
    annonces_valides = []

    try:
        reponse = page.goto(url_recherche, wait_until="domcontentloaded", timeout=45000)
        if reponse and reponse.status == 403:
            print("Vinted a refusé la requête (403). Je n'essaie pas de contourner le blocage.")
            return annonces_valides

        page.wait_for_timeout(4500)
        annonces = recuperer_annonces(page)
        print("Cartes récupérées :", len(annonces))

        for annonce in annonces:
            if annonce["url"] in annonces_vues:
                continue
            prix, prix_num = extraire_prix(annonce["texte"])
            if prix_num is None or prix_num > BUDGET_MAX:
                continue
            annonces_valides.append({
                "url": annonce["url"],
                "titre": extraire_titre(annonce["texte"], annonce["url"]),
                "prix": prix,
                "image": annonce["image"],
                "marque": marque,
            })

        print("Annonces sous budget trouvées :", len(annonces_valides))
    except Exception as erreur:
        print("Erreur pendant la recherche :", erreur)

    return annonces_valides


def envoyer_annonces_alternees(annonces_par_marque):
    total_envoye = 0
    print("\nDébut des envois alternés !")

    while any(annonces_par_marque.values()):
        for marque in MARQUES:
            annonces = annonces_par_marque.get(marque, [])
            if not annonces:
                continue
            annonce = annonces.pop(0)
            if annonce["url"] in annonces_vues:
                continue

            succes = envoyer_discord(
                annonce["titre"], annonce["prix"], annonce["url"],
                annonce["image"], annonce["marque"]
            )
            if succes:
                annonces_vues.add(annonce["url"])
                sauvegarder_vues()
                total_envoye += 1
            time.sleep(PAUSE_ENVOI)

    print("Total envoyé :", total_envoye)


def main():
    if not WEBHOOK.startswith("https://discord.com/api/webhooks/"):
        raise SystemExit("Le secret DISCORD_WEBHOOK est absent ou invalide.")

    print("BOT VINTED - SESSION GITHUB ACTIONS")
    print("Budget maximum :", BUDGET_MAX, "€")
    print("Envoi alterné :", " -> ".join(MARQUES))
    print("Cette session effectue une recherche puis se termine.")

    with sync_playwright() as p:
        navigateur = p.chromium.launch(headless=True)
        page = navigateur.new_page()
        try:
            annonces_par_marque = {}
            for marque in MARQUES:
                annonces_par_marque[marque] = traiter_marque(page, marque)
                time.sleep(2)
            envoyer_annonces_alternees(annonces_par_marque)
        finally:
            navigateur.close()

    print("Session terminée.")


if __name__ == "__main__":
    main()
