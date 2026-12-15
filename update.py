from pathlib import Path
from datetime import datetime, timezone
from urllib.parse import urljoin
from veille import extraire_html, surveiller_source, construire_validation
import html
import json
import re
import urllib.request
import time
from functools import lru_cache

ROOT = Path(__file__).resolve().parent
DATA_DIR = ROOT / "data"

COMMISSION_URL = (
    "https://www.commission-des-sondages.fr/notices/"
)
NOTICE_PDF_URL_RE = re.compile(
    r'https://www\.commission-des-sondages\.fr/(?:notices/)?medias/fichiers/add/\d+'
)

VERIAN_URL = "https://www.veriangroup.com/fr/news-and-insights"
# Sources journalistiques indépendantes / investigation.
# Leur présence ne suffit pas : la sélection publique passe les contrôles de provenance.
SOURCES_JOURNALISTIQUES = [
    {
        "nom": "Blast",
        "url": "https://www.blast-info.fr/",
        "type": "media_independant_investigation",
    },
    {
        "nom": "Disclose",
        "url": "https://disclose.ngo/fr",
        "type": "media_investigation",
    },
]

SOURCES_ACTUALITES = SOURCES_JOURNALISTIQUES + [
    {
        "cle": "nouvelle_energie",
        "nom": "Nouvelle Énergie",
        "candidat": "David Lisnard",
        "url": "https://www.unenouvelleenergie.fr/actualites/",
        "type": "campagne_officielle",
        "description": "Actualités publiées par le mouvement de David Lisnard. Il s’agit d’une source officielle de campagne, non d’une vérification indépendante.",
    },
]

MOTS_CLES_POLITIQUES = [
    # Élection présidentielle
    "présidentielle",
    "2027",
    "candidat",
    "candidate",
    "campagne",
    "élection",

    # École
    "école",
    "éducation",
    "enseignant",
    "enseignante",
    "aesh",
    "handicap",
    "inclusion scolaire",

    # Santé
    "santé",
    "hôpital",
    "médecin",
    "soins",
    "sécurité sociale",

    # Énergie
    "énergie",
    "électricité",
    "nucléaire",
    "gaz",

    # Fiscalité
    "impôt",
    "impôts",
    "fiscalité",
    "taxe",
    "taxes",

    # Écologie
    "écologie",
    "climat",
    "environnement",
    "pollution",
]
USER_AGENT = "Presidentielle2027SourceMonitor/5.0"


def lire_url(url, maximum):
    """Borner aussi une réponse lente qui continue d'envoyer quelques octets."""
    echeance = time.monotonic() + 45
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    morceaux, taille = [], 0
    with urllib.request.urlopen(request, timeout=15) as response:
        while True:
            if time.monotonic() >= echeance:
                raise TimeoutError('Durée maximale de téléchargement atteinte')
            morceau = response.read1(min(65536, maximum + 1 - taille))
            if not morceau:
                return b''.join(morceaux)
            taille += len(morceau)
            if taille > maximum:
                raise ValueError('Document trop volumineux')
            morceaux.append(morceau)


@lru_cache(maxsize=128)
def fetch(url):
    return lire_url(url, 8_000_000).decode("utf-8", "replace")

def fetch_pdf(url):
    if not NOTICE_PDF_URL_RE.fullmatch(url):
        raise ValueError('Notice officielle non autorisée')
    return lire_url(url, 20_000_000)


def clean_text(value):
    value = re.sub(r"<[^>]+>", " ", value)
    value = html.unescape(value)
    return re.sub(r"\s+", " ", value).strip()

def extraire_notices_commission(body):
    notices = []
    for match in re.finditer(
        r'href=["\']([^"\']+)["\'][^>]*>(.*?)</a>',
        body,
        flags=re.IGNORECASE | re.DOTALL
    ):
        url = urljoin("https://www.commission-des-sondages.fr/", match.group(1))
        if not NOTICE_PDF_URL_RE.fullmatch(url):
            continue
        titre = clean_text(match.group(2))
        if not re.match(r'^\s*\d+\s+pres\b', titre, re.I):
            continue
        notice_id = int(url.rsplit("/", 1)[1])
        notices.append({"id": notice_id, "titre": titre, "url": url})

    notices_uniques = []
    deja_vues = set()
    for notice in notices:
        cle = (notice["id"], notice["titre"])
        if cle not in deja_vues:
            deja_vues.add(cle)
            notices_uniques.append(notice)
    return notices_uniques

def extraire_texte_article(url):
    try:
        return extraire_html(fetch(url))
    except Exception as erreur:
        print(f"Extraction impossible {url}: {type(erreur).__name__}: {erreur}")
        return ""


def creer_resume_article(texte, longueur_max=650):
    """
    Produit un résumé extractif court à partir du texte de l'article.
    """
    if not texte:
        return ""

    texte = re.sub(r"\s+", " ", texte).strip()
    phrases = re.split(r"(?<=[.!?])\s+", texte)

    phrases_utiles = []

    for phrase in phrases:
        phrase = phrase.strip()

        if len(phrase) < 40:
            continue

        phrases_utiles.append(phrase)

        if len(phrases_utiles) >= 3:
            break

        if len(" ".join(phrases_utiles)) >= longueur_max:
            break

    resume = " ".join(phrases_utiles)

    if len(resume) > longueur_max:
        resume = resume[:longueur_max].rsplit(" ", 1)[0] + "…"

    return resume

def charger_json(path, valeur_defaut):
    if not path.exists():
        raise FileNotFoundError(f"Fichier requis absent : {path}")
    contenu = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(contenu, type(valeur_defaut)):
        raise ValueError(f"Structure JSON inattendue : {path}")
    if isinstance(contenu, list) and any(not isinstance(item, dict) for item in contenu):
        raise ValueError(f"Entrée JSON inattendue : {path}")
    return contenu


def ecrire_json(path, contenu):
    texte = json.dumps(contenu, ensure_ascii=False, indent=2) + "\n"
    json.loads(texte)
    temporaire = path.with_suffix(path.suffix + ".tmp")
    temporaire.write_text(texte, encoding="utf-8")
    temporaire.replace(path)


def ajouter_detection(collection, detection):
    """
    Évite les doublons dans la file de détection.
    Si une détection existe déjà, ses nouvelles informations
    sont ajoutées ou mises à jour.
    """
    cle = (
        detection.get("type"),
        detection.get("source") or detection.get("titre"),
        detection.get("url"),
    )

    for element in collection:
        cle_existante = (
            element.get("type"),
            element.get("source") or element.get("titre"),
            element.get("url"),
        )

        if cle_existante == cle:
            for champ, valeur in detection.items():
                if valeur not in (None, "", [], {}):
                    if champ not in ("date_detection", "statut", "publication_automatique"):
                        element[champ] = valeur
            return
    collection.append(detection)
candidats_recherches = {
    "Nicolas Dupont-Aignan": [
        "nicolas dupont-aignan",
        "dupont-aignan",
    ],
    "Édouard Philippe": [
        "édouard philippe",
        "edouard philippe",
    ],
    "Gabriel Attal": [
        "gabriel attal",
        "attal",
    ],
    "Bruno Retailleau": [
        "bruno retailleau",
        "retailleau",
    ],
    "Jean-Luc Mélenchon": [
        "jean-luc mélenchon",
        "jean-luc melenchon",
        "mélenchon",
        "melenchon",
    ],
    "Marine Le Pen": [
        "marine le pen",
    ],
    "Fabien Roussel": [
        "fabien roussel",
    ],
    "Éric Zemmour": [
        "éric zemmour",
        "eric zemmour",
        "zemmour",
    ],
}

candidats_recherches.update({
    'Jordan Bardella': ['jordan bardella', 'bardella'],
    'Raphaël Glucksmann': ['raphaël glucksmann', 'glucksmann'],
    'Marine Tondelier': ['marine tondelier', 'tondelier'],
    'Olivier Faure': ['olivier faure'],
    'David Lisnard': ['david lisnard', 'lisnard'],
})


def main():
    if hasattr(fetch, 'cache_clear'):
        fetch.cache_clear()
    now = datetime.now(timezone.utc)

    months = [
        "janvier",
        "février",
        "mars",
        "avril",
        "mai",
        "juin",
        "juillet",
        "août",
        "septembre",
        "octobre",
        "novembre",
        "décembre"
    ]

    date_fr = (
        f"{now.day} {months[now.month - 1]} {now.year}"
    )

    election_file = DATA_DIR / "election.json"
    status_file = DATA_DIR / "status.json"
    detections_file = DATA_DIR / "actualites_detectees.json"
    validation_file = DATA_DIR / "a_valider.json"

    # Les fiches éditoriales sont conservées ; les extraits automatiques
    # enrichissent des champs distincts dans data/programmes.json.

    election = charger_json(
        election_file,
        {
            "titre": "Présidentielle française 2027",
            "candidatures": [],
            "sondages": [],
            "programmes": [],
            "actualites": [],
            "sources": []
        }
    )

    # On préserve toujours les contenus éditoriaux existants.
    election.setdefault("candidatures", [])
    election.setdefault("sondages", [])
    election.setdefault("programmes", [])
    election.setdefault("actualites", [])
    election.setdefault("sources", [])

    # Cette date signifie désormais :
    # dernière vérification du robot, et non dernière modification
    # du contenu politique.
    election["derniere_mise_a_jour"] = date_fr

    status = {
        "last_checked_utc": now.isoformat(),
        "last_checked_fr": date_fr,
        "publication_automatique": True,
        "sources": {}
    }

    # On conserve l'historique des détections déjà enregistrées.
    detections = charger_json(detections_file, [])
    validations_existantes = charger_json(validation_file, [])
    programmes = charger_json(DATA_DIR / 'programmes.json', {})
    for champ in ("candidatures", "sondages", "programmes", "actualites", "sources"):
        if not isinstance(election.get(champ), list):
            raise ValueError(f"election.json : {champ} doit être une liste")

    # Sécurité : si le fichier est endommagé ou ne contient plus une liste,
    # on repart d'une liste vide sans interrompre le robot.
    if not isinstance(detections, list):
        detections = []

    # ------------------------------------------------------------
    # COMMISSION DES SONDAGES
    # ------------------------------------------------------------

    try:
        commission_body = fetch(COMMISSION_URL)
        notices = extraire_notices_commission(commission_body)

        ids = [
            notice["id"]
            for notice in notices
            if notice["id"] is not None
        ]

        dernier_id = max(ids) if ids else None

        status["sources"]["commission_sondages"] = {
            "ok": True,
            "url": COMMISSION_URL,
            "notices_detectees": len(notices),
            "dernier_id_detecte": dernier_id,
            "publication_automatique": False,
            "raison": (
                "La rubrique présidentielle de la Commission peut contenir "
                "des enquêtes thématiques qui ne sont pas des intentions "
                "de vote. Seuls les tableaux explicitement identifiés et contrôlés sont extraits automatiquement."
            )
        }

        # Les détections restent une archive ; le lecteur PDF contrôle les chiffres séparément.
        # On signale seulement les notices les plus récentes.
        notices_avec_id = [
            n for n in notices
            if n.get("id") is not None
        ]

        notices_avec_id.sort(
            key=lambda n: n["id"],
            reverse=True
        )

        for notice in notices_avec_id[:10]:
            ajouter_detection(
                detections,
                {
                    "type": "commission_sondages",
                    "titre": notice["titre"],
                    "url": notice["url"],
                    "date_detection": date_fr,
                    "statut": "À vérifier manuellement",
                    "publication_automatique": False,
                    "note": (
                        "Cette notice peut être une intention de vote, "
                        "une enquête thématique ou une autre question "
                        "d'opinion. Ne pas publier comme sondage électoral "
                        "sans vérification du document."
                    )
                }
            )

    except Exception as exc:
        status["sources"]["commission_sondages"] = {
            "ok": False,
            "url": COMMISSION_URL,
            "erreur": str(exc),
            "publication_automatique": False
        }


    # ------------------------------------------------------------
    # VERIAN
    # ------------------------------------------------------------

    try:
        verian_body = fetch(VERIAN_URL)
        verian_text = clean_text(verian_body)

        status["sources"]["verian"] = {
            "ok": True,
            "url": VERIAN_URL,
            "publication_automatique": False,
            "raison": (
                "Les nouvelles publications sont détectées pour examen. "
                "Le robot ne transforme pas automatiquement une publication "
                "Verian en sondage présidentiel ou en contenu politique."
            )
        }

        recherches_verian = [
            {
                "expression": "stature présidentielle",
                "titre": (
                    "Publication Verian détectée — "
                    "stature présidentielle"
                )
            },
            {
                "expression": "baromètre politique",
                "titre": (
                    "Publication Verian détectée — "
                    "baromètre politique"
                )
            },
            {
                "expression": "présidentielle 2027",
                "titre": (
                    "Publication Verian détectée — "
                    "présidentielle 2027"
                )
            }
        ]

        texte_minuscule = verian_text.lower()

        for recherche in recherches_verian:
            if recherche["expression"].lower() in texte_minuscule:
                ajouter_detection(
                    detections,
                    {
                        "type": "verian",
                        "titre": recherche["titre"],
                        "url": VERIAN_URL,
                        "date_detection": date_fr,
                        "statut": "À vérifier manuellement",
                        "publication_automatique": False,
                        "note": (
                            "Vérifier la publication originale, "
                            "les dates de terrain, l'échantillon "
                            "et la nature exacte de l'enquête "
                            "avant toute publication sur le site."
                        )
                    }
                )

    except Exception as exc:
        status["sources"]["verian"] = {
            "ok": False,
            "url": VERIAN_URL,
            "erreur": str(exc),
            "publication_automatique": False
        }

    # ------------------------------------------------------------
    # Veille journalistique indépendante / investigation
    # ------------------------------------------------------------
    # --------------------------------------------------
    # PERSONNES POLITIQUES RECHERCHEES DANS LES ARTICLES
    # --------------------------------------------------

    for source in SOURCES_ACTUALITES:
        cle = source.get("cle", source["nom"].lower().replace(" ", "_"))
        status["sources"][cle] = surveiller_source(
            source, fetch, extraire_texte_article, creer_resume_article,
            candidats_recherches, date_fr, ajouter_detection, detections,
        )

    # ------------------------------------------------------------
    # SOURCES AFFICHÉES SUR LE SITE
    # ------------------------------------------------------------

    # ------------------------------------------------------------
    # ÉCRITURE DES FICHIERS
    # ------------------------------------------------------------
    # On conserve l'historique, tout en évitant que le fichier
    # ne grossisse indéfiniment. On garde les 500 détections
    # les plus récentes.
    detections = detections[-500:]
    # ------------------------------------------------------------
    # File de validation éditoriale
    # ------------------------------------------------------------
    # Cette file est uniquement une aide au contrôle humain.
    # Elle ne modifie jamais les programmes ni les actualités publiées.

    # On recharge la file existante afin de préserver
    # les décisions éditoriales prises manuellement.
    a_valider = construire_validation(
        detections, validations_existantes, SOURCES_ACTUALITES
    )

    # Les pages déjà collectées sont réutilisées grâce au cache du passage courant.
    # La publication devient une construction locale reproductible, sans réseau.
    from automatisation import selectionner_articles
    exclusions = {item['url'] for item in a_valider if item.get('url') and item.get('statut') in ('Rejeté', 'Rejetée', 'Refusé')}
    from resumes_auto import resumer_publications
    ancienne_publication = DATA_DIR / 'publications_auto.json'
    paquet_precedent = charger_json(ancienne_publication, {}) if ancienne_publication.exists() else {}
    precedentes = paquet_precedent.get('articles', [])
    for article in precedentes:
        article.setdefault('derniere_verification_utc', paquet_precedent.get('last_checked_utc'))
    articles = selectionner_articles(detections, SOURCES_ACTUALITES, fetch, now, exclusions, precedentes)
    from discours_auto import actualiser_syntheses
    fichier_syntheses = DATA_DIR / 'syntheses_campagne.json'
    syntheses = charger_json(fichier_syntheses, []) if fichier_syntheses.exists() else []
    personnes_suivies = [
        item['nom'] for item in election['candidatures']
        if item.get('nature') != 'personne_testee'
    ]
    syntheses, status['syntheses_campagne'] = actualiser_syntheses(
        syntheses, fetch, personnes=personnes_suivies
    )
    ecrire_json(fichier_syntheses, syntheses)
    status['resumes_automatiques'] = resumer_publications(articles, fetch, precedentes)
    ecrire_json(DATA_DIR / 'publications_auto.json', {'last_checked_utc': status['last_checked_utc'], 'articles': articles})
    status['publications_par_media'] = {source['nom']: sum(x['source'] == source['nom'] for x in articles) for source in SOURCES_ACTUALITES}

    from sondages_auto import actualiser_sondages, enrichir_personnes
    from officiel_auto import actualiser_officiel
    # Une panne ne remplace jamais les derniers résultats lisibles par des zéros.
    election['sondages'], status['sondages_automatiques'] = actualiser_sondages(
        notices if status['sources'].get('commission_sondages',{}).get('ok') else [],
        election['sondages'], fetch_pdf)
    status['sondages_automatiques']['nouvelles_personnes_testees'] = enrichir_personnes(election, programmes)
    status['sondages_automatiques']['date_verification_fr'] = date_fr
    status['campagnes_automatiques'] = actualiser_officiel(election,programmes,fetch,date_fr)
    status['campagnes_automatiques']['date_verification_fr'] = date_fr
    ecrire_json(DATA_DIR / 'programmes.json', programmes)

    ecrire_json(
        election_file,
        election
    )
    ecrire_json(
        validation_file,
        a_valider
    )

    ecrire_json(
        detections_file,
        detections
    )

    ecrire_json(
        status_file,
        status
    )

    print(
        json.dumps(
            status,
            ensure_ascii=False
        )
    )


if __name__ == "__main__":
    main()

